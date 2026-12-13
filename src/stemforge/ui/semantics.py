"""The page's structural semantics: headings, dialog names, and button keys.

The shell owns exactly one top-level heading for its subject, nests card titles
at the second level, and nests a dialog's own sections at the third. Components
call :func:`heading` so the outline is declared in one place instead of inferred
from a font size.

Names and states are written as prop strings, which NiceGUI parses as Python
literals and sends to the client as data. They are quoted with :func:`json.dumps`
rather than HTML-escaped: no HTML decoder runs on a prop value, so an entity such
as ``&#x27;`` would become part of the announced name.
"""

from __future__ import annotations

import inspect
import json
from collections.abc import Awaitable, Callable
from typing import Final

from nicegui import events, ui

# A clickable div must answer Enter and Space the way a native button does; Space
# would otherwise scroll the workspace instead of activating the row.
BUTTON_KEYS_JS: Final = """
(e) => {
  if (e.key === 'Enter' || e.key === ' ') {
    e.preventDefault();
    emit(e.key);
  }
}
"""


def heading(text: str, *, level: int, css_class: str = "") -> ui.label:
    """One heading element at ``level`` carrying literal ``text``.

    ``ui.label`` hardcodes a ``div``; overriding the tag keeps the text element's
    plain-text rendering and gives the outline the element a screen reader jumps
    to. The tag is read when the element serialises, so it is set before the
    first client flush.
    """
    if not 1 <= level <= 6:
        raise ValueError(f"a heading level is 1 to 6, not {level}")
    element = ui.label(text)
    element.tag = f"h{level}"
    if css_class:
        element.classes(css_class)
    return element


def titled_dialog(title: str) -> ui.dialog:
    """A modal named by its visible title.

    Quasar owns the focus trap, the Escape close, and the return of focus to the
    opening control. ``role`` and ``aria-modal`` are written out so the modal
    contract is explicit on the element rather than only a runtime default; the
    caller still renders ``title`` as the dialog heading.
    """
    return ui.dialog().props("role=dialog aria-modal=true").props(aria_label(title))


def aria_label(text: str) -> str:
    """A quote-safe ``aria-label`` prop value for one translated name."""
    return f"aria-label={json.dumps(text)}"


def pressed(active: bool) -> str:
    """The pressed state a toggle button announces."""
    return f'aria-pressed="{"true" if active else "false"}"'


def value_text(text: str) -> str:
    """A quote-safe ``aria-valuetext`` prop value for a slider's current value."""
    return f"aria-valuetext={json.dumps(text)}"


def button_key_handler(
    action: Callable[[], object],
) -> Callable[[events.GenericEventArguments], Awaitable[None]]:
    """Run ``action`` for the keys a native button answers."""

    async def handle(event: events.GenericEventArguments) -> None:
        if event.args not in {"Enter", " "}:
            return
        result = action()
        if inspect.isawaitable(result):
            await result

    return handle
