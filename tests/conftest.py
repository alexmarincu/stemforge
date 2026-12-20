"""Shared test configuration.

``STEMFORGE_HOME`` is redirected to a session temporary directory before the first
``stemforge`` import, so no test can write to a real user profile.
"""

from __future__ import annotations

import os
import socket
import sys
import tempfile
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

_SESSION_TMP = tempfile.TemporaryDirectory(prefix="stemforge-tests-")
SESSION_HOME = Path(_SESSION_TMP.name)
os.environ["STEMFORGE_HOME"] = str(SESSION_HOME)

from stemforge import i18n  # noqa: E402
from stemforge.platform.paths import AppPaths  # noqa: E402

LAYER_MARKERS = frozenset({"unit", "integration", "ui", "licensing"})

# Windows emulates ``socket.socketpair`` (asyncio's event-loop self-pipe) by
# connecting to a loopback listener, so the guard has to allow local transports
# while still failing any connection that leaves the machine.
_LOCAL_HOSTS = frozenset({"localhost", "::1", "0.0.0.0", "::"})


def _is_local_address(address: object) -> bool:
    """True for AF_UNIX paths and loopback TCP peers."""
    if isinstance(address, (str, bytes)):
        return True
    if isinstance(address, tuple) and address:
        host = address[0]
        return isinstance(host, str) and (host in _LOCAL_HOSTS or host.startswith("127."))
    return False


def _install_network_guard(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fail any non-local ``connect``/``connect_ex`` on ``socket.socket``."""

    def guard(real: Callable[..., Any]) -> Callable[..., Any]:
        def connect(self: socket.socket, address: object, *args: object, **kwargs: object) -> Any:
            if _is_local_address(address):
                return real(self, address, *args, **kwargs)
            raise RuntimeError("network access is forbidden in tests")

        return connect

    monkeypatch.setattr(socket.socket, "connect", guard(socket.socket.connect))
    monkeypatch.setattr(socket.socket, "connect_ex", guard(socket.socket.connect_ex))


@pytest.fixture(autouse=True)
def english_language(monkeypatch: pytest.MonkeyPatch) -> None:
    """Pin the process translator and the system-locale seam to English.

    A developer whose shell runs in Romanian must see the same suite. Tests that
    exercise Romanian set their own explicit locale.
    """
    for variable in ("LC_ALL", "LC_MESSAGES", "LANG"):
        monkeypatch.setenv(variable, "en_US.UTF-8")
    i18n.set_language("en")


@pytest.fixture
def app_paths(tmp_path: Path) -> AppPaths:
    """A per-test ``AppPaths`` rooted inside ``tmp_path``."""
    return AppPaths.for_home(tmp_path / "home").ensure()


@pytest.fixture(autouse=True)
def _block_network_in_unit_tests(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Fail any unit test that opens a network connection."""
    if request.node.get_closest_marker("unit") is None:
        return
    _install_network_guard(monkeypatch)


@pytest.fixture
def no_external_network(monkeypatch: pytest.MonkeyPatch) -> None:
    """Opt-in guard for non-unit layers (UI tests that must stay offline)."""
    _install_network_guard(monkeypatch)


@pytest.fixture(autouse=True)
def _reset_nicegui_between_tests() -> Iterator[None]:
    """Clear NiceGUI globals a test leaves behind so test order cannot decide the outcome.

    The user simulation leaves its client registered on exit, and NiceGUI only
    creates a script-mode pseudo client when no clients remain; a later unit test
    building a bare element therefore sees an empty slot stack. Clearing the
    per-test registries restores the same neutral state without the full global
    reset's per-test garbage collection.
    """
    yield
    if "nicegui" not in sys.modules:
        return
    from nicegui import background_tasks, binding, core, event
    from nicegui.client import Client
    from nicegui.slot import Slot

    Slot.stacks.clear()
    try:
        for client in list(Client.instances.values()):
            client.delete_handlers.clear()
            client.delete()
    finally:
        Client.instances.clear()
    Client.page_routes.clear()
    binding.reset()
    background_tasks.reset()
    event.reset()
    core.reset()


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    """Every collected test must carry exactly one layer marker."""
    problems: list[str] = []
    for item in items:
        layers = LAYER_MARKERS.intersection(marker.name for marker in item.iter_markers())
        if len(layers) != 1:
            label = ", ".join(sorted(layers)) if layers else "none"
            problems.append(f"{item.nodeid} [{label}]")
    if problems:
        raise pytest.UsageError(
            "every test needs exactly one layer marker (unit, integration, ui, licensing); "
            f"offending tests: {'; '.join(problems)}"
        )
