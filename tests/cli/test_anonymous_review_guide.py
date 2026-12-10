"""The anonymous-review guide, followed as written, on a copy of the example paper.

docs/venue-anonymous-review.md has the reader run ``fledge init --preset anonymous-review``,
list the authors in the ``identity_terms`` and ``image_identity_terms`` placeholders of the
written fledge.toml, and then check the paper. The settings file then holds the terms
itself, so the source identity scan (PRV001) must judge the paper and leave out the file
that configures it, unless the package ships that file. ``inspect`` runs the same scan as
``check`` and needs no TeX.
"""

from __future__ import annotations

import json
import shutil
import unittest
from pathlib import Path
from typing import Any

from click.testing import CliRunner

from latexprep.cli import cli
from tests.live_support import NESTED_PAPER, blocking_summary
from tests.support import ProjectTestCase, list_identity_terms

AUTHOR = "Example Author"
# The line of the example's main.tex that names the author.
AUTHOR_LINE = 4
# Exit codes of a run that passed, with or without advisories (docs/reports.md).
PASSING_EXIT_CODES = frozenset({0, 1})
BLOCKED_EXIT_CODE = 3


class AnonymousReviewGuideTests(ProjectTestCase):
    """``fledge init --preset anonymous-review``, the guide's edit, then ``fledge inspect``."""

    def setUp(self) -> None:
        """Copy the example paper, write the preset's fledge.toml and list the author in it."""
        super().setUp()
        self.paper = Path(shutil.copytree(NESTED_PAPER, self.root / "paper"))
        self.main = self.paper / "main.tex"
        self.assertEqual(
            self.main.read_text(encoding="utf-8").splitlines()[AUTHOR_LINE - 1],
            rf"\author{{{AUTHOR}}}",
        )
        self.runner = CliRunner()
        written = self.runner.invoke(cli, ["init", str(self.paper), "--preset", "anonymous-review"])
        self.assertEqual(written.exit_code, 0, written.output)
        self.settings = self.paper / "fledge.toml"
        list_identity_terms(self.settings, AUTHOR)

    def anonymise(self) -> None:
        """Replace the author's name in main.tex, as the guide's reader does."""
        text = self.main.read_text(encoding="utf-8")
        self.main.write_text(text.replace(AUTHOR, "Anonymous"), encoding="utf-8")

    def identity_scan(self, *arguments: str) -> tuple[int, dict[str, Any], dict[str, Any]]:
        """Run ``fledge inspect paper ARGUMENTS`` and return its exit code, report and PRV001.

        Args:
            *arguments: Further arguments of ``fledge inspect``.

        Returns:
            The exit code, the JSON report and its one PRV001 finding.
        """
        result = self.runner.invoke(
            cli, ["inspect", str(self.paper), *arguments, "--output-format", "json", "--quiet"]
        )
        try:
            report = json.loads(result.stdout)
        except json.JSONDecodeError:
            self.fail(f"No JSON report (exit code {result.exit_code}): {result.output}")
        found = [item for item in report["findings"] if item["code"] == "PRV001"]
        self.assertEqual(len(found), 1, blocking_summary(report))
        return result.exit_code, report, found[0]

    def test_the_anonymised_paper_passes_although_its_settings_file_lists_the_author(self):
        self.anonymise()
        exit_code, report, finding = self.identity_scan()
        self.assertIn(exit_code, PASSING_EXIT_CODES, blocking_summary(report))
        self.assertEqual(finding["status"], "passed", finding)
        self.assertEqual(finding["details"]["matches"], [])
        self.assertIn(
            "not searched for in the settings file that lists them (fledge.toml)",
            finding["details"]["scope"],
        )

    def test_a_paper_that_still_names_its_author_is_blocked_at_that_line_only(self):
        exit_code, report, finding = self.identity_scan()
        self.assertEqual(exit_code, BLOCKED_EXIT_CODE, blocking_summary(report))
        self.assertEqual(finding["status"], "failed", finding)
        located = {(match["path"], match.get("line")) for match in finding["details"]["matches"]}
        self.assertEqual(located, {("main.tex", AUTHOR_LINE)})

    def test_a_settings_file_that_the_package_ships_is_searched(self):
        self.anonymise()
        with self.settings.open("a", encoding="utf-8") as stream:
            stream.write('\n[package]\ninclude = ["fledge.toml"]\n')
        exit_code, report, finding = self.identity_scan()
        self.assertEqual(exit_code, BLOCKED_EXIT_CODE, blocking_summary(report))
        self.assertEqual(
            {match["path"] for match in finding["details"]["matches"]}, {"fledge.toml"}
        )
        self.assertNotIn("settings file", finding["details"]["scope"])

    def test_a_settings_file_named_by_config_is_left_out_as_well(self):
        self.anonymise()
        review = self.settings.rename(self.paper / "review.toml")
        exit_code, report, finding = self.identity_scan("--config", str(review))
        self.assertIn(exit_code, PASSING_EXIT_CODES, blocking_summary(report))
        self.assertEqual(finding["status"], "passed", finding)
        self.assertIn("(review.toml)", finding["details"]["scope"])


if __name__ == "__main__":
    unittest.main()
