"""Data-only catalogue for the ``STY`` style checks.

Every rule except ``STY402`` and ``STY403`` is a suggestion: off unless a selector other
than ``ALL`` selects its code, family or prefix, reported in a section of its own, and
never changing the outcome. ``STY402`` and ``STY403`` are opt-in checks backed by optional
external prose tools. The hundreds group the checks: ``STY1xx`` obsolete constructs and
float placement, ``STY2xx`` cross-references, ``STY3xx`` typography, ``STY4xx`` wording,
prose linting and readability, and ``STY5xx`` accessibility, so ``STY3`` selects every
typography suggestion.
"""

from .rule_definition import Rule, SettingTrigger

_L2TABU = "https://mirrors.ctan.org/info/l2tabu/english/l2tabuen.pdf"
_LSHORT = "https://ctan.org/pkg/lshort-english"
_TAGGING = "https://latex3.github.io/tagging-project/documentation/usage-instructions"
_TESTS = "tests.unit.checks.style.test_style_suggestions."
_SCOPE = (
    " Suggestion: off unless selected by its code or by STY; the literal manuscript files "
    "are read without executing TeX."
)
_PROSE = (
    " Only prose in the document body is read: the preamble, mathematics, comments, "
    "verbatim text and the arguments of commands that hold keys or values are left out."
)

RULES = (
    Rule(
        code="STY101",
        name="style.obsolete_package",
        title="Obsolete packages and output driver options",
        description=(
            "Packages that l2tabu and their own documentation call obsolete (times, a4wide, "
            "epsfig, psfig, subfigure, fixltx2e), and output driver options such as pdftex "
            "or dvips on graphics, graphicx, color, xcolor and hyperref, or among the class "
            "options, which tie the document to one engine. When MAN018 runs, it reports "
            "the driver options and psfig instead." + _SCOPE
        ),
        tests=(_TESTS + "ObsoleteConstructTests.test_obsolete_packages_and_driver_options",),
        fix=(
            "Replace the package as the suggestion says (for example times by newtxtext and "
            "newtxmath, subfigure by subcaption), or remove the driver option."
        ),
        suggestion=True,
        reference_url=_L2TABU,
    ),
    Rule(
        code="STY102",
        name="style.obsolete_command",
        title="Obsolete commands and environments",
        description=(
            "The LaTeX 2.09 font switches \\bf, \\it, \\rm, \\sf, \\tt, \\sc and \\sl, "
            "$$ display math, the eqnarray environment and the plain TeX commands \\over "
            "and \\centerline, which l2tabu lists as obsolete in LaTeX2e." + _SCOPE
        ),
        tests=(_TESTS + "ObsoleteConstructTests.test_obsolete_commands_environments_and_dollars",),
        fix=(
            "Use \\textbf{...} or \\bfseries (and their siblings), \\[ ... \\], align, "
            "\\frac{...}{...} and \\centering instead."
        ),
        suggestion=True,
        reference_url=_L2TABU,
    ),
    Rule(
        code="STY103",
        name="style.here_only_float",
        title="Floats placed with [h] alone",
        description=(
            "A figure or table whose placement option is h alone. LaTeX changes it to ht "
            "when the float does not fit where it stands, and a float that fits nowhere "
            "then waits for the end of the chapter or document." + _SCOPE
        ),
        tests=(_TESTS + "FloatAdviceTests.test_here_only_placement",),
        fix="Allow more positions, such as [htbp], or leave the placement to LaTeX.",
        suggestion=True,
        reference_url="https://texfaq.org/FAQ-floats",
    ),
    Rule(
        code="STY104",
        name="style.center_in_float",
        title="center environments inside floats",
        description=(
            "A center environment inside a figure or table, which adds vertical space "
            "around the content where \\centering adds none (l2tabu)." + _SCOPE
        ),
        tests=(_TESTS + "FloatAdviceTests.test_center_environment_in_floats",),
        fix="Replace the center environment by \\centering at the start of the float.",
        suggestion=True,
        reference_url=_L2TABU,
    ),
    Rule(
        code="STY201",
        name="style.unused_label",
        title="Labels that are never referenced",
        description=(
            "A literal \\label that no command names. A reference built from a macro "
            "parameter makes every label with its literal prefix used, and one without a "
            "prefix stops the check. Labels referenced from another document, for example "
            "through xr, cannot be seen." + _SCOPE
        ),
        tests=(_TESTS + "ReferenceTests.test_unused_labels",),
        fix=(
            "Refer to the labelled object where the text discusses it, or remove the label "
            "if nothing refers to it."
        ),
        suggestion=True,
        reference_url="https://ctan.org/pkg/refcheck",
    ),
    Rule(
        code="STY202",
        name="style.doubled_reference_name",
        title="Reference names printed twice",
        description=(
            "A name such as Figure, Table, Section or Equation typed before \\cref, \\Cref, "
            "\\autoref or \\zcref, which print the name themselves, so the PDF reads "
            "'Figure figure 2'." + _PROSE + _SCOPE
        ),
        tests=(_TESTS + "ReferenceTests.test_doubled_reference_names",),
        fix="Remove the typed name, or keep it and use \\ref.",
        suggestion=True,
        reference_url="https://ctan.org/pkg/cleveref",
    ),
    Rule(
        code="STY203",
        name="style.equation_ref",
        title="Equations referenced with \\ref",
        description=(
            "\\ref to a label set in a math environment, which prints the equation number "
            "without the parentheses that \\eqref adds. A \\ref that the source puts in "
            "parentheses itself is not reported." + _SCOPE
        ),
        tests=(_TESTS + "ReferenceTests.test_ref_to_equation_labels",),
        fix="Use \\eqref (amsmath) for equation numbers.",
        suggestion=True,
        reference_url="https://ctan.org/pkg/amsmath",
    ),
    Rule(
        code="STY204",
        name="style.author_year_citations",
        title="Author-year citation semantics",
        description=(
            "Parenthetical citations used after prepositions (e.g. 'by \\citep{...}'), "
            "textual citations inside literal parentheses '(\\citet{...})', and bare \\cite "
            "mixed with \\citet/\\citep in the same manuscript." + _SCOPE
        ),
        tests=(
            "tests.unit.checks.style.test_editorial_suggestions.EditorialSuggestionTests.test_editorial_suggestions",
        ),
        fix=(
            "Use \\citet/\\textcite when authors are part of the sentence and "
            "\\citep/\\parencite otherwise."
        ),
        suggestion=True,
        reference_url="https://ctan.org/pkg/natbib",
    ),
    Rule(
        code="STY301",
        name="style.reference_tie",
        title="Missing tie before references and citations",
        description=(
            "A word followed by a breakable space and \\ref, \\eqref, \\cref or \\cite, so "
            "a line may break between them." + _PROSE + _SCOPE
        ),
        tests=(_TESTS + "TypographyTests.test_untied_references",),
        fix="Join the word and the reference with a tie: Figure~\\ref{...}, see~\\cite{...}.",
        suggestion=True,
        reference_url=_LSHORT,
    ),
    Rule(
        code="STY302",
        name="style.et_al_spacing",
        title="Sentence spacing after 'et al.'",
        description=(
            "'et al.' followed by a space and a lower-case word, a command or a "
            "parenthesis, which TeX sets as the wider space after a sentence. Nothing is "
            "reported with \\frenchspacing." + _PROSE + _SCOPE
        ),
        tests=(_TESTS + "TypographyTests.test_et_al_spacing",),
        fix="Write et al.\\ before a word and et al.~ before a citation.",
        suggestion=True,
        reference_url=_LSHORT,
    ),
    Rule(
        code="STY303",
        name="style.number_range_hyphen",
        title="Number ranges with a hyphen",
        description=(
            "Two numbers joined by a hyphen, such as 1-5 or pages 10-20, where an en dash is "
            "the convention; dates, versions and longer tokens are left out." + _PROSE + _SCOPE
        ),
        tests=(_TESTS + "TypographyTests.test_hyphen_ranges",),
        fix="Write the range with an en dash: 10--20.",
        suggestion=True,
        reference_url=_LSHORT,
    ),
    Rule(
        code="STY304",
        name="style.straight_quotes",
        title="Straight double quotes",
        description=(
            'A phrase in straight double quotes ("word"), which TeX prints as two closing '
            "quotes. Nothing is reported when csquotes makes the straight quote active."
            + _PROSE
            + _SCOPE
        ),
        tests=(_TESTS + "TypographyTests.test_straight_quotes",),
        fix="Write ``word'' or use csquotes and \\enquote{word}.",
        suggestion=True,
        reference_url=_LSHORT,
    ),
    Rule(
        code="STY305",
        name="style.ellipsis",
        title="Ellipses typed as three periods",
        description=(
            "Three periods for an ellipsis, which TeX spaces as ordinary punctuation."
            + _PROSE
            + _SCOPE
        ),
        tests=(_TESTS + "TypographyTests.test_ellipses",),
        fix="Write \\dots (or \\ldots).",
        suggestion=True,
        reference_url=_LSHORT,
    ),
    Rule(
        code="STY306",
        name="style.space_before_footnote",
        title="Space before a footnote",
        description=(
            "White space before \\footnote, which TeX prints before the footnote mark. A "
            "line that ends with % has none." + _PROSE + _SCOPE
        ),
        tests=(_TESTS + "TypographyTests.test_spaced_footnotes",),
        fix="Remove the space, or end the line before \\footnote with %.",
        suggestion=True,
        reference_url=_LSHORT,
    ),
    Rule(
        code="STY307",
        name="style.consecutive_citations",
        title="Consecutive citation commands",
        description=(
            "The same citation command twice in a row, such as \\cite{a}\\cite{b}, which "
            "gives two citations where one with both keys lets the style sort and compress "
            "them. Commands with optional notes are left out." + _SCOPE
        ),
        tests=(_TESTS + "TypographyTests.test_consecutive_citations",),
        fix="Cite both keys in one command: \\cite{a,b}.",
        suggestion=True,
        reference_url="https://ctan.org/pkg/natbib",
    ),
    Rule(
        code="STY308",
        name="style.duplicate_words",
        title="Duplicate consecutive words or citation keys",
        description=(
            "Repeated consecutive words in body prose (including across line breaks) and "
            "duplicate keys listed inside a single citation command such as \\cite{a,a}."
            + _PROSE
            + _SCOPE
        ),
        tests=(
            "tests.unit.checks.style.test_editorial_suggestions.EditorialSuggestionTests.test_editorial_suggestions",
        ),
        fix="Delete the repeated word or duplicate citation key.",
        suggestion=True,
        reference_url=_LSHORT,
    ),
    Rule(
        code="STY309",
        name="style.font_switch_argument",
        title="Font switch declaration used with an argument",
        description=(
            "Font switch declarations (\\em, \\bfseries, \\itshape, \\ttfamily, \\scshape, "
            "\\sffamily, \\rmfamily) followed by a brace group such as \\bfseries{text}, "
            "which leaks the font change past the closing brace." + _SCOPE
        ),
        tests=(
            "tests.unit.checks.style.test_editorial_suggestions.EditorialSuggestionTests.test_editorial_suggestions",
        ),
        fix="Use \\textbf{...}/\\emph{...} or scope the switch inside {\\bfseries ...}.",
        suggestion=True,
        reference_url=_L2TABU,
    ),
    Rule(
        code="STY310",
        name="style.math_operators_and_ellipses",
        title="Bare math operators and ellipses in math mode",
        description=(
            "Common math operator names (sin, cos, log, exp, max, min, lim, etc.) typed "
            "without a backslash and bare '...' ellipses inside math spans." + _SCOPE
        ),
        tests=(
            "tests.unit.checks.style.test_editorial_suggestions.EditorialSuggestionTests.test_editorial_suggestions",
        ),
        fix="Prefix standard operators with a backslash (\\sin, \\log) and use \\dots/\\cdots.",
        suggestion=True,
        reference_url=_LSHORT,
    ),
    Rule(
        code="STY311",
        name="style.table_hygiene",
        title="Table typography and scaling hygiene",
        description=(
            "Vertical rules '|' or \\hline inside tabular environments when booktabs is "
            "loaded, \\resizebox wrapping a tabular environment, and ASCII hyphens used as "
            "minus signs before numeric table cells." + _SCOPE
        ),
        tests=(
            "tests.unit.checks.style.test_editorial_suggestions.EditorialSuggestionTests.test_editorial_suggestions",
        ),
        fix=(
            "Use booktabs rules without vertical bars, avoid \\resizebox on tables, and "
            "set minus signs in math mode."
        ),
        suggestion=True,
        reference_url="https://ctan.org/pkg/booktabs",
    ),
    Rule(
        code="STY312",
        name="style.float_caption_placement",
        title="Float caption placement conventions",
        description=(
            "Table captions placed below the tabular body or figure captions placed above "
            "the graphic." + _SCOPE
        ),
        tests=(
            "tests.unit.checks.style.test_editorial_suggestions.EditorialSuggestionTests.test_editorial_suggestions",
        ),
        fix="Place table captions above the tabular body and figure captions below the graphic.",
        suggestion=True,
        reference_url=_LSHORT,
    ),
    Rule(
        code="STY313",
        name="style.heading_hierarchy",
        title="Skipped heading hierarchy levels",
        description=(
            "Heading levels that jump over an intermediate level (such as \\section followed "
            "directly by \\subsubsection), breaking document outlines and PDF/UA-2 heading "
            "hierarchy." + _SCOPE
        ),
        tests=(
            "tests.unit.checks.style.test_editorial_suggestions.EditorialSuggestionTests.test_editorial_suggestions",
        ),
        fix="Use consecutive heading levels without skipping intermediate ones.",
        suggestion=True,
        reference_url=_TAGGING,
    ),
    Rule(
        code="STY314",
        name="style.long_url_wrapping",
        title="Long URLs without xurl or breakurl",
        description=(
            "Literal \\url or \\href targets longer than 60 characters when neither xurl nor "
            "breakurl is loaded, risking margin overflow." + _SCOPE
        ),
        tests=(
            "tests.unit.checks.style.test_editorial_suggestions.EditorialSuggestionTests.test_editorial_suggestions",
        ),
        fix="Load \\usepackage{xurl} before hyperref so long URLs can wrap cleanly.",
        suggestion=True,
        reference_url="https://ctan.org/pkg/xurl",
    ),
    Rule(
        code="STY315",
        name="style.editorial_misc",
        title="Editorial polish (label spacing, prose breaks, footnotes, T1 encoding)",
        description=(
            "Whitespace before \\label, manual \\\\ line breaks in body prose, inconsistent "
            "footnote punctuation placement, and missing \\usepackage[T1]{fontenc} under "
            "pdfLaTeX." + _SCOPE
        ),
        tests=(
            "tests.unit.checks.style.test_editorial_suggestions.EditorialSuggestionTests.test_editorial_suggestions",
        ),
        fix=(
            "Tighten \\label spacing, use blank lines for paragraphs, align footnote "
            "placement, and add T1 fontenc under pdfLaTeX."
        ),
        suggestion=True,
        reference_url=_L2TABU,
    ),
    Rule(
        code="STY316",
        name="style.abbreviation_spacing",
        title="Sentence spacing after e.g., i.e., cf. or vs.",
        description=(
            "Mid-sentence 'e.g.', 'i.e.', 'cf.' or 'vs.' followed by a plain space and a "
            "lower-case word, command or parenthesis, which TeX sets as wider sentence-ending "
            "space. Skipped when \\frenchspacing is active or a comma follows." + _PROSE + _SCOPE
        ),
        tests=(_TESTS + "AcademicProseStyleTests.test_abbreviation_spacing",),
        fix=r"Write e.g.\ before a word, or e.g., (American comma) or \frenchspacing.",
        suggestion=True,
        reference_url=_LSHORT,
    ),
    Rule(
        code="STY401",
        name="style.spelling_variants",
        title="Terms spelled in two ways",
        description=(
            "Both spellings of a term in one document: British/American spelling pairs "
            "(such as behaviour/behavior, modelling/modeling, analyse/analyze, colour/color, "
            "centre/center, labelled/labeled, -ise/-ize variants, data set/dataset) and "
            "hyphenated vs closed compounds (such as pre-trained/pretrained). One finding "
            "per pair, at the first use of the rarer spelling." + _PROSE + _SCOPE
        ),
        tests=(_TESTS + "WordingTests.test_spelling_variants",),
        fix="Choose one spelling, usually the one the venue's language variant uses.",
        suggestion=True,
        reference_url="https://en.wikipedia.org/wiki/American_and_British_English_spelling_differences",
    ),
    Rule(
        code="STY402",
        name="style.prose_typos",
        title="Local prose checks",
        description=(
            "Opt-in (prose_checks.linters or legacy manuscript_checks.check_prose_typos): "
            "run one or more configured offline prose linters (typos, vale, harper-cli, "
            "hunspell, proselint, diction, or offline languagetool CLI) over clean extracted "
            "body prose with preamble, mathematics, comments and LaTeX commands blanked, "
            "mapping findings back to .tex line numbers. Non-blocking."
        ),
        tests=(
            "tests.unit.checks.pdf.test_pdf_conformance.PdfConformanceAndToolAdapterTests.test_biber_texcount_and_prose_linter_adapters",
            "tests.unit.checks.style.test_prose_linters.ProseLinterTests.test_all_local_prose_linters_and_wordlists",
        ),
        fix="Review the suggested spelling, grammar or prose fix in the indicated TeX line.",
        reviewable=True,
        triggers=(
            SettingTrigger(group="prose_checks", fields=(("linters", ()),)),
            SettingTrigger(group="manuscript_checks", fields=(("check_prose_typos", False),)),
        ),
        optional_tools=(
            "typos",
            "vale",
            "harper-cli",
            "hunspell",
            "proselint",
            "diction",
            "languagetool",
        ),
        tuning_settings=(
            ("prose_checks", "language"),
            ("prose_checks", "accept_words"),
            ("prose_checks", "accept_wordlists"),
            ("prose_checks", "reject_words"),
            ("prose_checks", "use_project_configs"),
            ("prose_checks", "vale_styles_path"),
            ("prose_checks", "vale_styles"),
            ("prose_checks", "vale_min_alert_level"),
            ("prose_checks", "vale_rule_levels"),
            ("prose_checks", "harper_ignore_rules"),
            ("prose_checks", "harper_only_rules"),
            ("prose_checks", "harper_enable_rules"),
            ("prose_checks", "hunspell_dictionaries"),
            ("prose_checks", "hunspell_dictionary_paths"),
            ("prose_checks", "hunspell_warn_rare_words"),
            ("prose_checks", "typos_corrections"),
            ("prose_checks", "proselint_disabled_checks"),
            ("prose_checks", "proselint_enabled_checks"),
            ("prose_checks", "proselint_max_errors"),
            ("prose_checks", "diction_beginner"),
            ("prose_checks", "diction_ignore_double_words"),
            ("prose_checks", "diction_phrase_file"),
            ("prose_checks", "diction_no_default_file"),
            ("prose_checks", "languagetool_level"),
            ("prose_checks", "languagetool_mother_tongue"),
            ("prose_checks", "languagetool_disabled_rules"),
            ("prose_checks", "languagetool_enabled_rules"),
            ("prose_checks", "languagetool_disabled_categories"),
            ("prose_checks", "languagetool_enabled_categories"),
            ("prose_checks", "languagetool_enabled_only"),
            ("prose_checks", "languagetool_cli_memory_mb"),
            ("manuscript_checks", "prose_linter"),
        ),
    ),
    Rule(
        code="STY403",
        name="style.prose_readability",
        title="Readability (GNU style)",
        description=(
            "Opt-in (prose_checks.check_readability, style_max_sentence_words, style_max_ari, "
            "style_report_passive, or style_report_nominalizations): run GNU style over "
            "ASCII-normalized extracted body prose to report document readability scores "
            "(Kincaid, ARI, Coleman-Liau, Flesch, Fog, Lix, SMOG) and optional per-sentence "
            "alerts for long sentences, high ARI, passive voice or nominalizations. Non-blocking."
        ),
        tests=(
            "tests.unit.checks.style.test_prose_linters.ProseLinterTests.test_gnu_style_readability_metrics_and_sentence_alerts",
        ),
        fix=(
            "Review flagged long or complex sentences and shorten or simplify them where "
            "clarity improves."
        ),
        reviewable=True,
        triggers=(
            SettingTrigger(
                group="prose_checks",
                fields=(
                    ("check_readability", False),
                    ("style_max_sentence_words", None),
                    ("style_max_ari", None),
                    ("style_max_passive_pct", None),
                    ("style_max_avg_sentence_words", None),
                    ("style_report_passive", False),
                    ("style_report_nominalizations", False),
                ),
            ),
        ),
        optional_tools=("style",),
        tuning_settings=(
            ("prose_checks", "language"),
            ("prose_checks", "style_report_metrics"),
        ),
    ),
    Rule(
        code="STY404",
        name="style.acronym_hygiene",
        title="Unused acronym definitions and redundant RAS nouns",
        description=(
            "An acronym explicitly defined via 'Full Name (ACR)' that is never used again "
            "in its scope (abstract and body scoped separately), or redundant-noun RAS "
            "syndrome repeating the final word of the expansion (such as 'LLM model')."
            + _PROSE
            + _SCOPE
        ),
        tests=(_TESTS + "AcademicProseStyleTests.test_acronym_hygiene",),
        fix="Remove unused parenthetical abbreviations or drop the redundant repeated noun.",
        suggestion=True,
        reference_url=_LSHORT,
    ),
    Rule(
        code="STY405",
        name="style.crossref_naming",
        title="Mixed full and abbreviated cross-reference prefixes",
        description=(
            "Mid-sentence manual cross-references mixing full and abbreviated prefixes "
            "(Figure vs Fig., Section vs Sec., Table vs Tab., Equation vs Eq.) before \\ref "
            "or \\eqref when both appear more than once mid-sentence. Sentence-initial full "
            "forms are allowed." + _PROSE + _SCOPE
        ),
        tests=(_TESTS + "AcademicProseStyleTests.test_crossref_naming",),
        fix="Use one consistent mid-sentence prefix convention (or cleveref \\cref).",
        suggestion=True,
        reference_url=_LSHORT,
    ),
    Rule(
        code="STY406",
        name="style.latin_abbreviations",
        title="Malformed Latin abbreviations",
        description=(
            "Unambiguous malformed Latin abbreviations in body prose: 'et. al', 'et al' "
            "missing its period, 'i.e'/'e.g' missing a period, 'c.f.', and redundant 'and etc.'."
            + _PROSE
            + _SCOPE
        ),
        tests=(_TESTS + "AcademicProseStyleTests.test_latin_abbreviations",),
        fix="Use standard Latin punctuation ('et al.', 'e.g.', 'i.e.', 'cf.', 'etc.').",
        suggestion=True,
        reference_url=_LSHORT,
    ),
    Rule(
        code="STY501",
        name="style.accessibility_metadata",
        title="Tagged PDF with a document language",
        description=(
            "No \\DocumentMetadata declaration before \\documentclass, or one without a "
            "lang key, or without tagging=on or a PDF/UA pdfstandard. These ask a current LaTeX "
            "release for a tagged PDF in which assistive technology can read the "
            "structure and the language. When MAN019 runs, it reports this instead; the "
            "declaration does not prove the PDF accessible." + _SCOPE
        ),
        tests=(_TESTS + "AccessibilityTests.test_accessibility_metadata_suggestion",),
        fix=(
            "Write \\DocumentMetadata{lang=en, pdfstandard=ua-2, tagging=on} before "
            "\\documentclass, with the document's language, and check the PDF."
        ),
        suggestion=True,
        reference_url=_TAGGING,
    ),
)
