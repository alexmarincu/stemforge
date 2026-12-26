"""The per-Track Separation card: model choice, gate, Job state, and errors.

The card owns view state only (the inline failure, the selected download's
failure, and the stall acknowledgement). Every read and every action goes through
``WorkspaceService``; the Outputs card owns every playable artifact and the page
owns the single ``<audio>`` player. Playback stays enabled while a Job runs; only
actions that would submit a second Job disable.

The selector chooses the model for the next Separation and persists it. The gate
below it describes that model alone, so a corrupt Fine-tuned download never hides
a verified Standard. A replacement names both models and the Render sets that
become stale before it submits.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import replace
from typing import TYPE_CHECKING

from nicegui import ui

from warblekit import errors, i18n
from warblekit.domain.models import RenderScope, Track
from warblekit.errors import WarblekitError
from warblekit.integration.shell import PathOpener
from warblekit.ui import formatting
from warblekit.ui.announcements import AnnouncementLatch, FailureKey
from warblekit.ui.components.diagnostics import (
    ClipboardWriter,
    DiagnosticsProvider,
    error_details,
)
from warblekit.ui.failure import JobFailure
from warblekit.ui.semantics import (
    aria_label,
    dialog_heading,
    focus_key,
    heading,
    pressed,
    titled_dialog,
)

if TYPE_CHECKING:
    from warblekit.application import JobView, SeparationModelView, WorkspaceService

JobStarted = Callable[[str, str, str | None], None]
CancelJob = Callable[[], None]


class SeparationCard:
    """The Separation card for one page; session state is per Track and client."""

    def __init__(
        self,
        service: WorkspaceService,
        *,
        on_job_started: JobStarted,
        on_cancel: CancelJob,
        on_open_about: Callable[[], None] | None = None,
        on_clear_cache: Callable[[], None] | None = None,
        clock: Callable[[], float] = time.monotonic,
        stall_seconds: float = 30.0,
        diagnostics: DiagnosticsProvider | None = None,
        clipboard: ClipboardWriter | None = None,
        open_path: PathOpener | None = None,
    ) -> None:
        self._service = service
        self._on_job_started = on_job_started
        self._on_cancel = on_cancel
        self._on_open_about = on_open_about
        self._on_clear_cache = on_clear_cache
        self._diagnostics = diagnostics
        self._clipboard = clipboard
        self._open_path = open_path
        # Injectable so tests advance time instead of sleeping for minutes.
        self.clock = clock
        self.stall_seconds = stall_seconds
        self._failures: dict[str, JobFailure] = {}
        self._download_failures: dict[str, JobFailure] = {}
        self._error_latches: dict[str, AnnouncementLatch] = {}
        self._gate_latches: dict[str, AnnouncementLatch] = {}
        self._installing_model: str | None = None
        self._current_track_id: str | None = None
        self._job: JobView | None = None
        self._job_signature: tuple[str, int, str, str | None] | None = None
        self._last_change_at: float | None = None
        self._stalled = False
        self._stall_ack: tuple[str, int, str, str | None] | None = None

    # -- composition --------------------------------------------------------

    @ui.refreshable_method
    def build(self, track: Track, *, busy: bool) -> None:
        self._current_track_id = track.track_id
        has_stems = self._service.has_separation(track)
        models = self._service.separation_models()
        by_name = {model.name: model for model in models}
        selected = by_name[self._service.preferred_separation_model()]
        failure = self._failures.get(track.track_id)
        failure_model = _failure_model(failure)
        model_missing = (
            failure is not None
            and failure.code == errors.SEPARATION_MODEL_MISSING
            and failure_model in {None, selected.name}
        )
        checksum_failure: JobFailure | None = None
        for candidate, model_name in (
            (failure, failure_model),
            (self._download_failures.get(selected.name), selected.name),
        ):
            if (
                candidate is not None
                and candidate.code == errors.SEPARATION_MODEL_MISSING
                and formatting.reason_from_detail(candidate.detail) == "checksum"
                and model_name in {None, selected.name}
            ):
                checksum_failure = candidate
                break
        with ui.element("section").classes("sf-card").mark("separation-card"):
            heading(i18n.t("separation.title"), level=2, css_class="sf-card-title")
            self._selector(selected, models, busy=busy)
            gate_visible = not selected.installed or model_missing
            if gate_visible:
                self._gate(selected, busy=busy, checksum_failure=checksum_failure)
            if self._running():
                self._running_block()
                if has_stems:
                    ui.label(i18n.t("separation.last_success")).classes("sf-fineprint").mark(
                        "separation-last-success"
                    )
            elif has_stems:
                ui.label(self._done_copy(track, by_name, selected)).classes(
                    "sf-separation-status"
                ).mark("separation-status")
                if gate_visible or failure is not None:
                    ui.label(i18n.t("separation.last_success")).classes("sf-fineprint").mark(
                        "separation-last-success"
                    )
                if not gate_visible:
                    self._primary(track, busy, again=True)
            elif not gate_visible:
                ui.label(
                    i18n.t(
                        "separation.not_separated",
                        model=formatting.separation_model_label(selected),
                    )
                ).classes("sf-separation-status").mark("separation-status")
                ui.label(
                    i18n.t("separation.not_separated_hint", count=selected.stem_count)
                ).classes("sf-fineprint")
                self._primary(track, busy, again=False)
            self._error(track, busy)
            if not gate_visible and has_stems:
                sets = self._service.separation_sets(track)
                secondary = (
                    len(sets[-1].stem_roles) - 1 if sets else max(0, selected.stem_count - 1)
                )
                ui.label(i18n.t("separation.primary_note", count=secondary)).classes(
                    "sf-fineprint"
                ).mark("separation-primary-note")

    def _done_copy(
        self,
        track: Track,
        by_name: dict[str, SeparationModelView],
        selected: SeparationModelView,
    ) -> str:
        committed = self._service.separation_model(track)
        model = by_name.get(committed) if committed is not None else None
        label = (
            formatting.separation_model_label(model)
            if model is not None
            else committed or formatting.separation_model_label(selected)
        )
        sets = self._service.separation_sets(track)
        count = len(sets[-1].stem_roles) if sets else selected.stem_count
        return i18n.t("separation.done", count=count, model=label)

    # -- model choice -------------------------------------------------------

    def _selector(
        self,
        selected: SeparationModelView,
        models: tuple[SeparationModelView, ...],
        *,
        busy: bool,
    ) -> None:
        with ui.element("div").classes("sf-model-choice-row").mark("separation-model-selector"):
            ui.label(i18n.t("separation.model.choose")).classes("sf-fineprint")
            with (
                ui.element("div")
                .classes("sf-model-choices")
                .props(f"role=group {aria_label(i18n.t('separation.model.choose'))}")
            ):
                for model in models:
                    active = model.name == selected.name
                    button = (
                        ui.button(
                            formatting.separation_model_label(model),
                            on_click=lambda _=None, name=model.name: self._choose_model(name),
                            color=None,
                        )
                        .props(
                            "flat dense no-caps "
                            + pressed(active)
                            + " "
                            + focus_key(f"separation-model-{model.name}")
                        )
                        .classes("sf-control sf-model-choice" + (" is-active" if active else ""))
                        .mark(f"separation-model-{model.name}")
                    )
                    button.set_enabled(not busy)
        ui.label(formatting.separation_model_caption(selected)).classes("sf-fineprint").mark(
            "separation-model-caption"
        )
        note = formatting.separation_model_note(selected)
        if note is not None:
            ui.label(note).classes("sf-fineprint").mark("separation-piano-note")

    def _choose_model(self, name: str) -> None:
        try:
            self._service.set_preferred_separation_model(name)
        except ValueError:
            return
        self.build.refresh()

    # -- model gate ---------------------------------------------------------

    def _gate(
        self,
        model: SeparationModelView,
        *,
        busy: bool = False,
        checksum_failure: JobFailure | None = None,
    ) -> None:
        spec = self._service.model_spec(model.name)
        copy = formatting.model_licence_copy(spec, formatting.separation_model_label(model))
        reason_copy = (
            formatting.copy_for(checksum_failure.code, "checksum")
            if checksum_failure is not None
            else None
        )
        download = (
            self._job is not None
            and self._job.kind.value == "model_install"
            and self._installing_model in {None, model.name}
        )
        download_failure = self._download_failures.get(model.name)
        download_reason = (
            formatting.reason_from_detail(download_failure.detail)
            if download_failure is not None
            else None
        )
        download_copy = (
            formatting.copy_for(
                download_failure.code,
                download_reason,
                context=download_failure.context,
            )
            if download_failure is not None and not download
            else None
        )
        alert_failure = checksum_failure or (
            download_failure if download_copy is not None else None
        )
        alert_copy = reason_copy or download_copy
        gate = ui.element("div").classes("sf-gate").mark("separation-gate")
        if reason_copy is not None or download_failure is not None:
            # A failed install reports only in the gate, so the gate is the alert.
            gate.props("role=alert")
        with gate:
            if reason_copy is not None:
                heading(reason_copy.headline, level=3, css_class="sf-gate-title").mark(
                    "model-checksum-title"
                )
                ui.label(reason_copy.action).classes("sf-gate-summary").mark("model-checksum-hint")
            else:
                heading(copy.title, level=3, css_class="sf-gate-title")
                ui.label(copy.summary).classes("sf-gate-summary").mark("model-summary")
            ui.label(copy.identity).classes("sf-gate-meta").mark("model-identity")
            ui.label(copy.files).classes("sf-fineprint").mark("model-files")
            heading(copy.details_label, level=4, css_class="sf-card-title")
            ui.label(copy.notice).classes("sf-gate-notice").mark("model-licence-notice")
            ui.label(i18n.t("separation.model.consent")).classes("sf-fineprint")
            error_details(
                code=errors.SEPARATION_MODEL_MISSING,
                marker="separation-gate-error",
                job_id=checksum_failure.job_id if checksum_failure is not None else None,
                log_path=checksum_failure.log_path if checksum_failure is not None else None,
                diagnostics=self._diagnostics,
                clipboard=self._clipboard,
                open_path=self._open_path,
            )
            if download_copy is not None:
                assert download_failure is not None
                self._download_error(
                    download_failure,
                    download_copy,
                    model.name,
                    reason=download_reason,
                    busy=busy,
                )
            elif download:
                assert self._job is not None
                progress = formatting.model_download_progress(self._job)
                ui.label(progress).classes("sf-separation-status").mark("model-download-progress")
                (
                    ui.button(
                        i18n.t("common.cancel"),
                        on_click=lambda _=None: self._on_cancel(),
                        color=None,
                    )
                    .props("flat no-caps size=sm " + focus_key("model-download-cancel"))
                    .mark("model-download-cancel")
                )
            elif checksum_failure is not None:
                retry = (
                    ui.button(
                        i18n.t("separation.model.retry"),
                        on_click=lambda _=None, name=model.name: self._download(name),
                    )
                    .props("unelevated no-caps size=sm " + focus_key("model-download-retry"))
                    .mark("model-download-retry")
                )
                retry.set_enabled(not busy)
            else:
                button = (
                    ui.button(
                        copy.accept_label,
                        icon="download",
                        on_click=lambda _=None, name=model.name: self._download(name),
                    )
                    .props("unelevated no-caps size=sm " + focus_key("model-download"))
                    .mark("model-download")
                )
                button.set_enabled(not busy)
            (
                ui.button(
                    copy.details_label, on_click=lambda _=None: self._open_about(), color=None
                )
                .props("flat no-caps size=sm " + focus_key("model-licence-details"))
                .mark("model-licence-details")
            )
        latch = self._gate_latches.setdefault(model.name, AnnouncementLatch())
        if alert_failure is None or alert_copy is None:
            latch.clear()
            return
        latch.announce(FailureKey.of(alert_failure), alert_copy.sentence)

    def _open_about(self) -> None:
        if self._on_open_about is not None:
            self._on_open_about()

    def _download_error(
        self,
        failure: JobFailure,
        copy: formatting.ErrorCopy,
        model_name: str,
        *,
        reason: str | None,
        busy: bool = False,
    ) -> None:
        checksum = failure.code == errors.SEPARATION_MODEL_MISSING and reason == "checksum"
        # The gate above already carries the checksum headline and hint.
        if not checksum:
            ui.label(copy.headline).classes("sf-notice-headline")
            ui.label(copy.action).classes("sf-notice-action")
        error_details(
            code=failure.code,
            marker="separation-model-error"
            if failure.code == errors.SEPARATION_MODEL_DOWNLOAD_FAILED
            else "separation-error",
            job_id=failure.job_id,
            log_path=failure.log_path,
            diagnostics=self._diagnostics,
            clipboard=self._clipboard,
            open_path=self._open_path,
        )
        retry = (
            ui.button(
                i18n.t("separation.model.retry"),
                on_click=lambda _=None, name=model_name: self._download(name),
            )
            .props("unelevated no-caps size=sm " + focus_key("model-download-retry"))
            .mark("model-download-retry")
        )
        retry.set_enabled(not busy)
        if self._on_clear_cache is not None and failure.code in {
            errors.STORAGE_DISK_FULL,
            errors.STORAGE_CACHE_FULL,
        }:
            clear = (
                ui.button(
                    i18n.t("settings.cache.clear"),
                    on_click=lambda _=None: self._on_clear_cache(),
                    color=None,
                )
                .props("flat dense no-caps size=sm " + focus_key("model-download-clear-cache"))
                .mark("model-download-clear-cache")
            )
            clear.set_enabled(not busy)

    # -- running state ------------------------------------------------------

    def _running(self) -> bool:
        return self._job is not None and self._job.active and self._job.kind.value == "separate"

    def _running_block(self) -> None:
        if self._job is None:  # pragma: no cover - guarded by _running
            return
        percent = round(max(0.0, min(1.0, self._job.progress)) * 100)
        ui.label(i18n.t("separation.running", percent=percent)).classes(
            "sf-separation-status"
        ).mark("separation-status")
        ui.linear_progress(value=float(self._job.progress), show_value=False).classes(
            "sf-job-progress"
        ).mark("separation-progress")
        stage = formatting.job_stage(self._job)
        if stage:
            ui.label(stage).classes("sf-fineprint").mark("separation-stage")
        ui.label(i18n.t("separation.worker_note")).classes("sf-fineprint")
        (
            ui.button(
                i18n.t("common.cancel"), on_click=lambda _=None: self._on_cancel(), color=None
            )
            .props("flat no-caps size=sm " + focus_key("separation-cancel"))
            .mark("separation-cancel")
        )
        if self._stalled:
            self._stall_block()

    def _stall_block(self) -> None:
        seconds = max(1, round(self.stall_seconds))
        with ui.element("div").classes("sf-stall").mark("separation-stall"):
            ui.label(i18n.t("separation.stall", seconds=seconds)).classes("sf-stall-text")
            with ui.element("div").classes("sf-actions"):
                (
                    ui.button(
                        i18n.t("separation.keep_waiting"),
                        on_click=lambda _=None: self._keep_waiting(),
                        color=None,
                    )
                    .props("flat no-caps size=sm " + focus_key("separation-keep-waiting"))
                    .mark("separation-keep-waiting")
                )
                (
                    ui.button(
                        i18n.t("common.cancel"),
                        on_click=lambda _=None: self._on_cancel(),
                        color=None,
                    )
                    .props("flat no-caps size=sm " + focus_key("separation-stall-cancel"))
                    .mark("separation-stall-cancel")
                )

    # -- failures -----------------------------------------------------------

    def _error(self, track: Track, busy: bool) -> None:
        failure = self._failures.get(track.track_id)
        if failure is None:
            return
        if failure.code == errors.SEPARATION_MODEL_MISSING:
            # A missing model is the gate's state, not an inline error; another
            # model's failure never hides the gate for the selected model.
            return
        copy = formatting.copy_for(
            failure.code,
            formatting.reason_from_detail(failure.detail),
            context=failure.context,
        )
        error_key = FailureKey.of(failure)
        latch = self._error_latches.setdefault(track.track_id, AnnouncementLatch())
        latch.announce(error_key, copy.sentence)
        with (
            ui.element("div")
            .classes("sf-notice")
            .props("role=alert")
            .mark("separation-error", "separation-notice")
        ):
            ui.label(copy.headline).classes("sf-notice-headline")
            ui.label(copy.action).classes("sf-notice-action")
            error_details(
                code=failure.code,
                marker="separation-error",
                job_id=failure.job_id,
                log_path=failure.log_path,
                diagnostics=self._diagnostics,
                clipboard=self._clipboard,
                open_path=self._open_path,
            )
            if failure.retryable:
                retry = (
                    ui.button(
                        i18n.t("common.retry"),
                        on_click=lambda _=None: self._retry(track),
                    )
                    .props("unelevated no-caps size=sm " + focus_key("separation-retry"))
                    .mark("separation-retry")
                )
                retry.set_enabled(not busy)
            if self._on_clear_cache is not None and failure.code in {
                errors.STORAGE_DISK_FULL,
                errors.STORAGE_CACHE_FULL,
            }:
                clear = (
                    ui.button(
                        i18n.t("settings.cache.clear"),
                        on_click=lambda _=None: self._on_clear_cache(),
                        color=None,
                    )
                    .props("flat dense no-caps size=sm " + focus_key("separation-clear-cache"))
                    .mark("separation-clear-cache")
                )
                clear.set_enabled(not busy)

    # -- actions ------------------------------------------------------------

    def _primary(self, track: Track, busy: bool, *, again: bool) -> None:
        button = (
            ui.button(
                i18n.t("separation.again") if again else i18n.t("separation.action"),
                icon="call_split",
                on_click=lambda _=None: self._request(track, again=again),
            )
            .props("unelevated no-caps " + focus_key("separation-action"))
            .classes("sf-control sf-control--primary")
            .mark("separation-action")
        )
        button.set_enabled(not busy)

    def request_separation(self, track: Track) -> None:
        """The Outputs placeholder's Separate button uses the same request path."""
        self._request(track, again=self._service.has_separation(track))

    def _request(self, track: Track, *, again: bool) -> None:
        selected = self._service.preferred_separation_model()
        committed = self._service.separation_model(track) if again else None
        if committed is not None and committed != selected:
            self._confirm_replacement(track, committed, selected)
            return
        self._submit(track)

    def _confirm_replacement(self, track: Track, current: str, next_model: str) -> None:
        by_name = {model.name: model for model in self._service.separation_models()}
        current_view = by_name.get(current)
        next_view = by_name.get(next_model)
        current_label = (
            formatting.separation_model_label(current_view) if current_view is not None else current
        )
        next_label = (
            formatting.separation_model_label(next_view) if next_view is not None else next_model
        )
        stale = [
            formatting.stems_render_label(item.semitones, item.speed_percent)
            for item in self._service.pitch_sets(track)
            if item.scope is RenderScope.STEMS and not item.based_on_earlier_separation
        ]
        with (
            titled_dialog(i18n.t("separation.replace.title")) as dialog,
            ui.card().classes("sf-card").mark("separation-replace-dialog"),
        ):
            dialog_heading(i18n.t("separation.replace.title"))
            ui.label(
                i18n.t("separation.replace.body", current=current_label, next=next_label)
            ).classes("sf-lede").mark("separation-replace-body")
            if stale:
                ui.label(i18n.t("separation.replace.stale", sets=", ".join(stale))).classes(
                    "sf-fineprint"
                ).mark("separation-replace-stale")
            else:
                ui.label(i18n.t("separation.replace.no_stale")).classes("sf-fineprint").mark(
                    "separation-replace-stale"
                )
            with ui.row().classes("w-full justify-end gap-2"):
                (
                    ui.button(i18n.t("common.cancel"), on_click=dialog.close, color=None)
                    .props("flat no-caps " + focus_key("separation-replace-cancel"))
                    .mark("separation-replace-cancel")
                )
                (
                    ui.button(
                        i18n.t("separation.replace.confirm"),
                        on_click=lambda: self._confirm_replace(track, dialog),
                    )
                    .props("unelevated no-caps " + focus_key("separation-replace-confirm"))
                    .mark("separation-replace-confirm")
                )
        dialog.open()

    def _confirm_replace(self, track: Track, dialog: ui.dialog) -> None:
        dialog.close()
        self._submit(track)

    def _download(self, model_name: str) -> None:
        self._installing_model = model_name
        try:
            job_id = self._service.install_model(model_name, accept_licence=True)
        except WarblekitError as error:
            self._download_failures[model_name] = JobFailure.from_error(error)
            self._gate_latches.pop(model_name, None)
            self._installing_model = None
            self.build.refresh()
            return
        self._download_failures.pop(model_name, None)
        self._on_job_started(job_id, "model_install", None)
        self.build.refresh()

    def _submit(self, track: Track) -> None:
        try:
            job_id = self._service.separate(track)
        except WarblekitError as error:
            self._failures[track.track_id] = JobFailure.from_error(error)
            self._error_latches.pop(track.track_id, None)
            self.build.refresh()
            return
        self._failures.pop(track.track_id, None)
        self._error_latches.pop(track.track_id, None)
        self._on_job_started(job_id, "separate", track.track_id)
        self.build.refresh()

    def _retry(self, track: Track) -> None:
        self._submit(track)

    def _keep_waiting(self) -> None:
        self._stall_ack = self._job_signature
        self._stalled = False
        self.build.refresh()

    # -- page callbacks -----------------------------------------------------

    def observe(self, job: JobView | None) -> None:
        """Track progress and the stall window from the page's poll."""
        if job is None or not job.active:
            if self._job is not None:
                self._job = None
                self._last_change_at = None
                self._stalled = False
                self._stall_ack = None
                self.build.refresh()
            return
        if job.kind.value not in {"separate", "model_install"}:
            if self._job is not None:
                self._job = None
                self._last_change_at = None
                self._stalled = False
                self._stall_ack = None
                self.build.refresh()
            return
        now = float(self.clock())
        signature = (job.job_id, round(job.progress * 1000), job.stage, job.stage.code)
        changed = (
            self._job is None or self._job.job_id != job.job_id or signature != self._job_signature
        )
        if changed:
            self._job_signature = signature
            self._last_change_at = now
            self._stalled = False
            self._stall_ack = None
        self._job = job
        if job.kind.value == "separate" and self._last_change_at is not None:
            silent_for = now - self._last_change_at
            if (
                silent_for >= self.stall_seconds
                and self._stall_ack != signature
                and not self._stalled
            ):
                self._stalled = True
                self.build.refresh()
        if changed:
            self.build.refresh()

    def record_failure(self, track_id: str, failure: JobFailure) -> None:
        self._failures[track_id] = replace(
            failure,
            code=failure.code or errors.SEPARATION_ENGINE_ERROR,
        )
        if failure.code == errors.SEPARATION_MODEL_MISSING:
            self._service.remember_pending_separation(track_id, _failure_model(failure))
        if track_id == self._current_track_id:
            self.build.refresh()

    def record_model_failure(self, failure: JobFailure) -> None:
        model = _failure_model(failure) or self._installing_model
        if model is None:
            model = self._service.preferred_separation_model()
        self._download_failures[model] = replace(
            failure,
            code=failure.code or errors.SEPARATION_MODEL_DOWNLOAD_FAILED,
            retryable=True,
        )
        self._gate_latches.pop(model, None)
        self._installing_model = None
        self._job = None
        self._last_change_at = None
        self.build.refresh()

    def model_installed(self, model: str | None = None) -> None:
        name = model or self._installing_model
        if name is None:
            self._download_failures.clear()
            self._gate_latches.clear()
        else:
            self._download_failures.pop(name, None)
            self._gate_latches.pop(name, None)
        self._installing_model = None
        self._job = None
        self._last_change_at = None
        for track_id, failure in tuple(self._failures.items()):
            if failure.code != errors.SEPARATION_MODEL_MISSING:
                continue
            failure_model = _failure_model(failure)
            if name is None or failure_model is None or failure_model == name:
                self._failures.pop(track_id, None)
                self._error_latches.pop(track_id, None)
        self.build.refresh()

    def record_success(self, track_id: str) -> None:
        self._failures.pop(track_id, None)
        self._error_latches.pop(track_id, None)
        if track_id == self._current_track_id:
            self.build.refresh()

    def clear_failure(self, track_id: str) -> None:
        if self._failures.pop(track_id, None) is not None:
            self._error_latches.pop(track_id, None)
            if track_id == self._current_track_id:
                self.build.refresh()

    def failure_code(self, track_id: str) -> str | None:
        """The rail's red dot needs the last failure without re-rendering the card."""
        failure = self._failures.get(track_id)
        return failure.code if failure is not None else None

    def forget_track(self, track_id: str) -> None:
        """Drop per-Track view state when the Track is removed."""
        self._failures.pop(track_id, None)
        self._error_latches.pop(track_id, None)


def _failure_model(failure: JobFailure | None) -> str | None:
    """The model a coded failure names, when its context carries one."""
    if failure is None or failure.context is None:
        return None
    model = failure.context.get("model")
    return model if isinstance(model, str) and model else None
