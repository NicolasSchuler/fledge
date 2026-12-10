"""What a passing run suggests next: the following command of the workflow, or the upload."""

from __future__ import annotations

import os
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, patch

from click.testing import CliRunner

from latexprep.cli import CommandOptions, cli
from latexprep.cli.app import _next_step
from latexprep.cli.finding_view import RenderOptions
from latexprep.cli.terminal_report import render_terminal
from latexprep.core.documentation_links import DOCUMENTATION_URL
from latexprep.core.report import Outcome, Report, redact_report
from latexprep.workflow import JobCommand
from tests.support import ProjectTestCase, single_file_project

# The tagline that the top-level help starts with.
TAGLINE = "Turn your LaTeX project into a submission ZIP that is proven to rebuild the same PDF."


class NextStepTests(ProjectTestCase):
    """The ``Next:`` line that ends the terminal report of a run that passed."""

    def setUp(self) -> None:
        """Write a paper that inspection passes, and work from the folder that holds it."""
        super().setUp()
        single_file_project(self.root / "paper")
        previous = Path.cwd()
        os.chdir(self.root)
        self.addCleanup(os.chdir, previous)

    def next_step(self, command: JobCommand, report: Report, **options: Any) -> str | None:
        """Return the step that ``command`` on ``paper`` suggests after ``report``."""
        return _next_step(
            CommandOptions(command=command, source=Path("paper"), **options),
            redact_report(report),
        )

    def test_a_passing_inspection_ends_with_the_check_of_the_same_paper(self) -> None:
        for arguments, expected in (
            ((), "Next: fledge check paper"),
            (
                ("--main", "main.tex", "--preset", "arxiv", "--preset", "academic-prose"),
                "Next: fledge check paper --main main.tex --preset arxiv --preset academic-prose",
            ),
        ):
            with self.subTest(arguments=arguments):
                result = CliRunner().invoke(cli, ["inspect", "paper", "--quiet", *arguments])
                self.assertIn(result.exit_code, (0, 1), result.output)
                self.assertEqual(result.stdout.splitlines()[-1], expected)

    def test_scripted_formats_do_not_suggest_a_next_step(self) -> None:
        for output_format in ("compact", "ci", "json"):
            with self.subTest(output_format=output_format):
                result = CliRunner().invoke(
                    cli, ["inspect", "paper", "--quiet", "--output-format", output_format]
                )
                self.assertIn(result.exit_code, (0, 1), result.output)
                self.assertNotIn("fledge check", result.stdout)

    def test_a_passing_check_suggests_preparing_into_a_folder_beside_the_paper(self) -> None:
        report = Report("check", outcome=Outcome.PASSED)
        self.assertEqual(
            self.next_step(JobCommand.CHECK, report),
            "fledge prepare paper --output paper-submission",
        )
        self.assertEqual(
            self.next_step(
                JobCommand.CHECK,
                report,
                config=Path("my settings.toml"),
                preset=("arxiv",),
            ),
            "fledge prepare paper --config 'my settings.toml' --preset arxiv "
            "--output paper-submission",
        )
        self.assertEqual(
            self.next_step(JobCommand.INSPECT, report, isolated=True),
            "fledge check paper --isolated",
        )

    def test_a_passing_preparation_suggests_uploading_the_zip_it_wrote(self) -> None:
        archive = self.root / "paper-submission" / "submission.zip"
        written = Report(
            "prepare",
            outcome=Outcome.PASSED_WITH_ADVISORIES,
            artifacts={"archive": str(archive), "pdf": str(archive.with_name("manuscript.pdf"))},
        )
        self.assertEqual(
            self.next_step(JobCommand.PREPARE, written),
            "upload paper-submission/submission.zip to your venue",
        )
        several = Report(
            "prepare",
            outcome=Outcome.PASSED,
            artifacts={
                "main.archive": str(self.root / "out" / "main" / "submission.zip"),
                "supplement.archive": str(self.root / "out" / "supplement" / "submission.zip"),
            },
        )
        self.assertEqual(
            self.next_step(JobCommand.PREPARE, several),
            "upload out/main/submission.zip and out/supplement/submission.zip to your venue",
        )

    def test_no_step_follows_a_run_that_did_not_pass_or_has_no_successor(self) -> None:
        for command, report in (
            (JobCommand.INSPECT, Report("inspect", outcome=Outcome.BLOCKED)),
            (JobCommand.CHECK, Report("check", outcome=Outcome.ERROR)),
            (JobCommand.PREPARE, Report("prepare", outcome=Outcome.PLANNED)),
            (JobCommand.PREPARE, Report("prepare", outcome=Outcome.PASSED)),
            (JobCommand.BIBLIOGRAPHY, Report("bib", outcome=Outcome.PASSED)),
        ):
            with self.subTest(command=command, outcome=report.outcome):
                self.assertIsNone(self.next_step(command, report))

    def test_the_terminal_report_prints_the_step_only_after_a_pass(self) -> None:
        options = RenderOptions(next_step="fledge check paper")
        passed = render_terminal(Report("inspect", outcome=Outcome.PASSED), options=options)
        verdict, step = passed.splitlines()[-2:]
        self.assertTrue(verdict.startswith("Passed: "), passed)
        self.assertEqual(step, "Next: fledge check paper")
        blocked = render_terminal(Report("inspect", outcome=Outcome.BLOCKED), options=options)
        self.assertNotIn("Next: fledge check paper", blocked)


class DoctorNextStepTests(ProjectTestCase):
    """The step that follows the tool list of a setup check that passed."""

    def setUp(self) -> None:
        """Work from an empty temporary folder, which a run may name as its INPUT."""
        super().setUp()
        previous = Path.cwd()
        os.chdir(self.root)
        self.addCleanup(os.chdir, previous)

    def doctor(self, outcome: Outcome, *arguments: str) -> str:
        """Run ``fledge doctor`` with a report of ``outcome`` and return its standard output."""
        report = Report("doctor", outcome=outcome, tools={"latexmk": {"installed": True}})
        with patch("latexprep.cli.doctor_command.run_doctor", new=AsyncMock(return_value=report)):
            result = CliRunner().invoke(cli, ["doctor", "--quiet", *arguments])
        return result.stdout

    def test_a_passing_setup_check_ends_with_inspecting_a_paper(self) -> None:
        output = self.doctor(Outcome.PASSED)
        self.assertLess(output.index("Tools"), output.index("Next:"))
        self.assertEqual(
            output.splitlines()[-1],
            "Next: fledge inspect PATH, where PATH is your paper's folder or ZIP",
        )
        self.assertEqual(
            self.doctor(Outcome.PASSED, ".").splitlines()[-1], "Next: fledge inspect ."
        )

    def test_a_failed_setup_check_and_json_suggest_nothing(self) -> None:
        self.assertNotIn("Next:", self.doctor(Outcome.ERROR))
        self.assertNotIn("Next:", self.doctor(Outcome.PASSED, "--json"))


class WorkflowHelpTests(unittest.TestCase):
    """The top-level help starts with the tagline and ends with the workflow and the docs."""

    def test_the_top_level_help_names_the_workflow_and_the_documentation(self) -> None:
        result = CliRunner().invoke(cli, ["--help"], terminal_width=100)
        self.assertEqual(result.exit_code, 0, result.output)
        description = result.output.split("\n\n")[1].strip()
        self.assertEqual(description, TAGLINE)
        workflow = result.output.split("Typical workflow:\n")[1]
        commands = [
            line.split()[1] for line in workflow.splitlines() if line.startswith("  fledge")
        ]
        self.assertEqual(commands, ["inspect", "check", "prepare"])
        self.assertEqual(
            result.output.splitlines()[-1].strip(), f"Documentation: {DOCUMENTATION_URL}"
        )


if __name__ == "__main__":
    unittest.main()
