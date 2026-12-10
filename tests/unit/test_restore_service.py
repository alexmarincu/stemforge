"""The Restore record's projection, offer, and cache-only reopen seam."""

from __future__ import annotations

import shutil
from datetime import UTC, datetime
from pathlib import Path

import pytest
from tests.unit.artifact_fixtures import commit_render_set as _commit_render_set
from tests.unit.artifact_fixtures import commit_source as _commit_source

from stemforge.application import WorkspaceService
from stemforge.artifacts import ArtifactStore
from stemforge.domain.models import OriginKind, Source, SourceMetadata, Track
from stemforge.domain.workspace import Workspace
from stemforge.platform.paths import AppPaths
from stemforge.settings import RestoreEntry, SettingsStore

pytestmark = pytest.mark.unit

SOURCE_ID = "src-restore"


def _service(
    tmp_path: Path, *, workspace: Workspace | None = None
) -> tuple[WorkspaceService, SettingsStore, ArtifactStore, AppPaths]:
    paths = AppPaths.for_home(tmp_path / "home").ensure()
    settings = SettingsStore(paths)
    store = ArtifactStore(paths)
    # A cache used at least once has a sources directory; only its absence
    # signals an unreadable cache rather than an empty one.
    store.sources_dir.mkdir(parents=True, exist_ok=True)
    service = WorkspaceService(
        settings,
        paths=paths,
        artifacts=store,
        workspace=workspace,
    )
    return service, settings, store, paths


def _source(source_id: str, *, title: str = "Song") -> Source:
    return Source(
        source_id=source_id,
        origin="/music/song.wav",
        origin_kind=OriginKind.FILE,
        metadata=SourceMetadata(title=title),
    )


def _track(index: int) -> Track:
    source_id = f"src-{index}"
    return Track(
        track_id=f"track-{index}",
        source=_source(source_id, title=f"Track {index}"),
        title=f"Track {index}",
        created_at=datetime(2026, 1, 1, tzinfo=UTC),
    )


def _adopt(service: WorkspaceService, source_id: str, *, title: str = "Song") -> Track:
    return service._imports.accept_source(_source(source_id, title=title))


def test_the_import_finalize_path_projects_the_workspace_into_the_record(
    tmp_path: Path,
) -> None:
    service, settings, _store, _paths = _service(tmp_path)

    track = _adopt(service, SOURCE_ID)

    assert settings.restore_entries() == (
        RestoreEntry(source_id=SOURCE_ID, version_key="original", position=0),
    )
    assert settings.restore_count() == 1
    assert track.source_id == SOURCE_ID


def test_projection_keeps_the_newest_fifty_tracks_and_rewrites_positions(
    tmp_path: Path,
) -> None:
    workspace = Workspace([_track(index) for index in range(55)])
    service, settings, _store, _paths = _service(tmp_path, workspace=workspace)

    _adopt(service, "src-newest")

    recorded = settings.restore_entries()
    assert len(recorded) == 50
    assert recorded[0] == RestoreEntry(source_id="src-6", version_key="original", position=0)
    assert recorded[-1] == RestoreEntry(source_id="src-newest", version_key="original", position=49)
    assert [entry.position for entry in recorded] == list(range(50))


def test_remove_projects_the_record_and_still_deletes_the_cache(tmp_path: Path) -> None:
    service, settings, store, paths = _service(tmp_path)
    _commit_source(store, "src-a", title="A")
    _commit_source(store, "src-b", title="B")
    _commit_render_set(store, "src-a", render_key="render-a")
    track_a = _adopt(service, "src-a")
    _adopt(service, "src-b")
    service.remember_output_version(track_a.track_id, "render-a")

    outcome = service.remove_track(track_a.track_id)

    assert outcome.cache_removed is True
    assert not (paths.cache / "sources" / "src-a").exists()
    assert not (paths.cache / "renders" / "render-a").exists()
    assert settings.restore_entries() == (
        RestoreEntry(source_id="src-b", version_key="original", position=0),
    )


def test_remembering_a_version_rewrites_the_record_and_empty_keys_are_original(
    tmp_path: Path,
) -> None:
    service, settings, store, _paths = _service(tmp_path)
    _commit_source(store, SOURCE_ID)
    _commit_render_set(store, SOURCE_ID, render_key="render-restore")
    track = _adopt(service, SOURCE_ID)

    service.remember_output_version(track.track_id, "render-restore")
    assert settings.restore_entries() == (
        RestoreEntry(source_id=SOURCE_ID, version_key="render-restore", position=0),
    )

    service.remember_output_version(track.track_id, "")
    assert settings.restore_entries() == (
        RestoreEntry(source_id=SOURCE_ID, version_key="original", position=0),
    )

    service.remember_output_version("unknown-track", "render-restore")
    assert settings.restore_entries() == (
        RestoreEntry(source_id=SOURCE_ID, version_key="original", position=0),
    )


def test_a_version_switch_round_trips_the_effective_key_through_the_settings_file(
    tmp_path: Path,
) -> None:
    service, settings, store, paths = _service(tmp_path)
    _commit_source(store, SOURCE_ID)
    _commit_render_set(store, SOURCE_ID, render_key="render-restore")
    track = _adopt(service, SOURCE_ID)

    service.remember_output_version(track.track_id, "render-restore")

    assert SettingsStore(paths).restore_entries() == (
        RestoreEntry(source_id=SOURCE_ID, version_key="render-restore", position=0),
    )

    service.remember_output_version(track.track_id, "original")

    assert SettingsStore(paths).restore_entries() == (
        RestoreEntry(source_id=SOURCE_ID, version_key="original", position=0),
    )
    assert settings.restore_entries() == (
        RestoreEntry(source_id=SOURCE_ID, version_key="original", position=0),
    )


def test_an_unresolved_render_key_normalizes_to_original(tmp_path: Path) -> None:
    service, settings, store, _paths = _service(tmp_path)
    _commit_source(store, SOURCE_ID)
    _commit_source(store, "src-other", title="Other")
    _commit_render_set(store, "src-other", render_key="render-other")
    track = _adopt(service, SOURCE_ID)

    service.remember_output_version(track.track_id, "render-not-committed")
    assert settings.restore_entries() == (
        RestoreEntry(source_id=SOURCE_ID, version_key="original", position=0),
    )

    # A committed Render key still belongs to its Source; another Source's
    # key is not a version this Track can select.
    service.remember_output_version(track.track_id, "render-other")
    assert settings.restore_entries() == (
        RestoreEntry(source_id=SOURCE_ID, version_key="original", position=0),
    )


def test_restoring_no_selected_sources_is_a_no_op_for_the_record(tmp_path: Path) -> None:
    service, settings, store, _paths = _service(tmp_path)
    _commit_source(store, SOURCE_ID)
    settings.set_restore((RestoreEntry(source_id=SOURCE_ID, version_key="original", position=0),))

    outcome = service.restore_tracks(set())

    assert outcome.restored == ()
    assert outcome.skipped == 0
    assert settings.restore_entries() == (
        RestoreEntry(source_id=SOURCE_ID, version_key="original", position=0),
    )
    assert service.snapshot().tracks == ()


def test_the_offer_validates_prunes_corrupt_entries_and_lists_the_newest_first(
    tmp_path: Path,
) -> None:
    service, settings, store, _paths = _service(tmp_path)
    _commit_source(store, "src-a", title="Alpha", origin="/music/a.wav")
    _commit_source(
        store,
        "src-b",
        title="Beta",
        origin="https://www.youtube.com/watch?v=beta",
        origin_kind="youtube",
    )
    corrupt = _commit_source(store, "src-corrupt", title="Corrupt")
    canonical = corrupt.path_for("canonical")
    assert canonical is not None
    canonical.unlink()
    settings.set_restore(
        (
            RestoreEntry(source_id="src-a", position=0),
            RestoreEntry(source_id="src-missing", position=1),
            RestoreEntry(source_id="src-corrupt", position=2),
            RestoreEntry(source_id="src-b", version_key="render-b", position=3),
        )
    )

    offer = service.restore_offer()

    assert offer.available is True
    assert offer.pruned == 2
    assert [entry.source_id for entry in offer.entries] == ["src-b", "src-a"]
    assert [entry.title for entry in offer.entries] == ["Beta", "Alpha"]
    assert [entry.origin_kind for entry in offer.entries] == [
        OriginKind.YOUTUBE,
        OriginKind.FILE,
    ]
    assert [entry.version_key for entry in offer.entries] == ["render-b", "original"]
    assert [entry.position for entry in offer.entries] == [1, 0]
    assert settings.restore_entries() == (
        RestoreEntry(source_id="src-a", version_key="original", position=0),
        RestoreEntry(source_id="src-b", version_key="render-b", position=1),
    )

    again = service.restore_offer()
    assert again.pruned == 0
    assert [entry.source_id for entry in again.entries] == ["src-b", "src-a"]


def test_an_all_invalid_record_prunes_everything_and_returns_an_empty_available_offer(
    tmp_path: Path,
) -> None:
    service, settings, _store, _paths = _service(tmp_path)
    settings.set_restore((RestoreEntry(source_id="src-missing"),))

    offer = service.restore_offer()

    assert offer.available is True
    assert offer.entries == ()
    assert offer.pruned == 1
    assert settings.restore_entries() == ()


def test_the_offer_is_metadata_only_and_does_not_rehash_the_audio(tmp_path: Path) -> None:
    service, settings, store, _paths = _service(tmp_path)
    artifact = _commit_source(store, SOURCE_ID)
    canonical = artifact.path_for("canonical")
    assert canonical is not None
    canonical.write_bytes(b"x" * len(canonical.read_bytes()))
    settings.set_restore((RestoreEntry(source_id=SOURCE_ID),))

    offer = service.restore_offer()

    assert offer.available is True
    assert offer.pruned == 0
    assert [entry.source_id for entry in offer.entries] == [SOURCE_ID]


@pytest.mark.parametrize("absent", ["cache", "sources"])
def test_an_absent_cache_root_leaves_the_record_intact_and_reports_unavailable(
    tmp_path: Path, absent: str
) -> None:
    service, settings, _store, paths = _service(tmp_path)
    settings.set_restore((RestoreEntry(source_id=SOURCE_ID),))
    target = paths.cache if absent == "cache" else paths.cache / "sources"
    shutil.rmtree(target)

    offer = service.restore_offer()

    assert offer.available is False
    assert offer.entries == ()
    assert offer.pruned == 0
    assert settings.restore_entries() == (RestoreEntry(source_id=SOURCE_ID),)


def test_restore_opens_from_the_cache_with_a_moved_origin_and_no_job_or_recent_write(
    tmp_path: Path,
) -> None:
    service, settings, store, paths = _service(tmp_path)
    _commit_source(store, SOURCE_ID, title="Song", origin="/music/gone.wav")
    _commit_render_set(store, SOURCE_ID, render_key="render-restore")
    for marker in (
        paths.cache / "sources" / SOURCE_ID / ".used",
        paths.cache / "renders" / "render-restore" / ".used",
    ):
        marker.unlink()
    settings.set_restore(
        (RestoreEntry(source_id=SOURCE_ID, version_key="render-restore", position=0),)
    )

    outcome = service.restore_tracks([SOURCE_ID])

    assert outcome.skipped == 0
    assert [entry.track.source_id for entry in outcome.restored] == [SOURCE_ID]
    assert outcome.restored[0].version_key == "render-restore"
    assert outcome.restored[0].track.source.origin == "/music/gone.wav"
    assert outcome.restored[0].track.source.origin_kind is OriginKind.FILE
    assert [track.source_id for track in service.snapshot().tracks] == [SOURCE_ID]
    assert service.jobs() == ()
    assert settings.recent_files() == ()
    assert store.is_live(SOURCE_ID) is True
    assert (paths.cache / "sources" / SOURCE_ID / ".used").is_file()
    assert (paths.cache / "renders" / "render-restore" / ".used").is_file()


def test_a_partial_restore_keeps_only_the_opened_tracks_in_rail_order(
    tmp_path: Path,
) -> None:
    service, settings, store, _paths = _service(tmp_path)
    _commit_source(store, "src-a", title="A")
    _commit_source(store, "src-c", title="C")
    _commit_source(store, "src-unselected", title="Unselected")
    settings.set_restore(
        (
            RestoreEntry(source_id="src-a", position=0),
            RestoreEntry(source_id="src-missing", position=1),
            RestoreEntry(source_id="src-c", position=2),
            RestoreEntry(source_id="src-unselected", position=3),
        )
    )

    outcome = service.restore_tracks({"src-c", "src-missing", "src-a"})

    assert outcome.skipped == 1
    assert [entry.track.source_id for entry in outcome.restored] == ["src-a", "src-c"]
    assert [track.source_id for track in service.snapshot().tracks] == ["src-a", "src-c"]
    assert settings.restore_entries() == (
        RestoreEntry(source_id="src-a", version_key="original", position=0),
        RestoreEntry(source_id="src-c", version_key="original", position=1),
    )


@pytest.mark.parametrize("case", ["missing", "other-source"])
def test_an_unresolved_version_restores_original_and_heals_the_record(
    tmp_path: Path, case: str
) -> None:
    service, settings, store, paths = _service(tmp_path)
    _commit_source(store, SOURCE_ID, title="Song")
    if case == "other-source":
        _commit_source(store, "src-other", title="Other")
        _commit_render_set(store, "src-other", render_key="render-other")
        version_key = "render-other"
        (service.paths.cache / "renders" / version_key / ".used").unlink()
    else:
        version_key = "render-missing"
    settings.set_restore((RestoreEntry(source_id=SOURCE_ID, version_key=version_key, position=0),))

    outcome = service.restore_tracks([SOURCE_ID])

    assert outcome.restored[0].version_key == "original"
    healed = (RestoreEntry(source_id=SOURCE_ID, version_key="original", position=0),)
    assert settings.restore_entries() == healed
    assert SettingsStore(paths).restore_entries() == healed
    assert not (service.paths.cache / "renders" / version_key / ".used").exists()


def test_clear_restore_removes_only_the_record(tmp_path: Path) -> None:
    service, settings, store, _paths = _service(tmp_path)
    _commit_source(store, SOURCE_ID)
    _adopt(service, SOURCE_ID)
    settings.set_restore((RestoreEntry(source_id=SOURCE_ID),))

    service.clear_restore()

    assert settings.restore_entries() == ()
    assert [entry.source_id for entry in settings.recent_files()] == [SOURCE_ID]
    assert store.find_source(SOURCE_ID) is not None


def test_clear_cache_prunes_the_record_to_the_sources_that_survived(tmp_path: Path) -> None:
    service, settings, store, paths = _service(tmp_path)
    _commit_source(store, "src-live", title="Live")
    _commit_source(store, "src-deleted", title="Deleted")
    _adopt(service, "src-live")
    settings.set_restore(
        (
            RestoreEntry(source_id="src-live", version_key="render-live", position=0),
            RestoreEntry(source_id="src-deleted", position=1),
        )
    )

    report = service.clear_cache()

    assert "src-deleted" in report.sources_removed
    assert store.find_source("src-live") is not None
    assert store.find_source("src-deleted") is None
    assert not (paths.cache / "sources" / "src-deleted").exists()
    assert settings.restore_entries() == (
        RestoreEntry(source_id="src-live", version_key="render-live", position=0),
    )
    offer = service.restore_offer()
    assert [entry.source_id for entry in offer.entries] == ["src-live"]
    assert offer.pruned == 0


def test_restore_count_and_entries_are_recorded_values_without_a_scan(tmp_path: Path) -> None:
    service, settings, _store, paths = _service(tmp_path)
    settings.set_restore((RestoreEntry(source_id="src-missing", position=0),))
    shutil.rmtree(paths.cache)

    assert service.restore_count() == 1
    assert service.restore_entries() == (RestoreEntry(source_id="src-missing", position=0),)
