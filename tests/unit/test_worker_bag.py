"""The worker's local bag loader: one-hot designations and segment fallback.

These tests inject a fake safetensors loader and bag factory, so no torch, Demucs,
weights, or network are involved. The real local bag load is exercised in the
integration layer when the pinned weights are installed.
"""

from __future__ import annotations

import io
import json
import threading
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace

import pytest

from stemforge.workers.separation import (
    _bag_weights,
    _Block,
    _load_bag,
    _progress_callback,
    _segment_frames,
    _Stop,
)

pytestmark = pytest.mark.unit


@dataclass
class _Loaded:
    sources: tuple[str, ...]


def test_a_one_member_bag_uses_demucs_all_ones_weights() -> None:
    assert _bag_weights(("vocals", "drums", "bass", "other"), ()) is None
    assert _bag_weights(("vocals", "drums", "bass", "other"), ("drums",)) is None


def test_a_four_member_bag_is_one_hot_in_the_models_own_source_order() -> None:
    # The pin's file order is drums, bass, other, vocals; the model's source
    # order is vocals, drums, bass, other. Each row selects its designated Stem.
    weights = _bag_weights(
        ("vocals", "drums", "bass", "other"),
        ("drums", "bass", "other", "vocals"),
    )

    assert weights == [
        [0.0, 1.0, 0.0, 0.0],
        [0.0, 0.0, 1.0, 0.0],
        [0.0, 0.0, 0.0, 1.0],
        [1.0, 0.0, 0.0, 0.0],
    ]


def test_a_bag_whose_designations_do_not_cover_its_sources_is_rejected() -> None:
    with pytest.raises(ValueError, match="designated"):
        _bag_weights(("vocals", "drums", "bass", "other"), ("drums", "bass"))


def test_the_bag_loader_asks_for_the_pinned_paths_and_segment() -> None:
    calls: list[object] = []

    def loader(path: Path) -> _Loaded:
        calls.append(path)
        return _Loaded(("drums", "vocals"))

    def bag_factory(models: object, weights: object, segment: object) -> object:
        calls.append((models, weights, segment))
        return object()

    bag = _load_bag(
        (Path("drums.safetensors"), Path("vocals.safetensors")),
        ("drums", "vocals"),
        loader=loader,
        bag_factory=bag_factory,
        segment=7.5,
    )

    assert bag is not None
    assert calls[:2] == [Path("drums.safetensors"), Path("vocals.safetensors")]
    models, weights, segment = calls[2]
    assert len(models) == 2
    assert weights == [[1.0, 0.0], [0.0, 1.0]]
    assert segment == 7.5


def test_a_bag_without_a_segment_uses_its_models_max_allowed_segment() -> None:
    bag = SimpleNamespace(max_allowed_segment=7.8)
    separator = SimpleNamespace(model=bag, samplerate=44_100)

    assert _segment_frames(separator) == round(7.8 * 44_100)


def test_bag_progress_advances_through_each_member_within_a_segment() -> None:
    protocol = io.StringIO()
    callback = _progress_callback(
        protocol=protocol,
        stop=_Stop(threading.Event()),
        block=_Block(index=0, start=0, length=441_000),
        blocks=1,
        audio_length=441_000,
        segment_frames=44_100,
        total_segments=10,
        total_audio_seconds=10.0,
        started=0.0,
    )

    fractions: list[float] = []
    for member in range(4):
        callback(
            {
                "state": "end",
                "segment_offset": 0,
                "audio_length": 441_000,
                "model_idx_in_bag": member,
                "models": 4,
            }
        )
        event = json.loads(protocol.getvalue().splitlines()[-1])
        fractions.append(event["fraction"])

    assert fractions == sorted(fractions)
    assert fractions[0] < fractions[1] < fractions[2] < fractions[3]
    assert fractions[-1] > 0.7
