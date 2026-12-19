"""Shared headless UI fixtures."""

from __future__ import annotations

import pytest

from stemforge.integration import linux_speech


@pytest.fixture
def spoken(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, bool]]:
    """Capture native Linux announcements as ``(text, assertive)`` pairs."""
    calls: list[tuple[str, bool]] = []

    def record(text: str, *, assertive: bool = False) -> None:
        calls.append((text, assertive))

    monkeypatch.setattr(linux_speech, "announce", record)
    return calls
