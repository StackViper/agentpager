"""Are you at the laptop? If so, approvals stay local; if not, they go to your phone."""

from __future__ import annotations

import re
import subprocess
import sys
import threading


def hid_idle_seconds() -> float | None:
    """Seconds since last keyboard/mouse input (macOS). None if unknown."""
    if sys.platform != "darwin":
        return None
    try:
        out = subprocess.run(
            ["ioreg", "-c", "IOHIDSystem", "-d", "4"], capture_output=True, text=True, timeout=2
        ).stdout
    except (OSError, subprocess.TimeoutExpired):
        return None
    m = re.search(r'"HIDIdleTime"\s*=\s*(\d+)', out)
    return int(m.group(1)) / 1e9 if m else None


class Presence:
    """mode: 'auto' (use idle time), 'away' (always remote), 'present' (always local)."""

    def __init__(self, mode: str = "auto", idle_threshold: float = 120, idle_fn=hid_idle_seconds):
        self._lock = threading.Lock()
        self.mode = mode
        self.idle_threshold = idle_threshold
        self._idle_fn = idle_fn

    def set_mode(self, mode: str) -> None:
        if mode not in ("auto", "away", "present"):
            raise ValueError(mode)
        with self._lock:
            self.mode = mode

    def is_away(self) -> bool:
        with self._lock:
            mode = self.mode
        if mode != "auto":
            return mode == "away"
        idle = self._idle_fn()
        # Unknown idle time (e.g. Linux) → assume away: paging you is the safer failure.
        return True if idle is None else idle >= self.idle_threshold

    def describe(self) -> str:
        idle = self._idle_fn()
        idle_s = f"{idle:.0f}s idle" if idle is not None else "idle unknown"
        return f"mode={self.mode} ({idle_s}) → {'away' if self.is_away() else 'at laptop'}"
