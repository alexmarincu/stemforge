"""Conformance and configuration checks for the shared UI ``MediaTool`` fake."""

from __future__ import annotations

import inspect
import logging
from pathlib import Path

import pytest
from media_fake import FakeMedia, MediaProfile

from stemforge import errors
from stemforge.domain.cancellation import CancelToken
from stemforge.domain.section import Section
from stemforge.engines.media import MediaTool, MixFormat, StemMixInput
from stemforge.errors import StemForgeError

pytestmark = pytest.mark.ui

_LOGGER = logging.getLogger("stemforge.tests.media_fake")

_PROTOCOL_METHODS = {
    name: member
    for name, member in inspect.getmembers(MediaTool)
    if inspect.isfunction(member) and not name.startswith("_")
}


def test_the_shared_fake_matches_every_media_tool_signature() -> None:
    """A protocol change must fail here instead of drifting in nine suites."""
    assert _PROTOCOL_METHODS, "MediaTool exposes no methods to compare"
    for name, protocol_method in _PROTOCOL_METHODS.items():
        fake_method = getattr(FakeMedia, name, None)
        assert fake_method is not None, f"FakeMedia does not implement MediaTool.{name}"
        assert inspect.signature(fake_method) == inspect.signature(protocol_method), (
            f"FakeMedia.{name} has drifted from MediaTool.{name}"
        )


def test_probe_reports_the_default_source_as_wav(tmp_path) -> None:
    info = FakeMedia().probe(tmp_path / "Song.wav")

    assert info.format == "wav"
    assert info.codec == "pcm_f32le"
    assert (info.sample_rate, info.channels) == (44_100, 2)


def test_probe_reports_a_configured_non_wav_source_with_depth_and_rate(tmp_path) -> None:
    profile = MediaProfile(
        codec="flac",
        format="flac",
        sample_rate=96_000,
        channels=2,
        bit_depth=24,
        bit_rate=2_304_000,
    )
    info = FakeMedia(formats={".flac": profile}).probe(tmp_path / "Lossless.flac")

    assert (info.format, info.codec) == ("flac", "flac")
    assert (info.sample_rate, info.channels) == (96_000, 2)
    assert (info.bit_depth, info.bit_rate) == (24, 2_304_000)


def test_an_empty_metadata_title_stays_empty_for_the_import_fallback(tmp_path) -> None:
    fake = FakeMedia(title="")
    source = tmp_path / "Untitled.wav"
    source.write_bytes(b"source")

    assert fake.extract_metadata(source).title == ""


def test_extract_cover_returns_a_real_staged_cover(tmp_path) -> None:
    artwork = tmp_path / "art.png"
    artwork.write_bytes(b"\x89PNG fake cover")
    fake = FakeMedia(cover=artwork)
    staging = tmp_path / "staging"

    cover = fake.extract_cover(tmp_path / "Song.wav", staging)

    assert cover == staging / "cover.png"
    assert cover.read_bytes() == artwork.read_bytes()


def test_extract_cover_returns_none_without_configured_art(tmp_path) -> None:
    assert FakeMedia().extract_cover(tmp_path / "Song.wav", tmp_path / "staging") is None


def test_measure_peak_records_the_request_and_returns_the_configured_peak(
    tmp_path: Path,
) -> None:
    fake = FakeMedia(measured_peak_dbfs=-7.5)
    source = tmp_path / "Song.wav"

    measured = fake.measure_peak(
        source,
        section=Section(1, 2),
        gain_db=-3.0,
        cancel=CancelToken(),
        log=_LOGGER,
    )

    assert measured == -7.5
    assert fake.measure_peak_calls == [(source, Section(1, 2), -3.0)]


def _stem(tmp_path: Path, role: str, payload: bytes) -> StemMixInput:
    master = tmp_path / f"{role}.wav"
    master.write_bytes(payload)
    return StemMixInput(role=role, master=master, gain_db=1.5)


def test_mix_stems_writes_a_deterministic_stand_in_and_returns_the_peak(tmp_path: Path) -> None:
    fake = FakeMedia(mix_peak_dbfs=2.5)
    drums = _stem(tmp_path, "drums", b"drums")
    bass = _stem(tmp_path, "bass", b"bass")
    target = tmp_path / "out" / "mix.flac"

    result = fake.mix_stems(
        [drums, bass],
        target,
        presentation_gain_db=-3.0,
        cancel=CancelToken(),
        log=_LOGGER,
    )

    assert result.path == target
    assert result.format is MixFormat.FLAC
    assert result.peak_dbfs == 2.5
    assert target.read_bytes() == b"mix:drums|bass"
    assert fake.last_mix == (drums, bass)
    assert fake.last_presentation_gain_db == -3.0
    assert fake.mix_calls == 1


def test_mix_stems_uses_the_requested_format_suffix(tmp_path: Path) -> None:
    fake = FakeMedia()
    drums = _stem(tmp_path, "drums", b"drums")

    result = fake.mix_stems(
        [drums],
        tmp_path / "mix.flac",
        presentation_gain_db=0.0,
        fmt=MixFormat.WAV,
        cancel=CancelToken(),
        log=_LOGGER,
    )

    assert result.format is MixFormat.WAV
    assert result.path == tmp_path / "mix.wav"
    assert result.path.exists()


def test_mix_stems_raises_the_configured_failure_without_writing(tmp_path: Path) -> None:
    failure = StemForgeError(errors.MEDIA_ENCODE_FAILED, "fake mix failure")
    fake = FakeMedia(fail_mix=failure)
    drums = _stem(tmp_path, "drums", b"drums")
    target = tmp_path / "mix.flac"

    with pytest.raises(StemForgeError) as raised:
        fake.mix_stems(
            [drums],
            target,
            presentation_gain_db=0.0,
            cancel=CancelToken(),
            log=_LOGGER,
        )

    assert raised.value is failure
    assert not target.exists()


def test_mix_stems_does_not_start_after_cancellation(tmp_path: Path) -> None:
    fake = FakeMedia()
    drums = _stem(tmp_path, "drums", b"drums")
    token = CancelToken()
    token.cancel()

    with pytest.raises(errors.JobCancelled):
        fake.mix_stems(
            [drums],
            tmp_path / "mix.flac",
            presentation_gain_db=0.0,
            cancel=token,
            log=_LOGGER,
        )

    assert fake.mix_calls == 0
    assert not (tmp_path / "mix.flac").exists()
