"""Boundary pins for the Job status announcer."""

from __future__ import annotations

from dataclasses import replace

import pytest

from warblekit import i18n
from warblekit.domain.progress import CodedText
from warblekit.jobs.models import JobKind, JobSnapshot, JobState
from warblekit.ui.announcements import JobAnnouncer

pytestmark = pytest.mark.unit

PROBING = CodedText("Probing", code="job.stage.import.probing")
DECODING = CodedText("Decoding", code="job.stage.import.decoding")
DOWNLOADING = CodedText(
    "Downloading audio · 2 MB",
    code="job.detail.youtube.download_progress",
)


def _job(**overrides: object) -> JobSnapshot:
    values: dict[str, object] = {
        "job_id": "job-announce",
        "kind": JobKind.IMPORT_LOCAL,
        "state": JobState.RUNNING,
        "progress": 0.0,
        "stage": PROBING,
    }
    values.update(overrides)
    return JobSnapshot(**values)  # type: ignore[arg-type]


def _start() -> str:
    return i18n.t("page.job.announce_start", label=i18n.t("page.job.importing"))


def _start_stage(stage: str) -> str:
    return i18n.t(
        "page.job.announce_start_stage",
        label=i18n.t("page.job.importing"),
        stage=stage,
    )


def _stage(stage: str) -> str:
    return i18n.t("page.job.stage", label=i18n.t("page.job.importing"), stage=stage)


def test_a_job_start_speaks_once() -> None:
    announcer = JobAnnouncer()
    assert announcer.observe(_job(), label=i18n.t("page.job.importing")) == _start_stage("Probing")
    assert announcer.observe(_job(progress=0.2), label=i18n.t("page.job.importing")) is None


def test_a_first_observed_stage_is_part_of_the_start_announcement() -> None:
    announcer = JobAnnouncer()
    decoding = _job(stage=DECODING)
    assert announcer.observe(decoding, label=i18n.t("page.job.importing")) == _start_stage(
        "Decoding"
    )
    assert announcer.observe(decoding, label=i18n.t("page.job.importing")) is None


def test_a_percentage_tick_does_not_speak() -> None:
    announcer = JobAnnouncer()
    announcer.observe(_job(), label=i18n.t("page.job.importing"))
    for progress in (0.1, 0.25, 0.9):
        assert (
            announcer.observe(_job(progress=progress), label=i18n.t("page.job.importing")) is None
        )


def test_a_detail_change_does_not_speak() -> None:
    announcer = JobAnnouncer()
    announcer.observe(_job(), label=i18n.t("page.job.importing"))
    detail = _job(detail=DOWNLOADING, progress=0.4)
    assert announcer.observe(detail, label=i18n.t("page.job.importing")) is None


def test_each_stage_change_speaks_once() -> None:
    announcer = JobAnnouncer()
    label = i18n.t("page.job.importing")
    announcer.observe(_job(), label=label)
    assert announcer.observe(_job(stage=DECODING), label=label) == _stage("Decoding")
    assert announcer.observe(_job(stage=DECODING, progress=0.5), label=label) is None
    assert announcer.observe(_job(stage=PROBING), label=label) == _stage("Probing")


def test_a_job_without_a_stage_announces_starting() -> None:
    announcer = JobAnnouncer()
    label = i18n.t("page.job.importing")
    job = _job(stage=CodedText(""))
    assert announcer.observe(job, label=label) == _start()
    assert announcer.observe(_job(stage=DECODING), label=label) == _stage("Decoding")


def test_a_batch_item_counter_speaks_once_on_entry_then_stays_silent() -> None:
    """Entering the item stage is a boundary; each later item is progress inside it."""
    announcer = JobAnnouncer()
    label = i18n.t("page.job.exporting")
    measuring = _job(
        kind=JobKind.EXPORT_BATCH,
        stage=CodedText("Measuring peaks", code="job.stage.export.measuring_peaks"),
    )
    assert announcer.observe(measuring, label=label) == i18n.t(
        "page.job.announce_start_stage", label=label, stage="Measuring peaks"
    )

    first_item = replace(
        measuring,
        stage=CodedText(
            "1 of 3", code="job.stage.export_batch.item", context={"index": 1, "total": 3}
        ),
    )
    assert announcer.observe(first_item, label=label) == i18n.t(
        "page.job.stage_inline", label=label, stage="1 of 3"
    )
    second_item = replace(
        measuring,
        stage=CodedText(
            "2 of 3", code="job.stage.export_batch.item", context={"index": 2, "total": 3}
        ),
    )
    assert announcer.observe(second_item, label=label) is None


def test_a_finished_job_clears_without_speaking() -> None:
    announcer = JobAnnouncer()
    label = i18n.t("page.job.importing")
    announcer.observe(_job(), label=label)
    succeeded = _job(state=JobState.SUCCEEDED)
    assert announcer.observe(succeeded, label=label) == ""
    assert announcer.observe(succeeded, label=label) is None
    failed = _job(state=JobState.FAILED, error_code="import.file_unavailable")
    assert announcer.observe(failed, label=label) is None


def test_a_failure_clears_instead_of_speaking_the_error() -> None:
    announcer = JobAnnouncer()
    label = i18n.t("page.job.importing")
    announcer.observe(_job(), label=label)
    failure = _job(state=JobState.FAILED, error_code="import.file_unavailable")
    assert announcer.observe(failure, label=label) == ""
    assert announcer.observe(None, label=label) is None


def test_a_new_job_speaks_its_start_again() -> None:
    announcer = JobAnnouncer()
    label = i18n.t("page.job.importing")
    announcer.observe(_job(), label=label)
    announcer.observe(_job(state=JobState.CANCELLED), label=label)
    next_job = replace(_job(), job_id="job-second")
    assert announcer.observe(next_job, label=label) == _start_stage("Probing")
