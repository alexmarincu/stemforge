"""The single writer for ``source.json`` (ADR 0004) and the Source it rebuilds.

Local and YouTube imports share every field except the origin-specific record,
so the schema version, kind, timestamps, app version, and the Source
reconstruction live here.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Final

from stemforge import __version__
from stemforge.artifacts import SCHEMA_VERSION, SourceArtifact
from stemforge.domain.models import OriginKind, Source, SourceMetadata
from stemforge.pipeline.manifest_values import (
    integer_or_none,
    metadata_mapping,
    number_or_none,
    text_or_empty,
)

__all__ = ["source_from_artifact", "source_manifest"]

SOURCE_KIND: Final = "source"


def source_manifest(
    *,
    source_id: str,
    origin: str,
    origin_kind: OriginKind,
    content_hash: str,
    gain_db: float,
    downmixed: bool,
    metadata: Mapping[str, object],
    files: Sequence[Mapping[str, object]],
    extra: Mapping[str, object] | None = None,
) -> dict[str, object]:
    """Build one schema-versioned source manifest.

    ``extra`` carries only the origin-specific fields (YouTube's video id,
    extractor record, and native hash); it cannot override the shared keys.
    """
    payload: dict[str, object] = {
        "schema_version": SCHEMA_VERSION,
        "kind": SOURCE_KIND,
        "source_id": source_id,
        "created_at": datetime.now(UTC).isoformat(),
        "origin": origin,
        "origin_kind": origin_kind.value,
        "content_hash": content_hash,
        "app_version": __version__,
        "gain_db": gain_db,
        "downmixed": downmixed,
        "metadata": dict(metadata),
        "files": [dict(entry) for entry in files],
    }
    if extra:
        reserved = payload.keys() & extra.keys()
        if reserved:
            raise ValueError(f"extra fields collide with the source manifest: {sorted(reserved)}")
        payload.update(extra)
    return payload


def source_from_artifact(
    artifact: SourceArtifact,
    *,
    fallback_origin: str = "",
    fallback_title: str = "",
) -> Source:
    """Rebuild the Source one committed manifest records.

    The manifest is the authority for the origin, kind, metadata, downmix flag,
    and content hash, so a moved local file or a reopened YouTube Source keeps
    the facts the import recorded. Callers supply the fallbacks a manifest may
    omit. A YouTube Source never carries a cover.
    """
    record = metadata_mapping(artifact.manifest)
    origin = text_or_empty(artifact.manifest.get("origin")) or fallback_origin
    origin_kind = _origin_kind(artifact.manifest, origin)
    content_hash = artifact.manifest.get("content_hash")
    return Source(
        source_id=artifact.source_id,
        origin=origin,
        origin_kind=origin_kind,
        metadata=SourceMetadata(
            title=text_or_empty(record.get("title")) or fallback_title,
            artist=text_or_empty(record.get("artist")),
            album=text_or_empty(record.get("album")),
            duration_s=number_or_none(record.get("duration_s")),
            sample_rate=integer_or_none(record.get("sample_rate")),
            channels=integer_or_none(record.get("channels")),
        ),
        downmixed=artifact.manifest.get("downmixed") is True,
        gain_db=artifact.gain_db,
        native_path=artifact.path_for("native"),
        canonical_path=artifact.path_for("canonical"),
        preview_path=artifact.path_for("preview"),
        cover_path=None if origin_kind is OriginKind.YOUTUBE else artifact.path_for("cover"),
        content_hash=content_hash if isinstance(content_hash, str) and content_hash else None,
        created_at=artifact.created_at,
    )


def _origin_kind(manifest: Mapping[str, object], origin: str) -> OriginKind:
    raw = manifest.get("origin_kind")
    if isinstance(raw, str):
        try:
            return OriginKind(raw)
        except ValueError:
            pass
    return OriginKind.YOUTUBE if origin.startswith(("http://", "https://")) else OriginKind.FILE
