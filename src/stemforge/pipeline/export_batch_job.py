"""Batch Export Job: every output of one Artifact set, one format, one folder.

A batch is one Job (ADR 0016). It plans the active version's outputs in card
order — Vocals and Instrumental first, then the remaining Stems, Other last — probes
them once to check free space for the whole set, then runs the existing
single-target :func:`~stemforge.pipeline.export_job.run_export_job` per item.
Item-level failures are recorded and the rest continue; a destination-level
failure stops the batch because every remaining item would fail the same way.

On request the batch peak-normalizes the whole Artifact set: one shared
normalization gain, applied to every item so the balance between the files
survives. A full-file batch derives that gain from the set's recorded peak, or
measures every resolvable output in the plan when the manifest has none; a
Section batch always measures every resolvable Section in the full plan,
because the set's recorded peak describes whole files. A subset resubmission
still derives that gain from the full plan.

Per-item outcomes are published through ``record`` as each item finishes. They
cannot live in the runner's ``result_keys``: the runner keeps those only on
success, and the results list must survive failure and cancellation.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Final

from stemforge import errors
from stemforge.artifacts import (
    ArtifactStore,
    RenderArtifact,
    SeparationArtifact,
    require_free_space,
)
from stemforge.domain.display import LabelRef
from stemforge.domain.export_template import DEFAULT_EXPORT_FILENAME_TEMPLATE
from stemforge.domain.models import NEUTRAL_SPEED_PERCENT, ExportBatchItemState
from stemforge.domain.progress import (
    STAGE_EXPORT_BATCH_ITEM,
    STAGE_EXPORT_MEASURING_PEAKS,
    Progress,
)
from stemforge.domain.roles import ALL_STEM_ROLES, presentation_roles
from stemforge.domain.section import SECTION_SAMPLE_RATE, Section, section_length_samples
from stemforge.engines.media import ExportFormat, MediaTool
from stemforge.errors import JobCancelled, StemForgeError
from stemforge.jobs.job import JobContext
from stemforge.pipeline.export_job import (
    ExportTarget,
    PeakNormalization,
    english_target_label,
    resolve_export_target,
    run_export_job,
    validated_section,
)
from stemforge.pipeline.export_names import required_export_space
from stemforge.pipeline.gain import max_peak_dbfs

__all__ = [
    "STAGE_MEASURING_PEAKS",
    "ExportBatchItemOutcome",
    "batch_targets",
    "run_export_batch_job",
]

STAGE_MEASURING_PEAKS: Final = "Measuring peaks"

# The set measurement runs before item 1 and reserves the first tenth of the
# bar, so the item slices still fill the rest and the last one ends at 1.0.
_MEASURING_SLICE: Final = 0.1


@dataclass(frozen=True, slots=True)
class ExportBatchItemOutcome:
    """One item's last known outcome, handed to the outcome recorder."""

    key: str
    state: ExportBatchItemState
    path: Path | None = None
    error: StemForgeError | None = None
    label: LabelRef = field(default_factory=LabelRef)
    duration_s: float | None = None
    speed_percent: int = NEUTRAL_SPEED_PERCENT


RecordOutcome = Callable[[ExportBatchItemOutcome], None]


@dataclass
class _RunState:
    """The mutable facts one batch run gathers as it goes."""

    finished: set[str] = field(default_factory=set)
    durations: dict[str, float] = field(default_factory=dict)
    failures: list[StemForgeError] = field(default_factory=list)


def batch_targets(
    targets: Sequence[ExportTarget],
    *,
    version_key: str,
) -> tuple[ExportTarget, ...]:
    """The outputs a batch exports for one version, in card order.

    ``"original"`` selects only the committed Separation's outputs; the master
    is never part of a batch. A Render version selects that set's outputs. A
    missing role is simply absent, so a two-output Separation exports two files.
    """
    if version_key == "original":
        selected = [target for target in targets if target.scope == "separation"]
    else:
        selected = [target for target in targets if target.render_key == version_key]
    roles_present = {target.role for target in selected if target.role in ALL_STEM_ROLES}
    order = {role: index for index, role in enumerate(presentation_roles(roles_present))}
    return tuple(sorted(selected, key=lambda target: order.get(target.role, len(order))))


def run_export_batch_job(
    ctx: JobContext,
    *,
    artifacts: ArtifactStore,
    media: MediaTool,
    source_id: str,
    targets: Sequence[ExportTarget],
    fmt: ExportFormat | str,
    destination_dir: Path,
    record: RecordOutcome,
    section: Section | None = None,
    template: str = DEFAULT_EXPORT_FILENAME_TEMPLATE,
    normalize: bool = False,
    plan: Sequence[ExportTarget] | None = None,
) -> Mapping[str, str]:
    """Export every target into one folder, recording each item as it finishes.

    A Section applies to every item unchanged; each target is validated against
    it first, so a target shorter than the Section is an item-level failure and
    the rest still run. Returns summary result keys on full success. A batch
    with any failed item finishes the rest and then fails with the first item's
    code; a destination-level failure and a cancel stop the batch and mark every
    item that was not written as not exported.

    ``plan`` is the full batch plan and defaults to ``targets``; a recovery
    subset passes both so one shared normalization gain still covers the whole
    set. ``normalize`` derives that gain from the Artifact set's recorded peak
    for a full-file batch, or measures every resolvable output in the plan when
    the manifest has none. A Section batch always measures every resolvable
    output's Section in the full plan, so its gain never comes from the set's
    whole-file peak. A measurement failure aborts retryably before item 1; a
    target that cannot be resolved or validated is already an item-level
    failure and is skipped.
    """
    if not targets:
        raise StemForgeError(
            errors.INTERNAL_UNEXPECTED,
            "the batch has no exportable outputs",
            detail="target",
        )
    full_plan = tuple(targets if plan is None else plan)
    if not full_plan:
        raise StemForgeError(
            errors.INTERNAL_UNEXPECTED,
            "the batch plan has no exportable outputs",
            detail="target",
        )
    export_format = ExportFormat(fmt)
    destination = Path(destination_dir).expanduser().absolute()
    total = len(targets)
    cancel = ctx.cancel
    log = ctx.log
    cancel.check()

    state = _RunState()
    _probe_targets(
        ctx,
        artifacts=artifacts,
        media=media,
        source_id=source_id,
        targets=targets,
        record=record,
        state=state,
        section=section,
    )

    if state.durations:
        required = required_export_space(sum(state.durations.values()))
        try:
            require_free_space(destination, required, floor=0)
        except StemForgeError:
            _mark_unwritten(targets, state=state, record=record, section=section)
            raise

    set_normalization: PeakNormalization | None = None
    item_progress = (0.0, 1.0)
    if normalize:
        if section is None:
            set_normalization = _recorded_set_normalization(
                artifacts,
                source_id=source_id,
                plan=full_plan,
            )
        if set_normalization is None:
            try:
                set_normalization = _measure_set_normalization(
                    ctx,
                    artifacts=artifacts,
                    media=media,
                    source_id=source_id,
                    plan=full_plan,
                    section=section,
                )
            except JobCancelled, StemForgeError:
                _mark_unwritten(targets, state=state, record=record, section=section)
                raise
            item_progress = (_MEASURING_SLICE, 1.0)

    written = 0
    for index, target in enumerate(targets):
        if target.key not in state.durations:
            continue
        cancel.check()
        detail = english_target_label(target.role, target.semitones, target.speed_percent)
        item_context = _item_context(
            ctx,
            index=index,
            total=total,
            detail=detail,
            label=target.label,
            progress_range=item_progress,
        )
        item_context.progress(
            0.0,
            stage=_stage(index, total),
            stage_code=STAGE_EXPORT_BATCH_ITEM,
            stage_context={"index": index + 1, "total": total},
            detail=detail,
            detail_code=target.label.key,
            detail_context=target.label.context,
        )
        try:
            result = run_export_job(
                item_context,
                artifacts=artifacts,
                media=media,
                source_id=source_id,
                target=target,
                fmt=export_format,
                destination_dir=destination,
                section=section,
                template=template,
                normalization=set_normalization,
            )
        except JobCancelled:
            _mark_unwritten(targets, state=state, record=record, section=section)
            raise
        except StemForgeError as exc:
            record(
                ExportBatchItemOutcome(
                    key=target.key,
                    label=target.label,
                    state=ExportBatchItemState.FAILED,
                    error=exc,
                    duration_s=_item_duration(target, state, section),
                    speed_percent=target.speed_percent,
                )
            )
            state.finished.add(target.key)
            state.failures.append(exc)
            log.warning(
                "batch item %s failed code=%s detail=%s",
                target.key,
                exc.code,
                exc.detail or "",
            )
            if exc.code in errors.EXPORT_BATCH_ABORT_CODES:
                _mark_unwritten(targets, state=state, record=record, section=section)
                raise
            continue
        record(
            ExportBatchItemOutcome(
                key=target.key,
                label=target.label,
                state=ExportBatchItemState.WRITTEN,
                path=result.path,
                duration_s=state.durations.get(target.key),
                speed_percent=target.speed_percent,
            )
        )
        state.finished.add(target.key)
        written += 1
        ctx.progress(
            _item_fraction(index, total, 1.0, item_progress),
            stage=_stage(index, total),
            stage_code=STAGE_EXPORT_BATCH_ITEM,
            stage_context={"index": index + 1, "total": total},
            detail=english_target_label(
                target.role,
                target.semitones,
                target.speed_percent,
            ),
            detail_code=target.label.key,
            detail_context=target.label.context,
        )

    if state.failures:
        first = state.failures[0]
        raise StemForgeError(
            first.code,
            "the batch export did not complete every file",
            retryable=first.retryable,
            detail=first.detail,
            context={
                **dict(first.context),
                "failed": len(state.failures),
                "written": written,
                "total": total,
            },
        )

    return {
        "destination": str(destination),
        "format": export_format.value,
        "files": str(written),
    }


def _probe_targets(
    ctx: JobContext,
    *,
    artifacts: ArtifactStore,
    media: MediaTool,
    source_id: str,
    targets: Sequence[ExportTarget],
    record: RecordOutcome,
    state: _RunState,
    section: Section | None,
) -> None:
    """Re-resolve and measure each target once for the free-space sum.

    Re-resolution at run time follows a fresh Separation instead of the paths
    the sheet saw, exactly like a single Export. A target that is already gone
    or unreadable is an item-level failure: the rest of the batch still runs,
    and the failed item's place in the plan stays visible in the results list.
    A Section replaces each target's whole length in that sum, and a target too
    short for the Section is the same item-level validation failure.
    """
    for target in targets:
        ctx.cancel.check()
        try:
            resolved = resolve_export_target(
                artifacts,
                source_id=source_id,
                key=target.key,
                title=target.title,
            )
            if resolved is None:
                raise StemForgeError(
                    errors.MEDIA_PROBE_FAILED,
                    "the selected export target is no longer available",
                    detail="target",
                    context={"source_id": source_id, "target": target.key},
                )
            info = media.probe(resolved.path)
            if info.duration_s <= 0:
                raise StemForgeError(
                    errors.MEDIA_PROBE_FAILED,
                    "the selected export target has no measurable duration",
                    detail="duration",
                    context={"path": str(resolved.path)},
                )
            fitted = validated_section(section, duration_s=info.duration_s, path=resolved.path)
        except StemForgeError as exc:
            record(
                ExportBatchItemOutcome(
                    key=target.key,
                    label=target.label,
                    state=ExportBatchItemState.FAILED,
                    error=exc,
                    duration_s=_item_duration(target, state, section),
                    speed_percent=target.speed_percent,
                )
            )
            state.finished.add(target.key)
            state.failures.append(exc)
            continue
        state.durations[target.key] = (
            info.duration_s
            if fitted is None
            else section_length_samples(fitted) / SECTION_SAMPLE_RATE
        )


def _recorded_set_normalization(
    artifacts: ArtifactStore,
    *,
    source_id: str,
    plan: Sequence[ExportTarget],
) -> PeakNormalization | None:
    """Derive the shared normalization gain from the manifest's recorded peak.

    Returns the normalization, or ``None`` when the manifest has no usable peak
    and the caller must measure the full plan. A recorded ``None`` is a silent
    set: zero gain and a null measured peak, with no measurement pass. An
    absent key, or a value that is not a finite number, also asks the caller to
    measure.
    """
    first = plan[0]
    artifact: SeparationArtifact | RenderArtifact | None
    if first.scope == "separation":
        artifact = artifacts.find_separation(source_id)
    elif first.render_key is not None:
        artifact = artifacts.find_render(first.render_key)
        if artifact is not None and artifact.source_id != source_id:
            artifact = None
    else:
        artifact = None
    if artifact is None or "peak_dbfs" not in artifact.manifest:
        return None
    recorded = artifact.manifest["peak_dbfs"]
    if recorded is None:
        return PeakNormalization.from_peak(None)
    if isinstance(recorded, bool) or not isinstance(recorded, (int, float)):
        return None
    peak = float(recorded)
    if not math.isfinite(peak):
        if peak == float("-inf"):
            return PeakNormalization.from_peak(None)
        return None
    return PeakNormalization.from_peak(peak + artifact.gain_db)


def _measure_set_normalization(
    ctx: JobContext,
    *,
    artifacts: ArtifactStore,
    media: MediaTool,
    source_id: str,
    plan: Sequence[ExportTarget],
    section: Section | None,
) -> PeakNormalization:
    """Measure every resolvable target in the full plan and return one shared gain.

    The measurement applies each target's presentation gain, so the gain this
    returns brings the loudest post-gain sample to the shared target. A target
    that no longer resolves, has no measurable duration, or cannot fit the
    Section is already an item-level failure, so this pre-pass skips it and
    measures the rest; one gone file must not abort the batch before item 1.
    A measurement failure still aborts the Job retryably before item 1,
    because measuring a partial plan would silently change the balance.
    """
    peaks: list[float] = []
    total = len(plan)
    for index, target in enumerate(plan):
        ctx.cancel.check()
        detail = english_target_label(target.role, target.semitones, target.speed_percent)
        ctx.progress(
            _MEASURING_SLICE * index / total,
            stage=STAGE_MEASURING_PEAKS,
            stage_code=STAGE_EXPORT_MEASURING_PEAKS,
            detail=detail,
            detail_code=target.label.key,
            detail_context=target.label.context,
        )
        try:
            resolved = resolve_export_target(
                artifacts,
                source_id=source_id,
                key=target.key,
                title=target.title,
            )
            if resolved is None:
                raise StemForgeError(
                    errors.MEDIA_PROBE_FAILED,
                    "the selected export target is no longer available",
                    detail="target",
                    context={"source_id": source_id, "target": target.key},
                )
            info = media.probe(resolved.path)
            if info.duration_s <= 0:
                raise StemForgeError(
                    errors.MEDIA_PROBE_FAILED,
                    "the selected export target has no measurable duration",
                    detail="duration",
                    context={"path": str(resolved.path)},
                )
            fitted = validated_section(section, duration_s=info.duration_s, path=resolved.path)
        except StemForgeError as exc:
            ctx.log.warning(
                "batch set measurement skips target %s code=%s detail=%s",
                target.key,
                exc.code,
                exc.detail or "",
            )
            continue
        peaks.append(
            media.measure_peak(
                resolved.path,
                section=fitted,
                gain_db=resolved.gain_db,
                cancel=ctx.cancel,
                log=ctx.log,
            )
        )
    return PeakNormalization.from_peak(max_peak_dbfs(peaks))


def _item_fraction(
    index: int,
    total: int,
    internal: float,
    progress_range: tuple[float, float],
) -> float:
    """Map one item's internal fraction into the slice the batch reserved for it."""
    start, end = progress_range
    clamped = min(1.0, max(0.0, internal))
    return start + (end - start) * (index + clamped) / total


def _mark_unwritten(
    targets: Sequence[ExportTarget],
    *,
    state: _RunState,
    record: RecordOutcome,
    section: Section | None,
) -> None:
    """Record every item without a final state as not exported."""
    for target in targets:
        if target.key in state.finished:
            continue
        record(
            ExportBatchItemOutcome(
                key=target.key,
                label=target.label,
                state=ExportBatchItemState.NOT_EXPORTED,
                duration_s=_item_duration(target, state, section),
                speed_percent=target.speed_percent,
            )
        )


def _item_duration(
    target: ExportTarget,
    state: _RunState,
    section: Section | None,
) -> float | None:
    """The probed item length, or the Section's shared length before a probe."""
    return state.durations.get(target.key, _section_duration(section) or target.duration_s)


def _section_duration(section: Section | None) -> float | None:
    if section is None:
        return None
    return section_length_samples(section) / SECTION_SAMPLE_RATE


def _item_context(
    ctx: JobContext,
    *,
    index: int,
    total: int,
    detail: str,
    label: LabelRef,
    progress_range: tuple[float, float] = (0.0, 1.0),
) -> JobContext:
    """A per-item context that maps the item's progress into the batch's slice."""

    def update(progress: Progress) -> None:
        overall = _item_fraction(index, total, progress.fraction, progress_range)
        ctx.progress(
            overall,
            stage=_stage(index, total),
            stage_code=STAGE_EXPORT_BATCH_ITEM,
            stage_context={"index": index + 1, "total": total},
            detail=detail,
            detail_code=label.key,
            detail_context=label.context,
        )

    return JobContext(
        job_id=ctx.job_id,
        kind=ctx.kind,
        cancel=ctx.cancel,
        log=ctx.log,
        update=update,
    )


def _stage(index: int, total: int) -> str:
    return f"{index + 1} of {total}"
