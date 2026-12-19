"""Headless Pitch-card flow: request stepper, version tabs, A/B, render errors.

Everything runs through NiceGUI's user simulation. The pitch adapter is a fake
that writes tiny stand-ins and never spawns Rubber Band; the media adapter is a
fake that never spawns FFmpeg. Every write stays under ``tmp_path``.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import shutil
import threading
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

import pytest
from media_fake import FakeMedia
from nicegui.testing.user_simulation import user_simulation

from stemforge import errors
from stemforge.application import ServiceEngines, WorkspaceService
from stemforge.artifacts import ArtifactStore
from stemforge.domain.cancellation import CancelToken
from stemforge.engines.pitch import validate_pitch_pair
from stemforge.errors import StemForgeError
from stemforge.integration.dialogs import normalize_selected_paths
from stemforge.jobs.runner import JobRunner
from stemforge.platform import preflight
from stemforge.platform.paths import AppPaths
from stemforge.settings import SettingsStore
from stemforge.ui import formatting, page

pytestmark = pytest.mark.ui

DURATION_S = 187.0


# ---------------------------------------------------------------------------
# Fakes
# ---------------------------------------------------------------------------


class FakePitch:
    """A scripted ``PitchEngine``: no Rubber Band, no subprocess, no audio codec."""

    version = "4.0.0-test"

    def __init__(self) -> None:
        self.fail_next = False
        self.fail_code = errors.PITCH_RENDER_FAILED
        self.fail_retryable = True
        self._gate: threading.Event | None = None
        self.shift_started = threading.Event()

    def block(self) -> threading.Event:
        self._gate = threading.Event()
        return self._gate

    def shift(
        self,
        src: Path,
        dst: Path,
        *,
        semitones: int,
        speed_percent: int = 100,
        cancel: CancelToken,
        log: logging.Logger,
        progress: Callable[[float, str, str], None] | None = None,
    ) -> None:
        validate_pitch_pair(semitones, speed_percent)
        cancel.check()
        self.shift_started.set()
        if self._gate is not None:
            self._gate.wait(timeout=10)
        cancel.check()
        emit = progress
        if emit is not None:
            emit(0.5, "Processing", "")
        if self.fail_next:
            self.fail_next = False
            raise StemForgeError(
                self.fail_code,
                "fake render failure",
                retryable=self.fail_retryable,
                detail="rubberband exited 1",
            )
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes(b"shift:" + bytes([semitones % 256]) + src.read_bytes())
        if emit is not None:
            emit(1.0, "Done", "")

    def sum_stems(
        self,
        srcs: Sequence[Path],
        dst: Path,
        *,
        cancel: CancelToken,
        log: logging.Logger,
    ) -> None:
        cancel.check()
        dst.write_bytes(b"sum:" + b"|".join(path.read_bytes() for path in srcs))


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


# ---------------------------------------------------------------------------
# Harness
# ---------------------------------------------------------------------------


def _file_entry(name: str, role: str, data: bytes) -> Mapping[str, object]:
    return {
        "path": name,
        "role": role,
        "size": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
    }


@dataclass
class Harness:
    root: Path
    media: FakeMedia
    pitch: FakePitch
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
            engines=ServiceEngines(media=self.media, pitch=self.pitch),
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

    def add_separation(self, source_id: str, *, version: str = "v1") -> dict[str, str]:
        """Commit four Stems and return their role -> sha256 map."""
        staging = self.artifacts.stage(f"ui-separation-{version}")
        hashes: dict[str, str] = {}
        files: list[Mapping[str, object]] = []
        for role in ("vocals", "drums", "bass", "other"):
            data = f"{version}-{role}-audio".encode()
            (staging / f"{role}.wav").write_bytes(data)
            hashes[role] = hashlib.sha256(data).hexdigest()
            files.append(_file_entry(f"{role}.wav", role, data))
            preview = f"{version}-{role}-preview".encode()
            (staging / f"{role}_preview.mp3").write_bytes(preview)
            files.append(_file_entry(f"{role}_preview.mp3", f"{role}_preview", preview))
        manifest = {
            "schema_version": 1,
            "kind": "separation",
            "source_id": source_id,
            "files": files,
        }
        self.artifacts.commit_separation(staging, source_id, manifest)
        return hashes

    def add_render(
        self,
        source_id: str,
        *,
        semitones: int = 3,
        speed_percent: int = 100,
        duration_s: float | None = None,
        scope: str = "original",
        inputs: Mapping[str, str] | None = None,
        tag: str | None = None,
        with_preview: bool = True,
    ) -> str:
        key = f"ui-render-{scope}-{semitones:+d}".replace("+", "p").replace("-", "m")
        if speed_percent != 100:
            key += f"-s{speed_percent}"
        if tag is not None:
            key += f"-{tag}"
        staging = self.artifacts.stage(f"ui-render-job-{key}")
        files: list[Mapping[str, object]] = []
        if scope == "original":
            data = f"render-master-{semitones}-{tag}".encode()
            (staging / "original.wav").write_bytes(data)
            files.append(_file_entry("original.wav", "original", data))
            if with_preview:
                preview = f"render-master-preview-{semitones}-{tag}".encode()
                (staging / "original_preview.mp3").write_bytes(preview)
                files.append(_file_entry("original_preview.mp3", "original_preview", preview))
        else:
            for role in ("vocals", "drums", "bass", "other", "instrumental"):
                data = f"render-stems-{semitones}-{role}-{tag}".encode()
                (staging / f"{role}.wav").write_bytes(data)
                files.append(_file_entry(f"{role}.wav", role, data))
                if with_preview:
                    preview = f"render-stems-preview-{semitones}-{role}-{tag}".encode()
                    (staging / f"{role}_preview.mp3").write_bytes(preview)
                    files.append(_file_entry(f"{role}_preview.mp3", f"{role}_preview", preview))
        manifest: dict[str, object] = {
            "schema_version": 2,
            "kind": "render",
            "render_key": key,
            "source_id": source_id,
            "scope": scope,
            "semitones": semitones,
            "speed_percent": speed_percent,
            "duration_s": duration_s,
            "gain_db": 0.0,
            "files": files,
        }
        if inputs is not None:
            manifest["inputs"] = [
                {"role": role, "artifact": f"stems/{role}.wav", "sha256": digest}
                for role, digest in inputs.items()
            ]
        self.artifacts.commit_render(staging, key, manifest)
        return key


@pytest.fixture
def harness(tmp_path: Path) -> Iterator[Harness]:
    item = Harness(
        root=tmp_path,
        media=FakeMedia(duration_s=DURATION_S),
        pitch=FakePitch(),
        dialog=FakeDialog(),
    )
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


async def _finish_jobs(
    harness: Harness,
    user,
    workspace_page: page.WorkspacePage,
    *,
    expected_jobs: int | None = None,
) -> None:
    for _ in range(300):
        jobs = harness.runner.jobs()
        if jobs and (expected_jobs is None or len(jobs) >= expected_jobs):
            break
        await asyncio.sleep(0.01)
    assert await asyncio.to_thread(harness.runner.wait_idle, 10) is True
    with user:
        workspace_page.poll()
    # NiceGUI applies a refresh's element updates on the next loop turn; callers
    # assert on the rebuilt rail and detail immediately afterwards.
    await asyncio.sleep(0)


async def _import(
    harness: Harness,
    user,
    workspace_page: page.WorkspacePage,
    name: str = "Song.wav",
) -> str:
    harness.dialog._selections = [(str(harness.source_file(name)),)]
    user.find(marker="add-audio").click()
    await _finish_jobs(harness, user, workspace_page, expected_jobs=1)
    track = harness.service.snapshot().tracks[0]
    row = f"track-row-{track.track_id}"
    await user.should_see(marker=row)
    user.find(marker=row).click()
    await user.should_see(marker="track-detail")
    return track.track_id


def _only(user, marker: str):
    elements = list(user.find(marker=marker).elements)
    assert len(elements) == 1, f"expected exactly one {marker}, found {len(elements)}"
    return elements[0]


def _enabled(user, marker: str) -> bool:
    return bool(_only(user, marker).enabled)


def _count(user, marker: str) -> int:
    try:
        return len(user.find(marker=marker).elements)
    except AssertionError:
        return 0


async def _step(user, times: int, *, up: bool = True) -> None:
    for _ in range(times):
        user.find(marker="pitch-up" if up else "pitch-down").click()
        # NiceGUI applies the rebuilt stepper on the next loop turn; the next
        # click must see the new control, not the one it replaced.
        await asyncio.sleep(0)


async def _refresh(harness: Harness, user, *, expect: str) -> None:
    """Re-select the Track through its rail row; the row click rebuilds the detail."""
    track = harness.service.snapshot().tracks[0]
    user.find(marker=f"track-row-{track.track_id}").click()
    # NiceGUI applies the rebuilt detail on the next loop turn, so an element
    # that survived the rebuild must be re-read before it is asserted.
    await asyncio.sleep(0)
    await user.should_see(marker=expect)


# ---------------------------------------------------------------------------
# Fake contract
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("semitones", [0, 13])
def test_the_fake_pitch_rejects_the_shifts_the_real_engine_rejects(
    tmp_path: Path, semitones: int
) -> None:
    src = tmp_path / "source.wav"
    src.write_bytes(b"source")
    dst = tmp_path / f"render-{semitones}.wav"

    with pytest.raises(ValueError, match="semitones"):
        FakePitch().shift(
            src,
            dst,
            semitones=semitones,
            cancel=CancelToken(),
            log=logging.getLogger("test"),
        )

    assert not dst.exists()


# ---------------------------------------------------------------------------
# Request vs view
# ---------------------------------------------------------------------------


async def test_the_speed_control_offers_a_slider_presets_and_a_live_readout(
    harness: Harness,
) -> None:
    async for user, workspace_page in _open_page(harness):
        await _import(harness, user, workspace_page)
        await user.should_see("Pitch & Speed")

        slider = _only(user, "pitch-speed")
        assert float(slider.props["min"]) == 50
        assert float(slider.props["max"]) == 150
        assert float(slider.props["step"]) == 1
        assert float(slider.value) == 100
        assert _only(user, "pitch-speed-value").text == "100%"
        assert {item.text for item in user.find(marker="pitch-speed-preset").elements} == {
            "50%",
            "75%",
            "90%",
            "100%",
            "110%",
            "125%",
            "150%",
        }

        slider.set_value(75)
        await asyncio.sleep(0)
        assert _only(user, "pitch-speed-value").text == "75%"
        assert _only(user, "pitch-primary").text == "Render 75%"
        assert _enabled(user, "pitch-render") is True
        assert _only(user, "now-playing").text == "Original"
        assert _count(user, "output-tab") == 0

        user.find(marker="pitch-speed-preset-90").click()
        await asyncio.sleep(0)
        assert _only(user, "pitch-speed-value").text == "90%"
        assert float(_only(user, "pitch-speed").value) == 90
        assert _only(user, "pitch-primary").text == "Render 90%"

        user.find(marker="pitch-speed-preset-100").click()
        await asyncio.sleep(0)
        assert _only(user, "pitch-speed-value").text == "100%"
        assert _enabled(user, "pitch-render") is False


async def test_a_zero_semitone_speed_render_becomes_a_speed_tab(
    harness: Harness,
) -> None:
    async for user, workspace_page in _open_page(harness):
        await _import(harness, user, workspace_page)
        user.find(marker="pitch-speed-preset-90").click()
        await asyncio.sleep(0)

        assert _only(user, "pitch-primary").text == "Render 90%"
        assert _enabled(user, "pitch-render") is True
        user.find(marker="pitch-render").click()
        await _finish_jobs(harness, user, workspace_page, expected_jobs=2)

        track = harness.service.snapshot().tracks[0]
        rendered = harness.service.pitch_sets(track)[0]
        assert (rendered.semitones, rendered.speed_percent) == (0, 90)
        assert _only(user, f"output-tab-{rendered.render_key}").text == "90%"
        assert "100%" not in _only(user, f"output-tab-{rendered.render_key}").text
        assert _only(user, "now-playing").text == "Master · 90%"
        target = harness.service.pitch_render_preview_target(track, rendered.render_key, "original")
        assert target is not None
        assert _only(user, "player").props["src"] == target.url
        assert _only(user, "pitch-semitones").text == "0"

        # The active version is independent of the request: changing either
        # control leaves the 90% tab selected.
        user.find(marker="pitch-speed-preset-100").click()
        await asyncio.sleep(0)
        await _step(user, 3)
        assert _only(user, "now-playing").text == "Master · 90%"
        assert _only(user, f"output-tab-{rendered.render_key}").text == "90%"
        assert _only(user, "pitch-semitones").text == "+3"


async def test_a_speed_only_render_with_a_separation_renders_stems_and_plays_rows(
    harness: Harness,
) -> None:
    async for user, workspace_page in _open_page(harness):
        await _import(harness, user, workspace_page)
        source_id = harness.service.snapshot().tracks[0].source_id
        harness.add_separation(source_id)
        await _refresh(harness, user, expect="output-row-vocals")
        user.find(marker="pitch-speed-preset-90").click()
        await asyncio.sleep(0)

        user.find(marker="pitch-render").click()
        await _finish_jobs(harness, user, workspace_page, expected_jobs=2)

        track = harness.service.snapshot().tracks[0]
        rendered = harness.service.pitch_sets(track)[0]
        assert (rendered.semitones, rendered.speed_percent, rendered.scope.value) == (
            0,
            90,
            "stems",
        )
        assert _only(user, f"output-tab-{rendered.render_key}").text == "90%"
        assert _only(user, "now-playing").text == "Vocals · 90%"
        assert {item.text for item in user.find(marker="output-badge-vocals").elements} == {
            "primary",
            "90%",
        }
        await user.should_see(marker="output-row-vocals")
        await user.should_see(marker="output-row-instrumental")

        target = harness.service.pitch_render_preview_target(track, rendered.render_key, "vocals")
        assert target is not None
        player = _only(user, "player")
        user.find(marker="output-play-vocals").click()
        assert player.props["src"] == target.url


async def test_stepper_does_not_change_the_view_until_render_succeeds(
    harness: Harness,
) -> None:
    async for user, workspace_page in _open_page(harness):
        await _import(harness, user, workspace_page)

        player = _only(user, "player")
        assert player.props["src"] == ""
        assert _only(user, "now-playing").text == "Original"
        assert _count(user, "output-tab") == 0

        await _step(user, 3)

        assert _only(user, "pitch-semitones").text == "+3"
        assert _only(user, "now-playing").text == "Original"
        assert player.props["src"] == ""
        assert _count(user, "output-tab") == 0

        gate = harness.pitch.block()
        user.find(marker="pitch-render").click()
        assert await asyncio.to_thread(harness.pitch.shift_started.wait, 5)
        with user:
            workspace_page.poll()
        assert _only(user, "now-playing").text == "Original"
        assert _enabled(user, "pitch-render") is False

        gate.set()
        await _finish_jobs(harness, user, workspace_page, expected_jobs=2)

        assert _only(user, "now-playing").text == "Master · +3"
        track = harness.service.snapshot().tracks[0]
        key = harness.service.pitch_sets(track)[0].render_key
        assert _only(user, f"output-tab-{key}").text == "+3"
        target = harness.service.pitch_render_preview_target(track, key, "original")
        assert target is not None
        assert player.props["src"] == target.url
        assert len(user.find(marker="player").elements) == 1


async def test_render_is_disabled_at_zero_and_while_a_job_runs(harness: Harness) -> None:
    async for user, workspace_page in _open_page(harness):
        await _import(harness, user, workspace_page)

        assert _only(user, "pitch-semitones").text == "0"
        assert _enabled(user, "pitch-render") is False
        assert _enabled(user, "pitch-down") is True
        assert _enabled(user, "pitch-up") is True

        await _step(user, 2)
        assert _only(user, "pitch-semitones").text == "+2"
        assert _enabled(user, "pitch-render") is True

        gate = harness.pitch.block()
        user.find(marker="pitch-render").click()
        assert await asyncio.to_thread(harness.pitch.shift_started.wait, 5)
        with user:
            workspace_page.poll()

        assert _enabled(user, "pitch-render") is False
        await user.should_see(marker="job-bar")
        await user.should_see("Rendering")

        gate.set()
        await _finish_jobs(harness, user, workspace_page, expected_jobs=2)

        # The successful set is now the active view, so the action is passive.
        await user.should_see(marker="pitch-passive")
        await user.should_not_see(marker="pitch-render")

        await _step(user, 1)
        assert _only(user, "pitch-semitones").text == "+3"
        assert _enabled(user, "pitch-render") is True


async def test_a_cached_set_offers_open_instead_of_render(harness: Harness) -> None:
    async for user, workspace_page in _open_page(harness):
        await _import(harness, user, workspace_page)
        source_id = harness.service.snapshot().tracks[0].source_id
        cached = harness.add_render(source_id, semitones=3, scope="original")
        await _refresh(harness, user, expect=f"output-tab-{cached}")

        await _step(user, 3)
        await user.should_see(marker="pitch-open")
        await user.should_not_see(marker="pitch-render")


async def test_a_cached_speed_only_pair_offers_open(harness: Harness) -> None:
    async for user, workspace_page in _open_page(harness):
        await _import(harness, user, workspace_page)
        source_id = harness.service.snapshot().tracks[0].source_id
        cached = harness.add_render(source_id, semitones=0, speed_percent=90)
        await _refresh(harness, user, expect=f"output-tab-{cached}")

        user.find(marker="pitch-speed-preset-90").click()
        await asyncio.sleep(0)
        assert _only(user, "pitch-semitones").text == "0"
        assert _only(user, "pitch-open").text == "Open 90% version"
        assert _enabled(user, "pitch-open") is True
        await user.should_not_see(marker="pitch-render")

        user.find(marker="pitch-open").click()
        await asyncio.sleep(0)
        assert _only(user, "now-playing").text == "Master · 90%"
        assert _only(user, "pitch-passive").text == (
            "Viewing this render. Change Pitch or Speed to render another set."
        )


# ---------------------------------------------------------------------------
# Tabs, scopes, A/B
# ---------------------------------------------------------------------------


async def test_a_single_scope_shows_a_bare_tab_and_both_scopes_stay_distinct(
    harness: Harness,
) -> None:
    async for user, workspace_page in _open_page(harness):
        await _import(harness, user, workspace_page)
        source_id = harness.service.snapshot().tracks[0].source_id
        master = harness.add_render(source_id, semitones=3, scope="original")
        await _refresh(harness, user, expect=f"output-tab-{master}")

        assert _only(user, f"output-tab-{master}").text == "+3"
        assert len(user.find(marker="output-tab").elements) == 2

        harness.add_separation(source_id)
        stems = harness.add_render(source_id, semitones=3, scope="stems")
        await _refresh(harness, user, expect=f"output-tab-{stems}")

        assert _only(user, f"output-tab-{master}").text == "+3 master"
        assert _only(user, f"output-tab-{stems}").text == "+3 stems"
        assert len(user.find(marker="output-tab").elements) == 3

        player = _only(user, "player")
        track = harness.service.snapshot().tracks[0]
        user.find(marker=f"output-tab-{master}").click()
        master_target = harness.service.pitch_render_preview_target(track, master, "original")
        assert master_target is not None
        assert player.props["src"] == master_target.url

        user.find(marker=f"output-tab-{stems}").click()
        stems_target = harness.service.pitch_render_preview_target(track, stems, "vocals")
        assert stems_target is not None
        assert stems_target.url.endswith("/vocals_preview.mp3")
        assert player.props["src"] == stems_target.url
        assert player.props["src"] != master_target.url
        assert len(user.find(marker="player").elements) == 1


async def test_ab_flips_original_and_the_selected_set_without_a_second_player(
    harness: Harness,
) -> None:
    async for user, workspace_page in _open_page(harness):
        await _import(harness, user, workspace_page)
        source_id = harness.service.snapshot().tracks[0].source_id
        harness.add_separation(source_id)
        master = harness.add_render(source_id, semitones=3, scope="original")
        stems = harness.add_render(source_id, semitones=3, scope="stems")
        await _refresh(harness, user, expect=f"output-tab-{stems}")

        track = harness.service.snapshot().tracks[0]
        original_target = harness.service.preview_targets(track.track_id)[0]
        master_target = harness.service.pitch_render_preview_target(track, master, "original")
        stems_target = harness.service.pitch_render_preview_target(track, stems, "vocals")
        assert master_target is not None
        assert stems_target is not None
        player = _only(user, "player")

        # A/B is Original | the newest 100% Speed set, regardless of the active tab.
        assert _only(user, "ab-preview").text == "+3 stems"
        user.find(marker=f"output-tab-{stems}").click()
        assert _only(user, "ab-preview").text == "+3 stems"
        assert player.props["src"] == stems_target.url
        assert len(user.find(marker="player").elements) == 1

        user.find(marker="ab-original").click()
        assert player.props["src"] == original_target.url
        assert len(user.find(marker="player").elements) == 1

        user.find(marker="ab-preview").click()
        assert player.props["src"] == stems_target.url
        assert len(user.find(marker="player").elements) == 1

        user.find(marker=f"output-tab-{master}").click()
        assert player.props["src"] == master_target.url
        assert _only(user, "ab-preview").text == "+3 stems"
        user.find(marker="ab-original").click()
        assert player.props["src"] == original_target.url
        user.find(marker="ab-preview").click()
        assert player.props["src"] == stems_target.url
        assert len(user.find(marker="player").elements) == 1


async def test_the_card_names_a_cached_master_and_stems_set_by_its_resolved_label(
    harness: Harness,
) -> None:
    async for user, workspace_page in _open_page(harness):
        await _import(harness, user, workspace_page)
        source_id = harness.service.snapshot().tracks[0].source_id
        harness.add_separation(source_id)
        harness.add_render(source_id, semitones=3, speed_percent=90, scope="original")
        stems = harness.add_render(source_id, semitones=3, speed_percent=90, scope="stems")
        await _refresh(harness, user, expect=f"output-tab-{stems}")

        await _step(user, 3)
        user.find(marker="pitch-speed-preset-90").click()
        await asyncio.sleep(0)

        assert _only(user, "pitch-status").text == (
            "+3 · 90% stems is already cached — open it, or change Pitch or Speed."
        )
        assert _only(user, "pitch-open").text == "Open +3 · 90% stems version"

        user.find(marker="pitch-open").click()
        await asyncio.sleep(0)
        assert _only(user, "now-playing").text == "Vocals · +3 · 90% stems"


async def test_the_stems_scope_is_offered_only_after_a_separation_and_renders_stems(
    harness: Harness,
) -> None:
    async for user, workspace_page in _open_page(harness):
        await _import(harness, user, workspace_page)
        source_id = harness.service.snapshot().tracks[0].source_id

        # The primary action follows the current scope: master before
        # Separation, stems after it. There is no separate stems button.
        await user.should_not_see(marker="pitch-stems")
        assert _enabled(user, "pitch-render") is False

        harness.add_separation(source_id)
        await _refresh(harness, user, expect="output-row-vocals")
        assert _enabled(user, "pitch-render") is False

        await _step(user, 3)
        assert _enabled(user, "pitch-render") is True
        user.find(marker="pitch-render").click()
        await _finish_jobs(harness, user, workspace_page, expected_jobs=2)

        sets = harness.service.pitch_sets(harness.service.snapshot().tracks[0])
        assert [item.scope.value for item in sets] == ["stems"]
        assert _only(user, "now-playing").text == "Vocals · +3"
        jobs = harness.runner.jobs()
        assert sum(1 for job in jobs if job.kind.value == "render_pitch") == 1


# ---------------------------------------------------------------------------
# Errors and retry
# ---------------------------------------------------------------------------


async def test_a_failed_render_is_inline_coded_and_retry_resubmits_the_request(
    harness: Harness, spoken: list[tuple[str, bool]]
) -> None:
    async for user, workspace_page in _open_page(harness):
        await _import(harness, user, workspace_page)
        await _step(user, 3)

        harness.pitch.fail_next = True
        user.find(marker="pitch-render").click()
        await _finish_jobs(harness, user, workspace_page, expected_jobs=2)

        await user.should_see(marker="pitch-error")
        assert _only(user, "pitch-notice").props["role"] == "alert"
        assert "pitch.render_failed" in _only(user, "pitch-error-code").text
        await user.should_see("The pitch render failed.")
        expected = formatting.copy_for(errors.PITCH_RENDER_FAILED).sentence
        assert [item for item in spoken if item[1]] == [(expected, True)]
        assert _only(user, "pitch-semitones").text == "+3"
        assert _only(user, "now-playing").text == "Original"
        assert _count(user, "output-tab") == 0
        assert _enabled(user, "pitch-retry") is True

        user.find(marker="pitch-retry").click()
        await _finish_jobs(harness, user, workspace_page, expected_jobs=3)

        await user.should_not_see(marker="pitch-error")
        assert _only(user, "now-playing").text == "Master · +3"
        assert _only(user, "pitch-semitones").text == "+3"
        jobs = harness.runner.jobs()
        assert [job.kind.value for job in jobs if job.kind.value == "render_pitch"] == [
            "render_pitch",
            "render_pitch",
        ]


async def test_a_repeated_synchronous_render_failure_is_announced_again(
    harness: Harness, monkeypatch: pytest.MonkeyPatch, spoken: list[tuple[str, bool]]
) -> None:
    async for user, workspace_page in _open_page(harness):
        await _import(harness, user, workspace_page)
        await _step(user, 3)

        def fail_render(*args: object, **kwargs: object) -> str:
            raise StemForgeError(
                errors.PITCH_RENDER_FAILED,
                "injected render failure",
                retryable=True,
            )

        monkeypatch.setattr(harness.service, "render_pitch", fail_render)
        user.find(marker="pitch-render").click()
        await user.should_see(marker="pitch-error")
        user.find(marker="pitch-retry").click()
        await asyncio.sleep(0)

        expected = formatting.copy_for(errors.PITCH_RENDER_FAILED).sentence
        assert [item for item in spoken if item[1]] == [(expected, True), (expected, True)]


async def test_a_failed_speed_render_retries_the_same_pitch_and_speed_pair(
    harness: Harness,
) -> None:
    async for user, workspace_page in _open_page(harness):
        await _import(harness, user, workspace_page)
        await _step(user, 3)
        user.find(marker="pitch-speed-preset-90").click()
        await asyncio.sleep(0)

        harness.pitch.fail_next = True
        user.find(marker="pitch-render").click()
        await _finish_jobs(harness, user, workspace_page, expected_jobs=2)
        await user.should_see(marker="pitch-error")
        assert _only(user, "pitch-semitones").text == "+3"
        assert _only(user, "pitch-speed-value").text == "90%"
        assert (
            _only(user, "pitch-status").text
            == "Not rendered at +3 · 90% yet. Render this Pitch and Speed pair."
        )

        user.find(marker="pitch-retry").click()
        await _finish_jobs(harness, user, workspace_page, expected_jobs=3)

        track = harness.service.snapshot().tracks[0]
        assert [
            (item.semitones, item.speed_percent) for item in harness.service.pitch_sets(track)
        ] == [(3, 90)]
        assert _only(
            user, f"output-tab-{harness.service.pitch_sets(track)[0].render_key}"
        ).text == ("+3 · 90%")
        assert _only(user, "now-playing").text == "Master · +3 · 90%"


async def test_a_non_retryable_render_failure_has_no_retry(harness: Harness) -> None:
    """Retry appears iff the raising code marks itself retryable."""
    async for user, workspace_page in _open_page(harness):
        await _import(harness, user, workspace_page)
        await _step(user, 3)

        harness.pitch.fail_next = True
        harness.pitch.fail_code = errors.PITCH_ENGINE_MISSING
        harness.pitch.fail_retryable = False
        user.find(marker="pitch-render").click()
        await _finish_jobs(harness, user, workspace_page, expected_jobs=2)

        await user.should_see(marker="pitch-error")
        await user.should_see("The pitch-shift engine is missing.")
        await user.should_not_see(marker="pitch-retry")


# ---------------------------------------------------------------------------
# Re-separation and degraded preview
# ---------------------------------------------------------------------------


async def test_old_stems_sets_stay_selectable_and_labelled_after_a_reseparation(
    harness: Harness,
) -> None:
    async for user, workspace_page in _open_page(harness):
        await _import(harness, user, workspace_page)
        source_id = harness.service.snapshot().tracks[0].source_id
        first = harness.add_separation(source_id, version="v1")
        old = harness.add_render(source_id, semitones=3, scope="stems", inputs=first, tag="old")
        await _refresh(harness, user, expect=f"output-tab-{old}")
        assert _only(user, f"output-tab-{old}").text == "+3"

        second = harness.add_separation(source_id, version="v2")
        await _refresh(harness, user, expect=f"output-tab-{old}")
        old_tab = _only(user, f"output-tab-{old}")
        assert "based on an earlier separation" in old_tab.text
        assert len(user.find(marker="output-tab").elements) == 2

        new = harness.add_render(source_id, semitones=3, scope="stems", inputs=second, tag="new")
        await _refresh(harness, user, expect=f"output-tab-{new}")

        assert "based on an earlier separation" in _only(user, f"output-tab-{old}").text
        assert "based on an earlier separation" not in _only(user, f"output-tab-{new}").text
        assert len(user.find(marker="output-tab").elements) == 3

        track = harness.service.snapshot().tracks[0]
        old_target = harness.service.pitch_render_preview_target(track, old, "vocals")
        new_target = harness.service.pitch_render_preview_target(track, new, "vocals")
        assert old_target is not None
        assert new_target is not None
        player = _only(user, "player")

        user.find(marker=f"output-tab-{old}").click()
        assert player.props["src"] == old_target.url
        assert len(user.find(marker="player").elements) == 1

        user.find(marker=f"output-tab-{new}").click()
        assert player.props["src"] == new_target.url
        assert player.props["src"] != old_target.url
        assert len(user.find(marker="player").elements) == 1


async def test_a_stale_slowed_stems_set_is_marked_with_its_full_pair(
    harness: Harness,
) -> None:
    async for user, workspace_page in _open_page(harness):
        await _import(harness, user, workspace_page)
        source_id = harness.service.snapshot().tracks[0].source_id
        first = harness.add_separation(source_id, version="v1")
        master = harness.add_render(source_id, semitones=3, speed_percent=90)
        old = harness.add_render(
            source_id,
            semitones=3,
            speed_percent=90,
            scope="stems",
            inputs=first,
            tag="old",
        )
        await _refresh(harness, user, expect=f"output-tab-{old}")
        assert _only(user, f"output-tab-{master}").text == "+3 · 90% master"
        assert _only(user, f"output-tab-{old}").text == "+3 · 90% stems"

        harness.add_separation(source_id, version="v2")
        await _refresh(harness, user, expect=f"output-tab-{old}")

        assert _only(user, f"output-tab-{old}").text == (
            "+3 · 90% stems · based on an earlier separation"
        )
        assert _only(user, f"output-tab-{master}").text == "+3 · 90% master"


async def test_a_removed_active_render_heals_the_selection_to_original(
    harness: Harness,
) -> None:
    async for user, workspace_page in _open_page(harness):
        await _import(harness, user, workspace_page)
        track = harness.service.snapshot().tracks[0]
        render_key = harness.add_render(track.source_id, semitones=3)
        await _refresh(harness, user, expect=f"output-tab-{render_key}")

        render_target = harness.service.pitch_render_preview_target(track, render_key, "original")
        assert render_target is not None
        user.find(marker=f"output-tab-{render_key}").click()
        await _refresh(harness, user, expect="output-play-master")
        user.find(marker="output-play-master").click()
        assert _only(user, "player").props["src"] == render_target.url
        assert workspace_page._active_key[track.track_id] == render_key

        shutil.rmtree(harness.artifacts.renders_dir / render_key)
        await _refresh(harness, user, expect="output-row-original")

        assert _count(user, "output-tab") == 0
        assert workspace_page._active_key[track.track_id] == "original"

        with user:
            workspace_page.poll()
        await user.should_see(marker="now-playing", content="Original")
        original_target = harness.service.preview_targets(track.track_id)[0]
        assert original_target.key == "original"
        assert _only(user, "player").props["src"] == original_target.url


async def test_an_unavailable_render_row_offers_render_again(
    harness: Harness,
) -> None:
    async for user, workspace_page in _open_page(harness):
        await _import(harness, user, workspace_page)
        source_id = harness.service.snapshot().tracks[0].source_id
        render_key = harness.add_render(source_id, semitones=3, with_preview=False)
        await _refresh(harness, user, expect=f"output-tab-{render_key}")

        user.find(marker=f"output-tab-{render_key}").click()
        await _refresh(harness, user, expect="output-repair-render")

        assert _enabled(user, "output-play-master") is False
        await user.should_see(marker="output-repair-render")
        await user.should_not_see(marker="output-repair-import")


async def test_degraded_preview_keeps_the_pitch_card_usable_but_silent(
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
        pitch=FakePitch(),
        dialog=FakeDialog(),
        preflight_report=report,
    )
    harness.runner.start()
    try:
        async for user, workspace_page in _open_page(harness):
            await _import(harness, user, workspace_page)
            await user.should_see(marker="playback-banner")

            await _step(user, 3)
            assert _only(user, "pitch-semitones").text == "+3"
            assert _enabled(user, "pitch-render") is True

            user.find(marker="pitch-render").click()
            await _finish_jobs(harness, user, workspace_page, expected_jobs=2)

            assert _only(user, "now-playing").text == "Master · +3"
            key = harness.service.pitch_sets(harness.service.snapshot().tracks[0])[0].render_key
            assert len(user.find(marker=f"output-tab-{key}").elements) == 1
            player = _only(user, "player")
            assert player.props["src"] == ""

            user.find(marker=f"output-tab-{key}").click()
            user.find(marker="output-tab-original").click()
            assert player.props["src"] == ""
            assert len(user.find(marker="player").elements) == 1
            assert _enabled(user, "ab-original") is False
            assert _enabled(user, "ab-preview") is False
    finally:
        harness.runner.stop(timeout=10)
