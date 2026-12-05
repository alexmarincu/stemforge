"""The playback-preview feature the UI calls through ``WorkspaceService``."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Final
from urllib.parse import quote

from stemforge.application.identity import separation_key
from stemforge.application.renders import RenderView, render_scope, render_semitones, render_views
from stemforge.application.state import WorkspaceState
from stemforge.application.views import PreviewTarget, WaveformView
from stemforge.artifacts import ArtifactStore, RenderArtifact
from stemforge.domain.display import ORIGINAL_LABEL_KEY, LabelRef, role_label_key
from stemforge.domain.models import RenderScope, Track
from stemforge.domain.roles import INSTRUMENTAL_ROLE, presentation_roles
from stemforge.domain.waveform import waveform_role
from stemforge.pipeline.waveform import read_waveform_sidecar

ORIGINAL_PREVIEW_KEY: Final = "original"
RENDER_MEMBER_PREFIX: Final = "render:"


def _render_primary_role(scope: RenderScope) -> str | None:
    """The preview role a version tab plays for a render set."""
    if scope is RenderScope.ORIGINAL:
        return "original_preview"
    if scope is RenderScope.STEMS:
        return "instrumental_preview"
    return None


def _render_member_role(
    scope: RenderScope,
    role: str,
    stem_roles: tuple[str, ...],
) -> str | None:
    """The preview role for one named member of a render set."""
    if scope is RenderScope.ORIGINAL:
        return "original_preview" if role == "original" else None
    if role != INSTRUMENTAL_ROLE and role not in stem_roles:
        return None
    return f"{role}_preview"


def _render_member_key(render_key: str, role: str) -> str:
    return f"{RENDER_MEMBER_PREFIX}{render_key}:{role}"


def _separation_member_key(set_key: str, stem: str) -> str:
    return f"{set_key}:{stem}"


def _offered_render_scope(artifact: RenderArtifact) -> RenderScope | None:
    """The scope when the render is valid enough for the UI to offer it.

    ``render_views`` drops a set whose scope or pair record is invalid, so a
    resolver that skips the pair check can answer for a target the UI never
    showed. Both checks live here so the offer and the availability answer agree.
    """
    if render_semitones(artifact) is None:
        return None
    return render_scope(artifact)


class PreviewService:
    """Owns cache-root URL confinement and every playable preview target."""

    def __init__(self, artifacts: ArtifactStore, workspace: WorkspaceState) -> None:
        self._artifacts = artifacts
        self._workspace = workspace

    def preview_available(self, track_id: str, key: str) -> bool:
        """Resolve one previously issued target key against the cache.

        Every accepted key form is produced by this class: ``original``, a bare
        render key, ``render:<key>:<role>``, or ``<set_key>:<stem>``. Resolving
        one key keeps the cost proportional to one manifest rather than every
        render set for the Track.
        """
        track = self._workspace.find(track_id)
        if track is None:
            return False
        return self._servable_relative(self._preview_path(track, key)) is not None

    def waveform(self, track: Track, key: str) -> WaveformView | None:
        """Resolve the Waveform for one issued preview key, or ``None``.

        Only the requested output's sidecar is read, so building the version
        tabs never parses every output. ``original`` is the Import output, a
        bare Render key is that set's primary output, and
        ``render:<key>:<role>`` is one named member; a Separation key resolves
        once its Job commits envelopes. A missing, malformed, wrong-schema,
        wrong-count, non-finite, or negative sidecar is a placeholder, never an
        error and never a reason to invalidate the set.
        """
        path = self._waveform_path(track, key)
        if path is None:
            return None
        waveform = read_waveform_sidecar(path)
        if waveform is None:
            return None
        return WaveformView(duration_s=waveform.duration_s, peaks=waveform.peaks)

    def preview_targets(self, track_id: str) -> tuple[PreviewTarget, ...]:
        """The playable previews for one Track, original first.

        Only files inside the cache root are exposed. A missing preview is simply
        absent, which lets the UI mark its row unavailable instead of requesting a
        URL that can only 404. Render sets follow in creation order, newest last;
        a stems set previews its shifted Instrumental because that is the one
        primary output the set always carries.
        """
        track = self._workspace.find(track_id)
        if track is None:
            return ()
        return self._preview_targets(track)

    def pitch_render_preview_target(
        self,
        track: Track,
        render_key: str,
        role: str,
    ) -> PreviewTarget | None:
        """The preview of one member of a Render set.

        A master set carries only its shifted master; a stems set carries every
        role its manifest recorded, from Vocals through Other. The key is stable
        and unique across versions so the single player can tell the rows apart.
        """
        view = next(
            (
                item
                for item in render_views(self._artifacts, track.source_id)
                if item.artifact.render_key == render_key
            ),
            None,
        )
        if view is None:
            return None
        return self.render_member_targets(view).get(role)

    def render_member_targets(self, view: RenderView) -> Mapping[str, PreviewTarget]:
        """Every playable member of one Render set, keyed by role.

        A master set carries only its shifted master; a stems set carries every
        output its own manifest recorded. A missing preview is simply absent, so
        the row can be marked unavailable rather than pointed at a URL that can
        only 404.
        """
        stem_roles = view.artifact.stem_roles
        roles = (
            ("original",) if view.scope is RenderScope.ORIGINAL else presentation_roles(stem_roles)
        )
        targets: dict[str, PreviewTarget] = {}
        for role in roles:
            file_role = _render_member_role(view.scope, role, stem_roles)
            if file_role is None:
                continue
            url = self._preview_url(view.artifact.path_for(file_role))
            if url is None:
                continue
            targets[role] = PreviewTarget(
                key=_render_member_key(view.artifact.render_key, role),
                url=url,
                gain_db=view.artifact.gain_db,
                label=LabelRef(
                    key=ORIGINAL_LABEL_KEY if role == "original" else role_label_key(role)
                ),
            )
        return targets

    def pitch_preview_target(self, track: Track, render_key: str) -> PreviewTarget | None:
        return next(
            (target for target in self._preview_targets(track) if target.key == render_key),
            None,
        )

    def separation_preview_target(
        self,
        track: Track,
        set_key: str,
        stem: str,
    ) -> PreviewTarget | None:
        """The playable preview of one stem in one Separation set.

        ``stem`` is a Demucs role or ``instrumental``. A missing set, an unknown
        role, or a cleared preview returns ``None`` so the row can be marked
        unavailable instead of pointing at a URL that can only 404.
        """
        artifact = self._artifacts.find_separation(track.source_id)
        if artifact is None or separation_key(artifact) != set_key:
            return None
        if stem not in presentation_roles(artifact.stem_roles):
            return None
        path = artifact.path_for(f"{stem}_preview")
        url = self._preview_url(path)
        if url is None:
            return None
        return PreviewTarget(
            key=_separation_member_key(set_key, stem),
            url=url,
            gain_db=artifact.gain_db,
            label=LabelRef(key=role_label_key(stem)),
        )

    def _preview_targets(self, track: Track) -> tuple[PreviewTarget, ...]:
        targets: list[PreviewTarget] = []
        source_url = self._preview_url(track.source.preview_path)
        if source_url is not None:
            targets.append(
                PreviewTarget(
                    key=ORIGINAL_PREVIEW_KEY,
                    url=source_url,
                    gain_db=track.gain_db,
                    label=LabelRef(key=ORIGINAL_LABEL_KEY),
                )
            )
        for view in render_views(self._artifacts, track.source_id):
            url = self._render_preview_url(view)
            if url is None:
                continue
            targets.append(
                PreviewTarget(
                    key=view.artifact.render_key,
                    url=url,
                    gain_db=view.artifact.gain_db,
                    label=view.label,
                )
            )
        return tuple(targets)

    def _render_preview_url(self, view: RenderView) -> str | None:
        role = _render_primary_role(view.scope)
        if role is None:
            return None
        return self._preview_url(view.artifact.path_for(role))

    def _waveform_path(self, track: Track, key: str) -> Path | None:
        """The sidecar for one output key, before parsing it.

        The dispatch mirrors ``_preview_path`` so the same key forms keep
        resolving their own output's envelope.
        """
        if key == ORIGINAL_PREVIEW_KEY:
            artifact = self._artifacts.find_source(track.source_id)
            if artifact is None:
                return None
            return artifact.path_for(waveform_role(ORIGINAL_PREVIEW_KEY))
        if key.startswith(RENDER_MEMBER_PREFIX):
            return self._render_member_waveform_path(track, key)
        if ":" in key:
            return self._separation_member_waveform_path(track, key)
        return self._render_primary_waveform_path(track, key)

    def _render_primary_waveform_path(self, track: Track, render_key: str) -> Path | None:
        """The envelope of the one primary output a Render set plays."""
        artifact = self._artifacts.find_render(render_key)
        if artifact is None or artifact.source_id != track.source_id:
            return None
        scope = _offered_render_scope(artifact)
        if scope is None:
            return None
        role = _render_primary_role(scope)
        if role is None:
            return None
        return artifact.path_for(waveform_role(role.removesuffix("_preview")))

    def _render_member_waveform_path(self, track: Track, key: str) -> Path | None:
        """The envelope of one named member of a Render set."""
        render_key, _, role = key.removeprefix(RENDER_MEMBER_PREFIX).rpartition(":")
        if not render_key or not role:
            return None
        artifact = self._artifacts.find_render(render_key)
        if artifact is None or artifact.source_id != track.source_id:
            return None
        scope = _offered_render_scope(artifact)
        if scope is None:
            return None
        file_role = _render_member_role(scope, role, artifact.stem_roles)
        if file_role is None:
            return None
        return artifact.path_for(waveform_role(file_role.removesuffix("_preview")))

    def _separation_member_waveform_path(self, track: Track, key: str) -> Path | None:
        """The sidecar for one ``<set_key>:<stem>`` row, never a sibling's."""
        set_key, _, stem = key.rpartition(":")
        if not set_key:
            return None
        artifact = self._artifacts.find_separation(track.source_id)
        if artifact is None or separation_key(artifact) != set_key:
            return None
        if stem not in presentation_roles(artifact.stem_roles):
            return None
        return artifact.path_for(waveform_role(stem))

    def _preview_path(self, track: Track, key: str) -> Path | None:
        if key == ORIGINAL_PREVIEW_KEY:
            return track.source.preview_path
        if key.startswith(RENDER_MEMBER_PREFIX):
            return self._render_member_path(track, key)
        if ":" in key:
            return self._separation_member_path(track, key)
        return self._render_primary_path(track, key)

    def _render_primary_path(self, track: Track, render_key: str) -> Path | None:
        artifact = self._artifacts.find_render(render_key)
        if artifact is None or artifact.source_id != track.source_id:
            return None
        scope = _offered_render_scope(artifact)
        if scope is None:
            return None
        role = _render_primary_role(scope)
        if role is None:
            return None
        return artifact.path_for(role)

    def _render_member_path(self, track: Track, key: str) -> Path | None:
        render_key, _, role = key.removeprefix(RENDER_MEMBER_PREFIX).rpartition(":")
        if not render_key or not role:
            return None
        artifact = self._artifacts.find_render(render_key)
        if artifact is None or artifact.source_id != track.source_id:
            return None
        scope = _offered_render_scope(artifact)
        if scope is None:
            return None
        file_role = _render_member_role(scope, role, artifact.stem_roles)
        if file_role is None:
            return None
        return artifact.path_for(file_role)

    def _separation_member_path(self, track: Track, key: str) -> Path | None:
        set_key, _, stem = key.rpartition(":")
        if not set_key:
            return None
        artifact = self._artifacts.find_separation(track.source_id)
        if artifact is None or separation_key(artifact) != set_key:
            return None
        if stem not in presentation_roles(artifact.stem_roles):
            return None
        return artifact.path_for(f"{stem}_preview")

    def _servable_relative(self, path: Path | None) -> Path | None:
        """The cache-relative path the media route may serve, or ``None``."""
        if path is None:
            return None
        try:
            root = self._artifacts.root.resolve(strict=False)
            resolved = path.resolve(strict=True)
            if not resolved.is_relative_to(root) or not resolved.is_file():
                return None
            return resolved.relative_to(root)
        except OSError, ValueError:
            return None

    def _preview_url(self, path: Path | None) -> str | None:
        relative = self._servable_relative(path)
        if relative is None:
            return None
        return "/media/" + quote(relative.as_posix(), safe="/")
