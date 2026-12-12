"""``WorkspaceService``: the only API the UI calls.

The facade owns the composition root and the cross-feature operations: it wires
the per-feature collaborators (ADR 0013), delegates their reads and Job
submissions, and keeps ``remove_track`` and ``open_recent`` here because each
spans more than one feature. It is constructible headless: no NiceGUI, no torch,
and injectable placeholders for the ArtifactStore, JobRunner, and engine adapters.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import cast

from stemforge import errors
from stemforge.artifacts import ArtifactStore, ClearReport, EvictionReport, SweepReport
from stemforge.domain.models import (
    NEUTRAL_SPEED_PERCENT,
    ModelConsent,
    OriginKind,
    RenderScope,
    Track,
)
from stemforge.domain.section import Section
from stemforge.domain.workspace import Workspace, WorkspaceSnapshot
from stemforge.engines.media import ExportFormat as ExportFormat
from stemforge.engines.media import MediaTool
from stemforge.engines.pitch import PitchEngine
from stemforge.engines.separation import SeparationEngine
from stemforge.engines.youtube import YouTubeTool, YouTubeVideo
from stemforge.errors import StemForgeError
from stemforge.jobs.models import JobSnapshot
from stemforge.jobs.runner import JobRunner
from stemforge.models import ModelCatalog, ModelSpec, ModelStatus, ModelStore, load_specs
from stemforge.pipeline.export_job import ExportTarget as ExportTarget
from stemforge.pipeline.mixdown_job import MixdownSnapshot
from stemforge.pipeline.model_job import Transport
from stemforge.platform import resources
from stemforge.platform.paths import AppPaths
from stemforge.settings import RecentFile, RestoreEntry, SettingsStore

from .collaborators.cache import CacheService
from .collaborators.export import ExportService
from .collaborators.importing import ImportService
from .collaborators.mix import MixPreviewService
from .collaborators.model import ModelService
from .collaborators.pitch import PitchService
from .collaborators.preview import PreviewService
from .collaborators.recent import RecentService
from .collaborators.restore import RestoreService
from .collaborators.section import SectionService
from .collaborators.separation import SeparationService
from .collaborators.youtube import YouTubeService
from .outputs import track_output_view
from .state import JobLedger, WorkspaceState
from .views import (
    ExportBatchResult,
    ExportedFile,
    ExportFilenamePreview,
    ExportFilenameTemplateValidation,
    ImportedFile,
    LicenceFiles,
    MixerState,
    MixPreviewTarget,
    PitchSet,
    PreviewTarget,
    RemoveOutcome,
    RestoreOfferView,
    RestoreOutcome,
    SavedOriginal,
    SectionView,
    SeparationModelView,
    SeparationSet,
    TrackOutputView,
    WaveformView,
)


@dataclass(frozen=True, slots=True)
class ServiceEngines:
    """The engine adapters a WorkspaceService may call; tests inject fakes."""

    separation: object | None = None
    pitch: object | None = None
    media: MediaTool | None = None
    youtube: YouTubeTool | None = None


class WorkspaceService:
    """Owns the Workspace and orchestrates Jobs on behalf of the UI."""

    def __init__(
        self,
        settings: SettingsStore,
        *,
        paths: AppPaths | None = None,
        artifacts: ArtifactStore | None = None,
        runner: JobRunner | None = None,
        engines: ServiceEngines | None = None,
        models: ModelStore | None = None,
        model_catalog: ModelCatalog | None = None,
        model_transport: Transport | None = None,
        youtube_delay: Callable[[float], None] = time.sleep,
        bundle_root: Path | None = None,
        workspace: Workspace | None = None,
    ) -> None:
        self._settings = settings
        self._paths = paths if paths is not None else settings.paths
        self._bundle_root = (
            Path(bundle_root) if bundle_root is not None else resources.bundle_root()
        )
        self._artifacts = (
            artifacts
            if artifacts is not None
            else ArtifactStore(self._paths, cap_bytes=self._settings.settings.cache_cap_bytes)
        )
        self._runner = runner if runner is not None else JobRunner(paths=self._paths)
        self._engines = engines if engines is not None else ServiceEngines()
        self._catalog = _resolve_catalog(self._paths, models, model_catalog)
        self._state = WorkspaceState(workspace)
        self._ledger = JobLedger(self._runner, self._state.lock)
        self._cache = CacheService(self._artifacts)
        self._model = ModelService(self._settings, self._catalog, self._ledger, model_transport)
        self._restore = RestoreService(self._settings, self._artifacts, self._state)
        self._imports = ImportService(
            self._settings,
            self._artifacts,
            self._ledger,
            self._state,
            self._engines.media,
            on_track_added=self._restore.project,
        )
        self._youtube = YouTubeService(
            self._settings,
            self._paths,
            self._artifacts,
            self._ledger,
            accept_source=self._imports.accept_source,
            youtube=self._engines.youtube,
            media=self._engines.media,
            delay=youtube_delay,
        )
        self._recent = RecentService(self._settings)
        self._export = ExportService(
            self._settings,
            self._artifacts,
            self._ledger,
            self._state,
            self._engines.media,
        )
        self._preview = PreviewService(self._artifacts, self._state)
        self._mix = MixPreviewService(self._artifacts, self._state, self._engines.media)
        self._section_state = SectionService()
        self._pitch = PitchService(
            self._artifacts,
            self._ledger,
            cast("PitchEngine | None", self._engines.pitch),
            self._engines.media,
        )
        self._separation = SeparationService(
            self._artifacts,
            self._ledger,
            self._state,
            self._catalog,
            self._settings,
            cast("SeparationEngine | None", self._engines.separation),
            self._engines.media,
        )

    @property
    def settings(self) -> SettingsStore:
        return self._settings

    @property
    def paths(self) -> AppPaths:
        return self._paths

    @property
    def artifacts(self) -> ArtifactStore:
        return self._artifacts

    @property
    def runner(self) -> JobRunner:
        return self._runner

    @property
    def engines(self) -> ServiceEngines:
        return self._engines

    @property
    def model_catalog(self) -> ModelCatalog:
        """Every pinned model, its spec, and its per-model store."""
        return self._catalog

    @property
    def models(self) -> ModelStore:
        """The preferred model's store; the single-store seam used by the CLI."""
        return self._catalog.store(self._settings.separation_model)

    @property
    def bundle_root(self) -> Path:
        """The directory holding ``LICENSES/`` and the licence documents."""
        return self._bundle_root

    def licence_files(self) -> LicenceFiles:
        """Resolve the Bundle-root licence artifacts without touching the CWD."""
        return LicenceFiles(
            root=self._bundle_root,
            license=self._bundle_root / resources.LICENSE_FILENAME,
            notices=self._bundle_root / resources.NOTICES_FILENAME,
            source_offer=self._bundle_root / resources.SOURCE_OFFER_FILENAME,
            licenses_dir=self._bundle_root / resources.LICENSES_DIRNAME,
        )

    def snapshot(self) -> WorkspaceSnapshot:
        """Return an immutable view of the Workspace for the UI."""
        return self._state.snapshot()

    def recent_files(self) -> tuple[RecentFile, ...]:
        return self._recent.recent_files()

    def remove_recent(self, source_id: str) -> bool:
        return self._recent.remove_recent(source_id)

    def recent_available(self, source_id: str) -> bool:
        """Whether a recent entry can be opened without asking the user to find it."""
        return self._recent.recent_available(source_id)

    def open_recent(self, source_id: str) -> str | None:
        """Re-import one recent entry and return its Job id.

        This is cross-feature composition, so it stays on the facade (ADR 0013):
        the entry is either a local file handled by ``ImportService`` or a
        YouTube URL handled by ``YouTubeService``. A missing local file raises
        the coded ``import.file_unavailable`` before any Job starts (nothing
        starts until the user acts).
        """
        entry = self._recent.find(source_id)
        if entry is None:
            raise KeyError(source_id)
        if entry.origin_kind is OriginKind.YOUTUBE:
            return self._youtube.submit_youtube(entry.origin)
        path = Path(entry.origin)
        if not path.is_file():
            raise StemForgeError(
                errors.IMPORT_FILE_UNAVAILABLE,
                "the recent file is no longer readable",
                detail="missing",
                context={"path": str(path)},
            )
        return self._imports.import_local(path)

    def remove_track(self, track_id: str) -> RemoveOutcome:
        """Remove a Track and delete its cached audio when nothing else uses it.

        Removing the Track that owns an active Job cancels that Job first and
        waits for the runner to acknowledge it, so the runner can
        never delete a cache subtree that a Job is still writing.
        """
        track = self._state.find(track_id)
        if track is None:
            raise KeyError(track_id)
        owned = self._ledger.active_owned_job_ids(
            track_id=track.track_id,
            source_id=track.source_id,
        )
        for job_id in owned:
            self._runner.cancel(job_id)
        if owned:
            self._runner.wait_idle(timeout=5.0)
        with self._state.lock:
            track = self._state.remove_track(track_id)
            self._cache.release_reference(track.source_id)
            still_live = self._cache.is_live(track.source_id)
            self._ledger.forget(owned)
        self._restore.forget(track.track_id)
        if still_live:
            return RemoveOutcome(track=track, cache_removed=False)
        report = self._cache.remove_source(track.source_id)
        removed = report.source_removed or bool(report.renders_removed)
        return RemoveOutcome(track=track, cache_removed=removed, report=report)

    def sweep_stale(self) -> SweepReport:
        """Run the startup sweep once; the UI shows recovery copy when it deleted work."""
        return self._cache.sweep_stale()

    def enforce_cache_cap(self) -> EvictionReport:
        """Run the startup LRU pass after the sweep."""
        return self._cache.enforce_cache_cap()

    def cache_usage_bytes(self) -> int:
        """The cache meter's used size; the UI never reads the store directly."""
        return self._cache.cache_usage_bytes()

    def cache_cap_bytes(self) -> int:
        """The configured cache ceiling."""
        return self._cache.cache_cap_bytes()

    def logs_dir(self) -> Path:
        """The app's log root, shown and opened from Settings → Support."""
        return self._paths.logs

    def youtube_cache_bytes(self) -> int:
        """The size of ``<cache>/yt-dlp/`` shown in Settings."""
        return self._cache.youtube_cache_bytes()

    def clear_youtube_cache(self) -> int:
        """Delete only ``<cache>/yt-dlp/`` and return the bytes freed."""
        return self._cache.clear_youtube_cache()

    def clear_cache(self) -> ClearReport:
        """Delete every non-live cached artifact plus the tool caches."""
        report = self._cache.clear_cache()
        self._restore.prune_after_clear()
        return report

    def clear_recent(self) -> None:
        """Clear the recent-files list; cached audio is untouched."""
        self._recent.clear_recent()

    # -- Restore -----------------------------------------------------------

    def restore_offer(self) -> RestoreOfferView:
        """The validated launch offer, newest first, with invalid entries pruned.

        Validation reads committed manifests metadata-only, so it belongs after
        the startup ``sweep_stale`` and ``enforce_cache_cap`` passes; computing
        it lazily when the page builds naturally runs after both. An absent
        cache root makes the offer unavailable and leaves the record intact.
        """
        return self._restore.offer()

    def restore_tracks(self, source_ids: Collection[str]) -> RestoreOutcome:
        """Reopen the selected recorded Tracks from committed cache manifests.

        No Job, origin read, network request, or Recent write happens here. The
        record is re-projected from the resulting Workspace, so a partial
        Restore keeps only the Tracks that opened and drops unselected entries.
        """
        return self._restore.restore(source_ids)

    def clear_restore(self) -> None:
        """Forget the Restore record; Recent files and cached audio are untouched."""
        self._restore.clear()

    def remember_output_version(self, track_id: str, version_key: str) -> None:
        """Record one Track's selected Output version and re-project the record."""
        self._restore.remember(track_id, version_key)

    def restore_count(self) -> int:
        """The recorded entry count, without validating or scanning the cache."""
        return self._restore.count()

    def restore_entries(self) -> tuple[RestoreEntry, ...]:
        """The recorded entries in rail order, without validating them."""
        return self._restore.entries()

    # -- Outputs -----------------------------------------------------------

    def track_outputs(self, track: Track, requested_version: str) -> TrackOutputView:
        """Every Output version for one Track, with the effective one selected.

        The page keeps the user's selection and passes it as
        ``requested_version``; a selection that no longer resolves falls back to
        Original with ``fell_back`` set so the page can heal its map.
        """
        return track_output_view(
            artifacts=self._artifacts,
            preview=self._preview,
            track=track,
            requested_version=requested_version,
        )

    # -- Preview -----------------------------------------------------------

    def preview_targets(self, track_id: str) -> tuple[PreviewTarget, ...]:
        """The playable previews for one Track, original first."""
        return self._preview.preview_targets(track_id)

    def preview_available(self, track_id: str, key: str) -> bool:
        """Whether the loaded preview target still resolves inside the cache."""
        return self._preview.preview_available(track_id, key)

    def waveform(self, track: Track, key: str) -> WaveformView | None:
        """The requested Output's Waveform, or ``None`` for its placeholder."""
        return self._preview.waveform(track, key)

    def pitch_render_preview_target(
        self,
        track: Track,
        render_key: str,
        role: str,
    ) -> PreviewTarget | None:
        """The preview of one member of a Render set."""
        return self._preview.pitch_render_preview_target(track, render_key, role)

    def pitch_preview_target(self, track: Track, render_key: str) -> PreviewTarget | None:
        """The playable preview of one render set, or ``None`` when it is gone."""
        return self._preview.pitch_preview_target(track, render_key)

    # -- Section -----------------------------------------------------------

    def section(self, track_id: str, version_key: str) -> SectionView | None:
        """The session-only Section for this Track and Output version, if any."""
        return self._section_state.section(track_id, version_key)

    def set_section(self, track_id: str, version_key: str, section: Section) -> SectionView:
        """Store the Section the user just set on the active Output version."""
        return self._section_state.set_section(track_id, version_key, section)

    def clear_section(self, track_id: str | None = None) -> None:
        """Remove the Section; omitting the Track clears whatever is stored."""
        self._section_state.clear_section(track_id)

    # -- Mixer -------------------------------------------------------------

    def mix_preview_target(self, track_id: str) -> MixPreviewTarget:
        """The current temporary Mixer target; polled by the transport timer."""
        return self._mix.mix_preview_target(track_id)

    def request_mix_preview(
        self,
        track: Track,
        version_key: str,
        state: MixerState,
    ) -> None:
        """Resolve one Output version and render its latest-wins temporary mix."""
        self._mix.request_mix_preview(track, version_key, state)

    def stop_mix_preview(self, track_id: str) -> None:
        """Cancel the render and delete the Track's temporary mix file."""
        self._mix.stop_mix_preview(track_id)

    def mix_preview_clip_peak(
        self,
        track: Track,
        version_key: str,
        state: MixerState,
    ) -> float | None:
        """The measured sum peak only while this exact balance produced it."""
        return self._mix.mix_preview_clip_peak(track, version_key, state)

    def mixdown_clip_peak(self, snapshot: MixdownSnapshot) -> float | None:
        """The measured sum peak only while this exact snapshot produced it."""
        return self._mix.mixdown_clip_peak(snapshot)

    def mix_preview_available(self, track_id: str, key: str) -> bool:
        """Whether the loaded temporary mix still exists and matches its key."""
        return self._mix.mix_preview_available(track_id, key)

    def mix_preview_version_available(self, track: Track, version_key: str) -> bool:
        """Whether a version's required Stem masters all resolve for the Mixer."""
        return self._mix.mix_preview_version_available(track, version_key)

    def mix_preview_version_roles(self, track: Track, version_key: str) -> tuple[str, ...]:
        """The version's Stem roles, retained when a master needs repair."""
        return self._mix.mix_preview_version_roles(track, version_key)

    # -- Pitch -------------------------------------------------------------

    def pitch_sets(self, track: Track) -> tuple[PitchSet, ...]:
        """Every committed render set for the Track, oldest first."""
        return self._pitch.pitch_sets(track)

    def pitch_set(
        self,
        track: Track,
        semitones: int,
        scope: RenderScope | str,
        speed_percent: int = NEUTRAL_SPEED_PERCENT,
    ) -> PitchSet | None:
        """The set that satisfies a Render request for ``(pair, scope)``."""
        return self._pitch.pitch_set(track, semitones, scope, speed_percent)

    def render_pitch(
        self,
        track: Track,
        semitones: int,
        scope: RenderScope | str,
        speed_percent: int = NEUTRAL_SPEED_PERCENT,
    ) -> str:
        """Submit one Pitch Render Job and return its id."""
        return self._pitch.render_pitch(track, semitones, scope, speed_percent)

    # -- Separation --------------------------------------------------------

    def has_separation(self, track: Track) -> bool:
        """Whether the Track has committed Stems, so the stems scope can be offered."""
        return self._separation.has_separation(track)

    def separation_sets(self, track: Track) -> tuple[SeparationSet, ...]:
        """Every committed Separation set for the Track, oldest first."""
        return self._separation.separation_sets(track)

    def separation_preview_target(
        self,
        track: Track,
        set_key: str,
        stem: str,
    ) -> PreviewTarget | None:
        """The playable preview of one stem in one Separation set."""
        return self._preview.separation_preview_target(track, set_key, stem)

    def separation_model(self, track: Track) -> str | None:
        """The model recorded by the committed Separation, or ``None``."""
        return self._separation.separation_model(track)

    def separate(self, track: Track, model: str | None = None) -> str:
        """Submit one Separation Job for ``model``, or raise ``separation.model_missing``."""
        return self._separation.separate(track, model)

    def pending_separation_track_id(self) -> str | None:
        """The Track whose Separation waits for the model install, if any."""
        return self._separation.pending_separation_track_id()

    def pending_separation_model(self) -> str | None:
        """The model the latched Separation requested, if any."""
        return self._separation.pending_separation_model()

    def remember_pending_separation(self, track_id: str, model: str | None = None) -> None:
        """Latch one post-install resubmit; the first request wins."""
        self._separation.remember_pending_separation(track_id, model)

    def resubmit_pending_separation(self, track: Track) -> str | None:
        """Submit the latched Separation exactly once, or ``None``."""
        return self._separation.resubmit_pending_separation(track)

    # -- Export ------------------------------------------------------------

    def preferred_export_dir(self) -> Path | None:
        """The last directory the user exported to, when it still exists."""
        return self._export.preferred_export_dir()

    def remember_export_dir(self, directory: Path) -> None:
        """Persist the destination the native save dialog returned."""
        self._export.remember_export_dir(directory)

    def export_filename_template(self) -> str:
        """The persisted Export filename template every new Export renders."""
        return self._export.export_filename_template()

    def set_export_filename_template(self, template: str) -> None:
        """Persist a validated template; invalid syntax raises the domain error."""
        self._export.set_export_filename_template(template)

    def reset_export_filename_template(self) -> str:
        """Restore and persist the shipped template, returning it for the field."""
        return self._export.reset_export_filename_template()

    def validate_export_filename_template(self, template: str) -> ExportFilenameTemplateValidation:
        """Classify a typed template without persisting it."""
        return self._export.validate_export_filename_template(template)

    def preview_export_filename_template(
        self,
        template: str,
        *,
        title: str,
        section: Section | None = None,
    ) -> ExportFilenamePreview:
        """Render the Settings preview's five examples through ``template``.

        ``section`` names the Section row's boundaries when the selected Track
        has a committed Section; otherwise that row keeps the fixed example.
        """
        return self._export.preview_export_filename_template(
            template,
            title=title,
            section=section,
        )

    def export_targets(self, track: Track | str) -> tuple[ExportTarget, ...]:
        """Every existing, valid export selection for one Track."""
        return self._export.export_targets(track)

    def export_batch_targets(
        self,
        track: Track | str,
        version_key: str,
    ) -> tuple[ExportTarget, ...]:
        """The active version's outputs, in card order, without the master."""
        return self._export.export_batch_targets(track, version_key)

    def submit_export_batch(
        self,
        track: Track | str,
        version_key: str,
        fmt: ExportFormat | str,
        destination_dir: Path | str,
        *,
        target_keys: Sequence[str] | None = None,
        section: Section | None = None,
        template: str | None = None,
        normalize: bool = False,
    ) -> str:
        """Submit one batch Export Job for a version and folder."""
        return self._export.submit_export_batch(
            track,
            version_key,
            fmt,
            destination_dir,
            target_keys=target_keys,
            section=section,
            template=template,
            normalize=normalize,
        )

    def export_batch_result(self, job_id: str) -> ExportBatchResult | None:
        """The batch's per-item outcomes, readable after any terminal state."""
        return self._export.export_batch_result(job_id)

    def submit_export(
        self,
        track: Track | str,
        target: ExportTarget | str,
        fmt: ExportFormat | str,
        destination_dir: Path | str,
        *,
        destination_name: str | None = None,
        section: Section | None = None,
        template: str | None = None,
        normalize: bool = False,
    ) -> str:
        """Submit one Export Job and return its id; ``normalize`` is part of the Job identity."""
        return self._export.submit_export(
            track,
            target,
            fmt,
            destination_dir,
            destination_name=destination_name,
            section=section,
            template=template,
            normalize=normalize,
        )

    def export_result(self, job_id: str) -> ExportedFile | None:
        """Return the finished file's facts, or ``None`` before success."""
        return self._export.export_result(job_id)

    def mixdown_available(self, track: Track | str, version_key: str) -> bool:
        """Whether a Mixdown can be offered for one Output version."""
        return self._export.mixdown_available(track, version_key)

    def freeze_mixdown(
        self,
        track: Track | str,
        version_key: str,
        state: MixerState,
        section: Section | None,
    ) -> MixdownSnapshot | None:
        """Freeze one Output version's Mixdown inputs and the current balance."""
        return self._export.freeze_mixdown(track, version_key, state, section)

    def submit_mixdown(
        self,
        track: Track | str,
        snapshot: MixdownSnapshot,
        fmt: ExportFormat | str,
        destination_dir: Path | str,
        *,
        destination_name: str | None = None,
        template: str | None = None,
        normalize: bool = False,
    ) -> str:
        """Queue one Mixdown Job for a frozen snapshot and return its id."""
        return self._export.submit_mixdown(
            track,
            snapshot,
            fmt,
            destination_dir,
            destination_name=destination_name,
            template=template,
            normalize=normalize,
        )

    def preview_export(
        self,
        track: Track | str,
        target: ExportTarget | str,
        fmt: ExportFormat | str,
        destination_dir: Path | str,
        *,
        section: Section | None = None,
        template: str | None = None,
    ) -> Path:
        """The filename the Job would write, without creating anything."""
        return self._export.preview_export(
            track,
            target,
            fmt,
            destination_dir,
            section=section,
            template=template,
        )

    def imported_file(self, track: Track | str) -> ImportedFile | None:
        """The local Source's Imported file facts, or ``None`` when there is none."""
        return self._export.imported_file(track)

    def submit_save_original(
        self,
        track: Track | str,
        destination_dir: Path | str,
        *,
        destination_name: str | None = None,
    ) -> str:
        """Submit one Save original Job and return its id."""
        return self._export.submit_save_original(
            track,
            destination_dir,
            destination_name=destination_name,
        )

    def save_original_result(self, job_id: str) -> SavedOriginal | None:
        """Return the copied file's facts, or ``None`` before success."""
        return self._export.save_original_result(job_id)

    # -- Model -------------------------------------------------------------

    def preferred_separation_model(self) -> str:
        """The model the card selects for the next Separation."""
        return self._settings.separation_model

    def set_preferred_separation_model(self, name: str) -> None:
        """Persist the card's model choice; an unknown name is rejected."""
        self._model.set_preferred_model(name)

    def separation_models(self) -> tuple[SeparationModelView, ...]:
        """Every pinned model with its label, size, and cheap installed state."""
        return self._model.separation_models()

    def model_spec(self, name: str | None = None) -> ModelSpec:
        """One pinned model's identity and licence-notice version."""
        return self._model.model_spec(name)

    def model_status(self, name: str | None = None) -> ModelStatus:
        """A cheap installed-or-not check; the Job/verify seam re-hashes before use."""
        return self._model.model_status(name)

    def verify_model(self, name: str | None = None) -> ModelStatus:
        """Re-hash one model's files before the CLI's consent prompt."""
        return self._model.verify_model(name)

    def model_consent(self) -> ModelConsent | None:
        return self._model.model_consent()

    def model_consent_is_current(self, name: str | None = None) -> bool:
        return self._model.model_consent_is_current(name)

    def accept_model_licence(self, name: str | None = None) -> ModelConsent:
        """Persist the explicit acknowledgement required before downloading."""
        return self._model.accept_model_licence(name)

    def install_model(
        self,
        name: str | None = None,
        *,
        accept_licence: bool = False,
        transport: Transport | None = None,
    ) -> str:
        """Submit one model-install Job and return its id.

        Without a current consent record this raises before submitting, so the
        UI can show the model gate without a failed Job in the history.
        """
        return self._model.install_model(name, accept_licence=accept_licence, transport=transport)

    def remove_model(self, name: str | None = None) -> int:
        """Remove one model's downloaded weights and return the bytes freed.

        Synchronous, never a Job. Cached Stems and Separations, the model's
        catalogue place, and the preferred-model setting survive, so a later
        Separation returns to the download gate for this model. Refused while a
        Job is queued or running.
        """
        return self._model.remove_model(name)

    # -- Jobs ---------------------------------------------------------------

    def jobs(self) -> tuple[JobSnapshot, ...]:
        """Every Job the runner still remembers, newest last."""
        return self._ledger.jobs()

    def job_snapshot(self, job_id: str) -> JobSnapshot:
        """One Job's immutable snapshot; raises ``KeyError`` when forgotten."""
        return self._ledger.snapshot(job_id)

    def cancel_job(self, job_id: str) -> bool:
        """Request cancellation of one Job."""
        return self._ledger.cancel(job_id)

    def language_preference(self) -> str:
        """The persisted ``system``/``en``/``ro`` Interface language."""
        return self._settings.language

    def set_language_preference(self, preference: str) -> None:
        """Persist the Behaviour → Language choice."""
        self._settings.set_language(preference)

    def keyboard_shortcuts_enabled(self) -> bool:
        """Whether the key-claiming shortcut listener is active."""
        return self._settings.keyboard_shortcuts

    def set_keyboard_shortcuts_enabled(self, enabled: bool) -> None:
        """Persist the Behaviour → Keyboard shortcuts switch."""
        self._settings.set_keyboard_shortcuts(enabled)

    def youtube_enabled(self) -> bool:
        """Whether the empty-state YouTube row is enabled."""
        return self._youtube.youtube_enabled()

    def youtube_tool_versions(self) -> Mapping[str, str]:
        """The yt-dlp, yt-dlp-ejs, and Deno versions About must show.

        About renders from package metadata and the pinned Deno version. It
        never instantiates or calls an engine adapter, so opening the modal
        cannot start a subprocess or block the UI event loop (ADR 0003).
        """
        return self._youtube.youtube_tool_versions()

    def set_youtube_enabled(self, enabled: bool) -> None:
        self._youtube.set_youtube_enabled(enabled)

    def youtube_notice_acknowledged(self) -> bool:
        """Whether the one-time YouTube disclaimer was accepted."""
        return self._youtube.youtube_notice_acknowledged()

    def accept_youtube_notice(self) -> None:
        """Persist the one-time YouTube ToS acknowledgment."""
        self._youtube.accept_youtube_notice()

    def validate_youtube(self, url: str) -> YouTubeVideo:
        """Validate one YouTube URL for the field; no Job and no service state.

        The UI calls this before the consent gate, so a rejected paste is only a
        field error and never reaches ``submit_youtube``.
        """
        return self._youtube.validate_youtube(url)

    def submit_youtube(self, url: str) -> str:
        """Validate one YouTube URL synchronously, then submit its import Job.

        The field-level parser runs first, so a playlist, channel, search, or
        foreign host never creates a Job. The runner dedupes the
        Job identity, so a second submit while any ``import_youtube`` Job is
        active returns that Job's id.
        """
        return self._youtube.submit_youtube(url)

    def import_local(self, path: str | Path) -> str:
        """Submit a local import Job and return its id (deduped while active)."""
        return self._imports.import_local(path)


def _resolve_catalog(
    paths: AppPaths,
    models: ModelStore | None,
    catalog: ModelCatalog | None,
) -> ModelCatalog:
    """Honour an explicit catalog, or keep the injected single-store seam."""
    if catalog is not None:
        return catalog
    if models is None:
        return ModelCatalog(paths)
    specs = list(load_specs())
    for index, spec in enumerate(specs):
        if spec.name == models.spec.name:
            specs[index] = models.spec
            break
    else:
        specs.append(models.spec)
    return ModelCatalog(
        paths,
        specs=tuple(specs),
        stores={models.spec.name: models},
    )
