"""The empty-state YouTube row and its one-time consent modal.

The row validates synchronously with the pure parser before the application seam
is called, so a playlist, channel, search, or foreign host is only a field error.
A valid submit reports in
the one Job bar, and the page refreshes the row when the Job ends.

All prose resolves through the English catalogue. The only state this component owns is
view state (the error line, the pending paste, and the declined flag); the
acknowledgment and the enable/disable setting are persisted by ``SettingsStore``.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

from nicegui import ui

from warblekit import errors, i18n
from warblekit.errors import WarblekitError
from warblekit.integration.shell import PathOpener
from warblekit.ui import announcements, formatting
from warblekit.ui.components.diagnostics import (
    ClipboardWriter,
    DiagnosticsProvider,
    error_details,
)
from warblekit.ui.semantics import (
    aria_label,
    dialog_heading,
    focus_key,
    restore_focus,
    titled_dialog,
)

if TYPE_CHECKING:
    from nicegui.client import Client

    from warblekit.application import WorkspaceService


class YouTubeRow:
    """The URL field, Import action, field error, and consent gate."""

    def __init__(
        self,
        service: WorkspaceService,
        *,
        busy: bool = False,
        declined: bool = False,
        focus_prefix: str = "youtube",
        on_submitted: Callable[[str, str], None] | None = None,
        on_declined: Callable[[], None] | None = None,
        diagnostics: DiagnosticsProvider | None = None,
        clipboard: ClipboardWriter | None = None,
        open_path: PathOpener | None = None,
    ) -> None:
        self._service = service
        self._client: Client | None = None
        self._busy = busy
        self._on_submitted = on_submitted
        self._on_declined = on_declined
        self._diagnostics = diagnostics
        self._clipboard = clipboard
        self._open_path = open_path
        self._declined = declined
        self._pending_url: str | None = None
        self._dialog: ui.dialog | None = None
        self._input: ui.input | None = None
        self._button: ui.button | None = None
        self._error: ui.label | None = None
        self._error_details: ui.column | None = None
        self._status: ui.label | None = None
        self._focus_prefix = focus_prefix
        self._dialog_opener: str | None = None

    def _focus_key(self, name: str) -> str:
        return focus_key(f"{self._focus_prefix}-{name}")

    def build(self) -> None:
        if not self._service.youtube_enabled():
            return
        with ui.element("div").classes("sf-yt").mark("youtube-row"):
            with ui.element("div").classes("sf-yt-row"):
                self._input = (
                    ui.input(placeholder=i18n.t("youtube.url_placeholder"))
                    .props(
                        "dense outlined "
                        + aria_label(i18n.t("youtube.url_label"))
                        + " "
                        + self._focus_key("url")
                    )
                    .classes("sf-yt-input")
                    .mark("youtube-url")
                )
                self._client = self._input.client
                self._input.on("keydown.enter", lambda _=None: self.handle_submit("url"))
                self._button = (
                    ui.button(
                        i18n.t("youtube.import"),
                        on_click=lambda _=None: self.handle_submit("import"),
                    )
                    .props("unelevated no-caps " + self._focus_key("import"))
                    .classes("sf-yt-button")
                    .mark("youtube-import")
                )
            self._error = (
                ui.label("").classes("sf-yt-error").props("role=alert").mark("youtube-field-error")
            )
            self._error.set_visibility(False)
            self._error_details = ui.column().classes("w-full").mark("youtube-error-details")
            self._error_details.set_visibility(False)
            self._status = (
                ui.label("")
                .classes("sf-yt-status")
                .props("role=status aria-live=polite")
                .mark("youtube-status")
            )
            self._status.set_visibility(False)
            ui.label(i18n.t("youtube.disclaimer")).classes("sf-yt-disclaimer").mark(
                "youtube-disclaimer"
            )
        if self._declined:
            self._apply_declined()
        elif self._busy:
            self.set_busy(True)

    def set_busy(self, busy: bool) -> None:
        """Disable the controls while any Job runs."""
        self._busy = busy
        if self._declined:
            return
        if self._input is not None:
            self._input.set_enabled(not busy)
        if self._button is not None:
            self._button.set_enabled(not busy)

    def set_declined(self) -> None:
        """Apply the page's shared decline to this surface."""
        self._declined = True
        self._apply_declined()

    def _apply_declined(self) -> None:
        if self._input is not None:
            self._input.set_enabled(False)
        if self._button is not None:
            self._button.set_enabled(False)
        if self._status is not None:
            self._status.set_text(i18n.t("youtube.declined"))
            self._status.set_visibility(True)

    def handle_submit(self, opener: str = "import") -> None:
        """Validate at submit, then either ask for consent or call the seam."""
        if self._declined or self._input is None:
            return
        raw = (self._input.value or "").strip()
        try:
            self._service.validate_youtube(raw)
        except WarblekitError as error:
            self._show_field_error(error)
            return
        except Exception:  # pragma: no cover - defensive; no raw trace in the UI
            self._show_field_error(
                WarblekitError(errors.INTERNAL_UNEXPECTED, "youtube validation failed")
            )
            return
        self._clear_field_error()
        if not self._service.youtube_notice_acknowledged():
            self._pending_url = raw
            self._open_consent(opener)
            return
        self._submit(raw)

    def _submit(self, raw: str) -> None:
        try:
            job_id = self._service.submit_youtube(raw)
        except WarblekitError as error:
            self._show_field_error(error)
            return
        except Exception:  # pragma: no cover - defensive; no raw trace in the UI
            self._show_field_error(
                WarblekitError(errors.INTERNAL_UNEXPECTED, "youtube import seam failed")
            )
            return
        if self._status is not None:
            self._status.set_visibility(False)
        if self._on_submitted is not None:
            self._on_submitted(job_id, raw)

    def _open_consent(self, opener: str) -> None:
        if self._dialog is not None:
            return
        self._dialog_opener = f"{self._focus_prefix}-{opener}"
        title = i18n.t("page.youtube_modal_title")
        dialog = titled_dialog(title)
        self._dialog = dialog
        dialog.on_value_change(self._on_consent_change)
        with dialog, ui.card().classes("sf-card sf-consent").mark("youtube-consent"):
            dialog_heading(title)
            ui.label(i18n.t("youtube.consent_body")).classes("sf-lede")
            with ui.row().classes("w-full justify-end gap-2"):
                (
                    ui.button(i18n.t("common.cancel"), on_click=self._decline, color=None)
                    .props("flat no-caps " + self._focus_key("consent-cancel"))
                    .mark("youtube-consent-cancel")
                )
                (
                    ui.button(i18n.t("youtube.accept"), on_click=self._accept)
                    .props("unelevated no-caps " + self._focus_key("consent-accept"))
                    .mark("youtube-consent-accept")
                )
        dialog.open()

    def _on_consent_change(self, event: object) -> None:
        """Escape or the backdrop abandons this attempt, never the consent."""
        value = getattr(event, "value", None)
        if value or self._dialog is None:
            return
        self._pending_url = None
        self._close_dialog()

    def _accept(self) -> None:
        self._service.accept_youtube_notice()
        self._close_dialog()
        pending = self._pending_url
        self._pending_url = None
        if pending is not None:
            self._submit(pending)

    def _decline(self) -> None:
        self._pending_url = None
        self._close_dialog()
        self.set_declined()
        if self._on_declined is not None:
            self._on_declined()

    def _close_dialog(self) -> None:
        dialog = self._dialog
        self._dialog = None
        if dialog is not None:
            dialog.close()
            dialog.delete()
        opener = self._dialog_opener or f"{self._focus_prefix}-import"
        self._dialog_opener = None
        restore_focus(opener, client=self._client)

    def _show_field_error(self, error: WarblekitError) -> None:
        copy = formatting.copy_for(error.code, formatting.reason_from_detail(error.detail))
        if self._error is not None:
            self._error.set_text(copy.headline)
            self._error.set_visibility(True)
            announcements.announce_assertive(copy.headline)
        if self._error_details is not None:
            self._error_details.clear()
            with self._error_details:
                error_details(
                    code=error.code,
                    marker="youtube-error",
                    diagnostics=self._diagnostics,
                    clipboard=self._clipboard,
                    open_path=self._open_path,
                )
            self._error_details.set_visibility(self._diagnostics is not None)
        if self._status is not None:
            self._status.set_visibility(False)

    def _clear_field_error(self) -> None:
        if self._error is not None:
            self._error.set_visibility(False)
        if self._error_details is not None:
            self._error_details.set_visibility(False)
