"""Sources are rebuilt from their committed manifest, not from the current path."""

from __future__ import annotations

import hashlib
import logging
from collections.abc import Mapping
from pathlib import Path

import pytest

from stemforge.artifacts import ArtifactStore, SourceArtifact
from stemforge.domain.cancellation import CancelToken
from stemforge.domain.models import JobKind, OriginKind, Source, SourceMetadata, Track
from stemforge.engines.media import MediaInfo
from stemforge.engines.youtube import parse_youtube_url
from stemforge.jobs.job import JobContext
from stemforge.pipeline import import_job, youtube_job
from stemforge.pipeline.source_manifest import source_from_artifact, source_manifest
from stemforge.platform.paths import AppPaths

pytestmark = pytest.mark.unit


@pytest.fixture
def store(tmp_path: Path) -> ArtifactStore:
    return ArtifactStore(AppPaths.for_home(tmp_path / "home").ensure())


def _file(name: str, role: str, data: bytes) -> dict[str, object]:
    return {
        "path": name,
        "role": role,
        "size": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
    }


def _commit(
    store: ArtifactStore,
    source_id: str,
    manifest: Mapping[str, object],
    files: Mapping[str, bytes],
) -> SourceArtifact:
    staging = store.stage(f"source-{source_id}")
    for name, data in files.items():
        (staging / name).write_bytes(data)
    return store.commit_source(staging, source_id, dict(manifest))


def test_a_local_manifest_reconstructs_its_recorded_source(store: ArtifactStore) -> None:
    native = b"native bytes"
    canonical = b"canonical bytes"
    preview = b"preview bytes"
    cover = b"cover bytes"
    files = {
        "native.flac": native,
        "canonical.wav": canonical,
        "original.mp3": preview,
        "cover.jpg": cover,
    }
    manifest = source_manifest(
        source_id="src-local",
        origin="/music/song.flac",
        origin_kind=OriginKind.FILE,
        content_hash="a" * 64,
        gain_db=-2.5,
        downmixed=True,
        metadata={
            "title": "Song",
            "artist": "Artist",
            "album": "Album",
            "duration_s": 12.5,
            "sample_rate": 44_100,
            "channels": 2,
        },
        files=[
            _file("native.flac", "native", native),
            _file("canonical.wav", "canonical", canonical),
            _file("original.mp3", "preview", preview),
            _file("cover.jpg", "cover", cover),
        ],
    )
    artifact = _commit(store, "src-local", manifest, files)

    source = source_from_artifact(
        artifact,
        fallback_origin="/elsewhere/moved.flac",
        fallback_title="Fallback title",
    )

    assert source.source_id == "src-local"
    assert source.origin == "/music/song.flac"
    assert source.origin_kind is OriginKind.FILE
    assert source.metadata == SourceMetadata(
        title="Song",
        artist="Artist",
        album="Album",
        duration_s=12.5,
        sample_rate=44_100,
        channels=2,
    )
    assert source.downmixed is True
    assert source.gain_db == -2.5
    assert source.native_path == artifact.path_for("native")
    assert source.canonical_path == artifact.path_for("canonical")
    assert source.preview_path == artifact.path_for("preview")
    assert source.cover_path == artifact.path_for("cover")
    assert source.content_hash == "a" * 64
    assert source.created_at == artifact.created_at


def test_a_youtube_manifest_reconstructs_its_recorded_source_without_a_cover(
    store: ArtifactStore,
) -> None:
    native = b"downloaded webm"
    canonical = b"canonical bytes"
    preview = b"preview bytes"
    cover = b"unexpected cover"
    files = {
        "native.webm": native,
        "canonical.wav": canonical,
        "original.mp3": preview,
        "cover.jpg": cover,
    }
    origin = "https://www.youtube.com/watch?v=dQw4w9WgXcQ"
    manifest = source_manifest(
        source_id="yt-dQw4w9WgXcQ",
        origin=origin,
        origin_kind=OriginKind.YOUTUBE,
        content_hash="b" * 64,
        gain_db=0.5,
        downmixed=False,
        metadata={
            "title": "Video",
            "artist": "Uploader",
            "duration_s": 30.0,
            "sample_rate": 48_000,
            "channels": 2,
        },
        files=[
            _file("native.webm", "native", native),
            _file("canonical.wav", "canonical", canonical),
            _file("original.mp3", "preview", preview),
            _file("cover.jpg", "cover", cover),
        ],
        extra={"video_id": "dQw4w9WgXcQ"},
    )
    artifact = _commit(store, "yt-dQw4w9WgXcQ", manifest, files)

    source = source_from_artifact(
        artifact,
        fallback_origin="https://fallback.invalid/video",
        fallback_title="Fallback title",
    )

    assert source.origin == origin
    assert source.origin_kind is OriginKind.YOUTUBE
    assert source.metadata.title == "Video"
    assert source.metadata.artist == "Uploader"
    assert source.metadata.duration_s == 30.0
    assert source.content_hash == "b" * 64
    assert source.cover_path is None


def test_a_manifest_without_optional_fields_uses_the_caller_fallbacks(
    store: ArtifactStore,
) -> None:
    canonical = b"canonical bytes"
    files = {"canonical.wav": canonical}
    manifest = {
        "schema_version": 1,
        "kind": "source",
        "source_id": "yt-optional",
        "metadata": {"artist": "Artist"},
        "files": [_file("canonical.wav", "canonical", canonical)],
    }
    artifact = _commit(store, "yt-optional", manifest, files)
    fallback_origin = "https://www.youtube.com/watch?v=optional"

    source = source_from_artifact(
        artifact,
        fallback_origin=fallback_origin,
        fallback_title="YouTube optional",
    )

    assert source.metadata.title == "YouTube optional"
    assert source.origin == fallback_origin
    assert source.origin_kind is OriginKind.YOUTUBE
    assert source.content_hash is None
    assert source.downmixed is False
    assert source.gain_db == 0.0
    assert source.cover_path is None


def test_a_manifest_without_an_origin_kind_infers_a_file_from_the_fallback_path(
    store: ArtifactStore,
) -> None:
    canonical = b"canonical bytes"
    files = {"canonical.wav": canonical}
    manifest = {
        "schema_version": 1,
        "kind": "source",
        "source_id": "src-optional",
        "metadata": {"title": "Song"},
        "files": [_file("canonical.wav", "canonical", canonical)],
    }
    artifact = _commit(store, "src-optional", manifest, files)

    source = source_from_artifact(artifact, fallback_origin="/music/song.wav")

    assert source.origin == "/music/song.wav"
    assert source.origin_kind is OriginKind.FILE


def test_a_recorded_origin_wins_over_the_current_path(store: ArtifactStore) -> None:
    canonical = b"canonical bytes"
    files = {"canonical.wav": canonical}
    manifest = {
        "schema_version": 1,
        "kind": "source",
        "source_id": "src-moved",
        "origin": "/music/original/song.wav",
        "origin_kind": "file",
        "metadata": {"title": "Song"},
        "files": [_file("canonical.wav", "canonical", canonical)],
    }
    artifact = _commit(store, "src-moved", manifest, files)

    source = source_from_artifact(artifact, fallback_origin="/home/listener/new/song.wav")

    assert source.origin == "/music/original/song.wav"


def _context(kind: JobKind) -> JobContext:
    return JobContext(
        job_id="source-reconstruction-job",
        kind=kind,
        cancel=CancelToken(),
        log=logging.getLogger("test.source-reconstruction"),
        update=lambda *args, **kwargs: None,
    )


def _finalize(source: Source) -> Track:
    return Track(track_id="track-1", source=source, title=source.title)


class _ProbeOnlyMedia:
    def probe(self, path: Path) -> MediaInfo:
        return MediaInfo(
            codec="pcm_s16le",
            sample_rate=44_100,
            channels=2,
            duration_s=1.0,
            format="wav",
            tags={},
        )


def test_local_import_rebuilds_a_cached_source_through_the_shared_helper(
    store: ArtifactStore, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    content = b"local audio bytes"
    source_path = tmp_path / "song.wav"
    source_path.write_bytes(content)
    source_id = hashlib.blake2b(content, digest_size=32).hexdigest()
    canonical = b"canonical bytes"
    manifest = source_manifest(
        source_id=source_id,
        origin="/recorded/song.wav",
        origin_kind=OriginKind.FILE,
        content_hash=source_id,
        gain_db=0.0,
        downmixed=False,
        metadata={"title": "Recorded title"},
        files=[_file("canonical.wav", "canonical", canonical)],
    )
    artifact = _commit(store, source_id, manifest, {"canonical.wav": canonical})
    calls: list[SourceArtifact] = []
    real = import_job.source_from_artifact

    def spy(target: SourceArtifact, **kwargs: object) -> Source:
        calls.append(target)
        return real(target, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(import_job, "source_from_artifact", spy)

    result = import_job.run_local_import(
        _context(JobKind.IMPORT_LOCAL),
        source_path,
        artifacts=store,
        media=_ProbeOnlyMedia(),  # type: ignore[arg-type]
        finalize=_finalize,
    )

    assert result.cached is True
    assert calls == [artifact]
    assert result.source.origin == "/recorded/song.wav"
    assert result.source.metadata.title == "Recorded title"


class _NoNetwork:
    def resolve(self, *args: object, **kwargs: object) -> None:
        raise AssertionError("a cached Source must not resolve over the network")


def test_youtube_import_rebuilds_a_cached_source_through_the_shared_helper(
    store: ArtifactStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    video = parse_youtube_url("https://www.youtube.com/watch?v=dQw4w9WgXcQ")
    native = b"downloaded webm"
    canonical = b"canonical bytes"
    preview = b"preview bytes"
    origin = video.canonical_url
    manifest = source_manifest(
        source_id=video.source_id,
        origin=origin,
        origin_kind=OriginKind.YOUTUBE,
        content_hash="b" * 64,
        gain_db=0.5,
        downmixed=False,
        metadata={"title": "Video"},
        files=[
            _file("native.webm", "native", native),
            _file("canonical.wav", "canonical", canonical),
            _file("original.mp3", "preview", preview),
        ],
        extra={"video_id": video.video_id},
    )
    artifact = _commit(
        store,
        video.source_id,
        manifest,
        {"native.webm": native, "canonical.wav": canonical, "original.mp3": preview},
    )
    calls: list[SourceArtifact] = []
    real = youtube_job.source_from_artifact

    def spy(target: SourceArtifact, **kwargs: object) -> Source:
        calls.append(target)
        return real(target, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(youtube_job, "source_from_artifact", spy)

    result = youtube_job.run_youtube_import(
        _context(JobKind.IMPORT_YOUTUBE),
        video,
        artifacts=store,
        media=object(),  # type: ignore[arg-type]
        youtube=_NoNetwork(),  # type: ignore[arg-type]
        finalize=_finalize,
        sleep=lambda seconds: None,
    )

    assert result.cached is True
    assert calls == [artifact]
    assert result.source.origin == origin
    assert result.source.origin_kind is OriginKind.YOUTUBE
