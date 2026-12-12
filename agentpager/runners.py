"""Start new agent tasks headlessly in allow-listed projects.

Rules: project must be allow-listed; agent must be installed; concurrency and
wall-clock limits apply; we NEVER pass permission-bypass flags — tool approvals in
headless runs still flow through the agent's hooks to your phone.
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import signal
import subprocess
import threading
import time
from pathlib import Path

from .models import Event, Kind, Task

log = logging.getLogger("agentpager.runner")

# argv templates; "{prompt}" is substituted as a single argv element (no shell).
# None of these bypass permissions: approvals flow through each agent's hooks, and
# agents without a headless approval path simply decline (opencode run, cursor-agent
# without --force, aider with stdin closed).
HEADLESS: dict[str, list[str]] = {
    "claude": ["claude", "-p", "{prompt}", "--output-format", "json"],
    "codex": ["codex", "exec", "--sandbox", "workspace-write", "{prompt}"],  # default sandbox is read-only
    "gemini": ["gemini", "-p", "{prompt}", "--output-format", "json"],
    "opencode": ["opencode", "run", "{prompt}"],
    "cursor": ["cursor-agent", "-p", "{prompt}", "--output-format", "text"],
    "copilot": ["copilot", "-p", "{prompt}", "--silent"],
    "aider": ["aider", "--message", "{prompt}"],
}
JSON_RESULT_KEY = {"claude": "result", "gemini": "response"}

ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07]*(\x07|\x1b\\)|\r")


def summarize(agent: str, output: str, limit: int = 1200) -> str:
    output = output.strip()
    if agent in JSON_RESULT_KEY:
        try:
            start = output.find("{")
            data, _ = json.JSONDecoder().raw_decode(output[start:] if start >= 0 else "{}")
            result = str(data.get(JSON_RESULT_KEY[agent]) or "").strip()
            cost = data.get("total_cost_usd")
            if result:
                tail = f"\n\n(cost ${cost:.2f})" if isinstance(cost, (int, float)) else ""
                return result[: limit - len(tail)] + tail
        except (json.JSONDecodeError, IndexError, AttributeError):
            pass
    lines = [ln for ln in ANSI.sub("", output).splitlines() if ln.strip()]
    return "\n".join(lines[-15:])[-limit:]


class TaskRunner:
    def __init__(self, broker, store, projects: dict[str, str], max_concurrent: int = 2,
                 timeout: float = 3600, logs_dir: Path | str = ".", which=shutil.which):
        self.broker = broker
        self.store = store
        self.projects = {k: str(Path(v).expanduser()) for k, v in projects.items()}
        self.max_concurrent = max_concurrent
        self.timeout = timeout
        self.logs_dir = Path(logs_dir)
        self.which = which
        self._tasks: dict[str, Task] = {}
        self._procs: dict[str, subprocess.Popen] = {}
        self._lock = threading.Lock()

    def argv(self, agent: str, prompt: str) -> list[str]:
        if agent not in HEADLESS:
            raise ValueError(f"unknown agent '{agent}'. Known: {', '.join(HEADLESS)}")
        argv = [prompt if a == "{prompt}" else a for a in HEADLESS[agent]]
        exe = self.which(argv[0])
        if not exe:
            raise ValueError(f"'{argv[0]}' is not installed on this machine")
        return [exe, *argv[1:]]

    def submit(self, agent: str, project: str, prompt: str, requested_by: str = "") -> Task:
        if project not in self.projects:
            raise ValueError(f"project '{project}' is not allow-listed")
        cwd = self.projects[project]
        if not Path(cwd).is_dir():
            raise ValueError(f"project dir does not exist: {cwd}")
        if not prompt.strip():
            raise ValueError("empty prompt")
        argv = self.argv(agent, prompt)
        with self._lock:
            running = sum(1 for t in self._tasks.values() if t.status == "running")
            if running >= self.max_concurrent:
                raise ValueError(f"{running} tasks already running (max {self.max_concurrent})")
            task = Task(agent=agent, project=project, prompt=prompt, requested_by=requested_by, status="running")
            self.logs_dir.mkdir(parents=True, exist_ok=True)
            task.log_path = str(self.logs_dir / f"{task.id}.log")
            # Start synchronously: the caller learns about spawn failures, and the task
            # is cancellable the moment submit() returns.
            try:
                with open(task.log_path, "w") as out:
                    proc = subprocess.Popen(argv, cwd=cwd, stdout=out, stderr=subprocess.STDOUT,
                                            stdin=subprocess.DEVNULL, start_new_session=True,
                                            env={**os.environ, "AGENTPAGER_TASK_ID": task.id})
            except OSError as exc:
                raise ValueError(f"failed to start {agent}: {exc}") from None
            self._tasks[task.id] = task
            self._procs[task.id] = proc
        self.store.upsert_task(task)
        threading.Thread(target=self._run, args=(task, proc, cwd), name=f"task-{task.id}", daemon=True).start()
        log.info("task %s started: %s in %s", task.id, agent, project)
        return task

    def _run(self, task: Task, proc: subprocess.Popen, cwd: str) -> None:
        started = time.time()
        try:
            rc = proc.wait(timeout=self.timeout)
            note = ""
        except subprocess.TimeoutExpired:
            self._kill(proc)
            rc, note = proc.wait(), f"timed out after {self.timeout:.0f}s\n"
        with self._lock:
            self._procs.pop(task.id, None)
        output = Path(task.log_path).read_text(errors="replace")
        mins = (time.time() - started) / 60
        self._finish(task, rc, note + summarize(task.agent, output) + f"\n\n⏱ {mins:.1f} min", cwd)

    def _finish(self, task: Task, rc: int, summary: str, cwd: str) -> None:
        with self._lock:
            if task.status != "cancelled":
                task.status = "done" if rc == 0 else "failed"
            task.exit_code, task.summary, task.finished = rc, summary, time.time()
        self.store.upsert_task(task)
        kind = Kind.DONE if task.status == "done" else Kind.ERROR
        title = f"{task.agent} {task.status} task {task.id}"
        self.broker.publish(Event(agent=task.agent, kind=kind, title=title, body=summary, cwd=cwd), force=True)

    @staticmethod
    def _kill(proc: subprocess.Popen) -> None:
        try:
            os.killpg(proc.pid, signal.SIGTERM)
            proc.wait(timeout=10)
        except (ProcessLookupError, subprocess.TimeoutExpired):
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass

    def cancel(self, task_id: str) -> bool:
        with self._lock:
            proc = self._procs.get(task_id)
            task = self._tasks.get(task_id)
            if not proc or not task:
                return False
            task.status = "cancelled"
        self._kill(proc)
        return True

    def list(self) -> list[dict]:
        with self._lock:
            live = {t.id: t.to_dict() for t in self._tasks.values()}
        stored = {t["id"]: t for t in self.store.tasks(30)}
        stored.update(live)
        return sorted(stored.values(), key=lambda t: t["created"], reverse=True)
