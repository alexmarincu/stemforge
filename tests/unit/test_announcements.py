"""Duplicate-suppression latch for assertive failure announcements."""

from __future__ import annotations

import pytest

from stemforge.integration import linux_speech
from stemforge.ui.announcements import AnnouncementLatch, FailureKey
from stemforge.ui.failure import JobFailure

pytestmark = pytest.mark.unit


def _spoken(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, bool]]:
    calls: list[tuple[str, bool]] = []

    def record(text: str, *, assertive: bool = False) -> None:
        calls.append((text, assertive))

    monkeypatch.setattr(linux_speech, "announce", record)
    return calls


def test_failure_key_carries_the_rendered_failure_identity() -> None:
    failure = JobFailure(code="export.write_failed", detail="reason=exists", job_id="job-1")

    assert FailureKey.of(failure) == FailureKey("export.write_failed", "reason=exists", "job-1")
    assert FailureKey.of(JobFailure(code="export.write_failed")) == FailureKey(
        "export.write_failed", None, None
    )


def test_latch_speaks_each_new_failure_once_until_cleared(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    spoken = _spoken(monkeypatch)
    latch = AnnouncementLatch()
    first = FailureKey("export.write_failed", None, None)
    second = FailureKey("export.write_failed", None, "job-2")

    latch.announce(first, "First failure.")
    latch.announce(first, "First failure.")
    latch.announce(second, "Second failure.")
    latch.clear()
    latch.announce(first, "First failure again.")

    assert spoken == [
        ("First failure.", True),
        ("Second failure.", True),
        ("First failure again.", True),
    ]
