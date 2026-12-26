"""The design pages stay a mirror of the visual root.

``DESIGN.md`` is the agent-facing entry point to the shell's visual language, and
its chapter pages under ``docs/design/`` carry the account. The palette chapter's
token table must quote :mod:`warblekit.ui.theme` exactly. A stale table would
teach the next change the wrong palette, and the failure names the token that
drifted instead of leaving the mismatch to review.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from warblekit.ui import theme

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[2]
DESIGN = REPO_ROOT / "DESIGN.md"
DESIGN_DIR = REPO_ROOT / "docs" / "design"
PALETTE = DESIGN_DIR / "02-colour-palette-and-roles.md"
PALETTE_PAGE = PALETTE.relative_to(REPO_ROOT).as_posix()
CHECKLIST = DESIGN_DIR / "10-accessibility-checklist.md"
CHECKLIST_PAGE = CHECKLIST.relative_to(REPO_ROOT).as_posix()

TOKEN_ROW = re.compile(r"^\|\s*`(--[a-z0-9-]+)`\s*\|\s*`([^`]+)`\s*\|", re.MULTILINE)
TOKEN_DECLARATION = re.compile(r"(--[a-z0-9-]+):\s*([^;]+);")
HEX_LITERAL = re.compile(r"#[0-9a-fA-F]{3,8}\b")
MARKDOWN_LINK = re.compile(r"\[[^\]]*\]\(([^)]+)\)")


def _page_text(path: Path) -> str:
    """The page text; a missing file fails the design-doc tests here."""
    if not path.is_file():
        relative = path.relative_to(REPO_ROOT).as_posix()
        pytest.fail(f"{relative} is part of the agent-facing design pages; restore it")
    return path.read_text(encoding="utf-8")


def _documented_tokens() -> list[tuple[str, str]]:
    return TOKEN_ROW.findall(_page_text(PALETTE))


def _declared_tokens() -> dict[str, str]:
    return {name: value.strip() for name, value in TOKEN_DECLARATION.findall(theme.TOKENS_CSS)}


def test_design_document_exists() -> None:
    assert DESIGN.is_file(), (
        "DESIGN.md is the agent-facing design entry point; restore it at the root"
    )


def _relative_links(path: Path) -> list[str]:
    return [
        target
        for target in MARKDOWN_LINK.findall(_page_text(path))
        if not target.startswith(("http://", "https://", "mailto:"))
    ]


def test_design_index_links_resolve() -> None:
    chapters = _relative_links(DESIGN)
    assert len(chapters) == 10, f"DESIGN.md must link its 10 chapter pages: {chapters}"
    for target in chapters:
        assert (DESIGN.parent / target).is_file(), (
            f"DESIGN.md links to a missing chapter page: {target}"
        )

    component = DESIGN_DIR / "04-component-stylings.md"
    patterns = [
        target
        for target in _relative_links(component)
        if target.endswith(".md") and target != "../../DESIGN.md"
    ]
    assert len(patterns) == 13, (
        f"04-component-stylings.md must link its 13 pattern pages: {patterns}"
    )
    for target in patterns:
        assert (component.parent / target).is_file(), (
            f"04-component-stylings.md links to a missing pattern page: {target}"
        )


def test_token_table_matches_the_theme_block() -> None:
    declared = _declared_tokens()
    documented = _documented_tokens()
    names = [name for name, _ in documented]

    duplicates = sorted({name for name in names if names.count(name) > 1})
    assert not duplicates, f"{PALETTE_PAGE} documents these tokens more than once: {duplicates}"

    missing = sorted(declared.keys() - set(names))
    assert not missing, f"{PALETTE_PAGE} is missing tokens declared in theme.TOKENS_CSS: {missing}"

    stale = sorted(set(names) - declared.keys())
    assert not stale, (
        f"{PALETTE_PAGE} documents tokens theme.TOKENS_CSS no longer declares: {stale}"
    )

    values = dict(documented)
    mismatched = [
        f"{name}: {PALETTE_PAGE} {values[name]!r} != theme {declared[name]!r}"
        for name in sorted(declared)
        if values.get(name) != declared[name]
    ]
    assert not mismatched, (
        f"{PALETTE_PAGE} values must mirror theme.TOKENS_CSS; move the table in the same "
        "change as the token block:\n" + "\n".join(mismatched)
    )


def test_hex_literals_outside_the_table_are_tokens() -> None:
    pages = [DESIGN, *sorted(DESIGN_DIR.glob("*.md"))]
    allowed = {value for value in _declared_tokens().values() if HEX_LITERAL.fullmatch(value)}

    offenders: set[str] = set()
    for page in pages:
        prose = TOKEN_ROW.sub("", _page_text(page))
        offenders.update(set(HEX_LITERAL.findall(prose)) - allowed)
    assert not offenders, (
        "The design pages (DESIGN.md and docs/design/*.md) may only quote hex values declared "
        "as tokens in theme.TOKENS_CSS; add the colour to the token block first: "
        f"{sorted(offenders)}"
    )


CHECKLIST_TOPICS = (
    "Names",
    "Roles and states",
    "Focus order and visibility",
    "Keyboard operation",
    "Contrast",
    "Announcements",
    "Reduced motion",
)


def test_the_design_document_carries_the_accessibility_checklist() -> None:
    text = _page_text(CHECKLIST)
    heading = "# 10. Accessibility checklist"
    assert heading in text, f"{CHECKLIST_PAGE} must carry the accessibility checklist"
    checklist = text.split(heading, 1)[1]
    assert "- [ ]" in checklist
    for topic in CHECKLIST_TOPICS:
        assert f"**{topic}.**" in checklist, f"the checklist is missing {topic}"
