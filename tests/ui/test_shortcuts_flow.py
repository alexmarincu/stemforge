"""Headless tests for the page-level shortcut dispatcher.

The browser listener cannot be exercised by NiceGUI's headless simulation, so
these tests send the page the same dispatch payloads the listener produces:
play/pause, seek deltas from the media clock, and the two A/B sides. The
listener's own key claiming, focus ownership, and repeat handling are covered by
the table tests and the manual verification record.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from media_fake import FakeMedia
from nicegui.testing.user_simulation import user_simulation

from stemforge.application import ServiceEngines, WorkspaceService
from stemforge.artifacts import ArtifactStore
from stemforge.jobs.runner import JobRunner
from stemforge.platform import preflight
from stemforge.platform.paths import AppPaths
from stemforge.settings import SettingsStore
from stemforge.ui import page
from stemforge.ui.shortcuts import (
    AB_ORIGINAL,
    AB_RENDER,
    PLAY_PAUSE,
    SEEK,
    SEEK_FINE,
    ShortcutDispatch,
)

pytestmark = pytest.mark.ui

DURATION_S = 187.0


class FakeDialog:
    async def choose_audio_files(self) -> tuple[Path, ...]:
        return ()


@dataclass
class Harness:
    root: Path
    media: FakeMedia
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
            dialogs=FakeDialog(),
            preflight=self.preflight_report,
        )

    def add_render(
        self,
        source_id: str,
        *,
        semitones: int = 3,
        speed_percent: int = 100,
        duration_s: float | None = None,
    ) -> str:
        key = f"shortcut-render-{source_id[:8]}-{semitones}"
        if speed_percent != 100:
            key += f"-s{speed_percent}"
        staging = self.artifacts.stage("shortcut-ui-test")
        payload = b"render preview bytes"
        (staging / "original_preview.mp3").write_bytes(payload)
        manifest = {
            "schema_version": 2,
            "kind": "render",
            "render_key": key,
            "source_id": source_id,
            "created_at": datetime.now(UTC).isoformat(),
            "semitones": semitones,
            "speed_percent": speed_percent,
            "duration_s": duration_s,
            "scope": "original",
            "gain_db": 0.0,
            "files": [
                {
                    "path": "original_preview.mp3",
                    "role": "original_preview",
                    "size": len(payload),
                    "sha256": hashlib.sha256(payload).hexdigest(),
                }
            ],
        }
        self.artifacts.commit_render(staging, key, manifest)
        return key


@pytest.fixture
def harness(tmp_path: Path) -> Iterator[Harness]:
    item = Harness(root=tmp_path, media=FakeMedia(duration_s=DURATION_S))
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


async def _import(harness: Harness, user, workspace_page: page.WorkspacePage) -> str:
    path = harness.root / "Song.wav"
    path.write_bytes(b"fake source bytes for Song.wav")
    with user:
        workspace_page._submit_paths([path])
    for _ in range(300):
        if harness.runner.jobs():
            break
        await asyncio.sleep(0.01)
    assert await asyncio.to_thread(harness.runner.wait_idle, 10) is True
    with user:
        workspace_page.poll()
    await user.should_see(marker="track-detail")
    return harness.service.snapshot().tracks[0].track_id


def _only(user, marker: str):
    elements = list(user.find(marker=marker).elements)
    assert len(elements) == 1, f"expected exactly one {marker}, found {len(elements)}"
    return elements[0]


def _player(user):
    return _only(user, "player")


def _dispatch(user, workspace_page: page.WorkspacePage, action: str, **fields: object) -> None:
    with user:
        workspace_page._dispatch_shortcut(
            ShortcutDispatch(action=action, **fields)  # type: ignore[arg-type]
        )


def _section_in(user) -> str:
    return str(_only(user, "section-in").props.get("value", ""))


async def _set_section(user, text: str = "10") -> None:
    user.find(marker="section-in").trigger("change", text)
    await asyncio.sleep(0)


async def test_space_toggles_the_one_transport_and_keeps_its_position(
    harness: Harness,
) -> None:
    async for user, workspace_page in _open_page(harness):
        track_id = await _import(harness, user, workspace_page)
        player = _player(user)
        expected = harness.service.preview_targets(track_id)[0].url

        _dispatch(user, workspace_page, PLAY_PAUSE)

        assert player.props["src"] == expected
        assert workspace_page._is_playing is True
        assert len(user.find(marker="player").elements) == 1

        user.find(marker="player").trigger("timeupdate", 42.0)
        assert workspace_page._position_s == 42.0

        _dispatch(user, workspace_page, PLAY_PAUSE)

        assert workspace_page._is_playing is False
        assert workspace_page._position_s == 42.0
        assert _player(user).props["src"] == expected
        assert len(user.find(marker="player").elements) == 1

        _dispatch(user, workspace_page, PLAY_PAUSE)

        assert workspace_page._is_playing is True
        assert len(user.find(marker="player").elements) == 1


async def test_seek_uses_the_supplied_media_clock_and_clamps_to_the_duration(
    harness: Harness,
) -> None:
    async for user, workspace_page in _open_page(harness):
        await _import(harness, user, workspace_page)

        _dispatch(user, workspace_page, SEEK, position_s=42.0, delta_s=5.0)

        assert workspace_page._position_s == 47.0
        assert float(_only(user, "seek").props["value"]) == 47.0
        assert _only(user, "elapsed").text == "0:47"
        assert workspace_page._is_playing is False

        _dispatch(user, workspace_page, SEEK, position_s=185.0, delta_s=5.0)

        assert workspace_page._position_s == DURATION_S

        _dispatch(user, workspace_page, SEEK_FINE, position_s=2.0, delta_s=-1.0)
        assert workspace_page._position_s == 1.0

        _dispatch(user, workspace_page, SEEK, position_s=0.5, delta_s=-5.0)
        assert workspace_page._position_s == 0.0


async def test_seek_does_not_pause_playback(harness: Harness) -> None:
    async for user, workspace_page in _open_page(harness):
        await _import(harness, user, workspace_page)
        _dispatch(user, workspace_page, PLAY_PAUSE)
        source = _player(user).props["src"]
        user.find(marker="player").trigger("timeupdate", 10.0)

        _dispatch(user, workspace_page, SEEK, position_s=10.0, delta_s=5.0)

        assert workspace_page._is_playing is True
        assert workspace_page._position_s == 15.0
        assert _player(user).props["src"] == source


async def test_the_active_ab_side_and_a_missing_100_speed_render_are_no_ops(
    harness: Harness,
) -> None:
    async for user, workspace_page in _open_page(harness):
        track_id = await _import(harness, user, workspace_page)
        await _set_section(user)
        assert _section_in(user) == "0:10.000"

        _dispatch(user, workspace_page, AB_ORIGINAL)
        await asyncio.sleep(0)

        assert workspace_page._active_key[track_id] == "original"
        assert _section_in(user) == "0:10.000"

        _dispatch(user, workspace_page, AB_RENDER)
        await asyncio.sleep(0)

        assert workspace_page._active_key[track_id] == "original"
        assert _section_in(user) == "0:10.000"


async def test_b_switches_to_the_newest_100_speed_render_and_clears_the_section(
    harness: Harness,
) -> None:
    async for user, workspace_page in _open_page(harness):
        track_id = await _import(harness, user, workspace_page)
        source_id = harness.service.snapshot().tracks[0].source_id
        render_key = harness.add_render(source_id, semitones=3)
        with user:
            workspace_page.poll()
        user.find(marker=f"track-row-{track_id}").click()
        await asyncio.sleep(0)
        await _set_section(user)

        _dispatch(user, workspace_page, AB_RENDER)
        await asyncio.sleep(0)

        assert workspace_page._active_key[track_id] == render_key
        assert _player(user).props["src"] == f"/media/renders/{render_key}/original_preview.mp3"
        assert _section_in(user) == ""
        assert track_id not in workspace_page._mixer_on

        await _set_section(user, "12")
        _dispatch(user, workspace_page, AB_RENDER)
        await asyncio.sleep(0)

        assert workspace_page._active_key[track_id] == render_key
        assert _section_in(user) == "0:12.000"

        _dispatch(user, workspace_page, AB_ORIGINAL)
        await asyncio.sleep(0)

        assert workspace_page._active_key[track_id] == "original"
        assert _section_in(user) == ""


async def test_b_is_a_no_op_when_only_a_slowed_render_exists(harness: Harness) -> None:
    async for user, workspace_page in _open_page(harness):
        track_id = await _import(harness, user, workspace_page)
        source_id = harness.service.snapshot().tracks[0].source_id
        slowed = harness.add_render(source_id, speed_percent=90, duration_s=200.0)
        with user:
            workspace_page.poll()
        user.find(marker=f"track-row-{track_id}").click()
        await asyncio.sleep(0)
        user.find(marker=f"output-tab-{slowed}").click()
        await asyncio.sleep(0)
        await _set_section(user)

        _dispatch(user, workspace_page, AB_RENDER)
        await asyncio.sleep(0)

        assert workspace_page._active_key[track_id] == slowed
        assert _section_in(user) == "0:10.000"


async def test_degraded_playback_makes_the_transport_shortcuts_no_ops(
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
        preflight_report=report,
    )
    harness.runner.start()
    try:
        async for user, workspace_page in _open_page(harness):
            track_id = await _import(harness, user, workspace_page)
            source_id = harness.service.snapshot().tracks[0].source_id
            harness.add_render(source_id, semitones=3)
            with user:
                workspace_page.poll()
            user.find(marker=f"track-row-{track_id}").click()
            await asyncio.sleep(0)

            _dispatch(user, workspace_page, PLAY_PAUSE)
            _dispatch(user, workspace_page, SEEK, position_s=10.0, delta_s=5.0)
            _dispatch(user, workspace_page, AB_RENDER)

            assert _player(user).props["src"] == ""
            assert workspace_page._is_playing is False
            assert workspace_page._active_key[track_id] == "original"
    finally:
        harness.runner.stop(timeout=10)


async def test_no_track_makes_every_transport_shortcut_a_no_op(harness: Harness) -> None:
    async for user, workspace_page in _open_page(harness):
        _dispatch(user, workspace_page, PLAY_PAUSE)
        _dispatch(user, workspace_page, SEEK, position_s=10.0, delta_s=5.0)
        _dispatch(user, workspace_page, AB_ORIGINAL)

        assert _player(user).props["src"] == ""
        assert workspace_page._is_playing is False


async def test_the_off_switch_disables_dispatch_and_hints_without_a_reload(
    harness: Harness,
) -> None:
    async for user, workspace_page in _open_page(harness):
        track_id = await _import(harness, user, workspace_page)
        await _set_section(user)

        with user:
            harness.service.set_keyboard_shortcuts_enabled(False)
            workspace_page._on_shortcuts_toggle()
        await asyncio.sleep(0)

        assert _only(user, "shortcut-state").props["data-enabled"] == "false"
        assert "aria-keyshortcuts" not in _only(user, "transport-play").props
        assert "aria-keyshortcuts" not in _only(user, "seek").props
        assert "aria-keyshortcuts" not in _only(user, "ab-original").props

        _dispatch(user, workspace_page, PLAY_PAUSE)
        _dispatch(user, workspace_page, AB_ORIGINAL)

        assert _player(user).props["src"] == ""
        assert workspace_page._active_key[track_id] == "original"
        assert _section_in(user) == "0:10.000"

        with user:
            harness.service.set_keyboard_shortcuts_enabled(True)
            workspace_page._on_shortcuts_toggle()
        await asyncio.sleep(0)

        assert _only(user, "shortcut-state").props["data-enabled"] == "true"
        _dispatch(user, workspace_page, PLAY_PAUSE)
        assert _player(user).props["src"] != ""


async def test_the_transport_play_seek_and_ab_controls_carry_the_key_hints(
    harness: Harness,
) -> None:
    async for user, workspace_page in _open_page(harness):
        track_id = await _import(harness, user, workspace_page)
        source_id = harness.service.snapshot().tracks[0].source_id
        harness.add_render(source_id, semitones=3)
        with user:
            workspace_page.poll()
        user.find(marker=f"track-row-{track_id}").click()
        await asyncio.sleep(0)

        assert _only(user, "transport-play").props["aria-keyshortcuts"] == "Space"
        assert (
            _only(user, "seek").props["aria-keyshortcuts"]
            == "ArrowLeft ArrowRight Shift+ArrowLeft Shift+ArrowRight"
        )
        assert _only(user, "ab-original").props["aria-keyshortcuts"] == "A"
        assert _only(user, "ab-preview").props["aria-keyshortcuts"] == "B"


async def test_a_running_job_does_not_disable_playback_shortcuts(harness: Harness) -> None:
    async for user, workspace_page in _open_page(harness):
        await _import(harness, user, workspace_page)
        gate = harness.media.block_decoding()
        try:
            later = harness.root / "Later.wav"
            later.write_bytes(b"fake later source")
            job_id = harness.service.import_local(later)
            with user:
                workspace_page._watch_job(job_id)
            assert await asyncio.to_thread(harness.media.decode_started.wait, 5)
            with user:
                workspace_page.poll()
            await user.should_see(marker="job-bar")

            _dispatch(user, workspace_page, PLAY_PAUSE)

            assert _player(user).props["src"] != ""
            assert workspace_page._is_playing is True
        finally:
            gate.set()
            assert await asyncio.to_thread(harness.runner.wait_idle, 10) is True


async def test_the_signal_accepts_the_listener_payload_and_ignores_a_bad_one(
    harness: Harness,
) -> None:
    async for user, workspace_page in _open_page(harness):
        await _import(harness, user, workspace_page)

        with user:
            workspace_page._on_shortcut_signal(SimpleNamespace(args="not json"))
            assert workspace_page._is_playing is False
            workspace_page._on_shortcut_signal(
                SimpleNamespace(args=json.dumps({"action": PLAY_PAUSE}))
            )

        assert workspace_page._is_playing is True
