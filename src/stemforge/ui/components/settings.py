"""The Settings dialog: one modal over the Workspace page.

Every read and every write goes through ``WorkspaceService``; the dialog never
touches storage directly. Model rows update in place from Job snapshots, so an
open Details disclosure survives a progress tick. Removal is synchronous: a
successful delete returns the row to Download and reports the freed size, while
a failure renders inline and can leave a partially deleted row Not installed with
Download plus the notice.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING

from nicegui import app, ui
from nicegui.events import ValueChangeEventArguments

from stemforge import errors, i18n
from stemforge.application import WorkspaceService
from stemforge.domain.export_template import ExportFilenameTemplateErrorReason
from stemforge.domain.models import Track
from stemforge.domain.section import Section
from stemforge.errors import StemForgeError
from stemforge.integration.shell import PathOpener
from stemforge.ui import formatting
from stemforge.ui.components.diagnostics import (
    ClipboardWriter,
    DiagnosticsProvider,
    error_details,
    open_diagnostics_modal,
)
from stemforge.ui.components.dialog_support import CodedFailureNotice, FolderOpener
from stemforge.ui.failure import JobFailure
from stemforge.ui.semantics import (
    aria_label,
    dismiss_button,
    focus_key,
    heading,
    titled_dialog,
)
from stemforge.ui.toast import toast

if TYPE_CHECKING:
    from stemforge.application import JobView, SeparationModelView


class _ModelAction(StrEnum):
    """The one action a model row's right side can carry."""

    DOWNLOAD = "download"
    INSTALLED = "installed"
    PROGRESS = "progress"


@dataclass
class _ModelRow:
    """One Settings model row's live widgets, never its rendered markup."""

    name: str
    status: ui.label
    action: ui.element
    failure: ui.element
    action_state: _ModelAction | None = None
    download: ui.button | None = None
    remove: ui.button | None = None
    progress_label: ui.label | None = None
    cancel: ui.button | None = None
    retry: ui.button | None = None
    clear_cache: ui.button | None = None
    failure_key: tuple[str, str | None, str | None, bool] | None = None
    progress_text: str | None = None


class SettingsDialog:
    """One modal per open; reads and writes the service, never storage directly."""

    def __init__(
        self,
        service: WorkspaceService,
        *,
        on_language_change: Callable[[str], None] | None = None,
        on_youtube_toggle: Callable[[], None] | None = None,
        on_keyboard_shortcuts_toggle: Callable[[], None] | None = None,
        on_model_change: Callable[[], None] | None = None,
        preview_track: Callable[[], Track | None] | None = None,
        preview_section: Callable[[], Section | None] | None = None,
        open_path: PathOpener | None = None,
        diagnostics: DiagnosticsProvider | None = None,
        clipboard: ClipboardWriter | None = None,
    ) -> None:
        self._service = service
        self._on_language_change = on_language_change
        self._on_youtube_toggle = on_youtube_toggle
        self._on_keyboard_shortcuts_toggle = on_keyboard_shortcuts_toggle
        self._on_model_change = on_model_change
        self._preview_track = preview_track
        self._preview_section = preview_section
        self._open_path = open_path
        self._diagnostics = diagnostics
        self._clipboard = clipboard
        self._template_input: ui.input | None = None
        self._template_error: ui.label | None = None
        self._preview_values: dict[str, ui.label] = {}
        self._cache_size: ui.label | None = None
        self._recent_size: ui.label | None = None
        self._restore_size: ui.label | None = None
        self._youtube_cache_size: ui.label | None = None
        self._clear_cache_button: ui.button | None = None
        self._clear_restore_button: ui.button | None = None
        self._clear_youtube_button: ui.button | None = None
        self._opener: FolderOpener | None = None
        self._dialog: ui.dialog | None = None
        self._model_total: ui.label | None = None
        self._model_rows: dict[str, _ModelRow] = {}
        self._model_failures: dict[str, JobFailure] = {}
        self._model_removal_failures: dict[str, JobFailure] = {}
        self._reported_model_jobs: set[str] = set()
        self._consent_accept: ui.button | None = None
        self._remove_confirm: ui.button | None = None

    def open(self) -> None:
        with (
            titled_dialog(i18n.t("settings.title")) as dialog,
            ui.card().classes("sf-card sf-settings").mark("settings-dialog"),
        ):
            with ui.row().classes("w-full items-center justify-between"):
                heading(i18n.t("settings.title"), level=2, css_class="sf-title")
                dismiss_button(dialog).props(focus_key("settings-dismiss")).mark("settings-dismiss")
            self._storage_section()
            self._separation_models_section()
            self._behaviour_section()
            self._export_section()
            self._support_section()
            self._sync_job_actions()
            timer = ui.timer(0.4, self._sync_job_actions)
            dialog.on_value_change(
                lambda event: timer.activate() if event.value else timer.deactivate()
            )
            with ui.row().classes("w-full justify-end"):
                (
                    ui.button(i18n.t("common.close"), on_click=dialog.close, color=None)
                    .props("flat no-caps " + focus_key("settings-close"))
                    .mark("settings-close")
                )
        self._dialog = dialog
        dialog.open()

    # -- Storage -----------------------------------------------------------

    def _storage_section(self) -> None:
        heading(i18n.t("settings.storage"), level=3, css_class="sf-card-title")
        with ui.element("div").classes("sf-setting-row"):
            with ui.element("div").classes("sf-setting-main"):
                ui.label(i18n.t("settings.cache_label")).classes("sf-setting-label")
                self._cache_size = (
                    ui.label(self._size_text()).classes("sf-fineprint").mark("settings-cache-size")
                )
            self._clear_cache_button = (
                ui.button(i18n.t("settings.cache.clear"), on_click=self._clear_cache, color=None)
                .props("flat no-caps " + focus_key("clear-cached-audio"))
                .mark("clear-cached-audio")
            )
        with ui.element("div").classes("sf-setting-row"):
            with ui.element("div").classes("sf-setting-main"):
                ui.label(i18n.t("settings.recent_clear")).classes("sf-setting-label")
                self._recent_size = (
                    ui.label(self._recent_text())
                    .classes("sf-fineprint")
                    .mark("settings-recent-size")
                )
            (
                ui.button(i18n.t("settings.recent_clear"), on_click=self._clear_recent, color=None)
                .props("flat no-caps " + focus_key("clear-recent"))
                .mark("clear-recent")
            )
        with ui.element("div").classes("sf-setting-row"):
            with ui.element("div").classes("sf-setting-main"):
                ui.label(i18n.t("settings.restore_label")).classes("sf-setting-label")
                self._restore_size = (
                    ui.label(self._restore_text())
                    .classes("sf-fineprint")
                    .mark("settings-restore-size")
                )
            self._clear_restore_button = (
                ui.button(
                    i18n.t("settings.restore_clear"),
                    on_click=self._clear_restore,
                    color=None,
                )
                .props("flat no-caps " + focus_key("clear-restore"))
                .mark("clear-restore")
            )
            self._clear_restore_button.set_enabled(self._service.restore_count() > 0)
        with ui.element("div").classes("sf-setting-row"):
            with ui.element("div").classes("sf-setting-main"):
                ui.label(i18n.t("settings.youtube_cache_label")).classes("sf-setting-label")
                ui.label(i18n.t("settings.youtube_cache_hint")).classes("sf-fineprint")
            with ui.row().classes("items-center gap-3"):
                self._youtube_cache_size = (
                    ui.label(self._youtube_size_text())
                    .classes("sf-fineprint")
                    .mark("youtube-cache-size")
                )
                self._clear_youtube_button = (
                    ui.button(
                        i18n.t("settings.youtube_cache_clear"),
                        on_click=self._clear_youtube_cache,
                        color=None,
                    )
                    .props("flat no-caps " + focus_key("clear-youtube-cache"))
                    .mark("clear-youtube-cache")
                )

    def _any_job_active(self) -> bool:
        return any(snapshot.active for snapshot in self._service.jobs())

    def _sync_job_actions(self) -> None:
        """Mirror model rows and disable actions that would race a running Job."""
        snapshots = self._service.jobs()
        busy = any(snapshot.active for snapshot in snapshots)
        self._sync_separation_models(snapshots)
        for button in (self._clear_cache_button, self._clear_youtube_button):
            if button is not None:
                button.set_enabled(not busy)
        if self._consent_accept is not None:
            self._consent_accept.set_enabled(not busy)
        if self._remove_confirm is not None:
            self._remove_confirm.set_enabled(not busy)

    def _clear_cache(self) -> None:
        if self._any_job_active():
            return
        report = self._service.clear_cache()
        self._refresh_storage()
        toast(
            i18n.t("page.cache_cleared", size=formatting.format_bytes(report.freed_bytes)),
            type="positive",
        )

    def _clear_recent(self) -> None:
        self._service.clear_recent()
        self._refresh_storage()
        toast(i18n.t("settings.recent_cleared"), type="positive")

    def _clear_restore(self) -> None:
        """Delete only the recorded list; Recent files and cached audio stay."""
        if self._service.restore_count() == 0:
            return
        self._service.clear_restore()
        self._refresh_storage()
        toast(i18n.t("settings.restore_cleared"), type="positive")

    def _clear_youtube_cache(self) -> None:
        if self._any_job_active():
            return
        freed = self._service.clear_youtube_cache()
        self._refresh_storage()
        toast(
            i18n.t("settings.youtube_cache_cleared", size=formatting.format_bytes(freed)),
            type="positive",
        )

    def _refresh_storage(self) -> None:
        if self._cache_size is not None:
            self._cache_size.set_text(self._size_text())
        if self._recent_size is not None:
            self._recent_size.set_text(self._recent_text())
        if self._restore_size is not None:
            self._restore_size.set_text(self._restore_text())
        if self._clear_restore_button is not None:
            self._clear_restore_button.set_enabled(self._service.restore_count() > 0)
        if self._youtube_cache_size is not None:
            self._youtube_cache_size.set_text(self._youtube_size_text())

    def _size_text(self) -> str:
        return i18n.t(
            "page.cache_usage",
            used=formatting.format_bytes(self._service.cache_usage_bytes()),
            cap=formatting.format_bytes(self._service.cache_cap_bytes()),
        )

    def _recent_text(self) -> str:
        return formatting.file_count_label(len(self._service.recent_files()))

    def _restore_text(self) -> str:
        count = self._service.restore_count()
        if count == 0:
            return i18n.t("settings.restore_empty")
        return i18n.t("settings.restore_count", count=count)

    def _youtube_size_text(self) -> str:
        return formatting.format_bytes(self._service.youtube_cache_bytes())

    # -- Separation models --------------------------------------------------

    def _separation_models_section(self) -> None:
        """The pinned inventory from the store's cheap status, never a weight re-hash."""
        heading(
            i18n.t("settings.separation_models.section"),
            level=3,
            css_class="sf-card-title",
        ).mark("settings-separation-models")
        models = self._service.separation_models()
        self._model_total = (
            ui.label(formatting.separation_model_weights_total(models))
            .classes("sf-fineprint")
            .mark("settings-model-weights-total")
        )
        for model in models:
            with ui.element("div").classes("sf-setting-row").mark(f"settings-model-{model.name}"):
                with ui.element("div").classes("sf-setting-main"):
                    ui.label(formatting.separation_model_label(model)).classes("sf-setting-label")
                    status = (
                        ui.label(formatting.separation_model_status(model))
                        .classes("sf-fineprint")
                        .mark(f"settings-model-{model.name}-status")
                    )
                action = (
                    ui.row()
                    .classes("items-center gap-3")
                    .mark(f"settings-model-action-{model.name}")
                )
            failure = (
                ui.element("div")
                .classes("sf-notice")
                .props("role=alert")
                .mark(f"settings-model-error-{model.name}")
            )
            failure.set_visibility(False)
            row = _ModelRow(name=model.name, status=status, action=action, failure=failure)
            self._model_rows[model.name] = row
            self._show_model_action(
                row, _ModelAction.INSTALLED if model.installed else _ModelAction.DOWNLOAD
            )

    def _show_model_action(
        self,
        row: _ModelRow,
        state: _ModelAction,
        *,
        busy: bool = False,
    ) -> None:
        """Replace the one right-side action only when its state actually changes."""
        if row.action_state == state:
            if state is _ModelAction.DOWNLOAD and row.download is not None:
                row.download.set_enabled(not busy)
            elif state is _ModelAction.INSTALLED and row.remove is not None:
                row.remove.set_enabled(not busy)
            return
        row.action.clear()
        row.action_state = state
        row.download = None
        row.remove = None
        row.progress_label = None
        row.progress_text = None
        row.cancel = None
        if state is _ModelAction.DOWNLOAD:
            with row.action:
                row.download = (
                    ui.button(
                        i18n.t("settings.separation_models.download"),
                        on_click=lambda _=None, model=row.name: self._open_model_consent(model),
                        color=None,
                    )
                    .props("flat no-caps " + focus_key(f"settings-model-action-{row.name}"))
                    .mark(f"settings-model-download-{row.name}")
                )
            row.download.set_enabled(not busy)
        elif state is _ModelAction.INSTALLED:
            with row.action:
                row.remove = (
                    ui.button(
                        i18n.t("settings.separation_models.remove"),
                        on_click=lambda _=None, model=row.name: self._open_model_removal(model),
                        color=None,
                    )
                    .props("flat no-caps " + focus_key(f"settings-model-action-{row.name}"))
                    .mark(f"settings-model-remove-{row.name}")
                )
            row.remove.set_enabled(not busy)
        elif state is _ModelAction.PROGRESS:
            with row.action:
                row.progress_label = (
                    ui.label("")
                    .classes("sf-fineprint")
                    .mark(f"settings-model-download-progress-{row.name}")
                )
                row.cancel = (
                    ui.button(
                        i18n.t("common.cancel"),
                        on_click=lambda _=None, model=row.name: self._cancel_model_download(model),
                        color=None,
                    )
                    .props("flat no-caps size=sm " + focus_key(f"settings-model-action-{row.name}"))
                    .mark(f"settings-model-download-cancel-{row.name}")
                )

    def _show_model_progress(
        self,
        row: _ModelRow,
        job: JobView,
        *,
        busy: bool,
    ) -> None:
        self._show_model_action(row, _ModelAction.PROGRESS, busy=busy)
        text = formatting.model_download_progress(job)
        if row.progress_label is not None and text != row.progress_text:
            row.progress_text = text
            row.progress_label.set_text(text)

    def _show_model_failure(
        self,
        row: _ModelRow,
        failure: JobFailure,
        *,
        busy: bool,
        retry: bool = True,
    ) -> None:
        """Render one coded failure under a row; retry is a download-only recovery."""
        key = (failure.code, failure.detail, failure.job_id, retry)
        if row.failure_key != key:
            row.failure.clear()
            row.retry = None
            row.clear_cache = None
            reason = formatting.reason_from_detail(failure.detail)
            copy = formatting.copy_for(failure.code, reason, context=failure.context)
            with row.failure:
                ui.label(copy.headline).classes("sf-notice-headline")
                ui.label(copy.action).classes("sf-notice-action")
                error_details(
                    code=failure.code,
                    marker=f"settings-model-error-details-{row.name}",
                    job_id=failure.job_id,
                    log_path=failure.log_path,
                    diagnostics=self._diagnostics,
                    clipboard=self._clipboard,
                    open_path=self._open_path,
                )
                if retry:
                    row.retry = (
                        ui.button(
                            i18n.t("separation.model.retry"),
                            on_click=lambda _=None, model=row.name: self._open_model_consent(model),
                            color=None,
                        )
                        .props(
                            "unelevated no-caps size=sm "
                            + focus_key(f"settings-model-retry-{row.name}")
                        )
                        .mark(f"settings-model-download-retry-{row.name}")
                    )
                if failure.code in {errors.STORAGE_DISK_FULL, errors.STORAGE_CACHE_FULL}:
                    row.clear_cache = (
                        ui.button(
                            i18n.t("settings.cache.clear"),
                            on_click=lambda _=None: self._clear_cache(),
                            color=None,
                        )
                        .props(
                            "flat dense no-caps size=sm "
                            + focus_key(f"settings-model-clear-cache-{row.name}")
                        )
                        .mark(f"settings-model-clear-cache-{row.name}")
                    )
            row.failure_key = key
        row.failure.set_visibility(True)
        if row.retry is not None:
            row.retry.set_enabled(not busy)
        if row.clear_cache is not None:
            row.clear_cache.set_enabled(not busy)

    def _hide_model_failure(self, row: _ModelRow) -> None:
        row.failure.set_visibility(False)

    def _sync_separation_models(self, snapshots: tuple[JobView, ...]) -> None:
        """Mirror Settings rows and totals from the same Job snapshots the page reads."""
        active: dict[str, JobView] = {}
        for snapshot in snapshots:
            if snapshot.kind.value != "model_install":
                continue
            if snapshot.active:
                active[snapshot.title] = snapshot
                continue
            if snapshot.job_id in self._reported_model_jobs:
                continue
            self._reported_model_jobs.add(snapshot.job_id)
            name = snapshot.title
            if name not in self._model_rows:
                continue
            if snapshot.state.value == "failed":
                self._model_failures[name] = JobFailure.from_job(
                    snapshot,
                    fallback_code=errors.SEPARATION_MODEL_DOWNLOAD_FAILED,
                )
            else:
                self._model_failures.pop(name, None)
        for name in active:
            self._model_failures.pop(name, None)
            # A download for this model is the recovery path, so its stale
            # removal failure must not outlive the new attempt.
            self._model_removal_failures.pop(name, None)

        models = self._service.separation_models()
        busy = any(snapshot.active for snapshot in snapshots)
        if self._model_total is not None:
            self._model_total.set_text(formatting.separation_model_weights_total(models))
        for model in models:
            row = self._model_rows.get(model.name)
            if row is None:
                continue
            row.status.set_text(formatting.separation_model_status(model))
            job = active.get(model.name)
            failure = self._model_failures.get(model.name)
            if job is not None:
                self._show_model_progress(row, job, busy=busy)
                self._hide_model_failure(row)
            elif model.installed:
                self._model_failures.pop(model.name, None)
                self._show_model_action(row, _ModelAction.INSTALLED, busy=busy)
                removal = self._model_removal_failures.get(model.name)
                if removal is not None:
                    self._show_model_failure(row, removal, busy=busy, retry=False)
                else:
                    self._hide_model_failure(row)
            else:
                self._show_model_action(row, _ModelAction.DOWNLOAD, busy=busy)
                if failure is not None:
                    self._show_model_failure(row, failure, busy=busy)
                else:
                    removal = self._model_removal_failures.get(model.name)
                    if removal is not None:
                        self._show_model_failure(row, removal, busy=busy, retry=False)
                    else:
                        self._hide_model_failure(row)

    def _open_model_consent(self, name: str) -> None:
        """Show the full licence notice before every download, Retry included."""
        if self._any_job_active():
            return
        models = {model.name: model for model in self._service.separation_models()}
        model: SeparationModelView | None = models.get(name)
        if model is None or model.installed:
            return
        spec = self._service.model_spec(name)
        copy = formatting.model_licence_copy(spec, formatting.separation_model_label(model))
        with (
            titled_dialog(copy.title) as dialog,
            ui.card().classes("sf-card").mark("settings-model-consent-dialog"),
        ):
            heading(copy.title, level=2, css_class="sf-title").mark("settings-model-consent-title")
            ui.label(copy.summary).classes("sf-lede").mark("settings-model-consent-summary")
            ui.label(copy.identity).classes("sf-gate-meta").mark("settings-model-consent-identity")
            ui.label(copy.files).classes("sf-fineprint").mark("settings-model-consent-files")
            heading(copy.details_label, level=3, css_class="sf-card-title")
            ui.label(copy.notice).classes("sf-gate-notice").mark("settings-model-consent-notice")
            ui.label(i18n.t("separation.model.consent")).classes("sf-fineprint").mark(
                "settings-model-consent-consent"
            )
            with ui.row().classes("w-full justify-end gap-2"):
                (
                    ui.button(
                        i18n.t("common.cancel"),
                        on_click=lambda: self._dismiss_model_consent(dialog),
                        color=None,
                    )
                    .props("flat no-caps " + focus_key("settings-model-consent-cancel"))
                    .mark("settings-model-consent-cancel")
                )
                self._consent_accept = (
                    ui.button(
                        copy.accept_label,
                        on_click=lambda: self._confirm_model_download(name, dialog),
                    )
                    .props("unelevated no-caps " + focus_key("settings-model-consent-accept"))
                    .mark("settings-model-consent-accept")
                )
        self._consent_accept.set_enabled(not self._any_job_active())
        dialog.open()

    def _dismiss_model_consent(self, dialog: ui.dialog) -> None:
        """Close and drop the one-shot notice; the next download builds a fresh one."""
        self._consent_accept = None
        dialog.close()
        dialog.delete()

    def _confirm_model_download(self, name: str, dialog: ui.dialog) -> None:
        self._dismiss_model_consent(dialog)
        if self._any_job_active():
            return
        try:
            self._service.install_model(name, accept_licence=True)
        except StemForgeError as error:
            self._model_failures[name] = JobFailure.from_error(error)
        else:
            self._model_failures.pop(name, None)
            self._model_removal_failures.pop(name, None)
        self._sync_job_actions()

    def _open_model_removal(self, name: str) -> None:
        """Confirm over Settings before deleting files; the action is synchronous."""
        if self._any_job_active():
            return
        models = {model.name: model for model in self._service.separation_models()}
        model: SeparationModelView | None = models.get(name)
        if model is None or not model.installed:
            return
        label = formatting.separation_model_label(model)
        size = formatting.model_size(model.total_size_bytes)
        title = i18n.t("settings.separation_models.remove_title", model=label)
        with (
            titled_dialog(title) as dialog,
            ui.card().classes("sf-card").mark("settings-model-remove-dialog"),
        ):
            heading(title, level=2, css_class="sf-title").mark("settings-model-remove-title")
            ui.label(i18n.t("settings.separation_models.remove_body", size=size)).classes(
                "sf-lede"
            ).mark("settings-model-remove-body")
            with ui.row().classes("w-full justify-end gap-2"):
                (
                    ui.button(
                        i18n.t("common.cancel"),
                        on_click=lambda: self._dismiss_model_removal(dialog),
                        color=None,
                    )
                    .props("flat no-caps " + focus_key("settings-model-remove-cancel"))
                    .mark("settings-model-remove-cancel")
                )
                self._remove_confirm = (
                    ui.button(
                        i18n.t("settings.separation_models.remove"),
                        on_click=lambda: self._confirm_model_removal(name, dialog),
                    )
                    .props(
                        "unelevated no-caps color=negative "
                        + focus_key("settings-model-remove-confirm")
                    )
                    .mark("settings-model-remove-confirm")
                )
        self._remove_confirm.set_enabled(not self._any_job_active())
        dialog.open()

    def _dismiss_model_removal(self, dialog: ui.dialog) -> None:
        """Close and drop the one-shot confirmation; a later press builds a fresh one."""
        self._remove_confirm = None
        dialog.close()
        dialog.delete()

    def _confirm_model_removal(self, name: str, dialog: ui.dialog) -> None:
        """Remove synchronously; a failure renders inline under the row."""
        if self._any_job_active():
            self._dismiss_model_removal(dialog)
            return
        try:
            freed = self._service.remove_model(name)
        except StemForgeError as error:
            self._dismiss_model_removal(dialog)
            self._model_removal_failures[name] = JobFailure.from_error(error)
        else:
            self._model_removal_failures.pop(name, None)
            self._model_failures.pop(name, None)
            # The toast runs inside the click's slot context, which the dialog
            # delete would tear down.
            toast(
                i18n.t("settings.separation_models.removed", size=formatting.model_size(freed)),
                type="positive",
            )
            self._dismiss_model_removal(dialog)
            if self._on_model_change is not None:
                self._on_model_change()
        self._sync_job_actions()

    def _cancel_model_download(self, name: str) -> None:
        for snapshot in self._service.jobs():
            if (
                snapshot.active
                and snapshot.kind.value == "model_install"
                and snapshot.title == name
            ):
                self._service.cancel_job(snapshot.job_id)
                toast(i18n.t("page.model_download_cancelled"), type="info")
                self._sync_job_actions()
                return

    # -- Behaviour ---------------------------------------------------------

    def _behaviour_section(self) -> None:
        heading(i18n.t("settings.behaviour"), level=3, css_class="sf-card-title")
        self._language_row()
        with ui.element("div").classes("sf-setting-row"):
            with ui.element("div").classes("sf-setting-main"):
                ui.label(i18n.t("settings.keyboard_shortcuts_label")).classes("sf-setting-label")
            toggle = (
                ui.switch(value=self._service.keyboard_shortcuts_enabled())
                .mark("shortcuts-toggle")
                .props(
                    "dense "
                    + aria_label(i18n.t("settings.keyboard_shortcuts_label"))
                    + " "
                    + focus_key("settings-shortcuts-toggle")
                )
            )
            toggle.on_value_change(self._apply_keyboard_shortcuts_toggle)
        with ui.element("div").classes("sf-setting-row"):
            with ui.element("div").classes("sf-setting-main"):
                ui.label(i18n.t("settings.youtube_label")).classes("sf-setting-label")
                ui.label(i18n.t("settings.youtube_hint")).classes("sf-fineprint")
            toggle = (
                ui.switch(value=self._service.youtube_enabled())
                .mark("youtube-toggle")
                .props(
                    "dense "
                    + aria_label(i18n.t("settings.youtube_label"))
                    + " "
                    + focus_key("settings-youtube-toggle")
                )
            )
            toggle.on_value_change(self._apply_youtube_toggle)
        ui.label(i18n.t("settings.youtube_note")).classes("sf-fineprint").mark(
            "settings-youtube-note"
        )
        ui.label(i18n.t("settings.close_note")).classes("sf-fineprint").mark("settings-close-note")
        ui.label(i18n.t("settings.partial_note")).classes("sf-fineprint").mark(
            "settings-partial-note"
        )

    def _language_row(self) -> None:
        """The first Behaviour row: System / English / Română in their own names."""
        preference = self._service.language_preference()
        system_resolved = i18n.resolve_language(i18n.SYSTEM_PREFERENCE, i18n.system_locale())
        options = {
            i18n.SYSTEM_PREFERENCE: i18n.t(
                "settings.language_system",
                language=i18n.locale_info(system_resolved).autonym,
            ),
            "en": i18n.locale_info("en").autonym,
            "ro": i18n.locale_info("ro").autonym,
        }
        with ui.element("div").classes("sf-setting-row").mark("language-row"):
            with ui.element("div").classes("sf-setting-main"):
                ui.label(i18n.t("settings.language_label")).classes("sf-setting-label")
                ui.label(i18n.t("settings.language_hint")).classes("sf-fineprint").mark(
                    "language-hint"
                )
            (
                ui.select(options, value=preference, on_change=self._apply_language)
                .props(
                    "dense options-dense "
                    + aria_label(i18n.t("settings.language_label"))
                    + " "
                    + focus_key("settings-language-select")
                )
                .mark("language-select")
            )

    def _apply_language(self, event: ValueChangeEventArguments[str | None]) -> None:
        if event.value is None:
            return
        preference = str(event.value)
        self._service.set_language_preference(preference)
        i18n.set_language(preference, system_locale=i18n.system_locale())
        app.config.language = i18n.framework_language(i18n.language())
        if self._dialog is not None:
            self._dialog.close()
        if self._on_language_change is not None:
            self._on_language_change(preference)

    def _apply_youtube_toggle(self, event: ValueChangeEventArguments[bool | None]) -> None:
        self._service.set_youtube_enabled(bool(event.value))
        if self._on_youtube_toggle is not None:
            self._on_youtube_toggle()

    def _apply_keyboard_shortcuts_toggle(
        self, event: ValueChangeEventArguments[bool | None]
    ) -> None:
        self._service.set_keyboard_shortcuts_enabled(bool(event.value))
        if self._on_keyboard_shortcuts_toggle is not None:
            self._on_keyboard_shortcuts_toggle()

    # -- Export ------------------------------------------------------------

    def _export_section(self) -> None:
        """The template field, its syntax help, and the five-row live preview."""
        heading(i18n.t("settings.export.section"), level=3, css_class="sf-card-title")
        template = self._service.export_filename_template()
        with ui.element("div").classes("sf-setting-row").mark("export-template-row"):
            with ui.element("div").classes("sf-setting-main"):
                ui.label(i18n.t("settings.export.label")).classes("sf-setting-label")
                ui.label(i18n.t("settings.export.hint")).classes("sf-fineprint").mark(
                    "export-template-hint"
                )
            with ui.row().classes("items-center gap-2"):
                self._template_input = (
                    ui.input(value=template, on_change=self._apply_export_template)
                    .props(
                        "dense outlined "
                        + aria_label(i18n.t("settings.export.label"))
                        + " "
                        + focus_key("settings-export-template-input")
                    )
                    .classes("w-80")
                    .mark("export-template-input")
                )
                (
                    ui.button(
                        i18n.t("settings.export.reset"),
                        on_click=self._reset_export_template,
                        color=None,
                    )
                    .props("flat no-caps " + focus_key("settings-export-template-reset"))
                    .mark("export-template-reset")
                )
        with ui.element("div").classes("flex flex-col gap-1"):
            ui.label(i18n.t("settings.export.tokens_label")).classes("sf-fineprint")
            ui.label(i18n.t("settings.export.tokens_help")).classes("sf-fineprint").mark(
                "export-template-tokens"
            )
            ui.label(i18n.t("settings.export.groups_help")).classes("sf-fineprint")
            ui.label(i18n.t("settings.export.escapes_help")).classes("sf-fineprint").mark(
                "export-template-escapes"
            )
        self._template_error = (
            ui.label("").classes("sf-field-error").props("role=alert").mark("export-template-error")
        )
        self._template_error.set_visibility(False)
        heading(
            i18n.t("settings.export.preview_title"),
            level=4,
            css_class="sf-versions-label",
        ).mark("export-template-preview-title")
        preview = self._service.preview_export_filename_template(
            template,
            title=self._preview_title(),
            section=self._preview_section_value(),
        )
        with ui.element("div").classes("sf-export-summary").mark("export-template-preview"):
            self._preview_values = {}
            for row in preview.rows:
                with ui.element("div").classes("sf-fact"):
                    ui.label(formatting.label_text(row.label)).classes("sf-fact-key").mark(
                        f"export-template-preview-label-{row.key}"
                    )
                    self._preview_values[row.key] = (
                        ui.label(row.base_name)
                        .classes("sf-fact-value")
                        .mark(f"export-template-preview-{row.key}")
                    )
        ui.label(i18n.t("settings.export.preview_fineprint")).classes("sf-fineprint").mark(
            "export-template-fineprint"
        )

    def _preview_title(self) -> str:
        """The selected Track's title, or the catalogue's fixed example."""
        track = self._preview_track() if self._preview_track is not None else None
        if track is not None:
            return track.title
        return i18n.t("settings.export.preview.example_track")

    def _preview_section_value(self) -> Section | None:
        """The selected Track's committed Section, or ``None`` for the example."""
        return self._preview_section() if self._preview_section is not None else None

    def _apply_export_template(self, event: ValueChangeEventArguments[str]) -> None:
        """Persist a valid edit immediately; an invalid one keeps the last value."""
        value = str(event.value)
        validation = self._service.validate_export_filename_template(value)
        if not validation.valid:
            self._show_template_error(validation.reason, validation.token)
            return
        self._hide_template_error()
        self._service.set_export_filename_template(value)
        self._render_export_preview(value)

    def _reset_export_template(self) -> None:
        template = self._service.reset_export_filename_template()
        self._hide_template_error()
        if self._template_input is not None:
            self._template_input.set_value(template)
        self._render_export_preview(template)

    def _show_template_error(
        self,
        reason: ExportFilenameTemplateErrorReason | None,
        token: str | None,
    ) -> None:
        if self._template_error is None:
            return
        self._template_error.set_text(formatting.export_template_error(reason, token))
        self._template_error.set_visibility(True)

    def _hide_template_error(self) -> None:
        if self._template_error is None:
            return
        self._template_error.set_text("")
        self._template_error.set_visibility(False)

    def _render_export_preview(self, template: str) -> None:
        preview = self._service.preview_export_filename_template(
            template,
            title=self._preview_title(),
            section=self._preview_section_value(),
        )
        for row in preview.rows:
            label = self._preview_values.get(row.key)
            if label is not None:
                label.set_text(row.base_name)

    # -- Support -----------------------------------------------------------

    def _support_section(self) -> None:
        heading(i18n.t("settings.support"), level=3, css_class="sf-card-title")
        with ui.element("div").classes("sf-setting-row"):
            with ui.element("div").classes("sf-setting-main"):
                ui.label(i18n.t("settings.log_label")).classes("sf-setting-label")
                ui.label(i18n.t("settings.log_hint")).classes("sf-fineprint")
            (
                ui.button(i18n.t("settings.open_log_folder"), on_click=self._open_logs, color=None)
                .props("flat no-caps " + focus_key("open-log-folder"))
                .mark("open-log-folder")
            )
        with ui.element("div").classes("sf-setting-row"):
            with ui.element("div").classes("sf-setting-main"):
                ui.label(i18n.t("diagnostics.copy_action")).classes("sf-setting-label")
                ui.label(i18n.t("diagnostics.notice")).classes("sf-fineprint")
            button = (
                ui.button(
                    i18n.t("diagnostics.copy_action"), on_click=self._copy_diagnostics, color=None
                )
                .props("flat no-caps " + focus_key("settings-copy-diagnostics"))
                .mark("settings-copy-diagnostics")
            )
            button.set_enabled(self._diagnostics is not None)
        error = CodedFailureNotice(
            message_marker="settings-error", code_marker="settings-error-code"
        )
        self._opener = FolderOpener(self._open_path, error)

    def _copy_diagnostics(self) -> None:
        if self._diagnostics is None:
            return
        open_diagnostics_modal(self._diagnostics(None), self._clipboard)

    def _open_logs(self) -> None:
        if self._opener is not None:
            self._opener.open(self._service.logs_dir(), failed_code=errors.LOGGING_OPEN_FAILED)
