"""The JavaScript runtime helper runs with Node or Deno and never skips."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from tests import js_runtime

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_a_missing_runtime_fails_instead_of_skipping(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(js_runtime.shutil, "which", lambda name: None)

    with pytest.raises(pytest.fail.Exception, match=r"Node\.js or Deno"):
        js_runtime.run_source("1 + 1")


def test_node_runs_inline_source_when_available(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[list[str], dict[str, object]]] = []

    def fake_run(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        calls.append((command, kwargs))
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(
        js_runtime.shutil,
        "which",
        lambda name: "/tools/node" if name == "node" else None,
    )
    monkeypatch.setattr(js_runtime.subprocess, "run", fake_run)

    result = js_runtime.run_source("1 + 1")

    assert result.returncode == 0
    assert calls == [
        (
            ["/tools/node", "-e", "1 + 1"],
            {"capture_output": True, "text": True, "timeout": 30},
        )
    ]


def test_deno_is_the_fallback_for_script_files(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[list[str]] = []

    def fake_run(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        calls.append(command)
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(
        js_runtime.shutil,
        "which",
        lambda name: "/tools/deno" if name == "deno" else None,
    )
    monkeypatch.setattr(js_runtime.subprocess, "run", fake_run)

    result = js_runtime.run_file(Path("script.js"))

    assert result.returncode == 0
    assert calls == [["/tools/deno", "run", "--quiet", "script.js"]]


@pytest.mark.parametrize(
    "path",
    [
        REPO_ROOT / "tests" / "unit" / "test_focus_preservation_js.py",
        REPO_ROOT / "tests" / "unit" / "test_shortcuts.py",
        REPO_ROOT / "tests" / "ui" / "test_section_flow.py",
    ],
)
def test_the_javascript_checks_do_not_skip(path: Path) -> None:
    text = path.read_text(encoding="utf-8")
    assert "pytest.skip" not in text
    assert "js_runtime." in text
