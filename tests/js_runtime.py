"""Run JavaScript checks against the host's Node or Deno runtime.

Node is preferred because GitHub's Linux and Windows runners ship it; Deno is
the fallback for hosts that carry only the pinned runtime. A missing runtime
fails the check instead of skipping it, so a skipped assertion cannot show green.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest


def _runtime() -> tuple[str, str]:
    node = shutil.which("node")
    if node is not None:
        return "node", node
    deno = shutil.which("deno")
    if deno is not None:
        return "deno", deno
    pytest.fail("the JavaScript checks need Node.js or Deno on PATH")


def run_source(source: str) -> subprocess.CompletedProcess[str]:
    """Run an inline JavaScript program and return the completed process."""
    runtime, executable = _runtime()
    command = [executable, "-e", source] if runtime == "node" else [executable, "eval", source]
    return subprocess.run(command, capture_output=True, text=True, timeout=30)


def run_file(path: Path) -> subprocess.CompletedProcess[str]:
    """Run a JavaScript file and return the completed process."""
    runtime, executable = _runtime()
    command = (
        [executable, str(path)] if runtime == "node" else [executable, "run", "--quiet", str(path)]
    )
    return subprocess.run(command, capture_output=True, text=True, timeout=30)
