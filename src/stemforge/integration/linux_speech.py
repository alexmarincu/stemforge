"""Linux native-window announcements through AT-SPI's ATK notification signal.

WebKitGTK does not emit ``object:text-changed`` events for DOM live-region
updates, and Orca's live-region presenter ignores the ``children-changed``
events ARIA alerts produce. The page process sends the visible announcement text
over an abstract Unix datagram socket to the pywebview GTK window process, which
emits ``AtkObject::notification`` on the GTK main loop; AT-SPI exposes that as
``object:announcement``, which Orca presents. Browser mode and Windows keep only
the ARIA live regions, and every failure here falls back to those live regions.
"""

from __future__ import annotations

import contextlib
import importlib
import json
import logging
import os
import secrets
import socket
import sys
import threading
from collections.abc import Callable, MutableMapping
from typing import Any, Final, cast

SOCKET_PREFIX: Final = "stemforge-speech"
MAX_DATAGRAM_BYTES: Final = 16_384
RECEIVER_POLL_SECONDS: Final = 0.2
_LOG = logging.getLogger(__name__)


class _Sender:
    """The UI process's non-blocking sender endpoint for one window session."""

    def __init__(self, address: str) -> None:
        self.address = address
        self._socket = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        self._socket.setblocking(False)

    def send(self, payload: bytes) -> None:
        try:
            self._socket.sendto(payload, self.address)
        except OSError as error:
            _LOG.debug("native speech announcement dropped: %s", error)

    def close(self) -> None:
        with contextlib.suppress(OSError):
            self._socket.close()


_sender: _Sender | None = None


def _is_linux() -> bool:
    return sys.platform.startswith("linux")


def _new_address() -> str:
    return f"\0{SOCKET_PREFIX}-{os.getpid()}-{secrets.token_hex(4)}"


def configure_speech(start_args: MutableMapping[str, object], *, enabled: bool) -> None:
    """Wire or clear the native-window speech receiver before ``ui.run``.

    The receiver and its abstract address are installed only for the native
    Linux window; browser mode and other platforms leave ``start_args`` without
    this bridge and retain their ARIA live regions.
    """
    global _sender
    close_speech()
    if start_args.get("func") is receive_announcements:
        start_args.pop("func", None)
        start_args.pop("args", None)
    if not enabled or not _is_linux():
        return
    try:
        sender = _Sender(_new_address())
    except Exception as error:  # the ARIA live regions are the fallback
        _LOG.debug("native speech bridge could not open its sender: %s", error)
        return
    _sender = sender
    start_args["func"] = receive_announcements
    start_args["args"] = (sender.address,)


def close_speech() -> None:
    """Close the UI-side endpoint; subsequent announcements are no-ops."""
    global _sender
    sender, _sender = _sender, None
    if sender is not None:
        sender.close()


def announce(text: str, *, assertive: bool = False) -> None:
    """Send one visible live-region message to the native Linux bridge.

    An inactive bridge or send failure drops the native announcement; the
    caller has already updated the canonical ARIA live surface.
    """
    message = text.strip()
    sender = _sender
    if not message or sender is None:
        return
    payload = json.dumps(
        {"text": message, "assertive": assertive},
        ensure_ascii=False,
    ).encode("utf-8")
    if len(payload) > MAX_DATAGRAM_BYTES:
        _LOG.debug("native speech announcement dropped: message exceeds datagram limit")
        return
    try:
        sender.send(payload)
    except OSError as error:
        _LOG.debug("native speech announcement dropped: %s", error)


def receive_announcements(address: str) -> None:
    """Receive announcements in the GTK window process and emit ATK events.

    This is pywebview's ``func`` for the native Linux window. It runs off the
    GTK main loop, dispatches each message onto the loop as an
    ``AtkObject::notification``, and exits when the window closes.
    """
    if not _is_linux():
        return
    modules = _load_gtk()
    if modules is None:
        return
    glib, gtk, atk = modules
    stop = threading.Event()
    _watch_window_close(stop)
    _serve(address, stop, dispatch=_main_loop_dispatcher(glib, gtk, atk))


def _load_gtk() -> tuple[Any, Any, Any] | None:
    try:
        gi = cast(Any, importlib.import_module("gi"))
        gi.require_version("Gtk", "3.0")
        gi.require_version("Atk", "1.0")
        return (
            importlib.import_module("gi.repository.GLib"),
            importlib.import_module("gi.repository.Gtk"),
            importlib.import_module("gi.repository.Atk"),
        )
    except Exception as error:  # the ARIA live regions are the fallback
        _LOG.debug("native speech bridge unavailable: %s", error)
        return None


def _watch_window_close(stop: threading.Event) -> None:
    try:
        webview = importlib.import_module("webview")
        windows = getattr(webview, "windows", ())
        if not windows:
            return
        closed = getattr(getattr(windows[0], "events", None), "closed", None)
        if closed is None:
            return
        if closed.is_set():
            stop.set()
            return
        closed += stop.set
    except Exception as error:  # a missing hook must not keep the receiver alive
        _LOG.debug("native speech bridge could not observe window close: %s", error)


def _main_loop_dispatcher(
    glib: Any,
    gtk: Any,
    atk: Any,
) -> Callable[[str, bool], None]:
    """Schedule each announcement as an ATK notification on the GTK loop."""

    def dispatch(text: str, assertive: bool) -> None:
        def emit() -> bool:
            try:
                accessible = _window_accessible(gtk)
                if accessible is None:
                    return False
                live = int(atk.Live.ASSERTIVE if assertive else atk.Live.POLITE)
                accessible.emit("notification", text, live)
            except Exception as error:
                _LOG.debug("native speech announcement could not be emitted: %s", error)
            return False

        try:
            glib.idle_add(emit)
        except Exception as error:
            _LOG.debug("native speech announcement could not reach the GTK loop: %s", error)

    return dispatch


def _window_accessible(gtk: Any) -> Any | None:
    try:
        windows = gtk.Window.list_toplevels()
    except Exception:
        return None
    fallback = None
    for window in windows:
        try:
            if not window.get_visible():
                continue
            if isinstance(window, gtk.ApplicationWindow):
                return window.get_accessible()
            if fallback is None:
                fallback = window
        except Exception:
            continue
    try:
        return fallback.get_accessible() if fallback is not None else None
    except Exception:
        return None


def _serve(
    address: str,
    stop: threading.Event,
    *,
    dispatch: Callable[[str, bool], None],
    ready: threading.Event | None = None,
) -> None:
    """Receive datagrams until stopped, dispatching decoded announcements."""
    try:
        receiver = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        receiver.bind(address)
        receiver.settimeout(RECEIVER_POLL_SECONDS)
    except OSError as error:
        _LOG.debug("native speech bridge could not bind its socket: %s", error)
        return
    if ready is not None:
        ready.set()
    try:
        while not stop.is_set():
            try:
                payload = receiver.recv(MAX_DATAGRAM_BYTES)
            except TimeoutError:
                continue
            except OSError:
                break
            decoded = _decode(payload)
            if decoded is None:
                continue
            text, assertive = decoded
            try:
                dispatch(text, assertive)
            except Exception as error:
                _LOG.debug("native speech announcement dispatch failed: %s", error)
    finally:
        with contextlib.suppress(OSError):
            receiver.close()


def _decode(payload: bytes) -> tuple[str, bool] | None:
    try:
        data = json.loads(payload.decode("utf-8"))
    except UnicodeDecodeError, json.JSONDecodeError:
        return None
    if not isinstance(data, dict):
        return None
    text = data.get("text")
    assertive = data.get("assertive")
    if not isinstance(text, str) or not isinstance(assertive, bool):
        return None
    text = text.strip()
    if not text:
        return None
    return text, assertive
