"""Registry of live wrapped sessions (`agentpager wrap`) and their remote inboxes."""

from __future__ import annotations

import queue
import threading
import time

from .models import new_id


class Sessions:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._s: dict[str, dict] = {}
        self._inbox: dict[str, queue.Queue] = {}
        self._screens: dict[str, str] = {}

    def register(self, name: str, agent: str, cwd: str, pid: int = 0) -> str:
        sid = new_id()[:6]
        with self._lock:
            self._s[sid] = {"id": sid, "name": name, "agent": agent, "cwd": cwd, "pid": pid, "started": time.time()}
            self._inbox[sid] = queue.Queue()
        return sid

    def close(self, sid: str) -> None:
        with self._lock:
            self._s.pop(sid, None)
            self._inbox.pop(sid, None)
            self._screens.pop(sid, None)

    def list(self) -> list[dict]:
        with self._lock:
            return list(self._s.values())

    def set_screen(self, sid: str, text: str) -> bool:
        with self._lock:
            if sid not in self._s:
                return False
            self._s[sid]["screen_ts"] = time.time()
            self._screens[sid] = text[-8000:]
            return True

    def screen(self, sid: str) -> str:
        with self._lock:
            return self._screens.get(sid, "")

    def say(self, sid: str, text: str) -> bool:
        with self._lock:
            q = self._inbox.get(sid)
        if q is None:
            return False
        q.put(text)
        return True

    def drain(self, sid: str, wait: float) -> list[str] | None:
        with self._lock:
            q = self._inbox.get(sid)
        if q is None:
            return None
        out = []
        try:
            out.append(q.get(timeout=wait))
            while True:
                out.append(q.get_nowait())
        except queue.Empty:
            pass
        return out
