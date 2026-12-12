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
- The new `grok` CLI has its own adapter. See below.

## Grok Build CLI (`grok`) 📄
Source: https://docs.grok.com/build/features/hooks · xai-org/grok-build user guide (10-hooks, 14-headless-mode, 22-permissions)

- User hooks: `~/.grok/hooks/*.json`, Claude-style nesting; `timeout` in seconds (PreToolUse default **5 s**);
  `failClosed: true` makes timeouts, crashes and unreadable output deny.
- stdin: `hook_event_name` ("PreToolUse"), `hookEventName` ("pre_tool_use"), `sessionId, cwd, workspaceRoot, permissionMode`;
  tool events add `toolName` (grok names, e.g. `run_terminal_command`) and `toolInput`; Stop adds `lastAssistantMessage,
  stopHookActive, reason`; Notification adds `notificationType` (`idle_prompt|permission_prompt|task_complete`) and `message`.
- **No PermissionRequest event; no output can grant.** `allow` or exit 0 means "not blocked", `deny` blocks, and `ask` forces the prompt in every mode.
  We therefore gate in `always-approve` mode, which still runs hooks: allow → exit 0; deny → `{"decision":"deny"}`; defer, timeout or daemon down → `{"decision":"ask"}`.
- grok also runs `~/.claude/settings.json` hooks and sets `GROK_HOOK_EVENT`. The Claude hook ignores those calls to avoid double-firing.
- Headless: `grok -p "<prompt>" --cwd DIR --output-format json` → `{text, stopReason, sessionId, total_cost_usd, …}`. Whether every event fires under `-p` is ⚠️.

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
- `opencode run` auto-rejects asks unless `--auto`, so remote tasks start a private `opencode serve` (localhost,
  `OPENCODE_SERVER_PASSWORD` basic auth), `POST /session`, then a blocking `POST /session/{id}/message {parts:[{type:"text",text}]}`
  → `{info:{cost,error?}, parts:[{type:"text",text}, …]}`. Verified against v1.18.35. The plugin inside the server relays permissions.

## Aider 📄
Source: `aider/io.py`

- `--notifications-command` runs via `subprocess.run(cmd, shell=True)` with **no arguments**, whenever aider waits for input after an LLM response. It inherits the TTY, so the hook must not read stdin.
- No remote allow/deny path. Use `agentpager wrap -- aider`.

## Agent Client Protocol (future tier) 📄
Source: https://agentclientprotocol.com

- JSON-RPC over stdio: `initialize` → `session/new {cwd, mcpServers}` → `session/prompt` → `{stopReason}`.
- `session/request_permission {sessionId, toolCall, options:[{optionId,name,kind}]}` → `{"outcome":{"outcome":"selected","optionId":…}}`.
- Launchers: `opencode acp`, `gemini --acp`, `copilot --acp --stdio`, `npx @agentclientprotocol/claude-agent-acp`, `npx @agentclientprotocol/codex-acp`.

## Voice provider: ElevenLabs Agents Platform 📄
Source: https://api.elevenlabs.io/openapi.json · https://elevenlabs.io/docs/eleven-agents/api-reference

- Auth: `xi-api-key` header. Base `https://api.elevenlabs.io`.
- Create agent: `POST /v1/convai/agents/create` → `{agent_id}`. Body fields:
  - `conversation_config.agent.{first_message, language, prompt.{prompt, built_in_tools.end_call}, dynamic_variables.dynamic_variable_placeholders}`
  - `conversation_config.conversation.max_duration_seconds`
  - `platform_settings.data_collection.<field> = {type: string|boolean|integer|number, description}`
  - API-created agents don't get `end_call` by default: `{"type":"system","name":"end_call","description":"","params":{"system_tool_type":"end_call"}}`.
- Update: `PATCH /v1/convai/agents/{id}`. We always send whole subtrees, because deep-merge is ⚠️.
- Every `{{var}}` an agent uses must be supplied at call start, or the call fails. Inbound calls carry no custom variables, so the dispatcher prompt has none: project names are baked in at setup.
- Outbound: `POST /v1/convai/twilio/outbound-call {agent_id, agent_phone_number_id, to_number, conversation_initiation_client_data:{dynamic_variables}, telephony_call_config:{ringing_timeout_secs}}`
  → `{success, message, conversation_id|null, callSid|null}`. A failed call can still return HTTP 200, so check `success`.
- Conversation: `GET /v1/convai/conversations/{id}`.
  - `status` is one of `initiated|in-progress|processing|done|failed`.
  - `analysis.data_collection_results.<field>.value`.
  - `metadata.phone_call.{direction, external_number (caller on inbound), agent_number, call_result}`.
  - Analysis is ready at `done`. The exact delay is ⚠️, roughly tens of seconds.
- List: `GET /v1/convai/conversations?agent_id&call_start_after_unix&page_size` → `{conversations:[{conversation_id, status, direction, user_phone_number, …}], has_more, next_cursor}`.
  Data collection is only included if `data_collection_ids` is passed, so we fetch details per new call.
- Numbers: `POST /v1/convai/phone-numbers {provider:"twilio", phone_number, label, sid, token}` → `{phone_number_id}`.
  Assign an inbound agent with `PATCH /v1/convai/phone-numbers/{id} {agent_id}`. Twilio verified caller IDs are outbound-only.
- Speech-to-text: multipart `POST /v1/speech-to-text` (`model_id=scribe_v3`, `file`) → `{text, language_code, …}`. Accepts OGG/Opus (Telegram voice notes).
- Twilio to India: the call must come from a non-Indian number with India Voice Geo Permissions enabled (errors 13227/21215 otherwise).
