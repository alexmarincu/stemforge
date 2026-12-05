"""Pure Windows-safe export names, collision suffixes, and space estimates.

The suggested names and sanitizing rules, the 255-byte filename cap, and
deterministic collision suffixes all live here. Everything is filesystem-free
except :func:`unique_export_path`, whose existence probe is injectable, so the
unit layer can test every branch without FFmpeg or a real destination.
"""

from __future__ import annotations

import os
import re
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Final

from stemforge.artifacts import estimate_export_bytes
from stemforge.domain.models import NEUTRAL_SPEED_PERCENT
from stemforge.domain.section import SECTION_SAMPLE_RATE

__all__ = [
    "MAX_BASE_CHARS",
    "MAX_FILENAME_BYTES",
    "RESERVED_DEVICE_NAMES",
    "ROLE_LABELS",
    "destination_base_name",
    "export_filename",
    "required_export_space",
    "sanitize_base_name",
    "section_suffix",
    "suggest_base_name",
    "unique_export_path",
]

MAX_BASE_CHARS: Final = 120
MAX_FILENAME_BYTES: Final = 255
COLLISION_LIMIT: Final = 9_999

_SECTION_SUFFIX = re.compile(r" \[\d+m\d{2}\.\d{3}s-\d+m\d{2}\.\d{3}s\]$")

_INVALID_CHARS: Final = frozenset('<>:"/\\|?*')
_RESERVED_ROOTS: Final = (
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *(f"COM{index}" for index in range(1, 10)),
    *(f"LPT{index}" for index in range(1, 10)),
)
RESERVED_DEVICE_NAMES: Final[frozenset[str]] = frozenset(_RESERVED_ROOTS)
_FALLBACK_NAME: Final = "Export"

ROLE_LABELS: Final[Mapping[str, str]] = {
    "original": "Original",
    "vocals": "Vocals",
    "drums": "Drums",
    "bass": "Bass",
    "guitar": "Guitar",
    "piano": "Piano",
    "other": "Other",
    "instrumental": "Instrumental",
}


def sanitize_base_name(name: str) -> str:
    """Return a Windows-safe base name without an extension.

    Illegal characters, control characters, and DEL are replaced with ``_``.
    Leading/trailing dots and spaces are stripped, the base is capped at
    :data:`MAX_BASE_CHARS`, and a reserved device name is prefixed with ``_``
    (so ``CON.txt`` becomes ``_CON.txt`` and stays a legal file).
    """
    cleaned = "".join(
        "_"
        if character in _INVALID_CHARS
        or ord(character) < 32
        or ord(character) == 127
        or 0xD800 <= ord(character) <= 0xDFFF
        else character
        for character in str(name)
    )
    cleaned = cleaned.strip(" .")
    cleaned = cleaned[:MAX_BASE_CHARS].rstrip(" .")
    if not cleaned or set(cleaned) <= {"."}:
        cleaned = _FALLBACK_NAME
    if _is_reserved(cleaned):
        cleaned = f"_{cleaned}"[:MAX_BASE_CHARS].rstrip(" .")
    return cleaned


def suggest_base_name(
    title: str,
    *,
    role: str | None = None,
    semitones: int = 0,
    speed_percent: int = NEUTRAL_SPEED_PERCENT,
    section_suffix: str | None = None,
) -> str:
    """Build the suggested export name, without an extension.

    ``title`` for the original; ``title - Vocals`` for an unshifted output;
    ``title +3st`` for a shifted original; ``title - Vocals +3st`` for a shifted
    stem; a non-neutral Speed appends ``90pct`` after the role and pitch; a
    Section appends its ``[in-out]`` suffix last. The title is sanitized first
    and shortened so the complete base stays within :data:`MAX_BASE_CHARS`; the
    role, pitch, Speed, and Section suffix is never cut.
    """
    suffix = ""
    if role is not None and role != "original":
        label = ROLE_LABELS.get(role, role.replace("_", " ").title())
        suffix += f" - {label}"
    if semitones:
        suffix += f" {semitones:+d}st"
    if speed_percent != NEUTRAL_SPEED_PERCENT:
        suffix += f" {speed_percent}pct"
    if section_suffix:
        suffix += f" {section_suffix}"

    budget = MAX_BASE_CHARS - len(suffix)
    base = sanitize_base_name(title)
    if budget < 1:
        base = _FALLBACK_NAME
    elif len(base) > budget:
        base = base[:budget].rstrip(" .") or _FALLBACK_NAME
    return f"{base}{suffix}"


def section_suffix(
    start_sample: int,
    end_sample: int,
    *,
    sample_rate: int = SECTION_SAMPLE_RATE,
) -> str:
    """Name a Section as ``[0m45.250s-1m10.000s]`` for a filename.

    The boundaries are integer milliseconds; ``m``/``s`` keep the name legal on
    Windows, where ``:`` is not. The sample rate is a parameter so a caller can
    name a Section on a timeline that is not the canonical one.
    """
    if sample_rate <= 0:
        raise ValueError("the section sample rate must be positive")
    if start_sample < 0 or end_sample <= start_sample:
        raise ValueError("a section must have a non-negative start before its end")
    return (
        f"[{_section_clock(start_sample, sample_rate)}-{_section_clock(end_sample, sample_rate)}]"
    )


def _section_clock(sample: int, sample_rate: int) -> str:
    total_ms = round(sample * 1_000 / sample_rate)
    seconds, milliseconds = divmod(total_ms, 1_000)
    minutes, secs = divmod(seconds, 60)
    return f"{minutes}m{secs:02d}.{milliseconds:03d}s"


def destination_base_name(name: str, suffix: str) -> str:
    """Turn a dialog-chosen filename into a safe base for the selected format.

    ``name`` may include the selected extension in any case; it is removed and
    the base is sanitised with the same rules as every other export name. A
    wrong extension is *not* reinterpreted as a format request: it stays part of
    the base, so ``Song.flac`` exported as WAV becomes ``Song.flac.wav``. The
    dialog itself corrects known audio extensions before this helper runs.
    """
    normalized = _normalize_suffix(suffix)
    value = str(name).strip()
    if value.lower().endswith(normalized):
        value = value[: -len(normalized)]
    return sanitize_base_name(value)


def export_filename(base: str, suffix: str, *, collision: int = 1) -> str:
    """Return the final filename for ``base``, ``suffix``, and a collision number.

    ``collision=1`` is the plain name; ``2`` adds `` (2)``, and so on. The base
    is sanitized and truncated so the UTF-8 filename never exceeds 255 bytes,
    even when the last character is multibyte. A Section suffix is protected
    from that truncation, so a multibyte title can never cut the boundaries the
    name exists to carry.
    """
    normalized_suffix = _normalize_suffix(suffix)
    if collision < 1:
        raise ValueError("collision must be positive")
    tail = "" if collision == 1 else f" ({collision})"
    reserved_bytes = len(f"{tail}{normalized_suffix}".encode())
    budget = MAX_FILENAME_BYTES - reserved_bytes
    if budget < 1:
        raise ValueError("suffix and collision suffix leave no room for a name")

    stem = sanitize_base_name(base)
    head, section = _split_section_tail(stem)
    section_bytes = len(section.encode())
    head_budget = budget - section_bytes
    if head_budget < len(_FALLBACK_NAME.encode()):
        section = ""
        head = stem
        head_budget = budget
    head = _truncate_utf8(head, head_budget).rstrip(" .")
    if not head:
        head = _FALLBACK_NAME
    if _is_reserved(head):
        head = f"_{head}"
    head = _truncate_utf8(head, head_budget).rstrip(" .")
    if not head:
        raise ValueError("the sanitized base leaves no room for a name")
    return f"{head}{section}{tail}{normalized_suffix}"


def _split_section_tail(base: str) -> tuple[str, str]:
    """Separate a trailing Section suffix so truncation can protect it."""
    match = _SECTION_SUFFIX.search(base)
    if match is None:
        return base, ""
    return base[: match.start()], match.group(0)


def unique_export_path(
    directory: Path,
    base: str,
    suffix: str,
    *,
    exists: Callable[[Path], bool] | None = None,
) -> Path:
    """Pick the first free ``base``/``base (2)``/``base (3)`` path.

    ``exists`` defaults to :meth:`pathlib.Path.exists`; tests inject a predicate
    so the collision sequence is deterministic without touching the filesystem.
    """
    probe = exists if exists is not None else _path_exists
    for collision in range(1, COLLISION_LIMIT + 1):
        candidate = Path(directory) / export_filename(base, suffix, collision=collision)
        if not probe(candidate):
            return candidate
    raise ValueError(f"no available export name after {COLLISION_LIMIT} collisions")


def required_export_space(duration_s: float) -> int:
    """Free space an export needs: the WAV-24 worst case.

    The estimate already carries the 1.2 job headroom and 64 MiB of slack, so
    export passes ``floor=0`` to :func:`~stemforge.artifacts.require_free_space`
    and does not add the cache's 1 GiB floor.
    """
    if duration_s < 0:
        raise ValueError("duration must not be negative")
    return estimate_export_bytes(duration_s)


def _normalize_suffix(suffix: str) -> str:
    value = suffix.strip()
    if not value:
        raise ValueError("suffix must not be empty")
    if not value.startswith("."):
        value = f".{value}"
    if len(value) < 2 or not value[1:].isalnum():
        raise ValueError(f"invalid filename suffix: {suffix!r}")
    return value.lower()


def _is_reserved(name: str) -> bool:
    root = name.split(".", 1)[0].rstrip(" .").upper()
    return root in RESERVED_DEVICE_NAMES


def _truncate_utf8(text: str, max_bytes: int) -> str:
    encoded = text.encode("utf-8")
    if len(encoded) <= max_bytes:
        return text
    return encoded[:max_bytes].decode("utf-8", errors="ignore")


def _path_exists(path: Path) -> bool:
    return os.path.lexists(path)
