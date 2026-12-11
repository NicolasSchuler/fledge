"""Progress on stderr: the live line on a terminal and phase-level lines when redirected."""

from __future__ import annotations

import os
import re
import sys
import unittest
from io import StringIO
from unittest.mock import patch

from rich.console import Console

from latexprep.cli.terminal_progress import TerminalProgress
from latexprep.workflow import JobProgress, ProgressEvent


class TerminalBuffer(StringIO):
    """A string buffer that claims to be a terminal."""

    def isatty(self) -> bool:
        """Return ``True``, as a terminal would."""
        return True


class FakeClock:
    """A progress clock that moves only when the test says so.

    Attributes:
        now: The current reading, in seconds.
    """

    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        """Return the current reading."""
        return self.now


REBUILD = "Rebuilding the paper from the ZIP"
CHECK_RUN = (
    "Copying your project",
    ProgressEvent("started", "baseline build", build=True),
    ProgressEvent("started", "source checks"),
    ProgressEvent("started", "source privacy and bundle checks"),
    ProgressEvent("finished", "source checks", status="succeeded"),
    ProgressEvent(
        "finished", "source privacy and bundle checks", status="succeeded", elapsed_seconds=0.1
    ),
    ProgressEvent(
        "finished", "baseline build", build=True, status="succeeded", elapsed_seconds=4.7
    ),
    ProgressEvent("started", "baseline PDF inspection"),
    ProgressEvent("finished", "baseline PDF inspection", status="failed", elapsed_seconds=0.3),
    ProgressEvent("started", "archive", label=REBUILD, build=True),
    ProgressEvent(
        "finished", "archive", label=REBUILD, build=True, status="succeeded", elapsed_seconds=3.9
    ),
    "Writing the verified submission",
)


class ProgressMessageTests(unittest.TestCase):
    """The string adapter uses the original words and preserves literal phase messages."""

    def test_string_callback_gets_the_original_stage_messages(self):
        lines = []
        emit = JobProgress.adapt(lines.append)
        for event in CHECK_RUN:
            emit(event)
        emit(ProgressEvent("cancelled", "source checks", document="paper"))
        self.assertEqual(
            lines,
            [
                "Copying your project",
                "Starting baseline build",
                "Starting source checks",
                "Starting source privacy and bundle checks",
                "source checks: succeeded (0.0s)",
                "source privacy and bundle checks: succeeded (0.1s)",
                "baseline build: succeeded (4.7s)",
                "Starting baseline PDF inspection",
                "baseline PDF inspection: failed (0.3s)",
                REBUILD,
                f"{REBUILD}: succeeded (3.9s)",
                "Writing the verified submission",
                "paper: Cancelled source checks",
            ],
        )

    def test_wording_does_not_determine_stage_kind_or_importance(self):
        output = StringIO()
        with TerminalProgress(Console(file=output, width=100)) as update:
            assert update is not None
            update("Starting source checks")
            update("source checks: succeeded (5.0s)")
            update(ProgressEvent("started", "small build"))
            update(ProgressEvent("started", "compile", label="Typesetting", build=True))
            update(ProgressEvent("cancelled", "compile", document="supplement"))
        self.assertEqual(
            output.getvalue().splitlines(),
            [
                "Starting source checks",
                "source checks: succeeded (5.0s)",
                "Typesetting",
                "supplement: Cancelled compile",
            ],
        )


class RedirectedProgressTests(unittest.TestCase):
    """Progress on a redirected or dumb stderr: phase-level lines only, literal text."""

    def test_redirected_progress_prints_phase_level_lines_only(self):
        output = StringIO()
        with TerminalProgress(Console(file=output, width=100, markup=True)) as update:
            assert update is not None
            for message in CHECK_RUN:
                update(message)
        self.assertEqual(
            output.getvalue().splitlines(),
            [
                "Copying your project",
                "Starting baseline build",
                "baseline build: done (4.7s)",
                "baseline PDF inspection: failed (0.3s)",
                "Rebuilding the paper from the ZIP",
                "Rebuilding the paper from the ZIP: done (3.9s)",
                "Writing the verified submission",
            ],
        )

    def test_redirected_progress_is_literal_and_free_of_control_characters(self):
        output = StringIO()
        with TerminalProgress(Console(file=output, width=80, markup=True)) as update:
            assert update is not None
            update("Checking [bold]literal[/bold]\x1b[31m")
        self.assertEqual(output.getvalue(), "Checking [bold]literal[/bold]\n")

    def test_quiet_progress_emits_nothing(self):
        for terminal in (False, True):
            output = TerminalBuffer() if terminal else StringIO()
            with TerminalProgress(Console(file=output), quiet=True) as update:
                self.assertIsNone(update)
            self.assertEqual(output.getvalue(), "")

    def test_dumb_terminal_prints_phase_level_lines(self):
        with patch.dict(os.environ, {"TERM": "dumb"}, clear=False):
            output = TerminalBuffer()
            with TerminalProgress(Console(file=output)) as update:
                assert update is not None
                update(ProgressEvent("started", "baseline build", build=True))
                update(ProgressEvent("started", "source checks"))
            self.assertEqual(output.getvalue(), "Starting baseline build\n")

    def test_quiet_progress_ignores_updates(self):
        output = TerminalBuffer()
        progress = TerminalProgress(
            Console(file=output, force_terminal=True, color_system=None), quiet=True
        )
        progress.update(ProgressEvent("started", "baseline build", build=True))
        progress.update(ProgressEvent("started", "archive", label=REBUILD, build=True))
        self.assertEqual(output.getvalue(), "")
        self.assertEqual(progress.describe().plain, "Starting")


class LiveProgressTests(unittest.TestCase):
    """The live line on a terminal: the running stage, its time, and restoring the streams."""

    def setUp(self):
        # Rich reads TERM and NO_COLOR when it draws, so a dumb or colourless host terminal
        # would turn these capable fake terminals into plain ones.
        environment = patch.dict(os.environ, {"TERM": "xterm-256color"})
        environment.start()
        self.addCleanup(environment.stop)
        os.environ.pop("NO_COLOR", None)

    def live(self) -> tuple[TerminalProgress, FakeClock]:
        """Return progress on a fake 80-column terminal with a clock the test moves."""
        clock = FakeClock()
        console = Console(file=TerminalBuffer(), width=80, force_terminal=True, color_system=None)
        return TerminalProgress(console, clock=clock), clock

    def test_the_live_line_shows_the_running_stage_not_the_last_finished_one(self):
        progress, clock = self.live()
        with progress as update:
            assert update is not None
            update("Copying your project")
            clock.now += 1
            self.assertEqual(progress.describe().plain, "Copying your project (1s)")
            update(ProgressEvent("started", "baseline build", build=True))
            update(ProgressEvent("started", "source checks"))
            update(ProgressEvent("started", "source privacy and bundle checks"))
            clock.now += 2
            self.assertEqual(progress.describe().plain, "baseline build (2s) +2 more")
            update(ProgressEvent("finished", "source checks", status="succeeded"))
            update(
                ProgressEvent(
                    "finished",
                    "source privacy and bundle checks",
                    status="succeeded",
                    elapsed_seconds=0.1,
                )
            )
            clock.now += 63
            # The build is still running: the line names it, never a finished stage.
            self.assertEqual(progress.describe().plain, "baseline build (1m05s)")
            update(
                ProgressEvent(
                    "finished", "baseline build", build=True, status="succeeded", elapsed_seconds=65
                )
            )
            self.assertEqual(progress.describe().plain, "baseline build: done (65.0s)")
            update(ProgressEvent("started", "archive", label=REBUILD, build=True))
            clock.now += 3
            self.assertEqual(progress.describe().plain, "Rebuilding the paper from the ZIP (3s)")

    def test_a_reworded_completion_closes_the_same_stage(self):
        progress, _clock = self.live()
        with progress as update:
            assert update is not None
            update(ProgressEvent("started", "archive", label="Working", build=True))
            update(
                ProgressEvent(
                    "finished", "archive", label="Compiled", build=True, status="succeeded"
                )
            )
            self.assertEqual(progress.describe().plain, "Compiled: done (0.0s)")

    def test_each_document_of_several_keeps_its_own_stages(self):
        progress, clock = self.live()
        with progress as update:
            assert update is not None
            update(ProgressEvent("started", "baseline build", document="paper", build=True))
            clock.now += 1
            update(ProgressEvent("started", "baseline build", document="supplement", build=True))
            update(
                ProgressEvent(
                    "finished",
                    "baseline build",
                    document="paper",
                    build=True,
                    status="succeeded",
                    elapsed_seconds=2,
                )
            )
            clock.now += 1
            self.assertEqual(progress.describe().plain, "supplement: baseline build (1s)")

    def test_terminal_progress_has_stage_elapsed_and_restores_on_exception(self):
        output = TerminalBuffer()
        stdout, stderr = sys.stdout, sys.stderr
        progress = TerminalProgress(
            Console(file=output, width=60, force_terminal=True, color_system=None)
        )
        with self.assertRaisesRegex(RuntimeError, "controlled failure"):
            with progress as update:
                assert update is not None
                self.assertIs(sys.stdout, stdout)
                self.assertIs(sys.stderr, stderr)
                update("Checking [bold]literal[/bold]\x1b[31m")
                self.assertIsNotNone(progress._progress)
                raise RuntimeError("controlled failure")
        text = output.getvalue()
        self.assertIn("Checking [bold]literal[/bold]", text)
        self.assertRegex(text, r"\d+:\d\d:\d\d")
        self.assertNotIn("\x1b[31m", text)
        self.assertIsNone(progress._progress)
        self.assertIs(sys.stdout, stdout)
        self.assertIs(sys.stderr, stderr)

    def test_no_color_terminal_retains_progress_without_color_codes(self):
        with patch.dict(os.environ, {"NO_COLOR": "1", "TERM": "xterm"}, clear=False):
            output = TerminalBuffer()
            with TerminalProgress(Console(file=output, width=60)) as update:
                assert update is not None
                update("Checking sources")
            text = output.getvalue()
            self.assertIn("Checking sources", text)
            # Cursor controls are expected for live progress, SGR colors are not.
            self.assertFalse(re.search(r"\x1b\[[0-9;]*(?:3[0-7]|9[0-7])m", text), text)


if __name__ == "__main__":
    unittest.main()
