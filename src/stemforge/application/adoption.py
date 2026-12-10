"""Adopt a committed Source into the session's Workspace."""

from __future__ import annotations

from uuid import uuid4

from stemforge.application.state import WorkspaceState
from stemforge.artifacts import ArtifactStore
from stemforge.domain.models import Source, Track


def adopt_source(
    workspace: WorkspaceState,
    artifacts: ArtifactStore,
    source: Source,
) -> tuple[Track, bool]:
    """Return the Source's Track, adding it and retaining its cache subtree when absent.

    The flag is true when this call added the Track. The caller owns the usage
    marker: a newly adopted subtree is retained here, while an existing one is
    left untouched.
    """
    with workspace.lock:
        existing = workspace.find_by_source(source.source_id)
        if existing is not None:
            return existing, False
        track = Track(
            track_id=uuid4().hex,
            source=source,
            title=source.title or source.source_id,
        )
        workspace.add_track(track)
        artifacts.retain(source.source_id)
    return track, True
