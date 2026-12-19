"""The per-Track Mixer card: one row per Stem of the active Output version.

Each row carries the Mute and Solo toggles, the Mixer gain, and its signed
readout; the card head carries the Updating and Clipping badges, the coded
failure with its Retry, and the Reset action. The card never owns a player, an
Artifact, or persisted state: the page supplies the session state and the
transport keeps its one ``<audio>``.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING

from nicegui import events, ui

from stemforge import i18n
from stemforge.application import (
    MAX_MIXER_GAIN_DB,
    MIN_MIXER_GAIN_DB,
    MIXER_GAIN_STEP_DB,
)
from stemforge.domain.models import Track
from stemforge.ui import formatting
from stemforge.ui.announcements import AnnouncementLatch
from stemforge.ui.semantics import aria_label, focus_key, heading, pressed, value_text
from stemforge.ui.shortcuts import MUTE, SOLO, apply_hint

if TYPE_CHECKING:
    from stemforge.application import MixerState

GainCallback = Callable[[str, float], None]
ToggleCallback = Callable[[str, bool], None]


def _snap_gain(value: float) -> float:
    """Clamp to the shared range and snap to a half-decibel step."""
    stepped = round(value / MIXER_GAIN_STEP_DB) * MIXER_GAIN_STEP_DB
    return max(MIN_MIXER_GAIN_DB, min(MAX_MIXER_GAIN_DB, stepped))


class MixerCard:
    """The Mixer card's controls for one selected Track."""

    def __init__(self) -> None:
        self._current_track_id: str | None = None
        self._readouts: dict[str, ui.label] = {}
        self._sliders: dict[str, ui.slider] = {}
        self._rows: dict[str, ui.element] = {}
        self._card: ui.element | None = None
        self._badge_row: ui.element | None = None
        self._clipping_badge: ui.label | None = None
        self._clipping = False
        self._error_latches: dict[str, AnnouncementLatch] = {}

    @ui.refreshable_method
    def build(
        self,
        track: Track,
        *,
        roles: Sequence[str],
        state: MixerState,
        source_on: bool,
        on_gain: GainCallback,
        on_reset: Callable[[], None],
        on_export_mixdown: Callable[[], None],
        mixdown_enabled: bool = True,
        on_retry: Callable[[], None] | None = None,
        updating: bool = False,
        error_code: str | None = None,
        unavailable: bool = False,
        on_mute: ToggleCallback,
        on_solo: ToggleCallback,
        clipping: bool = False,
        repair_label: str | None = None,
        repair_action: str | None = None,
        on_repair: Callable[[], None] | None = None,
        selected_role: str | None = None,
        on_select_stem: Callable[[str], None] | None = None,
        shortcuts_enabled: bool = False,
    ) -> None:
        self._current_track_id = track.track_id
        self._readouts = {}
        self._sliders = {}
        self._rows = {}
        self._clipping = clipping
        classes = "sf-card sf-mixer"
        if source_on:
            classes += " is-active"
        if updating:
            classes += " is-updating"
        if unavailable:
            classes += " is-unavailable"
        if clipping:
            classes += " is-clipping"
        with ui.element("section").classes(classes).mark("mixer-card", "mixer") as card:
            self._card = card
            with ui.element("div").classes("sf-mixer-head"):
                heading(i18n.t("page.mixer_title"), level=2, css_class="sf-card-title")
                with ui.element("div").classes("sf-mixer-badge") as badge_row:
                    self._badge_row = badge_row
                    self._clipping_badge = None
                    if updating:
                        ui.label(i18n.t("page.mixer_updating")).mark("mixer-badge-updating")
                    if clipping:
                        self._clipping_badge = self._badge()
                export_mixdown = (
                    ui.button(
                        i18n.t("page.mixer_export_mixdown"),
                        on_click=lambda _=None: on_export_mixdown(),
                        color=None,
                    )
                    .props(
                        "flat dense no-caps "
                        + aria_label(i18n.t("page.mixer_export_mixdown"))
                        + " "
                        + focus_key("mixer-export")
                    )
                    .classes("sf-control sf-mixer-export")
                    .mark("mixer-export")
                )
                export_mixdown.set_enabled(mixdown_enabled)
                (
                    ui.button(
                        i18n.t("page.mixer_reset"),
                        on_click=lambda _=None: self._reset(on_reset),
                        color=None,
                    )
                    .props(
                        "flat dense no-caps "
                        + aria_label(i18n.t("page.mixer_reset"))
                        + " "
                        + focus_key("mixer-reset")
                    )
                    .classes("sf-control sf-mixer-reset")
                    .mark("mixer-reset")
                )
                if error_code is not None:
                    self._error(error_code, on_retry)
                else:
                    self._error_latches.pop(self._current_track_id or "", None)
            for role in roles:
                self._row(
                    role,
                    state,
                    on_gain,
                    on_mute,
                    on_solo,
                    selected=role == selected_role,
                    on_select_stem=on_select_stem,
                    shortcuts_enabled=shortcuts_enabled,
                )
            if unavailable:
                self._unavailable(repair_label, repair_action, on_repair)

    def _unavailable(
        self,
        repair_label: str | None,
        repair_action: str | None,
        on_repair: Callable[[], None] | None,
    ) -> None:
        """The Repair block; a missing master names its Artifact, not an error."""
        with ui.element("div").classes("sf-output-repair").mark("mixer-unavailable"):
            ui.label(repair_label or i18n.t("page.mixer_unavailable")).mark("mixer-repair-copy")
            if repair_action is not None and on_repair is not None:
                (
                    ui.button(
                        repair_action,
                        on_click=lambda _=None: on_repair(),
                        color=None,
                    )
                    .props(
                        "flat dense no-caps size=sm "
                        + aria_label(repair_action)
                        + " "
                        + focus_key("mixer-repair")
                    )
                    .mark("mixer-repair")
                )

    def _error(self, error_code: str, on_retry: Callable[[], None] | None) -> None:
        copy = formatting.copy_for(error_code)
        track_id = self._current_track_id or ""
        latch = self._error_latches.setdefault(track_id, AnnouncementLatch())
        latch.announce(error_code, copy.sentence)
        with ui.element("div").classes("sf-mixer-error").props("role=alert").mark("mixer-error"):
            with ui.element("div").classes("sf-mixer-error-copy"):
                ui.label(copy.headline).classes("sf-notice-headline").mark("mixer-error-headline")
                ui.label(copy.action).classes("sf-notice-action")
            if on_retry is not None:
                (
                    ui.button(
                        i18n.t("common.retry"),
                        on_click=lambda _=None: self._retry_error(track_id, on_retry),
                        color=None,
                    )
                    .props(
                        "flat dense no-caps "
                        + aria_label(i18n.t("common.retry"))
                        + " "
                        + focus_key("mixer-retry")
                    )
                    .classes("sf-control sf-mixer-retry")
                    .mark("mixer-retry")
                )

    def _retry_error(self, track_id: str, on_retry: Callable[[], None]) -> None:
        self._error_latches.pop(track_id, None)
        on_retry()

    def _row(
        self,
        role: str,
        state: MixerState,
        on_gain: GainCallback,
        on_mute: ToggleCallback,
        on_solo: ToggleCallback,
        *,
        selected: bool,
        on_select_stem: Callable[[str], None] | None,
        shortcuts_enabled: bool,
    ) -> None:
        channel = state.channel(role)
        gain_db = channel.gain_db
        classes = "sf-mixer-row"
        if selected:
            classes += " is-selected"
        if channel.muted:
            classes += " is-muted"
        elif channel.soloed:
            classes += " is-soloed"
        row = (
            ui.element("div")
            .classes(classes)
            .mark("mixer-row", f"mixer-row-{role}")
            .on(
                "click",
                lambda _=None, item=role: (
                    on_select_stem(item) if on_select_stem is not None else None
                ),
            )
            .on(
                "focusin",
                lambda _=None, item=role: (
                    on_select_stem(item) if on_select_stem is not None else None
                ),
            )
        )
        self._rows[role] = row
        stem = formatting.role_label(role)
        gain_label = i18n.t("page.mixer_gain", stem=stem)
        with row:
            ui.label(stem).classes("sf-mixer-stem").mark("mixer-stem", f"mixer-stem-{role}")
            with ui.element("div").classes("sf-mixer-ms"):
                self._toggle(
                    role,
                    active=channel.muted,
                    short_key="page.mixer_mute_short",
                    label_key="page.mixer_mute",
                    marker="mixer-mute",
                    action=MUTE,
                    on_toggle=on_mute,
                    toggled=not channel.muted,
                    shortcuts_enabled=shortcuts_enabled,
                )
                self._toggle(
                    role,
                    active=channel.soloed,
                    short_key="page.mixer_solo_short",
                    label_key="page.mixer_solo",
                    marker="mixer-solo",
                    action=SOLO,
                    on_toggle=on_solo,
                    toggled=not channel.soloed,
                    shortcuts_enabled=shortcuts_enabled,
                )
            slider = (
                ui.slider(
                    min=MIN_MIXER_GAIN_DB,
                    max=MAX_MIXER_GAIN_DB,
                    step=MIXER_GAIN_STEP_DB,
                    value=gain_db,
                    on_change=lambda event, item=role: self._gain_changed(item, event, on_gain),
                )
                .props(
                    "dense track-size=5px thumb-size=12px "
                    f"{aria_label(gain_label)} "
                    f"{value_text(formatting.format_gain_db(gain_db))} "
                    f"{focus_key(f'mixer-gain-{role}')}"
                )
                .classes("sf-mixer-gain")
                .mark("mixer-gain", f"mixer-gain-{role}")
            )
            self._sliders[role] = slider
            self._readouts[role] = (
                ui.label(formatting.format_gain_db(gain_db))
                .classes("sf-mixer-db")
                .mark("mixer-db", f"mixer-db-{role}")
            )

    def set_selected(self, role: str) -> None:
        """Move the selection bar without rebuilding the card or its focus.

        A rebuild would drop focus from the row or slider the user is working in,
        so a click or a moved selection only rewrites the existing row classes.
        """
        for item, element in self._rows.items():
            element.classes(
                add="is-selected" if item == role else None,
                remove=None if item == role else "is-selected",
            )

    def set_clipping(self, clipping: bool) -> None:
        """Show or hide the Clipping badge without rebuilding the card.

        A gain drag emits one change per step, so a rebuild here would drop the
        slider under the pointer; the badge and the card class change in place
        instead.
        """
        if clipping == self._clipping:
            return
        self._clipping = clipping
        if self._card is not None:
            self._card.classes(
                add="is-clipping" if clipping else None,
                remove=None if clipping else "is-clipping",
            )
        if self._badge_row is None:
            return
        if clipping:
            with self._badge_row:
                self._clipping_badge = self._badge()
        elif self._clipping_badge is not None:
            self._clipping_badge.delete()
            self._clipping_badge = None

    def _badge(self) -> ui.label:
        """The Clipping badge, so its copy and marker are built one way."""
        return ui.label(i18n.t("page.mixer_clipping")).mark("mixer-badge-clipping")

    def _toggle(
        self,
        role: str,
        *,
        active: bool,
        short_key: str,
        label_key: str,
        marker: str,
        action: str,
        on_toggle: ToggleCallback,
        toggled: bool,
        shortcuts_enabled: bool,
    ) -> None:
        label = i18n.t(label_key, stem=formatting.role_label(role))
        button = (
            ui.button(
                i18n.t(short_key), on_click=lambda _=None: on_toggle(role, toggled), color=None
            )
            .props(
                f"flat dense no-caps {aria_label(label)} {pressed(active)} "
                f"{focus_key(f'{marker}-{role}')}"
            )
            .classes("sf-control sf-control--icon")
            .mark(marker, f"{marker}-{role}")
        )
        apply_hint(button, action, enabled=shortcuts_enabled)

    def _gain_changed(
        self,
        role: str,
        event: events.ValueChangeEventArguments[float | None],
        on_gain: GainCallback,
    ) -> None:
        if event.value is None:
            return
        gain_db = _snap_gain(float(event.value))
        readout = self._readouts.get(role)
        if readout is not None:
            readout.set_text(formatting.format_gain_db(gain_db))
        slider = self._sliders.get(role)
        if slider is not None:
            # The announced gain keeps its unit while the thumb moves; Quasar's
            # own aria-valuenow is the bare number.
            slider.props(value_text(formatting.format_gain_db(gain_db)))
        on_gain(role, gain_db)

    def _reset(self, on_reset: Callable[[], None]) -> None:
        # The page owns the state and rebuilds the detail with it; a local
        # ``build.refresh()`` would replay this build's stale gain arguments.
        on_reset()
