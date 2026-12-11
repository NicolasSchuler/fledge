"""Submission metadata comparisons at the terminal and JSON boundaries."""

import json

from click.testing import CliRunner, Result

from latexprep.cli.submission_text_command import submission_text_command
from tests.support import ProjectTestCase


class PortalComparisonTests(ProjectTestCase):
    """Check that invalid or uncertain fields cannot produce a positive match."""

    def compare(self, raw: str, *options: str, authors: str = r"Ada \and Grace") -> Result:
        """Compare a small article with the supplied portal file."""
        self.write(
            "main.tex",
            "\\documentclass{article}\n\\title{A Study}\n"
            f"\\author{{{authors}}}\n\\keywords{{logic, proof}}\n"
            "\\begin{document}Text\\end{document}",
        )
        portal = self.write("portal.json", raw)
        return CliRunner().invoke(
            submission_text_command,
            [str(self.root), "--isolated", "--compare-metadata", str(portal), *options],
        )

    def test_invalid_files_report_a_machine_readable_error(self) -> None:
        for raw, expected in (("[]", "must be an object"), ("{", "Could not read")):
            with self.subTest(raw=raw):
                result = self.compare(raw, "--json")
                self.assertNotEqual(result.exit_code, 0)
                data = json.loads(result.stdout)
                self.assertIn(expected, data["error"])
                self.assertNotIn("metadata_comparison", data)

    def test_wrong_types_and_missing_abstract_are_independent_mismatches(self) -> None:
        portal = {"title": 3, "authors": ["Ada", 5], "keywords": [True], "abstract": "Text"}
        result = self.compare(json.dumps(portal), "--json")
        self.assertEqual(result.exit_code, 3, result.output)
        comparison = json.loads(result.stdout)["metadata_comparison"]
        self.assertFalse(comparison["matched"])
        reasons = {item["field"]: item["reason"] for item in comparison["mismatches"]}
        self.assertEqual(set(reasons), set(portal))
        for field in ("title", "authors", "keywords"):
            self.assertIn("must be", reasons[field])
        self.assertIn("cannot be confirmed", reasons["abstract"])

    def test_unresolved_author_blocks_a_match_even_when_literal_names_agree(self) -> None:
        result = self.compare('{"authors":"Ada"}', "--json", authors=r"Ada \and \otherauthor")
        self.assertEqual(result.exit_code, 3, result.output)
        (mismatch,) = json.loads(result.stdout)["metadata_comparison"]["mismatches"]
        self.assertEqual((mismatch["field"], mismatch["manuscript"]), ("authors", "Ada"))
        self.assertIn("unresolved macros", mismatch["reason"])

    def test_terminal_comparison_normalizes_lists_and_shows_both_sides(self) -> None:
        good = self.compare('{"authors":"ada, Grace", "keywords":["Logic"," proof "]}')
        self.assertEqual(good.exit_code, 0, good.output)
        self.assertIn("all checked fields match", good.output)
        bad = self.compare('{"title":"Another Study"}')
        self.assertEqual(bad.exit_code, 3, bad.output)
        for text in ("1 mismatch", "A Study", "Another Study"):
            self.assertIn(text, bad.output)

    def test_single_field_mode_rejects_a_comparison(self) -> None:
        result = self.compare("{}", "--field", "title")
        self.assertEqual(result.exit_code, 2)
        self.assertIn("Do not combine", result.output)
