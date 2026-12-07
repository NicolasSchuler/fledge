"""Data-only catalogue for optional PDF measurements and object policies."""

from .pdf_rule_names import PdfRule
from .rule_definition import Rule, SettingTrigger

RULES = (
    Rule(
        code="PDF201",
        name=PdfRule.SECTION_PAGE_BUDGET,
        title="Section page budgets",
        description=(
            "Compare explicitly supplied inclusive page ranges with user-supplied "
            "section budgets; ranges outside the actual document are inconclusive."
        ),
        tests=(
            "tests.unit.checks.pdf.test_pdf_checks.PdfDetailTests.test_section_budget_accepts_rejects_and_marks_outside_ranges_uncertain",
        ),
        fix="Review the named section's content or correct its explicit page range and budget.",
        reviewable=True,
        triggers=(SettingTrigger(group="pdf_checks", fields=(("section_budgets", ()),)),),
    ),
    Rule(
        code="PDF202",
        name=PdfRule.RENDERED_TEXT_SIZE,
        title="Reported rendered text size",
        description=(
            "Compare Poppler text sizes with global or explicitly located regional "
            "minima. Integer rounding, absent text, unsupported rotation/crop and partial regions "
            "remain inconclusive. Raster/outlined text and semantic categories are not inferred."
        ),
        tests=(
            "tests.unit.checks.pdf.test_pdf_checks.PdfDetailTests.test_text_size_threshold_rounding_and_unmeasured_text_are_distinct",
            "tests.unit.checks.pdf.test_pdf_checks.PdfDetailTests.test_text_size_regions_apply_specific_minima_and_reject_partial_overlap",
        ),
        fix="Increase the reported text size in the listed region and inspect the page.",
        reviewable=True,
        triggers=(
            SettingTrigger(
                group="pdf_checks", fields=(("min_text_size_pt", None), ("text_size_regions", ()))
            ),
        ),
        optional_tools=("pdftohtml",),
    ),
    Rule(
        code="PDF203",
        name=PdfRule.PRINTABLE_TEXT_BOUNDS,
        title="Printable text bounds",
        description=(
            "Compare extractable text boxes with supplied margins or allowed regions. "
            "Advisory; image bounds, clipping paths, rotated/cropped pages and semantic object "
            "attribution are outside this adapter's measured scope."
        ),
        tests=(
            "tests.unit.checks.pdf.test_pdf_checks.PdfDetailTests.test_printable_bounds_accept_full_width_regions_and_flag_outside_text",
        ),
        fix="Inspect the listed text boxes and adjust layout or explicitly allowed regions.",
        reviewable=True,
        triggers=(
            SettingTrigger(
                group="pdf_checks",
                fields=(("printable_margins_pt", None), ("printable_regions", ())),
            ),
        ),
        optional_tools=("pdftohtml",),
        tuning_settings=(("pdf_checks", "geometry_tolerance_pt"),),
    ),
    Rule(
        code="PDF204",
        name=PdfRule.TEXT_OVERLAP,
        title="Text overlap candidates",
        description=(
            "Measure pairwise extractable-text rectangle intersections against an "
            "explicit area ratio; legitimate mathematical overlays may be reported. Advisory."
        ),
        tests=(
            "tests.unit.checks.pdf.test_pdf_checks.PdfDetailTests.test_text_overlap_candidates_have_geometric_evidence_and_bounded_scope",
        ),
        fix="Inspect the listed box intersections and repair unintended overlap.",
        reviewable=True,
        triggers=(SettingTrigger(group="pdf_checks", fields=(("overlap_min_area_ratio", None),)),),
        optional_tools=("pdftohtml",),
        tuning_settings=(("pdf_checks", "geometry_tolerance_pt"),),
    ),
    Rule(
        code="PDF205",
        name=PdfRule.SPARSE_PAGES,
        title="Sparse rendered page candidates",
        description=(
            "Compare bounded grayscale pixel coverage with an explicit minimum and "
            "background assumption. Exempt pages are supplied explicitly; intended blank pages "
            "and scan-only pages are not inferred. Advisory."
        ),
        tests=(
            "tests.unit.checks.pdf.test_pdf_checks.PdfDetailTests.test_sparse_pages_measure_ink_and_distinguish_missing_raster",
        ),
        fix="Review possible spillover/blank pages or record intended page exemptions.",
        reviewable=True,
        triggers=(
            SettingTrigger(
                group="pdf_checks",
                fields=(("min_page_ink_ratio", None), ("sparse_page_exemptions", ())),
                required=("min_page_ink_ratio",),
            ),
        ),
        tuning_settings=(
            ("pdf_checks", "background_gray"),
            ("pdf_checks", "ink_difference"),
            ("pdf_checks", "raster_dpi"),
        ),
    ),
    Rule(
        code="PDF206",
        name=PdfRule.REQUIRED_METADATA,
        title="Required PDF metadata",
        description=(
            "Require nonempty user-selected pdfinfo text properties. Presence does "
            "not establish rights, identity or semantic correctness."
        ),
        tests=(
            "tests.unit.checks.pdf.test_pdf_checks.PdfDetailTests.test_required_metadata_handles_missing_fields_and_ambiguous_evidence",
        ),
        fix=(
            "Set the required PDF properties in the sources, for example with hyperref's "
            "\\hypersetup{pdftitle={...}, pdfauthor={...}}, and build again."
        ),
        reviewable=True,
        triggers=(SettingTrigger(group="pdf_checks", fields=(("required_metadata", ()),)),),
    ),
    Rule(
        code="PDF207",
        name=PdfRule.METADATA_AGREEMENT,
        title="Expected PDF metadata agreement",
        description=(
            "Compare properties with supplied expected values using whitespace-only normalization. "
            "Source expansion, identity and author order equivalence are not inferred."
        ),
        tests=(
            "tests.unit.checks.pdf.test_pdf_checks.PdfDetailTests.test_metadata_agreement_preserves_case_and_author_order",
        ),
        fix="Reconcile the listed PDF properties with the supplied expected metadata.",
        reviewable=True,
        triggers=(
            SettingTrigger(fields=(("match_source_pdf_metadata", ()),)),
            SettingTrigger(group="pdf_checks", fields=(("expected_metadata", ()),)),
        ),
        activation_note="`match_source_pdf_metadata` needs a source project, not a standalone PDF.",
    ),
    Rule(
        code="PDF208",
        name=PdfRule.TAGGING_PRESENCE,
        title="PDF tagging presence",
        description=(
            "Require pdfinfo to report tagging present; this is not a reading-order, "
            "table/link structure, PDF/UA or general accessibility validation."
        ),
        tests=(
            "tests.unit.checks.pdf.test_pdf_checks.PdfDetailTests.test_tagging_presence_does_not_claim_semantic_accessibility",
        ),
        fix="Enable supported tagged-PDF output and review its semantic structure separately.",
        reviewable=True,
        triggers=(SettingTrigger(group="pdf_checks", fields=(("require_tagged", False),)),),
    ),
    Rule(
        code="PDF209",
        name=PdfRule.DOCUMENT_LANGUAGE,
        title="PDF language declaration",
        description=(
            "Inspect qpdf's resolved catalog language for required presence or an "
            "explicit expected language tag; unsupported encoding or missing qpdf is inconclusive."
        ),
        tests=(
            "tests.unit.checks.pdf.test_pdf_checks.PdfDetailTests.test_catalog_language_uses_resolved_objects_and_explicit_expectation",
        ),
        fix="Set the document's catalog language to the appropriate configured language tag.",
        reviewable=True,
        triggers=(
            SettingTrigger(
                group="pdf_checks",
                fields=(("require_language", False), ("expected_language", None)),
            ),
        ),
        optional_tools=("qpdf",),
    ),
    Rule(
        code="PDF210",
        name=PdfRule.ANNOTATION_POLICY,
        title="PDF annotation type policy",
        description=(
            "Inspect resolved page annotation objects for explicitly forbidden subtypes, including "
            "indirect objects. Missing/incomplete qpdf evidence is inconclusive."
        ),
        tests=(
            "tests.unit.checks.pdf.test_pdf_checks.PdfDetailTests.test_annotation_policy_reads_indirect_page_annotations",
        ),
        fix="Remove or convert the forbidden annotation types in a separate submission copy.",
        triggers=(
            SettingTrigger(group="pdf_checks", fields=(("forbidden_annotation_types", ()),)),
        ),
        optional_tools=("qpdf",),
    ),
    Rule(
        code="PDF211",
        name=PdfRule.ACTION_POLICY,
        title="PDF action-name candidates",
        description=(
            "Scan resolved reachable dictionaries for explicitly forbidden /S names. "
            "Advisory action candidates; opaque streams and orphan objects are excluded, and no "
            "malware-free guarantee is made."
        ),
        tests=(
            "tests.unit.checks.pdf.test_pdf_checks.PdfDetailTests.test_action_policy_scans_reachable_objects_without_echoing_payload",
        ),
        fix="Review the matched action types and remove disallowed active behavior from a copy.",
        triggers=(SettingTrigger(group="pdf_checks", fields=(("forbidden_action_types", ()),)),),
        optional_tools=("qpdf",),
    ),
    Rule(
        code="PDF212",
        name=PdfRule.INCLUDED_FIGURE_FONTS,
        title="Included PDF figure fonts",
        description=(
            "Inspect explicitly supplied input PDFs for configured embedding and "
            "Type 3 policies. A figure with no font resources has nothing to embed and passes; "
            "final-PDF attribution and bitmap Type 3 glyph classification are not established."
        ),
        tests=(
            "tests.unit.checks.pdf.test_pdf_checks.PdfDetailTests.test_included_figure_fonts_keep_source_attribution_and_unknown_coverage",
        ),
        fix="Re-export the named input PDF figure with the required font policy.",
        reviewable=True,
        triggers=(
            SettingTrigger(
                group="pdf_checks",
                fields=(
                    ("require_embedded_figure_fonts", False),
                    ("forbid_type3_figure_fonts", False),
                ),
            ),
        ),
        activation_note="Needs a source project with included PDF figures, not a standalone PDF.",
    ),
    Rule(
        code="PDF213",
        name=PdfRule.STROKE_WIDTH,
        title="Transformed PDF stroke width",
        description=(
            "Compare MuPDF trace stroke widths after uniform placement transforms "
            "with an explicit minimum. Hairlines/nonuniform transforms, raster lines and filled "
            "outlines are unmeasured; candidates remain advisory."
        ),
        tests=(
            "tests.unit.checks.pdf.test_pdf_checks.PdfDetailTests.test_stroke_width_applies_transform_and_rejects_hairline_or_anisotropic_measurements",
        ),
        fix="Inspect listed thin strokes and increase their width at the final placement scale.",
        reviewable=True,
        triggers=(SettingTrigger(group="pdf_checks", fields=(("min_stroke_width_pt", None),)),),
        optional_tools=("mutool",),
    ),
    Rule(
        code="PDF214",
        name=PdfRule.COLOR_SPACE_POLICY,
        title="Rendering color-space policy",
        description=(
            "Compare MuPDF trace rendering color-space names with an explicit allowed list. Source "
            "encoding, color-only meaning and perceptual accessibility are not inferred."
        ),
        tests=(
            "tests.unit.checks.pdf.test_pdf_checks.PdfDetailTests.test_rendered_color_policy_handles_allowed_disallowed_and_unmeasured_spaces",
        ),
        fix="Review disallowed rendering color spaces and export with the supplied policy.",
        reviewable=True,
        triggers=(SettingTrigger(group="pdf_checks", fields=(("allowed_color_spaces", ()),)),),
        optional_tools=("mutool",),
    ),
    Rule(
        code="PDF215",
        name=PdfRule.ASSUMED_TEXT_CONTRAST,
        title="Text contrast against supplied background",
        description=(
            "Compare opaque trace text colors against an explicitly supplied uniform "
            "background, treating DeviceRGB/Gray as sRGB. Actual backgrounds, raster text and "
            "compositing are not established; the comparison is advisory."
        ),
        tests=(
            "tests.unit.checks.pdf.test_pdf_checks.PdfDetailTests.test_assumed_text_contrast_handles_high_low_and_unmeasured_colors",
        ),
        fix="Review the named colors against the actual background and improve their contrast.",
        reviewable=True,
        triggers=(
            SettingTrigger(
                group="pdf_checks",
                fields=(("min_text_contrast", None), ("contrast_background_rgb", None)),
                required=("min_text_contrast", "contrast_background_rgb"),
            ),
        ),
        optional_tools=("mutool",),
    ),
    Rule(
        code="PDF216",
        name=PdfRule.GRAYSCALE_SEPARATION,
        title="Grayscale color separation candidates",
        description=(
            "Compare nominal sRGB luminance for distinct opaque DeviceRGB/Gray colors "
            "on each page against a supplied difference. Advisory; color-only meaning, proximity, "
            "raster palettes, compositing and perceptual accessibility are not inferred."
        ),
        tests=(
            "tests.unit.checks.pdf.test_pdf_checks.PdfDetailTests.test_grayscale_separation_flags_nominal_luminance_collisions_only",
        ),
        fix="Inspect the listed color pairs and add luminance, pattern or label distinctions.",
        reviewable=True,
        triggers=(
            SettingTrigger(
                group="pdf_checks", fields=(("min_grayscale_luminance_difference", None),)
            ),
        ),
        optional_tools=("mutool",),
    ),
    Rule(
        code="PDF217",
        name=PdfRule.BOOKMARKS_POLICY,
        title="PDF bookmarks/outlines presence policy",
        description=(
            "Check /Root /Outlines via qpdf against forbid_bookmarks or require_bookmarks."
        ),
        tests=(
            "tests.unit.checks.pdf.test_pdf_checks.PdfDetailTests.test_extended_qpdf_object_policies",
        ),
        fix=(
            "Enable or disable PDF bookmarks (for example hyperref bookmarks=true/false) "
            "and rebuild."
        ),
        reviewable=True,
        triggers=(
            SettingTrigger(
                group="pdf_checks",
                fields=(("forbid_bookmarks", False), ("require_bookmarks", False)),
            ),
        ),
        optional_tools=("qpdf",),
    ),
    Rule(
        code="PDF218",
        name=PdfRule.TRANSPARENCY_POLICY,
        title="PDF transparency and blending policy",
        description=(
            "Inspect reachable PDF dictionaries via qpdf for alpha < 1 (/CA, /ca), /SMask, "
            "or non-Normal /BM blend modes when forbid_transparency is enabled."
        ),
        tests=(
            "tests.unit.checks.pdf.test_pdf_checks.PdfDetailTests.test_extended_qpdf_object_policies",
        ),
        fix="Flatten transparency in figures or export without transparent alpha/blending.",
        reviewable=True,
        triggers=(SettingTrigger(group="pdf_checks", fields=(("forbid_transparency", False),)),),
        optional_tools=("qpdf",),
    ),
    Rule(
        code="PDF219",
        name=PdfRule.OPTIONAL_CONTENT_POLICY,
        title="PDF optional content groups (layers) policy",
        description=(
            "Check /Root /OCProperties via qpdf when forbid_optional_content is enabled to "
            "catch hidden Illustrator/Inkscape layers."
        ),
        tests=(
            "tests.unit.checks.pdf.test_pdf_checks.PdfDetailTests.test_extended_qpdf_object_policies",
        ),
        fix="Flatten optional layers when exporting PDF figures.",
        reviewable=True,
        triggers=(
            SettingTrigger(group="pdf_checks", fields=(("forbid_optional_content", False),)),
        ),
        optional_tools=("qpdf",),
    ),
    Rule(
        code="PDF220",
        name=PdfRule.SIGNATURES_POLICY,
        title="PDF digital signature policy",
        description=(
            "Reject reachable /FT /Sig fields, /Type /Sig dictionaries, and /Perms DocMDP/UR3 "
            "entries when forbid_signatures is enabled."
        ),
        tests=(
            "tests.unit.checks.pdf.test_pdf_checks.PdfDetailTests.test_extended_qpdf_object_policies",
        ),
        fix="Export an unsigned PDF copy before submission.",
        triggers=(SettingTrigger(group="pdf_checks", fields=(("forbid_signatures", False),)),),
        optional_tools=("qpdf",),
    ),
    Rule(
        code="PDF221",
        name=PdfRule.LINK_INTEGRITY,
        title="PDF link destination and URI integrity",
        description=(
            "Inspect /Subtype /Link annotations via qpdf (resolving /Names /Dests) to catch "
            "broken internal GoTo destinations and empty/local/draft URIs on any PDF."
        ),
        tests=(
            "tests.unit.checks.pdf.test_pdf_checks.PdfDetailTests.test_extended_qpdf_object_policies",
        ),
        fix="Repair the broken internal cross-reference or replace the draft/local URL.",
        reviewable=True,
        triggers=(
            SettingTrigger(group="pdf_checks", fields=(("check_link_destinations", False),)),
        ),
        optional_tools=("qpdf",),
    ),
    Rule(
        code="PDF222",
        name=PdfRule.LINK_BORDERS,
        title="Visible PDF link annotation borders",
        description=(
            "Flag /Subtype /Link annotations with visible rectangular border boxes (/Border or "
            "/BS /W > 0, or absent /Border defaulting to 1 pt) when forbid_link_borders is enabled."
        ),
        tests=(
            "tests.unit.checks.pdf.test_pdf_checks.PdfDetailTests.test_extended_qpdf_object_policies",
        ),
        fix="Use \\hypersetup{hidelinks} or colorlinks=true to suppress link border boxes.",
        reviewable=True,
        triggers=(SettingTrigger(group="pdf_checks", fields=(("forbid_link_borders", False),)),),
        optional_tools=("qpdf",),
    ),
    Rule(
        code="PDF223",
        name=PdfRule.STRUCTURAL_INTEGRITY,
        title="PDF structural integrity (qpdf --check)",
        description=(
            "Run qpdf --check to detect PDF syntax errors, damaged cross-reference tables, "
            "or structural warnings when check_pdf_structure_integrity is enabled."
        ),
        tests=(
            "tests.unit.checks.pdf.test_pdf_checks.PdfDetailTests.test_extended_qpdf_object_policies",
        ),
        fix="Re-export corrupt figures or rebuild the PDF with a clean TeX/graphics toolchain.",
        reviewable=True,
        triggers=(
            SettingTrigger(group="pdf_checks", fields=(("check_pdf_structure_integrity", False),)),
        ),
        optional_tools=("qpdf",),
    ),
    Rule(
        code="PDF224",
        name=PdfRule.VIEWER_AND_XMP_SYNC,
        title="DisplayDocTitle and XMP-vs-InfoDict sync",
        description=(
            "Check /ViewerPreferences /DisplayDocTitle = true (PDF/UA prerequisite) and/or "
            "agreement between pdfinfo Title/Author and XMP dc:title/dc:creator."
        ),
        tests=(
            "tests.unit.checks.pdf.test_pdf_checks.PdfDetailTests.test_extended_qpdf_object_policies",
        ),
        fix=(
            "Enable pdfdisplaydoctitle=true in \\hypersetup and keep InfoDict/XMP Title and "
            "Author synchronized."
        ),
        reviewable=True,
        triggers=(
            SettingTrigger(
                group="pdf_checks",
                fields=(("require_display_doc_title", False), ("require_xmp_info_sync", False)),
            ),
        ),
        optional_tools=("qpdf",),
    ),
    Rule(
        code="PDF225",
        name=PdfRule.RENDERED_MARGIN_BLEED,
        title="Rendered page-margin ink bleed",
        description=(
            "Inspect grayscale page renders for any ink outside rendered_printable_margins_pt "
            "(exempting optional rendered_margin_exempt_bands_pt header/footer bands). Advisory."
        ),
        tests=(
            "tests.unit.checks.pdf.test_pdf_checks.PdfDetailTests.test_rendered_margin_bleed_and_invisible_text",
        ),
        fix="Inspect overflowing figures, tables, rules or equations on the reported pages.",
        reviewable=True,
        triggers=(
            SettingTrigger(group="pdf_checks", fields=(("rendered_printable_margins_pt", None),)),
        ),
        tuning_settings=(
            ("pdf_checks", "rendered_margin_exempt_bands_pt"),
            ("pdf_checks", "background_gray"),
            ("pdf_checks", "ink_difference"),
            ("pdf_checks", "raster_dpi"),
        ),
    ),
    Rule(
        code="PDF226",
        name=PdfRule.INVISIBLE_TEXT,
        title="Hidden, transparent or micro-font PDF text",
        description=(
            "Inspect MuPDF text traces for Tr 3 invisible text (<ignore_text>), near-transparent "
            "text (alpha < 0.05), or micro-font spans below min_visible_font_size_pt. Advisory."
        ),
        tests=(
            "tests.unit.checks.pdf.test_pdf_checks.PdfDetailTests.test_rendered_margin_bleed_and_invisible_text",
        ),
        fix="Remove unintended hidden text layers or overly small figure labels.",
        reviewable=True,
        triggers=(SettingTrigger(group="pdf_checks", fields=(("detect_invisible_text", False),)),),
        optional_tools=("mutool",),
        tuning_settings=(("pdf_checks", "min_visible_font_size_pt"),),
    ),
    Rule(
        code="PDF406",
        name=PdfRule.VERAPDF_CONFORMANCE,
        title="veraPDF ISO PDF/UA and PDF/A conformance",
        description=(
            "Opt-in (pdf_checks.verapdf_profile or pdf_checks.verapdf_profile_file): validate "
            "the built PDF against an ISO PDF/UA or PDF/A profile (such as ua2, ua1, wt1r, 2b, "
            "4) or a custom XML validation profile using sandboxed veraPDF."
        ),
        tests=(
            "tests.unit.checks.pdf.test_pdf_conformance.PdfConformanceAndToolAdapterTests.test_verapdf_ghostscript_rich_black_and_overprint",
        ),
        fix="Resolve the reported PDF/UA or PDF/A validation clauses and rebuild.",
        reviewable=True,
        triggers=(
            SettingTrigger(
                group="pdf_checks",
                fields=(("verapdf_profile", None), ("verapdf_profile_file", None)),
            ),
        ),
        tuning_settings=(
            ("pdf_checks", "verapdf_max_failures_displayed"),
            ("pdf_checks", "verapdf_memory_mb"),
        ),
        optional_tools=("verapdf",),
    ),
    Rule(
        code="PDF227",
        name=PdfRule.INK_COVERAGE,
        title="CMYK total area ink coverage limit",
        description=(
            "Opt-in (pdf_checks.max_ink_coverage_pct): measure per-page CMYK total area coverage "
            "via Ghostscript (-dSAFER -sDEVICE=ink_cov) for print-production ink limits."
        ),
        tests=(
            "tests.unit.checks.pdf.test_pdf_conformance.PdfConformanceAndToolAdapterTests.test_verapdf_ghostscript_rich_black_and_overprint",
        ),
        fix=(
            "Reduce heavy CMYK ink coverage on the reported pages or convert figures with a "
            "press ICC profile."
        ),
        reviewable=True,
        triggers=(SettingTrigger(group="pdf_checks", fields=(("max_ink_coverage_pct", None),)),),
        tuning_settings=(
            ("pdf_checks", "ink_coverage_dpi"),
            ("pdf_checks", "ink_coverage_box"),
            ("pdf_checks", "ink_coverage_icc_profile"),
        ),
        optional_tools=("gs",),
    ),
    Rule(
        code="PDF228",
        name=PdfRule.COLOR_PAGES,
        title="Color vs grayscale print-page inventory",
        description=(
            "Opt-in (pdf_checks.report_color_pages): list every page with non-zero C, M, or Y ink "
            "via Ghostscript (-dSAFER -sDEVICE=ink_cov) to budget print color-page charges."
        ),
        tests=(
            "tests.unit.checks.pdf.test_pdf_conformance.PdfConformanceAndToolAdapterTests.test_verapdf_ghostscript_rich_black_and_overprint",
        ),
        fix="Convert unintended color elements on monochrome pages to pure black/grayscale.",
        reviewable=True,
        triggers=(SettingTrigger(group="pdf_checks", fields=(("report_color_pages", False),)),),
        tuning_settings=(
            ("pdf_checks", "ink_coverage_dpi"),
            ("pdf_checks", "ink_coverage_box"),
            ("pdf_checks", "ink_coverage_icc_profile"),
        ),
        optional_tools=("gs",),
    ),
    Rule(
        code="PDF229",
        name=PdfRule.RICH_BLACK_TEXT,
        title="CMYK rich-black text",
        description=(
            "Opt-in (pdf_checks.forbid_rich_black_text): inspect MuPDF traces for CMYK text "
            "painted with both heavy K and non-trivial C/M/Y plates (rich black), which causes "
            "registration fuzziness in print. Advisory."
        ),
        tests=(
            "tests.unit.checks.pdf.test_pdf_conformance.PdfConformanceAndToolAdapterTests.test_verapdf_ghostscript_rich_black_and_overprint",
        ),
        fix="Paint body text in pure 100% K (DeviceGray 0 or CMYK 0 0 0 1) instead of rich black.",
        reviewable=True,
        triggers=(SettingTrigger(group="pdf_checks", fields=(("forbid_rich_black_text", False),)),),
        optional_tools=("mutool",),
    ),
    Rule(
        code="PDF230",
        name=PdfRule.WHITE_OVERPRINT,
        title="PDF overprint graphics state",
        description=(
            "Opt-in (pdf_checks.forbid_white_overprint): inspect reachable ExtGState dictionaries "
            "via qpdf for /OP true or /op true overprint states that can make white elements "
            "vanish on press RIPs."
        ),
        tests=(
            "tests.unit.checks.pdf.test_pdf_conformance.PdfConformanceAndToolAdapterTests.test_verapdf_ghostscript_rich_black_and_overprint",
        ),
        fix="Disable overprint (/OP false /op false) in exported graphics and rebuild.",
        reviewable=True,
        triggers=(SettingTrigger(group="pdf_checks", fields=(("forbid_white_overprint", False),)),),
        optional_tools=("qpdf",),
    ),
    Rule(
        code="PDF231",
        name=PdfRule.STRANDED_HEADINGS,
        title="Stranded headings at column or page bottoms",
        description=(
            "Opt-in (pdf_checks.check_stranded_headings): inspect Poppler text geometry for "
            "heading-sized text boxes isolated near the bottom of a page or column with no "
            "following body text on that page. Advisory."
        ),
        tests=(
            "tests.unit.checks.style.test_editorial_suggestions.EditorialSuggestionTests.test_generic_caps_and_stranded_headings",
        ),
        fix=(
            "Keep headings with their following paragraph (avoid manual breaks or excessive "
            "penalties)."
        ),
        reviewable=True,
        triggers=(
            SettingTrigger(group="pdf_checks", fields=(("check_stranded_headings", False),)),
        ),
        optional_tools=("pdftohtml",),
    ),
)
