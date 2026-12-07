"""Data-only catalogue entries for configurable offline bibliography checks."""

from .rule_definition import Rule, SettingTrigger

RULES = (
    Rule(
        code="BIB101",
        name="bibliography.citation_coverage",
        title="Source citation coverage",
        description=(
            "Resolve supported literal citation keys against resources declared by the "
            "selected root, or each explicitly selected all-root graph. Citation-relevant macro "
            "definitions, citations inside conditionals and incomplete bibliographies are "
            "inconclusive; this does not replace compilation."
        ),
        tests=(
            "tests.unit.checks.bibliography.test_bibliography_checks.BibliographyCheckTests.test_citation_coverage_uses_selected_resources_and_inline_entries",
            "tests.unit.checks.bibliography.test_bibliography_checks.BibliographyCheckTests.test_dynamic_and_incomplete_coverage_is_inconclusive",
            "tests.unit.checks.bibliography.test_bibliography_checks.BibliographyCheckTests.test_all_roots_keeps_citation_resolution_per_document",
        ),
        fix=(
            "Correct the citation key or declared bibliography resource, then compile to verify "
            "the rendered citations. Resolve reported source uncertainty before claiming coverage."
        ),
        triggers=(
            SettingTrigger(
                group="bibliography_checks", fields=(("check_citation_coverage", False),)
            ),
        ),
        tuning_settings=(("bibliography_checks", "all_roots"),),
    ),
    Rule(
        code="BIB102",
        name="bibliography.uncited_entries",
        title="Apparently uncited bibliography entries",
        description=(
            "Find entries unreachable from literal citations, nocite and supported relationships "
            "within selected bibliography resources. Explicit all-root scope unions usage across "
            "roots; dynamic/filter/set uncertainty prevents a definitive absence claim. All "
            "candidates share one finding that lists every entry with its path and line in the "
            "details. No entry is removed."
        ),
        tests=(
            "tests.unit.checks.bibliography.test_bibliography_checks.BibliographyCheckTests.test_uncited_entries_respect_nocite_aliases_and_relationships",
            "tests.unit.checks.bibliography.test_bibliography_checks.BibliographyCheckTests.test_uncited_candidates_are_inconclusive_for_filters_and_dynamic_relationships",
            "tests.unit.checks.bibliography.test_bibliography_checks.BibliographyCheckTests.test_all_roots_unions_usage_without_importing_other_resources",
        ),
        fix=(
            "Review each candidate against all intended documents, filters and bibliography "
            "backend behavior before considering removal. This check never prunes a bibliography."
        ),
        reviewable=True,
        triggers=(
            SettingTrigger(group="bibliography_checks", fields=(("check_uncited_entries", False),)),
        ),
        tuning_settings=(("bibliography_checks", "all_roots"),),
    ),
    Rule(
        code="BIB103",
        name="bibliography.required_fields",
        title="Configured bibliography fields",
        description=(
            "Check user-supplied entry-type field requirements, including explicit "
            "alternatives such as author|editor. No publisher schema is assumed. Missing required "
            "fields fail; macros, unresolved inheritance and incomplete coverage are blocking "
            "inconclusive results. Include doi here to require DOI presence."
        ),
        tests=(
            "tests.unit.checks.bibliography.test_bibliography_checks.BibliographyCheckTests.test_required_fields_are_entry_type_specific_and_accept_alternatives",
            "tests.unit.checks.bibliography.test_bibliography_checks.BibliographyCheckTests.test_required_fields_do_not_guess_macro_values_or_inheritance",
            "tests.unit.checks.bibliography.test_bibliography_checks.BibliographyCheckTests.test_required_doi_uncertainty_blocks_while_doi_advisories_do_not",
            "tests.unit.checks.bibliography.test_bibliography_checks.BibliographyCheckTests.test_required_field_coverage_uncertainty_blocks_without_claiming_missing_metadata",
        ),
        fix=(
            "Supply or verify the configured metadata fields for this entry type. Preserve "
            "intentional inheritance and confirm that the requirements suit the cited resource."
        ),
        reviewable=True,
        triggers=(SettingTrigger(group="bibliography_checks", fields=(("required_fields", ()),)),),
        tuning_settings=(("bibliography_checks", "all_roots"),),
    ),
    Rule(
        code="BIB104",
        name="bibliography.missing_doi",
        title="Requested DOI presence",
        description=(
            "When DOI entry types are explicitly configured, report absent or empty "
            "DOI fields as advisory. Macros and inheritance are inconclusive; absence is not proof "
            "that a DOI exists, and syntax or identity is not verified by this presence check."
        ),
        tests=(
            "tests.unit.checks.bibliography.test_bibliography_checks.BibliographyCheckTests.test_missing_doi_is_opt_in_advisory_and_type_specific",
            "tests.unit.checks.bibliography.test_bibliography_checks.BibliographyCheckTests.test_macro_and_inherited_doi_presence_is_inconclusive",
        ),
        fix=(
            "Check whether this resource has a DOI and verify its identity before adding it. "
            "References without DOIs can be legitimate."
        ),
        reviewable=True,
        triggers=(SettingTrigger(group="bibliography_checks", fields=(("doi_entry_types", ()),)),),
    ),
    Rule(
        code="BIB105",
        name="bibliography.page_ranges",
        title="Bibliography page-range syntax",
        description=(
            "Check supported numeric and matching-prefix page ranges for malformed "
            "or descending endpoints. Single pages, comma-separated ranges and article-number "
            "pages such as 263:1--263:52 are supported; Roman numerals, macros and unfamiliar "
            "notations are explicitly inconclusive. A typed en or em dash is one page to a "
            "BibTeX style (p. instead of pp.) and is reported; biblatex reads it as a range."
        ),
        tests=(
            "tests.unit.checks.bibliography.test_bibliography_checks.BibliographyCheckTests.test_page_ranges_accept_single_prefixed_and_multiple_ranges",
            "tests.unit.checks.bibliography.test_bibliography_checks.BibliographyCheckTests.test_article_number_pages_are_checked_like_page_ranges",
            "tests.unit.checks.bibliography.test_bibliography_checks.BibliographyCheckTests.test_page_range_unknown_notation_and_macros_are_inconclusive",
        ),
        fix=(
            "Verify the page endpoints and notation against the cited resource. Do not replace "
            "article identifiers or unfamiliar page notation with guessed numeric ranges."
        ),
        reviewable=True,
        triggers=(
            SettingTrigger(group="bibliography_checks", fields=(("check_page_ranges", False),)),
        ),
    ),
    Rule(
        code="BIB106",
        name="bibliography.url_syntax",
        title="Bibliography URL syntax",
        description=(
            "Validate literal HTTP, HTTPS and FTP URL structure, host, port, whitespace and "
            "percent escapes. Other schemes and TeX markup are inconclusive. No request is made "
            "and syntax success does not establish reachability."
        ),
        tests=(
            "tests.unit.checks.bibliography.test_bibliography_checks.BibliographyCheckTests.test_url_syntax_distinguishes_valid_and_malformed_literals",
            "tests.unit.checks.bibliography.test_bibliography_checks.BibliographyCheckTests.test_url_macros_markup_and_other_schemes_are_inconclusive",
        ),
        fix=(
            "Correct the URL syntax using the intended resource address, then verify the "
            "destination separately if desired. No remote URL was contacted."
        ),
        reviewable=True,
        triggers=(SettingTrigger(group="bibliography_checks", fields=(("check_urls", False),)),),
    ),
    Rule(
        code="BIB107",
        name="bibliography.capitalization",
        title="Possible title capitalization loss",
        description=(
            "When explicitly enabled, flag unprotected uppercase or mixed-case title "
            "tokens as a style-dependent advisory. Existing braces are retained; macros are "
            "inconclusive and no capitalization is changed."
        ),
        tests=(
            "tests.unit.checks.bibliography.test_bibliography_checks.BibliographyCheckTests.test_capitalization_is_opt_in_and_respects_nested_braces",
            "tests.unit.checks.bibliography.test_bibliography_checks.BibliographyCheckTests.test_capitalization_macros_are_inconclusive",
        ),
        fix=(
            "Inspect the rendered title under the selected bibliography style. Add protection "
            "only for case-sensitive names or terms whose capitalization should survive that style."
        ),
        reviewable=True,
        triggers=(
            SettingTrigger(group="bibliography_checks", fields=(("check_capitalization", False),)),
        ),
    ),
    Rule(
        code="BIB108",
        name="bibliography.fuzzy_duplicates",
        title="Possible duplicate bibliography works",
        description=(
            "When explicitly enabled, compare bounded literal titles at the configured similarity "
            "threshold within matching normalized author/year groups. Candidates are heuristic, "
            "separate from exact DOI identity, and never merged. Missing metadata, macros and "
            "comparison limits are inconclusive."
        ),
        tests=(
            "tests.unit.checks.bibliography.test_bibliography_checks.BibliographyCheckTests.test_fuzzy_duplicates_are_advisory_distinct_from_exact_dois",
            "tests.unit.checks.bibliography.test_bibliography_checks.BibliographyCheckTests.test_fuzzy_duplicates_report_missing_metadata_and_budget_uncertainty",
        ),
        fix=(
            "Compare the candidate works, versions, identifiers and metadata manually. Similar "
            "titles do not authorize merging, replacing a preprint, or renaming citation keys."
        ),
        reviewable=True,
        triggers=(
            SettingTrigger(
                group="bibliography_checks", fields=(("check_fuzzy_duplicates", False),)
            ),
        ),
        tuning_settings=(("bibliography_checks", "fuzzy_duplicate_threshold"),),
    ),
    Rule(
        code="BIB111",
        name="bibliography.preprint",
        title="Cited preprint",
        description=(
            "Suggestion: name entries that cite a preprint, as Google Scholar, DBLP, Semantic "
            "Scholar, arXiv and biblatex export them: an arXiv journal, CoRR with an abs/ "
            "volume, an arXiv DOI, @unpublished or @preprint, or an arXiv archive prefix, "
            "eprint type, URL or note when no journal or book title names a published venue. "
            "The online published-version check (NET004) uses the same detection. Nothing is "
            "looked up offline."
        ),
        tests=(
            "tests.unit.checks.bibliography.test_bibliography_suggestions.PreprintSuggestionTests.test_every_export_form_is_named_as_a_preprint",
            "tests.unit.checks.bibliography.test_bibliography_suggestions.PreprintSuggestionTests.test_published_works_with_an_archived_copy_are_not_preprints",
        ),
        fix=(
            "Check whether the work has been published since and cite the published version "
            "if so; online, NET004 looks for one."
        ),
        suggestion=True,
        reference_url="https://info.arxiv.org/help/jref.html",
    ),
    Rule(
        code="BIB112",
        name="bibliography.url_repeats_doi",
        title="URL that repeats the DOI",
        description=(
            "Suggestion: name entries whose url field is only their own DOI as a doi.org or "
            "dx.doi.org address. A style that prints both fields shows the same link twice. "
            "DOIs compare without regard to letter case."
        ),
        tests=(
            "tests.unit.checks.bibliography.test_bibliography_suggestions.UrlRepeatsDoiTests.test_a_doi_org_url_of_the_entrys_own_doi_is_named",
            "tests.unit.checks.bibliography.test_bibliography_suggestions.UrlRepeatsDoiTests.test_other_addresses_and_unreadable_fields_are_not_named",
        ),
        fix=(
            "Remove the url field and keep the doi field, unless the bibliography style prints "
            "URLs but not DOIs."
        ),
        suggestion=True,
        reference_url="https://www.crossref.org/display-guidelines/",
    ),
    Rule(
        code="BIB113",
        name="bibliography.venue_variants",
        title="Venue spelled several ways",
        description=(
            "Suggestion: group the literal journal and book titles of each .bib file by the "
            "venue they name (case-folded, without punctuation, years and edition numbers, "
            "with common abbreviations such as Proc. and Conf. written out and small function "
            "words left out) and name each venue spelled in more than one way. Only equal "
            "names group, never similar ones; names made only of words such as Proceedings "
            "are not grouped, and a run reports a bounded number of venues."
        ),
        tests=(
            "tests.unit.checks.bibliography.test_bibliography_suggestions.VenueVariantTests.test_one_venue_spelled_several_ways_is_one_group",
            "tests.unit.checks.bibliography.test_bibliography_suggestions.VenueVariantTests.test_years_editions_and_distinct_venues_are_not_variants",
            "tests.unit.checks.bibliography.test_bibliography_suggestions.VenueVariantTests.test_the_number_of_reported_venues_is_capped",
        ),
        fix=(
            "Choose one spelling for the venue and use it in every entry, or define it once "
            "with @string and use the macro."
        ),
        suggestion=True,
        reference_url="https://www.issn.org/services/online-services/access-to-the-ltwa/",
    ),
    Rule(
        code="BIB114",
        name="bibliography.tex_escapes",
        title="Unescaped TeX specials or non-ASCII text in .bib fields",
        description=(
            "Opt-in (bibliography_checks.check_tex_escapes): flag unescaped &, %, #, and _ in "
            "literal bibliography text fields (outside inline math) and raw non-ASCII UTF-8 "
            "characters when compiling with classic 8-bit BibTeX."
        ),
        tests=(
            "tests.unit.checks.bibliography.test_bibliography_checks.BibliographyCheckTests.test_bibliography_hygiene_checks",
        ),
        fix=(
            "Escape TeX special characters (\\&, \\%, \\#, \\_) or switch to biblatex/Biber "
            "for UTF-8."
        ),
        reviewable=True,
        triggers=(
            SettingTrigger(group="bibliography_checks", fields=(("check_tex_escapes", False),)),
        ),
    ),
    Rule(
        code="BIB115",
        name="bibliography.author_syntax",
        title="Malformed BibTeX author or editor list",
        description=(
            "Opt-in (bibliography_checks.check_author_syntax): flag literal 'et al.' instead of "
            "'and others', semicolon or ampersand author separators, dangling 'and', "
            "comma-separated lists missing 'and', and unbraced multi-word organizational authors."
        ),
        tests=(
            "tests.unit.checks.bibliography.test_bibliography_checks.BibliographyCheckTests.test_bibliography_hygiene_checks",
        ),
        fix=(
            "Separate authors with 'and', use 'and others' for truncation, and wrap "
            "organizations in {...}."
        ),
        reviewable=True,
        triggers=(
            SettingTrigger(group="bibliography_checks", fields=(("check_author_syntax", False),)),
        ),
    ),
    Rule(
        code="BIB116",
        name="bibliography.identifiers",
        title="Invalid ISBN or ISSN checksum in bibliography",
        description=(
            "Opt-in (bibliography_checks.check_identifiers): validate literal ISBN-10, ISBN-13, "
            "and ISSN check digits deterministically."
        ),
        tests=(
            "tests.unit.checks.bibliography.test_bibliography_checks.BibliographyCheckTests.test_bibliography_hygiene_checks",
        ),
        fix="Verify the ISBN or ISSN against the publisher record and fix mistyped digits.",
        reviewable=True,
        triggers=(
            SettingTrigger(group="bibliography_checks", fields=(("check_identifiers", False),)),
        ),
    ),
    Rule(
        code="BIB117",
        name="bibliography.field_hygiene",
        title="Bibliography field hygiene issues",
        description=(
            "Opt-in (bibliography_checks.check_field_hygiene): flag placeholder or non-4-digit "
            "years, quoted 3-letter months, empty fields, single-hyphen numeric page ranges, "
            "fully double-braced {{Title}} values, and reference-manager bloat fields."
        ),
        tests=(
            "tests.unit.checks.bibliography.test_bibliography_checks.BibliographyCheckTests.test_bibliography_hygiene_checks",
        ),
        fix=(
            "Replace placeholder dates, use -- for page ranges, drop double-braced titles and "
            "manager bloat fields (or enable bibliography_transform.strip_manager_fields = true)."
        ),
        reviewable=True,
        triggers=(
            SettingTrigger(group="bibliography_checks", fields=(("check_field_hygiene", False),)),
        ),
    ),
    Rule(
        code="BIB118",
        name="bibliography.bibtex_ordering",
        title="Classic BibTeX single-pass ordering error",
        description=(
            "Opt-in (bibliography_checks.check_bibtex_ordering): flag crossref parents appearing "
            "before their children and @string macros used before their definition when using "
            "classic single-pass BibTeX (skipped for biblatex/Biber)."
        ),
        tests=(
            "tests.unit.checks.bibliography.test_bibliography_checks.BibliographyCheckTests.test_bibliography_hygiene_checks",
        ),
        fix="Move @string definitions to the top and crossref parent entries after their children.",
        reviewable=True,
        triggers=(
            SettingTrigger(group="bibliography_checks", fields=(("check_bibtex_ordering", False),)),
        ),
    ),
    Rule(
        code="BIB119",
        name="bibliography.biber_datamodel",
        title="Biber datamodel validation",
        description=(
            "Opt-in (bibliography_checks.validate_biber_datamodel): run sandboxed "
            "biber --tool --noconf --validate-datamodel on declared .bib files to verify biblatex "
            "datamodel constraints without modifying originals or loading untrusted biber.conf."
        ),
        tests=(
            "tests.unit.checks.pdf.test_pdf_conformance.PdfConformanceAndToolAdapterTests.test_biber_texcount_and_prose_linter_adapters",
        ),
        fix="Fix the biblatex datamodel field or date errors reported by Biber.",
        reviewable=True,
        triggers=(
            SettingTrigger(
                group="bibliography_checks", fields=(("validate_biber_datamodel", False),)
            ),
        ),
        tuning_settings=(
            ("bibliography_checks", "biber_no_std_macros"),
            ("bibliography_checks", "biber_no_xname"),
            ("bibliography_checks", "biber_extra_entry_types"),
            ("bibliography_checks", "biber_extra_fields"),
        ),
        optional_tools=("biber",),
    ),
    Rule(
        code="BIB120",
        name="bibliography.reference_limit",
        title="Configured bibliography reference count limit",
        description=(
            "Opt-in (bibliography_checks.max_references): enforce an explicit user-configured "
            "upper limit on the number of cited/reachable bibliography references."
        ),
        tests=(
            "tests.unit.checks.style.test_editorial_suggestions.EditorialSuggestionTests.test_generic_caps_and_stranded_headings",
        ),
        fix="Trim the bibliography to fit the configured reference limit or update max_references.",
        reviewable=True,
        triggers=(SettingTrigger(group="bibliography_checks", fields=(("max_references", None),)),),
    ),
)
