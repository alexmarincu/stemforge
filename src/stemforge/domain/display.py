"""Stable display-label codes shared by the application, pipeline, and UI.

A view carries a catalogue message ID and a context; the UI resolves the message at
render time. Filename role labels live separately in ``pipeline.export_names``
and never use these codes.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Final

__all__ = [
    "DISPLAY_CODES",
    "EXPORT_MIXDOWN_LABEL_KEY",
    "EXPORT_SHIFTED_LABEL_KEY",
    "EXPORT_SHIFTED_SPEED_LABEL_KEY",
    "EXPORT_SPEED_LABEL_KEY",
    "ORIGINAL_LABEL_KEY",
    "RENDER_LABEL_KEY",
    "RENDER_MASTER_LABEL_KEY",
    "RENDER_SHIFT_SPEED_LABEL_KEY",
    "RENDER_SHIFT_SPEED_MASTER_LABEL_KEY",
    "RENDER_SHIFT_SPEED_STEMS_LABEL_KEY",
    "RENDER_SPEED_LABEL_KEY",
    "RENDER_SPEED_MASTER_LABEL_KEY",
    "RENDER_SPEED_STEMS_LABEL_KEY",
    "RENDER_STEMS_LABEL_KEY",
    "SEPARATION_LABEL_KEY",
    "SHIFTED_MASTER_LABEL_KEY",
    "LabelRef",
    "render_label_key",
    "role_label_key",
    "separation_model_label_key",
]


@dataclass(frozen=True, slots=True)
class LabelRef:
    """One display label as a catalogue key and the context its template needs."""

    key: str = ""
    context: Mapping[str, object] = field(default_factory=lambda: MappingProxyType({}))


ORIGINAL_LABEL_KEY: Final = "common.original"
RENDER_LABEL_KEY: Final = "pitch.render.shift"
RENDER_MASTER_LABEL_KEY: Final = "pitch.render.master"
RENDER_STEMS_LABEL_KEY: Final = "pitch.render.stems"
RENDER_SPEED_LABEL_KEY: Final = "pitch.render.speed"
RENDER_SHIFT_SPEED_LABEL_KEY: Final = "pitch.render.shift_speed"
RENDER_SPEED_MASTER_LABEL_KEY: Final = "pitch.render.speed_master"
RENDER_SPEED_STEMS_LABEL_KEY: Final = "pitch.render.speed_stems"
RENDER_SHIFT_SPEED_MASTER_LABEL_KEY: Final = "pitch.render.shift_speed_master"
RENDER_SHIFT_SPEED_STEMS_LABEL_KEY: Final = "pitch.render.shift_speed_stems"
EXPORT_SHIFTED_LABEL_KEY: Final = "export.target.shifted"
EXPORT_SPEED_LABEL_KEY: Final = "export.target.speed"
EXPORT_SHIFTED_SPEED_LABEL_KEY: Final = "export.target.shifted_speed"
EXPORT_MIXDOWN_LABEL_KEY: Final = "export.mixdown.label"
SEPARATION_LABEL_KEY: Final = "separation.title"
SHIFTED_MASTER_LABEL_KEY: Final = "output.shifted_master"
_ROLE_PREFIX: Final = "role."

_SEPARATION_MODEL_LABEL_KEYS: Final[Mapping[str, str]] = MappingProxyType(
    {
        "htdemucs": "separation.model.standard",
        "htdemucs_ft": "separation.model.fine_tuned",
        "htdemucs_6s": "separation.model.six_stems",
    }
)


def role_label_key(role: str) -> str:
    """The display code for one role; ``original`` is the shared Original label."""
    return ORIGINAL_LABEL_KEY if role == "original" else f"{_ROLE_PREFIX}{role}"


def separation_model_label_key(name: str) -> str:
    """The catalogue label for one pinned model, or an empty code when unknown."""
    return _SEPARATION_MODEL_LABEL_KEYS.get(name, "")


def render_label_key(
    *,
    scope: str,
    collision: bool,
    semitones: int = 0,
    speed_percent: int = 100,
) -> str:
    """The display code for a Render tab, labelled by its transformed dimensions.

    A neutral Speed keeps the pre-Speed codes and their semitone-only context,
    so a 100% Render renders exactly as it did. A non-neutral Speed uses the
    Speed templates and shows only the dimensions that changed.
    """
    if speed_percent == 100:
        if not collision:
            return RENDER_LABEL_KEY
        return RENDER_MASTER_LABEL_KEY if scope == "original" else RENDER_STEMS_LABEL_KEY
    if not collision:
        return RENDER_SPEED_LABEL_KEY if semitones == 0 else RENDER_SHIFT_SPEED_LABEL_KEY
    if scope == "original":
        return (
            RENDER_SPEED_MASTER_LABEL_KEY if semitones == 0 else RENDER_SHIFT_SPEED_MASTER_LABEL_KEY
        )
    return RENDER_SPEED_STEMS_LABEL_KEY if semitones == 0 else RENDER_SHIFT_SPEED_STEMS_LABEL_KEY


DISPLAY_CODES: Final[frozenset[str]] = frozenset(
    {
        ORIGINAL_LABEL_KEY,
        RENDER_LABEL_KEY,
        RENDER_MASTER_LABEL_KEY,
        RENDER_STEMS_LABEL_KEY,
        RENDER_SPEED_LABEL_KEY,
        RENDER_SHIFT_SPEED_LABEL_KEY,
        RENDER_SPEED_MASTER_LABEL_KEY,
        RENDER_SPEED_STEMS_LABEL_KEY,
        RENDER_SHIFT_SPEED_MASTER_LABEL_KEY,
        RENDER_SHIFT_SPEED_STEMS_LABEL_KEY,
        EXPORT_SHIFTED_LABEL_KEY,
        EXPORT_SPEED_LABEL_KEY,
        EXPORT_SHIFTED_SPEED_LABEL_KEY,
        EXPORT_MIXDOWN_LABEL_KEY,
        SEPARATION_LABEL_KEY,
        SHIFTED_MASTER_LABEL_KEY,
        *_SEPARATION_MODEL_LABEL_KEYS.values(),
    }
)
