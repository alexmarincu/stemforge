"""The Waveform sidecar contract shared by the pipeline and the application.

A committed Artifact set records one peak envelope per playable output as a JSON
sidecar listed in its manifest (ADR 0024). The envelope is derived presentation
data: 1,000 buckets of the mono peak ``max(|L|, |R|)`` as linear amplitude,
rounded to four decimals, plus the measured duration and a schema version.

Buckets above full scale are preserved so the sidecar records what the master
actually contains; the UI normalises only when drawing.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Final

__all__ = [
    "WAVEFORM_BUCKET_COUNT",
    "WAVEFORM_ROLE_SUFFIX",
    "WAVEFORM_SCHEMA_VERSION",
    "WAVEFORM_SIDECAR_SUFFIX",
    "Waveform",
    "parse_waveform_document",
    "waveform_document",
    "waveform_role",
    "waveform_sidecar_name",
]

WAVEFORM_SCHEMA_VERSION: Final = 1
WAVEFORM_BUCKET_COUNT: Final = 1_000
WAVEFORM_SIDECAR_SUFFIX: Final = "_waveform.json"
WAVEFORM_ROLE_SUFFIX: Final = "_waveform"
_PEAK_DECIMALS: Final = 4


@dataclass(frozen=True, slots=True)
class Waveform:
    """One envelope: its measured duration and exactly 1,000 linear peaks."""

    duration_s: float
    peaks: tuple[float, ...]


def waveform_role(output_role: str) -> str:
    """The manifest role that names one output's envelope sidecar."""
    return f"{output_role}{WAVEFORM_ROLE_SUFFIX}"


def waveform_sidecar_name(output_role: str) -> str:
    """The sidecar filename for one output role."""
    return f"{output_role}{WAVEFORM_SIDECAR_SUFFIX}"


def waveform_document(waveform: Waveform) -> dict[str, object]:
    """Build the schema-versioned JSON document for one envelope.

    The peaks are rounded here so the sidecar's recorded values, not their
    measurement precision, are the contract. A wrong bucket count or a peak that
    is not a finite non-negative number is a programmer error.
    """
    if len(waveform.peaks) != WAVEFORM_BUCKET_COUNT:
        raise ValueError(
            f"a Waveform must carry exactly {WAVEFORM_BUCKET_COUNT} peaks, "
            f"not {len(waveform.peaks)}"
        )
    if not math.isfinite(waveform.duration_s) or waveform.duration_s < 0.0:
        raise ValueError("a Waveform duration must be finite and non-negative")
    peaks: list[float] = []
    for peak in waveform.peaks:
        value = float(peak)
        if not math.isfinite(value) or value < 0.0:
            raise ValueError("a Waveform peak must be finite and non-negative")
        peaks.append(round(value, _PEAK_DECIMALS))
    return {
        "schema_version": WAVEFORM_SCHEMA_VERSION,
        "buckets": WAVEFORM_BUCKET_COUNT,
        "duration_s": waveform.duration_s,
        "peaks": peaks,
    }


def parse_waveform_document(payload: object) -> Waveform | None:
    """Read a sidecar document, or ``None`` when it is not a valid envelope.

    Missing metadata, a future schema, a different bucket count, a non-finite
    duration, or a non-finite or negative peak all yield ``None``. The caller
    treats that as a placeholder, never as a reason to invalidate the set.
    """
    if not isinstance(payload, Mapping):
        return None
    if _integer(payload.get("schema_version")) != WAVEFORM_SCHEMA_VERSION:
        return None
    if _integer(payload.get("buckets")) != WAVEFORM_BUCKET_COUNT:
        return None
    duration = _number(payload.get("duration_s"))
    if duration is None or duration < 0.0:
        return None
    raw_peaks = payload.get("peaks")
    if not isinstance(raw_peaks, Sequence) or isinstance(raw_peaks, (str, bytes)):
        return None
    if len(raw_peaks) != WAVEFORM_BUCKET_COUNT:
        return None
    peaks: list[float] = []
    for raw in raw_peaks:
        peak = _number(raw)
        if peak is None or peak < 0.0:
            return None
        peaks.append(peak)
    return Waveform(duration_s=duration, peaks=tuple(peaks))


def _integer(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) else None
