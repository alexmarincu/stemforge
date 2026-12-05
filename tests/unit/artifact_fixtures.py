"""Artifact-store fixtures shared by the unit suites that need real manifests."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping

from stemforge.artifacts import ArtifactStore, SourceArtifact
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


def commit_source(store: ArtifactStore, source_id: str) -> SourceArtifact:
    """Commit one source with a canonical WAV, a preview, and its Waveform."""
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
            "metadata": {"title": "Song", "artist": "Artist"},
            "files": [
                file_entry("canonical.wav", "canonical", canonical),
                file_entry("original_preview.mp3", "preview", preview),
                file_entry("original_waveform.json", waveform_role("original"), waveform),
            ],
        },
    )
