"""Check selection and opt-in policy: what each switch disables, and the policy maps themselves."""

from __future__ import annotations

import unittest
from dataclasses import asdict, replace
from unittest.mock import patch

from latexprep.build.build_result import BuildResult
from latexprep.build.formatting import FormattingOptions
from latexprep.checks.bibliography.checks import check_bibliography_coverage_and_fields
from latexprep.checks.build.build_checks import BuildCheckOptions, check_build_details
from latexprep.checks.manuscript.author_records import AuthorRecordOptions, check_author_records
from latexprep.checks.manuscript.constraints import (
    ManuscriptConstraintOptions,
    check_manuscript_constraints,
)
from latexprep.checks.manuscript.structure_checks import check_manuscript_structure
from latexprep.checks.submission.bbl_checks import BblOptions
from latexprep.checks.submission.bundle_checks import (
    check_bundle_policies,
    check_pdf_identity,
    check_submission_archive,
)
from latexprep.checks.submission.image_metadata import check_image_metadata
from latexprep.core.check_selection import CheckSelection
from latexprep.core.findings import Finding
from latexprep.core.options.bibliography_options import BibliographyOptions
from latexprep.core.options.manuscript_check_options import ManuscriptCheckOptions
from latexprep.core.options.metadata_privacy import MetadataEdit, MetadataPrivacyOptions
from latexprep.core.options.online_options import OnlineOptions
from latexprep.core.options.pdf_artwork_options import PdfArtworkOptions
from latexprep.core.options.pdf_check_options import PdfCheckOptions, PdfRegion, PdfSectionBudget
from latexprep.core.options.submission_options import SubmissionOptions
from latexprep.core.options.workflow_options import DocumentOptions, WorkflowOptions
from latexprep.core.rules.rules import BY_CODE, BY_NAME, MANDATORY_CODES, RULES
from latexprep.core.settings import Settings
from latexprep.tex.package_headers import LoadedPackage
from latexprep.tex.source_analysis import analyze_sources
from latexprep.transforms.bibliography_transform import BibliographyTransformOptions
from latexprep.transforms.metadata_source_edits import (
    check_sanitized_pdf_metadata,
    plan_metadata_sanitization,
)
from latexprep.transforms.source_transform import SourceTransformOptions
from latexprep.workflow.check_policy import opt_in_activation, selected_findings
from latexprep.workflow.config_loader import effective_settings
from tests.pdf_fakes import contrast_sample
from tests.support import ProjectTestCase


def selection(*codes: str) -> CheckSelection:
    """Return a check selection that selects only ``codes``."""
    return CheckSelection(select=codes)


def codes(findings: list[Finding]) -> set[str]:
    """Return the codes of ``findings``, leaving out findings without a code."""
    return {finding.code for finding in findings if finding.code is not None}


def configured_manuscript() -> Settings:
    """Return settings that configure manuscript class, package, abstract and author policies."""
    return Settings(
        manuscript=ManuscriptConstraintOptions(
            expected_document_class="article",
            required_class_options=("draft",),
            forbidden_class_options=("twocolumn",),
            forbidden_packages=("draftwatermark",),
            require_abstract=True,
            abstract_min_words=1,
            abstract_max_words=100,
            keywords_min_count=1,
            keywords_max_count=5,
            required_sections=("Introduction",),
        ),
        manuscript_checks=ManuscriptCheckOptions(
            allowed_packages=("graphicx",),
            check_layout_manipulation=True,
            forbid_abstract_citations=True,
            abstract_abbreviation_policy="define",
            abstract_abbreviation_exceptions=("PDF",),
            max_heading_depth=2,
            check_empty_sections=True,
            check_hardcoded_references=True,
            required_metadata=("title", "author"),
            check_orcid=True,
            required_declarations=("Funding",),
            require_float_captions=True,
            require_float_labels=True,
            check_float_label_order=True,
            require_float_references=True,
            check_float_reference_order=True,
            require_figure_descriptions=True,
        ),
        author_records=AuthorRecordOptions(required_author_fields=("email",)),
    )


def configured_artwork() -> PdfArtworkOptions:
    """Return artwork options that configure printer mark detection in one trim region."""
    region = PdfRegion("Figure", 1, 5, 5, 95, 95)
    return PdfArtworkOptions(
        detect_printer_marks=True,
        trim_regions=(region,),
        printer_mark_max_length_pt=10,
        printer_mark_exemptions=(2,),
        figure_regions=(region,),
        max_figure_whitespace_ratio=0.8,
        figure_edge_band_pt=2,
        drawing_regions=(region,),
        check_clipping=True,
        classify_artwork=True,
        artwork_category="line",
        category_min_dpi=(("line", 600),),
        classify_type3_glyphs=True,
        forbid_bitmap_type3_glyphs=True,
        min_stroke_width_pt=0.3,
        raster_regions=(region,),
        min_raster_region_coverage=0.8,
        grayscale_preview=True,
        contrast_samples=(contrast_sample(),),
        raster_dpi=72,
    )


def configured_pdf_details() -> PdfCheckOptions:
    """Return PDF check options with a section budget and a minimum text size configured."""
    return PdfCheckOptions(
        section_budgets=(PdfSectionBudget("Body", 1, 1, 2),),
        min_text_size_pt=10,
        text_size_regions=(PdfRegion("Body", 1, 0, 0, 500, 700, 10),),
        printable_margins_pt=(20, 20, 20, 20),
        printable_regions=(PdfRegion("Body", 1, 20, 20, 500, 700),),
        overlap_min_area_ratio=0.2,
        min_page_ink_ratio=0.1,
        sparse_page_exemptions=(2,),
        required_metadata=("Title",),
        expected_metadata=(("Title", "Paper"),),
        require_tagged=True,
        require_language=True,
        expected_language="en-GB",
        forbidden_annotation_types=("Text",),
        forbidden_action_types=("JavaScript",),
        min_stroke_width_pt=0.3,
        allowed_color_spaces=("DeviceRGB",),
        min_text_contrast=4.5,
        contrast_background_rgb=(1.0, 1.0, 1.0),
        min_grayscale_luminance_difference=0.1,
        require_embedded_figure_fonts=True,
        forbid_type3_figure_fonts=True,
    )


class CheckPolicyTests(ProjectTestCase):
    """Tests of the opt-in policies that check selection switches off, and of what it keeps."""

    def setUp(self) -> None:
        """Write a manuscript with metadata, an abstract and one citation, and its bibliography."""
        super().setUp()
        self.main = self.root / "main.tex"
        self.main.write_text(
            "\\documentclass{article}\n\\title{Paper}\\author{Ada}\\email{ada@example.org}\n"
            "\\hypersetup{pdfauthor={Ada}}\n"
            "\\begin{document}\n\\begin{abstract}Words.\\end{abstract}\n"
            "\\section{Introduction}\nText \\cite{key}.\\bibliography{references}\n"
            "\\end{document}\n"
        )
        (self.root / "references.bib").write_text(
            "@article{key, title={A reference title}, author={Smith, Ada}, year={2024}, "
            "journal={Example}, doi={10.1234/example}, url={https://example.org/paper}}\n"
        )

    def test_default_selection_is_identity_and_narrowing_never_changes_original(self) -> None:
        original = replace(
            configured_manuscript(),
            pdf_checks=configured_pdf_details(),
            rendered_pdf_artwork=configured_artwork(),
            included_figure_artwork=configured_artwork(),
        )
        snapshot = asdict(original)
        self.assertIs(effective_settings(original), original)
        narrowed = replace(original, checks=selection("TEX101", "PDF209", "PDF303"))
        narrowed_snapshot = asdict(narrowed)
        effective = effective_settings(narrowed)
        self.assertEqual(asdict(original), snapshot)
        self.assertEqual(asdict(narrowed), narrowed_snapshot)
        self.assertEqual(effective.manuscript.expected_document_class, "article")
        self.assertIsNone(effective.manuscript.abstract_min_words)
        self.assertEqual(effective.pdf_checks.expected_language, "en-GB")
        self.assertIsNone(effective.pdf_checks.min_text_contrast)
        self.assertIsNone(effective.pdf_checks.contrast_background_rgb)
        self.assertEqual(
            effective.rendered_pdf_artwork.figure_regions,
            original.rendered_pdf_artwork.figure_regions,
        )
        self.assertEqual(effective.rendered_pdf_artwork.figure_edge_band_pt, 2)
        self.assertIsNone(effective.rendered_pdf_artwork.max_figure_whitespace_ratio)
        self.assertIs(effective_settings(effective), effective)

    def test_selection_does_not_opt_in_parameters_network_or_transforms(self) -> None:
        requested = replace(Settings(), checks=selection("NET", "PDF", "TEX", "BIB2"))
        effective = effective_settings(requested)
        self.assertFalse(effective.online_checks.online)
        self.assertEqual(effective.online_checks, OnlineOptions())
        self.assertEqual(effective.pdf_checks, PdfCheckOptions())
        self.assertEqual(effective.rendered_pdf_artwork, PdfArtworkOptions())
        self.assertFalse(effective.apply_formatting)
        self.assertFalse(effective.normalize_doi)
        self.assertEqual(effective.source_transforms, SourceTransformOptions())
        self.assertEqual(effective.bibliography_transform, BibliographyTransformOptions())

    def test_each_manuscript_policy_is_disabled_before_its_checker(self) -> None:
        original = configured_manuscript()
        expected = {
            *(f"TEX{number}" for number in range(101, 108)),
            *(f"MAN{number:03}" for number in range(1, 17)),
            "MAN201",
        }

        def inspect(settings: Settings) -> list[Finding]:
            return [
                *check_manuscript_constraints(self.root, "main.tex", settings.manuscript),
                *check_manuscript_structure(self.root, "main.tex", settings.manuscript_checks),
                *check_author_records(self.root, "main.tex", settings.author_records),
            ]

        self.assertEqual(codes(inspect(original)), expected)
        for code in expected:
            with self.subTest(code=code):
                effective = effective_settings(replace(original, checks=selection(code)))
                self.assertEqual(codes(inspect(effective)), {code})
        disabled = effective_settings(replace(original, checks=selection()))
        with (
            patch(
                "latexprep.tex.analysed_source.SourceGraph",
                **{"build.side_effect": AssertionError("source scan")},
            ),
            patch(
                "latexprep.tex.analysed_source.expand_document",
                side_effect=AssertionError("source scan"),
            ),
        ):
            self.assertEqual(inspect(disabled), [])

    def test_bibliography_switches_control_actual_checker_and_preserve_context(self) -> None:
        original = Settings(
            bibliography_checks=BibliographyOptions(
                all_roots=True,
                required_fields=(("article", ("title",)),),
                doi_entry_types=("article",),
                check_capitalization=True,
                check_fuzzy_duplicates=True,
                fuzzy_duplicate_threshold=0.8,
            )
        )
        expected = {f"BIB{number}" for number in range(101, 109)}
        self.assertEqual(
            codes(
                check_bibliography_coverage_and_fields(
                    self.root, "main.tex", original.bibliography_checks
                )
            ),
            expected,
        )
        for code in expected:
            with self.subTest(code=code):
                effective = effective_settings(replace(original, checks=selection(code)))
                self.assertEqual(
                    codes(
                        check_bibliography_coverage_and_fields(
                            self.root, "main.tex", effective.bibliography_checks
                        )
                    ),
                    {code},
                )
                self.assertTrue(effective.bibliography_checks.all_roots)
                self.assertEqual(effective.bibliography_checks.fuzzy_duplicate_threshold, 0.8)
        disabled = effective_settings(replace(original, checks=selection()))
        with patch(
            "latexprep.checks.bibliography.checks.SourceGraph",
            **{"build.side_effect": AssertionError("scan")},
        ):
            self.assertEqual(
                check_bibliography_coverage_and_fields(
                    self.root, "main.tex", disabled.bibliography_checks
                ),
                [],
            )

    def test_build_policy_and_instrumentation_switches_keep_explicit_inventory(self) -> None:
        original = Settings(
            build_checks=BuildCheckOptions(
                overfull_tolerance_pt=1,
                inventory_loaded_packages=True,
                inventory_loaded_options=True,
                allowed_loaded_packages=("article.cls",),
                required_loaded_packages=("article.cls",),
                forbidden_loaded_packages=("draftwatermark.sty",),
                minimum_package_dates=(("article.cls", "2020-01-01"),),
                check_local_package_shadows=True,
            )
        )
        result = BuildResult(
            True,
            findings=[Finding("build.overfull_box", "Overflow", details={"overflow_pt": 2})],
            loaded_packages=[LoadedPackage("article.cls", "/toolchain/article.cls", "toolchain")],
            recorder_complete=True,
        )
        self.assertEqual(
            codes(check_build_details(result, original.build_checks)),
            {"BLD101", "BLD102", "BLD103", "BLD301"},
        )
        disabled = effective_settings(replace(original, checks=selection()))
        self.assertFalse(disabled.build_checks.inventory_loaded_options)
        self.assertFalse(disabled.build_checks.check_local_package_shadows)
        inventory = check_build_details(result, disabled.build_checks)
        self.assertEqual([finding.rule for finding in inventory], ["build.package_inventory"])
        self.assertEqual(selected_findings(inventory, selection()), inventory)
        for code in ("BLD101", "BLD102", "BLD103", "BLD301"):
            with self.subTest(code=code):
                effective = effective_settings(replace(original, checks=selection(code)))
                self.assertEqual(codes(check_build_details(result, effective.build_checks)), {code})
        threshold = effective_settings(replace(original, checks=selection("BLD101")))
        self.assertEqual(check_build_details(result, threshold.build_checks)[0].status, "failed")
        self.assertTrue(result.findings, "Raw build evidence is needed by the selected tolerance")

    def test_ignored_privacy_scan_preserves_metadata_edits_and_verification(self) -> None:
        original = Settings(
            checks=selection(),
            metadata_privacy=MetadataPrivacyOptions(
                edits=(MetadataEdit("main.tex", "hypersetup.pdfauthor", "Ada", "Anonymous"),),
                image_identity_terms=("Ada",),
            ),
        )
        self.assertEqual(
            codes(check_image_metadata(self.root, original.metadata_privacy)), {"PRV103"}
        )
        effective = effective_settings(original)
        with patch(
            "latexprep.checks.submission.image_metadata.inventory_files",
            side_effect=AssertionError("image scan"),
        ):
            self.assertEqual(check_image_metadata(self.root, effective.metadata_privacy), [])
        before = self.main.read_bytes()
        plan = plan_metadata_sanitization(self.root, effective.metadata_privacy)
        self.assertIn(b"Anonymous", plan.contents["main.tex"])
        self.assertEqual(self.main.read_bytes(), before)
        self.assertEqual(codes(selected_findings(plan.findings, effective.checks)), {"PRV101"})
        verification = check_sanitized_pdf_metadata(
            [
                Finding(
                    "pdf.metadata",
                    "Properties",
                    severity="info",
                    status="passed",
                    details={"properties": {"Pages": "1", "Author": "Ada"}},
                )
            ],
            effective.metadata_privacy,
        )
        self.assertEqual(codes(selected_findings(verification, effective.checks)), {"PRV102"})
        self.assertEqual(verification[0].status, "failed")

    def test_requested_transformations_and_required_source_guards_survive_ignore_all(self) -> None:
        original = Settings(
            checks=CheckSelection(ignore=("ALL",)),
            apply_formatting=True,
            normalize_doi=True,
            layout="flat",
            formatting_options=FormattingOptions(exclude=("vendor/*",), blank_lines="preserve"),
            source_transforms=SourceTransformOptions(
                comment_policy="private",
                merge_inputs=True,
                inline_bibliography="main.bbl",
                filename_overrides=(("main.tex", "paper.tex"),),
            ),
            bibliography_transform=BibliographyTransformOptions(
                format_entries=True,
                remove_fields=("abstract",),
                cited_only=True,
                key_renames=(("key", "renamed"),),
                order_entries=True,
            ),
            workflow=WorkflowOptions(
                documents=(DocumentOptions("paper", "main.tex"),), baseline_runs=2
            ),
        )
        effective = effective_settings(original)
        self.assertTrue(effective.apply_formatting)
        self.assertTrue(effective.normalize_doi)
        self.assertEqual(effective.layout, "flat")
        for name in (
            "formatting_options",
            "source_transforms",
            "bibliography_transform",
            "workflow",
            "reporting",
        ):
            self.assertIs(getattr(effective, name), getattr(original, name))
        self.main.write_text(
            "\\documentclass{article}\\input{missing}\\begin{document}Body\\end{document}"
        )
        findings = analyze_sources(self.root, "main.tex").findings
        self.assertIn("TEX005", codes(selected_findings(findings, effective.checks)))

    def test_bbl_policies_are_disabled_with_their_codes(self) -> None:
        original = Settings(
            bbl_checks=BblOptions(
                check_bbl_coverage=True, require_bbl=True, biblatex_bbl_format_version="3.3"
            )
        )
        coverage = effective_settings(replace(original, checks=selection("BIB109")))
        self.assertTrue(coverage.bbl_checks.check_bbl_coverage)
        self.assertIsNone(coverage.bbl_checks.biblatex_bbl_format_version)
        version = effective_settings(replace(original, checks=selection("BIB110")))
        self.assertFalse(version.bbl_checks.check_bbl_coverage)
        self.assertEqual(version.bbl_checks.biblatex_bbl_format_version, "3.3")
        disabled = effective_settings(replace(original, checks=selection()))
        self.assertEqual(
            disabled.bbl_checks,
            BblOptions(require_bbl=True),
        )

    def test_privacy_shared_terms_remain_until_both_producers_are_disabled(self) -> None:
        original = Settings(submission_checks=SubmissionOptions(identity_terms=("Ada",)))
        for code in ("PRV001", "PRV002"):
            effective = effective_settings(replace(original, checks=selection(code)))
            self.assertEqual(effective.submission_checks.identity_terms, ("Ada",))
            # Each dispatcher clears its own terms when the other producer alone
            # is selected. A shared Settings field cannot encode that distinction.
            findings = [
                *check_bundle_policies(self.root, "main.tex", effective.submission_checks),
                *check_pdf_identity("Ada", {"Title": "Paper"}, effective.submission_checks),
            ]
            self.assertEqual(codes(selected_findings(findings, effective.checks)), {code})
        disabled = effective_settings(replace(original, checks=selection()))
        with patch(
            "latexprep.checks.submission.bundle_checks.inventory_files",
            side_effect=AssertionError("scan"),
        ):
            self.assertEqual(
                check_bundle_policies(self.root, "main.tex", disabled.submission_checks), []
            )
        self.assertEqual(
            check_pdf_identity("Ada", {"Title": "Paper"}, disabled.submission_checks), []
        )

    def test_submission_and_archive_checks_stop_before_scanning_when_deselected(self) -> None:
        original = Settings(
            submission_checks=SubmissionOptions(
                identity_terms=("Ada",),
                scan_identity_hints=True,
                scan_secrets=True,
                scan_private_comments=True,
                check_shell_escape=True,
                filename_max_length=12,
                filename_allowed_characters="abcdefghijklmnopqrstuvwxyz._",
                allowed_extensions=(".tex",),
                required_deliverables=(("main.tex", "text"),),
                max_archive_bytes=1,
                report_unused_assets=True,
                template_references=(("missing.cls", "2024/01/01"),),
            )
        )
        before = check_bundle_policies(self.root, "main.tex", original.submission_checks)
        self.assertEqual(
            codes(before),
            {
                "PRV001",
                "PRV003",
                "PRV004",
                "PRV005",
                "PRV006",
                "PKG101",
                "PKG102",
                "PKG103",
                "PKG104",
                "PKG106",
                "PKG107",
            },
        )
        disabled = effective_settings(replace(original, checks=selection()))
        with patch(
            "latexprep.checks.submission.bundle_checks.inventory_files",
            side_effect=AssertionError("scan"),
        ):
            self.assertEqual(
                check_bundle_policies(self.root, "main.tex", disabled.submission_checks), []
            )
        self.assertEqual(
            check_submission_archive(self.root / "absent.zip", disabled.submission_checks), []
        )

    def test_mandatory_and_uncoded_findings_survive_and_other_codes_follow_selection(self) -> None:
        expected = {
            "TEX005",
            "TEX006",
            "TEX007",
            "TEX328",
            "TEX201",
            "TEX202",
            "TEX203",
            "TEX204",
            "PKG001",
            "PKG002",
            "PKG003",
            "PKG004",
            "PKG201",
            "PKG301",
            "CMP001",
            "CMP002",
            "CMP003",
            "CMP101",
            "FMT002",
            "FMT101",
            "FMT102",
            "FMT103",
            "BLD008",
            "BLD009",
            "BLD201",
            "BLD202",
            "PRV101",
            "PRV102",
            "PRV106",
            "PKG202",
            "PKG203",
            "BIB001",
            "BIB002",
            "BIB004",
            "BIB005",
            "BIB201",
            "BIB202",
            "BIB203",
            "BIB204",
            "BIB205",
            "BIB206",
            "RPT101",
            "RPT102",
            "RPT103",
            # Gaps in the source graph, which every check that reads the source depends on,
            # and the other guards whose finding must not disappear from a report.
            *(f"TEX3{number:02d}" for number in (*range(1, 15), *range(20, 28))),
            "PKG006",
            "PKG007",
            "PKG008",
            "PKG302",
            "PKG303",
            "BIB008",
            "BIB009",
            "BLD010",
            "FMT003",
            "FMT004",
            "NET008",
        }
        self.assertEqual(MANDATORY_CODES, expected)
        findings = [Finding(rule.name, rule.title) for rule in RULES]
        diagnostic = Finding("build.failed", "Build failed", severity="error")
        inventory = Finding("pdf.metadata", "Metadata", severity="info", status="passed")
        findings += [diagnostic, inventory]
        self.assertEqual(codes(selected_findings(iter(findings), selection())), expected)
        selected = CheckSelection(select=("ALL", "MAN001"), ignore=("MAN", "PDF3"))
        retained = selected_findings(findings, selected)
        self.assertIn(BY_CODE["MAN001"].name, [finding.rule for finding in retained])
        self.assertNotIn(BY_CODE["MAN002"].name, [finding.rule for finding in retained])
        self.assertNotIn(BY_CODE["PDF311"].name, [finding.rule for finding in retained])
        self.assertIs(retained[-2], diagnostic)
        self.assertIs(retained[-1], inventory)
        # ALL keeps every finding except the suggestions, which only explicit selectors keep.
        self.assertEqual(
            selected_findings(findings, CheckSelection()),
            [item for item in findings if item.code is None or not BY_CODE[item.code].suggestion],
        )

    def test_an_advisory_check_warns_where_it_would_block(self) -> None:
        # checks.advisory: a switched-on check that is reported and never blocks.
        failed = Finding("manuscript.float_labels", "A float has no label.", severity="error")
        undecided = Finding(
            "manuscript.float_references", "Not decided.", severity="error", status="inconclusive"
        )
        passed = Finding("manuscript.float_captions", "Fine.", severity="info", status="passed")
        other = Finding("manuscript.float_label_order", "Misplaced.", severity="error")
        mandatory = Finding("source.missing_dependency", "Missing.", severity="error")
        uncoded = Finding("build.failed", "Build failed", severity="error")
        findings = [failed, undecided, passed, other, mandatory, uncoded]
        advisory = CheckSelection(advisory=("MAN012", "MAN014", "TEX005"))
        kept = selected_findings(findings, advisory)
        self.assertEqual(
            [(item.code, item.status, item.severity) for item in kept],
            [
                ("MAN012", "failed", "warning"),
                ("MAN014", "inconclusive", "warning"),
                ("MAN011", "passed", "info"),
                ("MAN013", "failed", "error"),
                # A mandatory check and a result without a code keep their weight.
                ("TEX005", "failed", "error"),
                (None, "failed", "error"),
            ],
        )
        self.assertFalse(any(item.is_blocking for item in kept[:3]))
        # The findings themselves are not changed, and without the setting nothing is.
        self.assertEqual(failed.severity, "error")
        self.assertEqual(selected_findings(findings, CheckSelection()), findings)

    def test_missing_optional_tools_policy_and_prevents_checking(self) -> None:
        from latexprep.core.errors import ToolUnavailableError
        from latexprep.core.measurement_findings import unavailable_finding
        from latexprep.core.report import Outcome, blocked_outcome

        optional_err = unavailable_finding(
            "pdf.annotation_policy", ToolUnavailableError("Missing qpdf", "qpdf")
        )
        core_err = unavailable_finding(
            "pdf.required_metadata", ToolUnavailableError("Missing pdfinfo", "pdfinfo")
        )
        paper_err = Finding("source.missing_dependency", "Missing fig.pdf", severity="error")
        self.assertTrue(optional_err.prevents_checking)
        self.assertEqual(optional_err.details["missing_tools"], ["qpdf"])
        # Fail (default): missing optional tool yields Outcome.ERROR (exit 4), not BLOCKED (3).
        fail_kept = selected_findings(
            [optional_err], CheckSelection(), missing_optional_tools="fail"
        )
        self.assertEqual(fail_kept[0].severity, "error")
        self.assertEqual(blocked_outcome(fail_kept), Outcome.ERROR)
        # Mixed with a real paper failure still stays BLOCKED (exit 3).
        self.assertEqual(blocked_outcome([optional_err, paper_err]), Outcome.BLOCKED)
        # Warn: optional tool downgrades to warning; core tool stays error.
        warn_kept = selected_findings(
            [optional_err, core_err], CheckSelection(), missing_optional_tools="warn"
        )
        self.assertEqual(
            [(item.code, item.status, item.severity) for item in warn_kept],
            [("PDF210", "inconclusive", "warning"), ("PDF206", "inconclusive", "error")],
        )
        # Skip: optional tool becomes an informational skipped note; core tool stays error.
        skip_kept = selected_findings(
            [optional_err, core_err], CheckSelection(), missing_optional_tools="skip"
        )
        self.assertEqual(
            [(item.code, item.status, item.severity) for item in skip_kept],
            [("PDF210", "skipped", "info"), ("PDF206", "inconclusive", "error")],
        )

    def test_future_registered_code_is_selected_without_policy_allowlist(self) -> None:
        future = replace(BY_CODE["MAN001"], code="NEW001", name="future.check")
        finding = Finding(future.name, "Future check")
        with (
            patch("latexprep.core.rules.rules.BY_NAME", {**BY_NAME, future.name: future}),
            patch("latexprep.core.check_selection.BY_CODE", {**BY_CODE, future.code: future}),
        ):
            self.assertEqual(selected_findings([finding], CheckSelection()), [finding])
            self.assertEqual(selected_findings([finding], selection()), [])

    def test_every_current_code_has_an_execution_category(self) -> None:
        gated = set(opt_in_activation())
        self.assertTrue({"PRV001", "PRV002"} <= gated)
        # These are observations emitted by mandatory parsing/building or by
        # explicitly requested formatting. Selection filters their findings after
        # dependent policies consume the evidence; it cannot suppress that work.
        produced_with_required_work = {
            "TEX001",
            "TEX002",
            "TEX003",
            "TEX004",
            "TEX008",
            "BIB003",
            "BIB006",
            "BIB007",
            "BLD001",
            "BLD002",
            "BLD003",
            "BLD004",
            "BLD005",
            "BLD006",
            "BLD007",
            "BLD011",
            "BLD012",
            "BLD013",
            "BLD014",
            "BLD015",
            "BLD016",
            "BLD017",
            "BLD018",
            "BLD019",
            "BLD020",
            "BLD021",
            "BLD022",
            "BLD106",
            "BLD107",
            "BLD108",
            "PDF116",
            "FMT001",
            # Advisories about how a reference or a file name was written.
            "TEX315",
            "TEX316",
            "TEX317",
            "TEX318",
            "TEX319",
            "PKG005",
        }
        # Cheap deterministic advisories that run by default without any option.
        default_advisories = {
            "TEX009",
            "TEX010",
            "TEX011",
            "TEX012",
            "TEX013",
            "TEX014",
            "TEX015",
            "TEX016",
            "TEX017",
            "TEX018",
            "TEX019",
            "TEX020",
            "TEX021",
            "PKG009",
            "PRV007",
            "PRV104",
            "PRV105",
        }
        # Suggestions run only when a selector other than ALL selects them.
        suggestions = {code for code, rule in BY_CODE.items() if rule.suggestion}
        self.assertFalse(gated & MANDATORY_CODES)
        self.assertFalse(default_advisories & (gated | MANDATORY_CODES))
        self.assertFalse(suggestions & (gated | MANDATORY_CODES | default_advisories))
        self.assertEqual(
            set(BY_CODE),
            gated
            | MANDATORY_CODES
            | produced_with_required_work
            | default_advisories
            | suggestions,
        )


class CheckPolicyMapTests(unittest.TestCase):
    """Rule triggers and opt-in activation maps must name real codes and option fields."""

    def test_rule_triggers_reference_existing_fields_and_valid_options(self) -> None:
        values = Settings().top_level_values()
        for rule in RULES:
            self.assertIn(rule.code, BY_CODE)
            for trigger in rule.triggers:
                self.assertTrue(trigger.fields, (rule.code, trigger))
                field_names = [name for name, _ in trigger.fields]
                self.assertEqual(len(field_names), len(set(field_names)), (rule.code, trigger))
                if trigger.group is None:
                    self.assertFalse(trigger.online_gate, (rule.code, trigger))
                    for name, _ in trigger.fields:
                        self.assertIn(name, values, (rule.code, name))
                else:
                    self.assertIn(trigger.group, values, (rule.code, trigger.group))
                    options = values[trigger.group]
                    for name, _ in trigger.fields:
                        self.assertTrue(hasattr(options, name), (trigger.group, rule.code, name))
                    if trigger.online_gate:
                        self.assertTrue(hasattr(options, "online"), (trigger.group, rule.code))
                for required_name in trigger.required:
                    self.assertIn(required_name, field_names, (rule.code, trigger))

    def test_shared_trigger_fields_use_consistent_disabled_values(self) -> None:
        seen_disabled: dict[tuple[str | None, str], object] = {}
        for rule in RULES:
            for trigger in rule.triggers:
                if trigger.catalogue_only:
                    continue
                for name, disabled in trigger.fields:
                    key = (trigger.group, name)
                    existing = seen_disabled.setdefault(key, disabled)
                    self.assertEqual(existing, disabled, (rule.code, trigger.group, name))

    def test_opt_in_activation_matches_rule_triggers_and_returns_copies(self) -> None:
        values = Settings().top_level_values()
        activation = opt_in_activation()
        expected = {
            rule.code: [
                (trigger.group, dict(trigger.fields))
                for trigger in rule.triggers
                if not trigger.catalogue_only
            ]
            for rule in RULES
            if any(not trigger.catalogue_only for trigger in rule.triggers)
        }
        self.assertEqual(activation, expected)
        self.assertEqual(activation["PRV001"], [("submission_checks", {"identity_terms": ()})])
        self.assertEqual(activation["PRV002"], [("submission_checks", {"identity_terms": ()})])
        self.assertEqual(
            [group for group, _ in activation["PDF313"]],
            ["rendered_pdf_artwork", "included_figure_artwork"],
        )
        for code, rows in activation.items():
            self.assertIn(code, BY_CODE)
            for group, fields in rows:
                for name in fields:
                    if group is None:
                        self.assertIn(name, values, (code, name))
                    else:
                        self.assertTrue(hasattr(values[group], name), (code, group, name))
        # Callers receive copies, so they cannot change subsequent calls or Rule.triggers.
        activation["TEX101"][0][1]["expected_document_class"] = "changed"
        self.assertIsNone(opt_in_activation()["TEX101"][0][1]["expected_document_class"])
        self.assertEqual(BY_CODE["TEX101"].triggers[0].fields, (("expected_document_class", None),))

    def test_disabled_values_equal_the_defaults_except_for_checks_that_run_by_default(self) -> None:
        """Check that each table row clears a field to the value its option class defaults to."""
        defaults = Settings().top_level_values()
        on_by_default = set()
        for code, rows in opt_in_activation().items():
            for group, fields in rows:
                for name, disabled in fields.items():
                    current = defaults[name] if group is None else getattr(defaults[group], name)
                    if current == disabled:
                        continue
                    on_by_default.add(code)
                    # A check that runs by default is switched off by a different value of the
                    # same kind, never by a value of another type.
                    self.assertIs(type(current), type(disabled), (code, group, name))
        self.assertEqual(on_by_default, {"BIB101", "BIB102", "BIB105", "BIB106"})

    def test_restricted_selection_never_cancels_requested_transforms_and_biber_datamodel_policy(
        self,
    ) -> None:
        from latexprep.core.options.metadata_privacy import MetadataPrivacyOptions
        from latexprep.core.options.source_transform_options import SourceTransformOptions
        from latexprep.workflow.check_policy import unselected_policy_updates

        settings = Settings(
            checks=CheckSelection(select=("PDF",)),
            metadata_privacy=MetadataPrivacyOptions(strip_image_metadata=True),
            source_transforms=SourceTransformOptions(
                emit_arxiv_readme=True, optimize_pdf_figures=True
            ),
        )
        updates = unselected_policy_updates(settings.top_level_values(), settings.checks)
        self.assertNotIn("metadata_privacy", updates)
        self.assertNotIn("source_transforms", updates)

        # BIB119 missing biber honors missing_optional_tools="warn" without weakening builds.
        biber_missing = Finding(
            "bibliography.biber_datamodel",
            "biber not installed",
            severity="error",
            status="inconclusive",
            incomplete=True,
            details={"missing_tools": ["biber"]},
        )
        warned = selected_findings([biber_missing], CheckSelection(), missing_optional_tools="warn")
        self.assertEqual(warned[0].severity, "warning")

    def test_newer_opt_in_rules_are_cleared_when_deselected_and_preserved_when_selected(
        self,
    ) -> None:
        from latexprep.core.options.pdf_inspection_options import PdfInspectionOptions

        cases: tuple[tuple[str, Settings], ...] = (
            ("BIB114", Settings(bibliography_checks=BibliographyOptions(check_tex_escapes=True))),
            (
                "BIB115",
                Settings(bibliography_checks=BibliographyOptions(check_author_syntax=True)),
            ),
            ("BIB116", Settings(bibliography_checks=BibliographyOptions(check_identifiers=True))),
            (
                "BIB117",
                Settings(bibliography_checks=BibliographyOptions(check_field_hygiene=True)),
            ),
            (
                "BIB118",
                Settings(bibliography_checks=BibliographyOptions(check_bibtex_ordering=True)),
            ),
            (
                "BIB119",
                Settings(bibliography_checks=BibliographyOptions(validate_biber_datamodel=True)),
            ),
            ("BIB120", Settings(bibliography_checks=BibliographyOptions(max_references=50))),
            (
                "MAN017",
                Settings(manuscript_checks=ManuscriptCheckOptions(forbid_line_numbers=True)),
            ),
            (
                "MAN018",
                Settings(manuscript_checks=ManuscriptCheckOptions(forbid_output_drivers=True)),
            ),
            (
                "MAN019",
                Settings(manuscript_checks=ManuscriptCheckOptions(require_document_metadata=True)),
            ),
            (
                "MAN020",
                Settings(manuscript_checks=ManuscriptCheckOptions(check_template_boilerplate=True)),
            ),
            (
                "MAN021",
                Settings(manuscript_checks=ManuscriptCheckOptions(check_revision_colors=True)),
            ),
            (
                "MAN022",
                Settings(manuscript_checks=ManuscriptCheckOptions(required_commands=("keywords",))),
            ),
            (
                "MAN023",
                Settings(manuscript_checks=ManuscriptCheckOptions(manuscript_max_words=8000)),
            ),
            ("MAN024", Settings(manuscript_checks=ManuscriptCheckOptions(max_figures=10))),
            ("PDF110", Settings(pdf=PdfInspectionOptions(require_unicode_maps=True))),
            ("PDF111", Settings(pdf=PdfInspectionOptions(require_subset_fonts=True))),
            ("PDF112", Settings(pdf=PdfInspectionOptions(allowed_font_families=("Times",)))),
            ("PDF113", Settings(pdf=PdfInspectionOptions(min_pdf_version="1.4"))),
            ("PDF114", Settings(pdf=PdfInspectionOptions(max_image_aspect_distortion=1.5))),
            ("PDF115", Settings(pdf=PdfInspectionOptions(forbidden_image_encodings=("jbig2",)))),
            ("PDF217", Settings(pdf_checks=PdfCheckOptions(forbid_bookmarks=True))),
            ("PDF218", Settings(pdf_checks=PdfCheckOptions(forbid_transparency=True))),
            ("PDF219", Settings(pdf_checks=PdfCheckOptions(forbid_optional_content=True))),
            ("PDF220", Settings(pdf_checks=PdfCheckOptions(forbid_signatures=True))),
            ("PDF221", Settings(pdf_checks=PdfCheckOptions(check_link_destinations=True))),
            ("PDF222", Settings(pdf_checks=PdfCheckOptions(forbid_link_borders=True))),
            ("PDF223", Settings(pdf_checks=PdfCheckOptions(check_pdf_structure_integrity=True))),
            ("PDF224", Settings(pdf_checks=PdfCheckOptions(require_display_doc_title=True))),
            (
                "PDF225",
                Settings(
                    pdf_checks=PdfCheckOptions(rendered_printable_margins_pt=(18, 18, 18, 18))
                ),
            ),
            ("PDF226", Settings(pdf_checks=PdfCheckOptions(detect_invisible_text=True))),
            ("PDF227", Settings(pdf_checks=PdfCheckOptions(max_ink_coverage_pct=300.0))),
            ("PDF228", Settings(pdf_checks=PdfCheckOptions(report_color_pages=True))),
            ("PDF229", Settings(pdf_checks=PdfCheckOptions(forbid_rich_black_text=True))),
            ("PDF230", Settings(pdf_checks=PdfCheckOptions(forbid_white_overprint=True))),
            ("PDF231", Settings(pdf_checks=PdfCheckOptions(check_stranded_headings=True))),
            ("PDF406", Settings(pdf_checks=PdfCheckOptions(verapdf_profile="ua2"))),
            ("PRV008", Settings(submission_checks=SubmissionOptions(scan_dead_regions=True))),
            (
                "NET009",
                Settings(online_checks=OnlineOptions(online=True, online_grounding=True)),
            ),
            ("STY402", Settings(manuscript_checks=ManuscriptCheckOptions(check_prose_typos=True))),
        )
        activation = opt_in_activation()
        for code, configured in cases:
            with self.subTest(code=code):
                kept = effective_settings(replace(configured, checks=selection(code)))
                cleared = effective_settings(replace(configured, checks=selection()))
                for group, fields_map in activation[code]:
                    for name, disabled in fields_map.items():
                        kept_val = (
                            kept.top_level_values()[name]
                            if group is None
                            else getattr(getattr(kept, group), name)
                        )
                        cleared_val = (
                            cleared.top_level_values()[name]
                            if group is None
                            else getattr(getattr(cleared, group), name)
                        )
                        orig_val = (
                            configured.top_level_values()[name]
                            if group is None
                            else getattr(getattr(configured, group), name)
                        )
                        self.assertEqual(kept_val, orig_val)
                        self.assertEqual(cleared_val, disabled)


if __name__ == "__main__":
    unittest.main()
