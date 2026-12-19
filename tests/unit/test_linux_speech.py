"""The Linux native-window announcement bridge.

The GTK/ATK emitter and the abstract-socket receive loop are exercised without a
display: the roundtrip uses real datagrams, and the main-loop dispatcher runs
against small fakes for GLib, GTK, and Atk.
"""

from __future__ import annotations

import json
import socket
import sys
import threading
import time
from types import SimpleNamespace

import pytest

from stemforge.integration import linux_speech

pytestmark = pytest.mark.unit


def _wait_for(predicate, *, timeout: float = 2.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return predicate()


def test_announcements_decode_only_typed_non_empty_payloads() -> None:
    assert linux_speech._decode(b'{"text": " Hello ", "assertive": true}') == ("Hello", True)
    assert linux_speech._decode(b'{"text": "Job started", "assertive": false}') == (
        "Job started",
        False,
    )
    for payload in (
        b"not json",
        b"[]",
        b'{"text": "Hello"}',
        b'{"text": "", "assertive": false}',
        b'{"text": 1, "assertive": false}',
        b'{"text": "Hello", "assertive": "yes"}',
        b"\xff",
    ):
        assert linux_speech._decode(payload) is None


def test_disabled_or_non_linux_configuration_leaves_no_bridge(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    start_args: dict[str, object] = {
        "func": linux_speech.receive_announcements,
        "args": ("\0existing",),
    }

    monkeypatch.setattr(sys, "platform", "win32")
    linux_speech.configure_speech(start_args, enabled=True)

    assert start_args == {}
    linux_speech.announce("Nowhere", assertive=True)


def test_disabling_the_bridge_closes_its_sender(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    start_args: dict[str, object] = {"func": linux_speech.receive_announcements}
    monkeypatch.setattr(linux_speech, "_is_linux", lambda: True)
    monkeypatch.setattr(linux_speech, "_new_address", lambda: "\0stemforge-test")
    monkeypatch.setattr(
        linux_speech,
        "_Sender",
        lambda address: SimpleNamespace(address=address, close=lambda: None),
    )

    linux_speech.configure_speech(start_args, enabled=True)
    assert start_args["func"] is linux_speech.receive_announcements
    assert start_args["args"] == ("\0stemforge-test",)
    linux_speech.configure_speech(start_args, enabled=False)
    assert start_args == {}


def test_a_send_failure_is_swallowed(monkeypatch: pytest.MonkeyPatch) -> None:
    class BrokenSender:
        def send(self, payload: bytes) -> None:
            raise OSError("receiver is gone")

    monkeypatch.setattr(linux_speech, "_sender", BrokenSender())
    linux_speech.announce("Still fine", assertive=True)


def test_a_sender_failure_falls_back_to_aria_without_a_receiver(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    start_args: dict[str, object] = {"func": linux_speech.receive_announcements}
    monkeypatch.setattr(linux_speech, "_is_linux", lambda: True)
    monkeypatch.setattr(linux_speech, "_new_address", lambda: "\0stemforge-test")

    def no_af_unix(address: str) -> object:
        raise AttributeError("module 'socket' has no attribute 'AF_UNIX'")

    monkeypatch.setattr(linux_speech, "_Sender", no_af_unix)

    linux_speech.configure_speech(start_args, enabled=True)

    assert start_args == {}
    assert linux_speech._sender is None


def test_the_receiver_returns_quietly_without_gtk(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(linux_speech, "_is_linux", lambda: True)
    monkeypatch.setattr(linux_speech, "_load_gtk", lambda: None)

    linux_speech.receive_announcements("\0stemforge-test")


def test_the_main_loop_dispatcher_emits_atk_notifications() -> None:
    emitted: list[tuple[str, str, int]] = []
    scheduled: list[object] = []

    class _Accessible:
        def emit(self, signal: str, text: str, live: int) -> None:
            emitted.append((signal, text, live))

    class _Window:
        def get_visible(self) -> bool:
            return True

        def get_accessible(self) -> _Accessible:
            return _Accessible()

    class _ApplicationWindow(_Window):
        pass

    gtk = SimpleNamespace(
        ApplicationWindow=_ApplicationWindow,
        Window=SimpleNamespace(list_toplevels=lambda: [_Window(), _ApplicationWindow()]),
    )
    atk = SimpleNamespace(Live=SimpleNamespace(POLITE=1, ASSERTIVE=2))
    glib = SimpleNamespace(idle_add=lambda callback: scheduled.append(callback))

    dispatch = linux_speech._main_loop_dispatcher(glib, gtk, atk)
    dispatch("Job started", False)
    dispatch("Exported", True)

    assert len(scheduled) == 2
    for callback in scheduled:
        assert callback() is False
    assert emitted == [
        ("notification", "Job started", 1),
        ("notification", "Exported", 2),
    ]


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="abstract Unix sockets")
def test_configured_sender_reaches_the_receiver_over_an_abstract_socket() -> None:
    start_args: dict[str, object] = {}
    linux_speech.configure_speech(start_args, enabled=True)
    address = start_args["args"][0]
    assert isinstance(address, str)
    assert address.startswith("\0")
    assert start_args["func"] is linux_speech.receive_announcements

    received: list[tuple[str, bool]] = []
    stop = threading.Event()
    ready = threading.Event()
    receiver = threading.Thread(
        target=linux_speech._serve,
        args=(address, stop),
        kwargs={
            "dispatch": lambda text, assertive: received.append((text, assertive)),
            "ready": ready,
        },
        daemon=True,
    )
    receiver.start()
    try:
        assert ready.wait(timeout=2.0)
        linux_speech.announce("Job started", assertive=False)
        assert _wait_for(lambda: len(received) >= 1)
        linux_speech.announce("Exported", assertive=True)
        assert _wait_for(lambda: len(received) >= 2)
        assert received == [("Job started", False), ("Exported", True)]
    finally:
        stop.set()
        receiver.join(timeout=2)
        linux_speech.close_speech()
    assert not receiver.is_alive()


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="abstract Unix sockets")
def test_the_receiver_ignores_malformed_datagrams_and_stops_cleanly() -> None:
    address = f"\0stemforge-test-{time.time_ns()}"
    received: list[tuple[str, bool]] = []
    stop = threading.Event()
    ready = threading.Event()
    receiver = threading.Thread(
        target=linux_speech._serve,
        args=(address, stop),
        kwargs={
            "dispatch": lambda text, assertive: received.append((text, assertive)),
            "ready": ready,
        },
        daemon=True,
    )
    receiver.start()
    sender = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
    try:
        assert ready.wait(timeout=2.0)
        payload = json.dumps({"text": "Polite status", "assertive": False}).encode()
        sender.sendto(b"{broken", address)
        sender.sendto(payload, address)
        assert _wait_for(lambda: received == [("Polite status", False)])
    finally:
        stop.set()
        sender.close()
        receiver.join(timeout=2)
    assert not receiver.is_alive()
