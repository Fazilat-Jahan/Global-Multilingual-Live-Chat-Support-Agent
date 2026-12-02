"""Every test in this directory needs a real GEMINI_API_KEY (live LLM or
embeddings), so all of them carry the `live_llm` marker. They run in
.github/workflows/live-llm.yml, never in ci.yml (CLAUDE.md G18)."""

from pathlib import Path

import pytest

_HERE = Path(__file__).resolve().parent


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    for item in items:
        if item.path.resolve().is_relative_to(_HERE):
            item.add_marker(pytest.mark.live_llm)
