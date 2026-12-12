# agentpager

**Your coding agents keep working while you're away. When one needs you, your phone buzzes.**
Approve or deny from the notification, get a summary when it's done, and hand it the next
task — for Claude Code, Codex, Gemini CLI, Cursor, Copilot CLI, OpenCode, Aider, and any
other terminal agent.

```
 agent needs permission ──▶ agentpager ──▶ 📱 "Claude wants to run: npm install"  [Allow] [Deny]
 agent finishes         ──▶ agentpager ──▶ 📱 "✅ Claude finished · my-app — All 42 tests pass"
 you, from the bus      ──▶ /run my-app add a /health endpoint ──▶ agent starts on your laptop
```

- **One pager for every agent.** Native hooks where the agent supports them, a PTY wrapper for everything else.
- **Safe by default.** Failures fall back to the normal terminal prompt, never to "allow". Catastrophic commands are hard-denied. Nothing listens on a public port.
- **Knows when you're there.** At the laptop, prompts stay local; walk away, they go to your phone.
- **Zero dependencies.** Python 3.11+ standard library only.

> Status: early (v0.1). Claude Code and the PTY wrapper are verified end-to-end against real
> processes; other adapters are built against each vendor's published hook contract and covered
> by fixture tests. See [PLAN.md](PLAN.md) for the design and roadmap.

## Quick start

```bash
git clone https://github.com/StackViper/agentpager && cd agentpager
uv tool install -e .          # or: pipx install -e .   (or run ./bin/agentpager directly)

agentpager init               # creates ~/.agentpager (config, API token, random ntfy topics)
agentpager install claude     # shows the diff to ~/.claude/settings.json
agentpager install claude --yes
agentpager daemon             # keep this running (tmux, or a launchd agent)
```

Then connect your phone, using either or both of these:

| Channel | Setup | What you get |
|---|---|---|
| **ntfy** (fastest) | Install the [ntfy app](https://ntfy.sh), subscribe to the topic `agentpager init` printed, set `[channels.ntfy] enabled = true` | Push notifications with **Allow / Deny** buttons |
| **Telegram** (recommended) | Create a bot with [@BotFather](https://t.me/BotFather), then `agentpager setup telegram --token <token>` | Two-way chat: approvals, `/status`, `/run`, `/say`, presence control |

Run `agentpager test` to send a test notification, and `agentpager doctor` to check everything.

## Agent support

| Agent | How | Approve remotely | Done / waiting | Remote `/run` |
|---|---|:-:|:-:|:-:|
| Claude Code | `agentpager install claude` → hooks `PermissionRequest`, `Stop`, `Notification` | ✅ | ✅ | ✅ `claude -p` |
| Codex CLI | `agentpager install codex` → `~/.codex/hooks.json` (trust once via `/hooks`) | ✅ | ✅ | ✅ `codex exec` |
| Gemini CLI | `agentpager install gemini` → `BeforeTool`, `AfterAgent` | ✅ | ✅ | ✅ `gemini -p` |
| Cursor agent CLI | `agentpager install cursor` → `~/.cursor/hooks.json` | ✅ shell + MCP | ⚠️ CLI may not fire `stop` | ✅ `cursor-agent -p` |
| Copilot CLI | `agentpager install copilot` → `~/.copilot/hooks/agentpager.json` | ✅ | ✅ | ✅ `copilot -p` |
| OpenCode | `agentpager install opencode` → generated plugin | ✅ | ✅ | ✅ `opencode run`¹ |
| Aider | `agentpager install aider` → `--notifications-command` | via `wrap` | ✅ | ✅ `aider --message` |
| **Anything else** | `agentpager wrap -- <command>` | ✅ y/n and numbered menus | ✅ | — |

¹ `opencode run` auto-rejects permission prompts; tools run only within OpenCode's own allow rules.
Exact per-agent contracts and sources: [docs/agent-contracts.md](docs/agent-contracts.md).

`install` is always a dry run first: it shows a diff, keeps a timestamped backup, is idempotent,
and never touches hooks it didn't create. `agentpager uninstall <agent> --yes` removes them.

### Any agent: the PTY wrapper

```bash
agentpager wrap --name api -- aider
agentpager wrap -- codex
```

The wrapper is transparent at the keyboard. When the agent goes quiet on a `(y/n)` or
`1. Yes / 2. No` prompt, your phone gets the question; your answer is typed back **only if
the screen hasn't changed and you haven't typed locally since**. From Telegram, `/say <text>`
types into a wrapped session.

## Telegram commands

```
/status              what's running, what's waiting on you
/pending             re-send open approvals
/run <project> [@agent] <task>     start a task (asks you to confirm)
<plain text>         /run in your default project
/tasks · /cancel <id>
/sessions · /say [id] <text>       type into a wrapped agent
/projects            allow-listed projects
/away · /home · /auto              where approvals go
```

## Configuration

`~/.agentpager/config.toml` (created by `agentpager init`):

```toml
[daemon]
approval_timeout = 300   # seconds to wait for your answer
on_timeout = "defer"     # "defer" → normal terminal prompt, or "deny". Never "allow".
escalate_after = 120     # seconds before escalation channels (voice, Phase 3) fire

[presence]
mode = "auto"            # auto (macOS idle time) | away | present
idle_threshold = 120

[policy]
auto_allow_tools = []    # e.g. ["Read", "Grep"]
deny_patterns = [...]    # regexes hard-denied before anyone is asked (rm -rf /, force push, mkfs, …)

[projects]               # the ONLY directories remote tasks may run in
my-app = "~/code/my-app"

[tasks]
default_agent = "claude"
max_concurrent = 2
timeout = 3600
```

## Security model

- The daemon binds `127.0.0.1` and requires a 256-bit bearer token (`~/.agentpager/token`, mode 0600).
- Telegram obeys only allow-listed numeric user IDs and drops message backlog on restart, so a stale `/run` never fires.
- ntfy action buttons carry an HMAC that binds the decision to the request. ntfy can approve but can **not** start tasks. Topics are random, but anyone who learns them can read them; use Telegram or a self-hosted ntfy with auth if that matters.
- Remote tasks: allow-listed projects only, a confirm tap, concurrency and time limits, and no permission-bypass flags, ever.
- Tool input is truncated and obvious secrets (API keys, tokens, JWTs, `password=`) are masked before anything leaves the machine.
- Every event and decision is recorded in `~/.agentpager/agentpager.db` (`agentpager log`).

## Keeping the laptop awake

macOS sleeps when the lid closes. Leave it open and on power, and run `caffeinate -dims` alongside the daemon.

## Development

```bash
python3 -m unittest discover -s tests -t .   # 43 tests, ~4s, no network
```

Layout: `agentpager/broker.py` (decisions and invariants), `daemon.py` (local API),
`adapters/` (one file per agent), `channels/` (ntfy, Telegram, console), `runners.py`
(remote tasks), `wrap.py` (PTY tier), `hook.py` (the process agents invoke).

## Roadmap

- **Phase 3: voice.** Unanswered approvals escalate to a phone call (Twilio + ElevenLabs), with a spoken "yes" resolving them.
- **Phase 4.** launchd service, menu-bar status, voice-note tasks, Agent Client Protocol (ACP) client tier, single-binary build.
