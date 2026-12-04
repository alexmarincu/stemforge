"""The per-Track Mixer card: one row per Stem of the active Output version.

#162 renders the rows read-only in presentation order; the mute, solo, gain, and
reset controls arrive with #163-#168. The card never owns a player, an
Artifact, or persisted state: the page supplies the session state and the
transport keeps its one ``<audio>``.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING

from nicegui import ui

from stemforge import i18n
from stemforge.domain.models import Track
from stemforge.ui import formatting

if TYPE_CHECKING:
    from stemforge.application import MixerState


class MixerCard:
    """The Mixer card's read-only presentation for one selected Track."""

    def __init__(self) -> None:
        self._current_track_id: str | None = None

    @ui.refreshable_method
    def build(
        self,
        track: Track,
        *,
        roles: Sequence[str],
        state: MixerState,
        source_on: bool,
        unavailable: bool = False,
    ) -> None:
        del state  # #163 reads the controls; #162 only proves the Stem rows.
        self._current_track_id = track.track_id
        classes = "sf-card sf-mixer"
        if source_on:
            classes += " is-active"
        with ui.element("section").classes(classes).mark("mixer-card", "mixer"):
            with ui.element("div").classes("sf-mixer-head"):
                ui.label(i18n.t("page.mixer_title")).classes("sf-card-title")
            for role in roles:
                with (
                    ui.element("div").classes("sf-mixer-row").mark("mixer-row", f"mixer-row-{role}")
                ):
                    ui.label(formatting.role_label(role)).classes("sf-mixer-stem").mark(
                        "mixer-stem", f"mixer-stem-{role}"
                    )
            if unavailable:
                ui.label(i18n.t("page.mixer_unavailable")).classes("sf-fineprint").mark(
                    "mixer-unavailable"
                )
