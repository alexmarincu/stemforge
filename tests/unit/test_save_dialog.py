"""The native save-dialog wrapper: filters, extension repair, and path trust.

The backend is injected so these tests never import pywebview's window stack and
never open a dialog. pywebview owns the strict filter grammar; the filename and
extension rules are owned elsewhere.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from pathlib import Path

import pytest

from stemforge.integration.dialogs import (
    NATIVE_SAVE_FILTERS,
    SAVE_AUDIO_EXTENSIONS,
    SAVE_FILTERS,
    NativeSaveDialog,
    SaveRefusal,
    SaveSelection,
    normalize_save_name,
    normalize_save_path,
    save_filter_for,
)

pytestmark = pytest.mark.unit

# pywebview 6.2.1 ``util.parse_file_type``, copied verbatim.
_FILTER_GRAMMAR = re.compile(r"^([\w ]+)\((\*(?:\.(?:\w+|\*))*(?:;\*(?:\.(?:\w+|\*))*)*)\)$")


class FakeSaveBackend:
    """Records the save request and returns a scripted selection."""

    def __init__(self, result: Sequence[str] | None) -> None:
        self.result = result
        self.calls: list[tuple[str, str | None, tuple[str, ...]]] = []

    async def save_file(
        self,
        *,
        default_name: str,
        directory: str | None,
        file_types: tuple[str, ...],
    ) -> Sequence[str] | None:
        self.calls.append((default_name, directory, file_types))
        return self.result


def test_each_format_has_one_strict_filter() -> None:
    assert SAVE_AUDIO_EXTENSIONS == (".wav", ".flac", ".mp3")
    assert SAVE_FILTERS == {
        ".wav": "WAV 24 bit (*.wav)",
        ".flac": "FLAC 24 bit (*.flac)",
        ".mp3": "MP3 320 kbps (*.mp3)",
    }
    for suffix, value in SAVE_FILTERS.items():
        match = _FILTER_GRAMMAR.fullmatch(value)
        assert match is not None, value
        assert match.group(2) == f"*{suffix}"


def test_filter_lookup_accepts_an_extension_with_or_without_a_dot() -> None:
    assert save_filter_for("wav") == SAVE_FILTERS[".wav"]
    assert save_filter_for(".FLAC") == SAVE_FILTERS[".flac"]
    assert save_filter_for("m4a", native=True) == NATIVE_SAVE_FILTERS[".m4a"]
    with pytest.raises(ValueError, match="unsupported export suffix"):
        save_filter_for(".ogg")
    with pytest.raises(ValueError, match="unsupported export suffix"):
        save_filter_for(".ogg", native=True)


def test_every_native_suffix_has_a_strict_filter() -> None:
    assert NATIVE_SAVE_FILTERS == {
        ".wav": "WAV audio (*.wav)",
        ".flac": "FLAC audio (*.flac)",
        ".mp3": "MP3 audio (*.mp3)",
        ".m4a": "M4A audio (*.m4a)",
    }
    for suffix, value in NATIVE_SAVE_FILTERS.items():
        match = _FILTER_GRAMMAR.fullmatch(value)
        assert match is not None, value
        assert match.group(2) == f"*{suffix}"


@pytest.mark.parametrize("suffix", SAVE_AUDIO_EXTENSIONS)
async def test_save_passes_the_default_name_directory_and_matching_filter(
    tmp_path: Path, suffix: str
) -> None:
    chosen = tmp_path / f"Song - Vocals{suffix}"
    backend = FakeSaveBackend([str(chosen)])
    dialog = NativeSaveDialog(backend=backend)

    selection = await dialog.save_audio_file(
        default_name=f"Song - Vocals{suffix}",
        suffix=suffix,
        directory=tmp_path,
    )

    assert selection == SaveSelection(path=chosen, corrected=False, typed_name=chosen.name)
    assert backend.calls == [(f"Song - Vocals{suffix}", str(tmp_path), (SAVE_FILTERS[suffix],))]


async def test_a_missing_directory_is_not_sent_to_pywebview(tmp_path: Path) -> None:
    backend = FakeSaveBackend([str(tmp_path / "Song.wav")])
    dialog = NativeSaveDialog(backend=backend)

    await dialog.save_audio_file(
        default_name="Song.wav",
        suffix=".wav",
        directory=tmp_path / "gone",
    )

    assert backend.calls[0][1] is None


async def test_cancel_returns_none() -> None:
    dialog = NativeSaveDialog(backend=FakeSaveBackend(None))

    assert await dialog.save_audio_file(default_name="Song.wav", suffix=".wav") is None


@pytest.mark.parametrize(
    "fake_path",
    [
        r"C:\fakepath\song.wav",
        "file:///home/me/song.wav",
        "https://example.test/song.wav",
        "relative/song.wav",
        "",
        "   ",
    ],
)
async def test_browser_fake_paths_are_never_accepted(fake_path: str) -> None:
    dialog = NativeSaveDialog(backend=FakeSaveBackend([fake_path]))

    assert await dialog.save_audio_file(default_name="Song.wav", suffix=".wav") is None


async def test_a_typed_known_audio_extension_is_replaced_not_used_to_switch_format(
    tmp_path: Path,
) -> None:
    chosen = tmp_path / "Song - Vocals.flac"
    dialog = NativeSaveDialog(backend=FakeSaveBackend([str(chosen)]))

    selection = await dialog.save_audio_file(
        default_name="Song - Vocals.wav",
        suffix=".wav",
    )

    assert selection is not None
    assert selection.path == tmp_path / "Song - Vocals.wav"
    assert selection.corrected is True
    assert selection.typed_name == "Song - Vocals.flac"


async def test_a_typed_extension_is_case_insensitive_when_it_matches(
    tmp_path: Path,
) -> None:
    chosen = tmp_path / "Song.FLAC"
    dialog = NativeSaveDialog(backend=FakeSaveBackend([str(chosen)]))

    selection = await dialog.save_audio_file(default_name="Song.flac", suffix=".flac")

    assert selection is not None
    assert selection.path == tmp_path / "Song.flac"
    assert selection.corrected is False


async def test_a_native_m4a_selection_uses_its_own_filter_and_keeps_its_suffix(
    tmp_path: Path,
) -> None:
    chosen = tmp_path / "Song.m4a"
    backend = FakeSaveBackend([str(chosen)])
    dialog = NativeSaveDialog(backend=backend)

    selection = await dialog.save_audio_file(
        default_name="Song.m4a",
        suffix=".m4a",
        native=True,
    )

    assert selection == SaveSelection(path=chosen, corrected=False, typed_name=chosen.name)
    assert backend.calls == [("Song.m4a", None, (NATIVE_SAVE_FILTERS[".m4a"],))]


async def test_a_typed_wrong_audio_extension_is_replaced_by_the_native_suffix(
    tmp_path: Path,
) -> None:
    chosen = tmp_path / "Song.wav"
    dialog = NativeSaveDialog(backend=FakeSaveBackend([str(chosen)]))

    selection = await dialog.save_audio_file(
        default_name="Song.flac",
        suffix=".flac",
        native=True,
    )

    assert selection is not None
    assert selection.path == tmp_path / "Song.flac"
    assert selection.corrected is True
    assert selection.typed_name == "Song.wav"


async def test_a_missing_extension_is_appended(tmp_path: Path) -> None:
    chosen = tmp_path / "Song"
    dialog = NativeSaveDialog(backend=FakeSaveBackend([str(chosen)]))

    selection = await dialog.save_audio_file(default_name="Song.mp3", suffix=".mp3")

    assert selection is not None
    assert selection.path == tmp_path / "Song.mp3"
    assert selection.corrected is False


@pytest.mark.parametrize("typed", [".wav", "...", "   "])
async def test_a_confirmed_name_with_no_base_is_refused_not_fallback_written(
    tmp_path: Path, typed: str
) -> None:
    dialog = NativeSaveDialog(backend=FakeSaveBackend([str(tmp_path / typed)]))

    selection = await dialog.save_audio_file(default_name="Song.wav", suffix=".wav")

    assert selection == SaveRefusal(reason="empty_base")


@pytest.mark.parametrize(
    ("default_name", "suffix", "seeded"),
    [(".wav", ".wav", "Export.wav"), ("...", ".wav", "Export.wav"), ("   ", ".mp3", "Export.mp3")],
)
async def test_the_dialog_is_never_seeded_with_a_name_that_sanitises_away(
    default_name: str, suffix: str, seeded: str
) -> None:
    backend = FakeSaveBackend(None)
    dialog = NativeSaveDialog(backend=backend)

    await dialog.save_audio_file(default_name=default_name, suffix=suffix)

    assert backend.calls[0][0] == seeded


@pytest.mark.parametrize(
    ("typed", "suffix", "expected", "corrected", "base_empty"),
    [
        ("Song", ".wav", "Song.wav", False, False),
        ("Song.flac", ".wav", "Song.wav", True, False),
        ("Song.m4a", ".mp3", "Song.mp3", True, False),
        ("Song.FLAC", ".flac", "Song.flac", False, False),
        ("song.tar.gz", ".wav", "song.tar.gz.wav", False, False),
        ("CON.wav", ".wav", "_CON.wav", False, False),
        ("track: <bad> / name? * .wav", ".wav", "track_ _bad_ _ name_ _.wav", False, False),
        ("Export", ".wav", "Export.wav", False, False),
        ("Export.wav", ".wav", "Export.wav", False, False),
        (".wav", ".wav", "Export.wav", False, True),
        (".flac", ".wav", "Export.wav", True, True),
        ("...", ".wav", "Export.wav", False, True),
        ("   ", ".mp3", "Export.mp3", False, True),
    ],
)
def test_default_names_are_windows_safe_and_extension_normalized(
    typed: str, suffix: str, expected: str, corrected: bool, base_empty: bool
) -> None:
    result = normalize_save_name(typed, suffix)

    assert result.name == expected
    assert result.corrected is corrected
    assert result.base_empty is base_empty


@pytest.mark.parametrize(
    ("typed", "suffix"),
    [
        (".wav", ".wav"),
        ("....wav", ".wav"),
        ("...", ".wav"),
        (" .wav", ".wav"),
        (".flac", ".wav"),
        ("   ", ".wav"),
    ],
)
def test_a_confirmed_name_that_sanitises_away_is_refused(
    tmp_path: Path, typed: str, suffix: str
) -> None:
    assert normalize_save_path(str(tmp_path / typed), suffix) == SaveRefusal(reason="empty_base")


def test_a_lone_dot_name_is_refused_before_pathlib_collapses_it(tmp_path: Path) -> None:
    assert normalize_save_path(f"{tmp_path}/.", ".wav") == SaveRefusal(reason="empty_base")


def test_a_literal_export_name_is_a_real_name_and_is_accepted(tmp_path: Path) -> None:
    assert normalize_save_path(str(tmp_path / "Export.wav"), ".wav") == SaveSelection(
        path=tmp_path / "Export.wav",
        corrected=False,
        typed_name="Export.wav",
    )


def test_a_name_is_capped_below_the_windows_filename_limit() -> None:
    result = normalize_save_name(f"{'a' * 300}.flac", ".wav")

    assert result.name.endswith(".wav")
    assert len(result.name.encode("utf-8")) <= 255
    assert result.corrected is True


def test_normalize_save_path_trusts_only_absolute_native_paths(tmp_path: Path) -> None:
    real = tmp_path / "Song.wav"

    assert normalize_save_path(str(real), ".wav") == SaveSelection(real, False, "Song.wav")
    assert normalize_save_path(r"C:\fakepath\Song.wav", ".wav") is None
    assert normalize_save_path("file:///tmp/Song.wav", ".wav") is None
    assert normalize_save_path("Song.wav", ".wav") is None
