"""Per-test cleanup for NiceGUI's process-wide state."""

from __future__ import annotations

from contextlib import ExitStack


def reset_nicegui_state() -> None:
    """Return NiceGUI to the neutral state a fresh test starts from.

    NiceGUI exposes no granular reset, so this helper owns the direct access to
    its registries. Stacking each step as a callback ensures one failing cleanup
    does not skip the remaining ones.
    """
    from nicegui import background_tasks, binding, core, event
    from nicegui.client import Client
    from nicegui.slot import Slot
    from nicegui.testing.general import _delete_all_clients

    with ExitStack() as stack:
        stack.callback(core.reset)
        stack.callback(event.reset)
        stack.callback(background_tasks.reset)
        stack.callback(binding.reset)
        stack.callback(Client.page_routes.clear)
        stack.callback(_delete_all_clients)
        stack.callback(Slot.stacks.clear)
