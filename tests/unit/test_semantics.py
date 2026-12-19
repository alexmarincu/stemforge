"""The structural semantics helpers and their injected browser contracts."""

from __future__ import annotations

import pytest

from stemforge.ui import semantics

pytestmark = pytest.mark.unit


def test_the_page_keeps_tab_inside_the_topmost_open_dialog() -> None:
    """Quasar leaves the wrap Tab on the document body; the page trap owns that step."""
    script = semantics.DIALOG_FOCUS_TRAP_JS
    assert "window.sfDialogFocusTrap" in script
    assert 'role="dialog"' in script
    assert "aria-modal" in script
    assert "keydown" in script
    assert "Tab" in script


def test_the_page_preserves_focus_across_rerenders_and_dialogs() -> None:
    script = semantics.FOCUS_PRESERVATION_JS
    assert "window.sfFocusPreservation" in script
    assert "data-focus-key" in script
    assert "MutationObserver" in script
    assert "aria-current" in script
    assert "sessionStorage" in script
    assert "data-autofocus" in script


def test_dialog_headings_are_programmatically_focusable_and_marked() -> None:
    from nicegui import ui

    from stemforge.ui.semantics import dialog_heading

    with ui.dialog():
        heading = dialog_heading("Settings")
    assert heading.tag == "h2"
    assert heading.props["tabindex"] == "-1"
    assert heading.props["data-autofocus"] is True
    assert "sf-title" in heading.classes


def test_a_dialog_focus_target_falls_back_to_the_first_control() -> None:
    script = semantics.FOCUS_PRESERVATION_JS
    assert "const heading = dialog.querySelector('[data-autofocus]');" in script
    assert "const target = heading || first;" in script
    assert "el.tabIndex >= 0 && !el.disabled && shown(el)" in script


def test_material_icon_ligatures_render_from_data_and_css_not_dom_text() -> None:
    script = semantics.ICON_LIGATURE_JS
    assert "data-sf-icon" in script
    assert "replaceChildren" in script
    assert "MutationObserver" in script
    assert "material-icons" in script


def test_a_custom_button_activates_on_enter_and_leaves_space_to_the_shortcuts() -> None:
    """Space stays Play/Pause; the custom control only claims Enter."""
    assert "e.key === 'Enter'" in semantics.BUTTON_KEYS_JS
    assert "e.key === ' '" not in semantics.BUTTON_KEYS_JS


def test_accessible_name_and_state_props_are_quote_safe() -> None:
    assert semantics.aria_label('Don\'t "Stop"') == 'aria-label="Don\'t \\"Stop\\""'
    assert semantics.focus_key("row-1") == 'data-focus-key="row-1"'
    assert semantics.pressed(True) == 'aria-pressed="true"'
    assert semantics.pressed(False) == 'aria-pressed="false"'
    assert semantics.value_text("0.0 dB") == 'aria-valuetext="0.0 dB"'
