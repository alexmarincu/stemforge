"""The toast is the one assertive surface for Job outcomes.

Quasar notifications already default to ``role="alert"``; the wrapper requests it
explicitly so a failure stays assertive even if a Quasar default changes, and a
test can pin the contract without a browser.
"""

from __future__ import annotations

import pytest

from warblekit.ui import toast as toast_module
from warblekit.ui.toast import TOAST_TIMEOUT_MS, toast

pytestmark = pytest.mark.unit


def test_a_toast_is_a_dismissible_alert(monkeypatch: pytest.MonkeyPatch) -> None:
    from warblekit.integration import linux_speech

    calls: list[tuple[str, dict[str, object]]] = []
    announced: list[tuple[str, bool]] = []
    monkeypatch.setattr(
        toast_module.ui,
        "notify",
        lambda message, **options: calls.append((message, options)),
    )
    monkeypatch.setattr(
        linux_speech,
        "announce",
        lambda text, *, assertive=False: announced.append((text, assertive)),
    )

    toast("The Export failed.", type="negative")

    assert len(calls) == 1
    message, options = calls[0]
    assert message == "The Export failed."
    assert options["type"] == "negative"
    assert options["timeout"] == TOAST_TIMEOUT_MS
    assert options["close_button"] is True
    assert options["attrs"] == {"role": "alert"}
    assert announced == [("The Export failed.", True)]
