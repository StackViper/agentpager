"""Prints to the daemon log. With interactive=true, `agentpager approve` answers it."""

from __future__ import annotations

import logging

from ..models import Event, Verdict
from .base import Channel, detail, headline, verdict_line

log = logging.getLogger("agentpager.console")


class ConsoleChannel(Channel):
    name = "console"
    remote = False

    def __init__(self, interactive: bool = False) -> None:
        super().__init__()
        self.interactive = interactive

    def notify(self, e: Event) -> None:
        log.info("%s\n    %s", headline(e), detail(e).replace("\n", "\n    "))

    def ask(self, e: Event) -> None:
        log.info("%s [id=%s]\n    $ %s\n    answer: agentpager approve %s | agentpager deny %s",
                 headline(e), e.id, detail(e), e.id, e.id)

    def resolved(self, e: Event, v: Verdict) -> None:
        log.info("[%s] %s", e.id, verdict_line(v))
