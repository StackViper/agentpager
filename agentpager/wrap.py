"""`agentpager wrap -- <any agent>`: universal tier for agents without hooks.

Runs the agent in a pseudo-terminal and stays transparent to you at the keyboard.
- When output goes quiet and the screen ends in an approval prompt (y/n, or a numbered
  Yes/No menu), it asks your phone and types the answer back in.
- When output goes quiet without a prompt, it tells your phone the agent is waiting.
- Messages you send from the phone (`/say`) are typed into the agent.

Safety: an answer is only typed if the screen hasn't changed since the question was
sent and you haven't typed locally in the meantime — otherwise it is discarded.
"""

from __future__ import annotations

import errno
import fcntl
import hashlib
import logging
import os
import pty
import queue
import re
import select
import signal
import sys
import termios
import threading
import time
import tty

from .client import Client
from .models import Decision, Event, Kind, Verdict
from .runners import ANSI

log = logging.getLogger("agentpager.wrap")

YN = re.compile(r"(\(y/n\)|\[y/n\]|\(Y\)es/\(N\)o|\byes/no\b|\(yes/no\))", re.IGNORECASE)
MENU = re.compile(r"^[\s│|]*(?:[❯›>▶●]\s*)?(\d)[.)]\s+(.+?)[\s│|]*$", re.MULTILINE)
QUESTION = re.compile(r"(do you want|allow|approve|proceed|permission|run this|make this edit|\?\s*$)",
                      re.IGNORECASE | re.MULTILINE)
YES_OPT = re.compile(r"^(yes|allow|approve|run|proceed|accept)\b", re.IGNORECASE)
NO_OPT = re.compile(r"^(no|deny|reject|cancel|don.t)\b", re.IGNORECASE)


def screen_text(raw: str, lines: int = 25) -> str:
    text = ANSI.sub("", raw)
    rows = [r.rstrip() for r in text.split("\n")]
    rows = [r for r in rows if r.strip()]
    return "\n".join(rows[-lines:])


def detect_prompt(screen: str) -> tuple[str, str, str] | None:
    """(question, yes_keys, no_keys) if the screen ends in an approval prompt."""
    last = screen.splitlines()[-6:]
    if last and YN.search("\n".join(last)):
        return "\n".join(last), "y\r", "n\r"
    options = MENU.findall(screen)
    if options and QUESTION.search(screen):
        yes = next((d for d, t in options if YES_OPT.match(t)), None)
        no = next((d for d, t in options if NO_OPT.match(t)), None)
        if yes:
            return "\n".join(screen.splitlines()[-12:]), yes, no or "\x1b"
    return None


class Wrapper:
    def __init__(self, argv: list[str], name: str = "", client: Client | None = None,
                 quiet: float = 2.5, idle_notify: float = 45.0):
        self.argv = argv
        self.agent = os.path.basename(argv[0])
        self.name = name or self.agent
        self.client = client
        self.quiet = quiet
        self.idle_notify = idle_notify
        self.buf = ""
        self.out_seq = 0
        self.in_seq = 0
        self.last_out = time.time()
        self.idle_sent = True  # don't report idle before the first real output burst
        self.asked_hash = ""
        self.pending: str = ""  # event id of the outstanding approval
        self.answers: queue.Queue = queue.Queue()  # (event_id, Verdict, out_seq, in_seq, yes, no)
        self.inbox: queue.Queue = queue.Queue()
        self.sid = ""
        self.pushed_seq, self.pushed_at = -1, 0.0
        self._stop = threading.Event()

    # --- daemon side (all best-effort: the wrapper must work with the daemon down) ---

    def _api(self, method: str, path: str, body: dict | None = None, timeout: float = 10):
        if not self.client:
            return None
        try:
            return self.client.call(method, path, body, timeout=timeout)
        except Exception as exc:
            log.debug("daemon call %s failed: %s", path, exc)
            return None

    def _inbox_loop(self) -> None:
        backoff = 1.0
        while not self._stop.is_set():
            if not self.sid:
                r = self._api("POST", "/v1/sessions", {"name": self.name, "agent": self.agent,
                                                       "cwd": os.getcwd(), "pid": os.getpid()})
                self.sid = (r or {}).get("id", "")
                if not self.sid:
                    self._stop.wait(backoff)
                    backoff = min(backoff * 2, 30)
                    continue
            r = self._api("GET", f"/v1/sessions/{self.sid}/inbox?wait=25", timeout=40)
            if r is None:
                self.sid = ""  # daemon restarted or unreachable: re-register
                continue
            for text in r.get("messages", []):
                self.inbox.put(text)

    def _ask(self, e: Event, yes: str, no: str, out_seq: int, in_seq: int) -> None:
        r = self._api("POST", "/v1/approvals", {"event": e.to_dict()}, timeout=3600)
        v = Verdict.from_dict(r) if r else Verdict(Decision.DEFER, "daemon unreachable")
        self.answers.put((e.id, v, out_seq, in_seq, yes, no))

    # --- PTY plumbing -------------------------------------------------------------

    @staticmethod
    def _sync_size(fd: int) -> None:
        try:
            size = fcntl.ioctl(sys.stdin.fileno(), termios.TIOCGWINSZ, b"\0" * 8)
            fcntl.ioctl(fd, termios.TIOCSWINSZ, size)
        except OSError:
            pass

    def run(self) -> int:
        pid, fd = pty.fork()
        if pid == 0:  # child
            try:
                os.execvp(self.argv[0], self.argv)
            except OSError as exc:
                sys.stderr.write(f"agentpager wrap: {exc}\n")
                os._exit(127)

        stdin = sys.stdin.fileno()
        is_tty = os.isatty(stdin)
        old = termios.tcgetattr(stdin) if is_tty else None
        if is_tty:
            self._sync_size(fd)
            signal.signal(signal.SIGWINCH, lambda *_: self._sync_size(fd))
            tty.setraw(stdin)
        threading.Thread(target=self._inbox_loop, daemon=True).start()
        try:
            self._loop(fd, stdin)
        finally:
            self._stop.set()
            if old is not None:
                termios.tcsetattr(stdin, termios.TCSAFLUSH, old)
            if self.sid:
                self._api("POST", f"/v1/sessions/{self.sid}/close", {}, timeout=2)
        _, status = os.waitpid(pid, 0)
        return os.waitstatus_to_exitcode(status)

    def _loop(self, fd: int, stdin: int) -> None:
        watch = [fd, stdin]
        while True:
            try:
                ready, _, _ = select.select(watch, [], [], 0.5)
            except InterruptedError:
                continue
            if fd in ready:
                try:
                    data = os.read(fd, 65536)
                except OSError as exc:
                    if exc.errno == errno.EIO:  # child closed the pty
                        return
                    raise
                if not data:
                    return
                os.write(sys.stdout.fileno(), data)
                self.buf = (self.buf + data.decode(errors="replace"))[-16384:]
                self.out_seq += 1
                self.last_out = time.time()
                self.idle_sent = False
            if stdin in ready:
                data = os.read(stdin, 4096)
                if not data:
                    watch.remove(stdin)
                else:
                    os.write(fd, data)
                    self.in_seq += 1
                    if self.pending:  # you answered at the keyboard: release the phone
                        self._api("POST", f"/v1/approvals/{self.pending}",
                                  {"decision": "defer", "by": "keyboard"}, timeout=2)
            self._tick(fd)

    def _tick(self, fd: int) -> None:
        while not self.answers.empty():
            eid, v, out_seq, in_seq, yes, no = self.answers.get()
            if eid == self.pending:
                self.pending = ""
            if v.decision == Decision.DEFER:
                continue
            if out_seq != self.out_seq or in_seq != self.in_seq:
                log.info("discarded stale answer for %s (screen changed)", eid)
                continue
            os.write(fd, (yes if v.decision == Decision.ALLOW else no).encode())

        while not self.inbox.empty():
            text = self.inbox.get()
            os.write(fd, text.encode())
            time.sleep(0.05)
            os.write(fd, b"\r")
            self.in_seq += 1

        if self.sid and self.out_seq != self.pushed_seq and time.time() - self.pushed_at > 5:
            self.pushed_seq, self.pushed_at = self.out_seq, time.time()  # keep /peek's view fresh
            threading.Thread(target=self._api, daemon=True, kwargs={"timeout": 2},
                             args=("POST", f"/v1/sessions/{self.sid}/screen", {"text": screen_text(self.buf, 40)})).start()

        silent = time.time() - self.last_out
        if self.pending or silent < self.quiet:
            return
        screen = screen_text(self.buf)
        h = hashlib.sha1(screen.encode()).hexdigest()
        if h != self.asked_hash:
            prompt = detect_prompt(screen)
            if prompt:
                self.asked_hash = h
                question, yes, no = prompt
                e = Event(agent=self.agent, kind=Kind.APPROVAL, title=f"{self.name} is asking", tool="prompt",
                          tool_input={"command": question}, cwd=os.getcwd(), session_id=self.sid)
                self.pending = e.id
                threading.Thread(target=self._ask, args=(e, yes, no, self.out_seq, self.in_seq),
                                 daemon=True).start()
                return
        if not self.idle_sent and silent >= self.idle_notify:
            self.idle_sent = True
            self._api("POST", "/v1/events", {"event": Event(
                agent=self.agent, kind=Kind.IDLE, title=f"{self.name} is waiting for you",
                body=screen_text(self.buf, 10), cwd=os.getcwd(), session_id=self.sid).to_dict()}, timeout=3)


def main(argv: list[str], name: str = "") -> int:
    if not argv:
        sys.stderr.write("usage: agentpager wrap [--name NAME] -- <command> [args…]\n")
        return 2
    try:
        client = Client()
    except Exception:
        client = None
    return Wrapper(argv, name, client).run()
