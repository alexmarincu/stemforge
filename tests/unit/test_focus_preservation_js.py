"""Runtime checks for the injected focus-preservation browser script."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from tests import js_runtime

from stemforge.ui import semantics

pytestmark = pytest.mark.unit

RUNTIME = Path(__file__).with_name("focus_preservation_runtime.js")


def test_the_focus_preservation_script_restores_keys_openers_fallback_and_view_state(
    tmp_path: Path,
) -> None:
    state = semantics.ReloadViewState(
        selected="track-1",
        versions={"track-1": "render-1"},
        focus="detail-settings",
    )
    focusless = semantics.ReloadViewState()
    program = (
        f"const SF_FOCUS_SCRIPT = {json.dumps(semantics.FOCUS_PRESERVATION_JS)};\n"
        f"const SF_SAVE_SCRIPT = {json.dumps(semantics.save_view_state_script(state))};\n"
        "const SF_SAVE_SCRIPT_NO_FOCUS = "
        f"{json.dumps(semantics.save_view_state_script(focusless))};\n"
        + RUNTIME.read_text(encoding="utf-8")
    )
    script = tmp_path / "focus_preservation_runtime.js"
    script.write_text(program, encoding="utf-8")
    completed = js_runtime.run_file(script)
    assert completed.returncode == 0, completed.stderr + completed.stdout
