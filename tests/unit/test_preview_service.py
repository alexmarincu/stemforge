"""The playback poll resolves one preview target instead of every Output row."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest
from tests.unit.artifact_fixtures import commit_source as _commit_source
from tests.unit.artifact_fixtures import file_entry as _entry

from stemforge.application.collaborators.preview import PreviewService
from stemforge.application.identity import separation_key
from stemforge.application.state import WorkspaceState
from stemforge.artifacts import ArtifactStore
from stemforge.domain.models import OriginKind, Source, SourceMetadata, Track
from stemforge.platform.paths import AppPaths

pytestmark = pytest.mark.unit

SOURCE_ID = "source-preview-availability"
TRACK_ID = "track-preview-availability"
RENDER_KEY = "render-original-p3"


def _service(tmp_path: Path) -> tuple[PreviewService, Track, ArtifactStore]:
    paths = AppPaths.for_home(tmp_path / "home").ensure()
    store = ArtifactStore(paths)
    artifact = _commit_source(store, SOURCE_ID)
    preview = artifact.path_for("preview")
    assert preview is not None
    workspace = WorkspaceState()
    track = Track(
        track_id=TRACK_ID,
        source=Source(
            source_id=SOURCE_ID,
            origin="/music/song.wav",
            origin_kind=OriginKind.FILE,
            metadata=SourceMetadata(title="Song", duration_s=180.0),
            preview_path=preview,
        ),
        title="Song",
    )
    workspace.add_track(track)
    return PreviewService(store, workspace), track, store


def test_the_original_preview_is_available_until_its_file_disappears(tmp_path: Path) -> None:
    service, track, _store = _service(tmp_path)
    assert service.preview_available(track.track_id, "original") is True

    path = track.source.preview_path
    assert path is not None
    path.unlink()

    assert service.preview_available(track.track_id, "original") is False
    assert service.preview_available("missing-track", "original") is False


def test_a_master_render_answers_its_primary_and_member_keys(tmp_path: Path) -> None:
    service, track, store = _service(tmp_path)
    staging = store.stage("job-render")
    preview = b"render-preview"
    (staging / "original_preview.mp3").write_bytes(preview)
    artifact = store.commit_render(
        staging,
        RENDER_KEY,
        {
            "schema_version": 1,
            "kind": "render",
            "render_key": RENDER_KEY,
            "source_id": SOURCE_ID,
            "scope": "original",
            "semitones": 3,
            "created_at": datetime.now(UTC).isoformat(),
            "files": [_entry("original_preview.mp3", "original_preview", preview)],
        },
    )

    assert service.preview_available(track.track_id, RENDER_KEY) is True
    assert service.preview_available(track.track_id, f"render:{RENDER_KEY}:original") is True
    assert service.preview_available(track.track_id, f"render:{RENDER_KEY}:drums") is False

    path = artifact.path_for("original_preview")
    assert path is not None
    path.unlink()

    assert service.preview_available(track.track_id, RENDER_KEY) is False
    assert service.preview_available(track.track_id, f"render:{RENDER_KEY}:original") is False


def test_a_stems_render_answers_only_its_recorded_members(tmp_path: Path) -> None:
    service, track, store = _service(tmp_path)
    staging = store.stage("job-render-stems")
    instrumental = b"instrumental-preview"
    vocals = b"vocals-preview"
    (staging / "instrumental_preview.mp3").write_bytes(instrumental)
    (staging / "vocals_preview.mp3").write_bytes(vocals)
    store.commit_render(
        staging,
        "render-stems-p3",
        {
            "schema_version": 1,
            "kind": "render",
            "render_key": "render-stems-p3",
            "source_id": SOURCE_ID,
            "scope": "stems",
            "semitones": 3,
            "created_at": datetime.now(UTC).isoformat(),
            "files": [
                _entry("instrumental_preview.mp3", "instrumental_preview", instrumental),
                _entry("vocals_preview.mp3", "vocals_preview", vocals),
            ],
        },
    )

    assert service.preview_available(track.track_id, "render-stems-p3") is True
    assert service.preview_available(track.track_id, "render:render-stems-p3:vocals") is True
    assert service.preview_available(track.track_id, "render:render-stems-p3:original") is False
    assert service.preview_available(track.track_id, "render:render-stems-p3:drums") is False


def test_a_render_without_a_valid_semitone_is_not_offered(tmp_path: Path) -> None:
    """Availability agrees with render_views, which drops an invalid semitone."""
    service, track, store = _service(tmp_path)
    staging = store.stage("job-invalid-render")
    preview = b"render-preview"
    (staging / "original_preview.mp3").write_bytes(preview)
    store.commit_render(
        staging,
        "render-original-invalid",
        {
            "schema_version": 1,
            "kind": "render",
            "render_key": "render-original-invalid",
            "source_id": SOURCE_ID,
            "scope": "original",
            "semitones": 0,
            "created_at": datetime.now(UTC).isoformat(),
            "files": [_entry("original_preview.mp3", "original_preview", preview)],
        },
    )

    assert service.preview_available(track.track_id, "render-original-invalid") is False
    assert (
        service.preview_available(track.track_id, "render:render-original-invalid:original")
        is False
    )


def test_a_separation_member_answers_only_its_current_set(tmp_path: Path) -> None:
    service, track, store = _service(tmp_path)
    staging = store.stage("job-stems")
    vocals = b"vocals-preview"
    (staging / "vocals_preview.mp3").write_bytes(vocals)
    artifact = store.commit_separation(
        staging,
        SOURCE_ID,
        {
            "schema_version": 1,
            "kind": "separation",
            "source_id": SOURCE_ID,
            "files": [_entry("vocals_preview.mp3", "vocals_preview", vocals)],
        },
    )
    set_key = separation_key(artifact)

    assert service.preview_available(track.track_id, f"{set_key}:vocals") is True
    assert service.preview_available(track.track_id, f"{set_key}:drums") is False
    assert service.preview_available(track.track_id, "sep-other:vocals") is False
    assert service.preview_available(track.track_id, "not-a-known-key") is False


def test_a_six_stem_separation_member_answers_guitar_and_piano(tmp_path: Path) -> None:
    service, track, store = _service(tmp_path)
    staging = store.stage("job-stems-six")
    files = []
    for role in ("guitar", "piano"):
        data = f"{role}-preview".encode()
        (staging / f"{role}_preview.mp3").write_bytes(data)
        files.append(_entry(f"{role}_preview.mp3", f"{role}_preview", data))
    artifact = store.commit_separation(
        staging,
        SOURCE_ID,
        {
            "schema_version": 1,
            "kind": "separation",
            "source_id": SOURCE_ID,
            "stems": ["vocals", "drums", "bass", "other", "guitar", "piano"],
            "files": files,
        },
    )
    set_key = separation_key(artifact)

    assert service.preview_available(track.track_id, f"{set_key}:guitar") is True
    assert service.preview_available(track.track_id, f"{set_key}:piano") is True
    assert service.preview_available(track.track_id, f"{set_key}:drums") is False
    assert service.preview_available(track.track_id, f"{set_key}:banjo") is False


def test_a_six_stem_render_member_answers_guitar_and_piano(tmp_path: Path) -> None:
    service, track, store = _service(tmp_path)
    staging = store.stage("job-render-six")
    guitar = b"guitar-preview"
    (staging / "guitar_preview.mp3").write_bytes(guitar)
    render_key = "render-stems-six"
    store.commit_render(
        staging,
        render_key,
        {
            "schema_version": 1,
            "kind": "render",
            "render_key": render_key,
            "source_id": SOURCE_ID,
            "scope": "stems",
            "semitones": 3,
            "created_at": datetime.now(UTC).isoformat(),
            "inputs": [
                {
                    "role": role,
                    "artifact": f"stems/{role}.wav",
                    "sha256": "0" * 64,
                }
                for role in ("vocals", "drums", "bass", "other", "guitar", "piano")
            ],
            "files": [_entry("guitar_preview.mp3", "guitar_preview", guitar)],
        },
    )

    assert service.preview_available(track.track_id, f"render:{render_key}:guitar") is True
    assert service.preview_available(track.track_id, f"render:{render_key}:piano") is False
    assert service.preview_available(track.track_id, f"render:{render_key}:banjo") is False
