"""Tiny daily scheduler: run named jobs once a day at HH:MM local time.

The last run date is persisted, so restarting the daemon never re-runs a job the
same day, and a job whose time passed while the daemon was down runs on start
(within the same day).
"""

from __future__ import annotations

import logging
import threading
import time

log = logging.getLogger("agentpager.scheduler")


def due(at: str, last_run_day: str, now: time.struct_time) -> bool:
    if not at:
        return False
    hh, mm = (int(x) for x in at.split(":"))
    today = time.strftime("%Y-%m-%d", now)
    return last_run_day != today and (now.tm_hour, now.tm_min) >= (hh, mm)


class Scheduler:
    def __init__(self, store, interval: float = 30.0, clock=time.localtime):
        self.store = store
        self.interval = interval
        self.clock = clock
        self.jobs: list[tuple[str, str, callable]] = []
        self._stop = threading.Event()

    def daily(self, name: str, at: str, fn) -> None:
        if at:
            self.jobs.append((name, at, fn))

    def tick(self) -> list[str]:
        ran = []
        now = self.clock()
        for name, at, fn in self.jobs:
            if due(at, self.store.get_kv(f"job:{name}") or "", now):
                self.store.set_kv(f"job:{name}", time.strftime("%Y-%m-%d", now))
                try:
                    fn()
                    ran.append(name)
                except Exception:
                    log.exception("scheduled job %s failed", name)
        return ran

    def start(self) -> None:
        if self.jobs:
            threading.Thread(target=self._loop, name="scheduler", daemon=True).start()

    def _loop(self) -> None:
        while True:
            self.tick()
            if self._stop.wait(self.interval):
                return

    def stop(self) -> None:
        self._stop.set()
