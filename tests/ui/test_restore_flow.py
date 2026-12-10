"""Headless tests for the Restore launch modal and the cache-only reopen.

Every test commits real manifests through a real ``ArtifactStore`` and seeds the
record through ``SettingsStore.set_restore``. Opening the page is the launch, so
the modal and its dismissal are exercised through the same page build production
uses. The shared runner is injected only so a pre-populated Workspace can be
built through Import; Restore itself must never submit a Job.
"""

from __future__ import annotations

import asyncio
import shutil
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

import pytest
from media_fake import FakeMedia
from nicegui.testing.user_simulation import user_simulation
from tests.unit.artifact_fixtures import commit_render_set, commit_source

from stemforge import i18n
from stemforge.application import ServiceEngines, WorkspaceService
from stemforge.artifacts import ArtifactStore
from stemforge.domain.models import OriginKind
from stemforge.jobs.runner import JobRunner
from stemforge.platform.paths import AppPaths
from stemforge.settings import RestoreEntry, SettingsStore
from stemforge.ui import page

pytestmark = pytest.mark.ui


@pytest.fixture(autouse=True)
def _offline(no_external_network: None) -> None:
    """Restore reads the cache only; any socket attempt fails the test."""


class FakeDialog:
    async def choose_audio_files(self) -> tuple[Path, ...]:
        return ()


@dataclass
class Harness:
    root: Path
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
            engines=ServiceEngines(media=FakeMedia()),
        )
        self.context = page.UiContext(service=self.service, dialogs=FakeDialog())

    def commit_source(self, source_id: str, **kwargs: object):
        return commit_source(self.artifacts, source_id, **kwargs)

    def seed(self, *entries: RestoreEntry) -> None:
        self.settings.set_restore(entries)

    def import_local(self, name: str = "Existing.wav") -> str:
        path = self.root / name
        path.write_bytes(b"fake audio for " + name.encode())
        job_id = self.service.import_local(path)
        assert self.runner.wait_idle(10) is True
        return job_id


@pytest.fixture
def harness(tmp_path: Path) -> Iterator[Harness]:
    item = Harness(root=tmp_path)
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


def _only(user, marker: str):
    elements = list(user.find(marker=marker).elements)
    assert len(elements) == 1, f"expected exactly one {marker}, found {len(elements)}"
    return elements[0]


def _icon_name(user, marker: str) -> str:
    return str(_only(user, marker).props["name"])


def _classes(user, marker: str) -> set[str]:
    return set(_only(user, marker).classes)


def _enabled(user, marker: str) -> bool:
    element = _only(user, marker)
    if hasattr(element, "enabled"):
        return bool(element.enabled)
    return "disabled" not in element.props


async def test_the_modal_opens_with_the_record_newest_first_and_all_checked(
    harness: Harness,
) -> None:
    harness.commit_source("src-a", title="Alpha", origin="/music/a.wav")
    harness.commit_source(
        "src-b",
        title="Beta",
        origin="https://www.youtube.com/watch?v=beta",
        origin_kind="youtube",
    )
    harness.seed(
        RestoreEntry(source_id="src-a", position=0),
        RestoreEntry(source_id="src-b", position=1),
    )

    async for user, _workspace_page in _open_page(harness):
        await user.should_see(marker="restore-modal")

        with user.scope(marker="restore-row-0"):
            await user.should_see("Beta")
            assert _icon_name(user, "restore-icon-src-b") == "movie"
            assert _only(user, "restore-check-src-b").value is True
        with user.scope(marker="restore-row-1"):
            await user.should_see("Alpha")
            assert _icon_name(user, "restore-icon-src-a") == "music_note"
            assert _only(user, "restore-check-src-a").value is True


async def test_a_non_empty_workspace_never_offers_the_record(harness: Harness) -> None:
    harness.import_local()
    harness.seed(RestoreEntry(source_id="src-missing", position=0))

    async for user, _workspace_page in _open_page(harness):
        await user.should_not_see(marker="restore-modal")
        assert harness.settings.restore_count() == 1


async def test_an_offer_without_survivors_opens_nothing(harness: Harness) -> None:
    harness.artifacts.sources_dir.mkdir(parents=True, exist_ok=True)
    harness.seed(RestoreEntry(source_id="src-missing", position=0))

    async for user, _workspace_page in _open_page(harness):
        await user.should_not_see(marker="restore-modal")
        await user.should_not_see(marker="restore-pruned")
        await user.should_see(marker="empty-state")
        assert harness.settings.restore_entries() == ()

    harness.context.restore_dismissed = False
    # A fresh launch builds a new UiContext; the now-empty record alone must
    # keep both the modal and the note away.
    async for user, _workspace_page in _open_page(harness):
        await user.should_not_see(marker="restore-modal")
        await user.should_not_see(marker="restore-pruned")
        await user.should_see(marker="empty-state")
        assert harness.settings.restore_count() == 0


async def test_an_unreadable_cache_leaves_the_record_and_opens_nothing(harness: Harness) -> None:
    harness.commit_source("src-a", title="Alpha")
    harness.seed(RestoreEntry(source_id="src-a", position=0))
    await asyncio.to_thread(shutil.rmtree, harness.paths.cache)

    async for user, _workspace_page in _open_page(harness):
        await user.should_not_see(marker="restore-modal")
        assert harness.settings.restore_entries() == (RestoreEntry(source_id="src-a", position=0),)


async def test_a_run_that_already_dismissed_never_offers_again(harness: Harness) -> None:
    harness.commit_source("src-a", title="Alpha")
    harness.seed(RestoreEntry(source_id="src-a", position=0))
    harness.context.restore_dismissed = True

    async for user, _workspace_page in _open_page(harness):
        await user.should_not_see(marker="restore-modal")
        assert harness.settings.restore_count() == 1


async def test_unchecking_a_row_excludes_that_track_from_the_restore(
    harness: Harness,
) -> None:
    harness.commit_source("src-a", title="Alpha")
    harness.commit_source("src-b", title="Beta")
    harness.seed(
        RestoreEntry(source_id="src-a", position=0),
        RestoreEntry(source_id="src-b", position=1),
    )

    async for user, _workspace_page in _open_page(harness):
        await user.should_see(marker="restore-modal")
        user.find(marker="restore-check-src-a").click()
        user.find(marker="restore-confirm").click()

        await user.should_not_see(marker="restore-modal")
        await user.should_not_see(marker="job-bar")
        assert [track.source_id for track in harness.service.snapshot().tracks] == ["src-b"]
        assert harness.settings.restore_entries() == (RestoreEntry(source_id="src-b", position=0),)
        await user.should_see(marker="track-detail")
        with user.scope(marker="track-detail"):
            await user.should_see("Beta")
        assert harness.runner.jobs() == []


async def test_confirm_is_disabled_while_no_row_is_checked_and_does_nothing(
    harness: Harness,
) -> None:
    harness.commit_source("src-a", title="Alpha")
    harness.commit_source("src-b", title="Beta")
    harness.seed(
        RestoreEntry(source_id="src-a", position=0),
        RestoreEntry(source_id="src-b", position=1),
    )

    async for user, _workspace_page in _open_page(harness):
        await user.should_see(marker="restore-modal")
        assert _enabled(user, "restore-confirm") is True

        user.find(marker="restore-check-src-a").click()
        user.find(marker="restore-check-src-b").click()
        assert _enabled(user, "restore-confirm") is False

        user.find(marker="restore-confirm").click()
        await user.should_see(marker="restore-modal")
        assert harness.service.snapshot().tracks == ()
        assert harness.settings.restore_entries() == (
            RestoreEntry(source_id="src-a", position=0),
            RestoreEntry(source_id="src-b", position=1),
        )

        user.find(marker="restore-check-src-b").click()
        assert _enabled(user, "restore-confirm") is True
        user.find(marker="restore-confirm").click()

        await user.should_not_see(marker="restore-modal")
        assert [track.source_id for track in harness.service.snapshot().tracks] == ["src-b"]


async def test_the_modal_scrolls_fifty_rows_and_keeps_its_footer(harness: Harness) -> None:
    entries = []
    for index in range(50):
        source_id = f"src-{index:02d}"
        harness.commit_source(source_id, title=f"Track {index:02d}")
        entries.append(RestoreEntry(source_id=source_id, position=index))
    harness.seed(*entries)

    async for user, _workspace_page in _open_page(harness):
        await user.should_see(marker="restore-modal")

        assert len(list(user.find(marker="restore-row").elements)) == 50
        assert "sf-restore-list" in _classes(user, "restore-list")
        assert _enabled(user, "restore-confirm") is True
        await user.should_see(marker="restore-clear-list")
        await user.should_see(marker="restore-not-now")
        await user.should_see(marker="restore-confirm")


async def test_restore_opens_in_rail_order_and_selects_the_newest_chosen_track(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    harness.commit_source("src-a", title="Alpha")
    harness.commit_source("src-b", title="Beta")
    commit_render_set(harness.artifacts, "src-a", render_key="render-a")
    harness.seed(
        RestoreEntry(source_id="src-a", version_key="render-a", position=0),
        RestoreEntry(source_id="src-b", position=1),
    )
    toasts: list[tuple[str, str | None]] = []
    monkeypatch.setattr(page, "toast", lambda message, *, type=None: toasts.append((message, type)))

    async for user, workspace_page in _open_page(harness):
        await user.should_see(marker="restore-modal")
        user.find(marker="restore-confirm").click()

        await user.should_not_see(marker="restore-modal")
        await user.should_not_see(marker="job-bar")
        await user.should_see(marker="track-detail")
        snapshot = harness.service.snapshot()
        assert [track.source_id for track in snapshot.tracks] == ["src-a", "src-b"]
        newest = snapshot.tracks[-1]
        assert workspace_page._selected_id == newest.track_id
        assert workspace_page._active_key[snapshot.tracks[0].track_id] == "render-a"
        with user.scope(marker="track-detail"):
            await user.should_see("Beta")
        await user.should_not_see(marker="empty-state")

        user.find(marker=f"track-row-{snapshot.tracks[0].track_id}").click()
        await user.should_see(marker="output-tab-render-a")
        assert "is-active" in _classes(user, "output-tab-render-a")
        assert harness.runner.jobs() == []
        assert harness.settings.recent_files() == ()
        assert toasts == []


async def test_a_track_restored_on_a_saved_render_opens_that_version(
    harness: Harness,
) -> None:
    harness.commit_source("src-a", title="Alpha")
    render_key = commit_render_set(
        harness.artifacts,
        "src-a",
        render_key="render-a",
        preview=True,
    ).render_key
    harness.seed(RestoreEntry(source_id="src-a", version_key=render_key, position=0))

    async for user, _workspace_page in _open_page(harness):
        await user.should_see(marker="restore-modal")
        user.find(marker="restore-confirm").click()

        await user.should_see(marker=f"output-tab-{render_key}")
        assert "is-active" in _classes(user, f"output-tab-{render_key}")
        assert "is-active" not in _classes(user, "output-tab-original")
        await user.should_see(marker="output-row-master")
        await user.should_not_see(marker="output-row-original")
        assert _enabled(user, "transport-play") is True
        assert _enabled(user, "seek") is True
        assert _enabled(user, "ab-preview") is True
        assert "is-active" in _classes(user, "ab-preview")
        assert harness.settings.restore_entries() == (
            RestoreEntry(source_id="src-a", version_key=render_key, position=0),
        )

        # A restored Render is the same selection the user could make by hand.
        restored_now = _only(user, "now-playing").text
        restored_duration = _only(user, "transport-duration").text
        user.find(marker="output-tab-original").click()
        await user.should_see(marker="output-tab-original")
        user.find(marker=f"output-tab-{render_key}").click()
        await user.should_see(marker=f"output-tab-{render_key}")
        assert _only(user, "now-playing").text == restored_now
        assert _only(user, "transport-duration").text == restored_duration
        assert _enabled(user, "transport-play") is True


async def test_a_track_restored_on_original_opens_original(harness: Harness) -> None:
    harness.commit_source("src-a", title="Alpha")
    harness.seed(RestoreEntry(source_id="src-a", version_key="original", position=0))

    async for user, workspace_page in _open_page(harness):
        await user.should_see(marker="restore-modal")
        user.find(marker="restore-confirm").click()

        await user.should_see(marker="output-row-original")
        assert _enabled(user, "transport-play") is True
        track = harness.service.snapshot().tracks[0]
        assert workspace_page._active_key[track.track_id] == "original"
        assert harness.settings.restore_entries() == (
            RestoreEntry(source_id="src-a", version_key="original", position=0),
        )


async def test_switching_tabs_after_restore_updates_the_record(harness: Harness) -> None:
    harness.commit_source("src-a", title="Alpha")
    render_key = commit_render_set(harness.artifacts, "src-a", render_key="render-a").render_key
    harness.seed(RestoreEntry(source_id="src-a", version_key=render_key, position=0))

    async for user, _workspace_page in _open_page(harness):
        await user.should_see(marker="restore-modal")
        user.find(marker="restore-confirm").click()
        await user.should_see(marker=f"output-tab-{render_key}")

        user.find(marker="output-tab-original").click()
        await user.should_see(marker="output-tab-original")
        assert harness.settings.restore_entries() == (
            RestoreEntry(source_id="src-a", version_key="original", position=0),
        )

        user.find(marker=f"output-tab-{render_key}").click()
        await user.should_see(marker=f"output-tab-{render_key}")
        assert harness.settings.restore_entries() == (
            RestoreEntry(source_id="src-a", version_key=render_key, position=0),
        )


async def test_ab_selection_after_restore_updates_the_record(harness: Harness) -> None:
    harness.commit_source("src-a", title="Alpha")
    render_key = commit_render_set(
        harness.artifacts,
        "src-a",
        render_key="render-a",
        preview=True,
    ).render_key
    harness.seed(RestoreEntry(source_id="src-a", version_key="original", position=0))

    async for user, _workspace_page in _open_page(harness):
        await user.should_see(marker="restore-modal")
        user.find(marker="restore-confirm").click()
        await user.should_see(marker="output-tab-original")

        user.find(marker="ab-preview").click()
        await user.should_see(marker=f"output-tab-{render_key}")
        assert harness.settings.restore_entries() == (
            RestoreEntry(source_id="src-a", version_key=render_key, position=0),
        )

        user.find(marker="ab-original").click()
        await user.should_see(marker="output-tab-original")
        assert harness.settings.restore_entries() == (
            RestoreEntry(source_id="src-a", version_key="original", position=0),
        )


@pytest.mark.parametrize("missing", ["manifest", "files"])
async def test_a_saved_render_whose_manifest_or_files_are_gone_restores_on_original(
    harness: Harness, missing: str
) -> None:
    harness.commit_source("src-a", title="Alpha")
    render_key = commit_render_set(
        harness.artifacts,
        "src-a",
        render_key="render-a",
        preview=True,
    ).render_key
    directory = harness.artifacts.renders_dir / render_key
    (directory / ("manifest.json" if missing == "manifest" else "original.wav")).unlink()
    harness.seed(RestoreEntry(source_id="src-a", version_key=render_key, position=0))

    async for user, workspace_page in _open_page(harness):
        await user.should_see(marker="restore-modal")
        user.find(marker="restore-confirm").click()

        await user.should_see(marker="output-row-original")
        await user.should_not_see(marker=f"output-tab-{render_key}")
        assert _enabled(user, "transport-play") is True
        track = harness.service.snapshot().tracks[0]
        assert workspace_page._active_key[track.track_id] == "original"
        assert harness.settings.restore_entries() == (
            RestoreEntry(source_id="src-a", version_key="original", position=0),
        )


async def test_a_render_that_disappears_after_restore_heals_the_record(
    harness: Harness,
) -> None:
    harness.commit_source("src-a", title="Alpha")
    render_key = commit_render_set(
        harness.artifacts,
        "src-a",
        render_key="render-a",
        preview=True,
    ).render_key
    harness.seed(RestoreEntry(source_id="src-a", version_key=render_key, position=0))

    async for user, workspace_page in _open_page(harness):
        await user.should_see(marker="restore-modal")
        user.find(marker="restore-confirm").click()
        await user.should_see(marker=f"output-tab-{render_key}")
        assert harness.settings.restore_entries() == (
            RestoreEntry(source_id="src-a", version_key=render_key, position=0),
        )

        (harness.artifacts.renders_dir / render_key / "manifest.json").unlink()
        track = harness.service.snapshot().tracks[0]
        user.find(marker=f"track-row-{track.track_id}").click()

        await user.should_not_see(marker=f"output-tab-{render_key}")
        await user.should_see(marker="output-row-original")
        assert workspace_page._active_key[track.track_id] == "original"
        assert harness.settings.restore_entries() == (
            RestoreEntry(source_id="src-a", version_key="original", position=0),
        )


async def test_a_moved_local_origin_and_an_offline_youtube_origin_still_restore(
    harness: Harness,
) -> None:
    harness.commit_source("src-local", title="Moved Local", origin="/music/gone.wav")
    harness.commit_source(
        "src-youtube",
        title="Offline Video",
        origin="https://www.youtube.com/watch?v=offline",
        origin_kind="youtube",
    )
    harness.seed(
        RestoreEntry(source_id="src-local", position=0),
        RestoreEntry(source_id="src-youtube", position=1),
    )

    async for user, _workspace_page in _open_page(harness):
        await user.should_see(marker="restore-modal")
        user.find(marker="restore-confirm").click()

        tracks = harness.service.snapshot().tracks
        assert [track.source.origin for track in tracks] == [
            "/music/gone.wav",
            "https://www.youtube.com/watch?v=offline",
        ]
        assert [track.source.origin_kind for track in tracks] == [
            OriginKind.FILE,
            OriginKind.YOUTUBE,
        ]
        assert harness.runner.jobs() == []
        await user.should_not_see(marker="job-bar")


async def test_the_pruned_note_appears_once_and_the_entry_is_not_offered_again(
    harness: Harness,
) -> None:
    harness.commit_source("src-a", title="Alpha")
    harness.seed(
        RestoreEntry(source_id="src-a", position=0),
        RestoreEntry(source_id="src-missing", position=1),
    )

    async for user, _workspace_page in _open_page(harness):
        await user.should_see(marker="restore-modal")
        assert _only(user, "restore-pruned").text == i18n.t("restore.pruned", count=1)
        assert [entry.source_id for entry in harness.settings.restore_entries()] == ["src-a"]
        user.find(marker="restore-not-now").click()
        await user.should_not_see(marker="restore-modal")

    harness.context.restore_dismissed = False
    # A fresh launch builds a new UiContext; clearing just this flag models it
    # while keeping the same cache and service.
    async for user, _workspace_page in _open_page(harness):
        await user.should_see(marker="restore-modal")
        await user.should_not_see(marker="restore-pruned")
        await user.should_see(marker="restore-row-0")
        await user.should_see("Alpha")


async def test_not_now_keeps_the_record_and_a_reloaded_page_does_not_ask_again(
    harness: Harness,
) -> None:
    harness.commit_source("src-a", title="Alpha")
    harness.seed(RestoreEntry(source_id="src-a", position=0))

    async for user, _workspace_page in _open_page(harness):
        await user.should_see(marker="restore-modal")
        user.find(marker="restore-not-now").click()
        await user.should_not_see(marker="restore-modal")
        assert harness.context.restore_dismissed is True
        assert harness.settings.restore_entries() == (RestoreEntry(source_id="src-a", position=0),)

    async for user, _workspace_page in _open_page(harness):
        await user.should_not_see(marker="restore-modal")


async def test_the_close_control_behaves_like_not_now(harness: Harness) -> None:
    harness.commit_source("src-a", title="Alpha")
    harness.seed(RestoreEntry(source_id="src-a", position=0))

    async for user, _workspace_page in _open_page(harness):
        await user.should_see(marker="restore-modal")
        user.find(marker="restore-close").click()
        await user.should_not_see(marker="restore-modal")
        assert harness.context.restore_dismissed is True
        assert harness.settings.restore_count() == 1


async def test_the_backdrop_close_behaves_like_not_now(harness: Harness) -> None:
    harness.commit_source("src-a", title="Alpha")
    harness.seed(RestoreEntry(source_id="src-a", position=0))

    async for user, workspace_page in _open_page(harness):
        await user.should_see(marker="restore-modal")
        # Headless cannot click the backdrop or press Escape; both close the
        # dialog through this same value-change path, so the manual record
        # owns the real-window check.
        with user:
            assert workspace_page._restore_dialog is not None
            workspace_page._restore_dialog.close()
        await user.should_not_see(marker="restore-modal")
        assert harness.context.restore_dismissed is True
        assert harness.settings.restore_count() == 1


async def test_a_partial_failure_shows_one_warning_toast_with_the_count(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    harness.commit_source("src-a", title="Alpha")
    broken = harness.commit_source("src-b", title="Beta")
    harness.seed(
        RestoreEntry(source_id="src-a", position=0),
        RestoreEntry(source_id="src-b", position=1),
    )
    toasts: list[tuple[str, str | None]] = []
    monkeypatch.setattr(page, "toast", lambda message, *, type=None: toasts.append((message, type)))

    async for user, _workspace_page in _open_page(harness):
        await user.should_see(marker="restore-modal")
        canonical = broken.path_for("canonical")
        assert canonical is not None
        canonical.unlink()
        user.find(marker="restore-confirm").click()

        await user.should_see(marker="track-detail")
        assert toasts == [(i18n.t("restore.partial_failure", count=1), "warning")]
        assert [track.source_id for track in harness.service.snapshot().tracks] == ["src-a"]
        assert harness.settings.restore_entries() == (RestoreEntry(source_id="src-a", position=0),)
        await user.should_not_see(marker="job-bar")
        assert harness.runner.jobs() == []


async def test_clear_list_clears_only_the_record_and_shows_the_empty_state(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    harness.commit_source("src-a", title="Alpha")
    harness.seed(RestoreEntry(source_id="src-a", position=0))
    harness.settings.record_recent(
        source_id="src-a",
        title="Alpha",
        origin="/music/a.wav",
    )
    cached_source = harness.paths.cache / "sources" / "src-a"
    user_file = harness.root / "user-owned.wav"
    user_file.write_bytes(b"the user's own audio")
    toasts: list[tuple[str, str | None]] = []
    monkeypatch.setattr(page, "toast", lambda message, *, type=None: toasts.append((message, type)))

    async for user, _workspace_page in _open_page(harness):
        await user.should_see(marker="restore-modal")
        user.find(marker="restore-clear-list").click()

        await user.should_not_see(marker="restore-modal")
        await user.should_see(marker="empty-state")
        await user.should_not_see(marker="track-detail")
        assert harness.service.restore_count() == 0
        assert harness.settings.restore_entries() == ()
        assert [entry.source_id for entry in harness.settings.recent_files()] == ["src-a"]
        assert cached_source.is_dir()
        assert user_file.read_bytes() == b"the user's own audio"
        assert toasts == [(i18n.t("restore.cleared"), "positive")]
        assert harness.service.snapshot().tracks == ()
        assert harness.runner.jobs() == []


async def test_clear_list_keeps_the_shell_quiet_when_the_page_is_rebuilt(
    harness: Harness,
) -> None:
    harness.commit_source("src-a", title="Alpha")
    harness.seed(RestoreEntry(source_id="src-a", position=0))

    async for user, _workspace_page in _open_page(harness):
        await user.should_see(marker="restore-modal")
        user.find(marker="restore-clear-list").click()
        await user.should_not_see(marker="restore-modal")

    harness.context.restore_dismissed = False
    # A fresh launch builds a new UiContext; clearing the flag models it while
    # the empty record alone must keep the offer away.
    async for user, _workspace_page in _open_page(harness):
        await user.should_not_see(marker="restore-modal")
        await user.should_see(marker="empty-state")


async def test_the_modal_renders_its_copy_in_romanian(harness: Harness) -> None:
    harness.commit_source("src-a", title="Alpha")
    harness.seed(
        RestoreEntry(source_id="src-a", position=0),
        RestoreEntry(source_id="src-missing", position=1),
    )
    assert i18n.set_language("ro", system_locale="ro_RO.UTF-8") == "ro"

    async for user, _workspace_page in _open_page(harness):
        await user.should_see("Restabilește piesele deschise")
        await user.should_see(
            "Redeschide piesele deschise ultima dată, cu versiunea rezultatului selectată."
        )
        await user.should_see("Restabilește selecția")
        await user.should_see("Nu acum")
        await user.should_see("Golește lista")
        assert _only(user, "restore-pruned").text == "1 piesă lipsește din cache."
