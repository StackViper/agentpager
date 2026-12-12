from .aider import AiderAdapter
from .base import Adapter
from .claude import ClaudeAdapter
from .codex import CodexAdapter
from .copilot import CopilotAdapter
from .cursor import CursorAdapter
from .gemini import GeminiAdapter
from .grok import GrokAdapter
from .opencode import OpenCodeAdapter

ADAPTERS: dict[str, type[Adapter]] = {
    a.name: a
    for a in (ClaudeAdapter, CodexAdapter, GeminiAdapter, CursorAdapter, GrokAdapter, CopilotAdapter,
              OpenCodeAdapter, AiderAdapter)
}


def get_adapter(name: str) -> Adapter:
    try:
        return ADAPTERS[name]()
    except KeyError:
        raise ValueError(f"unknown agent '{name}'. Known: {', '.join(ADAPTERS)}") from None
