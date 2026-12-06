"""Headless Section flow: the transport row, Waveform handles, and lifetime.

The page reads one session Section from ``WorkspaceService`` for the active
Track and Output version. Typing and dragging only change that state; no
playback or Job starts. Switching a playing output keeps the Section, while a
version, Track, A/B, or restart clears it.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import shutil
import subprocess
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace

import pytest
from media_fake import FakeMedia
from nicegui.testing.user_simulation import user_simulation

from stemforge.application import ServiceEngines, WorkspaceService
from stemforge.artifacts import ArtifactStore
from stemforge.domain.models import OriginKind, Source, SourceMetadata, Track
from stemforge.domain.roles import STEM_ROLES, presentation_roles
from stemforge.domain.waveform import Waveform, waveform_document, waveform_role
from stemforge.domain.workspace import Workspace
from stemforge.platform import preflight
from stemforge.platform.paths import AppPaths
from stemforge.settings import SettingsStore
from stemforge.ui import page
from stemforge.ui.components import section as section_component

pytestmark = pytest.mark.ui

DURATION_S = 42.0
SOURCE_ID = "source-section"
TRACK_ID = "track-section"
SECOND_SOURCE_ID = "source-section-2"
SECOND_TRACK_ID = "track-section-2"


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
        staging = self.artifacts.stage(f"ui-section-source-{source_id}")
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
                    _entry("original_waveform.json", waveform_role("original"), waveform),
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

    def add_track(self) -> Track:
        track = self._add_source(
            source_id=SECOND_SOURCE_ID,
            track_id=SECOND_TRACK_ID,
            title="Second",
        )
        self.workspace.add_track(track)
        return track

    def add_separation(self, *, source_id: str = SOURCE_ID, version: str = "v1") -> None:
        staging = self.artifacts.stage(f"ui-section-separation-{source_id}-{version}")
        files: list[Mapping[str, object]] = []
        for role in presentation_roles(STEM_ROLES):
            master = f"{source_id}-{version}-{role}-master".encode()
            (staging / f"{role}.wav").write_bytes(master)
            files.append(_entry(f"{role}.wav", role, master))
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
                "stems": list(STEM_ROLES),
                "files": files,
            },
        )

    def add_render(self, *, key: str = "render-section") -> str:
        staging = self.artifacts.stage(f"ui-section-{key}")
        master = b"render-master"
        preview = b"render-preview"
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
    await user.should_see(marker=f"track-row-{track_id}")
    user.find(marker=f"track-row-{track_id}").click()
    await asyncio.sleep(0)
    await user.should_see(marker="section-row")


async def _poll(user, workspace_page: page.WorkspacePage) -> None:
    with user:
        workspace_page.poll()
    await asyncio.sleep(0)


def _only(user, marker: str):
    elements = list(user.find(marker=marker).elements)
    assert len(elements) == 1, f"expected exactly one {marker}, found {len(elements)}"
    return elements[0]


def _classes(user, marker: str) -> str:
    return str(_only(user, marker).classes)


def _enabled(user, marker: str) -> bool:
    element = _only(user, marker)
    if hasattr(element, "enabled"):
        return bool(element.enabled)
    return "disabled" not in element.props


def _value(user, marker: str) -> str:
    return str(_only(user, marker).props.get("value", ""))


async def _commit(user, marker: str, text: str) -> None:
    user.find(marker=marker).trigger("change", text)
    await asyncio.sleep(0)


async def _focus(user, marker: str) -> None:
    user.find(marker=marker).trigger("focus", True)
    await asyncio.sleep(0)


async def _key(user, marker: str, key: str, *, shift: bool = False, text: str = "") -> None:
    user.find(marker=marker).trigger("keydown", {"key": key, "shift": shift, "text": text})
    await asyncio.sleep(0)


async def _drag(user, marker: str, sample: int) -> None:
    user.find(marker=marker).trigger("pointerdown", {"sample": sample})
    await asyncio.sleep(0)


def _section_values(user) -> tuple[str, str, str]:
    return (
        _value(user, "section-in"),
        _value(user, "section-out"),
        _only(user, "section-length").text,
    )


def _snapshot(job_id: str) -> SimpleNamespace:
    return SimpleNamespace(
        job_id=job_id,
        state=SimpleNamespace(value="succeeded"),
        error_code=None,
        error_detail=None,
        retryable=False,
        error_context={},
        log_path=None,
    )


def test_the_section_field_keydown_handler_parses_as_javascript() -> None:
    """NiceGUI evals the handler in the browser; a stray brace blanks the detail."""
    deno = shutil.which("deno")
    if deno is None:
        pytest.skip("the JavaScript syntax check needs Deno")
    result = subprocess.run(
        [
            deno,
            "eval",
            f"const handler = ({section_component.FIELD_KEYDOWN_JS});"
            'if (typeof handler !== "function") throw new Error("not a function");',
        ],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr


def test_the_section_play_handler_parses_as_javascript() -> None:
    """The play guard runs on the media clock; a syntax error would kill playback."""
    deno = shutil.which("deno")
    if deno is None:
        pytest.skip("the JavaScript syntax check needs Deno")
    result = subprocess.run(
        [
            deno,
            "eval",
            f"const handler = ({page.SECTION_PLAY_JS});"
            'if (typeof handler !== "function") throw new Error("not a function");',
        ],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr


async def test_the_original_shows_an_empty_section_row_with_ghost_handles(
    harness: Harness,
) -> None:
    async for user, _ in _open_page(harness):
        await _select_track(user)

        assert _section_values(user) == ("", "", "—")
        assert _only(user, "section-row").props["data-section-ready"] == "false"
        assert _enabled(user, "section-clear") is False
        assert "is-unset" in _classes(user, "waveform")
        assert _only(user, "waveform-section").props.get("aria-hidden") == "true"
        in_handle = _only(user, "waveform-handle-in")
        out_handle = _only(user, "waveform-handle-out")
        assert in_handle.props["role"] == "slider"
        assert in_handle.props["aria-label"] == "Section in handle"
        assert in_handle.props["aria-valuetext"] == "Not set"
        assert out_handle.props["aria-label"] == "Section out handle"
        assert out_handle.props["aria-valuenow"] == "42000"
        assert "is-ghost" in in_handle.classes
        assert "is-ghost" in out_handle.classes
        assert _only(user, "section-in").props["aria-label"] == "Section in"
        assert _only(user, "section-out").props["aria-label"] == "Section out"


async def test_transport_play_starts_at_in_and_arms_the_out_stop(
    harness: Harness,
) -> None:
    async for user, workspace_page in _open_page(harness):
        await _select_track(user)
        await _commit(user, "section-in", "0:10.000")
        await _commit(user, "section-out", "0:20.000")

        user.find(marker="transport-play").click()
        await asyncio.sleep(0)

        assert workspace_page._is_playing is True
        assert workspace_page._loaded_track_id == TRACK_ID
        assert workspace_page._position_s == pytest.approx(10.0)
        assert workspace_page._section_play_out_s == pytest.approx(20.0)
        assert _only(user, "section-play-marker").props["data-out"] == "20.000000"

        with user:
            workspace_page._on_section_play_stopped()
        await asyncio.sleep(0)

        assert workspace_page._is_playing is False
        assert workspace_page._position_s == pytest.approx(20.0)
        assert workspace_page._section_play_out_s is None
        assert "data-out" not in _only(user, "section-play-marker").props

        # The stop leaves the clock at Out; Play must restart the Section at In.
        user.find(marker="transport-play").click()
        await asyncio.sleep(0)

        assert workspace_page._is_playing is True
        assert workspace_page._position_s == pytest.approx(10.0)
        assert workspace_page._section_play_out_s == pytest.approx(20.0)
        assert _only(user, "section-play-marker").props["data-out"] == "20.000000"


async def test_typing_an_in_point_creates_the_section_with_the_out_at_the_duration(
    harness: Harness,
) -> None:
    async for user, _ in _open_page(harness):
        await _select_track(user)

        await _commit(user, "section-in", "0:10.500")

        assert _section_values(user) == ("0:10.500", "0:42.000", "0:31.500")
        stored = harness.service.section(TRACK_ID, "original")
        assert stored is not None
        assert (stored.start_sample, stored.end_sample) == (463_050, 1_852_200)
        assert _enabled(user, "section-clear") is True
        assert "is-unset" not in _classes(user, "waveform")
        assert _only(user, "waveform-handle-in").props["aria-valuetext"] == "0:10.500"
        assert _only(user, "waveform-handle-in").style["left"].startswith("25.")


async def test_typing_an_out_point_first_defaults_the_in_to_zero(harness: Harness) -> None:
    async for user, _ in _open_page(harness):
        await _select_track(user)

        await _commit(user, "section-out", "20")

        assert _section_values(user) == ("0:00.000", "0:20.000", "0:20.000")
        assert _only(user, "waveform-handle-out").props["aria-valuetext"] == "0:20.000"


async def test_typed_boundaries_clamp_to_the_nearest_valid_section(harness: Harness) -> None:
    async for user, _ in _open_page(harness):
        await _select_track(user)
        await _commit(user, "section-in", "10")
        await _commit(user, "section-out", "20")

        await _commit(user, "section-out", "5")

        assert _section_values(user) == ("0:10.000", "0:10.100", "0:00.100")

        await _commit(user, "section-out", "20")
        await _commit(user, "section-in", "30")

        assert _section_values(user) == ("0:19.900", "0:20.000", "0:00.100")

        await _commit(user, "section-out", "1:00.000")

        assert _section_values(user) == ("0:19.900", "0:42.000", "0:22.100")


async def test_unreadable_typed_entries_keep_the_last_valid_section(harness: Harness) -> None:
    async for user, _ in _open_page(harness):
        await _select_track(user)
        await _commit(user, "section-in", "10")
        await _commit(user, "section-out", "20")

        await _commit(user, "section-in", "nonsense")
        await _commit(user, "section-out", "1:00.0000")
        await _commit(user, "section-in", "")

        assert _section_values(user) == ("0:10.000", "0:20.000", "0:10.000")


async def test_arrow_keys_move_ten_milliseconds_and_shift_moves_one_hundred(
    harness: Harness,
) -> None:
    async for user, _ in _open_page(harness):
        await _select_track(user)
        await _commit(user, "section-in", "10")
        await _commit(user, "section-out", "20")
        field = _only(user, "section-in")
        handle = _only(user, "waveform-handle-out")

        await _key(user, "section-in", "ArrowRight", text="0:10.000")
        assert _value(user, "section-in") == "0:10.010"
        assert _only(user, "section-in") is field

        await _key(user, "section-in", "ArrowRight", shift=True, text="0:10.010")
        assert _value(user, "section-in") == "0:10.110"

        await _key(user, "waveform-handle-out", "ArrowLeft", shift=True)
        assert _value(user, "section-out") == "0:19.900"
        assert _only(user, "waveform-handle-out") is handle

        await _key(user, "section-out", "Home", text="0:19.900")
        assert _section_values(user) == ("0:10.110", "0:10.210", "0:00.100")


async def test_a_handle_drag_commits_one_snapped_sample_and_keeps_the_minimum(
    harness: Harness,
) -> None:
    async for user, _ in _open_page(harness):
        await _select_track(user)

        await _drag(user, "waveform-handle-in", 44_100)
        assert _section_values(user) == ("0:01.000", "0:42.000", "0:41.000")

        await _drag(user, "waveform-handle-out", 88_200)
        assert _section_values(user) == ("0:01.000", "0:02.000", "0:01.000")

        await _drag(user, "waveform-handle-in", 1_000)
        assert _value(user, "section-in") == "0:00.020"

        await _drag(user, "waveform-handle-in", 87_000)
        assert _section_values(user) == ("0:01.900", "0:02.000", "0:00.100")


async def test_clear_removes_the_section_and_returns_to_ghosts(harness: Harness) -> None:
    async for user, _ in _open_page(harness):
        await _select_track(user)
        await _commit(user, "section-in", "10")
        assert _enabled(user, "section-clear") is True

        await _focus(user, "section-in")
        user.find(marker="section-in").trigger("input", "99")
        user.find(marker="section-clear").click()
        await asyncio.sleep(0)

        assert _section_values(user) == ("", "", "—")
        assert _enabled(user, "section-clear") is False
        assert "is-unset" in _classes(user, "waveform")
        assert "is-ghost" in _classes(user, "waveform-handle-in")
        assert "is-editing" not in _classes(user, "section-row")


async def test_switching_the_playing_output_keeps_the_section(harness: Harness) -> None:
    harness.add_separation()
    async for user, _ in _open_page(harness):
        await _select_track(user)
        await _commit(user, "section-in", "10")

        player = _only(user, "player")
        user.find(marker="output-play-vocals").click()

        assert player.props["src"] != ""
        assert _section_values(user) == ("0:10.000", "0:42.000", "0:32.000")


async def test_switching_version_and_returning_keeps_no_stale_section(
    harness: Harness,
) -> None:
    key = harness.add_render()
    async for user, _ in _open_page(harness):
        await _select_track(user)
        await _commit(user, "section-in", "10")

        user.find(marker=f"output-tab-{key}").click()
        await asyncio.sleep(0)
        assert _section_values(user) == ("", "", "—")

        user.find(marker="output-tab-original").click()
        await asyncio.sleep(0)
        assert _section_values(user) == ("", "", "—")


async def test_switching_track_and_returning_keeps_no_stale_section(harness: Harness) -> None:
    harness.add_track()
    async for user, _ in _open_page(harness):
        await _select_track(user)
        await _commit(user, "section-in", "10")

        await _select_track(user, SECOND_TRACK_ID)
        assert _section_values(user) == ("", "", "—")

        await _select_track(user, TRACK_ID)
        assert _section_values(user) == ("", "", "—")


async def test_a_separation_that_keeps_the_version_keeps_the_section(harness: Harness) -> None:
    harness.add_separation()
    async for user, workspace_page in _open_page(harness):
        await _select_track(user)
        await _commit(user, "section-in", "10")

        harness.add_separation(version="v2")
        with user:
            workspace_page._separation_job_started("job-separation", "separate", TRACK_ID)
            workspace_page._finish_separation_job(_snapshot("job-separation"))
        await asyncio.sleep(0)

        assert _section_values(user) == ("0:10.000", "0:42.000", "0:32.000")


async def test_the_render_set_also_shows_the_section_row(harness: Harness) -> None:
    key = harness.add_render()
    async for user, _ in _open_page(harness):
        await _select_track(user)
        user.find(marker=f"output-tab-{key}").click()
        await asyncio.sleep(0)

        assert _section_values(user) == ("", "", "—")
        await _commit(user, "section-out", "10")
        assert _section_values(user) == ("0:00.000", "0:10.000", "0:10.000")


async def test_a_missing_waveform_sidecar_does_not_block_the_section_controls(
    harness: Harness,
) -> None:
    track = harness.service.snapshot().tracks[0]
    artifact = harness.artifacts.find_source(track.source_id)
    assert artifact is not None
    sidecar = artifact.path_for("original_waveform")
    assert sidecar is not None
    sidecar.unlink()
    async for user, _ in _open_page(harness):
        await _select_track(user)

        assert "is-placeholder" in _classes(user, "waveform")
        await _commit(user, "section-in", "10")
        assert _section_values(user) == ("0:10.000", "0:42.000", "0:32.000")
        await _key(user, "waveform-handle-out", "ArrowLeft")
        assert _value(user, "section-out") == "0:41.990"


async def test_ab_clears_the_section_even_when_the_side_is_already_active(
    harness: Harness,
) -> None:
    harness.add_render()
    async for user, _ in _open_page(harness):
        await _select_track(user)
        await _commit(user, "section-in", "10")

        user.find(marker="ab-original").click()
        await asyncio.sleep(0)

        assert _section_values(user) == ("", "", "—")


async def test_degraded_preview_keeps_the_section_fields_and_handles_usable(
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
    async for user, _ in _open_page(harness):
        await _select_track(user)

        assert _enabled(user, "transport-play") is False
        assert _enabled(user, "seek") is False
        await _commit(user, "section-in", "10")
        assert _section_values(user) == ("0:10.000", "0:42.000", "0:32.000")
        assert _enabled(user, "section-clear") is True
        assert "disabled" not in _only(user, "waveform-handle-in").props
        assert _only(user, "waveform-handle-in").props["aria-valuetext"] == "0:10.000"


async def test_a_field_mid_edit_marks_the_row_unready_until_it_commits(
    harness: Harness,
) -> None:
    async for user, _ in _open_page(harness):
        await _select_track(user)

        await _focus(user, "section-in")
        assert "is-editing" in _classes(user, "section-row")
        assert _only(user, "section-row").props["data-section-ready"] == "false"

        await _commit(user, "section-in", "10")
        assert "is-editing" not in _classes(user, "section-row")
        assert _only(user, "section-row").props["data-section-ready"] == "true"
