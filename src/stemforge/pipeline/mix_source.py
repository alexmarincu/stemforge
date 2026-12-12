"""Resolve one Output version's Stem masters for the Mixer and the Mixdown.

Both the Mixer Preview and the Mixdown Export need the same answer: which Stem
masters one Output version contributes, the Artifact set's one Presentation
gain applied after the sum, the version's duration, and a fingerprint of the
input set. The answer lives in the pipeline layer so the Preview service
(application) and a Mixdown Job (pipeline) can share one implementation
(ADR 0025).

The resolver never hashes audio at resolve time. The fingerprint is built from
the manifest's recorded per-file SHA-256s, which every producing Job writes.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from stemforge.artifacts import ArtifactStore, ManifestFile, RenderArtifact
from stemforge.domain.models import RenderScope
from stemforge.domain.roles import mixer_roles

# A hand-written or legacy manifest may omit a file's digest. Resolution stays
# usable and the marker keeps the fingerprint stable rather than failing it.
_UNRECORDED_SHA256: Final = "unrecorded"

ORIGINAL_VERSION: Final = "original"


def mixer_channel_part(role: str, gain_db: float, muted: bool, soloed: bool) -> str:
    """One channel's stable identity fragment, shared by Preview and Mixdown.

    The six-place gain and single-digit flags keep a Preview key and a Job
    identity byte-identical across resolutions.
    """
    return f"{role}:{gain_db:.6f}:{int(muted)}:{int(soloed)}"


def mix_measurement_identity(
    fingerprint: str,
    channels: Iterable[tuple[str, float, bool, bool]],
) -> str:
    """The exact input set and Mixer balance a measured sum describes.

    A peak outlives the render that produced it, so the card and the sheet may
    only trust it while this identity still matches the state they show. The
    input-set fingerprint covers the version and every recorded master digest;
    each channel reuses the Preview key's own fragment so the two comparisons
    cannot drift.
    """
    parts = [fingerprint]
    for role, gain_db, muted, soloed in channels:
        parts.append(mixer_channel_part(role, gain_db, muted, soloed))
    return hashlib.sha256("\x00".join(parts).encode()).hexdigest()


@dataclass(frozen=True, slots=True)
class MixSource:
    """One version's resolved Stem masters and the Presentation gain applied after the sum."""

    version_key: str
    roles: tuple[str, ...]
    masters: tuple[tuple[str, Path], ...]
    presentation_gain_db: float
    duration_s: float
    fingerprint: str


def resolve_mix_source(
    artifacts: ArtifactStore,
    *,
    source_id: str,
    version_key: str,
    track_duration_s: float,
) -> MixSource | None:
    """The version's Stem masters, or ``None`` when it carries no usable Stems.

    Original uses the current Separation. Any other key must name a committed
    Render set for the same Source whose scope is Stems. Every mixed role needs
    an existing master, so a partial set never becomes a mix.
    """
    if version_key == ORIGINAL_VERSION:
        separation = artifacts.find_separation(source_id)
        if separation is None:
            return None
        roles = mixer_roles(separation.stem_roles)
        masters = _masters(roles, separation.path_for)
        if masters is None:
            return None
        return MixSource(
            version_key=version_key,
            roles=roles,
            masters=masters,
            presentation_gain_db=separation.gain_db,
            duration_s=track_duration_s or 0.0,
            fingerprint=input_set_fingerprint(
                version_key,
                roles,
                separation.gain_db,
                separation.files,
            ),
        )
    artifact = artifacts.find_render(version_key)
    if (
        artifact is None
        or artifact.source_id != source_id
        or _render_scope(artifact) is not RenderScope.STEMS
    ):
        return None
    roles = mixer_roles(artifact.stem_roles)
    masters = _masters(roles, artifact.path_for)
    if masters is None:
        return None
    return MixSource(
        version_key=version_key,
        roles=roles,
        masters=masters,
        presentation_gain_db=artifact.gain_db,
        duration_s=artifact.duration_s or track_duration_s or 0.0,
        fingerprint=input_set_fingerprint(
            version_key,
            roles,
            artifact.gain_db,
            artifact.files,
        ),
    )


def mix_source_roles(
    artifacts: ArtifactStore,
    *,
    source_id: str,
    version_key: str,
) -> tuple[str, ...]:
    """The version's Stem roles even when a master is gone, for the Repair copy."""
    if version_key == ORIGINAL_VERSION:
        separation = artifacts.find_separation(source_id, require_files=False)
        if separation is None:
            return ()
        return mixer_roles(separation.stem_roles)
    artifact = artifacts.find_render(version_key, require_files=False)
    if (
        artifact is None
        or artifact.source_id != source_id
        or _render_scope(artifact) is not RenderScope.STEMS
    ):
        return ()
    return mixer_roles(artifact.stem_roles)


def input_set_fingerprint(
    version_key: str,
    roles: Sequence[str],
    presentation_gain_db: float,
    files: Sequence[ManifestFile],
) -> str:
    """A stable digest of the mixed masters' recorded digests and the Presentation gain.

    Formatting is deterministic so two resolutions of the same set agree: the
    version key, the gain at six decimal places, then each role in the order the
    caller mixes it. A role without a recorded digest keeps a stable marker.
    """
    recorded = {entry.role: entry.sha256 for entry in files if entry.role is not None}
    parts = [version_key, f"gain:{presentation_gain_db:.6f}"]
    for role in roles:
        digest = recorded.get(role)
        parts.append(f"{role}:{digest if digest else _UNRECORDED_SHA256}")
    return hashlib.sha256("\x00".join(parts).encode()).hexdigest()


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


def _render_scope(artifact: RenderArtifact) -> RenderScope | None:
    value = artifact.manifest.get("scope")
    if not isinstance(value, str):
        return None
    try:
        return RenderScope(value)
    except ValueError:
        return None
