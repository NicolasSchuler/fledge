"""Show running stages on a terminal and major job events on redirected stderr.

The live line shows the longest running stage with its own elapsed time, the
number of other stages running, and the current phase between stages. Redirected
output shows phases, builds, cancellations and failures. Both use the document
and stage identity from the workflow independently of the visible wording.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field
from types import TracebackType
from typing import NamedTuple

from rich.console import Console
from rich.progress import Progress, ProgressColumn, SpinnerColumn, Task, TimeElapsedColumn
from rich.table import Column
from rich.text import Text

from ..core.text_safety import sanitize_terminal_text
from ..workflow import JobProgress, ProgressEvent


def _elapsed(seconds: float) -> str:
    """Write a duration as whole seconds, or minutes and seconds from one minute on."""
    whole = max(0, int(seconds))
    return f"{whole}s" if whole < 60 else f"{whole // 60}m{whole % 60:02d}s"


class _Shown(NamedTuple):
    """What the live line shows.

    Attributes:
        label: The running stage, the current phase or the last finished stage.
        since: When the shown stage or phase began, on the progress clock, or ``None``
            for a finished stage, which shows no running time.
        more: How many other stages are running.
    """

    label: str
    since: float | None
    more: int = 0


# What the live line shows before the first message.
_STARTING = _Shown("Starting", None)


@dataclass(slots=True)
class _Activity:
    """The running stages, the current phase and the last finished stage.

    Only the thread that records events changes this; the live line reads ``shown``,
    which every recorded event replaces as a whole.

    Attributes:
        running: The label and start time of each stage, in the order they started.
        phase: The current phase and when it began, until a stage starts or ends.
        last: The line of the stage that finished last.
        shown: What the live line shows.
    """

    running: dict[tuple[str, str], tuple[str, float]] = field(default_factory=dict)
    phase: tuple[str, float] | None = None
    last: str | None = None
    shown: _Shown = _STARTING

    def record(self, event: ProgressEvent, now: float) -> None:
        """Take one event into account and decide what the live line shows next.

        Args:
            event: The event.
            now: The progress clock when the event arrived.
        """
        key = (event.document, event.stage)
        if event.kind == "phase":
            self.phase = (sanitize_terminal_text(event.message()), now)
        elif event.kind == "started":
            label = sanitize_terminal_text(event.scoped(event.label or event.stage))
            self.running[key] = label, now
            self.phase = None
        else:
            self.running.pop(key, None)
            self.phase = None
            self.last = sanitize_terminal_text(event.message(success_word="done"))
        if self.running:
            stage, since = next(iter(self.running.values()))
            self.shown = _Shown(stage, since, len(self.running) - 1)
        elif self.phase is not None:
            self.shown = _Shown(*self.phase)
        else:
            self.shown = _Shown(self.last, None) if self.last else _STARTING


class _ActivityColumn(ProgressColumn):
    """The live line's text: the shown stage, its running time and how many more run.

    Rich draws it from its own refresh thread, which only reads.

    Args:
        describe: Returns the text to draw.
    """

    def __init__(self, describe: Callable[[], Text]) -> None:
        super().__init__(table_column=Column(ratio=1, no_wrap=True, overflow="ellipsis"))
        self._describe = describe

    def render(self, task: Task) -> Text:
        """Return the text of the live line.

        Args:
            task: The progress task, unused: the text comes from the activity.

        Returns:
            The text.
        """
        del task
        return self._describe()


class TerminalProgress:
    """A context manager yielding the job's optional progress receiver.

    Rich handles terminal and color detection; output streams are never captured or
    redirected by this helper. On a terminal that is not dumb, progress is one transient
    line; otherwise only phase-level messages are printed, each as a plain line.

    Attributes:
        console: The console progress is shown on; supply the CLI's stderr console.
        quiet: Whether progress is suppressed; a quiet instance yields ``None``.
    """

    def __init__(
        self,
        console: Console,
        *,
        quiet: bool = False,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.console = console
        self.quiet = quiet
        self._clock = clock
        self._activity = _Activity()
        self._progress: Progress | None = None

    def __enter__(self) -> JobProgress | None:
        if self.quiet:
            return None
        if self.console.is_terminal and not self.console.is_dumb_terminal:
            self._progress = Progress(
                SpinnerColumn(style="cyan"),
                _ActivityColumn(self.describe),
                TimeElapsedColumn(),
                console=self.console,
                transient=True,
                redirect_stdout=False,
                redirect_stderr=False,
            )
            self._progress.add_task("Starting", total=None)
            self._progress.start()
        return JobProgress(self.update)

    def describe(self) -> Text:
        """Return the live line: the shown stage with its running time and the number of others."""
        shown = self._activity.shown
        text = shown.label
        if shown.since is not None:
            text += f" ({_elapsed(self._clock() - shown.since)})"
        if shown.more:
            text += f" +{shown.more} more"
        return Text(text, style="cyan")

    def update(self, event: ProgressEvent) -> None:
        """Display an event with terminal control characters made safe."""
        if self.quiet:
            return
        if self._progress is not None:
            self._activity.record(event, self._clock())
            self._progress.refresh()
        elif event.kind in {"phase", "cancelled"} or event.build or event.status == "failed":
            text = sanitize_terminal_text(event.message(success_word="done"))
            self.console.print(Text(text), overflow="fold")

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        if self._progress is not None:
            self._progress.stop()
            self._progress = None
