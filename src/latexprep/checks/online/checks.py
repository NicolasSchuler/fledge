"""Explicit, bounded online reference checks; no rewriting or implicit networking.

This module owns the checks themselves: DOI resolution, metadata agreement, missing-DOI
and published-version candidates, correction and retraction notices, and the health of
reference and source links. It decides what each outcome of a request means for a
researcher (``passed``, ``failed`` or ``inconclusive``) and how the work is ordered and
budgeted. The pieces it uses are one module each: the inputs (``online_inputs``), the
wording of findings and next steps (``online_findings``), the preprint detector
(``bibliography_preprints``), the Crossref API (``crossref``), the comparison
(``online_comparison``), the client (``online_http_session``) and its wire format
(``online_http_wire``), the address policy (``public_url``) and name resolution
(``pinned_dns``).

Nothing leaves the machine unless the settings allow it: ``OnlineOptions.online`` is off
by default, and each check is a separate switch. What a check shares is stated in the
``online.sharing`` finding, and a request that fails is advisory, never a verified match.
"""

from __future__ import annotations

import contextlib
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from functools import partial
from pathlib import Path
from typing import NamedTuple, TypedDict, TypeVar, Unpack

from ...core.cancellation import bounded_map, run_in_thread
from ...core.findings import EvidenceKind, Finding, Status
from ...core.options.online_options import OnlineOptions
from ...core.options.prose_check_options import ProseCheckOptions
from ...core.resource_budget import ResourceBudget
from ...tex.analysed_source import AnalysedSource, reuse_or_analyse
from ...tex.bibliography_preprints import is_arxiv_doi, preprint_evidence
from .comparison import MetadataComparison, candidate_matches_entry, compare_work
from .crossref import (
    SEARCH_ROWS,
    CrossrefReplyError,
    CrossrefWork,
    NoticeReply,
    doi_url,
    notices_url,
    parse_notice_reply,
)
from .findings import (
    coverage_findings,
    fetch_details,
    fetch_summary,
    input_unavailable,
    lookup_unavailable,
    offline_findings,
    outcome_suggestion,
    quoted,
    reference_finding,
    request_summary,
    sharing_finding,
)
from .http_session import Fetch, OnlineClient, OnlineRequestBudget, Transport
from .inputs import BibReferenceInput, OnlineInputs, collect_inputs
from .languagetool import RULE_NAME as LANGUAGETOOL_RULE
from .languagetool import check_online_languagetool
from .outcomes import FetchOutcome
from .pinned_dns import Resolver
from .providers import (
    PROVIDER_LABELS,
    GroundedCandidate,
    ProviderSearch,
    ProviderWorkResult,
    check_citation_grounding,
    fetch_work_from_providers,
    search_providers_by_title,
)

_MAX_LISTED_DIFFERENCES = 2
_MAX_LISTED_ITEMS = 3
_MAX_TITLE_CHARACTERS = 2048
# Memory held while the entries and links to check are read from the project.
_INPUT_COLLECTION_MEMORY_MB = 128
# Types of Crossref record that can be the published version of a preprint.
_PUBLISHED_TYPES = frozenset({"journal-article", "proceedings-article", "book-chapter"})
# Outcomes of a record lookup that mean Crossref holds no record of the DOI.
_NO_RECORD = frozenset({FetchOutcome.NOT_FOUND, FetchOutcome.GONE})
_Reply = TypeVar("_Reply")


# Link availability is decided only by these outcomes; any other is inconclusive.
_LINK_STATUS: dict[FetchOutcome, Status] = {
    FetchOutcome.AVAILABLE: "passed",
    FetchOutcome.NOT_FOUND: "failed",
    FetchOutcome.GONE: "failed",
}


async def _health(
    client: OnlineClient, reference: BibReferenceInput, rule: str, url: str
) -> Finding:
    """Check that ``url`` is available; only available, not found and gone are verdicts.

    Args:
        client: The online client.
        reference: The entry or link the URL belongs to.
        rule: The rule of the finding.
        url: The URL to ask.

    Returns:
        The finding, with a suggestion when the result is inconclusive.
    """
    result = await client.fetch(url)
    status = _LINK_STATUS.get(result.outcome, "inconclusive")
    return reference_finding(
        rule,
        reference,
        f"{fetch_summary('URL check', result)}. "
        "Availability does not establish identity or reproducibility.",
        status=status,
        severity="info" if status == "passed" else "warning",
        suggestion=outcome_suggestion(result) if status == "inconclusive" else None,
        **fetch_details(result),
    )


# --- Crossref replies ---------------------------------------------------------------


def _unusable_reply(
    fetched: Fetch, reason: str, outcome: FetchOutcome = FetchOutcome.MALFORMED
) -> Fetch:
    """Relabel ``fetched`` as a reply that cannot be used, with the reason."""
    return replace(fetched, outcome=outcome, message=reason)


async def _crossref_reply(
    client: OnlineClient, url: str, parse: Callable[[bytes], _Reply]
) -> tuple[_Reply | None, Fetch]:
    """Fetch ``url`` and parse the reply; ``None`` with the failed fetch when it cannot be used.

    Args:
        client: The online client.
        url: The Crossref URL to fetch with a body.
        parse: Reads the reply body; it raises ``CrossrefReplyError`` for an unusable one.

    Returns:
        The parsed reply, or ``None``, and the fetch, relabelled when the reply could not
        be parsed.
    """
    fetched = await client.fetch(url, want_body=True)
    if fetched.outcome != FetchOutcome.AVAILABLE or fetched.response is None:
        return None, fetched
    try:
        return parse(fetched.response.body), fetched
    except CrossrefReplyError as error:
        return None, _unusable_reply(fetched, error.reason, error.outcome)


# --- DOI resolution and metadata agreement ------------------------------------------


async def _check_doi_resolution(client: OnlineClient, reference: BibReferenceInput) -> Finding:
    """Check that the entry's DOI resolves through doi.org; an unusable DOI is not requested."""
    if reference.doi:
        return await _health(client, reference, "online.doi_resolution", doi_url(reference.doi))
    return input_unavailable(
        "online.doi_resolution",
        reference,
        "DOI is invalid, ambiguous or nonliteral; no request was made.",
    )


def _difference(name: str, comparison: MetadataComparison, provider: str) -> str:
    """Describe one differing field with the entry's and the provider's value."""
    row = comparison.fields[name]
    return (
        f"{name}: the entry has {quoted(row.local, others=row.local_truncated)}"
        f" but {provider} has {quoted(row.remote)}"
    )


def _differences(comparison: MetadataComparison, provider: str) -> str:
    """List the first differences with the entry's and the provider's values."""
    fields = comparison.mismatched
    listed = [_difference(name, comparison, provider) for name in fields[:_MAX_LISTED_DIFFERENCES]]
    if len(fields) > _MAX_LISTED_DIFFERENCES:
        listed.append(f"and {len(fields) - _MAX_LISTED_DIFFERENCES} more field(s)")
    return "; ".join(listed)


_METADATA_STATUS: dict[str, Status] = {
    "mismatch": "failed",
    "incomplete": "inconclusive",
    "agreement": "passed",
}


def _metadata_message(key: str, comparison: MetadataComparison, provider: str) -> str:
    """Describe the outcome of a metadata comparison for the entry ``key``."""
    if comparison.outcome == "mismatch":
        return (
            f"Entry {key!r} differs from its {provider} record "
            f"({_differences(comparison, provider)}). "
            "Check which version is right before editing the entry."
        )
    if comparison.outcome == "incomplete":
        return (
            f"Entry {key!r}: the comparison with {provider} is incomplete because "
            f"{', '.join(comparison.unmeasured)} cannot be compared."
        )
    return f"Entry {key!r}: supported literal metadata agrees with {provider}."


def _metadata_finding(
    reference: BibReferenceInput,
    work: CrossrefWork,
    source: str,
    *,
    provider: str = "Crossref",
) -> Finding:
    """Compare an entry with its remote provider record and report the agreement.

    Args:
        reference: The entry.
        work: The metadata record of its DOI.
        source: The URL the record came from.
        provider: Name of the provider that supplied ``work``.

    Returns:
        The heuristic ``online.metadata`` finding: failed on a difference, inconclusive
        when a field cannot be compared.
    """
    comparison = compare_work(reference, work)
    status = _METADATA_STATUS[comparison.outcome]
    venue_field = next(
        (key for key in ("journal", "journaltitle", "booktitle") if reference.values.get(key)),
        None,
    )
    return reference_finding(
        "online.metadata",
        reference,
        _metadata_message(reference.key, comparison, provider),
        status=status,
        severity="info" if status == "passed" else "warning",
        evidence=EvidenceKind.HEURISTIC,
        # A field without comparable values on both sides is unmeasured.
        incomplete=bool(comparison.unmeasured),
        provider=provider,
        venue_field=venue_field,
        source_url=source,
        outcome=comparison.outcome,
        comparisons=comparison.as_details(),
        unmeasured_fields=comparison.unmeasured,
        scope=(
            "Normalized literal title, author family names in order, publication year and venue; "
            "no identity proof"
        ),
    )


def _check_metadata(
    reference: BibReferenceInput,
    work: CrossrefWork | None,
    fetched: Fetch,
    *,
    provider: str = "Crossref",
) -> Finding:
    """Report the metadata agreement, or why there is no record to compare with."""
    if work is not None:
        return _metadata_finding(reference, work, fetched.url, provider=provider)
    if reference.doi:
        return lookup_unavailable("online.metadata", reference, fetched, provider=provider)
    return input_unavailable(
        "online.metadata", reference, "A supported literal DOI is required for metadata comparison."
    )


# --- Candidate searches: missing DOIs and published versions --------------------------


def _candidate_list(ranked: list[GroundedCandidate]) -> str:
    """List the first few candidates with their title and similarity, for a message."""
    listed = [
        f"{item.provider} suggests {item.candidate.doi} ({quoted([item.candidate.titles[0]])}, "
        f"title match {item.similarity:.0%})"
        for item in ranked[:_MAX_LISTED_ITEMS]
    ]
    if len(ranked) > _MAX_LISTED_ITEMS:
        listed.append(f"and {len(ranked) - _MAX_LISTED_ITEMS} more")
    return "; ".join(listed)


_COMPETING_DOILESS_SIMILARITY = 0.85


async def _search(
    client: OnlineClient,
    reference: BibReferenceInput,
    rule: str,
    *,
    only_types: frozenset[str] | None,
) -> tuple[ProviderSearch, bool] | Finding:
    """Find ranked candidates for the entry's title through the selected providers.

    Args:
        client: The online client.
        reference: The entry, whose literal title is searched for.
        rule: The rule of a finding that explains why there are no candidates.
        only_types: The record types to keep, or ``None`` for every type. A candidate is
            dropped when its type is not among them, or when it is the entry's own DOI.

    Returns:
        ``(search, competing_without_doi)`` with DOI-bearing candidates most similar first
        and whether a close DOI-less candidate also matched; or a finding when the entry
        has no usable title or the reply is unusable.
    """
    title = reference.values.get("title")
    if not title or len(title) > _MAX_TITLE_CHARACTERS:
        return input_unavailable(
            rule,
            reference,
            f"Entry {reference.key!r}: a literal title of at most {_MAX_TITLE_CHARACTERS} "
            "characters is required for the candidate search.",
        )
    search = await search_providers_by_title(client, title)
    matching_type = [
        item
        for item in search.ranked
        if (only_types is None or item.candidate.work_type in only_types)
        and not (
            reference.doi
            and item.candidate.doi
            and item.candidate.doi.casefold() == reference.doi.casefold()
        )
    ]
    ranked = [item for item in matching_type if item.candidate.doi]
    competing_without_doi = any(
        not item.candidate.doi and item.similarity >= _COMPETING_DOILESS_SIMILARITY
        for item in matching_type
    )
    search = search._replace(ranked=ranked)
    if failure := search.failure(rule, reference):
        return failure
    return search, competing_without_doi


def _candidates_finding(
    rule: str,
    reference: BibReferenceInput,
    search: ProviderSearch,
    status: Status,
    text: str,
    *,
    competing_without_doi: bool = False,
) -> Finding:
    """Report the candidates of a search, which never confirm identity.

    Args:
        rule: The rule of the finding.
        reference: The entry searched for.
        search: The ranked candidates and the fetch.
        status: The status of the finding.
        text: The message of the finding.
        competing_without_doi: Whether a close DOI-less candidate also matched.

    Returns:
        The heuristic finding, with every candidate in its details.
    """
    ranked = search.ranked
    ambiguous = len(ranked) > 1 or (bool(ranked) and competing_without_doi)
    outcome = "ambiguous_candidates" if ambiguous else "candidate" if ranked else "no_match"
    provider = search.provider
    return reference_finding(
        rule,
        reference,
        text,
        status=status,
        severity="warning" if ranked else "info",
        evidence=EvidenceKind.HEURISTIC,
        outcome=outcome,
        provider=provider,
        source_url=search.fetches[provider].url,
        provider_outcomes=search.outcomes,
        candidates=search.candidate_rows(),
        doi_edit_eligible=(
            rule == "online.missing_doi"
            and status == "failed"
            and len(ranked) == 1
            and not competing_without_doi
            and ranked[0].similarity >= 0.9
            and candidate_matches_entry(reference, ranked[0].candidate)
        ),
        search_limit=SEARCH_ROWS,
        identity_confirmed=False,
    )


def _no_candidate_text(key: str, search: ProviderSearch) -> str:
    """Say that the bounded search for the entry ``key`` found no candidate."""
    return (
        f"Entry {key!r}: {', '.join(search.fetches)} returned no candidate in the bounded search; "
        "this does not establish absence."
    )


async def _check_missing_doi(client: OnlineClient, reference: BibReferenceInput) -> Finding:
    """Search for a DOI that an entry without one may have.

    One candidate fails the check, several leave it inconclusive, and none passes it.

    Args:
        client: The online client.
        reference: The entry without a DOI.

    Returns:
        The ``online.missing_doi`` finding.
    """
    rule = "online.missing_doi"
    found = await _search(client, reference, rule, only_types=None)
    if isinstance(found, Finding):
        return found
    search, competing_without_doi = found
    ranked, key = search.ranked, reference.key
    if not ranked:
        return _candidates_finding(
            rule, reference, search, "passed", _no_candidate_text(key, search)
        )
    text = (
        f"Entry {key!r} has no DOI; {_candidate_list(ranked)}. "
        "Check each candidate before adding a DOI. No bibliography was changed."
    )
    status: Status = "inconclusive" if len(ranked) > 1 or competing_without_doi else "failed"
    return _candidates_finding(
        rule, reference, search, status, text, competing_without_doi=competing_without_doi
    )


async def _published_candidates(client: OnlineClient, reference: BibReferenceInput) -> Finding:
    """Search for published versions of a preprint among journal, proceedings and chapters.

    Args:
        client: The online client.
        reference: The preprint entry.

    Returns:
        The ``online.published_version`` finding, inconclusive when there are candidates.
    """
    rule = "online.published_version"
    found = await _search(client, reference, rule, only_types=_PUBLISHED_TYPES)
    if isinstance(found, Finding):
        return found
    search, competing_without_doi = found
    ranked, key = search.ranked, reference.key
    if not ranked:
        return _candidates_finding(
            rule, reference, search, "passed", _no_candidate_text(key, search)
        )
    # A published-version candidate is never more than a lead to review.
    text = (
        f"Entry {key!r} may have a published version: {_candidate_list(ranked)}. Title "
        "similarity does not establish identity, so check each candidate."
    )
    return _candidates_finding(
        rule, reference, search, "inconclusive", text, competing_without_doi=competing_without_doi
    )


def _crossref_lacks_record(reference: BibReferenceInput, fetched: Fetch) -> bool:
    """Return whether DOI work lookup has no record to declare a version in.

    arXiv registers its DOIs with DataCite, so Crossref never holds them; any other DOI is
    missing when its lookup was answered with not found or gone, or when the configured
    providers do not support DOI work lookup (such as DBLP-only).

    Args:
        reference: The preprint entry.
        fetched: The lookup of its DOI record, if one was made.

    Returns:
        Whether only a title search can find a published version.
    """
    return (
        is_arxiv_doi(reference.doi)
        or fetched.outcome in _NO_RECORD
        or fetched.outcome == FetchOutcome.INPUT_UNAVAILABLE
    )


async def _check_published_version(
    client: OnlineClient, reference: BibReferenceInput, resolved: ProviderWorkResult
) -> Finding:
    """Report a published version that Crossref declares, else search for candidates.

    Args:
        client: The online client.
        reference: The preprint entry.
        resolved: The work lookup and its provider.

    Returns:
        The ``online.published_version`` finding: failed for a declared version,
        inconclusive when the record is unusable or the lookup failed, else the search
        result. A DOI that Crossref does not hold, such as an arXiv DOI, leads to the
        search.
    """
    rule = "online.published_version"
    work, fetched = resolved.work, resolved.fetched
    versions = work.published_versions if work else []
    if versions is None:
        reason = "Crossref returned a relation list that could not be read"
        return lookup_unavailable(rule, reference, _unusable_reply(fetched, reason))
    if versions:
        listed = ", ".join(version.doi for version in versions[:_MAX_LISTED_ITEMS])
        return reference_finding(
            rule,
            reference,
            f"Entry {reference.key!r}: Crossref declares a published version ({listed}). "
            "Review it before changing the citation.",
            status="failed",
            provider="Crossref",
            source_url=fetched.url,
            outcome="declared_relation",
            relations=[
                {
                    "doi": version.doi,
                    "url": doi_url(version.doi),
                    "asserted_by": version.asserted_by,
                }
                for version in versions
            ],
        )
    if reference.doi and work is None and not _crossref_lacks_record(reference, fetched):
        return lookup_unavailable(rule, reference, fetched, provider=resolved.provider)
    return await _published_candidates(client, reference)


# --- Correction and retraction notices ----------------------------------------------


def _notice_list(reply: NoticeReply) -> str:
    """List the first few notices of a reply by kind and DOI, for a message."""
    notices = reply.notices
    listed = [f"{item.kind} notice {item.notice_doi}" for item in notices[:_MAX_LISTED_ITEMS]]
    if len(notices) > _MAX_LISTED_ITEMS:
        listed.append(f"and {len(notices) - _MAX_LISTED_ITEMS} more")
    return "; ".join(listed)


async def _openalex_notice(
    client: OnlineClient, reference: BibReferenceInput, prior: ProviderWorkResult
) -> Finding:
    """Check OpenAlex's retraction flag, reusing an earlier DOI lookup when possible.

    Args:
        client: The document's online client.
        reference: An entry with a literal DOI.
        prior: The metadata lookup for this entry, if one was made.

    Returns:
        The flag's value or the reason it is unknown.
    """
    rule = "online.notices"
    record = (
        prior
        if prior.provider == "OpenAlex"
        else await fetch_work_from_providers(client, reference, providers=("openalex",))
    )
    if record.retracted is None:
        fetched = record.fetched
        if record.work is not None:
            fetched = _unusable_reply(fetched, "OpenAlex omitted a usable is_retracted flag")
        return lookup_unavailable(rule, reference, fetched, provider="OpenAlex")
    doi = reference.doi
    return reference_finding(
        rule,
        reference,
        f"Entry {reference.key!r}: OpenAlex flags this work ({doi}) as retracted."
        if record.retracted
        else f"Entry {reference.key!r}: OpenAlex does not flag this work as retracted.",
        status="failed" if record.retracted else "passed",
        severity="warning" if record.retracted else "info",
        provider="OpenAlex",
        source_url=record.fetched.url,
        outcome="notices" if record.retracted else "no_notice_found",
        notices=[{"type": "retraction", "notice_doi": doi, "updated_doi": doi}]
        if record.retracted
        else [],
        coverage="OpenAlex retraction flag only",
    )


async def _crossref_notices(
    client: OnlineClient, reference: BibReferenceInput, doi: str
) -> Finding:
    """Look up correction and retraction notices in Crossref for the entry's DOI."""
    rule = "online.notices"
    reply, fetched = await _crossref_reply(
        client, notices_url(doi), partial(parse_notice_reply, doi=doi)
    )
    if reply is None:
        return lookup_unavailable(rule, reference, fetched)
    notices, truncated = reply.notices, reply.truncated
    message = (
        f"Entry {reference.key!r}: Crossref reports {_notice_list(reply)}. "
        "Read each notice before citing this work."
        if notices
        else f"Entry {reference.key!r}: no Crossref update notice was returned; "
        "absence outside this provider is unverified."
    )
    return reference_finding(
        rule,
        reference,
        message,
        status="inconclusive" if truncated else "failed" if notices else "passed",
        severity="warning" if notices or truncated else "info",
        incomplete=truncated,
        provider="Crossref",
        source_url=fetched.url,
        outcome="notices" if notices else "no_notice_found",
        notices=[
            {
                "type": item.kind,
                "notice_doi": item.notice_doi,
                "notice_url": doi_url(item.notice_doi),
                "updated_doi": doi,
            }
            for item in notices
        ],
        truncated=truncated,
        coverage=(
            "Crossref records returned by the updates DOI filter; "
            "not an exhaustive retraction registry"
        ),
    )


# --- Links and the order of checks for one entry --------------------------------------


async def _check_reference_link(client: OnlineClient, reference: BibReferenceInput) -> Finding:
    """Check that the entry's literal URL is available; an unusable URL is not requested."""
    value = reference.values["url"]
    if value:
        return await _health(client, reference, "online.reference_link", value)
    return input_unavailable(
        "online.reference_link",
        reference,
        "Reference URL is ambiguous or nonliteral; no request was made.",
    )


async def _check_notices(
    client: OnlineClient, reference: BibReferenceInput, prior: ProviderWorkResult
) -> Finding:
    """Check only the selected notice providers, retaining gaps in coverage.

    Args:
        client: The document's online client.
        reference: The entry whose DOI needs checking.
        prior: The result of any earlier metadata lookup.

    Returns:
        The notice evidence, or an inconclusive finding when coverage is insufficient.
    """
    rule = "online.notices"
    if not reference.doi:
        return input_unavailable(
            rule, reference, "A supported literal DOI is required for notice lookup."
        )
    selected = client.options.online_providers
    flag = await _openalex_notice(client, reference, prior) if "openalex" in selected else None
    if flag is not None and (flag.status == "failed" or "crossref" not in selected):
        return flag
    if "crossref" not in selected:
        return input_unavailable(rule, reference, "No selected provider supports notice lookup.")
    notices = await _crossref_notices(client, reference, reference.doi)
    if flag is None or flag.status == "passed":
        return notices
    return replace(
        notices,
        status="inconclusive" if notices.status == "passed" else notices.status,
        severity="warning",
        incomplete=True,
        message=f"{notices.message} {flag.message}",
        suggestion=notices.suggestion or flag.suggestion,
        details={**notices.details, "openalex": flag.details},
    )


async def _check_reference(client: OnlineClient, reference: BibReferenceInput) -> list[Finding]:
    """Run the selected checks for one entry, in a fixed order that spends requests."""
    options, result = client.options, []
    has_doi_field = "doi" in reference.values
    published = options.online_published_versions and (
        preprint_evidence(reference.kind, reference.values, reference.doi) is not None
    )
    if options.online_doi_resolution and has_doi_field:
        result.append(await _check_doi_resolution(client, reference))
    # Reuse a single work lookup for metadata, declared relations and retraction flags.
    need_work = options.online_metadata or (published and not is_arxiv_doi(reference.doi))
    resolved = (
        await fetch_work_from_providers(client, reference)
        if need_work
        else ProviderWorkResult(None, Fetch(FetchOutcome.INPUT_UNAVAILABLE, ""), "")
    )
    if options.online_metadata and has_doi_field:
        result.append(
            _check_metadata(reference, resolved.work, resolved.fetched, provider=resolved.provider)
        )
    if options.online_missing_doi and not has_doi_field:
        result.append(await _check_missing_doi(client, reference))
    if published:
        result.append(await _check_published_version(client, reference, resolved))
    if options.online_notices and has_doi_field:
        result.append(await _check_notices(client, reference, resolved))
    if options.online_grounding and not has_doi_field:
        result.append(await check_citation_grounding(client, reference))
    if options.online_reference_links and "url" in reference.values:
        result.append(await _check_reference_link(client, reference))
    return result


class _Job(NamedTuple):
    """One unit of work: an entry to check, or a source link to probe.

    Attributes:
        reference: The entry or link.
        is_link: Whether it is a source link.
    """

    reference: BibReferenceInput
    is_link: bool


async def _run_job(client: OnlineClient, job: _Job) -> list[Finding]:
    """Probe a source link, or run the selected checks for an entry."""
    if job.is_link:
        url = str(job.reference.values["url"])
        return [await _health(client, job.reference, "online.replication_link", url)]
    return await _check_reference(client, job.reference)


# --- The run ----------------------------------------------------------------------------


async def _collect(
    root: Path,
    main: str | None,
    options: OnlineOptions,
    budget: ResourceBudget | None,
    analysed: AnalysedSource | None,
) -> OnlineInputs:
    """Read the entries and links off the event loop, under a share of the job's budget.

    Args:
        root: The project root.
        main: The main file, or ``None``.
        options: The online options.
        budget: The job's resource budget, or ``None``.
        analysed: The shared source analysis, or ``None``.

    Returns:
        The entries, links and gaps.

    Raises:
        PreparationError: ``root`` is not a directory.
    """
    reservation = (
        budget.lease("collect online reference inputs", memory_mb=_INPUT_COLLECTION_MEMORY_MB)
        if budget
        else contextlib.nullcontext()
    )
    async with reservation:
        return await run_in_thread(collect_inputs, root, main, options, analysed=analysed)


async def _run_checks(
    client: OnlineClient, inputs: OnlineInputs, budget: ResourceBudget | None
) -> list[Finding]:
    """Run the checks of every entry and link, a bounded number at a time.

    Args:
        client: The online client.
        inputs: The entries and links.
        budget: The job's resource budget, whose CPU slots also bound the concurrency.

    Returns:
        The findings, entries first, in input order.
    """
    options = client.options
    jobs = [_Job(reference, False) for reference in inputs.references]
    jobs += [_Job(link, True) for link in inputs.links]
    limit = min(options.online_jobs, budget.cpu_slots if budget else options.online_jobs)
    collected = await bounded_map(jobs, partial(_run_job, client), limit=limit)
    return [finding for group in collected for finding in group]


_DEFAULT_OPTIONS = OnlineOptions()


@dataclass(frozen=True, slots=True)
class OnlineProseContext:
    """Optional prose-check inputs passed into :func:`check_online_references`.

    Attributes:
        options: Shared ``[prose_checks]`` language and LanguageTool settings.
        enabled: Set ``False`` for bibliography-only commands (``fledge bib check``) so
            ``online.languagetool`` does not run there.
        env: Process environment mapping for LanguageTool credentials (tests only).
    """

    options: ProseCheckOptions | None = None
    enabled: bool = True
    env: Mapping[str, str] | None = None


class _NetworkOverrides(TypedDict, total=False):
    """Network replacements for controlled runs of the online checks.

    Attributes:
        resolver: Replaces name resolution.
        transport: Replaces a single HTTP exchange.
    """

    resolver: Resolver | None
    transport: Transport | None


async def check_online_references(
    root: Path,
    main: str | None = None,
    *,
    options: OnlineOptions = _DEFAULT_OPTIONS,
    budget: ResourceBudget | None = None,
    request_budget: OnlineRequestBudget | None = None,
    analysed: AnalysedSource | None = None,
    prose_context: OnlineProseContext | None = None,
    **network: Unpack[_NetworkOverrides],
) -> list[Finding]:
    """Run the selected online checks; opt-in only and explicitly bounded.

    Bibliographic checks share only DOI/URL identifiers and titles, never whole files.
    When ``online_languagetool`` (``NET010``) is explicitly enabled and prose checks are
    not suppressed via ``prose_context``, extracted body prose is sent to LanguageTool
    Plus (with ``inputLogging=no``) or the configured ``languagetool_server_url``. Every
    request failure is advisory and inconclusive, and the bounded request budget is
    reported with the findings.

    Args:
        root: The project root.
        main: The main file, or ``None`` to select the single document root.
        options: The online options; without network permission every selected check is
            reported as skipped.
        budget: The job's resource budget, or ``None``.
        request_budget: The request counter shared by the job's documents, if any.
        analysed: The source analysis of the same root and main file, shared with other
            checks.
        prose_context: Optional prose settings, enable flag, and env mapping for
            ``online.languagetool``.
        **network: Optional ``resolver`` and ``transport`` to run without a network.

    Returns:
        The findings sorted by path, line, rule and message, or an empty list when no
        check is selected.

    Raises:
        PreparationError: ``root`` is not a directory.
    """
    prose = prose_context or OnlineProseContext()
    enabled = [
        rule for rule in options.selected_rules if prose.enabled or rule != LANGUAGETOOL_RULE
    ]
    if not options.online:
        return offline_findings(enabled)
    if not enabled:
        return []
    want_languagetool = LANGUAGETOOL_RULE in enabled
    bib_enabled = [rule for rule in enabled if rule != LANGUAGETOOL_RULE]
    client = OnlineClient(options, budget, request_budget=request_budget, **network)
    providers = ", ".join(PROVIDER_LABELS[name] for name in options.online_providers)
    findings: list[Finding] = [
        sharing_finding(
            enabled,
            providers=providers,
            languagetool_url=options.languagetool_server_url,
            annotated_languagetool=options.languagetool_use_annotated_text,
        )
    ]
    if bib_enabled:
        inputs = await _collect(root, main, options, budget, analysed)
        findings.extend(await _run_checks(client, inputs, budget))
        findings.extend(coverage_findings(bib_enabled, findings, inputs.gaps))
    if want_languagetool:
        analysis = await run_in_thread(reuse_or_analyse, root, main, analysed)
        findings.extend(
            await check_online_languagetool(
                client,
                analysis.expanded,
                root=root,
                prose_options=prose.options,
                env=prose.env,
            )
        )
    findings.append(
        request_summary(client, providers=providers, include_languagetool=want_languagetool)
    )
    return sorted(
        findings,
        key=lambda finding: (finding.path or "", finding.line or 0, finding.rule, finding.message),
    )
