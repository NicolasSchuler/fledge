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
from ..core.limits import IO_CHUNK_BYTES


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


class BoundedOutput:
    """Collect stdout and stderr up to one shared limit; exceeding it kills the group.

    Args:
        max_bytes: The limit on the combined output in bytes.
        pid: The process that leads the group to kill.

    Attributes:
        stdout: The collected standard output.
        stderr: The collected standard error.
        limited: Whether the output exceeded the limit.
    """

    def __init__(self, max_bytes: int, pid: int) -> None:
        self._max_bytes = max_bytes
        self._pid = pid
        self.stdout = bytearray()
        self.stderr = bytearray()
        self.limited = False

    async def collect(self, stream: asyncio.StreamReader, buffer: bytearray) -> None:
        """Read ``stream`` to its end into ``buffer``, keeping only what fits the limit.

        Args:
            stream: The pipe to read.
            buffer: ``stdout`` or ``stderr`` of this collector.
        """
        while chunk := await stream.read(IO_CHUNK_BYTES):
            if self.limited:
                # Keep draining after the kill: the process counts as finished
                # only once every pipe reaches end-of-file, and a reader that
                # stops early leaves buffered data that stalls its pipe forever.
                continue
            remaining = self._max_bytes - len(self.stdout) - len(self.stderr)
            buffer.extend(chunk[: max(0, remaining)])
            if len(chunk) > remaining:
                self.limited = True
                kill_process_group(self._pid)


async def write_stdin(stream: asyncio.StreamWriter, data: bytes) -> None:
    """Stream ``data`` to a child's stdin and close EOF, tolerating an early exit."""
    try:
        stream.write(data)
        await stream.drain()
    except (BrokenPipeError, ConnectionResetError, OSError):
        pass
    finally:
        with contextlib.suppress(OSError):
            stream.close()
        with contextlib.suppress(OSError):
            await stream.wait_closed()
