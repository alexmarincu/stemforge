"""The Restore feature: the persisted record's projection and the cache-only reopen."""

from __future__ import annotations

from collections.abc import Collection
from uuid import uuid4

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
        """Delete only the record; Recent files and cached audio stay put."""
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
        """Record one Track's effective Output version and re-project the record."""
        track = self._workspace.find(track_id)
        if track is None:
            return
        self._versions[track_id] = self._normalize(track, version_key)
        self.project()

    def offer(self) -> RestoreOfferView:
        """Validate the record metadata-only and offer its survivors newest first.

        The check reads committed manifests through ``find_source`` only, so it
        must run after the startup sweep and cache-cap pass; the page computing
        it lazily at build time naturally satisfies that order. A missing cache
        root means the cache is unreadable rather than empty, so the record is
        left intact and the offer is unavailable.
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

        survivors = _renumber(tuple(entry for entry, _source in found))
        if pruned:
            self._settings.set_restore(survivors)
        offered = tuple(
            RestoreCandidateView(
                source_id=entry.source_id,
                title=source.title or entry.source_id,
                origin_kind=source.origin_kind,
                version_key=entry.version_key,
                position=entry.position,
            )
            for (_, source), entry in zip(found, survivors, strict=True)
        )
        return RestoreOfferView(available=True, entries=tuple(reversed(offered)), pruned=pruned)

    def restore(self, source_ids: Collection[str]) -> RestoreOutcome:
        """Reopen the selected recorded Tracks from committed manifests only."""
        selected = set(source_ids)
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
            version_key = self._resolve_version(entry)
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
        self._settings.set_restore(_renumber(survivors))

    def _adopt(self, source: Source) -> Track:
        with self._workspace.lock:
            existing = self._workspace.find_by_source(source.source_id)
            if existing is not None:
                track = existing
            else:
                track = Track(
                    track_id=uuid4().hex,
                    source=source,
                    title=source.title or source.source_id,
                )
                self._workspace.add_track(track)
                self._artifacts.retain(source.source_id)
        self._artifacts.touch_source(source.source_id)
        return track

    def _resolve_version(self, entry: RestoreEntry) -> str:
        if entry.version_key == ORIGINAL_VERSION_KEY:
            return ORIGINAL_VERSION_KEY
        render = self._artifacts.find_render(entry.version_key)
        if render is None or render.source_id != entry.source_id:
            return ORIGINAL_VERSION_KEY
        self._artifacts.touch_render(entry.version_key)
        return entry.version_key

    def _normalize(self, track: Track, version_key: object) -> str:
        """Keep only a key this Track can actually select as its version."""
        key = _normalize_version(version_key)
        if key == ORIGINAL_VERSION_KEY:
            return key
        render = self._artifacts.find_render(key)
        if render is None or render.source_id != track.source_id:
            return ORIGINAL_VERSION_KEY
        return key


def _renumber(entries: tuple[RestoreEntry, ...]) -> tuple[RestoreEntry, ...]:
    return tuple(
        RestoreEntry(
            source_id=entry.source_id,
            version_key=entry.version_key,
            position=index,
        )
        for index, entry in enumerate(entries)
    )


def _normalize_version(version_key: object) -> str:
    return version_key if isinstance(version_key, str) and version_key else ORIGINAL_VERSION_KEY
