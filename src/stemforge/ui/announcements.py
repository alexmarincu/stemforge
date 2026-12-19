"""The page's speech decisions and duplicate suppression for native announcements.

The page owns the polite Job status region; ``JobAnnouncer`` decides what it says.
A Job start and each stage change speak exactly once. Completion, failure, and
cancellation are announced by the toast or the card's alert notice, so a finished
Job only clears the region; progress ticks and details move too often to be
speech, so only the stage participates.

A rebuilt alert surface re-renders on every poll, so ``AnnouncementLatch``
remembers the failure it last spoke and stays silent until a new attempt clears
it or the failure changes.
"""

from __future__ import annotations

from collections.abc import Hashable
from dataclasses import dataclass

from stemforge.application import JobView
from stemforge.integration import linux_speech
from stemforge.ui import formatting
from stemforge.ui.failure import JobFailure


@dataclass(frozen=True, slots=True)
class FailureKey:
    """The rendered identity of one coded failure for duplicate-speech checks.

    Polling re-renders the same failure, while a new attempt or a different Job
    produces a key that must speak.
    """

    code: str
    detail: str | None = None
    job_id: str | None = None

    @classmethod
    def of(cls, failure: JobFailure) -> FailureKey:
        return cls(code=failure.code, detail=failure.detail, job_id=failure.job_id)


class AnnouncementLatch:
    """Speaks one assertive message per key until the caller clears it.

    Each surface passes its current failure key on every rebuild; unchanged keys
    stay silent, and clearing on a new attempt or a disappeared notice lets the
    next failure speak again.
    """

    def __init__(self) -> None:
        self._key: Hashable | None = None

    def announce(self, key: Hashable, text: str) -> None:
        if key == self._key:
            return
        self._key = key
        announce_assertive(text)

    def clear(self) -> None:
        self._key = None


def announce_polite(text: str) -> None:
    """Mirror a polite live-region update to the native Linux bridge."""
    linux_speech.announce(text, assertive=False)


def announce_assertive(text: str) -> None:
    """Mirror an assertive live-region update to the native Linux bridge."""
    linux_speech.announce(text, assertive=True)


class JobAnnouncer:
    """Turns successive Job snapshots into the status region's next text.

    The same snapshot observed twice produces no second announcement, so the
    page may poll freely. A new Job id starts a fresh sequence even when its
    first stage matches the previous Job's.
    """

    def __init__(self) -> None:
        self._job_id: str | None = None
        self._stage_key: str | None = None

    def observe(self, job: JobView | None, *, label: str) -> str | None:
        """The region's next text, ``""`` to clear it, or ``None`` for no change.

        ``label`` is the Job kind's translated label, the same one the Job bar
        carries, so an announcement stands alone for a screen reader that joined
        after the Job started.
        """
        if job is None or job.finished:
            return self._clear()
        # The stage code is the boundary; its context can count progress inside
        # the stage, as a batch Export's item counter does, and that stays silent.
        stage_key = job.stage.code or formatting.job_stage_text(job)
        if job.job_id != self._job_id:
            self._job_id = job.job_id
            self._stage_key = stage_key
            return formatting.job_start_announcement(job, label=label)
        if stage_key != self._stage_key:
            self._stage_key = stage_key
            return formatting.job_line(job, label=label)
        return None

    def _clear(self) -> str | None:
        if self._job_id is None:
            return None
        self._job_id = None
        self._stage_key = None
        return ""
