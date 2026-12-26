"""Pure export naming, collision, and destination-space helpers."""

from __future__ import annotations

from math import ceil
from pathlib import Path

import pytest

from warblekit.domain.export_template import (
    DEFAULT_EXPORT_FILENAME_TEMPLATE,
    ExportFilenameTemplateError,
)
from warblekit.pipeline.export_names import (
    MAX_BASE_CHARS,
    MAX_FILENAME_BYTES,
    ROLE_LABELS,
    destination_base_name,
    export_filename,
    has_base_content,
    render_export_base_name,
    required_export_space,
    sanitize_base_name,
    section_suffix,
    suggest_base_name,
    unique_export_path,
)

pytestmark = pytest.mark.unit

_FORBIDDEN = frozenset('<>:"/\\|?*')
_RESERVED = frozenset(
    {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        *(f"COM{index}" for index in range(1, 10)),
        *(f"LPT{index}" for index in range(1, 10)),
    }
)


def _has_forbidden(name: str) -> bool:
    return any(character in _FORBIDDEN or ord(character) < 32 for character in name)


def test_illegal_windows_characters_are_replaced() -> None:
    assert sanitize_base_name('A/B\\C:D*E?F"G<H>I|J') == "A_B_C_D_E_F_G_H_I_J"


def test_control_characters_are_replaced() -> None:
    assert sanitize_base_name("A\x00B\nC\tD") == "A_B_C_D"


def test_trailing_dots_and_spaces_are_removed() -> None:
    assert sanitize_base_name("  Song name. . ") == "Song name"


def test_an_all_dots_name_falls_back_to_a_safe_stem() -> None:
    assert sanitize_base_name("...") == "Export"
    assert sanitize_base_name("   ") == "Export"


def test_a_base_with_no_content_is_reported_before_the_fallback() -> None:
    assert has_base_content("Song") is True
    assert has_base_content("Export") is True
    assert has_base_content("...") is False
    assert has_base_content("   ") is False


def test_reserved_device_names_are_prefixed() -> None:
    for name in ("CON", "con", "PRN", "AUX", "NUL", "COM1", "COM9", "LPT1", "LPT9"):
        assert sanitize_base_name(name) == f"_{name}"


def test_reserved_names_with_an_extension_are_still_reserved() -> None:
    assert sanitize_base_name("nul.flac") == "_nul.flac"
    assert sanitize_base_name("CONSOLE") == "CONSOLE"


def test_the_suggested_base_name_is_capped() -> None:
    assert len(sanitize_base_name("a" * 300)) == MAX_BASE_CHARS


def test_a_multibyte_name_never_exceeds_the_byte_cap() -> None:
    name = export_filename("😀" * 300, ".mp3")

    assert len(name.encode("utf-8")) <= MAX_FILENAME_BYTES
    assert name.endswith(".mp3")


def test_suggested_names_follow_the_pinned_pattern() -> None:
    assert suggest_base_name("Song") == "Song"
    assert suggest_base_name("Song", role="vocals") == "Song - Vocals"
    assert suggest_base_name("Song", role="guitar") == "Song - Guitar"
    assert suggest_base_name("Song", role="piano") == "Song - Piano"
    assert suggest_base_name("Song", role="instrumental") == "Song - Instrumental"
    assert suggest_base_name("Song", semitones=3) == "Song +3st"
    assert suggest_base_name("Song", role="vocals", semitones=3) == "Song - Vocals +3st"
    assert suggest_base_name("Song", semitones=-2) == "Song -2st"


def test_a_non_neutral_speed_is_named_after_the_role_and_pitch() -> None:
    assert suggest_base_name("Song", speed_percent=90) == "Song 90pct"
    assert suggest_base_name("Song", semitones=3, speed_percent=90) == "Song +3st 90pct"
    assert (
        suggest_base_name("Song", role="vocals", semitones=3, speed_percent=90)
        == "Song - Vocals +3st 90pct"
    )
    assert suggest_base_name("Song", speed_percent=100) == "Song"


_SECTION = "[0m45.250s-1m10.000s]"


@pytest.mark.parametrize(
    ("values", "expected"),
    [
        ({}, "Song"),
        ({"role": "original"}, "Song"),
        ({"role": "vocals"}, "Song - Vocals"),
        ({"role": "drums"}, "Song - Drums"),
        ({"role": "bass"}, "Song - Bass"),
        ({"role": "guitar"}, "Song - Guitar"),
        ({"role": "piano"}, "Song - Piano"),
        ({"role": "other"}, "Song - Other"),
        ({"role": "instrumental"}, "Song - Instrumental"),
        ({"role": "mixdown"}, "Song - Mixdown"),
        ({"semitones": 3}, "Song +3st"),
        ({"semitones": -2}, "Song -2st"),
        ({"speed_percent": 90}, "Song 90pct"),
        ({"semitones": 3, "speed_percent": 90}, "Song +3st 90pct"),
        ({"role": "mixdown", "semitones": 3, "speed_percent": 90}, "Song - Mixdown +3st 90pct"),
        ({"section_suffix": _SECTION}, f"Song {_SECTION}"),
        ({"role": "vocals", "section_suffix": _SECTION}, f"Song - Vocals {_SECTION}"),
        (
            {"role": "mixdown", "semitones": 3, "speed_percent": 90, "section_suffix": _SECTION},
            f"Song - Mixdown +3st 90pct {_SECTION}",
        ),
    ],
)
def test_the_default_template_reproduces_every_shipped_name(
    values: dict[str, object],
    expected: str,
) -> None:
    assert render_export_base_name("Song", **values) == expected


def test_every_pipeline_token_carries_its_rendered_value() -> None:
    template = "{track}~{output}~{version}~{pitch}~{speed}~{section}"

    assert (
        render_export_base_name(
            "Song",
            role="vocals",
            semitones=3,
            speed_percent=90,
            section_suffix=_SECTION,
            template=template,
        )
        == f"Song~Vocals~+3st 90pct~+3st~90pct~{_SECTION}"
    )
    assert render_export_base_name("Song", template=template) == "Song~~Original~~~"
    assert (
        render_export_base_name("Song", role="original", semitones=3, template=template)
        == "Song~~+3st~+3st~~"
    )
    assert (
        render_export_base_name("Song", speed_percent=90, template=template)
        == "Song~~90pct~~90pct~"
    )


def test_a_neutral_render_set_renders_original_for_the_version_token() -> None:
    assert render_export_base_name("Song", template="{version}") == "Original"
    assert (
        render_export_base_name("Song", semitones=3, speed_percent=90, template="{version}")
        == "+3st 90pct"
    )


def test_the_adapter_rejects_an_invalid_template_before_rendering() -> None:
    with pytest.raises(ExportFilenameTemplateError, match="unknown token"):
        render_export_base_name("Song", template="{artist}")


def test_a_long_title_is_cut_around_a_custom_suffix_not_through_it() -> None:
    base = render_export_base_name(
        "a" * 300,
        role="vocals",
        template="Intro - {track} - {output} - Outro",
    )

    assert len(base) == MAX_BASE_CHARS
    assert base.startswith("Intro - a")
    assert base.endswith(" - Vocals - Outro")


def test_a_template_without_track_falls_back_to_the_sanitizer_cap() -> None:
    base = render_export_base_name("Song", template="x" * 300)

    assert base == "x" * MAX_BASE_CHARS


def test_a_rendered_template_is_sanitized_as_one_base_name() -> None:
    assert render_export_base_name("Song", role="vocals", template="{track}/{output}") == (
        "Song_Vocals"
    )
    assert render_export_base_name("CON", template="{track}") == "_CON"


def test_a_multibyte_custom_section_name_keeps_its_tail_inside_the_byte_cap() -> None:
    base = render_export_base_name(
        "😀" * 300, template="{track}[ {section}]", section_suffix=_SECTION
    )

    name = export_filename(base, ".mp3", collision=999)

    assert len(name.encode("utf-8")) <= MAX_FILENAME_BYTES
    assert name.endswith(f"{_SECTION} (999).mp3")


def test_the_default_template_is_the_adapter_default() -> None:
    assert DEFAULT_EXPORT_FILENAME_TEMPLATE == (
        "{track}[ - {output}][ {pitch}][ {speed}][ {section}]"
    )


def test_filename_role_labels_stay_english_and_outside_the_catalog() -> None:
    assert dict(ROLE_LABELS) == {
        "original": "Original",
        "vocals": "Vocals",
        "drums": "Drums",
        "bass": "Bass",
        "guitar": "Guitar",
        "piano": "Piano",
        "other": "Other",
        "instrumental": "Instrumental",
        "mixdown": "Mixdown",
    }


def test_a_long_title_keeps_the_role_suffix_and_the_base_cap() -> None:
    base = suggest_base_name("a" * 300, role="instrumental", semitones=12)

    assert len(base) == MAX_BASE_CHARS
    assert base.endswith(" - Instrumental +12st")


def test_a_long_title_keeps_the_speed_suffix_and_the_base_cap() -> None:
    base = suggest_base_name(
        "a" * 300,
        role="instrumental",
        semitones=12,
        speed_percent=90,
    )

    assert len(base) == MAX_BASE_CHARS
    assert base.endswith(" - Instrumental +12st 90pct")
    assert base != suggest_base_name("a" * 300, role="instrumental", semitones=12)


def test_a_section_suffix_names_the_boundaries_to_the_millisecond() -> None:
    assert section_suffix(1_995_525, 3_087_000) == "[0m45.250s-1m10.000s]"
    assert section_suffix(0, 44_100) == "[0m00.000s-0m01.000s]"
    assert section_suffix(4_410, 5_512) == "[0m00.100s-0m00.125s]"


def test_a_section_suffix_rejects_an_empty_or_reversed_pair() -> None:
    with pytest.raises(ValueError, match="section"):
        section_suffix(0, 0)
    with pytest.raises(ValueError, match="section"):
        section_suffix(2, 1)
    with pytest.raises(ValueError, match="section"):
        section_suffix(-1, 1)


def test_the_section_suffix_follows_the_role_pitch_and_speed() -> None:
    suffix = section_suffix(1_995_525, 3_087_000)

    assert (
        suggest_base_name(
            "Song",
            role="vocals",
            semitones=3,
            speed_percent=90,
            section_suffix=suffix,
        )
        == "Song - Vocals +3st 90pct [0m45.250s-1m10.000s]"
    )
    assert suggest_base_name("Song", section_suffix=suffix) == ("Song [0m45.250s-1m10.000s]")


def test_a_long_title_keeps_the_section_suffix_and_the_base_cap() -> None:
    suffix = section_suffix(1_995_525, 3_087_000)

    base = suggest_base_name(
        "a" * 300,
        role="instrumental",
        semitones=12,
        speed_percent=90,
        section_suffix=suffix,
    )

    assert len(base) == MAX_BASE_CHARS
    assert base.endswith(f" - Instrumental +12st 90pct {suffix}")
    assert base != suggest_base_name(
        "a" * 300,
        role="instrumental",
        semitones=12,
        speed_percent=90,
    )


def test_a_multibyte_title_still_keeps_the_section_suffix_inside_the_byte_cap() -> None:
    suffix = section_suffix(1_995_525, 3_087_000)
    base = suggest_base_name("😀" * 300, section_suffix=suffix)

    name = export_filename(base, ".mp3", collision=999)

    assert len(name.encode("utf-8")) <= MAX_FILENAME_BYTES
    assert name.endswith(f"{suffix} (999).mp3")


def test_export_filename_adds_the_extension_and_collision_suffix() -> None:
    assert export_filename("Song", ".wav") == "Song.wav"
    assert export_filename("Song", ".flac", collision=2) == "Song (2).flac"
    assert export_filename("Song", "mp3", collision=3) == "Song (3).mp3"


def test_export_filename_sanitizes_its_base() -> None:
    name = export_filename("CON: bad?.", ".wav")

    assert name.endswith(".wav")
    assert not _has_forbidden(name)
    assert Path(name).stem.upper() not in _RESERVED
    assert not Path(name).stem.endswith((" ", "."))


def test_a_collision_suffix_stays_within_the_byte_cap() -> None:
    name = export_filename("a" * 300, ".flac", collision=999)

    assert len(name.encode("utf-8")) <= MAX_FILENAME_BYTES
    assert name.endswith(" (999).flac")


def test_unique_path_walks_the_deterministic_collision_sequence(tmp_path: Path) -> None:
    taken = {tmp_path / "Song.wav", tmp_path / "Song (2).wav"}

    result = unique_export_path(
        tmp_path,
        "Song",
        ".wav",
        exists=lambda candidate: candidate in taken,
    )

    assert result == tmp_path / "Song (3).wav"


def test_unique_path_uses_the_first_free_name_when_nothing_exists(tmp_path: Path) -> None:
    assert unique_export_path(tmp_path, "Song", ".mp3") == tmp_path / "Song.mp3"


def test_space_estimate_is_the_wav_24_worst_case() -> None:
    minutes = 10
    expected = ceil(15_900_000 * minutes * 1.2 + 64 * 1024 * 1024)

    assert required_export_space(minutes * 60) == expected


def test_space_estimate_rejects_negative_durations() -> None:
    with pytest.raises(ValueError, match="duration"):
        required_export_space(-1)


@pytest.mark.parametrize(
    ("typed", "suffix", "expected"),
    [
        ("Song - Vocals.wav", ".wav", "Song - Vocals"),
        ("Song - Vocals.WAV", ".wav", "Song - Vocals"),
        ("Song - Vocals.flac", ".wav", "Song - Vocals.flac"),
        ("CON.wav", ".wav", "_CON"),
        ("track: <bad> / name? * .wav", ".wav", "track_ _bad_ _ name_ _"),
        (".wav", ".wav", "Export"),
        ("   ", ".wav", "Export"),
    ],
)
def test_a_dialog_supplied_name_becomes_a_safe_base(typed: str, suffix: str, expected: str) -> None:
    assert destination_base_name(typed, suffix) == expected
