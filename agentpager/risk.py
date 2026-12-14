"""Plain-English risk check for approval requests: 🟢 low · 🟡 medium · 🔴 high.

Two layers:
- Heuristics (always on, offline, instant). A curated list of known-safe commands is
  the only path to "low"; known-dangerous patterns force "high"; anything unknown is
  "medium".
- Optional explanation by a small Claude model. It writes the one-line summary and may
  *raise* the level, never lower it, so auto-allow decisions rest on the curated
  heuristics alone.

Only the redacted, truncated request leaves the machine, and only if you configure an
API key.
"""

from __future__ import annotations

import json
import logging
import os
import re
import shlex
import threading
import urllib.request
from pathlib import Path

from .models import Event
from .redact import redact

log = logging.getLogger("agentpager.risk")

LEVELS = ("low", "medium", "high")
ICON = {"low": "🟢", "medium": "🟡", "high": "🔴"}

HIGH = [
    (r"\brm\s+-[a-zA-Z]*[rRf]", "deletes files recursively or forcefully"),
    (r"\bgit\s+push\b.*\s(--force|--force-with-lease|-f)(\s|$)", "force-pushes and can overwrite remote history"),
    (r"\bgit\s+reset\s+--hard\b", "throws away uncommitted work"),
    (r"\bgit\s+clean\s+-[a-zA-Z]*f", "deletes untracked files"),
    (r"(?i)\b(drop|truncate)\s+(table|database|schema)\b", "destroys database data"),
    (r"\b(curl|wget)\b[^|]*\|\s*(sudo\s+)?(sh|bash|zsh|python3?)\b", "downloads and runs a script"),
    (r"\bsudo\b", "runs with administrator rights"),
    (r"\bchmod\s+(-R\s+)?0?777\b", "makes files writable by everyone"),
    (r"\b(kubectl|helm)\s+(delete|uninstall)\b", "deletes cluster resources"),
    (r"\bterraform\s+(apply|destroy)\b", "changes real cloud infrastructure"),
    (r"\b(npm|yarn|pnpm|cargo|twine|gem|poetry)\s+publish\b", "publishes a package publicly"),
    (r"\b(aws|gcloud|az)\b.*\b(delete|rm|terminate|destroy|remove)\b", "deletes cloud resources"),
    (r"(?i)\bprod(uction)?\b", "mentions production"),
    (r"(^|[/\s])\.env(\.|\s|$)|id_rsa|id_ed25519|\.ssh/|\.aws/credentials|\bsecrets?\b", "touches secrets or keys"),
    (r"(?i)\bdeploy\b", "deploys"),
]
MEDIUM = [
    (r"\bgit\s+(push|merge|rebase|cherry-pick|branch\s+-D|tag)\b", "changes git history or the remote"),
    (r"\bgit\s+commit\b", "creates a git commit"),
    (r"\b(npm|pnpm|yarn|bun)\s+(i|install|add|update|upgrade)\b|\bpip3?\s+install\b|\bbrew\s+install\b"
     r"|\bcargo\s+(add|install)\b|\buv\s+(add|pip\s+install)\b|\bgo\s+get\b", "installs dependencies"),
    (r"\b(curl|wget|ssh|scp|rsync|nc|telnet)\b", "talks to the network"),
    (r"\b(rm|mv|rmdir|unlink)\b", "removes or moves files"),
    (r"\b(docker|podman)\b", "runs containers"),
    (r"(?i)\bmigrat(e|ion)\b", "runs a database migration"),
    (r"\b(kill|pkill|killall)\b", "stops processes"),
]
SAFE_FIRST = {"ls", "pwd", "cat", "head", "tail", "wc", "grep", "rg", "which", "tree", "echo", "stat", "file",
              "du", "df", "diff", "sort", "uniq", "date", "whoami", "env", "printenv", "true"}
SAFE_SUB = {
    "git": {"status", "log", "diff", "show", "branch", "fetch", "remote", "rev-parse", "blame", "stash"},
    "npm": {"test", "t", "run", "ls", "outdated", "view"}, "pnpm": {"test", "run", "ls"}, "yarn": {"test", "run"},
    "bun": {"test", "run"}, "cargo": {"test", "build", "check", "clippy", "fmt", "doc", "tree"},
    "go": {"test", "build", "vet", "fmt", "list", "mod"}, "make": {"test", "lint", "build", "check", "fmt"},
    "uv": {"run", "sync", "lock", "tree"}, "swift": {"build", "test"}, "dotnet": {"build", "test"},
}
SAFE_TOOLS = {"pytest", "jest", "vitest", "mocha", "ruff", "eslint", "prettier", "tsc", "mypy", "pyright", "black",
              "flake8", "rspec", "phpunit", "gofmt", "rustfmt", "shellcheck", "hadolint"}
NPM_RUN_SAFE = re.compile(r"^(test|lint|build|check|typecheck|format|fmt|dev)(:|$)")
EDIT_TOOLS = {"Edit", "MultiEdit", "Write", "NotebookEdit", "write_file", "replace", "edit", "apply_patch"}
CHAIN = re.compile(r"[;&|`<>]|\$\(")


def _heuristic_shell(cmd: str) -> tuple[str, str]:
    for rx, why in HIGH:
        if re.search(rx, cmd):
            return "high", why
    for rx, why in MEDIUM:
        if re.search(rx, cmd):
            return "medium", why
    if CHAIN.search(cmd):
        return "medium", "chains several commands"
    try:
        toks = shlex.split(cmd)
    except ValueError:
        return "medium", "couldn't parse the command"
    if not toks:
        return "medium", "empty command"
    first, sub = os.path.basename(toks[0]), (toks[1] if len(toks) > 1 else "")
    if first in ("python", "python3") and sub == "-m" and len(toks) > 2:
        first, sub = toks[2], (toks[3] if len(toks) > 3 else "")
    if first in ("npx", "bunx") and sub:
        first, sub = sub, (toks[2] if len(toks) > 2 else "")
    if first == "find" and any(t in ("-delete", "-exec", "-execdir") for t in toks):
        return "medium", "find can delete or run commands"
    if first in SAFE_FIRST or first in SAFE_TOOLS:
        return "low", "read-only or a test/lint tool"
    if first in SAFE_SUB and sub in SAFE_SUB[first]:
        if first in ("npm", "pnpm", "yarn", "bun") and sub == "run" and not NPM_RUN_SAFE.match(toks[2] if len(toks) > 2 else ""):
            return "medium", "runs a project script"
        return "low", "build, test or read-only command"
    return "medium", "not a command agentpager knows to be safe"


def heuristic(e: Event) -> dict:
    ti = e.tool_input or {}
    cmd = ti.get("command") if isinstance(ti.get("command"), str) else None
    if e.tool == "prompt":
        return {"level": "medium", "why": "an interactive prompt", "summary": f"{e.agent} is asking a question"}
    if cmd is not None:
        level, why = _heuristic_shell(cmd)
        return {"level": level, "why": why, "summary": f"Runs `{redact(cmd, 80)}`"}
    path = ti.get("file_path") or ti.get("path") or ti.get("notebook_path")
    if e.tool in EDIT_TOOLS or path:
        if isinstance(path, str) and path:
            rel = _relative(path, e.cwd)
            if rel is None:
                return {"level": "high", "why": "writes outside the project", "summary": f"Edits {path}"}
            for rx, why in HIGH:
                if re.search(rx, rel):
                    return {"level": "high", "why": why, "summary": f"Edits {rel}"}
            return {"level": "low", "why": "edits a file inside the project", "summary": f"Edits {rel}"}
        return {"level": "medium", "why": "edits files", "summary": f"Uses {e.tool}"}
    return {"level": "medium", "why": "tool agentpager can't inspect", "summary": f"Uses {e.tool or 'a tool'}"}


def _relative(path: str, cwd: str) -> str | None:
    if not cwd:
        return path
    try:
        p = Path(path) if os.path.isabs(path) else Path(cwd) / path
        return str(p.resolve().relative_to(Path(cwd).resolve()))
    except (ValueError, OSError):
        return None


PROMPT = """A coding agent on a developer's laptop wants to do something and the developer must approve it \
from their phone. Explain it in plain English for a busy person and rate the risk.

Agent: {agent}
Project: {project}
Tool: {tool}
Request: {request}

Reply with ONLY a JSON object: {{"risk": "low"|"medium"|"high", "summary": "<what it does, max 14 words>", \
"why": "<main risk or why it's safe, max 14 words>"}}"""


class RiskAssessor:
    def __init__(self, api_key: str = "", model: str = "claude-haiku-5-5", timeout: float = 6.0,
                 opener=urllib.request.urlopen):
        self.api_key = api_key
        self.model = model
        self.timeout = timeout
        self._open = opener
        self._cache: dict[str, dict] = {}
        self._lock = threading.Lock()

    def assess(self, e: Event) -> dict:
        h = heuristic(e)
        out = {**h, "heuristic": h["level"], "source": "heuristic"}
        if not self.api_key:
            return out
        request = redact(json.dumps(e.tool_input, ensure_ascii=False) if e.tool_input else e.body, 1500)
        cache_key = f"{e.agent}|{e.tool}|{request}"
        with self._lock:
            cached = self._cache.get(cache_key)
        if cached is None:
            cached = self._ask_llm(e, request)
            if cached:
                with self._lock:
                    self._cache[cache_key] = cached
        if cached:
            level = max(h["level"], cached["risk"], key=LEVELS.index)  # the model may raise, never lower
            out.update(level=level, summary=cached["summary"] or h["summary"], why=cached["why"] or h["why"],
                       source="llm")
        return out

    def _ask_llm(self, e: Event, request: str) -> dict | None:
        body = {"model": self.model, "max_tokens": 200,
                "messages": [{"role": "user", "content": PROMPT.format(
                    agent=e.agent, project=e.project or "?", tool=e.tool or "?", request=request)}]}
        req = urllib.request.Request("https://api.anthropic.com/v1/messages", json.dumps(body).encode(), method="POST",
                                     headers={"x-api-key": self.api_key, "anthropic-version": "2023-06-01",
                                              "content-type": "application/json"})
        try:
            with self._open(req, timeout=self.timeout) as r:
                text = "".join(b.get("text", "") for b in json.loads(r.read()).get("content", []))
            data = json.loads(text[text.index("{"): text.rindex("}") + 1])
            if data.get("risk") not in LEVELS:
                return None
            return {"risk": data["risk"], "summary": str(data.get("summary", ""))[:120],
                    "why": str(data.get("why", ""))[:120]}
        except Exception as exc:  # offline, rate-limited, bad JSON: heuristics still stand
            log.debug("risk LLM unavailable: %s", exc)
            return None


def label(risk: dict) -> str:
    return f"{ICON[risk['level']]} {risk['level']} risk"
