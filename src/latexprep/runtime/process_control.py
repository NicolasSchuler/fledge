"""Starting and stopping child processes so that none outlives a cancelled launcher.

Owns the low-level asyncio subprocess lifecycle primitives shared by the tool runtime
and process-table helpers: launching a child with cancellation-safe cleanup
(``start_process``), terminating a process group (``kill_process_group``), and killing a
single unfinished child via ``os.kill`` without tripping CPython's early-reap race
(``kill_unfinished``).

Does not own: sandbox command wrapping (``sandbox``), resource monitoring
(``resource_monitor``), or tool execution policy (``runtime``).
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import signal
from collections.abc import Callable
from typing import Any

from ..core.cancellation import complete_despite_cancellation


def kill_process_group(pid: int) -> None:
    """Kill every process in group ``pid``, ignoring a group that no longer exists."""
    # macOS reports EPERM instead of ESRCH for a group whose leader is already a
    # zombie being reaped; either way no signalable member of our group remains.
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(pid, signal.SIGKILL)


def kill_unfinished(process: asyncio.subprocess.Process) -> None:
    """Kill the process itself, but not its group, unless it has already exited.

    The signal goes through ``os.kill``, as asyncio itself does from Python 3.13 on.
    ``Process.kill`` polls the child before signalling it, and on Python 3.11 and 3.12
    that poll can reap a child that has just exited before asyncio's child watcher
    does; the watcher then prints "Unknown child process pid" on standard error and
    reports exit status 255 (CPython issue bpo-43578).
    """
    if process.returncode is None:
        with contextlib.suppress(ProcessLookupError):
            os.kill(process.pid, signal.SIGKILL)


async def start_process(
    *argv: str, stop: Callable[[asyncio.subprocess.Process], None], **options: Any
) -> asyncio.subprocess.Process:
    """Start a subprocess; a launch cancelled midway is stopped and reaped first.

    Args:
        *argv: The program and its arguments.
        stop: Stops the started process when the launch is cancelled.
        **options: Keyword arguments for :func:`asyncio.create_subprocess_exec`.

    Returns:
        The started process.

    Raises:
        asyncio.CancelledError: The launch was cancelled; a process it started has been
            stopped and reaped before the cancellation propagates.
    """
    launch = asyncio.create_task(asyncio.create_subprocess_exec(*argv, **options))
    try:
        return await asyncio.shield(launch)
    except asyncio.CancelledError:
        await complete_despite_cancellation(_stop_launched(launch, stop))
        raise


async def _stop_launched(
    launch: asyncio.Task[asyncio.subprocess.Process],
    stop: Callable[[asyncio.subprocess.Process], None],
) -> None:
    """Stop and reap the process of a cancelled launch once it has started.

    A launch that failed with ``OSError`` or ``ValueError`` left no process to stop.

    Args:
        launch: The task that creates the process.
        stop: Stops the process.
    """
    try:
        process = await launch
    except (OSError, ValueError):
        return
    stop(process)
    await process.communicate()
