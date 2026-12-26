"""Headless Export flow: sheet, native save seam, Job bar, errors, and Retry.

Everything runs through NiceGUI's user simulation. The media adapter is a fake
that writes stand-ins and never spawns FFmpeg; the save dialog backend is
injected and never opens pywebview. Every write stays under ``tmp_path`` and no
test touches the network.
"""

from __future__ import annotations

import asyncio
import errno
import hashlib
import json
import logging
import threading
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

import pytest
from element_queries import (
    default_name,
    format_is_active,
    is_enabled_if_present,
    maybe_only,
    normalize_state,
    section_state,
    section_values,
)
from media_fake import FakeMedia
from nicegui.testing.user_simulation import user_simulation
from waits import NOT_SEE_RETRIES, SEE_RETRIES, finish_jobs, poll_page, settle_ui, wait_until

from warblekit import errors, i18n
from warblekit.application import (
    ExportBatchItem,
    ExportBatchItemState,
    ExportBatchResult,
    ServiceEngines,
    WorkspaceService,
)
from warblekit.artifacts import ArtifactStore
from warblekit.domain.display import EXPORT_SHIFTED_LABEL_KEY, ORIGINAL_LABEL_KEY, LabelRef
from warblekit.domain.section import Section
from warblekit.engines.media import ExportFormat
from warblekit.errors import WarblekitError
from warblekit.integration.dialogs import (
    NATIVE_SAVE_FILTERS,
    SAVE_FILTERS,
    NativeSaveDialog,
    normalize_selected_paths,
)
from warblekit.jobs.runner import JobRunner
from warblekit.pipeline import save_original_job
from warblekit.platform.paths import AppPaths
from warblekit.settings import SettingsStore
from warblekit.ui import formatting, page
from warblekit.ui.components.export import (
    ExportBatchNotice,
    ExportBatchSpec,
    ExportBatchStatusBar,
)

pytestmark = pytest.mark.ui

DURATION_S = 42.0
LOG = logging.getLogger("test.export-ui")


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
            await asyncio.to_thread(self.gate.wait, 5)
        if not self.results:
            return None
        result = self.results.pop(0)
        return None if result is None else [result]


class FakeFolderDialog:
    """The native folder seam; each call pops the next scripted directory."""

    def __init__(self, results: Sequence[Path | None] = ()) -> None:
        self.results = list(results)
        self.calls: list[Path | None] = []

    async def choose_folder(self, *, directory: Path | None = None) -> Path | None:
        self.calls.append(directory)
        if not self.results:
            return None
        return self.results.pop(0)


class FlakyCommit:
    """Fail one destination commit, then delegate to the real atomic rename."""

    def __init__(self, real, *, fail_on: int = 2) -> None:
        self._real = real
        self._fail_on = fail_on
        self.calls = 0

    def __call__(self, partial: Path, **kwargs: object) -> Path:
        self.calls += 1
        if self.calls == self._fail_on:
            raise PermissionError(13, "injected destination failure")
        return self._real(partial, **kwargs)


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
    open_dialog: FakeOpenDialog
    save_backend: FakeSaveBackend
    folder_dialog: FakeFolderDialog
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
            dialogs=self.open_dialog,
            save_dialog=NativeSaveDialog(backend=self.save_backend),
            folder_dialog=self.folder_dialog,
        )

    def source_file(self, name: str = "My Song.WAV") -> Path:
        path = self.root / name
        path.write_bytes(b"fake source bytes for " + name.encode())
        return path

    def add_separation(
        self,
        source_id: str,
        *,
        gain_db: float = 0.0,
        previews: bool = False,
    ) -> None:
        staging = self.artifacts.stage("ui-export-separation")
        files: list[Mapping[str, object]] = []
        for role in ("vocals", "drums", "bass", "other", "instrumental"):
            data = f"{role}-audio".encode()
            (staging / f"{role}.wav").write_bytes(data)
            files.append(_file_entry(f"{role}.wav", role, data))
            if previews:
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
                "gain_db": gain_db,
                "files": files,
            },
        )

    def add_render(
        self,
        source_id: str,
        *,
        semitones: int = 3,
        speed_percent: int = 100,
        duration_s: float | None = None,
        stems: bool = False,
    ) -> str:
        key = f"render-{'stems' if stems else 'original'}-{semitones}"
        if speed_percent != 100:
            key += f"-s{speed_percent}"
        staging = self.artifacts.stage(f"ui-export-{key}")
        roles = ("original",) if not stems else ("vocals", "drums", "bass", "other", "instrumental")
        files: list[Mapping[str, object]] = []
        for role in roles:
            data = f"render-{role}-{semitones}".encode()
            (staging / f"{role}.wav").write_bytes(data)
            files.append(_file_entry(f"{role}.wav", role, data))
        preview_role = "instrumental" if stems else "original"
        preview = f"render-{preview_role}-preview-{semitones}".encode()
        (staging / f"{preview_role}_preview.mp3").write_bytes(preview)
        files.append(_file_entry(f"{preview_role}_preview.mp3", f"{preview_role}_preview", preview))
        self.artifacts.commit_render(
            staging,
            key,
            {
                "schema_version": 2,
                "kind": "render",
                "source_id": source_id,
                "render_key": key,
                "created_at": datetime.now(UTC).isoformat(),
                "scope": "stems" if stems else "original",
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


def _tab_pressed(user, key: str) -> bool:
    tab = maybe_only(user, f"output-tab-{key}")
    return tab is not None and tab.props.get("aria-pressed") == "true"


def _enabled(user, marker: str) -> bool:
    element = _only(user, marker)
    if hasattr(element, "enabled"):
        return bool(element.enabled)
    return "disabled" not in element.props


def _active_formats(user, formats: Sequence[ExportFormat]) -> set[ExportFormat]:
    return {
        fmt for fmt in formats if "is-active" in _only(user, f"export-format-{fmt.value}").classes
    }


def _count(user, marker: str) -> int:
    try:
        return len(user.find(marker=marker).elements)
    except AssertionError:
        return 0


def _assert_no_partial(directory: Path) -> None:
    assert not list(directory.rglob("*.partial")), list(directory.rglob("*"))


def _assert_active_format(user, fmt: ExportFormat) -> None:
    """The chosen format is the one the sheet would submit."""
    assert _only(user, "export-default-name").text.endswith(fmt.suffix)


async def _open_sheet(user) -> None:
    await user.should_see(marker="export-action", retries=SEE_RETRIES)
    assert _enabled(user, "export-action") is True
    user.find(marker="export-action").click()
    await user.should_see(marker="export-sheet", retries=SEE_RETRIES)


async def _assert_sheet_closed(user) -> None:
    # Confirming submits the Job from a task, so the close follows the save seam.
    await user.should_not_see(marker="export-sheet", retries=NOT_SEE_RETRIES)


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


# ---------------------------------------------------------------------------
# Sheet contents and selection
# ---------------------------------------------------------------------------


async def test_the_sheet_is_format_only_and_keeps_the_entry_point_source(
    harness: Harness,
) -> None:
    async for user, workspace_page in _open_page(harness):
        track_id = await _import(harness, user, workspace_page)
        source_id = harness.service.snapshot().tracks[0].source_id
        harness.add_separation(source_id)
        harness.add_render(source_id, semitones=3)
        harness.add_render(source_id, semitones=-2, stems=True)
        await poll_page(user, workspace_page)
        user.find(marker=f"track-row-{track_id}").click()
        await user.should_see(marker="output-export-vocals")

        await _open_sheet(user)

        await user.should_see(i18n.t("export.title"))
        for fmt, label_key, size in (
            (ExportFormat.WAV24, "export.format.wav24", "11.1"),
            (ExportFormat.FLAC24, "export.format.flac24", "6.6"),
            (ExportFormat.MP3_320, "export.format.mp3_320", "1.7"),
        ):
            with user.scope(marker=f"export-format-{fmt.value}"):
                await user.should_see(i18n.t(label_key))
                await user.should_see(i18n.t("export.estimate", size=size))
        _assert_active_format(user, ExportFormat.WAV24)
        assert _only(user, "export-source-label").text == i18n.t(ORIGINAL_LABEL_KEY)
        assert _only(user, "export-default-name").text.endswith(".wav")
        user.find(marker="export-format-mp3_320").click()
        _assert_active_format(user, ExportFormat.MP3_320)
        assert len(user.find(marker="export-confirm").elements) == 1
        # The entry point chooses the source; the sheet does not.
        assert _count(user, "export-target-master") == 0
        assert _count(user, "export-target-stem:vocals") == 0
        await user.should_see(i18n.t("export.imported_file"))
        await user.should_see(marker="save-original")
        assert _only(user, "imported-file-meta").text.startswith("WAV · ")
        assert _only(user, "export-confirm").text == i18n.t("common.export")
        assert _count(user, "export-batch-source") == 0


async def test_a_speed_only_render_export_uses_the_rendered_name_and_duration(
    harness: Harness,
) -> None:
    async for user, workspace_page in _open_page(harness):
        track_id = await _import(harness, user, workspace_page)
        source_id = harness.service.snapshot().tracks[0].source_id
        rendered_s = DURATION_S * 100 / 90
        render_key = harness.add_render(
            source_id,
            semitones=0,
            speed_percent=90,
            duration_s=rendered_s,
        )
        await poll_page(user, workspace_page)
        user.find(marker=f"track-row-{track_id}").click()
        await user.should_see(marker=f"output-tab-{render_key}")
        assert _only(user, f"output-tab-{render_key}").text == "90%"

        user.find(marker=f"output-tab-{render_key}").click()
        await wait_until(
            lambda user=user, render_key=render_key: _tab_pressed(user, render_key),
            message="the rendered Output tab did not activate",
        )
        user.find(marker="output-export-master").click()
        await user.should_see(marker="export-sheet", retries=SEE_RETRIES)

        assert _only(user, "export-default-name").text == "Song 90pct.wav"
        assert _only(user, "export-source-label").text == "Original \u00b7 90%"
        with user.scope(marker="export-format-wav24"):
            await user.should_see(i18n.t("export.estimate", size="12.4"))


async def test_a_shifted_speed_stem_export_names_the_role_pitch_and_speed(
    harness: Harness,
) -> None:
    async for user, workspace_page in _open_page(harness):
        track_id = await _import(harness, user, workspace_page)
        source_id = harness.service.snapshot().tracks[0].source_id
        harness.add_separation(source_id)
        render_key = harness.add_render(
            source_id,
            semitones=3,
            speed_percent=90,
            duration_s=DURATION_S * 100 / 90,
            stems=True,
        )
        await poll_page(user, workspace_page)
        user.find(marker=f"track-row-{track_id}").click()
        await user.should_see(marker=f"output-tab-{render_key}")
        assert _only(user, f"output-tab-{render_key}").text == "+3 · 90%"

        user.find(marker=f"output-tab-{render_key}").click()
        await wait_until(
            lambda user=user, render_key=render_key: _tab_pressed(user, render_key),
            message="the rendered Output tab did not activate",
        )
        user.find(marker="output-export-vocals").click()
        await user.should_see(marker="export-sheet", retries=SEE_RETRIES)
        assert _only(user, "export-source-label").text == "Vocals +3 st \u00b7 90%"
        user.find(marker="export-format-flac24").click()
        await wait_until(
            lambda user=user: (
                format_is_active(user, ExportFormat.FLAC24)
                and default_name(user) == "Song - Vocals +3st 90pct.flac"
            ),
            message="the rendered export name did not follow the format rerender",
        )


async def test_a_stored_template_drives_the_single_file_name_and_save_seed(
    harness: Harness,
) -> None:
    async for user, workspace_page in _open_page(harness):
        await _import(harness, user, workspace_page)
        harness.settings.set_export_filename_template("{version} - {track}")

        await _open_sheet(user)
        assert _only(user, "export-default-name").text == "Original - Song.wav"

        destination = harness.root / "exports"
        destination.mkdir()
        harness.save_backend.results = [str(destination / "Typed.wav")]
        user.find(marker="export-confirm").click()
        await _assert_sheet_closed(user)
        await finish_jobs(harness, user, workspace_page, expected_jobs=2)

        assert harness.save_backend.calls[0][0] == "Original - Song.wav"
        assert (destination / "Typed.wav").is_file()


async def test_a_stored_template_drives_the_section_name_seed_and_typed_name_wins(
    harness: Harness,
) -> None:
    async for user, workspace_page in _open_page(harness):
        track_id = await _import(harness, user, workspace_page)
        user.find(marker=f"track-row-{track_id}").click()
        await user.should_see(marker="section-row")
        await _set_section(user)
        harness.settings.set_export_filename_template("{track} ({version})[ {section}]")

        user.find(marker="section-export").click()
        await user.should_see(marker="export-sheet")

        assert _only(user, "export-default-name").text == (
            "Song (Original) [0m10.000s-0m20.000s].wav"
        )
        destination = harness.root / "exports"
        destination.mkdir()
        harness.save_backend.results = [str(destination / "Typed Section.wav")]
        user.find(marker="export-confirm").click()
        await _assert_sheet_closed(user)
        await finish_jobs(harness, user, workspace_page, expected_jobs=2)

        assert harness.save_backend.calls[0][0] == ("Song (Original) [0m10.000s-0m20.000s].wav")
        assert (destination / "Typed Section.wav").is_file()


async def test_a_section_export_name_with_no_base_is_refused(harness: Harness) -> None:
    async for user, workspace_page in _open_page(harness):
        track_id = await _import(harness, user, workspace_page)
        user.find(marker=f"track-row-{track_id}").click()
        await user.should_see(marker="section-row")
        await _set_section(user)
        destination = harness.root / "exports"
        destination.mkdir()
        harness.save_backend.results = [str(destination / "   ")]

        user.find(marker="section-export").click()
        await user.should_see(marker="export-sheet")
        user.find(marker="export-confirm").click()
        await user.should_see(i18n.t("common.file_name_required"))

        assert [job.kind.value for job in harness.runner.jobs()] == ["import_local"]
        assert list(destination.iterdir()) == []
        await user.should_see(marker="export-sheet")
        assert _enabled(user, "export-confirm") is True


async def test_a_failed_section_export_keeps_the_frozen_template_for_every_retry_path(
    harness: Harness,
) -> None:
    async for user, workspace_page in _open_page(harness):
        track_id = await _import(harness, user, workspace_page)
        user.find(marker=f"track-row-{track_id}").click()
        await user.should_see(marker="section-row")
        await _set_section(user)
        first_template = "{version} - {track}[ {section}]"
        second_template = "{output} - {track}"
        harness.settings.set_export_filename_template(first_template)
        frozen_name = "Original - Song [0m10.000s-0m20.000s].wav"
        destination = harness.root / "exports"
        destination.mkdir()
        harness.save_backend.results = [str(destination / "Blocked Section.wav")]

        user.find(marker="section-export").click()
        await user.should_see(marker="export-sheet")
        harness.media.encode_error = WarblekitError(
            errors.EXPORT_WRITE_FAILED,
            "forced destination failure",
            retryable=True,
        )
        user.find(marker="export-confirm").click()
        await _assert_sheet_closed(user)
        await finish_jobs(harness, user, workspace_page, expected_jobs=2)
        await user.should_see(marker="export-failure", retries=SEE_RETRIES)

        harness.media.encode_error = None
        harness.settings.set_export_filename_template(second_template)
        user.find(marker="export-choose-folder").click()
        await user.should_see(marker="export-sheet")
        assert _only(user, "export-default-name").text == frozen_name
        user.find(marker="export-cancel").click()
        await _assert_sheet_closed(user)
        await user.should_see(marker="export-failure", retries=SEE_RETRIES)

        user.find(marker="export-retry").click()
        await finish_jobs(harness, user, workspace_page, expected_jobs=3)

        assert (destination / "Blocked Section.wav").is_file()
        assert len(harness.save_backend.calls) == 1


async def test_a_stored_template_drives_every_batch_file_name(harness: Harness) -> None:
    async for user, workspace_page in _open_page(harness):
        track_id = await _import(harness, user, workspace_page)
        source_id = harness.service.snapshot().tracks[0].source_id
        harness.add_separation(source_id)
        harness.settings.set_export_filename_template("{output} - {track}")
        await poll_page(user, workspace_page)
        user.find(marker=f"track-row-{track_id}").click()
        await user.should_see(marker="output-export-vocals")

        user.find(marker="outputs-export-all").click()
        await user.should_see(marker="export-sheet")
        destination = harness.root / "exports"
        destination.mkdir()
        harness.folder_dialog.results = [destination]
        user.find(marker="export-batch-folder-picker").click()
        await user.should_see(str(destination))
        user.find(marker="export-confirm").click()
        await _assert_sheet_closed(user)
        await finish_jobs(harness, user, workspace_page, expected_jobs=2)

        batch = _batch_jobs(harness)[0]
        result = harness.service.export_batch_result(batch.job_id)
        assert result is not None
        assert [item.path.name for item in result.written] == [
            "Vocals - Song.wav",
            "Instrumental - Song.wav",
            "Drums - Song.wav",
            "Bass - Song.wav",
            "Other - Song.wav",
        ]


async def test_the_chosen_format_row_is_the_only_active_row(harness: Harness) -> None:
    """The format row's active class is the one design-system contract for it."""
    formats = (ExportFormat.WAV24, ExportFormat.FLAC24, ExportFormat.MP3_320)

    async for user, workspace_page in _open_page(harness):
        await _import(harness, user, workspace_page)
        await _open_sheet(user)

        assert _active_formats(user, formats) == {ExportFormat.WAV24}
        user.find(marker="export-format-mp3_320").click()
        assert _active_formats(user, formats) == {ExportFormat.MP3_320}


async def test_the_sheet_offers_peak_normalize_in_single_and_section_modes(
    harness: Harness,
) -> None:
    async for user, workspace_page in _open_page(harness):
        track_id = await _import(harness, user, workspace_page)
        await _open_sheet(user)

        checkbox = _only(user, "export-normalize")
        assert checkbox.value is False
        assert checkbox.text == i18n.t("export.normalize.label")
        assert _only(user, "export-normalize-hint").text == i18n.t("export.normalize.hint")

        user.find(marker="export-normalize").click()
        await wait_until(
            lambda user=user: normalize_state(user) == (True, i18n.t("export.normalize.label")),
            message="peak normalize did not turn on",
        )
        user.find(marker="export-cancel").click()
        await _assert_sheet_closed(user)

        user.find(marker=f"track-row-{track_id}").click()
        await user.should_see(marker="section-row", retries=SEE_RETRIES)
        await _set_section(user)
        user.find(marker="section-export").click()
        await user.should_see(marker="export-sheet", retries=SEE_RETRIES)

        checkbox = _only(user, "export-normalize")
        assert checkbox.value is True
        assert checkbox.text == i18n.t("export.normalize.label")
        assert _only(user, "export-normalize-hint").text == i18n.t("export.normalize.hint")


async def test_peak_normalize_is_disabled_while_the_save_dialog_is_open(
    harness: Harness,
) -> None:
    async for user, workspace_page in _open_page(harness):
        await _import(harness, user, workspace_page)
        await _open_sheet(user)
        destination = harness.root / "exports"
        destination.mkdir()
        harness.save_backend.results = [str(destination / "Song.wav")]
        harness.save_backend.gate = threading.Event()
        assert _enabled(user, "export-normalize") is True

        user.find(marker="export-confirm").click()
        assert await asyncio.to_thread(harness.save_backend.requested.wait, 5)
        assert _enabled(user, "export-normalize") is False

        gate = harness.save_backend.gate
        assert gate is not None
        harness.save_backend.gate = None
        gate.set()
        await _assert_sheet_closed(user)
        await finish_jobs(harness, user, workspace_page, expected_jobs=2)

        assert (destination / "Song.wav").is_file()


async def test_peak_normalize_survives_format_and_scope_rerenders(
    harness: Harness,
) -> None:
    async for user, workspace_page in _open_page(harness):
        track_id = await _import(harness, user, workspace_page)
        source_id = harness.service.snapshot().tracks[0].source_id
        harness.add_separation(source_id)
        await poll_page(user, workspace_page)
        user.find(marker=f"track-row-{track_id}").click()
        await user.should_see(marker="output-export-vocals", retries=SEE_RETRIES)
        await _set_section(user)

        await _open_sheet(user)
        user.find(marker="export-normalize").click()
        await wait_until(
            lambda user=user: normalize_state(user) == (True, i18n.t("export.normalize.label")),
            message="peak normalize did not turn on",
        )
        user.find(marker="export-format-flac24").click()
        await wait_until(
            lambda user=user: (
                format_is_active(user, ExportFormat.FLAC24)
                and normalize_state(user) == (True, i18n.t("export.normalize.label"))
            ),
            message="peak normalize did not follow the format rerender",
        )
        user.find(marker="export-cancel").click()
        await _assert_sheet_closed(user)

        user.find(marker="section-export").click()
        await user.should_see(marker="export-sheet", retries=SEE_RETRIES)
        await wait_until(
            lambda user=user: normalize_state(user) == (True, i18n.t("export.normalize.label")),
            message="peak normalize did not survive the section sheet open",
        )

        user.find(marker="export-section-all").click()
        await wait_until(
            lambda user=user: normalize_state(user) == (True, i18n.t("export.normalize.set_label")),
            message="peak normalize did not follow the batch scope rerender",
        )
        user.find(marker="export-section-this").click()
        await wait_until(
            lambda user=user: normalize_state(user) == (True, i18n.t("export.normalize.label")),
            message="peak normalize did not follow the single scope rerender",
        )


async def test_peak_normalize_is_remembered_per_track(harness: Harness) -> None:
    async for user, workspace_page in _open_page(harness):
        first_id = await _import(harness, user, workspace_page, "First.wav")
        await _open_sheet(user)
        user.find(marker="export-normalize").click()
        await wait_until(
            lambda user=user: normalize_state(user) == (True, i18n.t("export.normalize.label")),
            message="peak normalize did not turn on for the first track",
        )
        user.find(marker="export-cancel").click()
        await _assert_sheet_closed(user)

        harness.open_dialog._selections = [(str(harness.source_file("Second.wav")),)]
        user.find(marker="add-audio").click()
        await finish_jobs(harness, user, workspace_page, expected_jobs=2)
        await user.should_see("Second", retries=SEE_RETRIES)
        second_id = next(
            track.track_id
            for track in harness.service.snapshot().tracks
            if track.track_id != first_id
        )
        user.find(marker=f"track-row-{second_id}").click()
        await user.should_see("Local file · Second.wav", retries=SEE_RETRIES)

        await _open_sheet(user)
        await wait_until(
            lambda user=user: default_name(user) == "Second.wav",
            message="the export sheet did not switch to the second track",
        )
        assert normalize_state(user) == (False, i18n.t("export.normalize.label"))
        user.find(marker="export-cancel").click()
        await _assert_sheet_closed(user)

        user.find(marker=f"track-row-{first_id}").click()
        await user.should_see("Local file · First.wav", retries=SEE_RETRIES)
        await _open_sheet(user)
        await wait_until(
            lambda user=user: default_name(user) == "First.wav",
            message="the export sheet did not switch back to the first track",
        )
        assert normalize_state(user) == (True, i18n.t("export.normalize.label"))


async def test_peak_normalize_is_submitted_and_reused_by_retry(harness: Harness) -> None:
    async for user, workspace_page in _open_page(harness):
        harness.media.measured_peak_dbfs = -10.0
        await _import(harness, user, workspace_page)
        await _open_sheet(user)
        user.find(marker="export-normalize").click()
        await wait_until(
            lambda user=user: normalize_state(user) == (True, i18n.t("export.normalize.label")),
            message="peak normalize did not turn on before submit",
        )
        destination = harness.root / "exports"
        destination.mkdir()
        harness.save_backend.results = [str(destination / "Normalized.wav")]
        harness.media.encode_error = WarblekitError(
            errors.MEDIA_ENCODE_FAILED, "fake encode failure", retryable=True
        )

        user.find(marker="export-confirm").click()
        await _assert_sheet_closed(user)
        await finish_jobs(harness, user, workspace_page, expected_jobs=2)

        await user.should_see(marker="export-failure", retries=SEE_RETRIES)
        assert len(harness.save_backend.calls) == 1
        assert [gain for _, _, gain, _ in harness.media.export_calls] == [pytest.approx(9.0)]
        assert [call[2] for call in harness.media.measure_peak_calls] == [pytest.approx(0.0)]
        assert list(destination.iterdir()) == []

        harness.media.encode_error = None
        user.find(marker="export-retry").click()
        await finish_jobs(harness, user, workspace_page, expected_jobs=3)

        assert len(harness.save_backend.calls) == 1
        assert [call[2] for call in harness.media.measure_peak_calls] == [
            pytest.approx(0.0),
            pytest.approx(0.0),
        ]
        assert [gain for _, _, gain, _ in harness.media.export_calls] == [
            pytest.approx(9.0),
            pytest.approx(9.0),
        ]
        assert (destination / "Normalized.wav").is_file()
        await user.should_see(marker="export-success", retries=SEE_RETRIES)


async def test_a_format_and_target_choice_drives_the_native_save_request_and_success(
    harness: Harness,
) -> None:
    async for user, workspace_page in _open_page(harness):
        track_id = await _import(harness, user, workspace_page)
        source_id = harness.service.snapshot().tracks[0].source_id
        harness.add_separation(source_id)
        preferred = harness.root / "preferred"
        preferred.mkdir()
        harness.settings.set_export_dir(preferred)
        await poll_page(user, workspace_page)
        user.find(marker=f"track-row-{track_id}").click()
        await user.should_see(marker="output-export-vocals")

        user.find(marker="output-export-vocals").click()
        await user.should_see(marker="export-sheet")
        assert _only(user, "export-source-label").text == "Vocals"
        user.find(marker="export-format-flac24").click()
        _assert_active_format(user, ExportFormat.FLAC24)
        assert _only(user, "export-default-name").text.endswith(" - Vocals.flac")

        destination = harness.root / "exports"
        destination.mkdir()
        harness.save_backend.results = [str(destination / "Chosen Vocals.flac")]
        user.find(marker="export-confirm").click()
        await _assert_sheet_closed(user)
        await finish_jobs(harness, user, workspace_page, expected_jobs=2)

        assert len(harness.save_backend.calls) == 1
        default_name, directory, file_types = harness.save_backend.calls[0]
        assert default_name.endswith(" - Vocals.flac")
        assert directory == str(preferred)
        assert file_types == (SAVE_FILTERS[".flac"],)

        final = destination / "Chosen Vocals.flac"
        assert final.is_file()
        assert final.read_bytes().startswith(b"encoded:")
        _assert_no_partial(destination)
        await user.should_see(marker="export-success", retries=SEE_RETRIES)
        assert str(final) in _only(user, "export-destination").text
        assert harness.settings.preferred_export_dir == destination
        assert sorted(job.kind.value for job in harness.runner.jobs()) == [
            "export",
            "import_local",
        ]


async def test_a_typed_wrong_extension_is_corrected_without_switching_format(
    harness: Harness,
) -> None:
    async for user, workspace_page in _open_page(harness):
        track_id = await _import(harness, user, workspace_page)
        source_id = harness.service.snapshot().tracks[0].source_id
        harness.add_separation(source_id)
        await poll_page(user, workspace_page)
        user.find(marker=f"track-row-{track_id}").click()
        await user.should_see(marker="output-export-vocals")

        user.find(marker="output-export-vocals").click()
        await user.should_see(marker="export-sheet")
        assert _only(user, "export-source-label").text == "Vocals"
        _assert_active_format(user, ExportFormat.WAV24)

        destination = harness.root / "exports"
        destination.mkdir()
        harness.save_backend.results = [str(destination / "Chosen Mix.flac")]
        user.find(marker="export-confirm").click()
        await user.should_see(
            i18n.t("export.extension_changed", suffix=".wav", label=i18n.t("export.format.wav24"))
        )
        await finish_jobs(harness, user, workspace_page, expected_jobs=2)

        final = destination / "Chosen Mix.wav"
        assert final.is_file()
        assert not (destination / "Chosen Mix.flac").exists()
        _assert_no_partial(destination)
        await user.should_see(marker="export-success", retries=SEE_RETRIES)
        assert (
            i18n.t("export.extension_changed", suffix=".wav", label=i18n.t("export.format.wav24"))
            in _only(user, "export-correction").text
        )
        assert (
            harness.service.export_result(
                next(job.job_id for job in harness.runner.jobs() if job.kind.value == "export")
            ).format
            is ExportFormat.WAV24
        )


async def test_a_name_with_no_base_is_refused_and_the_sheet_stays_open(
    harness: Harness,
) -> None:
    async for user, workspace_page in _open_page(harness):
        await _import(harness, user, workspace_page)
        await _open_sheet(user)
        destination = harness.root / "exports"
        destination.mkdir()
        harness.save_backend.results = [str(destination / ".wav")]

        user.find(marker="export-confirm").click()
        await user.should_see(i18n.t("common.file_name_required"))

        assert [job.kind.value for job in harness.runner.jobs()] == ["import_local"]
        assert list(destination.iterdir()) == []
        await user.should_see(marker="export-sheet")
        assert _enabled(user, "export-confirm") is True

        user.find(marker="export-cancel").click()
        await _assert_sheet_closed(user)


async def test_cancelling_the_native_dialog_starts_no_job(harness: Harness) -> None:
    async for user, workspace_page in _open_page(harness):
        await _import(harness, user, workspace_page)
        await _open_sheet(user)
        harness.save_backend.results = [None]
        harness.save_backend.requested.clear()

        user.find(marker="export-confirm").click()
        assert await asyncio.to_thread(harness.save_backend.requested.wait, 5)

        assert harness.save_backend.calls
        default_name, directory, file_types = harness.save_backend.calls[0]
        assert default_name == "Song.wav"
        assert directory is None
        assert file_types == (SAVE_FILTERS[".wav"],)
        assert [job.kind.value for job in harness.runner.jobs()] == ["import_local"]
        assert not (harness.root / "exports").exists() or not list(
            (harness.root / "exports").iterdir()
        )
        await user.should_see(marker="export-sheet")
        assert _enabled(user, "export-confirm") is True

        user.find(marker="export-cancel").click()
        await _assert_sheet_closed(user)


async def test_cancelling_the_export_job_leaves_no_file_or_partial(
    harness: Harness,
) -> None:
    async for user, workspace_page in _open_page(harness):
        await _import(harness, user, workspace_page)
        gate = threading.Event()
        harness.media.encode_gate = gate
        harness.media.encode_started.clear()
        destination = harness.root / "exports"
        destination.mkdir()
        harness.save_backend.results = [str(destination / "Song.wav")]
        await _open_sheet(user)

        user.find(marker="export-confirm").click()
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
        await user.should_see("Export cancelled.")


async def test_the_section_row_offers_export_only_with_a_committed_section(
    harness: Harness,
) -> None:
    async for user, workspace_page in _open_page(harness):
        track_id = await _import(harness, user, workspace_page)
        user.find(marker=f"track-row-{track_id}").click()
        await user.should_see(marker="section-row")

        assert _count(user, "section-export") == 1
        assert _enabled(user, "section-export") is False

        await _set_section(user)
        assert _enabled(user, "section-export") is True

        user.find(marker="section-clear").click()
        await wait_until(
            lambda user=user: is_enabled_if_present(user, "section-export") is False,
            message="the Section export stayed enabled after clear",
        )


async def test_export_section_opens_the_sheet_in_section_mode_with_target_and_span(
    harness: Harness,
) -> None:
    async for user, workspace_page in _open_page(harness):
        track_id = await _import(harness, user, workspace_page)
        source_id = harness.service.snapshot().tracks[0].source_id
        harness.add_separation(source_id)
        await poll_page(user, workspace_page)
        user.find(marker=f"track-row-{track_id}").click()
        await user.should_see(marker="output-export-vocals")
        await _set_section(user)

        user.find(marker="section-export").click()
        await user.should_see(marker="export-sheet")

        await user.should_see(i18n.t("export.section.title"))
        assert _only(user, "export-source-label").text == i18n.t(ORIGINAL_LABEL_KEY)
        assert _only(user, "export-section-in").text == "0:10.000"
        assert _only(user, "export-section-out").text == "0:20.000"
        assert _only(user, "export-section-length").text == "0:10.000"
        assert _only(user, "export-default-name").text == ("Song [0m10.000s-0m20.000s].wav")
        with user.scope(marker="export-format-wav24"):
            await user.should_see(i18n.t("export.estimate", size="2.6"))
        assert _count(user, "save-original") == 0
        assert _count(user, "imported-file") == 0
        assert _only(user, "export-section-this").props["aria-pressed"] == "true"
        assert _only(user, "export-section-all").props["aria-pressed"] == "false"
        assert _only(user, "export-confirm").text == i18n.t("common.export")


async def test_export_section_without_batch_targets_offers_no_scope_choice(
    harness: Harness,
) -> None:
    async for user, workspace_page in _open_page(harness):
        track_id = await _import(harness, user, workspace_page)
        user.find(marker=f"track-row-{track_id}").click()
        await user.should_see(marker="section-row")
        await _set_section(user)

        user.find(marker="section-export").click()
        await user.should_see(marker="export-sheet")

        assert _count(user, "export-section-scope") == 0
        assert _only(user, "export-default-name").text == ("Song [0m10.000s-0m20.000s].wav")


async def test_a_single_section_export_writes_the_dry_output_gain_and_span(
    harness: Harness,
) -> None:
    async for user, workspace_page in _open_page(harness):
        track_id = await _import(harness, user, workspace_page)
        source_id = harness.service.snapshot().tracks[0].source_id
        harness.add_separation(source_id, gain_db=-5.0, previews=True)
        await poll_page(user, workspace_page)
        user.find(marker=f"track-row-{track_id}").click()
        await user.should_see(marker="output-export-vocals")
        user.find(marker="output-play-vocals").click()
        await user.should_see(marker="now-playing", content="Vocals")
        await _set_section(user)

        user.find(marker="section-export").click()
        await user.should_see(marker="export-sheet")
        assert _only(user, "export-source-label").text == "Vocals"
        assert _only(user, "export-default-name").text == (
            "Song - Vocals [0m10.000s-0m20.000s].wav"
        )

        destination = harness.root / "exports"
        destination.mkdir()
        harness.save_backend.results = [str(destination / "My Section.wav")]
        user.find(marker="export-confirm").click()
        await _assert_sheet_closed(user)
        await finish_jobs(harness, user, workspace_page, expected_jobs=2)

        default_name, directory, file_types = harness.save_backend.calls[0]
        assert default_name == "Song - Vocals [0m10.000s-0m20.000s].wav"
        assert directory is None
        assert file_types == (SAVE_FILTERS[".wav"],)
        final = destination / "My Section.wav"
        assert final.is_file()
        separation = harness.artifacts.find_separation(source_id)
        assert separation is not None
        vocals = separation.path_for("vocals")
        assert vocals is not None
        source, fmt, gain_db, section = harness.media.export_calls[-1]
        assert source == vocals
        assert fmt is ExportFormat.WAV24
        assert gain_db == pytest.approx(-5.0)
        assert section == Section(441_000, 882_000)
        assert harness.media.mix_calls == 0


async def test_export_section_keeps_the_selected_row_when_its_preview_is_unavailable(
    harness: Harness,
) -> None:
    async for user, workspace_page in _open_page(harness):
        track_id = await _import(harness, user, workspace_page)
        source_id = harness.service.snapshot().tracks[0].source_id
        harness.add_separation(source_id, previews=True)
        await poll_page(user, workspace_page)
        user.find(marker=f"track-row-{track_id}").click()
        await user.should_see(marker="output-play-vocals")
        user.find(marker="output-play-vocals").click()
        await user.should_see(marker="now-playing", content="Vocals")
        await _set_section(user)
        user.find(marker="player").trigger("error")
        await settle_ui()

        user.find(marker="section-export").click()
        await user.should_see(marker="export-sheet")

        assert _only(user, "export-source-label").text == "Vocals"
        assert _only(user, "export-default-name").text == (
            "Song - Vocals [0m10.000s-0m20.000s].wav"
        )


async def test_all_outputs_in_this_version_exports_one_suffixed_batch(
    harness: Harness,
) -> None:
    async for user, workspace_page in _open_page(harness):
        track_id = await _import(harness, user, workspace_page)
        source_id = harness.service.snapshot().tracks[0].source_id
        harness.add_separation(source_id)
        await poll_page(user, workspace_page)
        user.find(marker=f"track-row-{track_id}").click()
        await user.should_see(marker="output-export-vocals")
        await _set_section(user)

        user.find(marker="section-export").click()
        await user.should_see(marker="export-sheet")
        user.find(marker="export-section-all").click()
        await user.should_see(marker="export-batch-source", retries=SEE_RETRIES)
        await user.should_see(i18n.t("export.section.title"))
        assert _only(user, "export-batch-source").text == (
            "Vocals, Instrumental, Drums, Bass, Other"
        )
        suffix = " [0m10.000s-0m20.000s]"
        assert _batch_names(user, BATCH_KEYS) == [
            f"Song - Vocals{suffix}.wav",
            f"Song - Instrumental{suffix}.wav",
            f"Song - Drums{suffix}.wav",
            f"Song - Bass{suffix}.wav",
            f"Song - Other{suffix}.wav",
        ]
        assert _only(user, "export-confirm").text == formatting.export_batch_confirm(5)
        assert _enabled(user, "export-confirm") is False
        await user.should_see(marker="export-batch-folder-required", retries=SEE_RETRIES)

        destination = harness.root / "chosen"
        destination.mkdir()
        harness.folder_dialog.results = [destination]
        user.find(marker="export-batch-folder-picker").click()
        await user.should_see(str(destination))
        user.find(marker="export-confirm").click()
        await _assert_sheet_closed(user)
        await finish_jobs(harness, user, workspace_page, expected_jobs=2)

        batch = _batch_jobs(harness)[0]
        result = harness.service.export_batch_result(batch.job_id)
        assert result is not None
        assert [item.key for item in result.items] == [
            "stem:vocals",
            "instrumental",
            "stem:drums",
            "stem:bass",
            "stem:other",
        ]
        assert [item.path.name for item in result.written] == [
            f"Song - Vocals{suffix}.wav",
            f"Song - Instrumental{suffix}.wav",
            f"Song - Drums{suffix}.wav",
            f"Song - Bass{suffix}.wav",
            f"Song - Other{suffix}.wav",
        ]
        assert [item.duration_s for item in result.items] == [10.0] * 5
        assert not (destination / f"Song{suffix}.wav").exists()
        await user.should_see(marker="export-batch-bar", retries=SEE_RETRIES)


async def test_a_failed_section_export_keeps_the_section_and_retries_its_span(
    harness: Harness,
) -> None:
    async for user, workspace_page in _open_page(harness):
        track_id = await _import(harness, user, workspace_page)
        user.find(marker=f"track-row-{track_id}").click()
        await user.should_see(marker="section-row")
        await _set_section(user)
        destination = harness.root / "exports"
        destination.mkdir()
        harness.save_backend.results = [str(destination / "Section.wav")]
        harness.media.encode_error = WarblekitError(
            errors.MEDIA_ENCODE_FAILED, "fake encode failure", retryable=True
        )

        user.find(marker="section-export").click()
        await user.should_see(marker="export-sheet")
        user.find(marker="export-confirm").click()
        await _assert_sheet_closed(user)
        await finish_jobs(harness, user, workspace_page, expected_jobs=2)

        await user.should_see(marker="export-failure", retries=SEE_RETRIES)
        assert section_state(user) == ("0:10.000", "0:20.000", "0:10.000")
        assert list(destination.iterdir()) == []

        harness.media.encode_error = None
        user.find(marker="export-retry").click()
        await finish_jobs(harness, user, workspace_page, expected_jobs=3)

        export_jobs = [job for job in harness.runner.jobs() if job.kind.value == "export"]
        assert sorted(job.state.value for job in export_jobs) == ["failed", "succeeded"]
        assert [call[3] for call in harness.media.export_calls] == [
            Section(441_000, 882_000),
            Section(441_000, 882_000),
        ]
        assert (destination / "Section.wav").is_file()
        assert section_state(user) == ("0:10.000", "0:20.000", "0:10.000")


async def test_a_cancelled_section_export_keeps_the_section_values(
    harness: Harness,
) -> None:
    async for user, workspace_page in _open_page(harness):
        track_id = await _import(harness, user, workspace_page)
        user.find(marker=f"track-row-{track_id}").click()
        await user.should_see(marker="section-row")
        await _set_section(user)
        gate = threading.Event()
        harness.media.encode_gate = gate
        harness.media.encode_started.clear()
        destination = harness.root / "exports"
        destination.mkdir()
        harness.save_backend.results = [str(destination / "Section.wav")]

        user.find(marker="section-export").click()
        await user.should_see(marker="export-sheet")
        user.find(marker="export-confirm").click()
        await _assert_sheet_closed(user)
        assert await asyncio.to_thread(harness.media.encode_started.wait, 5)
        await poll_page(user, workspace_page)
        await user.should_see(marker="job-bar", retries=SEE_RETRIES)
        user.find(marker="cancel-job").click()
        gate.set()
        await finish_jobs(harness, user, workspace_page, expected_jobs=2)

        assert list(destination.iterdir()) == []
        assert section_state(user) == ("0:10.000", "0:20.000", "0:10.000")
        export_jobs = [job for job in harness.runner.jobs() if job.kind.value == "export"]
        assert [job.state.value for job in export_jobs] == ["cancelled"]


async def test_changing_the_section_after_submit_does_not_move_the_queued_job(
    harness: Harness,
) -> None:
    async for user, workspace_page in _open_page(harness):
        track_id = await _import(harness, user, workspace_page)
        user.find(marker=f"track-row-{track_id}").click()
        await user.should_see(marker="section-row")
        await _set_section(user)
        gate = threading.Event()
        harness.media.encode_gate = gate
        harness.media.encode_started.clear()
        destination = harness.root / "exports"
        destination.mkdir()
        harness.save_backend.results = [str(destination / "Section.wav")]

        user.find(marker="section-export").click()
        await user.should_see(marker="export-sheet")
        user.find(marker="export-confirm").click()
        await _assert_sheet_closed(user)
        assert await asyncio.to_thread(harness.media.encode_started.wait, 5)

        await _set_section(user, start="0:30.000", end="0:40.000")
        gate.set()
        await finish_jobs(harness, user, workspace_page, expected_jobs=2)

        assert (destination / "Section.wav").is_file()
        assert harness.media.export_calls[-1][3] == Section(441_000, 882_000)
        assert section_state(user) == ("0:19.900", "0:40.000", "0:20.100")

        user.find(marker="section-clear").click()
        await wait_until(
            lambda user=user: section_values(user) == ("", "", "—"),
            message="the Section did not clear",
        )


async def test_full_output_export_is_unchanged_when_a_section_exists(
    harness: Harness,
) -> None:
    async for user, workspace_page in _open_page(harness):
        track_id = await _import(harness, user, workspace_page)
        user.find(marker=f"track-row-{track_id}").click()
        await user.should_see(marker="section-row")
        await _set_section(user)

        user.find(marker="export-action").click()
        await user.should_see(marker="export-sheet")

        await user.should_see(i18n.t("export.title"))
        assert _only(user, "export-default-name").text == "Song.wav"
        assert _count(user, "export-section-scope") == 0
        assert _count(user, "export-section-facts") == 0
        await user.should_see(marker="save-original")
        user.find(marker="export-cancel").click()
        await _assert_sheet_closed(user)


async def test_export_section_is_disabled_while_a_job_runs(harness: Harness) -> None:
    async for user, workspace_page in _open_page(harness):
        track_id = await _import(harness, user, workspace_page)
        user.find(marker=f"track-row-{track_id}").click()
        await user.should_see(marker="section-row")
        await _set_section(user)
        gate = threading.Event()
        harness.media.encode_gate = gate
        harness.media.encode_started.clear()
        destination = harness.root / "exports"
        destination.mkdir()
        harness.save_backend.results = [str(destination / "Song.wav")]

        user.find(marker="export-action").click()
        await user.should_see(marker="export-sheet")
        user.find(marker="export-confirm").click()
        await _assert_sheet_closed(user)
        assert await asyncio.to_thread(harness.media.encode_started.wait, 5)
        await poll_page(user, workspace_page)
        await user.should_see(marker="job-bar", retries=SEE_RETRIES)
        assert _enabled(user, "section-export") is False

        gate.set()
        await finish_jobs(harness, user, workspace_page, expected_jobs=2)

        await user.should_see(marker="export-success", retries=SEE_RETRIES)
        assert _enabled(user, "section-export") is True
        assert section_state(user) == ("0:10.000", "0:20.000", "0:10.000")


async def test_output_rows_and_the_transport_open_the_sheet_on_that_target(
    harness: Harness,
) -> None:
    async for user, workspace_page in _open_page(harness):
        track_id = await _import(harness, user, workspace_page)
        source_id = harness.service.snapshot().tracks[0].source_id
        render_key = harness.add_render(source_id, semitones=3)
        await poll_page(user, workspace_page)
        user.find(marker=f"track-row-{track_id}").click()
        await user.should_see(marker=f"output-tab-{render_key}")

        user.find(marker="output-export-original").click()
        await user.should_see(marker="export-sheet")
        assert _only(user, "export-source-label").text == "Original"
        user.find(marker="export-cancel").click()
        await _assert_sheet_closed(user)

        # The transport exports what is loaded: the active render's first row.
        user.find(marker="ab-preview").click()
        await user.should_see(marker="now-playing", content=i18n.t("output.shifted_master"))
        user.find(marker="export-action").click()
        await user.should_see(marker="export-sheet")
        assert _only(user, "export-source-label").text == formatting.display_label(
            EXPORT_SHIFTED_LABEL_KEY, {"role": "original", "semitones": 3}
        )


async def test_a_separation_row_export_opens_the_sheet_on_that_stem(
    harness: Harness,
) -> None:
    async for user, workspace_page in _open_page(harness):
        track_id = await _import(harness, user, workspace_page)
        source_id = harness.service.snapshot().tracks[0].source_id
        harness.add_separation(source_id)
        await poll_page(user, workspace_page)
        user.find(marker=f"track-row-{track_id}").click()
        await user.should_see(marker="outputs-show-more")
        user.find(marker="outputs-show-more").click()
        await user.should_see(marker="output-export-drums")

        user.find(marker="output-export-drums").click()
        await user.should_see(marker="export-sheet")
        assert _only(user, "export-source-label").text == "Drums"


# ---------------------------------------------------------------------------
# Failures, Retry, and cleanup
# ---------------------------------------------------------------------------


async def test_a_submit_failure_is_inline_and_announced(
    harness: Harness, monkeypatch: pytest.MonkeyPatch, spoken: list[tuple[str, bool]]
) -> None:
    async for user, workspace_page in _open_page(harness):
        await _import(harness, user, workspace_page)
        destination = harness.root / "exports"
        destination.mkdir()
        harness.save_backend.results = [str(destination / "Song.wav")]

        def fail_submit(*args: object, **kwargs: object) -> None:
            raise WarblekitError(errors.EXPORT_WRITE_FAILED, "injected submit failure")

        monkeypatch.setattr(harness.service, "submit_export", fail_submit)
        await _open_sheet(user)
        user.find(marker="export-confirm").click()
        await user.should_see(marker="export-submit-error")

        assert _only(user, "export-submit-error").props["role"] == "alert"
        expected = formatting.copy_for(errors.EXPORT_WRITE_FAILED).sentence
        assert [item for item in spoken if item[1]] == [(expected, True)]

        harness.save_backend.results = [str(destination / "Song.wav")]
        user.find(marker="export-confirm").click()
        await wait_until(
            lambda: len([item for item in spoken if item[1]]) >= 2,
            message="the second validation announcement did not arrive",
        )
        assert [item for item in spoken if item[1]] == [(expected, True), (expected, True)]


async def test_a_write_failure_is_inline_with_retry_and_leaves_no_file_or_partial(
    harness: Harness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from warblekit.pipeline import export_job

    async for user, workspace_page in _open_page(harness):
        track_id = await _import(harness, user, workspace_page)
        source_id = harness.service.snapshot().tracks[0].source_id
        harness.add_separation(source_id)
        await poll_page(user, workspace_page)
        user.find(marker=f"track-row-{track_id}").click()
        await user.should_see(marker="output-export-vocals")

        user.find(marker="output-export-vocals").click()
        await user.should_see(marker="export-sheet")
        user.find(marker="export-format-flac24").click()
        destination = harness.root / "exports"
        destination.mkdir()
        harness.save_backend.results = [str(destination / "Blocked.flac")]

        def fail_commit(partial: Path, **kwargs: object) -> Path:
            raise PermissionError(13, "injected permission failure")

        monkeypatch.setattr(export_job, "_commit_without_overwrite", fail_commit)
        user.find(marker="export-confirm").click()
        await _assert_sheet_closed(user)
        await finish_jobs(harness, user, workspace_page, expected_jobs=2)

        await user.should_see(marker="export-failure", retries=SEE_RETRIES)
        error_code = _only(user, "export-error-code").text
        assert "export.write_failed" in error_code
        assert error_code.startswith("export.write_failed · job ")
        await user.should_see("Couldn't save the file to exports.")
        await user.should_see("Choose another folder, or check its permissions.")
        assert _enabled(user, "export-retry") is True
        assert list(destination.iterdir()) == []
        _assert_no_partial(destination)
        assert list(harness.artifacts.staging_dir.iterdir()) == []

        # Retry re-submits the identical spec without reopening the dialog, and
        # keeps the chosen FLAC format and Vocals source.
        monkeypatch.setattr(
            export_job,
            "_commit_without_overwrite",
            lambda partial, **kwargs: Path(partial).replace(
                Path(kwargs["destination"]) / "Blocked.flac"
            ),
        )
        user.find(marker="export-retry").click()
        await finish_jobs(harness, user, workspace_page, expected_jobs=3)

        assert len(harness.save_backend.calls) == 1
        assert (destination / "Blocked.flac").is_file()
        assert not (destination / "Blocked.wav").exists()
        await user.should_see(marker="export-success", retries=SEE_RETRIES)


async def test_an_encode_failure_is_coded_retryable_and_cleans_up(harness: Harness) -> None:
    async for user, workspace_page in _open_page(harness):
        await _import(harness, user, workspace_page)
        await _open_sheet(user)
        destination = harness.root / "exports"
        destination.mkdir()
        harness.save_backend.results = [str(destination / "Song.wav")]
        harness.media.encode_error = WarblekitError(
            errors.MEDIA_ENCODE_FAILED,
            "fake encoder failure",
            detail="stderr tail",
        )

        user.find(marker="export-confirm").click()
        await _assert_sheet_closed(user)
        await finish_jobs(harness, user, workspace_page, expected_jobs=2)

        await user.should_see(marker="export-failure", retries=SEE_RETRIES)
        assert errors.MEDIA_ENCODE_FAILED in _only(user, "export-error-code").text
        await user.should_see("Couldn't encode the file.")
        assert _enabled(user, "export-retry") is True
        assert list(destination.iterdir()) == []
        _assert_no_partial(destination)
        assert list(harness.artifacts.staging_dir.iterdir()) == []


async def test_a_validation_failure_is_coded_retryable_and_cleans_up(harness: Harness) -> None:
    async for user, workspace_page in _open_page(harness):
        await _import(harness, user, workspace_page)
        await _open_sheet(user)
        destination = harness.root / "exports"
        destination.mkdir()
        harness.save_backend.results = [str(destination / "Song.wav")]
        harness.media.corrupt_tags = True

        user.find(marker="export-confirm").click()
        await _assert_sheet_closed(user)
        await finish_jobs(harness, user, workspace_page, expected_jobs=2)

        await user.should_see(marker="export-failure", retries=SEE_RETRIES)
        assert errors.MEDIA_VALIDATION_FAILED in _only(user, "export-error-code").text
        await user.should_see("The generated audio didn't pass validation.")
        assert _enabled(user, "export-retry") is True
        assert list(destination.iterdir()) == []
        _assert_no_partial(destination)


async def test_a_full_destination_is_coded_with_the_export_action(
    harness: Harness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from collections import namedtuple

    Usage = namedtuple("Usage", "total used free")
    async for user, workspace_page in _open_page(harness):
        await _import(harness, user, workspace_page)
        await _open_sheet(user)
        destination = harness.root / "exports"
        destination.mkdir()
        harness.save_backend.results = [str(destination / "Song.wav")]
        monkeypatch.setattr(
            "warblekit.artifacts.shutil.disk_usage",
            lambda _path: Usage(10**12, 10**12 - 1024, 1024),
        )

        user.find(marker="export-confirm").click()
        await _assert_sheet_closed(user)
        await finish_jobs(harness, user, workspace_page, expected_jobs=2)

        await user.should_see(marker="export-failure", retries=SEE_RETRIES)
        assert errors.STORAGE_DISK_FULL in _only(user, "export-error-code").text
        await user.should_see("Not enough space at exports.")
        await user.should_see("This file needs about")
        await user.should_see("Choose another location.")
        await user.should_see(marker="export-choose-folder")
        assert _enabled(user, "export-retry") is True
        assert list(destination.iterdir()) == []

        # Choosing another folder must keep the coded failure and its Retry
        # until a new Export actually starts.
        user.find(marker="export-choose-folder").click()
        await user.should_see(marker="export-sheet")
        user.find(marker="export-cancel").click()
        await _assert_sheet_closed(user)
        await user.should_see(marker="export-failure", retries=SEE_RETRIES)
        await user.should_see(marker="export-retry")


async def test_an_enospc_write_names_the_folder_and_needed_size(
    harness: Harness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The write-time ENOSPC path interpolates too."""
    from warblekit.pipeline import export_job

    async for user, workspace_page in _open_page(harness):
        await _import(harness, user, workspace_page)
        await _open_sheet(user)
        destination = harness.root / "exports"
        destination.mkdir()
        harness.save_backend.results = [str(destination / "Song.wav")]

        def fail_copy(*args: object, **kwargs: object) -> None:
            raise OSError(errno.ENOSPC, "No space left on device")

        monkeypatch.setattr(export_job, "_copy_with_fsync", fail_copy)
        user.find(marker="export-confirm").click()
        await _assert_sheet_closed(user)
        await finish_jobs(harness, user, workspace_page, expected_jobs=2)

        await user.should_see(marker="export-failure", retries=SEE_RETRIES)
        assert errors.STORAGE_DISK_FULL in _only(user, "export-error-code").text
        await user.should_see("Not enough space at exports.")
        await user.should_see("This file needs about")
        await user.should_see("Choose another location.")
        assert list(destination.iterdir()) == []


async def test_playback_and_ab_stay_enabled_during_an_export_job(harness: Harness) -> None:
    async for user, workspace_page in _open_page(harness):
        track_id = await _import(harness, user, workspace_page)
        source_id = harness.service.snapshot().tracks[0].source_id
        render_key = harness.add_render(source_id, semitones=2)
        await poll_page(user, workspace_page)
        user.find(marker=f"track-row-{track_id}").click()
        await user.should_see(marker=f"output-tab-{render_key}")

        gate = threading.Event()
        harness.media.encode_gate = gate
        harness.media.encode_started.clear()
        destination = harness.root / "exports"
        destination.mkdir()
        harness.save_backend.results = [str(destination / "Slow.wav")]
        await _open_sheet(user)
        user.find(marker="export-confirm").click()
        assert await asyncio.to_thread(harness.media.encode_started.wait, 5)
        await poll_page(user, workspace_page)

        await user.should_see(marker="job-bar", retries=SEE_RETRIES)
        await user.should_see("Exporting")
        # Playback and A/B remain live; only second-Job actions disable.
        assert _enabled(user, "transport-play") is True
        assert _enabled(user, "seek") is True
        assert _enabled(user, "ab-original") is True
        assert _enabled(user, "ab-preview") is True
        assert _enabled(user, "export-action") is False
        assert len(user.find(marker="player").elements) == 1

        gate.set()
        await finish_jobs(harness, user, workspace_page, expected_jobs=2)
        await user.should_see(marker="export-success", retries=SEE_RETRIES)
        assert _enabled(user, "export-action") is True
        assert _enabled(user, "add-audio") is True


# ---------------------------------------------------------------------------
# Save original (ADR 0017)
# ---------------------------------------------------------------------------


async def test_save_original_copies_the_native_file_and_opens_its_own_save_request(
    harness: Harness,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.ERROR, logger="nicegui")
    async for user, workspace_page in _open_page(harness):
        track_id = await _import(harness, user, workspace_page, name="Song.flac")
        source_id = harness.service.snapshot().tracks[0].source_id
        await poll_page(user, workspace_page)
        user.find(marker=f"track-row-{track_id}").click()

        await _open_sheet(user)
        await user.should_see(i18n.t("export.imported_file"))
        assert _only(user, "imported-file-meta").text.startswith("FLAC · ")
        destination = harness.root / "exports"
        destination.mkdir()
        chosen = destination / "Saved original.flac"
        harness.save_backend.results = [str(chosen)]

        user.find(marker="save-original").click()
        await _assert_sheet_closed(user)
        await finish_jobs(harness, user, workspace_page, expected_jobs=2)

        assert harness.save_backend.calls == [
            (
                "Song.flac",
                None,
                (NATIVE_SAVE_FILTERS[".flac"],),
            )
        ]
        native = harness.artifacts.sources_dir / source_id / "native.flac"
        assert chosen.read_bytes() == native.read_bytes()
        _assert_no_partial(destination)
        await user.should_see(marker="save-original-success", retries=SEE_RETRIES)
        assert str(chosen) in _only(user, "save-original-destination").text
        assert sorted(job.kind.value for job in harness.runner.jobs()) == [
            "import_local",
            "save_original",
        ]
        assert "The parent element this slot belongs to has been deleted." not in caplog.text


async def test_save_original_ignores_a_custom_export_filename_template(
    harness: Harness,
) -> None:
    async for user, workspace_page in _open_page(harness):
        track_id = await _import(harness, user, workspace_page, name="Song.flac")
        await poll_page(user, workspace_page)
        user.find(marker=f"track-row-{track_id}").click()
        harness.settings.set_export_filename_template("{output} - {track} ({version})")

        await _open_sheet(user)
        assert _only(user, "export-default-name").text == "- Song (Original).wav"
        harness.save_backend.results = [None]
        harness.save_backend.requested.clear()

        user.find(marker="save-original").click()
        assert await asyncio.to_thread(harness.save_backend.requested.wait, 5)

        assert harness.save_backend.calls[0][0] == "Song.flac"
        assert [job.kind.value for job in harness.runner.jobs()] == ["import_local"]
        await user.should_see(marker="export-sheet")
        user.find(marker="export-cancel").click()
        await _assert_sheet_closed(user)


async def test_a_save_original_name_with_no_base_is_refused(harness: Harness) -> None:
    async for user, workspace_page in _open_page(harness):
        track_id = await _import(harness, user, workspace_page, name="Song.flac")
        await poll_page(user, workspace_page)
        user.find(marker=f"track-row-{track_id}").click()
        await _open_sheet(user)
        await user.should_see(marker="save-original")
        destination = harness.root / "exports"
        destination.mkdir()
        harness.save_backend.results = [str(destination / ".flac")]

        user.find(marker="save-original").click()
        await user.should_see(i18n.t("common.file_name_required"))

        assert [job.kind.value for job in harness.runner.jobs()] == ["import_local"]
        assert list(destination.iterdir()) == []
        await user.should_see(marker="export-sheet")
        assert _enabled(user, "save-original") is True


async def test_cancelling_the_save_original_dialog_starts_no_job(harness: Harness) -> None:
    async for user, workspace_page in _open_page(harness):
        track_id = await _import(harness, user, workspace_page)
        await poll_page(user, workspace_page)
        user.find(marker=f"track-row-{track_id}").click()
        await _open_sheet(user)
        harness.save_backend.results = [None]
        harness.save_backend.requested.clear()

        user.find(marker="save-original").click()
        assert await asyncio.to_thread(harness.save_backend.requested.wait, 5)

        assert [job.kind.value for job in harness.runner.jobs()] == ["import_local"]
        await user.should_see(marker="export-sheet")
        await user.should_see(marker="save-original")


async def test_save_original_is_not_offered_for_a_stem_target(harness: Harness) -> None:
    async for user, workspace_page in _open_page(harness):
        track_id = await _import(harness, user, workspace_page)
        source_id = harness.service.snapshot().tracks[0].source_id
        harness.add_separation(source_id)
        await poll_page(user, workspace_page)
        user.find(marker=f"track-row-{track_id}").click()
        await user.should_see(marker="output-export-vocals")

        user.find(marker="output-export-vocals").click()
        await user.should_see(marker="export-sheet")

        assert _only(user, "export-source-label").text == "Vocals"
        assert _count(user, "imported-file") == 0
        assert _count(user, "save-original") == 0


async def test_save_original_is_not_offered_for_a_render_target(harness: Harness) -> None:
    async for user, workspace_page in _open_page(harness):
        track_id = await _import(harness, user, workspace_page)
        source_id = harness.service.snapshot().tracks[0].source_id
        render_key = harness.add_render(source_id, semitones=3)
        await poll_page(user, workspace_page)
        user.find(marker=f"track-row-{track_id}").click()
        await user.should_see(marker=f"output-tab-{render_key}")

        user.find(marker=f"output-tab-{render_key}").click()
        await user.should_see(marker="output-export-master")
        user.find(marker="output-export-master").click()
        await user.should_see(marker="export-sheet")

        assert _only(user, "export-source-label").text == formatting.display_label(
            EXPORT_SHIFTED_LABEL_KEY, {"role": "original", "semitones": 3}
        )
        assert _count(user, "imported-file") == 0
        assert _count(user, "save-original") == 0


async def test_save_original_is_not_offered_for_a_youtube_source(harness: Harness) -> None:
    async for user, workspace_page in _open_page(harness):
        track_id = await _import(harness, user, workspace_page)
        source_id = harness.service.snapshot().tracks[0].source_id
        manifest_path = harness.artifacts.sources_dir / source_id / "source.json"
        payload = json.loads(manifest_path.read_text(encoding="utf-8"))
        payload["origin_kind"] = "youtube"
        manifest_path.write_text(json.dumps(payload), encoding="utf-8")
        await poll_page(user, workspace_page)
        user.find(marker=f"track-row-{track_id}").click()

        await _open_sheet(user)

        assert _only(user, "export-source-label").text == "Original"
        assert _count(user, "imported-file") == 0
        assert _count(user, "save-original") == 0


async def test_a_failed_save_original_offers_retry_at_the_same_destination(
    harness: Harness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real_commit = save_original_job._commit_without_overwrite
    async for user, workspace_page in _open_page(harness):
        track_id = await _import(harness, user, workspace_page)
        await poll_page(user, workspace_page)
        user.find(marker=f"track-row-{track_id}").click()
        destination = harness.root / "exports"
        destination.mkdir()
        harness.save_backend.results = [str(destination / "Song.wav")]
        calls = 0

        def fail_once(partial: Path, **kwargs: object) -> Path:
            nonlocal calls
            calls += 1
            if calls == 1:
                raise PermissionError(errno.EACCES, "injected destination failure")
            return real_commit(partial, **kwargs)

        monkeypatch.setattr(save_original_job, "_commit_without_overwrite", fail_once)
        await _open_sheet(user)
        user.find(marker="save-original").click()
        await _assert_sheet_closed(user)
        await finish_jobs(harness, user, workspace_page, expected_jobs=2)

        await user.should_see(marker="save-original-failure", retries=SEE_RETRIES)
        await user.should_see("Couldn't save the file to exports.")
        await user.should_see(marker="save-original-choose-location")
        _assert_no_partial(destination)

        user.find(marker="save-original-retry").click()
        await finish_jobs(harness, user, workspace_page, expected_jobs=3)

        await user.should_see(marker="save-original-success", retries=SEE_RETRIES)
        assert (destination / "Song.wav").read_bytes().startswith(b"fake source bytes")


async def test_choosing_another_location_reopens_the_native_save_dialog(
    harness: Harness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real_commit = save_original_job._commit_without_overwrite
    async for user, workspace_page in _open_page(harness):
        track_id = await _import(harness, user, workspace_page)
        await poll_page(user, workspace_page)
        user.find(marker=f"track-row-{track_id}").click()
        first = harness.root / "first"
        first.mkdir()
        second = harness.root / "second"
        second.mkdir()
        harness.save_backend.results = [str(first / "Song.wav"), str(second / "Song.wav")]

        calls = 0

        def fail_once(partial: Path, **kwargs: object) -> Path:
            nonlocal calls
            calls += 1
            if calls == 1:
                raise PermissionError(errno.EACCES, "injected destination failure")
            return real_commit(partial, **kwargs)

        monkeypatch.setattr(save_original_job, "_commit_without_overwrite", fail_once)
        await _open_sheet(user)
        user.find(marker="save-original").click()
        await _assert_sheet_closed(user)
        await finish_jobs(harness, user, workspace_page, expected_jobs=2)

        await user.should_see(marker="save-original-failure", retries=SEE_RETRIES)
        user.find(marker="save-original-choose-location").click()
        await user.should_not_see(marker="save-original-failure")
        await finish_jobs(harness, user, workspace_page, expected_jobs=3)

        assert harness.save_backend.calls[-1] == (
            "Song.wav",
            str(first),
            (NATIVE_SAVE_FILTERS[".wav"],),
        )
        await user.should_see(marker="save-original-success", retries=SEE_RETRIES)
        assert (second / "Song.wav").is_file()


async def test_choosing_another_location_refuses_a_name_with_no_base(
    harness: Harness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async for user, workspace_page in _open_page(harness):
        track_id = await _import(harness, user, workspace_page)
        await poll_page(user, workspace_page)
        user.find(marker=f"track-row-{track_id}").click()
        first = harness.root / "first"
        first.mkdir()
        harness.save_backend.results = [str(first / "Song.wav"), str(first / ".wav")]

        def fail_once(_partial: Path, **_kwargs: object) -> Path:
            raise PermissionError(errno.EACCES, "injected destination failure")

        monkeypatch.setattr(save_original_job, "_commit_without_overwrite", fail_once)
        await _open_sheet(user)
        user.find(marker="save-original").click()
        await _assert_sheet_closed(user)
        await finish_jobs(harness, user, workspace_page, expected_jobs=2)

        await user.should_see(marker="save-original-failure", retries=SEE_RETRIES)
        before = [job.job_id for job in harness.runner.jobs()]
        user.find(marker="save-original-choose-location").click()
        await user.should_see(i18n.t("common.file_name_required"))

        assert [job.job_id for job in harness.runner.jobs()] == before
        assert list(first.iterdir()) == []
        await user.should_see(marker="save-original-failure")


# ---------------------------------------------------------------------------
# Batch Export (ADR 0016)
# ---------------------------------------------------------------------------


BATCH_KEYS = ("stem:vocals", "instrumental", "stem:drums", "stem:bass", "stem:other")


def _batch_jobs(harness: Harness):
    return [job for job in harness.runner.jobs() if job.kind.value == "export_batch"]


def _batch_names(user, keys: Sequence[str]) -> list[str]:
    return [_only(user, f"export-batch-name-{key}").text for key in keys]


async def test_the_batch_sheet_lists_every_default_name_and_follows_the_format(
    harness: Harness,
) -> None:
    async for user, workspace_page in _open_page(harness):
        track_id = await _import(harness, user, workspace_page)
        source_id = harness.service.snapshot().tracks[0].source_id
        harness.add_separation(source_id)
        await poll_page(user, workspace_page)
        user.find(marker=f"track-row-{track_id}").click()
        await user.should_see(marker="output-export-vocals")

        user.find(marker="outputs-export-all").click()
        await user.should_see(marker="export-sheet")

        assert _batch_names(user, BATCH_KEYS) == [
            "Song - Vocals.wav",
            "Song - Instrumental.wav",
            "Song - Drums.wav",
            "Song - Bass.wav",
            "Song - Other.wav",
        ]
        assert _only(user, "export-batch-name-stem:vocals").text == "Song - Vocals.wav"

        user.find(marker="export-format-flac24").click()
        await wait_until(
            lambda user=user: format_is_active(user, ExportFormat.FLAC24),
            message="the batch format did not switch to FLAC",
        )

        assert _batch_names(user, BATCH_KEYS) == [
            "Song - Vocals.flac",
            "Song - Instrumental.flac",
            "Song - Drums.flac",
            "Song - Bass.flac",
            "Song - Other.flac",
        ]


async def test_the_batch_sheet_reads_the_current_template_for_every_name(
    harness: Harness,
) -> None:
    async for user, workspace_page in _open_page(harness):
        track_id = await _import(harness, user, workspace_page)
        source_id = harness.service.snapshot().tracks[0].source_id
        harness.add_separation(source_id)
        harness.settings.set_export_filename_template("{output} - {track}")
        await poll_page(user, workspace_page)
        user.find(marker=f"track-row-{track_id}").click()
        await user.should_see(marker="output-export-vocals")

        user.find(marker="outputs-export-all").click()
        await user.should_see(marker="export-sheet")
        assert _batch_names(user, BATCH_KEYS) == [
            "Vocals - Song.wav",
            "Instrumental - Song.wav",
            "Drums - Song.wav",
            "Bass - Song.wav",
            "Other - Song.wav",
        ]

        harness.settings.set_export_filename_template("{track} ({output})")
        user.find(marker="export-format-flac24").click()
        await wait_until(
            lambda user=user: format_is_active(user, ExportFormat.FLAC24),
            message="the batch format did not switch to FLAC",
        )

        assert _batch_names(user, BATCH_KEYS) == [
            "Song (Vocals).flac",
            "Song (Instrumental).flac",
            "Song (Drums).flac",
            "Song (Bass).flac",
            "Song (Other).flac",
        ]


async def test_the_batch_sheet_lists_the_active_version_names(harness: Harness) -> None:
    async for user, workspace_page in _open_page(harness):
        track_id = await _import(harness, user, workspace_page)
        source_id = harness.service.snapshot().tracks[0].source_id
        harness.add_separation(source_id)
        render_key = harness.add_render(
            source_id,
            semitones=3,
            speed_percent=90,
            stems=True,
        )
        await poll_page(user, workspace_page)
        user.find(marker=f"track-row-{track_id}").click()
        await user.should_see(marker="output-export-vocals")

        user.find(marker="outputs-export-all").click()
        await user.should_see(marker="export-sheet")
        assert _batch_names(user, BATCH_KEYS) == [
            "Song - Vocals.wav",
            "Song - Instrumental.wav",
            "Song - Drums.wav",
            "Song - Bass.wav",
            "Song - Other.wav",
        ]

        user.find(marker="export-cancel").click()
        await user.should_not_see(marker="export-sheet")
        user.find(marker=f"output-tab-{render_key}").click()
        await wait_until(
            lambda user=user, render_key=render_key: _tab_pressed(user, render_key),
            message="the rendered Output tab did not activate",
        )

        user.find(marker="outputs-export-all").click()
        await user.should_see(marker="export-sheet", retries=SEE_RETRIES)
        render_keys = tuple(
            f"render:{render_key}:{role}"
            for role in ("vocals", "instrumental", "drums", "bass", "other")
        )
        assert _batch_names(user, render_keys) == [
            "Song - Vocals +3st 90pct.wav",
            "Song - Instrumental +3st 90pct.wav",
            "Song - Drums +3st 90pct.wav",
            "Song - Bass +3st 90pct.wav",
            "Song - Other +3st 90pct.wav",
        ]


async def test_a_partial_batch_retry_keeps_the_template_and_destination_frozen(
    harness: Harness,
) -> None:
    async for user, workspace_page in _open_page(harness):
        track_id = await _import(harness, user, workspace_page)
        source_id = harness.service.snapshot().tracks[0].source_id
        harness.add_separation(source_id)
        destination = harness.root / "exports"
        destination.mkdir()
        harness.settings.set_export_dir(destination)
        harness.settings.set_export_filename_template("{output} - {track}")
        await poll_page(user, workspace_page)
        user.find(marker=f"track-row-{track_id}").click()
        await user.should_see(marker="output-export-vocals")

        harness.media.fail_source_names = {"drums"}
        user.find(marker="outputs-export-all").click()
        await user.should_see(marker="export-sheet")
        assert _batch_names(user, BATCH_KEYS) == [
            "Vocals - Song.wav",
            "Instrumental - Song.wav",
            "Drums - Song.wav",
            "Bass - Song.wav",
            "Other - Song.wav",
        ]
        user.find(marker="export-confirm").click()
        await _assert_sheet_closed(user)
        await finish_jobs(harness, user, workspace_page, expected_jobs=2)

        batch = _batch_jobs(harness)[0]
        assert batch.state.value == "failed"
        await user.should_see(marker="export-batch-bar", retries=SEE_RETRIES)

        other = harness.root / "other"
        other.mkdir()
        harness.settings.set_export_dir(other)
        harness.settings.set_export_filename_template("{track} ({output})")
        harness.media.fail_source_names.clear()
        user.find(marker="export-batch-retry").click()
        await finish_jobs(harness, user, workspace_page, expected_jobs=3)

        retried = _batch_jobs(harness)[0]
        assert retried.job_id != batch.job_id
        retry_result = harness.service.export_batch_result(retried.job_id)
        assert retry_result is not None
        assert [item.path.name for item in retry_result.written] == ["Drums - Song.wav"]
        assert sorted(path.name for path in destination.iterdir()) == [
            "Bass - Song.wav",
            "Drums - Song.wav",
            "Instrumental - Song.wav",
            "Other - Song.wav",
            "Vocals - Song.wav",
        ]
        assert list(other.iterdir()) == []


async def test_the_batch_sheet_offers_set_peak_normalize_and_reuses_it_on_retry(
    harness: Harness,
) -> None:
    async for user, workspace_page in _open_page(harness):
        track_id = await _import(harness, user, workspace_page)
        source_id = harness.service.snapshot().tracks[0].source_id
        harness.add_separation(source_id)
        destination = harness.root / "normalized"
        destination.mkdir()
        harness.settings.set_export_dir(destination)
        harness.media.measured_peak_dbfs = -10.0
        harness.media.fail_source_names = {"drums"}
        await poll_page(user, workspace_page)
        user.find(marker=f"track-row-{track_id}").click()
        await user.should_see(marker="output-export-vocals", retries=SEE_RETRIES)

        user.find(marker="outputs-export-all").click()
        await user.should_see(marker="export-sheet", retries=SEE_RETRIES)
        checkbox = _only(user, "export-normalize")
        assert checkbox.value is False
        assert checkbox.text == i18n.t("export.normalize.set_label")
        assert _only(user, "export-normalize-hint").text == i18n.t("export.normalize.hint")

        user.find(marker="export-normalize").click()
        await wait_until(
            lambda user=user: normalize_state(user) == (True, i18n.t("export.normalize.set_label")),
            message="peak normalize did not turn on for the batch",
        )
        user.find(marker="export-format-flac24").click()
        await wait_until(
            lambda user=user: (
                format_is_active(user, ExportFormat.FLAC24)
                and normalize_state(user) == (True, i18n.t("export.normalize.set_label"))
            ),
            message="peak normalize did not follow the batch format rerender",
        )
        harness.folder_dialog.results = [destination]
        user.find(marker="export-batch-folder-picker").click()
        await wait_until(
            lambda user=user: (
                len(harness.folder_dialog.calls) == 1
                and normalize_state(user) == (True, i18n.t("export.normalize.set_label"))
            ),
            message="peak normalize did not survive the folder picker rerender",
        )

        user.find(marker="export-confirm").click()
        await _assert_sheet_closed(user)
        await finish_jobs(harness, user, workspace_page, expected_jobs=2)
        await user.should_see(marker="export-batch-bar", retries=SEE_RETRIES)

        assert len(harness.media.measure_peak_calls) == 5
        assert [gain for _, _, gain, _ in harness.media.export_calls] == [pytest.approx(9.0)] * 5

        harness.media.fail_source_names.clear()
        user.find(marker="export-batch-retry").click()
        await finish_jobs(harness, user, workspace_page, expected_jobs=3)

        assert len(harness.media.measure_peak_calls) == 10
        assert harness.media.export_calls[-1][2] == pytest.approx(9.0)
        retried = _batch_jobs(harness)[0]
        retry_result = harness.service.export_batch_result(retried.job_id)
        assert retry_result is not None
        assert [item.path.name for item in retry_result.written] == ["Song - Drums.flac"]


async def test_the_section_batch_sheet_offers_set_peak_normalize_and_reuses_it_on_retry(
    harness: Harness,
) -> None:
    async for user, workspace_page in _open_page(harness):
        track_id = await _import(harness, user, workspace_page)
        source_id = harness.service.snapshot().tracks[0].source_id
        harness.add_separation(source_id)
        destination = harness.root / "section-normalized"
        destination.mkdir()
        harness.settings.set_export_dir(destination)
        harness.media.measured_peak_dbfs = -10.0
        harness.media.fail_source_names = {"drums"}
        await poll_page(user, workspace_page)
        user.find(marker=f"track-row-{track_id}").click()
        await user.should_see(marker="output-export-vocals", retries=SEE_RETRIES)
        await _set_section(user)

        user.find(marker="section-export").click()
        await user.should_see(marker="export-sheet", retries=SEE_RETRIES)
        user.find(marker="export-section-all").click()
        await wait_until(
            lambda user=user: (
                normalize_state(user) == (False, i18n.t("export.normalize.set_label"))
            ),
            message="the section batch scope did not render",
        )
        checkbox = _only(user, "export-normalize")
        assert checkbox.value is False
        assert checkbox.text == i18n.t("export.normalize.set_label")
        assert _only(user, "export-normalize-hint").text == i18n.t("export.normalize.hint")

        user.find(marker="export-normalize").click()
        await wait_until(
            lambda user=user: normalize_state(user) == (True, i18n.t("export.normalize.set_label")),
            message="peak normalize did not turn on for the section batch",
        )
        user.find(marker="export-format-flac24").click()
        await wait_until(
            lambda user=user: (
                format_is_active(user, ExportFormat.FLAC24)
                and normalize_state(user) == (True, i18n.t("export.normalize.set_label"))
            ),
            message="peak normalize did not follow the section batch format rerender",
        )
        harness.folder_dialog.results = [destination]
        user.find(marker="export-batch-folder-picker").click()
        await wait_until(
            lambda user=user: (
                len(harness.folder_dialog.calls) == 1
                and normalize_state(user) == (True, i18n.t("export.normalize.set_label"))
            ),
            message="peak normalize did not survive the folder picker rerender",
        )

        user.find(marker="export-confirm").click()
        await _assert_sheet_closed(user)
        await finish_jobs(harness, user, workspace_page, expected_jobs=2)
        await user.should_see(marker="export-batch-bar", retries=SEE_RETRIES)

        section = Section(441_000, 882_000)
        assert [call[1] for call in harness.media.measure_peak_calls] == [section] * 5
        assert [call[2] for call in harness.media.measure_peak_calls] == [pytest.approx(0.0)] * 5

        harness.media.fail_source_names.clear()
        user.find(marker="export-batch-retry").click()
        await finish_jobs(harness, user, workspace_page, expected_jobs=3)

        assert [call[1] for call in harness.media.measure_peak_calls] == [section] * 10
        retried = _batch_jobs(harness)[0]
        retry_result = harness.service.export_batch_result(retried.job_id)
        assert retry_result is not None
        assert [item.path.name for item in retry_result.written] == [
            "Song - Drums [0m10.000s-0m20.000s].flac"
        ]


async def test_export_all_outputs_is_disabled_until_the_active_set_has_two_outputs(
    harness: Harness,
) -> None:
    async for user, workspace_page in _open_page(harness):
        track_id = await _import(harness, user, workspace_page)
        user.find(marker=f"track-row-{track_id}").click()

        assert _count(user, "outputs-export-all") == 1
        assert _enabled(user, "outputs-export-all") is False

        source_id = harness.service.snapshot().tracks[0].source_id
        harness.add_separation(source_id)
        await poll_page(user, workspace_page)
        user.find(marker=f"track-row-{track_id}").click()
        await user.should_see(marker="output-export-vocals")
        assert _enabled(user, "outputs-export-all") is True

        render_key = harness.add_render(source_id, semitones=4)
        await poll_page(user, workspace_page)
        user.find(marker=f"track-row-{track_id}").click()
        await user.should_see(marker=f"output-tab-{render_key}")
        user.find(marker=f"output-tab-{render_key}").click()
        await user.should_see(marker="output-export-master")
        # A shifted master is a one-output set, so a batch has nothing to do.
        assert _enabled(user, "outputs-export-all") is False


async def test_the_batch_sheet_chooses_a_folder_and_exports_every_output(
    harness: Harness,
) -> None:
    async for user, workspace_page in _open_page(harness):
        track_id = await _import(harness, user, workspace_page)
        source_id = harness.service.snapshot().tracks[0].source_id
        harness.add_separation(source_id)
        await poll_page(user, workspace_page)
        user.find(marker=f"track-row-{track_id}").click()
        await user.should_see(marker="output-export-vocals")

        user.find(marker="outputs-export-all").click()
        await user.should_see(marker="export-sheet")
        await user.should_see(i18n.t("page.outputs_export_all"))
        assert _only(user, "export-batch-source").text == (
            "Vocals, Instrumental, Drums, Bass, Other"
        )
        assert _only(user, "export-confirm").text == formatting.export_batch_confirm(5)
        assert _enabled(user, "export-confirm") is False
        await user.should_see(marker="export-batch-folder-required", retries=SEE_RETRIES)

        destination = harness.root / "chosen"
        destination.mkdir()
        harness.folder_dialog.results = [destination]
        user.find(marker="export-batch-folder-picker").click()
        await user.should_see(str(destination))
        assert harness.folder_dialog.calls == [None]
        assert _only(user, "export-batch-destination").text == str(destination)
        assert _enabled(user, "export-confirm") is True

        user.find(marker="export-confirm").click()
        await _assert_sheet_closed(user)
        await finish_jobs(harness, user, workspace_page, expected_jobs=2)

        jobs = harness.runner.jobs()
        assert sorted(job.kind.value for job in jobs) == ["export_batch", "import_local"]
        batch = _batch_jobs(harness)[0]
        result = harness.service.export_batch_result(batch.job_id)
        assert result is not None
        assert [item.path.name for item in result.written] == [
            "Song - Vocals.wav",
            "Song - Instrumental.wav",
            "Song - Drums.wav",
            "Song - Bass.wav",
            "Song - Other.wav",
        ]
        assert sorted(path.name for path in destination.iterdir()) == [
            "Song - Bass.wav",
            "Song - Drums.wav",
            "Song - Instrumental.wav",
            "Song - Other.wav",
            "Song - Vocals.wav",
        ]
        await user.should_see(marker="export-batch-bar", retries=SEE_RETRIES)
        assert _only(user, "export-batch-headline").text == (f"Exported 5 files to {destination}")
        # A 100% set keeps the pre-Speed label: no rendered duration is appended.
        assert _only(user, "export-batch-item-label-stem:vocals").text == "Vocals"
        assert harness.settings.preferred_export_dir == destination


async def test_a_slowed_stems_batch_names_the_pair_and_records_rendered_durations(
    harness: Harness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from warblekit.pipeline import export_batch_job
    from warblekit.pipeline.export_names import required_export_space

    requested: list[int] = []

    def record_space(path: Path, needed: int, *, floor: int = 0) -> None:
        del path, floor
        requested.append(needed)

    monkeypatch.setattr(export_batch_job, "require_free_space", record_space)

    async for user, workspace_page in _open_page(harness):
        track_id = await _import(harness, user, workspace_page)
        source_id = harness.service.snapshot().tracks[0].source_id
        harness.add_separation(source_id)
        rendered_s = DURATION_S * 100 / 90
        render_key = harness.add_render(
            source_id,
            semitones=3,
            speed_percent=90,
            duration_s=rendered_s,
            stems=True,
        )
        destination = harness.root / "exports"
        destination.mkdir()
        harness.settings.set_export_dir(destination)
        harness.media.duration_s = rendered_s
        await poll_page(user, workspace_page)
        user.find(marker=f"track-row-{track_id}").click()
        await user.should_see(marker=f"output-tab-{render_key}")
        user.find(marker=f"output-tab-{render_key}").click()
        await wait_until(
            lambda user=user, render_key=render_key: _tab_pressed(user, render_key),
            message="the rendered Output tab did not activate",
        )

        user.find(marker="outputs-export-all").click()
        await user.should_see(marker="export-sheet", retries=SEE_RETRIES)
        assert _only(user, "export-batch-source").text == (
            "Vocals +3 st \u00b7 90%, Instrumental +3 st \u00b7 90%, "
            "Drums +3 st \u00b7 90%, Bass +3 st \u00b7 90%, Other +3 st \u00b7 90%"
        )
        with user.scope(marker="export-format-wav24"):
            await user.should_see(i18n.t("export.estimate", size="61.8"))

        user.find(marker="export-confirm").click()
        await _assert_sheet_closed(user)
        await finish_jobs(harness, user, workspace_page, expected_jobs=2)

        names = [
            "Song - Vocals +3st 90pct.wav",
            "Song - Instrumental +3st 90pct.wav",
            "Song - Drums +3st 90pct.wav",
            "Song - Bass +3st 90pct.wav",
            "Song - Other +3st 90pct.wav",
        ]
        batch = _batch_jobs(harness)[0]
        result = harness.service.export_batch_result(batch.job_id)
        assert result is not None
        assert [item.path.name for item in result.written] == names
        assert sorted(path.name for path in destination.iterdir()) == sorted(names)
        assert [item.duration_s for item in result.items] == pytest.approx([rendered_s] * 5)
        assert requested == [required_export_space(rendered_s * 5)]

        await user.should_see(marker="export-batch-bar", retries=SEE_RETRIES)
        assert _only(
            user,
            f"export-batch-item-label-render:{render_key}:vocals",
        ).text == ("Vocals +3 st \u00b7 90% \u00b7 0:47")


async def test_a_partial_batch_lists_the_failed_item_and_retries_only_it(
    harness: Harness,
) -> None:
    async for user, workspace_page in _open_page(harness):
        track_id = await _import(harness, user, workspace_page)
        source_id = harness.service.snapshot().tracks[0].source_id
        harness.add_separation(source_id)
        destination = harness.root / "exports"
        destination.mkdir()
        harness.settings.set_export_dir(destination)
        await poll_page(user, workspace_page)
        user.find(marker=f"track-row-{track_id}").click()
        await user.should_see(marker="output-export-vocals")

        harness.media.fail_source_names = {"drums"}
        user.find(marker="outputs-export-all").click()
        await user.should_see(marker="export-sheet")
        user.find(marker="export-confirm").click()
        await _assert_sheet_closed(user)
        await finish_jobs(harness, user, workspace_page, expected_jobs=2)

        batch = _batch_jobs(harness)[0]
        assert batch.state.value == "failed"
        assert batch.error_code == errors.MEDIA_ENCODE_FAILED
        result = harness.service.export_batch_result(batch.job_id)
        assert result is not None
        assert [item.key for item in result.written] == [
            "stem:vocals",
            "instrumental",
            "stem:bass",
            "stem:other",
        ]
        assert [item.key for item in result.failed] == ["stem:drums"]
        await user.should_see(marker="export-batch-bar", retries=SEE_RETRIES)
        assert _only(user, "export-batch-headline").text == ("4 of 5 files exported; 1 failed")
        await user.should_see(marker="export-batch-item-stem:drums")
        assert _enabled(user, "export-batch-retry") is True
        assert _count(user, "export-batch-remaining") == 0

        harness.media.fail_source_names.clear()
        user.find(marker="export-batch-retry").click()
        await finish_jobs(harness, user, workspace_page, expected_jobs=3)

        retried = _batch_jobs(harness)[0]
        assert retried.job_id != batch.job_id
        retry_result = harness.service.export_batch_result(retried.job_id)
        assert retry_result is not None
        assert [item.key for item in retry_result.items] == ["stem:drums"]
        assert [item.path.name for item in retry_result.written] == ["Song - Drums.wav"]
        assert len(list(destination.iterdir())) == 5
        _assert_no_partial(destination)
        await user.should_see(
            marker="export-batch-headline", content=f"Exported 1 file to {destination}"
        )
        assert _only(user, "export-batch-headline").text == (f"Exported 1 file to {destination}")


async def test_a_destination_failure_stops_the_batch_and_choosing_a_folder_resumes_it(
    harness: Harness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from warblekit.pipeline import export_job

    async for user, workspace_page in _open_page(harness):
        track_id = await _import(harness, user, workspace_page)
        source_id = harness.service.snapshot().tracks[0].source_id
        harness.add_separation(source_id)
        destination = harness.root / "exports"
        destination.mkdir()
        harness.settings.set_export_dir(destination)
        await poll_page(user, workspace_page)
        user.find(marker=f"track-row-{track_id}").click()
        await user.should_see(marker="output-export-vocals")

        real_commit = export_job._commit_without_overwrite
        monkeypatch.setattr(
            export_job,
            "_commit_without_overwrite",
            FlakyCommit(real_commit),
        )
        user.find(marker="outputs-export-all").click()
        await user.should_see(marker="export-sheet")
        user.find(marker="export-confirm").click()
        await _assert_sheet_closed(user)
        await finish_jobs(harness, user, workspace_page, expected_jobs=2)

        batch = _batch_jobs(harness)[0]
        assert batch.state.value == "failed"
        assert batch.error_code == errors.EXPORT_WRITE_FAILED
        result = harness.service.export_batch_result(batch.job_id)
        assert result is not None
        assert [item.path.name for item in result.written] == ["Song - Vocals.wav"]
        assert [item.key for item in result.failed] == ["instrumental"]
        assert [item.key for item in result.not_exported] == [
            "stem:drums",
            "stem:bass",
            "stem:other",
        ]
        await user.should_see(marker="export-batch-bar", retries=SEE_RETRIES)
        assert _only(user, "export-batch-headline").text == ("1 of 5 files exported; 4 remaining")
        assert _enabled(user, "export-batch-choose-folder") is True
        assert _enabled(user, "export-batch-remaining") is True

        monkeypatch.setattr(export_job, "_commit_without_overwrite", real_commit)
        other = harness.root / "other"
        other.mkdir()
        harness.folder_dialog.results = [other]
        user.find(marker="export-batch-choose-folder").click()
        await finish_jobs(harness, user, workspace_page, expected_jobs=3)

        resumed = _batch_jobs(harness)[0]
        resumed_result = harness.service.export_batch_result(resumed.job_id)
        assert resumed_result is not None
        assert [item.path.name for item in resumed_result.written] == [
            "Song - Instrumental.wav",
            "Song - Drums.wav",
            "Song - Bass.wav",
            "Song - Other.wav",
        ]
        assert len(list(destination.iterdir())) == 1
        assert len(list(other.iterdir())) == 4
        _assert_no_partial(destination)
        _assert_no_partial(other)
        await user.should_see(
            marker="export-batch-headline", content=f"Exported 4 files to {other}"
        )
        assert _only(user, "export-batch-headline").text == (f"Exported 4 files to {other}")


async def test_cancelling_a_batch_keeps_written_files_and_exports_the_rest(
    harness: Harness,
) -> None:
    async for user, workspace_page in _open_page(harness):
        track_id = await _import(harness, user, workspace_page)
        source_id = harness.service.snapshot().tracks[0].source_id
        harness.add_separation(source_id)
        destination = harness.root / "exports"
        destination.mkdir()
        harness.settings.set_export_dir(destination)
        await poll_page(user, workspace_page)
        user.find(marker=f"track-row-{track_id}").click()
        await user.should_see(marker="output-export-vocals", retries=SEE_RETRIES)

        gate = threading.Event()
        harness.media.encode_gate = gate
        harness.media.encode_gate_after = 2
        user.find(marker="outputs-export-all").click()
        await user.should_see(marker="export-sheet", retries=SEE_RETRIES)
        user.find(marker="export-confirm").click()
        await _assert_sheet_closed(user)

        await wait_until(
            lambda: harness.media.encode_calls >= 2,
            message="the batch encode did not reach the second item",
        )
        assert harness.media.encode_calls >= 2
        await poll_page(user, workspace_page)
        await user.should_see(marker="job-bar", retries=SEE_RETRIES)
        await user.should_see(marker="job-stage", content="Exporting 2 of 5", retries=SEE_RETRIES)
        user.find(marker="cancel-job").click()
        gate.set()
        harness.media.encode_gate = None
        await finish_jobs(harness, user, workspace_page, expected_jobs=2)

        batch = _batch_jobs(harness)[0]
        assert batch.state.value == "cancelled"
        result = harness.service.export_batch_result(batch.job_id)
        assert result is not None
        assert [item.path.name for item in result.written] == ["Song - Vocals.wav"]
        assert [item.key for item in result.not_exported] == [
            "instrumental",
            "stem:drums",
            "stem:bass",
            "stem:other",
        ]
        await user.should_see(marker="export-batch-bar", retries=SEE_RETRIES)
        assert _only(user, "export-batch-headline").text == (
            "Export cancelled — 1 of 5 files written"
        )
        assert _enabled(user, "export-batch-remaining") is True

        user.find(marker="export-batch-remaining").click()
        await finish_jobs(harness, user, workspace_page, expected_jobs=3)

        resumed = _batch_jobs(harness)[0]
        resumed_result = harness.service.export_batch_result(resumed.job_id)
        assert resumed_result is not None
        assert [item.key for item in resumed_result.written] == [
            "instrumental",
            "stem:drums",
            "stem:bass",
            "stem:other",
        ]
        assert sorted(path.name for path in destination.iterdir()) == [
            "Song - Bass.wav",
            "Song - Drums.wav",
            "Song - Instrumental.wav",
            "Song - Other.wav",
            "Song - Vocals.wav",
        ]
        _assert_no_partial(destination)
        await user.should_see(
            marker="export-batch-headline",
            content=f"Exported 4 files to {destination}",
            retries=SEE_RETRIES,
        )
        assert _only(user, "export-batch-headline").text == (f"Exported 4 files to {destination}")


async def test_a_full_destination_refuses_the_batch_before_any_file(
    harness: Harness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from collections import namedtuple

    Usage = namedtuple("Usage", "total used free")
    async for user, workspace_page in _open_page(harness):
        track_id = await _import(harness, user, workspace_page)
        source_id = harness.service.snapshot().tracks[0].source_id
        harness.add_separation(source_id)
        destination = harness.root / "exports"
        destination.mkdir()
        harness.settings.set_export_dir(destination)
        await poll_page(user, workspace_page)
        user.find(marker=f"track-row-{track_id}").click()
        await user.should_see(marker="output-export-vocals")

        monkeypatch.setattr(
            "warblekit.artifacts.shutil.disk_usage",
            lambda _path: Usage(10**12, 10**12 - 1024, 1024),
        )
        user.find(marker="outputs-export-all").click()
        await user.should_see(marker="export-sheet")
        user.find(marker="export-confirm").click()
        await _assert_sheet_closed(user)
        await finish_jobs(harness, user, workspace_page, expected_jobs=2)

        batch = _batch_jobs(harness)[0]
        assert batch.state.value == "failed"
        assert batch.error_code == errors.STORAGE_DISK_FULL
        result = harness.service.export_batch_result(batch.job_id)
        assert result is not None
        assert result.written == ()
        assert len(result.not_exported) == 5
        assert list(destination.iterdir()) == []
        await user.should_see(marker="export-batch-bar", retries=SEE_RETRIES)
        assert _only(user, "export-batch-headline").text == ("0 of 5 files exported; 5 remaining")
        assert _enabled(user, "export-batch-choose-folder") is True
        assert _enabled(user, "export-batch-remaining") is True


async def test_batch_items_render_their_label_key(
    tmp_path: Path,
) -> None:
    destination = tmp_path / "exports"
    item = ExportBatchItem(
        key="stem:vocals",
        state=ExportBatchItemState.WRITTEN,
        path=destination / "Song - Vocals.wav",
        label=LabelRef(key="role.vocals"),
    )
    result = ExportBatchResult(
        track_id="track",
        source_id="source",
        version_key="original",
        format=ExportFormat.WAV24,
        destination_dir=destination,
        items=(item,),
    )
    notice = ExportBatchNotice(
        ExportBatchSpec(
            track_id="track",
            source_id="source",
            version_key="original",
            fmt=ExportFormat.WAV24,
            destination_dir=destination,
            target_keys=("stem:vocals",),
        ),
        result,
    )

    def root() -> None:
        ExportBatchStatusBar().build(
            notice,
            busy=False,
            on_retry=lambda: None,
            on_remaining=lambda: None,
            on_choose_folder=lambda: None,
            on_dismiss=lambda: None,
        )

    simulation = user_simulation(root=root)
    user = await simulation.__aenter__()
    try:
        await user.open("/")
        await user.should_see("Vocals")
        await user.should_not_see("Frozen at submission")
    finally:
        await simulation.__aexit__(None, None, None)
