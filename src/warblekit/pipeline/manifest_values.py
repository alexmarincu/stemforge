"""Read loosely typed values from the committed JSON manifests.

A manifest reaches its reader as ``object`` at every field. These readers apply
the one lenient coercion the shared source schema and the YouTube recovery path
need, so both agree on what an absent or mistyped value means.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import cast

__all__ = ["integer_or_none", "metadata_mapping", "number_or_none", "text_or_empty"]


def metadata_mapping(manifest: Mapping[str, object]) -> Mapping[str, object]:
    """The manifest's metadata object, or an empty mapping when it is not one."""
    raw = manifest.get("metadata")
    return cast("Mapping[str, object]", raw) if isinstance(raw, Mapping) else {}


def text_or_empty(value: object) -> str:
    """The value when it is text, otherwise an empty string."""
    return value if isinstance(value, str) else ""


def number_or_none(value: object) -> float | None:
    """The value as a float when it is a real number; booleans are not numbers."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def integer_or_none(value: object) -> int | None:
    """The value as an int from an integer or a digit string; booleans are not integers."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().isdigit():
        return int(value)
    return None
