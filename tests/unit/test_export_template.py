"""Pure Export filename template parsing and rendering (ADR 0029)."""

from __future__ import annotations

import itertools

import pytest

from stemforge.domain.export_template import (
    DEFAULT_EXPORT_FILENAME_TEMPLATE,
    ExportFilenameContext,
    ExportFilenameTemplateError,
    ExportFilenameTemplateErrorReason,
    parse_export_filename_template,
)

pytestmark = pytest.mark.unit

SECTION = "[0m45.250s-1m10.000s]"


def _context(**changes: str) -> ExportFilenameContext:
    values = {
        "track": "Song",
        "output": "Vocals",
        "version": "+3st 90pct",
        "pitch": "+3st",
        "speed": "90pct",
        "section": SECTION,
    }
    values.update(changes)
    return ExportFilenameContext(**values)


def test_the_default_template_is_the_pinned_string() -> None:
    assert (
        DEFAULT_EXPORT_FILENAME_TEMPLATE == "{track}[ - {output}][ {pitch}][ {speed}][ {section}]"
    )


def test_the_default_template_renders_every_present_part() -> None:
    parsed = parse_export_filename_template(DEFAULT_EXPORT_FILENAME_TEMPLATE)

    assert parsed.render(_context()) == f"Song - Vocals +3st 90pct {SECTION}"


@pytest.mark.parametrize(
    ("template", "expected"),
    [
        ("{track}", "Song"),
        ("{output}", "Vocals"),
        ("{version}", "+3st 90pct"),
        ("{pitch}", "+3st"),
        ("{speed}", "90pct"),
        ("{section}", SECTION),
        ("{track} - {output}", "Song - Vocals"),
    ],
)
def test_every_token_renders_its_context_value(template: str, expected: str) -> None:
    assert parse_export_filename_template(template).render(_context()) == expected


@pytest.mark.parametrize(
    "present",
    list(itertools.product((True, False), repeat=4)),
    ids=lambda present: "".join("1" if value else "0" for value in present),
)
def test_every_empty_token_combination_omits_only_its_own_group(
    present: tuple[bool, bool, bool, bool],
) -> None:
    output, pitch, speed, section = present
    context = _context(
        output="Vocals" if output else "",
        pitch="+3st" if pitch else "",
        speed="90pct" if speed else "",
        section=SECTION if section else "",
    )

    expected = "Song"
    if output:
        expected += " - Vocals"
    if pitch:
        expected += " +3st"
    if speed:
        expected += " 90pct"
    if section:
        expected += f" {SECTION}"

    assert parse_export_filename_template(DEFAULT_EXPORT_FILENAME_TEMPLATE).render(context) == (
        expected
    )


_TOKEN_VALUES = {
    "track": "Song",
    "output": "Vocals",
    "version": "+3st 90pct",
    "pitch": "+3st",
    "speed": "90pct",
    "section": SECTION,
}


@pytest.mark.parametrize(
    "present",
    list(itertools.product((True, False), repeat=6)),
    ids=lambda present: "".join("1" if value else "0" for value in present),
)
def test_every_token_combination_renders_only_the_present_groups(
    present: tuple[bool, ...],
) -> None:
    context = _context(
        **{
            name: _TOKEN_VALUES[name] if present else ""
            for name, present in zip(_TOKEN_VALUES, present, strict=True)
        }
    )
    template = "".join(f"[{{{name}}}]" for name in _TOKEN_VALUES)
    expected = "".join(
        _TOKEN_VALUES[name] for name, present in zip(_TOKEN_VALUES, present, strict=True) if present
    )

    assert parse_export_filename_template(template).render(context) == expected


@pytest.mark.parametrize(
    ("template", "context", "expected"),
    [
        ("[{track} {output}]", _context(), "Song Vocals"),
        ("[{track} {output}]", _context(output=""), ""),
        ("[x{track} y]", _context(), "xSong y"),
        ("[x{track} y]", _context(track=""), ""),
        ("[fixed]", _context(), "fixed"),
        ("[]", _context(), ""),
        ("[[{track}]]", _context(), "[Song]"),
        ("[a[{track}]b]", _context(), "aSongb"),
        ("[a[{track}]b]", _context(track=""), ""),
    ],
)
def test_a_group_renders_only_when_every_token_inside_is_non_empty(
    template: str,
    context: ExportFilenameContext,
    expected: str,
) -> None:
    assert parse_export_filename_template(template).render(context) == expected


@pytest.mark.parametrize(
    ("template", "expected"),
    [
        ("{{track}}", "{track}"),
        ("[[track]]", "[track]"),
        ("[[{track}]]", "[Song]"),
        ("{{track}} [[{output}]]", "{track} [Vocals]"),
        ("{{}}", "{}"),
        ("[[]]", "[]"),
        ("{{{{", "{{"),
        ("]]]]", "]]"),
    ],
)
def test_escaped_delimiters_render_as_literals(template: str, expected: str) -> None:
    assert parse_export_filename_template(template).render(_context()) == expected


@pytest.mark.parametrize(
    ("template", "message", "reason"),
    [
        ("", "empty", "empty"),
        ("{artist}", "unknown token", "unknown_token"),
        ("{Track}", "unknown token", "unknown_token"),
        ("{ext}", "unknown token", "unknown_token"),
        ("{}", "unknown token", "unknown_token"),
        ("{track", "unmatched", "unmatched_brace"),
        ("track}", "unmatched", "unmatched_brace"),
        ("[ {track}", "unmatched", "unmatched_bracket"),
        ("{track}]", "unmatched", "unmatched_bracket"),
        ("[[[", "unmatched", "unmatched_bracket"),
        ("]]]", "unmatched", "unmatched_bracket"),
    ],
)
def test_invalid_templates_raise_the_typed_validation_error(
    template: str, message: str, reason: str
) -> None:
    with pytest.raises(ExportFilenameTemplateError, match=message) as raised:
        parse_export_filename_template(template)

    assert isinstance(raised.value, ValueError)
    assert raised.value.template == template
    assert raised.value.reason == reason


@pytest.mark.parametrize(
    ("template", "token"),
    [("{artist}", "artist"), ("{Track}", "Track"), ("{}", "")],
)
def test_an_unknown_token_error_names_the_token(template: str, token: str) -> None:
    with pytest.raises(ExportFilenameTemplateError) as raised:
        parse_export_filename_template(template)

    assert raised.value.token == token


@pytest.mark.parametrize(
    ("template", "reason"),
    [
        ("", ExportFilenameTemplateErrorReason.EMPTY),
        ("{artist}", ExportFilenameTemplateErrorReason.UNKNOWN_TOKEN),
        ("{track", ExportFilenameTemplateErrorReason.UNMATCHED_BRACE),
        ("[track", ExportFilenameTemplateErrorReason.UNMATCHED_BRACKET),
    ],
)
def test_the_error_reason_is_a_domain_enum_member(
    template: str, reason: ExportFilenameTemplateErrorReason
) -> None:
    with pytest.raises(ExportFilenameTemplateError) as raised:
        parse_export_filename_template(template)

    assert raised.value.reason is reason


def test_a_delimiter_error_names_no_token() -> None:
    with pytest.raises(ExportFilenameTemplateError) as raised:
        parse_export_filename_template("[{track}")

    assert raised.value.token is None
    assert raised.value.position is not None


def test_a_parsed_template_renders_more_than_once() -> None:
    parsed = parse_export_filename_template("{track}[ - {output}]")

    assert parsed.render(_context()) == "Song - Vocals"
    assert parsed.render(_context(output="")) == "Song"
    assert parsed.template == "{track}[ - {output}]"
