"""The one shortcut table: keys, labels, ARIA, repeat policy, and listener source."""

from __future__ import annotations

import json
import math
import re
import shutil
import subprocess
from pathlib import Path
from typing import Self

import pytest

from stemforge import i18n
from stemforge.ui import shortcuts

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[2]
CATALOGS = {
    locale: json.loads(
        (REPO_ROOT / "src" / "stemforge" / "i18n" / "catalogs" / f"{locale}.json").read_text(
            encoding="utf-8"
        )
    )
    for locale in ("en", "ro")
}
ARIA_TOKEN = r"^(?:Shift\+)?(?:Space|Arrow(?:Left|Right|Up|Down)|[A-Z]|[0-9]|\?)$"


class RecordingTarget:
    """The two calls ``apply_hint`` is allowed to make on a control."""

    def __init__(self) -> None:
        self.prop_calls: list[str] = []
        self.tooltips: list[str] = []

    def props(self, add: str) -> Self:
        self.prop_calls.append(add)
        return self

    def tooltip(self, text: str) -> Self:
        self.tooltips.append(text)
        return self


def test_the_shortcut_table_maps_every_key_combination_once() -> None:
    identities = [
        (combo.event_key, combo.event_code, combo.shift)
        for shortcut in shortcuts.SHORTCUTS
        for combo in shortcut.combos
    ]

    assert identities
    assert len(identities) == len(set(identities))


def test_every_action_names_its_label_and_key_names_in_both_catalogues() -> None:
    message_ids = {shortcut.label_key for shortcut in shortcuts.SHORTCUTS} | {
        combo.label_key
        for shortcut in shortcuts.SHORTCUTS
        for combo in shortcut.combos
        if combo.label_key is not None
    }
    message_ids.add("shortcut.hint")

    for locale, catalog in CATALOGS.items():
        missing = sorted(message_id for message_id in message_ids if message_id not in catalog)
        assert not missing, f"{locale}.json misses {missing}"


def test_every_action_has_a_canonical_aria_value() -> None:
    for shortcut in shortcuts.SHORTCUTS:
        aria = shortcuts.aria_keyshortcuts(shortcut)
        assert aria, shortcut.action
        assert all(re.fullmatch(ARIA_TOKEN, token) for token in aria.split(" ")), (
            shortcut.action,
            aria,
        )


def test_toggles_ignore_auto_repeat_and_seeks_are_throttled() -> None:
    policies = {shortcut.action: shortcut.repeat for shortcut in shortcuts.SHORTCUTS}

    assert policies == {
        shortcuts.PLAY_PAUSE: shortcuts.RepeatPolicy.IGNORE,
        shortcuts.SEEK: shortcuts.RepeatPolicy.THROTTLE,
        shortcuts.SEEK_FINE: shortcuts.RepeatPolicy.THROTTLE,
        shortcuts.AB_ORIGINAL: shortcuts.RepeatPolicy.IGNORE,
        shortcuts.AB_RENDER: shortcuts.RepeatPolicy.IGNORE,
        shortcuts.PLAY_OUTPUT: shortcuts.RepeatPolicy.IGNORE,
        shortcuts.MUTE: shortcuts.RepeatPolicy.IGNORE,
        shortcuts.SOLO: shortcuts.RepeatPolicy.IGNORE,
        shortcuts.SHOW_SHORTCUTS: shortcuts.RepeatPolicy.IGNORE,
    }


def test_the_digits_map_each_visible_output_position_on_both_keyboards() -> None:
    play_output = shortcuts.shortcut(shortcuts.PLAY_OUTPUT)
    digits = [str(index) for index in range(1, 10)]

    assert [combo.output_index for combo in play_output.combos] == list(range(1, 10))
    assert [combo.display_key for combo in play_output.combos] == digits
    assert [combo.aria for combo in play_output.combos] == digits
    assert [combo.event_key for combo in play_output.combos] == digits
    assert [combo.event_code for combo in play_output.combos] == [
        f"Numpad{index}" for index in range(1, 10)
    ]
    assert [combo.shift for combo in play_output.combos] == [None] * len(digits)


def test_the_digit_hint_names_the_visible_row_and_stays_canonical_in_romanian() -> None:
    assert shortcuts.hint_text(shortcuts.PLAY_OUTPUT, keys="3") == "Play Output (3)"

    i18n.set_language("ro")
    try:
        assert shortcuts.hint_text(shortcuts.PLAY_OUTPUT, keys="3") == "Redă rezultatul (3)"
        assert shortcuts.aria_keyshortcuts(shortcuts.PLAY_OUTPUT) == "1 2 3 4 5 6 7 8 9"
    finally:
        i18n.set_language("en")


def test_m_and_s_toggle_the_selected_stem_from_the_mixer_group() -> None:
    mute = shortcuts.shortcut(shortcuts.MUTE)
    solo = shortcuts.shortcut(shortcuts.SOLO)

    assert mute.group is shortcuts.ShortcutGroup.MIXER
    assert solo.group is shortcuts.ShortcutGroup.MIXER
    assert [(combo.display_key, combo.aria, combo.event_key) for combo in mute.combos] == [
        ("M", "M", "m")
    ]
    assert [(combo.display_key, combo.aria, combo.event_key) for combo in solo.combos] == [
        ("S", "S", "s")
    ]
    assert shortcuts.hint_text(mute) == "Mute Selected Stem (M)"
    assert shortcuts.hint_text(solo) == "Solo Selected Stem (S)"


def test_the_mixer_hints_use_the_approved_romanian_copy() -> None:
    i18n.set_language("ro")
    try:
        assert shortcuts.hint_text(shortcuts.MUTE) == "Mut Stem-ul selectat (M)"
        assert shortcuts.hint_text(shortcuts.SOLO) == "Solo Stem-ul selectat (S)"
        assert shortcuts.aria_keyshortcuts(shortcuts.MUTE) == "M"
        assert shortcuts.aria_keyshortcuts(shortcuts.SOLO) == "S"
    finally:
        i18n.set_language("en")


def test_the_help_action_prints_its_question_mark_under_help() -> None:
    help_action = shortcuts.shortcut(shortcuts.SHOW_SHORTCUTS)

    assert help_action.group is shortcuts.ShortcutGroup.HELP
    assert [
        (combo.display_key, combo.aria, combo.event_key, combo.shift)
        for combo in help_action.combos
    ] == [("?", "?", "?", None)]
    assert shortcuts.hint_text(help_action) == "Keyboard shortcuts (?)"
    assert shortcuts.display_caps(help_action) == ("?",)


def test_the_dialog_caps_collapse_the_output_digits_to_one_range() -> None:
    assert shortcuts.display_caps(shortcuts.PLAY_OUTPUT) == ("1–9",)  # noqa: RUF001
    assert shortcuts.display_caps(shortcuts.PLAY_PAUSE) == ("Space",)
    assert shortcuts.display_caps(shortcuts.SEEK_FINE) == ("Shift+←", "Shift+→")

    i18n.set_language("ro")
    try:
        assert shortcuts.display_caps(shortcuts.PLAY_PAUSE) == ("Spațiu",)
    finally:
        i18n.set_language("en")


def test_the_dialog_close_action_is_dispatchable_but_not_in_the_public_map() -> None:
    assert shortcuts.CLOSE_SHORTCUTS not in {item.action for item in shortcuts.SHORTCUTS}

    dispatch = shortcuts.ShortcutDispatch.from_payload({"action": shortcuts.CLOSE_SHORTCUTS})

    assert dispatch == shortcuts.ShortcutDispatch(action=shortcuts.CLOSE_SHORTCUTS)


def test_the_seek_combos_carry_their_deltas() -> None:
    seek = shortcuts.shortcut(shortcuts.SEEK)
    fine = shortcuts.shortcut(shortcuts.SEEK_FINE)

    assert [combo.delta_s for combo in seek.combos] == [-5.0, 5.0]
    assert [combo.delta_s for combo in fine.combos] == [-1.0, 1.0]


def test_the_hint_names_the_action_and_its_keys() -> None:
    assert shortcuts.hint_text(shortcuts.shortcut(shortcuts.PLAY_PAUSE)) == "Play/Pause (Space)"
    assert shortcuts.hint_text(shortcuts.shortcut(shortcuts.AB_ORIGINAL)) == "Original side (A)"
    assert shortcuts.hint_text(shortcuts.shortcut(shortcuts.AB_RENDER)) == "100% Render side (B)"
    assert (
        shortcuts.hint_text(
            (shortcuts.shortcut(shortcuts.SEEK), shortcuts.shortcut(shortcuts.SEEK_FINE))
        )
        == "Seek (←/→) · Fine seek (Shift+←/Shift+→)"
    )


def test_aria_values_stay_canonical_while_the_space_key_name_is_localised() -> None:
    i18n.set_language("ro")
    try:
        assert shortcuts.hint_text(shortcuts.shortcut(shortcuts.PLAY_PAUSE)) == (
            "Redare/Pauză (Spațiu)"
        )
        assert shortcuts.aria_keyshortcuts(shortcuts.shortcut(shortcuts.PLAY_PAUSE)) == "Space"
    finally:
        i18n.set_language("en")


def test_the_hint_helper_adds_nothing_when_shortcuts_are_off() -> None:
    target = RecordingTarget()

    shortcuts.apply_hint(target, shortcuts.PLAY_PAUSE, enabled=False)

    assert target.prop_calls == []
    assert target.tooltips == []


def test_the_hint_helper_sets_aria_and_a_tooltip_when_enabled() -> None:
    target = RecordingTarget()

    shortcuts.apply_hint(target, shortcuts.SEEK, enabled=True)

    assert target.prop_calls == ['aria-keyshortcuts="ArrowLeft ArrowRight"']
    assert target.tooltips == ["Seek (←/→)"]


def test_the_hint_helper_names_one_row_and_keeps_a_disabled_reason() -> None:
    target = RecordingTarget()

    shortcuts.apply_hint(
        target,
        shortcuts.PLAY_OUTPUT,
        enabled=True,
        keys="3",
        aria="3",
        reason="No cached preview",
    )

    assert target.prop_calls == ['aria-keyshortcuts="3"']
    assert target.tooltips == ["No cached preview · Play Output (3)"]


def test_the_listener_is_generated_from_the_table() -> None:
    assert shortcuts.SHORTCUTS_JS.startswith("(() =>")
    assert '"action":"play_pause"' in shortcuts.SHORTCUTS_JS
    assert '"action":"seek_fine"' in shortcuts.SHORTCUTS_JS
    assert '"action":"play_output"' in shortcuts.SHORTCUTS_JS
    assert '"action":"mute"' in shortcuts.SHORTCUTS_JS
    assert '"action":"solo"' in shortcuts.SHORTCUTS_JS
    assert '"key":"ArrowLeft"' in shortcuts.SHORTCUTS_JS
    assert '"code":"Numpad1"' in shortcuts.SHORTCUTS_JS
    assert "event.getModifierState && event.getModifierState('NumLock')" in (shortcuts.SHORTCUTS_JS)
    assert '"output_index":1' in shortcuts.SHORTCUTS_JS
    assert '"output_index":9' in shortcuts.SHORTCUTS_JS
    assert '"delta":-5.0' in shortcuts.SHORTCUTS_JS
    assert "__SEEK_INTERVAL__" not in shortcuts.SHORTCUTS_JS
    assert f"< {shortcuts.SEEK_REPEAT_INTERVAL_MS}" in shortcuts.SHORTCUTS_JS
    for hook in (
        ".sf-shortcut-state",
        "dataset.enabled",
        ".sf-shortcut-signal",
        "preventDefault",
        "event.repeat",
        "isTextEntry",
        "ownsArrows",
        ".q-dialog",
        ".sf-shortcuts",
        "Escape",
        ".q-slider",
        ".sf-section-input",
        ".sf-waveform-handle",
    ):
        assert hook in shortcuts.SHORTCUTS_JS, hook


def test_the_listener_gives_the_shortcuts_dialog_its_own_keys() -> None:
    js = shortcuts.SHORTCUTS_JS
    dialog_branch = js.index("const dialog = openDialog()")
    normal_match = js.index("const matched = matchShortcut(event)")

    assert dialog_branch < normal_match
    assert "dialog.querySelector('.sf-shortcuts')" in js
    assert "if (!dialog.querySelector('.sf-shortcuts')) return;" in js
    assert "event.key === 'Escape'" in js
    assert "if (!help) return;" in js
    assert f"dispatch({json.dumps(shortcuts.SHOW_SHORTCUTS)}, help)" in js
    assert f"dispatch({json.dumps(shortcuts.CLOSE_SHORTCUTS)})" in js
    assert "__HELP_ACTION__" not in js
    assert "__CLOSE_ACTION__" not in js


def test_the_listener_claims_keys_in_the_capture_phase() -> None:
    js = shortcuts.SHORTCUTS_JS

    assert "document.addEventListener('keydown', (event) => {" in js
    assert "  }, true);\n})();" in js


def test_the_listener_parses_as_javascript() -> None:
    deno = shutil.which("deno")
    if deno is None:
        pytest.skip("the JavaScript syntax check needs Deno")
    result = subprocess.run(
        [deno, "eval", f"new Function({json.dumps(shortcuts.SHORTCUTS_JS)});"],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr


def test_a_dispatch_payload_carries_only_known_actions_and_finite_numbers() -> None:
    dispatch = shortcuts.ShortcutDispatch.from_payload(
        json.dumps({"action": "seek", "position_s": 12.5, "delta_s": -5.0})
    )

    assert dispatch == shortcuts.ShortcutDispatch(
        action=shortcuts.SEEK, position_s=12.5, delta_s=-5.0
    )
    assert shortcuts.ShortcutDispatch.from_payload('{"action":"unknown"}') is None
    assert shortcuts.ShortcutDispatch.from_payload("[]") is None
    assert shortcuts.ShortcutDispatch.from_payload("not json") is None
    assert (
        shortcuts.ShortcutDispatch.from_payload(
            {"action": "seek", "position_s": math.inf, "delta_s": 5.0}
        )
        is None
    )
    assert (
        shortcuts.ShortcutDispatch.from_payload(
            {"action": "seek", "position_s": True, "delta_s": 5.0}
        )
        is None
    )
