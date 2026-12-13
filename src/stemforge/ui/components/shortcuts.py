"""The Keyboard shortcuts dialog: the one map with key caps.

Rows come from :data:`stemforge.ui.shortcuts.SHORTCUTS` and are grouped in table
order, so the dialog cannot drift from the listener, the tooltips, and the
``aria-keyshortcuts`` values. The dialog shares the page's dialog host, which
keeps it mutually exclusive with Settings and About.
"""

from __future__ import annotations

from typing import Final

from nicegui import ui

from stemforge import i18n
from stemforge.ui.semantics import aria_label, heading, titled_dialog
from stemforge.ui.shortcuts import SHORTCUTS, Shortcut, ShortcutGroup, display_caps

_GROUP_LABELS: Final = (
    (ShortcutGroup.TRANSPORT, "shortcut.group.transport"),
    (ShortcutGroup.OUTPUTS, "shortcut.group.outputs"),
    (ShortcutGroup.MIXER, "shortcut.group.mixer"),
    (ShortcutGroup.HELP, "shortcut.group.help"),
)


class ShortcutsDialog:
    """One Keyboard shortcuts modal per open; the page supplies the switch state."""

    def __init__(self, *, enabled: bool) -> None:
        self._enabled = enabled
        self._dialog: ui.dialog | None = None

    @property
    def is_open(self) -> bool:
        return self._dialog is not None and bool(self._dialog.value)

    def open(self) -> None:
        with (
            titled_dialog(i18n.t("shortcut.title")) as dialog,
            ui.card().classes("sf-card sf-shortcuts").mark("shortcuts-dialog"),
        ):
            with ui.row().classes("w-full items-center justify-between"):
                heading(i18n.t("shortcut.title"), level=2, css_class="sf-title")
                (
                    ui.button(icon="close", on_click=dialog.close, color=None)
                    .props("flat dense round size=sm " + aria_label(i18n.t("common.dismiss")))
                    .mark("shortcuts-dismiss")
                )
            if not self._enabled:
                ui.label(i18n.t("shortcut.off_note")).classes("sf-fineprint").mark(
                    "shortcuts-off-note"
                )
            for group, label_key in _GROUP_LABELS:
                rows = [item for item in SHORTCUTS if item.group is group]
                if not rows:
                    continue
                heading(
                    i18n.t(label_key),
                    level=3,
                    css_class="sf-card-title",
                ).mark("shortcut-group", f"shortcut-group-{group.value}")
                for item in rows:
                    self._row(item)
            with ui.row().classes("w-full justify-end"):
                (
                    ui.button(i18n.t("common.close"), on_click=dialog.close, color=None)
                    .props("flat no-caps")
                    .mark("shortcuts-close")
                )
        self._dialog = dialog
        dialog.open()

    def close(self) -> None:
        if self.is_open:
            assert self._dialog is not None
            self._dialog.close()

    def _row(self, item: Shortcut) -> None:
        with (
            ui.element("div")
            .classes("sf-shortcut-row")
            .mark("shortcut-row", f"shortcut-row-{item.action}")
        ):
            ui.label(i18n.t(item.label_key)).classes("sf-shortcut-action").mark(
                "shortcut-action", f"shortcut-action-{item.action}"
            )
            with ui.element("div").classes("sf-shortcut-keys"):
                for index, cap in enumerate(display_caps(item)):
                    ui.label(cap).classes("sf-kbd").mark(
                        "shortcut-key", f"shortcut-key-{item.action}-{index}"
                    )
