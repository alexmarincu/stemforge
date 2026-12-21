"""Headless Mixer flow: the card, the transport toggle, and the temporary mix.

The page keeps one ``<audio>``. Turning the Mixer on resolves the active
version's Stem masters, renders a temporary file through the injected media
fake, and plays it through that same element; turning it off deletes the file
and returns to the dry row. Every write stays under ``tmp_path``.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace

import pytest
from media_fake import FakeMedia
from nicegui.elements.button import Button
from nicegui.elements.slider import Slider
from nicegui.testing.user_simulation import user_simulation
from waits import SEE_RETRIES, poll_page, settle_ui, wait_until

from stemforge import errors, i18n
from stemforge.application import ServiceEngines, WorkspaceService
from stemforge.artifacts import ArtifactStore
from stemforge.domain.models import OriginKind, Source, SourceMetadata, Track
from stemforge.domain.roles import presentation_roles
from stemforge.domain.waveform import Waveform, waveform_document, waveform_role
from stemforge.domain.workspace import Workspace
from stemforge.errors import StemForgeError
from stemforge.platform import preflight
from stemforge.platform.paths import AppPaths
from stemforge.settings import SettingsStore
from stemforge.ui import formatting, page

pytestmark = pytest.mark.ui

DURATION_S = 42.0
SOURCE_ID = "source-mixer"
TRACK_ID = "track-mixer"
SECOND_SOURCE_ID = "source-mixer-2"
SECOND_TRACK_ID = "track-mixer-2"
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


@pytest.fixture(autouse=True)
def _english_interface(monkeypatch: pytest.MonkeyPatch) -> None:
    """The assertions name English copy explicitly; the host locale never decides."""
    monkeypatch.setattr(i18n, "system_locale", lambda: "en_US.UTF-8")
    assert i18n.set_language("en") == "en"


@dataclass
class Harness:
    root: Path
    media: FakeMedia
    preflight_report: preflight.PreflightReport | None = None
    paths: AppPaths = field(init=False)
    settings: SettingsStore = field(init=False)
    artifacts: ArtifactStore = field(init=False)
    workspace: Workspace = field(init=False)
    service: WorkspaceService = field(init=False)
    context: page.UiContext = field(init=False)
    track: Track = field(init=False)

    def __post_init__(self) -> None:
        self.paths = AppPaths.for_home(self.root / "home").ensure()
        self.settings = SettingsStore(self.paths)
        self.artifacts = ArtifactStore(self.paths)
        self.track = self._add_source()
        self.workspace = Workspace()
        self.workspace.add_track(self.track)
        self.service = WorkspaceService(
            self.settings,
            paths=self.paths,
            artifacts=self.artifacts,
            workspace=self.workspace,
            engines=ServiceEngines(media=self.media),
        )
        self.context = page.UiContext(
            service=self.service,
            dialogs=FakeDialog(),
            preflight=self.preflight_report,
        )

    def _add_source(
        self,
        *,
        source_id: str = SOURCE_ID,
        track_id: str = TRACK_ID,
        title: str = "Song",
    ) -> Track:
        staging = self.artifacts.stage(f"ui-mixer-source-{source_id}")
        canonical = b"canonical-audio"
        preview = b"source-preview"
        waveform = json.dumps(
            waveform_document(Waveform(duration_s=DURATION_S, peaks=(0.4,) * 1_000))
        ).encode()
        (staging / "canonical.wav").write_bytes(canonical)
        (staging / "original_preview.mp3").write_bytes(preview)
        (staging / "original_waveform.json").write_bytes(waveform)
        source = self.artifacts.commit_source(
            staging,
            source_id,
            {
                "schema_version": 1,
                "kind": "source",
                "source_id": source_id,
                "metadata": {"title": title, "duration_s": DURATION_S},
                "files": [
                    _entry("canonical.wav", "canonical", canonical),
                    _entry("original_preview.mp3", "preview", preview),
                    _entry(
                        "original_waveform.json",
                        waveform_role("original"),
                        waveform,
                    ),
                ],
            },
        )
        preview_path = source.path_for("preview")
        assert preview_path is not None
        return Track(
            track_id=track_id,
            source=Source(
                source_id=source_id,
                origin=f"/music/{title.lower()}.wav",
                origin_kind=OriginKind.FILE,
                metadata=SourceMetadata(title=title, duration_s=DURATION_S),
                preview_path=preview_path,
            ),
            title=title,
        )

    def add_track(
        self,
        *,
        source_id: str = SECOND_SOURCE_ID,
        track_id: str = SECOND_TRACK_ID,
        title: str = "Second",
    ) -> Track:
        """Add a Track the page has never selected, so its Mixer starts fresh."""
        track = self._add_source(source_id=source_id, track_id=track_id, title=title)
        self.workspace.add_track(track)
        return track

    def add_separation(
        self,
        *,
        source_id: str = SOURCE_ID,
        stems: Sequence[str] = FOUR_STEMS,
        version: str = "v1",
    ) -> None:
        """Commit real ``{role}.wav`` masters plus their MP3 previews."""
        staging = self.artifacts.stage(f"ui-mixer-separation-{source_id}-{version}")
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

    def add_master_render(self, *, source_id: str = SOURCE_ID, key: str = "render-master") -> str:
        staging = self.artifacts.stage(f"ui-mixer-{source_id}-{key}")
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
                "source_id": source_id,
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
        self,
        *,
        source_id: str = SOURCE_ID,
        key: str = "render-stems",
        stems: Sequence[str] = FOUR_STEMS,
    ) -> str:
        staging = self.artifacts.stage(f"ui-mixer-{source_id}-{key}")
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
                            f"{source_id}-{key}-{role}-master".encode()
                        ).hexdigest(),
                    }
                    for role in stems
                ],
            },
        )
        return key

    def drop_master_file_entry(self, key: str, role: str) -> None:
        """Leave a Stem advertised by the manifest but without a master file."""
        artifact = self.artifacts.find_render(key)
        assert artifact is not None
        payload = json.loads(artifact.manifest_path.read_text(encoding="utf-8"))
        payload["files"] = [
            entry
            for entry in payload["files"]
            if not (
                isinstance(entry, Mapping)
                and entry.get("role") == role
                and entry.get("path") == f"{role}.wav"
            )
        ]
        artifact.manifest_path.write_text(json.dumps(payload), encoding="utf-8")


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


async def _select_track(user, track_id: str = TRACK_ID) -> None:
    await user.should_see(marker=f"track-row-{track_id}", retries=SEE_RETRIES)
    user.find(marker=f"track-row-{track_id}").click()
    await settle_ui()
    await user.should_see(marker="track-detail", retries=SEE_RETRIES)


async def _refresh(user, track_id: str = TRACK_ID) -> None:
    user.find(marker=f"track-row-{track_id}").click()
    await settle_ui()
    await user.should_see(marker="track-detail", retries=SEE_RETRIES)


async def _wait_mix(harness: Harness, track_id: str = TRACK_ID, timeout: float = 5.0):
    target = harness.service.mix_preview_target(track_id)

    def settled() -> bool:
        nonlocal target
        target = harness.service.mix_preview_target(track_id)
        return target.status != "rendering"

    await wait_until(settled, timeout=timeout, message="the Mixer render did not settle")
    return target


def _snapshot(
    job_id: str,
    state: str,
    *,
    error_code: str | None = None,
    error_detail: str | None = None,
    retryable: bool = False,
) -> SimpleNamespace:
    """The fields ``_finish_separation_job`` reads from a finished Job."""
    return SimpleNamespace(
        job_id=job_id,
        state=SimpleNamespace(value=state),
        error_code=error_code,
        error_detail=error_detail,
        retryable=retryable,
        error_context={},
        log_path=None,
    )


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
    await settle_ui()


async def _wait_new_mix(
    harness: Harness,
    previous_key: str,
    track_id: str = TRACK_ID,
    timeout: float = 5.0,
):
    target = harness.service.mix_preview_target(track_id)

    def settled() -> bool:
        nonlocal target
        target = harness.service.mix_preview_target(track_id)
        return target.status not in ("idle", "rendering") and target.key != previous_key

    await wait_until(
        settled,
        timeout=timeout,
        message="the Mixer re-render did not settle with a new target",
    )
    return target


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
        await poll_page(user, workspace_page)

        assert target.status == "ready"
        assert target.url.startswith("/media/tmp/mix-")
        assert _temp_path(harness, target.url).is_file()
        assert player.props["src"] == target.url
        assert len(user.find(marker="player").elements) == 1
        await user.should_see(marker="now-playing", content="Mixer · Original")
        assert "is-active" in _classes(user, "mixer-toggle")
        assert _only(user, "mixer-toggle").text == "Mixer"
        assert "is-mix" in _classes(user, "waveform")
        assert _only(user, "waveform").props["data-peaks"]


async def test_enabling_the_mixer_keeps_the_dry_rows_position_and_play_state(
    harness: Harness,
) -> None:
    harness.add_separation()
    async for user, workspace_page in _open_page(harness):
        await _select_track(user)
        original = harness.service.preview_targets(TRACK_ID)[0]

        user.find(marker="output-play-original").click()
        user.find(marker="player").trigger("timeupdate", 18.0)
        await asyncio.sleep(0)

        user.find(marker="mixer-toggle").click()
        target = await _wait_mix(harness)
        await poll_page(user, workspace_page)

        assert target.status == "ready"
        assert target.url != original.url
        assert _only(user, "player").props["src"] == target.url
        assert workspace_page._position_s == 18.0
        assert workspace_page._is_playing is True
        await user.should_see(marker="now-playing", content="Mixer · Original")


async def test_a_row_play_turns_the_mixer_off_and_stays_dry(harness: Harness) -> None:
    harness.add_separation()
    async for user, workspace_page in _open_page(harness):
        await _select_track(user)
        await _set_gain(user, "vocals", -6)

        user.find(marker="mixer-toggle").click()
        target = await _wait_mix(harness)
        await poll_page(user, workspace_page)
        assert target.status == "ready"
        temp = _temp_path(harness, target.url)
        assert temp.is_file()
        assert "is-active" in _classes(user, "mixer-toggle")

        original = harness.service.preview_targets(TRACK_ID)[0]
        user.find(marker="output-play-original").click()
        await asyncio.sleep(0)

        assert TRACK_ID not in workspace_page._mixer_on
        assert _only(user, "player").props["src"] == original.url
        assert workspace_page._is_playing is True
        assert harness.service.mix_preview_target(TRACK_ID).status == "idle"
        assert not temp.exists()
        assert "is-active" not in _classes(user, "mixer-toggle")
        assert float(_only(user, "mixer-gain-vocals").value) == -6
        await user.should_see(marker="now-playing", content="Original")

        await poll_page(user, workspace_page)
        assert TRACK_ID not in workspace_page._mixer_on
        assert _only(user, "player").props["src"] == original.url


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
        await poll_page(user, workspace_page)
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


async def test_a_paused_version_switch_keeps_the_new_mix_paused_at_the_reset_position(
    harness: Harness,
) -> None:
    harness.add_separation()
    stems = harness.add_stems_render()
    async for user, workspace_page in _open_page(harness):
        await _select_track(user)

        user.find(marker="mixer-toggle").click()
        first = await _wait_mix(harness)
        await poll_page(user, workspace_page)
        assert first.status == "ready"

        user.find(marker="player").trigger("timeupdate", 12.0)
        user.find(marker="transport-play").click()
        await asyncio.sleep(0)
        assert workspace_page._is_playing is False

        user.find(marker=f"output-tab-{stems}").click()
        await asyncio.sleep(0)
        second = await _wait_new_mix(harness, first.key)
        await poll_page(user, workspace_page)

        assert second.status == "ready"
        assert second.url != first.url
        assert _only(user, "player").props["src"] == second.url
        assert workspace_page._position_s == 0.0
        assert workspace_page._is_playing is False


async def test_a_switch_between_stem_bearing_versions_keeps_the_source_and_gains(
    harness: Harness,
) -> None:
    harness.add_separation()
    stems = harness.add_stems_render()
    async for user, workspace_page in _open_page(harness):
        await _select_track(user)
        await _set_gain(user, "vocals", -6)
        await _set_gain(user, "drums", 3)

        user.find(marker="mixer-toggle").click()
        first = await _wait_mix(harness)
        await poll_page(user, workspace_page)
        assert first.status == "ready"
        user.find(marker="player").trigger("timeupdate", 12.0)

        user.find(marker=f"output-tab-{stems}").click()
        await asyncio.sleep(0)

        assert _count(user, "mixer-card") == 1
        assert "is-active" in _classes(user, "mixer-toggle")
        assert float(_only(user, "mixer-gain-vocals").value) == -6
        assert float(_only(user, "mixer-gain-drums").value) == 3

        second = await _wait_new_mix(harness, first.key)
        await poll_page(user, workspace_page)

        assert second.status == "ready"
        assert second.url != first.url
        assert _only(user, "player").props["src"] == second.url
        assert workspace_page._is_playing is True
        assert workspace_page._position_s == 0.0
        assert {stem.role: stem.gain_db for stem in harness.media.last_mix or ()} == {
            "vocals": -6,
            "drums": 3,
            "bass": 0,
            "other": 0,
        }
        assert not _temp_path(harness, first.url).exists()


async def test_a_version_without_stems_turns_the_mixer_off_but_keeps_the_gains(
    harness: Harness,
) -> None:
    harness.add_separation()
    master = harness.add_master_render()
    async for user, workspace_page in _open_page(harness):
        await _select_track(user)
        await _set_gain(user, "vocals", -6)
        await _set_gain(user, "drums", 3)

        user.find(marker="mixer-toggle").click()
        target = await _wait_mix(harness)
        await poll_page(user, workspace_page)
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

        user.find(marker="output-tab-original").click()
        await asyncio.sleep(0)

        assert _count(user, "mixer-card") == 1
        assert _count(user, "mixer-toggle") == 1
        assert "is-active" not in _classes(user, "mixer-toggle")
        assert float(_only(user, "mixer-gain-vocals").value) == -6
        assert float(_only(user, "mixer-gain-drums").value) == 3

        user.find(marker="mixer-toggle").click()
        restored = await _wait_mix(harness)
        await poll_page(user, workspace_page)
        assert restored.status == "ready"
        assert {stem.role: stem.gain_db for stem in harness.media.last_mix or ()} == {
            "vocals": -6,
            "drums": 3,
            "bass": 0,
            "other": 0,
        }


async def test_ab_turns_the_mixer_off_and_the_next_enable_restores_the_gains(
    harness: Harness,
) -> None:
    harness.add_separation()
    stems = harness.add_stems_render()
    async for user, workspace_page in _open_page(harness):
        await _select_track(user)
        await _set_gain(user, "vocals", -6)
        await _set_gain(user, "drums", 3)

        user.find(marker="mixer-toggle").click()
        target = await _wait_mix(harness)
        await poll_page(user, workspace_page)
        assert target.status == "ready"

        user.find(marker="ab-preview").click()
        await asyncio.sleep(0)

        assert workspace_page._active_key[TRACK_ID] == stems
        assert _count(user, "mixer-card") == 1
        assert "is-active" not in _classes(user, "mixer-toggle")
        assert harness.service.mix_preview_target(TRACK_ID).status == "idle"
        assert float(_only(user, "mixer-gain-vocals").value) == -6
        assert float(_only(user, "mixer-gain-drums").value) == 3

        user.find(marker="mixer-toggle").click()
        restored = await _wait_mix(harness)
        await poll_page(user, workspace_page)

        assert restored.status == "ready"
        assert _only(user, "player").props["src"] == restored.url
        assert {stem.role: stem.gain_db for stem in harness.media.last_mix or ()} == {
            "vocals": -6,
            "drums": 3,
            "bass": 0,
            "other": 0,
        }


async def test_a_successful_separation_resets_the_gains_and_turns_the_source_off(
    harness: Harness,
) -> None:
    harness.add_separation()
    async for user, workspace_page in _open_page(harness):
        await _select_track(user)
        await _set_gain(user, "vocals", -6)
        await _set_gain(user, "drums", 3)

        user.find(marker="mixer-toggle").click()
        target = await _wait_mix(harness)
        await poll_page(user, workspace_page)
        assert target.status == "ready"

        harness.add_separation(stems=SIX_STEMS, version="v6")
        with user:
            workspace_page._separation_job_started("job-separation", "separate", TRACK_ID)
            workspace_page._finish_separation_job(_snapshot("job-separation", "succeeded"))
        await asyncio.sleep(0)

        assert _count(user, "mixer-card") == 1
        assert "is-active" not in _classes(user, "mixer-toggle")
        assert harness.service.mix_preview_target(TRACK_ID).status == "idle"
        for role in SIX_STEMS:
            assert float(_only(user, f"mixer-gain-{role}").value) == 0
            assert _only(user, f"mixer-db-{role}").text == "0.0 dB"


@pytest.mark.parametrize("outcome", ["failed", "cancelled"])
async def test_a_failed_or_cancelled_separation_keeps_the_mixer_state(
    harness: Harness,
    outcome: str,
) -> None:
    harness.add_separation()
    async for user, workspace_page in _open_page(harness):
        await _select_track(user)
        await _set_gain(user, "vocals", -6)
        await _set_gain(user, "drums", 3)

        user.find(marker="mixer-toggle").click()
        target = await _wait_mix(harness)
        await poll_page(user, workspace_page)
        assert target.status == "ready"

        with user:
            workspace_page._separation_job_started("job-separation", "separate", TRACK_ID)
            workspace_page._finish_separation_job(
                _snapshot(
                    "job-separation",
                    outcome,
                    error_code="separation.engine_error" if outcome == "failed" else None,
                    error_detail="reason=fake" if outcome == "failed" else None,
                    retryable=True,
                )
            )
        await asyncio.sleep(0)

        assert "is-active" in _classes(user, "mixer-toggle")
        assert float(_only(user, "mixer-gain-vocals").value) == -6
        assert float(_only(user, "mixer-gain-drums").value) == 3
        assert harness.service.mix_preview_target(TRACK_ID).status == "ready"


async def test_a_track_switch_suspends_and_reselecting_restores_the_mix(
    harness: Harness,
) -> None:
    harness.add_separation()
    harness.add_track()
    harness.add_separation(source_id=SECOND_SOURCE_ID, version="second")
    async for user, workspace_page in _open_page(harness):
        await _select_track(user)
        await _set_gain(user, "vocals", -6)

        user.find(marker="mixer-toggle").click()
        target = await _wait_mix(harness)
        await poll_page(user, workspace_page)
        assert target.status == "ready"
        temp = _temp_path(harness, target.url)
        assert temp.is_file()

        await _select_track(user, SECOND_TRACK_ID)
        await poll_page(user, workspace_page)

        assert harness.service.mix_preview_target(TRACK_ID).status == "idle"
        assert not temp.exists()
        assert _count(user, "mixer-card") == 1
        assert "is-active" not in _classes(user, "mixer-toggle")
        for role in FOUR_STEMS:
            assert float(_only(user, f"mixer-gain-{role}").value) == 0

        await _select_track(user, TRACK_ID)
        restored = await _wait_mix(harness)
        await poll_page(user, workspace_page)

        assert restored.status == "ready"
        assert "is-active" in _classes(user, "mixer-toggle")
        assert float(_only(user, "mixer-gain-vocals").value) == -6
        assert _only(user, "player").props["src"] == restored.url
        assert workspace_page._is_playing is True


async def test_six_to_four_to_six_shares_roles_and_defaults_absent_ones_to_neutral(
    harness: Harness,
) -> None:
    harness.add_separation(stems=SIX_STEMS)
    four = harness.add_stems_render(stems=FOUR_STEMS)
    async for user, _workspace_page in _open_page(harness):
        await _select_track(user)

        await _set_gain(user, "vocals", -6)
        await _set_gain(user, "drums", 3)
        await _set_gain(user, "guitar", -9)

        user.find(marker=f"output-tab-{four}").click()
        await asyncio.sleep(0)

        for role in FOUR_STEMS:
            assert _count(user, f"mixer-row-{role}") == 1
        assert _count(user, "mixer-row-guitar") == 0
        assert _count(user, "mixer-row-piano") == 0
        assert float(_only(user, "mixer-gain-vocals").value) == -6
        assert float(_only(user, "mixer-gain-drums").value) == 3

        user.find(marker="output-tab-original").click()
        await asyncio.sleep(0)

        for role in SIX_STEMS:
            assert _count(user, f"mixer-row-{role}") == 1
        assert float(_only(user, "mixer-gain-vocals").value) == -6
        assert float(_only(user, "mixer-gain-guitar").value) == -9
        assert float(_only(user, "mixer-gain-piano").value) == 0

        user.find(marker=f"output-tab-{four}").click()
        await asyncio.sleep(0)
        assert _count(user, "mixer-row-guitar") == 0
        assert float(_only(user, "mixer-gain-vocals").value) == -6


async def test_roles_added_by_a_six_stem_version_start_neutral(harness: Harness) -> None:
    harness.add_separation(stems=FOUR_STEMS)
    six = harness.add_stems_render(stems=SIX_STEMS)
    async for user, _workspace_page in _open_page(harness):
        await _select_track(user)
        await _set_gain(user, "vocals", -6)

        user.find(marker=f"output-tab-{six}").click()
        await asyncio.sleep(0)

        for role in SIX_STEMS:
            assert _count(user, f"mixer-row-{role}") == 1
        assert float(_only(user, "mixer-gain-vocals").value) == -6
        assert float(_only(user, "mixer-gain-guitar").value) == 0
        assert float(_only(user, "mixer-gain-piano").value) == 0

        user.find(marker="output-tab-original").click()
        await asyncio.sleep(0)

        assert _count(user, "mixer-row-guitar") == 0
        assert float(_only(user, "mixer-gain-vocals").value) == -6


def test_the_startup_sweep_deletes_a_leftover_mix(harness: Harness) -> None:
    leftover = harness.artifacts.tmp_dir / "mix-leftover.flac"
    leftover.write_bytes(b"stale mix")

    report = harness.service.sweep_stale()

    assert report.deleted_anything is True
    assert not leftover.exists()


async def test_degraded_preview_keeps_the_mixer_editable_and_starts_no_render(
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
        await user.should_see(content=i18n.t("error.preflight.preview_unavailable.headline"))
        await user.should_see(content=i18n.t("error.preflight.preview_unavailable.action"))
        assert _count(user, "mixer-card") == 1
        assert _count(user, "mixer-toggle") == 0
        assert _count(user, "mixer-unavailable") == 0
        assert _count(user, "mixer-export") == 1
        assert _enabled(user, "mixer-export") is True
        for role in FOUR_STEMS:
            assert "disabled" not in _only(user, f"mixer-gain-{role}").props
        assert harness.media.mix_calls == 0
        assert harness.service.mix_preview_target(TRACK_ID).status == "idle"


async def test_a_missing_master_disables_the_mixer_and_shows_the_separation_repair(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    harness.add_separation()
    separation = harness.artifacts.find_separation(SOURCE_ID)
    assert separation is not None
    vocals = separation.path_for("vocals")
    assert vocals is not None
    vocals.unlink()

    async for user, workspace_page in _open_page(harness):
        await _select_track(user)

        assert harness.service.track_outputs(harness.track, "original").has_separation is False
        assert _count(user, "mixer-card") == 1
        assert _count(user, "mixer-toggle") == 1
        assert _enabled(user, "mixer-toggle") is False
        assert _count(user, "mixer-export") == 1
        assert _enabled(user, "mixer-export") is False
        assert _count(user, "mixer-unavailable") == 1
        assert "sf-output-repair" in _classes(user, "mixer-unavailable")
        assert "sf-mixer-unavailable" not in _classes(user, "mixer-unavailable")
        assert "sf-mixer-repair" not in _classes(user, "mixer-repair")
        assert "is-unavailable" in _classes(user, "mixer-card")
        assert _only(user, "mixer-repair-copy").text == i18n.t("page.outputs_repair_separate")
        assert _only(user, "mixer-repair").text == i18n.t("page.outputs_repair_separate_action")
        assert _only(user, "mixer-repair").props["aria-label"] == i18n.t(
            "page.outputs_repair_separate_action"
        )
        assert harness.media.mix_calls == 0
        assert harness.service.mix_preview_target(TRACK_ID).status == "idle"
        assert list(harness.artifacts.tmp_dir.iterdir()) == []

        requested: list[str] = []
        monkeypatch.setattr(
            workspace_page._separation,
            "request_separation",
            lambda track, calls=requested: calls.append(track.track_id),
        )
        user.find(marker="mixer-repair").click()
        await asyncio.sleep(0)

        assert requested == [TRACK_ID]


async def test_a_stems_render_missing_a_master_shows_the_render_repair(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    harness.add_separation()
    stems = harness.add_stems_render()
    harness.drop_master_file_entry(stems, "vocals")

    async for user, workspace_page in _open_page(harness):
        await _select_track(user)
        user.find(marker=f"output-tab-{stems}").click()
        await asyncio.sleep(0)

        assert _count(user, "mixer-card") == 1
        assert _count(user, "mixer-toggle") == 1
        assert _enabled(user, "mixer-toggle") is False
        assert _count(user, "mixer-unavailable") == 1
        assert _only(user, "mixer-repair-copy").text == i18n.t("page.outputs_repair_render")
        assert _only(user, "mixer-repair").text == i18n.t("page.outputs_repair_render_action")
        assert _only(user, "mixer-repair").props["aria-label"] == i18n.t(
            "page.outputs_repair_render_action"
        )
        assert harness.media.mix_calls == 0
        assert harness.service.mix_preview_target(TRACK_ID).status == "idle"
        assert list(harness.artifacts.tmp_dir.iterdir()) == []

        rendered: list[tuple[str, str]] = []
        monkeypatch.setattr(
            workspace_page,
            "_rerender",
            lambda track, version, calls=rendered: calls.append((track.track_id, version.key)),
        )
        user.find(marker="mixer-repair").click()
        await asyncio.sleep(0)

        assert rendered == [(TRACK_ID, stems)]


async def test_a_master_that_disappears_while_playing_stops_the_mix(
    harness: Harness,
) -> None:
    harness.add_separation()
    async for user, workspace_page in _open_page(harness):
        await _select_track(user)
        user.find(marker="mixer-toggle").click()
        target = await _wait_mix(harness)
        await poll_page(user, workspace_page)
        assert target.status == "ready"
        temp = _temp_path(harness, target.url)
        assert temp.is_file()

        separation = harness.artifacts.find_separation(SOURCE_ID)
        assert separation is not None
        vocals = separation.path_for("vocals")
        assert vocals is not None
        vocals.unlink()

        await poll_page(user, workspace_page)

        assert harness.service.mix_preview_target(TRACK_ID).status == "idle"
        assert not temp.exists()
        assert _only(user, "player").props["src"] != target.url
        assert _count(user, "mixer-unavailable") == 1
        assert _enabled(user, "mixer-toggle") is False


async def test_a_player_error_on_a_mixer_source_stops_the_mixer(harness: Harness) -> None:
    harness.add_separation()
    async for user, workspace_page in _open_page(harness):
        await _select_track(user)
        await _set_gain(user, "vocals", -6)

        user.find(marker="mixer-toggle").click()
        target = await _wait_mix(harness)
        await poll_page(user, workspace_page)
        assert target.status == "ready"
        temp = _temp_path(harness, target.url)
        assert temp.is_file()

        user.find(marker="player").trigger("error")
        await asyncio.sleep(0)

        assert TRACK_ID not in workspace_page._mixer_on
        assert harness.service.mix_preview_target(TRACK_ID).status == "idle"
        assert not temp.exists()
        assert _only(user, "player").props["src"] != target.url
        assert "is-active" not in _classes(user, "mixer-toggle")
        assert float(_only(user, "mixer-gain-vocals").value) == -6
        await user.should_see(marker="now-playing", content="Original")

        await poll_page(user, workspace_page)
        assert TRACK_ID not in workspace_page._mixer_on
        assert _only(user, "player").props["src"] != target.url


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
        await poll_page(user, workspace_page)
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
        await poll_page(user, workspace_page)
        assert first.status == "ready"

        await _set_gain(user, "vocals", -6)
        await _set_gain(user, "drums", 3)
        shaped = await _wait_new_mix(harness, first.key)
        await poll_page(user, workspace_page)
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
        await poll_page(user, workspace_page)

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
        await poll_page(user, workspace_page)
        assert first.status == "ready"

        user.find(marker="player").trigger("timeupdate", 12.0)
        gate = harness.media.block_mixing()
        calls_before = harness.media.mix_calls
        await _set_gain(user, "vocals", -6)
        await wait_until(
            lambda calls_before=calls_before: harness.media.mix_calls > calls_before,
            message="the Mixer did not start a rerender",
        )
        assert harness.media.mix_calls > calls_before
        await poll_page(user, workspace_page)

        assert _only(user, "player").props["src"] == first.url
        assert workspace_page._position_s == 12.0
        assert workspace_page._is_playing is True
        assert _count(user, "mixer-badge-updating") == 1
        assert "is-updating" in _classes(user, "mixer-card")
        assert _enabled(user, "transport-play") is True
        assert _count(user, "job-bar") == 0

        gate.set()
        second = await _wait_new_mix(harness, first.key)
        await poll_page(user, workspace_page)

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
        await poll_page(user, workspace_page)
        assert first.status == "ready"
        user.find(marker="player").trigger("timeupdate", 20.0)

        gate = harness.media.block_mixing()
        calls_before = harness.media.mix_calls
        await _set_gain(user, "vocals", -6)
        await wait_until(
            lambda calls_before=calls_before: harness.media.mix_calls > calls_before,
            message="the Mixer did not start a rerender",
        )
        await poll_page(user, workspace_page)

        in_flight = harness.service.mix_preview_target(TRACK_ID)
        assert in_flight.status == "rendering"
        assert in_flight.key == first.key
        assert _only(user, "player").props["src"] == first.url

        await _set_gain(user, "drums", 3)
        await _set_gain(user, "bass", -3)
        gate.set()
        final = await _wait_new_mix(harness, first.key)
        await poll_page(user, workspace_page)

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
        await poll_page(user, workspace_page)
        user.find(marker="player").trigger("timeupdate", 9.0)
        user.find(marker="transport-play").click()
        await asyncio.sleep(0)
        assert workspace_page._is_playing is False

        gate = harness.media.block_mixing()
        calls_before = harness.media.mix_calls
        await _set_gain(user, "bass", 3)
        await wait_until(
            lambda calls_before=calls_before: harness.media.mix_calls > calls_before,
            message="the Mixer did not start a rerender",
        )
        await poll_page(user, workspace_page)

        assert _only(user, "player").props["src"] == first.url
        assert workspace_page._position_s == 9.0
        assert workspace_page._is_playing is False
        assert _count(user, "mixer-badge-updating") == 1

        gate.set()
        second = await _wait_new_mix(harness, first.key)
        await poll_page(user, workspace_page)

        assert _only(user, "player").props["src"] == second.url
        assert workspace_page._position_s == 9.0
        assert workspace_page._is_playing is False
        assert _count(user, "mixer-badge-updating") == 0


async def test_a_failed_render_keeps_the_old_mix_playable_and_retry_recovers(
    harness: Harness, spoken: list[tuple[str, bool]]
) -> None:
    harness.add_separation()
    async for user, workspace_page in _open_page(harness):
        await _select_track(user)

        user.find(marker="mixer-toggle").click()
        first = await _wait_mix(harness)
        await poll_page(user, workspace_page)
        assert first.status == "ready"
        user.find(marker="player").trigger("timeupdate", 15.0)

        harness.media.fail_mix = StemForgeError(
            errors.MEDIA_ENCODE_FAILED,
            "fake mix failure",
            retryable=True,
        )
        await _set_gain(user, "vocals", -6)
        failed = await _wait_mix(harness)
        await poll_page(user, workspace_page)

        assert failed.status == "failed"
        assert failed.error_code == errors.MEDIA_ENCODE_FAILED
        assert failed.key == first.key
        assert failed.url == first.url
        assert _only(user, "player").props["src"] == first.url
        assert workspace_page._position_s == 15.0
        assert workspace_page._is_playing is True
        assert _enabled(user, "transport-play") is True
        assert _count(user, "mixer-error") == 1
        assert _only(user, "mixer-error").props.get("role") == "alert"
        assert _only(user, "mixer-error-headline").text == "Couldn't encode the file."
        assert _only(user, "mixer-retry").text == "Retry"
        assert _only(user, "mixer-retry").props["aria-label"] == "Retry"
        expected = formatting.copy_for(errors.MEDIA_ENCODE_FAILED).sentence
        assert [item for item in spoken if item[1]] == [(expected, True)]

        harness.media.fail_mix = None
        user.find(marker="mixer-retry").click()
        await asyncio.sleep(0)
        recovered = await _wait_new_mix(harness, first.key)
        await poll_page(user, workspace_page)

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
        await poll_page(user, workspace_page)

        assert failed.status == "failed"
        assert failed.error_code == errors.MEDIA_ENCODE_FAILED
        assert failed.url == ""
        assert _only(user, "player").props["src"] == ""
        assert workspace_page._is_playing is False
        assert _enabled(user, "transport-play") is False
        assert _count(user, "mixer-error") == 1
        assert _only(user, "mixer-error").props.get("role") == "alert"
        assert _only(user, "mixer-error-headline").text == "Couldn't encode the file."
        assert _only(user, "mixer-retry").text == "Retry"
        assert _only(user, "mixer-retry").props["aria-label"] == "Retry"
        await user.should_see(marker="now-playing", content="Preview unavailable")

        harness.media.fail_mix = None
        user.find(marker="mixer-retry").click()
        ready = await _wait_mix(harness)
        await poll_page(user, workspace_page)

        assert ready.status == "ready"
        assert _count(user, "mixer-error") == 0
        assert _only(user, "player").props["src"] == ready.url
        assert _enabled(user, "transport-play") is True
        await user.should_see(marker="now-playing", content="Mixer · Original")


async def test_a_failed_render_after_a_version_switch_does_not_restore_the_old_mix(
    harness: Harness,
) -> None:
    harness.add_separation()
    stems = harness.add_stems_render()
    async for user, workspace_page in _open_page(harness):
        await _select_track(user)

        user.find(marker="mixer-toggle").click()
        first = await _wait_mix(harness)
        await poll_page(user, workspace_page)
        assert first.status == "ready"
        old_temp = _temp_path(harness, first.url)
        assert old_temp.is_file()

        harness.media.fail_mix = StemForgeError(
            errors.MEDIA_ENCODE_FAILED,
            "fake mix failure",
            retryable=True,
        )
        user.find(marker=f"output-tab-{stems}").click()
        await asyncio.sleep(0)
        failed = await _wait_mix(harness)
        await poll_page(user, workspace_page)

        assert failed.status == "failed"
        assert failed.error_code == errors.MEDIA_ENCODE_FAILED
        assert failed.key == ""
        assert failed.url == ""
        assert not old_temp.exists()
        assert _only(user, "player").props["src"] != first.url
        assert _count(user, "mixer-error") == 1
        assert "is-active" in _classes(user, "mixer-toggle")
        await user.should_see(marker="now-playing", content="Preview unavailable")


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


async def test_each_row_exposes_mute_and_solo_toggles_with_pressed_state(
    harness: Harness,
) -> None:
    harness.add_separation()
    async for user, _workspace_page in _open_page(harness):
        await _select_track(user)

        for role, stem in (
            ("vocals", "Vocals"),
            ("drums", "Drums"),
            ("bass", "Bass"),
            ("other", "Other"),
        ):
            mute = _only(user, f"mixer-mute-{role}")
            solo = _only(user, f"mixer-solo-{role}")
            assert mute.text == "M"
            assert solo.text == "S"
            assert mute.props["aria-label"] == f"Mute {stem}"
            assert solo.props["aria-label"] == f"Solo {stem}"
            assert mute.props["aria-pressed"] == "false"
            assert solo.props["aria-pressed"] == "false"


async def test_every_mixer_and_transport_control_has_an_accessible_name(
    harness: Harness,
) -> None:
    harness.add_separation()
    async for user, workspace_page in _open_page(harness):
        await _select_track(user)

        assert _only(user, "seek").props["aria-label"] == "Playback position"

        for role, stem in (
            ("vocals", "Vocals"),
            ("drums", "Drums"),
            ("bass", "Bass"),
            ("other", "Other"),
        ):
            assert _only(user, f"mixer-gain-{role}").props["aria-label"] == (
                f"Mixer gain for {stem}"
            )
            # The readout must keep its value as the accessible name, not lose it
            # to a label that repeats the slider's name.
            assert "aria-label" not in _only(user, f"mixer-db-{role}").props

        assert _only(user, "mixer-reset").props["aria-label"] == "Reset"
        mixdown = _only(user, "mixer-export")
        assert mixdown.props["aria-label"] == i18n.t("page.mixer_export_mixdown")
        assert mixdown.text == i18n.t("page.mixer_export_mixdown")
        assert "disabled" not in mixdown.props
        toggle = _only(user, "mixer-toggle")
        assert toggle.props["aria-label"] == "Mixer"
        assert toggle.props["aria-pressed"] == "false"

        user.find(marker="mixer-toggle").click()
        await _wait_mix(harness)
        await poll_page(user, workspace_page)

        assert _only(user, "mixer-toggle").props["aria-pressed"] == "true"


async def test_the_mixer_rows_keep_presentation_order_and_standard_controls(
    harness: Harness,
) -> None:
    harness.add_separation(stems=SIX_STEMS)
    async for user, _workspace_page in _open_page(harness):
        await _select_track(user)

        card = _only(user, "mixer-card")
        positions: dict[str, int] = {}
        controls = {}
        for index, element in enumerate(card.descendants(include_self=True)):
            for marker in element._markers:
                positions.setdefault(marker, index)
                controls[marker] = element

        rows = [role for role in presentation_roles(SIX_STEMS) if role != "instrumental"]
        row_positions = [positions[f"mixer-row-{role}"] for role in rows]
        assert row_positions == sorted(row_positions)
        assert _count(user, "mixer-row-instrumental") == 0

        for role in rows:
            order = (
                f"mixer-row-{role}",
                f"mixer-stem-{role}",
                f"mixer-mute-{role}",
                f"mixer-solo-{role}",
                f"mixer-gain-{role}",
                f"mixer-db-{role}",
            )
            assert [positions[marker] for marker in order] == sorted(
                positions[marker] for marker in order
            )
            assert isinstance(controls[f"mixer-mute-{role}"], Button)
            assert isinstance(controls[f"mixer-solo-{role}"], Button)
            assert isinstance(controls[f"mixer-gain-{role}"], Slider)
            for marker in (f"mixer-mute-{role}", f"mixer-solo-{role}", f"mixer-gain-{role}"):
                assert "tabindex" not in controls[marker].props


async def _click_toggle(user, marker: str) -> None:
    user.find(marker=marker).click()
    await settle_ui()


async def test_mute_and_solo_are_mutually_exclusive_and_multiple_solos_are_allowed(
    harness: Harness,
) -> None:
    harness.add_separation()
    async for user, _workspace_page in _open_page(harness):
        await _select_track(user)

        await _click_toggle(user, "mixer-mute-vocals")
        assert _only(user, "mixer-mute-vocals").props["aria-pressed"] == "true"
        assert _only(user, "mixer-solo-vocals").props["aria-pressed"] == "false"
        assert "is-muted" in _classes(user, "mixer-row-vocals")
        assert "is-soloed" not in _classes(user, "mixer-row-vocals")

        await _click_toggle(user, "mixer-solo-vocals")
        assert _only(user, "mixer-mute-vocals").props["aria-pressed"] == "false"
        assert _only(user, "mixer-solo-vocals").props["aria-pressed"] == "true"
        assert "is-muted" not in _classes(user, "mixer-row-vocals")
        assert "is-soloed" in _classes(user, "mixer-row-vocals")

        await _click_toggle(user, "mixer-solo-vocals")
        assert _only(user, "mixer-solo-vocals").props["aria-pressed"] == "false"
        assert "is-soloed" not in _classes(user, "mixer-row-vocals")

        await _click_toggle(user, "mixer-mute-vocals")
        await _click_toggle(user, "mixer-mute-vocals")
        assert _only(user, "mixer-mute-vocals").props["aria-pressed"] == "false"
        assert "is-muted" not in _classes(user, "mixer-row-vocals")

        await _click_toggle(user, "mixer-solo-drums")
        await _click_toggle(user, "mixer-solo-bass")

        for role in ("drums", "bass"):
            assert _only(user, f"mixer-solo-{role}").props["aria-pressed"] == "true"
            assert "is-soloed" in _classes(user, f"mixer-row-{role}")
        for role in ("vocals", "other"):
            assert _only(user, f"mixer-solo-{role}").props["aria-pressed"] == "false"
            assert "is-soloed" not in _classes(user, f"mixer-row-{role}")


async def test_mute_and_solo_changes_rerender_with_the_filtering_flags(
    harness: Harness,
) -> None:
    harness.add_separation()
    async for user, workspace_page in _open_page(harness):
        await _select_track(user)

        user.find(marker="mixer-toggle").click()
        first = await _wait_mix(harness)
        await poll_page(user, workspace_page)
        assert first.status == "ready"

        await _click_toggle(user, "mixer-mute-vocals")
        muted = await _wait_new_mix(harness, first.key)
        await poll_page(user, workspace_page)
        assert muted.status == "ready"
        assert {stem.role: (stem.muted, stem.soloed) for stem in harness.media.last_mix or ()} == {
            "vocals": (True, False),
            "drums": (False, False),
            "bass": (False, False),
            "other": (False, False),
        }

        await _click_toggle(user, "mixer-mute-vocals")
        unmuted = await _wait_new_mix(harness, muted.key)
        await poll_page(user, workspace_page)
        assert unmuted.status == "ready"
        assert not any(stem.muted or stem.soloed for stem in harness.media.last_mix or ())

        await _click_toggle(user, "mixer-solo-drums")
        one_solo = await _wait_new_mix(harness, unmuted.key)
        await poll_page(user, workspace_page)
        assert one_solo.status == "ready"
        assert {stem.role: (stem.muted, stem.soloed) for stem in harness.media.last_mix or ()} == {
            "vocals": (False, False),
            "drums": (False, True),
            "bass": (False, False),
            "other": (False, False),
        }

        await _click_toggle(user, "mixer-solo-bass")
        two_solos = await _wait_new_mix(harness, one_solo.key)
        await poll_page(user, workspace_page)
        assert two_solos.status == "ready"
        assert {stem.role: (stem.muted, stem.soloed) for stem in harness.media.last_mix or ()} == {
            "vocals": (False, False),
            "drums": (False, True),
            "bass": (False, True),
            "other": (False, False),
        }


@pytest.mark.parametrize(("peak_dbfs", "clipping"), [(-6.0, False), (0.0, False), (0.01, True)])
async def test_the_clipping_badge_follows_the_post_gain_peak(
    tmp_path: Path,
    peak_dbfs: float,
    clipping: bool,
) -> None:
    harness = Harness(
        root=tmp_path,
        media=FakeMedia(duration_s=DURATION_S, mix_peak_dbfs=peak_dbfs),
    )
    harness.add_separation()
    async for user, workspace_page in _open_page(harness):
        await _select_track(user)

        user.find(marker="mixer-toggle").click()
        target = await _wait_mix(harness)
        await poll_page(user, workspace_page)

        assert target.status == "ready"
        assert target.clip_peak_dbfs == peak_dbfs
        assert _count(user, "mixer-badge-clipping") == (1 if clipping else 0)
        assert ("is-clipping" in _classes(user, "mixer-card")) is clipping


async def test_a_neutral_mix_can_clip_and_a_quiet_replacement_clears_the_badge(
    tmp_path: Path,
) -> None:
    harness = Harness(
        root=tmp_path,
        media=FakeMedia(duration_s=DURATION_S, mix_peak_dbfs=0.5),
    )
    harness.add_separation()
    async for user, workspace_page in _open_page(harness):
        await _select_track(user)

        user.find(marker="mixer-toggle").click()
        loud = await _wait_mix(harness)
        await poll_page(user, workspace_page)

        assert loud.status == "ready"
        assert {stem.role: stem.gain_db for stem in harness.media.last_mix or ()} == {
            "vocals": 0,
            "drums": 0,
            "bass": 0,
            "other": 0,
        }
        assert not any(stem.muted or stem.soloed for stem in harness.media.last_mix or ())
        assert _only(user, "mixer-badge-clipping").text == "Clipping"
        assert "is-clipping" in _classes(user, "mixer-card")

        harness.media.mix_peak_dbfs = -3.0
        await _click_toggle(user, "mixer-mute-vocals")
        quiet = await _wait_new_mix(harness, loud.key)
        await poll_page(user, workspace_page)

        assert quiet.status == "ready"
        assert _count(user, "mixer-badge-clipping") == 0
        assert "is-clipping" not in _classes(user, "mixer-card")


async def test_a_pending_replacement_hides_the_badge_in_the_same_turn_and_restores_it(
    tmp_path: Path,
) -> None:
    harness = Harness(
        root=tmp_path,
        media=FakeMedia(duration_s=DURATION_S, mix_peak_dbfs=3.0),
    )
    harness.add_separation()
    async for user, workspace_page in _open_page(harness):
        await _select_track(user)

        user.find(marker="mixer-toggle").click()
        first = await _wait_mix(harness)
        await poll_page(user, workspace_page)
        assert first.status == "ready"
        assert _only(user, "mixer-badge-clipping").text == "Clipping"

        card = _only(user, "mixer-card")
        gate = harness.media.block_mixing()
        await _set_gain(user, "vocals", -6)

        assert harness.service.mix_preview_target(TRACK_ID).status == "rendering"
        assert _count(user, "mixer-badge-clipping") == 0
        assert "is-clipping" not in _classes(user, "mixer-card")
        # The same card element survives, so the drag that moved the slider
        # never lost the control under the pointer.
        assert _only(user, "mixer-card") is card

        gate.set()
        second = await _wait_new_mix(harness, first.key)
        await poll_page(user, workspace_page)

        assert second.status == "ready"
        assert _only(user, "mixer-badge-clipping").text == "Clipping"


async def test_muting_and_soloing_while_off_update_state_without_a_render(
    harness: Harness,
) -> None:
    harness.add_separation()
    async for user, workspace_page in _open_page(harness):
        await _select_track(user)

        await _click_toggle(user, "mixer-mute-vocals")
        await _click_toggle(user, "mixer-solo-drums")

        assert _only(user, "mixer-mute-vocals").props["aria-pressed"] == "true"
        assert _only(user, "mixer-solo-drums").props["aria-pressed"] == "true"
        assert "is-muted" in _classes(user, "mixer-row-vocals")
        assert "is-soloed" in _classes(user, "mixer-row-drums")
        assert harness.media.mix_calls == 0
        assert harness.service.mix_preview_target(TRACK_ID).status == "idle"

        await _refresh(user)
        assert _only(user, "mixer-mute-vocals").props["aria-pressed"] == "true"
        assert _only(user, "mixer-solo-drums").props["aria-pressed"] == "true"
        assert harness.media.mix_calls == 0

        user.find(marker="mixer-toggle").click()
        target = await _wait_mix(harness)
        await poll_page(user, workspace_page)

        assert target.status == "ready"
        assert {stem.role: (stem.muted, stem.soloed) for stem in harness.media.last_mix or ()} == {
            "vocals": (True, False),
            "drums": (False, True),
            "bass": (False, False),
            "other": (False, False),
        }
