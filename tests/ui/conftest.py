"""Shared dialog, Mixer, and announcement fixtures for the UI suites."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
import settings_about_harness as dialog_switches
import test_mixer_flow as mixer_flow
from media_fake import FakeMedia

from warblekit.integration import linux_speech


@pytest.fixture
def dialog_harness(tmp_path: Path) -> Iterator[dialog_switches.Harness]:
    item = dialog_switches.Harness(root=tmp_path)
    item.runner.start()
    try:
        yield item
    finally:
        item.runner.stop(timeout=10)


@pytest.fixture
def mixer_harness(tmp_path: Path) -> mixer_flow.Harness:
    return mixer_flow.Harness(root=tmp_path, media=FakeMedia())


@pytest.fixture
def spoken(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, bool]]:
    """Capture native Linux announcements as ``(text, assertive)`` pairs."""
    calls: list[tuple[str, bool]] = []

    def record(text: str, *, assertive: bool = False) -> None:
        calls.append((text, assertive))

    monkeypatch.setattr(linux_speech, "announce", record)
    return calls
