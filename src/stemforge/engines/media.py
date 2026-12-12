"""``MediaTool``: probe, decode, encode, sum, and measure peaks via FFmpeg.

One adapter owns every FFmpeg/ffprobe invocation in the application. It
validates what it produced with ffprobe before returning, writes only
``<name>.partial.<ext>`` files and renames them into place, raises coded
:class:`~stemforge.errors.StemForgeError` values, and never touches manifests or
the Workspace. A peak measurement cuts the optional Section before applying the
Presentation gain, so it matches the audio an Export writes; the result is a
sample peak.

Policy: canonical audio, preview, export, the 30-minute cap, and ADR 0001.
"""

from __future__ import annotations

import contextlib
import json
import logging
import math
import os
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from types import MappingProxyType
from typing import Protocol, cast

from stemforge import errors
from stemforge.domain.cancellation import CancelToken
from stemforge.domain.roles import ALL_STEM_ROLES, audible_roles
from stemforge.domain.section import (
    CANONICAL_SAMPLE_RATE,
    Section,
    section_length_samples,
)
from stemforge.domain.waveform import WAVEFORM_BUCKET_COUNT
from stemforge.errors import StemForgeError
from stemforge.platform import binaries, process

CANONICAL_CHANNELS = 2
CANONICAL_CODEC = "pcm_f32le"
MAX_DURATION_S = 1800.0
DURATION_TOLERANCE_S = 0.050
PREVIEW_BITRATE = "192k"
EXPORT_MP3_BITRATE = "320k"
PROBE_TIMEOUT_S = 60.0
ERROR_TAIL_CHARS = 2_000

_SOXR_LINE = re.compile(r"^\s*soxr\s+\d", re.MULTILINE)
_PEAK_LEVEL = re.compile(r"Peak level dB:\s*(-inf|-?\d+(?:\.\d+)?)")
_WINDOW_PEAK = re.compile(r"^lavfi\.astats\.\d+\.Peak_level=(.+)$")
_IMAGE_SUFFIXES: Mapping[str, str] = {
    "mjpeg": ".jpg",
    "jpeg": ".jpg",
    "png": ".png",
    "bmp": ".bmp",
    "webp": ".webp",
    "gif": ".gif",
    "tiff": ".tiff",
}


@dataclass(frozen=True, slots=True)
class MediaInfo:
    """The audio stream and container facts ``ffprobe`` reported."""

    codec: str
    sample_rate: int
    channels: int
    duration_s: float
    format: str
    tags: Mapping[str, str]
    bit_depth: int | None = None
    bit_rate: int | None = None


@dataclass(frozen=True, slots=True)
class CanonicalMetadata:
    """The record-driven metadata carried by a Source."""

    title: str = ""
    artist: str = ""
    album: str = ""
    album_artist: str = ""
    track: str = ""
    disc: str = ""
    date: str = ""
    genre: str = ""
    comment: str = ""
    composer: str = ""
    copyright: str = ""
    source_url: str = ""
    source_id: str = ""
    cover_path: Path | None = None
    duration_s: float = 0.0
    sample_rate: int = 0
    channels: int = 0

    def tags(self) -> Mapping[str, str]:
        """The exportable tag fields, in a stable order, omitting empty values."""
        return {key: value for key in EXPORT_TAG_FIELDS if (value := getattr(self, key))}


@dataclass(frozen=True, slots=True)
class DecodeResult:
    """The validated canonical WAV and the normalization that produced it."""

    path: Path
    duration_s: float
    sample_rate: int
    channels: int
    downmixed: bool


@dataclass(frozen=True, slots=True)
class WaveformMeasurement:
    """One decode's overall sample peak and its bucketed peak envelope.

    ``peak_dbfs`` is the loudest window peak in dBFS (``-inf`` for digital
    silence). ``peaks`` carries exactly
    :data:`~stemforge.domain.waveform.WAVEFORM_BUCKET_COUNT` linear amplitudes,
    the mono peak ``max(|L|, |R|)`` of each bucket, and may exceed full scale.
    """

    peak_dbfs: float
    duration_s: float
    peaks: tuple[float, ...]


class ExportFormat(StrEnum):
    """The three export formats."""

    WAV24 = "wav24"
    FLAC24 = "flac24"
    MP3_320 = "mp3_320"

    @property
    def suffix(self) -> str:
        match self:
            case ExportFormat.WAV24:
                return ".wav"
            case ExportFormat.FLAC24:
                return ".flac"
            case ExportFormat.MP3_320:
                return ".mp3"


class MixFormat(StrEnum):
    """The lossless formats a temporary mix can use."""

    FLAC = "flac"
    WAV = "wav"

    @property
    def suffix(self) -> str:
        match self:
            case MixFormat.FLAC:
                return ".flac"
            case MixFormat.WAV:
                return ".wav"


@dataclass(frozen=True, slots=True)
class StemMixInput:
    """One ordered Stem master and the Mixer settings the engine applies to it.

    ``role`` is a Stem role, never the Instrumental: the Instrumental is a
    derived sum and mixing it with the Stems would double the non-vocal material.
    Mute and Solo may both be set; Mute takes precedence, and a soloed but muted
    Stem neither sounds nor activates Solo filtering.
    """

    role: str
    master: Path
    gain_db: float = 0.0
    muted: bool = False
    soloed: bool = False

    def __post_init__(self) -> None:
        if self.role not in ALL_STEM_ROLES:
            raise ValueError(f"role must be one of {ALL_STEM_ROLES}, not {self.role!r}")
        if not math.isfinite(self.gain_db):
            raise ValueError("gain_db must be finite")


@dataclass(frozen=True, slots=True)
class MixResult:
    """The lossless file the operation wrote, its actual format, and its float peak.

    ``peak_dbfs`` is measured on the post-gain float sum before lossless
    encoding, so it may exceed 0 dBFS when the Mixer boosts the sum.
    """

    path: Path
    format: MixFormat
    peak_dbfs: float


EXPORT_TAG_FIELDS = (
    "title",
    "artist",
    "album",
    "album_artist",
    "track",
    "disc",
    "date",
    "genre",
    "comment",
    "composer",
    "copyright",
)

# WAV carries INFO tags only. The RIFF/INFO mapping has no
# album-artist, disc, or composer field that FFmpeg persists, so the writer and
# the verifier share this exact subset; MP3 and FLAC carry all eleven.
WAV_TAG_FIELDS = (
    "title",
    "artist",
    "album",
    "track",
    "date",
    "genre",
    "copyright",
)

_TAG_ALIASES: Mapping[str, tuple[str, ...]] = {
    "album_artist": ("album_artist", "albumartist", "album artist"),
    "track": ("track", "tracknumber"),
    "disc": ("disc", "discnumber", "disk"),
    "date": ("date", "year"),
}

_EXPORT_CODECS: Mapping[ExportFormat, str] = {
    ExportFormat.WAV24: "pcm_s24le",
    ExportFormat.FLAC24: "flac",
    ExportFormat.MP3_320: "mp3",
}

_EXPORT_FORMATS: Mapping[ExportFormat, str] = {
    ExportFormat.WAV24: "wav",
    ExportFormat.FLAC24: "flac",
    ExportFormat.MP3_320: "mp3",
}

_EXPORT_BIT_DEPTHS: Mapping[ExportFormat, int] = {
    ExportFormat.FLAC24: 24,
    ExportFormat.WAV24: 24,
}


def _export_codec_args(fmt: ExportFormat) -> list[str]:
    match fmt:
        case ExportFormat.WAV24:
            return ["-c:a", "pcm_s24le", "-rf64", "auto"]
        case ExportFormat.FLAC24:
            return [
                "-c:a",
                "flac",
                "-sample_fmt",
                "s32",
                "-bits_per_raw_sample",
                "24",
                "-compression_level",
                "8",
            ]
        case ExportFormat.MP3_320:
            return [
                "-c:a",
                "libmp3lame",
                "-b:a",
                EXPORT_MP3_BITRATE,
                "-id3v2_version",
                "3",
            ]


def _tag_args(tags: Mapping[str, str], fields: Sequence[str] = EXPORT_TAG_FIELDS) -> list[str]:
    arguments: list[str] = []
    for key in fields:
        value = tags.get(key)
        if value:
            arguments.extend(["-metadata", f"{key}={value}"])
    return arguments


class MediaTool(Protocol):
    """The single FFmpeg/ffprobe adapter."""

    def probe(self, path: Path) -> MediaInfo: ...

    def decode_canonical(
        self, src: Path, dst: Path, *, cancel: CancelToken, log: logging.Logger
    ) -> DecodeResult: ...

    def extract_metadata(self, src: Path) -> CanonicalMetadata: ...

    def extract_cover(self, src: Path, dst_dir: Path) -> Path | None: ...

    def encode_preview(
        self,
        src: Path,
        dst: Path,
        *,
        gain_db: float,
        title: str,
        artist: str,
        cancel: CancelToken,
        log: logging.Logger,
    ) -> None: ...

    def encode_export(
        self,
        src: Path,
        dst: Path,
        *,
        fmt: ExportFormat,
        metadata: CanonicalMetadata,
        gain_db: float,
        cover: Path | None,
        cancel: CancelToken,
        log: logging.Logger,
        section: Section | None = None,
    ) -> None: ...

    def sum_wavs(
        self, srcs: Sequence[Path], dst: Path, *, cancel: CancelToken, log: logging.Logger
    ) -> None: ...

    def measure_waveform(
        self, path: Path, *, cancel: CancelToken, log: logging.Logger
    ) -> WaveformMeasurement: ...

    def measure_peak(
        self,
        path: Path,
        *,
        section: Section | None = None,
        gain_db: float = 0.0,
        cancel: CancelToken,
        log: logging.Logger,
    ) -> float: ...

    def mix_stems(
        self,
        stems: Sequence[StemMixInput],
        dst: Path,
        *,
        presentation_gain_db: float,
        deferred_gain_db: float = 0.0,
        fmt: MixFormat = MixFormat.FLAC,
        cancel: CancelToken,
        log: logging.Logger,
    ) -> MixResult: ...


class FfmpegTool:
    """The :class:`MediaTool` implementation backed by the bundled binaries."""

    def __init__(
        self,
        *,
        ffmpeg_path: Path | None = None,
        ffprobe_path: Path | None = None,
    ) -> None:
        self._ffmpeg_path = ffmpeg_path
        self._ffprobe_path = ffprobe_path
        self._soxr: bool | None = None

    @property
    def ffmpeg(self) -> Path:
        """The resolved FFmpeg executable."""
        if self._ffmpeg_path is None:
            try:
                self._ffmpeg_path = binaries.ffmpeg()
            except FileNotFoundError as error:
                raise _bundle_error("ffmpeg", error) from error
        return self._ffmpeg_path

    @property
    def ffprobe(self) -> Path:
        """The resolved ffprobe executable."""
        if self._ffprobe_path is None:
            try:
                self._ffprobe_path = binaries.ffprobe()
            except FileNotFoundError as error:
                raise _bundle_error("ffprobe", error) from error
        return self._ffprobe_path

    def supports_soxr(self) -> bool:
        """Whether this FFmpeg build offers the SoX resampler (probed once)."""
        if self._soxr is None:
            self._soxr = self._detect_soxr()
        return self._soxr

    def probe(self, path: Path) -> MediaInfo:
        document = self._probe_document(path)
        return _media_info(document, _require_audio(document, path))

    def extract_metadata(self, src: Path) -> CanonicalMetadata:
        document = self._probe_document(src)
        audio = _require_audio(document, src)
        info = _media_info(document, audio)
        tags = info.tags
        return CanonicalMetadata(
            title=_tag(tags, "title"),
            artist=_tag(tags, "artist"),
            album=_tag(tags, "album"),
            album_artist=_tag(tags, "album_artist"),
            track=_tag(tags, "track"),
            disc=_tag(tags, "disc"),
            date=_tag(tags, "date"),
            genre=_tag(tags, "genre"),
            comment=_tag(tags, "comment"),
            composer=_tag(tags, "composer"),
            copyright=_tag(tags, "copyright"),
            duration_s=info.duration_s,
            sample_rate=info.sample_rate,
            channels=info.channels,
        )

    def extract_cover(self, src: Path, dst_dir: Path) -> Path | None:
        document = self._probe_document(src)
        picture = _attached_picture(document)
        if picture is None:
            return None

        codec = _as_str(picture.get("codec_name"))
        suffix = _IMAGE_SUFFIXES.get(codec, f".{codec}" if codec else ".img")
        index = _as_int(picture.get("index")) or 0
        dst_dir.mkdir(parents=True, exist_ok=True)
        target = dst_dir / f"cover{suffix}"
        partial = dst_dir / f"cover.partial{suffix}"
        _remove(partial)
        run = process.run_capture(
            [
                str(self.ffmpeg),
                "-v",
                "error",
                "-y",
                "-nostdin",
                "-i",
                str(src),
                "-map",
                f"0:{index}",
                "-frames:v",
                "1",
                "-c:v",
                "copy",
                "-f",
                "image2",
                str(partial),
            ]
        )
        if not run.ok:
            _remove(partial)
            raise StemForgeError(
                errors.MEDIA_ENCODE_FAILED,
                "ffmpeg could not extract the embedded cover",
                retryable=True,
                detail=_tail(run.stderr) or None,
                context={"path": str(src)},
            )
        os.replace(partial, target)
        return target

    def decode_canonical(
        self,
        src: Path,
        dst: Path,
        *,
        cancel: CancelToken,
        log: logging.Logger,
    ) -> DecodeResult:
        cancel.check()
        source = self.probe(src)
        if source.duration_s > MAX_DURATION_S:
            raise StemForgeError(
                errors.IMPORT_TOO_LONG,
                "source exceeds the 30-minute import limit",
                detail=f"duration={source.duration_s:.3f}",
                context={"path": str(src), "duration_s": source.duration_s},
            )

        partial = _partial_path(dst)
        dst.parent.mkdir(parents=True, exist_ok=True)
        _remove(partial)
        argv = self._decode_argv(src, partial, source)
        log.debug("media: decode %s", _describe(argv))
        try:
            run = process.run_capture(
                argv,
                cancel_check=cancel.check,
                on_stderr_line=lambda line: log.debug("ffmpeg: %s", line),
            )
            if not run.ok:
                raise StemForgeError(
                    errors.DECODE_FAILED,
                    "ffmpeg could not decode the source",
                    retryable=True,
                    detail=_tail(run.stderr) or None,
                    context={"path": str(src)},
                )
            info = self._validate(
                partial,
                _Expect(codec=CANONICAL_CODEC, duration_s=source.duration_s),
                operation="decode",
            )
            cancel.check()
        except BaseException:
            _remove(partial)
            raise

        os.replace(partial, dst)
        return DecodeResult(
            path=dst,
            duration_s=info.duration_s,
            sample_rate=info.sample_rate,
            channels=info.channels,
            downmixed=source.channels > CANONICAL_CHANNELS,
        )

    def encode_preview(
        self,
        src: Path,
        dst: Path,
        *,
        gain_db: float,
        title: str,
        artist: str,
        cancel: CancelToken,
        log: logging.Logger,
    ) -> None:
        cancel.check()
        source = self.probe(src)
        argv = [
            str(self.ffmpeg),
            "-v",
            "error",
            "-y",
            "-nostdin",
            "-i",
            str(src),
            "-map",
            "0:a:0",
            "-map_metadata",
            "-1",
            "-af",
            f"volume={gain_db}dB",
            "-c:a",
            "libmp3lame",
            "-b:a",
            PREVIEW_BITRATE,
            "-ar",
            str(CANONICAL_SAMPLE_RATE),
            "-ac",
            str(CANONICAL_CHANNELS),
            "-id3v2_version",
            "3",
        ]
        argv.extend(_tag_args({"title": title, "artist": artist}, fields=("title", "artist")))
        self._encode(
            argv,
            dst,
            _Expect(
                codec="mp3",
                duration_s=source.duration_s,
                format="mp3",
                bit_rate=192_000,
                video=False,
            ),
            operation="preview",
            cancel=cancel,
            log=log,
        )

    def encode_export(
        self,
        src: Path,
        dst: Path,
        *,
        fmt: ExportFormat,
        metadata: CanonicalMetadata,
        gain_db: float,
        cover: Path | None,
        cancel: CancelToken,
        log: logging.Logger,
        section: Section | None = None,
    ) -> None:
        cancel.check()
        source = self.probe(src)
        if cover is not None and not cover.is_file():
            raise StemForgeError(
                errors.MEDIA_ENCODE_FAILED,
                "the cover art file does not exist",
                retryable=True,
                context={"path": str(cover)},
            )
        embed_cover = cover if fmt is not ExportFormat.WAV24 else None
        section = _validated_section(src, source, section)

        argv = [str(self.ffmpeg), "-v", "error", "-y", "-nostdin", "-i", str(src)]
        if embed_cover is not None:
            argv.extend(["-i", str(embed_cover)])
        argv.extend(["-map", "0:a:0"])
        if embed_cover is not None:
            argv.extend(["-map", "1:v:0", "-c:v", "copy", "-disposition:v", "attached_pic"])
        argv.extend(
            [
                "-map_metadata",
                "-1",
                "-map_chapters",
                "-1",
                "-af",
                _export_filter(gain_db, section),
            ]
        )
        argv.extend(_export_codec_args(fmt))
        tag_fields = WAV_TAG_FIELDS if fmt is ExportFormat.WAV24 else EXPORT_TAG_FIELDS
        argv.extend(_tag_args(dict(metadata.tags()), fields=tag_fields))

        if section is None:
            expected_duration = source.duration_s
            duration_tolerance = DURATION_TOLERANCE_S
        else:
            expected_duration = section_length_samples(section) / CANONICAL_SAMPLE_RATE
            duration_tolerance = _section_duration_tolerance(fmt)
        expect = _Expect(
            codec=_EXPORT_CODECS[fmt],
            duration_s=expected_duration,
            duration_tolerance_s=duration_tolerance,
            format=_EXPORT_FORMATS[fmt],
            bit_depth=_EXPORT_BIT_DEPTHS.get(fmt),
            bit_rate=320_000 if fmt is ExportFormat.MP3_320 else None,
            video=embed_cover is not None,
        )
        self._encode(argv, dst, expect, operation="export", cancel=cancel, log=log)

    def _encode(
        self,
        argv: list[str],
        dst: Path,
        expect: _Expect,
        *,
        operation: str,
        cancel: CancelToken,
        log: logging.Logger,
    ) -> None:
        partial = _partial_path(dst)
        dst.parent.mkdir(parents=True, exist_ok=True)
        _remove(partial)
        log.debug("media: %s %s", operation, _describe([*argv, str(partial)]))
        try:
            run = process.run_capture(
                [*argv, str(partial)],
                cancel_check=cancel.check,
                on_stderr_line=lambda line: log.debug("ffmpeg: %s", line),
            )
            if not run.ok:
                raise StemForgeError(
                    errors.MEDIA_ENCODE_FAILED,
                    f"ffmpeg could not encode the {operation}",
                    retryable=True,
                    detail=_tail(run.stderr) or None,
                    context={"path": str(dst)},
                )
            self._validate(partial, expect, operation=operation)
            cancel.check()
        except BaseException:
            _remove(partial)
            raise
        os.replace(partial, dst)

    def sum_wavs(
        self,
        srcs: Sequence[Path],
        dst: Path,
        *,
        cancel: CancelToken,
        log: logging.Logger,
    ) -> None:
        cancel.check()
        if not srcs:
            raise StemForgeError(errors.INTERNAL_UNEXPECTED, "sum_wavs needs at least one input")
        durations = [
            info.duration_s for info in (self.probe(src) for src in srcs) if info.duration_s > 0
        ]
        argv = [str(self.ffmpeg), "-v", "error", "-y", "-nostdin"]
        for src in srcs:
            argv.extend(["-i", str(src)])
        argv.extend(
            [
                "-filter_complex",
                f"amix=inputs={len(srcs)}:normalize=0",
                "-ac",
                str(CANONICAL_CHANNELS),
                "-ar",
                str(CANONICAL_SAMPLE_RATE),
                "-c:a",
                CANONICAL_CODEC,
                "-rf64",
                "auto",
            ]
        )
        self._encode(
            argv,
            dst,
            _Expect(
                codec=CANONICAL_CODEC,
                duration_s=max(durations) if durations else None,
            ),
            operation="sum",
            cancel=cancel,
            log=log,
        )

    def measure_waveform(
        self,
        path: Path,
        *,
        cancel: CancelToken,
        log: logging.Logger,
    ) -> WaveformMeasurement:
        """Measure one file's overall peak and its peak envelope in one decode.

        The window size keeps the envelope at exactly
        :data:`~stemforge.domain.waveform.WAVEFORM_BUCKET_COUNT` buckets: a
        remainder of more than one window is merged into the last bucket by
        maximum, and a file too short to fill the envelope is padded with
        silence. ``astats`` is reset per window and the per-channel ``Peak_level``
        lines are reduced to the loudest channel, which is the mono peak the
        Waveform draws.
        """
        cancel.check()
        source = self.probe(path)
        total_samples = round(source.duration_s * source.sample_rate)
        if total_samples <= 0:
            raise _probe_error(path, "source has no measurable samples")
        window = max(1, total_samples // WAVEFORM_BUCKET_COUNT)
        argv = [
            str(self.ffmpeg),
            "-hide_banner",
            "-nostats",
            "-v",
            "error",
            "-nostdin",
            "-i",
            str(path),
            "-map",
            "0:a:0",
            "-af",
            (f"asetnsamples=n={window}:p=0,astats=metadata=1:reset=1,ametadata=mode=print:file=-"),
            "-f",
            "null",
            "-",
        ]
        log.debug("media: measure waveform %s", _describe(argv))
        try:
            run = process.run_capture(
                argv,
                cancel_check=cancel.check,
                on_stderr_line=lambda line: log.debug("ffmpeg: %s", line),
            )
        except TimeoutError as error:
            raise _probe_error(path, "waveform measurement timed out") from error
        if not run.ok:
            raise _probe_error(path, _tail(run.stderr))
        windows = _read_window_peaks(run.stdout)
        if not windows:
            raise _probe_error(path, "astats reported no windows")
        peak_dbfs = max(windows)
        buckets = _fold_buckets(windows)
        return WaveformMeasurement(
            peak_dbfs=peak_dbfs,
            duration_s=source.duration_s,
            peaks=tuple(_linear_peak(value) for value in buckets),
        )

    def measure_peak(
        self,
        path: Path,
        *,
        section: Section | None = None,
        gain_db: float = 0.0,
        cancel: CancelToken,
        log: logging.Logger,
    ) -> float:
        """Measure the exact sample peak of a file, in dBFS.

        The optional Section is cut before ``gain_db`` is applied, so the
        measurement matches the audio an export would write. Digital silence is
        ``-inf``. The result is a sample peak, not true peak. One ``astats``
        decode supplies the peak; a failed or timed-out measurement raises the
        retryable media-encode error.
        """
        cancel.check()
        source = self.probe(path)
        section = _validated_section(path, source, section)
        argv = [
            str(self.ffmpeg),
            "-hide_banner",
            "-nostats",
            "-v",
            "info",
            "-nostdin",
            "-i",
            str(path),
            "-map",
            "0:a:0",
            "-af",
            f"{_export_filter(gain_db, section)},astats",
            "-f",
            "null",
            "-",
        ]
        log.debug("media: measure peak %s", _describe(argv))
        try:
            run = process.run_capture(
                argv,
                cancel_check=cancel.check,
                on_stderr_line=lambda line: log.debug("ffmpeg: %s", line),
            )
        except TimeoutError as error:
            raise _measure_peak_error(path, str(error)) from error
        if not run.ok:
            raise _measure_peak_error(path, _tail(run.stderr))
        peak = _read_peak(run.stderr)
        if peak is None:
            raise _measure_peak_error(path, "astats reported no peak")
        return peak

    def mix_stems(
        self,
        stems: Sequence[StemMixInput],
        dst: Path,
        *,
        presentation_gain_db: float,
        deferred_gain_db: float = 0.0,
        fmt: MixFormat = MixFormat.FLAC,
        cancel: CancelToken,
        log: logging.Logger,
    ) -> MixResult:
        """Sum ordered Stem masters into one lossless temporary mix.

        Each Stem's Mixer gain is applied before the sum; the Artifact set's
        presentation gain is applied once after it. Mute and Solo filter the
        inputs, with Mute winning a Stem that carries both. All Stems muted
        yields silence of the longest input's duration, not an error. The
        returned peak is measured on the post-gain float sum before encoding, so
        it may exceed 0 dBFS. FLAC stores integer PCM and cannot represent that
        peak, so a hot mix is written as float WAV rather than clamped.

        ``deferred_gain_db`` is a gain a later stage will apply, so it is never
        added to the audio or the returned peak. It changes only the FLAC-versus-
        float-WAV decision. The decision keeps the staging file out of FLAC when
        the un-gained sum already exceeds full scale, and also when the deferred
        gain would push a quiet sum past it.
        """
        cancel.check()
        if not stems:
            raise ValueError("mix_stems needs at least one Stem")
        if not math.isfinite(presentation_gain_db):
            raise ValueError("presentation_gain_db must be finite")
        if not math.isfinite(deferred_gain_db):
            raise ValueError("deferred_gain_db must be finite")
        roles = [stem.role for stem in stems]
        if len(set(roles)) != len(roles):
            raise ValueError("each Stem role may appear at most once")

        infos = [self.probe(stem.master) for stem in stems]
        for stem, info in zip(stems, infos, strict=True):
            if info.codec == "mp3":
                raise StemForgeError(
                    errors.MEDIA_VALIDATION_FAILED,
                    "a Mixer input must be a Stem master, not an MP3 preview",
                    context={"path": str(stem.master)},
                )
        duration_s = max(info.duration_s for info in infos)
        audible = _audible_stems(stems)
        peak_dbfs = self._measure_mix_peak(
            audible,
            presentation_gain_db,
            duration_s,
            cancel=cancel,
            log=log,
        )
        actual = _mix_format_for_peak(fmt, max(peak_dbfs, peak_dbfs + deferred_gain_db))
        target = _mix_target(dst, actual)

        argv, graph = self._mix_arguments(
            audible,
            presentation_gain_db,
            duration_s,
            verbose=False,
        )
        argv.extend(
            [
                "-filter_complex",
                graph,
                "-map",
                "[out]",
                "-ac",
                str(CANONICAL_CHANNELS),
                "-ar",
                str(CANONICAL_SAMPLE_RATE),
            ]
        )
        if actual is MixFormat.FLAC:
            argv.extend(
                [
                    "-c:a",
                    "flac",
                    "-sample_fmt",
                    "s32",
                    "-bits_per_raw_sample",
                    "24",
                    "-compression_level",
                    "8",
                ]
            )
            expect = _Expect(
                codec="flac",
                duration_s=duration_s,
                format="flac",
                bit_depth=24,
                video=False,
            )
        else:
            argv.extend(["-c:a", CANONICAL_CODEC, "-rf64", "auto"])
            expect = _Expect(
                codec=CANONICAL_CODEC,
                duration_s=duration_s,
                format="wav",
                video=False,
            )
        self._encode(argv, target, expect, operation="mix", cancel=cancel, log=log)
        return MixResult(path=target, format=actual, peak_dbfs=peak_dbfs)

    def _measure_mix_peak(
        self,
        stems: Sequence[StemMixInput],
        presentation_gain_db: float,
        duration_s: float,
        *,
        cancel: CancelToken,
        log: logging.Logger,
    ) -> float:
        argv, graph = self._mix_arguments(
            stems,
            presentation_gain_db,
            duration_s,
            verbose=True,
        )
        argv.extend(
            [
                "-filter_complex",
                f"{graph};[out]astats[measured]",
                "-map",
                "[measured]",
                "-f",
                "null",
                "-",
            ]
        )
        log.debug("media: measure mix %s", _describe(argv))
        try:
            run = process.run_capture(
                argv,
                cancel_check=cancel.check,
                on_stderr_line=lambda line: log.debug("ffmpeg: %s", line),
            )
        except TimeoutError as error:
            raise StemForgeError(
                errors.MEDIA_ENCODE_FAILED,
                "ffmpeg could not measure the mix",
                retryable=True,
                detail=str(error),
            ) from error
        if not run.ok:
            raise StemForgeError(
                errors.MEDIA_ENCODE_FAILED,
                "ffmpeg could not measure the mix",
                retryable=True,
                detail=_tail(run.stderr) or None,
            )
        peak = _read_peak(run.stderr)
        if peak is None:
            raise StemForgeError(
                errors.MEDIA_ENCODE_FAILED,
                "ffmpeg could not measure the mix",
                retryable=True,
                detail="astats reported no peak",
            )
        return peak

    def _mix_arguments(
        self,
        stems: Sequence[StemMixInput],
        presentation_gain_db: float,
        duration_s: float,
        *,
        verbose: bool,
    ) -> tuple[list[str], str]:
        argv = [
            str(self.ffmpeg),
            "-hide_banner",
            "-nostats",
            "-nostdin",
            "-y",
            "-v",
            "info" if verbose else "error",
        ]
        if stems:
            for stem in stems:
                argv.extend(["-i", str(stem.master)])
            chain = [
                f"[{index}:a]volume={_db(stem.gain_db)}dB[stem{index}]"
                for index, stem in enumerate(stems)
            ]
            labels = "".join(f"[stem{index}]" for index in range(len(stems)))
            chain.append(f"{labels}amix=inputs={len(stems)}:normalize=0:duration=longest[summed]")
            chain.append(f"[summed]volume={_db(presentation_gain_db)}dB[out]")
        else:
            argv.extend(
                [
                    "-f",
                    "lavfi",
                    "-t",
                    f"{duration_s:.6f}",
                    "-i",
                    "anullsrc=channel_layout=stereo:sample_rate=44100",
                ]
            )
            chain = [f"[0:a]volume={_db(presentation_gain_db)}dB[out]"]
        return argv, ";".join(chain)

    # --- internals ---------------------------------------------------------

    def _decode_argv(self, src: Path, partial: Path, source: MediaInfo) -> list[str]:
        argv = [
            str(self.ffmpeg),
            "-v",
            "error",
            "-y",
            "-nostdin",
            "-i",
            str(src),
            "-map",
            "0:a:0",
            "-vn",
            "-sn",
            "-dn",
        ]
        if source.sample_rate != CANONICAL_SAMPLE_RATE or source.channels != CANONICAL_CHANNELS:
            if source.sample_rate != CANONICAL_SAMPLE_RATE and self.supports_soxr():
                argv.extend(["-af", "aresample=resampler=soxr:precision=28"])
            argv.extend(["-ac", str(CANONICAL_CHANNELS), "-ar", str(CANONICAL_SAMPLE_RATE)])
        argv.extend(["-c:a", CANONICAL_CODEC, "-rf64", "auto", str(partial)])
        return argv

    def _detect_soxr(self) -> bool:
        # FFmpeg lists filter names under ``-filters`` but resampler engines are
        # AVOptions of ``aresample``; this header is where ``soxr`` appears.
        try:
            run = process.run_capture(
                [str(self.ffmpeg), "-hide_banner", "-h", "filter=aresample"],
                timeout_s=PROBE_TIMEOUT_S,
            )
        except OSError, TimeoutError:
            return False
        return run.ok and _SOXR_LINE.search(run.stdout) is not None

    def _probe_document(self, path: Path) -> dict[str, object]:
        argv = [
            str(self.ffprobe),
            "-v",
            "error",
            "-print_format",
            "json",
            "-show_format",
            "-show_streams",
            str(path),
        ]
        try:
            run = process.run_capture(argv, timeout_s=PROBE_TIMEOUT_S)
        except TimeoutError as error:
            raise _probe_error(path, "ffprobe timed out") from error
        except OSError as error:
            raise _probe_error(path, str(error)) from error
        if not run.ok:
            raise _probe_error(path, _tail(run.stderr))
        try:
            payload = json.loads(run.stdout)
        except json.JSONDecodeError as error:
            raise _probe_error(path, "ffprobe returned invalid JSON") from error
        if not isinstance(payload, dict):
            raise _probe_error(path, "ffprobe returned no document")
        return cast(dict[str, object], payload)

    def _validate(self, path: Path, expect: _Expect, *, operation: str) -> MediaInfo:
        try:
            document = self._probe_document(path)
            info = _media_info(document, _require_audio(document, path))
        except StemForgeError as error:
            if error.code not in (errors.MEDIA_PROBE_FAILED, errors.IMPORT_NO_AUDIO_STREAM):
                raise
            raise _validation_error(path, operation, f"unreadable output: {error.code}") from error

        problems: list[str] = []
        if info.codec != expect.codec:
            problems.append(f"codec={info.codec}")
        if info.sample_rate != CANONICAL_SAMPLE_RATE:
            problems.append(f"sample_rate={info.sample_rate}")
        if info.channels != CANONICAL_CHANNELS:
            problems.append(f"channels={info.channels}")
        if expect.duration_s is not None and expect.duration_s > 0:
            drift = abs(info.duration_s - expect.duration_s)
            if drift > expect.duration_tolerance_s:
                problems.append(f"duration_drift={drift:.3f}")
        if expect.format is not None and info.format != expect.format:
            problems.append(f"format={info.format}")
        if expect.bit_depth is not None and info.bit_depth != expect.bit_depth:
            problems.append(f"bit_depth={info.bit_depth}")
        if expect.bit_rate is not None and (
            info.bit_rate is None or abs(info.bit_rate - expect.bit_rate) > expect.bit_rate * 0.05
        ):
            problems.append(f"bit_rate={info.bit_rate}")
        if expect.video is not None and _has_video(document) != expect.video:
            problems.append(f"video={_has_video(document)}")
        if problems:
            raise _validation_error(path, operation, ", ".join(problems))
        return info


@dataclass(frozen=True, slots=True)
class _Expect:
    """What a produced file must look like."""

    codec: str
    duration_s: float | None = None
    format: str | None = None
    bit_depth: int | None = None
    bit_rate: int | None = None
    video: bool | None = None
    duration_tolerance_s: float = DURATION_TOLERANCE_S


def _validated_section(
    src: Path,
    source: MediaInfo,
    section: Section | None,
) -> Section | None:
    """Validate the optional export Section against the probed source.

    The sample indexes belong to the canonical 44.1 kHz timeline; interpreting
    them on any other rate would silently move both boundaries, so a
    non-canonical source is rejected instead of trimmed at the wrong time.
    """
    if section is None:
        return None
    if source.sample_rate != CANONICAL_SAMPLE_RATE:
        raise _section_error(
            src,
            "a section export requires canonical 44.1 kHz audio",
            sample_rate=source.sample_rate,
        )
    return section


def _section_error(
    path: Path,
    message: str,
    **context: object,
) -> StemForgeError:
    return StemForgeError(
        errors.MEDIA_VALIDATION_FAILED,
        message,
        retryable=True,
        detail="section",
        context={"path": str(path), **context},
    )


def _export_filter(gain_db: float, section: Section | None) -> str:
    """The export audio chain; a Section is cut before its Presentation gain is applied."""
    if section is None:
        return f"volume={gain_db}dB"
    return (
        f"atrim=start_sample={section.start_sample}:end_sample={section.end_sample},"
        f"asetpts=PTS-STARTPTS,volume={gain_db}dB"
    )


def _section_duration_tolerance(fmt: ExportFormat) -> float:
    """One sample for lossless output; one encoder frame for MP3.

    The global 50 ms tolerance would accept a Section that lost or gained
    audible audio at either boundary, so a Section never uses it.
    """
    if fmt is ExportFormat.MP3_320:
        return 1_152 / CANONICAL_SAMPLE_RATE
    return 1 / CANONICAL_SAMPLE_RATE


def _media_info(document: dict[str, object], audio: dict[str, object]) -> MediaInfo:
    container = _mapping(document.get("format"))
    duration = _as_float(container.get("duration"))
    if duration is None:
        duration = _as_float(audio.get("duration")) or 0.0
    tags = _merged_tags(container, audio)
    return MediaInfo(
        codec=_as_str(audio.get("codec_name")),
        sample_rate=_as_int(audio.get("sample_rate")) or 0,
        channels=_as_int(audio.get("channels")) or 0,
        duration_s=duration,
        format=_as_str(container.get("format_name")),
        tags=MappingProxyType(tags),
        bit_depth=_as_int(audio.get("bits_per_raw_sample"))
        or _as_int(audio.get("bits_per_sample")),
        bit_rate=_as_int(audio.get("bit_rate")) or _as_int(container.get("bit_rate")),
    )


def _merged_tags(container: dict[str, object], audio: dict[str, object]) -> Mapping[str, str]:
    merged: dict[str, str] = {}
    for source in (container.get("tags"), audio.get("tags")):
        for key, value in _mapping(source).items():
            if isinstance(value, str):
                merged[key.lower()] = value
    return merged


def _require_audio(document: dict[str, object], path: Path) -> dict[str, object]:
    streams = _streams(document)
    for stream in streams:
        if _as_str(stream.get("codec_type")) == "audio":
            return stream
    if not streams:
        raise _probe_error(path, "ffprobe reported no streams")
    raise StemForgeError(
        errors.IMPORT_NO_AUDIO_STREAM,
        "source has no audio stream",
        detail=f"streams={len(streams)}",
        context={"path": str(path)},
    )


def _streams(document: dict[str, object]) -> list[dict[str, object]]:
    raw = document.get("streams")
    if not isinstance(raw, list):
        return []
    return [cast(dict[str, object], item) for item in raw if isinstance(item, dict)]


def _has_video(document: dict[str, object]) -> bool:
    return any(_as_str(stream.get("codec_type")) == "video" for stream in _streams(document))


def _attached_picture(document: dict[str, object]) -> dict[str, object] | None:
    for stream in _streams(document):
        disposition = _mapping(stream.get("disposition"))
        if (
            _as_str(stream.get("codec_type")) == "video"
            and _as_int(disposition.get("attached_pic")) == 1
        ):
            return stream
    return None


def _tag(tags: Mapping[str, str], field: str) -> str:
    for key in _TAG_ALIASES.get(field, (field,)):
        value = tags.get(key)
        if value:
            return value
    return ""


def _mapping(value: object) -> dict[str, object]:
    return cast(dict[str, object], value) if isinstance(value, dict) else {}


def _as_str(value: object) -> str:
    return value if isinstance(value, str) else ""


def _as_int(value: object) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().lstrip("-").isdigit():
        return int(value)
    return None


def _as_float(value: object) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        number = float(value)
    elif isinstance(value, str):
        try:
            number = float(value)
        except ValueError:
            return None
    else:
        return None
    return number if math.isfinite(number) else None


def _audible_stems(stems: Sequence[StemMixInput]) -> tuple[StemMixInput, ...]:
    """The Stems the shared Mute/Solo rule leaves in, in their supplied order."""
    sounding = set(audible_roles((stem.role, stem.muted, stem.soloed) for stem in stems))
    return tuple(stem for stem in stems if stem.role in sounding)


def _mix_format_for_peak(fmt: MixFormat, peak_dbfs: float) -> MixFormat:
    """Keep a hot mix out of FLAC, whose integer samples stop at full scale."""
    if fmt is MixFormat.FLAC and peak_dbfs > 0.0:
        return MixFormat.WAV
    return fmt


def _mix_target(dst: Path, fmt: MixFormat) -> Path:
    """The destination with the chosen format's suffix, so the path never lies."""
    return dst if dst.suffix.lower() == fmt.suffix else dst.with_suffix(fmt.suffix)


def _db(value: float) -> str:
    return f"{value:g}"


def _read_peak(text: str) -> float | None:
    matches = _PEAK_LEVEL.findall(text)
    if not matches:
        return None
    return max(float("-inf") if value == "-inf" else float(value) for value in matches)


def _read_window_peaks(text: str) -> list[float]:
    """The loudest channel peak in each ``ametadata`` window, in sample order."""
    windows: list[float] = []
    for block in text.split("frame:")[1:]:
        loudest = float("-inf")
        for line in block.splitlines():
            match = _WINDOW_PEAK.match(line.strip())
            if match is None:
                continue
            level = _db_level(match.group(1))
            if level is not None and level > loudest:
                loudest = level
        windows.append(loudest)
    return windows


def _db_level(value: str) -> float | None:
    if value == "-inf":
        return float("-inf")
    try:
        number = float(value)
    except ValueError:
        return None
    return number if math.isfinite(number) else None


def _fold_buckets(windows: list[float]) -> list[float]:
    """Exactly 1,000 buckets: merge an oversized tail, pad a short file.

    ``asetnsamples`` emits one window per bucket plus any remainder. Merging the
    remainder into the last bucket by maximum keeps every sample represented,
    so a loud final partial window cannot fall off the strip.
    """
    if len(windows) > WAVEFORM_BUCKET_COUNT:
        windows = [
            *windows[: WAVEFORM_BUCKET_COUNT - 1],
            max(windows[WAVEFORM_BUCKET_COUNT - 1 :]),
        ]
    missing = WAVEFORM_BUCKET_COUNT - len(windows)
    return [*windows, *(float("-inf") for _ in range(missing))]


def _linear_peak(dbfs: float) -> float:
    if dbfs == float("-inf"):
        return 0.0
    return max(0.0, 10 ** (dbfs / 20))


def _partial_path(dst: Path) -> Path:
    if dst.suffix:
        return dst.with_name(f"{dst.stem}.partial{dst.suffix}")
    return dst.with_name(f"{dst.name}.partial")


def _remove(path: Path) -> None:
    with contextlib.suppress(FileNotFoundError):
        path.unlink()


def _tail(text: str, limit: int = ERROR_TAIL_CHARS) -> str:
    stripped = text.strip()
    return stripped[-limit:] if len(stripped) > limit else stripped


def _describe(argv: Sequence[str]) -> str:
    return " ".join(argv)


def _measure_peak_error(path: Path, detail: str) -> StemForgeError:
    return StemForgeError(
        errors.MEDIA_ENCODE_FAILED,
        "ffmpeg could not measure the sample peak",
        retryable=True,
        detail=_tail(detail) or None,
        context={"path": str(path)},
    )


def _probe_error(path: Path, detail: str) -> StemForgeError:
    return StemForgeError(
        errors.MEDIA_PROBE_FAILED,
        f"ffprobe could not read {path.name}",
        detail=_tail(detail) or None,
        context={"path": str(path)},
    )


def _validation_error(path: Path, operation: str, detail: str) -> StemForgeError:
    return StemForgeError(
        errors.MEDIA_VALIDATION_FAILED,
        f"{operation} produced an invalid file",
        retryable=True,
        detail=detail,
        context={"path": str(path)},
    )


def _bundle_error(name: str, error: FileNotFoundError) -> StemForgeError:
    return StemForgeError(
        errors.PREFLIGHT_BUNDLE_DAMAGED,
        f"the bundled {name} is missing",
        detail=str(error),
    )
