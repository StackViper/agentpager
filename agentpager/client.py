"""Tiny client for the local daemon API (used by hooks and the CLI)."""

from __future__ import annotations

import json
import urllib.error
import urllib.request

from . import config


class DaemonError(RuntimeError):
    pass


class Client:
    def __init__(self, cfg: dict | None = None, token: str | None = None):
        cfg = cfg or config.load()
        d = cfg["daemon"]
        self.base = f"http://{d['host']}:{d['port']}"
        self.token = token or config.token()

    def call(self, method: str, path: str, payload: dict | None = None, timeout: float = 10) -> dict:
        data = json.dumps(payload).encode() if payload is not None else None
        req = urllib.request.Request(
            self.base + path, data=data, method=method,
            headers={"Authorization": f"Bearer {self.token}", "Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as exc:
            try:
                body = json.loads(exc.read() or b"{}")
            except json.JSONDecodeError:
                body = {}
            raise DaemonError(body.get("error") or f"HTTP {exc.code}") from None
        except (urllib.error.URLError, OSError) as exc:
            raise DaemonError(f"daemon not reachable at {self.base} ({exc}). Start it: agentpager daemon") from None
