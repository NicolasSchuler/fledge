"""Job progress with separate stage identity, human wording and document scope."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import KW_ONLY, dataclass, replace
from typing import Literal


@dataclass(frozen=True, slots=True)
class ProgressEvent:
    """One phase announcement or transition of a running stage.

    Attributes:
        kind: What happened to the stage.
        stage: The name shared by a stage's events, or the phase announcement.
        document: The document name within a job with multiple documents.
        build: Whether the stage builds a document.
        label: An optional phrase describing a rebuild in place of its short name.
        status: The outcome of a finished stage.
        elapsed_seconds: The time a finished stage took.
    """

    kind: Literal["phase", "started", "finished", "cancelled"]
    stage: str
    _: KW_ONLY
    document: str = ""
    build: bool = False
    label: str = ""
    status: Literal["succeeded", "failed"] | None = None
    elapsed_seconds: float = 0.0

    def scoped(self, text: str) -> str:
        """Prefix a line with its document name when there are several documents."""
        return f"{self.document}: {text}" if self.document else text

    def message(self, *, success_word: str = "succeeded") -> str:
        """Render the message delivered to a string callback."""
        name = self.label or self.stage
        if self.kind == "started" and not self.label:
            return self.scoped(f"Starting {name}")
        if self.kind == "cancelled":
            return self.scoped(f"Cancelled {name}")
        if self.kind == "finished":
            status = success_word if self.status == "succeeded" else self.status
            return self.scoped(f"{name}: {status} ({self.elapsed_seconds:.1f}s)")
        return self.scoped(name)


@dataclass(frozen=True, slots=True)
class JobProgress:
    """Pass ``JobProgress(receive)`` to ``run_job`` to receive structured progress.

    Attributes:
        receive: The callback that receives each event.
        document: The name to add to events from one document of a multi-document job.
    """

    receive: Callable[[ProgressEvent], None] = lambda _event: None
    document: str = ""

    def __call__(self, value: str | ProgressEvent) -> None:
        """Treat plain announcements as phases, regardless of the words they contain."""
        event = ProgressEvent("phase", value) if isinstance(value, str) else value
        self.receive(replace(event, document=self.document) if self.document else event)

    @classmethod
    def adapt(cls, callback: JobProgress | Callable[[str], None] | None) -> JobProgress:
        """Keep plain string callbacks compatible at the job boundary."""
        if callback is None:
            return cls()
        if isinstance(callback, cls):
            return callback
        return cls(lambda event: callback(event.message()))
