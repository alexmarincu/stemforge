"""The About dialog: version, licence, notices, and the licences folder.

Paths resolve from the Bundle root through
:meth:`WorkspaceService.licence_files`, never from the current working directory.
Documents open in a scrollable plain-text dialog; the folder opens through an
injected OS seam, so no test launches a file manager.

A missing licence tree is a coded ``licensing.files_missing`` message, not a
traceback; a file manager that cannot start is ``licensing.open_failed``.
"""

from __future__ import annotations

from pathlib import Path

from nicegui import ui

from stemforge import __version__, errors, i18n
from stemforge.application import LicenceFiles, WorkspaceService
from stemforge.integration.shell import PathOpener
from stemforge.ui import formatting, theme
from stemforge.ui.components.dialog_support import CodedFailureNotice, FolderOpener
from stemforge.ui.semantics import (
    aria_label,
    dismiss_button,
    focus_key,
    heading,
    titled_dialog,
)


class AboutDialog:
    """One About modal per open; read-only over the service."""

    def __init__(
        self,
        service: WorkspaceService,
        *,
        open_path: PathOpener | None = None,
    ) -> None:
        self._service = service
        self._open_path = open_path
        self._error: CodedFailureNotice | None = None
        self._opener: FolderOpener | None = None

    def open(self) -> None:
        files = self._service.licence_files()
        with (
            titled_dialog(i18n.t("about.title")) as dialog,
            ui.card().classes("sf-card sf-about").mark("about-dialog"),
        ):
            with ui.row().classes("w-full items-center justify-between"):
                with ui.row().classes("items-center gap-3"):
                    mark = theme.image_html(theme.ABOUT_PNG, size=40, css_class="sf-about-mark")
                    if mark is not None:
                        ui.html(mark, sanitize=False).mark("about-app-mark")
                    heading(i18n.t("about.title"), level=2, css_class="sf-title")
                dismiss_button(dialog).props(focus_key("about-dismiss")).mark("about-dismiss")
            self._app_section(files)
            with ui.row().classes("w-full justify-end"):
                (
                    ui.button(i18n.t("common.close"), on_click=dialog.close, color=None)
                    .props("flat no-caps " + focus_key("about-close"))
                    .mark("about-close")
                )
        dialog.open()

    def _app_section(self, files: LicenceFiles) -> None:
        heading(i18n.t("about.app"), level=3, css_class="sf-card-title")
        self._row(
            i18n.t("about.version_label"),
            i18n.t("about.version_value", app=i18n.t("app.name"), version=__version__),
            marker="about-version",
        )
        versions = self._service.youtube_tool_versions()
        ui.label(i18n.t("about.bundled_tools")).classes("sf-fineprint")
        self._row(
            i18n.t("about.ytdlp"),
            versions.get("yt_dlp", i18n.t("about.unknown_version")),
            marker="about-ytdlp-version",
        )
        self._row(
            i18n.t("about.ytdlp_ejs"),
            versions.get("yt_dlp_ejs", i18n.t("about.unknown_version")),
            marker="about-ytdlp-ejs-version",
        )
        self._row(
            i18n.t("about.deno"),
            versions.get("deno", i18n.t("about.unknown_version")),
            marker="about-deno-version",
        )
        self._document_row(
            i18n.t("about.licence"),
            "GPL-3.0-only",
            files.license,
            title=i18n.t("about.licence_document"),
            marker="about-licence",
            button_marker="about-view-licence",
        )
        self._document_row(
            i18n.t("about.notices"),
            "THIRD_PARTY_NOTICES.md",
            files.notices,
            title=i18n.t("about.notices"),
            marker="about-notices",
            button_marker="about-view-notices",
        )
        self._document_row(
            i18n.t("about.source"),
            "SOURCE_OFFER.md",
            files.source_offer,
            title=i18n.t("about.source"),
            marker="about-source-offer",
            button_marker="about-view-source",
        )
        with ui.element("div").classes("sf-setting-row"):
            with ui.element("div").classes("sf-setting-main"):
                ui.label(i18n.t("about.licence_files")).classes("sf-setting-label")
                ui.label(str(files.licenses_dir)).classes("sf-fineprint")
            (
                ui.button(i18n.t("about.open_licences"), on_click=self._open_licences, color=None)
                .props("flat no-caps " + focus_key("about-open-licences"))
                .mark("about-open-licences")
            )
        self._models_section()
        ui.label(i18n.t("about.weights_note")).classes("sf-fineprint").mark("about-weights-note")
        ui.label(i18n.t("about.licence_authoritative")).classes("sf-fineprint").mark(
            "about-licence-authoritative"
        )
        ui.label(i18n.t("about.translation_credit")).classes("sf-fineprint").mark(
            "about-translation-credit"
        )
        self._error = CodedFailureNotice(
            message_marker="about-files-error", code_marker="about-files-error-code"
        )
        self._opener = FolderOpener(self._open_path, self._error)
        if files.missing:
            self._error.show(code=errors.LICENSING_FILES_MISSING)

    def _models_section(self) -> None:
        heading(
            i18n.t("about.separation_models"),
            level=3,
            css_class="sf-card-title",
        ).mark("about-separation-models")
        for model in self._service.separation_models():
            self._row(
                formatting.separation_model_label(model),
                i18n.t(
                    "about.model_row",
                    name=model.name,
                    count=model.stem_count,
                    size=formatting.model_size(model.total_size_bytes),
                ),
                marker=f"about-model-{model.name}",
            )

    def _row(self, label: str, value: str, *, marker: str) -> None:
        with (
            ui.element("div").classes("sf-setting-row"),
            ui.element("div").classes("sf-setting-main"),
        ):
            ui.label(label).classes("sf-setting-label")
            ui.label(value).classes("sf-fineprint").mark(marker)

    def _document_row(
        self,
        label: str,
        value: str,
        path: Path,
        *,
        title: str,
        marker: str,
        button_marker: str,
    ) -> None:
        with ui.element("div").classes("sf-setting-row"):
            with ui.element("div").classes("sf-setting-main"):
                ui.label(label).classes("sf-setting-label")
                ui.label(value).classes("sf-fineprint").mark(marker)
            (
                ui.button(
                    i18n.t("about.view"),
                    on_click=lambda: self._show_document(title, path),
                    color=None,
                )
                .props(
                    "flat no-caps "
                    + aria_label(i18n.t("about.view_aria", label=label))
                    + " "
                    + focus_key(button_marker)
                )
                .mark(button_marker)
            )

    def _show_document(self, title: str, path: Path) -> None:
        try:
            text = path.read_text(encoding="utf-8")
        except OSError:
            if self._error is not None:
                self._error.show(code=errors.LICENSING_FILES_MISSING)
            return
        with (
            titled_dialog(title) as dialog,
            ui.card().classes("sf-card sf-about about-document").mark("about-document"),
        ):
            with ui.row().classes("w-full items-center justify-between"):
                heading(title, level=2, css_class="sf-title")
                dismiss_button(dialog).props(focus_key("about-document-dismiss")).mark(
                    "about-document-dismiss"
                )
            with ui.element("pre").classes("sf-licence-text").mark("about-document-text"):
                ui.label(text).classes("whitespace-pre-wrap")
            with ui.row().classes("w-full justify-end"):
                (
                    ui.button(i18n.t("common.close"), on_click=dialog.close, color=None)
                    .props("flat no-caps " + focus_key("about-document-close"))
                    .mark("about-document-close")
                )
        dialog.open()

    def _open_licences(self) -> None:
        files = self._service.licence_files()
        if not files.complete:
            if self._error is not None:
                self._error.show(code=errors.LICENSING_FILES_MISSING)
            return
        if self._opener is not None:
            self._opener.open(files.licenses_dir, failed_code=errors.LICENSING_OPEN_FAILED)
