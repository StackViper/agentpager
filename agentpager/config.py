"""Config lives in $AGENTPAGER_HOME (default ~/.agentpager). TOML in, defaults merged."""

from __future__ import annotations

import copy
import os
import secrets
import tomllib
from pathlib import Path

DEFAULTS: dict = {
    "daemon": {
        "host": "127.0.0.1",
        "port": 7878,
        "approval_timeout": 300,  # seconds to wait for a remote answer
        "on_timeout": "defer",     # defer (show local prompt) | deny. Never allow.
        "escalate_after": 120,     # seconds before escalation channels (voice) fire
        "keep_awake": True,        # macOS: hold a caffeinate assertion while running
    },
    "presence": {
        "mode": "auto",            # auto | away | present
        "idle_threshold": 120,     # seconds without keyboard/mouse input = away
    },
    "policy": {
        "auto_allow_tools": [],
        "deny_patterns": [
            r"\brm\s+-[a-z]*r[a-z]*f?[a-z]*\s+(/|~|\$HOME)(\s|$)",
            r"\bgit\s+push\b.*\s(--force|-f)(\s|$)",
            r"\bmkfs(\.\w+)?\b",
            r"\bdd\s+.*\bof=/dev/",
            r":\(\)\s*\{\s*:\|:&\s*\};:",
        ],
    },
    "channels": {
        "console": {"enabled": True},
        "ntfy": {
            "enabled": False,
            "server": "https://ntfy.sh",
            "topic": "",
            "reply_topic": "",
            "token": "",
        },
        "telegram": {
            "enabled": False,
            "bot_token": "",
            "allowed_user_ids": [],
        },
        "voice": {
            "enabled": False,
            "to_number": "",            # your phone, E.164 (+91…)
            "phone_number_id": "",      # ElevenLabs id of your imported Twilio number
            "approver_agent_id": "",    # set by `agentpager setup voice`
            "dispatcher_agent_id": "",  # set by `agentpager setup voice` (inbound tasks)
            "pin": "",                  # spoken PIN required for phoned-in tasks
            "allowed_callers": [],      # defaults to [to_number]
            "quiet_hours": "23:00-07:00",
            "max_calls_per_hour": 6,
        },
    },
    "digest": {
        "at": "09:00",                  # daily morning report ("" = off; /report any time)
        "send_empty": False,            # also send on quiet days
    },
    "nightshift": {
        "start_at": "01:00",            # run queued tasks daily at this time ("" = only on demand)
    },
    "risk": {
        "anthropic_api_key": "",        # optional: plain-English summaries by Claude (else heuristics only)
        "model": "claude-haiku-5-5",
        "auto_allow_low": False,        # when away, allow 🟢 low-risk requests without asking
    },
    "elevenlabs": {
        "api_key": "",                  # also enables Telegram voice notes (speech-to-text)
    },
    "projects": {},
    "tasks": {
        "default_agent": "claude",
        "max_concurrent": 2,
        "timeout": 3600,
    },
}


def home() -> Path:
    return Path(os.environ.get("AGENTPAGER_HOME", Path.home() / ".agentpager")).expanduser()


def config_path() -> Path:
    return home() / "config.toml"


def _merge(base: dict, override: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


def load() -> dict:
    p = config_path()
    user = tomllib.loads(p.read_text()) if p.exists() else {}
    return _merge(DEFAULTS, user)


def save(cfg: dict) -> None:
    p = config_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(dumps(cfg))
    os.chmod(tmp, 0o600)
    tmp.replace(p)


def _secret_file(name: str) -> str:
    p = home() / name
    if not p.exists():
        p.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(secrets.token_urlsafe(32))
    return p.read_text().strip()


def token() -> str:
    """Bearer token for the local daemon API."""
    return _secret_file("token")


def hmac_key() -> bytes:
    """Key for signing decisions embedded in push-notification action buttons."""
    return _secret_file("hmac.key").encode()


def init(force: bool = False) -> Path:
    p = config_path()
    if p.exists() and not force:
        return p
    cfg = copy.deepcopy(DEFAULTS)
    slug = secrets.token_urlsafe(12).replace("-", "").replace("_", "").lower()
    cfg["channels"]["ntfy"]["topic"] = f"ap-{slug}"
    cfg["channels"]["ntfy"]["reply_topic"] = f"ap-{slug}-reply"
    save(cfg)
    token()
    hmac_key()
    return p


# --- minimal TOML writer (stdlib has a reader only) -----------------------------

def _scalar(v) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return repr(v)
    if isinstance(v, str):
        # literal strings keep regexes readable; fall back to basic strings if needed
        if "'" not in v and "\n" not in v:
            return f"'{v}'"
        return '"' + v.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n") + '"'
    if isinstance(v, list):
        return "[" + ", ".join(_scalar(x) for x in v) + "]"
    raise TypeError(f"unsupported TOML value: {v!r}")


def _quote_key(k: str) -> str:
    return k if k.replace("_", "").replace("-", "").isalnum() else '"' + k.replace('"', '\\"') + '"'


def dumps(d: dict, prefix: str = "") -> str:
    lines: list[str] = []
    tables = []
    for k, v in d.items():
        if isinstance(v, dict):
            tables.append((k, v))
        else:
            lines.append(f"{_quote_key(k)} = {_scalar(v)}")
    out = "\n".join(lines)
    for k, v in tables:
        name = f"{prefix}.{_quote_key(k)}" if prefix else _quote_key(k)
        body = dumps(v, name)
        has_scalars = any(not isinstance(x, dict) for x in v.values()) or not v
        section = (f"[{name}]\n" if has_scalars else "") + body
        out += ("\n\n" if out else "") + section.strip("\n")
    return out + ("\n" if not prefix else "")
