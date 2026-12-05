"""Pitch Job: render one immutable set from the master or every committed Stem.

One function, :func:`run_pitch_job`, owns everything a Render action produces:
the shifted original, or each shifted Stem the committed Separation produced
plus the summed shifted Instrumental. It composes the
:class:`~stemforge.engines.pitch.PitchEngine` adapter and the
:class:`~stemforge.artifacts.ArtifactStore`, writes into
``staging/<job_id>/``, measures each output's peak and Waveform envelope in one
decode, records one shared presentation gain, writes one sidecar per output,
encodes the previews from the unattenuated float32 masters, writes the manifest
last, and promotes the directory with one atomic rename. A cancel or failure
removes the whole staging directory, so no partial render becomes visible.

Identity: ``renders/<render_key>/`` with ``render_key`` over the source id, the
scope (``original`` or ``stems``), the pitch and Speed pair, the sorted input
hashes, and the engine version/preset. A master render therefore can never
satisfy a stems request, even at the same pair. Speed enters the identity only
when it is not ``100``, so pre-Speed render keys stay valid.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from stemforge.artifacts import (
    ArtifactStore,
    RenderArtifact,
    estimate_render_bytes,
    free_space_requirement,
    require_free_space,
)
from stemforge.domain.display import role_label_key
from stemforge.domain.models import RenderScope
from stemforge.domain.progress import (
    DETAIL_PITCH_CACHED_RENDER,
    DETAIL_PITCH_MEASURING_PEAK,
    DETAIL_PITCH_ORIGINAL,
    DETAIL_PITCH_SHIFT_STEM,
    DETAIL_PITCH_SUMMING_NON_VOCAL,
    DETAIL_PITCH_WRITING_MANIFEST,
    STAGE_PITCH_DONE,
    STAGE_PITCH_GAIN,
    STAGE_PITCH_INSTRUMENTAL,
    STAGE_PITCH_PREVIEWS,
    STAGE_PITCH_PROCESSING,
    STAGE_PITCH_PROFILE,
    STAGE_PITCH_SAVING,
    STAGE_PITCH_STUDYING,
    STAGE_PITCH_VALIDATING,
    CodedText,
    context_progress,
)
from stemforge.domain.roles import INSTRUMENTAL_ROLE, non_vocal_roles
from stemforge.domain.waveform import (
    WAVEFORM_ROLE_SUFFIX,
    Waveform,
    waveform_role,
    waveform_sidecar_name,
)
from stemforge.engines.media import CANONICAL_CHANNELS, CANONICAL_SAMPLE_RATE, MediaTool
from stemforge.engines.pitch import (
    ENGINE_NAME,
    ENGINE_PRESET,
    FORMANT_PRESERVED,
    NEUTRAL_SPEED_PERCENT,
    WINDOW,
    PitchEngine,
    ProgressSink,
    file_sha256,
    render_key_for,
    validate_pitch_pair,
)
from stemforge.jobs.job import JobContext
from stemforge.pipeline.gain import max_peak_dbfs, presentation_gain
from stemforge.pipeline.waveform import write_waveform_sidecar

ORIGINAL_ROLE: Final = "original"

# Stems are shifted first; summing, gain, and previews share the remainder.
SHIFT_SHARE: Final = 0.80
INSTRUMENTAL_SHARE: Final = 0.04
GAIN_SHARE: Final = 0.05
PREVIEW_SHARE: Final = 0.10

STAGE_INSTRUMENTAL: Final = "Instrumental"
STAGE_GAIN: Final = "Gain"
STAGE_PREVIEWS: Final = "Previews"
STAGE_SAVING: Final = "Saving"
STAGE_DONE: Final = "Done"

_STAGE_CODE_BY_TEXT: Final[Mapping[str, str]] = {
    "Studying": STAGE_PITCH_STUDYING,
    "Calculating profile": STAGE_PITCH_PROFILE,
    "Processing": STAGE_PITCH_PROCESSING,
    "Validating": STAGE_PITCH_VALIDATING,
    STAGE_INSTRUMENTAL: STAGE_PITCH_INSTRUMENTAL,
    STAGE_GAIN: STAGE_PITCH_GAIN,
    STAGE_PREVIEWS: STAGE_PITCH_PREVIEWS,
    STAGE_SAVING: STAGE_PITCH_SAVING,
    STAGE_DONE: STAGE_PITCH_DONE,
}


@dataclass(frozen=True, slots=True)
class PitchInput:
    """One artifact the render reads, named by its role in the set."""

    role: str
    path: Path
    artifact: str


@dataclass(frozen=True, slots=True)
class PitchRenderSet:
    """What one Render action produced, resolved for the UI and exporters.

    ``speed_percent`` and ``duration_s`` describe the rendered set; a
    version-1 artifact carries no recorded duration, so it reads as ``None``.
    """

    artifact: RenderArtifact
    scope: RenderScope
    semitones: int
    speed_percent: int
    duration_s: float | None
    gain_db: float
    masters: Mapping[str, Path]
    previews: Mapping[str, Path]

    def master(self, role: str) -> Path | None:
        return self.masters.get(role)

    def preview(self, role: str) -> Path | None:
        return self.previews.get(role)


def run_pitch_job(
    ctx: JobContext,
    *,
    artifacts: ArtifactStore,
    pitch: PitchEngine,
    media: MediaTool,
    source_id: str,
    semitones: int,
    scope: RenderScope | str,
    speed_percent: int = NEUTRAL_SPEED_PERCENT,
    title: str | None = None,
    artist: str | None = None,
) -> PitchRenderSet:
    """Render one pitch and Speed pair and return the committed artifact.

    ``semitones`` is an integer in ``-12...+12`` and ``speed_percent`` an
    integer in ``50...150``. The ``(0, 100)`` pair is the Original and is
    rejected; ``0`` semitones is valid at every other Speed. ``scope`` is
    ``original`` (the canonical master) or ``stems`` (every Stem the committed
    Separation produced plus the summed shifted Instrumental). Every output
    commits a Waveform sidecar listed before the manifest. Rendering an
    already-cached key returns the existing set without staging another. A
    cancel or failure discards ``staging/<job_id>/`` before the exception
    leaves.
    """
    shift, speed = validate_pitch_pair(semitones, speed_percent)
    resolved_scope = RenderScope(scope)
    cancel = ctx.cancel
    log = ctx.log
    emit = context_progress(ctx, _STAGE_CODE_BY_TEXT)
    cancel.check()

    source = artifacts.find_source(source_id, verify_hashes=True)
    if source is None:
        raise ValueError(f"source is not committed: {source_id}")
    canonical = source.canonical_path
    if canonical is None:
        raise ValueError(f"source has no canonical audio: {source_id}")

    inputs = _resolve_inputs(artifacts, source_id, resolved_scope, canonical)
    input_hashes = {item.role: file_sha256(item.path) for item in inputs}
    engine_version = pitch.version
    render_key = render_key_for(
        source_id=source_id,
        scope=resolved_scope,
        semitones=shift,
        speed_percent=speed,
        input_hashes=list(input_hashes.values()),
        engine_version=engine_version,
    )

    existing = artifacts.find_render(render_key, verify_hashes=True)
    if existing is not None:
        artifacts.touch_render(render_key)
        emit(
            1.0,
            STAGE_DONE,
            CodedText("this render set already exists", code=DETAIL_PITCH_CACHED_RENDER),
        )
        return _render_set(existing, resolved_scope, shift, existing.gain_db)

    # One master or one WAV plus preview per Separation output; the cache
    # reserves the same estimate before staging the set. A slowed render plays
    # longer than its input, so the estimate uses the rendered duration.
    expected_outputs = 1 if resolved_scope is RenderScope.ORIGINAL else len(inputs) + 1
    input_duration_s = media.probe(canonical).duration_s
    rendered_duration_s = input_duration_s * NEUTRAL_SPEED_PERCENT / speed
    estimate = estimate_render_bytes(rendered_duration_s, outputs=expected_outputs)
    require_free_space(artifacts.root, free_space_requirement(estimate))
    artifacts.enforce_cap(estimate)

    staging = artifacts.stage(ctx.job_id)
    committed = False
    try:
        outputs: dict[str, Path] = {}
        total = len(inputs)
        for index, item in enumerate(inputs):
            cancel.check()
            start = index / total * SHIFT_SHARE
            span = SHIFT_SHARE / total
            detail: str | CodedText = (
                CodedText(
                    f"stem {index + 1} of {total}",
                    code=DETAIL_PITCH_SHIFT_STEM,
                    context={"index": index + 1, "total": total},
                )
                if resolved_scope is RenderScope.STEMS
                else CodedText("original", code=DETAIL_PITCH_ORIGINAL)
            )
            destination = staging / f"{item.role}.wav"
            pitch.shift(
                item.path,
                destination,
                semitones=shift,
                speed_percent=speed,
                cancel=cancel,
                log=log,
                progress=_scaled(emit, start=start, span=span, detail=detail),
            )
            outputs[item.role] = destination

        if resolved_scope is RenderScope.STEMS:
            cancel.check()
            emit(
                SHIFT_SHARE,
                STAGE_INSTRUMENTAL,
                CodedText(
                    "summing the shifted non-vocal stems",
                    code=DETAIL_PITCH_SUMMING_NON_VOCAL,
                ),
            )
            instrumental = staging / f"{INSTRUMENTAL_ROLE}.wav"
            pitch.sum_stems(
                [outputs[role] for role in non_vocal_roles(item.role for item in inputs)],
                instrumental,
                cancel=cancel,
                log=log,
            )
            outputs[INSTRUMENTAL_ROLE] = instrumental

        emit(
            SHIFT_SHARE + INSTRUMENTAL_SHARE,
            STAGE_GAIN,
            CodedText("measuring the set peak", code=DETAIL_PITCH_MEASURING_PEAK),
        )
        peaks: dict[str, float] = {}
        for role, path in outputs.items():
            cancel.check()
            measurement = media.measure_waveform(path, cancel=cancel, log=log)
            peaks[role] = measurement.peak_dbfs
            write_waveform_sidecar(
                staging / waveform_sidecar_name(role),
                Waveform(duration_s=measurement.duration_s, peaks=measurement.peaks),
            )
        gain_db = presentation_gain(peaks.values())

        preview_start = SHIFT_SHARE + INSTRUMENTAL_SHARE + GAIN_SHARE
        preview_end = preview_start + PREVIEW_SHARE
        emit(preview_start, STAGE_PREVIEWS, "")
        preview_title, preview_artist = _source_tags(source.manifest, title, artist)
        files: list[Mapping[str, object]] = []
        for index, (role, path) in enumerate(outputs.items()):
            cancel.check()
            preview = staging / f"{role}.mp3"
            media.encode_preview(
                path,
                preview,
                gain_db=gain_db,
                title=preview_title,
                artist=preview_artist,
                cancel=cancel,
                log=log,
            )
            files.append(_file_entry(path, role))
            files.append(_file_entry(preview, f"{role}_preview"))
            files.append(_file_entry(staging / waveform_sidecar_name(role), waveform_role(role)))
            emit(
                preview_start + (preview_end - preview_start) * (index + 1) / len(outputs),
                STAGE_PREVIEWS,
                CodedText(role, code=role_label_key(role)),
            )

        manifest = _manifest(
            source_id=source_id,
            render_key=render_key,
            scope=resolved_scope,
            semitones=shift,
            speed_percent=speed,
            duration_s=rendered_duration_s,
            engine_version=engine_version,
            gain_db=gain_db,
            peaks=peaks,
            inputs=inputs,
            input_hashes=input_hashes,
            files=files,
        )
        emit(
            preview_end,
            STAGE_SAVING,
            CodedText("writing the manifest", code=DETAIL_PITCH_WRITING_MANIFEST),
        )
        artifact = artifacts.commit_render(staging, render_key, manifest)
        committed = True
        emit(1.0, STAGE_DONE, "")
        return _render_set(artifact, resolved_scope, shift, gain_db)
    except BaseException:
        if not committed:
            try:
                artifacts.discard_staging(ctx.job_id)
            except Exception:
                log.warning("could not discard staging for %s", ctx.job_id, exc_info=True)
        raise


def find_pitch_render(
    artifacts: ArtifactStore,
    *,
    source_id: str,
    semitones: int,
    speed_percent: int = NEUTRAL_SPEED_PERCENT,
    scope: RenderScope | str,
) -> PitchRenderSet | None:
    """Find the newest committed set for a (source, pair, scope) request.

    Scope is part of the query, so a master render never answers a stems
    request. Speed is too, so a neutral set never answers a slowed request at
    the same semitones; a version-1 manifest reads as neutral.
    """
    resolved_scope = RenderScope(scope)
    matches = [
        artifact
        for artifact in artifacts.iter_renders()
        if artifact.source_id == source_id
        and artifact.manifest.get("scope") == resolved_scope.value
        and artifact.manifest.get("semitones") == semitones
        and artifact.speed_percent == speed_percent
    ]
    if not matches:
        return None
    newest = max(matches, key=lambda artifact: artifact.created_at)
    return _render_set(newest, resolved_scope, semitones, newest.gain_db)


# ---------------------------------------------------------------------------
# Internals
# ---------------------------------------------------------------------------


def _resolve_inputs(
    artifacts: ArtifactStore,
    source_id: str,
    scope: RenderScope,
    canonical: Path,
) -> list[PitchInput]:
    if scope is RenderScope.ORIGINAL:
        return [PitchInput(ORIGINAL_ROLE, canonical, "canonical.wav")]
    separation = artifacts.find_separation(source_id, verify_hashes=True)
    if separation is None:
        raise ValueError(f"stems are not available for this source: {source_id}")
    inputs: list[PitchInput] = []
    for role in separation.stem_roles:
        path = separation.path_for(role)
        if path is None:
            raise ValueError(f"the separation is missing the {role} stem: {source_id}")
        inputs.append(PitchInput(role, path, f"stems/{role}.wav"))
    return inputs


def _scaled(
    sink: ProgressSink,
    *,
    start: float,
    span: float,
    detail: str,
) -> ProgressSink:
    def scaled(fraction: float, stage: str, _detail: str) -> None:
        sink(min(1.0, max(0.0, start + span * fraction)), stage, detail)

    return scaled


def _source_tags(
    manifest: Mapping[str, object], title: str | None, artist: str | None
) -> tuple[str, str]:
    metadata = manifest.get("metadata")
    values = metadata if isinstance(metadata, dict) else {}
    resolved_title = title if title is not None else _text(values.get("title"))
    resolved_artist = artist if artist is not None else _text(values.get("artist"))
    return resolved_title, resolved_artist


def _text(value: object) -> str:
    return value if isinstance(value, str) else ""


def _file_entry(path: Path, role: str) -> Mapping[str, object]:
    return {
        "path": path.name,
        "role": role,
        "size": path.stat().st_size,
        "sha256": file_sha256(path),
    }


def _manifest(
    *,
    source_id: str,
    render_key: str,
    scope: RenderScope,
    semitones: int,
    speed_percent: int,
    duration_s: float,
    engine_version: str,
    gain_db: float,
    peaks: Mapping[str, float],
    inputs: Sequence[PitchInput],
    input_hashes: Mapping[str, str],
    files: Sequence[Mapping[str, object]],
) -> dict[str, object]:
    return {
        "kind": "render",
        "source_id": source_id,
        "render_key": render_key,
        "scope": scope.value,
        "semitones": semitones,
        "speed_percent": speed_percent,
        "duration_s": duration_s,
        "engine": ENGINE_NAME,
        "engine_version": engine_version,
        "preset": ENGINE_PRESET,
        "sample_rate": CANONICAL_SAMPLE_RATE,
        "channels": CANONICAL_CHANNELS,
        "formant": FORMANT_PRESERVED,
        "window": WINDOW,
        "gain_db": gain_db,
        "peak_dbfs": max_peak_dbfs(peaks.values()),
        "validation": {"ok": True},
        "inputs": [
            {"role": item.role, "artifact": item.artifact, "sha256": input_hashes[item.role]}
            for item in inputs
        ],
        "files": list(files),
    }


def _render_set(
    artifact: RenderArtifact,
    scope: RenderScope,
    semitones: int,
    gain_db: float,
) -> PitchRenderSet:
    masters: dict[str, Path] = {}
    previews: dict[str, Path] = {}
    for entry in artifact.files:
        if entry.role is None:
            continue
        if entry.role.endswith("_preview"):
            previews[entry.role.removesuffix("_preview")] = artifact.directory / entry.path
        elif entry.role.endswith(WAVEFORM_ROLE_SUFFIX):
            continue
        else:
            masters[entry.role] = artifact.directory / entry.path
    return PitchRenderSet(
        artifact=artifact,
        scope=scope,
        semitones=semitones,
        speed_percent=artifact.speed_percent,
        duration_s=artifact.duration_s,
        gain_db=gain_db,
        masters=masters,
        previews=previews,
    )
