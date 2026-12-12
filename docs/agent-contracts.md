# Agent integration contracts

Pinned on 2026-12-12 from vendor docs and source. Each adapter has fixture tests in
`tests/test_adapters.py`; when a vendor changes a contract, update this file, the fixture,
and the adapter together.

Legend: ✅ verified against a real process · 📄 from primary docs or source · ⚠️ unverified or community-reported

## Claude Code ✅
Source: https://code.claude.com/docs/en/hooks · /headless · /cli-reference

- Config: `~/.claude/settings.json` → `hooks.<Event>[] = {matcher, hooks:[{type:"command", command, timeout}]}`. Default timeout 600 s.
- `PermissionRequest` stdin: `session_id, transcript_path, cwd, permission_mode, hook_event_name, tool_name, tool_input, permission_suggestions?`
  - allow → `{"hookSpecificOutput":{"hookEventName":"PermissionRequest","decision":{"behavior":"allow"}}}`
  - deny → `… "decision":{"behavior":"deny","message":"…","interrupt":false}`
  - no output → normal prompt. Fires in `claude -p` as well (verified end-to-end).
- `Notification`: `message, title?, notification_type` ∈ `permission_prompt, idle_prompt, agent_needs_input, elicitation_dialog, …`. Cannot block.
- `Stop`: `stop_hook_active, last_assistant_message`.
- Headless: `claude -p "<prompt>" --output-format json` → `{result, session_id, total_cost_usd, is_error, …}`.
- Future: Channels (research preview) can inject prompts and relay permissions into a running session.

## Codex CLI 📄
Source: https://learn.chatgpt.com/docs/hooks · /docs/config-file/config-advanced · /docs/non-interactive-mode

- Hooks: `~/.codex/hooks.json`, Claude-style nesting. User hooks must be trusted once via `/hooks`.
- `PermissionRequest` fires only when Codex is about to prompt. Input and output are the same shape as Claude Code's.
- `Stop`: `last_assistant_message, stop_hook_active`.
- `notify` (legacy, config.toml root key): one JSON argv argument, `type:"agent-turn-complete"`, plus `thread-id, turn-id, cwd, input-messages, last-assistant-message`.
- Headless: `codex exec --sandbox workspace-write "<prompt>"` (the default sandbox is read-only). How approvals behave inside `exec` is ⚠️.

## Gemini CLI 📄
Source: https://geminicli.com/docs/hooks/reference

- Hooks in `~/.gemini/settings.json`; `timeout` is in **milliseconds** (default 60000).
- `BeforeTool`: `tool_name, tool_input, …` → stdout `{"decision":"allow"|"deny","reason":…}`; empty stdout means no decision. Fires on *every* matching call, so we match only `run_shell_command|write_file|replace`. Whether `allow` skips Gemini's own confirm dialog is ⚠️.
- `AfterAgent`: `prompt, prompt_response, stop_hook_active`.
- Note: Google moved free and Pro users to Antigravity CLI (`agy`) in June 2026. Its hook compatibility is ⚠️.

## Cursor agent CLI 📄 / ⚠️
Source: https://docs.grok.com/build/agents-window/hooks (Cursor is now Grok Build)

- `~/.cursor/hooks.json`: `{"version":1,"hooks":{"beforeShellExecution":[{"command","timeout"}]}}` (timeout in seconds).
- `beforeShellExecution`: `command, cwd`. `beforeMCPExecution`: `tool_name, tool_input, mcp_server_name`.
- Output `{"permission":"allow"|"deny"|"ask","user_message","agent_message"}`. **Empty or invalid JSON blocks**, so "no decision" is rendered as `"ask"`.
- `stop`: `status`. ⚠️ Community reports say the legacy CLI does not fire `stop`.
- The new `grok` CLI uses Claude-style camelCase hooks in `~/.grok/hooks/*.json`. Not supported yet.

## GitHub Copilot CLI 📄
Source: https://docs.github.com/en/copilot/reference/copilot-cli-reference/cli-hooks-reference

- `~/.copilot/hooks/*.json`: `{"version":1,"hooks":{"<event>":[{"type":"command","bash","timeoutSec"}]}}`.
- We use `permissionRequest` → `{"behavior":"allow"|"deny","message"}`, not `preToolUse`, because a **timed-out preToolUse lets the call proceed**.
- `agentStop`: `transcriptPath, stopReason`. `notification`: `message, title?, notification_type`.
- camelCase event names give camelCase payload fields; PascalCase gives snake_case. The adapter accepts both.

## OpenCode 📄 (source v1.18–1.19)
Source: https://opencode.ai/v1/docs/plugins, `packages/opencode/src/permission/index.ts`

- The typed `permission.ask` plugin hook is **declared but never triggered**. Instead we listen for the `permission.asked` event (`{id, sessionID, permission, patterns[], metadata}`) and reply via `client.postSessionIdPermissionsPermissionId` or `POST /permission/:id/reply {reply:"once"|"always"|"reject"}`.
- Done: `session.status` with `status.type == "idle"`. (`session.idle` is deprecated.)
- `opencode run` auto-rejects asks unless `--auto`. For remote approval of headless runs, use `opencode serve` (planned).

## Aider 📄
Source: `aider/io.py`

- `--notifications-command` runs via `subprocess.run(cmd, shell=True)` with **no arguments**, whenever aider waits for input after an LLM response. It inherits the TTY, so the hook must not read stdin.
- No remote allow/deny path. Use `agentpager wrap -- aider`.

## Agent Client Protocol (future tier) 📄
Source: https://agentclientprotocol.com

- JSON-RPC over stdio: `initialize` → `session/new {cwd, mcpServers}` → `session/prompt` → `{stopReason}`.
- `session/request_permission {sessionId, toolCall, options:[{optionId,name,kind}]}` → `{"outcome":{"outcome":"selected","optionId":…}}`.
- Launchers: `opencode acp`, `gemini --acp`, `copilot --acp --stdio`, `npx @agentclientprotocol/claude-agent-acp`, `npx @agentclientprotocol/codex-acp`.
