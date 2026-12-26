"""Formatting helpers and the ``(code, reason)`` error copy contract.

Coded error copy resolves through the locale catalogue: this module maps a stable
code and reason to its catalogue message IDs and composes the dynamic sentences.
``errors.py`` stays copy-free. Every code resolves, so a newer worker's unknown
code falls back to ``internal.unexpected``.
"""

from __future__ import annotations

import logging
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Final

from warblekit import errors, i18n
from warblekit.domain.display import (
    EXPORT_SHIFTED_LABEL_KEY,
    EXPORT_SHIFTED_SPEED_LABEL_KEY,
    EXPORT_SPEED_LABEL_KEY,
    RENDER_LABEL_KEY,
    RENDER_MASTER_LABEL_KEY,
    RENDER_SHIFT_SPEED_LABEL_KEY,
    RENDER_SHIFT_SPEED_MASTER_LABEL_KEY,
    RENDER_SHIFT_SPEED_STEMS_LABEL_KEY,
    RENDER_SPEED_LABEL_KEY,
    RENDER_SPEED_MASTER_LABEL_KEY,
    RENDER_SPEED_STEMS_LABEL_KEY,
    RENDER_STEMS_LABEL_KEY,
    LabelRef,
    render_label_key,
    role_label_key,
)
from warblekit.domain.export_template import ExportFilenameTemplateErrorReason
from warblekit.domain.models import NEUTRAL_SPEED_PERCENT, OriginKind

if TYPE_CHECKING:
    from warblekit.application import JobView, SeparationModelView
    from warblekit.domain.models import Track
    from warblekit.integration.dialogs import SaveRefusalReason
    from warblekit.models.spec import ModelSpec

MAX_HEADLINE_LENGTH: Final = 90
_MIB: Final = 1024 * 1024
_GIB: Final = 1024 * _MIB
_LOG = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class ErrorCopy:
    """One rendered headline and exactly one recovery action."""

    headline: str
    action: str

    @property
    def sentence(self) -> str:
        """The headline and action as one user-facing sentence."""
        return f"{self.headline} {self.action}"


@dataclass(frozen=True, slots=True)
class ModelLicenceCopy:
    """The model gate's user-facing prose."""

    title: str
    summary: str
    identity: str
    files: str
    notice: str
    accept_label: str
    details_label: str
    decline_label: str


# The reason variants the catalogue must carry, independent of any rendered copy.
# A reason only gets its own row when the recovery action genuinely differs;
# membership is explicit so an unknown reason from a newer worker falls back to
# the code's base row.
REASON_VARIANTS: Final[frozenset[tuple[str, str]]] = frozenset(
    {
        (errors.IMPORT_UNSUPPORTED_SOURCE, "extension"),
        (errors.SEPARATION_MODEL_MISSING, "absent"),
        (errors.SEPARATION_MODEL_MISSING, "checksum"),
        (errors.SEPARATION_MODEL_DOWNLOAD_FAILED, "offline"),
        (errors.SEPARATION_MODEL_DOWNLOAD_FAILED, "http"),
        (errors.EXPORT_WRITE_FAILED, "permission"),
        (errors.EXPORT_WRITE_FAILED, "in_use"),
        (errors.EXPORT_WRITE_FAILED, "name_too_long"),
        (errors.EXPORT_WRITE_FAILED, "device_gone"),
        (errors.EXPORT_WRITE_FAILED, "other"),
        (errors.EXPORT_ORIGINAL_UNAVAILABLE, "missing"),
        (errors.EXPORT_ORIGINAL_UNAVAILABLE, "changed"),
        (errors.EXPORT_ORIGINAL_UNAVAILABLE, "not_local"),
        (errors.LICENSING_OPEN_FAILED, "log"),
        # Export owns this reason so its disk-full action is "choose another
        # location" rather than the cache's "clear cached audio".
        (errors.STORAGE_DISK_FULL, "export"),
    }
)

# Save original is not an Export, so the refused-name hint names neither
# operation; every current refusal means the confirmed name had no usable
# base (ADR 0017).
SAVE_REFUSAL_KEYS: Final[Mapping[SaveRefusalReason, str]] = {
    "empty_base": "common.file_name_required",
}


def save_refusal_copy(reason: SaveRefusalReason) -> str:
    """Render the operation-neutral hint for a refused save-dialog name."""
    return i18n.t(SAVE_REFUSAL_KEYS[reason])


def model_size(size_bytes: int) -> str:
    """Format a model download's pinned footprint in decimal megabytes."""
    return f"{size_bytes / 1_000_000:.0f} MB"


def model_licence_copy(spec: ModelSpec, label: str = "") -> ModelLicenceCopy:
    """Return the model-gate copy for one pinned model and its user label."""
    return ModelLicenceCopy(
        title=i18n.t("separation.model.title"),
        summary=i18n.t(
            "separation.model.summary",
            model=label or spec.name,
            count=len(spec.files),
            size=model_size(spec.total_size_bytes),
        ),
        identity=i18n.t(
            "separation.model.identity",
            model=spec.name,
            repo=spec.repo_id,
            revision=spec.revision[:8],
            count=len(spec.files),
            size=f"{spec.total_size_bytes:,}",
        ),
        files=i18n.t(
            "separation.model.files",
            count=len(spec.files),
            files=", ".join(file.filename for file in spec.files),
        ),
        notice=i18n.t("separation.model.notice"),
        accept_label=i18n.t("separation.model.accept"),
        details_label=i18n.t("separation.model.details"),
        decline_label=i18n.t("common.cancel"),
    )


def separation_model_label(model: SeparationModelView) -> str:
    """The model's user label, falling back to its pin name."""
    return label_text(model.label, fallback=model.name)


def separation_model_status(model: SeparationModelView) -> str:
    """One Settings row's Stem count, pinned size, and installed state."""
    key = (
        "settings.separation_models.row_installed"
        if model.installed
        else "settings.separation_models.row_absent"
    )
    return i18n.t(
        key,
        count=model.stem_count,
        size=model_size(model.total_size_bytes),
    )


def separation_model_weights_total(models: Sequence[SeparationModelView]) -> str:
    """The installed and all-pin weight sums, never the Cache's binary figures."""
    installed = sum(model.total_size_bytes for model in models if model.installed)
    pinned = sum(model.total_size_bytes for model in models)
    return i18n.t(
        "settings.separation_models.total",
        installed=model_size(installed),
        all=model_size(pinned),
    )


def render_pair_label(
    *,
    scope: str,
    collision: bool,
    semitones: int,
    speed_percent: int = NEUTRAL_SPEED_PERCENT,
) -> str:
    """Resolve a Render pair label from its scope and transformed dimensions."""
    key = render_label_key(
        scope=scope,
        collision=collision,
        semitones=semitones,
        speed_percent=speed_percent,
    )
    context: dict[str, object] = {"semitones": semitones}
    if speed_percent != NEUTRAL_SPEED_PERCENT:
        context["speed"] = speed_percent
    return display_label(key, context)


def stems_render_label(
    semitones: int,
    speed_percent: int = NEUTRAL_SPEED_PERCENT,
) -> str:
    """Name a stems Render set by its pair in the replacement confirmation."""
    return render_pair_label(
        scope="stems",
        collision=True,
        semitones=semitones,
        speed_percent=speed_percent,
    )


def separation_model_caption(model: SeparationModelView) -> str:
    """The selector's secondary line: pin name, Stem count, and size."""
    key = "separation.model.caption_slow" if model.slow else "separation.model.caption"
    return i18n.t(
        key,
        model=model.name,
        count=model.stem_count,
        size=model_size(model.total_size_bytes),
    )


def separation_model_note(model: SeparationModelView) -> str | None:
    """The model's Stem-set caveat, or ``None`` when its set has none."""
    if "piano" in model.stems:
        return i18n.t("separation.model.piano_note")
    return None


def copy_for(
    code: str,
    reason: str | None = None,
    *,
    context: Mapping[str, object] | None = None,
    origin: OriginKind | None = None,
) -> ErrorCopy:
    """Return the copy for ``(code, reason)``, falling back to ``internal.unexpected``.

    ``context`` carries the same machine values the raising code logged — a
    duration, a destination folder, or needed/free bytes — so the sentence can
    name them without parsing log text. ``origin`` selects the YouTube wording
    for a shared import code. Any interpolated headline that would exceed the
    details limit falls back to the static sentence rather than breaking the
    cap.
    """
    base = _base_copy(code, reason)
    result = base
    if code == errors.IMPORT_NO_AUDIO_STREAM and origin is OriginKind.YOUTUBE:
        result = ErrorCopy(
            i18n.t("error.import.no_audio_stream.video.headline"),
            i18n.t("error.import.no_audio_stream.video.action"),
        )
    elif code in {errors.IMPORT_TOO_LONG, errors.IMPORT_YOUTUBE_TOO_LONG}:
        seconds = _number(context, "duration_s")
        if seconds is not None:
            duration = format_duration(seconds)
            key = (
                "error.import.too_long.duration.headline"
                if code == errors.IMPORT_TOO_LONG
                else "error.import.youtube_too_long.duration.headline"
            )
            result = ErrorCopy(i18n.t(key, duration=duration), base.action)
    elif code == errors.EXPORT_WRITE_FAILED:
        folder = _folder_name(context)
        if folder is not None:
            result = ErrorCopy(
                i18n.t("error.export.write_failed.folder.headline", folder=folder),
                base.action,
            )
    elif code == errors.STORAGE_DISK_FULL:
        folder = _folder_name(context)
        required = _number(context, "required")
        free = _number(context, "free")
        if reason == "export" and folder is not None and required is not None:
            result = ErrorCopy(
                i18n.t(
                    "error.storage.disk_full.export.headline",
                    folder=folder,
                    required=format_bytes(round(required)),
                ),
                base.action,
            )
        elif required is not None and free is not None:
            result = ErrorCopy(
                i18n.t(
                    "error.storage.disk_full.import.headline",
                    required=format_bytes(round(required)),
                    free=format_bytes(round(free)),
                ),
                base.action,
            )
    elif code == errors.STORAGE_PERMISSION_DENIED:
        path = _path_label(context)
        if path is not None:
            result = ErrorCopy(
                i18n.t("error.storage.permission_denied.path.headline", path=path),
                base.action,
            )
    if len(result.headline) > MAX_HEADLINE_LENGTH:
        return base
    return result


def _base_copy(code: str, reason: str | None) -> ErrorCopy:
    """Render the code's base row, or its reason-specific row when one exists."""
    if reason is not None and (code, reason) in REASON_VARIANTS:
        return _catalog_copy(f"error.{code}.reason.{reason}")
    known_code = code if code in errors.ALL_CODES else errors.INTERNAL_UNEXPECTED
    return _catalog_copy(f"error.{known_code}")


def _catalog_copy(key: str) -> ErrorCopy:
    """Render one error headline and action from the catalogue."""
    return ErrorCopy(i18n.t(f"{key}.headline"), i18n.t(f"{key}.action"))


def _number(context: Mapping[str, object] | None, key: str) -> float | None:
    value = (context or {}).get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _folder_name(context: Mapping[str, object] | None) -> str | None:
    """The last path component for a sentence; never the full path."""
    raw = (context or {}).get("path")
    if not isinstance(raw, (str, Path)):
        return None
    text = str(raw)
    if not text:
        return None
    name = Path(text).name or text
    if len(name) > 28:
        name = f"{name[:27]}…"
    return name


def _path_label(
    context: Mapping[str, object] | None,
    *,
    length: int = 60,
) -> str | None:
    raw = (context or {}).get("path")
    if not isinstance(raw, (str, Path)):
        return None
    text = str(raw)
    if not text:
        return None
    if len(text) <= length:
        return text
    return f"…{text[-(length - 1) :]}"


def reason_from_detail(detail: str | None) -> str | None:
    """Pick the stable copy reason out of a log-only detail string.

    Details are log text, not copy: prefer the explicit ``reason=`` token. A
    single-token detail is already a stable classifier and is used as-is; a
    sentence is not a reason.
    """
    text = (detail or "").strip()
    if not text:
        return None
    for part in text.replace("\n", " ").split():
        if part.startswith("reason="):
            return part.removeprefix("reason=")
    return text if " " not in text else None


_EXPORT_TEMPLATE_REASON_KEYS: Final[Mapping[ExportFilenameTemplateErrorReason, str]] = {
    ExportFilenameTemplateErrorReason.EMPTY: "settings.export.error.empty",
    ExportFilenameTemplateErrorReason.UNKNOWN_TOKEN: "settings.export.error.unknown_token",
    ExportFilenameTemplateErrorReason.UNMATCHED_BRACE: "settings.export.error.unmatched_brace",
    ExportFilenameTemplateErrorReason.UNMATCHED_BRACKET: "settings.export.error.unmatched_bracket",
}


def export_template_error(
    reason: ExportFilenameTemplateErrorReason | None,
    token: str | None = None,
) -> str:
    """Render one stable template-validation reason as the inline field error."""
    key = (
        _EXPORT_TEMPLATE_REASON_KEYS.get(reason) if reason is not None else None
    ) or "settings.export.error.invalid"
    return i18n.t(key, token=token or "")


def fatal_copy(code: str, *, path: str | None = None) -> ErrorCopy:
    """Return the exact preflight fatal sentence and fix line.

    The storage sentence names the unwritable path; every other fatal code uses
    its static sentence.
    """
    copy = copy_for(code)
    if path is not None and code in {
        errors.PREFLIGHT_STORAGE_UNWRITABLE,
        errors.STORAGE_PERMISSION_DENIED,
    }:
        return ErrorCopy(
            i18n.t(f"error.{code}.path.headline", path=path),
            copy.action,
        )
    return copy


def format_duration(seconds: float | None) -> str:
    """Format a duration as ``m:ss`` (or ``h:mm:ss``); an unknown value is an em dash."""
    if seconds is None or not math.isfinite(seconds) or seconds < 0:
        return "—"
    total = round(seconds)
    hours, remainder = divmod(total, 3600)
    minutes, secs = divmod(remainder, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes}:{secs:02d}"


def format_section_time(seconds: float | None) -> str:
    """Format a Section boundary to the millisecond; an unknown value is an em dash."""
    if seconds is None or not math.isfinite(seconds) or seconds < 0:
        return "—"
    total_ms = round(seconds * 1_000)
    whole_seconds, milliseconds = divmod(total_ms, 1_000)
    hours, remainder = divmod(whole_seconds, 3_600)
    minutes, secs = divmod(remainder, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}.{milliseconds:03d}"
    return f"{minutes}:{secs:02d}.{milliseconds:03d}"


def format_semitones(semitones: int) -> str:
    """Format a signed shift the way version tabs and the stepper do."""
    if semitones == 0:
        return "0"
    return f"+{semitones}" if semitones > 0 else f"\u2212{abs(semitones)}"


def format_speed(speed_percent: int) -> str:
    """Format a Speed the way version tabs and the stepper do."""
    return f"{speed_percent}%"


def format_gain_db(gain_db: float) -> str:
    """Format a Mixer gain with one decimal and an explicit sign.

    Zero carries no sign so a neutral row reads plainly; the minus is the same
    Unicode character the rest of the UI uses, not a hyphen.
    """
    value = round(float(gain_db), 1)
    if value == 0:
        magnitude = "0.0"
    elif value > 0:
        magnitude = f"+{value:.1f}"
    else:
        magnitude = f"\u2212{abs(value):.1f}"
    return i18n.t("page.mixer_gain_value", db=magnitude)


def role_label(role: str) -> str:
    """The display name for one role, resolved from its stable role key.

    An unknown role is a newer producer's code, not English prose: log it and
    return the code so no sentence is minted outside the catalogue.
    """
    key = role_label_key(role)
    if i18n.has_message(key):
        return i18n.t(key)
    _LOG.warning("role %r has no catalogue label; using the stable code", role)
    return role


# The catalogue placeholders each render-time label family formats. A key
# outside this map passes its context through unchanged.
_LABEL_PLACEHOLDERS: Final[Mapping[str, tuple[str, ...]]] = {
    EXPORT_SHIFTED_LABEL_KEY: ("role", "semitones"),
    EXPORT_SPEED_LABEL_KEY: ("role", "semitones", "speed"),
    EXPORT_SHIFTED_SPEED_LABEL_KEY: ("role", "semitones", "speed"),
    RENDER_LABEL_KEY: ("semitones",),
    RENDER_MASTER_LABEL_KEY: ("semitones",),
    RENDER_STEMS_LABEL_KEY: ("semitones",),
    RENDER_SPEED_LABEL_KEY: ("semitones", "speed"),
    RENDER_SHIFT_SPEED_LABEL_KEY: ("semitones", "speed"),
    RENDER_SPEED_MASTER_LABEL_KEY: ("semitones", "speed"),
    RENDER_SPEED_STEMS_LABEL_KEY: ("semitones", "speed"),
    RENDER_SHIFT_SPEED_MASTER_LABEL_KEY: ("semitones", "speed"),
    RENDER_SHIFT_SPEED_STEMS_LABEL_KEY: ("semitones", "speed"),
}


def display_label(
    key: str | None,
    context: Mapping[str, object] | None = None,
    *,
    fallback: str = "",
) -> str:
    """Resolve a stable display code, falling back to the stored English label.

    Role codes render their catalogue name; render and shifted-export codes format
    their numeric context at render time. Any other code is a catalogue template
    with its context passed through as named placeholders.
    """
    if not key or not i18n.has_message(key):
        return fallback
    values = dict(context or {})
    placeholders = _LABEL_PLACEHOLDERS.get(key)
    if placeholders is None:
        return i18n.t(key, **values)
    role = values.get("role")
    arguments = {
        "role": role_label(role) if isinstance(role, str) else "",
        "semitones": format_semitones(_int_value(values.get("semitones"), 0)),
        "speed": format_speed(_int_value(values.get("speed"), NEUTRAL_SPEED_PERCENT)),
    }
    return i18n.t(key, **{name: arguments[name] for name in placeholders})


def label_text(label: LabelRef | None, *, fallback: str = "") -> str:
    """Resolve one ``LabelRef`` through the catalogue, or the stored fallback."""
    if label is None:
        return fallback
    return display_label(label.key, label.context, fallback=fallback)


@dataclass(frozen=True, slots=True)
class _JobPresentation:
    """The per-kind Job line and detail policy the bar and status region share."""

    inline_stage: bool = False
    show_detail: bool = False


_JOB_PRESENTATION: Final[Mapping[str, _JobPresentation]] = {
    "import_youtube": _JobPresentation(show_detail=True),
    "export_batch": _JobPresentation(inline_stage=True, show_detail=True),
}


def job_stage(job: JobView) -> str:
    """A Job's stage from its code, or the English text for an unknown code."""
    code = job.stage.code
    if code and i18n.has_message(code):
        return i18n.t(code, **dict(job.stage.context))
    return job.stage.text


def job_stage_text(job: JobView) -> str:
    """A Job's resolved stage, or the starting fallback when it has none yet."""
    return job_stage(job) or i18n.t("page.job.starting")


def job_start_announcement(job: JobView, *, label: str) -> str:
    """The polite region's start sentence, naming a stage present at first poll."""
    stage = job_stage(job)
    if stage:
        return i18n.t("page.job.announce_start_stage", label=label, stage=stage)
    return i18n.t("page.job.announce_start", label=label)


def job_line(job: JobView, *, label: str) -> str:
    """The one Job line the bar and the polite status region render.

    A batch counts items inside its stage, so its label and stage join without
    the separator the other kinds use.
    """
    stage = job_stage_text(job)
    presentation = _JOB_PRESENTATION.get(job.kind.value)
    if presentation is not None and presentation.inline_stage:
        return i18n.t("page.job.stage_inline", label=label, stage=stage)
    return i18n.t("page.job.stage", label=label, stage=stage)


def job_detail(job: JobView) -> str | None:
    """A Job's detail from its code, or the English text for an unknown code."""
    detail = job.detail
    if detail is None:
        return None
    if detail.code and i18n.has_message(detail.code):
        return display_label(
            detail.code,
            detail.context,
            fallback=detail.text,
        )
    return detail.text


def job_bar_detail(job: JobView) -> str | None:
    """The detail the Job bar shows, or ``None`` when the kind keeps it internal.

    Local imports keep their filename out of the bar until the Track exists;
    YouTube's wait countdown and a batch's current output are user-facing.
    """
    presentation = _JOB_PRESENTATION.get(job.kind.value)
    if presentation is None or not presentation.show_detail:
        return None
    return job_detail(job)


def model_download_progress(job: JobView) -> str:
    """The one in-flight model-download sentence the card and Settings share."""
    percent = round(max(0.0, min(1.0, job.progress)) * 100)
    detail = job_detail(job)
    if detail:
        return i18n.t(
            "separation.model.downloading_detail",
            detail=detail,
            percent=percent,
        )
    return i18n.t("separation.model.downloading_progress", percent=percent)


def _int_value(value: object, default: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        return default
    return value


def level_adjusted_label(gain_db: float) -> str | None:
    """The quiet level-adjusted badge, or ``None`` when no attenuation was applied."""
    if gain_db == 0:
        return None
    return i18n.t("page.level_adjusted", gain=abs(gain_db))


def format_sample_rate(rate: int | None) -> str | None:
    """Format a sample rate (44.1 kHz, 48 kHz)."""
    if rate is None or rate <= 0:
        return None
    value = rate / 1000
    if value.is_integer():
        return f"{int(value)} kHz"
    return f"{value:.1f} kHz"


def format_channels(channels: int | None) -> str | None:
    """Name the channel layout when it is conventional, otherwise count it."""
    if channels is None or channels <= 0:
        return None
    if channels == 1:
        return i18n.t("page.channels_mono")
    if channels == 2:
        return i18n.t("page.channels_stereo")
    return i18n.t("page.channels_count", count=channels)


def origin_label(kind: OriginKind) -> str:
    """Name a Source origin the way the rail and detail header do."""
    if kind is OriginKind.YOUTUBE:
        return i18n.t("page.origin_youtube")
    return i18n.t("page.origin_local")


def track_icon(kind: OriginKind) -> str:
    """The rail's music/video type icon for a Source origin."""
    return "movie" if kind is OriginKind.YOUTUBE else "music_note"


def source_reference(origin: str, kind: OriginKind) -> str:
    """The local filename or the YouTube URL shown in the detail header."""
    return origin if kind is OriginKind.YOUTUBE else Path(origin).name


def detail_meta(track: Track) -> list[str]:
    """Origin · filename or URL · duration · 44.1 kHz stereo."""
    source = track.source
    meta = [origin_label(source.origin_kind)]
    reference = source_reference(source.origin, source.origin_kind)
    if reference:
        meta.append(reference)
    meta.append(format_duration(track.duration_s))
    sample_rate = format_sample_rate(source.metadata.sample_rate)
    if sample_rate:
        meta.append(sample_rate)
    channels = format_channels(source.metadata.channels)
    if channels:
        meta.append(channels)
    return meta


def format_bytes(size: int) -> str:
    """Format a cache size with one decimal, MB below 1 GiB and GB above."""
    if size <= 0:
        return "0.0 MB"
    if size < _GIB:
        return f"{size / _MIB:.1f} MB"
    return f"{size / _GIB:.1f} GB"


def cache_cleared_message(freed_bytes: int) -> str:
    """The one sentence both Clear cached audio surfaces show."""
    return i18n.t("page.cache_cleared", size=format_bytes(freed_bytes))


def imported_file_meta(suffix: str, size_bytes: int) -> str:
    """The Imported file block's container and size, e.g. ``FLAC · 12.3 MB``."""
    return i18n.t(
        "export.imported_file_meta",
        format=suffix.lstrip(".").upper(),
        size=format_bytes(size_bytes),
    )


def file_count_label(count: int) -> str:
    """Name a count of recent files, singular only at one."""
    return i18n.t("settings.file_count", count=count)


def export_batch_confirm(count: int) -> str:
    """The batch sheet's confirm label, singular only at one."""
    return i18n.t("export.batch.confirm", count=count)


def export_batch_remaining(count: int) -> str:
    """The results bar's recovery action for the items that were not written."""
    return i18n.t("export.batch.remaining", count=count)


def export_batch_item_label(
    label: LabelRef | None,
    *,
    duration_s: float | None = None,
    speed_percent: int = NEUTRAL_SPEED_PERCENT,
    fallback: str = "",
) -> str:
    """One batch item's label, naming the rendered length only for a slowed set."""
    text = label_text(label, fallback=fallback)
    if speed_percent != NEUTRAL_SPEED_PERCENT and duration_s is not None:
        text = f"{text} \u00b7 {format_duration(duration_s)}"
    return text


def export_batch_headline(
    *,
    written: int,
    failed: int,
    not_exported: int,
    cancelled: bool,
    destination: Path | None = None,
) -> str:
    """The one results-bar sentence for a batch's terminal outcome.

    The counts come from the per-item record, never from the Job's state: a
    failed batch may have written files, and a cancelled one usually has.
    """
    total = written + failed + not_exported
    if cancelled:
        return i18n.t("page.export_batch.cancelled", written=written, total=total)
    if total and written == total and destination is not None:
        return i18n.t("page.export_batch.success", count=written, path=destination)
    if total == 0:
        return i18n.t("page.export_batch.none")
    if not_exported:
        return i18n.t(
            "page.export_batch.partial_stopped",
            written=written,
            total=total,
            count=failed + not_exported,
        )
    return i18n.t(
        "page.export_batch.partial_failed",
        count=failed,
        written=written,
        total=total,
    )


def cache_percent(used: int, cap: int) -> int:
    """The footer meter's width: 0 to 100, never above a full bar."""
    if cap <= 0 or used <= 0:
        return 0
    return min(100, max(0, round(used * 100 / cap)))


def format_relative_time(when: datetime, *, now: datetime | None = None) -> str:
    """Short, local, human recency labels for the recent-files list."""
    current = now if now is not None else datetime.now(UTC)
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    seconds = max(0, int((current - when).total_seconds()))
    if seconds < 60:
        return i18n.t("page.recent_just_now")
    minutes = seconds // 60
    if minutes < 60:
        return i18n.t("page.recent_minutes_ago", count=minutes)
    hours = minutes // 60
    if hours < 24:
        return i18n.t("page.recent_hours_ago", count=hours)
    return i18n.t("page.recent_days_ago", count=hours // 24)
