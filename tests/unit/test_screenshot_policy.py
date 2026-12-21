"""Screenshots live beside a referencing file and are committed only when used.

A committed screenshot without a reference is dead weight, and an image stored
outside an ``assets/`` folder beside its owning document breaks the reading path.
The README and design chapters share one product copy, so a page in another
folder links back to the owning ``assets/`` directory instead of duplicating it.
"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path
from urllib.parse import urlsplit

import pytest

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[2]
README = REPO_ROOT / "README.md"
SKIPPED_DIRS = frozenset(
    {
        ".git",
        ".venv",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
        ".import_linter_cache",
        "build",
        "dist",
        "vendor",
    }
)
# App icons and packaging art are product binaries resolved by code, not
# screenshots referenced by Markdown.
NON_SCREENSHOT_ASSET_DIRS = (
    REPO_ROOT / "src" / "stemforge" / "assets",
    REPO_ROOT / "packaging" / "icon",
)
IMAGE_SUFFIXES = frozenset({".png", ".jpg", ".jpeg", ".webp", ".gif", ".svg"})
MARKDOWN_IMAGE = re.compile(r"!\[(?:\\.|[^\]\\])*\]\(\s*(?:<([^>]+)>|([^)\s]+))(?:\s+[^)]*)?\)")
HTML_IMAGE = re.compile(
    r"<img\b[^>]*?\ssrc\s*=\s*(?:\"([^\"]+)\"|'([^']+)'|([^\s>]+))",
    re.IGNORECASE,
)


def _inside_skipped_dir(path: Path) -> bool:
    relative = path.relative_to(REPO_ROOT)
    return any(part in SKIPPED_DIRS for part in relative.parts)


def _markdown_files() -> list[Path]:
    files = [README]
    files.extend(
        path
        for path in sorted(REPO_ROOT.rglob("*.md"))
        if path != README and not _inside_skipped_dir(path)
    )
    return files


def _is_external(target: str) -> bool:
    return urlsplit(target).scheme in {"http", "https", "data"}


def _image_targets(markdown: Path) -> list[str]:
    text = markdown.read_text(encoding="utf-8")
    markdown_targets = [
        angle_bracket or bare for angle_bracket, bare in MARKDOWN_IMAGE.findall(text)
    ]
    html_targets = [
        quoted or single_quoted or bare for quoted, single_quoted, bare in HTML_IMAGE.findall(text)
    ]
    targets = [*markdown_targets, *html_targets]
    return [target for target in targets if not _is_external(target)]


def _resolved_image_targets() -> dict[Path, list[tuple[Path, str]]]:
    references: dict[Path, list[tuple[Path, str]]] = {}
    for markdown in _markdown_files():
        for target in _image_targets(markdown):
            resolved = (markdown.parent / target).resolve()
            references.setdefault(resolved, []).append((markdown, target))
    return references


def _repository_screenshot_files() -> list[Path]:
    screenshots: list[Path] = []
    for path in sorted(REPO_ROOT.rglob("*")):
        if not path.is_file() or path.suffix.lower() not in IMAGE_SUFFIXES:
            continue
        if _inside_skipped_dir(path):
            continue
        if any(path.is_relative_to(directory) for directory in NON_SCREENSHOT_ASSET_DIRS):
            continue
        screenshots.append(path)
    return screenshots


def test_local_markdown_image_links_resolve() -> None:
    missing: list[str] = []
    for markdown in _markdown_files():
        for target in _image_targets(markdown):
            resolved = (markdown.parent / target).resolve()
            if not resolved.is_file():
                relative = markdown.relative_to(REPO_ROOT).as_posix()
                missing.append(f"{relative}: {target}")
    assert not missing, "Markdown image links point at missing files:\n" + "\n".join(missing)


def test_committed_screenshots_are_referenced_and_owned_by_an_assets_folder() -> None:
    references = _resolved_image_targets()
    violations: list[str] = []
    copies: dict[bytes, Path] = {}
    for screenshot in _repository_screenshot_files():
        relative = screenshot.relative_to(REPO_ROOT).as_posix()
        digest = hashlib.sha256(screenshot.read_bytes()).digest()
        if digest in copies:
            original = copies[digest].relative_to(REPO_ROOT).as_posix()
            violations.append(f"{relative}: duplicates {original}")
        else:
            copies[digest] = screenshot
        referencing = references.get(screenshot.resolve(), [])
        if not referencing:
            violations.append(f"{relative}: committed screenshot has no Markdown reference")
            continue
        if "assets" not in screenshot.relative_to(REPO_ROOT).parts:
            violations.append(f"{relative}: screenshot is outside an assets/ folder")
            continue
        owned = [
            markdown.relative_to(REPO_ROOT).as_posix()
            for markdown, _ in referencing
            if (screenshot.parent == markdown.parent / "assets")
        ]
        if not owned:
            violations.append(
                f"{relative}: no referencing file owns the adjacent assets/ folder "
                f"({[markdown.relative_to(REPO_ROOT).as_posix() for markdown, _ in referencing]})"
            )
    assert not violations, "Screenshots violate the repository layout rule:\n" + "\n".join(
        violations
    )
