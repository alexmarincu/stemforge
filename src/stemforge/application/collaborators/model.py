"""The model-weights feature the UI calls through ``WorkspaceService``.

Every read and every action names one pinned model, defaulting to the preferred
model in settings. The catalog owns each model's store, so installing or
verifying one model never opens another model's files. Consent is shared: one
record at the licence-notice version covers every model.
"""

from __future__ import annotations

from collections.abc import Mapping

from stemforge.application.state import JobLedger
from stemforge.application.views import SeparationModelView
from stemforge.domain.display import LabelRef, separation_model_label_key
from stemforge.domain.models import JobKind, ModelConsent
from stemforge.jobs.job import Job, JobContext, JobRun
from stemforge.models import (
    SELECTABLE_MODEL_NAMES,
    SLOW_MODEL_NAMES,
    ModelCatalog,
    ModelSpec,
    ModelStatus,
    ModelStore,
)
from stemforge.pipeline.model_job import (
    ModelInstallJob,
    Transport,
    consent_is_current,
    require_model_consent,
)
from stemforge.settings import SettingsStore


class ModelService:
    """Owns the model catalog, the preferred model, consent, and install Jobs."""

    def __init__(
        self,
        settings: SettingsStore,
        catalog: ModelCatalog,
        ledger: JobLedger,
        transport: Transport | None,
    ) -> None:
        self._settings = settings
        self._catalog = catalog
        self._ledger = ledger
        self._transport = transport

    # -- preference ---------------------------------------------------------

    def preferred_model(self) -> str:
        return self._settings.separation_model

    def set_preferred_model(self, name: str) -> None:
        if not self._catalog.has(name):
            raise ValueError(f"unknown separation model: {name}")
        self._settings.set_separation_model(name)

    def separation_models(self) -> tuple[SeparationModelView, ...]:
        """Every pinned model, in pin order, with its cheap installed state."""
        return tuple(self._view(spec) for spec in self._catalog.specs)

    # -- reads --------------------------------------------------------------

    def model_spec(self, name: str | None = None) -> ModelSpec:
        return self._catalog.spec(self._resolve(name))

    def model_status(self, name: str | None = None) -> ModelStatus:
        return self._catalog.status(self._resolve(name))

    def verify_model(self, name: str | None = None) -> ModelStatus:
        """Re-hash one model's files; the CLI's pre-prompt check uses this."""
        return self._catalog.store(self._resolve(name)).verify()

    def model_consent(self) -> ModelConsent | None:
        return self._settings.model_consent()

    def model_consent_is_current(self, name: str | None = None) -> bool:
        spec = self.model_spec(name)
        return consent_is_current(
            self._settings.model_consent(),
            required_version=spec.licence_notice_version,
        )

    def accept_model_licence(self, name: str | None = None) -> ModelConsent:
        spec = self.model_spec(name)
        return self._settings.accept_model_licence(version=spec.licence_notice_version)

    # -- install ------------------------------------------------------------

    def install_model(
        self,
        name: str | None = None,
        *,
        accept_licence: bool = False,
        transport: Transport | None = None,
    ) -> str:
        resolved = self._resolve(name)
        store = self._catalog.store(resolved)
        spec = store.spec
        if accept_licence:
            self.accept_model_licence(resolved)
        if not store.is_installed():
            require_model_consent(
                self._settings.model_consent(),
                required_version=spec.licence_notice_version,
            )
        job = Job(
            kind=JobKind.MODEL_INSTALL,
            identity=(JobKind.MODEL_INSTALL.value, spec.name, spec.revision),
            title=spec.name,
            run=self._install_run(store, self._transport if transport is None else transport),
        )
        return self._ledger.submit(job)

    def _install_run(self, store: ModelStore, transport: Transport | None) -> JobRun:
        def run(ctx: JobContext) -> Mapping[str, str]:
            job = ModelInstallJob(
                store=store,
                consent=self._settings.model_consent(),
                transport=transport,
            )
            result = job.run(ctx)
            return {
                "model": result.status.name,
                "sha256": result.status.sha256 or "",
                "path": str(result.status.path),
            }

        return run

    # -- internals ----------------------------------------------------------

    def _resolve(self, name: str | None) -> str:
        return self.preferred_model() if name is None else name

    def _view(self, spec: ModelSpec) -> SeparationModelView:
        status = self._catalog.status(spec.name)
        return SeparationModelView(
            name=spec.name,
            label=LabelRef(key=separation_model_label_key(spec.name)),
            technical_name=spec.name,
            stem_count=len(spec.stems),
            file_count=len(spec.files),
            total_size_bytes=spec.total_size_bytes,
            installed=status.installed,
            verified=_marker_verified(spec, status),
            selectable=spec.name in SELECTABLE_MODEL_NAMES,
            slow=spec.name in SLOW_MODEL_NAMES,
            verified_at=status.verified_at,
        )


def _marker_verified(spec: ModelSpec, status: ModelStatus) -> bool:
    """Whether the cheap marker records every pinned file's hash and size."""
    if not status.installed:
        return False
    recorded = {item.filename: item.sha256 for item in status.files}
    return all(recorded.get(file.filename) == file.sha256 for file in spec.files)
