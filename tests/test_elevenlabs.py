"""ElevenLabs client against recorded API shapes (no network)."""

import json
import unittest

from agentpager import elevenlabs as el


class FakeHTTP:
    def __init__(self, routes):
        self.routes = routes  # {(method, path_prefix): response_body}
        self.requests = []

    def __call__(self, req, timeout):
        path = req.full_url.replace(el.BASE, "")
        self.requests.append((req.get_method(), path, req.data, dict(req.header_items())))
        for (method, prefix), body in self.routes.items():
            if req.get_method() == method and path.startswith(prefix):
                return _Resp(body)
        raise AssertionError(f"unexpected {req.get_method()} {path}")


class _Resp:
    def __init__(self, body):
        self.body = body if isinstance(body, bytes) else json.dumps(body).encode()

    def __enter__(self):
        return self

    def __exit__(self, *a):
        pass

    def read(self):
        return self.body


def client(routes, **kw):
    http = FakeHTTP(routes)
    return el.ElevenLabs("xi-test", opener=http, **kw), http


class ElevenLabsTest(unittest.TestCase):
    def test_outbound_call_body_and_auth(self):
        api, http = client({("POST", "/v1/convai/twilio/outbound-call"):
                            {"success": True, "message": "ok", "conversation_id": "conv_1", "callSid": "CA1"}},
                           phone_number_id="pn_1", approver_agent_id="ag_1")
        self.assertEqual(api.call_for_approval("+919800000000", {"agent": "claude"}), "conv_1")
        method, path, data, headers = http.requests[0]
        body = json.loads(data)
        self.assertEqual((body["agent_id"], body["agent_phone_number_id"], body["to_number"]),
                         ("ag_1", "pn_1", "+919800000000"))
        self.assertEqual(body["conversation_initiation_client_data"]["dynamic_variables"], {"agent": "claude"})
        self.assertEqual(headers.get("Xi-api-key"), "xi-test")

    def test_failed_call_with_http_200_raises(self):
        api, _ = client({("POST", "/v1/convai/twilio/outbound-call"):
                         {"success": False, "message": "geo permission", "conversation_id": None, "callSid": None}})
        with self.assertRaises(el.ElevenLabsError):
            api.call_for_approval("+91", {})

    def test_outcome_lifecycle(self):
        for status, expected in (("in-progress", None), ("processing", None), ("failed", {})):
            api, _ = client({("GET", "/v1/convai/conversations/c1"): {"status": status, "analysis": None}})
            self.assertEqual(api.outcome("c1"), expected)
        api, _ = client({("GET", "/v1/convai/conversations/c1"): {"status": "done", "analysis": {
            "call_successful": "success",
            "data_collection_results": {"decision": {"data_collection_id": "decision", "value": "allow",
                                                     "rationale": "said yes"}}}}})
        self.assertEqual(api.outcome("c1"), {"decision": "allow"})

    def test_inbound_calls(self):
        api, http = client({
            ("GET", "/v1/convai/conversations?"): {"conversations": [
                {"conversation_id": "c_done", "status": "done", "direction": "inbound"},
                {"conversation_id": "c_busy", "status": "processing", "direction": "inbound"},
                {"conversation_id": "c_seen", "status": "done", "direction": "inbound"}],
                "has_more": False, "next_cursor": None},
            ("GET", "/v1/convai/conversations/c_done"): {"status": "done", "metadata": {"phone_call": {
                "type": "twilio", "direction": "inbound", "external_number": "+919811111111",
                "agent_number": "+14150000000"}}, "analysis": {"data_collection_results": {
                    "pin": {"value": "4821"}, "project": {"value": "app"}, "agent": {"value": ""},
                    "task": {"value": "add a health endpoint"}, "confirmed": {"value": True}}}},
        }, dispatcher_agent_id="ag_d")
        calls = api.finished_inbound_calls(1765500000, skip={"c_seen"})
        self.assertEqual(calls, [{"id": "c_done", "caller": "+919811111111", "pin": "4821", "project": "app",
                                  "agent": "", "task": "add a health endpoint", "confirmed": True}])
        self.assertIn("agent_id=ag_d", http.requests[0][1])
        self.assertIn("call_start_after_unix=1765500000", http.requests[0][1])
        self.assertEqual(len(http.requests), 2)  # skipped and still-processing calls aren't fetched

    def test_agent_body_has_end_call_and_placeholders(self):
        body = el.ElevenLabs.agent_body("a", el.APPROVER_PROMPT, el.APPROVER_FIRST, el.APPROVER_DATA,
                                        {"agent": "Claude", "action": "x", "project": "p"})
        agent = body["conversation_config"]["agent"]
        self.assertEqual(agent["prompt"]["built_in_tools"]["end_call"]["params"]["system_tool_type"], "end_call")
        for var in ("agent", "action", "project"):  # every {{var}} used must have a placeholder
            self.assertIn("{{%s}}" % var, el.APPROVER_PROMPT + el.APPROVER_FIRST)
            self.assertIn(var, agent["dynamic_variables"]["dynamic_variable_placeholders"])
        self.assertEqual(body["platform_settings"]["data_collection"]["decision"]["type"], "string")
        self.assertNotIn("{{", el.DISPATCHER_PROMPT + el.DISPATCHER_FIRST)  # inbound calls carry no variables

    def test_transcribe_multipart(self):
        api, http = client({("POST", "/v1/speech-to-text"): {"text": "add dark mode", "language_code": "en"}})
        self.assertEqual(api.transcribe(b"OggS\x00voice", "voice.ogg"), "add dark mode")
        _, _, data, headers = http.requests[0]
        self.assertIn(b'name="model_id"\r\n\r\nscribe_v3', data)
        self.assertIn(b'filename="voice.ogg"', data)
        self.assertIn(b"OggS\x00voice", data)
        self.assertTrue(headers["Content-type"].startswith("multipart/form-data; boundary="))
