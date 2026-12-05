"""The Waveform sidecar contract: schema, bucket count, and parsing rules."""

from __future__ import annotations

import math

import pytest

from stemforge.domain.waveform import (
    WAVEFORM_BUCKET_COUNT,
    WAVEFORM_SCHEMA_VERSION,
    Waveform,
    parse_waveform_document,
    waveform_document,
    waveform_role,
    waveform_sidecar_name,
)

pytestmark = pytest.mark.unit


def _peaks(value: float = 0.5) -> tuple[float, ...]:
    return (value,) * WAVEFORM_BUCKET_COUNT


def _document(**overrides: object) -> dict[str, object]:
    payload = waveform_document(Waveform(duration_s=12.5, peaks=_peaks()))
    payload.update(overrides)
    return payload


def test_the_sidecar_contract_pins_its_schema_and_exactly_one_thousand_buckets() -> None:
    """A silent change to the drawing seam or the schema must fail here."""
    assert WAVEFORM_SCHEMA_VERSION == 1
    assert WAVEFORM_BUCKET_COUNT == 1_000


def test_a_waveform_document_round_trips_through_the_parser() -> None:
    document = waveform_document(Waveform(duration_s=12.5, peaks=_peaks(0.75)))

    parsed = parse_waveform_document(document)

    assert parsed == Waveform(duration_s=12.5, peaks=_peaks(0.75))


def test_the_document_rounds_linear_peaks_to_four_decimals() -> None:
    document = waveform_document(Waveform(duration_s=1.0, peaks=_peaks(0.12345678)))

    assert document["peaks"][0] == 0.1235


def test_the_sidecar_names_follow_the_output_role() -> None:
    assert waveform_sidecar_name("original") == "original_waveform.json"
    assert waveform_role("original") == "original_waveform"
    assert waveform_sidecar_name("vocals") == "vocals_waveform.json"
    assert waveform_role("vocals") == "vocals_waveform"


@pytest.mark.parametrize(
    "payload",
    [
        None,
        [],
        {"schema_version": 1},
        _document(schema_version=2),
        _document(buckets=999),
        _document(duration_s=float("inf")),
        _document(duration_s=-1.0),
        _document(peaks=[0.0] * 999),
        _document(peaks=[0.0] * 1001),
        _document(peaks="not a list"),
        _document(peaks=[float("nan")] * WAVEFORM_BUCKET_COUNT),
    ],
)
def test_an_invalid_document_parses_to_none(payload: object) -> None:
    assert parse_waveform_document(payload) is None


def test_negative_and_non_finite_peaks_are_rejected() -> None:
    payload = _document(peaks=[0.0] * WAVEFORM_BUCKET_COUNT)
    payload["peaks"][5] = -0.1
    assert parse_waveform_document(payload) is None

    payload["peaks"][5] = math.inf
    assert parse_waveform_document(payload) is None


def test_building_a_document_refuses_a_wrong_bucket_count() -> None:
    with pytest.raises(ValueError, match="exactly 1000 peaks"):
        waveform_document(Waveform(duration_s=1.0, peaks=(0.5,) * 999))
