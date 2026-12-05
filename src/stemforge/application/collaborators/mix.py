"""The Mixer's temporary Preview render, owned outside the Job queue.

A version that carries Stems can be previewed as one lossless temporary file:
the masters summed with the Mixer's per-Stem controls, the Artifact set's
presentation gain applied once after the sum, and the result served by the one
``/media`` route. The file is a derived Preview, never an Artifact; it lives
under ``<cache>/tmp`` and is deleted when the source turns off, when a newer
request replaces it, and by the startup sweep (ADR 0023).

One cancellable latest-wins worker renders at a time per Track. The page polls
:meth:`MixPreviewService.mix_preview_target` through its existing timer; the
caller never waits on FFmpeg.
"""

from __future__ import annotations

import contextlib
import hashlib
import logging
import threading
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Final
from urllib.parse import quote

from stemforge import errors
from stemforge.application.renders import RenderView, render_scope, render_views
from stemforge.application.state import WorkspaceState
from stemforge.application.views import MixerState, MixPreviewTarget
from stemforge.artifacts import (
    ArtifactStore,
    estimate_render_bytes,
    free_space_requirement,
    require_free_space,
)
from stemforge.domain.cancellation import CancelToken
from stemforge.domain.models import RenderScope, Track
from stemforge.domain.roles import mixer_roles
from stemforge.engines.media import MediaTool, MixFormat, MixResult, StemMixInput
from stemforge.errors import JobCancelled, StemForgeError

logger = logging.getLogger(__name__)

MIX_DEBOUNCE_S: Final = 0.12
MIX_KEY_PREFIX: Final = "mix-"


@dataclass(frozen=True, slots=True)
class _MixSource:
    """One version's resolved Stem masters and the set gain applied after the sum."""

    version_key: str
    roles: tuple[str, ...]
    masters: tuple[tuple[str, Path], ...]
    presentation_gain_db: float
    duration_s: float


@dataclass(slots=True)
class _MixSession:
    """One Track's current target plus the worker that owns it.

    ``version_key`` is the version the current file and target belong to, so a
    request for a different version can discard the old mix instead of leaving
    it playable under the new version's name.
    """

    target: MixPreviewTarget = field(default_factory=MixPreviewTarget)
    path: Path | None = None
    token: CancelToken | None = None
    timer: threading.Timer | None = None
    generation: int = 0
    version_key: str | None = None


@dataclass(frozen=True, slots=True)
class _MixRequest:
    """What one worker renders; the key is stable for this exact request."""

    key: str
    source: _MixSource
    inputs: tuple[StemMixInput, ...]
    destination: Path


class MixPreviewService:
    """Resolves Stem masters and renders the one temporary mix a Track may play."""

    def __init__(
        self,
        artifacts: ArtifactStore,
        workspace: WorkspaceState,
        media: MediaTool | None,
        *,
        debounce_s: float = MIX_DEBOUNCE_S,
    ) -> None:
        self._artifacts = artifacts
        self._workspace = workspace
        self._media = media
        self._debounce_s = debounce_s
        self._lock = threading.RLock()
        self._sessions: dict[str, _MixSession] = {}

    def mix_preview_target(self, track_id: str) -> MixPreviewTarget:
        """The current target; cheap enough for the page's polling timer."""
        with self._lock:
            session = self._sessions.get(track_id)
            return session.target if session is not None else MixPreviewTarget()

    def request_mix_preview(
        self,
        track: Track,
        version_key: str,
        state: MixerState,
    ) -> None:
        """Resolve one version and schedule its mix, superseding any render.

        A version without Stems or with a missing master has no target: the
        previous file is discarded and the target returns to idle. A version
        that resolves keeps the previous file audible until its replacement
        succeeds, so a failed render can still report the last good target.
        A request for a different version first drops the previous version's
        file and target: a failure must not leave the old mix playing under the
        new version's name.
        """
        source = self._resolve(track, version_key)
        if source is None or self._media is None:
            self._discard(track.track_id)
            return
        request = self._request(track, source, state)
        previous: Path | None = None
        with self._lock:
            session = self._sessions.setdefault(track.track_id, _MixSession())
            self._cancel_worker(session)
            session.generation += 1
            session.token = CancelToken()
            token = session.token
            generation = session.generation
            if session.version_key is not None and session.version_key != source.version_key:
                # The version changed, so the last good file no longer belongs
                # to what now-playing names; a failed render must not restore it.
                previous = session.path
                session.path = None
                session.target = MixPreviewTarget()
            session.version_key = source.version_key
            session.target = MixPreviewTarget(
                key=session.target.key,
                url=session.target.url,
                status="rendering",
                clip_peak_dbfs=session.target.clip_peak_dbfs,
            )
            timer = threading.Timer(
                self._debounce_s,
                self._render,
                args=(track.track_id, generation, token, request),
            )
            timer.daemon = True
            session.timer = timer
            timer.start()
        _remove(previous)

    def stop_mix_preview(self, track_id: str) -> None:
        """Cancel the render, delete the temporary file, and return to idle."""
        path: Path | None = None
        with self._lock:
            session = self._sessions.get(track_id)
            if session is None:
                return
            self._cancel_worker(session)
            session.generation += 1
            path = session.path
            session.path = None
            session.version_key = None
            session.target = MixPreviewTarget()
        _remove(path)

    def mix_preview_available(self, track_id: str, key: str) -> bool:
        """Whether ``key`` still names the current, existing temporary file."""
        with self._lock:
            session = self._sessions.get(track_id)
            if session is None or session.path is None or session.target.key != key:
                return False
            return session.path.is_file()

    def mix_preview_version_available(self, track: Track, version_key: str) -> bool:
        """Whether every Stem master the version needs still resolves.

        The page asks before it offers or starts the Mixer, so a missing master
        never becomes an idle target or a partial mix.
        """
        return self._resolve(track, version_key) is not None

    def mix_preview_version_roles(self, track: Track, version_key: str) -> tuple[str, ...]:
        """The version's Stem roles even when a master is gone.

        The card needs the role list to name the repair; availability stays a
        separate answer so a missing master never looks playable.
        """
        if version_key == "original":
            separation = self._artifacts.find_separation(track.source_id, require_files=False)
            if separation is None:
                return ()
            return mixer_roles(separation.stem_roles)
        artifact = self._artifacts.find_render(version_key, require_files=False)
        if (
            artifact is None
            or artifact.source_id != track.source_id
            or render_scope(artifact) is not RenderScope.STEMS
        ):
            return ()
        return mixer_roles(artifact.stem_roles)

    # -- resolution ---------------------------------------------------------

    def _resolve(self, track: Track, version_key: str) -> _MixSource | None:
        """The version's Stem masters, or ``None`` when it carries no usable Stems."""
        if version_key == "original":
            separation = self._artifacts.find_separation(track.source_id)
            if separation is None:
                return None
            roles = mixer_roles(separation.stem_roles)
            masters = _masters(roles, separation.path_for)
            if masters is None:
                return None
            return _MixSource(
                version_key=version_key,
                roles=roles,
                masters=masters,
                presentation_gain_db=separation.gain_db,
                duration_s=track.duration_s or 0.0,
            )
        view = self._render_view(track, version_key)
        if view is None or view.scope is not RenderScope.STEMS:
            return None
        roles = mixer_roles(view.artifact.stem_roles)
        masters = _masters(roles, view.artifact.path_for)
        if masters is None:
            return None
        return _MixSource(
            version_key=version_key,
            roles=roles,
            masters=masters,
            presentation_gain_db=view.artifact.gain_db,
            duration_s=view.duration_s or track.duration_s or 0.0,
        )

    def _render_view(self, track: Track, version_key: str) -> RenderView | None:
        """The render view the UI would offer, so service and card agree."""
        for view in render_views(self._artifacts, track.source_id):
            if view.artifact.render_key == version_key:
                return view
        return None

    def _request(
        self,
        track: Track,
        source: _MixSource,
        state: MixerState,
    ) -> _MixRequest:
        key = _mix_key(track.track_id, source.version_key, source.roles, state)
        inputs: list[StemMixInput] = []
        for role, master in source.masters:
            channel = state.channel(role)
            inputs.append(
                StemMixInput(
                    role=role,
                    master=master,
                    gain_db=channel.gain_db,
                    muted=channel.muted,
                    soloed=channel.soloed,
                )
            )
        destination = self._artifacts.tmp_dir / f"{key}{MixFormat.FLAC.suffix}"
        return _MixRequest(
            key=key,
            source=source,
            inputs=tuple(inputs),
            destination=destination,
        )

    # -- worker -------------------------------------------------------------

    def _render(
        self,
        track_id: str,
        generation: int,
        token: CancelToken,
        request: _MixRequest,
    ) -> None:
        result: MixResult | None = None
        try:
            token.check()
            destination = request.destination
            destination.parent.mkdir(parents=True, exist_ok=True)
            # A hot mix is promoted from integer FLAC to float WAV, so the
            # check must cover the larger WAV before FFmpeg starts.
            require_free_space(
                destination.parent,
                free_space_requirement(estimate_render_bytes(request.source.duration_s)),
            )
            token.check()
            media = self._media
            assert media is not None
            result = media.mix_stems(
                request.inputs,
                destination,
                presentation_gain_db=request.source.presentation_gain_db,
                fmt=MixFormat.FLAC,
                cancel=token,
                log=logger,
            )
            token.check()
        except JobCancelled:
            self._abandon(track_id, generation, result)
            return
        except StemForgeError as error:
            self._fail(track_id, generation, error.code, result)
            return
        except Exception:
            logger.exception("mix preview render failed")
            self._fail(track_id, generation, errors.INTERNAL_UNEXPECTED, result)
            return
        self._complete(track_id, generation, request.key, result)

    def _complete(
        self,
        track_id: str,
        generation: int,
        key: str,
        result: MixResult,
    ) -> None:
        url = _media_url(self._artifacts.root, result.path)
        if url is None:
            self._fail(track_id, generation, errors.MEDIA_VALIDATION_FAILED, result)
            return
        previous: Path | None = None
        with self._lock:
            session = self._sessions.get(track_id)
            if session is None or session.generation != generation:
                self._remove_unless_current(track_id, result.path)
                return
            previous = session.path
            session.path = result.path
            session.timer = None
            # Unlink before publishing "ready" so a poll can never observe the
            # new target while the superseded file is still on disk.
            if previous is not None and previous != result.path:
                _remove(previous)
            session.target = MixPreviewTarget(
                key=key,
                url=url,
                status="ready",
                clip_peak_dbfs=result.peak_dbfs,
            )

    def _fail(
        self,
        track_id: str,
        generation: int,
        error_code: str,
        result: MixResult | None,
    ) -> None:
        with self._lock:
            session = self._sessions.get(track_id)
            if session is None or session.generation != generation:
                if result is not None:
                    self._remove_unless_current(track_id, result.path)
                return
            session.timer = None
            session.target = MixPreviewTarget(
                key=session.target.key,
                url=session.target.url,
                status="failed",
                clip_peak_dbfs=session.target.clip_peak_dbfs,
                error_code=error_code,
            )
        if result is not None:
            self._remove_unless_current(track_id, result.path)

    def _abandon(
        self,
        track_id: str,
        generation: int,
        result: MixResult | None,
    ) -> None:
        """Drop a superseded or stopped render without changing a newer target."""
        if result is not None:
            self._remove_unless_current(track_id, result.path)

    def _remove_unless_current(self, track_id: str, path: Path) -> None:
        with self._lock:
            session = self._sessions.get(track_id)
            if session is not None and session.path == path:
                return
        _remove(path)

    # -- lifecycle ----------------------------------------------------------

    def _cancel_worker(self, session: _MixSession) -> None:
        if session.token is not None:
            session.token.cancel()
        if session.timer is not None:
            session.timer.cancel()
        session.token = None
        session.timer = None

    def _discard(self, track_id: str) -> None:
        """Return one Track to idle and delete whatever temporary file it had."""
        path: Path | None = None
        with self._lock:
            session = self._sessions.get(track_id)
            if session is None:
                return
            self._cancel_worker(session)
            session.generation += 1
            path = session.path
            session.path = None
            session.version_key = None
            session.target = MixPreviewTarget()
        _remove(path)


def _masters(
    roles: tuple[str, ...],
    path_for: Callable[[str], Path | None],
) -> tuple[tuple[str, Path], ...] | None:
    """Every role's master, or ``None`` so a missing one never renders partial."""
    if not roles:
        return None
    masters: list[tuple[str, Path]] = []
    for role in roles:
        path = path_for(role)
        if path is None or not path.is_file():
            return None
        masters.append((role, path))
    return tuple(masters)


def _mix_key(
    track_id: str,
    version_key: str,
    roles: Iterable[str],
    state: MixerState,
) -> str:
    """A digest of everything a temporary file depends on; stale files disagree."""
    parts = [track_id, version_key]
    for role in roles:
        channel = state.channel(role)
        parts.append(f"{role}:{channel.gain_db:.6f}:{int(channel.muted)}:{int(channel.soloed)}")
    digest = hashlib.sha256("\x00".join(parts).encode()).hexdigest()
    return f"{MIX_KEY_PREFIX}{digest[:16]}"


def _servable_relative(root: Path, path: Path | None) -> Path | None:
    """The cache-relative path the media route may serve, or ``None``."""
    if path is None:
        return None
    try:
        resolved_root = root.resolve(strict=False)
        resolved = path.resolve(strict=True)
        if not resolved.is_relative_to(resolved_root) or not resolved.is_file():
            return None
        return resolved.relative_to(resolved_root)
    except OSError, ValueError:
        return None


def _media_url(root: Path, path: Path | None) -> str | None:
    relative = _servable_relative(root, path)
    if relative is None:
        return None
    return "/media/" + quote(relative.as_posix(), safe="/")


def _remove(path: Path | None) -> None:
    if path is None:
        return
    # Windows may still hold the file open; the startup sweep will retry.
    with contextlib.suppress(OSError):
        path.unlink()
