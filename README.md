# agentpager

**Your coding agents keep working while you're away. When one needs you, your phone buzzes,
and if you ignore it, it rings.** Approve or deny from the notification or the call, get a
summary when it's done, and hand it the next task by text, voice note or phone call. Works with
Claude Code, Codex, Gemini CLI, Cursor, Grok Build, Copilot CLI, OpenCode, Aider, and any other
terminal agent.

```
 agent needs permission ──▶ agentpager ──▶ 📱 "Claude wants to run: npm install"  [Allow] [Deny]
 agent finishes         ──▶ agentpager ──▶ 📱 "✅ Claude finished · my-app — All 42 tests pass"
 you, from the bus      ──▶ /run my-app add a /health endpoint ──▶ agent starts on your laptop
 nobody answered (2 min)──▶ agentpager ──▶ ☎️  "Claude needs your permission to … Allow or deny?"
```

- **One pager for every agent.** Native hooks where the agent supports them, a PTY wrapper for everything else.
- **Safe by default.** Failures fall back to the normal terminal prompt, never to "allow". Catastrophic commands are hard-denied. Nothing listens on a public port.
- **Knows when you're there.** At the laptop, prompts stay local; walk away, they go to your phone.
- **Zero dependencies.** Python 3.11+ standard library only.

> Status: v0.3. Claude Code, the PTY wrapper and the OpenCode server driver are verified
> end-to-end against real processes. The other adapters and the ElevenLabs client are built
> against each vendor's published contracts and covered by fixture tests. See [PLAN.md](PLAN.md)
> for the design and [docs/agent-contracts.md](docs/agent-contracts.md) for what's verified.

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
| Grok Build CLI | `agentpager install grok` → `~/.grok/hooks/agentpager.json` | ✅ in always-approve mode² | ✅ | ✅ `grok -p` |
| Copilot CLI | `agentpager install copilot` → `~/.copilot/hooks/agentpager.json` | ✅ | ✅ | ✅ `copilot -p` |
| OpenCode | `agentpager install opencode` → generated plugin | ✅ | ✅ | ✅ private `opencode serve`¹ |
| Aider | `agentpager install aider` → `--notifications-command` | via `wrap` | ✅ | ✅ `aider --message` |
| **Anything else** | `agentpager wrap -- <command>` | ✅ y/n and numbered menus | ✅ | — |

¹ `opencode run` auto-rejects permission prompts, so remote tasks drive a private, password-protected
`opencode serve` instead and the plugin routes its prompts to your phone.
² Grok hooks can block but not grant. Set `[ui] permission_mode = "always-approve"` in `~/.grok/config.toml`
and agentpager becomes the gate: phone decides when you're away, grok's own prompt appears when you're
at the laptop or anything fails, and a crashed hook denies (`failClosed`).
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

## Smarter approvals

Every approval that reaches your phone looks like this:

```
🔴 claude wants to use Bash · my-app
Runs `git push --force origin main` · 🔴 high risk: force-pushes and can overwrite remote history
📝 src/api.ts +12 −3
[✅ Allow] [⛔ Deny]
[♾️ Always allow `npm test` … in my-app]       ← only offered for low/medium risk
[📄 View diff] [👀 What led here]
[↩️ I'll answer at the laptop]
```

- **Risk check:** every request is rated 🟢/🟡/🔴 with a one-line explanation. Offline heuristics
  are always on; add `[risk] anthropic_api_key` and Claude Haiku writes the summary. The model can
  raise a risk level but never lower it. Set `auto_allow_low = true` and 🟢 requests stop pinging
  you while you're away.
- **Always allow:** one tap remembers the narrowest sensible rule (program + subcommand, scoped to
  agent and project). Risky programs are remembered only as the exact command. Commands that chain
  or redirect (`&&`, `|`, `;`, `$(…)`) never match a rule, and hard-deny policy always wins.
  After you've allowed something twice, the message tells you. Manage rules with `/rules` or
  `agentpager rules`.
- **View diff:** the agent's proposed edit is applied to the current file in memory, so you see a
  real diff with context. It also covers patches and what `git commit` / `git push` would include.
- **👀 What led here / `/peek`:** the session's recent activity, read from the agent's own transcript
  (Claude Code, Codex) or the wrapped terminal screen.

## Night shift and the morning report

```
/queue my-app add pagination to /users      → 🌙 Queue it
/queue                                       → ⏳ 3 waiting · ▶️ Run now
… 01:00: queued tasks run one after another, approvals still reach you (or your rules) …
🌙 Night shift done: 3/3 succeeded in 42 min
… 09:00 …
☀️ Morning report: 🚀 Tasks 3 done · $1.20 · 🔐 Approvals 7 — 2 by you · 4 by your rules · 1 auto
                   💾 Code: my-app 3 commits +240 −31
```

`/run` also gets a 🌙 **Tonight** button. Times are set in `[nightshift] start_at` and `[digest] at`.

## Telegram commands

```
/status              what's running, what's waiting on you
/pending             re-send open approvals
/run <project> [@agent] <task>     start a task (asks you to confirm)
<plain text>         /run in your default project
/tasks · /cancel <id>
/peek [n]            what an agent is doing right now
/queue [project task]              night-shift queue · /queue run|stop|clear|rm <id>
/report              the morning report, now
/rules               your always-allow rules (with remove buttons)
/sessions · /say [id] <text>       type into a wrapped agent
/projects            allow-listed projects
/away · /home · /auto              where approvals go
🎙️ voice note          transcribed, then same as typing it
```

## Phone calls

If an approval sits unanswered on your phone for `escalate_after` seconds (default 2 min), agentpager
**calls you**: *"Hi, it's agentpager. Claude needs your permission to use Bash: npm publish, in my-app.
Allow or deny?"* Say "allow" or "deny" and the agent continues. You can also **call your number** and
dictate a task: the voice agent asks for your PIN, the project and the task, reads it back, and starts it.

Calls run on the [ElevenLabs Agents Platform](https://elevenlabs.io/agents) with a Twilio number. agentpager
reads each call's structured outcome back over the API after it ends, so it still needs no webhook,
tunnel or open port.

```bash
# 1. Buy a Twilio number and import it in ElevenLabs (Agents → Phone numbers), or pass --twilio-* below
# 2. Create the two voice agents and save everything to the config:
export ELEVENLABS_API_KEY=...            # keeps the key out of shell history
agentpager setup voice --to +9198XXXXXXXX --pin 4821
agentpager test --call                   # rings you; say "allow" or "deny"
```

Guard rails: calls are escalation-only, never for things you've already answered, with quiet hours
(`23:00-07:00` by default) and a cap of 6 calls an hour. A phoned-in task starts only if the caller ID
is allow-listed, the PIN matches, the project is allow-listed, and you confirmed the read-back. You then get
a push with `/cancel <id>`. Project *names* (not paths) are sent to ElevenLabs so the voice agent can
recognise them.

Costs: ElevenLabs agent minutes (about $0.08/min after included minutes) plus Twilio telephony. For calls
to India, Twilio requires a non-Indian number with India Voice Geo Permissions enabled.

### Voice notes

With `[elevenlabs] api_key` set, send the Telegram bot a voice note such as *"in my-app, add dark mode"*.
It's transcribed (Scribe), shown back to you, and goes through the same confirm-before-run tap.

## Configuration

`~/.agentpager/config.toml` (created by `agentpager init`):

```toml
[daemon]
approval_timeout = 300   # seconds to wait for your answer
on_timeout = "defer"     # "defer" → normal terminal prompt, or "deny". Never "allow".
escalate_after = 120     # seconds before an unanswered approval becomes a phone call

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

[risk]
anthropic_api_key = ""   # optional: plain-English summaries by Claude Haiku
auto_allow_low = false   # when away, let 🟢 low-risk requests through without asking

[nightshift]
start_at = "01:00"       # run the queue daily at this time ("" = only /queue run)

[digest]
at = "09:00"             # morning report ("" = off)
send_empty = false
```

## Security model

- The daemon binds `127.0.0.1` and requires a 256-bit bearer token (`~/.agentpager/token`, mode 0600).
- Telegram obeys only allow-listed numeric user IDs and drops message backlog on restart, so a stale `/run` never fires.
- ntfy action buttons carry an HMAC that binds the decision to the request. ntfy can approve but can **not** start tasks. Topics are random, but anyone who learns them can read them; use Telegram or a self-hosted ntfy with auth if that matters.
- Remote tasks: allow-listed projects only, a confirm tap, concurrency and time limits, and no permission-bypass flags, ever.
- Tool input is truncated and obvious secrets (API keys, tokens, JWTs, `password=`) are masked before anything leaves the machine.
- Every event and decision is recorded in `~/.agentpager/agentpager.db` (`agentpager log`).

## Run at login

```bash
agentpager service install    # launchd on macOS, systemd --user on Linux; restarts on crash
agentpager service status
```

The service captures your current `PATH` so remote tasks can find `claude`, `codex`, … The daemon also
holds a `caffeinate` assertion (`[daemon] keep_awake = true`) so the Mac doesn't idle-sleep. Closing the
lid still sleeps a MacBook unless it's on power with an external display, so leave it open.

## Development

```bash
python3 -m unittest discover -s tests -t .   # 106 tests, ~10s, no network
```

Layout: `agentpager/broker.py` (decisions and invariants), `daemon.py` (local API),
`adapters/` (one file per agent), `channels/` (ntfy, Telegram, voice, console), `elevenlabs.py`
(calls and speech-to-text), `runners.py` (remote tasks), `wrap.py` (PTY tier), `service.py`
(launchd/systemd), `hook.py` (the process agents invoke).

## Roadmap

- Agent Client Protocol (ACP) client tier: drive any ACP agent with structured permission requests.
- macOS menu-bar status item and a single-binary build.
- Claude Code Channels (research preview): inject prompts into an already-running session.
