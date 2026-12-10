"""Golden outputs: the help of every command, a controlled check run and the README image.

The report is compared in every output format: JSON, terminal, compact, CI annotations and
HTML. The inspection of the demo paper that the README image shows is compared as plain
text. The expected texts live in ``tests/golden``. After an intended change of an output,
regenerate them with ``FLEDGE_UPDATE_GOLDEN=1 python -m pytest tests/cli/test_golden_outputs.py``
and review the diff; see "Golden outputs" in ``docs/development.md``.
"""

from __future__ import annotations

import asyncio
import contextlib
import importlib.util
import json
import os
import re
import subprocess
import unittest
from dataclasses import replace
from io import StringIO
from typing import cast
from unittest.mock import patch

import click
from click.testing import CliRunner
from rich.console import Console

from latexprep import __version__
from latexprep.cli import cli
from latexprep.cli._text import escape_html
from latexprep.cli.report_formats import OutputFormat, render_redacted_document
from latexprep.cli.terminal_report import print_report
from latexprep.core.findings import Finding
from latexprep.core.report import RedactedReport, StageRecord, redact_report
from latexprep.core.settings import Settings
from latexprep.workflow.job_context import JobCommand, JobRequest
from latexprep.workflow.job_runner import run_job
from tests import REPO_ROOT
from tests.support import (
    GOLDEN_DIRECTORY,
    ProjectTestCase,
    assert_matches_golden,
    controlled_backends,
    normalise_report_data,
    schema_violations,
)

HELP_WIDTH = 100
SCHEMA = REPO_ROOT / "docs" / "_static" / "report.schema.json"
DOC_SAMPLES = REPO_ROOT / "scripts" / "generate_doc_samples.py"
# The heading of a finding in the terminal summary starts with its code.
FINDING_HEADING = re.compile(r"^([A-Z]{3}[0-9]{3})  ", re.MULTILINE)
# Resource accounting depends on timing and the host, so only its keys are compared.
MEASURED_SECTIONS = frozenset({"observed", "resources"})


def command_paths(command: click.Command, prefix: tuple[str, ...] = ()) -> list[tuple[str, ...]]:
    """List the name path of ``command`` and of every command below it, depth first.

    Args:
        command: The command to start from.
        prefix: The name path of ``command`` itself.

    Returns:
        The name paths, ``prefix`` first; the subcommands of a group are visited in name
        order.
    """
    paths = [prefix]
    if isinstance(command, click.Group):
        for name, child in sorted(command.commands.items()):
            paths.extend(command_paths(child, (*prefix, name)))
    return paths


def help_golden_name(path: tuple[str, ...]) -> str:
    """Return the golden file name of the help of the command at ``path``.

    The names are joined with hyphens below ``help/``; the empty path of the top-level
    command gives ``help/fledge.txt``.
    """
    return "help/" + "-".join(path or ("fledge",)) + ".txt"


class HelpGoldenTests(unittest.TestCase):
    """The ``--help`` text of every command against its golden file."""

    def help_text(self, path: tuple[str, ...]) -> str:
        """Return the ``--help`` output of the command at ``path``, 100 columns wide, uncoloured.

        Asserts that the command exits with code 0.
        """
        environment = {"COLUMNS": str(HELP_WIDTH), "NO_COLOR": "1"}
        result = CliRunner(env=environment).invoke(
            cli, [*path, "--help"], terminal_width=HELP_WIDTH, color=False
        )
        self.assertEqual(result.exit_code, 0, result.output)
        return result.output

    def test_the_help_of_every_command_matches_its_golden_file(self) -> None:
        paths = command_paths(cli)
        self.assertGreater(len(paths), 10)
        for path in paths:
            with self.subTest(command=" ".join(path) or "fledge"):
                assert_matches_golden(self, help_golden_name(path), self.help_text(path))

    def test_no_golden_help_file_outlives_its_command(self) -> None:
        if os.environ.get("FLEDGE_UPDATE_GOLDEN") == "1":
            self.skipTest("goldens are being regenerated")
        expected = {help_golden_name(path) for path in command_paths(cli)}
        present = {
            path.relative_to(GOLDEN_DIRECTORY).as_posix()
            for path in (GOLDEN_DIRECTORY / "help").glob("*.txt")
        }
        self.assertEqual(present - expected, set(), "Delete the golden files of removed commands.")


def doc_samples():
    """Load ``scripts/generate_doc_samples.py`` as a module; the script is not part of the package.

    Returns:
        The executed ``generate_doc_samples`` module.
    """
    spec = importlib.util.spec_from_file_location("generate_doc_samples", DOC_SAMPLES)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class ReadmeImageGoldenTests(unittest.TestCase):
    """The inspection of the demo paper that the README image shows, without color.

    ``scripts/generate_doc_samples.py`` draws the image from the colored output, and CI's
    locked quality job checks it; this plain-text golden checks the same run in every unit
    job, whatever the installed Rich version.
    """

    def test_the_inspection_of_the_demo_paper_matches_its_golden_file(self) -> None:
        samples = doc_samples()
        completed = samples.inspect_demo_paper(color=False)
        self.assertEqual(completed.returncode, samples.BLOCKED_EXIT_CODE, completed.stderr)
        assert_matches_golden(self, "hero-inspect.txt", completed.stdout)
        # The demo paper has three planted problems, and the image shows each of them once.
        self.assertEqual(FINDING_HEADING.findall(completed.stdout), ["TEX005", "BIB101", "TEX001"])

    def test_the_inspection_gets_no_languagetool_account_and_a_fixed_terminal(self) -> None:
        samples = doc_samples()
        inherited = {
            "HOME": "/home/someone",
            "FLEDGE_LANGUAGETOOL_USERNAME": "someone@example.org",
            "FLEDGE_LANGUAGETOOL_API_KEY": "account-key",
            "LANGUAGETOOL_API_KEY": "account-key",
            "NO_COLOR": "1",
            "COLORTERM": "truecolor",
            "TERM": "dumb",
            "COLUMNS": "40",
        }
        colored = samples.inspection_environment(inherited, color=True)
        plain = samples.inspection_environment(inherited, color=False)
        for environment in (colored, plain):
            self.assertNotIn("someone@example.org", environment.values())
            self.assertNotIn("account-key", environment.values())
            self.assertNotIn("COLORTERM", environment)
            self.assertEqual(environment["HOME"], "/home/someone")
            self.assertEqual(environment["COLUMNS"], "88")
            self.assertEqual(environment["TERM"], "xterm-256color")
        self.assertEqual((colored.get("FORCE_COLOR"), colored.get("NO_COLOR")), ("1", None))
        self.assertEqual((plain.get("FORCE_COLOR"), plain.get("NO_COLOR")), (None, "1"))


class ReadmeImageScriptTests(ProjectTestCase):
    """``scripts/generate_doc_samples.py`` writes the image, and ``--check`` only compares.

    The inspection is replaced by a fixed colored output, so these tests start no process.
    """

    OUTPUT = "\x1b[1;31mBlocked\x1b[0m: 2 problems to fix.\n"

    def run_script(self, arguments: list[str], *, exit_code: int = 3) -> tuple[int, str]:
        """Run the script's ``main`` with the image in the temporary root.

        Args:
            arguments: The command-line arguments.
            exit_code: The exit code of the replaced inspection.

        Returns:
            The exit code of ``main`` and what it wrote to standard error.
        """
        samples = doc_samples()
        completed = subprocess.CompletedProcess([], exit_code, self.OUTPUT, "a message")
        errors = StringIO()
        with (
            patch.object(samples, "IMAGE", self.root / "hero.svg"),
            patch.object(samples, "inspect_demo_paper", return_value=completed),
            contextlib.redirect_stderr(errors),
        ):
            return samples.main(arguments), errors.getvalue()

    def test_check_reports_a_stale_image_without_writing_and_a_regeneration_fixes_it(self) -> None:
        image = self.write("hero.svg", "stale\n")
        exit_code, errors = self.run_script(["--check"])
        self.assertEqual(exit_code, 1)
        self.assertIn("run scripts/generate_doc_samples.py", errors)
        self.assertEqual(image.read_text(encoding="utf-8"), "stale\n")
        self.assertEqual(self.run_script([]), (0, ""))
        written = image.read_text(encoding="utf-8")
        self.assertIn("<svg", written)
        self.assertIn(">Blocked</text>", written)
        self.assertEqual(self.run_script(["--check"]), (0, ""))
        self.assertEqual(image.read_text(encoding="utf-8"), written)

    def test_an_inspection_that_is_not_blocked_fails_and_writes_nothing(self) -> None:
        exit_code, errors = self.run_script([], exit_code=0)
        self.assertEqual(exit_code, 1)
        self.assertIn("exited with 0, not 3", errors)
        self.assertIn("a message", errors)
        self.assertFalse((self.root / "hero.svg").exists())


class GoldenHelperTests(ProjectTestCase):
    """The comparison fails with a way forward, and regeneration rewrites the file."""

    def compare(self, actual: str) -> None:
        """Compare ``actual`` with the golden file ``nested/sample.txt`` in the temporary root."""
        with patch("tests.support.GOLDEN_DIRECTORY", self.root):
            assert_matches_golden(self, "nested/sample.txt", actual)

    def test_a_matching_file_passes_and_a_different_one_names_the_regeneration_variable(
        self,
    ) -> None:
        self.write("nested/sample.txt", "expected\n")
        with patch.dict(os.environ, {"FLEDGE_UPDATE_GOLDEN": "0"}):
            self.compare("expected\n")
            with self.assertRaises(AssertionError) as raised:
                self.compare("changed\n")
        self.assertIn("FLEDGE_UPDATE_GOLDEN=1", str(raised.exception))

    def test_a_missing_file_fails_instead_of_passing_silently(self) -> None:
        with patch.dict(os.environ, {"FLEDGE_UPDATE_GOLDEN": "0"}):
            with self.assertRaises(AssertionError) as raised:
                self.compare("anything\n")
        self.assertIn("Missing golden file", str(raised.exception))

    def test_regeneration_writes_the_file_and_creates_its_directory(self) -> None:
        with patch.dict(os.environ, {"FLEDGE_UPDATE_GOLDEN": "1"}):
            self.compare("new text\n")
        self.assertEqual((self.root / "nested" / "sample.txt").read_text(), "new text\n")


class ControlledCheckGoldenTests(ProjectTestCase):
    """One ``check`` run with controlled build and PDF backends, and what it produces."""

    def setUp(self) -> None:
        """Run ``check`` on a small cited paper with controlled backends and keep its report.

        The paper carries a TODO comment and an uncited bibliography entry, and the controlled
        PDF inspection reports one passed page count.
        """
        super().setUp()
        self.project = self.write_project(
            {
                "main.tex": (
                    "\\documentclass{article}\n\\begin{document}\n"
                    "Knuth~\\cite{knuth1984} wrote this. % TODO: check the claim\n"
                    "\\bibliographystyle{plain}\n\\bibliography{references}\n"
                    "\\end{document}\n"
                ),
                "references.bib": (
                    "@book{knuth1984, author={Donald Knuth}, title={The TeXbook},"
                    " year={1984}, publisher={Addison-Wesley}}\n"
                    "@misc{unused2020, title={Never cited}, year={2020}}\n"
                ),
            },
            "paper",
        )
        passed_inspection = Finding(
            "pdf.page_count", "The PDF has 1 page.", severity="info", status="passed"
        )
        # The parallelism defaults follow the CPU count; two CPUs keep the golden stable.
        with patch("latexprep.core.settings.usable_cpu_count", return_value=2):
            settings = Settings()
        self.report: RedactedReport = asyncio.run(
            run_job(
                JobRequest(JobCommand.CHECK, self.project, settings),
                backends=controlled_backends(inspect_pdf=[passed_inspection]),
            )
        )

    def replacements(self) -> dict[str, str]:
        """Return the placeholder of each path of this test and of the version.

        Returns:
            Each text to replace, with its placeholder.
        """
        return {
            str(self.project): "<project>",
            str(self.project.resolve()): "<project>",
            str(self.root): "<temporary>",
            __version__: "<version>",
        }

    def normalised_json(self) -> str:
        """Return the JSON report as its golden file holds it.

        Paths and the version become placeholders, and so do the measured figures in
        ``MEASURED_SECTIONS``.

        Returns:
            The normalised report, indented by one space and ending with a newline.
        """
        data = normalise_report_data(
            json.loads(self.report.to_json()), self.replacements(), measured=MEASURED_SECTIONS
        )
        return json.dumps(data, indent=1, ensure_ascii=False) + "\n"

    def terminal_text(self) -> str:
        """Return the terminal summary, 100 columns wide and without colour.

        Paths and the version are replaced, and trailing spaces are removed from each line.
        """
        output = StringIO()
        console = Console(
            file=output, width=HELP_WIDTH, color_system=None, no_color=True, highlight=False
        )
        print_report(self.report, console)
        text = output.getvalue()
        for old, new in self.replacements().items():
            text = text.replace(old, new)
        # Rich pads wrapped lines; trailing spaces are not part of what a reader sees.
        return "".join(line.rstrip() + "\n" for line in text.splitlines())

    def report_with_placeholders(self) -> RedactedReport:
        """Return a copy of the report whose measured times and resource figures are placeholders.

        They are in ``execution`` and ``stages`` only, and are replaced there by the rules of
        the JSON golden, so the renderers format the copy as they would format any report.
        The original report is left unchanged.
        """
        execution = normalise_report_data(self.report.execution, {}, measured=MEASURED_SECTIONS)
        stages = normalise_report_data(list(self.report.stages), {}, measured=MEASURED_SECTIONS)
        assert isinstance(execution, dict) and isinstance(stages, list)
        return replace(
            self.report,
            execution=execution,
            stages=cast(tuple[StageRecord, ...], tuple(stages)),
        )

    def rendered(self, output_format: OutputFormat) -> str:
        """Render the copy with placeholders as ``--output-format`` does, ending with a newline."""
        report = redact_report(self.report_with_placeholders())
        text = render_redacted_document(report, output_format)
        return text if text.endswith("\n") else text + "\n"

    def plain_text(self, output_format: OutputFormat) -> str:
        """Return the compact or CI rendering with paths and the version replaced."""
        text = self.rendered(output_format)
        for old, new in self.replacements().items():
            text = text.replace(old, new)
        return text

    def html_text(self) -> str:
        """Return the HTML rendering with paths and the version replaced, one tag per line.

        Apart from its style sheet and preformatted evidence the page is a single line, so a
        line break is added between adjacent tags to let a change show as a line diff. The
        renderer writes none there, which this asserts, so the added breaks hide nothing.
        """
        text = self.rendered(OutputFormat.HTML)
        self.assertNotIn(">\n<", text, "the renderer now breaks lines between tags")
        for old, new in self.replacements().items():
            text = text.replace(old, escape_html(new))
        return text.replace("><", ">\n<")

    def test_the_json_report_matches_its_golden_file(self) -> None:
        assert_matches_golden(self, "check-report.json", self.normalised_json())

    def test_the_terminal_summary_matches_its_golden_file(self) -> None:
        assert_matches_golden(self, "check-terminal.txt", self.terminal_text())

    def test_the_compact_report_matches_its_golden_file(self) -> None:
        assert_matches_golden(self, "check-compact.txt", self.plain_text(OutputFormat.COMPACT))

    def test_the_ci_annotations_match_their_golden_file(self) -> None:
        assert_matches_golden(self, "check-ci.txt", self.plain_text(OutputFormat.CI))

    def test_the_html_report_matches_its_golden_file(self) -> None:
        assert_matches_golden(self, "check-report.html", self.html_text())

    def test_the_report_conforms_to_the_published_schema(self) -> None:
        schema = json.loads(SCHEMA.read_text(encoding="utf-8"))
        self.assertEqual(schema_violations(json.loads(self.report.to_json()), schema), [])

    def test_the_normalised_report_hides_nothing_but_paths_versions_and_measurements(self) -> None:
        normalised = json.loads(self.normalised_json())
        original = json.loads(self.report.to_json())
        self.assertEqual(list(normalised), list(original))
        self.assertEqual(normalised["findings"], original["findings"])
        self.assertEqual(normalised["settings"], original["settings"])

    def test_the_copy_with_placeholders_keeps_no_measured_value(self) -> None:
        """Check that the copy with placeholders keeps no measured time or resource figure.

        The compact, CI and HTML goldens render a copy with placeholders in ``execution``
        and ``stages``; normalising its JSON again changes nothing, so no measured time or
        resource figure elsewhere in the report can make those goldens vary.
        """
        data = json.loads(self.report_with_placeholders().to_json())
        self.assertEqual(normalise_report_data(data, {}, measured=MEASURED_SECTIONS), data)


if __name__ == "__main__":
    unittest.main()
