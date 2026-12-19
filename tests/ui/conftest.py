"""Shared dialog and Mixer fixtures so both UI suites use one definition."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
import settings_about_harness as dialog_switches
import test_mixer_flow as mixer_flow
from media_fake import FakeMedia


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
