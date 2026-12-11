"""Camera-ready checks distinguish active text from literal examples and conditional code."""

from latexprep.checks.manuscript.structure_checks import check_manuscript_structure
from latexprep.core.findings import Finding
from latexprep.core.options.manuscript_check_options import ManuscriptCheckOptions
from tests.support import ProjectTestCase

_URL = r"\url{https://anonymous.4open.science/r/example}"


class CameraReadyTests(ProjectTestCase):
    """Check active source locations and uncertainty through the manuscript policies."""

    def findings(self, body: str) -> dict[str, Finding]:
        """Run the four checks on a one-root article."""
        self.write(
            "main.tex",
            "\\documentclass{article}\n\\begin{document}\n" + body + "\n\\end{document}\n",
        )
        options = ManuscriptCheckOptions(
            check_template_boilerplate=True,
            check_revision_colors=True,
            required_commands=("keywords",),
            max_floats=1,
        )
        return {
            f.code: f for f in check_manuscript_structure(self.root, "main.tex", options) if f.code
        }

    def test_examples_are_not_anonymous_repository_links(self) -> None:
        for body in (
            "% " + _URL,
            r"\verb|" + _URL + "|",
            "\\begin{verbatim}\n" + _URL + "\n\\end{verbatim}",
            "\\begin{lstlisting}\n" + _URL + "\n\\end{lstlisting}",
            r"\newcommand{\hidden}{" + _URL + "}",
            r"\iffalse " + _URL + r"\fi",
            r"% \href{https://anonymous.4open.science}{Code}",
        ):
            with self.subTest(body=body):
                result = self.findings(body)["MAN020"]
                self.assertEqual(result.status, "passed", result.details)
                self.assertEqual(result.details["matches"], [])

    def test_active_urls_keep_physical_locations_across_repeated_inputs(self) -> None:
        self.write("part.tex", "% " + _URL + "\n" + _URL + "\n")
        result = self.findings(
            "\\input{part}\n\\nolinkurl{https://anonymous.4open.science}\n"
            "\\input{part}\n\\href{https://anonymous.4open.science}{Code}\n" + _URL + " " + _URL
        )["MAN020"]
        self.assertEqual(result.status, "failed")
        hits = result.details["matches"]
        self.assertIsInstance(hits, list)
        self.assertCountEqual(
            [(hit["path"], hit["line"]) for hit in hits],
            [("part.tex", 2), ("main.tex", 4), ("main.tex", 6), ("main.tex", 7)],
        )

    def test_delimited_nested_escaped_and_commented_urls_are_detected(self) -> None:
        for body in (
            r"\url|https://anonymous.4open.science/r/demo|",
            r"\nolinkurl+https://anonymous.4open.science/r/demo+",
            r"\url{https://anonymous.4open.science/r/{id}}",
            r"\url{https://anonymous.4open.science/r/a\{b\}}",
            "\\url%\n{https://anonymous.4open.science/r/demo}",
        ):
            with self.subTest(body=body):
                result = self.findings(body)["MAN020"]
                self.assertEqual(result.status, "failed", result.details)
                matches = result.details["matches"]
                self.assertIsInstance(matches, list)
                assert isinstance(matches, list)
                self.assertEqual(len(matches), 1)

    def test_conditional_only_commands_and_floats_are_inconclusive(self) -> None:
        results = self.findings(
            "\\newcommand{\\hidden}{\\keywords{example} Lorem ipsum}\n"
            "\\iffalse \\keywords{ignored} \\begin{figure}\\end{figure}\\fi\n"
            "\\ifdraft \\keywords{draft} \\begin{table}\\end{table}\\fi\n"
            "\\begin{center}Text\\end{center}"
        )
        self.assertEqual(results["MAN020"].status, "passed")
        self.assertEqual(results["MAN022"].status, "inconclusive")
        self.assertEqual(results["MAN022"].details["missing"], [])
        self.assertEqual(results["MAN024"].status, "inconclusive")
        self.assertEqual(results["MAN024"].details["conditional_floats"], 1)
        self.assertEqual(results["MAN024"].details["floats"], 0)
