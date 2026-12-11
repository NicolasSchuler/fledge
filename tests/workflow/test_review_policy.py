"""Review decisions: suppressions, accepted exceptions and what they may not waive."""

from __future__ import annotations

import tempfile
import unittest
from dataclasses import FrozenInstanceError, replace
from pathlib import Path
from typing import Any
from unittest.mock import patch

from latexprep.checks.pdf.inventory import PdfInspectionOptions, inspect_pdf_inventory
from latexprep.checks.pdf.measurements import measure_pdf_policies
from latexprep.checks.submission._scan_findings import ScanLimits
from latexprep.checks.submission.bundle_checks import check_bundle_policies, check_pdf_identity
from latexprep.checks.submission.image_metadata import check_image_metadata
from latexprep.checks.submission.image_metadata_decoders import ImageScanLimits
from latexprep.core.errors import PreparationError
from latexprep.core.file_safety import read_regular_file
from latexprep.core.findings import Finding
from latexprep.core.measurement_findings import MAX_SAMPLES, heuristic_finding, measurement_finding
from latexprep.core.options.metadata_privacy import MetadataPrivacyOptions
from latexprep.core.options.option_config import read_options
from latexprep.core.options.pdf_check_options import PdfCheckOptions
from latexprep.core.options.submission_options import SubmissionOptions
from latexprep.core.report import Outcome, Report
from latexprep.workflow.review_policy import (
    ReportingOptions,
    ReviewRule,
    apply_reviews,
    has_unaccepted_blockers,
    review_marker,
    reviewed_findings,
)
from tests.pdf_fakes import ConfigurablePdfRunner, DetailRunner, geometry


class MeasurementReviewTests(unittest.IsolatedAsyncioTestCase):
    """Exercise the review gate with measurements from actual check producers."""

    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.pdf = self.root / "paper.pdf"
        self.pdf.write_bytes(b"%PDF-fixture")
        self.sequence = 0

    async def text_size(self, first: str, second: str) -> Finding:
        """Resolve ambiguous Poppler sizes with the given MuPDF spans on each page."""
        xml = "".join(
            f'<page number="{page}" width="612" height="792"><fontspec id="0" size="10"/>'
            '<text top="100" left="100" width="50" height="10" font="0">Body</text></page>'
            for page in (1, 2)
        )
        trace = "".join(
            f'<page number="{page}"><fill_text transform="1 0 0 -1 0 792">{spans}'
            "</fill_text></page>"
            for page, spans in enumerate((first, second), 1)
        )
        runner = DetailRunner(
            info="Pages: 2\n",
            geometry=geometry(pages=2),
            xml=f"<pdf2xml>{xml}</pdf2xml>",
            trace=f"<document>{trace}</document>",
        )
        self.sequence += 1
        (finding,) = await measure_pdf_policies(
            self.pdf,
            self.root / f"inspect-{self.sequence}",
            runner,
            options=PdfCheckOptions(min_text_size_pt=10),
        )
        return finding

    async def test_exact_sizes_retain_violations_after_the_display_limit(self) -> None:
        small = '<span trm="9.9 0 0 9.9"/>'
        finding = await self.text_size(small * MAX_SAMPLES, small)
        self.assertEqual(finding.status, "failed")
        self.assertEqual(finding.details["violation_count"], MAX_SAMPLES + 1)
        self.assertEqual(finding.details["affected_pages"], [1, 2])
        self.assertTrue(finding.incomplete)
        samples = finding.details["violations"]
        assert isinstance(samples, list)
        self.assertEqual(len(samples), MAX_SAMPLES)
        review = ReviewRule("PDF202", "Reviewed page one", page_start=1)
        options = ReportingOptions(accepted_exceptions=(review,))
        self.assertTrue(has_unaccepted_blockers([finding], options))
        global_review = ReportingOptions(accepted_exceptions=(ReviewRule("PDF202", "Reviewed"),))
        self.assertTrue(has_unaccepted_blockers([finding], global_review))
        complete = await self.text_size(small * MAX_SAMPLES, '<span trm="10 0 0 10"/>')
        self.assertFalse(complete.incomplete)
        self.assertFalse(has_unaccepted_blockers([complete], options))

    def test_total_violations_survives_an_empty_sample(self) -> None:
        finding = measurement_finding("pdf.rendered_text_size", "Sizes", [], total_violations=3)
        self.assertEqual(finding.status, "failed")
        self.assertTrue(finding.is_blocking)
        self.assertTrue(finding.incomplete)
        self.assertEqual(finding.details["violation_count"], 3)

    async def test_partial_trace_cannot_clear_a_page_or_waive_a_known_violation(self) -> None:
        good = '<span trm="10 0 0 10"/>'
        for first, second, status in (
            (good, "", "inconclusive"),
            (good, good + "<span/>", "inconclusive"),
            ('<span trm="9.9 0 0 9.9"/>', "", "failed"),
        ):
            with self.subTest(first=first, second=second):
                finding = await self.text_size(first, second)
                self.assertEqual(finding.status, status)
                self.assertTrue(finding.incomplete)
                self.assertEqual(finding.details["unmeasured_pages"], [2])
                options = ReportingOptions(accepted_exceptions=(ReviewRule("PDF202", "Reviewed"),))
                self.assertTrue(has_unaccepted_blockers([finding], options))

    async def test_missing_image_metric_blocks_an_exception_even_on_a_violating_row(self) -> None:
        header = (
            "page num type width height color comp bpc enc interp object ID "
            "x-ppi y-ppi size ratio\n---\n"
        )
        for size in ("-", "45K"):
            with self.subTest(size=size):
                rows = header + f"1 0 image 600 600 rgb 3 8 jbig2 no 10 0 300 300 {size} 12%\n"
                if size != "-":
                    rows += "1 1 image 600 600 rgb 3 8 jpeg no 11 0 300 300 - 12%\n"
                findings = await inspect_pdf_inventory(
                    self.pdf,
                    self.root / f"inspect-{size}",
                    ConfigurablePdfRunner(outputs={"pdfimages": rows}),
                    options=PdfInspectionOptions(
                        max_image_bytes=100000, forbidden_image_encodings=("jbig2",)
                    ),
                )
                finding = next(item for item in findings if item.code == "PDF115")
                self.assertEqual(finding.status, "failed")
                self.assertTrue(finding.incomplete)
                self.assertTrue(finding.details["unmeasured"])
                options = ReportingOptions(accepted_exceptions=(ReviewRule("PDF115", "Reviewed"),))
                self.assertTrue(has_unaccepted_blockers([finding], options))

    def test_partial_figure_scan_keeps_matches_and_prevents_path_suppression(self) -> None:
        (self.root / "figure.svg").write_text("<svg><title>Alice /home/alice/a.svg</title></svg>")
        (self.root / "broken.png").write_bytes(b"invalid")
        terms, paths = check_image_metadata(
            self.root,
            MetadataPrivacyOptions(image_identity_terms=("Alice",)),
            report_home_paths=True,
        )
        for finding in (terms, paths):
            self.assertEqual(finding.status, "failed")
            self.assertTrue(finding.incomplete)
            self.assertTrue(finding.details["incomplete"])
        options = ReportingOptions(suppressions=(ReviewRule("PRV104", "Reviewed"),))
        reviewed = reviewed_findings([paths], options)
        self.assertNotIn("review", reviewed[0].details)
        self.assertEqual(reviewed[-1].rule, "report.review_ineligible")

    def test_only_the_capped_figure_result_is_incomplete(self) -> None:
        (self.root / "figure.svg").write_text(
            "<svg><title>Alice /home/alice/a.svg</title><desc>/home/alice/b.svg</desc></svg>"
        )
        terms, paths = check_image_metadata(
            self.root,
            MetadataPrivacyOptions(image_identity_terms=("Alice /home",)),
            ImageScanLimits(max_matches=1),
            report_home_paths=True,
        )
        self.assertEqual(terms.status, "failed")
        self.assertFalse(terms.incomplete)
        self.assertEqual(paths.details["match_count"], 2)
        self.assertTrue(paths.incomplete)
        options = ReportingOptions(suppressions=(ReviewRule("PRV104", "Reviewed"),))
        self.assertEqual(reviewed_findings([paths], options)[-1].rule, "report.review_ineligible")


class ReviewTests(unittest.TestCase):
    """Review rules: their validation, their scopes and the findings they may not waive."""

    def finding(self, **changes):
        """Return a failed ``pdf.rendered_text_size`` error on page 4 of ``paper.pdf``.

        The finding belongs to the ``final`` stage of ``main.tex``.

        Args:
            **changes: Fields of the :class:`Finding` that replace those described above.

        Returns:
            The finding.
        """
        finding = Finding(
            "pdf.rendered_text_size",
            "Caption text is small",
            severity="error",
            status="failed",
            path="paper.pdf",
            details={"stage": "final", "document": "main.tex", "page": 4},
        )
        return replace(finding, **changes)

    def test_reason_code_and_scopes_are_validated_and_frozen(self):
        invalid_options: tuple[dict[str, Any], ...] = (
            {"reason": " "},
            {"code": "PDF999"},
            {"path": "../paper.pdf"},
            {"path": "C:\\paper.pdf"},
            {"line_start": 4},
            {"page_end": 4},
            {"page_start": True},
            {"page_start": 4, "page_end": 3},
            {"stage": "a\nb"},
        )
        for options in invalid_options:
            kwargs: dict[str, Any] = {"code": "PDF202", "reason": "Reviewed caption", **options}
            with self.subTest(options=options), self.assertRaises(PreparationError):
                ReviewRule(**kwargs)
        review = ReviewRule("PDF202", "Reviewed caption", path="paper.pdf", page_start=4)
        with self.assertRaises(FrozenInstanceError):
            review.reason = "Changed"  # pyrefly: ignore[read-only]
        with self.assertRaises(PreparationError):
            ReportingOptions(accepted_exceptions=[review])  # pyrefly: ignore[bad-argument-type]
        loaded = read_options(
            ReportingOptions,
            {
                "accepted_exceptions": [
                    {
                        "code": "PDF202",
                        "reason": "Reviewed caption",
                        "path": "paper.pdf",
                        "page_start": 4,
                    }
                ]
            },
            "reporting",
        )
        self.assertEqual(loaded.accepted_exceptions, (review,))

    def test_scope_is_conjunctive_and_aggregate_pages_must_all_match(self):
        review = ReviewRule(
            "PDF202",
            "Reviewed caption",
            path="paper.pdf",
            page_start=4,
            stage="final",
            document="main.tex",
        )
        options = ReportingOptions(accepted_exceptions=(review,))
        finding = self.finding()
        self.assertFalse(has_unaccepted_blockers([finding], options))
        for modified in (
            replace(finding, path="other.pdf"),
            replace(finding, details={**finding.details, "page": 5}),
            replace(finding, details={**finding.details, "stage": "baseline"}),
            replace(finding, details={**finding.details, "document": "supplement.tex"}),
            replace(finding, details={}),
        ):
            with self.subTest(modified=modified):
                self.assertTrue(has_unaccepted_blockers([modified], options))
        violations = [{"page": 4}, {"page": 5}]
        aggregate = replace(
            finding,
            details={
                "stage": "final",
                "document": "main.tex",
                "violations": violations,
                "violation_count": 2,
            },
        )
        self.assertTrue(has_unaccepted_blockers([aggregate], options))
        both = ReportingOptions(accepted_exceptions=(replace(review, page_end=5),))
        self.assertFalse(has_unaccepted_blockers([aggregate], both))
        sampled = replace(aggregate, details={**aggregate.details, "violation_count": 3})
        self.assertTrue(has_unaccepted_blockers([sampled], both))

    def test_source_line_scope_is_literal_and_inclusive(self):
        finding = Finding(
            "manuscript.abstract_citations", "Citation", severity="error", path="main.tex", line=12
        )
        options = ReportingOptions(
            accepted_exceptions=(
                ReviewRule(
                    "MAN003", "Explicit exception", path="main.tex", line_start=10, line_end=12
                ),
            )
        )
        self.assertFalse(has_unaccepted_blockers([finding], options))
        self.assertTrue(has_unaccepted_blockers([replace(finding, line=13)], options))
        self.assertTrue(has_unaccepted_blockers([replace(finding, line=None)], options))
        glob = ReportingOptions(
            accepted_exceptions=(ReviewRule("MAN003", "Literal filename", path="*.tex"),)
        )
        self.assertTrue(has_unaccepted_blockers([finding], glob))

    def test_incomplete_and_safety_findings_cannot_be_waived(self):
        for rule in (
            "build.tex_error",
            "build.rerun_required",
            "source.external_path",
            "flatten.identity_collision",
            "pdf.javascript_policy",
        ):
            finding = Finding(rule, "Original evidence", severity="error")
            assert finding.code is not None
            options = ReportingOptions(accepted_exceptions=(ReviewRule(finding.code, "Reviewed"),))
            self.assertTrue(has_unaccepted_blockers([finding], options))
            result = reviewed_findings([finding], options)
            self.assertEqual(result[0], finding)
            self.assertEqual(result[-1].rule, "report.review_ineligible")
        options = ReportingOptions(accepted_exceptions=(ReviewRule("PDF202", "Reviewed"),))
        for finding in (
            self.finding(status="inconclusive"),
            self.finding(status="skipped"),
            self.finding(incomplete=True, details={"incomplete": True}),
            self.finding(incomplete=True, details={"unsupported_pages": [2]}),
            self.finding(incomplete=True, details={"nested": {"unmeasured": ["figure"]}}),
        ):
            self.assertTrue(has_unaccepted_blockers([finding], options))

    def test_explicitly_incomplete_failures_cannot_be_accepted_or_suppressed(self):
        accept = ReportingOptions(accepted_exceptions=(ReviewRule("PDF202", "Reviewed size"),))
        suppress = ReportingOptions(suppressions=(ReviewRule("PDF204", "Reviewed overlay"),))
        for incomplete in (False, True):
            with self.subTest(incomplete=incomplete):
                error = measurement_finding(
                    "pdf.rendered_text_size", "Small text", [{"page": 4}], incomplete=incomplete
                )
                advisory = heuristic_finding(
                    "pdf.text_overlap", "Overlapping text", [{"page": 4}], incomplete=incomplete
                )
                self.assertEqual((error.status, error.incomplete), ("failed", incomplete))
                self.assertEqual((advisory.status, advisory.severity), ("failed", "warning"))
                self.assertEqual(has_unaccepted_blockers([error], accept), incomplete)
                for finding, options, label in (
                    (error, accept, "Accepted exception: Reviewed size"),
                    (advisory, suppress, "Suppressed warning: Reviewed overlay"),
                ):
                    reviewed = reviewed_findings([finding], options)
                    if incomplete:
                        self.assertEqual(reviewed[0], finding)
                        self.assertEqual(reviewed[-1].rule, "report.review_ineligible")
                    else:
                        self.assertEqual(review_marker(reviewed[0]), label)

    def test_comparison_exceptions_cannot_accept_archive_changes(self):
        options = ReportingOptions(accepted_exceptions=(ReviewRule("CMP003", "Intended edit"),))
        finding = Finding(
            "compare.rendering",
            "Changed",
            severity="error",
            details={
                "stage": "baseline versus prepared",
                "changed_pages": [1],
            },
        )
        self.assertFalse(has_unaccepted_blockers([finding], options))
        for stage in ("prepared versus archive rebuild", "archive", None):
            modified = replace(finding, details={**finding.details, "stage": stage})
            self.assertTrue(has_unaccepted_blockers([modified], options))
        unavailable = Finding(
            "compare.unavailable", "Renderer failed", severity="error", status="inconclusive"
        )
        self.assertTrue(has_unaccepted_blockers([finding, unavailable], options))

    def test_real_privacy_aggregates_with_missing_channels_cannot_be_waived(self):
        scan = SubmissionOptions(identity_terms=("Alice",))
        review = ReportingOptions(accepted_exceptions=(ReviewRule("PRV002", "Reviewed match"),))
        for text, metadata in (("Alice", {}), ("", {"Author": "Alice"})):
            with self.subTest(text=text, metadata=metadata):
                finding = check_pdf_identity(text, metadata, scan)[0]
                self.assertEqual(finding.status, "failed")
                self.assertTrue(finding.details["issues"])
                self.assertTrue(has_unaccepted_blockers([finding], review))
                annotated = reviewed_findings([finding], review)
                self.assertEqual(annotated[0], finding)
                self.assertEqual(annotated[-1].rule, "report.review_ineligible")
        complete = check_pdf_identity("Alice", {"Author": "Anonymous"}, scan)[0]
        self.assertFalse(has_unaccepted_blockers([complete], review))
        limited = check_pdf_identity(
            "Alice", {"Author": "Alice"}, scan, limits=ScanLimits(max_matches=1)
        )[0]
        self.assertTrue(limited.details["match_output_limited"])
        self.assertTrue(has_unaccepted_blockers([limited], review))

    def test_unreadable_source_aggregate_retains_coverage_blocker(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "main.tex").write_text("% Alice\n\\documentclass{article}\n")
            (root / "unreadable.tex").write_text("Uninspected source")

            def read(path, *args, **kwargs):
                if path.name == "unreadable.tex":
                    raise OSError("Unreadable fixture")
                return read_regular_file(path, *args, **kwargs)

            with patch("latexprep.core.file_scan.read_regular_file", side_effect=read):
                findings = check_bundle_policies(
                    root, "main.tex", SubmissionOptions(identity_terms=("Alice",))
                )
            finding = next(item for item in findings if item.code == "PRV001")
            self.assertEqual(finding.status, "failed")
            self.assertTrue(finding.details["matches"])
            self.assertTrue(finding.details["issues"])
            options = ReportingOptions(accepted_exceptions=(ReviewRule("PRV001", "Reviewed"),))
            self.assertTrue(has_unaccepted_blockers([finding], options))
            self.assertEqual(reviewed_findings([finding], options)[0], finding)

    def test_suppression_retains_original_evidence_and_cannot_suppress_errors(self):
        finding = Finding("source.edit_marker", "TODO quotation", path="main.tex", line=2)
        options = ReportingOptions(
            suppressions=(
                ReviewRule("TEX001", "Intentional example", path="main.tex", line_start=2),
            )
        )
        report = apply_reviews(
            Report("inspect", outcome=Outcome.PASSED_WITH_ADVISORIES, findings=[finding]), options
        )
        reviewed = report.findings[0]
        self.assertEqual(reviewed.status, "failed")
        self.assertEqual(reviewed.severity, "warning")
        self.assertEqual(reviewed.message, finding.message)
        self.assertIn("Suppressed warning: Intentional example", review_marker(reviewed))
        self.assertNotIn("review", finding.details)
        error = replace(finding, severity="error")
        self.assertTrue(has_unaccepted_blockers([error], options))
        self.assertEqual(reviewed_findings([error], options)[-1].rule, "report.review_ineligible")

    def test_decisions_never_auto_accept_or_upgrade_incomplete_workflows(self):
        finding = self.finding(
            details={
                "review": [
                    {
                        "action": "accepted_exception",
                        "reason": "Forged metadata",
                    }
                ]
            }
        )
        self.assertTrue(has_unaccepted_blockers([finding], ReportingOptions()))
        self.assertNotIn(
            "review",
            apply_reviews(Report("check", findings=[finding]), ReportingOptions())
            .findings[0]
            .details,
        )
        options = ReportingOptions(accepted_exceptions=(ReviewRule("PDF202", "Reviewed"),))
        for outcome in (Outcome.BLOCKED, Outcome.ERROR, Outcome.CANCELLED, Outcome.PLANNED):
            report = apply_reviews(Report("prepare", outcome=outcome, findings=[finding]), options)
            self.assertEqual(report.outcome, outcome)
        complete = apply_reviews(
            Report("check", outcome=Outcome.PASSED, findings=[finding]), options
        )
        self.assertEqual(complete.outcome, "accepted_exceptions")
        self.assertEqual(complete.findings[0].status, "failed")
        self.assertEqual(apply_reviews(complete, options).to_dict(), complete.to_dict())

    def test_unmatched_review_is_visible(self):
        options = ReportingOptions(
            accepted_exceptions=(ReviewRule("PDF202", "Reviewed", page_start=99),)
        )
        report = apply_reviews(
            Report("check", outcome=Outcome.BLOCKED, findings=[self.finding()]), options
        )
        self.assertEqual(report.outcome, "blocked")
        self.assertEqual(report.findings[-1].rule, "report.review_unmatched")
        requested_review = report.findings[-1].details["requested_review"]
        assert isinstance(requested_review, dict)
        self.assertEqual(requested_review["reason"], "Reviewed")
        no_findings = apply_reviews(Report("check", outcome=Outcome.PASSED), options)
        self.assertEqual(no_findings.outcome, "passed_with_advisories")


if __name__ == "__main__":
    unittest.main()
