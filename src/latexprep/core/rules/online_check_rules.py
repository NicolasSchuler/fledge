"""Data-only catalogue entries for explicitly selected remote reference checks."""

from .rule_definition import Rule, SettingTrigger

_ONLINE_NOTE = "`--online` can grant permission instead of setting `online` in `[online_checks]`."


def _online_trigger(field: str) -> tuple[SettingTrigger, ...]:
    """Return the online-gated trigger for one ``[online_checks]`` boolean flag."""
    return (SettingTrigger(group="online_checks", fields=((field, False),), online_gate=True),)


RULES = (
    Rule(
        code="NET001",
        name="online.doi_resolution",
        title="DOI resolution",
        description=(
            "Resolve explicitly selected literal DOIs through doi.org; distinguish missing, "
            "restricted and unavailable responses from successful resolution."
        ),
        tests=(
            "tests.unit.checks.online.test_online_checks.OnlineCheckTests.test_doi_resolution_valid_invalid_uncertain",
        ),
        fix=(
            "Check the DOI and retry unavailable services; a resolving DOI alone does not "
            "verify the cited work."
        ),
        reviewable=True,
        triggers=_online_trigger("online_doi_resolution"),
        activation_note=_ONLINE_NOTE,
    ),
    Rule(
        code="NET002",
        name="online.metadata",
        title="Remote bibliography metadata agreement",
        description=(
            "Compare supported literal title, author, year and venue fields with Crossref DOI "
            "metadata; report differences as reviewable evidence, not automatic corrections."
        ),
        tests=(
            "tests.unit.checks.online.test_online_checks.OnlineCheckTests.test_metadata_valid_invalid_uncertain",
        ),
        fix=(
            "Review local and provider metadata against the cited version; do not replace "
            "fields automatically."
        ),
        reviewable=True,
        triggers=_online_trigger("online_metadata"),
        activation_note=_ONLINE_NOTE,
    ),
    Rule(
        code="NET003",
        name="online.missing_doi",
        title="Missing DOI candidates",
        description=(
            "Search Crossref using an explicitly shared literal bibliography title and rank "
            "reviewable DOI candidates; no match and ambiguity remain distinct."
        ),
        tests=(
            "tests.unit.checks.online.test_online_checks.OnlineCheckTests.test_missing_doi_valid_invalid_uncertain",
        ),
        fix=(
            "Inspect each candidate's title, authors and year before adding a DOI; a missing "
            "candidate is not proof that no DOI exists."
        ),
        reviewable=True,
        triggers=_online_trigger("online_missing_doi"),
        activation_note=_ONLINE_NOTE,
    ),
    Rule(
        code="NET004",
        name="online.published_version",
        title="Published versions of preprints",
        description=(
            "Surface Crossref published-version relations or title-search candidates for "
            "explicitly identified preprints, recognized as the offline preprint suggestion "
            "(BIB111) recognizes them; never infer that similar titles establish the same work. "
            "An arXiv DOI, which Crossref never holds, and a DOI that Crossref does not find "
            "lead to the title search."
        ),
        tests=(
            "tests.unit.checks.online.test_online_checks.OnlineCheckTests.test_published_version_valid_invalid_uncertain",
            "tests.unit.checks.online.test_online_checks.OnlineCheckTests.test_published_version_is_sought_for_every_preprint_export_form",
            "tests.unit.checks.online.test_online_checks.OnlineCheckTests.test_a_preprint_doi_that_crossref_does_not_hold_leads_to_the_title_search",
        ),
        fix=(
            "Review the relation and cited version before changing the reference; retain the "
            "preprint when appropriate."
        ),
        reviewable=True,
        triggers=_online_trigger("online_published_versions"),
        activation_note=_ONLINE_NOTE,
    ),
    Rule(
        code="NET005",
        name="online.notices",
        title="Correction and retraction notices",
        description=(
            "Surface Crossref update metadata and related notice records, keeping corrections "
            "and retractions separate and provider coverage explicit."
        ),
        tests=(
            "tests.unit.checks.online.test_online_checks.OnlineCheckTests.test_notices_valid_invalid_uncertain",
        ),
        fix=(
            "Read the attributed notice and assess its relevance; absence of Crossref update "
            "metadata is not proof that no notice exists."
        ),
        reviewable=True,
        triggers=_online_trigger("online_notices"),
        activation_note=_ONLINE_NOTE,
    ),
    Rule(
        code="NET006",
        name="online.reference_link",
        title="Reference URL health",
        description=(
            "Check explicitly selected literal bibliography URLs with bounded public-network "
            "requests; redirects, authentication, throttling and unavailable resources are "
            "distinct outcomes."
        ),
        tests=(
            "tests.unit.checks.online.test_online_checks.OnlineCheckTests.test_reference_link_valid_invalid_uncertain",
        ),
        fix=(
            "Review broken links and retry restricted or temporarily unavailable resources "
            "without exposing credentials."
        ),
        reviewable=True,
        triggers=_online_trigger("online_reference_links"),
        activation_note=_ONLINE_NOTE,
    ),
    Rule(
        code="NET007",
        name="online.replication_link",
        title="Replication and source-link health",
        description=(
            "Check explicitly supplied replication URLs and literal URL commands in the "
            "selected source graph; HTTP availability does not establish reproducibility or "
            "artifact completeness."
        ),
        tests=(
            "tests.unit.checks.online.test_online_checks.OnlineCheckTests.test_replication_link_valid_invalid_uncertain",
        ),
        fix=(
            "Review artifact destinations and access requirements, then verify their contents "
            "and reproducibility separately."
        ),
        reviewable=True,
        triggers=_online_trigger("online_replication_links"),
        activation_note=_ONLINE_NOTE,
        tuning_settings=(("online_checks", "online_replication_urls"),),
    ),
    Rule(
        code="NET008",
        name="online.sharing",
        title="Data shared with online services",
        description=(
            "State what leaves the machine when online checks run: bibliography checks send "
            "DOI identifiers, URL destinations and bibliography titles to DOI, Crossref and "
            "selected public hosts without uploading the manuscript; when NET010 "
            "(online_languagetool) is explicitly enabled, extracted body prose (with dead "
            "regions blanked and raw LaTeX markup scrubbed to whitespace) is sent to "
            "LanguageTool Plus (with inputLogging=no) or the configured LanguageTool server. "
            "Online checks are off unless requested."
        ),
        tests=(
            "tests.unit.checks.online.test_online_checks.OnlineCheckTests.test_doi_resolution_valid_invalid_uncertain",
            "tests.cli.test_terminal_presentation.OnlineDisclosureTests.test_the_privacy_disclosure_is_listed_without_show_passed",
        ),
        fix=(
            "Check that sharing these fields is acceptable before using --online; "
            "otherwise leave online checks off."
        ),
        mandatory=True,
    ),
    Rule(
        code="NET009",
        name="online.citation_grounding",
        title="DOI-less citation grounding across bibliographic providers",
        description=(
            "Opt-in (--online + online_checks.online_grounding): search configured metadata "
            "providers (crossref, dblp, openalex) by title and author family names to verify "
            "that DOI-less bibliography entries correspond to a real publication and flag "
            "ungrounded or potentially hallucinated citations."
        ),
        tests=(
            "tests.unit.checks.online.test_online_providers.OnlineProviderTests.test_multi_provider_lookup_grounding_and_bib_edits_export",
        ),
        fix=(
            "Verify the entry's title, authors, year and venue against the original publication "
            "and add a DOI or persistent URL when available."
        ),
        reviewable=True,
        triggers=_online_trigger("online_grounding"),
        activation_note=_ONLINE_NOTE,
        tuning_settings=(("online_checks", "online_providers"),),
    ),
    Rule(
        code="NET010",
        name="online.languagetool",
        title="Online LanguageTool",
        description=(
            "Opt-in (--online + online_checks.online_languagetool): send extracted body "
            "prose (with dead regions blanked and raw LaTeX markup scrubbed to whitespace "
            "inside LanguageTool annotated text) to LanguageTool Plus (credentials from "
            "FLEDGE_LANGUAGETOOL_USERNAME and FLEDGE_LANGUAGETOOL_API_KEY, always with "
            "inputLogging=no) or to an explicitly configured online_checks."
            "languagetool_server_url, mapping matches back to .tex line numbers. Non-blocking."
        ),
        tests=(
            "tests.unit.checks.online.test_languagetool_online.LanguageToolOnlineTests.test_languagetool_plus_annotated_check_and_mapping",
            "tests.unit.checks.online.test_languagetool_online.LanguageToolOnlineTests.test_explicit_loopback_server_url_works_without_credentials",
        ),
        fix=(
            "Review the grammar, spelling or style suggestion in the indicated TeX line, or "
            "tune [prose_checks] LanguageTool rules and level."
        ),
        reviewable=True,
        triggers=_online_trigger("online_languagetool"),
        activation_note=_ONLINE_NOTE,
        tuning_settings=(
            ("prose_checks", "language"),
            ("prose_checks", "languagetool_level"),
            ("prose_checks", "languagetool_mother_tongue"),
            ("prose_checks", "languagetool_disabled_rules"),
            ("prose_checks", "languagetool_enabled_rules"),
            ("prose_checks", "languagetool_disabled_categories"),
            ("prose_checks", "languagetool_enabled_categories"),
            ("prose_checks", "languagetool_enabled_only"),
            ("online_checks", "languagetool_dicts"),
            ("online_checks", "languagetool_use_annotated_text"),
            ("online_checks", "languagetool_server_url"),
            ("online_checks", "languagetool_auto_detect_language"),
            ("online_checks", "languagetool_preferred_variants"),
        ),
    ),
)
