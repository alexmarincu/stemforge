"""Headless Mixdown flow: the Mixer action, the Export sheet's Mixdown mode.

Everything runs through NiceGUI's user simulation. The media adapter is a fake
that writes stand-ins and never spawns FFmpeg; the save dialog backend is
injected and never opens pywebview. Every write stays under ``tmp_path``.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import threading
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

import pytest
from element_queries import (
    default_name,
    format_is_active,
    normalize_state,
    section_values,
)
from media_fake import FakeMedia
from nicegui.testing.user_simulation import user_simulation
from waits import (
    NOT_SEE_RETRIES,
    SEE_RETRIES,
    finish_jobs,
    poll_page,
    settle_ui,
    wait_for_mix,
    wait_until,
)

from warblekit import errors, i18n
from warblekit.application import ServiceEngines, WorkspaceService
from warblekit.artifacts import ArtifactStore
from warblekit.domain.models import JobKind, OriginKind, Source, SourceMetadata, Track
from warblekit.domain.workspace import Workspace
from warblekit.engines.media import ExportFormat
from warblekit.errors import WarblekitError
from warblekit.integration.dialogs import NativeSaveDialog, normalize_selected_paths
from warblekit.jobs.job import Job
from warblekit.jobs.runner import JobRunner
from warblekit.platform import preflight
from warblekit.platform.paths import AppPaths
from warblekit.settings import SettingsStore
from warblekit.ui import formatting, page

pytestmark = pytest.mark.ui

DURATION_S = 42.0
STEMS = ("vocals", "drums", "bass", "other")


class FakeOpenDialog:
    """An injected open dialog; each call pops the next scripted selection."""

    def __init__(self, selections: Sequence[Sequence[str]] = ()) -> None:
        self._selections = [tuple(item) for item in selections]

    async def choose_audio_files(self) -> tuple[Path, ...]:
        if not self._selections:
            return ()
        return normalize_selected_paths(self._selections.pop(0))


class FakeSaveBackend:
    """The pywebview save seam; records the request and returns a script."""

    def __init__(self, results: Sequence[str | None] = ()) -> None:
        self.results = list(results)
        self.calls: list[tuple[str, str | None, tuple[str, ...]]] = []
        self.requested = threading.Event()
        self.gate: threading.Event | None = None

    async def save_file(
        self,
        *,
        default_name: str,
        directory: str | None,
        file_types: tuple[str, ...],
    ) -> Sequence[str] | None:
        self.calls.append((default_name, directory, file_types))
        self.requested.set()
        if self.gate is not None:
            await asyncio.to_thread(self.gate.wait, 10)
        if not self.results:
            return None
        result = self.results.pop(0)
        return None if result is None else [result]


class FakeFolderDialog:
    """The native folder seam; Mixdown never opens it."""

    def __init__(self) -> None:
        self.calls: list[Path | None] = []

    async def choose_folder(self, *, directory: Path | None = None) -> Path | None:
        self.calls.append(directory)
        return None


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
    media: FakeMedia | None
    open_dialog: FakeOpenDialog
    save_backend: FakeSaveBackend
    folder_dialog: FakeFolderDialog
    preflight_report: preflight.PreflightReport | None = None
    paths: AppPaths = field(init=False)
    settings: SettingsStore = field(init=False)
    artifacts: ArtifactStore = field(init=False)
    runner: JobRunner = field(init=False)
    workspace: Workspace = field(init=False)
    service: WorkspaceService = field(init=False)
    context: page.UiContext = field(init=False)

    def __post_init__(self) -> None:
        self.paths = AppPaths.for_home(self.root / "home").ensure()
        self.settings = SettingsStore(self.paths)
        self.artifacts = ArtifactStore(self.paths)
        self.runner = JobRunner(paths=self.paths)
        self.workspace = Workspace()
        self.service = WorkspaceService(
            self.settings,
            paths=self.paths,
            artifacts=self.artifacts,
            runner=self.runner,
            engines=ServiceEngines(media=self.media),
            workspace=self.workspace,
        )
        self.context = page.UiContext(
            service=self.service,
            dialogs=self.open_dialog,
            save_dialog=NativeSaveDialog(backend=self.save_backend),
            folder_dialog=self.folder_dialog,
            preflight=self.preflight_report,
        )

    def add_track(self, name: str = "Song.wav") -> Track:
        """Add a Track without an Import Job, for a service without media."""
        stem = Path(name).stem
        source_id = f"source-{stem.lower()}"
        staging = self.artifacts.stage(f"ui-mixdown-source-{source_id}")
        canonical = f"canonical-{source_id}".encode()
        (staging / "canonical.wav").write_bytes(canonical)
        self.artifacts.commit_source(
            staging,
            source_id,
            {
                "schema_version": 1,
                "kind": "source",
                "source_id": source_id,
                "metadata": {"title": stem, "duration_s": DURATION_S},
                "files": [_file_entry("canonical.wav", "canonical", canonical)],
            },
        )
        track = Track(
            track_id=f"track-{stem.lower()}",
            source=Source(
                source_id=source_id,
                origin=f"/music/{name}",
                origin_kind=OriginKind.FILE,
                metadata=SourceMetadata(title=stem, duration_s=DURATION_S),
            ),
            title=stem,
        )
        self.workspace.add_track(track)
        return track

    def source_file(self, name: str = "My Song.WAV") -> Path:
        path = self.root / name
        path.write_bytes(b"fake source bytes for " + name.encode())
        return path

    def add_separation(self, source_id: str) -> None:
        staging = self.artifacts.stage("ui-mixdown-separation")
        files: list[Mapping[str, object]] = []
        for role in (*STEMS, "instrumental"):
            data = f"{role}-audio".encode()
            (staging / f"{role}.wav").write_bytes(data)
            files.append(_file_entry(f"{role}.wav", role, data))
            preview = f"{role}-preview".encode()
            (staging / f"{role}_preview.mp3").write_bytes(preview)
            files.append(_file_entry(f"{role}_preview.mp3", f"{role}_preview", preview))
        self.artifacts.commit_separation(
            staging,
            source_id,
            {
                "schema_version": 1,
                "kind": "separation",
                "source_id": source_id,
                "gain_db": 0.0,
                "files": files,
            },
        )

    def add_stems_render(
        self,
        source_id: str,
        *,
        key: str = "render-mixdown",
        semitones: int = 3,
        speed_percent: int = 100,
        duration_s: float | None = None,
    ) -> str:
        staging = self.artifacts.stage(f"ui-mixdown-{key}")
        files: list[Mapping[str, object]] = []
        for role in (*STEMS, "instrumental"):
            data = f"{key}-{role}-master".encode()
            (staging / f"{role}.wav").write_bytes(data)
            files.append(_file_entry(f"{role}.wav", role, data))
            preview = f"{key}-{role}-preview".encode()
            (staging / f"{role}_preview.mp3").write_bytes(preview)
            files.append(_file_entry(f"{role}_preview.mp3", f"{role}_preview", preview))
        self.artifacts.commit_render(
            staging,
            key,
            {
                "schema_version": 2,
                "kind": "render",
                "source_id": source_id,
                "render_key": key,
                "created_at": datetime.now(UTC).isoformat(),
                "scope": "stems",
                "semitones": semitones,
                "speed_percent": speed_percent,
                "duration_s": duration_s,
                "gain_db": 0.0,
                "files": files,
            },
        )
        return key


@pytest.fixture
def harness(tmp_path: Path) -> Iterator[Harness]:
    item = Harness(
        root=tmp_path,
        media=FakeMedia(duration_s=DURATION_S),
        open_dialog=FakeOpenDialog(),
        save_backend=FakeSaveBackend(),
        folder_dialog=FakeFolderDialog(),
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


async def _import(
    harness: Harness,
    user,
    workspace_page: page.WorkspacePage,
    name: str = "Song.wav",
) -> str:
    harness.open_dialog._selections = [(str(harness.source_file(name)),)]
    user.find(marker="add-audio").click()
    await finish_jobs(harness, user, workspace_page, expected_jobs=1)
    track = harness.service.snapshot().tracks[0]
    await user.should_see(marker=f"track-row-{track.track_id}", retries=SEE_RETRIES)
    user.find(marker=f"track-row-{track.track_id}").click()
    await user.should_see(marker="track-detail", retries=SEE_RETRIES)
    return track.track_id


def _only(user, marker: str):
    elements = list(user.find(marker=marker).elements)
    assert len(elements) == 1, f"expected exactly one {marker}, found {len(elements)}"
    return elements[0]


def _count(user, marker: str) -> int:
    try:
        return len(user.find(marker=marker).elements)
    except AssertionError:
        return 0


def _enabled(user, marker: str) -> bool:
    element = _only(user, marker)
    if hasattr(element, "enabled"):
        return bool(element.enabled)
    return "disabled" not in element.props


def _assert_no_partial(directory: Path) -> None:
    assert not list(directory.rglob("*.partial")), list(directory.rglob("*"))


async def _set_section(
    user,
    *,
    start: str = "0:10.000",
    end: str = "0:20.000",
) -> None:
    user.find(marker="section-in").trigger("change", start)
    await settle_ui()
    user.find(marker="section-out").trigger("change", end)
    await settle_ui()


async def _set_gain(user, role: str, value: float) -> None:
    _only(user, f"mixer-gain-{role}").set_value(value)
    await settle_ui()


async def _click_toggle(user, marker: str) -> None:
    user.find(marker=marker).click()
    await settle_ui()


def _export_job(harness: Harness):
    return next(job for job in harness.runner.jobs() if job.kind.value == "export")


def _active_formats(user, formats: Sequence[ExportFormat]) -> set[ExportFormat]:
    return {
        fmt for fmt in formats if "is-active" in _only(user, f"export-format-{fmt.value}").classes
    }


async def _with_separation(harness: Harness, user, track_id: str) -> str:
    source_id = harness.service.snapshot().tracks[0].source_id
    harness.add_separation(source_id)
    user.find(marker=f"track-row-{track_id}").click()
    await user.should_see(marker="mixer-export", retries=SEE_RETRIES)
    return source_id


async def test_a_section_mixdown_shows_its_facts_and_writes_that_span(
    harness: Harness,
) -> None:
    async for user, workspace_page in _open_page(harness):
        track_id = await _import(harness, user, workspace_page)
        await _with_separation(harness, user, track_id)
        await _set_section(user)

        user.find(marker="mixer-export").click()
        await user.should_see(marker="export-sheet", retries=SEE_RETRIES)
        assert _only(user, "export-section-in").text == "0:10.000"
        assert _only(user, "export-section-out").text == "0:20.000"
        assert _only(user, "export-section-length").text == "0:10.000"
        assert _only(user, "export-default-name").text == (
            "Song - Mixdown [0m10.000s-0m20.000s].wav"
        )
        assert _count(user, "export-section-scope") == 0
        assert _count(user, "save-original") == 0

        destination = harness.root / "exports"
        destination.mkdir()
        harness.save_backend.results = [str(destination / "Span.wav")]
        user.find(marker="export-confirm").click()
        await user.should_not_see(marker="export-sheet", retries=NOT_SEE_RETRIES)
        await finish_jobs(harness, user, workspace_page, expected_jobs=2)

        manifest = json.loads(_export_job(harness).result_keys["manifest"])
        assert manifest["section"] == {
            "start_sample": 441_000,
            "end_sample": 882_000,
            "duration_s": 10.0,
        }


async def test_the_section_is_frozen_at_confirm_and_editing_it_cannot_move_the_job(
    harness: Harness,
) -> None:
    async for user, workspace_page in _open_page(harness):
        track_id = await _import(harness, user, workspace_page)
        await _with_separation(harness, user, track_id)
        await _set_section(user)
        gate = harness.media.block_mixing()
        harness.media.mix_started.clear()
        destination = harness.root / "exports"
        destination.mkdir()
        suggested = "Song - Mixdown [0m10.000s-0m20.000s].wav"
        harness.save_backend.results = [str(destination / suggested)]

        user.find(marker="mixer-export").click()
        await user.should_see(marker="export-sheet", retries=SEE_RETRIES)
        assert _only(user, "export-default-name").text == suggested
        user.find(marker="export-confirm").click()
        await user.should_not_see(marker="export-sheet", retries=NOT_SEE_RETRIES)
        # Stage one is held open, so the queued Job has not read the Section.
        assert await asyncio.to_thread(harness.media.mix_started.wait, 5)
        await _set_section(user, start="0:30.000", end="0:40.000")
        user.find(marker="section-clear").click()
        await wait_until(
            lambda user=user: section_values(user) == ("", "", "—"),
            message="the Section did not clear",
        )
        gate.set()
        await finish_jobs(harness, user, workspace_page, expected_jobs=2)

        final = destination / suggested
        assert final.is_file()
        assert harness.save_backend.calls[0][0] == suggested
        manifest = json.loads(_export_job(harness).result_keys["manifest"])
        assert manifest["file"] == suggested
        assert manifest["section"] == {
            "start_sample": 441_000,
            "end_sample": 882_000,
            "duration_s": 10.0,
        }


async def test_retry_after_a_section_failure_reuses_the_frozen_span(
    harness: Harness,
) -> None:
    async for user, workspace_page in _open_page(harness):
        track_id = await _import(harness, user, workspace_page)
        await _with_separation(harness, user, track_id)
        await _set_section(user)
        destination = harness.root / "exports"
        destination.mkdir()
        suggested = "Song - Mixdown [0m10.000s-0m20.000s].wav"
        harness.media.encode_error = WarblekitError(
            errors.MEDIA_ENCODE_FAILED,
            "forced encode failure",
            retryable=True,
        )
        harness.save_backend.results = [str(destination / suggested)]

        user.find(marker="mixer-export").click()
        await user.should_see(marker="export-sheet", retries=SEE_RETRIES)
        user.find(marker="export-confirm").click()
        await user.should_not_see(marker="export-sheet", retries=NOT_SEE_RETRIES)
        await finish_jobs(harness, user, workspace_page, expected_jobs=2)

        await user.should_see(marker="export-failure", retries=SEE_RETRIES)
        assert not (destination / suggested).exists()
        assert len(harness.save_backend.calls) == 1

        harness.media.encode_error = None
        await _set_section(user, start="0:30.000", end="0:40.000")
        user.find(marker="section-clear").click()
        await wait_until(
            lambda user=user: section_values(user) == ("", "", "—"),
            message="the Section did not clear",
        )
        user.find(marker="export-retry").click()
        await finish_jobs(harness, user, workspace_page, expected_jobs=3)

        final = destination / suggested
        assert final.is_file()
        assert len(harness.save_backend.calls) == 1
        exports = [job for job in harness.runner.jobs() if job.kind.value == "export"]
        assert {job.state.value for job in exports} == {"failed", "succeeded"}
        succeeded = next(job for job in exports if job.state.value == "succeeded")
        manifest = json.loads(succeeded.result_keys["manifest"])
        assert manifest["file"] == suggested
        assert manifest["section"] == {
            "start_sample": 441_000,
            "end_sample": 882_000,
            "duration_s": 10.0,
        }


async def test_a_version_without_stems_has_no_mixdown_action(harness: Harness) -> None:
    async for user, workspace_page in _open_page(harness):
        track_id = await _import(harness, user, workspace_page)
        assert _count(user, "mixer-card") == 0
        assert _count(user, "mixer-export") == 0

        await _with_separation(harness, user, track_id)
        action = _only(user, "mixer-export")
        assert action.props["aria-label"] == i18n.t("page.mixer_export_mixdown")
        assert "sf-control" in action.classes
        assert action.props.get("tabindex") != "-1"
        assert _enabled(user, "mixer-export") is True


async def test_the_per_track_format_is_shared_with_the_export_sheet(
    harness: Harness,
) -> None:
    formats = (ExportFormat.WAV24, ExportFormat.FLAC24, ExportFormat.MP3_320)

    async for user, workspace_page in _open_page(harness):
        track_id = await _import(harness, user, workspace_page)
        await _with_separation(harness, user, track_id)

        user.find(marker="export-action").click()
        await user.should_see(marker="export-sheet", retries=SEE_RETRIES)
        user.find(marker="export-format-flac24").click()
        await wait_until(
            lambda user=user: format_is_active(user, ExportFormat.FLAC24),
            message="the export format did not switch to FLAC",
        )
        assert _active_formats(user, formats) == {ExportFormat.FLAC24}
        user.find(marker="export-cancel").click()
        await user.should_not_see(marker="export-sheet", retries=NOT_SEE_RETRIES)

        user.find(marker="mixer-export").click()
        await user.should_see(marker="export-sheet", retries=SEE_RETRIES)
        assert _active_formats(user, formats) == {ExportFormat.FLAC24}
        assert _only(user, "export-default-name").text == "Song - Mixdown.flac"
        user.find(marker="export-format-mp3_320").click()
        await wait_until(
            lambda user=user: format_is_active(user, ExportFormat.MP3_320),
            message="the export format did not switch to MP3",
        )
        assert _active_formats(user, formats) == {ExportFormat.MP3_320}
        user.find(marker="export-cancel").click()
        await user.should_not_see(marker="export-sheet", retries=NOT_SEE_RETRIES)

        user.find(marker="export-action").click()
        await user.should_see(marker="export-sheet", retries=SEE_RETRIES)
        assert _active_formats(user, formats) == {ExportFormat.MP3_320}
        assert _only(user, "export-default-name").text == "Song.mp3"


async def test_retry_after_a_failure_reuses_the_frozen_snapshot(
    harness: Harness,
) -> None:
    async for user, workspace_page in _open_page(harness):
        track_id = await _import(harness, user, workspace_page)
        await _with_separation(harness, user, track_id)
        await _set_gain(user, "vocals", 3.0)
        destination = harness.root / "exports"
        destination.mkdir()
        harness.media.encode_error = WarblekitError(
            errors.MEDIA_ENCODE_FAILED,
            "forced encode failure",
            retryable=True,
        )
        harness.save_backend.results = [str(destination / "Frozen.flac")]

        user.find(marker="mixer-export").click()
        await user.should_see(marker="export-sheet", retries=SEE_RETRIES)
        user.find(marker="export-format-flac24").click()
        await wait_until(
            lambda user=user: format_is_active(user, ExportFormat.FLAC24),
            message="the export format did not switch to FLAC",
        )
        user.find(marker="export-confirm").click()
        await user.should_not_see(marker="export-sheet", retries=NOT_SEE_RETRIES)
        await finish_jobs(harness, user, workspace_page, expected_jobs=2)

        await user.should_see(marker="export-failure", retries=SEE_RETRIES)
        assert not (destination / "Frozen.flac").exists()

        harness.media.encode_error = None
        await _set_gain(user, "vocals", -6.0)
        user.find(marker="export-retry").click()
        await finish_jobs(harness, user, workspace_page, expected_jobs=3)

        final = destination / "Frozen.flac"
        assert final.is_file()
        await user.should_see(marker="export-success", retries=SEE_RETRIES)
        exports = [job for job in harness.runner.jobs() if job.kind.value == "export"]
        assert len(exports) == 2
        assert {job.state.value for job in exports} == {"failed", "succeeded"}
        succeeded = next(job for job in exports if job.state.value == "succeeded")
        manifest = json.loads(succeeded.result_keys["manifest"])
        assert manifest["format"] == "flac24"
        assert manifest["file"] == "Frozen.flac"
        assert manifest["mixdown"]["channels"][0] == {
            "role": "vocals",
            "gain_db": 3.0,
            "muted": False,
            "soloed": False,
        }
        _assert_no_partial(destination)


async def test_choosing_another_location_reopens_with_the_same_snapshot(
    harness: Harness,
) -> None:
    async for user, workspace_page in _open_page(harness):
        track_id = await _import(harness, user, workspace_page)
        await _with_separation(harness, user, track_id)
        await _set_gain(user, "vocals", 3.0)
        blocked = harness.root / "blocked"
        blocked.mkdir()
        harness.media.encode_error = WarblekitError(
            errors.EXPORT_WRITE_FAILED,
            "forced destination failure",
            retryable=True,
        )
        harness.save_backend.results = [str(blocked / "Locked.wav")]

        user.find(marker="mixer-export").click()
        await user.should_see(marker="export-sheet", retries=SEE_RETRIES)
        user.find(marker="export-confirm").click()
        await user.should_not_see(marker="export-sheet", retries=NOT_SEE_RETRIES)
        await finish_jobs(harness, user, workspace_page, expected_jobs=2)
        await user.should_see(marker="export-choose-folder", retries=SEE_RETRIES)
        assert not (blocked / "Locked.wav").exists()

        harness.media.encode_error = None
        user.find(marker="export-choose-folder").click()
        await user.should_see(marker="export-sheet")
        assert _only(user, "export-mixdown-gain-vocals").text == "+3.0 dB"
        assert str(blocked) in _only(user, "export-destination-hint").text

        free = harness.root / "free"
        free.mkdir()
        harness.save_backend.results = [str(free / "Free.wav")]
        user.find(marker="export-confirm").click()
        await user.should_not_see(marker="export-sheet", retries=NOT_SEE_RETRIES)
        await finish_jobs(harness, user, workspace_page, expected_jobs=3)

        assert (free / "Free.wav").is_file()
        exports = [job for job in harness.runner.jobs() if job.kind.value == "export"]
        succeeded = next(job for job in exports if job.state.value == "succeeded")
        manifest = json.loads(succeeded.result_keys["manifest"])
        assert manifest["mixdown"]["channels"][0]["gain_db"] == 3.0


async def test_cancelling_the_native_dialog_starts_no_job(harness: Harness) -> None:
    async for user, workspace_page in _open_page(harness):
        track_id = await _import(harness, user, workspace_page)
        await _with_separation(harness, user, track_id)
        harness.save_backend.results = [None]
        harness.save_backend.requested.clear()

        user.find(marker="mixer-export").click()
        await user.should_see(marker="export-sheet", retries=SEE_RETRIES)
        user.find(marker="export-confirm").click()
        assert await asyncio.to_thread(harness.save_backend.requested.wait, 5)

        assert [job.kind.value for job in harness.runner.jobs()] == ["import_local"]
        await user.should_see(marker="export-sheet")
        assert _enabled(user, "export-confirm") is True
        user.find(marker="export-cancel").click()
        await user.should_not_see(marker="export-sheet", retries=NOT_SEE_RETRIES)


async def test_a_mixdown_name_with_no_base_is_refused(harness: Harness) -> None:
    async for user, workspace_page in _open_page(harness):
        track_id = await _import(harness, user, workspace_page)
        await _with_separation(harness, user, track_id)
        destination = harness.root / "exports"
        destination.mkdir()
        harness.save_backend.results = [str(destination / ".flac")]

        user.find(marker="mixer-export").click()
        await user.should_see(marker="export-sheet", retries=SEE_RETRIES)
        user.find(marker="export-confirm").click()
        await user.should_see(i18n.t("common.file_name_required"))

        assert [job.kind.value for job in harness.runner.jobs()] == ["import_local"]
        assert list(destination.iterdir()) == []
        await user.should_see(marker="export-sheet")
        assert _enabled(user, "export-confirm") is True


async def test_cancelling_the_mixdown_job_leaves_no_file_or_partial(
    harness: Harness,
) -> None:
    async for user, workspace_page in _open_page(harness):
        track_id = await _import(harness, user, workspace_page)
        await _with_separation(harness, user, track_id)
        gate = threading.Event()
        harness.media.encode_gate = gate
        harness.media.encode_started.clear()
        destination = harness.root / "exports"
        destination.mkdir()
        harness.save_backend.results = [str(destination / "Song - Mixdown.wav")]

        user.find(marker="mixer-export").click()
        await user.should_see(marker="export-sheet", retries=SEE_RETRIES)
        user.find(marker="export-confirm").click()
        await user.should_not_see(marker="export-sheet", retries=NOT_SEE_RETRIES)
        assert await asyncio.to_thread(harness.media.encode_started.wait, 5)
        await poll_page(user, workspace_page)
        await user.should_see(marker="job-bar", retries=SEE_RETRIES)
        user.find(marker="cancel-job").click()
        gate.set()
        await finish_jobs(harness, user, workspace_page, expected_jobs=2)

        export_jobs = [job for job in harness.runner.jobs() if job.kind.value == "export"]
        assert [job.state.value for job in export_jobs] == ["cancelled"]
        assert list(destination.iterdir()) == []
        _assert_no_partial(destination)
        assert list(harness.artifacts.staging_dir.iterdir()) == []
        await user.should_see(i18n.t("page.export_cancelled"), retries=SEE_RETRIES)


async def test_two_formats_for_one_balance_write_two_files(harness: Harness) -> None:
    async for user, workspace_page in _open_page(harness):
        track_id = await _import(harness, user, workspace_page)
        await _with_separation(harness, user, track_id)
        destination = harness.root / "exports"
        destination.mkdir()

        harness.save_backend.results = [str(destination / "Take.wav")]
        user.find(marker="mixer-export").click()
        await user.should_see(marker="export-sheet", retries=SEE_RETRIES)
        assert _only(user, "export-default-name").text == "Song - Mixdown.wav"
        assert _count(user, "export-mixdown-clipping") == 0
        user.find(marker="export-confirm").click()
        await user.should_not_see(marker="export-sheet", retries=NOT_SEE_RETRIES)
        await finish_jobs(harness, user, workspace_page, expected_jobs=2)

        harness.save_backend.results = [str(destination / "Take.flac")]
        user.find(marker="mixer-export").click()
        await user.should_see(marker="export-sheet", retries=SEE_RETRIES)
        user.find(marker="export-format-flac24").click()
        await wait_until(
            lambda user=user: (
                format_is_active(user, ExportFormat.FLAC24)
                and default_name(user) == "Song - Mixdown.flac"
            ),
            message="the Mixdown export name did not follow the format rerender",
        )
        user.find(marker="export-confirm").click()
        await user.should_not_see(marker="export-sheet", retries=NOT_SEE_RETRIES)
        await finish_jobs(harness, user, workspace_page, expected_jobs=3)

        assert (destination / "Take.wav").is_file()
        assert (destination / "Take.flac").is_file()
        _assert_no_partial(destination)


async def test_an_existing_name_gets_a_suffix_and_is_never_overwritten(
    harness: Harness,
) -> None:
    async for user, workspace_page in _open_page(harness):
        track_id = await _import(harness, user, workspace_page)
        await _with_separation(harness, user, track_id)
        destination = harness.root / "exports"
        destination.mkdir()
        existing = destination / "Take.wav"
        existing.write_bytes(b"keep me")

        harness.save_backend.results = [str(existing)]
        user.find(marker="mixer-export").click()
        await user.should_see(marker="export-sheet", retries=SEE_RETRIES)
        user.find(marker="export-confirm").click()
        await user.should_not_see(marker="export-sheet", retries=NOT_SEE_RETRIES)
        await finish_jobs(harness, user, workspace_page, expected_jobs=2)

        assert existing.read_bytes() == b"keep me"
        written = destination / "Take (2).wav"
        assert written.is_file()
        assert written.read_bytes().startswith(b"encoded:")
        _assert_no_partial(destination)


async def test_a_positive_post_gain_peak_warns_and_never_blocks(
    harness: Harness,
) -> None:
    async for user, workspace_page in _open_page(harness):
        track_id = await _import(harness, user, workspace_page)
        await _with_separation(harness, user, track_id)
        harness.media.mix_peak_dbfs = 3.0
        user.find(marker="mixer-toggle").click()
        target = await wait_for_mix(harness, track_id)
        assert target.clip_peak_dbfs == 3.0
        await poll_page(user, workspace_page)

        user.find(marker="mixer-export").click()
        await user.should_see(marker="export-sheet", retries=SEE_RETRIES)
        await user.should_see(marker="export-mixdown-clipping", retries=SEE_RETRIES)
        await user.should_see(i18n.t("export.mixdown.clipping"))
        assert _only(user, "export-normalize").value is False
        assert _count(user, "export-mixdown-normalize-note") == 0
        assert _enabled(user, "export-confirm") is True

        destination = harness.root / "exports"
        destination.mkdir()
        harness.save_backend.results = [str(destination / "Clipped.wav")]
        user.find(marker="export-confirm").click()
        await user.should_not_see(marker="export-sheet", retries=NOT_SEE_RETRIES)
        await finish_jobs(harness, user, workspace_page, expected_jobs=2)
        assert (destination / "Clipped.wav").is_file()


async def test_a_sheet_opened_during_a_pending_replacement_shows_no_stale_warning(
    harness: Harness,
) -> None:
    async for user, workspace_page in _open_page(harness):
        track_id = await _import(harness, user, workspace_page)
        await _with_separation(harness, user, track_id)
        harness.media.mix_peak_dbfs = 3.0
        user.find(marker="mixer-toggle").click()
        target = await wait_for_mix(harness, track_id)
        assert target.clip_peak_dbfs == 3.0
        await poll_page(user, workspace_page)
        await user.should_see(marker="mixer-badge-clipping", retries=SEE_RETRIES)

        gate = harness.media.block_mixing()
        await _set_gain(user, "vocals", -6)

        assert harness.service.mix_preview_target(track_id).status == "rendering"
        assert _count(user, "mixer-badge-clipping") == 0

        user.find(marker="mixer-export").click()
        await user.should_see(marker="export-sheet", retries=SEE_RETRIES)
        assert _count(user, "export-mixdown-clipping") == 0
        assert _only(user, "export-mixdown-gain-vocals").text == formatting.format_gain_db(-6.0)
        gate.set()
        await wait_for_mix(harness, track_id)


async def test_a_failed_replacement_shows_no_warning_for_the_new_balance(
    harness: Harness,
) -> None:
    async for user, workspace_page in _open_page(harness):
        track_id = await _import(harness, user, workspace_page)
        await _with_separation(harness, user, track_id)
        harness.media.mix_peak_dbfs = 3.0
        user.find(marker="mixer-toggle").click()
        target = await wait_for_mix(harness, track_id)
        assert target.clip_peak_dbfs == 3.0
        await poll_page(user, workspace_page)
        await user.should_see(marker="mixer-badge-clipping", retries=SEE_RETRIES)

        harness.media.fail_mix = WarblekitError(errors.MEDIA_ENCODE_FAILED, "forced mix failure")
        user.find(marker="mixer-mute-vocals").click()
        await wait_until(
            lambda track_id=track_id: (
                harness.service.mix_preview_target(track_id).status == "failed"
            ),
            message="the replacement Mixer render did not fail",
        )
        await poll_page(user, workspace_page)
        assert _count(user, "mixer-badge-clipping") == 0

        user.find(marker="mixer-export").click()
        await user.should_see(marker="export-sheet", retries=SEE_RETRIES)
        assert _count(user, "export-mixdown-clipping") == 0


async def test_choosing_another_location_keeps_the_frozen_identity_for_the_warning(
    harness: Harness,
) -> None:
    async for user, workspace_page in _open_page(harness):
        track_id = await _import(harness, user, workspace_page)
        await _with_separation(harness, user, track_id)
        harness.media.mix_peak_dbfs = 3.0
        user.find(marker="mixer-toggle").click()
        target = await wait_for_mix(harness, track_id)
        assert target.clip_peak_dbfs == 3.0
        await poll_page(user, workspace_page)

        destination = harness.root / "exports"
        destination.mkdir()
        harness.save_backend.results = [str(destination / "Blocked.wav")]
        harness.media.encode_error = WarblekitError(
            errors.EXPORT_WRITE_FAILED,
            "forced destination failure",
            retryable=True,
        )
        user.find(marker="mixer-export").click()
        await user.should_see(marker="export-sheet", retries=SEE_RETRIES)
        await user.should_see(marker="export-mixdown-clipping", retries=SEE_RETRIES)
        user.find(marker="export-confirm").click()
        await user.should_not_see(marker="export-sheet", retries=NOT_SEE_RETRIES)
        await finish_jobs(harness, user, workspace_page, expected_jobs=2)
        await user.should_see(marker="export-failure", retries=SEE_RETRIES)

        gate = harness.media.block_mixing()
        await _set_gain(user, "vocals", -6)
        assert harness.service.mix_preview_target(track_id).status == "rendering"

        user.find(marker="export-choose-folder").click()
        await user.should_see(marker="export-sheet")
        await user.should_see(marker="export-mixdown-clipping", retries=SEE_RETRIES)
        assert _only(user, "export-mixdown-gain-vocals").text == formatting.format_gain_db(0.0)
        gate.set()
        await wait_for_mix(harness, track_id)


async def test_turning_the_mixer_off_and_quieting_the_balance_shows_no_warning(
    harness: Harness,
) -> None:
    async for user, workspace_page in _open_page(harness):
        track_id = await _import(harness, user, workspace_page)
        await _with_separation(harness, user, track_id)
        harness.media.mix_peak_dbfs = 3.0
        user.find(marker="mixer-toggle").click()
        target = await wait_for_mix(harness, track_id)
        assert target.clip_peak_dbfs == 3.0
        await poll_page(user, workspace_page)
        await user.should_see(marker="mixer-badge-clipping", retries=SEE_RETRIES)

        user.find(marker="mixer-toggle").click()
        await settle_ui()
        user.find(marker="mixer-mute-vocals").click()
        await settle_ui()

        assert _count(user, "mixer-badge-clipping") == 0
        user.find(marker="mixer-export").click()
        await user.should_see(marker="export-sheet", retries=SEE_RETRIES)
        assert _count(user, "export-mixdown-clipping") == 0


async def test_the_mixdown_sheet_offers_peak_normalize_off_by_default(
    harness: Harness,
) -> None:
    async for user, workspace_page in _open_page(harness):
        track_id = await _import(harness, user, workspace_page)
        await _with_separation(harness, user, track_id)

        user.find(marker="mixer-export").click()
        await user.should_see(marker="export-sheet", retries=SEE_RETRIES)

        checkbox = _only(user, "export-normalize")
        assert checkbox.value is False
        assert checkbox.text == i18n.t("export.normalize.label")
        assert _only(user, "export-normalize-hint").text == i18n.t("export.normalize.hint")
        assert _count(user, "export-mixdown-normalize-note") == 0

        user.find(marker="export-format-flac24").click()
        await wait_until(
            lambda user=user: format_is_active(user, ExportFormat.FLAC24),
            message="the Mixdown format did not switch to FLAC",
        )
        assert normalize_state(user) == (False, i18n.t("export.normalize.label"))

        user.find(marker="export-normalize").click()
        await wait_until(
            lambda user=user: normalize_state(user) == (True, i18n.t("export.normalize.label")),
            message="peak normalize did not turn on",
        )
        user.find(marker="export-format-mp3_320").click()
        await wait_until(
            lambda user=user: (
                format_is_active(user, ExportFormat.MP3_320)
                and normalize_state(user) == (True, i18n.t("export.normalize.label"))
            ),
            message="peak normalize did not follow the format rerender",
        )


async def test_a_quiet_mixdown_with_normalization_shows_the_note(
    harness: Harness,
) -> None:
    async for user, workspace_page in _open_page(harness):
        track_id = await _import(harness, user, workspace_page)
        await _with_separation(harness, user, track_id)

        user.find(marker="mixer-export").click()
        await user.should_see(marker="export-sheet", retries=SEE_RETRIES)
        user.find(marker="export-normalize").click()
        await user.should_see(marker="export-mixdown-normalize-note", retries=SEE_RETRIES)

        note = _only(user, "export-mixdown-normalize-note")
        assert note.text == i18n.t("export.normalize.mixdown_note")
        assert "sf-fineprint" in note.classes
        assert _count(user, "export-mixdown-clipping") == 0
        assert _enabled(user, "export-confirm") is True


async def test_a_hot_mixdown_with_normalization_shows_the_note_instead_of_the_warning(
    harness: Harness,
) -> None:
    async for user, workspace_page in _open_page(harness):
        track_id = await _import(harness, user, workspace_page)
        await _with_separation(harness, user, track_id)
        harness.media.mix_peak_dbfs = 3.0
        user.find(marker="mixer-toggle").click()
        target = await wait_for_mix(harness, track_id)
        assert target.clip_peak_dbfs == 3.0
        await poll_page(user, workspace_page)

        user.find(marker="mixer-export").click()
        await user.should_see(marker="export-sheet", retries=SEE_RETRIES)
        await user.should_see(marker="export-mixdown-clipping", retries=SEE_RETRIES)
        assert _count(user, "export-mixdown-normalize-note") == 0

        user.find(marker="export-normalize").click()
        await user.should_see(marker="export-mixdown-normalize-note", retries=SEE_RETRIES)
        await user.should_not_see(marker="export-mixdown-clipping", retries=NOT_SEE_RETRIES)
        assert _only(user, "export-mixdown-normalize-note").text == i18n.t(
            "export.normalize.mixdown_note"
        )
        assert _enabled(user, "export-confirm") is True


async def test_the_mixdown_normalization_choice_reaches_the_job_and_retry(
    harness: Harness,
) -> None:
    async for user, workspace_page in _open_page(harness):
        track_id = await _import(harness, user, workspace_page)
        await _with_separation(harness, user, track_id)
        destination = harness.root / "exports"
        destination.mkdir()
        harness.save_backend.results = [str(destination / "Normalized.wav")]
        harness.media.encode_error = WarblekitError(
            errors.MEDIA_ENCODE_FAILED,
            "forced encode failure",
            retryable=True,
        )

        user.find(marker="mixer-export").click()
        await user.should_see(marker="export-sheet", retries=SEE_RETRIES)
        user.find(marker="export-normalize").click()
        await wait_until(
            lambda user=user: normalize_state(user) == (True, i18n.t("export.normalize.label")),
            message="peak normalize did not turn on before submit",
        )
        user.find(marker="export-confirm").click()
        await user.should_not_see(marker="export-sheet", retries=NOT_SEE_RETRIES)
        await finish_jobs(harness, user, workspace_page, expected_jobs=2)
        await user.should_see(marker="export-failure", retries=SEE_RETRIES)

        assert len(harness.save_backend.calls) == 1
        assert [gain for _, _, gain, _ in harness.media.export_calls] == [pytest.approx(2.0)]

        harness.media.encode_error = None
        user.find(marker="export-retry").click()
        await finish_jobs(harness, user, workspace_page, expected_jobs=3)

        assert len(harness.save_backend.calls) == 1
        assert [gain for _, _, gain, _ in harness.media.export_calls] == [
            pytest.approx(2.0),
            pytest.approx(2.0),
        ]
        exports = [job for job in harness.runner.jobs() if job.kind.value == "export"]
        succeeded = next(job for job in exports if job.state.value == "succeeded")
        manifest = json.loads(succeeded.result_keys["manifest"])
        assert manifest["gain_db"] == 0.0
        assert manifest["normalization"] == "peak"
        assert manifest["normalization_target_dbfs"] == -1.0
        assert manifest["normalization_peak_dbfs"] == pytest.approx(-3.0)
        assert manifest["normalization_gain_db"] == pytest.approx(2.0)
        assert manifest["applied_gain_db"] == pytest.approx(2.0)
        assert manifest["mixdown"]["peak_dbfs"] == pytest.approx(-3.0)
        assert (destination / "Normalized.wav").is_file()
        await user.should_see(marker="export-success", retries=SEE_RETRIES)


async def test_mixdown_peak_normalize_is_remembered_per_track(harness: Harness) -> None:
    async for user, workspace_page in _open_page(harness):
        first_id = await _import(harness, user, workspace_page, "First.wav")
        await _with_separation(harness, user, first_id)
        user.find(marker="mixer-export").click()
        await user.should_see(marker="export-sheet", retries=SEE_RETRIES)
        user.find(marker="export-normalize").click()
        await wait_until(
            lambda user=user: normalize_state(user) == (True, i18n.t("export.normalize.label")),
            message="peak normalize did not turn on for the first track",
        )
        user.find(marker="export-cancel").click()
        await user.should_not_see(marker="export-sheet", retries=NOT_SEE_RETRIES)

        await _import(harness, user, workspace_page, "Second.wav")
        second_id = next(
            track.track_id
            for track in harness.service.snapshot().tracks
            if track.track_id != first_id
        )
        second_source = next(
            track.source_id
            for track in harness.service.snapshot().tracks
            if track.track_id == second_id
        )
        user.find(marker=f"track-row-{second_id}").click()
        await user.should_see("Local file · Second.wav", retries=SEE_RETRIES)
        harness.add_separation(second_source)
        user.find(marker=f"track-row-{second_id}").click()
        await user.should_see(marker="mixer-export", retries=SEE_RETRIES)

        user.find(marker="mixer-export").click()
        await user.should_see(marker="export-sheet", retries=SEE_RETRIES)
        await wait_until(
            lambda user=user: default_name(user) == "Second - Mixdown.wav",
            message="the Mixdown sheet did not switch to the second track",
        )
        assert normalize_state(user) == (False, i18n.t("export.normalize.label"))
        user.find(marker="export-cancel").click()
        await user.should_not_see(marker="export-sheet", retries=NOT_SEE_RETRIES)

        user.find(marker=f"track-row-{first_id}").click()
        await user.should_see("Local file · First.wav", retries=SEE_RETRIES)
        await user.should_see(marker="mixer-export", retries=SEE_RETRIES)
        user.find(marker="mixer-export").click()
        await user.should_see(marker="export-sheet", retries=SEE_RETRIES)
        await wait_until(
            lambda user=user: default_name(user) == "First - Mixdown.wav",
            message="the Mixdown sheet did not switch back to the first track",
        )
        assert normalize_state(user) == (True, i18n.t("export.normalize.label"))


async def test_mixdown_peak_normalize_is_disabled_while_the_save_dialog_is_open(
    harness: Harness,
) -> None:
    async for user, workspace_page in _open_page(harness):
        track_id = await _import(harness, user, workspace_page)
        await _with_separation(harness, user, track_id)
        destination = harness.root / "exports"
        destination.mkdir()
        harness.save_backend.results = [str(destination / "Song - Mixdown.wav")]
        harness.save_backend.gate = threading.Event()

        user.find(marker="mixer-export").click()
        await user.should_see(marker="export-sheet", retries=SEE_RETRIES)
        assert _enabled(user, "export-normalize") is True

        user.find(marker="export-confirm").click()
        assert await asyncio.to_thread(harness.save_backend.requested.wait, 5)
        assert _enabled(user, "export-normalize") is False

        gate = harness.save_backend.gate
        assert gate is not None
        harness.save_backend.gate = None
        gate.set()
        await user.should_not_see(marker="export-sheet", retries=NOT_SEE_RETRIES)
        await finish_jobs(harness, user, workspace_page, expected_jobs=2)
        assert (destination / "Song - Mixdown.wav").is_file()


async def test_an_empty_audible_set_is_refused_before_a_job(harness: Harness) -> None:
    async for user, workspace_page in _open_page(harness):
        track_id = await _import(harness, user, workspace_page)
        await _with_separation(harness, user, track_id)
        for role in STEMS:
            await _click_toggle(user, f"mixer-mute-{role}")

        user.find(marker="mixer-export").click()
        await user.should_see(marker="export-sheet", retries=SEE_RETRIES)
        await user.should_see(i18n.t("export.mixdown.nothing_audible"))
        assert _enabled(user, "export-confirm") is False
        assert _enabled(user, "export-cancel") is True

        assert [job.kind.value for job in harness.runner.jobs()] == ["import_local"]

        await _click_toggle(user, "mixer-mute-vocals")
        user.find(marker="export-cancel").click()
        await user.should_not_see(marker="export-sheet", retries=NOT_SEE_RETRIES)
        user.find(marker="mixer-export").click()
        await user.should_see(marker="export-sheet", retries=SEE_RETRIES)
        assert _count(user, "export-mixdown-nothing-audible") == 0
        assert _enabled(user, "export-confirm") is True


async def test_mute_solo_and_gain_reach_the_job_unchanged(harness: Harness) -> None:
    async for user, workspace_page in _open_page(harness):
        track_id = await _import(harness, user, workspace_page)
        await _with_separation(harness, user, track_id)
        await _set_gain(user, "vocals", 3.0)
        await _click_toggle(user, "mixer-mute-drums")
        await _click_toggle(user, "mixer-solo-bass")

        user.find(marker="mixer-export").click()
        await user.should_see(marker="export-sheet", retries=SEE_RETRIES)
        assert _only(user, "export-mixdown-gain-vocals").text == "+3.0 dB"
        assert _only(user, "export-mixdown-state-vocals").text == i18n.t(
            "export.mixdown.muted_by_solo"
        )
        assert _only(user, "export-mixdown-state-drums").text == i18n.t("export.mixdown.muted")
        assert _only(user, "export-mixdown-state-bass").text == i18n.t("export.mixdown.soloed")
        assert _only(user, "export-mixdown-state-other").text == i18n.t(
            "export.mixdown.muted_by_solo"
        )

        destination = harness.root / "exports"
        destination.mkdir()
        harness.save_backend.results = [str(destination / "Balance.wav")]
        user.find(marker="export-confirm").click()
        await user.should_not_see(marker="export-sheet", retries=NOT_SEE_RETRIES)
        await finish_jobs(harness, user, workspace_page, expected_jobs=2)

        assert (destination / "Balance.wav").is_file()
        manifest = json.loads(_export_job(harness).result_keys["manifest"])
        assert manifest["mixdown"]["channels"] == [
            {"role": "vocals", "gain_db": 3.0, "muted": False, "soloed": False},
            {"role": "drums", "gain_db": 0.0, "muted": True, "soloed": False},
            {"role": "bass", "gain_db": 0.0, "muted": False, "soloed": True},
            {"role": "other", "gain_db": 0.0, "muted": False, "soloed": False},
        ]


async def test_the_balance_rows_render_classed_neutral_muted_and_muted_by_solo(
    harness: Harness,
) -> None:
    async for user, workspace_page in _open_page(harness):
        track_id = await _import(harness, user, workspace_page)
        await _with_separation(harness, user, track_id)

        user.find(marker="mixer-export").click()
        await user.should_see(marker="export-sheet", retries=SEE_RETRIES)
        assert "sf-mixdown-balance" in _only(user, "export-mixdown-balance").classes
        for role in STEMS:
            row = _only(user, f"export-mixdown-channel-{role}")
            assert "sf-mixdown-row" in row.classes
            assert "is-muted" not in row.classes
            assert "sf-mixdown-stem" in _only(user, f"export-mixdown-stem-{role}").classes
            assert "sf-mixdown-db" in _only(user, f"export-mixdown-gain-{role}").classes
            assert "sf-mixdown-state" in _only(user, f"export-mixdown-state-{role}").classes
        user.find(marker="export-cancel").click()
        await user.should_not_see(marker="export-sheet", retries=NOT_SEE_RETRIES)

        await _click_toggle(user, "mixer-mute-drums")
        await _click_toggle(user, "mixer-solo-bass")
        user.find(marker="mixer-export").click()
        await user.should_see(marker="export-sheet", retries=SEE_RETRIES)

        drums = _only(user, "export-mixdown-channel-drums")
        assert "is-muted" in drums.classes
        assert _only(user, "export-mixdown-state-drums").text == i18n.t("export.mixdown.muted")
        vocals = _only(user, "export-mixdown-channel-vocals")
        assert "is-muted" in vocals.classes
        assert _only(user, "export-mixdown-state-vocals").text == i18n.t(
            "export.mixdown.muted_by_solo"
        )
        bass = _only(user, "export-mixdown-channel-bass")
        assert "is-muted" not in bass.classes
        assert _only(user, "export-mixdown-state-bass").text == i18n.t("export.mixdown.soloed")


async def test_a_neutral_original_mixdown_writes_one_file(harness: Harness) -> None:
    async for user, workspace_page in _open_page(harness):
        track_id = await _import(harness, user, workspace_page)
        await _with_separation(harness, user, track_id)
        destination = harness.root / "exports"
        destination.mkdir()
        harness.save_backend.results = [str(destination / "Song - Mixdown.wav")]

        user.find(marker="mixer-export").click()
        await user.should_see(marker="export-sheet", retries=SEE_RETRIES)
        assert _only(user, "export-default-name").text == "Song - Mixdown.wav"
        assert _count(user, "export-mixdown-clipping") == 0
        user.find(marker="export-confirm").click()
        await user.should_not_see(marker="export-sheet", retries=NOT_SEE_RETRIES)
        await finish_jobs(harness, user, workspace_page, expected_jobs=2)

        final = destination / "Song - Mixdown.wav"
        assert harness.save_backend.calls[0][0] == "Song - Mixdown.wav"
        assert final.is_file()
        assert final.read_bytes().startswith(b"encoded:")
        _assert_no_partial(destination)
        assert list(harness.artifacts.staging_dir.iterdir()) == []
        manifest = json.loads(_export_job(harness).result_keys["manifest"])
        assert "section" not in manifest
        assert manifest["mixdown"]["version"] == "original"
        await user.should_see(marker="export-success", retries=SEE_RETRIES)
        assert str(final) in _only(user, "export-destination").text


async def test_a_stored_template_drives_the_mixdown_name_seed_and_typed_name_wins(
    harness: Harness,
) -> None:
    async for user, workspace_page in _open_page(harness):
        track_id = await _import(harness, user, workspace_page)
        await _with_separation(harness, user, track_id)
        harness.settings.set_export_filename_template("{output} - {track}")
        destination = harness.root / "exports"
        destination.mkdir()
        harness.save_backend.results = [str(destination / "Typed Mixdown.wav")]

        user.find(marker="mixer-export").click()
        await user.should_see(marker="export-sheet", retries=SEE_RETRIES)
        assert _only(user, "export-default-name").text == "Mixdown - Song.wav"
        user.find(marker="export-confirm").click()
        await user.should_not_see(marker="export-sheet", retries=NOT_SEE_RETRIES)
        await finish_jobs(harness, user, workspace_page, expected_jobs=2)

        assert harness.save_backend.calls[0][0] == "Mixdown - Song.wav"
        assert (destination / "Typed Mixdown.wav").is_file()


async def test_a_failed_mixdown_keeps_the_frozen_template_for_every_retry_path(
    harness: Harness,
) -> None:
    async for user, workspace_page in _open_page(harness):
        track_id = await _import(harness, user, workspace_page)
        await _with_separation(harness, user, track_id)
        await _set_section(user)
        first_template = "{version} - {track}[ - {output}][ {section}]"
        second_template = "{output} - {track}"
        harness.settings.set_export_filename_template(first_template)
        frozen_name = "Original - Song - Mixdown [0m10.000s-0m20.000s].wav"
        destination = harness.root / "exports"
        destination.mkdir()
        harness.save_backend.results = [str(destination / "Blocked Mixdown.wav")]

        user.find(marker="mixer-export").click()
        await user.should_see(marker="export-sheet", retries=SEE_RETRIES)
        assert _only(user, "export-default-name").text == frozen_name
        harness.media.encode_error = WarblekitError(
            errors.EXPORT_WRITE_FAILED,
            "forced destination failure",
            retryable=True,
        )
        user.find(marker="export-confirm").click()
        await user.should_not_see(marker="export-sheet", retries=NOT_SEE_RETRIES)
        await finish_jobs(harness, user, workspace_page, expected_jobs=2)
        await user.should_see(marker="export-failure", retries=SEE_RETRIES)

        harness.media.encode_error = None
        harness.settings.set_export_filename_template(second_template)
        user.find(marker="export-choose-folder").click()
        await user.should_see(marker="export-sheet")
        assert _only(user, "export-default-name").text == frozen_name
        assert str(destination) in _only(user, "export-destination-hint").text
        user.find(marker="export-cancel").click()
        await user.should_not_see(marker="export-sheet", retries=NOT_SEE_RETRIES)
        await user.should_see(marker="export-failure", retries=SEE_RETRIES)

        user.find(marker="export-retry").click()
        await finish_jobs(harness, user, workspace_page, expected_jobs=3)

        assert (destination / "Blocked Mixdown.wav").is_file()
        assert len(harness.save_backend.calls) == 1


async def test_a_stems_render_mixdown_keeps_pitch_speed_and_source_tags(
    harness: Harness,
) -> None:
    async for user, workspace_page in _open_page(harness):
        track_id = await _import(harness, user, workspace_page)
        source_id = harness.service.snapshot().tracks[0].source_id
        render_key = harness.add_stems_render(
            source_id,
            semitones=3,
            speed_percent=90,
            duration_s=DURATION_S * 100 / 90,
        )
        await poll_page(user, workspace_page)
        user.find(marker=f"track-row-{track_id}").click()
        await user.should_see(marker=f"output-tab-{render_key}", retries=SEE_RETRIES)
        user.find(marker=f"output-tab-{render_key}").click()
        await user.should_see(marker="mixer-export", retries=SEE_RETRIES)

        user.find(marker="mixer-export").click()
        await user.should_see(marker="export-sheet", retries=SEE_RETRIES)
        assert _only(user, "export-mixdown-version").text == "+3 · 90%"
        user.find(marker="export-format-flac24").click()
        await wait_until(
            lambda user=user: (
                format_is_active(user, ExportFormat.FLAC24)
                and default_name(user) == "Song - Mixdown +3st 90pct.flac"
            ),
            message="the Mixdown export name did not follow the format rerender",
        )

        destination = harness.root / "exports"
        destination.mkdir()
        harness.save_backend.results = [str(destination / "Song - Mixdown +3st 90pct.flac")]
        user.find(marker="export-confirm").click()
        await user.should_not_see(marker="export-sheet", retries=NOT_SEE_RETRIES)
        await finish_jobs(harness, user, workspace_page, expected_jobs=2)

        final = destination / "Song - Mixdown +3st 90pct.flac"
        assert final.read_bytes().startswith(b"encoded:")
        tagged = list(harness.media.tags_by_path.values())
        assert len(tagged) == 1
        assert tagged[0]["title"] == "Song"
        export_job = next(job for job in harness.runner.jobs() if job.kind.value == "export")
        result = harness.service.export_result(export_job.job_id)
        assert result is not None
        assert result.format is ExportFormat.FLAC24
        _assert_no_partial(destination)


async def test_a_section_mixdown_on_a_stems_render_keeps_the_version_grammar(
    harness: Harness,
) -> None:
    async for user, workspace_page in _open_page(harness):
        track_id = await _import(harness, user, workspace_page)
        source_id = harness.service.snapshot().tracks[0].source_id
        render_key = harness.add_stems_render(
            source_id,
            semitones=3,
            speed_percent=90,
            duration_s=DURATION_S * 100 / 90,
        )
        await poll_page(user, workspace_page)
        user.find(marker=f"track-row-{track_id}").click()
        await user.should_see(marker=f"output-tab-{render_key}", retries=SEE_RETRIES)
        user.find(marker=f"output-tab-{render_key}").click()
        await user.should_see(marker="mixer-export", retries=SEE_RETRIES)
        await _set_section(user)

        user.find(marker="mixer-export").click()
        await user.should_see(marker="export-sheet", retries=SEE_RETRIES)
        assert _only(user, "export-section-in").text == "0:10.000"
        assert _only(user, "export-section-out").text == "0:20.000"
        assert _only(user, "export-section-length").text == "0:10.000"
        assert _count(user, "export-section-scope") == 0
        assert _count(user, "save-original") == 0
        user.find(marker="export-format-flac24").click()
        suggested = "Song - Mixdown +3st 90pct [0m10.000s-0m20.000s].flac"
        await wait_until(
            lambda user=user, suggested=suggested: (
                format_is_active(user, ExportFormat.FLAC24) and default_name(user) == suggested
            ),
            message="the section Mixdown export name did not follow the format rerender",
        )

        destination = harness.root / "exports"
        destination.mkdir()
        harness.save_backend.results = [str(destination / suggested)]
        user.find(marker="export-confirm").click()
        await user.should_not_see(marker="export-sheet", retries=NOT_SEE_RETRIES)
        await finish_jobs(harness, user, workspace_page, expected_jobs=2)

        assert (destination / suggested).is_file()
        manifest = json.loads(_export_job(harness).result_keys["manifest"])
        assert manifest["target"] == f"mixdown:{render_key}"
        assert manifest["section"] == {
            "start_sample": 441_000,
            "end_sample": 882_000,
            "duration_s": 10.0,
        }
        _assert_no_partial(destination)


async def test_a_custom_section_destination_name_is_used_as_given(
    harness: Harness,
) -> None:
    async for user, workspace_page in _open_page(harness):
        track_id = await _import(harness, user, workspace_page)
        await _with_separation(harness, user, track_id)
        await _set_section(user)
        destination = harness.root / "exports"
        destination.mkdir()
        harness.save_backend.results = [str(destination / "My Own Take.wav")]

        user.find(marker="mixer-export").click()
        await user.should_see(marker="export-sheet", retries=SEE_RETRIES)
        user.find(marker="export-confirm").click()
        await user.should_not_see(marker="export-sheet", retries=NOT_SEE_RETRIES)
        await finish_jobs(harness, user, workspace_page, expected_jobs=2)

        final = destination / "My Own Take.wav"
        assert final.is_file()
        assert [path.name for path in destination.iterdir()] == ["My Own Take.wav"]
        manifest = json.loads(_export_job(harness).result_keys["manifest"])
        assert manifest["file"] == "My Own Take.wav"
        assert manifest["section"]["start_sample"] == 441_000


async def test_the_mixer_action_opens_the_sheet_with_the_version_and_balance(
    harness: Harness,
) -> None:
    async for user, workspace_page in _open_page(harness):
        track_id = await _import(harness, user, workspace_page)
        await _with_separation(harness, user, track_id)

        user.find(marker="mixer-export").click()
        await user.should_see(marker="export-sheet", retries=SEE_RETRIES)

        await user.should_see(i18n.t("export.mixdown.title"))
        assert _only(user, "export-mixdown-version").text == i18n.t("common.original")
        assert _count(user, "export-mixdown-channel") == len(STEMS)
        for role in STEMS:
            assert _only(user, f"export-mixdown-stem-{role}").text == i18n.t(f"role.{role}")
            assert _only(user, f"export-mixdown-gain-{role}").text == "0.0 dB"
            assert _only(user, f"export-mixdown-state-{role}").text == ""


async def test_a_missing_media_engine_disables_the_action_without_raising(
    tmp_path: Path,
) -> None:
    harness = Harness(
        root=tmp_path,
        media=None,
        open_dialog=FakeOpenDialog(),
        save_backend=FakeSaveBackend(),
        folder_dialog=FakeFolderDialog(),
    )
    track = harness.add_track()
    harness.add_separation(track.source_id)
    harness.runner.start()
    try:
        async for user, _workspace_page in _open_page(harness):
            await user.should_see(marker=f"track-row-{track.track_id}")
            user.find(marker=f"track-row-{track.track_id}").click()
            await user.should_see(marker="mixer-card")

            assert harness.service.mixdown_available(track, "original") is False
            assert _count(user, "mixer-export") == 1
            assert _enabled(user, "mixer-export") is False
    finally:
        harness.runner.stop(timeout=10)


async def test_a_separation_in_flight_disables_the_action_until_it_finishes(
    harness: Harness,
) -> None:
    gate = threading.Event()
    started = threading.Event()

    def wait(_ctx) -> None:
        started.set()
        gate.wait(10)

    async for user, workspace_page in _open_page(harness):
        track_id = await _import(harness, user, workspace_page)
        await _with_separation(harness, user, track_id)

        job_id = harness.runner.submit(
            Job(kind=JobKind.SEPARATE, identity=("mixdown-active",), run=wait)
        )
        assert await asyncio.to_thread(started.wait, 5)
        with user:
            workspace_page._separation_jobs[job_id] = track_id
        await poll_page(user, workspace_page)

        assert _enabled(user, "mixer-export") is False
        user.find(marker="mixer-export").click()
        await settle_ui()
        assert _count(user, "export-sheet") == 0

        gate.set()
        assert await asyncio.to_thread(harness.runner.wait_idle, 15) is True
        await poll_page(user, workspace_page)
        assert _enabled(user, "mixer-export") is True


async def test_an_unrelated_job_does_not_disable_the_action(harness: Harness) -> None:
    gate = threading.Event()
    started = threading.Event()

    def wait(_ctx) -> None:
        started.set()
        gate.wait(10)

    async for user, workspace_page in _open_page(harness):
        track_id = await _import(harness, user, workspace_page)
        await _with_separation(harness, user, track_id)

        harness.runner.submit(Job(kind=JobKind.EXPORT, identity=("unrelated",), run=wait))
        assert await asyncio.to_thread(started.wait, 5)
        await poll_page(user, workspace_page)

        assert _enabled(user, "mixer-export") is True
        user.find(marker="mixer-export").click()
        await user.should_see(marker="export-sheet", retries=SEE_RETRIES)

        gate.set()
        assert await asyncio.to_thread(harness.runner.wait_idle, 15) is True


async def test_a_failed_preview_render_leaves_the_action_enabled_and_exports(
    harness: Harness,
) -> None:
    async for user, workspace_page in _open_page(harness):
        track_id = await _import(harness, user, workspace_page)
        await _with_separation(harness, user, track_id)

        harness.media.fail_mix = WarblekitError(
            errors.MEDIA_ENCODE_FAILED,
            "fake mix failure",
        )
        user.find(marker="mixer-toggle").click()
        failed = await wait_for_mix(harness, track_id)
        assert failed.status == "failed"
        await poll_page(user, workspace_page)
        await user.should_see(marker="mixer-error", retries=SEE_RETRIES)
        assert _count(user, "mixer-retry") == 1
        assert _enabled(user, "mixer-export") is True

        harness.media.fail_mix = None
        destination = harness.root / "exports"
        destination.mkdir()
        harness.save_backend.results = [str(destination / "AfterFailure.wav")]
        user.find(marker="mixer-export").click()
        await user.should_see(marker="export-sheet", retries=SEE_RETRIES)
        user.find(marker="export-confirm").click()
        await user.should_not_see(marker="export-sheet", retries=NOT_SEE_RETRIES)
        await finish_jobs(harness, user, workspace_page, expected_jobs=2)

        assert (destination / "AfterFailure.wav").is_file()
        _assert_no_partial(destination)


@pytest.mark.parametrize("peak", [0.0, None])
async def test_a_non_positive_peak_has_no_clipping_warning_and_still_exports(
    harness: Harness,
    peak: float | None,
) -> None:
    async for user, workspace_page in _open_page(harness):
        track_id = await _import(harness, user, workspace_page)
        await _with_separation(harness, user, track_id)
        if peak is not None:
            harness.media.mix_peak_dbfs = peak
            user.find(marker="mixer-toggle").click()
            target = await wait_for_mix(harness, track_id)
            assert target.clip_peak_dbfs == peak
            await poll_page(user, workspace_page)

        destination = harness.root / "exports"
        destination.mkdir()
        harness.save_backend.results = [str(destination / "Unclipped.wav")]
        user.find(marker="mixer-export").click()
        await user.should_see(marker="export-sheet", retries=SEE_RETRIES)
        assert _count(user, "export-mixdown-clipping") == 0
        assert _enabled(user, "export-confirm") is True
        user.find(marker="export-confirm").click()
        await user.should_not_see(marker="export-sheet", retries=NOT_SEE_RETRIES)
        await finish_jobs(harness, user, workspace_page, expected_jobs=2)

        assert (destination / "Unclipped.wav").is_file()


async def test_a_stem_muted_by_another_stem_solo_is_legible_in_the_balance(
    harness: Harness,
) -> None:
    async for user, workspace_page in _open_page(harness):
        track_id = await _import(harness, user, workspace_page)
        await _with_separation(harness, user, track_id)
        await _click_toggle(user, "mixer-solo-vocals")

        user.find(marker="mixer-export").click()
        await user.should_see(marker="export-sheet", retries=SEE_RETRIES)

        assert _only(user, "export-mixdown-state-vocals").text == i18n.t("export.mixdown.soloed")
        for role in ("drums", "bass", "other"):
            assert _only(user, f"export-mixdown-state-{role}").text == i18n.t(
                "export.mixdown.muted_by_solo"
            )
            assert "is-muted" in _only(user, f"export-mixdown-channel-{role}").classes


async def test_the_mixdown_action_and_sheet_controls_are_accessible(
    harness: Harness,
) -> None:
    async for user, workspace_page in _open_page(harness):
        track_id = await _import(harness, user, workspace_page)
        await _with_separation(harness, user, track_id)

        action = _only(user, "mixer-export")
        assert action.props["aria-label"] == i18n.t("page.mixer_export_mixdown")
        assert "disabled" not in action.props

        user.find(marker="mixer-export").click()
        await user.should_see(marker="export-sheet", retries=SEE_RETRIES)
        for fmt in (ExportFormat.WAV24, ExportFormat.FLAC24, ExportFormat.MP3_320):
            row = _only(user, f"export-format-{fmt.value}")
            assert row.props["role"] == "radio"
            assert row.props["tabindex"] == "0"
            assert row.props["aria-label"] == i18n.t(
                "export.format_option",
                format=i18n.t(f"export.format.{fmt.value}"),
            )
            assert row.props["aria-checked"] in {"true", "false"}

        assert _only(user, "export-cancel").props["aria-label"] == i18n.t("common.cancel")
        assert _only(user, "export-confirm").props["aria-label"] == i18n.t("common.export")


async def test_a_degraded_preview_mode_still_exports_a_mixdown(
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
        open_dialog=FakeOpenDialog(),
        save_backend=FakeSaveBackend(),
        folder_dialog=FakeFolderDialog(),
        preflight_report=report,
    )
    harness.runner.start()
    try:
        async for user, workspace_page in _open_page(harness):
            track_id = await _import(harness, user, workspace_page)
            await _with_separation(harness, user, track_id)

            await user.should_see(marker="playback-banner")
            assert _count(user, "mixer-card") == 1
            assert _count(user, "mixer-toggle") == 0
            assert _count(user, "mixer-unavailable") == 0
            assert _enabled(user, "mixer-export") is True
            assert harness.media.mix_calls == 0
            assert harness.service.mix_preview_target(track_id).status == "idle"

            destination = harness.root / "exports"
            destination.mkdir()
            harness.save_backend.results = [str(destination / "Degraded.wav")]
            user.find(marker="mixer-export").click()
            await user.should_see(marker="export-sheet")
            user.find(marker="export-confirm").click()
            await user.should_not_see(marker="export-sheet", retries=NOT_SEE_RETRIES)
            await finish_jobs(harness, user, workspace_page, expected_jobs=2)

            assert (destination / "Degraded.wav").is_file()
            _assert_no_partial(destination)
            # The one mix call belongs to the Mixdown Job, never a Preview.
            assert harness.media.mix_calls == 1
    finally:
        harness.runner.stop(timeout=10)
