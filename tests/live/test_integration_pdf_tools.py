r"""Live qpdf, MuPDF, Ghostscript, TeXcount, and Biber checks in the sandbox.

The tests need Poppler's ``pdfinfo`` and, for each case, qpdf, MuPDF's ``mutool``,
Ghostscript's ``gs``, TeXcount's ``texcount``, or ``biber``. They run ``fledge`` CLI
commands as a user types them.
"""

from __future__ import annotations

import json
from typing import Any

from click.testing import CliRunner

from latexprep.cli import cli
from latexprep.cli.exit_codes import exit_code_for
from latexprep.core.report import Outcome
from tests.live_support import LiveProjectTestCase, blocking_summary
from tests.support import live_test

# The page draws a red 0.1 pt line and a blue 2 pt line, both in DeviceRGB.
_PAGE_CONTENT = b"1 0 0 RG 0.1 w 20 20 m 180 20 l S 0 0 1 RG 2 w 20 100 m 180 100 l S\n"
_OBJECTS = (
    b"<< /Type /Catalog /Pages 2 0 R /Lang (en-US) >>",
    b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
    b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 200 200] /Resources << >> "
    b"/Contents 4 0 R /Annots [5 0 R] >>",
    b"<< /Length %d >>\nstream\n%sendstream" % (len(_PAGE_CONTENT), _PAGE_CONTENT),
    b"<< /Type /Annot /Subtype /Link /Rect [20 140 180 160] /Border [0 0 0]"
    b" /A << /S /URI /URI (https://example.org/) >> >>",
)


def _build_pdf(objects: tuple[bytes, ...]) -> bytes:
    """Assemble minimal valid PDF bytes with a cross-reference table for ``objects``."""
    document = bytearray(b"%PDF-1.7\n%\xe2\xe3\xcf\xd3\n")
    offsets = []
    for number, body in enumerate(objects, 1):
        offsets.append(len(document))
        document += b"%d 0 obj\n%s\nendobj\n" % (number, body)
    table = len(document)
    document += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    document += b"".join(b"%010d 00000 n \n" % offset for offset in offsets)
    document += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (
        len(objects) + 1,
        table,
    )
    return bytes(document)


def one_page_pdf() -> bytes:
    """Return the bytes of the test's one-page PDF, with a correct cross-reference table."""
    return _build_pdf(_OBJECTS)


def tagged_one_page_pdf() -> bytes:
    """Return a minimal tagged PDF with Figure Alt text and a Document root."""
    content = b"1 0 0 RG 2 w 20 100 m 180 100 l S\n"
    return _build_pdf(
        (
            b"<< /Type /Catalog /Pages 2 0 R /Lang (en-US) /MarkInfo << /Marked true >> "
            b"/StructTreeRoot 5 0 R >>",
            b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 200 200] /Resources << >> "
            b"/Contents 4 0 R >>",
            b"<< /Length %d >>\nstream\n%sendstream" % (len(content), content),
            b"<< /Type /StructTreeRoot /K [6 0 R] >>",
            b"<< /Type /StructElem /S /Document /P 5 0 R /K [7 0 R] >>",
            b"<< /Type /StructElem /S /Figure /P 6 0 R /Alt (A red stroke figure) /Pg 3 0 R >>",
        )
    )


def findings_by_code(report: dict[str, Any], *codes: str) -> dict[str, dict[str, Any]]:
    """Return the one finding of each of ``codes`` in a JSON report, by code."""
    found = [item for item in report["findings"] if item["code"] in codes]
    return {item["code"]: item for item in found}


@live_test("Set FLEDGE_RUN_INTEGRATION=1 for the live PDF and source tool checks")
class LivePdfToolTests(LiveProjectTestCase):
    """The real qpdf, mutool, gs, texcount, and biber run in the sandbox."""

    def setUp(self) -> None:
        """Skip unless Poppler's ``pdfinfo``, which counts the pages, is installed."""
        super().setUp()
        self.require_tools("pdfinfo")

    def check_pdf(
        self,
        settings: str,
        outcome: Outcome,
        *,
        pdf_bytes: bytes | None = None,
    ) -> dict[str, Any]:
        """Run ``fledge pdf check`` on the test PDF with ``settings`` and read its JSON report."""
        pdf = self.base / "paper.pdf"
        pdf.write_bytes(one_page_pdf() if pdf_bytes is None else pdf_bytes)
        configuration = self.base / "fledge.toml"
        configuration.write_text(settings, encoding="utf-8")
        result = CliRunner().invoke(
            cli,
            [
                "pdf",
                "check",
                str(pdf),
                "--config",
                str(configuration),
                "--json",
                "--quiet",
                "--job-timeout-seconds",
                "600",
            ],
        )
        try:
            report = json.loads(result.stdout)
        except json.JSONDecodeError:
            self.fail(f"No JSON report (exit code {result.exit_code}): {result.output}")
        self.assertEqual(
            result.exit_code, exit_code_for(Outcome(report["outcome"])), blocking_summary(report)
        )
        self.assert_outcome(report, outcome)
        return report

    def test_qpdf_reads_the_catalog_language_and_the_link_annotation(self) -> None:
        self.require_tools("qpdf")
        report = self.check_pdf(
            '[pdf_checks]\nexpected_language = "en-US"\nforbidden_annotation_types = ["Link"]\n',
            Outcome.BLOCKED,
        )
        found = findings_by_code(report, "PDF209", "PDF210")
        self.assertEqual(
            {code: item["status"] for code, item in found.items()},
            {"PDF209": "passed", "PDF210": "failed"},
            blocking_summary(report),
        )
        self.assertEqual(found["PDF209"]["details"]["declared_language"], "en-US")
        self.assertEqual(found["PDF210"]["severity"], "error")
        self.assertEqual(found["PDF210"]["details"]["annotation_count"], 1)
        self.assertEqual(found["PDF210"]["details"]["violations"], [{"page": 1, "type": "Link"}])
        self.assertIn("qpdf", " ".join(report["tools"]["qpdf"]["version"]))

    def test_mutool_traces_the_stroke_widths_and_color_spaces(self) -> None:
        self.require_tools("mutool")
        report = self.check_pdf(
            '[pdf_checks]\nmin_stroke_width_pt = 0.5\nallowed_color_spaces = ["DeviceRGB"]\n',
            Outcome.PASSED_WITH_ADVISORIES,
        )
        found = findings_by_code(report, "PDF213", "PDF214")
        self.assertEqual(
            {code: item["status"] for code, item in found.items()},
            {"PDF213": "failed", "PDF214": "passed"},
            blocking_summary(report),
        )
        # A thin stroke is an advisory: it warns instead of blocking the PDF.
        self.assertEqual(found["PDF213"]["severity"], "warning")
        strokes = found["PDF213"]["details"]
        self.assertEqual(strokes["stroke_count"], 2)
        self.assertEqual(
            [(item["page"], item["source_width"]) for item in strokes["violations"]], [(1, 0.1)]
        )
        self.assertAlmostEqual(strokes["violations"][0]["effective_width_pt"], 0.1, places=6)
        self.assertEqual(found["PDF214"]["details"]["measured_operations"], 2)
        self.assertIn("mutool", report["tools"])

    def test_qpdf_action_policy_and_mutool_artwork_stroke_thickness(self) -> None:
        self.require_tools("qpdf", "mutool")
        report = self.check_pdf(
            '[pdf_checks]\nforbidden_action_types = ["URI"]\n'
            "[rendered_pdf_artwork]\nmin_stroke_width_pt = 0.5\n",
            Outcome.PASSED_WITH_ADVISORIES,
        )
        found = findings_by_code(report, "PDF211", "PDF309")
        self.assertEqual(
            {code: (item["status"], item["severity"]) for code, item in found.items()},
            {"PDF211": ("failed", "warning"), "PDF309": ("failed", "warning")},
            blocking_summary(report),
        )
        self.assertEqual(found["PDF211"]["details"]["violations"], ["URI"])

    def test_qpdf_checks_tagged_structure_rules_live(self) -> None:
        self.require_tools("qpdf")
        report = self.check_pdf(
            "[structure_checks]\n"
            "check_table_structure = true\n"
            "check_link_structure = true\n"
            "require_figure_alt = true\n"
            "check_structure_references = true\n",
            Outcome.PASSED_WITH_ADVISORIES,
            pdf_bytes=tagged_one_page_pdf(),
        )
        found = findings_by_code(report, "PDF402", "PDF403", "PDF404", "PDF405")
        self.assertEqual(
            {code: item["status"] for code, item in found.items()},
            {
                "PDF402": "not_applicable",
                "PDF403": "not_applicable",
                "PDF404": "passed",
                "PDF405": "passed",
            },
            blocking_summary(report),
        )

    def test_mutool_checks_rendered_artwork_bounds_and_color_space_live(self) -> None:
        self.require_tools("mutool")
        content = b"1 0 0 rg 40 40 80 80 re f\n"
        filled_pdf = _build_pdf(
            (
                b"<< /Type /Catalog /Pages 2 0 R >>",
                b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
                b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 200 200] /Resources << >> "
                b"/Contents 4 0 R >>",
                b"<< /Length %d >>\nstream\n%sendstream" % (len(content), content),
            )
        )
        report = self.check_pdf(
            "[rendered_pdf_artwork]\n"
            'required_color_space = "rgb"\n'
            "check_clipping = true\n"
            "classify_artwork = true\n",
            Outcome.PASSED_WITH_ADVISORIES,
            pdf_bytes=filled_pdf,
        )
        found = findings_by_code(report, "PDF305", "PDF306", "PDF313")
        self.assertEqual(
            {code: item["status"] for code, item in found.items()},
            {"PDF305": "passed", "PDF306": "passed", "PDF313": "passed"},
            blocking_summary(report),
        )

    def test_qpdf_and_mutool_object_and_integrity_checks_live(self) -> None:
        self.require_tools("qpdf", "mutool")
        report = self.check_pdf(
            "[pdf_checks]\n"
            "forbid_bookmarks = true\n"
            "forbid_transparency = true\n"
            "forbid_optional_content = true\n"
            "forbid_signatures = true\n"
            "check_link_destinations = true\n"
            "forbid_link_borders = true\n"
            "check_pdf_structure_integrity = true\n"
            "detect_invisible_text = true\n",
            Outcome.PASSED_WITH_ADVISORIES,
        )
        found = findings_by_code(
            report,
            "PDF217",
            "PDF218",
            "PDF219",
            "PDF220",
            "PDF221",
            "PDF222",
            "PDF223",
            "PDF226",
        )
        self.assertEqual(
            {code: item["status"] for code, item in found.items()},
            {
                "PDF217": "passed",
                "PDF218": "passed",
                "PDF219": "passed",
                "PDF220": "passed",
                "PDF221": "passed",
                "PDF222": "passed",
                "PDF223": "passed",
                "PDF226": "passed",
            },
            blocking_summary(report),
        )

    def test_ghostscript_ink_coverage_and_color_pages_live(self) -> None:
        self.require_tools("gs")
        report = self.check_pdf(
            "[pdf_checks]\nmax_ink_coverage_pct = 300.0\nreport_color_pages = true\n",
            Outcome.PASSED_WITH_ADVISORIES,
        )
        found = findings_by_code(report, "PDF227", "PDF228")
        self.assertEqual(
            {code: item["status"] for code, item in found.items()},
            {"PDF227": "passed", "PDF228": "passed"},
            blocking_summary(report),
        )
        self.assertEqual(found["PDF228"]["details"]["total_pages"], 1)

    def test_texcount_and_biber_datamodel_live(self) -> None:
        self.require_tools("texcount", "biber")
        proj = self.base / "texcount-biber-proj"
        proj.mkdir()
        (proj / "main.tex").write_text(
            "\\documentclass{article}\n"
            "\\begin{document}\n"
            "Hello world from camera ready verification.\n"
            "\\cite{a}\n"
            "\\bibliography{refs}\n"
            "\\end{document}\n",
            encoding="utf-8",
        )
        (proj / "refs.bib").write_text(
            "@article{a, author={Ada Lovelace}, title={Notes}, journal={Journal}, year={2025}}\n",
            encoding="utf-8",
        )
        config = self.base / "conformance-live.toml"
        config.write_text(
            "[bibliography_checks]\nvalidate_biber_datamodel = true\n"
            "[manuscript_checks]\nmanuscript_min_words = 1\nmanuscript_max_words = 500\n",
            encoding="utf-8",
        )
        result = CliRunner().invoke(
            cli,
            [
                "inspect",
                str(proj),
                "--config",
                str(config),
                "--json",
                "--quiet",
                "--job-timeout-seconds",
                "600",
            ],
        )
        try:
            report = json.loads(result.stdout)
        except json.JSONDecodeError:
            self.fail(f"No JSON report (exit code {result.exit_code}): {result.output}")
        self.assertEqual(
            result.exit_code, exit_code_for(Outcome(report["outcome"])), blocking_summary(report)
        )
        found = findings_by_code(report, "BIB119", "MAN023")
        self.assertEqual(
            {code: item["status"] for code, item in found.items()},
            {"BIB119": "passed", "MAN023": "passed"},
            blocking_summary(report),
        )
