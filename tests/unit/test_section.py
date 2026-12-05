"""The Section boundary model: samples, time fields, clamping, and nudging.

A Section is an integer start and end on the canonical 44.1 kHz timeline. These
tests pin the user-facing time format, the typed-field grammar, the minimum
length, and the way a first point defaults the opposite edge.
"""

from __future__ import annotations

import pytest

from stemforge.domain.section import (
    SECTION_ARROW_SAMPLES,
    SECTION_DRAG_SAMPLES,
    SECTION_MIN_SAMPLES,
    SECTION_SAMPLE_RATE,
    SECTION_SHIFT_ARROW_SAMPLES,
    Section,
    SectionEdge,
    clamp_section,
    format_section_time,
    nudge_section_point,
    parse_section_time,
    place_section_point,
    section_from_text,
    section_length_samples,
)

pytestmark = pytest.mark.unit

DURATION = 300 * SECTION_SAMPLE_RATE
SECOND = SECTION_SAMPLE_RATE
TEN_MS = SECTION_DRAG_SAMPLES


def test_the_section_timeline_is_sample_exact_at_the_canonical_rate() -> None:
    assert SECTION_SAMPLE_RATE == 44_100
    assert SECTION_MIN_SAMPLES == 4_410
    assert SECTION_DRAG_SAMPLES == 441
    assert SECTION_ARROW_SAMPLES == 441
    assert SECTION_SHIFT_ARROW_SAMPLES == 4_410


def test_a_section_formats_its_boundaries_to_the_millisecond() -> None:
    assert format_section_time(0) == "0:00.000"
    assert format_section_time(SECOND) == "0:01.000"
    assert format_section_time(round(62.345 * SECTION_SAMPLE_RATE)) == "1:02.345"
    assert format_section_time(round(3_661.5 * SECTION_SAMPLE_RATE)) == "1:01:01.500"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("1:02.345", round(62.345 * SECTION_SAMPLE_RATE)),
        ("62.345", round(62.345 * SECTION_SAMPLE_RATE)),
        ("1:02", 62 * SECOND),
        ("0:00.001", 44),
        ("1:01:01.500", round(3_661.5 * SECTION_SAMPLE_RATE)),
        (" 2.500 ", round(2.5 * SECTION_SAMPLE_RATE)),
    ],
)
def test_time_fields_accept_the_displayed_format_and_plain_seconds(
    text: str, expected: int
) -> None:
    assert parse_section_time(text) == expected


@pytest.mark.parametrize(
    "text",
    ["", "   ", "abc", "1:2:3:4", "1:60.000", "1:00.1234", "nan", "inf", "1..2", "1:02."],
)
def test_an_unreadable_time_is_not_a_number(text: str) -> None:
    assert parse_section_time(text) is None


def test_the_first_in_point_defaults_the_out_point_to_the_duration() -> None:
    section = place_section_point(None, SectionEdge.IN, 10 * SECOND, DURATION)

    assert section == Section(10 * SECOND, DURATION)


def test_the_first_out_point_defaults_the_in_point_to_zero() -> None:
    section = place_section_point(None, SectionEdge.OUT, 10 * SECOND, DURATION)

    assert section == Section(0, 10 * SECOND)


def test_each_edge_stays_inside_the_version_and_keeps_one_hundred_milliseconds() -> None:
    assert place_section_point(None, SectionEdge.IN, DURATION, DURATION) == Section(
        DURATION - SECTION_MIN_SAMPLES, DURATION
    )
    assert place_section_point(None, SectionEdge.OUT, 0, DURATION) == Section(
        0, SECTION_MIN_SAMPLES
    )
    assert place_section_point(None, SectionEdge.IN, -SECOND, DURATION) == Section(0, DURATION)
    assert place_section_point(None, SectionEdge.OUT, 2 * DURATION, DURATION) == Section(
        0, DURATION
    )


def test_an_existing_in_point_cannot_cross_the_out_point() -> None:
    section = Section(10 * SECOND, 20 * SECOND)

    moved = place_section_point(section, SectionEdge.IN, 30 * SECOND, DURATION)

    assert moved == Section(20 * SECOND - SECTION_MIN_SAMPLES, 20 * SECOND)


def test_an_existing_out_point_cannot_cross_the_in_point() -> None:
    section = Section(10 * SECOND, 20 * SECOND)

    moved = place_section_point(section, SectionEdge.OUT, 5 * SECOND, DURATION)

    assert moved == Section(10 * SECOND, 10 * SECOND + SECTION_MIN_SAMPLES)


def test_dragging_snaps_to_ten_milliseconds() -> None:
    assert place_section_point(
        None, SectionEdge.IN, 500, DURATION, snap_samples=SECTION_DRAG_SAMPLES
    ) == Section(441, DURATION)
    assert place_section_point(
        None, SectionEdge.IN, 1_000, DURATION, snap_samples=SECTION_DRAG_SAMPLES
    ) == Section(882, DURATION)


def test_arrow_nudges_move_ten_or_one_hundred_milliseconds() -> None:
    section = Section(10 * SECOND, 20 * SECOND)

    assert nudge_section_point(section, SectionEdge.IN, SECTION_ARROW_SAMPLES, DURATION) == (
        Section(10 * SECOND + 441, 20 * SECOND)
    )
    assert nudge_section_point(
        section, SectionEdge.OUT, -SECTION_SHIFT_ARROW_SAMPLES, DURATION
    ) == Section(10 * SECOND, 20 * SECOND - 4_410)


def test_an_arrow_on_a_ghost_handle_creates_the_section_from_the_edge() -> None:
    assert nudge_section_point(None, SectionEdge.IN, SECTION_ARROW_SAMPLES, DURATION) == Section(
        441, DURATION
    )
    assert nudge_section_point(None, SectionEdge.OUT, -SECTION_ARROW_SAMPLES, DURATION) == Section(
        0, DURATION - 441
    )


def test_a_typed_point_is_clamped_into_the_nearest_valid_section() -> None:
    section = Section(10 * SECOND, 20 * SECOND)

    assert section_from_text(section, SectionEdge.IN, "30.000", DURATION) == Section(
        20 * SECOND - SECTION_MIN_SAMPLES, 20 * SECOND
    )
    assert section_from_text(section, SectionEdge.OUT, "-1", DURATION) == Section(
        10 * SECOND, 10 * SECOND + SECTION_MIN_SAMPLES
    )


def test_an_unreadable_field_keeps_the_last_valid_section() -> None:
    section = Section(10 * SECOND, 20 * SECOND)

    assert section_from_text(section, SectionEdge.IN, "nonsense", DURATION) is None


def test_a_section_shorter_than_the_minimum_cannot_exist() -> None:
    assert clamp_section(Section(0, 100), DURATION) is None
    assert clamp_section(Section(0, SECTION_MIN_SAMPLES), DURATION) == Section(
        0, SECTION_MIN_SAMPLES
    )


def test_a_clamped_section_stays_inside_a_shorter_version() -> None:
    assert clamp_section(Section(0, 500 * SECOND), DURATION) == Section(0, DURATION)
    assert clamp_section(Section(299 * SECOND, 500 * SECOND), DURATION) == Section(
        299 * SECOND, DURATION
    )
    assert clamp_section(Section(500 * SECOND, 600 * SECOND), DURATION) == Section(
        DURATION - SECTION_MIN_SAMPLES, DURATION
    )
    assert section_length_samples(Section(10 * SECOND, 10 * SECOND + 4_410)) == 4_410
