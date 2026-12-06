"""Dependency scheduling of job tasks under the shared resource budget.

Owns validating and running a directed acyclic graph of ``Task`` objects in dependency
order under a shared ``ResourceBudget``: distinguishing success-required prerequisites
(``needs_success_of``) from completion-only dependencies (``waits_for``), converting task
exceptions into structured ``TaskResult`` records that separate expected failures from
defects, and cancelling and draining unfinished work cleanly on interruption.

Does not own: constructing the document workflow task graph (``document_tasks``,
``document_run``), lease accounting (``resource_budget``), or writing task outcomes into
a ``Report`` (``task_reporting``).
"""

from __future__ import annotations

import asyncio
import graphlib
import logging
import time
from collections.abc import Awaitable, Callable, Coroutine, Sequence
from dataclasses import KW_ONLY, dataclass, field, replace
from enum import StrEnum
from pathlib import Path
from typing import Any, Generic, TypeAlias, TypeVar

from ..build.build_result import BuildResult
from ..core.cancellation import cancel_and_drain
from ..core.defects import is_expected_failure, summarize_traceback
from ..core.errors import PreparationError
from ..core.findings import Finding
from ..core.limits import DEFAULT_LEASE_MEMORY_MB
from ..core.report import Change
from ..core.resource_budget import ResourceBudget, ResourceClass
from ..tex.source_analysis import SourceAnalysis
from .package_inventory import InventoryRow

logger = logging.getLogger(__name__)

_T = TypeVar("_T")
_U = TypeVar("_U")

# Closed union of the values produced by document workflow tasks: source analysis,
# build result, findings list, checked sources (root + findings), input selection
# (root + changes + findings + inventory), or None.
TaskPayload: TypeAlias = (
    SourceAnalysis
    | BuildResult
    | list[Finding]
    | tuple[Path, list[Finding]]
    | tuple[Path, list[Change], list[Finding], list[InventoryRow]]
    | None
)


@dataclass(frozen=True, slots=True)
class Task(Generic[_T]):
    """One scheduled operation with its prerequisites and resource reservation.

    A composite task (see ``composite``) composes other leased operations and holds
    no reservation of its own.

    Attributes:
        name: The unique task name, stored as a plain string.
        run: Starts the operation; its result becomes the task's value.
        needs_success_of: The tasks that must succeed first.
        waits_for: The tasks that must finish first.
        cpu: The CPU units to reserve.
        memory_mb: The memory to reserve in MiB.
        kind: The tool class whose concurrency limit applies, if any.
        is_success: Decides from the value whether the task succeeded; without it every
            value counts as success.
    """

    name: str
    run: Callable[[], Awaitable[_T]]
    _: KW_ONLY
    # Start only after each of these tasks succeeded; otherwise the task is blocked.
    needs_success_of: tuple[str, ...] = ()
    # Start only after each of these tasks finished, whatever its result.
    waits_for: tuple[str, ...] = ()
    cpu: int = 1
    memory_mb: int = DEFAULT_LEASE_MEMORY_MB
    kind: ResourceClass | None = None
    is_success: Callable[[_T], bool] | None = None

    def __post_init__(self) -> None:
        # Names may be StrEnum members; results and reports carry plain strings.
        object.__setattr__(self, "name", str(self.name))
        object.__setattr__(self, "needs_success_of", tuple(map(str, self.needs_success_of)))
        object.__setattr__(self, "waits_for", tuple(map(str, self.waits_for)))

    @classmethod
    def composite(
        cls,
        name: str,
        run: Callable[[], Awaitable[_U]],
        *,
        needs_success_of: tuple[str, ...] = (),
        waits_for: tuple[str, ...] = (),
        is_success: Callable[[_U], bool] | None = None,
    ) -> Task[_U]:
        """Create a task whose operations lease their own resources, so it reserves none itself.

        Args:
            name: The unique task name.
            run: Starts the operation.
            needs_success_of: The tasks that must succeed first.
            waits_for: The tasks that must finish first.
            is_success: Decides from the value whether the task succeeded.

        Returns:
            The task, which reserves no CPU and no memory.
        """
        return Task(
            name,
            run,
            needs_success_of=needs_success_of,
            waits_for=waits_for,
            cpu=0,
            memory_mb=0,
            is_success=is_success,
        )

    @property
    def is_composite(self) -> bool:
        """Whether the task holds no reservation and is never admitted by the budget."""
        return (self.cpu, self.memory_mb, self.kind) == (0, 0, None)

    @property
    def dependencies(self) -> tuple[str, ...]:
        """Every task that must finish first, including those that must succeed."""
        return (*self.needs_success_of, *self.waits_for)


# Why a task that was queued or running when the run was cancelled did not finish.
CANCELLED_RUNNING = "Cancelled while queued or running"


class TaskStatus(StrEnum):
    """How a scheduled task ended; serialized as its string value in stage records.

    Attributes:
        SUCCEEDED: The task ran and its value counts as success.
        FAILED: The task raised an ordinary error, or its value does not count as success.
        BLOCKED: A task that had to succeed first did not.
        CANCELLED: The task was cancelled while queued or running, or before its
            prerequisites completed.
    """

    SUCCEEDED = "succeeded"
    FAILED = "failed"
    BLOCKED = "blocked"
    CANCELLED = "cancelled"


@dataclass(frozen=True, slots=True)
class TaskResult(Generic[_T]):
    """The result of one scheduled task.

    Attributes:
        name: The task's name.
        status: How the task ended.
        value: What the task's operation returned.
        error: The error type and message, or why the task did not succeed.
        elapsed_seconds: How long the task ran.
        queue_seconds: How long the task waited for its reservation.
        blocked_by: The failed prerequisites of a blocked result.
        defect_frames: The traceback frames of a task that failed by a defect.
    """

    name: str
    status: TaskStatus
    value: _T | None = None
    error: str | None = None
    elapsed_seconds: float = 0.0
    queue_seconds: float = 0.0
    # Names of failed prerequisites for a ``blocked`` result, so reports can
    # group the tasks that one root failure prevented without parsing ``error``.
    blocked_by: tuple[str, ...] = ()
    # Path-free traceback frames of a task that failed by a defect rather than by an
    # expected ``PreparationError`` or ``OSError``; empty for every other result.
    defect_frames: tuple[str, ...] = ()

    @property
    def succeeded(self) -> bool:
        """Whether the task succeeded."""
        return self.status is TaskStatus.SUCCEEDED


@dataclass(frozen=True, slots=True)
class Scheduler:
    """Runs tasks in dependency order under a shared resource budget.

    Attributes:
        budget: The budget that admits every task that is not composite.
        progress: Receives a message when a task starts, ends or is cancelled.
        on_result: Receives each task's result when it is recorded.
    """

    budget: ResourceBudget
    progress: Callable[[str], None] = field(default=lambda _message: None)
    on_result: Callable[[TaskResult[Any]], None] = field(default=lambda _result: None)

    def _validate(self, tasks: Sequence[Task[Any]]) -> dict[str, Task[Any]]:
        """Check the tasks and index them by name.

        Returns:
            The tasks, keyed by name.

        Raises:
            PreparationError: Two tasks share a name, a reservation is invalid, a
                dependency is unknown, or the dependencies form a cycle.
        """
        by_name = {task.name: task for task in tasks}
        if len(by_name) != len(tasks):
            raise PreparationError("Duplicate scheduler task name")
        for task in tasks:
            if type(task.cpu) is not int or type(task.memory_mb) is not int:
                raise PreparationError("Resource reservations must be integers")
            if not task.is_composite:
                self.budget.validate(cpu=task.cpu, memory_mb=task.memory_mb, kind=task.kind)
            for dependency in task.dependencies:
                if dependency not in by_name:
                    raise PreparationError(f"Task {task.name} has unknown dependency {dependency}")
        try:
            graphlib.TopologicalSorter(
                {name: task.dependencies for name, task in by_name.items()}
            ).prepare()
        except graphlib.CycleError as error:
            raise PreparationError(
                f"Cyclic task dependency: {' -> '.join(error.args[1])}"
            ) from error
        return by_name

    async def _invoke(self, task: Task[_T]) -> TaskResult[_T]:
        """Run the operation of ``task`` and judge its value with ``is_success``.

        Returns:
            A succeeded or failed result, without times.
        """
        logger.debug("task %s: start", task.name)
        self.progress(f"Starting {task.name}")
        value = await task.run()
        succeeded = task.is_success is None or task.is_success(value)
        return TaskResult(
            task.name,
            TaskStatus.SUCCEEDED if succeeded else TaskStatus.FAILED,
            value=value,
            error=None if succeeded else "Task did not produce a successful artifact",
        )

    async def _run_task(self, task: Task[_T]) -> TaskResult[_T]:
        """Run one task under its reservation; an ordinary error becomes a failed result.

        Returns:
            The result with its elapsed and queue times.

        Raises:
            asyncio.CancelledError: The task was cancelled.
        """
        started = time.monotonic()
        queue_seconds = 0.0
        try:
            if task.is_composite:
                started = time.monotonic()
                result: TaskResult[_T] = await self._invoke(task)
            else:
                async with self.budget.lease(
                    task.name, cpu=task.cpu, memory_mb=task.memory_mb, kind=task.kind
                ) as lease:
                    queue_seconds = lease.queue_seconds
                    started = time.monotonic()
                    result = await self._invoke(task)
        except asyncio.CancelledError:
            logger.debug("task %s: cancelled", task.name)
            self.progress(f"Cancelled {task.name}")
            raise
        except Exception as error:
            # A task failure becomes a failed result, so the job goes on with the other tasks.
            # Keep the exception type: a bare message such as an empty string
            # or a lone path says nothing about what went wrong.
            expected = is_expected_failure(error)
            # The full traceback of a defect is for ``--debug``; an expected failure says
            # what is wrong in its message.
            logger.debug(
                "task %s: raised %s",
                task.name,
                type(error).__name__,
                exc_info=None if expected else error,
            )
            result = TaskResult(
                task.name,
                TaskStatus.FAILED,
                error=f"{type(error).__name__}: {error}",
                defect_frames=() if expected else summarize_traceback(error),
            )
        result = replace(
            result,
            elapsed_seconds=round(time.monotonic() - started, 6),
            queue_seconds=round(queue_seconds, 6),
        )
        logger.debug(
            "task %s: %s in %.2f s (waited %.2f s for resources)",
            task.name,
            result.status,
            result.elapsed_seconds,
            result.queue_seconds,
        )
        self.progress(f"{task.name}: {result.status} ({result.elapsed_seconds:.1f}s)")
        return result

    async def execute(self, tasks: Sequence[Task[Any]]) -> dict[str, TaskResult[Any]]:
        """Run the tasks in dependency order and return every task's result by name.

        Every task gets exactly one result, passed to ``on_result`` when it is recorded.
        A cancellation (or any other ``BaseException``) stops the running tasks, records
        the unfinished ones as cancelled and propagates once all of them have stopped.

        Returns:
            Every task's result, keyed by task name in sorted order.

        Raises:
            PreparationError: Two tasks share a name, a reservation is invalid, a
                dependency is unknown, or the dependencies form a cycle.
        """
        execution = _Execution(self._validate(tasks), self._run_task, self.on_result)
        try:
            while execution.pending or execution.running:
                execution.start_ready()
                await execution.collect_completed()
        except BaseException:
            await execution.settle_unfinished()
            raise
        return {name: execution.results[name] for name in sorted(execution.results)}


class _Execution:
    """The state of one ``Scheduler.execute`` call: waiting, running and finished tasks.

    Args:
        run_task: Runs one task to its result.
        on_result: Receives each task's result when it is recorded.

    Attributes:
        pending: The tasks that have neither started nor been blocked, by name.
        running: The running tasks, by their asyncio task.
        results: The recorded results, by task name.
    """

    def __init__(
        self,
        pending: dict[str, Task[Any]],
        run_task: Callable[[Task[Any]], Coroutine[Any, Any, TaskResult[Any]]],
        on_result: Callable[[TaskResult[Any]], None],
    ) -> None:
        self._run_task = run_task
        self._on_result = on_result
        self.pending = pending
        self.running: dict[asyncio.Task[TaskResult[Any]], Task[Any]] = {}
        self.results: dict[str, TaskResult[Any]] = {}

    def _record(self, result: TaskResult[Any]) -> None:
        """Record the first result of a task and pass it to ``on_result``; ignore later ones."""
        if result.name not in self.results:
            self.results[result.name] = result
            self._on_result(result)

    def _ready(self, task: Task[Any]) -> bool:
        """Return whether every dependency of ``task`` has a result."""
        return all(dependency in self.results for dependency in task.dependencies)

    def start_ready(self) -> None:
        """Start each waiting task whose prerequisites finished, or block it."""
        for name, task in list(self.pending.items()):
            if not self._ready(task):
                continue
            failed = [
                dependency
                for dependency in task.needs_success_of
                if not self.results[dependency].succeeded
            ]
            del self.pending[name]
            if failed:
                logger.debug("task %s: blocked by failed %s", name, ", ".join(failed))
                self._record(
                    TaskResult(
                        name,
                        TaskStatus.BLOCKED,
                        error=f"Prerequisite failed: {', '.join(failed)}",
                        blocked_by=tuple(failed),
                    )
                )
            else:
                self.running[asyncio.create_task(self._run_task(task))] = task

    async def collect_completed(self) -> None:
        """Wait for at least one running task to finish and record the finished ones.

        Raises:
            PreparationError: Nothing runs and no pending task can become ready.
        """
        if self.running:
            completed, _ = await asyncio.wait(self.running, return_when=asyncio.FIRST_COMPLETED)
            for future in sorted(completed, key=lambda item: self.running[item].name):
                result = future.result()
                self.running.pop(future)
                self._record(result)
        elif self.pending and not any(self._ready(task) for task in self.pending.values()):
            # Invariant: ``_validate`` rejected unknown dependencies and cycles, so a
            # pending task is always ready once nothing runs. Fail loudly rather than
            # loop forever should a scheduling bug ever break that.
            raise PreparationError("No schedulable task remains")

    async def settle_unfinished(self) -> None:
        """Stop the running tasks and record every unfinished task's result."""
        await cancel_and_drain(self.running)
        for future, task in self.running.items():
            if future.cancelled():
                self._record(TaskResult(task.name, TaskStatus.CANCELLED, error=CANCELLED_RUNNING))
            elif future.exception() is None:
                self._record(future.result())
            else:
                failure = future.exception()
                self._record(
                    TaskResult(
                        task.name, TaskStatus.FAILED, error=f"{type(failure).__name__}: {failure}"
                    )
                )
        for name in self.pending:
            self._record(
                TaskResult(
                    name, TaskStatus.CANCELLED, error="Cancelled before prerequisites completed"
                )
            )
