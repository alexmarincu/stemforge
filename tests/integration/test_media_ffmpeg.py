"""Integration: the FFmpeg media adapter against fixtures generated at test time.

Every audio file in this module is produced by the real ``ffmpeg`` in a session
temporary directory; the repository commits no binary audio.
Assertions are structural (codec, rate, channels, duration, peak, tags) rather
than byte hashes, so FFmpeg build differences stay out of the contract.
"""

from __future__ import annotations

import json
import logging
import math
import re
import struct
import subprocess
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path

import pytest

from stemforge import errors
from stemforge.domain.cancellation import CancelToken
from stemforge.domain.section import Section
from stemforge.domain.waveform import WAVEFORM_BUCKET_COUNT
from stemforge.engines.media import (
    CanonicalMetadata,
    ExportFormat,
    FfmpegTool,
    MediaInfo,
    MixFormat,
    StemMixInput,
)
from stemforge.platform import binaries, process

pytestmark = pytest.mark.integration

DURATION_TOLERANCE_S = 0.050


# --- Fixture factory -------------------------------------------------------


@dataclass(frozen=True)
class Fixtures:
    """Paths to the audio fixtures, all generated once per session."""

    root: Path
    stereo_44100_1s: Path
    stereo_44100_3s: Path
    ramp_44100_3s: Path
    stereo_48000_3s: Path
    mono_44100_3s: Path
    three_channel_44100_3s: Path
    silence_44100_1s: Path
    clipped_f32_44100_1s: Path
    asymmetric_44100_1s: Path
    tail_spike_44100_1s: Path
    tiny_44100_5ms: Path
    stem_a: Path
    stem_b: Path
    stem_c: Path
    instrumental_44100_1s: Path
    long_8000_60s: Path
    too_long_8000_1801s: Path
    mp3_native: Path
    flac_native: Path
    cover_png: Path
    video_only_mp4: Path
    truncated_wav: Path
    truncated_flac: Path
    unknown_codec_wav: Path
    random_bytes: Path


@pytest.fixture(scope="session")
def ffmpeg() -> Path:
    try:
        return binaries.ffmpeg()
    except FileNotFoundError as error:
        pytest.fail(f"ffmpeg is required for this layer and was not found: {error}")


@pytest.fixture(scope="session")
def ffprobe() -> Path:
    try:
        return binaries.ffprobe()
    except FileNotFoundError as error:
        pytest.fail(f"ffprobe is required for this layer and was not found: {error}")


@pytest.fixture(scope="session")
def tool(ffmpeg: Path, ffprobe: Path) -> FfmpegTool:
    return FfmpegTool(ffmpeg_path=ffmpeg, ffprobe_path=ffprobe)


@pytest.fixture(scope="session")
def fixtures(tmp_path_factory: pytest.TempPathFactory, ffmpeg: Path) -> Fixtures:
    root = tmp_path_factory.mktemp("media-fixtures")
    stereo = "sin(2*PI*440*t)|sin(2*PI*440*t)"
    ramp = "0.25*t|0.25*t"

    def wav(
        name: str,
        *,
        expression: str,
        rate: int,
        channels: str,
        duration: float,
        codec: str = "pcm_s16le",
    ) -> Path:
        target = root / name
        _run(
            ffmpeg,
            "-v",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            f"aevalsrc={expression}:s={rate}:d={duration}:c={channels}",
            "-c:a",
            codec,
            target,
        )
        return target

    stereo_44100_3s = wav(
        "stereo-44100-3s.wav",
        expression=stereo,
        rate=44_100,
        channels="stereo",
        duration=3,
    )
    cover = root / "cover.png"
    _run(
        ffmpeg,
        "-v",
        "error",
        "-y",
        "-f",
        "lavfi",
        "-i",
        "color=c=red:s=64x64:d=1",
        "-frames:v",
        "1",
        cover,
    )

    mp3 = root / "native-tagged.mp3"
    _run(
        ffmpeg,
        "-v",
        "error",
        "-y",
        "-i",
        stereo_44100_3s,
        "-c:a",
        "libmp3lame",
        "-b:a",
        "192k",
        "-id3v2_version",
        "3",
        *_tags(_full_tags()),
        mp3,
    )

    flac = root / "native-tagged.flac"
    _run(
        ffmpeg,
        "-v",
        "error",
        "-y",
        "-i",
        stereo_44100_3s,
        "-i",
        cover,
        "-map",
        "0:a:0",
        "-map",
        "1:v:0",
        "-c:a",
        "flac",
        "-sample_fmt",
        "s32",
        "-bits_per_raw_sample",
        "24",
        "-c:v",
        "copy",
        "-disposition:v",
        "attached_pic",
        *_tags(_full_tags()),
        flac,
    )

    video = root / "video-only.mp4"
    _run(
        ffmpeg,
        "-v",
        "error",
        "-y",
        "-f",
        "lavfi",
        "-i",
        "color=c=black:s=64x64:d=1",
        "-c:v",
        "mpeg4",
        "-pix_fmt",
        "yuv420p",
        video,
    )

    truncated = root / "truncated.wav"
    truncated.write_bytes(stereo_44100_3s.read_bytes()[:36])

    complete_flac = root / "complete.flac"
    _run(ffmpeg, "-v", "error", "-y", "-i", stereo_44100_3s, "-c:a", "flac", complete_flac)
    truncated_flac = root / "truncated.flac"
    payload = complete_flac.read_bytes()
    truncated_flac.write_bytes(payload[: len(payload) // 2])

    unknown_codec = root / "unknown-codec.wav"
    payload = bytearray(stereo_44100_3s.read_bytes())
    struct.pack_into("<H", payload, 20, 0)  # the WAVE format tag becomes unknown
    unknown_codec.write_bytes(payload)

    random_bytes = root / "random.wav"
    random_bytes.write_bytes(bytes(range(256)) * 32)

    return Fixtures(
        root=root,
        stereo_44100_1s=wav(
            "stereo-44100-1s.wav",
            expression=stereo,
            rate=44_100,
            channels="stereo",
            duration=1,
        ),
        stereo_44100_3s=stereo_44100_3s,
        ramp_44100_3s=wav(
            "ramp-44100-3s.wav",
            expression=ramp,
            rate=44_100,
            channels="stereo",
            duration=3,
            codec="pcm_f32le",
        ),
        stereo_48000_3s=wav(
            "stereo-48000-3s.wav",
            expression=stereo,
            rate=48_000,
            channels="stereo",
            duration=3,
        ),
        mono_44100_3s=wav(
            "mono-44100-3s.wav",
            expression="sin(2*PI*440*t)",
            rate=44_100,
            channels="mono",
            duration=3,
        ),
        three_channel_44100_3s=wav(
            "three-channel-44100-3s.wav",
            expression="0.3*sin(2*PI*440*t)|0.2*sin(2*PI*550*t)|0.1*sin(2*PI*660*t)",
            rate=44_100,
            channels="3.0",
            duration=3,
        ),
        silence_44100_1s=wav(
            "silence-44100-1s.wav",
            expression="0",
            rate=44_100,
            channels="stereo",
            duration=1,
        ),
        clipped_f32_44100_1s=wav(
            "clipped-44100-1s.wav",
            expression="2*sin(2*PI*440*t)|2*sin(2*PI*440*t)",
            rate=44_100,
            channels="stereo",
            duration=1,
            codec="pcm_f32le",
        ),
        asymmetric_44100_1s=wav(
            "asymmetric-44100-1s.wav",
            expression="0.1*sin(2*PI*440*t)|0.8*sin(2*PI*440*t)",
            rate=44_100,
            channels="stereo",
            duration=1,
            codec="pcm_f32le",
        ),
        tail_spike_44100_1s=wav(
            "tail-spike-44100-1s.wav",
            expression="0.9*sin(2*PI*440*t)*gte(t\\,0.998)|0.9*sin(2*PI*440*t)*gte(t\\,0.998)",
            rate=44_100,
            channels="stereo",
            duration=1,
            codec="pcm_f32le",
        ),
        tiny_44100_5ms=wav(
            "tiny-44100-5ms.wav",
            expression="0.5*sin(2*PI*440*t)|0.5*sin(2*PI*440*t)",
            rate=44_100,
            channels="stereo",
            duration=0.005,
            codec="pcm_f32le",
        ),
        stem_a=wav(
            "stem-a.wav",
            expression="0.4*sin(2*PI*440*t)|0.4*sin(2*PI*440*t)",
            rate=44_100,
            channels="stereo",
            duration=1,
            codec="pcm_f32le",
        ),
        stem_b=wav(
            "stem-b.wav",
            expression="0.3*sin(2*PI*550*t)|0.3*sin(2*PI*550*t)",
            rate=44_100,
            channels="stereo",
            duration=1,
            codec="pcm_f32le",
        ),
        stem_c=wav(
            "stem-c.wav",
            expression="0.2*sin(2*PI*660*t)|0.2*sin(2*PI*660*t)",
            rate=44_100,
            channels="stereo",
            duration=1,
            codec="pcm_f32le",
        ),
        instrumental_44100_1s=wav(
            "instrumental-44100-1s.wav",
            expression=(
                "0.4*sin(2*PI*440*t)+0.3*sin(2*PI*550*t)+0.2*sin(2*PI*660*t)"
                "|0.4*sin(2*PI*440*t)+0.3*sin(2*PI*550*t)+0.2*sin(2*PI*660*t)"
            ),
            rate=44_100,
            channels="stereo",
            duration=1,
            codec="pcm_f32le",
        ),
        long_8000_60s=wav(
            "long-8000-60s.wav",
            expression="sin(2*PI*440*t)",
            rate=8_000,
            channels="mono",
            duration=60,
        ),
        too_long_8000_1801s=wav(
            "too-long-8000-1801s.wav",
            expression="0",
            rate=8_000,
            channels="mono",
            duration=1801,
        ),
        mp3_native=mp3,
        flac_native=flac,
        cover_png=cover,
        video_only_mp4=video,
        truncated_wav=truncated,
        truncated_flac=truncated_flac,
        unknown_codec_wav=unknown_codec,
        random_bytes=random_bytes,
    )


def _full_tags() -> dict[str, str]:
    return {
        "title": "Fixture Title",
        "artist": "Fixture Artist",
        "album": "Fixture Album",
        "album_artist": "Fixture Album Artist",
        "track": "3",
        "disc": "1",
        "date": "2024",
        "genre": "Test",
        "comment": "Fixture comment",
        "composer": "Fixture Composer",
        "copyright": "Fixture Copyright",
    }


def _tags(tags: dict[str, str]) -> Iterator[str]:
    for key, value in tags.items():
        yield "-metadata"
        yield f"{key}={value}"


def _run(executable: Path, *arguments: object) -> None:
    proc = subprocess.run(
        [str(executable), *(str(argument) for argument in arguments)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr


def _probe_json(ffprobe: Path, path: Path) -> dict[str, object]:
    proc = subprocess.run(
        [
            str(ffprobe),
            "-v",
            "error",
            "-print_format",
            "json",
            "-show_format",
            "-show_streams",
            str(path),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    payload = json.loads(proc.stdout)
    assert isinstance(payload, dict)
    return payload


def _audio_stream(payload: dict[str, object]) -> dict[str, object]:
    streams = payload["streams"]
    assert isinstance(streams, list)
    for stream in streams:
        assert isinstance(stream, dict)
        if stream.get("codec_type") == "audio":
            return stream
    raise AssertionError("no audio stream")


def _has_attached_picture(payload: dict[str, object]) -> bool:
    streams = payload["streams"]
    assert isinstance(streams, list)
    return any(
        isinstance(stream, dict)
        and stream.get("codec_type") == "video"
        and isinstance(stream.get("disposition"), dict)
        and stream["disposition"].get("attached_pic") == 1
        for stream in streams
    )


def _read_samples(ffmpeg: Path, path: Path) -> tuple[float, ...]:
    proc = subprocess.run(
        [str(ffmpeg), "-v", "error", "-i", str(path), "-f", "f32le", "-"],
        capture_output=True,
        check=False,
    )
    assert proc.returncode == 0
    count = len(proc.stdout) // 4
    return struct.unpack(f"<{count}f", proc.stdout[: count * 4])


def _sample_peak_dbfs(samples: Sequence[float]) -> float:
    peak = max((abs(sample) for sample in samples), default=0.0)
    return 20 * math.log10(peak) if peak > 0.0 else float("-inf")


def _peak_dbfs(ffmpeg: Path, path: Path) -> float:
    proc = subprocess.run(
        [
            str(ffmpeg),
            "-hide_banner",
            "-nostats",
            "-i",
            str(path),
            "-af",
            "astats",
            "-f",
            "null",
            "-",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    values = re.findall(r"Peak level dB:\s*(-inf|-?\d+(?:\.\d+)?)", proc.stderr)
    assert values, proc.stderr
    return max(float("-inf") if value == "-inf" else float(value) for value in values)


def _assert_duration(actual: float, expected: float) -> None:
    assert abs(actual - expected) <= DURATION_TOLERANCE_S, (actual, expected)


def _assert_empty(directory: Path) -> None:
    assert list(directory.iterdir()) == []


def _assert_coded(error: pytest.ExceptionInfo[errors.StemForgeError], code: str) -> None:
    assert error.value.code == code


def _mix_input(
    role: str,
    master: Path,
    *,
    gain_db: float = 0.0,
    muted: bool = False,
    soloed: bool = False,
) -> StemMixInput:
    return StemMixInput(
        role=role,
        master=master,
        gain_db=gain_db,
        muted=muted,
        soloed=soloed,
    )


def _assert_samples_match(
    tool: FfmpegTool, actual: Path, expected: Path, tolerance: float = 1e-3
) -> None:
    _assert_sample_tuple_match(tool, actual, _read_samples(_ffmpeg_of(tool), expected), tolerance)


def _assert_sample_tuple_match(
    tool: FfmpegTool,
    actual: Path,
    expected: tuple[float, ...],
    tolerance: float = 1e-3,
) -> None:
    samples = _read_samples(_ffmpeg_of(tool), actual)
    assert len(samples) == len(expected)
    assert max(abs(a - b) for a, b in zip(samples, expected, strict=False)) <= tolerance


def _summed_stems(tool: FfmpegTool, fixtures: Fixtures, *roles: str) -> tuple[float, ...]:
    masters = {"drums": fixtures.stem_a, "bass": fixtures.stem_b, "other": fixtures.stem_c}
    parts = [_read_samples(_ffmpeg_of(tool), masters[role]) for role in roles]
    return tuple(sum(values) for values in zip(*parts, strict=True))


def _assert_no_partials(directory: Path) -> None:
    assert list(directory.glob("*.partial.*")) == []


@pytest.fixture
def out_dir(tmp_path: Path) -> Path:
    directory = tmp_path / "out"
    directory.mkdir()
    return directory


# --- probe -----------------------------------------------------------------


def test_probe_reports_the_audio_stream_and_container(tool: FfmpegTool, fixtures: Fixtures) -> None:
    info = tool.probe(fixtures.stereo_48000_3s)

    assert isinstance(info, MediaInfo)
    assert info.codec == "pcm_s16le"
    assert info.sample_rate == 48_000
    assert info.channels == 2
    assert info.format == "wav"
    _assert_duration(info.duration_s, 3.0)


def test_probe_returns_container_tags(tool: FfmpegTool, fixtures: Fixtures) -> None:
    info = tool.probe(fixtures.mp3_native)

    assert info.codec == "mp3"
    assert info.tags["title"] == "Fixture Title"
    assert info.tags["artist"] == "Fixture Artist"


def test_probe_rejects_a_video_without_audio(tool: FfmpegTool, fixtures: Fixtures) -> None:
    with pytest.raises(errors.StemForgeError) as error:
        tool.probe(fixtures.video_only_mp4)

    _assert_coded(error, errors.IMPORT_NO_AUDIO_STREAM)


def test_probe_rejects_random_bytes(tool: FfmpegTool, fixtures: Fixtures) -> None:
    with pytest.raises(errors.StemForgeError) as error:
        tool.probe(fixtures.random_bytes)

    _assert_coded(error, errors.MEDIA_PROBE_FAILED)


def test_decode_uses_the_canonical_format(
    tool: FfmpegTool, fixtures: Fixtures, out_dir: Path
) -> None:
    result = tool.decode_canonical(
        fixtures.stereo_44100_3s,
        out_dir / "canonical.wav",
        cancel=CancelToken(),
        log=_logger(),
    )

    info = tool.probe(result.path)
    assert info.codec == "pcm_f32le"
    assert info.sample_rate == 44_100
    assert info.channels == 2
    assert info.format == "wav"
    _assert_duration(info.duration_s, 3.0)
    _assert_duration(result.duration_s, 3.0)
    assert result.downmixed is False
    # WAV writers never carry the source's comment tag as an ICMT chunk.
    assert b"ICMT" not in result.path.read_bytes()
    assert not (out_dir / "canonical.partial.wav").exists()


def test_decode_resamples_48000_to_44100(
    tool: FfmpegTool, fixtures: Fixtures, out_dir: Path
) -> None:
    result = tool.decode_canonical(
        fixtures.stereo_48000_3s,
        out_dir / "canonical.wav",
        cancel=CancelToken(),
        log=_logger(),
    )

    info = tool.probe(result.path)
    assert info.sample_rate == 44_100
    assert info.channels == 2
    _assert_duration(info.duration_s, 3.0)
    _assert_duration(result.duration_s, 3.0)


def test_decode_duplicates_mono_to_dual_mono(
    tool: FfmpegTool, fixtures: Fixtures, out_dir: Path
) -> None:
    result = tool.decode_canonical(
        fixtures.mono_44100_3s,
        out_dir / "canonical.wav",
        cancel=CancelToken(),
        log=_logger(),
    )

    assert tool.probe(result.path).channels == 2
    samples = _read_samples(_ffmpeg_of(tool), result.path)
    left = samples[0::2]
    right = samples[1::2]
    assert max(abs(a - b) for a, b in zip(left, right, strict=False)) <= 1e-6


def test_decode_downmixes_more_than_two_channels(
    tool: FfmpegTool, fixtures: Fixtures, out_dir: Path
) -> None:
    result = tool.decode_canonical(
        fixtures.three_channel_44100_3s,
        out_dir / "canonical.wav",
        cancel=CancelToken(),
        log=_logger(),
    )

    assert result.downmixed is True
    info = tool.probe(result.path)
    assert info.channels == 2
    assert info.sample_rate == 44_100


# --- decode policy: cap, errors, cancellation, command shape ---------------


def test_decode_rejects_sources_over_the_thirty_minute_cap(
    tool: FfmpegTool, fixtures: Fixtures, out_dir: Path
) -> None:
    with pytest.raises(errors.StemForgeError) as error:
        tool.decode_canonical(
            fixtures.too_long_8000_1801s,
            out_dir / "canonical.wav",
            cancel=CancelToken(),
            log=_logger(),
        )

    _assert_coded(error, errors.IMPORT_TOO_LONG)
    assert error.value.detail is not None
    assert "1801" in error.value.detail
    _assert_empty(out_dir)


def test_a_truncated_wav_fails_the_probe_and_leaves_no_artifact(
    tool: FfmpegTool, fixtures: Fixtures, out_dir: Path
) -> None:
    with pytest.raises(errors.StemForgeError) as error:
        tool.decode_canonical(
            fixtures.truncated_wav,
            out_dir / "canonical.wav",
            cancel=CancelToken(),
            log=_logger(),
        )

    _assert_coded(error, errors.MEDIA_PROBE_FAILED)
    _assert_empty(out_dir)


def test_a_truncated_flac_fails_validation_and_leaves_no_artifact(
    tool: FfmpegTool, fixtures: Fixtures, out_dir: Path
) -> None:
    with pytest.raises(errors.StemForgeError) as error:
        tool.decode_canonical(
            fixtures.truncated_flac,
            out_dir / "canonical.wav",
            cancel=CancelToken(),
            log=_logger(),
        )

    _assert_coded(error, errors.MEDIA_VALIDATION_FAILED)
    _assert_empty(out_dir)


def test_a_corrupt_wav_fails_the_decode_and_leaves_no_artifact(
    tool: FfmpegTool, fixtures: Fixtures, out_dir: Path
) -> None:
    with pytest.raises(errors.StemForgeError) as error:
        tool.decode_canonical(
            fixtures.unknown_codec_wav,
            out_dir / "canonical.wav",
            cancel=CancelToken(),
            log=_logger(),
        )

    _assert_coded(error, errors.DECODE_FAILED)
    _assert_empty(out_dir)


def test_a_cancelled_decode_leaves_neither_partial_nor_output(
    tool: FfmpegTool, fixtures: Fixtures, out_dir: Path
) -> None:
    token = _CancelAfter(checks=3)

    with pytest.raises(errors.JobCancelled):
        tool.decode_canonical(
            fixtures.long_8000_60s,
            out_dir / "canonical.wav",
            cancel=token,
            log=_logger(),
        )

    _assert_empty(out_dir)


def test_a_pre_cancelled_decode_never_starts_ffmpeg(
    tool: FfmpegTool, fixtures: Fixtures, out_dir: Path
) -> None:
    token = CancelToken()
    token.cancel()

    with pytest.raises(errors.JobCancelled):
        tool.decode_canonical(
            fixtures.stereo_44100_3s,
            out_dir / "canonical.wav",
            cancel=token,
            log=_logger(),
        )

    _assert_empty(out_dir)


def test_decode_omits_the_normalizers_for_a_canonical_source(
    tool: FfmpegTool, fixtures: Fixtures, out_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = _record_ffmpeg_calls(monkeypatch, tool)

    tool.decode_canonical(
        fixtures.stereo_44100_3s,
        out_dir / "canonical.wav",
        cancel=CancelToken(),
        log=_logger(),
    )

    argv = calls[-1]
    for flag in ("-af", "-ac", "-ar"):
        assert flag not in argv


def test_decode_uses_soxr_exactly_when_the_build_provides_it(
    tool: FfmpegTool, fixtures: Fixtures, out_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = _record_ffmpeg_calls(monkeypatch, tool)

    tool.decode_canonical(
        fixtures.stereo_48000_3s,
        out_dir / "canonical.wav",
        cancel=CancelToken(),
        log=_logger(),
    )

    argv = calls[-1]
    assert "-ac" in argv
    assert argv[argv.index("-ac") + 1] == "2"
    assert "-ar" in argv
    assert argv[argv.index("-ar") + 1] == "44100"
    if tool.supports_soxr():
        assert "-af" in argv
        assert "resampler=soxr" in argv[argv.index("-af") + 1]
    else:
        assert "-af" not in argv


# --- metadata and cover ----------------------------------------------------


def test_extract_metadata_maps_every_record_field(tool: FfmpegTool, fixtures: Fixtures) -> None:
    metadata = tool.extract_metadata(fixtures.flac_native)

    assert metadata.title == "Fixture Title"
    assert metadata.artist == "Fixture Artist"
    assert metadata.album == "Fixture Album"
    assert metadata.album_artist == "Fixture Album Artist"
    assert metadata.track == "3"
    assert metadata.disc == "1"
    assert metadata.date == "2024"
    assert metadata.genre == "Test"
    assert metadata.comment == "Fixture comment"
    assert metadata.composer == "Fixture Composer"
    assert metadata.copyright == "Fixture Copyright"
    assert metadata.cover_path is None
    _assert_duration(metadata.duration_s, 3.0)
    assert metadata.sample_rate == 44_100
    assert metadata.channels == 2


def test_extract_metadata_defaults_to_empty_tags_for_an_untagged_source(
    tool: FfmpegTool, fixtures: Fixtures
) -> None:
    metadata = tool.extract_metadata(fixtures.stereo_44100_3s)

    assert metadata.title == ""
    assert metadata.artist == ""
    assert metadata.tags() == {}
    _assert_duration(metadata.duration_s, 3.0)


def test_extract_cover_writes_the_embedded_picture(
    tool: FfmpegTool, fixtures: Fixtures, tmp_path: Path
) -> None:
    target_dir = tmp_path / "source"

    cover = tool.extract_cover(fixtures.flac_native, target_dir)

    assert cover is not None
    assert cover == target_dir / "cover.png"
    assert cover.is_file()
    assert cover.stat().st_size > 0
    assert _probe_json(_ffprobe_of(tool), cover)["format"] is not None


def test_extract_cover_returns_none_without_a_picture(
    tool: FfmpegTool, fixtures: Fixtures, tmp_path: Path
) -> None:
    target_dir = tmp_path / "source"

    assert tool.extract_cover(fixtures.mp3_native, target_dir) is None
    assert tool.extract_cover(fixtures.stereo_44100_3s, target_dir) is None
    assert not target_dir.exists() or list(target_dir.iterdir()) == []


# --- preview ---------------------------------------------------------------


def test_preview_is_mp3_192_with_title_and_artist_only(
    tool: FfmpegTool, fixtures: Fixtures, out_dir: Path
) -> None:
    target = out_dir / "original.mp3"

    tool.encode_preview(
        fixtures.flac_native,
        target,
        gain_db=0.0,
        title="Preview Title",
        artist="Preview Artist",
        cancel=CancelToken(),
        log=_logger(),
    )

    info = tool.probe(target)
    assert info.codec == "mp3"
    assert info.sample_rate == 44_100
    assert info.channels == 2
    assert info.bit_rate == 192_000
    _assert_duration(info.duration_s, 3.0)
    assert info.tags["title"] == "Preview Title"
    assert info.tags["artist"] == "Preview Artist"
    assert "album" not in info.tags
    assert not _has_attached_picture(_probe_json(_ffprobe_of(tool), target))
    assert not (out_dir / "original.partial.mp3").exists()


def test_preview_applies_the_presentation_gain_without_clipping(
    tool: FfmpegTool, fixtures: Fixtures, out_dir: Path
) -> None:
    unity = out_dir / "unity.mp3"
    attenuated = out_dir / "attenuated.mp3"
    common = {"title": "", "artist": "", "log": _logger()}

    tool.encode_preview(
        fixtures.stereo_44100_1s, unity, gain_db=0.0, cancel=CancelToken(), **common
    )
    tool.encode_preview(
        fixtures.stereo_44100_1s, attenuated, gain_db=-6.0, cancel=CancelToken(), **common
    )

    unity_peak = _peak_dbfs(_ffmpeg_of(tool), unity)
    attenuated_peak = _peak_dbfs(_ffmpeg_of(tool), attenuated)
    assert attenuated_peak <= 0.0
    assert abs((unity_peak - attenuated_peak) - 6.0) <= 0.1
    assert max(abs(sample) for sample in _read_samples(_ffmpeg_of(tool), attenuated)) <= 1.0


def test_a_cancelled_preview_leaves_no_partial(
    tool: FfmpegTool, fixtures: Fixtures, out_dir: Path
) -> None:
    token = _CancelAfter(checks=3)

    with pytest.raises(errors.JobCancelled):
        tool.encode_preview(
            fixtures.long_8000_60s,
            out_dir / "original.mp3",
            gain_db=0.0,
            title="",
            artist="",
            cancel=token,
            log=_logger(),
        )

    _assert_empty(out_dir)


# --- export ----------------------------------------------------------------


def _export_metadata(fixtures: Fixtures) -> CanonicalMetadata:
    return CanonicalMetadata(
        title="Fixture Title",
        artist="Fixture Artist",
        album="Fixture Album",
        album_artist="Fixture Album Artist",
        track="3",
        disc="1",
        date="2024",
        genre="Test",
        comment="Fixture comment",
        composer="Fixture Composer",
        copyright="Fixture Copyright",
        duration_s=3.0,
        sample_rate=44_100,
        channels=2,
    )


def test_export_wav24_carries_info_tags_and_no_cover(
    tool: FfmpegTool, fixtures: Fixtures, out_dir: Path
) -> None:
    target = out_dir / "export.wav"

    tool.encode_export(
        fixtures.stereo_44100_3s,
        target,
        fmt=ExportFormat.WAV24,
        metadata=_export_metadata(fixtures),
        gain_db=0.0,
        cover=fixtures.cover_png,
        cancel=CancelToken(),
        log=_logger(),
    )

    document = _probe_json(_ffprobe_of(tool), target)
    info = tool.probe(target)
    assert info.codec == "pcm_s24le"
    assert info.bit_depth == 24
    assert info.format == "wav"
    assert info.sample_rate == 44_100
    assert info.channels == 2
    _assert_duration(info.duration_s, 3.0)
    assert not _has_attached_picture(document)
    for key in ("title", "artist", "album", "track", "date", "genre", "copyright"):
        assert info.tags[key] == _export_metadata(fixtures).tags()[key]
    # WAV comment tags are not written, so no ICMT INFO chunk.
    assert "comment" not in info.tags
    assert b"ICMT" not in target.read_bytes()
    assert not (out_dir / "export.partial.wav").exists()


def test_export_flac24_carries_all_tags_and_the_cover(
    tool: FfmpegTool, fixtures: Fixtures, out_dir: Path
) -> None:
    target = out_dir / "export.flac"

    tool.encode_export(
        fixtures.stereo_44100_3s,
        target,
        fmt=ExportFormat.FLAC24,
        metadata=_export_metadata(fixtures),
        gain_db=0.0,
        cover=fixtures.cover_png,
        cancel=CancelToken(),
        log=_logger(),
    )

    document = _probe_json(_ffprobe_of(tool), target)
    info = tool.probe(target)
    assert info.codec == "flac"
    assert info.bit_depth == 24
    assert info.format == "flac"
    _assert_duration(info.duration_s, 3.0)
    assert _has_attached_picture(document)
    for key, value in _export_metadata(fixtures).tags().items():
        assert info.tags[key] == value


def test_export_mp3_320_carries_all_tags_and_the_cover(
    tool: FfmpegTool, fixtures: Fixtures, out_dir: Path
) -> None:
    target = out_dir / "export.mp3"

    tool.encode_export(
        fixtures.stereo_44100_3s,
        target,
        fmt=ExportFormat.MP3_320,
        metadata=_export_metadata(fixtures),
        gain_db=0.0,
        cover=fixtures.cover_png,
        cancel=CancelToken(),
        log=_logger(),
    )

    document = _probe_json(_ffprobe_of(tool), target)
    info = tool.probe(target)
    assert info.codec == "mp3"
    assert info.bit_rate == 320_000
    assert info.format == "mp3"
    _assert_duration(info.duration_s, 3.0)
    assert _has_attached_picture(document)
    for key, value in _export_metadata(fixtures).tags().items():
        assert info.tags[key] == value


def test_export_with_a_missing_cover_fails_without_an_artifact(
    tool: FfmpegTool, fixtures: Fixtures, out_dir: Path, tmp_path: Path
) -> None:
    with pytest.raises(errors.StemForgeError) as error:
        tool.encode_export(
            fixtures.stereo_44100_3s,
            out_dir / "export.flac",
            fmt=ExportFormat.FLAC24,
            metadata=CanonicalMetadata(title="Export"),
            gain_db=0.0,
            cover=tmp_path / "missing.png",
            cancel=CancelToken(),
            log=_logger(),
        )

    _assert_coded(error, errors.MEDIA_ENCODE_FAILED)
    _assert_empty(out_dir)


def test_export_applies_gain_so_no_sample_exceeds_full_scale(
    tool: FfmpegTool, fixtures: Fixtures, out_dir: Path
) -> None:
    source_peak = _measured_peaks(tool, fixtures.clipped_f32_44100_1s).peak_dbfs
    target = out_dir / "export.wav"

    tool.encode_export(
        fixtures.clipped_f32_44100_1s,
        target,
        fmt=ExportFormat.WAV24,
        metadata=CanonicalMetadata(title="Clipped"),
        gain_db=-7.0,
        cover=None,
        cancel=CancelToken(),
        log=_logger(),
    )

    peak = _peak_dbfs(_ffmpeg_of(tool), target)
    assert source_peak > 0.0
    assert peak <= 0.0
    assert abs(peak - (source_peak - 7.0)) <= 0.1
    assert max(abs(sample) for sample in _read_samples(_ffmpeg_of(tool), target)) <= 1.0


def test_export_encodes_without_normalization_at_zero_gain(
    tool: FfmpegTool, fixtures: Fixtures, out_dir: Path
) -> None:
    target = out_dir / "export.flac"

    tool.encode_export(
        fixtures.stereo_44100_1s,
        target,
        fmt=ExportFormat.FLAC24,
        metadata=CanonicalMetadata(),
        gain_db=0.0,
        cover=None,
        cancel=CancelToken(),
        log=_logger(),
    )

    source_peak = _peak_dbfs(_ffmpeg_of(tool), fixtures.stereo_44100_1s)
    assert abs(_peak_dbfs(_ffmpeg_of(tool), target) - source_peak) <= 0.1


@pytest.mark.parametrize(
    ("fmt", "codec", "bit_depth"),
    [
        (ExportFormat.WAV24, "pcm_s24le", 24),
        (ExportFormat.FLAC24, "flac", 24),
    ],
)
def test_a_section_export_is_sample_accurate_and_applies_gain_after_the_cut(
    tool: FfmpegTool,
    fixtures: Fixtures,
    out_dir: Path,
    fmt: ExportFormat,
    codec: str,
    bit_depth: int,
) -> None:
    start, end = 22_050, 55_125
    gain_db = -6.0
    target = out_dir / f"section{fmt.suffix}"
    source = _read_samples(_ffmpeg_of(tool), fixtures.ramp_44100_3s)

    tool.encode_export(
        fixtures.ramp_44100_3s,
        target,
        fmt=fmt,
        metadata=CanonicalMetadata(title="Ramp"),
        gain_db=gain_db,
        cover=None,
        cancel=CancelToken(),
        log=_logger(),
        section=Section(start, end),
    )

    info = tool.probe(target)
    assert info.codec == codec
    assert info.bit_depth == bit_depth
    assert info.format == {ExportFormat.WAV24: "wav", ExportFormat.FLAC24: "flac"}[fmt]
    assert len(source) == 3 * 44_100 * 2
    output = _read_samples(_ffmpeg_of(tool), target)
    assert len(output) == (end - start) * 2
    factor = 10 ** (gain_db / 20)
    tolerance = 1e-3
    assert abs(output[0] - source[start * 2] * factor) <= tolerance
    assert abs(output[-2] - source[(end - 1) * 2] * factor) <= tolerance


def test_a_section_export_keeps_mp3_gapless_metadata_and_one_frame_tolerance(
    tool: FfmpegTool, fixtures: Fixtures, out_dir: Path
) -> None:
    start, end = 22_050, 55_125
    target = out_dir / "section.mp3"

    tool.encode_export(
        fixtures.ramp_44100_3s,
        target,
        fmt=ExportFormat.MP3_320,
        metadata=CanonicalMetadata(title="Ramp"),
        gain_db=0.0,
        cover=None,
        cancel=CancelToken(),
        log=_logger(),
        section=Section(start, end),
    )

    info = tool.probe(target)
    assert info.codec == "mp3"
    assert info.bit_rate == 320_000
    assert abs(info.duration_s - (end - start) / 44_100) <= 1_152 / 44_100
    payload = target.read_bytes()
    assert b"Info" in payload
    assert b"LAME" in payload


def test_a_section_export_requires_a_canonical_source(
    tool: FfmpegTool, fixtures: Fixtures, out_dir: Path
) -> None:
    with pytest.raises(errors.StemForgeError) as non_canonical:
        tool.encode_export(
            fixtures.stereo_48000_3s,
            out_dir / "resampled.wav",
            fmt=ExportFormat.WAV24,
            metadata=CanonicalMetadata(),
            gain_db=0.0,
            cover=None,
            cancel=CancelToken(),
            log=_logger(),
            section=Section(22_050, 55_125),
        )
    _assert_coded(non_canonical, errors.MEDIA_VALIDATION_FAILED)
    assert non_canonical.value.detail == "section"
    _assert_empty(out_dir)


# --- sum and peak -----------------------------------------------------------


def test_sum_wavs_adds_the_inputs_without_normalizing(
    tool: FfmpegTool, fixtures: Fixtures, out_dir: Path
) -> None:
    target = out_dir / "instrumental.wav"

    tool.sum_wavs(
        [fixtures.stem_a, fixtures.stem_b, fixtures.stem_c],
        target,
        cancel=CancelToken(),
        log=_logger(),
    )

    info = tool.probe(target)
    assert info.codec == "pcm_f32le"
    assert info.sample_rate == 44_100
    assert info.channels == 2
    _assert_duration(info.duration_s, 1.0)

    left, middle, right, total = (
        _read_samples(_ffmpeg_of(tool), path)
        for path in (fixtures.stem_a, fixtures.stem_b, fixtures.stem_c, target)
    )
    assert len(left) == len(total)
    error = max(
        abs(a + b + c - summed) for a, b, c, summed in zip(left, middle, right, total, strict=False)
    )
    assert error <= 1e-3
    assert max(abs(sample) for sample in total) <= 1.0
    assert b"ICMT" not in target.read_bytes()
    assert not (out_dir / "instrumental.partial.wav").exists()


# --- waveform -------------------------------------------------------------


def _measured_peaks(tool: FfmpegTool, path: Path):
    return tool.measure_waveform(path, cancel=CancelToken(), log=_logger())


def _max_bucket_dbfs(peaks: tuple[float, ...]) -> float:
    loudest = max(peaks)
    return float("-inf") if loudest <= 0.0 else 20 * math.log10(loudest)


def test_measure_waveform_returns_one_thousand_buckets_and_the_overall_peak(
    tool: FfmpegTool, fixtures: Fixtures
) -> None:
    measured = _measured_peaks(tool, fixtures.stereo_44100_3s)

    assert len(measured.peaks) == WAVEFORM_BUCKET_COUNT
    assert measured.duration_s == pytest.approx(3.0, abs=DURATION_TOLERANCE_S)
    assert all(math.isfinite(peak) and peak >= 0.0 for peak in measured.peaks)
    assert abs(_max_bucket_dbfs(measured.peaks) - measured.peak_dbfs) <= 0.05


def test_measure_waveform_reports_silence_as_zero_linear_peaks(
    tool: FfmpegTool, fixtures: Fixtures
) -> None:
    measured = _measured_peaks(tool, fixtures.silence_44100_1s)

    assert measured.peak_dbfs == float("-inf")
    assert len(measured.peaks) == WAVEFORM_BUCKET_COUNT
    assert set(measured.peaks) == {0.0}


def test_measure_waveform_preserves_a_hot_float_master_above_full_scale(
    tool: FfmpegTool, fixtures: Fixtures
) -> None:
    measured = _measured_peaks(tool, fixtures.clipped_f32_44100_1s)

    assert measured.peak_dbfs == pytest.approx(6.02, abs=0.1)
    assert max(measured.peaks) == pytest.approx(2.0, abs=0.05)
    assert max(measured.peaks) > 1.0


def test_measure_waveform_takes_the_loudest_channel_per_bucket(
    tool: FfmpegTool, fixtures: Fixtures
) -> None:
    measured = _measured_peaks(tool, fixtures.asymmetric_44100_1s)

    assert measured.peak_dbfs == pytest.approx(20 * math.log10(0.8), abs=0.1)
    assert max(measured.peaks) == pytest.approx(0.8, abs=0.05)


def test_measure_waveform_covers_a_final_partial_window(
    tool: FfmpegTool, fixtures: Fixtures
) -> None:
    measured = _measured_peaks(tool, fixtures.tail_spike_44100_1s)

    assert len(measured.peaks) == WAVEFORM_BUCKET_COUNT
    assert measured.peaks[-1] > 0.5
    assert all(peak == 0.0 for peak in measured.peaks[:-1])


def test_measure_waveform_pads_a_file_shorter_than_the_bucket_count(
    tool: FfmpegTool, fixtures: Fixtures
) -> None:
    measured = _measured_peaks(tool, fixtures.tiny_44100_5ms)

    assert len(measured.peaks) == WAVEFORM_BUCKET_COUNT
    assert max(measured.peaks) == pytest.approx(0.5, abs=0.05)
    assert measured.peaks[-1] == 0.0


def test_measure_waveform_is_deterministic(tool: FfmpegTool, fixtures: Fixtures) -> None:
    first = _measured_peaks(tool, fixtures.stereo_44100_3s)
    second = _measured_peaks(tool, fixtures.stereo_44100_3s)

    assert first == second


# --- sample peak -----------------------------------------------------------


@pytest.mark.parametrize("name", ["stereo_44100_1s", "flac_native", "mp3_native"])
def test_measure_peak_matches_the_decoded_sample_peak(
    tool: FfmpegTool, fixtures: Fixtures, name: str
) -> None:
    path = getattr(fixtures, name)
    expected = _sample_peak_dbfs(_read_samples(_ffmpeg_of(tool), path))

    measured = tool.measure_peak(path, cancel=CancelToken(), log=_logger())

    assert measured == pytest.approx(expected, abs=0.01)


def test_measure_peak_honours_the_section_boundaries(tool: FfmpegTool, fixtures: Fixtures) -> None:
    start, end = 22_050, 55_125
    samples = _read_samples(_ffmpeg_of(tool), fixtures.ramp_44100_3s)
    expected = _sample_peak_dbfs(samples[start * 2 : end * 2])

    measured = tool.measure_peak(
        fixtures.ramp_44100_3s,
        section=Section(start, end),
        cancel=CancelToken(),
        log=_logger(),
    )

    assert measured == pytest.approx(expected, abs=0.01)


def test_measure_peak_applies_the_gain_before_measuring(
    tool: FfmpegTool, fixtures: Fixtures
) -> None:
    expected = _sample_peak_dbfs(_read_samples(_ffmpeg_of(tool), fixtures.stereo_44100_1s)) - 6.0

    measured = tool.measure_peak(
        fixtures.stereo_44100_1s,
        gain_db=-6.0,
        cancel=CancelToken(),
        log=_logger(),
    )

    assert measured == pytest.approx(expected, abs=0.01)


def test_measure_peak_reports_digital_silence(tool: FfmpegTool, fixtures: Fixtures) -> None:
    measured = tool.measure_peak(fixtures.silence_44100_1s, cancel=CancelToken(), log=_logger())

    assert measured == float("-inf")


def test_a_pre_cancelled_peak_measurement_never_starts_ffmpeg(
    tool: FfmpegTool, fixtures: Fixtures
) -> None:
    cancel = CancelToken()
    cancel.cancel()

    with pytest.raises(errors.JobCancelled):
        tool.measure_peak(fixtures.stereo_44100_1s, cancel=cancel, log=_logger())


def test_measure_peak_requires_a_canonical_source_for_a_section(
    tool: FfmpegTool, fixtures: Fixtures
) -> None:
    with pytest.raises(errors.StemForgeError) as non_canonical:
        tool.measure_peak(
            fixtures.stereo_48000_3s,
            section=Section(22_050, 55_125),
            cancel=CancelToken(),
            log=_logger(),
        )
    _assert_coded(non_canonical, errors.MEDIA_VALIDATION_FAILED)


# --- mixer ----------------------------------------------------------------


def test_mix_stems_unity_non_vocal_sum_matches_the_instrumental(
    tool: FfmpegTool, fixtures: Fixtures, out_dir: Path
) -> None:
    result = tool.mix_stems(
        [
            _mix_input("drums", fixtures.stem_a),
            _mix_input("bass", fixtures.stem_b),
            _mix_input("other", fixtures.stem_c),
        ],
        out_dir / "mix.flac",
        presentation_gain_db=0.0,
        cancel=CancelToken(),
        log=_logger(),
    )

    assert result.format is MixFormat.FLAC
    assert result.path == out_dir / "mix.flac"
    assert result.peak_dbfs <= 0.0
    info = tool.probe(result.path)
    assert info.codec == "flac"
    assert info.sample_rate == 44_100
    assert info.channels == 2
    _assert_duration(info.duration_s, 1.0)
    _assert_samples_match(tool, result.path, fixtures.instrumental_44100_1s)
    _assert_no_partials(out_dir)


def test_mix_stems_applies_a_per_stem_gain_before_the_sum(
    tool: FfmpegTool, fixtures: Fixtures, out_dir: Path
) -> None:
    result = tool.mix_stems(
        [
            _mix_input("bass", fixtures.stem_b, gain_db=6.0),
            _mix_input("other", fixtures.stem_c),
        ],
        out_dir / "gain.flac",
        presentation_gain_db=0.0,
        cancel=CancelToken(),
        log=_logger(),
    )

    bass = _read_samples(_ffmpeg_of(tool), fixtures.stem_b)
    other = _read_samples(_ffmpeg_of(tool), fixtures.stem_c)
    mixed = _read_samples(_ffmpeg_of(tool), result.path)
    factor = 10 ** (6.0 / 20.0)
    error = max(
        abs(gained * factor + held - actual)
        for gained, held, actual in zip(bass, other, mixed, strict=False)
    )

    assert error <= 1e-3
    assert result.format is MixFormat.FLAC
    _assert_no_partials(out_dir)


def test_mix_stems_excludes_a_muted_stem(
    tool: FfmpegTool, fixtures: Fixtures, out_dir: Path
) -> None:
    result = tool.mix_stems(
        [
            _mix_input("drums", fixtures.stem_a, muted=True),
            _mix_input("bass", fixtures.stem_b),
            _mix_input("other", fixtures.stem_c),
        ],
        out_dir / "muted.flac",
        presentation_gain_db=0.0,
        cancel=CancelToken(),
        log=_logger(),
    )

    _assert_sample_tuple_match(tool, result.path, _summed_stems(tool, fixtures, "bass", "other"))
    _assert_no_partials(out_dir)


def test_mix_stems_keeps_only_soloed_stems(
    tool: FfmpegTool, fixtures: Fixtures, out_dir: Path
) -> None:
    one = tool.mix_stems(
        [
            _mix_input("drums", fixtures.stem_a, soloed=True),
            _mix_input("bass", fixtures.stem_b),
            _mix_input("other", fixtures.stem_c),
        ],
        out_dir / "one-solo.flac",
        presentation_gain_db=0.0,
        cancel=CancelToken(),
        log=_logger(),
    )
    two = tool.mix_stems(
        [
            _mix_input("drums", fixtures.stem_a, soloed=True),
            _mix_input("bass", fixtures.stem_b, soloed=True),
            _mix_input("other", fixtures.stem_c),
        ],
        out_dir / "two-solos.flac",
        presentation_gain_db=0.0,
        cancel=CancelToken(),
        log=_logger(),
    )

    _assert_samples_match(tool, one.path, fixtures.stem_a)
    _assert_sample_tuple_match(tool, two.path, _summed_stems(tool, fixtures, "drums", "bass"))
    _assert_no_partials(out_dir)


def test_mix_stems_gives_mute_precedence_over_solo(
    tool: FfmpegTool, fixtures: Fixtures, out_dir: Path
) -> None:
    muted_solo = tool.mix_stems(
        [
            _mix_input("drums", fixtures.stem_a, muted=True, soloed=True),
            _mix_input("bass", fixtures.stem_b),
            _mix_input("other", fixtures.stem_c),
        ],
        out_dir / "muted-solo.flac",
        presentation_gain_db=0.0,
        cancel=CancelToken(),
        log=_logger(),
    )
    with_other_solo = tool.mix_stems(
        [
            _mix_input("drums", fixtures.stem_a, muted=True, soloed=True),
            _mix_input("bass", fixtures.stem_b, soloed=True),
            _mix_input("other", fixtures.stem_c),
        ],
        out_dir / "muted-solo-and-bass.flac",
        presentation_gain_db=0.0,
        cancel=CancelToken(),
        log=_logger(),
    )

    _assert_sample_tuple_match(
        tool, muted_solo.path, _summed_stems(tool, fixtures, "bass", "other")
    )
    _assert_samples_match(tool, with_other_solo.path, fixtures.stem_b)
    _assert_no_partials(out_dir)


def test_mix_stems_applies_the_presentation_gain_once_after_the_sum(
    tool: FfmpegTool, fixtures: Fixtures, out_dir: Path
) -> None:
    result = tool.mix_stems(
        [
            _mix_input("drums", fixtures.stem_a),
            _mix_input("bass", fixtures.stem_b),
            _mix_input("other", fixtures.stem_c),
        ],
        out_dir / "presentation.flac",
        presentation_gain_db=-6.0,
        cancel=CancelToken(),
        log=_logger(),
    )

    factor = 10 ** (-6.0 / 20.0)
    reference = _read_samples(_ffmpeg_of(tool), fixtures.instrumental_44100_1s)
    mixed = _read_samples(_ffmpeg_of(tool), result.path)
    error = max(
        abs(sample * factor - actual) for sample, actual in zip(reference, mixed, strict=False)
    )
    instrumental_peak = _peak_dbfs(_ffmpeg_of(tool), fixtures.instrumental_44100_1s)

    assert error <= 1e-3
    assert abs(result.peak_dbfs - (instrumental_peak - 6.0)) <= 0.05
    _assert_no_partials(out_dir)


def test_a_boosted_mix_reports_a_positive_peak_and_is_not_clamped(
    tool: FfmpegTool, fixtures: Fixtures, out_dir: Path
) -> None:
    result = tool.mix_stems(
        [_mix_input("drums", fixtures.stem_a, gain_db=12.0)],
        out_dir / "boosted.wav",
        presentation_gain_db=0.0,
        fmt=MixFormat.WAV,
        cancel=CancelToken(),
        log=_logger(),
    )

    samples = _read_samples(_ffmpeg_of(tool), result.path)
    expected_peak = 20 * math.log10(0.4 * 10 ** (12.0 / 20.0))

    assert result.format is MixFormat.WAV
    assert result.peak_dbfs > 0.0
    assert abs(result.peak_dbfs - expected_peak) <= 0.05
    assert max(abs(sample) for sample in samples) > 1.0
    _assert_no_partials(out_dir)


def test_a_boosted_flac_request_falls_back_to_float_wav(
    tool: FfmpegTool, fixtures: Fixtures, out_dir: Path
) -> None:
    result = tool.mix_stems(
        [_mix_input("drums", fixtures.stem_a, gain_db=12.0)],
        out_dir / "boosted.flac",
        presentation_gain_db=0.0,
        cancel=CancelToken(),
        log=_logger(),
    )

    samples = _read_samples(_ffmpeg_of(tool), result.path)

    assert result.format is MixFormat.WAV
    assert result.path == out_dir / "boosted.wav"
    assert max(abs(sample) for sample in samples) > 1.0
    assert tool.probe(result.path).codec == "pcm_f32le"
    _assert_no_partials(out_dir)


def test_a_deferred_gain_stages_a_quiet_sum_as_float_wav_without_applying_it(
    tool: FfmpegTool, fixtures: Fixtures, out_dir: Path
) -> None:
    result = tool.mix_stems(
        [_mix_input("drums", fixtures.stem_a)],
        out_dir / "deferred.flac",
        presentation_gain_db=0.0,
        deferred_gain_db=9.0,
        cancel=CancelToken(),
        log=_logger(),
    )

    samples = _read_samples(_ffmpeg_of(tool), result.path)
    expected_peak = 20 * math.log10(0.4)

    assert result.format is MixFormat.WAV
    assert result.path == out_dir / "deferred.wav"
    assert tool.probe(result.path).codec == "pcm_f32le"
    assert abs(result.peak_dbfs - expected_peak) <= 0.05
    assert result.peak_dbfs <= 0.0
    assert max(abs(sample) for sample in samples) <= 0.45
    _assert_no_partials(out_dir)


@pytest.mark.parametrize("deferred_gain_db", [-3.0, 0.0])
def test_a_hot_sum_stays_float_wav_when_the_deferred_gain_is_negative_or_zero(
    tool: FfmpegTool,
    fixtures: Fixtures,
    out_dir: Path,
    deferred_gain_db: float,
) -> None:
    result = tool.mix_stems(
        [_mix_input("drums", fixtures.stem_a, gain_db=9.0)],
        out_dir / "hot-deferred.flac",
        presentation_gain_db=0.0,
        deferred_gain_db=deferred_gain_db,
        cancel=CancelToken(),
        log=_logger(),
    )

    samples = _read_samples(_ffmpeg_of(tool), result.path)
    expected_peak = 20 * math.log10(0.4 * 10 ** (9.0 / 20.0))

    # The staging file holds the un-gained sum: a deferred attenuation must not
    # make an already hot sum look safe for FLAC. With -3 dB the post-deferred
    # peak is below full scale, yet the staged peak is still positive.
    assert result.format is MixFormat.WAV
    assert result.path == out_dir / "hot-deferred.wav"
    assert tool.probe(result.path).codec == "pcm_f32le"
    assert result.peak_dbfs > 0.0
    assert abs(result.peak_dbfs - expected_peak) <= 0.05
    assert max(abs(sample) for sample in samples) > 1.0
    _assert_no_partials(out_dir)


def test_a_quiet_mix_reports_a_peak_at_or_below_full_scale(
    tool: FfmpegTool, fixtures: Fixtures, out_dir: Path
) -> None:
    result = tool.mix_stems(
        [_mix_input("drums", fixtures.stem_a), _mix_input("bass", fixtures.stem_b)],
        out_dir / "quiet.flac",
        presentation_gain_db=-6.0,
        cancel=CancelToken(),
        log=_logger(),
    )

    assert result.peak_dbfs <= 0.0
    _assert_no_partials(out_dir)


def test_mix_stems_writes_flac_by_default_and_wav_on_request(
    tool: FfmpegTool, fixtures: Fixtures, out_dir: Path
) -> None:
    stems = [_mix_input("drums", fixtures.stem_a), _mix_input("bass", fixtures.stem_b)]
    flac = tool.mix_stems(
        stems,
        out_dir / "default.flac",
        presentation_gain_db=0.0,
        cancel=CancelToken(),
        log=_logger(),
    )
    wav = tool.mix_stems(
        stems,
        out_dir / "requested.wav",
        presentation_gain_db=0.0,
        fmt=MixFormat.WAV,
        cancel=CancelToken(),
        log=_logger(),
    )

    flac_info = tool.probe(flac.path)
    wav_info = tool.probe(wav.path)
    assert flac.format is MixFormat.FLAC
    assert flac.path.suffix == ".flac"
    assert flac_info.codec == "flac"
    assert wav.format is MixFormat.WAV
    assert wav.path.suffix == ".wav"
    assert wav_info.codec == "pcm_f32le"
    for info in (flac_info, wav_info):
        assert info.sample_rate == 44_100
        assert info.channels == 2
        _assert_duration(info.duration_s, 1.0)
    _assert_no_partials(out_dir)


def test_mix_stems_writes_silence_when_every_stem_is_muted(
    tool: FfmpegTool, fixtures: Fixtures, out_dir: Path
) -> None:
    result = tool.mix_stems(
        [
            _mix_input("drums", fixtures.stem_a, muted=True),
            _mix_input("bass", fixtures.stem_b, muted=True),
        ],
        out_dir / "silent.flac",
        presentation_gain_db=0.0,
        cancel=CancelToken(),
        log=_logger(),
    )

    info = tool.probe(result.path)
    samples = _read_samples(_ffmpeg_of(tool), result.path)

    assert result.peak_dbfs == float("-inf")
    assert result.format is MixFormat.FLAC
    assert info.sample_rate == 44_100
    assert info.channels == 2
    _assert_duration(info.duration_s, 1.0)
    assert max(abs(sample) for sample in samples) == 0.0
    _assert_no_partials(out_dir)


def test_a_missing_stem_master_leaves_no_partial_or_output(tool: FfmpegTool, out_dir: Path) -> None:
    with pytest.raises(errors.StemForgeError) as error:
        tool.mix_stems(
            [_mix_input("drums", out_dir / "missing.wav")],
            out_dir / "mix.flac",
            presentation_gain_db=0.0,
            cancel=CancelToken(),
            log=_logger(),
        )

    _assert_coded(error, errors.MEDIA_PROBE_FAILED)
    _assert_empty(out_dir)


def test_mix_stems_rejects_an_mp3_preview_as_a_stem_master(
    tool: FfmpegTool, fixtures: Fixtures, out_dir: Path
) -> None:
    with pytest.raises(errors.StemForgeError) as error:
        tool.mix_stems(
            [_mix_input("vocals", fixtures.mp3_native)],
            out_dir / "mix.flac",
            presentation_gain_db=0.0,
            cancel=CancelToken(),
            log=_logger(),
        )

    _assert_coded(error, errors.MEDIA_VALIDATION_FAILED)
    _assert_empty(out_dir)


def test_a_cancelled_mix_leaves_no_partial_or_output(
    tool: FfmpegTool, fixtures: Fixtures, out_dir: Path
) -> None:
    token = CancelToken()
    token.cancel()

    with pytest.raises(errors.JobCancelled):
        tool.mix_stems(
            [_mix_input("drums", fixtures.stem_a)],
            out_dir / "mix.flac",
            presentation_gain_db=0.0,
            cancel=token,
            log=_logger(),
        )

    _assert_empty(out_dir)


# --- helpers ---------------------------------------------------------------


class _CancelAfter:
    """A token that raises ``JobCancelled`` on its Nth checkpoint."""

    def __init__(self, *, checks: int) -> None:
        self._remaining = checks

    def check(self) -> None:
        self._remaining -= 1
        if self._remaining <= 0:
            raise errors.JobCancelled()


def _record_ffmpeg_calls(monkeypatch: pytest.MonkeyPatch, tool: FfmpegTool) -> list[list[str]]:
    calls: list[list[str]] = []
    real = process.run_capture

    def spy(argv: object, **kwargs: object) -> process.CapturedRun:
        rendered = [str(argument) for argument in argv]  # type: ignore[union-attr]
        if rendered[0] == str(tool.ffmpeg):
            calls.append(rendered)
        return real(rendered, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(process, "run_capture", spy)
    return calls


def _logger() -> logging.Logger:
    return logging.getLogger("stemforge.tests.media")


def _ffmpeg_of(tool: FfmpegTool) -> Path:
    return tool.ffmpeg


def _ffprobe_of(tool: FfmpegTool) -> Path:
    return tool.ffprobe
