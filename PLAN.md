# agentpager — design & implementation plan

> Your coding agents keep working while you're away. When one needs you, your phone
> buzzes (and, if you ignore it, rings). You answer from wherever you are — approve,
> deny, or hand it the next job.

Status: **v0.3: Phases 0–3 and 5 implemented, Phase 4 partly** · Last updated: 2026-12-14

---

## 1. Problem

Coding agents (Claude Code, Codex, Gemini CLI, Cursor CLI, OpenCode, Copilot CLI,
Aider, …) run for minutes to hours on a laptop. They stall silently when they need a
permission decision, and nobody knows when they finish. The operator is away from
the keyboard, so throughput drops to zero until they come back.

Existing tools solve slices of this for **one** agent (Anthropic Remote Control,
Pushary, CallMe, Forge Remote, Hotline). Nobody gives you **one pager for every
agent** with a consistent safety model.

## 2. Goals / non-goals

**Goals**
1. Agent-agnostic: one daemon, one phone UX, N agents.
2. Remote approve / deny of tool calls, with an escalation ladder (push → call).
3. "Done / idle / failed" notifications with a useful summary.
4. Start new tasks remotely in an allow-listed project, with any installed agent.
5. Safe by default: never auto-approves on failure, no inbound ports by default.
6. Zero third-party runtime dependencies (supply-chain surface = Python stdlib).

**Non-goals (for now)**
- Replacing each vendor's own mobile app or IDE.
- Hosting agents in the cloud (we drive the agents on *your* machine).
- Multi-user / team tenancy.

## 3. Key design decisions

| # | Decision | Why | Alternative rejected |
|---|----------|-----|----------------------|
| D1 | **Normalized event model** (`approval`, `done`, `idle`, `error`, `info`) with per-agent adapters | Core never learns agent quirks; new agent = one adapter file | Per-agent pipelines |
| D2 | **Three integration tiers**: native hooks → notify-only hooks → universal PTY wrapper | Precise where agents allow it, still works for *any* TUI agent | Hooks only (misses agents without hooks) |
| D3 | Hook process **long-polls** the local daemon for a decision | Hooks are short-lived processes; the daemon owns state, channels, timers | Hook talks to phone directly (no shared state, no escalation) |
| D4 | **Fail to local, never to allow**: daemon down / timeout / error ⇒ "no decision" so the agent shows its normal terminal prompt | A paging tool must never widen permissions | Fail-open to allow |
| D5 | **Outbound-only networking**, voice included (Telegram long-poll, ntfy subscribe, ElevenLabs conversation polling) | No exposed port on the laptop, works behind NAT/campus Wi-Fi | Webhooks + tunnel (Twilio TwiML callbacks) |
| D10 | Voice outcomes read from the call's **structured data-collection analysis** after it ends | No webhook needed; the decision is a typed field, not free text | Live server-tool webhook during the call (needs a public URL) |
| D11 | Calls are **escalation-only** (after `escalate_after`), with quiet hours and an hourly cap | Calls cost money and attention; push is enough most of the time | Call on every approval |
| D12 | "Always allow" rules are **narrow by construction**: program + subcommand, exact for risky programs, never match chained or redirected commands, evaluated after hard-deny policy | One tap must not grant more than the user saw | Tool-wide rules (Claude-style `Bash(*)`) |
| D13 | The risk LLM may **raise** a level but never lower it; auto-allow depends only on curated heuristics | A model mistake can only cost a ping, never a silent dangerous action | LLM decides alone |
| D14 | Diffs are built by applying the proposed edit **in memory** to the current file | Real context lines, nothing written to disk | Showing old/new strings only |
| D6 | **Presence detection** (macOS HID idle time) | When you're at the laptop, prompts stay local and instant; when away, they go to the phone | Always remote (annoying), always local (useless) |
| D7 | Remote task starts are **allow-listed projects only**, need a confirm tap, and run with the agent's *normal* permission mode | Remote code execution is the highest-risk feature; approvals still route to you | Free-form path + bypass flags |
| D8 | Python 3.11+ stdlib only, daemon speaks plain JSON over localhost HTTP with a bearer token | Zero deps; protocol is language-neutral so a Go single-binary rewrite is a drop-in later | Node + native `node-pty` (native build, supply chain) |
| D9 | SQLite audit log of every event, decision and task | "Who approved `rm` at 3am?" must be answerable | Logs only |

## 4. Architecture

```
 ┌───────────── your laptop ───────────────────────────────────────────────┐
 │                                                                         │
 │  Claude Code ─hook─┐                                                    │
 │  Gemini CLI ──hook─┤                                                    │
 │  Cursor CLI ──hook─┤   agentpager hook <agent>     ┌──────────────────┐ │
 │  Copilot CLI ─hook─┼──(stdin JSON → Event)────────▶│  agentpager      │ │
 │  OpenCode ──plugin─┤   long-poll for Decision      │  daemon          │ │
 │  Codex ─────notify─┤                               │                  │ │
 │  Aider ─────notify─┘                               │  • Broker        │ │
 │                                                    │  • Policy        │ │
 │  any TUI agent ──▶ agentpager wrap -- <cmd>  ─────▶│  • Presence      │ │
 │                    (PTY: detect prompt, inject)    │  • TaskRunner    │ │
 │                                                    │  • SQLite audit  │ │
 │  agentpager CLI (status/approve/run) ─────────────▶│  127.0.0.1:7878  │ │
 │                                                    └───────┬──────────┘ │
 └────────────────────────────────────────────────────────────┼────────────┘
                                         outbound only         │
                         ┌──────────────────┬──────────────────┼──────────────┐
                         ▼                  ▼                  ▼              │
                   Telegram bot         ntfy push         Voice calls         │
                   (2-way: approve,     (approve via      ElevenLabs agent +  │
                    /run, voice notes)   action buttons)  Twilio number      │
                         └──────────────────┴──────────────────┘              │
                                          your phone ◀─────────────────────────┘
```

### Approval sequence
```
agent ─(needs perm)─▶ hook ─POST /v1/approvals?wait=N─▶ daemon
                                                      ├─ policy: hard-deny? → deny
                                                      ├─ presence: at laptop? → defer (local prompt)
                                                      ├─ fan-out ask() to channels (buttons)
                                                      ├─ timer: escalate_after → escalation channels (call)
                                                      └─ wait … decision | timeout
hook ◀─ {decision: allow|deny|defer} ─────────────────┘
agent ◀─ adapter renders decision in that agent's native format
```

## 5. Agent integration matrix

| Agent | Tier | Approve remotely | Done/idle | New task (headless) |
|-------|------|------------------|-----------|---------------------|
| Claude Code | 1 native hooks | `PermissionRequest` hook | `Stop`, `Notification` | `claude -p` |
| Gemini CLI | 1 native hooks | `BeforeTool` hook | `AfterAgent` / `Notification` | `gemini -p` |
| Cursor CLI | 1 native hooks | `beforeShellExecution` / `beforeMCPExecution` | `stop` | `cursor-agent -p` |
| Grok Build CLI | 1 native hooks (gate) | `PreToolUse` + always-approve mode (`ask` when present) | `Stop` | `grok -p` |
| Copilot CLI | 1 native hooks | `preToolUse` | session end | `copilot -p` |
| OpenCode | 1 plugin | `permission.asked` event + server reply API | `session.status` idle | private `opencode serve` |
| Codex CLI | 2 notify | via PTY wrapper | `notify` (turn complete) | `codex exec` |
| Aider | 2 notify | via PTY wrapper | `--notifications-command` | `aider --message` |
| Anything else | 3 PTY wrapper | prompt detection + keystroke injection | silence detection | — |
| ACP agents | 4 (future) | `session/request_permission` | stop reason | `session/prompt` |

Exact per-agent contracts are pinned in `docs/agent-contracts.md` (verified against
vendor docs; each adapter has fixture tests so contract drift breaks CI, not users).

## 6. Security model

- **Threats**: (a) someone else approves your agent's actions; (b) someone starts
  tasks on your laptop; (c) the tool widens permissions on failure; (d) secrets leak
  into third-party push services.
- **Controls**
  - Daemon binds `127.0.0.1`, requires a 256-bit bearer token (`~/.agentpager/token`, mode 0600).
  - Telegram: only allow-listed numeric user IDs; everything else is dropped and logged.
  - ntfy: unguessable topics + per-request HMAC on action payloads; can't start tasks.
    Use self-hosted ntfy with auth, or Telegram, for stronger guarantees.
  - Timeouts and errors resolve to **defer** (local prompt) or **deny**, never allow.
  - Hard-deny policy for catastrophic commands, evaluated before any human sees it.
  - Remote tasks: allow-listed project dirs, confirm tap, concurrency + wall-clock limits,
    no bypass flags ever passed.
  - Redaction: tool input is truncated and obvious secrets (`sk-…`, `ghp_…`, AWS keys,
    `password=`) are masked before leaving the machine.
  - Full audit trail in SQLite.

## 7. Phased delivery

| Phase | Scope | Exit criteria |
|-------|-------|---------------|
| **0 Core** ✅ | daemon, broker, policy, presence, store, CLI, console channel, tests | Approval round-trip via CLI in < 1s; unit tests green |
| **1 Phone + Claude** ✅ | ntfy + Telegram channels, Claude Code adapter, `install` with backup, `doctor` | Real `claude` run approved from phone; done notification with summary |
| **2 All agents** ✅ | Gemini, Cursor, Copilot, OpenCode, Codex, Aider adapters; PTY wrapper; remote `/run` | Each adapter has fixture tests; wrapper approves a y/n prompt end-to-end |
| **3 Voice** ✅ | Escalation call (ElevenLabs agent + Twilio number), phoned-in tasks (PIN, caller allow-list, read-back), quiet hours, call cap, `setup voice`, `test --call` | Unanswered approval rings phone; "allow" on call resolves it |
| **5 Smarter approvals** ✅ | Always-allow rules, risk check (heuristics + Claude Haiku), view diff, /peek, night-shift queue, morning report | Fewer, better-informed pings; overnight work with a morning summary |
| **4 Product** (partly done) | ✅ launchd/systemd service + keep-awake, ✅ Telegram voice notes (Scribe), ✅ grok adapter, ✅ OpenCode serve driver · ⏳ menu-bar status, ACP client tier, single-binary build | One-command install on a fresh Mac |

## 8. Risks

| Risk | Mitigation |
|------|------------|
| Vendor hook contracts change | Adapters isolated + fixture tests; `doctor` checks versions |
| Hook timeouts shorter than human response time | Configure hook timeout ≥ approval timeout; fall back to local prompt |
| User at laptop blocked by remote wait | Presence detection; `/home` and `/away` overrides |
| PTY prompt detection false positives | Per-agent prompt patterns, silence threshold, screen snapshot shown to user before deciding |
| Push provider outage | Multiple channels in parallel; local prompt is always the final fallback |
| Phone-call cost/spam | Escalation only after N minutes unanswered; quiet hours |

## 9. Ops

- State: `~/.agentpager/` (`config.toml`, `token`, `agentpager.db`, `tasks/*.log`).
- Run: `agentpager daemon` (Phase 4: `launchd` plist, auto-restart).
- Observability: `agentpager status`, `agentpager log`, SQLite for ad-hoc queries.
