"""Data-only catalogue for checks over build and recorder evidence."""

from .rule_definition import Rule, SettingTrigger

RULES = (
    Rule(
        code="BLD101",
        name="build.overfull_tolerance",
        title="Configured overfull-box tolerance",
        description=(
            "Compare numerical final-log box overflow with an explicit tolerance in TeX "
            "points; incomplete build/log evidence cannot pass."
        ),
        tests=(
            "tests.unit.checks.build.test_build_checks.BuildCheckTests.test_overfull_tolerance",
        ),
        fix="Reflow the reported content or correct the explicit tolerance, then rebuild.",
        triggers=(SettingTrigger(group="build_checks", fields=(("overfull_tolerance_pt", None),)),),
    ),
    Rule(
        code="BLD102",
        name="build.loaded_package_policy",
        title="Recorder-observed package policy",
        description=(
            "Apply explicit allow/deny/required sets to transitive .sty and .cls inputs "
            "observed by the build recorder."
        ),
        tests=(
            "tests.unit.checks.build.test_build_checks.BuildCheckTests.test_loaded_package_policy",
            "tests.unit.checks.build.test_build_checks.BuildCheckTests."
            "test_recorder_collects_loaded_packages_and_rejects_empty_trace",
        ),
        fix=(
            "Review all loaded class/package filenames, replace forbidden dependencies, or "
            "update the explicit policy."
        ),
        not_checked_area="forbidden_packages",
        triggers=(
            SettingTrigger(
                group="build_checks",
                fields=(
                    ("allowed_loaded_packages", None),
                    ("forbidden_loaded_packages", ()),
                    ("required_loaded_packages", ()),
                ),
            ),
        ),
    ),
    Rule(
        code="BLD103",
        name="build.package_date",
        title="Minimum declared package date",
        description=(
            "Compare a loaded package's bounded literal ProvidesClass/ProvidesPackage header "
            "date to an author-specified minimum; this is not authenticity verification."
        ),
        tests=(
            "tests.unit.checks.build.test_build_checks.BuildCheckTests.test_package_dates",
            "tests.unit.checks.build.test_build_checks.BuildCheckTests."
            "test_inactive_and_ambiguous_package_headers_never_supply_a_required_date",
        ),
        fix=(
            "Supply the intended compatible class/package release, or update the explicit "
            "minimum date after review."
        ),
        reviewable=True,
        triggers=(SettingTrigger(group="build_checks", fields=(("minimum_package_dates", ()),)),),
    ),
    Rule(
        code="BLD104",
        name="build.local_package_shadow",
        title="Existing local package shadow",
        description=(
            "Look up a system counterpart from an empty sandboxed workspace for each loaded "
            "local class/package; report intentional-override candidates as advisories."
        ),
        tests=("tests.unit.checks.build.test_build_checks.BuildCheckTests.test_shadow_lookup",),
        fix=(
            "Compare the local class/package with the intended template or toolchain and "
            "retain overrides only when deliberate."
        ),
        reviewable=True,
        triggers=(
            SettingTrigger(group="build_checks", fields=(("check_local_package_shadows", False),)),
        ),
    ),
    Rule(
        code="BLD105",
        name="build.tex_distribution",
        title="Local TeX distribution release",
        description=(
            "Record the TeX distribution named by the baseline build's single engine version "
            "probe (for example TeX Live 2026) as information. Opt-in "
            "build_checks.expected_texlive_year turns a different or unidentified release into "
            "a warning; missing version evidence is inconclusive, never a pass."
        ),
        tests=(
            "tests.unit.checks.build.test_build_checks.TexDistributionTests.test_records_texlive_year_and_compares_explicit_expectation",
            "tests.unit.checks.build.test_build_checks.TexDistributionTests.test_missing_or_unrecognized_version_is_inconclusive",
        ),
        fix=(
            "Build with the TeX Live release the receiving service documents (arXiv lists its "
            "current one), or correct expected_texlive_year; rerun after changing toolchains."
        ),
        # The distribution observation itself is default-on; the trigger adds a policy threshold.
        triggers=(SettingTrigger(group="build_checks", fields=(("expected_texlive_year", None),)),),
        default_observation=True,
    ),
    Rule(
        code="BLD106",
        name="build.engine",
        title="Engine selection",
        description=(
            "Record which TeX engine built the document and what chose it: the engine setting "
            "(--engine or the settings file), the main file's % !TEX program comment, or the "
            "pdfLaTeX default. A comment that names a program Fledge cannot run is a warning."
        ),
        tests=(
            "tests.unit.build.test_engine_selection.EngineChoiceTests.test_priority_setting_comment_default",
            "tests.unit.build.test_engine_selection.EngineChoiceTests.test_unusable_comment_is_a_warning",
        ),
        fix=(
            "Choose the engine the document is written for with --engine, the engine setting "
            "or a % !TEX program comment among the first lines of the main file."
        ),
    ),
    Rule(
        code="BLD107",
        name="build.latexmk_configuration",
        title="Project latexmk configuration not executed",
        description=(
            "Report a latexmkrc or .latexmkrc in the project, which Fledge never executes "
            "(latexmk runs with -norc), and what it would change: the engine its $pdf_mode "
            "selects, custom rules and shell escape. A different engine is a warning."
        ),
        tests=(
            "tests.unit.build.test_engine_selection.LatexmkConfigurationTests.test_engine_and_rules_are_named",
            "tests.unit.build.test_engine_selection.LatexmkConfigurationTests.test_matching_or_absent_configuration",
        ),
        fix=(
            "Choose the engine with --engine, the engine setting or a % !TEX program comment; "
            "Fledge's own rules already run makeindex, makeglossaries and the nomencl index."
        ),
        reviewable=True,
    ),
    Rule(
        code="BLD108",
        name="build.host_fonts",
        title="Fonts outside the project and the TeX distribution",
        description=(
            "Report fonts that a XeLaTeX or LuaLaTeX build loaded from this computer's font "
            "folders rather than from the project or the TeX distribution, read from the XDV "
            "file or the LuaLaTeX font cache. Paths are compared after resolving links, so a "
            "system font folder entry that links into a TeX tree is a TeX font. The archive "
            "rebuilds here, but not on a computer that lacks those fonts."
        ),
        tests=(
            "tests.unit.build.test_build_fonts.HostFontTests.test_fonts_outside_the_trees_are_reported",
            "tests.unit.build.test_build_fonts.HostFontTests.test_project_and_distribution_fonts_pass",
        ),
        fix=(
            "Copy the font files into the project and load them by file name, if their license "
            "allows, or use a font that the TeX distribution ships."
        ),
        reviewable=True,
    ),
    Rule(
        code="BLD011",
        name="build.unused_global_option",
        title="Unused class options",
        description=(
            "Report LaTeX's warning that a class option was used by neither the class nor any "
            "package, which usually means a misspelled option such as twocolumns."
        ),
        tests=(
            "tests.unit.build.test_build_log.NewLogRuleTests.test_each_rule_reports_its_message",
            "tests.unit.build.test_build_log.NewLogRuleTests.test_clean_log_reports_none_of_the_new_rules",
        ),
        fix=(
            "Correct the spelling of the reported option in \\documentclass, or remove it if "
            "no package uses it."
        ),
        reviewable=True,
    ),
    Rule(
        code="BLD012",
        name="build.float_too_large",
        title="Floats too large for the page",
        description=(
            "Report LaTeX's warning that a figure or table is taller than the text area, so "
            "it overlaps the margin or the page foot."
        ),
        tests=(
            "tests.unit.build.test_build_log.NewLogRuleTests.test_each_rule_reports_its_message",
            "tests.unit.build.test_build_log.NewLogRuleTests.test_clean_log_reports_none_of_the_new_rules",
        ),
        fix="Make the reported float smaller, for example by scaling its content, and rebuild.",
        reviewable=True,
    ),
    Rule(
        code="BLD013",
        name="build.pdf_string_token",
        title="Removed tokens in PDF strings",
        description=(
            "Note hyperref's warning that a command or math in a heading or title cannot "
            "appear in a PDF string, such as a bookmark, and was removed there. A suggestion, "
            "off unless selected explicitly."
        ),
        tests=(
            "tests.unit.build.test_build_log.NewLogRuleTests.test_each_rule_reports_its_message",
            "tests.unit.build.test_build_log.NewLogRuleTests.test_clean_log_reports_none_of_the_new_rules",
        ),
        fix=(
            "Give the heading a plain-text bookmark with \\texorpdfstring{TeX version}{text "
            "version}, or ignore the note when the bookmark reads well."
        ),
        reviewable=True,
        suggestion=True,
        reference_url="https://ctan.org/pkg/hyperref",
    ),
    Rule(
        code="BLD014",
        name="build.obsolete_package",
        title="Obsolete or deprecated packages and commands",
        description=(
            "Note class and package warnings that call a package, option or command obsolete "
            "or deprecated, such as fixltx2e or the LaTeX 2.09 font commands. A suggestion, "
            "off unless selected explicitly; STY101 and STY102 find such constructs in the "
            "sources without a build."
        ),
        tests=(
            "tests.unit.build.test_build_log.NewLogRuleTests.test_each_rule_reports_its_message",
            "tests.unit.build.test_build_log.NewLogRuleTests.test_clean_log_reports_none_of_the_new_rules",
        ),
        fix=(
            "Follow the replacement the warning names, or remove the obsolete package; check "
            "the PDF for changes afterwards."
        ),
        reviewable=True,
        suggestion=True,
        reference_url="https://mirrors.ctan.org/info/l2tabu/english/l2tabuen.pdf",
    ),
    Rule(
        code="BLD015",
        name="build.bibliography_warning",
        title="Bibliography tool warnings",
        description=(
            "Note the warnings BibTeX or Biber wrote to their log (.blg), such as an empty "
            "required field or a duplicate entry: one suggestion per distinct warning, off "
            "unless selected explicitly, which never changes the outcome."
        ),
        tests=(
            "tests.unit.build.test_build_log.BibliographyLogTests.test_bibtex_and_biber_warnings",
            "tests.unit.build.test_build_log.BibliographyLogTests.test_clean_logs_and_many_warnings",
        ),
        fix=(
            "Correct the named entry in the .bib file, or ignore the warning after reviewing "
            "the reference in the PDF."
        ),
        reviewable=True,
        suggestion=True,
        reference_url="https://ctan.org/pkg/bibtex",
    ),
    Rule(
        code="BLD016",
        name="build.duplicate_destination",
        title="Duplicate PDF link destinations",
        description=(
            "Report pdfTeX/LuaTeX warnings that multiple hyperref anchors share one destination "
            "identifier, which causes internal hyperlinks to jump to the wrong page."
        ),
        tests=(
            "tests.unit.build.test_build_log.NewLogRuleTests.test_extended_log_rules_report_and_stay_quiet_on_clean_log",
        ),
        fix=(
            "Ensure counters reset cleanly (for example with hypertexnames=false or distinct "
            "\\theH<counter> definitions) and verify links in the rebuilt PDF."
        ),
        reviewable=True,
    ),
    Rule(
        code="BLD017",
        name="build.included_pdf_version",
        title="Included PDF figure exceeds output PDF version",
        description=(
            "Report pdfTeX/LuaTeX warnings that an included PDF figure has a newer PDF version "
            "than the document's configured output PDF version."
        ),
        tests=(
            "tests.unit.build.test_build_log.NewLogRuleTests.test_extended_log_rules_report_and_stay_quiet_on_clean_log",
        ),
        fix=(
            "Re-export the figure to a compatible PDF version or raise \\pdfminorversion to "
            "match the target specification."
        ),
        reviewable=True,
    ),
    Rule(
        code="BLD018",
        name="build.undefined_cref_format",
        title="Undefined cleveref reference format",
        description=(
            "Report cleveref warnings for an undefined reference format, which typesets '??' "
            "without triggering LaTeX's standard undefined-reference diagnostic (BLD002)."
        ),
        tests=(
            "tests.unit.build.test_build_log.NewLogRuleTests.test_extended_log_rules_report_and_stay_quiet_on_clean_log",
        ),
        fix=(
            "Declare the missing \\crefname / \\Crefname (or load cleveref after theorem "
            "definitions)."
        ),
        reviewable=True,
    ),
    Rule(
        code="BLD019",
        name="build.empty_bibliography",
        title="Empty bibliography in build log",
        description=(
            "Report LaTeX or biblatex warnings that the bibliography environment was empty."
        ),
        tests=(
            "tests.unit.build.test_build_log.NewLogRuleTests.test_extended_log_rules_report_and_stay_quiet_on_clean_log",
        ),
        fix=(
            "Verify that citations match keys in the .bib file and that BibTeX or Biber ran "
            "cleanly."
        ),
        reviewable=True,
    ),
    Rule(
        code="BLD020",
        name="build.hyperref_draft_mode",
        title="hyperref running in draft mode",
        description=(
            "Report hyperref's warning that draft mode is enabled, which disables hyperlinks "
            "and PDF bookmarks."
        ),
        tests=(
            "tests.unit.build.test_build_log.NewLogRuleTests.test_extended_log_rules_report_and_stay_quiet_on_clean_log",
        ),
        fix="Remove the draft option from \\documentclass or \\usepackage{hyperref} and rebuild.",
        reviewable=True,
    ),
    Rule(
        code="BLD021",
        name="build.amsmath_label_warning",
        title="Duplicate or misplaced amsmath \\label",
        description=(
            "Report amsmath warnings that an equation row has multiple \\label commands or a "
            "\\label in a location where it cannot bind."
        ),
        tests=(
            "tests.unit.build.test_build_log.NewLogRuleTests.test_extended_log_rules_report_and_stay_quiet_on_clean_log",
        ),
        fix=(
            "Keep at most one \\label per numbered equation row and remove \\label from "
            "unnumbered lines."
        ),
        reviewable=True,
    ),
    Rule(
        code="BLD022",
        name="build.lost_float",
        title="Lost or unprocessed floats",
        description=(
            "Report LaTeX diagnostics that a float was lost or that too many floats remained "
            "unprocessed."
        ),
        tests=(
            "tests.unit.build.test_build_log.NewLogRuleTests.test_extended_log_rules_report_and_stay_quiet_on_clean_log",
        ),
        fix=(
            "Relax float placement specifiers, remove floats from boxes/minipages, or add "
            "\\clearpage."
        ),
        reviewable=True,
    ),
    Rule(
        code="BLD023",
        name="build.multiple_page_groups",
        title="Multiple PDFs with page group on one page",
        description=(
            "Note pdfTeX's diagnostic that multiple included PDF figures on a single page each "
            "carry a transparency /Group dictionary. A suggestion, off unless selected explicitly."
        ),
        tests=(
            "tests.unit.build.test_build_log.NewLogRuleTests.test_extended_log_rules_report_and_stay_quiet_on_clean_log",
        ),
        fix=(
            "Flatten or strip redundant page /Group dictionaries from included PDF figures, or "
            "ignore the note if visual rendering is unaffected."
        ),
        reviewable=True,
        suggestion=True,
    ),
)
