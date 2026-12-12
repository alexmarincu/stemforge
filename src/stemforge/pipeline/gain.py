"""Presentation gain: one static gain per artifact set (ADR 0002).

Every stage that produces an artifact set (import, separation, pitch render)
measures the set's sample peak once it is complete. If the loudest sample exceeds
0 dBFS, the whole set records one gain that brings that peak to -1.0 dBFS;
otherwise the gain is ``0``. The gain is metadata only: preview and export
encoders apply it, and master float32 WAVs are never attenuated in place.

An Export may additionally choose Peak normalize, an explicit per-Export gain
that brings the selection's sample peak to the same ``PEAK_TARGET_DBFS`` after
the Section cut and the set's Presentation gain. It is applied once to the
derived copy and never written into an Artifact (ADR 0025).
"""

from __future__ import annotations

import math
from collections.abc import Iterable
from typing import Final

PEAK_TARGET_DBFS: Final = -1.0


def max_peak_dbfs(peaks_dbfs: Iterable[float]) -> float | None:
    """Return the loudest finite sample peak, or ``None`` for silence.

    ``None`` covers both an empty measurement set and a set whose every peak is
    ``-inf`` (digital silence). A NaN measurement is a bug in the measuring
    stage, not silence, so it raises instead of being skipped.
    """
    loudest = float("-inf")
    for peak in peaks_dbfs:
        value = float(peak)
        if math.isnan(value):
            raise ValueError("peak must not be NaN")
        if value > loudest:
            loudest = value
    return loudest if math.isfinite(loudest) else None


def presentation_gain(peaks_dbfs: Iterable[float]) -> float:
    """Return the one gain a set needs, or ``0.0`` when it already fits.

    ``peaks_dbfs`` holds one sample-peak measurement per master artifact in the
    set. Silence may be ``-inf``; an empty or all-quiet set needs no gain.
    """
    loudest = max_peak_dbfs(peaks_dbfs)
    if loudest is None or loudest <= 0.0:
        return 0.0
    return PEAK_TARGET_DBFS - loudest


def normalization_gain(peak_dbfs: float | None, target_dbfs: float = PEAK_TARGET_DBFS) -> float:
    """Return the gain that brings a measured peak to ``target_dbfs``.

    ``peak_dbfs`` is the selection's sample peak after the Section cut and the
    set's presentation gain. ``None`` and ``-inf`` are digital silence and need
    no gain; a NaN is a measurement bug, not silence. The result is finite for
    every accepted peak.
    """
    if peak_dbfs is None:
        return 0.0
    peak = float(peak_dbfs)
    if math.isnan(peak):
        raise ValueError("peak must not be NaN")
    if peak == float("-inf"):
        return 0.0
    if not math.isfinite(peak):
        raise ValueError("peak must be finite")
    return target_dbfs - peak
