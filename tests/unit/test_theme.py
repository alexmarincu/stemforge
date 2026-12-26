"""The visual root: theme palette, shared CSS tokens, compact controls, and brand assets."""

from __future__ import annotations

import re

import pytest

from warblekit.ui import page, theme

pytestmark = pytest.mark.unit


def _rule(css: str, selector: str) -> str:
    match = re.search(rf"^{re.escape(selector)}\s*\{{([^}}]*)\}}", css, re.MULTILINE)
    assert match is not None, f"missing rule for {selector}"
    return match.group(1)


def _srgb_channel(value: int) -> float:
    channel = value / 255
    return channel / 12.92 if channel <= 0.03928 else ((channel + 0.055) / 1.055) ** 2.4


def _luminance(colour: str) -> float:
    """WCAG relative luminance for a six-digit hex token."""
    match = re.fullmatch(r"#([0-9a-f]{2})([0-9a-f]{2})([0-9a-f]{2})", colour)
    assert match is not None, f"{colour} is not a six-digit hex colour"
    red, green, blue = (int(part, 16) for part in match.groups())
    return (
        0.2126 * _srgb_channel(red) + 0.7152 * _srgb_channel(green) + 0.0722 * _srgb_channel(blue)
    )


def _contrast_ratio(first: str, second: str) -> float:
    lighter, darker = sorted((_luminance(first), _luminance(second)), reverse=True)
    return (lighter + 0.05) / (darker + 0.05)


def test_quasar_palette_replaces_the_blue_defaults() -> None:
    assert theme.ACCENT == "#f2a65a"
    assert theme.INK == "#1d1204"
    assert theme.GOOD == "#5ec99a"
    assert theme.BAD == "#ef7070"
    assert theme.BG == "#0e1014"
    assert theme.QUASAR_COLORS["primary"] == theme.ACCENT
    assert theme.QUASAR_COLORS["positive"] == theme.GOOD
    assert theme.QUASAR_COLORS["negative"] == theme.BAD
    assert theme.QUASAR_COLORS["ink"] == theme.INK


def test_dim_reaches_wcag_aa_on_every_shell_surface() -> None:
    """``--dim`` is normal-size text, so each surface it sits on must clear AA.

    The token carries metadata and fineprint at 9-11.5 px on the canvas, the
    rail, cards, selected rows, and wells; a single failing pair reintroduces
    the accessibility defect the palette is meant to avoid.
    """
    for surface in ("BG", "RAIL", "PANEL", "PANEL2", "WELL"):
        ratio = _contrast_ratio(theme.DIM, getattr(theme, surface))
        assert ratio >= 4.5, f"--dim on {surface}: {ratio:.2f}:1"


def test_dim_stays_the_third_text_level() -> None:
    """Text outranks muted, which outranks dim, so the hierarchy reads in order."""
    assert _luminance(theme.TEXT) > _luminance(theme.MUTED) > _luminance(theme.DIM)


def test_recent_row_state_tokens_clear_wcag_aa_on_the_rail() -> None:
    """An unavailable recent row stays readable while it stays clickable to retry."""
    for token in (theme.MUTED, theme.BAD_DIM, theme.WARN):
        ratio = _contrast_ratio(token, theme.RAIL)
        assert ratio >= 4.5, f"{token} on RAIL: {ratio:.2f}:1"


def _composite_hex(top: str, bottom: str) -> str:
    """The opaque colour a translucent token paints over an opaque token."""
    match = re.fullmatch(r"rgba\((\d+),\s*(\d+),\s*(\d+),\s*([\d.]+)\)", top)
    assert match is not None, f"{top} is not an rgba colour"
    alpha = float(match.group(4))
    top_channels = (int(match.group(1)), int(match.group(2)), int(match.group(3)))
    bottom_channels = tuple(int(bottom[i : i + 2], 16) for i in (1, 3, 5))
    blended = (
        round(top_channel * alpha + base * (1 - alpha))
        for top_channel, base in zip(top_channels, bottom_channels, strict=True)
    )
    return "#" + "".join(f"{channel:02x}" for channel in blended)


def _pair_colours(pair: tuple[str, str | tuple[str, str]]) -> tuple[str, str]:
    foreground, background = pair
    if isinstance(background, tuple):
        tint, surface = background
        return getattr(theme, foreground), _composite_hex(
            getattr(theme, tint), getattr(theme, surface)
        )
    return getattr(theme, foreground), getattr(theme, background)


SHIPPED_TEXT_PAIRS = (
    # Body and card text on the shell surfaces and the failure/warning bars.
    ("TEXT", "BG"),
    ("TEXT", "RAIL"),
    ("TEXT", "PANEL"),
    ("TEXT", "PANEL2"),
    ("TEXT", "WELL"),
    ("TEXT", "BAD_BG"),
    ("TEXT", "WARN_BG"),
    ("TEXT", ("ACCENT_SOFT", "PANEL")),
    # Flat controls and secondary prose.
    ("MUTED", "BG"),
    ("MUTED", "RAIL"),
    ("MUTED", "PANEL"),
    ("MUTED", "PANEL2"),
    ("MUTED", "WELL"),
    ("MUTED", "BAD_BG"),
    ("MUTED", "WARN_BG"),
    ("MUTED", ("ACCENT_SOFT", "PANEL")),
    # Metadata, fineprint, and uppercase labels.
    ("DIM", "BG"),
    ("DIM", "RAIL"),
    ("DIM", "PANEL"),
    ("DIM", "PANEL2"),
    ("DIM", "WELL"),
    # The accent as text: outline action, active version, selected A/B side, active model.
    ("ACCENT", "RAIL"),
    ("ACCENT", "PANEL"),
    ("ACCENT", ("ACCENT_SOFT", "PANEL")),
    ("ACCENT", ("ACCENT_SOFT", "WELL")),
    # State colours on the surfaces they land on.
    ("GOOD", "BG"),
    ("GOOD", "PANEL"),
    ("BAD_TEXT", "PANEL"),
    ("BAD_TEXT", "BAD_BG"),
    ("BAD_ACTION", "BAD_BG"),
    ("BAD_DIM", "RAIL"),
    ("BAD_DIM", "PANEL"),
    ("BAD_DIM", "BAD_BG"),
    ("WARN", "RAIL"),
    ("WARN", "PANEL"),
    ("WARN", "WARN_BG"),
    ("WARN", "WELL"),
    # Ink on amber, filled negative buttons, and the four typed toasts.
    ("INK", "ACCENT"),
    ("INK", "BAD"),
    ("INK", "GOOD"),
    ("INK", "WARN"),
    ("INK", "MUTED"),
)


def test_every_shipped_text_pair_clears_wcag_aa() -> None:
    """Every rendered text pair is pinned, so a token edit cannot quietly drop AA."""
    for pair in SHIPPED_TEXT_PAIRS:
        foreground, background = _pair_colours(pair)
        ratio = _contrast_ratio(foreground, background)
        assert ratio >= 4.5, f"{pair}: {foreground} on {background}: {ratio:.2f}:1"


def test_the_filled_and_toast_overrides_live_in_the_earlier_layer() -> None:
    """Quasar's layered !important text-white beats an unlayered override."""
    css = page.SHELL_CSS
    block = re.search(r"@layer overrides\s*\{(.*?)\n\}", css, re.DOTALL)
    assert block is not None
    overrides = block.group(1)
    for selector in (
        ".q-btn.bg-primary",
        ".q-btn.bg-negative",
        ".q-notification.bg-positive",
        ".q-notification.bg-negative",
        ".q-notification.bg-warning",
        ".q-notification.bg-info",
        ".q-notification.bg-positive .q-btn",
        ".q-notification.bg-warning .q-btn",
    ):
        assert selector in overrides
    assert "color: var(--ink) !important" in overrides
    assert "inherit !important" not in overrides


def test_cards_carry_the_text_token_inside_and_outside_the_shell() -> None:
    """Dialogs are portaled outside .sf-shell, so the card itself must set the ink."""
    card = _rule(page.SHELL_CSS, ".sf-card")
    assert "color: var(--text)" in card


def test_shell_colours_are_tokens_not_scattered_literals() -> None:
    # The tokens belong to theme; the shell rules must consume them, not restate them.
    shell_rules = page.SHELL_CSS.removeprefix(theme.TOKENS_CSS)
    assert shell_rules != page.SHELL_CSS
    assert "#" not in shell_rules
    assert "#f0a83a" not in page.SHELL_CSS
    for token in (
        "--bg",
        "--rail",
        "--panel",
        "--accent",
        "--text",
        "--muted",
        "--dim",
        "--bad-text",
        "--bad-action",
        "--bad-dim",
    ):
        assert f"{token}:" in theme.TOKENS_CSS


def test_compact_controls_share_one_box() -> None:
    tokens = theme.TOKENS_CSS
    for declaration in (
        "--control-h: 32px;",
        "--control-min-w: 44px;",
        "--control-pad-x: 12px;",
        "--control-icon: 32px;",
        "--control-primary-h: 36px;",
        "--control-primary-min-w: 120px;",
        "--control-primary-pad-x: 16px;",
        "--control-font: 11px;",
        "--control-primary-font: 12.5px;",
    ):
        assert declaration in tokens

    css = page.SHELL_CSS
    base = _rule(css, ".q-btn.sf-control")
    assert "height: var(--control-h)" in base
    assert "min-height: var(--control-h)" in base
    assert "min-width: var(--control-min-w)" in base
    assert "padding: 0 var(--control-pad-x)" in base
    assert "font-size: var(--control-font)" in base
    assert "px" not in base

    icon = _rule(css, ".q-btn.sf-control--icon")
    assert "width: var(--control-icon)" in icon
    assert "min-width: var(--control-icon)" in icon
    assert "height: var(--control-icon)" in icon
    assert "min-height: var(--control-icon)" in icon
    assert "px" not in icon

    primary = _rule(css, ".q-btn.sf-control--primary")
    assert "height: var(--control-primary-h)" in primary
    assert "min-height: var(--control-primary-h)" in primary
    assert "min-width: var(--control-primary-min-w)" in primary
    assert "padding: 0 var(--control-primary-pad-x)" in primary
    assert "font-size: var(--control-primary-font)" in primary
    assert "font-weight: 600" in primary
    assert "px" not in primary


def test_speed_presets_are_mono_fineprint_chips() -> None:
    """The seven preset percentages are numbers, so they use the mono face."""
    preset = _rule(page.SHELL_CSS, ".q-btn.sf-speed-preset")

    assert "height: 20px" in preset
    assert "font-size: 10px" in preset
    assert "font-family: var(--mono)" in preset


def test_dialog_cards_reset_quasar_elevation() -> None:
    """``q-card`` carries a Quasar shadow; an ``sf-card`` dialog must stay flat.

    The reset is scoped to the dialog card so the shell's ``section.sf-card``
    surfaces keep their border-only rule.
    """
    dialog = _rule(page.SHELL_CSS, ".q-card.sf-card")
    assert "box-shadow: none" in dialog
    assert "box-shadow" not in _rule(page.SHELL_CSS, ".sf-card")


def test_the_button_fill_replaces_the_focus_helper_fade() -> None:
    """Quasar's helper fade promotes a composited layer and repaints the window.

    The non-animated overlay paints the same hover and focus fills instead.
    """
    css = page.SHELL_CSS

    assert "display: none" in _rule(css, ".q-btn .q-focus-helper")

    # Quasar's tabs, items, and expansion rows use the same helper; only the
    # button's copy may be hidden.
    assert "\n.q-focus-helper {" not in css

    overlay = _rule(css, ".q-btn::after")
    assert "position: absolute" in overlay
    assert "pointer-events: none" in overlay

    hover = _rule(css, ".q-btn:not(.disabled):hover::after")
    assert "color-mix(in srgb, currentColor 15%, transparent)" in hover

    focus = _rule(css, ".q-btn:not(.disabled):focus-visible::after")
    assert "color-mix(in srgb, currentColor 22%, transparent)" in focus


def test_output_row_css_has_no_dormant_active_state() -> None:
    """``is-playing`` is the only row highlight; the version tab owns the rest."""
    assert ".sf-output-row.is-playing" in page.SHELL_CSS
    assert ".sf-output-row.is-unavailable" in page.SHELL_CSS
    assert ".sf-output-row.is-active" not in page.SHELL_CSS


def test_the_selected_mixer_row_keeps_the_accent_bar_off_the_stem_name() -> None:
    """The 2 px inset bar sits in the row's leading padding, not under the text."""
    row = _rule(page.SHELL_CSS, ".sf-mixer-row")
    selected = _rule(page.SHELL_CSS, ".sf-mixer-row.is-selected")

    assert "padding-left: 10px" in row
    assert "inset 2px 0 0 var(--accent)" in selected


def test_the_shell_styles_reveal_focus_and_the_track_remove_control() -> None:
    css = page.SHELL_CSS
    assert ".sf-track:focus-within .sf-track-remove" in css
    assert ".sf-track-remove:focus-visible" in css
    assert ".q-btn:not(.disabled):focus-visible" in css
    assert ".sf-track-hit:focus-visible" in css
    assert ".sf-recent-hit:focus-visible" in css
    assert ".sf-dropzone:focus-visible" in css


def test_icon_ligatures_render_from_generated_content_not_dom_text() -> None:
    rule = _rule(page.SHELL_CSS, ".q-icon[data-sf-icon]::before")
    assert "content: attr(data-sf-icon)" in rule


def test_reduced_motion_suppresses_the_playhead_and_overlay_transitions() -> None:
    css = page.SHELL_CSS
    marker = "@media (prefers-reduced-motion: reduce)"
    assert marker in css
    block = css.split(marker, 1)[1]
    for selector in (
        ".sf-waveform-played",
        ".sf-waveform-playhead",
        ".q-dialog__inner",
        ".q-dialog__backdrop",
    ):
        assert selector in block, f"{selector} must stop moving under reduced motion"
    assert "transition: none" in block
    assert "animation: none" in block
    assert ".q-ripple" not in block
    assert "outline" not in block


def test_the_missing_and_off_recent_rows_use_a_non_opacity_treatment() -> None:
    css = page.SHELL_CSS
    assert not re.search(
        r"\.sf-recent-row\.is-(?:missing|off)\s*\{[^}]*opacity",
        css,
    ), "the unavailable recent row must not fade its text below AA"
    assert ".sf-recent-row.is-missing .sf-recent-title" in css
    assert ".sf-recent-row.is-off .sf-recent-title" in css
    assert ".sf-recent-row.is-missing .sf-recent-meta { color: var(--bad-dim); }" in css
    assert ".sf-recent-row.is-off .sf-recent-meta { color: var(--warn); }" in css


def test_brand_assets_are_available_as_data_urls() -> None:
    logo = theme.asset_data_url(theme.LOGO_SVG)
    about = theme.asset_data_url(theme.ABOUT_PNG)
    assert logo is not None
    assert logo.startswith("data:image/svg+xml;base64,")
    assert about is not None
    assert about.startswith("data:image/png;base64,")
    html = theme.image_html(theme.LOGO_SVG, size=28, css_class="sf-brand-mark")
    assert html is not None
    assert html.startswith('<img src="data:image/svg+xml;base64,')
    assert 'class="sf-brand-mark"' in html
