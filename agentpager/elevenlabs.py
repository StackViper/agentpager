"""Minimal ElevenLabs Agents Platform client (stdlib only).

Used for: outbound approval calls, inbound phoned-in tasks, and speech-to-text for
Telegram voice notes. Calls go through a Twilio number imported into ElevenLabs.
Outcomes are read back from the conversation's data-collection analysis, so the
daemon never needs a public webhook.
"""

from __future__ import annotations

import json
import secrets
import urllib.error
import urllib.parse
import urllib.request

BASE = "https://api.elevenlabs.io"

APPROVER_PROMPT = """You are agentpager, a phone assistant for a software developer. A coding agent on their \
laptop is blocked waiting for their permission. You do not run anything yourself.

The request: {{agent}} wants to {{action}} (project: {{project}}).

Ask whether to allow or deny it. If they clearly approve (yes, allow, go ahead), say "Allowed." and end the call. \
If they clearly refuse (no, deny, stop), say "Denied." and end the call. If the answer is unclear, ask once more; \
if it is still unclear, say "I'll leave it for you at the laptop." and end the call. If they ask what the command \
does, repeat the request; do not guess beyond it. Keep every reply to one short sentence."""

APPROVER_FIRST = "Hi, it's agentpager. {{agent}} needs your permission to {{action}}, in {{project}}. Allow or deny?"

DISPATCHER_PROMPT = """You are agentpager, a phone dispatcher that takes coding tasks for a developer and hands \
them to coding agents on their laptop. You never do the work yourself and never claim a task is finished.

1. Ask for their PIN. Do not reveal or hint at it.
2. Ask which project. Known projects: {projects}.
3. Ask what the task is. Let them speak freely; ask one clarifying question at most.
4. Optionally ask which agent (one of: {agents}); default is {default_agent}.
5. Read the task back in one sentence and ask them to confirm.
6. After they confirm, say "Starting it now; you'll get a message when it's done." and end the call.
If they cancel, say goodbye and end the call. Keep replies short."""

DISPATCHER_FIRST = "agentpager here. What's your PIN?"

APPROVER_DATA = {
    "decision": {"type": "string", "description":
                 "The caller's final answer: exactly 'allow' if they approved, 'deny' if they refused, "
                 "otherwise 'unclear'."},
}
DISPATCHER_DATA = {
    "pin": {"type": "string", "description": "The PIN the caller said, digits only."},
    "project": {"type": "string", "description": "The project name the caller chose, exactly as listed."},
    "agent": {"type": "string", "description": "The coding agent the caller chose, lowercase, or empty."},
    "task": {"type": "string", "description":
             "The task in the caller's words, cleaned into one clear instruction for a coding agent."},
    "confirmed": {"type": "boolean", "description": "True only if the caller explicitly confirmed the read-back."},
}


class ElevenLabsError(RuntimeError):
    pass


class ElevenLabs:
    supports_inbound = False

    def __init__(self, api_key: str, phone_number_id: str = "", approver_agent_id: str = "",
                 dispatcher_agent_id: str = "", opener=urllib.request.urlopen):
        if not api_key:
            raise ValueError("ElevenLabs api_key is not set ([elevenlabs] api_key)")
        self.api_key = api_key
        self.phone_number_id = phone_number_id
        self.approver_agent_id = approver_agent_id
        self.dispatcher_agent_id = dispatcher_agent_id
        self.supports_inbound = bool(dispatcher_agent_id)
        self._open = opener

    # --- HTTP ----------------------------------------------------------------------

    def _req(self, method: str, path: str, body: dict | None = None, timeout: float = 30,
             raw: bytes | None = None, content_type: str = "application/json"):
        data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
        req = urllib.request.Request(BASE + path, data=data, method=method,
                                     headers={"xi-api-key": self.api_key, "Content-Type": content_type})
        try:
            with self._open(req, timeout=timeout) as r:
                text = r.read()
        except urllib.error.HTTPError as exc:
            detail = exc.read()[:500].decode(errors="replace")
            raise ElevenLabsError(f"{method} {path}: HTTP {exc.code} {detail}") from None
        return json.loads(text) if text else {}

    # --- agents and numbers (used by `agentpager setup voice`) ------------------------

    @staticmethod
    def agent_body(name: str, prompt: str, first_message: str, data_collection: dict,
                   placeholders: dict | None = None, voice_id: str = "", max_seconds: int = 240) -> dict:
        end_call = {"type": "system", "name": "end_call", "description": "",
                    "params": {"system_tool_type": "end_call"}}  # API-created agents don't get it by default
        agent: dict = {
            "first_message": first_message,
            "language": "en",
            "prompt": {"prompt": prompt, "built_in_tools": {"end_call": end_call}},
        }
        if placeholders:  # every {{var}} must be declared and then supplied at call start
            agent["dynamic_variables"] = {"dynamic_variable_placeholders": placeholders}
        conv: dict = {"agent": agent, "conversation": {"max_duration_seconds": max_seconds}}
        if voice_id:
            conv["tts"] = {"voice_id": voice_id}
        return {"name": name, "conversation_config": conv, "platform_settings": {"data_collection": data_collection}}

    def create_agent(self, body: dict) -> str:
        return self._req("POST", "/v1/convai/agents/create", body)["agent_id"]

    def update_agent(self, agent_id: str, body: dict) -> None:
        self._req("PATCH", f"/v1/convai/agents/{agent_id}", body)

    def list_phone_numbers(self) -> list[dict]:
        r = self._req("GET", "/v1/convai/phone-numbers")
        return r if isinstance(r, list) else r.get("phone_numbers", [])

    def import_twilio_number(self, number: str, sid: str, token: str, label: str = "agentpager") -> str:
        r = self._req("POST", "/v1/convai/phone-numbers",
                      {"provider": "twilio", "phone_number": number, "label": label, "sid": sid, "token": token})
        return r["phone_number_id"]

    def assign_inbound_agent(self, phone_number_id: str, agent_id: str) -> None:
        self._req("PATCH", f"/v1/convai/phone-numbers/{phone_number_id}", {"agent_id": agent_id})

    # --- calls ------------------------------------------------------------------------

    def call_for_approval(self, to_number: str, variables: dict) -> str:
        r = self._req("POST", "/v1/convai/twilio/outbound-call", {
            "agent_id": self.approver_agent_id,
            "agent_phone_number_id": self.phone_number_id,
            "to_number": to_number,
            "conversation_initiation_client_data": {"dynamic_variables": variables},
            "telephony_call_config": {"ringing_timeout_secs": 45},
        })
        if not r.get("success", True) or not r.get("conversation_id"):
            raise ElevenLabsError(f"outbound call failed: {r.get('message') or r}")
        return r["conversation_id"]

    def conversation(self, conversation_id: str) -> dict:
        return self._req("GET", f"/v1/convai/conversations/{urllib.parse.quote(conversation_id)}")

    @staticmethod
    def collected(conv: dict) -> dict:
        results = (conv.get("analysis") or {}).get("data_collection_results") or {}
        return {k: (v or {}).get("value") for k, v in results.items()}

    def outcome(self, conversation_id: str) -> dict | None:
        """Collected data once the call is over and analysed; None while still running."""
        conv = self.conversation(conversation_id)
        status = conv.get("status")
        if status == "failed":
            return {}
        if status != "done":
            return None
        return self.collected(conv)

    def finished_inbound_calls(self, since_unix: int, skip: set | frozenset = frozenset()) -> list[dict]:
        """Analysed inbound calls to the dispatcher since `since_unix` (status "processing"
        means analysis is still running; those show up on a later poll)."""
        q = urllib.parse.urlencode({"agent_id": self.dispatcher_agent_id, "call_start_after_unix": since_unix,
                                    "page_size": 30})
        listed = self._req("GET", f"/v1/convai/conversations?{q}").get("conversations", [])
        out = []
        for c in listed:
            if c.get("status") != "done" or c["conversation_id"] in skip:
                continue
            if c.get("direction") not in (None, "inbound"):
                continue
            conv = self.conversation(c["conversation_id"])
            phone = ((conv.get("metadata") or {}).get("phone_call") or {})
            if phone.get("direction", "inbound") != "inbound":
                continue
            data = self.collected(conv)
            caller = phone.get("external_number") or c.get("user_phone_number") or ""
            out.append({"id": c["conversation_id"], "caller": caller,
                        "pin": data.get("pin") or "", "project": data.get("project") or "",
                        "agent": data.get("agent") or "", "task": data.get("task") or "",
                        "confirmed": data.get("confirmed") in (True, "true", "True", "yes")})
        return out

    # --- speech to text ---------------------------------------------------------------

    def transcribe(self, audio: bytes, filename: str = "audio.ogg", model_id: str = "scribe_v3") -> str:
        boundary = "agentpager" + secrets.token_hex(8)
        parts = [
            f'--{boundary}\r\nContent-Disposition: form-data; name="model_id"\r\n\r\n{model_id}\r\n'.encode(),
            (f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{filename}"\r\n'
             f"Content-Type: application/octet-stream\r\n\r\n").encode() + audio + b"\r\n",
            f"--{boundary}--\r\n".encode(),
        ]
        r = self._req("POST", "/v1/speech-to-text", raw=b"".join(parts), timeout=120,
                      content_type=f"multipart/form-data; boundary={boundary}")
        return r.get("text", "")
