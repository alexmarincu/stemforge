"""The one vocabulary for a Separation's outputs (GLOSSARY).

Instrumental is a derived Artifact, not a Stem, so it is not in
:data:`STEM_ROLES`. Consumers that need "everything a Separation emits" use
:data:`ALL_OUTPUT_ROLES`. This module stays stdlib-only; the worker process has
its own copy in :mod:`stemforge.worker_protocol`, and the contract test keeps the
two tuples identical.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Final

__all__ = [
    "ALL_OUTPUT_ROLES",
    "ALL_STEM_ROLES",
    "INSTRUMENTAL_ROLE",
    "NON_VOCAL_ROLES",
    "OUTPUT_ROLES",
    "PRIMARY_OUTPUT_ROLES",
    "STEM_ROLES",
    "audible_roles",
    "mixer_roles",
    "non_vocal_roles",
    "presentation_roles",
]

STEM_ROLES: Final[tuple[str, ...]] = ("vocals", "drums", "bass", "other")
ALL_STEM_ROLES: Final[tuple[str, ...]] = (*STEM_ROLES, "guitar", "piano")
NON_VOCAL_ROLES: Final[tuple[str, ...]] = ("drums", "bass", "other")
INSTRUMENTAL_ROLE: Final = "instrumental"
OUTPUT_ROLES: Final[tuple[str, ...]] = (*STEM_ROLES, INSTRUMENTAL_ROLE)
ALL_OUTPUT_ROLES: Final[tuple[str, ...]] = (*ALL_STEM_ROLES, INSTRUMENTAL_ROLE)
# The Outputs card's order: the two primary outputs first, then the remaining
# Stems. Batch Export reads the same order so the two surfaces cannot drift.
_PRESENTATION_ORDER: Final[tuple[str, ...]] = (
    "vocals",
    INSTRUMENTAL_ROLE,
    "drums",
    "bass",
    "guitar",
    "piano",
    "other",
)
# The two outputs the card badges as primary and shows first when collapsed.
# Primary is a grouping from the glossary, not a prefix of the display order.
PRIMARY_OUTPUT_ROLES: Final[tuple[str, ...]] = ("vocals", INSTRUMENTAL_ROLE)


def presentation_roles(stems: Iterable[str]) -> tuple[str, ...]:
    """The Outputs card order for one model's Stem set.

    The Instrumental follows Vocals and Other stays last, so the four-Stem order
    reads ``(vocals, instrumental, drums, bass, other)``. Guitar and Piano join
    only when the committed set carries them.
    """
    present = set(stems)
    return tuple(
        role for role in _PRESENTATION_ORDER if role == INSTRUMENTAL_ROLE or role in present
    )


def mixer_roles(stems: Iterable[str]) -> tuple[str, ...]:
    """The Mixer card's Stem order: presentation minus the Instrumental.

    The Instrumental is a derived sum, never a Mixer input, and the card lists
    real Stems only. ``ALL_STEM_ROLES`` already excludes it, so filtering by
    that set is the whole rule.
    """
    return tuple(role for role in presentation_roles(stems) if role in ALL_STEM_ROLES)


def audible_roles(channels: Iterable[tuple[str, bool, bool]]) -> tuple[str, ...]:
    """The roles that sound, in their supplied order, under Mute/Solo.

    Each tuple is ``(role, muted, soloed)``. A muted role never sounds and never
    activates Solo filtering, so a soloed-but-muted role cannot silence the rest
    by accident. Otherwise Solo narrows the set to the soloed roles; with no
    audible Solo, every unmuted role sounds. The Mixer, the media engine, and the
    Mixdown all apply this one rule.
    """
    ordered = tuple(channels)
    soloed = tuple(role for role, muted, is_soloed in ordered if is_soloed and not muted)
    if soloed:
        return soloed
    return tuple(role for role, muted, _ in ordered if not muted)


def non_vocal_roles(stems: Iterable[str]) -> tuple[str, ...]:
    """The Stems an Instrumental sums, in a stable order for the model's set."""
    present = set(stems)
    return tuple(role for role in ("drums", "bass", "guitar", "piano", "other") if role in present)
