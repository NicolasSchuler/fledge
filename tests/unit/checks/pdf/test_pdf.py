"""PDF comparison and PDF inspection with controlled and live Poppler output.

The comparison detects text, rendering and page-count differences and states its tolerances;
the inspection measures page sizes, image resolution, fonts and the document policies, stays
inconclusive on missing or malformed tool output, and rejects pathological dimensions and
invalid constraint values.
"""

from __future__ import annotations

import json
import math
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

from latexprep.checks.pdf.comparison import ComparisonPolicy, PageDifference, compare_pdfs
from latexprep.checks.pdf.geometry import (
    COMPARISON_DPI,
    MIN_COMPARISON_DPI,
    comparison_dpi,
    measurement_raster_size,
)
from latexprep.checks.pdf.inventory import PdfInspectionOptions, inspect_pdf_inventory
from latexprep.checks.pdf.job_sessions import PageDigests, PageRaster
from latexprep.checks.pdf.tool_output import is_type3, page_count, parse_page_sizes
from latexprep.core.errors import PreparationError, ToolUnavailableError
from latexprep.core.findings import Finding
from latexprep.core.options.workflow_options import ComparisonOptions
from latexprep.core.raster_pixels import MAX_RASTER_PIXELS
from latexprep.core.report import Report
from latexprep.core.resource_budget import ResourceBudget
from latexprep.runtime.command_runner import RuntimeLimits
from latexprep.runtime.runner import ToolRunner
from tests.pdf_fakes import (
    CAS_DC_IMAGE_INVENTORY,
    CAS_DC_PAGES,
    ConfigurablePdfRunner,
    FakePdfRunner,
    object_json,
)
from tests.support import clean_case, live_test


def _detail_list(finding: Finding, key: str) -> list[Any]:
    """Return the list stored at ``finding.details[key]`` after checking its type."""
    value = finding.details[key]
    assert isinstance(value, list)
    return value


def _detail_str(finding: Finding, key: str) -> str:
    """Return the string stored at ``finding.details[key]`` after checking its type."""
    value = finding.details[key]
    assert isinstance(value, str)
    return value


class PdfTests(unittest.IsolatedAsyncioTestCase):
    """PDF comparison findings, page-count bounds and page-size parsing."""

    async def asyncSetUp(self) -> None:
        """Create ``a.pdf`` and ``b.pdf``; only ``b.pdf`` contains "right", as the fakes expect."""
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.left, self.right = self.root / "a.pdf", self.root / "b.pdf"
        self.left.write_bytes(b"%PDF-test-left")
        self.right.write_bytes(b"%PDF-test-right")

    async def asyncTearDown(self) -> None:
        """Remove the temporary directory."""
        self.temporary.cleanup()

    async def test_rendered_change_is_detected_when_text_matches(self) -> None:
        findings = await compare_pdfs(
            self.left, self.right, self.root / "compare", FakePdfRunner(raster_changed=True)
        )
        by_rule = {item.rule: item for item in findings}
        self.assertEqual(by_rule["compare.text"].status, "passed")
        self.assertEqual(by_rule["compare.rendering"].status, "failed")
        self.assertEqual(by_rule["compare.rendering"].details["changed_pages"], [1])
        self.assertEqual(by_rule["compare.rendering"].code, "CMP003")
        self.assertEqual(self.left.read_bytes(), b"%PDF-test-left")

    async def test_extracted_text_change_is_detected_when_raster_matches(self) -> None:
        findings = await compare_pdfs(
            self.left, self.right, self.root / "compare", FakePdfRunner(text_changed=True)
        )
        by_rule = {item.rule: item for item in findings}
        self.assertEqual(by_rule["compare.text"].status, "failed")
        self.assertEqual(by_rule["compare.text"].code, "CMP002")
        self.assertEqual(by_rule["compare.rendering"].status, "passed")

    async def test_page_count_difference_identifies_missing_pages(self) -> None:
        findings = await compare_pdfs(
            self.left, self.right, self.root / "compare", FakePdfRunner(pages_right=2)
        )
        by_rule = {item.rule: item for item in findings}
        self.assertEqual(by_rule["compare.page_count"].status, "failed")
        self.assertEqual(by_rule["compare.page_count"].code, "CMP001")
        self.assertEqual(by_rule["compare.rendering"].details["changed_pages"], [2])

    async def test_missing_renderer_is_inconclusive_and_blocking(self) -> None:
        findings = await compare_pdfs(
            self.left, self.right, self.root / "compare", FakePdfRunner(missing="pdftoppm")
        )
        unavailable = next(item for item in findings if item.rule == "compare.unavailable")
        self.assertEqual(unavailable.status, "inconclusive")
        self.assertEqual(unavailable.severity, "error")
        self.assertNotIn("compare.rendering", {item.rule for item in findings})

    async def test_matching_comparison_states_exact_tolerance_and_limits(self) -> None:
        findings = await compare_pdfs(self.left, self.right, self.root / "compare", FakePdfRunner())
        self.assertTrue(all(item.status == "passed" for item in findings))
        rendered = next(item for item in findings if item.rule == "compare.rendering")
        self.assertEqual(rendered.details["dpi"], 144)
        self.assertEqual(rendered.details["max_changed_pixel_ratio"], 0)
        self.assertEqual(rendered.details["channel_tolerance"], 0)
        self.assertFalse(rendered.details["semantic_equivalence_proven"])

    async def test_rendering_message_states_the_comparison_resolution_in_use(self) -> None:
        with patch("latexprep.checks.pdf.comparison.COMPARISON_DPI", 96):
            findings = await compare_pdfs(
                self.left, self.right, self.root / "compare", FakePdfRunner()
            )
        rendered = next(item for item in findings if item.rule == "compare.rendering")
        self.assertEqual(rendered.details["dpi"], 96)
        self.assertIn("96 DPI", rendered.message)
        self.assertNotIn("144", rendered.message)

    async def test_large_pages_are_compared_at_the_highest_resolution_that_fits(self) -> None:
        # Reduce the comparison limit instead of allocating two poster-size rasters.
        runner = FakePdfRunner()
        with patch("latexprep.checks.pdf.geometry.MAX_RASTER_PIXELS", 1200):
            dpi = comparison_dpi([runner.page_size_pt])
            findings = await compare_pdfs(self.left, self.right, self.root / "compare", runner)
        self.assertLess(dpi, COMPARISON_DPI)
        self.assertNotIn("compare.unavailable", {item.rule for item in findings})
        rendered = next(item for item in findings if item.rule == "compare.rendering")
        self.assertEqual((rendered.status, rendered.details["dpi"]), ("passed", dpi))
        self.assertIn(f"{dpi} DPI", rendered.message)

    def test_page_digests_are_kept_per_resolution(self) -> None:
        digests = PageDigests()
        raster = PageRaster(10, 10, b"digest")
        digests.record(1, COMPARISON_DPI, raster, None)
        self.assertEqual(digests.get(1, COMPARISON_DPI), raster)
        self.assertIsNone(digests.get(1, MIN_COMPARISON_DPI))

    def test_policy_names_its_tolerances_and_a_difference_reports_only_measured_fields(
        self,
    ) -> None:
        exact = ComparisonPolicy.of(None)
        self.assertFalse(exact.tolerant)
        self.assertEqual(
            exact.to_details(),
            {
                "dpi": COMPARISON_DPI,
                "max_changed_pixel_ratio": 0,
                "channel_tolerance": 0,
                "text_normalization": "line endings and trailing horizontal whitespace only",
                "metadata_compared": False,
                "semantic_equivalence_proven": False,
            },
        )
        options = ComparisonOptions(channel_tolerance=2, max_changed_pixel_ratio=0.25)
        tolerant = ComparisonPolicy.of(options)
        self.assertTrue(tolerant.tolerant)
        self.assertEqual(tolerant.to_details()["max_changed_pixel_ratio"], 0.25)
        unmeasured = PageDifference(2, (10, 12), (10, 12), False)
        self.assertEqual(
            unmeasured.to_report(),
            {
                "page": 2,
                "left_pixels": (10, 12),
                "right_pixels": (10, 12),
                "page_dimensions_changed": False,
            },
        )
        self.assertTrue(unmeasured.counts_as_changed)
        counted = PageDifference(2, (10, 12), (10, 12), False, 3, 0.025, True)
        self.assertFalse(counted.counts_as_changed)
        self.assertEqual(counted.to_report()["changed_pixel_ratio"], 0.025)
        self.assertIs(counted.to_report()["within_tolerance"], True)

    async def test_pdf_inspection_reports_scope_gaps(self) -> None:
        findings = await inspect_pdf_inventory(self.left, self.root / "inspect", FakePdfRunner())
        by_rule = {item.rule: item for item in findings}
        self.assertEqual(by_rule["pdf.fonts"].details["nonembedded"], [])
        scope = by_rule["pdf.annotation_media_scope"]
        self.assertEqual((scope.severity, scope.status), ("info", "skipped"))
        self.assertIn("absence is unverified", scope.message)
        self.assertEqual(by_rule["pdf.attachments"].status, "passed")

    async def test_clean_inspection_has_no_advisory_or_blocking_findings(self) -> None:
        findings = await inspect_pdf_inventory(self.left, self.root / "inspect", FakePdfRunner())
        self.assertEqual(
            [item.rule for item in findings if item.severity != "info" and item.status != "passed"],
            [],
        )

    async def test_comparison_rejects_documents_beyond_the_rendering_cap(self) -> None:
        findings = await compare_pdfs(
            self.left, self.right, self.root / "compare", FakePdfRunner(pages_right=301)
        )
        rules = {item.rule: item for item in findings}
        self.assertNotIn("compare.rendering", rules)
        unavailable = rules["compare.unavailable"]
        self.assertEqual((unavailable.severity, unavailable.status), ("error", "inconclusive"))
        self.assertIn("Rendered comparison supports at most 300 pages", unavailable.message)

    def test_page_count_bounds_are_explicit_per_purpose(self) -> None:
        self.assertEqual(page_count({"Pages": "5000"}), 5000)
        self.assertEqual(page_count({"Pages": "300"}, maximum=300), 300)
        for fields, maximum in (({"Pages": "5001"}, 5000), ({"Pages": "301"}, 300)):
            with self.subTest(pages=fields["Pages"]), self.assertRaises(PreparationError):
                page_count(fields, maximum=maximum)
        for fields in ({"Pages": "0"}, {"Pages": "many"}, {}):
            with self.subTest(fields=fields), self.assertRaises(PreparationError):
                page_count(fields)

    def test_type3_font_detection_is_shared_and_exact(self) -> None:
        for value in ("Type 3", "Type3", "type  3", "TYPE\t3"):
            self.assertTrue(is_type3(value), value)
        for value in ("Type 1", "Type 1C", "Type 30", "CID Type 3C", "TrueType", ""):
            self.assertFalse(is_type3(value), value)

    async def test_inspection_supports_documents_beyond_the_rendering_cap(self) -> None:
        findings = await inspect_pdf_inventory(
            self.left, self.root / "inspect", ConfigurablePdfRunner(pages=301)
        )
        by_rule = {item.rule: item for item in findings}
        self.assertEqual(by_rule["pdf.pages"].details["pages"], 301)
        self.assertNotIn("pdf.inspection_unavailable", by_rule)
        self.assertEqual(by_rule["pdf.text"].status, "passed")

    async def test_missing_pdf_inspection_tool_is_blocking(self) -> None:
        findings = await inspect_pdf_inventory(
            self.left, self.root / "inspect", FakePdfRunner(missing="pdffonts")
        )
        failure = next(item for item in findings if item.rule == "pdf.fonts_unavailable")
        self.assertEqual(failure.severity, "error")
        self.assertEqual(failure.status, "inconclusive")

    async def test_missing_pdfinfo_serializes_page_limit_as_incomplete(self) -> None:
        findings = await inspect_pdf_inventory(
            self.left, self.root / "inspect", FakePdfRunner(missing="pdfinfo"), max_pages=1
        )
        serialized = json.loads(json.dumps(Report("check", findings=findings).to_dict()))
        page_limit = next(item for item in serialized["findings"] if item["code"] == "PDF001")
        self.assertEqual(page_limit["status"], "inconclusive")
        self.assertIs(page_limit["incomplete"], True)
        self.assertIn("Missing tool: pdfinfo", page_limit["message"])

    def test_pathological_page_dimensions_are_rejected_before_rendering(self) -> None:
        with self.assertRaises(PreparationError):
            parse_page_sizes("Page 1 size: 1e308 x 792 pts", 1)
        with self.assertRaises(PreparationError):
            parse_page_sizes("Page 1 size: 1000000 x 1000000 pts", 1)
        with self.assertRaises(PreparationError):
            parse_page_sizes("Page 1 size: 612 x 792 pts", 2)
        with self.assertRaises(PreparationError):
            parse_page_sizes("Page 1 size: 612 x 792 pts\nPage 1 size: 700 x 800 pts", 1)
        with self.assertRaises(PreparationError):
            parse_page_sizes("Page 1 size: .e x 792 pts", 1)


def stencil_mask_pdf() -> bytes:
    """Return a one-page PDF that paints an 8 x 8 one-bit image mask.

    ``pdfimages`` lists the mask as a stencil.
    """
    content = b"q 100 0 0 100 10 10 cm /M Do Q\n"
    objects = (
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 200 200] "
        b"/Resources << /XObject << /M 4 0 R >> >> /Contents 5 0 R >>",
        b"<< /Type /XObject /Subtype /Image /Width 8 /Height 8 /ImageMask true "
        b"/BitsPerComponent 1 /Length 8 >>\nstream\n" + bytes([0b10101010] * 8) + b"\nendstream",
        b"<< /Length " + str(len(content)).encode() + b" >>\nstream\n" + content + b"endstream",
    )
    output = bytearray(b"%PDF-1.4\n")
    offsets = []
    for number, value in enumerate(objects, 1):
        offsets.append(len(output))
        output.extend(f"{number} 0 obj\n".encode() + value + b"\nendobj\n")
    start = len(output)
    output.extend(b"xref\n0 6\n0000000000 65535 f \n")
    output.extend(b"".join(f"{offset:010} 00000 n \n".encode() for offset in offsets))
    output.extend(f"trailer\n<< /Size 6 /Root 1 0 R >>\nstartxref\n{start}\n%%EOF\n".encode())
    return bytes(output)


class PdfConstraintTests(unittest.IsolatedAsyncioTestCase):
    """The configured constraints of a PDF inspection and their inconclusive outcomes."""

    async def asyncSetUp(self) -> None:
        """Create a placeholder ``input.pdf`` in a temporary directory."""
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.pdf = self.root / "input.pdf"
        self.pdf.write_bytes(b"%PDF-test")
        self.counter = 0

    async def asyncTearDown(self) -> None:
        """Remove the temporary directory."""
        self.temporary.cleanup()

    async def inspect(self, options=None, *, runner=None, max_pages=None):
        """Inspect ``input.pdf`` in a new work directory.

        Args:
            options: The inspection options, or ``None`` for the defaults.
            runner: The runner of the tools; a default :class:`ConfigurablePdfRunner` when
                ``None``.
            max_pages: The page limit passed to :func:`inspect_pdf_inventory`.

        Returns:
            The findings by rule.
        """
        self.counter += 1
        findings = await inspect_pdf_inventory(
            self.pdf,
            self.root / f"inspection-{self.counter}",
            runner or ConfigurablePdfRunner(),
            max_pages,
            options=options,
        )
        return {item.rule: item for item in findings}

    async def test_huge_finite_dimensions_produce_incomplete_required_measurements(self) -> None:
        findings = await self.inspect(
            PdfInspectionOptions(expected_page_width_pt=612, expected_page_height_pt=792),
            runner=ConfigurablePdfRunner(outputs={"geometry": "Page 1 size: 1e308 x 792 pts\n"}),
        )
        self.assertEqual(findings["pdf.page_dimensions"].code, "PDF101")
        self.assertEqual(findings["pdf.page_dimensions"].status, "inconclusive")
        self.assertEqual(findings["pdf.page_dimensions"].severity, "error")
        self.assertIn("exceed", findings["pdf.page_dimensions"].message)
        self.assertNotIn("raster", findings["pdf.page_dimensions"].message)

    async def test_large_format_pages_are_inventoried_without_comparison_render_limits(
        self,
    ) -> None:
        # About A1: valid geometry that the comparison renders below its usual 144 DPI.
        a1 = "Page 1 size: 1684 x 2384 pts\n"
        findings = await self.inspect(
            PdfInspectionOptions(
                expected_page_width_pt=1684,
                expected_page_height_pt=2384,
                require_consistent_page_size=True,
            ),
            runner=ConfigurablePdfRunner(outputs={"geometry": a1}),
        )
        self.assertNotIn("pdf.geometry_unavailable", findings)
        self.assertEqual(findings["pdf.page_geometry"].status, "passed")
        self.assertEqual(findings["pdf.page_dimensions"].status, "passed")
        self.assertEqual(findings["pdf.page_size_consistency"].status, "passed")
        # The comparison renders large pages at the highest resolution that fits, and
        # refuses only pages too large even for the lowest one, saying why.
        a4 = parse_page_sizes("Page 1 size: 595.276 x 841.89 pts\n", 1)
        self.assertEqual(comparison_dpi(a4), COMPARISON_DPI)
        self.assertLess(comparison_dpi(parse_page_sizes(a1, 1)), COMPARISON_DPI)
        a0 = parse_page_sizes("Page 1 size: 2383.94 x 3370.39 pts\n", 1)
        dpi = comparison_dpi(a0)
        self.assertLess(dpi, COMPARISON_DPI)
        self.assertGreaterEqual(dpi, MIN_COMPARISON_DPI)
        width, height = measurement_raster_size(a0[0], dpi)
        self.assertLessEqual(width * height, MAX_RASTER_PIXELS)
        self.assertGreater(math.prod(measurement_raster_size(a0[0], dpi + 1)), MAX_RASTER_PIXELS)
        billboard = parse_page_sizes("Page 1 size: 14400 x 14400 pts\n", 1)
        with self.assertRaisesRegex(PreparationError, f"even at {MIN_COMPARISON_DPI} DPI"):
            comparison_dpi(billboard)

    async def test_page_limit_boundary_and_overflow(self) -> None:
        at_limit = await self.inspect(max_pages=2, runner=ConfigurablePdfRunner(pages=2))
        self.assertEqual(at_limit["pdf.page_limit"].status, "passed")
        overflow = await self.inspect(max_pages=1, runner=ConfigurablePdfRunner(pages=2))
        finding = overflow["pdf.page_limit"]
        self.assertEqual(finding.status, "failed")
        self.assertEqual(finding.severity, "error")
        self.assertEqual(finding.details["pages"], 2)
        self.assertEqual(finding.details["maximum"], 1)
        self.assertEqual(finding.code, "PDF001")
        self.assertEqual(overflow["pdf.pages"].status, "passed")
        unavailable = await self.inspect(
            max_pages=2, runner=ConfigurablePdfRunner(outputs={"pdfinfo": "Pages: 0\n"})
        )
        self.assertEqual(unavailable["pdf.page_limit"].status, "inconclusive")
        self.assertEqual(unavailable["pdf.page_limit"].severity, "error")

    async def test_expected_dimensions_measure_every_page_with_pdf_point_tolerance(self) -> None:
        options = PdfInspectionOptions(
            expected_page_width_pt=612, expected_page_height_pt=792, page_size_tolerance_pt=1
        )
        exact = await self.inspect(
            options,
            runner=ConfigurablePdfRunner(
                pages=2,
                outputs={"geometry": "Page 1 size: 611 x 793 pts\nPage 2 size: 613 x 791 pts\n"},
            ),
        )
        self.assertEqual(exact["pdf.page_dimensions"].status, "passed")
        wrong = await self.inspect(
            options,
            runner=ConfigurablePdfRunner(
                pages=2,
                outputs={"geometry": "Page 1 size: 612 x 792 pts\nPage 2 size: 792 x 612 pts\n"},
            ),
        )
        finding = wrong["pdf.page_dimensions"]
        self.assertEqual(finding.status, "failed")
        self.assertEqual(finding.details["differing_pages"], [2])
        self.assertIn("1/72", _detail_str(finding, "unit"))
        self.assertEqual(finding.code, "PDF101")
        missing = await self.inspect(
            options,
            runner=ConfigurablePdfRunner(
                pages=2, outputs={"geometry": "Page 1 size: 612 x 792 pts\n"}
            ),
        )
        self.assertEqual(missing["pdf.page_dimensions"].status, "inconclusive")

    async def test_page_consistency_uses_full_range_not_just_first_page(self) -> None:
        options = PdfInspectionOptions(require_consistent_page_size=True, page_size_tolerance_pt=1)
        same = await self.inspect(options, runner=ConfigurablePdfRunner(pages=3))
        self.assertEqual(same["pdf.page_size_consistency"].status, "passed")
        changed = await self.inspect(
            options,
            runner=ConfigurablePdfRunner(
                pages=3,
                outputs={
                    "geometry": (
                        "Page 1 size: 612 x 792 pts\nPage 2 size: 611 x 792 pts\n"
                        "Page 3 size: 613 x 792 pts\n"
                    )
                },
            ),
        )
        finding = changed["pdf.page_size_consistency"]
        self.assertEqual(finding.status, "failed")
        self.assertEqual(finding.details["range_pt"], (2.0, 0.0))
        self.assertEqual(finding.code, "PDF102")

    async def test_image_resolution_checks_both_axes_and_repeated_placements(self) -> None:
        options = PdfInspectionOptions(min_image_dpi=300)
        header = (
            "page num type width height color comp bpc enc interp object ID "
            "x-ppi y-ppi size ratio\n---\n"
        )
        boundary = header + "1 0 image 600 600 rgb 3 8 image no 4 0 300 300 10K 2%\n"
        good = await self.inspect(
            options, runner=ConfigurablePdfRunner(outputs={"pdfimages": boundary})
        )
        self.assertEqual(good["pdf.image_resolution"].status, "passed")
        unequal = boundary + "2 1 image 600 600 rgb 3 8 image no 4 0 600 299 10K 2%\n"
        bad = await self.inspect(
            options, runner=ConfigurablePdfRunner(pages=2, outputs={"pdfimages": unequal})
        )
        finding = bad["pdf.image_resolution"]
        self.assertEqual(finding.status, "failed")
        below = _detail_list(finding, "below_minimum")
        self.assertEqual(below[0]["page"], 2)
        self.assertEqual(below[0]["y_dpi"], 299)
        self.assertEqual(finding.details["inspected_placements"], 2)
        self.assertEqual(finding.code, "PDF103")
        unknown = await self.inspect(
            options,
            runner=ConfigurablePdfRunner(outputs={"pdfimages": boundary.replace("300 300", "0 0")}),
        )
        self.assertEqual(unknown["pdf.image_resolution"].status, "inconclusive")
        vector_only = await self.inspect(
            options, runner=ConfigurablePdfRunner(outputs={"pdfimages": header})
        )
        self.assertEqual(vector_only["pdf.image_resolution"].status, "passed")
        self.assertEqual(vector_only["pdf.image_resolution"].details["inspected_placements"], 0)

    async def test_stencil_masks_are_measured_like_other_raster_placements(self) -> None:
        header = (
            "page num type width height color comp bpc enc interp object ID "
            "x-ppi y-ppi size ratio\n---\n"
        )
        # A row copied from pdfimages -list for a 1-bit /ImageMask image.
        stencil = "1 0 stencil 8 8 - 1 1 image no 4 0 6 6 8B 100%\n"
        for options in (PdfInspectionOptions(), PdfInspectionOptions(min_image_dpi=300)):
            findings = await self.inspect(
                options, runner=ConfigurablePdfRunner(outputs={"pdfimages": header + stencil})
            )
            with self.subTest(options=options):
                self.assertNotIn("pdf.images_unavailable", findings)
                self.assertEqual(
                    _detail_list(findings["pdf.images"], "images")[0]["type"], "stencil"
                )
        low = (
            await self.inspect(
                PdfInspectionOptions(min_image_dpi=300),
                runner=ConfigurablePdfRunner(outputs={"pdfimages": header + stencil}),
            )
        )["pdf.image_resolution"]
        self.assertEqual(low.status, "failed")
        self.assertEqual(_detail_list(low, "below_minimum")[0]["type"], "stencil")

    async def test_inline_image_rows_are_measured_like_other_placements(self) -> None:
        # The cas-dc template stopped the run with exit 4: its inline rows have 15 values.
        runner = ConfigurablePdfRunner(
            pages=CAS_DC_PAGES, outputs={"pdfimages": CAS_DC_IMAGE_INVENTORY}
        )
        findings = await self.inspect(PdfInspectionOptions(), runner=runner)
        self.assertNotIn("pdf.images_unavailable", findings)
        images = _detail_list(findings["pdf.images"], "images")
        self.assertEqual([image["number"] for image in images], [0, 1, 2, 3, 4, 5])
        self.assertEqual(images[4], images[4] | {"page": 6, "type": "stencil", "x_dpi": 1.0})

    async def test_a_short_row_that_is_not_inline_still_stops_the_image_inventory(self) -> None:
        header, rule, *rows = CAS_DC_IMAGE_INVENTORY.splitlines()
        short = rows[0].replace("  23  0 ", "  23 ")  # object without its ID
        for row in (short, rows[4].replace("[inline]", "[object]")):
            runner = ConfigurablePdfRunner(
                pages=CAS_DC_PAGES, outputs={"pdfimages": f"{header}\n{rule}\n{row}\n"}
            )
            findings = await self.inspect(PdfInspectionOptions(min_image_dpi=300), runner=runner)
            with self.subTest(row=row):
                unavailable = findings["pdf.images_unavailable"]
                self.assertIn("unrecognized image inventory row", unavailable.message)
                self.assertEqual(findings["pdf.image_resolution"].status, "inconclusive")

    @live_test("Opt-in live PDF tools")
    async def test_live_pdfimages_inventory_accepts_a_real_stencil_mask(self) -> None:
        self.pdf.write_bytes(stencil_mask_pdf())
        findings = await inspect_pdf_inventory(
            self.pdf,
            self.root / "live-stencil",
            ToolRunner(RuntimeLimits(timeout_seconds=30, max_memory_mb=512)),
            options=PdfInspectionOptions(min_image_dpi=1),
            budget=ResourceBudget(2, 512),
        )
        rules = {item.rule: item for item in findings}
        self.assertNotIn("pdf.images_unavailable", rules)
        self.assertEqual(_detail_list(rules["pdf.images"], "images")[0]["type"], "stencil")
        self.assertEqual(rules["pdf.image_resolution"].status, "passed")

    async def test_font_embedding_violation_changes_status_and_zero_fonts_are_inconclusive(
        self,
    ) -> None:
        options = PdfInspectionOptions(require_embedded_fonts=True)
        good = await self.inspect(options)
        self.assertEqual(good["pdf.font_embedding"].status, "passed")
        header = "name type encoding emb sub uni object ID\n---\n"
        bad = await self.inspect(
            options,
            runner=ConfigurablePdfRunner(
                outputs={"pdffonts": header + "Test Type 1 Builtin no no no 3 0\n"}
            ),
        )
        finding = bad["pdf.font_embedding"]
        self.assertEqual(finding.status, "failed")
        self.assertEqual(finding.details["nonembedded"], ["Test"])
        self.assertEqual(finding.code, "PDF104")
        self.assertEqual(bad["pdf.fonts"].status, "failed")
        self.assertEqual(bad["pdf.fonts"].severity, "warning")
        empty = await self.inspect(
            options, runner=ConfigurablePdfRunner(outputs={"pdffonts": header, "pdftotext": "\f"})
        )
        self.assertEqual(empty["pdf.font_embedding"].status, "inconclusive")
        self.assertEqual(empty["pdf.text"].status, "inconclusive")
        self.assertEqual(empty["pdf.text"].details["pages_without_text"], [1])

    async def test_forbidden_type3_font_policy_detects_only_type3(self) -> None:
        options = PdfInspectionOptions(forbid_type3_fonts=True)
        good = await self.inspect(options)
        self.assertEqual(good["pdf.type3_fonts"].status, "passed")
        fonts = (
            "name type encoding emb sub uni object ID\n---\nBitmap Type 3 Custom yes no no 7 0\n"
        )
        bad = await self.inspect(options, runner=ConfigurablePdfRunner(outputs={"pdffonts": fonts}))
        finding = bad["pdf.type3_fonts"]
        self.assertEqual(finding.status, "failed")
        self.assertEqual(_detail_list(finding, "type3_fonts")[0]["name"], "Bitmap")
        self.assertEqual(finding.code, "PDF105")

    async def test_encryption_policy_uses_explicit_reported_feature(self) -> None:
        options = PdfInspectionOptions(forbid_encryption=True)
        good = await self.inspect(options)
        self.assertEqual(good["pdf.encryption_policy"].status, "passed")
        bad = await self.inspect(
            options,
            runner=ConfigurablePdfRunner(
                outputs={"pdfinfo": "Pages: 1\nEncrypted: yes (print:yes copy:no)\n"}
            ),
        )
        finding = bad["pdf.encryption_policy"]
        self.assertEqual(finding.status, "failed")
        self.assertEqual(finding.severity, "error")
        self.assertIn("copy:no", _detail_str(finding, "value"))
        self.assertEqual(finding.code, "PDF106")

    async def test_forms_policy_detects_acroform_and_xfa(self) -> None:
        options = PdfInspectionOptions(forbid_forms=True)
        good = await self.inspect(options)
        self.assertEqual(good["pdf.forms_policy"].status, "passed")
        for form in ("AcroForm", "XFA"):
            bad = await self.inspect(
                options,
                runner=ConfigurablePdfRunner(outputs={"pdfinfo": f"Pages: 1\nForm: {form}\n"}),
            )
            finding = bad["pdf.forms_policy"]
            self.assertEqual(finding.status, "failed")
            self.assertEqual(finding.details["value"], form)
            self.assertEqual(finding.code, "PDF107")

    async def test_javascript_policy_requires_explicit_reported_value(self) -> None:
        options = PdfInspectionOptions(forbid_javascript=True)
        good = await self.inspect(options)
        self.assertEqual(good["pdf.javascript_policy"].status, "passed")
        bad = await self.inspect(
            options,
            runner=ConfigurablePdfRunner(outputs={"pdfinfo": "Pages: 1\nJavaScript: yes\n"}),
        )
        finding = bad["pdf.javascript_policy"]
        self.assertEqual(finding.status, "failed")
        self.assertEqual(finding.details["value"], "yes")
        self.assertEqual(finding.code, "PDF108")
        unknown = await self.inspect(
            options,
            runner=ConfigurablePdfRunner(outputs={"pdfinfo": "Pages: 1\nJavaScript: unknown\n"}),
        )
        self.assertEqual(unknown["pdf.javascript_policy"].status, "inconclusive")
        self.assertEqual(unknown["pdf.javascript_policy"].severity, "error")

    async def test_attachments_policy_counts_embedded_files(self) -> None:
        options = PdfInspectionOptions(forbid_attachments=True)
        good = await self.inspect(options)
        self.assertEqual(good["pdf.attachments_policy"].status, "passed")
        bad = await self.inspect(
            options,
            runner=ConfigurablePdfRunner(
                outputs={"pdfdetach": "1 embedded files\n1: supplement.dat\n"}
            ),
        )
        finding = bad["pdf.attachments_policy"]
        self.assertEqual(finding.status, "failed")
        self.assertEqual(finding.details["count"], 1)
        self.assertEqual(finding.code, "PDF109")
        incomplete = await self.inspect(
            options, runner=ConfigurablePdfRunner(outputs={"pdfdetach": "1 embedded files\n"})
        )
        self.assertEqual(incomplete["pdf.attachments_policy"].status, "inconclusive")

    async def test_accessibility_exception_needs_an_associated_mathml_filespec(self) -> None:
        mathml_opts = PdfInspectionOptions(
            forbid_attachments=True, allow_accessibility_associated_files=True
        )
        inventory = "1 embedded files\n1: eq-001-mathml.xml\n"
        document = json.loads(object_json())
        objects = document["qpdf"][1]
        catalog = objects["obj:1 0 R"]["value"]
        catalog["/Names"] = {"/EmbeddedFiles": {"/Names": ["u:equation", "4 0 R"]}}
        catalog["/StructTreeRoot"] = "8 0 R"
        objects["obj:8 0 R"] = {"value": {"/Type": "/StructTreeRoot", "/K": "6 0 R"}}
        objects["obj:4 0 R"] = {
            "value": {
                "/Type": "/Filespec",
                "/UF": "u:eq-001-mathml.xml",
                "/AFRelationship": "/Supplement",
                "/EF": {"/F": "5 0 R"},
            }
        }
        objects["obj:5 0 R"] = {
            "stream": {"dict": {"/Type": "/EmbeddedFile", "/Subtype": "/application/mathml+xml"}}
        }
        objects["obj:6 0 R"] = {
            "value": {"/Type": "/StructElem", "/S": "/Formula", "/AF": ["4 0 R"], "/P": "8 0 R"}
        }
        exempt = await self.inspect(
            mathml_opts,
            runner=ConfigurablePdfRunner(
                outputs={"pdfdetach": inventory, "qpdf": json.dumps(document)}
            ),
        )
        self.assertEqual(exempt["pdf.attachments_policy"].status, "passed")
        self.assertEqual(
            exempt["pdf.attachments_policy"].details["exempt_associated_files"],
            ["eq-001-mathml.xml"],
        )
        duplicates = await self.inspect(
            mathml_opts,
            runner=ConfigurablePdfRunner(
                outputs={
                    "pdfdetach": "2 embedded files\n1: eq-001-mathml.xml\n2: eq-001-mathml.xml\n",
                    "qpdf": json.dumps(document),
                }
            ),
        )
        self.assertEqual(duplicates["pdf.attachments_policy"].status, "inconclusive")
        objects["obj:7 0 R"] = objects["obj:4 0 R"]
        for owner, key, value in (
            (catalog, "/StructTreeRoot", None),
            (catalog, "/Names", {"/EmbeddedFiles": {"/Names": ["u:x", "4 0 R", "u:y", "7 0 R"]}}),
            (catalog, "/Names", {}),
            (objects["obj:6 0 R"]["value"], "/AF", None),
            (objects["obj:6 0 R"]["value"], "/AF", []),
            (objects["obj:6 0 R"]["value"], "/AF", ["7 0 R"]),
            (objects["obj:6 0 R"]["value"], "/S", "/Figure"),
            (objects["obj:4 0 R"]["value"], "/AFRelationship", "/Data"),
            (objects["obj:4 0 R"]["value"], "/UF", "u:other.xml"),
            (objects["obj:4 0 R"]["value"], "/UF", "b:6571"),
            (objects["obj:4 0 R"]["value"], "/EF", {}),
            (objects["obj:4 0 R"]["value"], "/EF", {"/F": "5 0 R", "/UF": "99 0 R"}),
            (objects["obj:4 0 R"]["value"], "/EF", {"/F": {"/Type": "/EmbeddedFile"}}),
            (objects["obj:5 0 R"]["stream"]["dict"], "/Subtype", "/application/zip"),
            (objects, "obj:5 0 R", {"value": objects["obj:5 0 R"]["stream"]["dict"]}),
        ):
            with self.subTest(key=key, value=value):
                original = owner[key]
                owner[key] = value
                result = await self.inspect(
                    mathml_opts,
                    runner=ConfigurablePdfRunner(
                        outputs={"pdfdetach": inventory, "qpdf": json.dumps(document)}
                    ),
                )
                owner[key] = original
                finding = result["pdf.attachments_policy"]
                self.assertEqual(finding.status, "inconclusive")
                self.assertTrue(finding.incomplete)
                self.assertEqual(finding.details["exempt_associated_files"], [])

    async def test_unavailable_qpdf_is_identified_without_losing_the_attachment_list(self) -> None:
        inventory = "1 embedded files\n1: formula.xml\n"
        runner = ConfigurablePdfRunner(outputs={"pdfdetach": inventory})
        original = runner.tool_version

        async def probe(argv, work):
            if argv[0] == "qpdf":
                raise ToolUnavailableError("No qpdf", "qpdf")
            return await original(argv, work)

        with patch.object(runner, "tool_version", side_effect=probe):
            findings = await self.inspect(
                PdfInspectionOptions(
                    forbid_attachments=True, allow_accessibility_associated_files=True
                ),
                runner=runner,
            )
        policy = findings["pdf.attachments_policy"]
        self.assertEqual(policy.status, "inconclusive")
        self.assertEqual(policy.details["missing_tools"], ["qpdf"])
        self.assertEqual(findings["pdf.attachments"].details["inventory"], inventory)

    async def test_ambiguous_attachment_rows_never_authorize_exemptions(self) -> None:
        for row in ("1:  ", "2: skipped.xml", "unlabelled.xml"):
            with self.subTest(row=row):
                result = await self.inspect(
                    PdfInspectionOptions(
                        forbid_attachments=True, allow_accessibility_associated_files=True
                    ),
                    runner=ConfigurablePdfRunner(
                        outputs={"pdfdetach": f"1 embedded files\n{row}\n"}
                    ),
                )
                self.assertEqual(result["pdf.attachments_policy"].status, "inconclusive")
                self.assertTrue(result["pdf.attachments_policy"].incomplete)

    async def test_filename_alone_never_exempts_an_attachment(self) -> None:
        options = PdfInspectionOptions(
            forbid_attachments=True, allow_accessibility_associated_files=True
        )
        for inventory in ("0 embedded files\n", "1 embedded files\n1: notes.txt\n"):
            runner = ConfigurablePdfRunner(outputs={"pdfdetach": inventory})
            await self.inspect(options, runner=runner)
            self.assertNotIn("qpdf", {argv[0] for argv, *_ in runner.calls})
        for name in ("eq-mathml.xml", "equation.mml", "data.mathml", "unverified.xml"):
            with self.subTest(name=name):
                findings = await self.inspect(
                    options,
                    runner=ConfigurablePdfRunner(
                        outputs={"pdfdetach": f"1 embedded files\n1: {name}\n"}, missing="qpdf"
                    ),
                )
                policy = findings["pdf.attachments_policy"]
                self.assertEqual(policy.status, "inconclusive")
                self.assertTrue(policy.incomplete)
                self.assertEqual(policy.details["unverified_xml_files"], [name])
                self.assertEqual(findings["pdf.attachments"].status, "passed")
        mixed = await self.inspect(
            options,
            runner=ConfigurablePdfRunner(
                outputs={"pdfdetach": "2 embedded files\n1: eq.mml\n2: data.zip\n", "qpdf": "{}"}
            ),
        )
        policy = mixed["pdf.attachments_policy"]
        self.assertEqual(policy.status, "failed")
        self.assertTrue(policy.incomplete)
        self.assertEqual(policy.details["disallowed_count"], 1)

    async def test_each_configured_policy_is_inconclusive_when_pdfinfo_is_unavailable(self) -> None:
        options = PdfInspectionOptions(
            expected_page_width_pt=612,
            expected_page_height_pt=792,
            require_consistent_page_size=True,
            min_image_dpi=300,
            require_embedded_fonts=True,
            forbid_type3_fonts=True,
            forbid_encryption=True,
            forbid_forms=True,
            forbid_javascript=True,
            forbid_attachments=True,
        )
        findings = await self.inspect(
            options, max_pages=2, runner=ConfigurablePdfRunner(missing="pdfinfo")
        )
        rules = {
            "pdf.page_limit",
            "pdf.page_dimensions",
            "pdf.page_size_consistency",
            "pdf.image_resolution",
            "pdf.font_embedding",
            "pdf.type3_fonts",
            "pdf.encryption_policy",
            "pdf.forms_policy",
            "pdf.javascript_policy",
            "pdf.attachments_policy",
        }
        for rule in rules:
            with self.subTest(rule=rule):
                self.assertEqual(findings[rule].status, "inconclusive")
                self.assertEqual(findings[rule].severity, "error")
        self.assertNotIn("pdf.pages", findings)

    async def test_empty_or_malformed_inventory_output_is_not_a_policy_pass(self) -> None:
        for tool, options, rule in (
            ("pdffonts", PdfInspectionOptions(require_embedded_fonts=True), "pdf.font_embedding"),
            ("pdfimages", PdfInspectionOptions(min_image_dpi=300), "pdf.image_resolution"),
            ("pdfdetach", PdfInspectionOptions(forbid_attachments=True), "pdf.attachments_policy"),
        ):
            for output in ("", "unrecognized rows\n"):
                with self.subTest(tool=tool, output=output):
                    result = await self.inspect(
                        options, runner=ConfigurablePdfRunner(outputs={tool: output})
                    )
                    self.assertEqual(result[rule].status, "inconclusive")
                    self.assertEqual(result[rule].severity, "error")

    async def test_unconfigured_constraints_do_not_report_compliance(self) -> None:
        findings = await self.inspect()
        self.assertNotIn("pdf.page_limit", findings)
        self.assertNotIn("pdf.font_embedding", findings)
        self.assertNotIn("pdf.image_resolution", findings)
        self.assertNotIn("pdf.forms_policy", findings)
        self.assertEqual(findings["pdf.fonts"].status, "passed")

    async def test_partial_text_extraction_is_not_a_readability_pass(self) -> None:
        findings = await self.inspect(
            runner=ConfigurablePdfRunner(pages=2, outputs={"pdftotext": "Only one page\f"})
        )
        self.assertEqual(findings["pdf.text_unavailable"].status, "inconclusive")
        self.assertNotIn("pdf.text", findings)

    def test_invalid_pdf_constraint_values_are_rejected(self) -> None:
        cases: tuple[dict[str, Any], ...] = (
            {"expected_page_width_pt": 612},
            {"min_image_dpi": 0},
            {"min_image_dpi": float("nan")},
            {"page_size_tolerance_pt": -1},
            {"page_size_tolerance_pt": float("inf")},
            {"forbid_forms": "yes"},
            {"max_image_aspect_distortion": 1.0},
            {"min_pdf_version": "bad"},
            {"min_pdf_version": "1.7", "max_pdf_version": "1.4"},
            {"min_image_dpi": 300, "max_image_dpi": 150},
            {"max_image_bpc": 0},
            {"max_image_bytes": 0},
        )
        for values in cases:
            with self.subTest(values=values), self.assertRaises(PreparationError):
                PdfInspectionOptions(**values)

    async def test_unicode_map_subsetting_and_font_family_policies(self) -> None:
        header = "name type encoding emb sub uni object ID\n---\n"
        clean_fonts = (
            header
            + "ABCDEF+TimesNewRoman TrueType WinAnsi yes yes yes 10 0\n"
            + "GHIJKL+CMSY10 Type 1 Builtin yes yes no 11 0\n"
        )
        options = PdfInspectionOptions(
            require_unicode_maps=True,
            require_subset_fonts=True,
            allowed_font_families=("TimesNewRoman", "CMSY"),
            forbidden_font_families=("Helvetica",),
        )
        good = await self.inspect(
            options, runner=ConfigurablePdfRunner(outputs={"pdffonts": clean_fonts})
        )
        self.assertEqual(good["pdf.unicode_maps"].status, "passed")
        self.assertEqual(good["pdf.unicode_maps"].details["exempt_math_fonts"], ["GHIJKL+CMSY10"])
        self.assertEqual(good["pdf.font_subsetting"].status, "passed")
        self.assertEqual(good["pdf.font_family_policy"].status, "passed")

        bad_fonts = (
            header
            + "ABCDEF+Helvetica Type 1 Custom yes no no 10 0\n"
            + "Bitmap Type 3 Custom yes no no 11 0\n"
        )
        bad = await self.inspect(
            options, runner=ConfigurablePdfRunner(outputs={"pdffonts": bad_fonts})
        )
        self.assertEqual(
            (bad["pdf.unicode_maps"].code, bad["pdf.unicode_maps"].status), ("PDF110", "failed")
        )
        self.assertEqual(
            (bad["pdf.font_subsetting"].code, bad["pdf.font_subsetting"].status),
            ("PDF111", "failed"),
        )
        # Type 3 is exempt from subsetting; Helvetica is not.
        self.assertEqual(len(_detail_list(bad["pdf.font_subsetting"], "unsubset_fonts")), 1)
        self.assertEqual(
            (bad["pdf.font_family_policy"].code, bad["pdf.font_family_policy"].status),
            ("PDF112", "failed"),
        )

        # Empty font inventory stays inconclusive for all three font policies.
        empty = await self.inspect(
            options, runner=ConfigurablePdfRunner(outputs={"pdffonts": header})
        )
        for rule in ("pdf.unicode_maps", "pdf.font_subsetting", "pdf.font_family_policy"):
            self.assertEqual(empty[rule].status, "inconclusive")

    @clean_case("PDF116")
    async def test_pdf_version_and_garbled_text_checks(self) -> None:
        options = PdfInspectionOptions(min_pdf_version="1.4", max_pdf_version="1.7")
        good = await self.inspect(
            options,
            runner=ConfigurablePdfRunner(
                outputs={"pdfinfo": "Pages: 1\nPDF version: 1.5\n", "pdftotext": "Clean prose.\f"}
            ),
        )
        self.assertEqual(
            (good["pdf.version_policy"].code, good["pdf.version_policy"].status),
            ("PDF113", "passed"),
        )
        self.assertNotIn("pdf.garbled_text", good)

        bad = await self.inspect(
            options,
            runner=ConfigurablePdfRunner(
                outputs={
                    "pdfinfo": "Pages: 1\nPDF version: 2.0\n",
                    "pdftotext": "Corrupted \ufffd text \x07 here.\f",
                }
            ),
        )
        self.assertEqual(
            (bad["pdf.version_policy"].code, bad["pdf.version_policy"].status), ("PDF113", "failed")
        )
        self.assertEqual(
            (bad["pdf.garbled_text"].code, bad["pdf.garbled_text"].status), ("PDF116", "failed")
        )
        self.assertEqual(bad["pdf.garbled_text"].severity, "warning")

        missing_ver = await self.inspect(
            options, runner=ConfigurablePdfRunner(outputs={"pdfinfo": "Pages: 1\n"})
        )
        self.assertEqual(missing_ver["pdf.version_policy"].status, "inconclusive")

    async def test_pdf_version_checks_one_sided_limits_independently(self) -> None:
        for options in (
            PdfInspectionOptions(min_pdf_version="1.7"),
            PdfInspectionOptions(max_pdf_version="1.5"),
        ):
            with self.subTest(options=options):
                result = await self.inspect(
                    options,
                    runner=ConfigurablePdfRunner(
                        outputs={"pdfinfo": "Pages: 1\nPDF version: 1.6\n"}
                    ),
                )
                self.assertEqual(result["pdf.version_policy"].status, "failed")

    async def test_unavailable_raster_metrics_are_counted_beyond_the_sample(self) -> None:
        header = (
            "page num type width height color comp bpc enc interp object ID "
            "x-ppi y-ppi size ratio\n---\n"
        )
        rows = "".join(
            f"1 {i} image 600 600 rgb 3 - jpeg no {i + 10} 0 0 300 - 12%\n" for i in range(12)
        )
        result = await self.inspect(
            PdfInspectionOptions(
                max_image_aspect_distortion=1.1,
                max_image_bpc=8,
                max_image_bytes=1024,
                max_image_dpi=600,
            ),
            runner=ConfigurablePdfRunner(outputs={"pdfimages": header + rows}),
        )
        for rule in ("pdf.image_encoding_policy", "pdf.image_aspect_distortion"):
            self.assertEqual(result[rule].status, "inconclusive")
            self.assertTrue(result[rule].incomplete)
        policy = result["pdf.image_encoding_policy"]
        self.assertEqual(policy.details["unmeasured_count"], 12)
        reported = _detail_list(policy, "unmeasured")
        self.assertLess(len(reported), 12)
        self.assertEqual(reported[0]["missing_metrics"], ["bpc", "size", "dpi"])

    async def test_image_aspect_distortion_encoding_and_mask_exclusion(self) -> None:
        header = (
            "page num type width height color comp bpc enc interp object ID "
            "x-ppi y-ppi size ratio\n---\n"
        )
        clean_rows = (
            header
            + "1 0 image 600 600 rgb 3 8 jpeg no 10 0 300 300 45K 12%\n"
            + "1 1 smask 64 64 gray 1 8 image no 11 0 72 144 4K 10%\n"
        )
        options = PdfInspectionOptions(
            min_image_dpi=300,
            exclude_image_masks=True,
            max_image_aspect_distortion=1.05,
            forbidden_image_encodings=("jbig2", "jpx"),
            max_image_bpc=8,
            max_image_bytes=100_000,
            max_image_dpi=600,
        )
        good = await self.inspect(
            options, runner=ConfigurablePdfRunner(outputs={"pdfimages": clean_rows})
        )
        self.assertEqual(good["pdf.image_resolution"].status, "passed")
        self.assertFalse(good["pdf.image_resolution"].details["includes_masks"])
        self.assertEqual(
            (good["pdf.image_aspect_distortion"].code, good["pdf.image_aspect_distortion"].status),
            ("PDF114", "passed"),
        )
        self.assertEqual(
            (good["pdf.image_encoding_policy"].code, good["pdf.image_encoding_policy"].status),
            ("PDF115", "passed"),
        )
        first = _detail_list(good["pdf.images"], "images")[0]
        self.assertEqual(first["encoding"], "jpeg")
        self.assertEqual(first["bpc"], 8)
        self.assertEqual(first["size_bytes"], 45 * 1024)

        bad_rows = header + "1 0 image 600 600 rgb 3 16 jbig2 no 10 0 300 900 2.5M 50%\n"
        bad = await self.inspect(
            options, runner=ConfigurablePdfRunner(outputs={"pdfimages": bad_rows})
        )
        self.assertEqual(bad["pdf.image_aspect_distortion"].status, "failed")
        self.assertEqual(bad["pdf.image_encoding_policy"].status, "failed")
        reasons = _detail_list(bad["pdf.image_encoding_policy"], "violations")[0]["reasons"]
        self.assertEqual(len(reasons), 4)


if __name__ == "__main__":
    unittest.main()
