"""The shared harness for the Settings and About dialog tests.

Both dialogs read the same service and open through the workspace footer, so
they share one page builder, one scripted OS opener, and one job runner. No
test here launches a file manager or reaches the network, and every write stays
under ``tmp_path``.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

from media_fake import FakeMedia
from nicegui.testing.user_simulation import user_simulation

from stemforge import errors
from stemforge.application import ServiceEngines, WorkspaceService
from stemforge.artifacts import ArtifactStore
from stemforge.errors import StemForgeError
from stemforge.jobs.runner import JobRunner
from stemforge.models import ModelCatalog, ModelSpec
from stemforge.pipeline.model_job import Transport
from stemforge.platform.paths import AppPaths
from stemforge.settings import SettingsStore
from stemforge.ui import page


def only_element(user, marker: str):
    elements = list(user.find(marker=marker).elements)
    assert len(elements) == 1, f"expected exactly one {marker}, found {len(elements)}"
    return elements[0]


def is_enabled(user, marker: str) -> bool:
    return bool(only_element(user, marker).enabled)


class FakeDialog:
    async def choose_audio_files(self) -> tuple[Path, ...]:
        return ()


class RecordingOpener:
    """The injected OS seam; it records paths instead of opening a file manager."""

    def __init__(self) -> None:
        self.calls: list[Path] = []

    def open_path(self, path: Path) -> None:
        self.calls.append(path)


class FailingOpener:
    def open_path(self, path: Path) -> None:
        raise StemForgeError(errors.LICENSING_OPEN_FAILED, "fake opener failure")


@dataclass
class Harness:
    root: Path
    bundle_root: Path | None = None
    model_specs: Sequence[ModelSpec] | None = None
    model_transport: Transport | None = None
    paths: AppPaths = field(init=False)
    settings: SettingsStore = field(init=False)
    runner: JobRunner = field(init=False)
    catalog: ModelCatalog = field(init=False)
    service: WorkspaceService = field(init=False)
    media: FakeMedia = field(default_factory=FakeMedia)
    opener: RecordingOpener = field(default_factory=RecordingOpener)
    language_changes: list[str] = field(default_factory=list)
    context: page.UiContext = field(init=False)

    def __post_init__(self) -> None:
        self.paths = AppPaths.for_home(self.root / "home").ensure()
        self.settings = SettingsStore(self.paths)
        self.runner = JobRunner(paths=self.paths)
        self.catalog = ModelCatalog(self.paths, specs=self.model_specs)
        self.service = WorkspaceService(
            self.settings,
            paths=self.paths,
            artifacts=ArtifactStore(self.paths),
            runner=self.runner,
            engines=ServiceEngines(media=self.media),
            model_catalog=self.catalog,
            model_transport=self.model_transport,
            youtube_delay=lambda _: None,
            bundle_root=self.bundle_root,
        )
        self.context = page.UiContext(
            service=self.service,
            dialogs=FakeDialog(),
            open_path=self.opener,
            on_language_change=self.language_changes.append,
        )

    def import_local_track(self, name: str = "Local Song.wav") -> None:
        source = self.root / name
        source.write_bytes(b"fake local audio")
        self.service.import_local(source)
        assert self.runner.wait_idle(10) is True


async def open_page(harness: Harness):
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


async def open_settings(user) -> None:
    user.find(marker="open-settings").click()
    await user.should_see(marker="settings-dialog")


async def open_about(user) -> None:
    user.find(marker="open-about").click()
    await user.should_see(marker="about-dialog")
