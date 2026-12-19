"""Headless tests for the page-level shortcut dispatcher.

The browser listener cannot be exercised by NiceGUI's headless simulation, so
these tests send the page the same dispatch payloads the listener produces:
play/pause, seek deltas from the media clock, the two A/B sides, and the Output
digits. The listener's own key claiming, focus ownership, and repeat handling
are covered by the table tests and the manual verification record.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import time
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from media_fake import FakeMedia
from nicegui import ui
from nicegui.testing.user_simulation import user_simulation

from stemforge import i18n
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
    CLOSE_SHORTCUTS,
    MUTE,
    PLAY_OUTPUT,
    PLAY_PAUSE,
    SEEK,
    SEEK_FINE,
    SHORTCUTS,
    SHOW_SHORTCUTS,
    SOLO,
    ShortcutDispatch,
    ShortcutGroup,
    display_caps,
)

pytestmark = pytest.mark.ui

DURATION_S = 187.0


def _entry(name: str, role: str, data: bytes) -> Mapping[str, object]:
    return {
        "path": name,
        "role": role,
        "size": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
    }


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

    def add_separation(
        self,
        *,
        source_id: str,
        stems: Sequence[str] = ("vocals", "drums", "bass", "other"),
        version: str = "v1",
    ) -> None:
        """Commit real role masters and previews for one Separation."""
        staging = self.artifacts.stage(f"shortcut-separation-{source_id}-{version}")
        files: list[Mapping[str, object]] = []
        for role in (*stems, "instrumental"):
            data = f"{source_id}-{version}-{role}-master".encode()
            (staging / f"{role}.wav").write_bytes(data)
            files.append(_entry(f"{role}.wav", role, data))
            preview = f"{source_id}-{version}-{role}-preview".encode()
            (staging / f"{role}_preview.mp3").write_bytes(preview)
            files.append(_entry(f"{role}_preview.mp3", f"{role}_preview", preview))
        self.artifacts.commit_separation(
            staging,
            source_id,
            {
                "schema_version": 1,
                "kind": "separation",
                "source_id": source_id,
                "stems": list(stems),
                "files": files,
            },
        )

    def add_stems_render(
        self,
        *,
        source_id: str,
        key: str = "shortcut-render-stems",
        stems: Sequence[str] = ("vocals", "drums", "bass", "other"),
    ) -> str:
        staging = self.artifacts.stage(f"shortcut-{source_id}-{key}")
        files: list[Mapping[str, object]] = []
        for role in (*stems, "instrumental"):
            data = f"{source_id}-{key}-{role}-master".encode()
            (staging / f"{role}.wav").write_bytes(data)
            files.append(_entry(f"{role}.wav", role, data))
            preview = f"{source_id}-{key}-{role}-preview".encode()
            (staging / f"{role}_preview.mp3").write_bytes(preview)
            files.append(_entry(f"{role}_preview.mp3", f"{role}_preview", preview))
        self.artifacts.commit_render(
            staging,
            key,
            {
                "schema_version": 2,
                "kind": "render",
                "render_key": key,
                "source_id": source_id,
                "scope": "stems",
                "semitones": 3,
                "speed_percent": 100,
                "gain_db": 0.0,
                "files": files,
                "inputs": [
                    {
                        "role": role,
                        "artifact": f"stems/{role}.wav",
                        "sha256": hashlib.sha256(
                            f"{source_id}-v1-{role}-master".encode()
                        ).hexdigest(),
                    }
                    for role in stems
                ],
            },
        )
        return key

    def drop_output_files(self, key: str, role: str) -> None:
        """Leave a Stem advertised by the render manifest without its files."""
        artifact = self.artifacts.find_render(key)
        assert artifact is not None
        payload = json.loads(artifact.manifest_path.read_text(encoding="utf-8"))
        payload["files"] = [
            entry
            for entry in payload["files"]
            if not (
                isinstance(entry, Mapping)
                and entry.get("role") in (role, f"{role}_preview")
                and entry.get("path") in (f"{role}.wav", f"{role}_preview.mp3")
            )
        ]
        artifact.manifest_path.write_text(json.dumps(payload), encoding="utf-8")

    def drop_master_preview(self, key: str) -> None:
        """Keep a master Render valid while removing its only preview."""
        artifact = self.artifacts.find_render(key, require_files=False)
        assert artifact is not None
        data = b"render master bytes"
        (artifact.directory / "master.wav").write_bytes(data)
        payload = json.loads(artifact.manifest_path.read_text(encoding="utf-8"))
        payload["files"].append(
            {
                "path": "master.wav",
                "role": "original",
                "size": len(data),
                "sha256": hashlib.sha256(data).hexdigest(),
            }
        )
        artifact.manifest_path.write_text(json.dumps(payload), encoding="utf-8")
        self.drop_output_files(key, "original")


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


async def _set_section_out(user, text: str) -> None:
    user.find(marker="section-out").trigger("change", text)
    await asyncio.sleep(0)


async def _poll(user, workspace_page: page.WorkspacePage) -> None:
    with user:
        workspace_page.poll()
    await asyncio.sleep(0)


async def _refresh(user, track_id: str) -> None:
    user.find(marker=f"track-row-{track_id}").click()
    await asyncio.sleep(0)


def _classes(user, marker: str) -> str:
    return str(_only(user, marker).classes)


async def _wait_mix(harness: Harness, track_id: str, timeout: float = 5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        target = harness.service.mix_preview_target(track_id)
        if target.status != "rendering":
            return target
        await asyncio.sleep(0.01)
    raise AssertionError("the Mixer render did not settle")


async def _wait_new_mix(harness: Harness, track_id: str, previous_key: str, timeout: float = 5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        target = harness.service.mix_preview_target(track_id)
        if target.status not in ("idle", "rendering") and target.key != previous_key:
            return target
        await asyncio.sleep(0.01)
    raise AssertionError("the Mixer re-render did not settle with a new target")


def _visible_rows(workspace_page: page.WorkspacePage) -> list[str]:
    track = workspace_page._selected_track()
    assert track is not None
    view = workspace_page._effective_view(track)
    return [row.key for row in workspace_page._visible_output_rows(track, view)]


def _row_url(
    harness: Harness,
    workspace_page: page.WorkspacePage,
    version_key: str,
    row_key: str,
) -> str:
    track = workspace_page._selected_track()
    assert track is not None
    view = harness.service.track_outputs(track, version_key)
    row = next(item for item in view.active.outputs if item.key == row_key)
    assert row.preview is not None
    return row.preview.url


def _tooltips(user, element) -> list[str]:
    target = f"#{element.html_id}"
    return [
        tooltip.text
        for tooltip in user.find(kind=ui.tooltip).elements
        if tooltip.props.get("target") == target
    ]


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
            _dispatch(user, workspace_page, PLAY_OUTPUT, output_index=1)

            assert _player(user).props["src"] == ""
            assert workspace_page._is_playing is False
            assert workspace_page._active_key[track_id] == "original"
    finally:
        harness.runner.stop(timeout=10)


async def test_an_unavailable_master_row_makes_space_and_seek_no_ops(
    harness: Harness,
) -> None:
    async for user, workspace_page in _open_page(harness):
        track_id = await _import(harness, user, workspace_page)
        source_id = harness.service.snapshot().tracks[0].source_id
        master = harness.add_render(source_id)
        harness.drop_master_preview(master)
        await _poll(user, workspace_page)
        await _refresh(user, track_id)
        user.find(marker=f"output-tab-{master}").click()
        await asyncio.sleep(0)

        assert _visible_rows(workspace_page) == ["master"]
        assert _only(user, "transport-play").enabled is False
        source = _player(user).props["src"]
        position = workspace_page._position_s
        elapsed = _only(user, "elapsed").text
        mixer_on = set(workspace_page._mixer_on)

        _dispatch(user, workspace_page, PLAY_PAUSE)
        _dispatch(user, workspace_page, SEEK, position_s=position, delta_s=5.0)

        assert _player(user).props["src"] == source
        assert workspace_page._position_s == position
        assert _only(user, "elapsed").text == elapsed
        assert workspace_page._mixer_on == mixer_on


async def test_no_track_makes_every_transport_shortcut_a_no_op(harness: Harness) -> None:
    async for user, workspace_page in _open_page(harness):
        _dispatch(user, workspace_page, PLAY_PAUSE)
        _dispatch(user, workspace_page, SEEK, position_s=10.0, delta_s=5.0)
        _dispatch(user, workspace_page, AB_ORIGINAL)
        _dispatch(user, workspace_page, PLAY_OUTPUT, output_index=1)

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


async def test_a_master_render_plays_its_master_from_position_one(harness: Harness) -> None:
    async for user, workspace_page in _open_page(harness):
        track_id = await _import(harness, user, workspace_page)
        source_id = harness.service.snapshot().tracks[0].source_id
        master = harness.add_render(source_id)
        await _poll(user, workspace_page)
        await _refresh(user, track_id)
        user.find(marker=f"output-tab-{master}").click()
        await asyncio.sleep(0)

        assert _visible_rows(workspace_page) == ["master"]

        _dispatch(user, workspace_page, PLAY_OUTPUT, output_index=1)

        assert workspace_page._is_playing is True
        assert workspace_page._loaded_track_id == track_id
        assert _player(user).props["src"] == f"/media/renders/{master}/original_preview.mp3"

        _dispatch(user, workspace_page, PLAY_OUTPUT, output_index=1)

        assert workspace_page._is_playing is True
        assert _player(user).props["src"] == f"/media/renders/{master}/original_preview.mp3"


async def test_a_stems_render_names_its_first_stem_at_position_one(harness: Harness) -> None:
    async for user, workspace_page in _open_page(harness):
        track_id = await _import(harness, user, workspace_page)
        source_id = harness.service.snapshot().tracks[0].source_id
        harness.add_separation(source_id=source_id)
        stems = harness.add_stems_render(source_id=source_id)
        await _poll(user, workspace_page)
        await _refresh(user, track_id)
        user.find(marker=f"output-tab-{stems}").click()
        await asyncio.sleep(0)

        assert _visible_rows(workspace_page) == ["vocals", "instrumental"]
        vocals = _row_url(harness, workspace_page, stems, "vocals")
        instrumental = _row_url(harness, workspace_page, stems, "instrumental")

        _dispatch(user, workspace_page, PLAY_OUTPUT, output_index=1)
        assert _player(user).props["src"] == vocals
        assert workspace_page._is_playing is True

        _dispatch(user, workspace_page, PLAY_OUTPUT, output_index=2)
        assert _player(user).props["src"] == instrumental

        _dispatch(user, workspace_page, PLAY_OUTPUT, output_index=1)
        assert _player(user).props["src"] == vocals


async def test_digits_follow_the_rows_that_are_visible_collapsed_or_expanded(
    harness: Harness,
) -> None:
    async for user, workspace_page in _open_page(harness):
        track_id = await _import(harness, user, workspace_page)
        source_id = harness.service.snapshot().tracks[0].source_id
        harness.add_separation(source_id=source_id)
        await _poll(user, workspace_page)
        await _refresh(user, track_id)

        assert _visible_rows(workspace_page) == ["original", "vocals", "instrumental"]
        instrumental = _row_url(harness, workspace_page, "original", "instrumental")

        _dispatch(user, workspace_page, PLAY_OUTPUT, output_index=3)
        assert _player(user).props["src"] == instrumental

        _dispatch(user, workspace_page, PLAY_OUTPUT, output_index=4)
        assert _player(user).props["src"] == instrumental
        assert workspace_page._is_playing is True

        user.find(marker="outputs-show-more").click()
        await asyncio.sleep(0)

        assert _visible_rows(workspace_page) == [
            "original",
            "vocals",
            "instrumental",
            "drums",
            "bass",
            "other",
        ]
        drums = _row_url(harness, workspace_page, "original", "drums")

        _dispatch(user, workspace_page, PLAY_OUTPUT, output_index=4)
        assert _player(user).props["src"] == drums
        assert workspace_page._is_playing is True


async def test_the_same_digit_is_a_no_op_playing_or_paused_and_never_pauses(
    harness: Harness,
) -> None:
    async for user, workspace_page in _open_page(harness):
        track_id = await _import(harness, user, workspace_page)
        source_id = harness.service.snapshot().tracks[0].source_id
        harness.add_separation(source_id=source_id)
        await _poll(user, workspace_page)
        await _refresh(user, track_id)

        _dispatch(user, workspace_page, PLAY_OUTPUT, output_index=1)
        expected = _row_url(harness, workspace_page, "original", "original")
        assert _player(user).props["src"] == expected
        assert workspace_page._is_playing is True

        _dispatch(user, workspace_page, PLAY_OUTPUT, output_index=1)

        assert workspace_page._is_playing is True
        assert _player(user).props["src"] == expected

        _dispatch(user, workspace_page, PLAY_PAUSE)
        assert workspace_page._is_playing is False

        _dispatch(user, workspace_page, PLAY_OUTPUT, output_index=1)

        assert workspace_page._is_playing is False
        assert _player(user).props["src"] == expected

        vocals = _row_url(harness, workspace_page, "original", "vocals")
        _dispatch(user, workspace_page, PLAY_OUTPUT, output_index=2)

        assert workspace_page._is_playing is True
        assert _player(user).props["src"] == vocals


async def test_a_digit_starts_at_the_section_in_and_arms_its_out(harness: Harness) -> None:
    async for user, workspace_page in _open_page(harness):
        track_id = await _import(harness, user, workspace_page)
        source_id = harness.service.snapshot().tracks[0].source_id
        harness.add_separation(source_id=source_id)
        await _poll(user, workspace_page)
        await _refresh(user, track_id)
        await _set_section(user, "10")
        await _set_section_out(user, "20")

        _dispatch(user, workspace_page, PLAY_OUTPUT, output_index=2)

        assert workspace_page._is_playing is True
        assert workspace_page._position_s == pytest.approx(10.0)
        assert workspace_page._section_play_out_s == pytest.approx(20.0)
        assert _only(user, "section-play-marker").props["data-out"] == "20.000000"
        assert _player(user).props["src"] == _row_url(harness, workspace_page, "original", "vocals")


async def test_an_unavailable_row_and_an_out_of_range_digit_are_no_ops(
    harness: Harness,
) -> None:
    async for user, workspace_page in _open_page(harness):
        track_id = await _import(harness, user, workspace_page)
        source_id = harness.service.snapshot().tracks[0].source_id
        harness.add_separation(source_id=source_id)
        stems = harness.add_stems_render(source_id=source_id)
        harness.drop_output_files(stems, "vocals")
        await _poll(user, workspace_page)
        await _refresh(user, track_id)
        user.find(marker=f"output-tab-{stems}").click()
        await asyncio.sleep(0)

        assert _visible_rows(workspace_page) == ["vocals", "instrumental"]
        preloaded = _player(user).props["src"]
        assert preloaded == _row_url(harness, workspace_page, stems, "instrumental")

        _dispatch(user, workspace_page, PLAY_OUTPUT, output_index=1)
        assert workspace_page._is_playing is False
        assert _player(user).props["src"] == preloaded

        _dispatch(user, workspace_page, PLAY_OUTPUT, output_index=9)
        assert workspace_page._is_playing is False
        assert _player(user).props["src"] == preloaded

        _dispatch(user, workspace_page, PLAY_OUTPUT, output_index=2)
        assert workspace_page._is_playing is True
        assert _player(user).props["src"] == preloaded


async def test_each_visible_output_play_control_names_its_own_digit(
    harness: Harness,
) -> None:
    async for user, workspace_page in _open_page(harness):
        track_id = await _import(harness, user, workspace_page)
        source_id = harness.service.snapshot().tracks[0].source_id
        harness.add_separation(source_id=source_id)
        await _poll(user, workspace_page)
        await _refresh(user, track_id)

        for digit, key in enumerate(("original", "vocals", "instrumental"), start=1):
            play = _only(user, f"output-play-{key}")
            assert play.props["aria-keyshortcuts"] == str(digit)
            assert _tooltips(user, play) == [f"Play Output ({digit})"]

        with user:
            harness.service.set_keyboard_shortcuts_enabled(False)
            workspace_page._on_shortcuts_toggle()
        await asyncio.sleep(0)

        for key in ("original", "vocals", "instrumental"):
            play = _only(user, f"output-play-{key}")
            assert "aria-keyshortcuts" not in play.props
            assert _tooltips(user, play) == []


async def test_a_disabled_row_keeps_its_reason_beside_the_digit_hint(harness: Harness) -> None:
    async for user, workspace_page in _open_page(harness):
        track_id = await _import(harness, user, workspace_page)
        source_id = harness.service.snapshot().tracks[0].source_id
        harness.add_separation(source_id=source_id)
        stems = harness.add_stems_render(source_id=source_id)
        harness.drop_output_files(stems, "vocals")
        await _poll(user, workspace_page)
        await _refresh(user, track_id)
        user.find(marker=f"output-tab-{stems}").click()
        await asyncio.sleep(0)

        play = _only(user, "output-play-vocals")
        assert play.enabled is False
        assert play.props["aria-keyshortcuts"] == "1"
        assert _tooltips(user, play) == ["No cached preview · Play Output (1)"]

        with user:
            harness.service.set_keyboard_shortcuts_enabled(False)
            workspace_page._on_shortcuts_toggle()
        await asyncio.sleep(0)

        play = _only(user, "output-play-vocals")
        assert "aria-keyshortcuts" not in play.props
        assert _tooltips(user, play) == ["No cached preview"]


async def test_the_mixer_defaults_the_selected_stem_to_the_first_stem(
    harness: Harness,
) -> None:
    async for user, workspace_page in _open_page(harness):
        track_id = await _import(harness, user, workspace_page)
        source_id = harness.service.snapshot().tracks[0].source_id
        harness.add_separation(source_id=source_id)
        await _poll(user, workspace_page)
        await _refresh(user, track_id)

        assert workspace_page._selected_stem[track_id] == "vocals"
        for role in ("vocals", "drums", "bass", "other"):
            assert ("is-selected" in _classes(user, f"mixer-row-{role}")) is (role == "vocals")
        assert "is-muted" not in _classes(user, "mixer-row-vocals")
        assert "is-soloed" not in _classes(user, "mixer-row-vocals")


async def test_clicking_or_focusing_a_mixer_row_selects_it_in_place(
    harness: Harness,
) -> None:
    async for user, workspace_page in _open_page(harness):
        track_id = await _import(harness, user, workspace_page)
        source_id = harness.service.snapshot().tracks[0].source_id
        harness.add_separation(source_id=source_id)
        await _poll(user, workspace_page)
        await _refresh(user, track_id)
        drums = _only(user, "mixer-row-drums").html_id

        user.find(marker="mixer-row-drums").click()
        await asyncio.sleep(0)

        assert workspace_page._selected_stem[track_id] == "drums"
        assert _only(user, "mixer-row-drums").html_id == drums
        assert "is-selected" in _classes(user, "mixer-row-drums")
        assert "is-selected" not in _classes(user, "mixer-row-vocals")

        user.find(marker="mixer-row-bass").trigger("focusin")
        await asyncio.sleep(0)

        assert workspace_page._selected_stem[track_id] == "bass"
        assert "is-selected" in _classes(user, "mixer-row-bass")
        assert "is-selected" not in _classes(user, "mixer-row-drums")


async def test_playing_a_stem_output_selects_it_while_other_outputs_leave_it_alone(
    harness: Harness,
) -> None:
    async for user, workspace_page in _open_page(harness):
        track_id = await _import(harness, user, workspace_page)
        source_id = harness.service.snapshot().tracks[0].source_id
        harness.add_separation(source_id=source_id)
        await _poll(user, workspace_page)
        await _refresh(user, track_id)

        user.find(marker="mixer-row-drums").click()
        await asyncio.sleep(0)
        assert workspace_page._selected_stem[track_id] == "drums"

        _dispatch(user, workspace_page, PLAY_OUTPUT, output_index=2)
        assert workspace_page._selected_stem[track_id] == "vocals"
        assert "is-selected" in _classes(user, "mixer-row-vocals")

        _dispatch(user, workspace_page, PLAY_OUTPUT, output_index=1)
        assert workspace_page._selected_stem[track_id] == "vocals"
        assert "is-selected" in _classes(user, "mixer-row-vocals")

        _dispatch(user, workspace_page, PLAY_OUTPUT, output_index=3)
        assert workspace_page._selected_stem[track_id] == "vocals"
        assert "is-selected" in _classes(user, "mixer-row-vocals")


async def test_the_selected_stem_survives_space_and_a_mute_refresh(
    harness: Harness,
) -> None:
    async for user, workspace_page in _open_page(harness):
        track_id = await _import(harness, user, workspace_page)
        source_id = harness.service.snapshot().tracks[0].source_id
        harness.add_separation(source_id=source_id)
        await _poll(user, workspace_page)
        await _refresh(user, track_id)

        user.find(marker="mixer-row-drums").click()
        await asyncio.sleep(0)

        _dispatch(user, workspace_page, PLAY_PAUSE)
        assert workspace_page._is_playing is True
        assert workspace_page._selected_stem[track_id] == "drums"
        assert "is-selected" in _classes(user, "mixer-row-drums")
        assert "is-selected" not in _classes(user, "mixer-row-vocals")

        _dispatch(user, workspace_page, MUTE)
        await asyncio.sleep(0)
        assert workspace_page._selected_stem[track_id] == "drums"
        assert "is-selected" in _classes(user, "mixer-row-drums")
        assert "is-muted" in _classes(user, "mixer-row-drums")


async def test_a_version_change_keeps_a_present_role_and_falls_back_otherwise(
    harness: Harness,
) -> None:
    async for user, workspace_page in _open_page(harness):
        track_id = await _import(harness, user, workspace_page)
        source_id = harness.service.snapshot().tracks[0].source_id
        harness.add_separation(source_id=source_id)
        full = harness.add_stems_render(source_id=source_id, key="shortcut-render-stems-full")
        drums_only = harness.add_stems_render(
            source_id=source_id,
            key="shortcut-render-stems-drums",
            stems=("drums", "bass", "other"),
        )
        await _poll(user, workspace_page)
        await _refresh(user, track_id)

        user.find(marker="mixer-row-drums").click()
        await asyncio.sleep(0)
        user.find(marker=f"output-tab-{drums_only}").click()
        await asyncio.sleep(0)

        assert workspace_page._selected_stem[track_id] == "drums"
        assert "is-selected" in _classes(user, "mixer-row-drums")
        assert "is-selected" not in _classes(user, "mixer-row-bass")

        user.find(marker=f"output-tab-{full}").click()
        await asyncio.sleep(0)
        user.find(marker="mixer-row-vocals").click()
        await asyncio.sleep(0)
        user.find(marker=f"output-tab-{drums_only}").click()
        await asyncio.sleep(0)

        assert workspace_page._selected_stem[track_id] == "drums"
        assert "is-selected" in _classes(user, "mixer-row-drums")


async def test_removing_a_track_drops_its_selected_stem(harness: Harness) -> None:
    async for user, workspace_page in _open_page(harness):
        track_id = await _import(harness, user, workspace_page)
        source_id = harness.service.snapshot().tracks[0].source_id
        harness.add_separation(source_id=source_id)
        await _poll(user, workspace_page)
        await _refresh(user, track_id)
        user.find(marker="mixer-row-drums").click()
        await asyncio.sleep(0)
        assert workspace_page._selected_stem[track_id] == "drums"

        user.find(marker="detail-remove").click()
        await asyncio.sleep(0)
        user.find(marker="confirm-remove").click()
        await asyncio.sleep(0)

        assert track_id not in workspace_page._selected_stem


async def test_m_and_s_edit_the_stored_mix_while_the_mixer_source_is_off(
    harness: Harness,
) -> None:
    async for user, workspace_page in _open_page(harness):
        track_id = await _import(harness, user, workspace_page)
        source_id = harness.service.snapshot().tracks[0].source_id
        harness.add_separation(source_id=source_id)
        await _poll(user, workspace_page)
        await _refresh(user, track_id)
        assert track_id not in workspace_page._mixer_on

        _dispatch(user, workspace_page, MUTE)
        await asyncio.sleep(0)

        channel = workspace_page._mixer_states[track_id].channel("vocals")
        assert channel.muted is True
        assert channel.soloed is False
        assert harness.media.mix_calls == 0
        assert _only(user, "mixer-mute-vocals").props["aria-pressed"] == "true"
        assert "is-muted" in _classes(user, "mixer-row-vocals")
        assert "is-selected" in _classes(user, "mixer-row-vocals")

        _dispatch(user, workspace_page, SOLO)
        await asyncio.sleep(0)

        channel = workspace_page._mixer_states[track_id].channel("vocals")
        assert channel.soloed is True
        assert channel.muted is False
        assert harness.media.mix_calls == 0
        assert _only(user, "mixer-solo-vocals").props["aria-pressed"] == "true"
        assert _only(user, "mixer-mute-vocals").props["aria-pressed"] == "false"
        assert "is-soloed" in _classes(user, "mixer-row-vocals")
        assert "is-muted" not in _classes(user, "mixer-row-vocals")

        _dispatch(user, workspace_page, MUTE)
        await asyncio.sleep(0)

        channel = workspace_page._mixer_states[track_id].channel("vocals")
        assert channel.muted is True
        assert channel.soloed is False
        assert harness.media.mix_calls == 0


async def test_m_and_s_re_render_the_mix_while_the_source_is_on(harness: Harness) -> None:
    async for user, workspace_page in _open_page(harness):
        track_id = await _import(harness, user, workspace_page)
        source_id = harness.service.snapshot().tracks[0].source_id
        harness.add_separation(source_id=source_id)
        await _poll(user, workspace_page)
        await _refresh(user, track_id)

        user.find(marker="mixer-toggle").click()
        first = await _wait_mix(harness, track_id)
        await _poll(user, workspace_page)
        assert first.status == "ready"
        calls_before = harness.media.mix_calls

        _dispatch(user, workspace_page, MUTE)
        await asyncio.sleep(0)

        second = await _wait_new_mix(harness, track_id, first.key)
        await _poll(user, workspace_page)

        assert second.status == "ready"
        assert harness.media.mix_calls > calls_before
        assert workspace_page._mixer_states[track_id].channel("vocals").muted is True
        assert _only(user, "mixer-mute-vocals").props["aria-pressed"] == "true"
        assert "is-muted" in _classes(user, "mixer-row-vocals")


async def test_m_and_s_still_edit_the_mix_while_playback_is_degraded(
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
            harness.add_separation(source_id=source_id)
            await _poll(user, workspace_page)
            await _refresh(user, track_id)

            _dispatch(user, workspace_page, MUTE)
            await asyncio.sleep(0)

            channel = workspace_page._mixer_states[track_id].channel("vocals")
            assert channel.muted is True
            assert _only(user, "mixer-mute-vocals").props["aria-pressed"] == "true"
            assert "is-muted" in _classes(user, "mixer-row-vocals")

            _dispatch(user, workspace_page, SOLO)
            await asyncio.sleep(0)

            channel = workspace_page._mixer_states[track_id].channel("vocals")
            assert channel.soloed is True
            assert channel.muted is False
            assert _only(user, "mixer-solo-vocals").props["aria-pressed"] == "true"
            assert _player(user).props["src"] == ""
            assert workspace_page._is_playing is False
    finally:
        harness.runner.stop(timeout=10)


async def test_no_track_or_no_mixer_roles_makes_m_and_s_no_ops(harness: Harness) -> None:
    async for user, workspace_page in _open_page(harness):
        _dispatch(user, workspace_page, MUTE)
        _dispatch(user, workspace_page, SOLO)
        assert workspace_page._mixer_states == {}
        assert workspace_page._selected_stem == {}

        await _import(harness, user, workspace_page)
        _dispatch(user, workspace_page, MUTE)
        _dispatch(user, workspace_page, SOLO)

        assert workspace_page._mixer_states == {}
        assert workspace_page._selected_stem == {}


async def test_the_mixer_controls_carry_the_mixer_key_hints(harness: Harness) -> None:
    async for user, workspace_page in _open_page(harness):
        track_id = await _import(harness, user, workspace_page)
        source_id = harness.service.snapshot().tracks[0].source_id
        harness.add_separation(source_id=source_id)
        await _poll(user, workspace_page)
        await _refresh(user, track_id)

        for role in ("vocals", "drums", "bass", "other"):
            mute = _only(user, f"mixer-mute-{role}")
            solo = _only(user, f"mixer-solo-{role}")
            assert mute.props["aria-keyshortcuts"] == "M"
            assert solo.props["aria-keyshortcuts"] == "S"
            assert _tooltips(user, mute) == ["Mute Selected Stem (M)"]
            assert _tooltips(user, solo) == ["Solo Selected Stem (S)"]

        with user:
            harness.service.set_keyboard_shortcuts_enabled(False)
            workspace_page._on_shortcuts_toggle()
        await asyncio.sleep(0)

        for role in ("vocals", "drums", "bass", "other"):
            mute = _only(user, f"mixer-mute-{role}")
            solo = _only(user, f"mixer-solo-{role}")
            assert "aria-keyshortcuts" not in mute.props
            assert "aria-keyshortcuts" not in solo.props
            assert _tooltips(user, mute) == []
            assert _tooltips(user, solo) == []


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


async def test_the_footer_keyboard_entry_opens_the_dialog_with_and_without_a_track(
    harness: Harness,
) -> None:
    async for user, workspace_page in _open_page(harness):
        user.find(marker="open-shortcuts").click()
        await user.should_see(marker="shortcuts-dialog")
        user.find(marker="shortcuts-dismiss").click()
        await asyncio.sleep(0)
        assert workspace_page._shortcuts_dialog is not None
        assert workspace_page._shortcuts_dialog.is_open is False

        track_id = await _import(harness, user, workspace_page)
        user.find(marker=f"track-row-{track_id}").click()
        await asyncio.sleep(0)

        user.find(marker="open-shortcuts").click()
        await user.should_see(marker="shortcuts-dialog")


async def test_the_help_dispatch_opens_and_toggles_the_dialog(harness: Harness) -> None:
    async for user, workspace_page in _open_page(harness):
        _dispatch(user, workspace_page, SHOW_SHORTCUTS)
        await user.should_see(marker="shortcuts-dialog")

        _dispatch(user, workspace_page, SHOW_SHORTCUTS)
        assert workspace_page._shortcuts_dialog is not None
        assert workspace_page._shortcuts_dialog.is_open is False


async def test_escape_closes_the_shortcuts_dialog(harness: Harness) -> None:
    async for user, workspace_page in _open_page(harness):
        _dispatch(user, workspace_page, SHOW_SHORTCUTS)
        await user.should_see(marker="shortcuts-dialog")

        _dispatch(user, workspace_page, CLOSE_SHORTCUTS)
        assert workspace_page._shortcuts_dialog is not None
        assert workspace_page._shortcuts_dialog.is_open is False


async def test_an_open_shortcuts_dialog_makes_transport_dispatch_inert(
    harness: Harness,
) -> None:
    async for user, workspace_page in _open_page(harness):
        await _import(harness, user, workspace_page)
        _dispatch(user, workspace_page, SHOW_SHORTCUTS)
        await user.should_see(marker="shortcuts-dialog")
        source = _player(user).props["src"]

        _dispatch(user, workspace_page, PLAY_PAUSE)

        assert workspace_page._is_playing is False
        assert _player(user).props["src"] == source

        _dispatch(user, workspace_page, SHOW_SHORTCUTS)

        assert workspace_page._shortcuts_dialog is not None
        assert workspace_page._shortcuts_dialog.is_open is False


async def test_the_dialog_groups_the_full_map_in_table_order(harness: Harness) -> None:
    async for user, workspace_page in _open_page(harness):
        _dispatch(user, workspace_page, SHOW_SHORTCUTS)
        await user.should_see(marker="shortcuts-dialog")

        headings = [
            element.text
            for element in sorted(user.find(kind=ui.label).elements, key=lambda item: item.id)
            if "sf-card-title" in element.classes
        ]
        assert headings == [i18n.t(f"shortcut.group.{group.value}") for group in ShortcutGroup]

        for item in SHORTCUTS:
            assert _only(user, f"shortcut-row-{item.action}") is not None
            assert _only(user, f"shortcut-action-{item.action}").text == i18n.t(item.label_key)
            for index, cap in enumerate(display_caps(item)):
                assert _only(user, f"shortcut-key-{item.action}-{index}").text == cap

        assert _only(user, "shortcut-key-play_pause-0").text == "Space"
        assert [_only(user, f"shortcut-key-seek-{index}").text for index in range(2)] == ["←", "→"]
        assert [_only(user, f"shortcut-key-seek_fine-{index}").text for index in range(2)] == [
            "Shift+←",
            "Shift+→",
        ]


async def test_the_output_row_reads_as_a_digit_range_with_one_cap(harness: Harness) -> None:
    async for user, workspace_page in _open_page(harness):
        _dispatch(user, workspace_page, SHOW_SHORTCUTS)
        await user.should_see(marker="shortcuts-dialog")

        assert _only(user, "shortcut-key-play_output-0").text == "1–9"  # noqa: RUF001
        await user.should_not_see(marker="shortcut-key-play_output-1")
        assert _only(user, "shortcut-key-show_shortcuts-0").text == "?"


async def test_the_off_note_keeps_the_map_and_the_footer_entry(harness: Harness) -> None:
    async for user, workspace_page in _open_page(harness):
        with user:
            harness.service.set_keyboard_shortcuts_enabled(False)
            workspace_page._on_shortcuts_toggle()
        await asyncio.sleep(0)

        _dispatch(user, workspace_page, SHOW_SHORTCUTS)
        assert workspace_page._shortcuts_dialog is None

        entry = _only(user, "open-shortcuts")
        assert bool(entry.enabled) is True
        assert "aria-keyshortcuts" not in entry.props
        assert _tooltips(user, entry) == [i18n.t("shortcut.title")]

        user.find(marker="open-shortcuts").click()
        await user.should_see(marker="shortcuts-dialog")
        await user.should_see(i18n.t("shortcut.off_note"))
        await user.should_see(marker="shortcuts-off-note")
        await user.should_see(marker="shortcut-row-play_pause")
        await user.should_see(marker="shortcut-row-show_shortcuts")


async def test_the_footer_entry_carries_the_help_key_only_while_shortcuts_are_on(
    harness: Harness,
) -> None:
    async for user, workspace_page in _open_page(harness):
        entry = _only(user, "open-shortcuts")
        assert entry.props["aria-keyshortcuts"] == "?"
        assert _tooltips(user, entry) == ["Keyboard shortcuts (?)"]

        with user:
            harness.service.set_keyboard_shortcuts_enabled(False)
            workspace_page._on_shortcuts_toggle()
        await asyncio.sleep(0)

        entry = _only(user, "open-shortcuts")
        assert "aria-keyshortcuts" not in entry.props
        assert _tooltips(user, entry) == [i18n.t("shortcut.title")]


async def test_settings_and_about_replace_the_shortcuts_dialog(harness: Harness) -> None:
    async for user, workspace_page in _open_page(harness):
        _dispatch(user, workspace_page, SHOW_SHORTCUTS)
        await user.should_see(marker="shortcuts-dialog")

        with user:
            workspace_page._open_settings("open-settings")
        await user.should_see(marker="settings-dialog")
        assert workspace_page._shortcuts_dialog is None

        with user:
            workspace_page._open_shortcuts()
        await user.should_see(marker="shortcuts-dialog")
        await user.should_not_see(marker="settings-dialog")

        with user:
            workspace_page._open_about()
        await user.should_see(marker="about-dialog")
        assert workspace_page._shortcuts_dialog is None

        with user:
            workspace_page._open_shortcuts()
        await user.should_see(marker="shortcuts-dialog")
        await user.should_not_see(marker="about-dialog")
