"""Shared folder-opening and coded-error surface for the Settings and About dialogs.

The OS file manager is an injected seam and a failure is a coded message rather
than a traceback: :class:`FolderOpener` owns both. :class:`CodedFailureNotice` renders
the headline/action pair and the raw code behind it, so both dialogs report
failures with the same shape and different markers.
"""

from __future__ import annotations

from pathlib import Path

from nicegui import ui

from warblekit.errors import WarblekitError
from warblekit.integration.shell import PathOpener
from warblekit.ui import announcements, formatting


class CodedFailureNotice:
    """A hidden headline/action pair plus its code, revealed by a failure."""

    def __init__(self, *, message_marker: str, code_marker: str) -> None:
        self._message = (
            ui.label("")
            .classes("sf-fineprint sf-field-error")
            .props("role=alert")
            .mark(message_marker)
        )
        self._message.visible = False
        self._code = ui.label("").classes("sf-notice-detail").mark(code_marker)
        self._code.visible = False

    def show(self, *, code: str) -> None:
        copy = formatting.copy_for(code)
        self._message.set_text(copy.sentence)
        self._message.visible = True
        self._code.set_text(code)
        self._code.visible = True
        announcements.announce_assertive(copy.sentence)


class FolderOpener:
    """Open a folder through the injected seam; failures land on a coded surface."""

    def __init__(self, open_path: PathOpener | None, error: CodedFailureNotice) -> None:
        self._open_path = open_path
        self._error = error

    def open(self, path: Path, *, failed_code: str) -> None:
        if self._open_path is None:
            # Production always supplies SystemPathOpener. A missing seam is a
            # coded failure rather than an accidental OS launch in a test.
            self._error.show(code=failed_code)
            return
        try:
            self._open_path.open_path(path)
        except OSError, WarblekitError:
            self._error.show(code=failed_code)
