"""The batch plan and the batch Job loop: order, outcomes, abort, and cancel."""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path

import pytest

from stemforge import errors
from stemforge.domain.cancellation import CancelToken
from stemforge.domain.display import LabelRef
from stemforge.domain.export_template import DEFAULT_EXPORT_FILENAME_TEMPLATE
from stemforge.domain.models import ExportBatchItemState, JobKind
from stemforge.domain.progress import (
    STAGE_EXPORT_BATCH_ITEM,
    STAGE_EXPORT_MEASURING_PEAKS,
    Progress,
)
from stemforge.domain.section import Section
from stemforge.engines.media import ExportFormat, MediaInfo
from stemforge.errors import JobCancelled, StemForgeError
from stemforge.jobs.job import JobContext
from stemforge.pipeline import export_batch_job
from stemforge.pipeline.export_batch_job import (
    STAGE_MEASURING_PEAKS,
    ExportBatchItemOutcome,
    batch_targets,
    run_export_batch_job,
)
from stemforge.pipeline.export_job import ExportTarget, PeakNormalization
from stemforge.pipeline.export_names import required_export_space

pytestmark = pytest.mark.unit

LOG = logging.getLogger("test.export-batch")
SOURCE_ID = "src-batch"
EXPORTS = Path("/exports")


def _target(
    key: str,
    role: str,
    *,
    scope: str = "separation",
    render_key: str | None = None,
    speed_percent: int = 100,
    duration_s: float | None = None,
) -> ExportTarget:
    return ExportTarget(
        source_id=SOURCE_ID,
        key=key,
        role=role,
        path=Path("/cache") / f"{key.replace(':', '-')}.wav",
        gain_db=0.0,
        semitones=0,
        scope=scope,
        render_key=render_key,
        title="Song",
        speed_percent=speed_percent,
        duration_s=duration_s,
        label=LabelRef(key=f"role.{role}"),
    )


def _full_targets() -> tuple[ExportTarget, ...]:
    return (
        _target("master", "original", scope="master"),
        _target("stem:vocals", "vocals"),
        _target("stem:drums", "drums"),
        _target("stem:bass", "bass"),
        _target("stem:other", "other"),
        _target("instrumental", "instrumental"),
        _target("render:r1:vocals", "vocals", scope="stems", render_key="r1"),
        _target("render:r1:instrumental", "instrumental", scope="stems", render_key="r1"),
        _target("render:r1:drums", "drums", scope="stems", render_key="r1"),
    )


def _six_stem_targets() -> tuple[ExportTarget, ...]:
    return (
        _target("master", "original", scope="master"),
        _target("stem:vocals", "vocals"),
        _target("stem:drums", "drums"),
        _target("stem:bass", "bass"),
        _target("stem:guitar", "guitar"),
        _target("stem:piano", "piano"),
        _target("stem:other", "other"),
        _target("instrumental", "instrumental"),
    )


def test_the_original_version_batches_only_the_separation_outputs_in_card_order() -> None:
    targets = batch_targets(_full_targets(), version_key="original")

    assert [target.key for target in targets] == [
        "stem:vocals",
        "instrumental",
        "stem:drums",
        "stem:bass",
        "stem:other",
    ]


def test_a_six_stem_version_batches_seven_outputs_in_card_order() -> None:
    targets = batch_targets(_six_stem_targets(), version_key="original")

    assert [target.key for target in targets] == [
        "stem:vocals",
        "instrumental",
        "stem:drums",
        "stem:bass",
        "stem:guitar",
        "stem:piano",
        "stem:other",
    ]


def test_a_render_version_batches_only_that_set_in_card_order() -> None:
    targets = batch_targets(_full_targets(), version_key="r1")

    assert [target.key for target in targets] == [
        "render:r1:vocals",
        "render:r1:instrumental",
        "render:r1:drums",
    ]


def test_an_original_scope_render_batches_its_one_output() -> None:
    render = _target("render:r2:original", "original", scope="original", render_key="r2")

    targets = batch_targets((*_full_targets(), render), version_key="r2")

    assert [target.key for target in targets] == ["render:r2:original"]


def test_a_missing_role_is_simply_absent() -> None:
    targets = batch_targets(
        (_target("stem:vocals", "vocals"), _target("instrumental", "instrumental")),
        version_key="original",
    )

    assert [target.key for target in targets] == ["stem:vocals", "instrumental"]


class ProbeMedia:
    """A probe-and-measure adapter; the encoder is monkeypatched out per test."""

    def __init__(
        self,
        *,
        duration_s: float = 60.0,
        fail: Sequence[str] = (),
        durations: Mapping[str, float] | None = None,
        peaks: Mapping[str, float] | None = None,
        measure_fail: StemForgeError | None = None,
    ) -> None:
        self.duration_s = duration_s
        self.fail = set(fail)
        self.durations = dict(durations or {})
        self.peaks = dict(peaks or {})
        self.measure_fail = measure_fail
        self.probed: list[Path] = []
        self.measured: list[Path] = []

    def probe(self, path: Path) -> MediaInfo:
        self.probed.append(path)
        if path.name in self.fail:
            raise StemForgeError(errors.MEDIA_PROBE_FAILED, "probe failed")
        return MediaInfo(
            codec="pcm_s24le",
            sample_rate=44_100,
            channels=2,
            duration_s=self.durations.get(path.name, self.duration_s),
            format="wav",
            tags={},
            bit_depth=24,
        )

    def measure_peak(
        self,
        path: Path,
        *,
        section: Section | None = None,
        gain_db: float = 0.0,
        cancel: CancelToken,
        log: logging.Logger,
    ) -> float:
        del section, gain_db, cancel, log
        self.measured.append(path)
        if self.measure_fail is not None:
            raise self.measure_fail
        return self.peaks.get(path.name, -10.0)


@dataclass(frozen=True)
class FakeSet:
    """The recorded manifest and presentation gain a batch derives its set peak from."""

    manifest: Mapping[str, object]
    gain_db: float = 0.0
    source_id: str = SOURCE_ID


class SetArtifacts:
    """The two artifact-set lookups the batch pre-pass performs."""

    def __init__(
        self,
        *,
        separation: FakeSet | None = None,
        render: FakeSet | None = None,
    ) -> None:
        self.separation = separation
        self.render = render

    def find_separation(self, source_id: str, **kwargs: object) -> FakeSet | None:
        del source_id, kwargs
        return self.separation

    def find_render(self, render_key: str, **kwargs: object) -> FakeSet | None:
        del render_key, kwargs
        return self.render


@dataclass(frozen=True)
class FakeResult:
    path: Path


def _context(
    events: list[tuple[float, str | None, str | None]] | None = None,
    *,
    cancel: CancelToken | None = None,
    updates: list[Progress] | None = None,
) -> JobContext:
    def update(progress) -> None:
        if events is not None:
            events.append((progress.fraction, progress.stage, progress.detail))
        if updates is not None:
            updates.append(progress)

    return JobContext(
        job_id="job-batch",
        kind=JobKind.EXPORT_BATCH,
        cancel=cancel if cancel is not None else CancelToken(),
        log=LOG,
        update=update,
    )


def _run(
    monkeypatch: pytest.MonkeyPatch,
    targets: Sequence[ExportTarget],
    *,
    media: ProbeMedia | None = None,
    behavior=None,
    resolve=None,
    events: list[tuple[float, str | None, str | None]] | None = None,
    cancel: CancelToken | None = None,
    updates: list[Progress] | None = None,
    section: Section | None = None,
    calls: list[dict[str, object]] | None = None,
    template: str = DEFAULT_EXPORT_FILENAME_TEMPLATE,
    normalize: bool = False,
    plan: Sequence[ExportTarget] | None = None,
    artifacts: object | None = None,
) -> tuple[dict[str, str] | None, list[ExportBatchItemOutcome], BaseException | None]:
    recorded: list[ExportBatchItemOutcome] = []

    def default_resolve(artifacts, *, source_id, key, title=None):
        del artifacts, source_id, title
        available = targets if plan is None else plan
        return next((target for target in available if target.key == key), None)

    def fake_run(ctx: JobContext, **kwargs: object) -> FakeResult:
        target = kwargs["target"]
        assert isinstance(target, ExportTarget)
        if calls is not None:
            calls.append(kwargs)
        if behavior is not None:
            behavior(target, ctx)
        return FakeResult(path=EXPORTS / f"{target.key}.wav")

    monkeypatch.setattr(export_batch_job, "resolve_export_target", resolve or default_resolve)
    monkeypatch.setattr(export_batch_job, "run_export_job", fake_run)
    result: dict[str, str] | None = None
    error: BaseException | None = None
    try:
        result = run_export_batch_job(
            _context(events, cancel=cancel, updates=updates),
            artifacts=(artifacts if artifacts is not None else object()),  # type: ignore[arg-type]
            media=(media if media is not None else ProbeMedia()),  # type: ignore[arg-type]
            source_id=SOURCE_ID,
            targets=tuple(targets),
            fmt=ExportFormat.WAV24,
            destination_dir=EXPORTS,
            record=recorded.append,
            section=section,
            template=template,
            normalize=normalize,
            plan=plan,
        )
    except BaseException as exc:
        error = exc
    return result, recorded, error


def _states(recorded: Sequence[ExportBatchItemOutcome]) -> dict[str, ExportBatchItemState]:
    return {item.key: item.state for item in recorded}


def test_a_custom_template_reaches_every_item(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[dict[str, object]] = []

    _result, _recorded, error = _run(
        monkeypatch,
        _full_targets(),
        calls=calls,
        template="{output} - {track}",
    )

    assert error is None
    assert {call["template"] for call in calls} == {"{output} - {track}"}


def test_a_full_batch_records_every_written_item_in_plan_order(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    targets = batch_targets(_full_targets(), version_key="original")
    events: list[tuple[float, str | None, str | None]] = []

    result, recorded, error = _run(monkeypatch, targets, events=events)

    assert error is None
    assert result is not None
    assert _states(recorded) == {
        "stem:vocals": ExportBatchItemState.WRITTEN,
        "instrumental": ExportBatchItemState.WRITTEN,
        "stem:drums": ExportBatchItemState.WRITTEN,
        "stem:bass": ExportBatchItemState.WRITTEN,
        "stem:other": ExportBatchItemState.WRITTEN,
    }
    assert [item.key for item in recorded] == [target.key for target in targets]
    assert result["files"] == "5"
    assert events[-1][0] == 1.0
    assert {stage for _, stage, _ in events} >= {"1 of 5", "5 of 5"}
    assert {detail for _, _, detail in events} == {
        "Vocals",
        "Instrumental",
        "Drums",
        "Bass",
        "Other",
    }
    assert [item.label.key for item in recorded] == [
        "role.vocals",
        "role.instrumental",
        "role.drums",
        "role.bass",
        "role.other",
    ]


def test_a_six_stem_batch_writes_seven_files_in_card_order(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    targets = batch_targets(_six_stem_targets(), version_key="original")
    events: list[tuple[float, str | None, str | None]] = []

    result, recorded, error = _run(monkeypatch, targets, events=events)

    assert error is None
    assert result is not None
    assert result["files"] == "7"
    assert [item.key for item in recorded] == [target.key for target in targets]
    assert [item.label.key for item in recorded] == [
        "role.vocals",
        "role.instrumental",
        "role.drums",
        "role.bass",
        "role.guitar",
        "role.piano",
        "role.other",
    ]
    assert {detail for _, _, detail in events} == {
        "Vocals",
        "Instrumental",
        "Drums",
        "Bass",
        "Guitar",
        "Piano",
        "Other",
    }


def test_batch_progress_carries_the_stage_code_and_target_label_code(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    targets = batch_targets(_full_targets(), version_key="original")
    updates: list[Progress] = []

    _result, _recorded, error = _run(monkeypatch, targets, updates=updates)

    assert error is None
    item_updates = [update for update in updates if update.stage_code == STAGE_EXPORT_BATCH_ITEM]
    assert item_updates
    first = next(update for update in item_updates if update.stage_context["index"] == 1)
    assert first.stage == "1 of 5"
    assert dict(first.stage_context) == {"index": 1, "total": 5}
    assert first.detail == "Vocals"
    assert first.detail_code == "role.vocals"
    assert dict(first.detail_context) == {}


def test_an_item_level_failure_continues_and_the_batch_then_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    targets = batch_targets(_full_targets(), version_key="original")

    def behavior(target: ExportTarget, ctx: JobContext) -> None:
        del ctx
        if target.key == "stem:drums":
            raise StemForgeError(
                errors.MEDIA_ENCODE_FAILED,
                "fake encoder failure",
                retryable=True,
                detail="stderr",
            )

    _result, recorded, error = _run(monkeypatch, targets, behavior=behavior)

    assert isinstance(error, StemForgeError)
    assert error.code == errors.MEDIA_ENCODE_FAILED
    assert error.retryable is True
    assert error.detail == "stderr"
    assert error.context["failed"] == 1
    assert error.context["written"] == 4
    assert error.context["total"] == 5
    assert _states(recorded) == {
        "stem:vocals": ExportBatchItemState.WRITTEN,
        "instrumental": ExportBatchItemState.WRITTEN,
        "stem:drums": ExportBatchItemState.FAILED,
        "stem:bass": ExportBatchItemState.WRITTEN,
        "stem:other": ExportBatchItemState.WRITTEN,
    }


def test_a_destination_failure_stops_the_batch_and_marks_the_rest_not_exported(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    targets = batch_targets(_full_targets(), version_key="original")

    def behavior(target: ExportTarget, ctx: JobContext) -> None:
        del ctx
        if target.key == "instrumental":
            raise StemForgeError(
                errors.EXPORT_WRITE_FAILED,
                "fake write failure",
                retryable=True,
                detail="permission",
            )

    _result, recorded, error = _run(monkeypatch, targets, behavior=behavior)

    assert isinstance(error, StemForgeError)
    assert error.code == errors.EXPORT_WRITE_FAILED
    assert _states(recorded) == {
        "stem:vocals": ExportBatchItemState.WRITTEN,
        "instrumental": ExportBatchItemState.FAILED,
        "stem:drums": ExportBatchItemState.NOT_EXPORTED,
        "stem:bass": ExportBatchItemState.NOT_EXPORTED,
        "stem:other": ExportBatchItemState.NOT_EXPORTED,
    }


def test_a_cancel_marks_the_current_and_remaining_items_not_exported(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    targets = batch_targets(_full_targets(), version_key="original")
    cancel = CancelToken()

    def behavior(target: ExportTarget, ctx: JobContext) -> None:
        if target.key == "stem:drums":
            ctx.cancel.cancel()
            raise JobCancelled()

    _result, recorded, error = _run(
        monkeypatch,
        targets,
        behavior=behavior,
        cancel=cancel,
    )

    assert isinstance(error, JobCancelled)
    assert _states(recorded) == {
        "stem:vocals": ExportBatchItemState.WRITTEN,
        "instrumental": ExportBatchItemState.WRITTEN,
        "stem:drums": ExportBatchItemState.NOT_EXPORTED,
        "stem:bass": ExportBatchItemState.NOT_EXPORTED,
        "stem:other": ExportBatchItemState.NOT_EXPORTED,
    }


def test_the_up_front_space_check_sums_the_set_once_before_any_item(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    targets = batch_targets(_full_targets(), version_key="original")
    requested: list[int] = []

    def require_space(path: Path, needed: int, *, floor: int = 0) -> None:
        del path, floor
        requested.append(needed)

    monkeypatch.setattr(export_batch_job, "require_free_space", require_space)

    _result, recorded, error = _run(
        monkeypatch,
        targets,
        media=ProbeMedia(duration_s=60.0),
    )

    assert error is None
    assert len(requested) == 1
    assert requested[0] == required_export_space(300.0)
    assert all(item.state is ExportBatchItemState.WRITTEN for item in recorded)


def test_the_space_check_uses_each_slowed_files_rendered_duration(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    targets = tuple(
        replace(target, speed_percent=90, duration_s=300.0)
        for target in batch_targets(_full_targets(), version_key="original")
    )
    rendered = {target.path.name: 90.0 for target in targets}
    requested: list[int] = []

    def require_space(path: Path, needed: int, *, floor: int = 0) -> None:
        del path, floor
        requested.append(needed)

    monkeypatch.setattr(export_batch_job, "require_free_space", require_space)

    _result, _recorded, error = _run(
        monkeypatch,
        targets,
        media=ProbeMedia(durations=rendered),
    )

    assert error is None
    assert requested == [required_export_space(450.0)]


def test_a_slowed_batch_records_each_items_rendered_duration(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    targets = tuple(
        replace(target, speed_percent=90, duration_s=200.0)
        for target in batch_targets(_full_targets(), version_key="original")
    )
    media = ProbeMedia(durations={target.path.name: 200.0 for target in targets})

    _result, recorded, error = _run(monkeypatch, targets, media=media)

    assert error is None
    assert [item.duration_s for item in recorded] == [200.0] * 5
    assert [item.speed_percent for item in recorded] == [90] * 5


def test_a_full_destination_records_nothing_written_and_marks_everything_not_exported(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    targets = batch_targets(_full_targets(), version_key="original")

    def refuse(path: Path, needed: int, *, floor: int = 0) -> None:
        del path, needed, floor
        raise StemForgeError(errors.STORAGE_DISK_FULL, "no space", retryable=True)

    monkeypatch.setattr(export_batch_job, "require_free_space", refuse)

    _result, recorded, error = _run(monkeypatch, targets)

    assert isinstance(error, StemForgeError)
    assert error.code == errors.STORAGE_DISK_FULL
    assert _states(recorded) == {
        "stem:vocals": ExportBatchItemState.NOT_EXPORTED,
        "instrumental": ExportBatchItemState.NOT_EXPORTED,
        "stem:drums": ExportBatchItemState.NOT_EXPORTED,
        "stem:bass": ExportBatchItemState.NOT_EXPORTED,
        "stem:other": ExportBatchItemState.NOT_EXPORTED,
    }


def test_a_custom_template_is_forwarded_to_every_item(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    targets = batch_targets(_full_targets(), version_key="original")
    calls: list[dict[str, object]] = []
    template = "{track} [{output}]"

    _result, recorded, error = _run(
        monkeypatch,
        targets,
        calls=calls,
        template=template,
    )

    assert error is None
    assert len(calls) == 5
    assert all(call["template"] == template for call in calls)
    assert all(item.state is ExportBatchItemState.WRITTEN for item in recorded)


def test_a_section_batch_sends_the_same_span_to_every_item(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    targets = batch_targets(_full_targets(), version_key="original")
    section = Section(22_050, 1_345_050)
    calls: list[dict[str, object]] = []

    _result, recorded, error = _run(
        monkeypatch,
        targets,
        section=section,
        calls=calls,
    )

    assert error is None
    assert len(calls) == 5
    assert all(call["section"] == section for call in calls)
    assert all(item.state is ExportBatchItemState.WRITTEN for item in recorded)


def test_the_space_check_sums_each_section_length_not_the_whole_target(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    targets = batch_targets(_full_targets(), version_key="original")
    section = Section(0, 1_323_000)
    requested: list[int] = []

    def require_space(path: Path, needed: int, *, floor: int = 0) -> None:
        del path, floor
        requested.append(needed)

    monkeypatch.setattr(export_batch_job, "require_free_space", require_space)

    _result, recorded, error = _run(
        monkeypatch,
        targets,
        media=ProbeMedia(duration_s=60.0),
        section=section,
    )

    assert error is None
    assert requested == [required_export_space(150.0)]
    assert [item.duration_s for item in recorded] == [30.0] * 5


def test_a_section_longer_than_one_target_is_that_items_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    targets = batch_targets(_full_targets(), version_key="original")
    section = Section(0, 1_323_000)
    durations = {target.path.name: 60.0 for target in targets}
    durations[next(t for t in targets if t.key == "stem:drums").path.name] = 10.0
    calls: list[dict[str, object]] = []

    _result, recorded, error = _run(
        monkeypatch,
        targets,
        media=ProbeMedia(durations=durations),
        section=section,
        calls=calls,
    )

    assert isinstance(error, StemForgeError)
    assert error.code == errors.MEDIA_VALIDATION_FAILED
    assert error.detail == "section"
    assert _states(recorded)["stem:drums"] is ExportBatchItemState.FAILED
    assert _states(recorded)["stem:vocals"] is ExportBatchItemState.WRITTEN
    assert [call["target"].key for call in calls] == [
        "stem:vocals",
        "instrumental",
        "stem:bass",
        "stem:other",
    ]


def test_a_cancelled_section_batch_marks_the_rest_not_exported(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    targets = batch_targets(_full_targets(), version_key="original")
    section = Section(0, 1_323_000)
    cancel = CancelToken()

    def behavior(target: ExportTarget, ctx: JobContext) -> None:
        if target.key == "instrumental":
            cancel.cancel()
            ctx.cancel.check()

    _result, recorded, error = _run(
        monkeypatch,
        targets,
        behavior=behavior,
        cancel=cancel,
        section=section,
    )

    assert isinstance(error, JobCancelled)
    states = _states(recorded)
    assert states["stem:vocals"] is ExportBatchItemState.WRITTEN
    assert states["instrumental"] is ExportBatchItemState.NOT_EXPORTED
    assert states["stem:drums"] is ExportBatchItemState.NOT_EXPORTED
    assert all(item.duration_s == 30.0 for item in recorded)


def test_a_probe_failure_is_item_level_and_the_rest_still_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    targets = batch_targets(_full_targets(), version_key="original")
    media = ProbeMedia(fail={"instrumental.wav"})

    _result, recorded, error = _run(monkeypatch, targets, media=media)

    assert isinstance(error, StemForgeError)
    assert error.code == errors.MEDIA_PROBE_FAILED
    assert error.context["written"] == 4
    assert error.context["failed"] == 1
    assert _states(recorded)["instrumental"] is ExportBatchItemState.FAILED


def test_a_fresh_separation_is_re_resolved_before_the_probe(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    targets = batch_targets(_full_targets(), version_key="original")
    new_path = Path("/cache/new-vocals.wav")

    def resolve(artifacts, *, source_id, key, title=None):
        del artifacts, source_id, title
        target = next(item for item in targets if item.key == key)
        return replace(target, path=new_path) if key == "stem:vocals" else target

    media = ProbeMedia()
    _result, recorded, error = _run(
        monkeypatch,
        targets,
        media=media,
        resolve=resolve,
    )

    assert error is None
    assert new_path in media.probed
    assert _states(recorded)["stem:vocals"] is ExportBatchItemState.WRITTEN


def test_a_target_that_vanished_before_the_run_is_item_level(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    targets = batch_targets(_full_targets(), version_key="original")

    def resolve(artifacts, *, source_id, key, title=None):
        del artifacts, source_id, title
        if key == "stem:drums":
            return None
        return next(item for item in targets if item.key == key)

    _result, recorded, error = _run(monkeypatch, targets, resolve=resolve)

    assert isinstance(error, StemForgeError)
    assert error.code == errors.MEDIA_PROBE_FAILED
    assert error.context["written"] == 4
    assert error.context["failed"] == 1
    assert _states(recorded)["stem:drums"] is ExportBatchItemState.FAILED
    assert _states(recorded)["stem:vocals"] is ExportBatchItemState.WRITTEN


def test_a_vanished_plan_target_is_skipped_by_the_set_pre_pass(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    targets = (
        _target("stem:vocals", "vocals"),
        _target("instrumental", "instrumental"),
    )
    media = ProbeMedia(peaks={"stem-vocals.wav": -6.0, "instrumental.wav": -26.0})
    calls: list[dict[str, object]] = []

    def resolve(artifacts, *, source_id, key, title=None):
        del artifacts, source_id, title
        if key == "instrumental":
            return None
        return next(item for item in targets if item.key == key)

    _result, recorded, error = _run(
        monkeypatch,
        targets,
        media=media,
        artifacts=SetArtifacts(separation=FakeSet(manifest={}, gain_db=0.0)),
        resolve=resolve,
        normalize=True,
        calls=calls,
    )

    assert isinstance(error, StemForgeError)
    assert error.code == errors.MEDIA_PROBE_FAILED
    assert error.context["written"] == 1
    assert error.context["failed"] == 1
    assert _states(recorded) == {
        "stem:vocals": ExportBatchItemState.WRITTEN,
        "instrumental": ExportBatchItemState.FAILED,
    }
    assert media.measured == [targets[0].path]
    assert len(calls) == 1
    assert calls[0]["normalization"] == PeakNormalization(gain_db=5.0, peak_dbfs=-6.0)


def test_a_recorded_set_peak_is_derived_with_the_set_gain_and_no_measurement(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    targets = (
        _target("stem:vocals", "vocals"),
        _target("instrumental", "instrumental"),
    )
    media = ProbeMedia()
    calls: list[dict[str, object]] = []
    artifacts = SetArtifacts(separation=FakeSet(manifest={"peak_dbfs": -6.0}, gain_db=-2.0))

    _result, recorded, error = _run(
        monkeypatch,
        targets,
        media=media,
        artifacts=artifacts,
        normalize=True,
        calls=calls,
    )

    assert error is None
    assert media.measured == []
    assert [item.state for item in recorded] == [ExportBatchItemState.WRITTEN] * 2
    assert calls[0]["normalization"] == PeakNormalization(gain_db=7.0, peak_dbfs=-8.0)


def test_a_recorded_null_peak_is_a_silent_set_without_measurement(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    targets = (_target("stem:vocals", "vocals"),)
    media = ProbeMedia()
    calls: list[dict[str, object]] = []
    artifacts = SetArtifacts(separation=FakeSet(manifest={"peak_dbfs": None}, gain_db=-2.0))

    _result, _recorded, error = _run(
        monkeypatch,
        targets,
        media=media,
        artifacts=artifacts,
        normalize=True,
        calls=calls,
    )

    assert error is None
    assert media.measured == []
    assert calls[0]["normalization"] == PeakNormalization(gain_db=0.0, peak_dbfs=None)


def test_a_missing_recorded_peak_measures_the_full_plan_and_shows_the_stage(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    targets = (
        _target("stem:vocals", "vocals"),
        _target("instrumental", "instrumental"),
    )
    media = ProbeMedia(peaks={"stem-vocals.wav": -6.0, "instrumental.wav": -26.0})
    events: list[tuple[float, str | None, str | None]] = []
    calls: list[dict[str, object]] = []
    artifacts = SetArtifacts(separation=FakeSet(manifest={}, gain_db=0.0))

    _result, _recorded, error = _run(
        monkeypatch,
        targets,
        media=media,
        artifacts=artifacts,
        normalize=True,
        events=events,
        calls=calls,
    )

    assert error is None
    assert media.measured == [target.path for target in targets]
    assert calls[0]["normalization"] == PeakNormalization(gain_db=5.0, peak_dbfs=-6.0)
    stages = [stage for _, stage, _ in events]
    assert stages[0] == STAGE_MEASURING_PEAKS
    assert stages.index(STAGE_MEASURING_PEAKS) < stages.index("1 of 2")
    first_item = next(fraction for fraction, stage, _ in events if stage == "1 of 2")
    assert first_item == pytest.approx(0.1)
    assert events[-1][0] == pytest.approx(1.0)


def test_a_subset_uses_the_full_plan_for_the_set_gain(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    plan = (
        _target("render:r1:vocals", "vocals", scope="stems", render_key="r1"),
        _target("render:r1:instrumental", "instrumental", scope="stems", render_key="r1"),
    )
    selected = (plan[1],)
    media = ProbeMedia(peaks={"render-r1-vocals.wav": -6.0, "render-r1-instrumental.wav": -26.0})
    calls: list[dict[str, object]] = []
    artifacts = SetArtifacts(render=FakeSet(manifest={}, gain_db=0.0))

    _result, recorded, error = _run(
        monkeypatch,
        selected,
        media=media,
        artifacts=artifacts,
        normalize=True,
        plan=plan,
        calls=calls,
    )

    assert error is None
    assert media.measured == [target.path for target in plan]
    assert [item.key for item in recorded] == ["render:r1:instrumental"]
    assert len(calls) == 1
    assert calls[0]["normalization"] == PeakNormalization(gain_db=5.0, peak_dbfs=-6.0)


def test_a_measurement_failure_aborts_before_the_first_item(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    targets = (
        _target("stem:vocals", "vocals"),
        _target("instrumental", "instrumental"),
    )
    failure = StemForgeError(
        errors.MEDIA_ENCODE_FAILED,
        "fake measurement failure",
        retryable=True,
    )
    calls: list[dict[str, object]] = []
    artifacts = SetArtifacts(separation=FakeSet(manifest={}, gain_db=0.0))

    _result, recorded, error = _run(
        monkeypatch,
        targets,
        media=ProbeMedia(measure_fail=failure),
        artifacts=artifacts,
        normalize=True,
        calls=calls,
    )

    assert error is failure
    assert calls == []
    assert _states(recorded) == {
        "stem:vocals": ExportBatchItemState.NOT_EXPORTED,
        "instrumental": ExportBatchItemState.NOT_EXPORTED,
    }


def test_a_section_batch_measures_sections_even_when_the_set_has_a_recorded_peak(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    targets = (
        _target("stem:vocals", "vocals"),
        _target("instrumental", "instrumental"),
    )
    media = ProbeMedia(peaks={"stem-vocals.wav": -10.0, "instrumental.wav": -30.0})
    calls: list[dict[str, object]] = []
    updates: list[Progress] = []
    artifacts = SetArtifacts(separation=FakeSet(manifest={"peak_dbfs": -6.0}, gain_db=-2.0))
    section = Section(0, 44_100)

    _result, recorded, error = _run(
        monkeypatch,
        targets,
        media=media,
        artifacts=artifacts,
        normalize=True,
        section=section,
        calls=calls,
        updates=updates,
    )

    assert error is None
    assert media.measured == [target.path for target in targets]
    assert [item.state for item in recorded] == [ExportBatchItemState.WRITTEN] * 2
    assert calls[0]["normalization"] == PeakNormalization(gain_db=9.0, peak_dbfs=-10.0)
    assert [update.stage_code for update in updates[:2]] == [STAGE_EXPORT_MEASURING_PEAKS] * 2


def test_an_all_silent_section_batch_needs_no_gain_and_records_no_peak(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    targets = (
        _target("stem:vocals", "vocals"),
        _target("instrumental", "instrumental"),
    )
    media = ProbeMedia(peaks={"stem-vocals.wav": float("-inf"), "instrumental.wav": float("-inf")})
    calls: list[dict[str, object]] = []

    _result, recorded, error = _run(
        monkeypatch,
        targets,
        media=media,
        normalize=True,
        section=Section(0, 44_100),
        calls=calls,
    )

    assert error is None
    assert media.measured == [target.path for target in targets]
    assert [item.state for item in recorded] == [ExportBatchItemState.WRITTEN] * 2
    assert calls[0]["normalization"] == PeakNormalization(gain_db=0.0, peak_dbfs=None)


def test_an_empty_plan_is_a_coded_internal_failure() -> None:
    with pytest.raises(StemForgeError) as raised:
        run_export_batch_job(
            _context(),
            artifacts=object(),  # type: ignore[arg-type]
            media=ProbeMedia(),  # type: ignore[arg-type]
            source_id=SOURCE_ID,
            targets=(),
            fmt=ExportFormat.WAV24,
            destination_dir=EXPORTS,
            record=lambda item: None,
        )

    assert raised.value.code == errors.INTERNAL_UNEXPECTED
    assert raised.value.detail == "target"
