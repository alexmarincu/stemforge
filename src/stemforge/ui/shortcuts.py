"""The one keyboard shortcut table, its hint helpers, and the document listener.

The table is the single source for a mapped key's action, display label, ARIA
value, repeat policy, and dispatch payload. The page uses the same entries for
the tooltips and ``aria-keyshortcuts`` so the hints cannot drift from what the
listener claims. This module is pure Python: the page owns the hidden state and
signal elements the generated listener calls.
"""

from __future__ import annotations

import json
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Final, Protocol

from stemforge import i18n

PLAY_PAUSE: Final = "play_pause"
SEEK: Final = "seek"
SEEK_FINE: Final = "seek_fine"
AB_ORIGINAL: Final = "ab_original"
AB_RENDER: Final = "ab_render"
PLAY_OUTPUT: Final = "play_output"
MUTE: Final = "mute"
SOLO: Final = "solo"
SHOW_SHORTCUTS: Final = "show_shortcuts"
# Escape is the dialog's own key, so it dispatches without a row in the public map.
CLOSE_SHORTCUTS: Final = "close_shortcuts"

# Ten held seeks a second is the fastest the playhead can follow a media clock
# without racing ahead of the audio.
SEEK_REPEAT_INTERVAL_MS: Final = 100


class ShortcutGroup(StrEnum):
    """The headings the Keyboard shortcuts dialog groups rows under."""

    TRANSPORT = "transport"
    OUTPUTS = "outputs"
    MIXER = "mixer"
    HELP = "help"


class RepeatPolicy(StrEnum):
    """What one action does while its key is held down."""

    IGNORE = "ignore"
    THROTTLE = "throttle"


@dataclass(frozen=True, slots=True)
class KeyCombo:
    """One key press that triggers a shortcut.

    ``display_key`` is the printed cap, ``aria_key`` is the canonical ARIA token,
    ``event_key`` is matched against ``KeyboardEvent.key`` (folded to lower case
    for single characters), and ``event_code`` matches a physical key such as the
    numeric keypad. A word key carries ``label_key`` because it is translated;
    letters, digits, arrows, and punctuation stay literal.
    """

    display_key: str
    aria_key: str
    event_key: str | None
    event_code: str | None = None
    # ``None`` matches the character with or without Shift, so a layout that
    # produces ``?`` with Shift still follows the printed key.
    shift: bool | None = False
    label_key: str | None = None
    delta_s: float | None = None
    output_index: int | None = None
    role: str | None = None

    @property
    def aria(self) -> str:
        return f"Shift+{self.aria_key}" if self.shift else self.aria_key


@dataclass(frozen=True, slots=True)
class Shortcut:
    """One user-facing action and every key that runs it."""

    action: str
    group: ShortcutGroup
    label_key: str
    combos: tuple[KeyCombo, ...]
    repeat: RepeatPolicy


# One combo per digit matches both the number row (``event_key``) and the
# numeric keypad (``event_code``), so the listener follows the labelled key.
# The wildcard Shift follows a layout such as AZERTY, where the number row
# needs Shift to produce ``1``-``9``.
_DIGIT_COMBOS: Final = tuple(
    KeyCombo(
        display_key=str(index),
        aria_key=str(index),
        event_key=str(index),
        event_code=f"Numpad{index}",
        shift=None,
        output_index=index,
    )
    for index in range(1, 10)
)


@dataclass(frozen=True, slots=True)
class ShortcutDispatch:
    """The validated payload one hidden signal click carries to the page."""

    action: str
    output_index: int | None = None
    role: str | None = None
    position_s: float | None = None
    delta_s: float | None = None

    @classmethod
    def from_payload(cls, payload: object) -> ShortcutDispatch | None:
        """Parse the listener's JSON; malformed or unknown payloads are ignored."""
        if isinstance(payload, str):
            try:
                parsed: object = json.loads(payload)
            except json.JSONDecodeError, TypeError, ValueError:
                return None
            payload = parsed
        if not isinstance(payload, Mapping):
            return None
        action = payload.get("action")
        if not isinstance(action, str) or action not in _KNOWN_ACTIONS:
            return None
        try:
            output_index = _optional_index(payload.get("output_index"))
            position_s = _optional_number(payload.get("position_s"))
            delta_s = _optional_number(payload.get("delta_s"))
        except _InvalidPayload:
            return None
        role = payload.get("role")
        if role is not None and not isinstance(role, str):
            return None
        return cls(
            action=action,
            output_index=output_index,
            role=role,
            position_s=position_s,
            delta_s=delta_s,
        )


SHORTCUTS: Final[tuple[Shortcut, ...]] = (
    Shortcut(
        action=PLAY_PAUSE,
        group=ShortcutGroup.TRANSPORT,
        label_key="shortcut.action.play_pause",
        combos=(KeyCombo("Space", "Space", " ", label_key="shortcut.key.space"),),
        repeat=RepeatPolicy.IGNORE,
    ),
    Shortcut(
        action=SEEK,
        group=ShortcutGroup.TRANSPORT,
        label_key="shortcut.action.seek",
        combos=(
            KeyCombo("←", "ArrowLeft", "ArrowLeft", delta_s=-5.0),
            KeyCombo("→", "ArrowRight", "ArrowRight", delta_s=5.0),
        ),
        repeat=RepeatPolicy.THROTTLE,
    ),
    Shortcut(
        action=SEEK_FINE,
        group=ShortcutGroup.TRANSPORT,
        label_key="shortcut.action.seek_fine",
        combos=(
            KeyCombo("←", "ArrowLeft", "ArrowLeft", shift=True, delta_s=-1.0),
            KeyCombo("→", "ArrowRight", "ArrowRight", shift=True, delta_s=1.0),
        ),
        repeat=RepeatPolicy.THROTTLE,
    ),
    Shortcut(
        action=AB_ORIGINAL,
        group=ShortcutGroup.TRANSPORT,
        label_key="shortcut.action.ab_original",
        combos=(KeyCombo("A", "A", "a"),),
        repeat=RepeatPolicy.IGNORE,
    ),
    Shortcut(
        action=AB_RENDER,
        group=ShortcutGroup.TRANSPORT,
        label_key="shortcut.action.ab_render",
        combos=(KeyCombo("B", "B", "b"),),
        repeat=RepeatPolicy.IGNORE,
    ),
    Shortcut(
        action=PLAY_OUTPUT,
        group=ShortcutGroup.OUTPUTS,
        label_key="shortcut.action.play_output",
        combos=_DIGIT_COMBOS,
        repeat=RepeatPolicy.IGNORE,
    ),
    Shortcut(
        action=MUTE,
        group=ShortcutGroup.MIXER,
        label_key="shortcut.action.mute_selected_stem",
        combos=(KeyCombo("M", "M", "m"),),
        repeat=RepeatPolicy.IGNORE,
    ),
    Shortcut(
        action=SOLO,
        group=ShortcutGroup.MIXER,
        label_key="shortcut.action.solo_selected_stem",
        combos=(KeyCombo("S", "S", "s"),),
        repeat=RepeatPolicy.IGNORE,
    ),
    Shortcut(
        action=SHOW_SHORTCUTS,
        group=ShortcutGroup.HELP,
        label_key="shortcut.action.show",
        combos=(KeyCombo("?", "?", "?", shift=None),),
        repeat=RepeatPolicy.IGNORE,
    ),
)

_BY_ACTION: Final[Mapping[str, Shortcut]] = {shortcut.action: shortcut for shortcut in SHORTCUTS}
# The dialog's Escape handler dispatches a close action that is deliberately not
# a visible row, so payload validation accepts it alongside the public map.
_KNOWN_ACTIONS: Final[frozenset[str]] = frozenset(_BY_ACTION) | {CLOSE_SHORTCUTS}

ShortcutRef = str | Shortcut
ShortcutRefs = ShortcutRef | Sequence[ShortcutRef]


class HintTarget(Protocol):
    """The slice of a NiceGUI element the hint helper writes to."""

    def props(self, add: str) -> object: ...

    def tooltip(self, text: str) -> object: ...


def shortcut(action: str) -> Shortcut:
    """The one table entry for ``action``; an unknown action is a programming error."""
    return _BY_ACTION[action]


def combo_text(combo: KeyCombo) -> str:
    """The printed key cap, translating only a word key name."""
    key = i18n.t(combo.label_key) if combo.label_key is not None else combo.display_key
    if combo.shift:
        return f"{i18n.t('shortcut.key.shift')}+{key}"
    return key


def keys_text(selection: Shortcut) -> str:
    """Every key cap for one action, joined the way the hint reads it."""
    return "/".join(combo_text(combo) for combo in selection.combos)


def display_caps(selection: ShortcutRef) -> tuple[str, ...]:
    """The caps the dialog prints; a run of Output digits collapses to a range."""
    item = _resolve_one(selection)
    indexes = [combo.output_index for combo in item.combos]
    if len(indexes) > 1 and None not in indexes:
        numbers = [index for index in indexes if index is not None]
        if numbers == list(range(numbers[0], numbers[0] + len(numbers))):
            # The design prints a digit range with an en dash; RUF001 flags it
            # as ambiguous, but the typography is deliberate.
            return (f"{numbers[0]}–{numbers[-1]}",)  # noqa: RUF001
    return tuple(combo_text(combo) for combo in item.combos)


def hint_text(selection: ShortcutRefs, *, keys: str | None = None) -> str:
    """The ``{action} ({keys})`` tooltip text for one or more actions."""
    rendered: list[str] = []
    for item in _resolve(selection):
        caps = keys if keys is not None else keys_text(item)
        rendered.append(i18n.t("shortcut.hint", action=i18n.t(item.label_key), keys=caps))
    return " · ".join(rendered)


def aria_keyshortcuts(selection: ShortcutRefs) -> str:
    """The canonical ARIA tokens; this value is technical and never localised."""
    return " ".join(combo.aria for item in _resolve(selection) for combo in item.combos)


def apply_hint(
    target: HintTarget,
    selection: ShortcutRefs,
    *,
    enabled: bool,
    keys: str | None = None,
    aria: str | None = None,
    reason: str | None = None,
) -> None:
    """Attach the ARIA value and tooltip, or attach nothing when shortcuts are off.

    ``keys`` and ``aria`` narrow one action to a single visible control, such as
    the digit of one Output row. ``reason`` keeps a disabled control's existing
    explanation in the same tooltip as the hint.
    """
    if not enabled:
        return
    target.props(
        f'aria-keyshortcuts="{aria if aria is not None else aria_keyshortcuts(selection)}"'
    )
    hint = hint_text(selection, keys=keys)
    target.tooltip(f"{reason} · {hint}" if reason else hint)


def build_listener_js() -> str:
    """Generate the document listener from the table's serialisable rows."""
    rows = [
        {
            "action": item.action,
            "key": combo.event_key,
            "code": combo.event_code,
            "shift": combo.shift,
            "repeat": item.repeat.value,
            "delta": combo.delta_s,
            "output_index": combo.output_index,
            "role": combo.role,
        }
        for item in SHORTCUTS
        for combo in item.combos
    ]
    return (
        _LISTENER_JS.replace("__SHORTCUT_DATA__", json.dumps(rows, separators=(",", ":")))
        .replace("__SEEK_INTERVAL__", str(SEEK_REPEAT_INTERVAL_MS))
        .replace("__HELP_ACTION__", json.dumps(SHOW_SHORTCUTS))
        .replace("__CLOSE_ACTION__", json.dumps(CLOSE_SHORTCUTS))
        .strip()
    )


def _resolve(selection: ShortcutRefs) -> tuple[Shortcut, ...]:
    if isinstance(selection, (str, Shortcut)):
        return (_resolve_one(selection),)
    return tuple(_resolve_one(item) for item in selection)


def _resolve_one(item: ShortcutRef) -> Shortcut:
    return shortcut(item) if isinstance(item, str) else item


class _InvalidPayload(ValueError):
    """A typed field in the listener payload is not the shape the page accepts."""


def _optional_index(value: object) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise _InvalidPayload
    return value


def _optional_number(value: object) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise _InvalidPayload
    number = float(value)
    if not math.isfinite(number):
        raise _InvalidPayload
    return number


# The listener claims a mapped key before the browser's default (Space scrolls
# the workspace, a focused button activates on Space), then hands the action to
# the page through the hidden signal. It is generated from the table above, so a
# new action needs no JavaScript change.
_LISTENER_JS: Final = """
(() => {
  const shortcuts = __SHORTCUT_DATA__;
  const lastFire = new Map();

  const isTextEntry = (element) => {
    if (!element || !element.tagName) return false;
    const tag = element.tagName.toUpperCase();
    if (tag === 'TEXTAREA' || tag === 'SELECT') return true;
    if (element.isContentEditable) return true;
    if (tag !== 'INPUT') return false;
    const type = (element.getAttribute('type') || 'text').toLowerCase();
    return [
      'text', 'search', 'email', 'url', 'tel', 'password', 'number',
      'date', 'time', 'datetime-local', 'month', 'week'
    ].includes(type);
  };

  const ownsArrows = (element) => {
    if (!element || typeof element.closest !== 'function') return false;
    if (element.tagName === 'INPUT' && element.type === 'range') return true;
    return Boolean(element.closest('.sf-section-input, .sf-waveform-handle, .q-slider'));
  };

  const openDialog = () => {
    for (const dialog of document.querySelectorAll('.q-dialog')) {
      if (dialog.getClientRects().length === 0) continue;
      const style = window.getComputedStyle(dialog);
      if (style.display === 'none' || style.visibility === 'hidden') continue;
      return dialog;
    }
    return null;
  };

  const matches = (item, event) => {
    const folded = event.key.length === 1 ? event.key.toLowerCase() : event.key;
    return (item.shift === null || item.shift === event.shiftKey)
      && (
        (item.key !== null && (item.key === event.key || item.key === folded))
        // The keypad fallback must not claim its NumLock-off navigation keys.
        || (item.code !== null
          && item.code === event.code
          && event.getModifierState && event.getModifierState('NumLock'))
      );
  };

  const matchShortcut = (event) => shortcuts.find((item) => matches(item, event));

  const dispatch = (action, item = {}) => {
    const player = document.querySelector('.sf-player audio');
    const signal = document.querySelector('.sf-shortcut-signal');
    if (!signal) return;
    signal.dataset.payload = JSON.stringify({
      action,
      output_index: item.output_index ?? null,
      role: item.role ?? null,
      position_s: player ? player.currentTime : 0,
      delta_s: item.delta ?? null,
    });
    signal.click();
  };

  // Capture phase: a focused Quasar button handles Space on its own keydown
  // and stops propagation, so a bubble listener would never claim the key.
  document.addEventListener('keydown', (event) => {
    if (event.ctrlKey || event.altKey || event.metaKey) return;
    const state = document.querySelector('.sf-shortcut-state');
    if (!state || state.dataset.enabled !== 'true') return;
    const element = event.target && event.target.nodeType === 1
      ? event.target
      : document.activeElement;
    if (isTextEntry(element)) return;
    const dialog = openDialog();
    if (dialog) {
      // A visible dialog owns the window and keeps its keys. The Keyboard
      // shortcuts dialog is the one exception: it answers to its own help key
      // and Escape, and every transport shortcut stays inert behind it.
      if (!dialog.querySelector('.sf-shortcuts')) return;
      if (event.key === 'Escape') {
        event.preventDefault();
        dispatch(__CLOSE_ACTION__);
        return;
      }
      const help = shortcuts.find(
        (item) => item.action === __HELP_ACTION__ && matches(item, event)
      );
      if (!help) return;
      event.preventDefault();
      dispatch(__HELP_ACTION__, help);
      return;
    }
    const matched = matchShortcut(event);
    if (!matched) return;
    const arrows = ['ArrowLeft', 'ArrowRight', 'ArrowUp', 'ArrowDown'];
    if (ownsArrows(element) && arrows.includes(event.key)) {
      return;
    }
    event.preventDefault();
    const now = Date.now();
    if (event.repeat) {
      if (matched.repeat === 'ignore') return;
      if (now - (lastFire.get(matched.action) || 0) < __SEEK_INTERVAL__) return;
    }
    lastFire.set(matched.action, now);
    dispatch(matched.action, matched);
  }, true);
})();
"""

SHORTCUTS_JS: Final = build_listener_js()
