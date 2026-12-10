"""The Settings dialog: storage, behaviour, and support.

Three sections, in this order:

* **Storage** — the 8 GiB cache meter, Clear cached audio (live tracks stay),
  Clear recent files, Clear the Restore list, and the YouTube tool cache.
* **Behaviour** — the Interface language selector, the persisted YouTube import
  toggle, the close/shutdown contract, and the force-quit export-partial note.
* **Support** — the log folder and Copy diagnostics.

The log folder opens through an injected OS seam, so no test launches a file
manager; a missing or failing seam is the coded ``logging.open_failed`` message.
"""

from __future__ import annotations

from collections.abc import Callable

from nicegui import app, ui
from nicegui.events import ValueChangeEventArguments

from stemforge import errors, i18n
from stemforge.application import WorkspaceService
from stemforge.integration.shell import PathOpener
from stemforge.ui import formatting
from stemforge.ui.components.diagnostics import (
    ClipboardWriter,
    DiagnosticsProvider,
    open_diagnostics_modal,
)
from stemforge.ui.components.dialog_support import CodedFailureNotice, FolderOpener
from stemforge.ui.toast import toast


class SettingsDialog:
    """One modal per open; reads and writes the service, never storage directly."""

    def __init__(
        self,
        service: WorkspaceService,
        *,
        on_language_change: Callable[[str], None] | None = None,
        on_youtube_toggle: Callable[[], None] | None = None,
        on_keyboard_shortcuts_toggle: Callable[[], None] | None = None,
        open_path: PathOpener | None = None,
        diagnostics: DiagnosticsProvider | None = None,
        clipboard: ClipboardWriter | None = None,
    ) -> None:
        self._service = service
        self._on_language_change = on_language_change
        self._on_youtube_toggle = on_youtube_toggle
        self._on_keyboard_shortcuts_toggle = on_keyboard_shortcuts_toggle
        self._open_path = open_path
        self._diagnostics = diagnostics
        self._clipboard = clipboard
        self._cache_size: ui.label | None = None
        self._recent_size: ui.label | None = None
        self._restore_size: ui.label | None = None
        self._youtube_cache_size: ui.label | None = None
        self._clear_cache_button: ui.button | None = None
        self._clear_restore_button: ui.button | None = None
        self._clear_youtube_button: ui.button | None = None
        self._opener: FolderOpener | None = None
        self._dialog: ui.dialog | None = None

    def open(self) -> None:
        with (
            ui.dialog() as dialog,
            ui.card().classes("sf-card sf-settings").mark("settings-dialog"),
        ):
            with ui.row().classes("w-full items-center justify-between"):
                ui.label(i18n.t("settings.title")).classes("sf-title")
                (
                    ui.button(icon="close", on_click=dialog.close, color=None)
                    .props("flat dense round size=sm")
                    .mark("settings-dismiss")
                )
            self._storage_section()
            self._behaviour_section()
            self._support_section()
            self._sync_job_actions()
            timer = ui.timer(0.4, self._sync_job_actions)
            dialog.on_value_change(
                lambda event: timer.activate() if event.value else timer.deactivate()
            )
            with ui.row().classes("w-full justify-end"):
                (
                    ui.button(i18n.t("common.close"), on_click=dialog.close, color=None)
                    .props("flat no-caps")
                    .mark("settings-close")
                )
        self._dialog = dialog
        dialog.open()

    # -- Storage -----------------------------------------------------------

    def _storage_section(self) -> None:
        ui.label(i18n.t("settings.storage")).classes("sf-card-title")
        with ui.element("div").classes("sf-setting-row"):
            with ui.element("div").classes("sf-setting-main"):
                ui.label(i18n.t("settings.cache_label")).classes("sf-setting-label")
                self._cache_size = (
                    ui.label(self._size_text()).classes("sf-fineprint").mark("settings-cache-size")
                )
            self._clear_cache_button = (
                ui.button(i18n.t("settings.cache.clear"), on_click=self._clear_cache, color=None)
                .props("flat no-caps")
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
                .props("flat no-caps")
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
                .props("flat no-caps")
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
                    .props("flat no-caps")
                    .mark("clear-youtube-cache")
                )

    def _any_job_active(self) -> bool:
        return any(snapshot.active for snapshot in self._service.jobs())

    def _sync_job_actions(self) -> None:
        """The two cache clears are disabled while any Job runs."""
        busy = self._any_job_active()
        for button in (self._clear_cache_button, self._clear_youtube_button):
            if button is not None:
                button.set_enabled(not busy)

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

    # -- Behaviour ---------------------------------------------------------

    def _behaviour_section(self) -> None:
        ui.label(i18n.t("settings.behaviour")).classes("sf-card-title")
        self._language_row()
        with ui.element("div").classes("sf-setting-row"):
            with ui.element("div").classes("sf-setting-main"):
                ui.label(i18n.t("settings.keyboard_shortcuts_label")).classes("sf-setting-label")
            toggle = (
                ui.switch(value=self._service.keyboard_shortcuts_enabled())
                .mark("shortcuts-toggle")
                .props("dense")
            )
            toggle.on_value_change(self._apply_keyboard_shortcuts_toggle)
        with ui.element("div").classes("sf-setting-row"):
            with ui.element("div").classes("sf-setting-main"):
                ui.label(i18n.t("settings.youtube_label")).classes("sf-setting-label")
                ui.label(i18n.t("settings.youtube_hint")).classes("sf-fineprint")
            toggle = (
                ui.switch(value=self._service.youtube_enabled())
                .mark("youtube-toggle")
                .props("dense")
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
                .props("dense options-dense")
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

    # -- Support -----------------------------------------------------------

    def _support_section(self) -> None:
        ui.label(i18n.t("settings.support")).classes("sf-card-title")
        with ui.element("div").classes("sf-setting-row"):
            with ui.element("div").classes("sf-setting-main"):
                ui.label(i18n.t("settings.log_label")).classes("sf-setting-label")
                ui.label(i18n.t("settings.log_hint")).classes("sf-fineprint")
            (
                ui.button(i18n.t("settings.open_log_folder"), on_click=self._open_logs, color=None)
                .props("flat no-caps")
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
                .props("flat no-caps")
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
