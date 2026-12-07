r"""Unit tests for editorial STY suggestions, generic count caps, and stranded headings."""

from __future__ import annotations

import asyncio
import tempfile
import unittest
from pathlib import Path

from latexprep.build.build_log import log_findings
from latexprep.checks.bibliography.checks import check_bibliography_coverage_and_fields
from latexprep.checks.manuscript.structure_checks import check_manuscript_structure
from latexprep.checks.pdf.measurements import measure_pdf_policies
from latexprep.core.check_selection import CheckSelection
from latexprep.core.options.bibliography_options import BibliographyOptions
from latexprep.core.options.manuscript_check_options import ManuscriptCheckOptions
from latexprep.core.options.pdf_check_options import PdfCheckOptions
from latexprep.core.resource_budget import ResourceBudget
from latexprep.core.rules.pdf_rule_names import PdfRule
from latexprep.workflow.document_tasks import check_style_suggestions
from tests.pdf_fakes import DetailRunner
from tests.support import clean_case

_NEW_STY_CODES = (
    "STY204",
    "STY308",
    "STY309",
    "STY310",
    "STY311",
    "STY312",
    "STY313",
    "STY314",
    "STY315",
)


class EditorialSuggestionTests(unittest.TestCase):
    """Tests for editorial STY suggestions, BLD006 URL hint, MAN024, BIB120, and PDF231."""

    @clean_case(
        "STY204",
        "STY308",
        "STY309",
        "STY310",
        "STY311",
        "STY312",
        "STY313",
        "STY314",
        "STY315",
    )
    def test_editorial_suggestions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            dirty = root / "dirty"
            dirty.mkdir()
            (dirty / "main.tex").write_text(
                "\\documentclass{article}\n"
                "\\usepackage[utf8]{inputenc}\n"
                "\\usepackage{booktabs,natbib,graphicx,doublespace}\n"
                "\\begin{document}\n"
                "\\section{Intro}\n"
                "\\subsubsection{Skipped}\n"
                "As shown by \\citep{a} and (\\citet{a}), see \\cite{a,a}.\n"
                "This has the the duplicate word and \\bfseries{leaked bold}.\n"
                "Math $sin(x) + 1 + ... + {n \\choose k}$ has bare ops and dots.\n"
                "Long link \\url{https://example.org/a/very/long/camera/ready/path/that/exceeds/sixty/chars}.\n"
                "Text \\label{sec:bad} with manual break\\\\\n"
                "First note.\\footnote{After.} Second note\\footnote{Before.}.\n"
                "\\begin{table}\\centering\n"
                "\\resizebox{\\linewidth}{!}{\\begin{tabular}{|l|r|}\\hline\n"
                "Metric & -12.5 \\\\\n"
                "\\end{tabular}}\n"
                "\\caption{Below table}\n"
                "\\end{table}\n"
                "\\begin{figure}\\centering\n"
                "\\caption{Above figure}\n"
                "\\includegraphics{plot.pdf}\n"
                "\\end{figure}\n"
                "\\end{document}\n",
                encoding="utf-8",
            )
            findings = check_style_suggestions(
                dirty,
                "main.tex",
                selection=CheckSelection(select=("ALL", "STY")),
            )
            codes = {item.code for item in findings if item.code}
            for code in (*_NEW_STY_CODES, "STY101", "STY102"):
                self.assertIn(code, codes, f"Expected {code} in {sorted(codes)}")

            # Clean twin triggers none of the new STY codes.
            clean = root / "clean"
            clean.mkdir()
            (clean / "main.tex").write_text(
                "\\documentclass{article}\n"
                "\\usepackage[T1]{fontenc}\n"
                "\\usepackage{booktabs,natbib,graphicx,xurl}\n"
                "\\begin{document}\n"
                "\\section{Intro}\n"
                "\\subsection{Details}\n"
                "As shown by \\citet{a}, results hold \\citep{a,b}.\n"
                "Clean prose with {\\bfseries scoped bold}.\n"
                "Math $\\sin(x) + \\dots + \\binom{n}{k}$.\n"
                "Link \\url{https://example.org/a/very/long/camera/ready/path/that/exceeds/sixty/chars}.\n"
                "Text\\label{sec:good} ends cleanly.\n\n"
                "First note.\\footnote{After.} Second note.\\footnote{Also after.}\n"
                "\\begin{table}\\centering\n"
                "\\caption{Above table}\n"
                "\\begin{tabular}{lr}\\toprule\n"
                "Metric & $-12.5$ \\\\\\bottomrule\n"
                "\\end{tabular}\n"
                "\\end{table}\n"
                "\\begin{figure}\\centering\n"
                "\\includegraphics{plot.pdf}\n"
                "\\caption{Below figure}\n"
                "\\end{figure}\n"
                "\\end{document}\n",
                encoding="utf-8",
            )
            clean_findings = check_style_suggestions(
                clean,
                "main.tex",
                selection=CheckSelection(select=("ALL", *_NEW_STY_CODES)),
            )
            self.assertEqual(clean_findings, [])

            # BLD006 overfull hbox with URL gets xurl suggestion.
            log = (
                "Overfull \\hbox (14.2pt too wide) in paragraph at lines 10--12\n"
                " []\\OT1/cmr/m/n/10 https://example.org/very/long/url/overflow\n"
            )
            overfull = log_findings(log, "main.tex")
            self.assertTrue(overfull)
            self.assertIn("xurl", overfull[0].suggestion or "")

    def test_generic_caps_and_stranded_headings(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            proj = root / "proj"
            proj.mkdir()
            (proj / "main.tex").write_text(
                "\\documentclass{article}\n"
                "\\begin{document}\n"
                "\\begin{figure}\\caption{F1}\\end{figure}\n"
                "\\begin{figure}\\caption{F2}\\end{figure}\n"
                "\\begin{table}\\caption{T1}\\end{table}\n"
                "Refs \\cite{a,b,c}.\n"
                "\\bibliography{refs}\n"
                "\\end{document}\n",
                encoding="utf-8",
            )
            (proj / "refs.bib").write_text(
                "@article{a, author={A}, title={T1}, year={2024}}\n"
                "@article{b, author={B}, title={T2}, year={2024}}\n"
                "@article{c, author={C}, title={T3}, year={2024}}\n",
                encoding="utf-8",
            )

            # MAN024: float limits pass and fail.
            ok_man = check_manuscript_structure(
                proj,
                "main.tex",
                ManuscriptCheckOptions(max_figures=2, max_tables=1, max_floats=3),
            )
            self.assertEqual(ok_man[0].rule, "manuscript.float_limits")
            self.assertEqual(ok_man[0].status, "passed")

            fail_man = check_manuscript_structure(
                proj,
                "main.tex",
                ManuscriptCheckOptions(max_figures=1, max_tables=0, max_floats=2),
            )
            self.assertEqual(fail_man[0].status, "failed")
            self.assertEqual(fail_man[0].details["figures"], 2)
            self.assertEqual(fail_man[0].details["tables"], 1)

            # BIB120: max_references pass and fail.
            ok_bib = check_bibliography_coverage_and_fields(
                proj,
                "main.tex",
                BibliographyOptions(
                    check_citation_coverage=False,
                    check_uncited_entries=False,
                    check_page_ranges=False,
                    check_urls=False,
                    max_references=3,
                ),
            )
            self.assertEqual(ok_bib[0].rule, "bibliography.reference_limit")
            self.assertEqual(ok_bib[0].status, "passed")

            fail_bib = check_bibliography_coverage_and_fields(
                proj,
                "main.tex",
                BibliographyOptions(
                    check_citation_coverage=False,
                    check_uncited_entries=False,
                    check_page_ranges=False,
                    check_urls=False,
                    max_references=2,
                ),
            )
            self.assertEqual(fail_bib[0].rule, "bibliography.reference_limit")
            self.assertEqual(fail_bib[0].status, "failed")

            # PDF231: stranded heading at page bottom vs normal page.
            pdf = root / "paper.pdf"
            pdf.write_bytes(b"%PDF-1.7\n%%EOF\n")
            budget = ResourceBudget(2, 1024)
            stranded_xml = (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<pdf2xml producer="poppler" version="26.0">'
                '<page number="1" position="absolute" top="0" left="0" height="792" width="612">'
                '<fontspec id="0" size="10" family="Times" color="#000000"/>'
                '<fontspec id="1" size="14" family="Times" color="#000000"/>'
                '<text top="100" left="72" width="300" height="10" font="0">Body line one</text>'
                '<text top="120" left="72" width="300" height="10" font="0">Body line two</text>'
                '<text top="700" left="72" width="200" height="14" font="1">'
                "3. Stranded Section</text>"
                "</page></pdf2xml>"
            )
            clean_xml = (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<pdf2xml producer="poppler" version="26.0">'
                '<page number="1" position="absolute" top="0" left="0" height="792" width="612">'
                '<fontspec id="0" size="10" family="Times" color="#000000"/>'
                '<fontspec id="1" size="14" family="Times" color="#000000"/>'
                '<text top="100" left="72" width="200" height="14" font="1">1. Intro</text>'
                '<text top="125" left="72" width="300" height="10" font="0">Body line one</text>'
                '<text top="145" left="72" width="300" height="10" font="0">Body line two</text>'
                "</page></pdf2xml>"
            )
            opts = PdfCheckOptions(check_stranded_headings=True)
            fail_pdf = asyncio.run(
                measure_pdf_policies(
                    pdf, root / "w1", DetailRunner(xml=stranded_xml), options=opts, budget=budget
                )
            )
            self.assertEqual(fail_pdf[0].rule, PdfRule.STRANDED_HEADINGS)
            self.assertEqual(fail_pdf[0].status, "failed")

            ok_pdf = asyncio.run(
                measure_pdf_policies(
                    pdf, root / "w2", DetailRunner(xml=clean_xml), options=opts, budget=budget
                )
            )
            self.assertEqual(ok_pdf[0].rule, PdfRule.STRANDED_HEADINGS)
            self.assertEqual(ok_pdf[0].status, "passed")
