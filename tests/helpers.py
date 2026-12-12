import os
import tempfile
import threading

from agentpager.broker import Broker
from agentpager.channels.base import Channel
from agentpager.policy import Policy
from agentpager.presence import Presence
from agentpager.store import Store


def temp_home() -> str:
    d = tempfile.mkdtemp(prefix="agentpager-test-")
    os.environ["AGENTPAGER_HOME"] = d
    return d


class FakeChannel(Channel):
    """Records calls; can auto-answer approvals to simulate a human on the phone."""

    name = "fake"
    interactive = True

    def __init__(self, auto: str | None = None, escalation: bool = False, remote: bool = True):
        super().__init__()
        self.auto = auto
        self.escalation = escalation
        self.remote = remote
        self.calls: list[tuple] = []
        self.asked = threading.Event()

    def notify(self, e):
        self.calls.append(("notify", e))

    def ask(self, e):
        self.calls.append(("ask", e))
        self.asked.set()
        if self.auto:
            threading.Timer(0.05, self.broker.resolve, args=(e.id, self.auto, self.name)).start()

    def resolved(self, e, v):
        self.calls.append(("resolved", e, v))


def make_broker(away=True, channels=(), **kw) -> Broker:
    home = temp_home()
    b = Broker(Store(os.path.join(home, "t.db")),
               Policy(kw.pop("deny_patterns", [r"\brm\s+-rf\s+/(\s|$)"]), kw.pop("auto_allow_tools", [])),
               Presence("away" if away else "present"), **kw)
    for ch in channels:
        b.add_channel(ch)
        ch.start(b)
    return b
