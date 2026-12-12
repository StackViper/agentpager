"""Run the daemon at login and keep it alive: launchd (macOS) or systemd --user (Linux).

Service managers start processes with a minimal PATH, so we capture the PATH at
install time — otherwise the task runner couldn't find `claude`, `codex`, …
"""

from __future__ import annotations

import os
import plistlib
import shlex
import subprocess
import sys
from pathlib import Path

from . import config

LABEL = "com.agentpager.daemon"


def _daemon_argv() -> list[str]:
    from .cli import self_argv

    return [*self_argv(), "daemon"]


def _env() -> dict:
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin")}
    if "AGENTPAGER_HOME" in os.environ:
        env["AGENTPAGER_HOME"] = os.environ["AGENTPAGER_HOME"]
    return env


def launchd_plist() -> bytes:
    log = str(config.home() / "daemon.log")
    return plistlib.dumps({
        "Label": LABEL,
        "ProgramArguments": _daemon_argv(),
        "EnvironmentVariables": _env(),
        "RunAtLoad": True,
        "KeepAlive": True,
        "ThrottleInterval": 10,
        "ProcessType": "Interactive",
        "StandardOutPath": log,
        "StandardErrorPath": log,
    })


def systemd_unit() -> str:
    env = "\n".join(f"Environment={k}={shlex.quote(v)}" for k, v in _env().items())
    return f"""[Unit]
Description=agentpager daemon
After=network-online.target

[Service]
ExecStart={shlex.join(_daemon_argv())}
{env}
Restart=always
RestartSec=10

[Install]
WantedBy=default.target
"""


def _paths() -> tuple[Path, str]:
    if sys.platform == "darwin":
        return Path(f"~/Library/LaunchAgents/{LABEL}.plist").expanduser(), "launchd"
    return Path("~/.config/systemd/user/agentpager.service").expanduser(), "systemd"


def install(run=subprocess.run) -> str:
    path, kind = _paths()
    path.parent.mkdir(parents=True, exist_ok=True)
    config.home().mkdir(parents=True, exist_ok=True)
    if kind == "launchd":
        path.write_bytes(launchd_plist())
        domain = f"gui/{os.getuid()}"
        run(["launchctl", "bootout", domain, str(path)], capture_output=True)
        r = run(["launchctl", "bootstrap", domain, str(path)], capture_output=True, text=True)
    else:
        path.write_text(systemd_unit())
        run(["systemctl", "--user", "daemon-reload"], capture_output=True)
        r = run(["systemctl", "--user", "enable", "--now", "agentpager.service"], capture_output=True, text=True)
    if r.returncode != 0:
        return f"wrote {path}, but starting it failed: {(r.stderr or r.stdout).strip()}"
    return f"installed and started ({kind}): {path}\nlogs: {config.home() / 'daemon.log'}"


def uninstall(run=subprocess.run) -> str:
    path, kind = _paths()
    if kind == "launchd":
        run(["launchctl", "bootout", f"gui/{os.getuid()}", str(path)], capture_output=True)
    else:
        run(["systemctl", "--user", "disable", "--now", "agentpager.service"], capture_output=True)
    if path.exists():
        path.unlink()
        return f"stopped and removed {path}"
    return "not installed"


def status(run=subprocess.run) -> str:
    path, kind = _paths()
    if not path.exists():
        return "not installed (agentpager service install)"
    if kind == "launchd":
        r = run(["launchctl", "print", f"gui/{os.getuid()}/{LABEL}"], capture_output=True, text=True)
        state = next((ln.strip() for ln in r.stdout.splitlines() if ln.strip().startswith("state =")), "state = unknown")
        return f"{kind}: {state} ({path})"
    r = run(["systemctl", "--user", "is-active", "agentpager.service"], capture_output=True, text=True)
    return f"{kind}: {r.stdout.strip() or 'unknown'} ({path})"


def keep_awake() -> subprocess.Popen | None:
    """Prevent idle sleep while the daemon runs (macOS). Lid-close sleep still applies."""
    if sys.platform != "darwin":
        return None
    try:
        return subprocess.Popen(["caffeinate", "-ims", "-w", str(os.getpid())],
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError:
        return None
