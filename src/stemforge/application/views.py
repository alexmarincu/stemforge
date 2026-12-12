"""The immutable values and protocols the UI reads through ``WorkspaceService``.

These are the application layer's presentation-facing types. They may reference
domain enums and pipeline result types, but they carry no mutable state and no
behaviour beyond small derived properties.
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from types import MappingProxyType
from typing import Final, Literal, Protocol

from stemforge.artifacts import RemoveReport
from stemforge.domain.display import LabelRef
from stemforge.domain.export_template import ExportFilenameTemplateErrorReason
from stemforge.domain.models import NEUTRAL_SPEED_PERCENT, OriginKind, RenderScope, Track
from stemforge.domain.models import ExportBatchItemState as ExportBatchItemState
from stemforge.domain.progress import CodedText
from stemforge.domain.roles import audible_roles as shared_audible_roles
from stemforge.domain.section import SECTION_SAMPLE_RATE, Section, section_length_samples
from stemforge.engines.media import ExportFormat


class PreflightCheckView(Protocol):
    """One preflight result as the banner reads it."""

    @property
    def name(self) -> str: ...

    @property
    def status(self) -> str: ...

    @property
    def message(self) -> str: ...


class PreflightView(Protocol):
    """The preflight facts the UI reads, kept out of the platform layer."""

    @property
    def degraded(self) -> bool: ...

    @property
    def checks(self) -> Sequence[PreflightCheckView]: ...


class JobKindValue(Protocol):
    """A Job kind or state that renders its stable string form."""

    @property
    def value(self) -> str: ...


class JobView(Protocol):
    """The read-only Job fields every UI surface may read.

    ``ui`` must not import ``stemforge.jobs`` (import-linter); this structural
    view is the single application-seam description of ``jobs.JobSnapshot``.
    """

    @property
    def job_id(self) -> str: ...

    @property
    def title(self) -> str: ...

    @property
    def kind(self) -> JobKindValue: ...

    @property
    def state(self) -> JobKindValue: ...

    @property
    def progress(self) -> float: ...

    @property
    def stage(self) -> CodedText: ...

    @property
    def created_at(self) -> datetime: ...

    @property
    def detail(self) -> CodedText | None: ...

    @property
    def active(self) -> bool: ...

    @property
    def finished(self) -> bool: ...

    @property
    def error_code(self) -> str | None: ...

    @property
    def error_detail(self) -> str | None: ...

    @property
    def error_context(self) -> Mapping[str, object]: ...

    @property
    def retryable(self) -> bool: ...

    @property
    def log_path(self) -> Path | None: ...

    @property
    def result_keys(self) -> Mapping[str, str]: ...


@dataclass(frozen=True, slots=True)
class RemoveOutcome:
    """What removing one Track did to the Workspace and the cache."""

    track: Track
    cache_removed: bool
    report: RemoveReport | None = None


@dataclass(frozen=True, slots=True)
class RestoreCandidateView:
    """One cached Track the launch offer may reopen."""

    source_id: str
    title: str
    origin_kind: OriginKind
    version_key: str
    position: int


@dataclass(frozen=True, slots=True)
class RestoreOfferView:
    """The validated Restore offer: whether it could be read and what survived.

    ``entries`` is newest first for display; ``pruned`` counts record entries
    removed during this validation. ``available`` is false only when the cache
    root is absent, which leaves the record untouched.
    """

    available: bool
    entries: tuple[RestoreCandidateView, ...] = ()
    pruned: int = 0


@dataclass(frozen=True, slots=True)
class RestoredTrackView:
    """One Track reopened from the cache with the Output version it opened on."""

    track: Track
    version_key: str


@dataclass(frozen=True, slots=True)
class RestoreOutcome:
    """What one Restore did: the opened Tracks in rail order and the failures."""

    restored: tuple[RestoredTrackView, ...] = ()
    skipped: int = 0


@dataclass(frozen=True, slots=True)
class SeparationModelView:
    """One pinned model as the card, About, and diagnostics describe it.

    ``label`` is the catalogue code for the user-facing name; ``name`` is the
    pin's id and the secondary text. ``stems`` is the model's exact Stem set, so
    the card's count and the Piano warning derive from the pin. ``verified``
    reflects the install marker's recorded hashes; it never re-hashes the files.
    Only a Job or the CLI's explicit check does that.
    """

    name: str
    label: LabelRef
    stems: tuple[str, ...]
    file_count: int
    total_size_bytes: int
    installed: bool
    verified: bool
    slow: bool
    verified_at: datetime | None = None

    @property
    def stem_count(self) -> int:
        """The number of Stems this model produces."""
        return len(self.stems)


@dataclass(frozen=True, slots=True)
class PreviewTarget:
    """One playable preview URL for a Track.

    ``original`` is the unshifted source preview; committed pitch renders expose
    their original preview for the A/B hook. The UI never builds these URLs
    itself: the service confines every path to the cache root that the single
    ``/media`` route serves.
    """

    key: str
    url: str
    gain_db: float = 0.0
    label: LabelRef = field(default_factory=LabelRef)


@dataclass(frozen=True, slots=True)
class WaveformView:
    """One playable output's peak envelope as the transport draws it.

    ``peaks`` is exactly 1,000 linear amplitudes read from the output's own
    sidecar; ``duration_s`` is the duration recorded with them. A missing or
    malformed sidecar resolves to ``None`` rather than an empty envelope.
    """

    duration_s: float
    peaks: tuple[float, ...]


MixPreviewStatus = Literal["idle", "rendering", "ready", "failed"]
"""Where one Mixer preview render is in its latest-wins lifecycle."""

MIN_MIXER_GAIN_DB: Final = -24.0
MAX_MIXER_GAIN_DB: Final = 12.0
MIXER_GAIN_STEP_DB: Final = 0.5


@dataclass(frozen=True, slots=True)
class MixerChannelState:
    """One Stem's Mixer controls: gain in dB, mute, and solo.

    The neutral channel is ``0 dB``, unmuted, and unsoloed, so a Track that has
    never touched its Mixer plays the unshaped sum. A gain outside the shared
    range, or a non-finite one, is a programmer error rather than a UI state.
    """

    gain_db: float = 0.0
    muted: bool = False
    soloed: bool = False

    def __post_init__(self) -> None:
        if not math.isfinite(self.gain_db):
            raise ValueError("gain_db must be finite")
        if not MIN_MIXER_GAIN_DB <= self.gain_db <= MAX_MIXER_GAIN_DB:
            raise ValueError(
                f"gain_db must be within {MIN_MIXER_GAIN_DB}..{MAX_MIXER_GAIN_DB}, "
                f"not {self.gain_db}"
            )


def _empty_channels() -> Mapping[str, MixerChannelState]:
    return MappingProxyType({})


@dataclass(frozen=True, slots=True)
class MixerState:
    """One Track's session-only Mixer state, keyed by Stem role.

    A role that has never been changed reads as the neutral channel rather than
    disappearing; the page owns one state per Track and never persists it.
    """

    by_role: Mapping[str, MixerChannelState] = field(default_factory=_empty_channels)

    @classmethod
    def neutral(cls, roles: Iterable[str]) -> MixerState:
        """The neutral state for one version's Stem set."""
        return cls(MappingProxyType({role: MixerChannelState() for role in roles}))

    def channel(self, role: str) -> MixerChannelState:
        """One role's controls, neutral when the role was never touched."""
        return self.by_role.get(role, MixerChannelState())

    def with_channel(self, role: str, channel: MixerChannelState) -> MixerState:
        """A copy with one role's controls replaced."""
        channels = dict(self.by_role)
        channels[role] = channel
        return MixerState(MappingProxyType(channels))

    def reset(self, roles: Iterable[str]) -> MixerState:
        """The neutral state for a new version's Stem set."""
        return MixerState.neutral(roles)

    def audible_roles(self, roles: Iterable[str]) -> tuple[str, ...]:
        """The Stem roles the Mixer sounds, in the order given.

        The shared domain rule owns Mute/Solo precedence so the Mixer, the media
        engine, and the Mixdown cannot drift.
        """
        return shared_audible_roles(
            (role, self.channel(role).muted, self.channel(role).soloed) for role in roles
        )

    def channel_parts(self, roles: Iterable[str]) -> tuple[tuple[str, float, bool, bool], ...]:
        """Each role's identity fields, in the order the caller mixes them.

        A measurement identity compares these projections, so a channel field
        is read in one place rather than once per caller.
        """
        return tuple(
            (
                role,
                self.channel(role).gain_db,
                self.channel(role).muted,
                self.channel(role).soloed,
            )
            for role in roles
        )


@dataclass(frozen=True, slots=True)
class SectionView:
    """One Section's boundaries for the transport.

    Samples are the canonical state; seconds exist so the page can place handles
    and map the playback clock without reaching into the sample rate itself.
    """

    start_sample: int
    end_sample: int

    @property
    def start_s(self) -> float:
        """The in point as seconds on the canonical timeline."""
        return self.start_sample / SECTION_SAMPLE_RATE

    @property
    def end_s(self) -> float:
        """The out point as seconds on the canonical timeline."""
        return self.end_sample / SECTION_SAMPLE_RATE

    @property
    def length_s(self) -> float:
        """The Section's duration in seconds."""
        section = Section(self.start_sample, self.end_sample)
        return section_length_samples(section) / SECTION_SAMPLE_RATE


@dataclass(frozen=True, slots=True)
class MixPreviewTarget:
    """The one temporary Mixer render the page polls.

    ``key`` and ``url`` name the last successfully rendered temporary file, so a
    failed replacement keeps the previous source audible. ``status`` describes
    the latest request; ``url`` is empty until the first success.
    ``measurement_identity`` names the input set and balance that produced
    ``clip_peak_dbfs``; a reader compares it with the state it wants to describe
    and otherwise treats the peak as unmeasured. An empty identity is the
    idle target's absent measurement.
    """

    key: str = ""
    url: str = ""
    status: MixPreviewStatus = "idle"
    clip_peak_dbfs: float | None = None
    error_code: str | None = None
    measurement_identity: str = ""


@dataclass(frozen=True, slots=True)
class OutputRowView:
    """One playable row inside an Output version.

    ``role`` is the artifact's role (``original`` for both the canonical master
    and a shifted master); ``key`` is the marker identity the page keeps stable.
    ``preview`` is present only when the cache can serve it; a browser that fails
    later is the page's concern, not this view's.
    """

    key: str
    role: str
    preview: PreviewTarget | None
    export_key: str | None
    primary: bool
    label: LabelRef = field(default_factory=LabelRef)


@dataclass(frozen=True, slots=True)
class OutputVersion:
    """One tab's worth of Outputs: Original or one Render set.

    Original sorts first and carries no render scope. A Render set keeps its
    pair and scope so the page can re-render, label it, and seek its rendered
    duration without a second lookup; an older set without a recorded duration
    falls back to the Track's duration. ``stale`` records that its inputs
    predate the current Stems.
    """

    key: str
    stale: bool
    scope: RenderScope | None
    semitones: int
    outputs: tuple[OutputRowView, ...]
    speed_percent: int = NEUTRAL_SPEED_PERCENT
    duration_s: float | None = None
    label: LabelRef = field(default_factory=LabelRef)


@dataclass(frozen=True, slots=True)
class TrackOutputView:
    """The Outputs card's whole read for one Track.

    ``active`` is the requested version, or Original when the request no longer
    resolves; ``fell_back`` tells the page to write the effective key back.
    """

    versions: tuple[OutputVersion, ...]
    active: OutputVersion
    fell_back: bool
    has_separation: bool

    @property
    def latest(self) -> OutputVersion | None:
        """The newest Render version, or ``None`` when only Original exists."""
        return self.versions[-1] if len(self.versions) > 1 else None

    @property
    def ab_version(self) -> OutputVersion | None:
        """The newest Render at 100% Speed, or ``None`` when no set is A/B-able.

        A/B compares against the Original only at equal Speed; a slowed set
        must not displace an older 100% set or become the B side itself.
        """
        return next(
            (
                version
                for version in reversed(self.versions)
                if version.scope is not None and version.speed_percent == NEUTRAL_SPEED_PERCENT
            ),
            None,
        )


@dataclass(frozen=True, slots=True)
class ExportedFile:
    """The file one finished Export Job produced, for the toast and its actions."""

    job_id: str
    path: Path
    format: ExportFormat
    size_bytes: int
    duration_s: float
    gain_db: float


@dataclass(frozen=True, slots=True)
class ExportFilenameTemplateValidation:
    """Whether a typed template is valid, and the stable reason when it is not.

    ``reason`` is the domain parser's reason enum; ``token`` names the rejected
    token for an unknown token. The UI maps these to catalogue copy without
    parsing the English exception message.
    """

    reason: ExportFilenameTemplateErrorReason | None = None
    token: str | None = None

    @property
    def valid(self) -> bool:
        """Whether the template can be saved and rendered."""
        return self.reason is None


@dataclass(frozen=True, slots=True)
class ExportFilenamePreviewRow:
    """One named example a Settings preview renders through the template."""

    key: str
    label: LabelRef
    base_name: str


@dataclass(frozen=True, slots=True)
class ExportFilenamePreview:
    """The five example base names one template renders for the preview."""

    rows: tuple[ExportFilenamePreviewRow, ...]


@dataclass(frozen=True, slots=True)
class ImportedFile:
    """The local Source's Native file as the sheet's Imported file block reads it."""

    base_name: str
    suffix: str
    size_bytes: int


@dataclass(frozen=True, slots=True)
class SavedOriginal:
    """The file one finished Save original Job copied, for the toast and Retry."""

    job_id: str
    path: Path
    size_bytes: int
    sha256: str


@dataclass(frozen=True, slots=True)
class ExportBatchItem:
    """One planned output and the outcome the batch recorded for it."""

    key: str
    state: ExportBatchItemState
    path: Path | None = None
    error_code: str | None = None
    error_detail: str | None = None
    error_context: Mapping[str, object] = field(default_factory=lambda: MappingProxyType({}))
    duration_s: float | None = None
    speed_percent: int = NEUTRAL_SPEED_PERCENT
    label: LabelRef = field(default_factory=LabelRef)


@dataclass(frozen=True, slots=True)
class ExportBatchResult:
    """A batch Job's last recorded outcomes, safe to read after any terminal state.

    The runner records ``result_keys`` only on success, so the per-item record
    lives in ``ExportService`` (ADR 0016). The page reads this view instead of
    inferring what was written from the Job's state.
    """

    track_id: str
    source_id: str
    version_key: str
    format: ExportFormat
    destination_dir: Path
    items: tuple[ExportBatchItem, ...]

    @property
    def written(self) -> tuple[ExportBatchItem, ...]:
        return self._items_in(ExportBatchItemState.WRITTEN)

    @property
    def failed(self) -> tuple[ExportBatchItem, ...]:
        return self._items_in(ExportBatchItemState.FAILED)

    @property
    def not_exported(self) -> tuple[ExportBatchItem, ...]:
        return self._items_in(ExportBatchItemState.NOT_EXPORTED)

    @property
    def retry_keys(self) -> tuple[str, ...]:
        """Every failed item, in batch order.

        A failed target may become available again after a fresh Separation, so
        the batch offers Retry for the failed set rather than filtering on the
        error's retryable flag.
        """
        return tuple(item.key for item in self.failed)

    @property
    def remaining_keys(self) -> tuple[str, ...]:
        """Every item that is not written, in batch order."""
        return tuple(
            item.key for item in self.items if item.state is not ExportBatchItemState.WRITTEN
        )

    def _items_in(self, state: ExportBatchItemState) -> tuple[ExportBatchItem, ...]:
        return tuple(item for item in self.items if item.state is state)


@dataclass(frozen=True, slots=True)
class LicenceFiles:
    """The Bundle-root licence artifacts the About modal exposes.

    Frozen builds resolve these beside ``_internal/`` (``Path(sys.executable)``
    parent); a source checkout resolves them at the repository root. Nothing is
    read from the current working directory.
    """

    root: Path
    license: Path
    notices: Path
    source_offer: Path
    licenses_dir: Path

    @property
    def missing(self) -> tuple[Path, ...]:
        """Every required path that is absent, in display order."""
        required = (self.license, self.notices, self.source_offer)
        missing = [path for path in required if not path.is_file()]
        if not self.licenses_dir.is_dir():
            missing.append(self.licenses_dir)
        return tuple(missing)

    @property
    def complete(self) -> bool:
        return not self.missing


@dataclass(frozen=True, slots=True)
class PitchSet:
    """One immutable Render set as the UI and exporters see it.

    ``label`` carries the tab text (``+3``, ``90%``, ``+3 · 90%``, or a
    master/stems qualifier when both scopes exist at one pair); the UI renders
    it at display time. ``duration_s`` is the rendered length, or ``None`` for
    a version-1 set that recorded none. ``based_on_earlier_separation`` records
    that the set's recorded input hashes no longer match the current Stems;
    such a set stays listed and selectable.
    """

    render_key: str
    semitones: int
    scope: RenderScope
    created_at: datetime
    speed_percent: int = NEUTRAL_SPEED_PERCENT
    duration_s: float | None = None
    based_on_earlier_separation: bool = False
    label: LabelRef = field(default_factory=LabelRef)


@dataclass(frozen=True, slots=True)
class SeparationSet:
    """One committed Separation set as the Separation card sees it.

    The artifact store keeps one Stems set per Source: a re-separation
    replaces it. The view is still a list so the UI contract does
    not have to change when an archived set appears; ``set_key`` is the stable
    identity used by preview lookups.
    """

    set_key: str
    created_at: datetime
    stem_roles: tuple[str, ...]
    based_on_earlier_separation: bool = False
    label: LabelRef = field(default_factory=LabelRef)
