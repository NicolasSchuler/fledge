"""Data-only catalogue for cheap submission-readiness checks and their opt-in policies."""

from .rule_definition import Rule, SettingTrigger

RULES = (
    Rule(
        code="TEX009",
        name="source.bibliography_bbl",
        title="Generated bibliography shipped with the sources",
        description=(
            "Default check: the selected document reads a .bib file through BibTeX "
            "(\\bibliography) or biblatex (\\addbibresource), but no generated .bbl with the "
            "main file's name sits beside the main file. A service that compiles without "
            "running BibTeX or Biber then produces empty citations. Most services run the "
            "bibliography backend themselves when no .bbl is uploaded (arXiv does, and gives "
            "an uploaded .bbl precedence), so by default the missing file is recorded as a "
            "not-applicable scope note, listed only with --show-passed and in JSON or HTML "
            "reports, and does not change the outcome. With "
            "submission_checks.venue_runs_bibliography_tools = false, or require_bbl = true, "
            "it is a warning, and prepare ships the .bbl its verified build generated."
        ),
        tests=(
            "tests.unit.checks.submission.test_submission_readiness.BibliographyBblTests.test_bib_without_bbl_is_a_note_and_bbl_passes",
            "tests.unit.checks.submission.test_submission_readiness.BibliographyBblTests.test_require_bbl_makes_a_missing_bbl_a_warning",
            "tests.unit.checks.submission.test_submission_readiness.BibliographyBblTests.test_no_bib_resource_or_no_main_reports_nothing",
        ),
        fix=(
            "Only needed when the receiving service does not run BibTeX or Biber: set "
            "submission_checks.venue_runs_bibliography_tools = false, and prepare ships the "
            "<main>.bbl its verified build generated; for check, build locally and keep the "
            "generated <main>.bbl next to the main file. Biber-generated .bbl files must match "
            "the biblatex version of the compiling service. For BibTeX, "
            "source_transforms.inline_bibliography (TEX203) can inline the .bbl instead."
        ),
        tuning_settings=(
            ("bbl_checks", "venue_runs_bibliography_tools"),
            ("bbl_checks", "require_bbl"),
        ),
    ),
    Rule(
        code="BIB109",
        name="bibliography.bbl_coverage",
        title="Shipped .bbl covers cited keys",
        description=(
            "Opt-in (submission_checks.check_bbl_coverage): compare literal citation keys in the "
            "selected source graph with \\bibitem (BibTeX) or \\entry/\\keyalias (biblatex) keys "
            "in the shipped <main>.bbl. \\nocite{*} additions and entry content are not "
            "checked; dynamic citations are inconclusive. Without a shipped <main>.bbl the "
            "coverage is an inconclusive warning that defers to TEX009."
        ),
        tests=(
            "tests.unit.checks.submission.test_submission_readiness.BibliographyBblTests.test_bbl_coverage_reports_missing_keys_and_parses_both_formats",
            "tests.unit.checks.submission.test_submission_readiness.BibliographyBblTests.test_bbl_coverage_is_inconclusive_for_dynamic_citations",
        ),
        fix=(
            "Rebuild the bibliography after the last citation change and ship the regenerated "
            "<main>.bbl, or correct the reported citation keys."
        ),
        triggers=(SettingTrigger(group="bbl_checks", fields=(("check_bbl_coverage", False),)),),
    ),
    Rule(
        code="BIB110",
        name="bibliography.bbl_format_version",
        title="Shipped biblatex .bbl matches the target format",
        description=(
            "Opt-in (submission_checks.biblatex_bbl_format_version): compare the format "
            "version on the second line of a shipped biblatex <main>.bbl, such as "
            "'% $ biblatex bbl format version 3.3 $', with the version used by the service that "
            "reads the shipped .bbl instead of running Biber (arXiv does when one is uploaded). "
            "biblatex there reports a wrong format version for any other value. BibTeX .bbl "
            "files and "
            "documents without a literal .bib resource are not applicable; without a shipped "
            "<main>.bbl the result is an inconclusive warning "
            "that defers to TEX009. Only the header is compared, not the entries."
        ),
        tests=(
            "tests.unit.checks.submission.test_submission_readiness.BibliographyBblTests.test_bbl_format_version_matches_the_configured_target",
            "tests.unit.checks.submission.test_submission_readiness.BibliographyBblTests.test_bbl_format_version_setting_is_validated_and_reaches_the_check",
        ),
        fix=(
            "Build with the biblatex release of the target service's TeX Live (its "
            "instructions name the release; TeX Live 2026 writes format 3.3), then ship the "
            "regenerated <main>.bbl. Otherwise, choose a service or backend that runs Biber."
        ),
        triggers=(
            SettingTrigger(group="bbl_checks", fields=(("biblatex_bbl_format_version", None),)),
        ),
    ),
    Rule(
        code="TEX010",
        name="source.hyperref_load_order",
        title="Package load order relative to hyperref",
        description=(
            "Default advisory: in the expanded literal preamble, cleveref, hypcap, bookmark, "
            "glossaries, glossaries-extra, algorithm, arydshln, autonum or ellipsis is declared "
            "before hyperref, or float, footmisc, xr-hyper, amsmath or setspace is declared "
            "after hyperref. Conditional, grouped and macro-generated declarations and packages "
            "loaded inside local style files are not interpreted."
        ),
        tests=(
            "tests.unit.checks.submission.test_submission_readiness.HyperrefOrderTests.test_packages_before_hyperref_are_reported",
            "tests.unit.checks.submission.test_submission_readiness.HyperrefOrderTests.test_correct_order_conditionals_and_missing_hyperref_are_not_reported",
            "tests.unit.checks.submission.test_submission_readiness.SourceHygieneTests.test_expanded_hyperref_order_and_package_conflicts",
        ),
        fix=(
            "Place packages that must precede hyperref (float, footmisc, xr-hyper, amsmath, "
            "setspace) before \\usepackage{hyperref}, and packages that patch hyperref "
            "(cleveref, hypcap, bookmark, glossaries, algorithm, arydshln, autonum, ellipsis) "
            "after it."
        ),
    ),
    Rule(
        code="TEX011",
        name="source.eps_figures",
        title="EPS/PS figures in a PDF-producing build",
        description=(
            "Default check: the selected document includes .eps or .ps graphics. No engine "
            "converts them in Fledge's isolated build: pdfLaTeX and LuaLaTeX convert EPS only "
            "through epstopdf, which needs shell escape, and XeLaTeX only through Ghostscript, "
            "and both are disabled. TeX Live 2023 and earlier then print the file name in "
            "place of the figure without an error, so the build may pass with the figure "
            "missing; arXiv converts no figures either. A figure without its converted PDF "
            "beside it blocks. A shipped <name>-eps-converted-to.pdf, which TeX Live 2024 and "
            "later use, only warns, because earlier releases and XeLaTeX ignore it."
        ),
        tests=(
            "tests.unit.checks.submission.test_submission_readiness.FigureTests.test_eps_figures_block_unless_their_converted_pdf_is_shipped",
        ),
        fix=(
            "Convert each figure to PDF (for example with epstopdf), include the PDF "
            "(\\includegraphics{figs/plot} finds figs/plot.pdf) and ship it with the sources."
        ),
    ),
    Rule(
        code="TEX012",
        name="source.generated_lists",
        title="Generated index and glossary files shipped with the sources",
        description=(
            "Default check: the selected document prints an index (\\printindex), a glossary "
            "or list of acronyms (\\printglossary, \\printglossaries, \\printacronyms) or a "
            "nomenclature (\\printnomenclature), but the generated file TeX reads for it "
            "(<main>.ind, .gls, .acr or .nls, or <name>.ind for a named index) is not beside "
            "the main file. A service that runs neither makeindex nor makeglossaries, arXiv "
            "among them, then prints the list empty. prepare ships the files its verified "
            "build generated, so the prepared package has them. A missing file is a "
            "not-applicable scope note unless submission_checks.venue_runs_index_tools = false "
            "(set by the arxiv preset) makes it a warning. A preparation build that read no "
            "such file although the document wrote entries for it reports the file and the "
            "tool that would write it."
        ),
        tests=(
            "tests.unit.checks.submission.test_submission_readiness.GeneratedListTests.test_missing_index_and_glossary_files_are_notes_by_default",
            "tests.unit.checks.submission.test_submission_readiness.GeneratedListTests.test_a_venue_without_index_tools_makes_a_missing_file_a_warning",
            "tests.unit.checks.submission.test_submission_readiness.GeneratedListTests.test_shipped_lists_pass_and_documents_without_lists_report_nothing",
            "tests.unit.checks.submission.test_submission_readiness.NeverCreatedListTests.test_a_list_the_build_never_got_is_reported_with_its_tool",
            "tests.unit.checks.submission.test_submission_readiness.NeverCreatedListTests.test_the_baseline_build_reports_the_lists_it_never_got",
            "tests.unit.checks.submission.test_submission_readiness.NeverCreatedListTests.test_a_glossary_written_for_xindy_says_that_xindy_is_not_available",
        ),
        fix=(
            "Run fledge prepare, which ships the index and glossary files its verified build "
            "generated; for check, build locally and keep the generated files next to the "
            "main file."
        ),
        tuning_settings=(("bbl_checks", "venue_runs_index_tools"),),
    ),
    Rule(
        code="TEX013",
        name="source.venue_engine",
        title="Engine offered by the receiving service",
        description=(
            "Compare the chosen engine with submission_checks.venue_engines when that list "
            "is configured. The arxiv preset lists pdflatex and xelatex, because arXiv's "
            "processors are tex, pdftex, latex (DVI), pdflatex and xelatex, not LuaLaTeX."
        ),
        tests=(
            "tests.unit.checks.submission.test_submission_readiness.VenueEngineTests.test_an_engine_the_venue_does_not_offer_warns",
        ),
        fix=(
            "Build with an engine the service offers (for example --engine pdflatex), or "
            "submit where the document's engine is offered."
        ),
        # The venue's engine list is not a selection reset policy.
        triggers=(
            SettingTrigger(
                group="bbl_checks", fields=(("venue_engines", ()),), catalogue_only=True
            ),
        ),
    ),
    Rule(
        code="TEX014",
        name="source.engine_packages",
        title="Packages the build engine cannot run",
        description=(
            "Default check: the expanded literal preamble loads a package that stops with an "
            "error under the engine the document builds with (the engine setting, else the "
            "main file's % !TEX program comment, else pdfLaTeX). fontspec, unicode-math, "
            "polyglossia, fontsetup and xltxtra need XeLaTeX or LuaLaTeX; xeCJK and mathspec "
            "need XeLaTeX; luacode, luatexja and luaotfload need LuaLaTeX. Found without "
            "running TeX, so inspect reports it too. Conditional, grouped and "
            "macro-generated declarations and packages loaded inside local style files are "
            "not interpreted."
        ),
        tests=(
            "tests.unit.checks.submission.test_submission_readiness.EnginePackageTests.test_a_package_the_engine_cannot_run_warns_with_its_line",
            "tests.unit.checks.submission.test_submission_readiness.EnginePackageTests.test_a_chosen_engine_that_runs_the_packages_passes",
            "tests.unit.checks.submission.test_submission_readiness.EnginePackageTests.test_packages_that_need_different_engines_say_so",
        ),
        fix=(
            "Choose an engine that runs the package: add % !TEX program = xelatex (or "
            "lualatex) as the first line of the main file, pass --engine, or set engine in "
            "fledge.toml."
        ),
    ),
    Rule(
        code="TEX015",
        name="source.package_conflicts",
        title="Conflicting packages or option clashes",
        description=(
            "Default advisory: in the expanded literal preamble, detects mutually conflicting "
            "packages (such as natbib with biblatex, cite with natbib, subcaption with "
            "subfigure/subfig, algorithm2e with algorithmicx/algpseudocode), legacy inputenc/"
            "fontenc under XeLaTeX/LuaLaTeX, or duplicate \\usepackage declarations with "
            "differing option lists."
        ),
        tests=(
            "tests.unit.checks.submission.test_submission_readiness.SourceHygieneTests.test_expanded_hyperref_order_and_package_conflicts",
        ),
        fix="Remove the conflicting package or merge differing options into one \\usepackage call.",
        reviewable=True,
    ),
    Rule(
        code="TEX016",
        name="source.distorted_includegraphics",
        title="Graphics width and height without keepaspectratio",
        description=(
            "Default advisory: \\includegraphics specifies both width and height without "
            "keepaspectratio (or with keepaspectratio=false), which stretches the figure if "
            "the aspect ratios differ."
        ),
        tests=(
            "tests.unit.checks.submission.test_submission_readiness.SourceHygieneTests.test_distorted_includegraphics_unnumbered_labels_tabular_footnotes_and_unicode",
        ),
        fix="Specify only width or height, or add keepaspectratio to \\includegraphics options.",
        reviewable=True,
    ),
    Rule(
        code="TEX017",
        name="source.unnumbered_label",
        title="Label attached to an unnumbered target",
        description=(
            "Default advisory: \\label appears inside a starred math environment, on a "
            "\\nonumber/\\notag math row, or immediately after an unnumbered starred section "
            "heading, causing references to bind silently to an earlier counter."
        ),
        tests=(
            "tests.unit.checks.submission.test_submission_readiness.SourceHygieneTests.test_distorted_includegraphics_unnumbered_labels_tabular_footnotes_and_unicode",
        ),
        fix="Remove the label or attach it to a numbered heading, equation or float caption.",
        reviewable=True,
    ),
    Rule(
        code="TEX018",
        name="source.footnote_in_tabular",
        title="Footnote directly inside a tabular environment",
        description=(
            "Default advisory: \\footnote appears directly inside tabular/tabular*/tabularx/"
            "tabulary/array outside minipage/savenotes when neither tablefootnote nor "
            "footnotehyper is loaded; standard LaTeX silently drops the footnote text."
        ),
        tests=(
            "tests.unit.checks.submission.test_submission_readiness.SourceHygieneTests.test_distorted_includegraphics_unnumbered_labels_tabular_footnotes_and_unicode",
        ),
        fix=(
            "Use \\footnotemark/\\footnotetext, wrap the table in minipage/savenotes, or load "
            "tablefootnote/footnotehyper."
        ),
        reviewable=True,
    ),
    Rule(
        code="TEX019",
        name="source.invisible_unicode",
        title="Invisible, zero-width or bidi Unicode characters",
        description=(
            "Default advisory: active manuscript .tex and .bib files contain invisible "
            "zero-width/soft-hyphen/mid-file-BOM/bidi-control Unicode characters, or a "
            "non-breaking space inside a TeX key or .bib header."
        ),
        tests=(
            "tests.unit.checks.submission.test_submission_readiness.SourceHygieneTests.test_distorted_includegraphics_unnumbered_labels_tabular_footnotes_and_unicode",
        ),
        fix="Remove the reported invisible/bidi character or replace NBSP with ASCII space.",
        reviewable=True,
    ),
    Rule(
        code="TEX020",
        name="source.url_hygiene",
        title="Draft, local or malformed URLs in TeX sources",
        description=(
            "Default advisory: checks literal \\url and \\href targets offline for scheme-less "
            "www.* links, file:// URIs, localhost addresses, private Overleaf project URLs, and "
            "unescaped %/# characters inside nested arguments."
        ),
        tests=(
            "tests.unit.checks.submission.test_submission_readiness.SourceHygieneTests.test_url_hygiene_flags_local_draft_and_nested_special_urls",
        ),
        fix=(
            "Use a public https:// URL, escape %/# inside moving arguments, or remove "
            "local/editor links."
        ),
        reviewable=True,
    ),
    Rule(
        code="TEX021",
        name="source.external_documents",
        title="External document (.aux) cross-reference integrity",
        description=(
            "Default advisory: inspects literal \\externaldocument[prefix]{target} commands, "
            "verifies that each <target>.aux file exists in the project, and checks prefixed "
            "cross-references against \\newlabel entries in <target>.aux."
        ),
        tests=(
            "tests.unit.checks.submission.test_submission_readiness.SourceHygieneTests.test_xr_external_documents_and_arxiv_readme_checks",
        ),
        fix=(
            "Rebuild and include each referenced <target>.aux file beside the manuscript, and "
            "verify prefixed cross-document labels match."
        ),
        reviewable=True,
    ),
    Rule(
        code="PKG009",
        name="package.arxiv_readme",
        title="arXiv 00README manifest validation",
        description=(
            "Default advisory: when a project ships 00README.json or 00README.XXX, validates "
            "syntax, listed files, toplevel main file match, and declared compiler against the "
            "selected main source and TeX engine."
        ),
        tests=(
            "tests.unit.checks.submission.test_submission_readiness.SourceHygieneTests.test_xr_external_documents_and_arxiv_readme_checks",
        ),
        fix=(
            "Update 00README.json / 00README.XXX so its toplevel and compiler match the "
            "submission, or set source_transforms.emit_arxiv_readme = true."
        ),
        reviewable=True,
    ),
    Rule(
        code="PRV007",
        name="submission.private_comment_markers",
        title="Comments carrying private-note markers",
        description=(
            "Default advisory over TeX comments in shipped .tex/.ltx/.latex files: reviewer or "
            "rebuttal correspondence, distribution restrictions such as 'do not submit' or "
            "'confidential', 'note to self' and 'NS:'-style notes whose capital letters are the "
            "initials of a literal \\author name (other acronyms such as 'MLP:' are ignored, "
            "and so are initials when no literal author name is available). Only "
            "locations and marker categories are reported. This narrow scan is separate from "
            "the opt-in PRV005 comment policy and does not establish anonymity."
        ),
        tests=(
            "tests.unit.checks.submission.test_submission_readiness.PrivateMarkerTests.test_private_markers_report_locations_and_categories_only",
            "tests.unit.checks.submission.test_submission_readiness.PrivateMarkerTests.test_ordinary_template_and_technical_comments_are_not_reported",
        ),
        fix=(
            "Delete or rewrite the reported comments before submission, or set "
            'source_transforms.comment_policy = "all" so the prepared copy omits comments.'
        ),
        reviewable=True,
    ),
)
