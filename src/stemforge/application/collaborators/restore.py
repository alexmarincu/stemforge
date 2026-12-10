"""The Restore feature: the persisted record's projection and the cache-only reopen."""

from __future__ import annotations

from collections.abc import Collection

from stemforge.application.adoption import adopt_source
from stemforge.application.outputs import ORIGINAL_VERSION_KEY
from stemforge.application.state import WorkspaceState
from stemforge.application.views import (
    RestoreCandidateView,
    RestoredTrackView,
    RestoreOfferView,
    RestoreOutcome,
)
from stemforge.artifacts import ArtifactStore
from stemforge.domain.models import Source, Track
from stemforge.pipeline.source_manifest import source_from_artifact
from stemforge.settings import RestoreEntry, SettingsStore


class RestoreService:
    """Projects the Workspace into the Restore record and reopens its Tracks.

    The record is never a live cache reference: it is only the ordered
    ``(source_id, version_key)`` projection of the current Workspace, rewritten
    as a whole whenever the Workspace or a selected version changes.
    """

    def __init__(
        self,
        settings: SettingsStore,
        artifacts: ArtifactStore,
        workspace: WorkspaceState,
    ) -> None:
        self._settings = settings
        self._artifacts = artifacts
        self._workspace = workspace
        self._versions: dict[str, str] = {}

    def entries(self) -> tuple[RestoreEntry, ...]:
        return self._settings.restore_entries()

    def count(self) -> int:
        return self._settings.restore_count()

    def clear(self) -> None:
        self._settings.clear_restore()

    def project(self) -> None:
        """Rewrite the whole record from the current Workspace, newest 50 kept."""
        tracks = self._workspace.snapshot().tracks
        self._settings.set_restore(
            tuple(
                RestoreEntry(
                    source_id=track.source_id,
                    version_key=self._versions.get(track.track_id, ORIGINAL_VERSION_KEY),
                    position=index,
                )
                for index, track in enumerate(tracks)
            )
        )

    def forget(self, track_id: str) -> None:
        self._versions.pop(track_id, None)
        self.project()

    def remember(self, track_id: str, version_key: str) -> None:
        """Store the key the Track can actually select, normalizing the rest to Original."""
        track = self._workspace.find(track_id)
        if track is None:
            return
        self._versions[track_id] = self._resolve_render(track.source_id, version_key)
        self.project()

    def offer(self) -> RestoreOfferView:
        """Validate each entry with ``find_source`` and prune the ones it cannot read.

        ``find_source`` reads committed metadata only. A cache root that is
        absent cannot distinguish "never created" from "deleted", so it is
        treated as unreadable and the record is left intact.
        """
        if not self._artifacts.root.is_dir() or not self._artifacts.sources_dir.is_dir():
            return RestoreOfferView(available=False)

        found: list[tuple[RestoreEntry, Source]] = []
        pruned = 0
        for entry in self._settings.restore_entries():
            artifact = self._artifacts.find_source(entry.source_id)
            if artifact is None:
                pruned += 1
                continue
            found.append((entry, source_from_artifact(artifact)))

        if pruned:
            self._settings.set_restore(tuple(entry for entry, _source in found))
        offered = tuple(
            RestoreCandidateView(
                source_id=entry.source_id,
                title=source.title or entry.source_id,
                origin_kind=source.origin_kind,
                version_key=entry.version_key,
                position=index,
            )
            for index, (entry, source) in enumerate(found)
        )
        return RestoreOfferView(available=True, entries=tuple(reversed(offered)), pruned=pruned)

    def restore(self, source_ids: Collection[str]) -> RestoreOutcome:
        """Adopt the selected Sources, resolving each recorded Render key first.

        An empty selection returns before any mutation, so confirming nothing
        cannot project an empty record. A Render key resolves only when its
        committed manifest names the same Source; otherwise the Track opens on
        Original and the projection writes the effective key.
        """
        selected = set(source_ids)
        if not selected:
            return RestoreOutcome()
        restored: list[RestoredTrackView] = []
        skipped = 0
        for entry in self._settings.restore_entries():
            if entry.source_id not in selected:
                continue
            artifact = self._artifacts.find_source(entry.source_id)
            if artifact is None:
                skipped += 1
                continue
            track = self._adopt(source_from_artifact(artifact))
            version_key = self._resolve_render(entry.source_id, entry.version_key)
            if version_key != ORIGINAL_VERSION_KEY:
                self._artifacts.touch_render(version_key)
            self._versions[track.track_id] = version_key
            restored.append(RestoredTrackView(track=track, version_key=version_key))
        self.project()
        return RestoreOutcome(restored=tuple(restored), skipped=skipped)

    def prune_after_clear(self) -> None:
        """Drop record entries whose Source the Clear cache pass deleted."""
        survivors = tuple(
            entry
            for entry in self._settings.restore_entries()
            if self._artifacts.find_source(entry.source_id) is not None
        )
        self._settings.set_restore(survivors)

    def _adopt(self, source: Source) -> Track:
        track, _created = adopt_source(self._workspace, self._artifacts, source)
        self._artifacts.touch_source(source.source_id)
        return track

    def _resolve_render(self, source_id: str, version_key: object) -> str:
        """Return the Render key only when its committed manifest names this Source."""
        key = _normalize_version(version_key)
        if key == ORIGINAL_VERSION_KEY:
            return key
        render = self._artifacts.find_render(key)
        if render is None or render.source_id != source_id:
            return ORIGINAL_VERSION_KEY
        return key


def _normalize_version(version_key: object) -> str:
    return version_key if isinstance(version_key, str) and version_key else ORIGINAL_VERSION_KEY
