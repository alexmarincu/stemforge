"""Headless NiceGUI tests for the preview player, A/B, and degraded mode.

The page owns exactly one ``<audio>`` element. Per-row play, transport play, and
A/B only swap its source; no second player is ever created. A degraded preflight
report disables transport controls without disabling Separation, Pitch, or
Export. Media work is injected and every write stays under ``tmp_path``.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import Mock

import pytest
from media_fake import FakeMedia
from nicegui.testing.user_simulation import user_simulation
from waits import SEE_RETRIES, finish_jobs, poll_page, settle_ui

from stemforge import i18n
from stemforge.application import ServiceEngines, WorkspaceService
from stemforge.artifacts import ArtifactStore
from stemforge.domain.display import RENDER_LABEL_KEY
from stemforge.domain.models import Track
from stemforge.domain.roles import STEM_ROLES, presentation_roles
from stemforge.domain.waveform import (
    Waveform,
    waveform_document,
    waveform_role,
    waveform_sidecar_name,
)
from stemforge.integration.dialogs import normalize_selected_paths
from stemforge.jobs.runner import JobRunner
from stemforge.platform import preflight
from stemforge.platform.paths import AppPaths
from stemforge.settings import SettingsStore
from stemforge.ui import formatting, page

pytestmark = pytest.mark.ui

DURATION_S = 187.0


class FakeDialog:
    """An injected open dialog; each call pops the next scripted selection."""

    def __init__(self, selections: Sequence[Sequence[str]] = ()) -> None:
        self._selections = [tuple(item) for item in selections]
        self.calls = 0

    async def choose_audio_files(self) -> tuple[Path, ...]:
        self.calls += 1
        if not self._selections:
            return ()
        return normalize_selected_paths(self._selections.pop(0))


@dataclass
class Harness:
    root: Path
    media: FakeMedia
    dialog: FakeDialog
    preflight_report: preflight.PreflightReport | None = None
    paths: AppPaths = field(init=False)
    settings: SettingsStore = field(init=False)
    artifacts: ArtifactStore = field(init=False)
    runner: JobRunner = field(init=False)
    service: WorkspaceService = field(init=False)
    context: page.UiContext = field(init=False)

    def __post_init__(self) -> None:
        self.paths = AppPaths.for_home(self.root / "home").ensure()
        self.settings = SettingsStore(self.paths)
        self.artifacts = ArtifactStore(self.paths)
        self.runner = JobRunner(paths=self.paths)
        self.service = WorkspaceService(
            self.settings,
            paths=self.paths,
            artifacts=self.artifacts,
            runner=self.runner,
            engines=ServiceEngines(media=self.media),
        )
        self.context = page.UiContext(
            service=self.service,
            dialogs=self.dialog,
            preflight=self.preflight_report,
        )

    def source_file(self, name: str = "My Song.WAV") -> Path:
        path = self.root / name
        path.write_bytes(b"fake source bytes for " + name.encode())
        return path

    def add_render(
        self,
        source_id: str,
        *,
        semitones: int = 3,
        speed_percent: int = 100,
        duration_s: float | None = None,
        gain_db: float = 0.0,
        created_at: datetime | None = None,
    ) -> str:
        """Commit a real render artifact so the A/B hook sees a newest preview."""
        key = f"render-{source_id[:8]}-{semitones}"
        if speed_percent != 100:
            key += f"-s{speed_percent}"
        staging = self.artifacts.stage("preview-ui-test")
        payload = b"render preview bytes"
        (staging / "original_preview.mp3").write_bytes(payload)
        files: list[dict[str, object]] = [
            {
                "path": "original_preview.mp3",
                "role": "original_preview",
                "size": len(payload),
                "sha256": hashlib.sha256(payload).hexdigest(),
            },
            self._waveform_entry(staging, "original", 0.6, duration_s or DURATION_S),
        ]
        manifest = {
            "schema_version": 2,
            "kind": "render",
            "render_key": key,
            "source_id": source_id,
            "created_at": (created_at or datetime.now(UTC)).isoformat(),
            "semitones": semitones,
            "speed_percent": speed_percent,
            "duration_s": duration_s,
            "scope": "original",
            "gain_db": gain_db,
            "files": files,
        }
        self.artifacts.commit_render(staging, key, manifest)
        return key

    def add_stems_render(
        self,
        source_id: str,
        *,
        semitones: int = 3,
        speed_percent: int = 100,
        duration_s: float | None = None,
    ) -> str:
        """Commit a real stems Render so a version tab offers member previews."""
        key = f"render-{source_id[:8]}-stems-{semitones}"
        if speed_percent != 100:
            key += f"-s{speed_percent}"
        staging = self.artifacts.stage("preview-ui-stems-render")
        roles = presentation_roles(STEM_ROLES)
        files = self._preview_entries(staging, "render")
        files.extend(
            self._waveform_entry(
                staging,
                role,
                peak=0.2 + index * 0.1,
                duration_s=duration_s or DURATION_S,
            )
            for index, role in enumerate(roles)
        )
        manifest = {
            "schema_version": 2,
            "kind": "render",
            "render_key": key,
            "source_id": source_id,
            "created_at": datetime.now(UTC).isoformat(),
            "semitones": semitones,
            "speed_percent": speed_percent,
            "duration_s": duration_s,
            "scope": "stems",
            "gain_db": 0.0,
            "files": files,
        }
        self.artifacts.commit_render(staging, key, manifest)
        return key

    def add_separation(self, track: Track) -> str:
        """Commit a real Separation set with a Waveform for every output row."""
        staging = self.artifacts.stage("preview-ui-stems")
        files = self._preview_entries(staging, "separation")
        for index, role in enumerate(presentation_roles(STEM_ROLES)):
            peaks = tuple(0.1 + (0.4 + index * 0.1) * (position % 2) for position in range(1000))
            payload = json.dumps(
                waveform_document(
                    Waveform(
                        duration_s=DURATION_S,
                        peaks=peaks,
                    )
                )
            ).encode()
            name = waveform_sidecar_name(role)
            (staging / name).write_bytes(payload)
            files.append(
                {
                    "path": name,
                    "role": waveform_role(role),
                    "size": len(payload),
                    "sha256": hashlib.sha256(payload).hexdigest(),
                }
            )
        manifest = {
            "schema_version": 1,
            "kind": "separation",
            "source_id": track.source_id,
            "created_at": datetime.now(UTC).isoformat(),
            "files": files,
        }
        self.artifacts.commit_separation(staging, track.source_id, manifest)
        return self.service.separation_sets(track)[-1].set_key

    @staticmethod
    def _waveform_entry(
        staging: Path, role: str, peak: float, duration_s: float
    ) -> dict[str, object]:
        # The strip normalises each envelope by its loudest peak, so roles need
        # distinct shapes rather than distinct amplitudes to draw differently.
        spacing = max(1, round(peak * 10))
        peaks = tuple(peak if index % (spacing + 1) == 0 else peak * 0.25 for index in range(1_000))
        payload = json.dumps(
            waveform_document(Waveform(duration_s=duration_s, peaks=peaks))
        ).encode()
        name = f"{role}_waveform.json"
        (staging / name).write_bytes(payload)
        return {
            "path": name,
            "role": waveform_role(role),
            "size": len(payload),
            "sha256": hashlib.sha256(payload).hexdigest(),
        }

    @staticmethod
    def _preview_entries(staging: Path, source: str) -> list[dict[str, object]]:
        files: list[dict[str, object]] = []
        for role in presentation_roles(STEM_ROLES):
            payload = f"{role} {source} preview".encode()
            name = f"{role}_preview.mp3"
            (staging / name).write_bytes(payload)
            files.append(
                {
                    "path": name,
                    "role": f"{role}_preview",
                    "size": len(payload),
                    "sha256": hashlib.sha256(payload).hexdigest(),
                }
            )
        return files


@pytest.fixture
def harness(tmp_path: Path) -> Iterator[Harness]:
    item = Harness(root=tmp_path, media=FakeMedia(duration_s=DURATION_S), dialog=FakeDialog())
    item.runner.start()
    try:
        yield item
    finally:
        item.runner.stop(timeout=10)


async def _open_page(harness: Harness):
    built: list[page.WorkspacePage] = []

    def root() -> None:
        workspace_page = page.build_page(harness.context)
        built.append(workspace_page)
        workspace_page.build()

    simulation = user_simulation(root=root)
    user = await simulation.__aenter__()
    try:
        await user.open("/")
        assert built
        yield user, built[0]
    finally:
        await simulation.__aexit__(None, None, None)


async def _import(
    harness: Harness, user, workspace_page: page.WorkspacePage, *names: str
) -> list[str]:
    paths = tuple(str(harness.source_file(name)) for name in names)
    harness.dialog._selections = [paths]
    user.find(marker="add-audio").click()
    await finish_jobs(harness, user, workspace_page, expected_jobs=len(names))
    await user.should_see(marker="track-detail", retries=SEE_RETRIES)
    return [track.track_id for track in harness.service.snapshot().tracks]


def _only(user, marker: str):
    elements = list(user.find(marker=marker).elements)
    assert len(elements) == 1, f"expected exactly one {marker}, found {len(elements)}"
    return elements[0]


def _player(user):
    return _only(user, "player")


def _waveform_sidecar(harness: Harness) -> Path:
    track = harness.service.snapshot().tracks[0]
    artifact = harness.artifacts.find_source(track.source_id)
    assert artifact is not None
    path = artifact.path_for("original_waveform")
    assert path is not None
    return path


def _peaks(user) -> list[float]:
    """The normalised amplitudes the strip hands to its canvases."""
    strip = _only(user, "waveform")
    raw = strip.props.get("data-peaks")
    assert raw, "the Waveform strip carries no peaks"
    return [float(value) for value in json.loads(raw)]


def _shifted_master(semitones: int) -> str:
    """The transport title for the active shifted master at ``semitones``."""
    return i18n.t(
        "page.now_playing_version",
        name=i18n.t("output.shifted_master"),
        version=formatting.display_label(RENDER_LABEL_KEY, {"semitones": semitones}),
    )


def _enabled(user, marker: str) -> bool:
    element = _only(user, marker)
    if hasattr(element, "enabled"):
        return bool(element.enabled)
    return "disabled" not in element.props


async def test_one_player_serves_per_row_play_from_every_track(harness: Harness) -> None:
    async for user, workspace_page in _open_page(harness):
        first, second = await _import(harness, user, workspace_page, "First.wav", "Second.wav")

        assert len(user.find(marker="player").elements) == 1
        player = _player(user)
        assert player.props["src"] == ""

        user.find(marker=f"track-play-{first}").click()
        first_source = harness.service.preview_targets(first)[0].url
        assert player.props["src"] == first_source
        assert len(user.find(marker="player").elements) == 1

        # Starting the other Track replaces the source of the same element.
        user.find(marker=f"track-play-{second}").click()
        second_source = harness.service.preview_targets(second)[0].url
        assert player.props["src"] == second_source
        assert len(user.find(marker="player").elements) == 1
        assert first_source != second_source


async def test_transport_and_output_rows_drive_the_same_single_player(harness: Harness) -> None:
    async for user, workspace_page in _open_page(harness):
        (track_id,) = await _import(harness, user, workspace_page, "Song.wav")

        player = _player(user)
        expected = harness.service.preview_targets(track_id)[0].url

        user.find(marker="output-play-original").click()
        assert player.props["src"] == expected
        await user.should_see("Original", retries=SEE_RETRIES)

        # The transport toggles the same element rather than opening another.
        user.find(marker="transport-play").click()
        assert _player(user) is player
        assert len(user.find(marker="player").elements) == 1

        user.find(marker="transport-play").click()
        assert _player(user) is player

        seek = _only(user, "seek")
        assert seek.props["type"] == "range"
        assert float(seek.props["max"]) == DURATION_S
        assert seek.props["aria-label"] == "Playback position"
        assert _only(user, "ab-label").text == "A/B"
        # The A/B segments and the transport Export share one box,
        # while the status chips stay label-sized.
        assert "sf-control" in _only(user, "ab-original").classes
        assert "sf-control" in _only(user, "ab-preview").classes
        assert "sf-control" in _only(user, "export-action").classes
        assert "sf-control" not in _only(user, "signal-separation").classes
        assert "sf-control" not in _only(user, "signal-pitch").classes

        # The transport advances with the media element.
        user.find(marker="player").trigger("timeupdate", 42.0)
        assert _only(user, "elapsed").text == "0:42"
        assert float(_only(user, "seek").props["value"]) == 42.0


async def test_the_transport_draws_the_waveform_around_one_native_seek_input(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    async for user, workspace_page in _open_page(harness):
        await _import(harness, user, workspace_page, "Song.wav")

        assert len(user.find(marker="transport").elements) == 1
        assert len(user.find(marker="player").elements) == 1
        assert len(user.find(marker="waveform").elements) == 1

        strip = _only(user, "waveform")
        assert "sf-waveform" in strip.classes
        assert "is-placeholder" not in strip.classes
        assert "is-mix" not in strip.classes
        peaks = _peaks(user)
        assert len(peaks) == 1_000
        assert all(0.0 <= peak <= 1.0 for peak in peaks)
        canvases = list(user.find(marker="waveform-canvas").elements)
        assert len(canvases) == 2
        assert sum("sf-waveform-played" in canvas.classes for canvas in canvases) == 1
        assert "sf-waveform-playhead" in _only(user, "waveform-playhead").classes

        seek = _only(user, "seek")
        assert seek.props["type"] == "range"
        assert float(seek.props["min"]) == 0
        assert float(seek.props["max"]) == DURATION_S
        assert seek.props["aria-label"] == "Playback position"
        assert "disabled" not in seek.props

        player = _player(user)
        user.find(marker="transport-play").click()
        seeks: list[float] = []
        monkeypatch.setattr(player, "seek", seeks.append)
        user.find(marker="seek").trigger("input", 42.0)

        assert seeks == [42.0]
        assert len(user.find(marker="player").elements) == 1
        assert len(user.find(marker="transport").elements) == 1


async def test_a_quiet_waveform_is_normalised_to_the_full_strip_height(
    harness: Harness,
) -> None:
    harness.media.waveform_peaks = (0.01,) * 1_000
    async for user, workspace_page in _open_page(harness):
        await _import(harness, user, workspace_page, "Quiet.wav")

        peaks = _peaks(user)

        assert min(peaks) == 1.0
        assert max(peaks) == 1.0


async def test_a_hot_waveform_is_scaled_into_the_strip_without_overflow(
    harness: Harness,
) -> None:
    harness.media.waveform_peaks = (2.0,) * 1_000
    async for user, workspace_page in _open_page(harness):
        await _import(harness, user, workspace_page, "Hot.wav")

        peaks = _peaks(user)

        assert min(peaks) == 1.0
        assert max(peaks) == 1.0


def test_the_waveform_focus_ring_is_drawn_by_focus_within() -> None:
    """The input is opacity-zero, so its own outline cannot be the visible ring."""
    css = page.SHELL_CSS
    assert ".sf-waveform:focus-within" in css
    rule = css.split(".sf-waveform:focus-within", 1)[1].split("}", 1)[0]
    assert "outline: 2px solid var(--accent)" in rule


def test_the_waveform_script_is_idempotent_and_sized_by_layout() -> None:
    """A second page build must not add a second observer or a second frame loop."""
    js = page.WAVEFORM_DRAW_JS
    assert "if (window.sfDrawWaveforms) return;" in js
    assert "ResizeObserver" in js
    assert "canvas.clientWidth" in js
    assert "canvas.clientHeight" in js
    assert "|| 1000" not in js
    assert "36 * dpr" not in js
    assert "requestAnimationFrame" not in js


def test_the_waveform_script_unobserves_removed_strips() -> None:
    """A rebuilt transport must not leak its canvas through the ResizeObserver."""
    js = page.WAVEFORM_DRAW_JS
    assert "record.removedNodes" in js
    assert "node.matches('.sf-waveform[data-peaks]')" in js
    assert "node.querySelectorAll('.sf-waveform[data-peaks]')" in js
    assert "sfResizeObserver.unobserve(strip);" in js
    assert "sfObservedStrips.delete(strip);" in js


def test_the_playhead_transition_bridges_one_media_update() -> None:
    """The transition spans the measured ~266 ms cadence without a rAF loop."""
    css = page.SHELL_CSS
    playhead = css.split(".sf-waveform-playhead", 1)[1].split("}", 1)[0]
    assert "transition: left 260ms linear" in playhead
    played = css.split(".sf-waveform-played", 1)[1].split("}", 1)[0]
    assert "transition: clip-path 260ms linear" in played
    assert "requestAnimationFrame" not in page.PLAYBACK_PROGRESS_JS


def test_the_playback_clock_syncs_the_native_range_without_dispatching_input() -> None:
    """A live value keeps arrow-key steps from starting at the last click."""
    js = page.PLAYBACK_PROGRESS_JS
    assert ".sf-waveform-hit" in js
    assert "seek.value =" in js
    assert 'setAttribute("aria-valuetext"' in js or "setAttribute('aria-valuetext'" in js
    assert "dispatchEvent" not in js
    assert "--sf-waveform-progress" in js
    assert "--sf-progress" not in js


async def test_a_missing_waveform_draws_the_placeholder_and_still_seeks(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    async for user, workspace_page in _open_page(harness):
        await _import(harness, user, workspace_page, "Song.wav")
        _waveform_sidecar(harness).unlink()
        track_id = harness.service.snapshot().tracks[0].track_id
        user.find(marker=f"track-row-{track_id}").click()
        await settle_ui()

        strip = _only(user, "waveform")
        assert "is-placeholder" in strip.classes
        svg = _only(user, "waveform-svg")
        assert "<line" in svg.content
        assert "<path" not in svg.content

        player = _player(user)
        user.find(marker="transport-play").click()
        seeks: list[float] = []
        monkeypatch.setattr(player, "seek", seeks.append)
        user.find(marker="seek").trigger("input", 12.5)
        assert seeks == [12.5]


async def test_a_malformed_waveform_draws_the_placeholder_without_failing(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    async for user, workspace_page in _open_page(harness):
        await _import(harness, user, workspace_page, "Song.wav")
        sidecar = _waveform_sidecar(harness)
        sidecar.write_bytes(b" " * sidecar.stat().st_size)
        track_id = harness.service.snapshot().tracks[0].track_id
        user.find(marker=f"track-row-{track_id}").click()
        await settle_ui()

        assert "is-placeholder" in _only(user, "waveform").classes
        assert "<line" in _only(user, "waveform-svg").content

        player = _player(user)
        user.find(marker="transport-play").click()
        seeks: list[float] = []
        monkeypatch.setattr(player, "seek", seeks.append)
        user.find(marker="seek").trigger("input", 30.0)
        assert seeks == [30.0]


async def test_switching_versions_and_ab_swap_the_strip_and_reset_the_position(
    harness: Harness,
) -> None:
    async for user, workspace_page in _open_page(harness):
        (track_id,) = await _import(harness, user, workspace_page, "Song.wav")
        track = harness.service.snapshot().tracks[0]
        render_key = harness.add_render(track.source_id, semitones=2)
        await poll_page(user, workspace_page)
        user.find(marker=f"track-row-{track_id}").click()
        await user.should_see(marker=f"output-tab-{render_key}", retries=SEE_RETRIES)

        player = _player(user)
        assert "is-placeholder" not in _only(user, "waveform").classes
        original_peaks = _only(user, "waveform").props["data-peaks"]
        assert original_peaks

        user.find(marker="transport-play").click()
        user.find(marker="player").trigger("timeupdate", 42.0)
        assert _only(user, "elapsed").text == "0:42"

        user.find(marker=f"output-tab-{render_key}").click()
        await settle_ui()
        assert "is-placeholder" not in _only(user, "waveform").classes
        render_peaks = _only(user, "waveform").props["data-peaks"]
        assert render_peaks != original_peaks
        assert _only(user, "elapsed").text == "0:00"
        assert float(_only(user, "seek").props["value"]) == 0.0
        assert len(user.find(marker="player").elements) == 1
        assert _player(user) is player

        user.find(marker="ab-preview").click()
        await settle_ui()
        assert _only(user, "waveform").props["data-peaks"] == render_peaks
        user.find(marker="ab-original").click()
        await settle_ui()
        assert _only(user, "waveform").props["data-peaks"] == original_peaks
        assert len(user.find(marker="player").elements) == 1


async def test_each_stem_row_draws_its_own_waveform(harness: Harness) -> None:
    async for user, workspace_page in _open_page(harness):
        (track_id,) = await _import(harness, user, workspace_page, "Stems.wav")
        track = harness.service.snapshot().tracks[0]
        render_key = harness.add_stems_render(track.source_id, semitones=3)
        await poll_page(user, workspace_page)
        user.find(marker=f"track-row-{track_id}").click()
        await user.should_see(marker=f"output-tab-{render_key}", retries=SEE_RETRIES)

        user.find(marker=f"output-tab-{render_key}").click()
        await user.should_see(marker="output-play-vocals", retries=SEE_RETRIES)
        assert "is-placeholder" not in _only(user, "waveform").classes
        vocals_peaks = _only(user, "waveform").props["data-peaks"]

        user.find(marker="output-play-instrumental").click()
        await settle_ui()
        instrumental_peaks = _only(user, "waveform").props["data-peaks"]
        assert "is-placeholder" not in _only(user, "waveform").classes

        user.find(marker="output-play-vocals").click()
        await settle_ui()
        assert _only(user, "waveform").props["data-peaks"] == vocals_peaks

        user.find(marker="outputs-show-more").click()
        await settle_ui()
        user.find(marker="output-play-drums").click()
        await settle_ui()
        drums_peaks = _only(user, "waveform").props["data-peaks"]
        assert "is-placeholder" not in _only(user, "waveform").classes

        assert vocals_peaks != instrumental_peaks
        assert vocals_peaks != drums_peaks
        assert len(user.find(marker="player").elements) == 1


async def test_switching_a_separation_row_swaps_the_waveform_without_recreating_the_player(
    harness: Harness,
) -> None:
    async for user, workspace_page in _open_page(harness):
        (track_id,) = await _import(harness, user, workspace_page, "Song.wav")
        track = harness.service.snapshot().tracks[0]
        harness.add_separation(track)
        await poll_page(user, workspace_page)
        user.find(marker=f"track-row-{track_id}").click()
        await user.should_see(marker="output-play-vocals", retries=SEE_RETRIES)

        player = _player(user)
        original_peaks = _only(user, "waveform").props["data-peaks"]
        assert "is-placeholder" not in _only(user, "waveform").classes

        user.find(marker="output-play-vocals").click()
        await settle_ui()
        vocals_peaks = _only(user, "waveform").props["data-peaks"]
        assert "is-placeholder" not in _only(user, "waveform").classes
        assert vocals_peaks != original_peaks
        assert _player(user) is player
        assert len(user.find(marker="player").elements) == 1

        user.find(marker="output-play-original").click()
        await settle_ui()
        assert _only(user, "waveform").props["data-peaks"] == original_peaks
        assert _player(user) is player
        assert len(user.find(marker="player").elements) == 1


async def test_a_malformed_separation_waveform_only_placeholders_that_row(
    harness: Harness,
) -> None:
    async for user, workspace_page in _open_page(harness):
        (track_id,) = await _import(harness, user, workspace_page, "Song.wav")
        track = harness.service.snapshot().tracks[0]
        harness.add_separation(track)
        artifact = harness.artifacts.find_separation(track.source_id)
        assert artifact is not None
        sidecar = artifact.path_for(waveform_role("vocals"))
        assert sidecar is not None
        sidecar.write_bytes(b" " * sidecar.stat().st_size)
        await poll_page(user, workspace_page)
        user.find(marker=f"track-row-{track_id}").click()
        await user.should_see(marker="output-play-vocals", retries=SEE_RETRIES)
        player = _player(user)

        user.find(marker="output-play-vocals").click()
        await settle_ui()
        assert "is-placeholder" in _only(user, "waveform").classes
        assert harness.artifacts.find_separation(track.source_id) is not None

        user.find(marker="output-play-original").click()
        await settle_ui()
        assert "is-placeholder" not in _only(user, "waveform").classes
        assert _player(user) is player
        assert len(user.find(marker="player").elements) == 1


async def test_a_slowed_render_uses_its_rendered_length_for_transport_rows_and_seek(
    harness: Harness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async for user, workspace_page in _open_page(harness):
        (track_id,) = await _import(harness, user, workspace_page, "Song.wav")
        track = harness.service.snapshot().tracks[0]
        rendered_s = DURATION_S * 100 / 90
        render_key = harness.add_render(
            track.source_id,
            semitones=0,
            speed_percent=90,
            duration_s=rendered_s,
        )
        await poll_page(user, workspace_page)
        user.find(marker=f"track-row-{track_id}").click()
        await user.should_see(marker=f"output-tab-{render_key}", retries=SEE_RETRIES)
        assert _only(user, f"output-tab-{render_key}").text == "90%"

        user.find(marker=f"output-tab-{render_key}").click()
        await settle_ui()
        assert float(_only(user, "seek").props["max"]) == rendered_s
        assert _only(user, "transport-duration").text == "/ 3:28"
        assert _only(user, "output-duration-master").text == "3:28"

        target = harness.service.pitch_render_preview_target(track, render_key, "original")
        assert target is not None
        assert _only(user, "player").props["src"] == target.url

        user.find(marker="output-play-master").click()
        player = _only(user, "player")
        assert player.props["src"] == target.url
        seeks: list[float] = []
        monkeypatch.setattr(player, "seek", seeks.append)
        user.find(marker="seek").trigger("input", rendered_s)
        assert seeks == [rendered_s]


async def test_each_render_version_names_its_pair_in_its_tab_transport_and_badges(
    harness: Harness,
) -> None:
    async for user, workspace_page in _open_page(harness):
        (track_id,) = await _import(harness, user, workspace_page, "Song.wav")
        track = harness.service.snapshot().tracks[0]
        pitched = harness.add_render(track.source_id, semitones=3)
        pitched_slowed = harness.add_render(track.source_id, semitones=3, speed_percent=90)
        slowed = harness.add_render(track.source_id, semitones=0, speed_percent=90)
        await poll_page(user, workspace_page)
        user.find(marker=f"track-row-{track_id}").click()
        await user.should_see(marker=f"output-tab-{slowed}", retries=SEE_RETRIES)

        assert _only(user, "output-tab-original").text == "Original"
        assert _only(user, f"output-tab-{pitched}").text == "+3"
        assert _only(user, f"output-tab-{pitched_slowed}").text == "+3 · 90%"
        assert _only(user, f"output-tab-{slowed}").text == "90%"

        for key, tab, now, badges in (
            (pitched, "+3", "Master · +3", {"+3"}),
            (pitched_slowed, "+3 · 90%", "Master · +3 · 90%", {"+3", "90%"}),
            (slowed, "90%", "Master · 90%", {"90%"}),
        ):
            user.find(marker=f"output-tab-{key}").click()
            await settle_ui()
            assert _only(user, f"output-tab-{key}").text == tab
            assert _only(user, "now-playing").text == now
            assert _only(user, "output-label-master").text == "Master"
            assert {
                item.text for item in user.find(marker="output-badge-master").elements
            } == badges

        user.find(marker="output-tab-original").click()
        await settle_ui()
        assert _only(user, "now-playing").text == "Original"


async def test_the_playback_clock_updates_the_seek_bar_without_seeking(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A timeupdate moves the strip; only a user change moves the player."""
    async for user, workspace_page in _open_page(harness):
        await _import(harness, user, workspace_page, "Song.wav")
        user.find(marker="transport-play").click()

        player = _player(user)
        seeks: list[float] = []
        monkeypatch.setattr(player, "seek", seeks.append)

        user.find(marker="player").trigger("timeupdate", 42.0)
        assert _only(user, "elapsed").text == "0:42"
        assert float(_only(user, "seek").props["value"]) == 42.0
        assert seeks == []

        # A user seek reaches the player exactly once.
        user.find(marker="seek").trigger("input", 61.5)
        assert seeks == [61.5]


async def test_the_playback_poll_resolves_only_the_loaded_preview(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Reconciliation asks about the loaded key, not every Output row."""
    async for user, workspace_page in _open_page(harness):
        (track_id,) = await _import(harness, user, workspace_page, "Song.wav")
        user.find(marker="transport-play").click()
        await settle_ui()

        pitch_sets = Mock(return_value=())
        export_targets = Mock(return_value=())
        track_outputs = Mock()
        preview_available = Mock(return_value=True)
        monkeypatch.setattr(harness.service, "pitch_sets", pitch_sets)
        monkeypatch.setattr(harness.service, "export_targets", export_targets)
        monkeypatch.setattr(harness.service, "track_outputs", track_outputs)
        monkeypatch.setattr(harness.service, "preview_available", preview_available)
        await poll_page(user, workspace_page)

        preview_available.assert_called_once_with(track_id, "original")
        assert pitch_sets.call_count == 0
        assert export_targets.call_count == 0
        assert track_outputs.call_count == 0


async def test_a_non_row_source_drives_the_player_without_a_row_availability_check(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A future Mixer target owns the same player but has no Output row key."""
    async for user, workspace_page in _open_page(harness):
        (track_id,) = await _import(harness, user, workspace_page, "Mix.wav")
        source_id = harness.service.snapshot().tracks[0].source_id
        url = f"/media/sources/{source_id}/mix.flac"
        source = page.TransportSource.for_mixer(track_id, "temporary-mix", url)

        with user:
            workspace_page._start_source(source)

        player = _player(user)
        assert player.props["src"] == url
        assert len(user.find(marker="player").elements) == 1
        assert workspace_page._loaded_track_id == track_id
        assert workspace_page._is_playing is True

        with user:
            workspace_page._pause()
        assert workspace_page._is_playing is False

        preview_available = Mock(return_value=True)
        monkeypatch.setattr(harness.service, "preview_available", preview_available)
        await poll_page(user, workspace_page)
        assert preview_available.call_count == 0


async def test_the_playback_clock_is_throttled(harness: Harness) -> None:
    """The whole-second label needs one round trip per second, not four."""
    async for user, workspace_page in _open_page(harness):
        await _import(harness, user, workspace_page, "Song.wav")
        player = _player(user)
        listener = next(
            item for item in player._event_listeners.values() if item.type == "timeupdate"
        )
        assert listener.throttle == page.PLAYBACK_CLOCK_THROTTLE_S


async def test_output_row_controls_share_the_compact_icon_box(harness: Harness) -> None:
    """Play and export are 32 px compact icon controls, not Quasar's small buttons."""
    async for user, workspace_page in _open_page(harness):
        await _import(harness, user, workspace_page, "Song.wav")

        for marker in ("output-play-original", "output-export-original"):
            control = _only(user, marker)
            assert "sf-control" in control.classes
            assert "sf-control--icon" in control.classes
            assert "size" not in control.props
            assert control.enabled is True

        user.find(marker="output-play-original").click()
        await user.should_see(marker="output-play-original", content="pause", retries=SEE_RETRIES)
        assert "is-playing" in _only(user, "output-row-original").classes

        # An unavailable row keeps the same box and disables both controls.
        preview = harness.service.snapshot().tracks[0].source.preview_path
        assert preview is not None
        preview.unlink()
        await poll_page(user, workspace_page)
        await user.should_see(marker="preview-unavailable", retries=SEE_RETRIES)
        for marker in ("output-play-original", "output-export-original"):
            control = _only(user, marker)
            assert "sf-control" in control.classes
            assert "sf-control--icon" in control.classes
            assert control.enabled is False


async def test_detail_header_shows_duration_and_format(harness: Harness) -> None:
    async for user, workspace_page in _open_page(harness):
        await _import(harness, user, workspace_page, "Song.wav")

        meta = _only(user, "detail-meta")
        assert meta.text == "Local file · Song.wav · 3:07 · 44.1 kHz · stereo"


async def test_ab_swaps_original_and_newest_preview_in_one_player(harness: Harness) -> None:
    async for user, workspace_page in _open_page(harness):
        (track_id,) = await _import(harness, user, workspace_page, "Shifted.wav")

        # Without a render, B is disabled and names the set it would compare.
        assert _enabled(user, "ab-preview") is False
        assert _only(user, "ab-preview").text == "100% Render"
        assert _enabled(user, "ab-original") is True

        source_id = harness.service.snapshot().tracks[0].source_id
        render_key = harness.add_render(source_id, semitones=3)
        await poll_page(user, workspace_page)
        user.find(marker=f"track-row-{track_id}").click()
        await user.should_see(marker="ab-preview", content="+3", retries=SEE_RETRIES)

        player = _player(user)
        original = harness.service.preview_targets(track_id)[0].url
        preview = f"/media/renders/{render_key}/original_preview.mp3"
        assert _enabled(user, "ab-preview") is True
        assert _only(user, "ab-preview").text == "+3"

        user.find(marker="ab-preview").click()
        await user.should_see(marker="now-playing", content=_shifted_master(3), retries=SEE_RETRIES)
        assert player.props["src"] == preview
        assert len(user.find(marker="player").elements) == 1
        assert _only(user, "now-playing").text == _shifted_master(3)

        user.find(marker="ab-original").click()
        await user.should_see(marker="now-playing", content="Original", retries=SEE_RETRIES)
        assert player.props["src"] == original
        assert len(user.find(marker="player").elements) == 1


async def test_ab_plays_the_newest_100_speed_set_when_a_slowed_set_is_newer(
    harness: Harness,
) -> None:
    async for user, workspace_page in _open_page(harness):
        (track_id,) = await _import(harness, user, workspace_page, "Shifted.wav")

        source_id = harness.service.snapshot().tracks[0].source_id
        hundred = harness.add_render(
            source_id,
            semitones=3,
            created_at=datetime(2026, 1, 1, tzinfo=UTC),
        )
        slowed = harness.add_render(
            source_id,
            semitones=0,
            speed_percent=90,
            duration_s=200.0,
            created_at=datetime(2026, 1, 2, tzinfo=UTC),
        )
        await poll_page(user, workspace_page)
        user.find(marker=f"track-row-{track_id}").click()
        await user.should_see(marker="ab-preview", content="+3", retries=SEE_RETRIES)
        await user.should_not_see(marker="ab-reason")

        player = _player(user)
        expected = f"/media/renders/{hundred}/original_preview.mp3"
        assert _enabled(user, "ab-preview") is True
        assert _only(user, "ab-preview").text == "+3"

        user.find(marker="ab-preview").click()
        await user.should_see(marker="now-playing", content=_shifted_master(3), retries=SEE_RETRIES)
        assert player.props["src"] == expected

        # A slowed set may be active without becoming the B side or the label.
        user.find(marker=f"output-tab-{slowed}").click()
        await settle_ui()
        assert _only(user, "ab-preview").text == "+3"
        assert "is-active" not in _only(user, "ab-preview").classes
        user.find(marker="ab-preview").click()
        await user.should_see(marker="now-playing", content=_shifted_master(3), retries=SEE_RETRIES)
        assert player.props["src"] == expected

        # Original remains the 100% / 0 st reference.
        user.find(marker="ab-original").click()
        await user.should_see(marker="now-playing", content="Original", retries=SEE_RETRIES)
        assert player.props["src"] == harness.service.preview_targets(track_id)[0].url


async def test_ab_is_disabled_with_a_visible_reason_when_no_render_is_at_100_speed(
    harness: Harness,
) -> None:
    async for user, workspace_page in _open_page(harness):
        (track_id,) = await _import(harness, user, workspace_page, "Slowed.wav")

        source_id = harness.service.snapshot().tracks[0].source_id
        harness.add_render(source_id, semitones=0, speed_percent=90, duration_s=200.0)
        await poll_page(user, workspace_page)
        user.find(marker=f"track-row-{track_id}").click()
        await user.should_see(marker="ab-reason", retries=SEE_RETRIES)

        assert _enabled(user, "ab-preview") is False
        assert _only(user, "ab-preview").text == "100% Render"
        reason = _only(user, "ab-reason")
        assert reason.text == "A/B needs a Render set at 100% Speed."
        assert _only(user, "ab-preview").props["aria-describedby"] == reason.props["id"]


async def test_ab_without_any_render_has_no_speed_reason(harness: Harness) -> None:
    async for user, _workspace_page in _open_page(harness):
        await _import(harness, user, _workspace_page, "Plain.wav")

        assert _enabled(user, "ab-preview") is False
        await user.should_not_see(marker="ab-reason")


async def test_degraded_playback_still_shows_the_speed_reason(tmp_path: Path) -> None:
    report = preflight.PreflightReport(
        checks=(
            preflight.CheckResult(
                name=preflight.CHECK_PREVIEW,
                status=preflight.STATUS_DEGRADED,
                message="GStreamer is missing mpg123audiodec.",
                fatal=False,
            ),
        ),
        fail_on_degraded=False,
    )
    harness = Harness(
        root=tmp_path,
        media=FakeMedia(duration_s=DURATION_S),
        dialog=FakeDialog(),
        preflight_report=report,
    )
    harness.runner.start()
    try:
        async for user, workspace_page in _open_page(harness):
            (track_id,) = await _import(harness, user, workspace_page, "Quiet.wav")
            source_id = harness.service.snapshot().tracks[0].source_id
            harness.add_render(source_id, semitones=0, speed_percent=90, duration_s=200.0)
            await poll_page(user, workspace_page)
            user.find(marker=f"track-row-{track_id}").click()

            await user.should_see(marker="playback-banner", retries=SEE_RETRIES)
            await user.should_see(marker="ab-reason", retries=SEE_RETRIES)
            assert _enabled(user, "ab-preview") is False
            reason = _only(user, "ab-reason")
            assert reason.text == "A/B needs a Render set at 100% Speed."
            assert _only(user, "ab-preview").props["aria-describedby"] == reason.props["id"]
    finally:
        harness.runner.stop(timeout=10)


async def test_the_ab_shortcut_highlights_only_the_newest_100_speed_set(harness: Harness) -> None:
    """B is the newest 100% Speed set, not every shifted set."""
    async for user, workspace_page in _open_page(harness):
        (track_id,) = await _import(harness, user, workspace_page, "Shifted.wav")

        source_id = harness.service.snapshot().tracks[0].source_id
        older = harness.add_render(
            source_id,
            semitones=3,
            created_at=datetime(2026, 1, 1, tzinfo=UTC),
        )
        newer = harness.add_render(
            source_id,
            semitones=1,
            created_at=datetime(2026, 1, 2, tzinfo=UTC),
        )
        await poll_page(user, workspace_page)
        user.find(marker=f"track-row-{track_id}").click()
        await user.should_see(marker="ab-preview", content="+1", retries=SEE_RETRIES)

        # Original is active, so the B shortcut names +1 but is not highlighted.
        # This test is the one design-system contract for the is-active state;
        # flow tests prove selection through visible text and the player source.
        assert _only(user, "ab-preview").text == "+1"
        assert "is-active" not in _only(user, "ab-preview").classes

        # A non-newest set leaves the B shortcut labelled but inactive.
        user.find(marker=f"output-tab-{older}").click()
        await user.should_see(marker="now-playing", content=_shifted_master(3), retries=SEE_RETRIES)
        assert _only(user, "ab-preview").text == "+1"
        assert "is-active" not in _only(user, "ab-preview").classes
        assert "is-active" in _only(user, f"output-tab-{older}").classes

        # Only the newest 100% Speed set lights the shortcut.
        user.find(marker=f"output-tab-{newer}").click()
        await user.should_see(marker="now-playing", content=_shifted_master(1), retries=SEE_RETRIES)
        assert "is-active" in _only(user, "ab-preview").classes
        assert "is-active" in _only(user, f"output-tab-{newer}").classes


async def test_a_missing_preview_is_unavailable_instead_of_a_dead_url(harness: Harness) -> None:
    async for user, workspace_page in _open_page(harness):
        (track_id,) = await _import(harness, user, workspace_page, "Gone.wav")
        preview = harness.service.snapshot().tracks[0].source.preview_path
        assert preview is not None
        preview.unlink()

        user.find(marker=f"track-row-{track_id}").click()

        await user.should_see(marker="preview-unavailable", retries=SEE_RETRIES)
        # The row enters the unavailable state with a repair.
        assert _enabled(user, "output-play-original") is False
        assert _enabled(user, "output-export-original") is False
        await user.should_see(marker="output-repair-import", retries=SEE_RETRIES)
        assert _enabled(user, "transport-play") is False
        assert _enabled(user, f"track-play-{track_id}") is False


async def test_a_playback_failure_falls_back_to_the_original_version(
    harness: Harness,
) -> None:
    """The tab falls back to Original or the next existing set."""
    async for user, workspace_page in _open_page(harness):
        (track_id,) = await _import(harness, user, workspace_page, "Gone.wav")
        source_id = harness.service.snapshot().tracks[0].source_id
        render_key = harness.add_render(source_id, semitones=3)
        user.find(marker=f"track-row-{track_id}").click()
        await user.should_see(marker=f"output-tab-{render_key}", retries=SEE_RETRIES)

        user.find(marker=f"output-tab-{render_key}").click()
        await user.should_see(marker="output-play-master", retries=SEE_RETRIES)
        user.find(marker="output-play-master").click()
        original_url = harness.service.preview_targets(track_id)[0].url
        render_url = f"/media/renders/{render_key}/original_preview.mp3"
        assert _player(user).props["src"] == render_url

        user.find(marker="player").trigger("error")

        # The failed render stays available behind a repair, but the view and
        # the single player now point at the working Original set.
        await user.should_see(marker="now-playing", content="Original", retries=SEE_RETRIES)
        assert _player(user).props["src"] == original_url
        assert _only(user, "now-playing").text == "Original"


async def test_degraded_preview_keeps_a_banner_and_disables_only_transport(
    tmp_path: Path,
) -> None:
    report = preflight.PreflightReport(
        checks=(
            preflight.CheckResult(
                name=preflight.CHECK_PREVIEW,
                status=preflight.STATUS_DEGRADED,
                message="GStreamer is missing mpg123audiodec.",
                fatal=False,
            ),
        ),
        fail_on_degraded=False,
    )
    harness = Harness(
        root=tmp_path,
        media=FakeMedia(duration_s=DURATION_S),
        dialog=FakeDialog(),
        preflight_report=report,
    )
    harness.runner.start()
    try:
        async for user, workspace_page in _open_page(harness):
            (track_id,) = await _import(harness, user, workspace_page, "Quiet.wav")

            await user.should_see(marker="playback-banner", retries=SEE_RETRIES)
            await user.should_see("Playback isn't available on this system.", retries=SEE_RETRIES)
            await user.should_see("Separation, pitch, and export still work.", retries=SEE_RETRIES)

            assert _enabled(user, "transport-play") is False
            assert _enabled(user, "seek") is False
            assert _enabled(user, "ab-original") is False
            assert _enabled(user, "ab-preview") is False
            assert _enabled(user, f"track-play-{track_id}") is False
            assert _enabled(user, "output-play-original") is False

            # Other capabilities stay usable. The Pitch card is
            # usable even though its Render action is disabled at 0 by design;
            # Separation shows its inline model gate because no weights are
            # installed in this harness.
            assert _enabled(user, "add-audio") is True
            assert _enabled(user, "model-download") is True
            assert _only(user, "pitch-semitones").text == "0"
            assert _enabled(user, "pitch-up") is True
            assert _enabled(user, "pitch-render") is False
            user.find(marker="pitch-up").click()
            await user.should_see(marker="pitch-semitones", content="+1", retries=SEE_RETRIES)
            assert _only(user, "pitch-semitones").text == "+1"
            assert _enabled(user, "pitch-render") is True
            assert _enabled(user, "export-action") is True
    finally:
        harness.runner.stop(timeout=10)


async def test_playback_stays_enabled_while_second_job_actions_disable(
    harness: Harness,
) -> None:
    """A/B and playback stay enabled while a Job runs."""
    async for user, workspace_page in _open_page(harness):
        (track_id,) = await _import(harness, user, workspace_page, "Playing.wav")
        source_id = harness.service.snapshot().tracks[0].source_id
        render_key = harness.add_render(source_id, semitones=2)
        user.find(marker=f"track-row-{track_id}").click()
        await user.should_see(marker="ab-preview", content="+2", retries=SEE_RETRIES)
        assert _enabled(user, "transport-play") is True
        # Ask for a semitone with no cached set so a Render action exists.
        for _ in range(4):
            user.find(marker="pitch-up").click()
        await user.should_see(marker="pitch-semitones", content="+4", retries=SEE_RETRIES)
        assert _enabled(user, "pitch-render") is True

        gate = harness.media.block_decoding()
        harness.dialog._selections = [(str(harness.source_file("Later.wav")),)]
        user.find(marker="add-audio").click()
        assert await asyncio.to_thread(harness.media.decode_started.wait, 5)
        await poll_page(user, workspace_page)
        await user.should_see(marker="job-bar", retries=SEE_RETRIES)

        # Playback and A/B remain live during the import Job.
        assert _enabled(user, "transport-play") is True
        assert _enabled(user, "seek") is True
        assert _enabled(user, "ab-original") is True
        assert _enabled(user, "ab-preview") is True
        assert _enabled(user, f"track-play-{track_id}") is True
        assert _enabled(user, "output-play-original") is True

        player = _player(user)
        original = harness.service.preview_targets(track_id)[0].url
        preview = f"/media/renders/{render_key}/original_preview.mp3"
        user.find(marker="ab-preview").click()
        await user.should_see(marker="now-playing", content=_shifted_master(2), retries=SEE_RETRIES)
        assert player.props["src"] == preview
        user.find(marker="ab-original").click()
        await user.should_see(marker="now-playing", content="Original", retries=SEE_RETRIES)
        assert player.props["src"] == original
        user.find(marker="transport-play").click()
        assert len(user.find(marker="player").elements) == 1

        # Only actions that would submit a second Job are disabled.
        assert _enabled(user, "add-audio") is False
        assert _enabled(user, "model-download") is False
        assert _enabled(user, "pitch-render") is False
        assert _enabled(user, "export-action") is False

        gate.set()
        await finish_jobs(harness, user, workspace_page, expected_jobs=2)
        assert _enabled(user, "add-audio") is True
        await user.should_see("Later", retries=SEE_RETRIES)


async def test_resource_warnings_are_a_dismissible_banner_and_never_block(
    tmp_path: Path,
) -> None:
    report = preflight.PreflightReport(
        checks=(
            preflight.CheckResult(
                name=preflight.CHECK_RESOURCES,
                status=preflight.STATUS_WARN,
                message=(
                    "This computer has 4.0 GB of RAM. Separation needs about 3 GB free; "
                    "long tracks may be slow."
                ),
                fatal=False,
            ),
        ),
        fail_on_degraded=False,
    )
    harness = Harness(
        root=tmp_path,
        media=FakeMedia(duration_s=DURATION_S),
        dialog=FakeDialog(),
        preflight_report=report,
    )
    harness.runner.start()
    try:
        async for user, workspace_page in _open_page(harness):
            await user.should_see(marker="resource-banner", retries=SEE_RETRIES)
            await user.should_see("This computer has 4.0 GB of RAM.", retries=SEE_RETRIES)
            assert _enabled(user, "add-audio") is True

            user.find(marker="resource-dismiss").click()
            await user.should_not_see(marker="resource-banner")

            (track_id,) = await _import(harness, user, workspace_page, "Still.wav")
            assert track_id
            assert _enabled(user, "add-audio") is True
    finally:
        harness.runner.stop(timeout=10)


async def test_at_most_two_banners_stack_with_degraded_first(tmp_path: Path) -> None:
    report = preflight.PreflightReport(
        checks=(
            preflight.CheckResult(
                name=preflight.CHECK_PREVIEW,
                status=preflight.STATUS_DEGRADED,
                message="GStreamer is missing mpg123audiodec.",
                fatal=False,
            ),
            preflight.CheckResult(
                name=preflight.CHECK_RESOURCES,
                status=preflight.STATUS_WARN,
                message="This computer has 4.0 GB of RAM.",
                fatal=False,
            ),
        ),
        fail_on_degraded=False,
    )
    harness = Harness(
        root=tmp_path,
        media=FakeMedia(duration_s=DURATION_S),
        dialog=FakeDialog(),
        preflight_report=report,
    )
    harness.context.show_recovery = True
    harness.runner.start()
    try:
        async for user, _workspace_page in _open_page(harness):
            await user.should_see(marker="playback-banner", retries=SEE_RETRIES)
            await user.should_see(marker="resource-banner", retries=SEE_RETRIES)
            await user.should_not_see(marker="recovery-banner")
    finally:
        harness.runner.stop(timeout=10)


async def test_deleting_the_playing_preview_stops_and_reports_unavailable(
    harness: Harness,
) -> None:
    async for user, workspace_page in _open_page(harness):
        (track_id,) = await _import(harness, user, workspace_page, "Gone.wav")
        user.find(marker=f"track-play-{track_id}").click()
        assert _player(user).props["src"] != ""

        preview = harness.service.snapshot().tracks[0].source.preview_path
        assert preview is not None
        preview.unlink()
        await poll_page(user, workspace_page)

        await user.should_see(
            marker="now-playing", content="Preview unavailable", retries=SEE_RETRIES
        )
        assert _only(user, "now-playing").text == "Preview unavailable"
        assert _enabled(user, "transport-play") is False
        assert _enabled(user, f"track-play-{track_id}") is False
        await user.should_see(marker="preview-unavailable", retries=SEE_RETRIES)
        assert len(user.find(marker="player").elements) == 1


async def test_deleting_the_playing_render_preview_falls_back_to_the_original(
    harness: Harness,
) -> None:
    async for user, workspace_page in _open_page(harness):
        (track_id,) = await _import(harness, user, workspace_page, "Gone.wav")
        source_id = harness.service.snapshot().tracks[0].source_id
        render_key = harness.add_render(source_id, semitones=3)
        await poll_page(user, workspace_page)
        user.find(marker=f"track-row-{track_id}").click()
        await user.should_see(marker=f"output-tab-{render_key}", retries=SEE_RETRIES)

        user.find(marker=f"output-tab-{render_key}").click()
        await user.should_see(marker="output-play-master", retries=SEE_RETRIES)
        user.find(marker="output-play-master").click()
        assert _player(user).props["src"] == f"/media/renders/{render_key}/original_preview.mp3"

        artifact = harness.artifacts.find_render(render_key)
        assert artifact is not None
        path = artifact.path_for("original_preview")
        assert path is not None
        path.unlink()
        await poll_page(user, workspace_page)

        await user.should_see(marker="now-playing", content="Original", retries=SEE_RETRIES)
        assert _player(user).props["src"] == harness.service.preview_targets(track_id)[0].url


async def test_deleting_a_playing_stems_render_member_falls_back_to_the_original(
    harness: Harness,
) -> None:
    async for user, workspace_page in _open_page(harness):
        (track_id,) = await _import(harness, user, workspace_page, "Stems.wav")
        source_id = harness.service.snapshot().tracks[0].source_id
        render_key = harness.add_stems_render(source_id, semitones=3)
        await poll_page(user, workspace_page)
        user.find(marker=f"track-row-{track_id}").click()
        await user.should_see(marker=f"output-tab-{render_key}", retries=SEE_RETRIES)

        user.find(marker=f"output-tab-{render_key}").click()
        await user.should_see(marker="output-play-vocals", retries=SEE_RETRIES)
        user.find(marker="output-play-vocals").click()
        assert _player(user).props["src"] == f"/media/renders/{render_key}/vocals_preview.mp3"

        artifact = harness.artifacts.find_render(render_key)
        assert artifact is not None
        path = artifact.path_for("vocals_preview")
        assert path is not None
        path.unlink()
        await poll_page(user, workspace_page)

        await user.should_see(marker="now-playing", content="Original", retries=SEE_RETRIES)
        assert _player(user).props["src"] == harness.service.preview_targets(track_id)[0].url


async def test_deleting_a_playing_separation_preview_falls_back_to_the_original(
    harness: Harness,
) -> None:
    async for user, workspace_page in _open_page(harness):
        (track_id,) = await _import(harness, user, workspace_page, "Stems.wav")
        track = harness.service.snapshot().tracks[0]
        harness.add_separation(track)
        user.find(marker=f"track-row-{track_id}").click()
        await user.should_see(marker="output-play-vocals", retries=SEE_RETRIES)

        user.find(marker="output-play-vocals").click()
        assert (
            _player(user).props["src"]
            == f"/media/sources/{track.source_id}/stems/vocals_preview.mp3"
        )

        artifact = harness.artifacts.find_separation(track.source_id)
        assert artifact is not None
        path = artifact.path_for("vocals_preview")
        assert path is not None
        path.unlink()
        await poll_page(user, workspace_page)

        await user.should_see(marker="now-playing", content="Original", retries=SEE_RETRIES)
        assert _player(user).props["src"] == harness.service.preview_targets(track_id)[0].url


async def test_the_gain_badge_is_shown_only_when_the_set_was_attenuated(
    tmp_path: Path,
) -> None:
    harness = Harness(
        root=tmp_path,
        media=FakeMedia(duration_s=DURATION_S, peak_dbfs=1.0),
        dialog=FakeDialog(),
    )
    harness.runner.start()
    try:
        async for user, workspace_page in _open_page(harness):
            await _import(harness, user, workspace_page, "Loud.wav")

            await user.should_see(marker="level-adjusted", retries=SEE_RETRIES)
            badge = _only(user, "level-adjusted")
            assert badge.text == "level adjusted \u22122.0 dB"
    finally:
        harness.runner.stop(timeout=10)


async def test_ab_switches_between_previews_that_carry_their_own_gain(
    harness: Harness,
) -> None:
    async for user, workspace_page in _open_page(harness):
        (track_id,) = await _import(harness, user, workspace_page, "Level.wav")

        source_id = harness.service.snapshot().tracks[0].source_id
        render_key = harness.add_render(source_id, semitones=3, gain_db=-5.0)
        await poll_page(user, workspace_page)
        user.find(marker=f"track-row-{track_id}").click()
        await user.should_see(marker="ab-preview", content="+3", retries=SEE_RETRIES)

        # Each preview MP3 is encoded with its set's presentation gain, so A/B
        # switches sources and the visible badge names the set's attenuation.
        user.find(marker="ab-preview").click()
        await user.should_see(marker="now-playing", content=_shifted_master(3), retries=SEE_RETRIES)
        assert _player(user).props["src"] == f"/media/renders/{render_key}/original_preview.mp3"
        assert _only(user, "output-level-adjusted").text == "level adjusted \u22125.0 dB"

        user.find(marker="ab-original").click()
        await user.should_see(marker="output-row-original", retries=SEE_RETRIES)
        assert _player(user).props["src"] == harness.service.preview_targets(track_id)[0].url
        assert _only(user, "now-playing").text == "Original"
        await user.should_not_see(marker="output-level-adjusted")
