"""Adapter contract: translate an agent's hook payload ⇄ normalized Event/Verdict.

An adapter must be pure (no I/O) so it can be tested against recorded fixtures.
"""

from __future__ import annotations

from dataclasses import dataclass

from ..models import Event, Verdict


@dataclass
class Parsed:
    event: Event | None          # None → nothing to relay
    needs_decision: bool = False  # True → block for an allow/deny verdict


@dataclass
class Output:
    stdout: str = ""
    exit_code: int = 0


class Adapter:
    name = ""
    reads_stdin = True  # False for agents that pass data via argv or inherit a TTY (Codex, Aider)

    def parse(self, hook: str, payload: dict) -> Parsed:
        raise NotImplementedError

    def render(self, hook: str, payload: dict, verdict: Verdict | None) -> Output:
        """verdict is None when the daemon was unreachable or nothing was asked.
        Rendering None must always mean "no decision" — the agent's normal behavior."""
        return Output()

    # Installation: describe how to wire this agent to `agentpager hook <name>`.
    def install(self, command: str, approval_timeout: int, settings_path: str | None = None, apply: bool = False) -> str:
        raise NotImplementedError

    def uninstall(self, settings_path: str | None = None, apply: bool = False) -> str:
        raise NotImplementedError
