"""Headless Mixer flow: the card, the transport toggle, and the temporary mix.

The page keeps one ``<audio>``. Turning the Mixer on resolves the active
version's Stem masters, renders a temporary file through the injected media
fake, and plays it through that same element; turning it off deletes the file
and returns to the dry row. Every write stays under ``tmp_path``.
"""

from __future__ import annotations

import asyncio
import hashlib
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

import pytest
from media_fake import FakeMedia
from nicegui.testing.user_simulation import user_simulation

from stemforge import errors
from stemforge.application import ServiceEngines, WorkspaceService
from stemforge.artifacts import ArtifactStore
from stemforge.domain.models import OriginKind, Source, SourceMetadata, Track
from stemforge.domain.roles import presentation_roles
from stemforge.domain.workspace import Workspace
from stemforge.errors import StemForgeError
from stemforge.platform import preflight
from stemforge.platform.paths import AppPaths
from stemforge.settings import SettingsStore
from stemforge.ui import page

pytestmark = pytest.mark.ui

DURATION_S = 42.0
SOURCE_ID = "source-mixer"
TRACK_ID = "track-mixer"
FOUR_STEMS = ("vocals", "drums", "bass", "other")
SIX_STEMS = (*FOUR_STEMS, "guitar", "piano")


class FakeDialog:
    """The page needs a dialog handle even though these flows never import."""

    async def choose_audio_files(self) -> tuple[Path, ...]:
        return ()


def _entry(name: str, role: str, data: bytes) -> Mapping[str, object]:
    return {
        "path": name,
        "role": role,
        "size": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
    }


@pytest.fixture(autouse=True)
def _ample_free_space(monkeypatch: pytest.MonkeyPatch) -> None:
    """The storage gate is exercised by the service suite, not the host disk."""
    monkeypatch.setattr(
        "stemforge.application.collaborators.mix.require_free_space",
        lambda *_args, **_kwargs: None,
    )


@dataclass
class Harness:
    root: Path
    media: FakeMedia
    preflight_report: preflight.PreflightReport | None = None
    paths: AppPaths = field(init=False)
    settings: SettingsStore = field(init=False)
    artifacts: ArtifactStore = field(init=False)
    service: WorkspaceService = field(init=False)
    context: page.UiContext = field(init=False)
    track: Track = field(init=False)

    def __post_init__(self) -> None:
        self.paths = AppPaths.for_home(self.root / "home").ensure()
        self.settings = SettingsStore(self.paths)
        self.artifacts = ArtifactStore(self.paths)
        self.track = self._add_source()
        workspace = Workspace()
        workspace.add_track(self.track)
        self.service = WorkspaceService(
            self.settings,
            paths=self.paths,
            artifacts=self.artifacts,
            workspace=workspace,
            engines=ServiceEngines(media=self.media),
        )
        self.context = page.UiContext(
            service=self.service,
            dialogs=FakeDialog(),
            preflight=self.preflight_report,
        )

    def _add_source(self) -> Track:
        staging = self.artifacts.stage("ui-mixer-source")
        canonical = b"canonical-audio"
        preview = b"source-preview"
        (staging / "canonical.wav").write_bytes(canonical)
        (staging / "original_preview.mp3").write_bytes(preview)
        source = self.artifacts.commit_source(
            staging,
            SOURCE_ID,
            {
                "schema_version": 1,
                "kind": "source",
                "source_id": SOURCE_ID,
                "metadata": {"title": "Song", "duration_s": DURATION_S},
                "files": [
                    _entry("canonical.wav", "canonical", canonical),
                    _entry("original_preview.mp3", "preview", preview),
                ],
            },
        )
        preview_path = source.path_for("preview")
        assert preview_path is not None
        return Track(
            track_id=TRACK_ID,
            source=Source(
                source_id=SOURCE_ID,
                origin="/music/song.wav",
                origin_kind=OriginKind.FILE,
                metadata=SourceMetadata(title="Song", duration_s=DURATION_S),
                preview_path=preview_path,
            ),
            title="Song",
        )

    def add_separation(self, *, stems: Sequence[str] = FOUR_STEMS, version: str = "v1") -> None:
        """Commit real ``{role}.wav`` masters plus their MP3 previews."""
        staging = self.artifacts.stage(f"ui-mixer-separation-{version}")
        files: list[Mapping[str, object]] = []
        for role in (*stems, "instrumental"):
            data = f"{version}-{role}-master".encode()
            (staging / f"{role}.wav").write_bytes(data)
            files.append(_entry(f"{role}.wav", role, data))
            preview = f"{version}-{role}-preview".encode()
            (staging / f"{role}_preview.mp3").write_bytes(preview)
            files.append(_entry(f"{role}_preview.mp3", f"{role}_preview", preview))
        self.artifacts.commit_separation(
            staging,
            SOURCE_ID,
            {
                "schema_version": 1,
                "kind": "separation",
                "source_id": SOURCE_ID,
                "stems": list(stems),
                "files": files,
            },
        )

    def add_master_render(self, *, key: str = "render-master") -> str:
        staging = self.artifacts.stage(f"ui-mixer-{key}")
        master = f"{key}-master".encode()
        preview = f"{key}-preview".encode()
        (staging / "original.wav").write_bytes(master)
        (staging / "original_preview.mp3").write_bytes(preview)
        self.artifacts.commit_render(
            staging,
            key,
            {
                "schema_version": 2,
                "kind": "render",
                "render_key": key,
                "source_id": SOURCE_ID,
                "scope": "original",
                "semitones": 3,
                "speed_percent": 100,
                "gain_db": 0.0,
                "files": [
                    _entry("original.wav", "original", master),
                    _entry("original_preview.mp3", "original_preview", preview),
                ],
            },
        )
        return key

    def add_stems_render(
        self, *, key: str = "render-stems", stems: Sequence[str] = FOUR_STEMS
    ) -> str:
        staging = self.artifacts.stage(f"ui-mixer-{key}")
        files: list[Mapping[str, object]] = []
        for role in (*stems, "instrumental"):
            data = f"{key}-{role}-master".encode()
            (staging / f"{role}.wav").write_bytes(data)
            files.append(_entry(f"{role}.wav", role, data))
            preview = f"{key}-{role}-preview".encode()
            (staging / f"{role}_preview.mp3").write_bytes(preview)
            files.append(_entry(f"{role}_preview.mp3", f"{role}_preview", preview))
        self.artifacts.commit_render(
            staging,
            key,
            {
                "schema_version": 2,
                "kind": "render",
                "render_key": key,
                "source_id": SOURCE_ID,
                "scope": "stems",
                "semitones": 3,
                "speed_percent": 100,
                "gain_db": 0.0,
                "files": files,
            },
        )
        return key


@pytest.fixture
def harness(tmp_path: Path) -> Harness:
    return Harness(root=tmp_path, media=FakeMedia(duration_s=DURATION_S))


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


async def _select_track(user) -> None:
    await user.should_see(marker=f"track-row-{TRACK_ID}")
    user.find(marker=f"track-row-{TRACK_ID}").click()
    await asyncio.sleep(0)
    await user.should_see(marker="track-detail")


async def _refresh(user) -> None:
    user.find(marker=f"track-row-{TRACK_ID}").click()
    await asyncio.sleep(0)
    await user.should_see(marker="track-detail")


async def _poll(user, workspace_page: page.WorkspacePage) -> None:
    with user:
        workspace_page.poll()
    await asyncio.sleep(0)


async def _wait_mix(harness: Harness, timeout: float = 5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        target = harness.service.mix_preview_target(TRACK_ID)
        if target.status != "rendering":
            return target
        await asyncio.sleep(0.01)
    raise AssertionError("the Mixer render did not settle")


def _only(user, marker: str):
    elements = list(user.find(marker=marker).elements)
    assert len(elements) == 1, f"expected exactly one {marker}, found {len(elements)}"
    return elements[0]


def _count(user, marker: str) -> int:
    try:
        return len(user.find(marker=marker).elements)
    except AssertionError:
        return 0


def _classes(user, marker: str) -> str:
    return str(_only(user, marker).classes)


def _enabled(user, marker: str) -> bool:
    return bool(_only(user, marker).enabled)


def _temp_path(harness: Harness, url: str) -> Path:
    return harness.artifacts.tmp_dir / Path(url).name


async def _set_gain(user, role: str, value: float) -> None:
    _only(user, f"mixer-gain-{role}").set_value(value)
    await asyncio.sleep(0)


async def _wait_new_mix(harness: Harness, previous_key: str, timeout: float = 5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        target = harness.service.mix_preview_target(TRACK_ID)
        if target.status not in ("idle", "rendering") and target.key != previous_key:
            return target
        await asyncio.sleep(0.01)
    raise AssertionError("the Mixer re-render did not settle with a new target")


async def test_the_card_and_toggle_appear_only_for_a_stem_bearing_version(
    harness: Harness,
) -> None:
    async for user, _workspace_page in _open_page(harness):
        await _select_track(user)

        assert _count(user, "mixer-card") == 0
        assert _count(user, "mixer-toggle") == 0

        harness.add_separation()
        await _refresh(user)

        assert _count(user, "mixer-card") == 1
        assert _count(user, "mixer-toggle") == 1
        for role in presentation_roles(FOUR_STEMS):
            if role == "instrumental":
                assert _count(user, f"mixer-row-{role}") == 0
            else:
                assert _count(user, f"mixer-row-{role}") == 1
        assert _only(user, "mixer-stem-vocals").text == "Vocals"

        master = harness.add_master_render()
        await _refresh(user)
        user.find(marker=f"output-tab-{master}").click()
        await asyncio.sleep(0)

        assert _count(user, "mixer-card") == 0
        assert _count(user, "mixer-toggle") == 0

        stems = harness.add_stems_render()
        await _refresh(user)
        user.find(marker=f"output-tab-{stems}").click()
        await asyncio.sleep(0)

        assert _count(user, "mixer-card") == 1
        assert _count(user, "mixer-toggle") == 1


async def test_turning_the_mixer_on_plays_the_temporary_file_in_the_one_player(
    harness: Harness,
) -> None:
    harness.add_separation()
    async for user, workspace_page in _open_page(harness):
        await _select_track(user)
        player = _only(user, "player")

        user.find(marker="mixer-toggle").click()
        target = await _wait_mix(harness)
        await _poll(user, workspace_page)

        assert target.status == "ready"
        assert target.url.startswith("/media/tmp/mix-")
        assert _temp_path(harness, target.url).is_file()
        assert player.props["src"] == target.url
        assert len(user.find(marker="player").elements) == 1
        await user.should_see(marker="now-playing", content="Mixer · Original")
        assert "is-active" in _classes(user, "mixer-toggle")
        assert _only(user, "mixer-toggle").text == "Mixer"


async def test_turning_the_mixer_off_deletes_the_file_and_returns_to_the_dry_row(
    harness: Harness,
) -> None:
    harness.add_separation()
    async for user, workspace_page in _open_page(harness):
        await _select_track(user)
        original = harness.service.preview_targets(TRACK_ID)[0]
        user.find(marker="output-play-original").click()
        user.find(marker="player").trigger("timeupdate", 8.0)

        user.find(marker="mixer-toggle").click()
        target = await _wait_mix(harness)
        await _poll(user, workspace_page)
        assert target.status == "ready"
        path = _temp_path(harness, target.url)
        assert path.is_file()

        user.find(marker="player").trigger("timeupdate", 21.0)
        user.find(marker="mixer-toggle").click()
        await asyncio.sleep(0)

        player = _only(user, "player")
        assert player.props["src"] == original.url
        assert workspace_page._position_s == 21.0
        assert workspace_page._is_playing is True
        assert not path.exists()
        assert harness.service.mix_preview_target(TRACK_ID).status == "idle"
        assert "is-active" not in _classes(user, "mixer-toggle")
        await user.should_see(marker="now-playing", content="Original")


async def test_a_version_switch_turns_the_mixer_off_and_never_plays_a_stale_mix(
    harness: Harness,
) -> None:
    harness.add_separation()
    master = harness.add_master_render()
    async for user, workspace_page in _open_page(harness):
        await _select_track(user)

        user.find(marker="mixer-toggle").click()
        target = await _wait_mix(harness)
        await _poll(user, workspace_page)
        assert target.status == "ready"
        temp = _temp_path(harness, target.url)
        assert temp.is_file()

        user.find(marker=f"output-tab-{master}").click()
        await asyncio.sleep(0)

        assert _count(user, "mixer-card") == 0
        assert _count(user, "mixer-toggle") == 0
        assert harness.service.mix_preview_target(TRACK_ID).status == "idle"
        assert not temp.exists()
        player = _only(user, "player")
        assert player.props["src"] != target.url
        assert player.props["src"] == f"/media/renders/{master}/original_preview.mp3"


def test_the_startup_sweep_deletes_a_leftover_mix(harness: Harness) -> None:
    leftover = harness.artifacts.tmp_dir / "mix-leftover.flac"
    leftover.write_bytes(b"stale mix")

    report = harness.service.sweep_stale()

    assert report.deleted_anything is True
    assert not leftover.exists()


async def test_degraded_preview_hides_the_mixer_and_starts_no_render(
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
    harness.add_separation()

    async for user, _workspace_page in _open_page(harness):
        await _select_track(user)

        await user.should_see(marker="playback-banner")
        assert _count(user, "mixer-card") == 0
        assert _count(user, "mixer-toggle") == 0
        assert harness.media.mix_calls == 0


async def test_a_missing_master_never_renders_a_partial_mix(harness: Harness) -> None:
    harness.add_separation()
    separation = harness.artifacts.find_separation(SOURCE_ID)
    assert separation is not None
    vocals = separation.path_for("vocals")
    assert vocals is not None
    vocals.unlink()

    async for user, _workspace_page in _open_page(harness):
        await _select_track(user)

        assert harness.service.track_outputs(harness.track, "original").has_separation is False
        assert _count(user, "mixer-card") == 0
        assert _count(user, "mixer-toggle") == 0
        assert harness.media.mix_calls == 0
        assert harness.service.mix_preview_target(TRACK_ID).status == "idle"


async def test_each_row_exposes_the_shared_gain_range_and_a_live_readout(harness: Harness) -> None:
    harness.add_separation()
    async for user, _workspace_page in _open_page(harness):
        await _select_track(user)

        for role in FOUR_STEMS:
            slider = _only(user, f"mixer-gain-{role}")
            assert float(slider.props["min"]) == -24
            assert float(slider.props["max"]) == 12
            assert float(slider.props["step"]) == 0.5
            assert float(slider.value) == 0
            assert _only(user, f"mixer-db-{role}").text == "0.0 dB"

        await _set_gain(user, "vocals", -6)
        assert _only(user, "mixer-db-vocals").text == "\u22126.0 dB"
        await _set_gain(user, "drums", 6)
        assert _only(user, "mixer-db-drums").text == "+6.0 dB"
        await _set_gain(user, "bass", 0.5)
        assert _only(user, "mixer-db-bass").text == "+0.5 dB"


async def test_editing_while_off_updates_the_state_without_playback_or_a_render(
    harness: Harness,
) -> None:
    harness.add_separation()
    async for user, workspace_page in _open_page(harness):
        await _select_track(user)

        await _set_gain(user, "vocals", -6)

        assert _only(user, "mixer-db-vocals").text == "\u22126.0 dB"
        assert harness.media.mix_calls == 0
        assert _only(user, "player").props["src"] == ""
        assert workspace_page._is_playing is False
        assert harness.service.mix_preview_target(TRACK_ID).status == "idle"

        # Re-selecting the Track rebuilds the card from the per-Track state.
        await _refresh(user)
        assert float(_only(user, "mixer-gain-vocals").value) == -6
        assert _only(user, "mixer-db-vocals").text == "\u22126.0 dB"

        # Turning the source on later renders the gains already chosen.
        user.find(marker="mixer-toggle").click()
        target = await _wait_mix(harness)
        await _poll(user, workspace_page)
        assert target.status == "ready"
        assert {stem.role: stem.gain_db for stem in harness.media.last_mix or ()}["vocals"] == -6
        assert _only(user, "player").props["src"] == target.url


async def test_reset_returns_every_gain_to_neutral_and_rerenders_when_on(
    harness: Harness,
) -> None:
    harness.add_separation()
    async for user, workspace_page in _open_page(harness):
        await _select_track(user)

        user.find(marker="mixer-toggle").click()
        first = await _wait_mix(harness)
        await _poll(user, workspace_page)
        assert first.status == "ready"

        await _set_gain(user, "vocals", -6)
        await _set_gain(user, "drums", 3)
        shaped = await _wait_new_mix(harness, first.key)
        await _poll(user, workspace_page)
        assert shaped.status == "ready"
        assert {stem.role: stem.gain_db for stem in harness.media.last_mix or ()} == {
            "vocals": -6,
            "drums": 3,
            "bass": 0,
            "other": 0,
        }

        user.find(marker="mixer-reset").click()
        await asyncio.sleep(0)
        reset = await _wait_new_mix(harness, shaped.key)
        await _poll(user, workspace_page)

        assert reset.status == "ready"
        for role in FOUR_STEMS:
            assert float(_only(user, f"mixer-gain-{role}").value) == 0
            assert _only(user, f"mixer-db-{role}").text == "0.0 dB"
        assert {stem.gain_db for stem in harness.media.last_mix or ()} == {0}
        assert harness.media.last_presentation_gain_db == 0
        assert _only(user, "player").props["src"] == reset.url


async def test_a_gain_change_while_on_keeps_the_old_mix_audible_until_the_new_one_is_ready(
    harness: Harness,
) -> None:
    harness.add_separation()
    async for user, workspace_page in _open_page(harness):
        await _select_track(user)

        user.find(marker="mixer-toggle").click()
        first = await _wait_mix(harness)
        await _poll(user, workspace_page)
        assert first.status == "ready"

        user.find(marker="player").trigger("timeupdate", 12.0)
        gate = harness.media.block_mixing()
        calls_before = harness.media.mix_calls
        await _set_gain(user, "vocals", -6)
        deadline = time.monotonic() + 5.0
        while harness.media.mix_calls == calls_before and time.monotonic() < deadline:
            await asyncio.sleep(0.01)
        assert harness.media.mix_calls > calls_before
        await _poll(user, workspace_page)

        assert _only(user, "player").props["src"] == first.url
        assert workspace_page._position_s == 12.0
        assert workspace_page._is_playing is True
        assert _count(user, "mixer-badge-updating") == 1
        assert "is-updating" in _classes(user, "mixer-card")
        assert _enabled(user, "transport-play") is True
        assert _count(user, "job-bar") == 0

        gate.set()
        second = await _wait_new_mix(harness, first.key)
        await _poll(user, workspace_page)

        assert second.status == "ready"
        assert second.url != first.url
        assert _only(user, "player").props["src"] == second.url
        assert workspace_page._position_s == 12.0
        assert workspace_page._is_playing is True
        assert _count(user, "mixer-badge-updating") == 0
        assert "is-updating" not in _classes(user, "mixer-card")
        assert len(user.find(marker="player").elements) == 1
        assert _only(user, "now-playing").text == "Mixer · Original"


async def test_rapid_changes_coalesce_and_only_the_latest_target_is_applied(
    harness: Harness,
) -> None:
    harness.add_separation()
    async for user, workspace_page in _open_page(harness):
        await _select_track(user)

        user.find(marker="mixer-toggle").click()
        first = await _wait_mix(harness)
        await _poll(user, workspace_page)
        assert first.status == "ready"
        user.find(marker="player").trigger("timeupdate", 20.0)

        gate = harness.media.block_mixing()
        calls_before = harness.media.mix_calls
        await _set_gain(user, "vocals", -6)
        deadline = time.monotonic() + 5.0
        while harness.media.mix_calls == calls_before and time.monotonic() < deadline:
            await asyncio.sleep(0.01)
        await _poll(user, workspace_page)

        in_flight = harness.service.mix_preview_target(TRACK_ID)
        assert in_flight.status == "rendering"
        assert in_flight.key == first.key
        assert _only(user, "player").props["src"] == first.url

        await _set_gain(user, "drums", 3)
        await _set_gain(user, "bass", -3)
        gate.set()
        final = await _wait_new_mix(harness, first.key)
        await _poll(user, workspace_page)

        assert final.status == "ready"
        assert final.key != first.key
        assert {stem.role: stem.gain_db for stem in harness.media.last_mix or ()} == {
            "vocals": -6,
            "drums": 3,
            "bass": -3,
            "other": 0,
        }
        assert _only(user, "player").props["src"] == final.url
        assert workspace_page._position_s == 20.0
        assert workspace_page._is_playing is True
        assert _count(user, "job-bar") == 0
        assert _enabled(user, "transport-play") is True
        mixes = [path for path in harness.artifacts.tmp_dir.iterdir() if path.suffix == ".flac"]
        assert mixes == [_temp_path(harness, final.url)]


async def test_a_paused_player_does_not_start_playing_for_a_gain_rerender(
    harness: Harness,
) -> None:
    harness.add_separation()
    async for user, workspace_page in _open_page(harness):
        await _select_track(user)

        user.find(marker="mixer-toggle").click()
        first = await _wait_mix(harness)
        await _poll(user, workspace_page)
        user.find(marker="player").trigger("timeupdate", 9.0)
        user.find(marker="transport-play").click()
        await asyncio.sleep(0)
        assert workspace_page._is_playing is False

        gate = harness.media.block_mixing()
        calls_before = harness.media.mix_calls
        await _set_gain(user, "bass", 3)
        deadline = time.monotonic() + 5.0
        while harness.media.mix_calls == calls_before and time.monotonic() < deadline:
            await asyncio.sleep(0.01)
        await _poll(user, workspace_page)

        assert _only(user, "player").props["src"] == first.url
        assert workspace_page._position_s == 9.0
        assert workspace_page._is_playing is False
        assert _count(user, "mixer-badge-updating") == 1

        gate.set()
        second = await _wait_new_mix(harness, first.key)
        await _poll(user, workspace_page)

        assert _only(user, "player").props["src"] == second.url
        assert workspace_page._position_s == 9.0
        assert workspace_page._is_playing is False
        assert _count(user, "mixer-badge-updating") == 0


async def test_a_failed_render_keeps_the_old_mix_playable_and_retry_recovers(
    harness: Harness,
) -> None:
    harness.add_separation()
    async for user, workspace_page in _open_page(harness):
        await _select_track(user)

        user.find(marker="mixer-toggle").click()
        first = await _wait_mix(harness)
        await _poll(user, workspace_page)
        assert first.status == "ready"
        user.find(marker="player").trigger("timeupdate", 15.0)

        harness.media.fail_mix = StemForgeError(
            errors.MEDIA_ENCODE_FAILED,
            "fake mix failure",
            retryable=True,
        )
        await _set_gain(user, "vocals", -6)
        failed = await _wait_mix(harness)
        await _poll(user, workspace_page)

        assert failed.status == "failed"
        assert failed.error_code == errors.MEDIA_ENCODE_FAILED
        assert failed.key == first.key
        assert failed.url == first.url
        assert _only(user, "player").props["src"] == first.url
        assert workspace_page._position_s == 15.0
        assert workspace_page._is_playing is True
        assert _enabled(user, "transport-play") is True
        assert _count(user, "mixer-error") == 1
        assert _only(user, "mixer-error-headline").text == "Couldn't encode the file."
        assert _only(user, "mixer-retry").text == "Retry"

        harness.media.fail_mix = None
        user.find(marker="mixer-retry").click()
        await asyncio.sleep(0)
        recovered = await _wait_new_mix(harness, first.key)
        await _poll(user, workspace_page)

        assert recovered.status == "ready"
        assert recovered.error_code is None
        assert _count(user, "mixer-error") == 0
        assert _only(user, "player").props["src"] == recovered.url
        assert workspace_page._position_s == 15.0
        assert workspace_page._is_playing is True


async def test_a_failed_first_render_shows_the_error_and_does_not_play_nothing(
    harness: Harness,
) -> None:
    harness.add_separation()
    harness.media.fail_mix = StemForgeError(
        errors.MEDIA_ENCODE_FAILED,
        "fake mix failure",
        retryable=True,
    )
    async for user, workspace_page in _open_page(harness):
        await _select_track(user)

        user.find(marker="mixer-toggle").click()
        failed = await _wait_mix(harness)
        await _poll(user, workspace_page)

        assert failed.status == "failed"
        assert failed.error_code == errors.MEDIA_ENCODE_FAILED
        assert failed.url == ""
        assert _only(user, "player").props["src"] == ""
        assert workspace_page._is_playing is False
        assert _enabled(user, "transport-play") is False
        assert _count(user, "mixer-error") == 1
        assert _only(user, "mixer-error-headline").text == "Couldn't encode the file."
        assert _only(user, "mixer-retry").text == "Retry"
        await user.should_see(marker="now-playing", content="Preview unavailable")

        harness.media.fail_mix = None
        user.find(marker="mixer-retry").click()
        ready = await _wait_mix(harness)
        await _poll(user, workspace_page)

        assert ready.status == "ready"
        assert _count(user, "mixer-error") == 0
        assert _only(user, "player").props["src"] == ready.url
        assert _enabled(user, "transport-play") is True
        await user.should_see(marker="now-playing", content="Mixer · Original")


async def test_gains_survive_a_switch_between_two_stem_bearing_versions(
    harness: Harness,
) -> None:
    harness.add_separation()
    stems = harness.add_stems_render()
    async for user, _workspace_page in _open_page(harness):
        await _select_track(user)

        await _set_gain(user, "vocals", -6)
        await _set_gain(user, "drums", 3)

        user.find(marker=f"output-tab-{stems}").click()
        await asyncio.sleep(0)
        assert float(_only(user, "mixer-gain-vocals").value) == -6
        assert float(_only(user, "mixer-gain-drums").value) == 3
        assert _only(user, "mixer-db-vocals").text == "\u22126.0 dB"

        user.find(marker="output-tab-original").click()
        await asyncio.sleep(0)
        assert float(_only(user, "mixer-gain-vocals").value) == -6
        assert float(_only(user, "mixer-gain-drums").value) == 3
        assert harness.media.mix_calls == 0
