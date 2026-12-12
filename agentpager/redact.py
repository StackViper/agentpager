"""Mask obvious secrets and cap size before anything leaves the machine."""

from __future__ import annotations

import re

_PATTERNS = [
    re.compile(r"sk-[A-Za-z0-9_\-]{16,}"),                 # OpenAI / Anthropic style keys
    re.compile(r"gh[pousr]_[A-Za-z0-9]{20,}"),              # GitHub tokens
    re.compile(r"xox[abprs]-[A-Za-z0-9\-]{10,}"),           # Slack tokens
    re.compile(r"AKIA[0-9A-Z]{16}"),                        # AWS access key id
    re.compile(r"\d{8,10}:[A-Za-z0-9_\-]{35}"),             # Telegram bot token
    re.compile(r"eyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}"),  # JWT
    re.compile(r"(?i)((?:password|passwd|secret|token|api[_-]?key)\s*[=:]\s*)(\S+)"),
]


def redact(text: str, limit: int = 600) -> str:
    if not text:
        return ""
    for rx in _PATTERNS:
        if rx.groups:
            text = rx.sub(lambda m: m.group(1) + "•••", text)
        else:
            text = rx.sub("•••", text)
    if len(text) > limit:
        text = text[: limit - 1] + "…"
    return text
