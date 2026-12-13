"""The polite Job status region's one announcement decision.

The page owns the region; this module decides what it should say. A Job start and
each stage change speak exactly once. Completion, failure, and cancellation are
announced by the toast or the card's alert notice, so a finished Job only clears
the region; progress ticks and details move too often to be speech, so only the
stage participates.
"""

from __future__ import annotations

from stemforge import i18n
from stemforge.application import JobView
from stemforge.ui import formatting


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
        stage_key = job.stage.code or formatting.job_stage(job) or i18n.t("page.job.starting")
        if job.job_id != self._job_id:
            self._job_id = job.job_id
            self._stage_key = stage_key
            return i18n.t("page.job.announce_start", label=label)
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
