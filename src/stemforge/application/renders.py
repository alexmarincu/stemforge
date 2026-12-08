"""Render manifests as the tab labels, scope, and staleness the UI reads."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field

from stemforge.artifacts import ArtifactStore, RenderArtifact, SeparationArtifact
from stemforge.domain.display import LabelRef, render_label_key
from stemforge.domain.models import (
    MAX_SPEED_PERCENT,
    MIN_SPEED_PERCENT,
    NEUTRAL_SPEED_PERCENT,
    RenderScope,
)
from stemforge.engines.pitch import MAX_SEMITONES, MIN_SEMITONES


@dataclass(frozen=True, slots=True)
class RenderView:
    """One render artifact with the label, scope, pair, and staleness the UI needs."""

    artifact: RenderArtifact
    semitones: int
    speed_percent: int
    duration_s: float | None
    scope: RenderScope
    based_on_earlier_separation: bool
    label: LabelRef = field(default_factory=LabelRef)


def render_views(artifacts: ArtifactStore, source_id: str) -> tuple[RenderView, ...]:
    """Resolve render manifests into tab labels, scope, pair, and staleness."""
    found = [item for item in artifacts.iter_renders() if item.source_id == source_id]
    parsed: list[tuple[RenderArtifact, RenderScope, int, int]] = []
    for artifact in found:
        scope = render_scope(artifact)
        semitones = render_semitones(artifact)
        speed = render_speed(artifact)
        if scope is None or semitones is None or speed is None:
            continue
        parsed.append((artifact, scope, semitones, speed))
    parsed.sort(key=lambda item: (item[0].created_at, item[0].render_key))
    collisions = {(semitones, speed, scope) for _, scope, semitones, speed in parsed}
    separation = artifacts.find_separation(source_id) if parsed else None
    views: list[RenderView] = []
    for artifact, scope, semitones, speed in parsed:
        other = RenderScope.STEMS if scope is RenderScope.ORIGINAL else RenderScope.ORIGINAL
        collision = (semitones, speed, other) in collisions
        based_on_earlier = scope is RenderScope.STEMS and based_on_earlier_separation(
            artifact, separation
        )
        context: dict[str, object] = {"semitones": semitones}
        if speed != NEUTRAL_SPEED_PERCENT:
            context["speed"] = speed
        views.append(
            RenderView(
                artifact=artifact,
                semitones=semitones,
                speed_percent=speed,
                duration_s=artifact.duration_s,
                scope=scope,
                based_on_earlier_separation=based_on_earlier,
                label=LabelRef(
                    key=render_label_key(
                        scope=scope.value,
                        collision=collision,
                        semitones=semitones,
                        speed_percent=speed,
                    ),
                    context=context,
                ),
            )
        )
    return tuple(views)


def render_view(
    artifacts: ArtifactStore,
    source_id: str,
    render_key: str,
) -> RenderView | None:
    """The resolved view for one Render key of a Source, or ``None``."""
    return next(
        (
            view
            for view in render_views(artifacts, source_id)
            if view.artifact.render_key == render_key
        ),
        None,
    )


def render_scope(artifact: RenderArtifact) -> RenderScope | None:
    value = artifact.manifest.get("scope")
    if not isinstance(value, str):
        return None
    try:
        return RenderScope(value)
    except ValueError:
        return None


def render_semitones(artifact: RenderArtifact) -> int | None:
    """The recorded pitch, or ``None`` when the manifest is not a Render.

    Zero semitones is a valid Render at a non-neutral Speed; only the
    ``(0, 100)`` pair is the Original and never stored as a Render.
    """
    value = artifact.manifest.get("semitones")
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    if not MIN_SEMITONES <= value <= MAX_SEMITONES:
        return None
    if value == 0 and artifact.speed_percent == NEUTRAL_SPEED_PERCENT:
        return None
    return value


def render_speed(artifact: RenderArtifact) -> int | None:
    """The recorded Speed, or ``None`` when the manifest's value is unusable."""
    value = artifact.speed_percent
    if not MIN_SPEED_PERCENT <= value <= MAX_SPEED_PERCENT:
        return None
    return value


def recorded_input_hashes(manifest: Mapping[str, object]) -> dict[str, str]:
    raw = manifest.get("inputs")
    if not isinstance(raw, list):
        return {}
    hashes: dict[str, str] = {}
    for entry in raw:
        if not isinstance(entry, Mapping):
            continue
        role = entry.get("role")
        digest = entry.get("sha256")
        if isinstance(role, str) and isinstance(digest, str) and digest:
            hashes[role] = digest
    return hashes


def based_on_earlier_separation(
    artifact: RenderArtifact,
    separation: SeparationArtifact | None,
) -> bool:
    """Whether a stems set's recorded inputs no longer match the current Stems.

    The manifest is the source of truth. Comparison uses the
    separation manifest's recorded stem hashes, never a fresh read of the audio:
    a detail refresh must not hash hundreds of megabytes. If the separation
    records no hashes, the set cannot be proven stale and stays unlabelled.
    """
    recorded = recorded_input_hashes(artifact.manifest)
    if not recorded:
        return False
    if separation is None:
        return True
    current = {
        entry.role: entry.sha256
        for entry in separation.files
        if entry.role in separation.stem_roles and entry.sha256 is not None
    }
    if not current:
        return False
    roles = set(recorded) | set(separation.stem_roles)
    return any(recorded.get(role) != current.get(role) for role in roles)
