"""Shared real-time waits for the headless UI suites.

Worker threads, JobRunner tasks, and deferred NiceGUI refreshes run outside the
test coroutine; a zero-delay yield only lets the current loop turn run what it
already scheduled, so it cannot bound another thread. Polling loops therefore
use real intervals with a deadline, and element visibility uses real retry
budgets instead of NiceGUI's default 3 attempts.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable

from stemforge.application import MixPreviewTarget
from stemforge.ui import page

# One budget for every UI wait: a loaded runner can delay worker and refresh
# tasks past NiceGUI's default retry window.
WAIT_TIMEOUT_S = 5.0
WAIT_INTERVAL_S = 0.01
# NiceGUI sleeps 0.1 s between should_see attempts and 0.05 s between
# should_not_see attempts; both constants give the same WAIT_TIMEOUT_S budget.
SEE_RETRIES = 50
NOT_SEE_RETRIES = 100


async def wait_until(
    predicate: Callable[[], bool],
    *,
    timeout: float = WAIT_TIMEOUT_S,
    interval: float = WAIT_INTERVAL_S,
    message: str = "condition was not met",
) -> None:
    """Poll ``predicate`` on a wall-clock deadline until it holds."""
    deadline = time.monotonic() + timeout
    while True:
        if predicate():
            return
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise AssertionError(f"{message} within {timeout:g} s")
        await asyncio.sleep(min(interval, remaining))


async def wait_for_mix(
    harness,
    track_id: str,
    *,
    timeout: float = WAIT_TIMEOUT_S,
) -> MixPreviewTarget:
    """Wait until the track's Mixer render leaves the rendering state."""

    def settled() -> bool:
        return harness.service.mix_preview_target(track_id).status != "rendering"

    await wait_until(settled, timeout=timeout, message="the Mixer render did not settle")
    return harness.service.mix_preview_target(track_id)


async def wait_for_new_mix(
    harness,
    track_id: str,
    previous_key: str,
    *,
    timeout: float = WAIT_TIMEOUT_S,
) -> MixPreviewTarget:
    """Wait until a re-render settles on a target key different from the previous one."""

    def settled() -> bool:
        target = harness.service.mix_preview_target(track_id)
        return target.status not in ("idle", "rendering") and target.key != previous_key

    await wait_until(
        settled,
        timeout=timeout,
        message="the Mixer re-render did not settle with a new target",
    )
    return harness.service.mix_preview_target(track_id)


async def settle_ui() -> None:
    """Yield one loop turn for the refresh tasks a synchronous handler scheduled."""
    await asyncio.sleep(0)


async def poll_page(user, workspace_page: page.WorkspacePage) -> None:
    """Run one page poll and let its deferred refresh tasks rebuild the UI."""
    with user:
        workspace_page.poll()
    await settle_ui()


async def finish_jobs(
    harness,
    user,
    workspace_page: page.WorkspacePage,
    *,
    expected_jobs: int | None = None,
    timeout: float = WAIT_TIMEOUT_S,
    idle_timeout: float = 15.0,
) -> None:
    """Wait for the expected Jobs to reach the runner, finish, and repaint the page."""

    def arrived() -> bool:
        jobs = harness.runner.jobs()
        return bool(jobs) and (expected_jobs is None or len(jobs) >= expected_jobs)

    await wait_until(
        arrived,
        timeout=timeout,
        message=f"no Job reached the runner (expected {expected_jobs})",
    )
    assert await asyncio.to_thread(harness.runner.wait_idle, idle_timeout) is True
    await poll_page(user, workspace_page)
