"""The Mixer operation's input contract: roles, gains, and ordering."""

from __future__ import annotations

import logging
import math
from pathlib import Path

import pytest

from stemforge.domain.cancellation import CancelToken
from stemforge.engines.media import FfmpegTool, MixFormat, MixResult, StemMixInput

pytestmark = pytest.mark.unit

_MISSING_FFMPEG = Path("/nonexistent/ffmpeg")
_MISSING_FFPROBE = Path("/nonexistent/ffprobe")


def _input(role: str = "vocals", **overrides: object) -> StemMixInput:
    values: dict[str, object] = {
        "role": role,
        "master": Path("/cache/stems/vocals.wav"),
        "gain_db": 0.0,
        "muted": False,
        "soloed": False,
    }
    values.update(overrides)
    return StemMixInput(**values)  # type: ignore[arg-type]


def test_a_stem_mix_input_carries_the_mixer_gain_and_flags() -> None:
    channel = StemMixInput(
        role="drums",
        master=Path("/cache/stems/drums.wav"),
        gain_db=6.0,
        muted=True,
        soloed=False,
    )

    assert channel.role == "drums"
    assert channel.master == Path("/cache/stems/drums.wav")
    assert channel.gain_db == 6.0
    assert channel.muted is True
    assert channel.soloed is False


def test_a_stem_mix_input_rejects_the_instrumental_role() -> None:
    with pytest.raises(ValueError, match="instrumental"):
        _input("instrumental")


def test_a_stem_mix_input_rejects_an_unknown_role() -> None:
    with pytest.raises(ValueError, match="role"):
        _input("kazoo")


@pytest.mark.parametrize("gain", [math.nan, math.inf, -math.inf])
def test_a_stem_mix_input_rejects_a_non_finite_gain(gain: float) -> None:
    with pytest.raises(ValueError, match="gain"):
        _input(gain_db=gain)


def test_a_stem_mix_input_allows_mute_and_solo_together_so_the_engine_owns_precedence() -> None:
    channel = _input(muted=True, soloed=True)

    assert channel.muted is True
    assert channel.soloed is True


def test_the_mix_format_offers_a_suffix_for_flac_and_wav() -> None:
    assert MixFormat.FLAC.suffix == ".flac"
    assert MixFormat.WAV.suffix == ".wav"


def _mix(
    tools: FfmpegTool,
    stems: list[StemMixInput],
    *,
    presentation_gain_db: float = 0.0,
    deferred_gain_db: float = 0.0,
    dst: Path = Path("/tmp/mix.flac"),
) -> MixResult:
    return tools.mix_stems(
        stems,
        dst,
        presentation_gain_db=presentation_gain_db,
        deferred_gain_db=deferred_gain_db,
        cancel=CancelToken(),
        log=logging.getLogger("stemforge.tests.media"),
    )


def test_mix_stems_rejects_an_empty_stem_list_before_touching_ffmpeg() -> None:
    tool = FfmpegTool(ffmpeg_path=_MISSING_FFMPEG, ffprobe_path=_MISSING_FFPROBE)

    with pytest.raises(ValueError, match="at least one"):
        _mix(tool, [])


def test_mix_stems_rejects_a_duplicate_stem_role_before_touching_ffmpeg() -> None:
    tool = FfmpegTool(ffmpeg_path=_MISSING_FFMPEG, ffprobe_path=_MISSING_FFPROBE)
    stems = [_input("drums"), _input("drums")]

    with pytest.raises(ValueError, match="role"):
        _mix(tool, stems)


@pytest.mark.parametrize("gain", [math.nan, math.inf, -math.inf])
def test_mix_stems_rejects_a_non_finite_presentation_gain(gain: float) -> None:
    tool = FfmpegTool(ffmpeg_path=_MISSING_FFMPEG, ffprobe_path=_MISSING_FFPROBE)

    with pytest.raises(ValueError, match="presentation_gain_db"):
        _mix(tool, [_input("drums")], presentation_gain_db=gain)


@pytest.mark.parametrize("gain", [math.nan, math.inf, -math.inf])
def test_mix_stems_rejects_a_non_finite_deferred_gain(gain: float) -> None:
    tool = FfmpegTool(ffmpeg_path=_MISSING_FFMPEG, ffprobe_path=_MISSING_FFPROBE)

    with pytest.raises(ValueError, match="deferred_gain_db"):
        _mix(tool, [_input("drums")], deferred_gain_db=gain)
