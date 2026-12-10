"""What a passing run suggests next: the following command of the workflow, or the upload."""

from __future__ import annotations

import os
import shlex
import unittest
import zipfile
from io import StringIO
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, patch

from click.testing import CliRunner
from rich.console import Console

from latexprep.cli import CommandOptions, cli
from latexprep.cli.app import _next_step
from latexprep.cli.doctor_command import next_step_after_doctor
from latexprep.cli.finding_view import RenderOptions
from latexprep.cli.terminal_report import print_next_step, render_terminal
from latexprep.core.documentation_links import DOCUMENTATION_URL
from latexprep.core.report import Outcome, Report, redact_report
from latexprep.workflow import JobCommand
from tests.support import ProjectTestCase, single_file_project

# The tagline that the top-level help starts with.
TAGLINE = "Turn your LaTeX project into a submission ZIP that is proven to rebuild the same PDF."


def parse_command_line(command: str, arguments: list[str]) -> dict[str, Any]:
    """Parse ``fledge COMMAND ARGUMENTS`` as the command line would, without running it.

    Returns:
        The parsed parameters, by name.
    """
    # The top-level context carries the settings, such as -h, that every command inherits.
    context = cli.make_context("fledge", [command])
    found = cli.get_command(context, command)
    assert found is not None
    return found.make_context(command, arguments, parent=context).params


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

    def test_a_tex_input_is_suggested_as_its_folder_and_main_file(self) -> None:
        result = CliRunner().invoke(cli, ["inspect", "paper/main.tex", "--quiet"])
        self.assertIn(result.exit_code, (0, 1), result.output)
        self.assertEqual(result.stdout.splitlines()[-1], "Next: fledge check paper --main main.tex")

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

    def test_a_passing_check_repeats_the_settings_that_made_the_build_work(self) -> None:
        report = Report("check", outcome=Outcome.PASSED)
        self.assertEqual(
            self.next_step(JobCommand.CHECK, report, engine="lualatex"),
            "fledge prepare paper --engine lualatex --output paper-submission",
        )
        self.assertEqual(
            self.next_step(
                JobCommand.CHECK,
                report,
                missing_optional_tools="warn",
                ignore_checks=("TEX014",),
                suggest=True,
                quiet=True,
                html_report=Path("report.html"),
            ),
            "fledge prepare paper --missing-optional-tools warn --ignore TEX014 "
            "--output paper-submission",
        )

    def test_the_suggested_command_parses_into_the_options_that_decided_the_run(self) -> None:
        (self.root / "fledge.toml").write_text("", encoding="utf-8")
        (self.root / "submitted.pdf").write_bytes(b"%PDF-1.4\n")
        # Every option of inspect that decides its verdict, then those that check adds.
        inspection = {
            "main": "main.tex",
            "config": Path("fledge.toml"),
            "preset": ("arxiv", "academic-prose"),
            "jobs": 2,
            "job_timeout_seconds": 1200,
            "timeout_seconds": 600,
            "select_checks": ("TEX", "BIB"),
            "ignore_checks": ("TEX001",),
            "online": False,
        }
        check = inspection | {
            "engine": "lualatex",
            "bibliography_backend": "biber",
            "missing_optional_tools": "warn",
            "max_pages": 8,
            "build_jobs": 1,
            "render_jobs": 1,
            "reference_pdf": Path("submitted.pdf"),
        }
        report = Report("check", outcome=Outcome.PASSED)
        for command, decisive in ((JobCommand.INSPECT, inspection), (JobCommand.CHECK, check)):
            with self.subTest(command=command):
                step = self.next_step(command, report, **decisive)
                assert step is not None
                program, following, *arguments = shlex.split(step)
                parsed = parse_command_line(following, arguments)
                self.assertEqual(program, "fledge")
                self.assertEqual(parsed["source"], Path("paper"))
                self.assertEqual({name: parsed[name] for name in decisive}, decisive)

    def test_settings_given_as_switches_are_written_back_in_their_on_and_off_forms(self) -> None:
        options = CommandOptions(
            command=JobCommand.PREPARE,
            source=Path("paper"),
            layout="flat",
            apply_formatting=False,
            normalize_doi=True,
            cleanup=False,
        )
        words = options.setting_options()
        self.assertEqual(
            words, ["--layout", "flat", "--no-format", "--normalize-doi", "--no-cleanup"]
        )
        parsed = parse_command_line("prepare", ["paper", *words])
        self.assertEqual(
            {name: parsed[name] for name in options.setting_overrides()},
            options.setting_overrides(),
        )

    def test_a_zip_input_suggests_a_folder_named_without_the_extension(self) -> None:
        with zipfile.ZipFile(self.root / "paper.zip", "w") as archive:
            archive.write(self.root / "paper" / "main.tex", "main.tex")
        self.assertEqual(
            _next_step(
                CommandOptions(command=JobCommand.CHECK, source=Path("paper.zip")),
                redact_report(Report("check", outcome=Outcome.PASSED)),
            ),
            "fledge prepare paper.zip --output paper-submission",
        )

    def test_a_passing_preparation_suggests_uploading_the_zip_it_wrote(self) -> None:
        archive = self.root / "paper-submission" / "submission.zip"
        written = Report(
            "prepare",
            outcome=Outcome.PASSED_WITH_ADVISORIES,
            artifacts={"archive": str(archive), "pdf": str(archive.with_name("manuscript.pdf"))},
        )
        # The ZIP is named as the Artifacts list above the step names it.
        self.assertEqual(
            self.next_step(JobCommand.PREPARE, written),
            f"upload {shlex.quote(str(archive))} to your venue",
        )
        main = self.root / "out" / "main" / "submission.zip"
        supplement = self.root / "out folder" / "supplement" / "submission.zip"
        several = Report(
            "prepare",
            outcome=Outcome.PASSED,
            artifacts={"main.archive": str(main), "supplement.archive": str(supplement)},
        )
        self.assertEqual(
            self.next_step(JobCommand.PREPARE, several),
            f"upload {shlex.quote(str(main))} and {shlex.quote(str(supplement))} to your venue",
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

    def test_a_long_step_stays_on_one_line_for_copying(self) -> None:
        step = "fledge prepare paper --engine lualatex --missing-optional-tools warn " + (
            "--output a-rather-long-folder-name-for-the-submission"
        )
        output = StringIO()
        print_next_step(f"{step}\nfledge rm", Console(file=output, width=40))
        self.assertEqual(output.getvalue(), f"Next: {step}\\nfledge rm\n")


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

    def test_a_home_folder_is_written_as_the_tool_list_writes_it(self) -> None:
        home = Path("/home/ada")
        with patch.object(Path, "home", return_value=home):
            self.assertEqual(next_step_after_doctor(home), "fledge inspect ~")
            self.assertEqual(
                next_step_after_doctor(home / "my papers" / "x"),
                "fledge inspect ~/'my papers/x'",
            )
            self.assertEqual(
                next_step_after_doctor(Path("/srv/paper")), "fledge inspect /srv/paper"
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
