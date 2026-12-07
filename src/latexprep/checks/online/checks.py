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
import difflib
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from functools import partial
from pathlib import Path
from typing import NamedTuple, TypeVar

from ...core.cancellation import bounded_map, run_in_thread
from ...core.findings import EvidenceKind, Finding, Status
from ...core.options.online_options import FetchOutcome, OnlineOptions
from ...core.options.prose_check_options import ProseCheckOptions
from ...core.resource_budget import ResourceBudget
from ...tex.analysed_source import AnalysedSource, reuse_or_analyse
from ...tex.bibliography_preprints import is_arxiv_doi, preprint_evidence
from .comparison import MetadataComparison, compare_work, normalized_text
from .crossref import (
    SEARCH_ROWS,
    CrossrefCandidate,
    CrossrefReplyError,
    CrossrefWork,
    NoticeReply,
    doi_url,
    notices_url,
    parse_notice_reply,
    parse_search_reply,
    parse_work_reply,
    search_url,
    work_url,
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
from .http_session import Fetch, OnlineClient, Transport
from .inputs import BibReferenceInput, OnlineInputs, collect_inputs
from .languagetool import RULE_NAME as LANGUAGETOOL_RULE
from .languagetool import check_online_languagetool
from .pinned_dns import Resolver
from .providers import (
    check_citation_grounding,
    fetch_openalex_retraction,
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


async def _crossref_work(
    client: OnlineClient, reference: BibReferenceInput
) -> tuple[CrossrefWork | None, Fetch]:
    """Fetch the Crossref record of the reference's DOI, or ``None`` with the failed fetch.

    A record of a different DOI counts as an identifier mismatch.

    Args:
        client: The online client.
        reference: The entry whose DOI is looked up.

    Returns:
        The record, or ``None``, and the fetch.
    """
    if not reference.doi:
        return None, Fetch(FetchOutcome.INPUT_UNAVAILABLE, "")
    work, fetched = await _crossref_reply(client, work_url(reference.doi), parse_work_reply)
    if work is not None and work.doi.casefold() != reference.doi.casefold():
        return None, _unusable_reply(
            fetched,
            "Crossref returned the record of a different DOI",
            FetchOutcome.IDENTIFIER_MISMATCH,
        )
    return work, fetched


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


def _difference(name: str, comparison: MetadataComparison) -> str:
    """Describe one differing field with the entry's and Crossref's value."""
    row = comparison.fields[name]
    return (
        f"{name}: the entry has {quoted(row.local, others=row.local_truncated)}"
        f" but Crossref has {quoted(row.remote)}"
    )


def _differences(comparison: MetadataComparison) -> str:
    """List the first differing fields with the entry's and Crossref's value of each."""
    fields = comparison.mismatched
    listed = [_difference(name, comparison) for name in fields[:_MAX_LISTED_DIFFERENCES]]
    if len(fields) > _MAX_LISTED_DIFFERENCES:
        listed.append(f"and {len(fields) - _MAX_LISTED_DIFFERENCES} more field(s)")
    return "; ".join(listed)


_METADATA_STATUS: dict[str, Status] = {
    "mismatch": "failed",
    "incomplete": "inconclusive",
    "agreement": "passed",
}


def _metadata_message(key: str, comparison: MetadataComparison) -> str:
    """Describe the outcome of a metadata comparison for the entry ``key``."""
    if comparison.outcome == "mismatch":
        return (
            f"Entry {key!r} differs from its Crossref record ({_differences(comparison)}). "
            "Check which version is right before editing the entry."
        )
    if comparison.outcome == "incomplete":
        return (
            f"Entry {key!r}: the comparison with Crossref is incomplete because "
            f"{', '.join(comparison.unmeasured)} cannot be compared."
        )
    return f"Entry {key!r}: supported literal metadata agrees with Crossref."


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
        _metadata_message(reference.key, comparison),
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
        return lookup_unavailable("online.metadata", reference, fetched)
    return input_unavailable(
        "online.metadata", reference, "A supported literal DOI is required for metadata comparison."
    )


# --- Candidate searches: missing DOIs and published versions --------------------------


class _Ranked(NamedTuple):
    """One search candidate and how similar its title is to the entry's.

    Attributes:
        candidate: The Crossref search result.
        similarity: The title similarity, from 0 to 1, rounded to three places.
    """

    candidate: CrossrefCandidate
    similarity: float
    provider: str = "Crossref"


class _Search(NamedTuple):
    """The ranked candidates of a title search, and the fetch that returned them.

    Attributes:
        ranked: The candidates, most similar first.
        fetched: The fetch of the search.
    """

    ranked: list[_Ranked]
    fetched: Fetch


def _candidate_row(ranked: _Ranked) -> dict[str, object]:
    """Describe one candidate as a row of finding details."""
    candidate = ranked.candidate
    return {
        "doi": candidate.doi or None,
        "url": doi_url(candidate.doi) if candidate.doi else candidate.locator,
        "title": candidate.titles[0],
        "authors": candidate.authors,
        "years": candidate.years,
        "title_similarity": ranked.similarity,
        "provider": ranked.provider,
    }


def _candidate_list(ranked: list[_Ranked]) -> str:
    """List the first few candidates with their title and similarity, for a message."""
    listed = [
        f"{item.candidate.doi} ({quoted([item.candidate.titles[0]])}, "
        f"title match {item.similarity:.0%})"
        for item in ranked[:_MAX_LISTED_ITEMS]
    ]
    if len(ranked) > _MAX_LISTED_ITEMS:
        listed.append(f"and {len(ranked) - _MAX_LISTED_ITEMS} more")
    return "; ".join(listed)


async def _search(
    client: OnlineClient,
    reference: BibReferenceInput,
    rule: str,
    *,
    only_types: frozenset[str] | None,
) -> _Search | Finding:
    """Search Crossref for the entry's title: the ranked candidates, or the finding saying why not.

    Args:
        client: The online client.
        reference: The entry, whose literal title is searched for.
        rule: The rule of a finding that explains why there are no candidates.
        only_types: The record types to keep, or ``None`` for every type. A candidate is
            dropped when its type is not among them, or when it is the entry's own DOI.

    Returns:
        The candidates, most similar first, with the fetch; or a finding when the entry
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
    if client.options.online_providers != ("crossref",):
        grounded, fetched = await search_providers_by_title(client, title)
        if not grounded and fetched.outcome != FetchOutcome.AVAILABLE:
            return lookup_unavailable(rule, reference, fetched)
        ranked = [
            _Ranked(item.candidate, item.similarity, item.provider)
            for item in grounded
            if item.candidate.doi
            and (only_types is None or item.candidate.work_type in only_types)
            and not (reference.doi and item.candidate.doi.casefold() == reference.doi.casefold())
        ]
        return _Search(ranked, fetched)
    results, fetched = await _crossref_reply(client, search_url(title), parse_search_reply)
    if results is None:
        return lookup_unavailable(rule, reference, fetched)
    ranked = []
    for candidate in results:
        if only_types is not None and candidate.work_type not in only_types:
            continue
        if reference.doi and candidate.doi.casefold() == reference.doi.casefold():
            continue
        if candidate.authors is None:
            reason = "Crossref returned a result with unusable author names"
            return lookup_unavailable(rule, reference, _unusable_reply(fetched, reason))
        similarity = difflib.SequenceMatcher(
            None, normalized_text(title), normalized_text(candidate.titles[0])
        ).ratio()
        ranked.append(_Ranked(candidate, round(similarity, 3)))
    ranked.sort(key=lambda item: (-item.similarity, item.candidate.doi))
    return _Search(ranked, fetched)


def _candidates_finding(
    rule: str, reference: BibReferenceInput, search: _Search, status: Status, text: str
) -> Finding:
    """Report the candidates of a search, which never confirm identity.

    Args:
        rule: The rule of the finding.
        reference: The entry searched for.
        search: The ranked candidates and the fetch.
        status: The status of the finding.
        text: The message of the finding.

    Returns:
        The heuristic finding, with every candidate in its details.
    """
    ranked = search.ranked
    outcome = "ambiguous_candidates" if len(ranked) > 1 else "candidate" if ranked else "no_match"
    provider = ranked[0].provider if ranked else "Crossref"
    return reference_finding(
        rule,
        reference,
        text,
        status=status,
        severity="warning" if ranked else "info",
        evidence=EvidenceKind.HEURISTIC,
        outcome=outcome,
        provider=provider,
        source_url=search.fetched.url,
        candidates=[_candidate_row(item) for item in ranked],
        search_limit=SEARCH_ROWS,
        identity_confirmed=False,
    )


def _no_candidate_text(key: str) -> str:
    """Say that the bounded search for the entry ``key`` found no candidate."""
    return (
        f"Entry {key!r}: Crossref returned no candidate in the bounded search; "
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
    search = await _search(client, reference, rule, only_types=None)
    if isinstance(search, Finding):
        return search
    ranked, key = search.ranked, reference.key
    if not ranked:
        return _candidates_finding(rule, reference, search, "passed", _no_candidate_text(key))
    text = (
        f"Entry {key!r} has no DOI; Crossref suggests {_candidate_list(ranked)}. Check each "
        "candidate before adding a DOI; no bibliography was changed."
    )
    status: Status = "inconclusive" if len(ranked) > 1 else "failed"
    return _candidates_finding(rule, reference, search, status, text)


async def _published_candidates(client: OnlineClient, reference: BibReferenceInput) -> Finding:
    """Search for published versions of a preprint among journal, proceedings and chapters.

    Args:
        client: The online client.
        reference: The preprint entry.

    Returns:
        The ``online.published_version`` finding, inconclusive when there are candidates.
    """
    rule = "online.published_version"
    search = await _search(client, reference, rule, only_types=_PUBLISHED_TYPES)
    if isinstance(search, Finding):
        return search
    ranked, key = search.ranked, reference.key
    if not ranked:
        return _candidates_finding(rule, reference, search, "passed", _no_candidate_text(key))
    # A published-version candidate is never more than a lead to review.
    text = (
        f"Entry {key!r} may have a published version: {_candidate_list(ranked)}. Title "
        "similarity does not establish identity, so check each candidate."
    )
    return _candidates_finding(rule, reference, search, "inconclusive", text)


def _crossref_lacks_record(reference: BibReferenceInput, fetched: Fetch) -> bool:
    """Return whether Crossref holds no record of the entry's DOI to declare a version in.

    arXiv registers its DOIs with DataCite, so Crossref never holds them; any other DOI is
    missing when its lookup was answered with not found or gone.

    Args:
        reference: The preprint entry.
        fetched: The lookup of its Crossref record, if one was made.

    Returns:
        Whether only a title search can find a published version.
    """
    return is_arxiv_doi(reference.doi) or fetched.outcome in _NO_RECORD


async def _check_published_version(
    client: OnlineClient, reference: BibReferenceInput, work: CrossrefWork | None, fetched: Fetch
) -> Finding:
    """Report a published version that Crossref declares, else search for candidates.

    Args:
        client: The online client.
        reference: The preprint entry.
        work: The Crossref record of its DOI, or ``None``.
        fetched: The fetch of the record.

    Returns:
        The ``online.published_version`` finding: failed for a declared version,
        inconclusive when the record is unusable or the lookup failed, else the search
        result. A DOI that Crossref does not hold, such as an arXiv DOI, leads to the
        search.
    """
    rule = "online.published_version"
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
        return lookup_unavailable(rule, reference, fetched)
    return await _published_candidates(client, reference)


# --- Correction and retraction notices ----------------------------------------------


def _notice_list(reply: NoticeReply) -> str:
    """List the first few notices of a reply by kind and DOI, for a message."""
    notices = reply.notices
    listed = [f"{item.kind} notice {item.notice_doi}" for item in notices[:_MAX_LISTED_ITEMS]]
    if len(notices) > _MAX_LISTED_ITEMS:
        listed.append(f"and {len(notices) - _MAX_LISTED_ITEMS} more")
    return "; ".join(listed)


async def _check_notices(
    client: OnlineClient, reference: BibReferenceInput, *, openalex_retracted: bool = False
) -> Finding:
    """Look up correction and retraction notices for the entry's DOI."""
    rule = "online.notices"
    doi = reference.doi
    if not doi:
        return input_unavailable(
            rule, reference, "A supported literal DOI is required for notice lookup."
        )
    if openalex_retracted:
        return reference_finding(
            rule,
            reference,
            f"Entry {reference.key!r}: OpenAlex flags this work ({doi}) as retracted.",
            status="failed",
            severity="warning",
            provider="OpenAlex",
            outcome="notices",
            notices=[{"type": "retraction", "notice_doi": doi, "updated_doi": doi}],
        )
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


async def _resolve_openalex_retraction(
    client: OnlineClient,
    reference: BibReferenceInput,
    *,
    already_retracted: bool,
    provider_label: str,
) -> bool:
    """Query OpenAlex for retraction status when configured and not already checked."""
    if (
        already_retracted
        or not reference.doi
        or "openalex" not in client.options.online_providers
        or provider_label == "OpenAlex"
    ):
        return already_retracted
    return await fetch_openalex_retraction(client, reference.doi)


async def _check_reference(client: OnlineClient, reference: BibReferenceInput) -> list[Finding]:
    """Run the selected checks for one entry, in a fixed order that spends requests."""
    options, result = client.options, []
    has_doi_field = "doi" in reference.values
    published = options.online_published_versions and (
        preprint_evidence(reference.kind, reference.values, reference.doi) is not None
    )
    if options.online_doi_resolution and has_doi_field:
        result.append(await _check_doi_resolution(client, reference))
    # One Crossref record serves both the metadata and the published-version checks; it
    # cannot declare the published version of an arXiv DOI, which Crossref never holds.
    work, fetched, provider_label, retracted = (
        None,
        Fetch(FetchOutcome.INPUT_UNAVAILABLE, ""),
        "Crossref",
        False,
    )
    need_work = options.online_metadata or (published and not is_arxiv_doi(reference.doi))
    if need_work:
        if options.online_providers == ("crossref",):
            work, fetched = await _crossref_work(client, reference)
        else:
            resolved = await fetch_work_from_providers(client, reference)
            work, fetched, provider_label, retracted = (
                resolved.work,
                resolved.fetched,
                resolved.provider,
                resolved.retracted,
            )
    if options.online_metadata and has_doi_field:
        result.append(_check_metadata(reference, work, fetched, provider=provider_label))
    if options.online_missing_doi and not has_doi_field:
        result.append(await _check_missing_doi(client, reference))
    if published:
        result.append(await _check_published_version(client, reference, work, fetched))
    if options.online_notices and has_doi_field:
        retracted = await _resolve_openalex_retraction(
            client, reference, already_retracted=retracted, provider_label=provider_label
        )
        result.append(await _check_notices(client, reference, openalex_retracted=retracted))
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


async def check_online_references(
    root: Path,
    main: str | None = None,
    *,
    options: OnlineOptions = _DEFAULT_OPTIONS,
    budget: ResourceBudget | None = None,
    resolver: Resolver | None = None,
    transport: Transport | None = None,
    analysed: AnalysedSource | None = None,
    prose_context: OnlineProseContext | None = None,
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
        resolver: Replaces name resolution, so that tests run without a network.
        transport: Replaces the network exchange, so that tests run without a network.
        analysed: The source analysis of the same root and main file, shared with other
            checks.
        prose_context: Optional prose settings, enable flag, and env mapping for
            ``online.languagetool``.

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
    client = OnlineClient(options, budget, resolver=resolver, transport=transport)
    findings: list[Finding] = [
        sharing_finding(
            enabled,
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
    findings.append(request_summary(client, include_languagetool=want_languagetool))
    return sorted(
        findings,
        key=lambda finding: (finding.path or "", finding.line or 0, finding.rule, finding.message),
    )
