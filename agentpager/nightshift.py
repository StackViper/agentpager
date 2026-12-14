"""Night shift: queue tasks during the day, run them one after another later.

Items are validated when queued (allow-listed project, known agent) and persisted,
so the queue survives restarts. The run starts at `[nightshift] start_at` or on
demand, executes items sequentially through the normal task runner (same limits,
same approvals routed to your phone, rules and low-risk auto-allow apply), and
sends one summary when the queue is empty.
"""

from __future__ import annotations

import logging
import threading
import time

from .models import Event, Kind, new_id

log = logging.getLogger("agentpager.nightshift")


class NightShift:
    def __init__(self, broker, store, runner, default_agent: str = "claude", task_wait: float | None = None):
        self.broker = broker
        self.store = store
        self.runner = runner
        self.default_agent = default_agent
        self.task_wait = task_wait  # None → runner timeout + slack
        self._lock = threading.Lock()
        self._running = False
        self._stop_after_current = False
        self._done: dict[str, threading.Event] = {}
        runner.listeners.append(self._on_task_finished)
        for item in self.store.load_queue():  # a restart interrupted these
            if item["status"] == "running":
                item.update(status="failed", note="daemon restarted mid-task")
                self.store.save_queue_item(item)

    # --- queue management ---------------------------------------------------------

    def add(self, project: str, prompt: str, agent: str = "", by: str = "") -> dict:
        agent = agent or self.default_agent
        if project not in self.runner.projects:
            raise ValueError(f"project '{project}' is not allow-listed")
        self.runner.argv(agent, prompt)  # raises if the agent is unknown or not installed
        if not prompt.strip():
            raise ValueError("empty task")
        item = {"id": new_id()[:6], "created": time.time(), "agent": agent, "project": project,
                "prompt": prompt.strip(), "status": "queued", "by": by, "task_id": "", "note": ""}
        self.store.save_queue_item(item)
        return item

    def list(self, include_finished: bool = True) -> list[dict]:
        items = self.store.load_queue()
        return items if include_finished else [i for i in items if i["status"] in ("queued", "running")]

    def remove(self, item_id: str) -> bool:
        item = next((i for i in self.store.load_queue() if i["id"] == item_id), None)
        if not item or item["status"] == "running":
            return False
        self.store.delete_queue_item(item_id)
        return True

    def clear(self) -> int:
        """Drop queued and finished items (a running item keeps running)."""
        n = 0
        for i in self.store.load_queue():
            if i["status"] != "running":
                self.store.delete_queue_item(i["id"])
                n += 1
        return n

    @property
    def running(self) -> bool:
        return self._running

    # --- execution ----------------------------------------------------------------

    def start(self, by: str = "schedule") -> bool:
        with self._lock:
            if self._running or not self.list(include_finished=False):
                return False
            self._running, self._stop_after_current = True, False
        threading.Thread(target=self._run, args=(by,), name="nightshift", daemon=True).start()
        return True

    def stop(self) -> None:
        self._stop_after_current = True

    def _on_task_finished(self, task) -> None:
        with self._lock:
            ev = self._done.get(task.id)
        if ev:
            ev.set()

    def _run(self, by: str) -> None:
        started = time.time()
        log.info("night shift started (%s)", by)
        ran: list[dict] = []
        try:
            while not self._stop_after_current:
                item = next((i for i in self.store.load_queue() if i["status"] == "queued"), None)
                if item is None:
                    break
                ran.append(self._run_one(item))
        finally:
            self._running = False
        if ran:
            self.broker.publish(self._summary(ran, started), force=True)

    def _run_one(self, item: dict) -> dict:
        done = threading.Event()
        while True:
            try:
                task = self.runner.submit(item["agent"], item["project"], item["prompt"], requested_by="nightshift")
                break
            except ValueError as exc:
                if "already running" in str(exc):  # wait for a free slot
                    time.sleep(5)
                    continue
                item.update(status="failed", note=str(exc))
                self.store.save_queue_item(item)
                return item
        with self._lock:
            self._done[task.id] = done
        item.update(status="running", task_id=task.id)
        self.store.save_queue_item(item)
        wait = self.task_wait if self.task_wait is not None else self.runner.timeout + 120
        done.wait(wait)
        with self._lock:
            self._done.pop(task.id, None)
        final = next((t for t in self.runner.list() if t["id"] == task.id), {})
        item.update(status="done" if final.get("status") == "done" else "failed",
                    note=(final.get("summary") or "").split("\n")[0][:200])
        self.store.save_queue_item(item)
        return item

    @staticmethod
    def _summary(ran: list[dict], started: float) -> Event:
        ok = sum(1 for i in ran if i["status"] == "done")
        lines = [f"{'✅' if i['status'] == 'done' else '❌'} {i['project']} · {i['agent']}: {i['prompt'][:70]}"
                 + (f"\n    {i['note']}" if i["note"] else "") for i in ran]
        mins = (time.time() - started) / 60
        return Event(agent="nightshift", kind=Kind.DONE if ok == len(ran) else Kind.ERROR,
                     title=f"🌙 Night shift done: {ok}/{len(ran)} succeeded in {mins:.0f} min",
                     body="\n".join(lines))
