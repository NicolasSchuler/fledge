"""The resource budget, restricted runner, private workspace and deadline of one job.

Preparation jobs and setup diagnostics share this scaffolding, so both account
tool processes, memory and temporary bytes the same way.
"""

from __future__ import annotations

import asyncio
import tempfile
import time
from collections.abc import AsyncGenerator, Coroutine, Generator
from contextlib import asynccontextmanager, contextmanager
from dataclasses import asdict
from pathlib import Path
from typing import Any, TypeVar

from ..checks.pdf.job_sessions import PdfJobSessions, pdf_job_scope
from ..core.cancellation import cancel_and_drain
from ..core.resource_budget import ResourceBudget
from ..core.settings import COORDINATOR_MEMORY_MB, Settings
from ..runtime.command_runner import RuntimeLimits
from ..runtime.runner import ToolRunner

T = TypeVar("T")


class JobDeadlineExceeded(TimeoutError):
    """The whole-job deadline passed.

    A ``TimeoutError`` subclass so that callers that already stop on a timeout keep
    working, but distinct from the ``TimeoutError`` of an individual socket or
    process, which must not be reported as the job running out of time.
    """


class JobExecution:
    """The resource budget, restricted runner, deadline and workspaces of one job.

    Create it inside the job's coroutine: the whole-job deadline starts here, and the
    task that is current then is the one whose cancellation ``check_deadline`` notices.

    Attributes:
        settings: The settings of the job.
        budget: The resource budget that tool processes and tasks reserve from.
        runner: The restricted tool runner that accounts to ``budget``.
        started: The monotonic clock reading when the job started.
        pdf_sessions: The job's shared PDF session and digest registry while
            :meth:`bounded` is active, otherwise ``None``.
    """

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.budget = ResourceBudget(
            settings.jobs,
            settings.memory_mb,
            build_jobs=settings.build_jobs,
            render_jobs=settings.render_jobs,
            coordinator_memory_mb=COORDINATOR_MEMORY_MB,
        )
        self.runner = ToolRunner(
            RuntimeLimits.from_settings(settings),
            budget=self.budget,
            source_date_epoch=settings.source_date_epoch,
        )
        self.started = time.monotonic()
        self.pdf_sessions: PdfJobSessions | None = None
        self._deadline = self.started + settings.job_timeout_seconds
        self._task = asyncio.current_task()

    @contextmanager
    def workspace(self, prefix: str) -> Generator[Path]:
        """Create a private temporary directory, removed with everything in it afterwards.

        Args:
            prefix: The start of the directory's name.

        Yields:
            The resolved path of the directory.
        """
        with tempfile.TemporaryDirectory(prefix=prefix) as temporary:
            yield Path(temporary).resolve()

    @asynccontextmanager
    async def bounded(self, work: Path) -> AsyncGenerator[None]:
        """Account tool processes and temporary bytes to ``work`` within the job deadline.

        The block also shares one frozen copy, measurements and page digests per PDF between
        the stages that look at the same PDF (``pdf_job_scope``); they are released with it.

        Args:
            work: The directory whose temporary bytes count against the job's limit.

        Yields:
            Control to the block, which runs within the job's accounting and deadline.

        Raises:
            JobDeadlineExceeded: The whole-job deadline passed inside the block. Any other
                ``TimeoutError`` propagates unchanged.
        """
        async with (
            self.runner.job_scope(work, max_temp_bytes=self.settings.max_temporary_bytes),
            pdf_job_scope(work, self.runner, self.budget) as sessions,
        ):
            self.pdf_sessions = sessions
            deadline = asyncio.timeout(self.settings.job_timeout_seconds)
            try:
                async with deadline:
                    yield
            except TimeoutError as error:
                if deadline.expired():
                    raise JobDeadlineExceeded from error
                raise
            finally:
                self.pdf_sessions = None

    async def run_until_resource_failure(self, operation: Coroutine[Any, Any, T]) -> T | None:
        """Run the workflow inside the resource scope, draining it if the monitor fails.

        Only the workflow task receives the monitor's cancellation. The calling task
        still receives caller cancellation and deadline expiry independently.

        Args:
            operation: The workflow that owns all other work it starts.

        Returns:
            The workflow's result, or ``None`` when stopped by a job-wide resource failure.
        """
        task = asyncio.create_task(operation)
        stopped = False

        def stop() -> None:
            """Ask the workflow to unwind unless it is already unwinding for another reason."""
            nonlocal stopped
            if not task.cancelling():
                stopped = task.cancel()

        with self.runner.monitor.on_job_failure(stop):
            try:
                # Wait without propagating task cancellation to the caller or vice versa.
                await asyncio.wait((task,))
            except BaseException:
                await cancel_and_drain((task,))
                raise
        return None if stopped and task.cancelled() else task.result()

    def check_deadline(self) -> None:
        """Stop a synchronous step once the job is cancelled or its deadline has passed.

        Raises:
            asyncio.CancelledError: The job's task is being cancelled.
            JobDeadlineExceeded: The whole-job deadline has passed.
        """
        if self._task is not None and self._task.cancelling():
            raise asyncio.CancelledError
        if time.monotonic() >= self._deadline:
            raise JobDeadlineExceeded

    def statistics(self) -> dict[str, object]:
        """Summarize the reserved and observed resources and the elapsed time.

        Returns:
            The figures for ``Report.execution``, under ``resources``, ``observed`` and
            ``elapsed_seconds``.
        """
        return {
            "resources": self.budget.statistics(),
            "observed": asdict(self.runner.statistics()),
            "elapsed_seconds": round(time.monotonic() - self.started, 6),
        }
