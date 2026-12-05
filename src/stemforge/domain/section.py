"""The Section boundary model shared by the transport and the Export Jobs.

A Section is an integer start and end on the canonical 44.1 kHz timeline. The
transport displays and edits those boundaries as ``m:ss.mmm``; a drag snaps to
10 ms, typed fields accept 1 ms, arrow keys move 10 ms, and Shift-arrow moves
100 ms. A Section is at least 100 ms long. Placement never produces an invalid
pair: a point is clamped to the nearest boundary that keeps the minimum length.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from enum import StrEnum
from typing import Final

__all__ = [
    "SECTION_ARROW_SAMPLES",
    "SECTION_DRAG_SAMPLES",
    "SECTION_MIN_SAMPLES",
    "SECTION_SAMPLE_RATE",
    "SECTION_SHIFT_ARROW_SAMPLES",
    "Section",
    "SectionEdge",
    "clamp_section",
    "format_section_time",
    "nudge_section_point",
    "parse_section_time",
    "place_section_point",
    "section_from_text",
    "section_length_samples",
]

SECTION_SAMPLE_RATE: Final = 44_100
SECTION_MIN_SAMPLES: Final = SECTION_SAMPLE_RATE * 100 // 1_000
SECTION_DRAG_SAMPLES: Final = SECTION_SAMPLE_RATE * 10 // 1_000
SECTION_ARROW_SAMPLES: Final = SECTION_DRAG_SAMPLES
SECTION_SHIFT_ARROW_SAMPLES: Final = SECTION_SAMPLE_RATE * 100 // 1_000

_CLOCK_PART = re.compile(r"^\d+(?:\.\d{1,3})?$")
_SECONDS = re.compile(r"^[+-]?(?:\d+(?:\.\d{1,3})?|\.\d{1,3})$")


class SectionEdge(StrEnum):
    """Which boundary one gesture moves."""

    IN = "in"
    OUT = "out"


@dataclass(frozen=True, slots=True)
class Section:
    """One Section's integer boundaries; the end is exclusive.

    The pair must be ordered and inside the version's timeline. The minimum
    length is enforced by placement and clamping, so a Section read from the
    session state can never be too short without also being rejected.
    """

    start_sample: int
    end_sample: int

    def __post_init__(self) -> None:
        if isinstance(self.start_sample, bool) or not isinstance(self.start_sample, int):
            raise ValueError("a Section start must be an integer sample offset")
        if isinstance(self.end_sample, bool) or not isinstance(self.end_sample, int):
            raise ValueError("a Section end must be an integer sample offset")
        if self.start_sample < 0:
            raise ValueError("a Section start must not be negative")
        if self.end_sample <= self.start_sample:
            raise ValueError("a Section end must be after its start")


def place_section_point(
    section: Section | None,
    edge: SectionEdge,
    sample: int,
    duration_samples: int,
    *,
    snap_samples: int = 0,
) -> Section | None:
    """Move one boundary, creating the Section with the opposite edge at the rim.

    A new in point leaves the out point at the version duration; a new out point
    leaves the in point at zero. The moved point is clamped so the pair stays
    inside the version and at least ``SECTION_MIN_SAMPLES`` long. A version too
    short for the minimum has no valid Section and returns ``None``.
    """
    if duration_samples < SECTION_MIN_SAMPLES:
        return None
    if snap_samples > 0:
        sample = round(sample / snap_samples) * snap_samples
    if section is None:
        if edge is SectionEdge.IN:
            start = min(max(sample, 0), duration_samples - SECTION_MIN_SAMPLES)
            return Section(start, duration_samples)
        end = min(max(sample, SECTION_MIN_SAMPLES), duration_samples)
        return Section(0, end)
    clamped = clamp_section(section, duration_samples)
    if clamped is None:
        return None
    if edge is SectionEdge.IN:
        start = min(max(sample, 0), clamped.end_sample - SECTION_MIN_SAMPLES)
        return Section(start, clamped.end_sample)
    end = min(max(sample, clamped.start_sample + SECTION_MIN_SAMPLES), duration_samples)
    return Section(clamped.start_sample, end)


def nudge_section_point(
    section: Section | None,
    edge: SectionEdge,
    delta_samples: int,
    duration_samples: int,
) -> Section | None:
    """Move one boundary by a keyboard step, creating the Section at its rim first."""
    if section is None:
        rim = 0 if edge is SectionEdge.IN else duration_samples
        section = place_section_point(None, edge, rim, duration_samples)
        if section is None:
            return None
    point = section.start_sample if edge is SectionEdge.IN else section.end_sample
    return place_section_point(section, edge, point + delta_samples, duration_samples)


def section_from_text(
    section: Section | None,
    edge: SectionEdge,
    text: str,
    duration_samples: int,
) -> Section | None:
    """Place a typed boundary and clamp it; an unreadable time keeps the last Section."""
    sample = parse_section_time(text)
    if sample is None:
        return None
    return place_section_point(section, edge, sample, duration_samples)


def clamp_section(section: Section, duration_samples: int) -> Section | None:
    """Fit a Section to a version, or reject one that cannot keep the minimum length."""
    if duration_samples < SECTION_MIN_SAMPLES:
        return None
    if section.end_sample - section.start_sample < SECTION_MIN_SAMPLES:
        return None
    start = min(max(section.start_sample, 0), duration_samples - SECTION_MIN_SAMPLES)
    end = min(max(section.end_sample, start + SECTION_MIN_SAMPLES), duration_samples)
    return Section(start, end)


def section_length_samples(section: Section) -> int:
    """The Section's length in canonical samples."""
    return section.end_sample - section.start_sample


def format_section_time(sample: int) -> str:
    """Format one boundary as ``m:ss.mmm`` (or ``h:mm:ss.mmm``)."""
    total_ms = round(sample * 1_000 / SECTION_SAMPLE_RATE)
    seconds, milliseconds = divmod(total_ms, 1_000)
    hours, remainder = divmod(seconds, 3_600)
    minutes, secs = divmod(remainder, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}.{milliseconds:03d}"
    return f"{minutes}:{secs:02d}.{milliseconds:03d}"


def parse_section_time(text: str) -> int | None:
    """Read ``m:ss.mmm``, ``h:mm:ss.mmm``, or plain seconds as samples.

    A clock value carries up to three fractional digits; a fourth is unreadable
    rather than silently rounded, because the field's contract is 1 ms. Plain
    seconds may be signed so the placement clamp can decide the nearest valid
    boundary. Every exponent, non-finite value, and malformed clock is rejected.
    """
    if not isinstance(text, str):
        return None
    value = text.strip()
    if not value:
        return None
    if ":" not in value:
        if not _SECONDS.fullmatch(value):
            return None
        try:
            seconds = float(value)
        except ValueError:
            return None
        if not math.isfinite(seconds):
            return None
        return round(seconds * SECTION_SAMPLE_RATE)
    parts = value.split(":")
    if len(parts) not in (2, 3) or any(not _CLOCK_PART.fullmatch(part) for part in parts):
        return None
    numbers = [float(part) for part in parts]
    if len(parts) == 2:
        minutes, seconds = numbers
        if seconds >= 60:
            return None
        total_seconds = minutes * 60 + seconds
    else:
        hours, minutes, seconds = numbers
        if minutes >= 60 or seconds >= 60:
            return None
        total_seconds = hours * 3_600 + minutes * 60 + seconds
    return round(total_seconds * SECTION_SAMPLE_RATE)
