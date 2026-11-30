"""The Separation feature the UI calls through ``WorkspaceService``.

A Separation names its model. The preferred model in settings is the default,
and every explicit request carries the model through the Job's identity and its
run, so switching models while a Job is queued submits a new Job. The committed
manifest's model is the only provenance read back after a restart.
"""

from __future__ import annotations

from collections.abc import Mapping

from stemforge import errors
from stemforge.application.identity import separation_key
from stemforge.application.state import JobLedger, WorkspaceState
from stemforge.application.views import SeparationSet
from stemforge.artifacts import ArtifactStore
from stemforge.domain.display import SEPARATION_LABEL_KEY, LabelRef
from stemforge.domain.models import JobKind, Track
from stemforge.engines.media import MediaTool
from stemforge.engines.separation import SeparationEngine
from stemforge.errors import StemForgeError
from stemforge.jobs.job import Job, JobContext, JobRun
from stemforge.models import MODEL_NAME, ModelCatalog, ModelSpec, ModelStore
from stemforge.pipeline.separation_job import run_separation_job
from stemforge.settings import SettingsStore


class SeparationService:
    """Owns Separation sets, the model gate, and the post-install resubmit latch."""

    def __init__(
        self,
        artifacts: ArtifactStore,
        ledger: JobLedger,
        workspace: WorkspaceState,
        catalog: ModelCatalog,
        settings: SettingsStore,
        separation: SeparationEngine | None,
        media: MediaTool | None,
    ) -> None:
        self._artifacts = artifacts
        self._ledger = ledger
        self._workspace = workspace
        self._catalog = catalog
        self._settings = settings
        self._separation = separation
        self._media = media
        self._pending: tuple[str, str] | None = None

    def has_separation(self, track: Track) -> bool:
        return self._artifacts.find_separation(track.source_id) is not None

    def separation_sets(self, track: Track) -> tuple[SeparationSet, ...]:
        """Every committed Separation set for the Track, oldest first.

        The store replaces the Stems directory on a re-separation, so there is
        at most one set. The newest set is the last item and is the card's
        default; the tuple shape keeps older labelled sets representable.
        """
        artifact = self._artifacts.find_separation(track.source_id)
        if artifact is None:
            return ()
        recorded = artifact.manifest.get("stems")
        stem_roles = (
            tuple(recorded)
            if isinstance(recorded, list) and all(isinstance(role, str) for role in recorded)
            else self._spec_for(self.separation_model(track)).stems
        )
        return (
            SeparationSet(
                set_key=separation_key(artifact),
                created_at=artifact.created_at,
                stem_roles=stem_roles,
                based_on_earlier_separation=False,
                label=LabelRef(key=SEPARATION_LABEL_KEY),
            ),
        )

    def separation_model(self, track: Track) -> str | None:
        """The model named by the committed manifest, or ``None`` without a set.

        A manifest written before the model was recorded ran Standard, the only
        model that build had; the field is source of truth otherwise.
        """
        artifact = self._artifacts.find_separation(track.source_id)
        if artifact is None:
            return None
        model = artifact.manifest.get("model")
        return model if isinstance(model, str) and model else MODEL_NAME

    def separate(self, track: Track, model: str | None = None) -> str:
        """Submit one Separation Job for ``model``, or raise ``separation.model_missing``.

        A missing model never reaches the runner: the card shows the gate and
        the request is latched with its model so a successful install can
        resubmit exactly that request. A checksum failure is only discovered by
        the Job's before-use verification; the page latches that outcome through
        :meth:`remember_pending_separation`.
        """
        resolved = self._resolve(model)
        try:
            return self._submit_separation(track, resolved)
        except StemForgeError as error:
            if error.code == errors.SEPARATION_MODEL_MISSING:
                self.remember_pending_separation(track.track_id, resolved)
            raise

    def _submit_separation(self, track: Track, model: str) -> str:
        separation = self._separation
        media = self._media
        if separation is None or media is None:
            raise StemForgeError(
                errors.INTERNAL_UNEXPECTED,
                "the separation engines are not configured",
            )
        store = self._catalog.store(model)
        spec = store.spec
        status = store.status()
        if not status.installed:
            raise StemForgeError(
                errors.SEPARATION_MODEL_MISSING,
                "the separation model is not installed",
                detail=f"reason={status.reason or 'absent'}",
                context={
                    "model": status.name,
                    "path": str(status.path),
                    "reason": status.reason or "absent",
                },
            )
        job = Job(
            kind=JobKind.SEPARATE,
            # A model switch while the first Job is queued is a different Job,
            # not a duplicate of the one already waiting.
            identity=(
                JobKind.SEPARATE.value,
                track.source_id,
                spec.name,
                spec.revision,
            ),
            title=track.title,
            run=self._separation_run(track, separation, media, store),
        )
        return self._ledger.submit(
            job,
            track_id=track.track_id,
            source_id=track.source_id,
        )

    def _separation_run(
        self,
        track: Track,
        separation: SeparationEngine,
        media: MediaTool,
        store: ModelStore,
    ) -> JobRun:
        def run(ctx: JobContext) -> Mapping[str, str]:
            result = run_separation_job(
                ctx,
                artifacts=self._artifacts,
                engine=separation,
                media=media,
                models=store,
                source_id=track.source_id,
                title=track.title,
            )
            return {
                "track_id": track.track_id,
                "set_key": separation_key(result.artifact),
                "model": store.spec.name,
            }

        return run

    def pending_separation_track_id(self) -> str | None:
        with self._workspace.lock:
            return self._pending[0] if self._pending is not None else None

    def pending_separation_model(self) -> str | None:
        with self._workspace.lock:
            return self._pending[1] if self._pending is not None else None

    def remember_pending_separation(self, track_id: str, model: str | None = None) -> None:
        if not track_id:
            raise ValueError("track id must not be empty")
        resolved = self._resolve(model)
        with self._workspace.lock:
            if self._pending is None:
                self._pending = (track_id, resolved)

    def resubmit_pending_separation(self, track: Track) -> str | None:
        """Submit the latched Separation exactly once, or ``None``.

        The latch is consumed before the submission is attempted, so a failure
        here (including a second ``model_missing``) cannot loop. ``None`` means
        this Track was not the latched one; nothing is submitted.
        """
        with self._workspace.lock:
            if self._pending is None or self._pending[0] != track.track_id:
                return None
            _, model = self._pending
            self._pending = None
        return self._submit_separation(track, model)

    # -- internals ----------------------------------------------------------

    def _resolve(self, model: str | None) -> str:
        if model is None:
            preferred = self._settings.separation_model
            return preferred if self._catalog.has(preferred) else self._catalog.default_name
        if not self._catalog.has(model):
            raise ValueError(f"unknown separation model: {model}")
        return model

    def _spec_for(self, model: str | None) -> ModelSpec:
        name = model if model is not None and self._catalog.has(model) else self._resolve(None)
        return self._catalog.spec(name)
