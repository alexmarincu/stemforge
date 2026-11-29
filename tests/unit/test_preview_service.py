"""The playback poll resolves one preview target instead of every Output row."""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path

import pytest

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


def _entry(name: str, role: str, data: bytes) -> Mapping[str, object]:
    return {
        "path": name,
        "role": role,
        "size": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
    }


def _commit_source(store: ArtifactStore) -> tuple[Path, Path]:
    staging = store.stage("job-source")
    canonical = b"canonical-audio"
    preview = b"original-preview"
    (staging / "canonical.wav").write_bytes(canonical)
    (staging / "original_preview.mp3").write_bytes(preview)
    artifact = store.commit_source(
        staging,
        SOURCE_ID,
        {
            "schema_version": 1,
            "kind": "source",
            "source_id": SOURCE_ID,
            "metadata": {"title": "Song"},
            "files": [
                _entry("canonical.wav", "canonical", canonical),
                _entry("original_preview.mp3", "preview", preview),
            ],
        },
    )
    canonical_path = artifact.path_for("canonical")
    preview_path = artifact.path_for("preview")
    assert canonical_path is not None
    assert preview_path is not None
    return canonical_path, preview_path


def _service(tmp_path: Path) -> tuple[PreviewService, Track, ArtifactStore]:
    paths = AppPaths.for_home(tmp_path / "home").ensure()
    store = ArtifactStore(paths)
    _canonical, preview = _commit_source(store)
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
