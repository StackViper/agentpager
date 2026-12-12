"""`agentpager hook <agent> [event] [json]` — the process every agent's hook runs.

Golden rule: this must never break the agent. Any failure (bad JSON, daemon down,
timeout, bug) ⇒ render "no decision" and exit 0, so the agent behaves exactly as if
agentpager were not installed.
"""

from __future__ import annotations

import json
import logging
import os
import sys

from . import config
from .adapters import get_adapter
from .adapters.base import Output
from .client import Client
from .models import Kind, Verdict

log = logging.getLogger("agentpager.hook")


def _payload(adapter, args: list[str], stdin) -> tuple[str, dict]:
    hook, raw = "", ""
    for a in args:
        if a.lstrip().startswith("{"):
            raw = a  # e.g. Codex passes the JSON payload as the last argv element
        else:
            hook = a
    if not raw and adapter.reads_stdin and stdin is not None and not stdin.isatty():
        raw = stdin.read()
    return hook, (json.loads(raw) if raw.strip() else {})


def run(agent: str, args: list[str], stdin=None, client: Client | None = None) -> Output:
    if agent == "claude" and "GROK_HOOK_EVENT" in os.environ:
        return Output()  # grok also runs ~/.claude hooks; its own agentpager hooks handle it
    try:
        adapter = get_adapter(agent)
        hook, payload = _payload(adapter, args, stdin)
        parsed = adapter.parse(hook, payload)
    except Exception:
        log.debug("hook: could not parse input", exc_info=True)
        return Output()
    if parsed.event is None:
        return adapter.render(hook, payload, None)

    task_id = os.environ.get("AGENTPAGER_TASK_ID", "")
    if task_id and parsed.event.kind in (Kind.DONE, Kind.IDLE) and not parsed.needs_decision:
        return Output()  # the task runner reports completion of remote tasks itself

    verdict: Verdict | None = None
    try:
        cfg = config.load()
        client = client or Client(cfg)
        if parsed.needs_decision:
            wait = float(cfg["daemon"]["approval_timeout"])
            r = client.call("POST", "/v1/approvals",
                            {"event": parsed.event.to_dict(), "wait": wait, "force_remote": bool(task_id)},
                            timeout=wait + 30)
            verdict = Verdict.from_dict(r)
        else:
            client.call("POST", "/v1/events", {"event": parsed.event.to_dict()}, timeout=5)
    except Exception:
        log.debug("hook: daemon call failed", exc_info=True)
        verdict = None
    try:
        return adapter.render(hook, payload, verdict)
    except Exception:
        log.debug("hook: render failed", exc_info=True)
        return Output()


def main(agent: str, args: list[str]) -> int:
    out = run(agent, args, sys.stdin)
    if out.stdout:
        sys.stdout.write(out.stdout)
        sys.stdout.flush()
    return out.exit_code
