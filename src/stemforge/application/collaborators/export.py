"""The Export feature the UI calls through ``WorkspaceService``."""

from __future__ import annotations

import json
import threading
from collections.abc import Mapping, Sequence
from pathlib import Path
from types import MappingProxyType

from stemforge import errors
from stemforge.application.renders import render_view
from stemforge.application.state import JobLedger, WorkspaceState
from stemforge.application.views import (
    ExportBatchItem,
    ExportBatchResult,
    ExportedFile,
    ExportFilenamePreview,
    ExportFilenamePreviewRow,
    ExportFilenameTemplateValidation,
    ImportedFile,
    MixerState,
    SavedOriginal,
)
from stemforge.artifacts import ArtifactStore
from stemforge.domain.display import LabelRef
from stemforge.domain.export_template import (
    DEFAULT_EXPORT_FILENAME_TEMPLATE,
    ExportFilenameTemplateError,
    parse_export_filename_template,
)
from stemforge.domain.models import (
    NEUTRAL_SPEED_PERCENT,
    ExportBatchItemState,
    JobKind,
    JobState,
    Track,
    duration_or,
)
from stemforge.domain.section import SECTION_SAMPLE_RATE, Section, section_length_samples
from stemforge.engines.media import ExportFormat, MediaTool
from stemforge.errors import StemForgeError
from stemforge.jobs.job import Job, JobContext, JobRun
from stemforge.pipeline.export_batch_job import (
    ExportBatchItemOutcome,
    batch_targets,
    run_export_batch_job,
)
from stemforge.pipeline.export_job import (
    ExportResult,
    ExportTarget,
    resolve_export_target,
    run_export_job,
)
from stemforge.pipeline.export_job import export_targets as enumerate_export_targets
from stemforge.pipeline.export_names import (
    render_export_base_name,
    section_suffix,
    suggest_base_name,
    unique_export_path,
)
from stemforge.pipeline.mix_source import (
    ORIGINAL_VERSION,
    mixer_channel_part,
    resolve_mix_source,
)
from stemforge.pipeline.mixdown_job import (
    MixdownChannel,
    MixdownSnapshot,
    run_mixdown_job,
)
from stemforge.pipeline.save_original_job import require_native_file, run_save_original_job
from stemforge.settings import SettingsStore

# With no Track open there is no committed Section to show, so the Section row
# needs an example that cannot be mistaken for the user's own boundaries.
_PREVIEW_SECTION_SUFFIX = section_suffix(1_995_525, 3_087_000)


class _BatchOutcomeRecord:
    """The lock-guarded per-item record for one batch Job (ADR 0016).

    It is created before the Job is submitted, so the worker can write an
    outcome the moment it starts, and it is stored by job id once the runner
    assigns one. Reads happen after a terminal state; the lock keeps the record
    safe across the worker and UI threads.
    """

    def __init__(
        self,
        *,
        track_id: str,
        source_id: str,
        version_key: str,
        export_format: ExportFormat,
        destination_dir: Path,
        targets: Sequence[ExportTarget],
        section: Section | None = None,
    ) -> None:
        self._lock = threading.Lock()
        self._track_id = track_id
        self._source_id = source_id
        self._version_key = version_key
        self._format = export_format
        self._destination = destination_dir
        planned_duration = (
            None if section is None else section_length_samples(section) / SECTION_SAMPLE_RATE
        )
        self._items = [
            ExportBatchItem(
                key=target.key,
                state=ExportBatchItemState.NOT_EXPORTED,
                duration_s=planned_duration if planned_duration is not None else target.duration_s,
                speed_percent=target.speed_percent,
                label=target.label,
            )
            for target in targets
        ]

    def record(self, outcome: ExportBatchItemOutcome) -> None:
        with self._lock:
            matched = next(
                (item for item in self._items if item.key == outcome.key),
                None,
            )
            item = ExportBatchItem(
                key=outcome.key,
                state=outcome.state,
                path=outcome.path,
                duration_s=duration_or(
                    outcome.duration_s,
                    matched.duration_s if matched is not None else None,
                ),
                speed_percent=outcome.speed_percent,
                label=outcome.label,
                error_code=outcome.error.code if outcome.error is not None else None,
                error_detail=outcome.error.detail if outcome.error is not None else None,
                error_context=(
                    outcome.error.context if outcome.error is not None else MappingProxyType({})
                ),
            )
            self._items = [
                item if current.key == outcome.key else current for current in self._items
            ]

    def snapshot(self) -> ExportBatchResult:
        with self._lock:
            items = tuple(self._items)
        return ExportBatchResult(
            track_id=self._track_id,
            source_id=self._source_id,
            version_key=self._version_key,
            format=self._format,
            destination_dir=self._destination,
            items=items,
        )


class ExportService:
    """Owns export target enumeration, submission, and result reads."""

    def __init__(
        self,
        settings: SettingsStore,
        artifacts: ArtifactStore,
        ledger: JobLedger,
        workspace: WorkspaceState,
        media: MediaTool | None,
    ) -> None:
        self._settings = settings
        self._artifacts = artifacts
        self._ledger = ledger
        self._workspace = workspace
        self._media = media
        self._batch_lock = threading.Lock()
        self._batch_outcomes: dict[str, _BatchOutcomeRecord] = {}

    def preferred_export_dir(self) -> Path | None:
        preferred = self._settings.preferred_export_dir
        if preferred is not None and preferred.is_dir():
            return preferred
        return None

    def remember_export_dir(self, directory: Path) -> None:
        self._settings.set_export_dir(directory)

    def export_filename_template(self) -> str:
        """Read the stored value."""
        return self._settings.export_filename_template

    def set_export_filename_template(self, template: str) -> None:
        """Hand the typed value to the store's parse-before-write setter."""
        self._settings.set_export_filename_template(template)

    def reset_export_filename_template(self) -> str:
        """Write the default through the store's validating setter and return it."""
        self._settings.set_export_filename_template(DEFAULT_EXPORT_FILENAME_TEMPLATE)
        return DEFAULT_EXPORT_FILENAME_TEMPLATE

    def validate_export_filename_template(self, template: str) -> ExportFilenameTemplateValidation:
        """Parse without writing and report the parser's stable reason."""
        try:
            parse_export_filename_template(template)
        except ExportFilenameTemplateError as error:
            return ExportFilenameTemplateValidation(
                reason=error.reason,
                token=error.token,
            )
        return ExportFilenameTemplateValidation()

    def preview_export_filename_template(
        self,
        template: str,
        *,
        title: str,
        section: Section | None = None,
    ) -> ExportFilenamePreview:
        """Build the five example rows from the resolved token values."""
        section_value = (
            _PREVIEW_SECTION_SUFFIX
            if section is None
            else section_suffix(section.start_sample, section.end_sample)
        )
        rows = (
            ExportFilenamePreviewRow(
                key="original",
                label=LabelRef(key="settings.export.preview.original"),
                base_name=render_export_base_name(title, template=template),
            ),
            ExportFilenamePreviewRow(
                key="stem",
                label=LabelRef(key="settings.export.preview.stem"),
                base_name=render_export_base_name(title, role="vocals", template=template),
            ),
            ExportFilenamePreviewRow(
                key="shifted_speed_stem",
                label=LabelRef(key="settings.export.preview.shifted_speed_stem"),
                base_name=render_export_base_name(
                    title,
                    role="vocals",
                    semitones=3,
                    speed_percent=90,
                    template=template,
                ),
            ),
            ExportFilenamePreviewRow(
                key="mixdown",
                label=LabelRef(key="settings.export.preview.mixdown"),
                base_name=render_export_base_name(title, role="mixdown", template=template),
            ),
            ExportFilenamePreviewRow(
                key="section",
                label=LabelRef(key="settings.export.preview.section"),
                base_name=render_export_base_name(
                    title,
                    section_suffix=section_value,
                    template=template,
                ),
            ),
        )
        return ExportFilenamePreview(rows=rows)

    def export_targets(self, track: Track | str) -> tuple[ExportTarget, ...]:
        """Every existing, valid export selection for one Track.

        The master, the unshifted Stems and Instrumental, and every member of
        each committed pitch render set. Missing artifacts and invalid manifests
        are omitted rather than offered as a failing action.
        """
        found = self._find_track(track)
        if found is None:
            return ()
        return enumerate_export_targets(
            self._artifacts,
            source_id=found.source_id,
            title=found.title,
        )

    def export_batch_targets(
        self,
        track: Track | str,
        version_key: str,
    ) -> tuple[ExportTarget, ...]:
        """The active version's outputs, in card order, without the master.

        This is the one plan the card action, the sheet, and the Job share, so a
        batch never mixes versions or picks up the Original.
        """
        return batch_targets(self.export_targets(track), version_key=version_key)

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
        """Submit one batch Export Job and return its id.

        ``target_keys`` selects a subset for recovery; the order is always the
        batch plan's order, so a failed-only or remaining-only resubmission
        keeps the card's primary-first sequence. A Section is fixed at submit
        time and applied to every selected target, never rescaling per item. The
        whole plan travels with the Job so a normalized subset still derives its
        one shared normalization gain from every output. ``normalize`` is part of the identity,
        so the same subset with and without peak normalization never dedupes;
        the runner returns an existing job id for a duplicate identity and keeps
        the existing record.
        """
        found = self._find_track(track)
        if found is None:
            raise KeyError(track.track_id if isinstance(track, Track) else track)
        media = self._media
        if media is None:
            raise StemForgeError(
                errors.INTERNAL_UNEXPECTED,
                "no media engine is configured for export",
            )

        export_format = ExportFormat(fmt)
        plan = self.export_batch_targets(found, version_key)
        selected = _select_targets(plan, target_keys)
        if not selected:
            raise StemForgeError(
                errors.INTERNAL_UNEXPECTED,
                "there are no outputs to export",
                detail="target",
                context={"track_id": found.track_id, "version": version_key},
            )

        destination = Path(destination_dir).expanduser().absolute()
        selected_template = self._submission_template(template)
        identity = _batch_identity(
            found.track_id,
            version_key,
            export_format,
            selected_template,
            destination,
            selected,
            section,
            normalize,
        )
        outcome = _BatchOutcomeRecord(
            track_id=found.track_id,
            source_id=found.source_id,
            version_key=version_key,
            export_format=export_format,
            destination_dir=destination,
            targets=selected,
            section=section,
        )
        job = Job(
            kind=JobKind.EXPORT_BATCH,
            identity=identity,
            title=found.title,
            run=self._export_batch_run(
                found,
                plan,
                selected,
                export_format,
                destination,
                media,
                outcome,
                section,
                selected_template,
                normalize,
            ),
        )
        job_id = self._ledger.submit(
            job,
            track_id=found.track_id,
            source_id=found.source_id,
        )
        self._remember_batch(job_id, outcome)
        return job_id

    def export_batch_result(self, job_id: str) -> ExportBatchResult | None:
        """The batch's last recorded per-item outcomes, or ``None`` if unknown."""
        with self._batch_lock:
            outcome = self._batch_outcomes.get(job_id)
        return None if outcome is None else outcome.snapshot()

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
        """Submit one Export Job and return its id.

        ``target`` is a value from :meth:`export_targets` or its stable key. The
        Job re-resolves the key against the committed manifests, so a queued
        Export follows a re-separation instead of a stale path. The native save
        dialog and format sheet (#18) own the file name; ``destination_name``
        carries the dialog's sanitised choice so the Job writes that name. A
        Section is captured in the Job identity and closure at submit time, so a
        later edit or clear cannot move the queued boundaries. ``normalize`` is
        part of the identity, so the same target with and without peak
        normalization never dedupes.
        """
        found = self._find_track(track)
        if found is None:
            raise KeyError(track.track_id if isinstance(track, Track) else track)
        media = self._media
        if media is None:
            raise StemForgeError(
                errors.INTERNAL_UNEXPECTED,
                "no media engine is configured for export",
            )

        export_format = ExportFormat(fmt)
        resolved = self._resolve_target(found, target)

        destination = Path(destination_dir).expanduser().absolute()
        selected_template = self._submission_template(template)
        identity: tuple[str, ...] = (
            JobKind.EXPORT.value,
            found.track_id,
            resolved.key,
            export_format.value,
            _template_part(selected_template),
            str(destination),
        )
        if section is not None:
            identity += (f"section:{section.start_sample}-{section.end_sample}",)
        identity += (_normalize_part(normalize),)
        identity += (destination_name or "-",)
        job = Job(
            kind=JobKind.EXPORT,
            identity=identity,
            title=found.title,
            run=self._export_run(
                resolved,
                export_format,
                destination,
                media,
                destination_name,
                section,
                selected_template,
                normalize,
            ),
        )
        return self._ledger.submit(
            job,
            track_id=found.track_id,
            source_id=found.source_id,
        )

    def mixdown_available(self, track: Track | str, version_key: str) -> bool:
        """Whether a configured media engine and a resolved mix source exist.

        Resolution returns ``None`` for a missing master, so this answers
        without raising when the user reaches the action.
        """
        found = self._find_track(track)
        if found is None or self._media is None:
            return False
        return (
            resolve_mix_source(
                self._artifacts,
                source_id=found.source_id,
                version_key=version_key,
                track_duration_s=found.duration_s or 0.0,
            )
            is not None
        )

    def freeze_mixdown(
        self,
        track: Track | str,
        version_key: str,
        state: MixerState,
        section: Section | None,
    ) -> MixdownSnapshot | None:
        """Assemble the resolver's fingerprint and each resolved role's Mixer controls.

        A Render version's Pitch and Speed come from its render view; ``None``
        means the version carries no usable Stems.
        """
        found = self._find_track(track)
        if found is None:
            raise KeyError(track.track_id if isinstance(track, Track) else track)
        resolved = resolve_mix_source(
            self._artifacts,
            source_id=found.source_id,
            version_key=version_key,
            track_duration_s=found.duration_s or 0.0,
        )
        if resolved is None:
            return None
        channels = tuple(
            MixdownChannel(
                role=role,
                gain_db=state.channel(role).gain_db,
                muted=state.channel(role).muted,
                soloed=state.channel(role).soloed,
            )
            for role in resolved.roles
        )
        semitones = 0
        speed_percent = NEUTRAL_SPEED_PERCENT
        if version_key != ORIGINAL_VERSION:
            view = render_view(self._artifacts, found.source_id, version_key)
            if view is not None:
                semitones = view.semitones
                speed_percent = view.speed_percent
        return MixdownSnapshot(
            track_id=found.track_id,
            source_id=found.source_id,
            version_key=version_key,
            title=found.title,
            semitones=semitones,
            speed_percent=speed_percent,
            fingerprint=resolved.fingerprint,
            duration_s=resolved.duration_s,
            channels=channels,
            section=section,
        )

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
        """Refuse silence, build the dedupe identity, and submit the Job.

        The identity carries the frozen fingerprint, every channel's controls,
        the format, template, destination, Section, chosen name, and whether the
        mixdown will be peak-normalized.
        """
        found = self._find_track(track)
        if found is None:
            raise KeyError(track.track_id if isinstance(track, Track) else track)
        if snapshot.track_id != found.track_id or snapshot.source_id != found.source_id:
            raise KeyError(snapshot.track_id)
        media = self._media
        if media is None:
            raise StemForgeError(
                errors.INTERNAL_UNEXPECTED,
                "no media engine is configured for export",
            )
        if not snapshot.audible_roles:
            raise StemForgeError(
                errors.EXPORT_MIXDOWN_SILENT,
                "no Stem is audible in the Mixdown",
                detail="audible",
                context={"track_id": found.track_id, "source_id": found.source_id},
            )

        export_format = ExportFormat(fmt)
        destination = Path(destination_dir).expanduser().absolute()
        selected_template = self._submission_template(template)
        identity: tuple[str, ...] = (
            JobKind.EXPORT.value,
            found.track_id,
            snapshot.target_key,
            snapshot.fingerprint,
            *(
                mixer_channel_part(channel.role, channel.gain_db, channel.muted, channel.soloed)
                for channel in snapshot.channels
            ),
            export_format.value,
            _template_part(selected_template),
            str(destination),
        )
        if snapshot.section is not None:
            identity += (f"section:{snapshot.section.start_sample}-{snapshot.section.end_sample}",)
        identity += (_normalize_part(normalize),)
        identity += (destination_name or "-",)
        job = Job(
            kind=JobKind.EXPORT,
            identity=identity,
            title=found.title,
            run=self._mixdown_run(
                snapshot,
                export_format,
                destination,
                media,
                destination_name,
                selected_template,
                normalize,
            ),
        )
        return self._ledger.submit(
            job,
            track_id=found.track_id,
            source_id=found.source_id,
        )

    def export_result(self, job_id: str) -> ExportedFile | None:
        try:
            snapshot = self._ledger.snapshot(job_id)
        except KeyError:
            return None
        if snapshot.state is not JobState.SUCCEEDED:
            return None
        keys = snapshot.result_keys
        try:
            return ExportedFile(
                job_id=job_id,
                path=Path(keys["path"]),
                format=ExportFormat(keys["format"]),
                size_bytes=int(keys["size"]),
                duration_s=float(keys["duration_s"]),
                gain_db=float(keys["gain_db"]),
            )
        except KeyError, ValueError:
            return None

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
        """The filename the Job would write, without creating anything.

        The format sheet uses this for its size/name summary; the Job uses the
        same collision sequence when it commits. A Section adds the same suffix
        the Job will use.
        """
        found = self._find_track(track)
        if found is None:
            raise KeyError(track.track_id if isinstance(track, Track) else track)
        resolved = self._resolve_target(found, target)
        destination = Path(destination_dir).expanduser().absolute()
        selected_template = self._submission_template(template)
        return unique_export_path(
            destination,
            resolved.base_name_for(section, template=selected_template),
            ExportFormat(fmt).suffix,
        )

    def imported_file(self, track: Track | str) -> ImportedFile | None:
        """Read the manifest's native entry for the sheet, without hashing or probing.

        A YouTube Source is omitted because its native file is the downloaded
        container, not a file the user supplied.
        """
        found = self._find_track(track)
        if found is None:
            return None
        try:
            native = require_native_file(self._artifacts, found.source_id)
        except StemForgeError:
            return None
        return ImportedFile(
            base_name=suggest_base_name(found.title),
            suffix=native.suffix,
            size_bytes=native.size_bytes,
        )

    def submit_save_original(
        self,
        track: Track | str,
        destination_dir: Path | str,
        *,
        destination_name: str | None = None,
    ) -> str:
        """Guard the Source as local, then queue the copy Job.

        The local-only guard runs before submission, so a direct call for a
        YouTube Source fails ``export.original_unavailable``/``not_local``
        instead of queuing a Job that can never succeed. No media engine is
        needed: the Job copies the Native file and never probes or encodes.
        """
        found = self._find_track(track)
        if found is None:
            raise KeyError(track.track_id if isinstance(track, Track) else track)

        require_native_file(self._artifacts, found.source_id)
        destination = Path(destination_dir).expanduser().absolute()
        job = Job(
            kind=JobKind.SAVE_ORIGINAL,
            identity=(
                JobKind.SAVE_ORIGINAL.value,
                found.track_id,
                str(destination),
                destination_name or "-",
            ),
            title=found.title,
            run=self._save_original_run(
                found,
                destination,
                destination_name,
            ),
        )
        return self._ledger.submit(
            job,
            track_id=found.track_id,
            source_id=found.source_id,
        )

    def save_original_result(self, job_id: str) -> SavedOriginal | None:
        """Read the runner's result keys once the Job reports success."""
        try:
            snapshot = self._ledger.snapshot(job_id)
        except KeyError:
            return None
        if snapshot.state is not JobState.SUCCEEDED:
            return None
        keys = snapshot.result_keys
        try:
            return SavedOriginal(
                job_id=job_id,
                path=Path(keys["path"]),
                size_bytes=int(keys["size"]),
                sha256=keys["sha256"],
            )
        except KeyError, ValueError:
            return None

    def _submission_template(self, template: str | None) -> str:
        """An explicit override, or the stored value the user is about to see frozen."""
        return self._settings.export_filename_template if template is None else template

    def _export_run(
        self,
        target: ExportTarget,
        fmt: ExportFormat,
        destination: Path,
        media: MediaTool,
        destination_name: str | None = None,
        section: Section | None = None,
        template: str = DEFAULT_EXPORT_FILENAME_TEMPLATE,
        normalize: bool = False,
    ) -> JobRun:
        def run(ctx: JobContext) -> Mapping[str, str]:
            result = run_export_job(
                ctx,
                artifacts=self._artifacts,
                media=media,
                source_id=target.source_id,
                target=target,
                fmt=fmt,
                destination_dir=destination,
                destination_name=destination_name,
                section=section,
                template=template,
                normalize=normalize,
            )
            return _result_keys(result)

        return run

    def _mixdown_run(
        self,
        snapshot: MixdownSnapshot,
        fmt: ExportFormat,
        destination: Path,
        media: MediaTool,
        destination_name: str | None = None,
        template: str = DEFAULT_EXPORT_FILENAME_TEMPLATE,
        normalize: bool = False,
    ) -> JobRun:
        def run(ctx: JobContext) -> Mapping[str, str]:
            result = run_mixdown_job(
                ctx,
                artifacts=self._artifacts,
                media=media,
                snapshot=snapshot,
                fmt=fmt,
                destination_dir=destination,
                destination_name=destination_name,
                template=template,
                normalize=normalize,
            )
            return _result_keys(result)

        return run

    def _save_original_run(
        self,
        track: Track,
        destination: Path,
        destination_name: str | None,
    ) -> JobRun:
        def run(ctx: JobContext) -> Mapping[str, str]:
            result = run_save_original_job(
                ctx,
                artifacts=self._artifacts,
                source_id=track.source_id,
                title=track.title,
                destination_dir=destination,
                destination_name=destination_name,
            )
            return {
                "path": str(result.path),
                "size": str(result.size_bytes),
                "sha256": result.sha256,
            }

        return run

    def _export_batch_run(
        self,
        track: Track,
        plan: Sequence[ExportTarget],
        targets: Sequence[ExportTarget],
        fmt: ExportFormat,
        destination: Path,
        media: MediaTool,
        outcome: _BatchOutcomeRecord,
        section: Section | None = None,
        template: str = DEFAULT_EXPORT_FILENAME_TEMPLATE,
        normalize: bool = False,
    ) -> JobRun:
        def run(ctx: JobContext) -> Mapping[str, str]:
            return run_export_batch_job(
                ctx,
                artifacts=self._artifacts,
                media=media,
                source_id=track.source_id,
                targets=targets,
                fmt=fmt,
                destination_dir=destination,
                record=outcome.record,
                section=section,
                template=template,
                normalize=normalize,
                plan=plan,
            )

        return run

    def _remember_batch(self, job_id: str, outcome: _BatchOutcomeRecord) -> None:
        """Store the record and drop entries whose Job left the runner history."""
        with self._batch_lock:
            if job_id in self._batch_outcomes:
                return
            self._batch_outcomes[job_id] = outcome
            live = {snapshot.job_id for snapshot in self._ledger.jobs()}
            for stale in tuple(self._batch_outcomes):
                if stale not in live:
                    self._batch_outcomes.pop(stale, None)

    def _resolve_target(self, found: Track, target: ExportTarget | str) -> ExportTarget:
        target_key = target.key if isinstance(target, ExportTarget) else str(target)
        if isinstance(target, ExportTarget) and target.source_id != found.source_id:
            raise StemForgeError(
                errors.MEDIA_PROBE_FAILED,
                "the selected export target belongs to another source",
                detail="target",
                context={"source_id": found.source_id, "target": target_key},
            )
        resolved = resolve_export_target(
            self._artifacts,
            source_id=found.source_id,
            key=target_key,
            title=found.title,
        )
        if resolved is None:
            raise StemForgeError(
                errors.MEDIA_PROBE_FAILED,
                "the selected export target is no longer available",
                detail="target",
                context={"source_id": found.source_id, "target": target_key},
            )
        return resolved

    def _find_track(self, track: Track | str) -> Track | None:
        track_id = track.track_id if isinstance(track, Track) else str(track)
        return self._workspace.find(track_id)


def _result_keys(result: ExportResult) -> Mapping[str, str]:
    """The runner's string result keys shared by a full Export and a Mixdown."""
    return {
        "path": str(result.path),
        "format": result.fmt.value,
        "size": str(result.size_bytes),
        "duration_s": f"{result.duration_s:.6f}",
        "gain_db": f"{result.gain_db:.6f}",
        "normalization_gain_db": f"{result.normalization_gain_db:.6f}",
        "applied_gain_db": f"{result.applied_gain_db:.6f}",
        "sha256": result.sha256,
        "manifest": json.dumps(result.manifest, sort_keys=True, ensure_ascii=False),
    }


def _template_part(template: str) -> str:
    """The Job identity part that makes two templates refuse to dedupe."""
    return f"template:{template}"


def _normalize_part(normalize: bool) -> str:
    """The Job identity part that records the Peak normalize choice."""
    return f"normalize:{'peak' if normalize else 'none'}"


def _batch_identity(
    track_id: str,
    version_key: str,
    fmt: ExportFormat,
    template: str,
    destination: Path,
    targets: Sequence[ExportTarget],
    section: Section | None,
    normalize: bool,
) -> tuple[str, ...]:
    """The one batch Job's identity; the Section and normalize parts record those choices."""
    identity: tuple[str, ...] = (
        JobKind.EXPORT_BATCH.value,
        track_id,
        version_key,
        fmt.value,
        _template_part(template),
        str(destination),
    )
    if section is not None:
        identity += (f"section:{section.start_sample}-{section.end_sample}",)
    identity += (_normalize_part(normalize),)
    return identity + tuple(target.key for target in targets)


def _select_targets(
    available: Sequence[ExportTarget],
    target_keys: Sequence[str] | None,
) -> tuple[ExportTarget, ...]:
    """Filter the plan to a recovery subset while keeping the plan's order."""
    if target_keys is None:
        return tuple(available)
    wanted = set(target_keys)
    selected = tuple(target for target in available if target.key in wanted)
    missing = wanted.difference(target.key for target in selected)
    if missing:
        raise StemForgeError(
            errors.MEDIA_PROBE_FAILED,
            "a selected export target is no longer available",
            detail="target",
            context={"targets": sorted(missing)},
        )
    return selected
