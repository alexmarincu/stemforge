"""Export Job: encode, verify tags, and atomically write at the destination.

One Export Job reads one committed artifact (the master, one stem, the
Instrumental, or one member of a pitch render set), encodes WAV 24 / FLAC 24 /
MP3 320 with the record-driven tags and the import cover, and writes the result
beside the user's chosen destination. The chosen set's recorded presentation
gain (ADR 0002) is applied once. On request the Job also peak-normalizes the
derived copy (ADR 0025): it measures the exact audio after the Section cut and
the Presentation gain, then the encoder applies both gains once. The manifest
records the Artifact set's Presentation gain separately from the normalization
gain.

The encoder writes inside ``staging/<job_id>/`` first. The destination sees only
``<final-name>.partial``; after a successful copy, ``fsync``, and collision-safe
rename, that partial becomes the final file. Every handled failure, cancel, or
validation error removes the partial and leaves no final file. A hard crash is
the one documented exception.
"""

from __future__ import annotations

import contextlib
import errno
import hashlib
import json
import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Final
from uuid import uuid4

from stemforge import errors
from stemforge.artifacts import (
    ArtifactStore,
    RenderArtifact,
    SeparationArtifact,
    SourceArtifact,
    require_free_space,
)
from stemforge.domain.cancellation import CancelToken
from stemforge.domain.display import (
    EXPORT_SHIFTED_LABEL_KEY,
    EXPORT_SHIFTED_SPEED_LABEL_KEY,
    EXPORT_SPEED_LABEL_KEY,
    LabelRef,
    role_label_key,
)
from stemforge.domain.export_template import DEFAULT_EXPORT_FILENAME_TEMPLATE
from stemforge.domain.models import NEUTRAL_SPEED_PERCENT, RenderScope
from stemforge.domain.progress import (
    DETAIL_EXPORT_CHECKING_DESTINATION,
    DETAIL_EXPORT_VERIFYING_TAGS,
    DETAIL_EXPORT_WRITING_FILE,
    STAGE_EXPORT_ENCODING,
    STAGE_EXPORT_MEASURING_PEAK,
    STAGE_EXPORT_TAGGING,
    STAGE_EXPORT_WRITING,
    CodedText,
    context_progress,
)
from stemforge.domain.roles import (
    ALL_OUTPUT_ROLES,
    ALL_STEM_ROLES,
    INSTRUMENTAL_ROLE,
    STEM_ROLES,
)
from stemforge.domain.section import (
    SECTION_MIN_SAMPLES,
    SECTION_SAMPLE_RATE,
    Section,
    section_length_samples,
)
from stemforge.engines.media import (
    EXPORT_TAG_FIELDS,
    WAV_TAG_FIELDS,
    CanonicalMetadata,
    ExportFormat,
    MediaInfo,
    MediaTool,
)
from stemforge.errors import StemForgeError
from stemforge.jobs.job import JobContext
from stemforge.pipeline.export_names import (
    ROLE_LABELS,
    destination_base_name,
    export_filename,
    render_export_base_name,
    required_export_space,
    section_suffix,
    unique_export_path,
)
from stemforge.pipeline.gain import PEAK_TARGET_DBFS, normalization_gain

__all__ = [
    "INSTRUMENTAL_ROLE",
    "STAGE_ENCODING",
    "STAGE_MEASURING_PEAK",
    "STAGE_TAGGING",
    "STAGE_WRITING",
    "STEM_ROLES",
    "ExportResult",
    "ExportTarget",
    "PeakNormalization",
    "encode_export_target",
    "english_target_label",
    "export_targets",
    "resolve_export_target",
    "run_export_job",
    "validated_section",
]

ORIGINAL_ROLE: Final = "original"


def english_target_label(
    role: str,
    semitones: int = 0,
    speed_percent: int = NEUTRAL_SPEED_PERCENT,
) -> str:
    """The English detail text a Job snapshot keeps for logs and the CLI.

    It is not display copy: the UI resolves ``label`` through the catalogue. A
    neutral pair keeps the role-only or role-and-pitch text; a non-neutral Speed
    appends the percentage after the transformed dimensions.
    """
    label = ROLE_LABELS.get(role, role.replace("_", " ").title())
    if semitones:
        label += f" {semitones:+d} st"
    if speed_percent != NEUTRAL_SPEED_PERCENT:
        label += f" \u00b7 {speed_percent}%"
    return label


STAGE_ENCODING: Final = "Encoding"
STAGE_MEASURING_PEAK: Final = "Measuring peak"
STAGE_TAGGING: Final = "Tagging"
STAGE_WRITING: Final = "Writing file"

_STAGE_CODE_BY_TEXT: Final[Mapping[str, str]] = {
    STAGE_ENCODING: STAGE_EXPORT_ENCODING,
    STAGE_MEASURING_PEAK: STAGE_EXPORT_MEASURING_PEAK,
    STAGE_TAGGING: STAGE_EXPORT_TAGGING,
    STAGE_WRITING: STAGE_EXPORT_WRITING,
}

_COPY_CHUNK_BYTES: Final = 1024 * 1024
_DISK_FULL_ERRNOS: Final = frozenset({errno.ENOSPC, getattr(errno, "EDQUOT", errno.ENOSPC)})


@dataclass(frozen=True, slots=True)
class ExportTarget:
    """One selectable artifact for Export, already resolved for the UI."""

    source_id: str
    key: str
    role: str
    path: Path
    gain_db: float
    semitones: int
    scope: str
    render_key: str | None
    title: str
    speed_percent: int = NEUTRAL_SPEED_PERCENT
    duration_s: float | None = None
    label: LabelRef = field(default_factory=LabelRef)

    @property
    def base_name(self) -> str:
        """The base name under the shipped default template."""
        return self.base_name_for(None)

    def base_name_for(
        self,
        section: Section | None,
        *,
        template: str = DEFAULT_EXPORT_FILENAME_TEMPLATE,
    ) -> str:
        """The base name under ``template`` for a full Export or a Section Export.

        ``section`` supplies the boundaries the ``{section}`` token renders;
        where the template does not place that token, the boundaries do not
        appear in the name.
        """
        suffix = (
            None if section is None else section_suffix(section.start_sample, section.end_sample)
        )
        return render_export_base_name(
            self.title,
            role=self.role,
            semitones=self.semitones,
            speed_percent=self.speed_percent,
            section_suffix=suffix,
            template=template,
        )

    def file_name(
        self,
        suffix: str,
        *,
        section: Section | None = None,
        collision: int = 1,
        template: str = DEFAULT_EXPORT_FILENAME_TEMPLATE,
    ) -> str:
        """The full name the final writer would use for this target and format."""
        return export_filename(
            self.base_name_for(section, template=template),
            suffix,
            collision=collision,
        )


@dataclass(frozen=True, slots=True)
class PeakNormalization:
    """The gain and measured peak of one peak-normalized selection.

    ``gain_db`` is what the encoder adds on top of the set's presentation gain;
    it is ``0.0`` for a silent selection, whose ``peak_dbfs`` is ``None``.
    """

    gain_db: float
    peak_dbfs: float | None

    @classmethod
    def from_peak(cls, peak_dbfs: float | None) -> PeakNormalization:
        """The normalization for one measured post-gain peak.

        ``None`` and ``-inf`` are digital silence: zero gain and no measured
        peak. Any other finite peak gets the gain that brings it to the shared
        target. NaN and ``+inf`` are measurement bugs, not silence, so
        :func:`normalization_gain` rejects them.
        """
        if peak_dbfs is None or peak_dbfs == float("-inf"):
            return cls(gain_db=0.0, peak_dbfs=None)
        return cls(gain_db=normalization_gain(peak_dbfs), peak_dbfs=peak_dbfs)


@dataclass(frozen=True, slots=True)
class ExportResult:
    """The committed file, its measured facts, and the export manifest."""

    path: Path
    fmt: ExportFormat
    source_id: str
    target_key: str
    gain_db: float
    normalization_gain_db: float
    applied_gain_db: float
    duration_s: float
    size_bytes: int
    sha256: str
    metadata: Mapping[str, str]
    cover: Path | None
    manifest: Mapping[str, object]


def export_targets(
    artifacts: ArtifactStore,
    *,
    source_id: str,
    title: str | None = None,
) -> tuple[ExportTarget, ...]:
    """Every existing, valid selection for one Source, in display order.

    The master is first, then the unshifted Stems and Instrumental, then pitch
    render sets newest-first (their original or each shifted member). A missing
    or invalid manifest and a missing file simply omit that target.
    """
    source = artifacts.find_source(source_id)
    if source is None:
        return ()
    resolved_title = title or _record_title(source.manifest, source_id)

    targets: list[ExportTarget] = []
    master = _master_target(source, resolved_title)
    if master is not None:
        targets.append(master)
    separation = artifacts.find_separation(source_id)
    if separation is not None:
        targets.extend(_separation_targets(separation, resolved_title))
    for render in sorted(
        (item for item in artifacts.iter_renders() if item.source_id == source_id),
        key=lambda item: item.created_at,
        reverse=True,
    ):
        targets.extend(_render_targets(render, resolved_title))
    return tuple(targets)


def resolve_export_target(
    artifacts: ArtifactStore,
    *,
    source_id: str,
    key: str,
    title: str | None = None,
    verify_hashes: bool = False,
) -> ExportTarget | None:
    """Resolve one target key against the current manifests, or return ``None``.

    A Job calls this again when it runs, so a queued Export follows the current
    committed set and never trusts a path that was deleted in the meantime.
    ``verify_hashes=True`` is the Job's deep verification of the file it is about
    to encode; the UI's enumeration stays metadata-only.
    """
    source = artifacts.find_source(source_id, verify_hashes=verify_hashes)
    if source is None:
        return None
    resolved_title = title or _record_title(source.manifest, source_id)

    if key == "master":
        return _master_target(source, resolved_title)
    if key == INSTRUMENTAL_ROLE:
        separation = artifacts.find_separation(source_id, verify_hashes=verify_hashes)
        return (
            _separation_target(separation, INSTRUMENTAL_ROLE, resolved_title)
            if separation is not None
            else None
        )
    if key.startswith("stem:"):
        role = key.removeprefix("stem:")
        if role not in ALL_STEM_ROLES:
            return None
        separation = artifacts.find_separation(source_id, verify_hashes=verify_hashes)
        return (
            _separation_target(separation, role, resolved_title) if separation is not None else None
        )
    if key.startswith("render:"):
        parts = key.split(":")
        if len(parts) != 3:
            return None
        _, render_key, role = parts
        render = artifacts.find_render(render_key, verify_hashes=verify_hashes)
        if render is None or render.source_id != source_id:
            return None
        return _render_target(render, role, resolved_title)
    return None


def run_export_job(
    ctx: JobContext,
    *,
    artifacts: ArtifactStore,
    media: MediaTool,
    source_id: str,
    target: ExportTarget | str,
    fmt: ExportFormat | str,
    destination_dir: Path,
    destination_name: str | None = None,
    section: Section | None = None,
    template: str = DEFAULT_EXPORT_FILENAME_TEMPLATE,
    normalize: bool = False,
    normalization: PeakNormalization | None = None,
) -> ExportResult:
    """Encode one selection and atomically write it to ``destination_dir``.

    ``target`` accepts the value from :func:`export_targets` or its stable key.
    ``destination_name`` is the save dialog's chosen filename; when omitted the
    target's base name is rendered from ``template``. A Section cuts the selected
    artifact before the set's gain is applied and supplies the ``{section}``
    token; the template decides where, or whether, its boundaries appear. The
    destination directory must already exist and be writable; the Job never
    creates a directory on the user's behalf. Free space is checked against the
    encoded length — the Section length for a Section export — before any
    destination file is touched. ``normalize`` measures the exact audio this
    Export will write and lifts it to :data:`PEAK_TARGET_DBFS`; a supplied
    ``normalization`` is used instead, which lets a batch apply one measured
    gain without measuring each item.
    """
    export_format = ExportFormat(fmt)
    target_key = target.key if isinstance(target, ExportTarget) else str(target)
    target_title = target.title if isinstance(target, ExportTarget) else None
    cancel = ctx.cancel
    cancel.check()

    resolved = resolve_export_target(
        artifacts,
        source_id=source_id,
        key=target_key,
        title=target_title,
        verify_hashes=True,
    )
    if resolved is None:
        raise StemForgeError(
            errors.MEDIA_PROBE_FAILED,
            "the selected export target is no longer available",
            detail="target",
            context={"source_id": source_id, "target": target_key},
        )

    source = artifacts.find_source(source_id)
    if source is None:
        raise ValueError(f"source is not committed: {source_id}")

    return encode_export_target(
        ctx,
        artifacts=artifacts,
        media=media,
        source=source,
        target=resolved,
        fmt=export_format,
        destination_dir=destination_dir,
        destination_name=destination_name,
        section=section,
        template=template,
        normalize=normalize,
        normalization=normalization,
    )


def encode_export_target(
    ctx: JobContext,
    *,
    artifacts: ArtifactStore,
    media: MediaTool,
    source: SourceArtifact,
    target: ExportTarget,
    fmt: ExportFormat,
    destination_dir: Path,
    destination_name: str | None = None,
    section: Section | None = None,
    progress: tuple[float, float] = (0.0, 1.0),
    extra_manifest: Mapping[str, object] | None = None,
    staging: Path | None = None,
    template: str = DEFAULT_EXPORT_FILENAME_TEMPLATE,
    normalize: bool = False,
    normalization: PeakNormalization | None = None,
) -> ExportResult:
    """Probe, encode, verify, hash, and commit one already-resolved target.

    The target is a value: a normal Export resolves it from the committed
    manifests, while a Mixdown hands over a synthetic target whose path is its
    staged lossless mix. This seam owns the destination check, the encoder and
    its tag/cover verification, the atomic write, and the manifest. ``progress``
    maps the internal fractions (checking, encoding, tagging, writing) linearly
    into the caller's Job slice. ``extra_manifest`` is merged at the manifest's
    top level so a derived copy can record its own derivation. Peak
    normalization is applied after the Section cut and the set's presentation
    gain, and the encoder applies both gains once.
    """
    export_format = ExportFormat(fmt)
    cancel = ctx.cancel
    log = ctx.log
    destination = Path(destination_dir).expanduser().absolute()
    emit = context_progress(ctx, _STAGE_CODE_BY_TEXT)

    def at(internal: float) -> float:
        start, end = progress
        return start + (end - start) * internal

    cancel.check()
    source_info = media.probe(target.path)
    duration_s = source_info.duration_s
    if duration_s <= 0:
        raise StemForgeError(
            errors.MEDIA_PROBE_FAILED,
            "the selected export target has no measurable duration",
            detail="duration",
            context={"path": str(target.path)},
        )
    section = validated_section(section, duration_s=duration_s, path=target.path)
    encode_duration_s = (
        duration_s if section is None else section_length_samples(section) / SECTION_SAMPLE_RATE
    )

    base_name = (
        destination_base_name(destination_name, export_format.suffix)
        if destination_name
        else target.base_name_for(section, template=template)
    )

    emit(
        at(0.02),
        STAGE_ENCODING,
        CodedText("checking the destination", code=DETAIL_EXPORT_CHECKING_DESTINATION),
    )
    _require_destination(destination)
    required_bytes = required_export_space(encode_duration_s)
    require_free_space(destination, required_bytes, floor=0)
    cancel.check()

    if normalization is None and normalize:
        emit(
            at(0.04),
            STAGE_MEASURING_PEAK,
            CodedText(
                english_target_label(
                    target.role,
                    target.semitones,
                    target.speed_percent,
                ),
                code=target.label.key,
                context=target.label.context,
            ),
        )
        measured = media.measure_peak(
            target.path,
            section=section,
            gain_db=target.gain_db,
            cancel=cancel,
            log=log,
        )
        normalization = PeakNormalization.from_peak(measured)
    normalization_gain_db = 0.0 if normalization is None else normalization.gain_db
    applied_gain_db = target.gain_db + normalization_gain_db

    staging_dir = staging if staging is not None else artifacts.stage(ctx.job_id)
    try:
        encoded = staging_dir / f"export{export_format.suffix}"
        emit(
            at(0.05),
            STAGE_ENCODING,
            CodedText(
                english_target_label(
                    target.role,
                    target.semitones,
                    target.speed_percent,
                ),
                code=target.label.key,
                context=target.label.context,
            ),
        )
        try:
            media.encode_export(
                target.path,
                encoded,
                fmt=export_format,
                metadata=_metadata_record(source.manifest),
                gain_db=applied_gain_db,
                cover=_cover_for(source, export_format),
                cancel=cancel,
                log=log,
                section=section,
            )
        except StemForgeError as exc:
            # Both Export encoder failures are retryable even though the shared
            # adapter leaves the flag unset elsewhere.
            if exc.code in {errors.MEDIA_ENCODE_FAILED, errors.MEDIA_VALIDATION_FAILED}:
                raise StemForgeError(
                    exc.code,
                    exc.message,
                    retryable=True,
                    detail=exc.detail,
                    context=exc.context,
                ) from exc
            raise

        emit(
            at(0.60),
            STAGE_TAGGING,
            CodedText("verifying tags and cover", code=DETAIL_EXPORT_VERIFYING_TAGS),
        )
        output_info = _verify_output(
            media,
            encoded,
            export_format=export_format,
            metadata=_metadata_record(source.manifest),
        )
        digest = _sha256(encoded)
        size_bytes = encoded.stat().st_size

        emit(
            at(0.80),
            STAGE_WRITING,
            CodedText("writing the file", code=DETAIL_EXPORT_WRITING_FILE),
        )
        final_path = _write_destination(
            encoded,
            destination=destination,
            base_name=base_name,
            fmt=export_format,
            cancel=cancel,
            required=required_bytes,
        )
        manifest = _manifest(
            source_id=source.source_id,
            target=target,
            fmt=export_format,
            info=output_info,
            destination=final_path,
            size_bytes=size_bytes,
            sha256=digest,
            metadata=_metadata_record(source.manifest),
            cover=_cover_for(source, export_format),
            section=section,
            normalization=normalization,
            applied_gain_db=applied_gain_db,
            extra_manifest=extra_manifest,
        )
        log.info("export manifest %s", json.dumps(manifest, sort_keys=True, ensure_ascii=False))
        return ExportResult(
            path=final_path,
            fmt=export_format,
            source_id=source.source_id,
            target_key=target.key,
            gain_db=target.gain_db,
            normalization_gain_db=normalization_gain_db,
            applied_gain_db=applied_gain_db,
            duration_s=output_info.duration_s,
            size_bytes=size_bytes,
            sha256=digest,
            metadata=_record_tags(source.manifest),
            cover=_cover_for(source, export_format),
            manifest=manifest,
        )
    finally:
        try:
            artifacts.discard_staging(ctx.job_id)
        except Exception:  # pragma: no cover - cleanup must not mask the result
            log.warning("could not discard export staging for %s", ctx.job_id, exc_info=True)


def validated_section(
    section: Section | None,
    *,
    duration_s: float,
    path: Path,
) -> Section | None:
    """Fit a Section to the target's reported length before any file is touched.

    A recorded duration may round one sample past the decoded end; clamping that
    single sample keeps a Section ending at the true file end usable. A larger
    overrun is a stale Section and must fail instead of silently writing less
    audio than the user chose.
    """
    if section is None:
        return None
    total_samples = round(duration_s * SECTION_SAMPLE_RATE)
    start = section.start_sample
    end = section.end_sample
    if start < 0 or end <= start:
        raise _section_error(section, duration_s=duration_s, path=path)
    if end > total_samples:
        if end == total_samples + 1:
            end = total_samples
        else:
            raise _section_error(section, duration_s=duration_s, path=path)
    if end <= start or end > total_samples:
        raise _section_error(section, duration_s=duration_s, path=path)
    fitted = (
        section
        if (start, end) == (section.start_sample, section.end_sample)
        else Section(start, end)
    )
    if section_length_samples(fitted) < SECTION_MIN_SAMPLES:
        raise _section_error(section, duration_s=duration_s, path=path)
    return fitted


def _section_error(section: Section, *, duration_s: float, path: Path) -> StemForgeError:
    return StemForgeError(
        errors.MEDIA_VALIDATION_FAILED,
        "the Section does not fit the selected export target",
        retryable=True,
        detail="section",
        context={
            "start_sample": section.start_sample,
            "end_sample": section.end_sample,
            "duration_s": duration_s,
            "path": str(path),
        },
    )


# ---------------------------------------------------------------------------
# Target resolution
# ---------------------------------------------------------------------------


def _master_target(source: SourceArtifact, title: str) -> ExportTarget | None:
    path = source.canonical_path
    if path is None:
        return None
    return ExportTarget(
        source_id=source.source_id,
        key="master",
        role=ORIGINAL_ROLE,
        path=path,
        gain_db=source.gain_db,
        semitones=0,
        scope="master",
        render_key=None,
        title=title,
        label=LabelRef(key=role_label_key(ORIGINAL_ROLE)),
    )


def _separation_targets(separation: SeparationArtifact, title: str) -> tuple[ExportTarget, ...]:
    targets: list[ExportTarget] = []
    for role in (*separation.stem_roles, INSTRUMENTAL_ROLE):
        target = _separation_target(separation, role, title)
        if target is not None:
            targets.append(target)
    return tuple(targets)


def _separation_target(
    separation: SeparationArtifact, role: str, title: str
) -> ExportTarget | None:
    path = separation.path_for(role)
    if path is None:
        return None
    return ExportTarget(
        source_id=separation.source_id,
        key=(INSTRUMENTAL_ROLE if role == INSTRUMENTAL_ROLE else f"stem:{role}"),
        role=role,
        path=path,
        gain_db=separation.gain_db,
        semitones=0,
        scope="separation",
        render_key=None,
        title=title,
        label=LabelRef(key=role_label_key(role)),
    )


def _render_targets(render: RenderArtifact, title: str) -> tuple[ExportTarget, ...]:
    scope = _render_scope(render)
    roles: tuple[str, ...]
    if scope is RenderScope.ORIGINAL:
        roles = (ORIGINAL_ROLE,)
    elif scope is RenderScope.STEMS:
        roles = ALL_OUTPUT_ROLES
    else:
        return ()
    targets: list[ExportTarget] = []
    for role in roles:
        target = _render_target(render, role, title)
        if target is not None:
            targets.append(target)
    return tuple(targets)


def _render_target(render: RenderArtifact, role: str, title: str) -> ExportTarget | None:
    scope = _render_scope(render)
    if scope is None:
        return None
    if scope is RenderScope.ORIGINAL and role != ORIGINAL_ROLE:
        return None
    if scope is RenderScope.STEMS and role not in ALL_OUTPUT_ROLES:
        return None
    path = render.path_for(role)
    if path is None:
        return None
    semitones = _manifest_int(render.manifest, "semitones")
    if semitones is None:
        return None
    return ExportTarget(
        source_id=render.source_id,
        key=f"render:{render.render_key}:{role}",
        role=role,
        path=path,
        gain_db=render.gain_db,
        semitones=semitones,
        scope=scope.value,
        render_key=render.render_key,
        title=title,
        speed_percent=render.speed_percent,
        duration_s=render.duration_s,
        label=_render_export_label(role, semitones, render.speed_percent),
    )


def _render_export_label(role: str, semitones: int, speed_percent: int) -> LabelRef:
    """The export sheet's source label for one Render set member.

    A 100% set keeps the pre-Speed role and pitch codes; a slowed set uses the
    Speed templates so the source names the pair.
    """
    if speed_percent == NEUTRAL_SPEED_PERCENT:
        if semitones:
            return LabelRef(
                key=EXPORT_SHIFTED_LABEL_KEY,
                context={"role": role, "semitones": semitones},
            )
        return LabelRef(key=role_label_key(role))
    if semitones:
        return LabelRef(
            key=EXPORT_SHIFTED_SPEED_LABEL_KEY,
            context={"role": role, "semitones": semitones, "speed": speed_percent},
        )
    return LabelRef(
        key=EXPORT_SPEED_LABEL_KEY,
        context={"role": role, "speed": speed_percent},
    )


def _render_scope(render: RenderArtifact) -> RenderScope | None:
    value = render.manifest.get("scope")
    try:
        return RenderScope(value) if isinstance(value, str) else None
    except ValueError:
        return None


# ---------------------------------------------------------------------------
# Destination checks and atomic write
# ---------------------------------------------------------------------------


def _require_destination(destination: Path) -> None:
    probe: Path | None = None
    try:
        if not destination.exists():
            raise _destination_error(
                FileNotFoundError(errno.ENOENT, os.strerror(errno.ENOENT)),
                destination,
            )
        if not destination.is_dir():
            raise _destination_error(
                NotADirectoryError(errno.ENOTDIR, os.strerror(errno.ENOTDIR)),
                destination,
            )
        probe = destination / f".stemforge-write-{uuid4().hex}.tmp"
        descriptor = os.open(probe, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        os.close(descriptor)
        probe.unlink()
        probe = None
    except StemForgeError:
        raise
    except OSError as exc:
        raise _destination_error(exc, destination) from exc
    finally:
        if probe is not None:
            with contextlib.suppress(OSError):
                probe.unlink()


def _write_destination(
    encoded: Path,
    *,
    destination: Path,
    base_name: str,
    fmt: ExportFormat,
    cancel: CancelToken,
    required: int | None = None,
) -> Path:
    partial = destination / f"{unique_export_path(destination, base_name, fmt.suffix).name}.partial"
    try:
        _copy_with_fsync(encoded, partial, cancel)
        return _commit_without_overwrite(
            partial,
            destination=destination,
            base_name=base_name,
            suffix=fmt.suffix,
            required=required,
        )
    except StemForgeError:
        _remove(partial)
        raise
    except OSError as exc:
        _remove(partial)
        raise _destination_error(exc, destination, required=required) from exc
    except BaseException:
        _remove(partial)
        raise


def _copy_with_fsync(source: Path, partial: Path, cancel: CancelToken) -> None:
    try:
        with source.open("rb") as reader, partial.open("wb") as writer:
            while chunk := reader.read(_COPY_CHUNK_BYTES):
                cancel.check()
                writer.write(chunk)
            writer.flush()
            os.fsync(writer.fileno())
    except BaseException:
        _remove(partial)
        raise


def _commit_without_overwrite(
    partial: Path,
    *,
    destination: Path,
    base_name: str,
    suffix: str,
    required: int | None = None,
) -> Path:
    """Rename ``partial`` to the first free final name.

    The final name is chosen again after the encode, so a file that appeared
    during encoding gets the next `` (2)`` suffix instead of being replaced.
    """
    for _ in range(9_999):
        final = unique_export_path(destination, base_name, suffix)
        if os.path.lexists(final):
            continue
        try:
            os.replace(partial, final)
        except FileExistsError:  # Windows can report the loser of a race
            continue
        return final
    raise _destination_error(
        OSError(errno.EEXIST, "no available export name"),
        destination,
        required=required,
    )


def _destination_error(
    exc: OSError,
    destination: Path,
    *,
    required: int | None = None,
) -> StemForgeError:
    reason = _write_reason(exc)
    context: dict[str, object] = {
        "path": str(destination),
        "errno": exc.errno,
        "reason": reason,
    }
    if required is not None:
        context["required"] = required
    if exc.errno in _DISK_FULL_ERRNOS:
        return StemForgeError(
            errors.STORAGE_DISK_FULL,
            f"not enough free space to write the export at {destination}",
            detail=reason,
            retryable=True,
            context=context,
        )
    return StemForgeError(
        errors.EXPORT_WRITE_FAILED,
        f"could not write the export at {destination}: {exc}",
        detail=reason,
        retryable=True,
        context=context,
    )


def _write_reason(exc: OSError) -> str:
    if getattr(exc, "winerror", None) == 32:
        return "in_use"
    if isinstance(exc, PermissionError) or exc.errno in {errno.EACCES, errno.EPERM}:
        return "permission"
    if exc.errno == errno.ENAMETOOLONG:
        return "name_too_long"
    if exc.errno in {errno.ENOENT, errno.ENODEV}:
        return "device_gone"
    return "other"


# ---------------------------------------------------------------------------
# Encoder validation and manifest
# ---------------------------------------------------------------------------


def _verify_output(
    media: MediaTool,
    path: Path,
    *,
    export_format: ExportFormat,
    metadata: CanonicalMetadata,
) -> MediaInfo:
    info = media.probe(path)
    expected = dict(metadata.tags())
    fields = WAV_TAG_FIELDS if export_format is ExportFormat.WAV24 else EXPORT_TAG_FIELDS
    missing = {
        key: expected[key]
        for key in fields
        if key in expected and info.tags.get(key) != expected[key]
    }
    if missing:
        raise StemForgeError(
            errors.MEDIA_VALIDATION_FAILED,
            "the export tags did not match the source record",
            retryable=True,
            detail="tags",
            context={"path": str(path), "fields": sorted(missing)},
        )
    return info


def _manifest(
    *,
    source_id: str,
    target: ExportTarget,
    fmt: ExportFormat,
    info: MediaInfo,
    destination: Path,
    size_bytes: int,
    sha256: str,
    metadata: CanonicalMetadata,
    cover: Path | None,
    section: Section | None,
    normalization: PeakNormalization | None,
    applied_gain_db: float,
    extra_manifest: Mapping[str, object] | None = None,
) -> dict[str, object]:
    manifest: dict[str, object] = {
        "kind": "export",
        "source_id": source_id,
        "target": target.key,
        "role": target.role,
        "scope": target.scope,
        "render_key": target.render_key,
        "semitones": target.semitones,
        "speed_percent": target.speed_percent,
        "format": fmt.value,
        "codec": info.codec,
        "sample_rate": info.sample_rate,
        "channels": info.channels,
        "bit_depth": info.bit_depth,
        "bit_rate": info.bit_rate,
        "duration_s": info.duration_s,
        "gain_db": target.gain_db,
        "normalization": "none" if normalization is None else "peak",
        "applied_gain_db": applied_gain_db,
        "tags": dict(metadata.tags()),
        "cover": cover.name if cover is not None else None,
        "file": destination.name,
        "size": size_bytes,
        "sha256": sha256,
        "validation": {"ok": True},
    }
    if normalization is not None:
        manifest["normalization_target_dbfs"] = PEAK_TARGET_DBFS
        manifest["normalization_peak_dbfs"] = normalization.peak_dbfs
        manifest["normalization_gain_db"] = normalization.gain_db
    if section is not None:
        manifest["section"] = {
            "start_sample": section.start_sample,
            "end_sample": section.end_sample,
            "duration_s": section_length_samples(section) / SECTION_SAMPLE_RATE,
        }
    if extra_manifest is not None:
        manifest.update(extra_manifest)
    return manifest


def _metadata_record(manifest: Mapping[str, object]) -> CanonicalMetadata:
    record = manifest.get("metadata")
    values = record if isinstance(record, Mapping) else {}
    return CanonicalMetadata(
        title=_text(values.get("title")),
        artist=_text(values.get("artist")),
        album=_text(values.get("album")),
        album_artist=_text(values.get("album_artist")),
        track=_text(values.get("track")),
        disc=_text(values.get("disc")),
        date=_text(values.get("date")),
        genre=_text(values.get("genre")),
        comment=_text(values.get("comment")),
        composer=_text(values.get("composer")),
        copyright=_text(values.get("copyright")),
        source_url=_text(values.get("source_url")),
        source_id=_text(values.get("source_id")),
        duration_s=_number(values.get("duration_s")) or 0.0,
        sample_rate=int(_number(values.get("sample_rate")) or 0),
        channels=int(_number(values.get("channels")) or 0),
    )


def _record_tags(manifest: Mapping[str, object]) -> Mapping[str, str]:
    record = manifest.get("metadata")
    values = record if isinstance(record, Mapping) else {}
    return {key: value for key in EXPORT_TAG_FIELDS if (value := _text(values.get(key)))}


def _record_title(manifest: Mapping[str, object], fallback: str) -> str:
    record = manifest.get("metadata")
    values = record if isinstance(record, Mapping) else {}
    return _text(values.get("title")) or fallback


def _cover_for(source: SourceArtifact, fmt: ExportFormat) -> Path | None:
    if fmt is ExportFormat.WAV24:
        return None
    return source.cover_path


def _manifest_int(manifest: Mapping[str, object], key: str) -> int | None:
    value = manifest.get(key)
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


def _text(value: object) -> str:
    return value if isinstance(value, str) else ""


def _number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(_COPY_CHUNK_BYTES), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _remove(path: Path) -> None:
    try:
        path.unlink()
    except FileNotFoundError:
        pass
    except OSError:
        pass
