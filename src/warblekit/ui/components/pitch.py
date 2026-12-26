"""The per-Track Pitch & Speed card: one pair request and one scoped Render.

The controls are a request, not a view: changing Pitch or Speed only changes what
a later Render would ask for. Version tabs live in the Outputs card; nothing in
this module touches an artifact, a manifest, or an engine. Every read and every
Render goes through ``WorkspaceService``.

The primary action follows the current scope: with Stems cached it renders every
Stem the Separation produced plus the Instrumental; without them it renders the
source master. A master set never satisfies a stems request, and the Outputs tabs
keep both visible.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from nicegui import events, ui

from warblekit import errors, i18n
from warblekit.domain.models import (
    MAX_SPEED_PERCENT,
    MIN_SPEED_PERCENT,
    NEUTRAL_SPEED_PERCENT,
    RenderScope,
    Track,
)
from warblekit.errors import WarblekitError
from warblekit.integration.shell import PathOpener
from warblekit.ui import formatting
from warblekit.ui.announcements import AnnouncementLatch, FailureKey
from warblekit.ui.components.diagnostics import (
    ClipboardWriter,
    DiagnosticsProvider,
    error_details,
)
from warblekit.ui.failure import JobFailure
from warblekit.ui.semantics import aria_label, focus_key, heading, pressed, value_text

if TYPE_CHECKING:
    from warblekit.application import PitchSet, WorkspaceService

MIN_SEMITONES = -12
MAX_SEMITONES = 12
SPEED_PRESETS = (
    MIN_SPEED_PERCENT,
    75,
    90,
    NEUTRAL_SPEED_PERCENT,
    110,
    125,
    MAX_SPEED_PERCENT,
)

SelectCallback = Callable[[str, str], None]
JobCallback = Callable[[str, str, int, RenderScope, int], None]


@dataclass(frozen=True, slots=True)
class PitchRequest:
    """One Track's requested pair, independent of the selected Output version."""

    semitones: int = 0
    speed_percent: int = NEUTRAL_SPEED_PERCENT

    @property
    def neutral(self) -> bool:
        """Whether the pair is the Original rather than a Render request."""
        return self.semitones == 0 and self.speed_percent == NEUTRAL_SPEED_PERCENT


@dataclass(frozen=True, slots=True)
class PitchFailure:
    """One failed Render request; Retry re-submits exactly this spec."""

    job_failure: JobFailure
    semitones: int
    scope: RenderScope
    speed_percent: int = NEUTRAL_SPEED_PERCENT


class PitchCard:
    """The Pitch card for one page; session state is per Track and per client."""

    def __init__(
        self,
        service: WorkspaceService,
        *,
        on_select: SelectCallback,
        on_job_started: JobCallback,
        on_clear_cache: Callable[[], None] | None = None,
        diagnostics: DiagnosticsProvider | None = None,
        clipboard: ClipboardWriter | None = None,
        open_path: PathOpener | None = None,
    ) -> None:
        self._service = service
        self._on_select = on_select
        self._on_job_started = on_job_started
        self._on_clear_cache = on_clear_cache
        self._diagnostics = diagnostics
        self._clipboard = clipboard
        self._open_path = open_path
        self._requested: dict[str, PitchRequest] = {}
        self._failures: dict[str, PitchFailure] = {}
        self._error_latches: dict[str, AnnouncementLatch] = {}
        self._current_track_id: str | None = None
        self._speed_value_label: ui.label | None = None
        self._speed_slider: ui.slider | None = None

    @ui.refreshable_method
    def build(self, track: Track, *, active_key: str, busy: bool) -> None:
        self._current_track_id = track.track_id
        request = self._request(track.track_id)
        with ui.element("section").classes("sf-card").mark("pitch-card"):
            heading(i18n.t("pitch.title"), level=2, css_class="sf-card-title")
            self._stepper(track, request.semitones)
            self._speed_control(track, request.speed_percent)
            self._request_state(track, active_key, busy)
            self._error(track, busy)
            ui.label(i18n.t("pitch.tempo_note")).classes("sf-fineprint")

    @ui.refreshable_method
    def _request_state(self, track: Track, active_key: str, busy: bool) -> None:
        """The status and action for the current pair, refreshed without the slider."""
        request = self._request(track.track_id)
        scope = self._current_scope(track)
        existing = self._existing(track, request, scope)
        self._status(track, request, active_key, existing)
        with ui.element("div").classes("sf-actions"):
            self._primary(track, request, active_key, existing, busy)

    # -- pieces -------------------------------------------------------------

    def _request(self, track_id: str) -> PitchRequest:
        return self._requested.get(track_id, PitchRequest())

    def _existing(
        self,
        track: Track,
        request: PitchRequest,
        scope: RenderScope,
    ) -> PitchSet | None:
        if request.neutral:
            return None
        return self._service.pitch_set(
            track,
            request.semitones,
            scope,
            speed_percent=request.speed_percent,
        )

    def _current_scope(self, track: Track) -> RenderScope:
        """Stems when Separation is cached, otherwise the source master."""
        return RenderScope.STEMS if self._service.has_separation(track) else RenderScope.ORIGINAL

    def _stepper(self, track: Track, semitones: int) -> None:
        with ui.element("div").classes("sf-stepper"):
            (
                ui.button(icon="remove", on_click=lambda _=None: self._step(track, -1), color=None)
                .props(
                    "flat dense round "
                    + aria_label(i18n.t("pitch.lower_aria"))
                    + " "
                    + focus_key("pitch-down")
                )
                .classes("sf-control sf-control--icon")
                .mark("pitch-down")
                .set_enabled(semitones > MIN_SEMITONES)
            )
            with ui.element("div").classes("sf-semi"):
                ui.label(formatting.format_semitones(semitones)).classes("sf-semi-value").mark(
                    "pitch-semitones"
                )
                ui.label(i18n.t("pitch.semitones")).classes("sf-semi-unit")
            (
                ui.button(icon="add", on_click=lambda _=None: self._step(track, 1), color=None)
                .props(
                    "flat dense round "
                    + aria_label(i18n.t("pitch.raise_aria"))
                    + " "
                    + focus_key("pitch-up")
                )
                .classes("sf-control sf-control--icon")
                .mark("pitch-up")
                .set_enabled(semitones < MAX_SEMITONES)
            )

    def _speed_control(self, track: Track, speed_percent: int) -> None:
        with ui.element("div").classes("sf-speed"):
            with ui.element("div").classes("sf-speed-head"):
                ui.label(i18n.t("pitch.speed")).classes("sf-semi-unit").mark("pitch-speed-label")
                self._speed_value_label = (
                    ui.label(formatting.format_speed(speed_percent))
                    .classes("sf-speed-value")
                    .mark("pitch-speed-value")
                )
            self._speed_slider = (
                ui.slider(
                    min=MIN_SPEED_PERCENT,
                    max=MAX_SPEED_PERCENT,
                    step=1,
                    value=speed_percent,
                    on_change=lambda event: self._slide_speed(track, event),
                )
                .props(
                    "dense track-size=5px thumb-size=0px "
                    f"{aria_label(i18n.t('pitch.speed'))} "
                    f"{value_text(formatting.format_speed(speed_percent))} "
                    f"{focus_key('pitch-speed')}"
                )
                .classes("sf-progress sf-speed-slider")
                .mark("pitch-speed")
            )
            with (
                ui.element("div")
                .classes("sf-speed-presets")
                .props(f"role=group {aria_label(i18n.t('pitch.speed'))}")
            ):
                for preset in SPEED_PRESETS:
                    active = preset == speed_percent
                    (
                        ui.button(
                            formatting.format_speed(preset),
                            on_click=lambda _=None, value=preset: self._choose_speed(track, value),
                            color=None,
                        )
                        .props(
                            "flat dense no-caps "
                            + pressed(active)
                            + " "
                            + focus_key(f"pitch-speed-preset-{preset}")
                        )
                        .classes(f"sf-speed-preset{' is-active' if active else ''}")
                        .mark("pitch-speed-preset", f"pitch-speed-preset-{preset}")
                    )

    def _status(
        self,
        track: Track,
        request: PitchRequest,
        active_key: str,
        existing: PitchSet | None,
    ) -> None:
        label = formatting.label_text(existing.label) if existing is not None else ""
        if request.neutral:
            text = i18n.t("pitch.neutral_hint")
        elif existing is not None and existing.render_key == active_key:
            text = i18n.t("pitch.viewing_status", label=label)
        elif existing is not None:
            text = i18n.t("pitch.cached_hint", label=label)
        else:
            text = i18n.t(
                "pitch.not_rendered",
                label=self._pair_label(track, request),
            )
        ui.label(text).classes("sf-pitch-status").mark("pitch-status")

    def _primary(
        self,
        track: Track,
        request: PitchRequest,
        active_key: str,
        existing: PitchSet | None,
        busy: bool,
    ) -> None:
        """The action slot: Render is primary-sized; Open is compact navigation."""
        if request.neutral:
            (
                ui.button(i18n.t("pitch.render"))
                .props("unelevated no-caps " + focus_key("pitch-primary"))
                .classes("sf-control sf-control--primary")
                .mark("pitch-primary", "pitch-render")
                .set_enabled(False)
            )
            return
        if existing is not None and existing.render_key == active_key:
            ui.label(i18n.t("pitch.viewing")).classes("sf-fineprint").mark("pitch-passive")
            return
        if existing is not None:
            label = formatting.label_text(existing.label)
            (
                ui.button(
                    i18n.t("pitch.open_version", label=label),
                    on_click=lambda _=None: self._select(track, existing.render_key),
                    color=None,
                )
                .props("flat no-caps " + focus_key("pitch-primary"))
                .classes("sf-control")
                .mark("pitch-primary", "pitch-open")
            )
            return
        button = (
            ui.button(
                i18n.t("pitch.render_action", label=self._pair_label(track, request)),
                on_click=lambda _=None: self._submit(track, request, self._current_scope(track)),
            )
            .props("unelevated no-caps " + focus_key("pitch-primary"))
            .classes("sf-control sf-control--primary")
            .mark("pitch-primary", "pitch-render")
        )
        button.set_enabled(not busy)

    def _pair_label(self, track: Track, request: PitchRequest) -> str:
        """The tab and action label for one pair, never naming a neutral Speed."""
        return formatting.render_pair_label(
            scope=self._current_scope(track).value,
            collision=False,
            semitones=request.semitones,
            speed_percent=request.speed_percent,
        )

    def _error(self, track: Track, busy: bool) -> None:
        request_failure = self._failures.get(track.track_id)
        if request_failure is None:
            return
        failure = request_failure.job_failure
        copy = formatting.copy_for(
            failure.code,
            formatting.reason_from_detail(failure.detail),
            context=failure.context,
        )
        error_key = FailureKey.of(failure)
        latch = self._error_latches.setdefault(track.track_id, AnnouncementLatch())
        latch.announce(error_key, copy.sentence)
        with (
            ui.element("div")
            .classes("sf-notice")
            .props("role=alert")
            .mark("pitch-error", "pitch-notice")
        ):
            ui.label(copy.headline).classes("sf-notice-headline")
            ui.label(copy.action).classes("sf-notice-action")
            error_details(
                code=failure.code,
                marker="pitch-error",
                job_id=failure.job_id,
                log_path=failure.log_path,
                diagnostics=self._diagnostics,
                clipboard=self._clipboard,
                open_path=self._open_path,
            )
            if failure.retryable:
                retry = (
                    ui.button(
                        i18n.t("common.retry"),
                        on_click=lambda _=None: self._retry(track),
                    )
                    .props("unelevated no-caps size=sm " + focus_key("pitch-retry"))
                    .mark("pitch-retry")
                )
                retry.set_enabled(not busy)
            if self._on_clear_cache is not None and failure.code in {
                errors.STORAGE_DISK_FULL,
                errors.STORAGE_CACHE_FULL,
            }:
                clear = (
                    ui.button(
                        i18n.t("settings.cache.clear"),
                        on_click=lambda _=None: self._on_clear_cache(),
                        color=None,
                    )
                    .props("flat dense no-caps size=sm " + focus_key("pitch-clear-cache"))
                    .mark("pitch-clear-cache")
                )
                clear.set_enabled(not busy)

    # -- actions ------------------------------------------------------------

    def _step(self, track: Track, delta: int) -> None:
        current = self._request(track.track_id)
        semitones = max(MIN_SEMITONES, min(MAX_SEMITONES, current.semitones + delta))
        self._requested[track.track_id] = replace(current, semitones=semitones)
        self.build.refresh()

    def _slide_speed(
        self,
        track: Track,
        event: events.ValueChangeEventArguments[float | None],
    ) -> None:
        if event.value is None:
            return
        self._set_speed(track, round(event.value))
        self._request_state.refresh()

    def _choose_speed(self, track: Track, speed_percent: int) -> None:
        self._set_speed(track, speed_percent)
        self.build.refresh()

    def _set_speed(self, track: Track, speed_percent: int) -> None:
        speed = max(MIN_SPEED_PERCENT, min(MAX_SPEED_PERCENT, speed_percent))
        self._requested[track.track_id] = replace(
            self._request(track.track_id),
            speed_percent=speed,
        )
        if self._speed_value_label is not None:
            self._speed_value_label.set_text(formatting.format_speed(speed))
        if self._speed_slider is not None:
            self._speed_slider.props(value_text(formatting.format_speed(speed)))

    def _select(self, track: Track, render_key: str) -> None:
        self._on_select(track.track_id, render_key)

    def _submit(self, track: Track, request: PitchRequest, scope: RenderScope) -> None:
        try:
            job_id = self._service.render_pitch(
                track,
                request.semitones,
                scope,
                speed_percent=request.speed_percent,
            )
        except WarblekitError as error:
            self._failures[track.track_id] = PitchFailure(
                job_failure=JobFailure.from_error(error),
                semitones=request.semitones,
                scope=scope,
                speed_percent=request.speed_percent,
            )
            self._error_latches.pop(track.track_id, None)
            self.build.refresh()
            return
        except ValueError:
            # The scope raced a lost separation; the next refresh removes the
            # stale request. Nothing was submitted, so no Job or error appears.
            self.build.refresh()
            return
        self._failures.pop(track.track_id, None)
        self._error_latches.pop(track.track_id, None)
        self._on_job_started(
            job_id,
            track.track_id,
            request.semitones,
            scope,
            request.speed_percent,
        )
        self.build.refresh()

    def _retry(self, track: Track) -> None:
        failure = self._failures.get(track.track_id)
        if failure is None:
            return
        self._submit(
            track,
            PitchRequest(
                semitones=failure.semitones,
                speed_percent=failure.speed_percent,
            ),
            failure.scope,
        )

    # -- page callbacks -----------------------------------------------------

    def record_failure(
        self,
        track_id: str,
        failure: JobFailure,
        semitones: int,
        scope: RenderScope,
        speed_percent: int = NEUTRAL_SPEED_PERCENT,
    ) -> None:
        """Show one failed Render inline without touching the active version."""
        self._failures[track_id] = PitchFailure(
            job_failure=replace(
                failure,
                code=failure.code or errors.PITCH_RENDER_FAILED,
            ),
            semitones=semitones,
            scope=scope,
            speed_percent=speed_percent,
        )
        if track_id == self._current_track_id:
            self.build.refresh()

    def clear_failure(self, track_id: str) -> None:
        if self._failures.pop(track_id, None) is not None:
            self._error_latches.pop(track_id, None)
            if track_id == self._current_track_id:
                self.build.refresh()
