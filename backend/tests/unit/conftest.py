"""Unit-test defaults."""

from collections.abc import Coroutine
from typing import Any

import pytest

from backend.llm import fallback_model

SpawnedCall = tuple[str, dict[str, Any]]


@pytest.fixture(autouse=True)
def spawned(monkeypatch: pytest.MonkeyPatch) -> list[SpawnedCall]:
    """FallbackChatModel records usage (Postgres) and alerts (Redis/Slack/
    SMTP) in background tasks. Unit tests never run them: each coroutine is
    recorded as (function name, arguments) and closed."""
    calls: list[SpawnedCall] = []

    def capture(coro: Coroutine[Any, Any, Any]) -> None:
        frame = getattr(coro, "cr_frame", None)
        calls.append((coro.__qualname__, dict(frame.f_locals) if frame is not None else {}))
        coro.close()

    monkeypatch.setattr(fallback_model, "_spawn", capture)
    return calls
