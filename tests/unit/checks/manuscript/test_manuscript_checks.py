"""Manuscript policies: packages, layout, abstracts, headings, metadata, floats, uncertainty."""

from __future__ import annotations

import time
import unittest
from dataclasses import FrozenInstanceError, replace
from typing import Any
from unittest.mock import patch

from latexprep.checks.manuscript.structure_checks import check_manuscript_structure
from latexprep.core.errors import PreparationError
from latexprep.core.findings import Finding
from latexprep.core.options.manuscript_check_options import ManuscriptCheckOptions
from latexprep.tex.analysed_source import AnalysedSource
from latexprep.tex.literal_metadata import read_literal_metadata
from tests.support import ProjectTestCase, slow

# A growth test compares the processor time of a count and of four times that count: a
# linear scan takes about four times as long, one that copies the rest of the text per
# command about sixteen times as long. The limit between them leaves room for the noise
# of short measurements, which coverage tracing in CI makes worse.
# Four times the count, with its tail, stays below the 8 MiB limit on one source file.
LAYOUT_GROWTH_COMMANDS = 4_000
LAYOUT_TAIL_WORDS_PER_COMMAND = 80
GROWTH_INPUT_FACTOR = 4
MAX_GROWTH_FACTOR = 8.0
# Measurements below this are clock noise, so a fast scan is not judged on them.
MIN_MEASURED_SECONDS = 0.15


class ManuscriptDetailTests(ProjectTestCase):
    """:func:`check_manuscript_structure` and :func:`read_literal_metadata` on source fixtures."""

    def results(self, body: str, options: ManuscriptCheckOptions) -> list[Finding]:
        """Write ``main.tex`` as an ``article`` with ``body`` and check its policies.

        Args:
            body: The source after the line that loads the ``article`` class.
            options: The policies to check.

        Returns:
            Every finding of the check.
        """
        self.write("main.tex", "\\documentclass{article}\n" + body)
        return check_manuscript_structure(self.root, "main.tex", options)

    def result(self, body: str, options: ManuscriptCheckOptions, suffix: str) -> Finding:
        """Return the finding of the policy ``manuscript.<suffix>`` for ``body``.

        Args:
            body: The source after the class line, as for :meth:`results`.
            options: The policies to check.
            suffix: The rule name after ``manuscript.``.

        Returns:
            The first finding of that rule.
        """
        return next(
            finding
            for finding in self.results(body, options)
            if finding.rule == "manuscript." + suffix
        )

    def policy(
        self,
        suffix: str,
        code: str,
        options: ManuscriptCheckOptions,
        valid: str,
        violating: str,
        *,
        advisory: bool = False,
        reads_both_branches: bool = False,
    ) -> None:
        """Assert that a policy passes, fails and turns inconclusive as it should.

        ``valid`` must pass as an info finding. ``violating`` must fail with ``code`` and
        list its matches, and inside a conditional it must be inconclusive and record the
        uncertainty, unless the policy reads text in either branch, as a scan of typed
        text or of ORCID checksums does: then it still fails.

        Args:
            suffix: The rule name after ``manuscript.``.
            code: The code the failing finding must have.
            options: The policies to check.
            valid: A body that satisfies the policy.
            violating: A body that violates it.
            advisory: Whether the failure is a heuristic warning instead of a derived error.
            reads_both_branches: Whether a violation inside a conditional still fails.
        """
        good = self.result(valid, options, suffix)
        self.assertEqual(good.status, "passed", good.details)
        self.assertEqual(good.severity, "info")
        bad = self.result(violating, options, suffix)
        self.assertEqual(bad.status, "failed", bad.details)
        self.assertEqual(bad.code, code)
        self.assertEqual(bad.severity, "warning" if advisory else "error")
        self.assertEqual(bad.evidence_kind, "heuristic" if advisory else "derived")
        self.assertTrue(bad.details["matches"])
        uncertain = self.result("\\iftrue\n" + violating + "\n\\fi", options, suffix)
        if reads_both_branches:
            self.assertEqual(uncertain.status, "failed", uncertain.details)
            return
        self.assertEqual(uncertain.status, "inconclusive", uncertain.details)
        self.assertTrue(uncertain.details["uncertainty"])

    def test_package_allowlist(self) -> None:
        self.policy(
            "package_allowlist",
            "MAN001",
            ManuscriptCheckOptions(allowed_packages=("graphicx",)),
            r"\usepackage{graphicx}",
            r"\usepackage{unknownstyle}",
        )
        empty = self.result(
            r"\usepackage{graphicx}",
            ManuscriptCheckOptions(allowed_packages=()),
            "package_allowlist",
        )
        self.assertEqual(empty.status, "failed")
        self.write("local.sty", "\\RequirePackage{graphicx}\n")
        inventory = self.result(
            r"\usepackage[option]{local}",
            ManuscriptCheckOptions(inventory_packages=True),
            "package_inventory",
        )
        declarations = inventory.details["declarations"]
        assert isinstance(declarations, list)
        self.assertEqual(len(declarations), 2)
        self.assertIn("transitive system", str(inventory.details["scope"]))

    def test_layout_manipulation(self) -> None:
        self.policy(
            "layout_manipulation",
            "MAN002",
            ManuscriptCheckOptions(check_layout_manipulation=True),
            "Regular prose.\n% \\vspace{-1cm}\n\\verb|\\newpage|",
            r"\vspace{-1cm}\newpage\setlength{\textwidth}{1in}",
            advisory=True,
        )
        positive = self.result(
            r"\vspace{1cm}",
            ManuscriptCheckOptions(check_layout_manipulation=True),
            "layout_manipulation",
        )
        self.assertEqual(positive.status, "passed")
        forced = self.result(
            r"\begin{figure}[!ht]Image.\end{figure}",
            ManuscriptCheckOptions(check_layout_manipulation=True),
            "layout_manipulation",
        )
        self.assertEqual(forced.status, "failed")

    def test_page_limit_squeezing_is_a_layout_override(self) -> None:
        options = ManuscriptCheckOptions(check_layout_manipulation=True)
        squeezes = (
            r"\usepackage[margin=1.5cm]{geometry}",
            r"\usepackage[a4paper, left=2cm]{geometry}",
            r"\usepackage{fullpage}",
            r"\usepackage[subtle]{savetrees}",
            r"\usepackage[font=scriptsize]{caption}",
            r"\usepackage[skip=0pt]{caption}",
            r"\usepackage[compact]{titlesec}",
            r"\captionsetup[figure]{belowskip=-4pt}",
            r"\captionsetup{font={footnotesize,it}}",
            r"\titlespacing*{\section}{0pt}{2pt}{1pt}",
            r"\setlength{\abovedisplayskip}{0pt}",
            r"\setlength\belowdisplayskip{-2pt plus 1pt}",
            r"\setlength\textwidth{5in}",
            r"\addtolength \textheight{2cm}",
            r"\addtolength{\abovedisplayshortskip}{-3pt}",
            r"\belowdisplayskip=0pt",
            r"\abovedisplayskip\z@",
            r"\renewcommand{\topfraction}{0.99}",
            r"\renewcommand\textfraction{0.01}",
            r"\def\floatpagefraction{.95}",
        )
        for source in squeezes:
            with self.subTest(source=source):
                result = self.result(source + "\nText.", options, "layout_manipulation")
                self.assertEqual(result.status, "failed", result.details)
                self.assertEqual(result.line, 2)
                self.assertEqual(result.severity, "warning")
        ordinary = (
            r"\usepackage[a4paper]{geometry}\usepackage[font=small,skip=10pt]{caption}"
            r"\usepackage[explicit]{titlesec}\captionsetup{skip=6pt}"
            r"\setlength{\abovedisplayskip}{6pt}\abovedisplayskip=3pt"
            r"\renewcommand{\figurename}{Fig.}\newcommand{\topfractionnote}{x}"
            "\n% \\usepackage{fullpage}\nText."
        )
        clean = self.result(ordinary, options, "layout_manipulation")
        self.assertEqual(clean.status, "passed", clean.details)

    def test_a_length_used_as_a_box_size_is_not_an_override(self) -> None:
        options = ManuscriptCheckOptions(check_layout_manipulation=True)
        for source in (
            r"\vbox to\textheight{\vfil Text.}",
            r"\hbox to \textwidth {\hfil Text.}",
        ):
            with self.subTest(source=source):
                # The box primitives are not interpreted, so the policy is inconclusive.
                result = self.result(source, options, "layout_manipulation")
                self.assertEqual(result.details["matches"], [])
                self.assertNotEqual(result.status, "failed")

    def layout_seconds(self, count: int) -> float:
        r"""Return the processor time of ``MAN002`` over ``count`` spacing commands and a long tail.

        The prose after the commands grows with their number, so reading the rest of the
        document for each command would grow with the square of ``count``.

        Args:
            count: How many unbraced spacing and length commands precede the prose.

        Returns:
            The least processor time of three checks, in seconds; the document is analysed
            once beforehand and not timed.
        """
        body = "\\vskip 1pt\\textwidth " * count + "word " * (LAYOUT_TAIL_WORDS_PER_COMMAND * count)
        self.write("main.tex", "\\documentclass{article}\n" + body)
        analysed = AnalysedSource(self.root, "main.tex")
        self.assertTrue(analysed.expanded.commands)
        options = ManuscriptCheckOptions(check_layout_manipulation=True)
        best = float("inf")
        for _ in range(3):
            started = time.process_time()
            check_manuscript_structure(self.root, "main.tex", options, analysed=analysed)
            best = min(best, time.process_time() - started)
        return best

    @slow
    def test_layout_values_are_read_in_linear_time_before_a_long_document(self) -> None:
        small = self.layout_seconds(LAYOUT_GROWTH_COMMANDS)
        large = self.layout_seconds(GROWTH_INPUT_FACTOR * LAYOUT_GROWTH_COMMANDS)
        self.assertLess(large, MAX_GROWTH_FACTOR * max(small, MIN_MEASURED_SECONDS))

    def test_layout_values_are_read_in_linear_time(self) -> None:
        options = ManuscriptCheckOptions(check_layout_manipulation=True)
        size = 60_000
        for source in (
            "\\captionsetup{skip=" + " " * size + "-}",
            "\\captionsetup{font={" + "small," * (size // 6) + "}}",
            "\\setlength{\\abovedisplayskip}{" + "1" * size + "}",
            "\\usepackage[" + "a," * (size // 2) + "]{geometry}",
        ):
            with self.subTest(source=source[:24]):
                started = time.perf_counter()
                self.result(source, options, "layout_manipulation")
                self.assertLess(time.perf_counter() - started, 2.0)

    def test_abstract_citations(self) -> None:
        self.policy(
            "abstract_citations",
            "MAN003",
            ManuscriptCheckOptions(forbid_abstract_citations=True),
            r"\begin{abstract}Findings.\end{abstract}",
            r"\begin{abstract}Findings \cite{key}.\end{abstract}",
        )
        nested = self.result(
            r"\abstract{Findings \citep[see][p. 1]{key}.}",
            ManuscriptCheckOptions(forbid_abstract_citations=True),
            "abstract_citations",
        )
        self.assertEqual(nested.status, "failed")

    def test_every_citation_command_spelling_counts_as_an_abstract_citation(self) -> None:
        for command in ("citealp", "Textcite", "Parencite", "fullcite", "parencites"):
            with self.subTest(command=command):
                result = self.result(
                    "\\abstract{Findings \\" + command + "{key}.}",
                    ManuscriptCheckOptions(forbid_abstract_citations=True),
                    "abstract_citations",
                )
                self.assertEqual(result.status, "failed")

    def test_abstract_abbreviations(self) -> None:
        self.policy(
            "abstract_abbreviations",
            "MAN004",
            ManuscriptCheckOptions(abstract_abbreviation_policy="define"),
            r"\abstract{A central processing unit (CPU) runs the code. CPU usage falls.}",
            r"\abstract{CPU usage falls.}",
            advisory=True,
        )
        forbidden = self.result(
            r"\abstract{A central processing unit (CPU) runs the code.}",
            ManuscriptCheckOptions(abstract_abbreviation_policy="forbid"),
            "abstract_abbreviations",
        )
        self.assertEqual(forbidden.status, "failed")
        exempt = self.result(
            r"\abstract{CPU usage falls.}",
            ManuscriptCheckOptions(
                abstract_abbreviation_policy="forbid", abstract_abbreviation_exceptions=("CPU",)
            ),
            "abstract_abbreviations",
        )
        self.assertEqual(exempt.status, "passed")

    def test_heading_depth(self) -> None:
        self.policy(
            "heading_depth",
            "MAN005",
            ManuscriptCheckOptions(max_heading_depth=1),
            r"\section{Results}Findings.",
            r"\subsection{Results}Findings.",
        )

    def test_empty_sections(self) -> None:
        self.policy(
            "empty_sections",
            "MAN006",
            ManuscriptCheckOptions(check_empty_sections=True),
            r"\section{Results}\subsection{Details}Findings.",
            r"\section{Results}\label{sec:results}\section{Discussion}Findings.",
            advisory=True,
        )
        included = ManuscriptCheckOptions(check_empty_sections=True)
        self.write("body.tex", "Findings.")
        result = self.result(r"\section{Results}\input{body}", included, "empty_sections")
        self.assertEqual(result.status, "passed")

    def test_hardcoded_references(self) -> None:
        self.policy(
            "hardcoded_references",
            "MAN007",
            ManuscriptCheckOptions(check_hardcoded_references=True),
            r"Figure~\ref{fig:x}. \verb|Table 2| \url{Figure 3}",
            "Figure 2 and Table 4 provide details.",
            advisory=True,
            reads_both_branches=True,
        )

    def test_required_metadata(self) -> None:
        required = ("title", "author", "affiliation", "email", "corresponding_author")
        self.policy(
            "required_metadata",
            "MAN008",
            ManuscriptCheckOptions(required_metadata=required),
            r"\title{Study}\author{Jane Doe}\affiliation{Example University}"
            r"\email{jane@example.org}\correspondingauthor{Jane Doe}",
            r"\title{Study}\author{Author name}",
        )
        mapped, uncertainty = read_literal_metadata(self.root, "main.tex")
        self.assertTrue(uncertainty)
        self.assertNotIn("author", mapped)

    def test_orcid(self) -> None:
        self.policy(
            "orcid",
            "MAN009",
            ManuscriptCheckOptions(check_orcid=True),
            r"\orcid{0000-0002-1825-0097}",
            r"\orcid{0000-0002-1825-0098}",
            reads_both_branches=True,
        )
        for value in ("https://orcid.org/0000-0002-1825-0097", "0000-0002-1694-233X"):
            result = self.result(
                "\\orcidlink{" + value + "}", ManuscriptCheckOptions(check_orcid=True), "orcid"
            )
            self.assertEqual(result.status, "passed")
        invalid = self.result(r"\orcid{123}", ManuscriptCheckOptions(check_orcid=True), "orcid")
        self.assertEqual(invalid.status, "failed")
        dynamic = self.result(r"\orcid{\id}", ManuscriptCheckOptions(check_orcid=True), "orcid")
        self.assertEqual(dynamic.status, "inconclusive")

    def test_obsolete_constructs_leave_the_orcid_check_decided(self) -> None:
        # The obsolete commands were unknown constructs, which made the ORCID check of a
        # document without any ORCID a blocking "could not decide".
        body = (
            "\\begin{document}\n{\\bf Bold} {\\it it} {\\rm rm} {\\sf sf} {\\tt tt} {\\sc sc} "
            "{\\sl sl}\n$$ E = mc^2 $$\n\\begin{eqnarray}a &=& {b \\over c}\\end{eqnarray}\n"
            "\\centerline{Centred}\n\\end{document}"
        )
        result = self.result(body, ManuscriptCheckOptions(check_orcid=True), "orcid")
        self.assertEqual((result.status, result.severity), ("passed", "info"), result.details)
        self.assertEqual(result.details["uncertainty"], [])
        # A command does not hide an identifier: one that passes it on carries it as a
        # literal argument, so a class or package macro leaves the check decided.
        unknown = self.result(
            "\\begin{document}\\IEEEauthorblockA{KASTEL}\\customlogo\\end{document}",
            ManuscriptCheckOptions(check_orcid=True),
            "orcid",
        )
        self.assertEqual(unknown.status, "passed", unknown.details)

    def test_every_command_named_for_orcid_is_validated(self) -> None:
        # llncs writes \orcidID; its sample ships the malformed 2222--3333-4444-5555.
        options = ManuscriptCheckOptions(check_orcid=True)
        invalid = self.result(r"\author{A\orcidID{2222--3333-4444-5555}}", options, "orcid")
        self.assertEqual(invalid.status, "failed", invalid.details)
        valid = self.result(r"\author{A\orcidID{0000-0002-1825-0097}}", options, "orcid")
        self.assertEqual(valid.status, "passed", valid.details)

    def test_required_declarations(self) -> None:
        options = ManuscriptCheckOptions(required_declarations=("Data Availability", "Funding"))
        self.policy(
            "required_declarations",
            "MAN010",
            options,
            r"\section*{Data Availability}Data are available."
            r"\declaration{Funding}{No external funding.}",
            r"\section*{Data Availability}\section{Results}Findings.",
        )
        empty = self.result(
            r"\declaration{Data Availability}{\label{data}}\declaration{Funding}{TBD}",
            options,
            "required_declarations",
        )
        self.assertEqual(empty.status, "failed")

    def test_float_captions(self) -> None:
        self.policy(
            "float_captions",
            "MAN011",
            ManuscriptCheckOptions(require_float_captions=True),
            r"\begin{figure}\caption{Results}\end{figure}\begin{table*}\caption{Data}\end{table*}",
            r"\begin{figure}\caption{}\end{figure}\begin{table}Data.\end{table}",
        )

    def test_float_labels(self) -> None:
        self.policy(
            "float_labels",
            "MAN012",
            ManuscriptCheckOptions(require_float_labels=True),
            r"\begin{figure}\label{fig:x}\end{figure}\begin{table*}\label{tab:x}\end{table*}",
            r"\begin{figure}Image.\end{figure}",
        )

    def test_float_label_order(self) -> None:
        self.policy(
            "float_label_order",
            "MAN013",
            ManuscriptCheckOptions(check_float_label_order=True),
            r"\begin{figure}\caption{Results}\label{fig:x}\end{figure}",
            r"\begin{figure}\label{fig:x}\caption{Results}\end{figure}",
        )

    def test_float_references(self) -> None:
        self.policy(
            "float_references",
            "MAN014",
            ManuscriptCheckOptions(require_float_references=True),
            r"See \ref{fig:x}.\begin{figure}\label{fig:x}\end{figure}",
            r"\begin{figure}\label{fig:x}\caption{See \ref{fig:x}}\end{figure}",
        )

    def test_float_reference_order(self) -> None:
        floats = r"\begin{figure}\label{fig:a}\end{figure}\begin{figure}\label{fig:b}\end{figure}"
        self.policy(
            "float_reference_order",
            "MAN015",
            ManuscriptCheckOptions(check_float_reference_order=True),
            r"See \ref{fig:a}, then \ref{fig:b}." + floats,
            r"See \ref{fig:b}, then \ref{fig:a}." + floats,
        )
        # Floats that nobody references have no first reference to place: the reference
        # check reports them, and the order check compares only the others.
        missing = self.results(
            floats,
            ManuscriptCheckOptions(require_float_references=True, check_float_reference_order=True),
        )
        self.assertEqual([item.status for item in missing], ["failed", "passed"])

    def test_figure_descriptions(self) -> None:
        self.policy(
            "figure_descriptions",
            "MAN016",
            ManuscriptCheckOptions(require_figure_descriptions=True),
            r"\begin{figure}\Description{A line increases from left to right.}\end{figure}",
            r"\begin{figure}\Description{TODO}\end{figure}",
        )
        missing = self.result(
            r"\begin{figure}Image.\end{figure}",
            ManuscriptCheckOptions(require_figure_descriptions=True),
            "figure_descriptions",
        )
        self.assertEqual(missing.status, "failed")
        self.assertIn("human review", str(missing.details["description_quality"]))

    def test_figure_alt_text_and_artifacts_count_as_descriptions(self) -> None:
        options = ManuscriptCheckOptions(require_figure_descriptions=True)
        described = (
            r"\begin{figure}\includegraphics[width=\linewidth,alt={A rising line, in blue}]{a}"
            r"\includegraphics[artifact]{rule}\end{figure}"
        )
        result = self.result(described, options, "figure_descriptions")
        self.assertEqual(result.status, "passed", result.details)
        for figure in (
            r"\begin{figure}\includegraphics[artifact=true]{rule}\end{figure}",
            r"\begin{figure}\includegraphics[artifact = {true}]{rule}\end{figure}",
            r"\begin{figure}\includegraphics[alt={TODO}, alt=A plot]{a}\end{figure}",
        ):
            with self.subTest(figure=figure):
                accepted = self.result(figure, options, "figure_descriptions")
                self.assertEqual(accepted.status, "passed", accepted.details)
        for figure in (
            r"\begin{figure}\includegraphics[alt=A plot]{a}\includegraphics{b}\end{figure}",
            r"\begin{figure}\includegraphics[alt={TODO}]{a}\end{figure}",
            r"\begin{figure}\includegraphics[alt={}]{a}\end{figure}",
            # LaTeX's keys are case-sensitive, and a key set to false marks nothing.
            r"\begin{figure}\includegraphics[artifact=false]{a}\end{figure}",
            r"\begin{figure}\includegraphics[ALT=A plot]{a}\end{figure}",
            r"\begin{figure}\includegraphics[Artifact]{a}\end{figure}",
            r"\begin{figure}\includegraphics[artifact=True]{a}\end{figure}",
            r"\begin{figure}\includegraphics[artifact, artifact=false]{a}\end{figure}",
            r"\begin{figure}\includegraphics[alt=A plot, alt={}]{a}\end{figure}",
        ):
            with self.subTest(figure=figure):
                missing = self.result(figure, options, "figure_descriptions")
                self.assertEqual(missing.status, "failed", missing.details)

    def test_output_drivers(self) -> None:
        options = ManuscriptCheckOptions(forbid_output_drivers=True)
        good = self.result(
            r"\usepackage{graphicx}\usepackage[colorlinks]{hyperref}\usepackage[pdftex]{other}",
            options,
            "output_drivers",
        )
        self.assertEqual((good.status, good.severity), ("passed", "info"), good.details)
        bad = self.result(
            "\\usepackage[pdftex]{graphicx}\n\\usepackage{psfig}\n", options, "output_drivers"
        )
        self.assertEqual((bad.code, bad.status, bad.severity), ("MAN018", "failed", "warning"))
        self.assertEqual(bad.evidence_kind, "derived")
        bad_matches = bad.details["matches"]
        assert isinstance(bad_matches, list)
        self.assertEqual(
            [match["fixed"] for match in bad_matches],
            [["option pdftex"], ["package psfig"]],
        )
        self.write("main.tex", "\\documentclass[dvips,a4paper]{article}\nText.")
        classes = check_manuscript_structure(self.root, "main.tex", options)
        class_matches = classes[0].details["matches"]
        assert isinstance(class_matches, list)
        self.assertEqual(class_matches[0]["fixed"], ["class option dvips"])
        unclear = self.result(
            "\\iftrue\n\\usepackage[pdftex]{graphicx}\n\\fi", options, "output_drivers"
        )
        self.assertEqual((unclear.status, unclear.severity), ("inconclusive", "info"))

    def test_document_metadata(self) -> None:
        options = ManuscriptCheckOptions(require_document_metadata=True)
        cases = (
            ("\\DocumentMetadata{lang=en, pdfstandard=ua-2, tagging=on}\n", "passed", []),
            ("\\DocumentMetadata{lang=en,\n  pdfstandard={UA-2}}\n", "passed", []),
            ("", "failed", ["\\DocumentMetadata declaration"]),
            ("\\DocumentMetadata{tagging=on}\n", "failed", ["lang key"]),
            (
                "\\DocumentMetadata{lang=en, pdfstandard=a-4f}\n",
                "failed",
                ["tagging=on or a PDF/UA pdfstandard"],
            ),
            ("\\DocumentMetadata{lang=\\mylang, tagging=on}\n", "inconclusive", []),
            ("\\iftrue\\fi\n", "inconclusive", []),
        )
        for preamble, status, missing in cases:
            with self.subTest(preamble=preamble):
                self.write("main.tex", preamble + "\\documentclass{article}\nText.")
                [result] = check_manuscript_structure(self.root, "main.tex", options)
                self.assertEqual(result.rule, "manuscript.document_metadata")
                self.assertEqual(result.status, status, result.details)
                self.assertEqual(
                    result.severity, {"passed": "info", "failed": "warning"}.get(status, "info")
                )
                if missing:
                    matches = result.details["matches"]
                    assert isinstance(matches, list)
                    self.assertEqual(matches[0]["missing"], missing)
        # A declaration after the class is too late for LaTeX.
        self.write("main.tex", "\\documentclass{article}\n\\DocumentMetadata{lang=en,tagging=on}")
        [late] = check_manuscript_structure(self.root, "main.tex", options)
        self.assertEqual(late.status, "failed")

    def test_float_spanning_literal_include_boundaries(self) -> None:
        self.write("start.tex", "\\begin{figure}\n\\caption{Results}\n")
        self.write("middle.tex", "\\label{fig:x}\n\\Description{A line rises.}\n")
        self.write("end.tex", "\\end{figure}\n")
        options = ManuscriptCheckOptions(
            require_float_captions=True,
            require_float_labels=True,
            check_float_label_order=True,
            require_float_references=True,
            require_figure_descriptions=True,
        )
        results = self.results(r"See \ref{fig:x}.\input{start}\input{middle}\input{end}", options)
        self.assertTrue(all(result.status == "passed" for result in results), results)
        floats = results[0].details["floats"]
        assert isinstance(floats, list)
        inventory = floats[0]
        self.assertEqual(inventory["path"], "start.tex")
        self.assertEqual(inventory["captions"][0]["line"], 2)
        self.assertEqual(inventory["labels"], ["fig:x"])

    def test_unknown_constructs_make_their_own_region_inconclusive(self) -> None:
        # An unexpanded construct is an interpretation gap for the region it sits
        # in, not for every check in the document.
        cases = (
            (r"\begin{figure}\generatedcaption\end{figure}", "float_captions"),
            (r"\begin{figure}\begin{customfloat}\end{customfloat}\end{figure}", "float_captions"),
            (r"\section{Results}\generatedbody", "empty_sections"),
            (r"\newcommand{\x}{\title{Generated}}\x", "required_metadata"),
            (r"\title{\generatedtitle}", "required_metadata"),
            (r"\begin{abstract}\generatedprose\end{abstract}", "abstract_citations"),
        )
        options = ManuscriptCheckOptions(
            require_float_captions=True,
            required_metadata=("title",),
            check_empty_sections=True,
            forbid_abstract_citations=True,
        )
        for body, suffix in cases:
            with self.subTest(body=body):
                result = self.result(body, options, suffix)
                self.assertEqual(result.status, "inconclusive", result.details)
                self.assertTrue(result.details["uncertainty"])

    def test_unrelated_uncertainty_never_hides_a_confirmed_violation(self) -> None:
        options = ManuscriptCheckOptions(require_float_captions=True, check_empty_sections=True)
        result = self.result(
            r"\newcommand{\R}{\mathbb{R}}\generatedprose"
            r"\begin{figure}Plot.\end{figure}",
            options,
            "float_captions",
        )
        self.assertEqual(result.status, "failed", result.details)
        self.assertEqual(result.message, "1 of 1 float without a caption: main.tex:2.")
        self.assertTrue(result.details["matches"])
        definitions = self.result(
            r"\newcommand{\R}{\mathbb{R}}\def\ours{Method}"
            r"\begin{figure}\caption{Shown}\end{figure}",
            options,
            "float_captions",
        )
        self.assertEqual(definitions.status, "passed", definitions.details)

    def test_preamble_declarations_are_not_body_constructs(self) -> None:
        self.write(
            "main.tex",
            "\\documentclass{article}\n"
            "\\newcommand{\\R}{\\mathbb{R}}\n"
            "\\usepackage{graphicx}\n"
            "\\begin{document}\n"
            "\\section{Results}Findings for $\\R$.\n"
            "\\bibliographystyle{plain}\\bibliography{refs}\n"
            "\\end{document}\n",
        )
        (self.root / "refs.bib").write_text("@misc{a, title={A}}\n")
        results = check_manuscript_structure(
            self.root,
            "main.tex",
            ManuscriptCheckOptions(check_empty_sections=True, require_float_captions=True),
        )
        self.assertTrue(all(result.status == "passed" for result in results), results)

    def test_failure_messages_report_counts_and_first_locations(self) -> None:
        self.write("extra.tex", "\\begin{figure}\\end{figure}\n\\begin{figure}\\end{figure}\n")
        result = self.result(
            r"\begin{figure}\caption{One}\end{figure}\begin{figure}\end{figure}\input{extra}",
            ManuscriptCheckOptions(require_float_captions=True),
            "float_captions",
        )
        self.assertEqual(result.status, "failed")
        self.assertEqual(
            result.message,
            "3 of 4 floats without a caption: main.tex:2, extra.tex:1, extra.tex:2.",
        )
        self.write("many.tex", "\\begin{figure}\\end{figure}\n" * 5)
        many = self.result(
            r"\input{many}", ManuscriptCheckOptions(require_float_captions=True), "float_captions"
        )
        self.assertEqual(
            many.message,
            "5 of 5 floats without a caption: many.tex:1, many.tex:2, many.tex:3 (+2 more).",
        )

    def test_failure_messages_name_the_offending_packages_fields_and_declarations(self) -> None:
        allowlist = self.result(
            r"\usepackage{graphicx,geometry}\usepackage{hyperref}",
            ManuscriptCheckOptions(allowed_packages=("graphicx",)),
            "package_allowlist",
        )
        self.assertEqual(
            allowlist.message,
            "2 of 2 direct package declarations not allowed: main.tex:2. "
            "Not allowed: geometry, hyperref.",
        )
        self.assertEqual(
            self.result(
                r"\usepackage{geometry}",
                ManuscriptCheckOptions(allowed_packages=()),
                "package_allowlist",
            ).message,
            "1 of 1 direct package declaration not allowed: main.tex:2. Not allowed: geometry.",
        )
        abbreviations = self.result(
            r"\abstract{CPU and GPU usage and HPC falls.}",
            ManuscriptCheckOptions(abstract_abbreviation_policy="define"),
            "abstract_abbreviations",
        )
        self.assertEqual(
            abbreviations.message,
            "3 abstract abbreviation candidates to review: main.tex:2. "
            "Abbreviations: CPU, GPU, HPC.",
        )
        metadata = self.result(
            r"\title{Study}\author{Author name}",
            ManuscriptCheckOptions(required_metadata=("title", "author", "email")),
            "required_metadata",
        )
        self.assertEqual(
            metadata.message,
            "2 of 3 required metadata fields missing or empty. Missing: author, email.",
        )
        declarations = self.result(
            r"\section*{Data Availability}Data are available.",
            ManuscriptCheckOptions(
                required_declarations=(
                    "Data Availability",
                    "Funding",
                    "Ethics",
                    "Consent",
                    "Conflicts",
                )
            ),
            "required_declarations",
        )
        self.assertEqual(
            declarations.message,
            "4 of 5 required declarations missing or empty. "
            "Missing: Funding, Ethics, Consent (+1 more).",
        )

    def test_counts_agree_with_their_nouns(self) -> None:
        cited = self.result(
            r"\abstract{Known \cite{a}.}",
            ManuscriptCheckOptions(forbid_abstract_citations=True),
            "abstract_citations",
        )
        self.assertEqual(cited.message, "1 citation command in the abstract: main.tex:2.")
        hardcoded = self.result(
            "See Figure 2 and Table 3.",
            ManuscriptCheckOptions(check_hardcoded_references=True),
            "hardcoded_references",
        )
        self.assertEqual(hardcoded.message, "2 hard-coded reference candidates: main.tex:2.")
        figures = self.result(
            r"\begin{figure}\end{figure}",
            ManuscriptCheckOptions(
                require_float_labels=True,
                require_float_references=True,
                require_figure_descriptions=True,
            ),
            "figure_descriptions",
        )
        self.assertEqual(figures.message, "1 figure without a usable Description: main.tex:2.")
        misplaced = self.result(
            r"\begin{figure}\label{a}\caption{A}\end{figure}",
            ManuscriptCheckOptions(check_float_label_order=True),
            "float_label_order",
        )
        self.assertEqual(misplaced.message, "1 float label placed before the caption: main.tex:2.")
        lines = self.result(
            r"\linenumbers",
            ManuscriptCheckOptions(forbid_line_numbers=True),
            "line_numbers",
        )
        self.assertEqual(lines.message, "Line numbering is active at 1 location: main.tex:2.")

    def test_comments_literal_examples_unselected_sources_and_end_document_excluded(self) -> None:
        self.write("unused.tex", r"\documentclass{article}\begin{figure}\end{figure}")
        options = ManuscriptCheckOptions(require_float_captions=True)
        result = self.result(
            "% \\begin{figure}\\end{figure}\n"
            r"\verb|\begin{figure}\end{figure}|"
            r"\end{document}\begin{figure}\end{figure}",
            options,
            "float_captions",
        )
        self.assertEqual(result.status, "passed")
        self.assertFalse(result.details["floats"])

    def test_malformed_and_ambiguous_floats_are_inconclusive(self) -> None:
        options = ManuscriptCheckOptions(require_float_captions=True, require_float_references=True)
        for body in (
            r"\begin{figure}Unclosed.",
            r"\begin{figure}\begin{table}\end{figure}\end{table}",
        ):
            with self.subTest(body=body):
                results = self.results(body, options)
                references = next(
                    item for item in results if item.rule.endswith("float_references")
                )
                self.assertEqual(references.status, "inconclusive")
        # Duplicate labels make a reference to them ambiguous, but with no reference
        # anywhere in the document the absence itself is confirmed.
        duplicated = self.result(
            r"\begin{figure}\label{same}\end{figure}\begin{figure}\label{same}\end{figure}",
            options,
            "float_references",
        )
        self.assertEqual(duplicated.status, "failed")
        referenced = self.result(
            r"See \ref{same}.\begin{figure}\label{same}\end{figure}"
            r"\begin{figure}\label{same}\end{figure}",
            options,
            "float_references",
        )
        self.assertEqual(referenced.status, "inconclusive")
        self.assertIn("ambiguous reference targets", referenced.message)

    def test_input_cycle_missing_input_and_bounds_are_inconclusive(self) -> None:
        options = ManuscriptCheckOptions(require_float_captions=True)
        for body in (r"\input{main}", r"\input{missing}"):
            result = self.result(body, options, "float_captions")
            self.assertEqual(result.status, "inconclusive")
        with patch("latexprep.tex.expanded_document.MAX_TOTAL_SOURCE_BYTES", 16):
            result = self.result("Text.", options, "float_captions")
        self.assertEqual(result.status, "inconclusive")

    def test_missing_figures_and_bibliographies_do_not_make_policies_inconclusive(self) -> None:
        options = ManuscriptCheckOptions(require_float_captions=True)
        for body in (
            r"\includegraphics{missing.png}",
            r"\bibliography{missing}",
            r"\addbibresource{missing.bib}",
        ):
            with self.subTest(body=body):
                result = self.result(body, options, "float_captions")
                self.assertEqual(result.status, "passed", result.details)

    def test_metadata_reader_returns_only_unique_supported_literal_values(self) -> None:
        self.write(
            "main.tex", r"\documentclass{article}\title{A \emph{clear} title}\author{Jane Doe}"
        )
        values, reasons = read_literal_metadata(self.root, "main.tex")
        self.assertEqual(values, {"title": "A clear title", "author": "Jane Doe"})
        self.assertEqual(reasons, [])
        self.write("main.tex", r"\documentclass{article}\title{First}\title{Second}")
        values, reasons = read_literal_metadata(self.root, "main.tex")
        self.assertNotIn("title", values)
        self.assertTrue(reasons)

    def test_metadata_reader_scopes_ambiguity_to_requested_fields(self) -> None:
        self.write(
            "main.tex",
            r"\documentclass{article}\title{A paper}\author{Alice}\author{Bob}",
        )
        values, reasons = read_literal_metadata(self.root, "main.tex", ("title",))
        self.assertEqual(values, {"title": "A paper"})
        self.assertEqual(reasons, [])
        values, reasons = read_literal_metadata(self.root, "main.tex", ("author",))
        self.assertEqual(values, {})
        self.assertEqual(
            reasons, ["multiple author declarations have unresolved combination semantics"]
        )
        values, reasons = read_literal_metadata(self.root, "main.tex")
        self.assertEqual(values, {"title": "A paper"})
        self.assertTrue(reasons)

    def test_metadata_reader_preserves_graph_uncertainty_for_selected_fields(self) -> None:
        self.write("main.tex", r"\documentclass{article}\title{A paper}\input{missing}")
        values, reasons = read_literal_metadata(self.root, "main.tex", ("title",))
        self.assertEqual(values, {"title": "A paper"})
        self.assertTrue(reasons)

    def test_ieee_camera_ready_reads_author_blocks_conditionals_and_thanks(self) -> None:
        # The IEEE conference template, as a camera-ready source: a funding \thanks in the
        # title inside a switch, IEEEtran author blocks and an unused \BibTeX logo.
        preamble = (
            "\\def\\BibTeX{{\\rm B\\kern-.05em{\\sc i\\kern-.025em b}\\kern-.08em T\\kern-.1667em"
            "\\lower.7ex\\hbox{E}\\kern-.125emX}}\n"
            "\\title{Not There Yet\\ifdefined\\cameraready\\thanks{Funded by KASTEL.}\\fi}\n"
        )
        authors = (
            '\\author{\\IEEEauthorblockN{Ada Th{\\o}rv{\\"a}ld}'
            "\\IEEEauthorblockA{\\textit{KASTEL}\\\\ Karlsruhe, Germany}}\n"
        )
        body = (
            "\\begin{document}\n\\maketitle\n\\section{Introduction}\n"
            "Agentic \\ac{ai} \\ifdefined\\cameraready changes\\else may change\\fi{} this.\n"
            "\\end{document}\n"
        )
        options = ManuscriptCheckOptions(
            required_metadata=("title", "author"),
            check_orcid=True,
            check_layout_manipulation=True,
            check_empty_sections=True,
            check_hardcoded_references=True,
        )
        findings = {item.rule: item for item in self.results(preamble + authors + body, options)}
        for rule in (
            "required_metadata",
            "orcid",
            "layout_manipulation",
            "empty_sections",
            "hardcoded_references",
        ):
            with self.subTest(rule=rule):
                finding = findings["manuscript." + rule]
                self.assertEqual(finding.status, "passed", finding.details)
        metadata = findings["manuscript.required_metadata"].details["metadata"]
        assert isinstance(metadata, dict)
        titles = metadata["title"]
        assert isinstance(titles, list)
        title = titles[0]
        self.assertEqual(title["value"], "Not There Yet")

    def test_author_alternatives_of_a_review_switch(self) -> None:
        options = ManuscriptCheckOptions(required_metadata=("author",))
        anonymous = self.result(
            "\\ifdefined\\cameraready\\author{Ada Example}"
            "\\else\\author{Anonymous Author(s)}\\fi\n",
            options,
            "required_metadata",
        )
        self.assertEqual(anonymous.status, "inconclusive")
        self.assertIn("placeholder text 'Anonymous Author(s)'", anonymous.message)
        named = self.result(
            "\\ifcamera\\author{Ada Example}\\else\\author{Ada Example and Bo Sample}\\fi\n",
            options,
            "required_metadata",
        )
        self.assertEqual(named.status, "passed", named.details)
        # Without \else, the declaration may not run at all.
        optional = self.result(
            "\\ifcamera\\author{Ada Example}\\fi\n", options, "required_metadata"
        )
        self.assertEqual(optional.status, "inconclusive")

    def test_one_author_per_declaration_is_present_and_empty_ones_are_missing(self) -> None:
        options = ManuscriptCheckOptions(required_metadata=("author",))
        acmart = self.result(
            "\\author{Ada Example}\n\\author{Bo Sample}\n", options, "required_metadata"
        )
        self.assertEqual(acmart.status, "passed", acmart.details)
        amsart = self.result("\\author{}\n\\author{}\n", options, "required_metadata")
        self.assertEqual(amsart.status, "failed", amsart.details)

    def test_class_commands_beside_an_author_name_leave_it_present(self) -> None:
        options = ManuscriptCheckOptions(required_metadata=("author",))
        # llncs, IEEEtran journals and JMLR put such commands next to the names.
        llncs = self.result(
            "\\author{Ada Example\\inst{1} \\and Bo Sample\\IEEEmembership{Member}}\n",
            options,
            "required_metadata",
        )
        self.assertEqual(llncs.status, "passed", llncs.details)
        # A macro the project defines may drop its argument, so the name may not be typeset.
        hidden = self.result(
            "\\newcommand\\hide[1]{}\n\\author{\\hide{Ada Example}}\n", options, "required_metadata"
        )
        self.assertEqual(hidden.status, "inconclusive", hidden.details)

    def test_layout_in_environments_redefinitions_and_aliases_stays_a_candidate(self) -> None:
        options = ManuscriptCheckOptions(check_layout_manipulation=True)
        sources = {
            "environment": "\\newenvironment{tight}{\\vspace{-5mm}}{}\n"
            "\\begin{document}\\begin{tight}Text\\end{tight}\\end{document}\n",
            # LaTeX itself runs a redefined hook such as \footnoterule.
            "redefinition": "\\renewcommand{\\footnoterule}{\\vspace{-2pt}\\hrule}\n"
            "\\begin{document}Text\\end{document}\n",
            "alias": "\\newcommand\\squeeze{\\vspace{-3mm}}\\let\\tight\\squeeze\n"
            "\\begin{document}Text\\tight\\end{document}\n",
            "kernel": "\\makeatletter\\def\\@squeeze{\\vspace{-3mm}}\\makeatother\n"
            "\\begin{document}Text\\end{document}\n",
        }
        for name, source in sources.items():
            with self.subTest(name=name):
                result = self.result(source, options, "layout_manipulation")
                self.assertEqual(result.status, "failed", result.details)

    def test_a_reference_inside_a_conditional_does_not_satisfy_float_references(self) -> None:
        # \iffalse ... \fi is the usual way to comment text out.
        result = self.result(
            "\\begin{document}\\begin{figure}\\caption{A}\\label{f}\\end{figure}\n"
            "\\iffalse See Figure~\\ref{f}.\\fi\n\\end{document}\n",
            ManuscriptCheckOptions(require_float_references=True),
            "float_references",
        )
        self.assertEqual(result.status, "inconclusive", result.details)

    def test_a_title_conditional_that_types_text_keeps_the_value_unclear(self) -> None:
        typed, typed_gaps = self.metadata("\\title{Study\\ifcamera: Full Version\\fi}\n")
        self.assertNotIn("title", typed)
        self.assertTrue(typed_gaps)
        thanks, _ = self.metadata("\\title{Study\\ifdefined\\final\\thanks{Funded.}\\fi}\n")
        self.assertEqual(thanks.get("title"), "Study")

    def metadata(self, preamble: str) -> tuple[dict[str, str], list[str]]:
        """Return the literal title metadata of an article with ``preamble``."""
        self.write("main.tex", "\\documentclass{article}\n" + preamble)
        return read_literal_metadata(self.root, "main.tex", ("title",))

    def test_a_declaration_nested_in_its_own_conditional_is_no_alternative(self) -> None:
        result = self.result(
            "\\ifa\\ifb\\author{Ada Example}\\fi\\else\\author{Bo Sample}\\fi\n",
            ManuscriptCheckOptions(required_metadata=("author",)),
            "required_metadata",
        )
        self.assertEqual(result.status, "inconclusive", result.details)

    def test_nested_conditionals_in_the_preamble_leave_the_package_inventory_decided(
        self,
    ) -> None:
        result = self.result(
            "\\usepackage{graphicx}\n\\ifx\\a\\b \\ifx\\c\\d \\fi \\fi\n",
            ManuscriptCheckOptions(allowed_packages=("graphicx",)),
            "package_allowlist",
        )
        self.assertEqual(result.status, "passed", result.details)

    def test_layout_in_a_used_macro_is_a_candidate_and_in_an_unused_one_is_not(self) -> None:
        options = ManuscriptCheckOptions(check_layout_manipulation=True)
        used = self.result(
            "\\newcommand\\squeeze{\\vspace{-3mm}}\n\\begin{document}\nText.\\squeeze\n"
            "\\end{document}\n",
            options,
            "layout_manipulation",
        )
        self.assertEqual(used.status, "failed", used.details)
        unused = self.result(
            "\\newcommand\\squeeze{\\vspace{-3mm}}\n\\begin{document}\nText.\n\\end{document}\n",
            options,
            "layout_manipulation",
        )
        self.assertEqual(unused.status, "passed", unused.details)
        conditional = self.result(
            "\\begin{document}\nText.\\ifdraft\\vspace{-3mm}\\fi\n\\end{document}\n",
            options,
            "layout_manipulation",
        )
        self.assertEqual(conditional.status, "inconclusive")
        self.assertIn("inside conditional source control flow", conditional.message)

    def test_a_conditional_inside_a_float_still_leaves_its_caption_open(self) -> None:
        # Conditionals are no document-wide gap, but a region that holds one is unclear.
        result = self.result(
            "\\begin{document}\\begin{figure}\\ifdraft\\caption{A}\\fi\\end{figure}\\end{document}",
            ManuscriptCheckOptions(require_float_captions=True),
            "float_captions",
        )
        self.assertEqual(result.status, "inconclusive", result.details)

    def test_duplicate_metadata_empty_label_and_multi_reference_order(self) -> None:
        metadata = self.result(
            r"\title{Study}\title{}",
            ManuscriptCheckOptions(required_metadata=("title",)),
            "required_metadata",
        )
        self.assertEqual(metadata.status, "inconclusive")
        labels = self.result(
            r"\begin{figure}\label{}\end{figure}",
            ManuscriptCheckOptions(require_float_labels=True),
            "float_labels",
        )
        self.assertEqual(labels.status, "failed")
        ordered = self.result(
            r"See \cref{fig:b,fig:a}."
            r"\begin{figure}\label{fig:a}\end{figure}"
            r"\begin{figure}\label{fig:b}\end{figure}",
            ManuscriptCheckOptions(check_float_reference_order=True),
            "float_reference_order",
        )
        self.assertEqual(ordered.status, "failed")

    def test_other_supported_citations_and_negative_register_spacing(self) -> None:
        result = self.result(
            r"\abstract{Findings \autocite{key}.}",
            ManuscriptCheckOptions(forbid_abstract_citations=True),
            "abstract_citations",
        )
        self.assertEqual(result.status, "failed")
        result = self.result(
            r"\vspace{-\baselineskip}",
            ManuscriptCheckOptions(check_layout_manipulation=True),
            "layout_manipulation",
        )
        self.assertEqual(result.status, "failed")

    def test_no_selected_main_and_nested_abstracts_are_inconclusive(self) -> None:
        options = ManuscriptCheckOptions(forbid_abstract_citations=True)
        self.write("first.tex", r"\documentclass{article}")
        self.write("second.tex", r"\documentclass{article}")
        results = check_manuscript_structure(self.root, None, options)
        self.assertEqual(results[0].status, "inconclusive")
        result = self.result(
            r"\begin{abstract}Outer\begin{abstract}Inner\end{abstract}\end{abstract}",
            options,
            "abstract_citations",
        )
        self.assertEqual(result.status, "inconclusive")

    def test_input_terminators_and_trailing_groups_preserve_source_evidence(self) -> None:
        self.write("body.tex", "Some text.\n")
        bare = self.result(
            r"\input body\subsection{Deep}More text.",
            ManuscriptCheckOptions(max_heading_depth=1),
            "heading_depth",
        )
        self.assertEqual(bare.status, "failed")
        # A group after an inclusion is text; it leaves the float after it checked.
        grouped = self.result(
            r"\input{body}{\small Closing.}\begin{figure}Plot.\end{figure}",
            ManuscriptCheckOptions(require_float_captions=True),
            "float_captions",
        )
        self.assertEqual(grouped.status, "failed")

    def test_duplicate_label_outside_float_prevents_reference_target_claim(self) -> None:
        result = self.result(
            r"\section{Results}\label{fig:x}See \ref{fig:x}."
            r"\begin{figure}\caption{Results}\label{fig:x}\end{figure}",
            ManuscriptCheckOptions(require_float_references=True),
            "float_references",
        )
        self.assertEqual(result.status, "inconclusive")

    def test_defaults_validation_and_immutability(self) -> None:
        self.assertEqual(self.results("Text.", ManuscriptCheckOptions()), [])
        updates: tuple[dict[str, Any], ...] = (
            {"check_orcid": 1},
            {"allowed_packages": ["x"]},
            {"allowed_packages": ("a,b",)},
            {"abstract_abbreviation_policy": "automatic"},
            {"max_heading_depth": True},
            {"max_heading_depth": 6},
            {"required_metadata": ("publisher",)},
            {"required_declarations": ("A", "A")},
        )
        for update in updates:
            with self.subTest(update=update), self.assertRaises(PreparationError):
                replace(ManuscriptCheckOptions(), **update)
        options = ManuscriptCheckOptions()
        attribute = "check_orcid"
        with self.assertRaises(FrozenInstanceError):
            setattr(options, attribute, True)


if __name__ == "__main__":
    unittest.main()
