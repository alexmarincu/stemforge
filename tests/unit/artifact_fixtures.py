"""Artifact-store fixtures shared by the unit suites that need real manifests."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping

from stemforge.artifacts import ArtifactStore, RenderArtifact, SourceArtifact
from stemforge.domain.waveform import (
    WAVEFORM_BUCKET_COUNT,
    Waveform,
    waveform_document,
    waveform_role,
)


def file_entry(name: str, role: str, data: bytes) -> Mapping[str, object]:
    """One manifest file entry with its size and digest."""
    return {
        "path": name,
        "role": role,
        "size": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
    }


def commit_source(
    store: ArtifactStore,
    source_id: str,
    *,
    title: str = "Song",
    artist: str = "Artist",
    origin: str = "/music/song.wav",
    origin_kind: str = "file",
) -> SourceArtifact:
    """Commit one source with a canonical WAV, a preview, and its Waveform.

    The origin fields let Restore tests read the title and kind the manifest
    records; older callers keep the same defaults.
    """
    staging = store.stage(f"job-source-{source_id}")
    canonical = b"canonical-audio"
    preview = b"original-preview"
    (staging / "canonical.wav").write_bytes(canonical)
    (staging / "original_preview.mp3").write_bytes(preview)
    waveform = json.dumps(
        waveform_document(Waveform(duration_s=180.0, peaks=(0.25,) * WAVEFORM_BUCKET_COUNT))
    ).encode()
    (staging / "original_waveform.json").write_bytes(waveform)
    return store.commit_source(
        staging,
        source_id,
        {
            "schema_version": 1,
            "kind": "source",
            "source_id": source_id,
            "origin": origin,
            "origin_kind": origin_kind,
            "content_hash": source_id,
            "metadata": {"title": title, "artist": artist},
            "files": [
                file_entry("canonical.wav", "canonical", canonical),
                file_entry("original_preview.mp3", "preview", preview),
                file_entry("original_waveform.json", waveform_role("original"), waveform),
            ],
        },
    )


def commit_render_set(
    store: ArtifactStore,
    source_id: str,
    *,
    render_key: str = "render-restore",
    preview: bool = False,
) -> RenderArtifact:
    """Commit one minimal original-scope Render set for another Source.

    ``preview`` adds the shifted master's preview so a restored Track can be
    played through its Render; the default keeps every #197 caller unchanged.
    """
    staging = store.stage(f"job-render-{render_key}")
    data = f"render-{render_key}".encode()
    (staging / "original.wav").write_bytes(data)
    files = [file_entry("original.wav", "original", data)]
    if preview:
        preview_data = f"render-{render_key}-preview".encode()
        (staging / "original_preview.mp3").write_bytes(preview_data)
        files.append(file_entry("original_preview.mp3", "original_preview", preview_data))
    return store.commit_render(
        staging,
        render_key,
        {
            "schema_version": 2,
            "kind": "render",
            "render_key": render_key,
            "source_id": source_id,
            "scope": "original",
            "semitones": 3,
            "files": files,
        },
    )
