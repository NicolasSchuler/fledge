r"""Multi-provider remote metadata adapters (DBLP, OpenAlex, DataCite) and citation grounding.

All providers are strictly opt-in via ``online_checks.online_providers`` (default
``("crossref",)``) and reuse Fledge's bounded ``OnlineClient`` (SSRF protection, DNS
pinning, per-provider pacing, and request budget).
"""

from __future__ import annotations

import difflib
import json
from dataclasses import replace
from typing import NamedTuple
from urllib.parse import quote, urlencode

from ...core.findings import EvidenceKind, Finding
from ...core.options.online_options import FetchOutcome
from ...tex.bibtex_names import parse_author_list
from ...tex.bibtex_syntax import DOI_PATTERN
from .comparison import normalized_text
from .crossref import (
    SEARCH_ROWS,
    CrossrefCandidate,
    CrossrefReplyError,
    CrossrefWork,
    parse_search_reply,
    parse_work_reply,
    search_url,
    work_url,
)
from .findings import input_unavailable, lookup_unavailable, quoted, reference_finding
from .http_session import Fetch, OnlineClient
from .inputs import BibReferenceInput

DATACITE_DOIS_URL = "https://api.datacite.org/dois"
OPENALEX_WORKS_URL = "https://api.openalex.org/works"
DBLP_SEARCH_URL = "https://dblp.org/search/publ/api"
_GROUNDING_THRESHOLD = 0.85
# Normalize provider-native work types onto Crossref vocabulary so published-version filters work.
_PROVIDER_WORK_TYPE_MAP: dict[str, str] = {
    "article": "journal-article",
    "journal articles": "journal-article",
    "conference and workshop papers": "proceedings-article",
    "book": "book",
    "books and theses": "book",
    "book-chapter": "book-chapter",
    "parts in books or collections": "book-chapter",
    "preprint": "posted-content",
    "informal and other publications": "posted-content",
}


class ProviderWorkResult(NamedTuple):
    """A metadata record resolved from one of the configured remote providers."""

    work: CrossrefWork | None
    fetched: Fetch
    provider: str
    retracted: bool = False


class GroundedCandidate(NamedTuple):
    """One ranked search match returned from a remote bibliographic provider."""

    candidate: CrossrefCandidate
    similarity: float
    provider: str


def normalize_provider_work_type(raw_type: str | None) -> str | None:
    """Map provider-specific work types (OpenAlex/DBLP) onto Crossref type names."""
    if raw_type is None:
        return None
    cleaned = raw_type.strip()
    if not cleaned:
        return None
    return _PROVIDER_WORK_TYPE_MAP.get(cleaned.lower(), cleaned)


def datacite_work_url(doi: str) -> str:
    """Return the DataCite REST API lookup URL for ``doi``."""
    return f"{DATACITE_DOIS_URL}/{quote(doi, safe='')}"


def openalex_work_url(doi: str) -> str:
    """Return the OpenAlex API lookup URL for ``doi``."""
    return f"{OPENALEX_WORKS_URL}/https://doi.org/{quote(doi, safe='/')}"


def openalex_search_url(title: str) -> str:
    """Return the OpenAlex title search URL."""
    return OPENALEX_WORKS_URL + "?" + urlencode({"search": title, "per-page": SEARCH_ROWS})


def dblp_search_url(title: str) -> str:
    """Return the DBLP publication search API JSON URL."""
    return DBLP_SEARCH_URL + "?" + urlencode({"q": title, "format": "json", "h": SEARCH_ROWS})


def _clean_doi(raw: object) -> str | None:
    """Extract a bare DOI identifier from a string or doi.org URL."""
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    for prefix in ("https://doi.org/", "http://doi.org/", "https://dx.doi.org/", "doi:"):
        if text.lower().startswith(prefix):
            text = text[len(prefix) :].strip()
    return text if DOI_PATTERN.fullmatch(text) else None


def _last_name(display_name: str) -> str:
    """Extract a family name from a ``'First Last'`` or ``'Last, First'`` string."""
    cleaned = display_name.strip()
    if "," in cleaned:
        return cleaned.split(",", 1)[0].strip()
    parts = cleaned.split()
    return parts[-1] if parts else ""


def _datacite_authors(raw_creators: object) -> list[str]:
    """Extract author family names from DataCite ``creators``."""
    if not isinstance(raw_creators, list):
        return []
    authors: list[str] = []
    for creator in raw_creators:
        if not isinstance(creator, dict):
            continue
        family = creator.get("familyName")
        if isinstance(family, str) and family.strip():
            authors.append(family.strip())
        elif isinstance(creator.get("name"), str) and creator["name"].strip():
            authors.append(_last_name(creator["name"]))
    return authors


def parse_datacite_work_reply(body: bytes) -> CrossrefWork:
    """Parse a DataCite ``/dois/{doi}`` JSON reply into a :class:`CrossrefWork`."""
    try:
        payload = json.loads(body.decode("utf-8"))
        if not isinstance(payload, dict):
            raise TypeError("payload is not an object")
        attrs = payload["data"]["attributes"]
        if not isinstance(attrs, dict):
            raise TypeError("attributes is not an object")
    except (UnicodeDecodeError, ValueError, TypeError, KeyError) as error:
        raise CrossrefReplyError("DataCite returned malformed metadata") from error
    doi = _clean_doi(attrs.get("doi"))
    if doi is None:
        raise CrossrefReplyError("DataCite reply lacked a valid DOI")
    raw_titles = attrs.get("titles", [])
    titles = (
        [
            item["title"].strip()
            for item in raw_titles
            if isinstance(item, dict)
            and isinstance(item.get("title"), str)
            and item["title"].strip()
        ]
        if isinstance(raw_titles, list)
        else []
    )
    authors = _datacite_authors(attrs.get("creators"))
    pub_year = attrs.get("publicationYear")
    years = [str(pub_year)] if isinstance(pub_year, int) and not isinstance(pub_year, bool) else []
    venues: list[str] = []
    container = attrs.get("container")
    if (
        isinstance(container, dict)
        and isinstance(container.get("title"), str)
        and container["title"].strip()
    ):
        venues.append(container["title"].strip())
    elif isinstance(attrs.get("publisher"), str) and attrs["publisher"].strip():
        venues.append(attrs["publisher"].strip())
    return CrossrefWork(doi, titles, authors, years, venues, [])


def _openalex_authors(raw_authorships: object) -> list[str]:
    """Extract author family names from OpenAlex ``authorships``."""
    if not isinstance(raw_authorships, list):
        return []
    authors: list[str] = []
    for auth in raw_authorships:
        if not isinstance(auth, dict):
            continue
        author_obj = auth.get("author")
        if isinstance(author_obj, dict) and isinstance(author_obj.get("display_name"), str):
            name = _last_name(author_obj["display_name"])
            if name:
                authors.append(name)
    return authors


def parse_openalex_work_reply(body: bytes) -> tuple[CrossrefWork, bool]:
    """Parse an OpenAlex work JSON reply into ``(CrossrefWork, is_retracted)``."""
    try:
        data = json.loads(body.decode("utf-8"))
        if not isinstance(data, dict):
            raise TypeError("work is not an object")
    except (UnicodeDecodeError, ValueError, TypeError) as error:
        raise CrossrefReplyError("OpenAlex returned malformed metadata") from error
    doi = _clean_doi(data.get("doi"))
    if doi is None:
        raise CrossrefReplyError("OpenAlex reply lacked a valid DOI")
    title = data.get("title")
    titles = [title.strip()] if isinstance(title, str) and title.strip() else []
    authors = _openalex_authors(data.get("authorships"))
    year = data.get("publication_year")
    years = [str(year)] if isinstance(year, int) and not isinstance(year, bool) else []
    venues: list[str] = []
    primary = data.get("primary_location")
    if isinstance(primary, dict):
        source = primary.get("source")
        if isinstance(source, dict) and isinstance(source.get("display_name"), str):
            venues.append(source["display_name"].strip())
    return CrossrefWork(doi, titles, authors, years, venues, []), bool(data.get("is_retracted"))


def parse_openalex_search_reply(body: bytes) -> list[CrossrefCandidate]:
    """Parse an OpenAlex search JSON reply into :class:`CrossrefCandidate` entries."""
    try:
        data = json.loads(body.decode("utf-8"))
        if not isinstance(data, dict):
            raise TypeError("search payload is not an object")
        results = data.get("results", [])
        if not isinstance(results, list):
            raise TypeError("results is not a list")
    except (UnicodeDecodeError, ValueError, TypeError) as error:
        raise CrossrefReplyError("OpenAlex search returned malformed JSON") from error
    candidates: list[CrossrefCandidate] = []
    for item in results[:SEARCH_ROWS]:
        if not isinstance(item, dict):
            continue
        title = item.get("title")
        if not isinstance(title, str) or not title.strip():
            continue
        doi = _clean_doi(item.get("doi")) or ""
        locator = str(item.get("id") or "").strip() or None
        if not doi and not locator:
            continue
        raw_authorships = item.get("authorships", [])
        authors = (
            [
                _last_name(auth["author"]["display_name"])
                for auth in raw_authorships
                if isinstance(auth, dict)
                and isinstance(auth.get("author"), dict)
                and isinstance(auth["author"].get("display_name"), str)
            ]
            if isinstance(raw_authorships, list)
            else []
        )
        year = item.get("publication_year")
        raw_type = str(item.get("type")) if item.get("type") else None
        candidates.append(
            CrossrefCandidate(
                doi=doi,
                titles=[title.strip()],
                work_type=normalize_provider_work_type(raw_type),
                authors=[a for a in authors if a] or None,
                years=[str(year)] if isinstance(year, int) and not isinstance(year, bool) else [],
                locator=locator or (f"https://doi.org/{doi}" if doi else None),
            )
        )
    return candidates


def _dblp_hit_to_candidate(hit: object) -> CrossrefCandidate | None:
    """Convert one DBLP hit dict into a :class:`CrossrefCandidate`, or ``None`` if unusable."""
    info = hit.get("info") if isinstance(hit, dict) else None
    if not isinstance(info, dict):
        return None
    title = info.get("title")
    if not isinstance(title, str) or not title.strip():
        return None
    doi = _clean_doi(info.get("doi")) or ""
    locator = str(info.get("ee") or info.get("url") or "").strip() or None
    if not doi and not locator:
        return None
    authors_obj = info.get("authors")
    raw_authors = authors_obj.get("author", []) if isinstance(authors_obj, dict) else []
    if isinstance(raw_authors, dict | str):
        raw_authors = [raw_authors]
    if not isinstance(raw_authors, list):
        raw_authors = []
    authors = [
        _last_name(text)
        for raw_author in raw_authors
        if isinstance(
            (text := raw_author.get("text") if isinstance(raw_author, dict) else raw_author), str
        )
        and text.strip()
    ]
    raw_year = info.get("year")
    raw_type = str(info.get("type")) if info.get("type") else None
    return CrossrefCandidate(
        doi=doi,
        titles=[title.strip().rstrip(".")],
        work_type=normalize_provider_work_type(raw_type),
        authors=authors or None,
        years=[str(raw_year)] if raw_year else [],
        locator=locator or (f"https://doi.org/{doi}" if doi else None),
    )


def parse_dblp_search_reply(body: bytes) -> list[CrossrefCandidate]:
    """Parse a DBLP publication search JSON reply into :class:`CrossrefCandidate` entries."""
    try:
        data = json.loads(body.decode("utf-8"))
        if not isinstance(data, dict):
            raise TypeError("DBLP payload is not an object")
        result_obj = data.get("result")
        hits_obj = result_obj.get("hits") if isinstance(result_obj, dict) else None
        hits = hits_obj.get("hit", []) if isinstance(hits_obj, dict) else []
        if isinstance(hits, dict):
            hits = [hits]
        if not isinstance(hits, list):
            raise TypeError("hits is not a list")
    except (UnicodeDecodeError, ValueError, TypeError, AttributeError) as error:
        raise CrossrefReplyError("DBLP returned malformed search metadata") from error
    return [
        candidate
        for hit in hits[:SEARCH_ROWS]
        if (candidate := _dblp_hit_to_candidate(hit)) is not None
    ]


def _provider_work_endpoint(provider: str, doi: str) -> tuple[str, str] | None:
    """Return ``(provider_label, lookup_url)`` for a DOI work lookup, or ``None``."""
    if provider == "crossref":
        return "Crossref", work_url(doi)
    if provider == "datacite":
        return "DataCite", datacite_work_url(doi)
    if provider == "openalex":
        return "OpenAlex", openalex_work_url(doi)
    return None


def _parse_provider_work(provider: str, body: bytes) -> tuple[CrossrefWork, bool]:
    """Decode one provider's DOI work JSON into ``(CrossrefWork, is_retracted)``."""
    if provider == "crossref":
        return parse_work_reply(body), False
    if provider == "datacite":
        return parse_datacite_work_reply(body), False
    return parse_openalex_work_reply(body)


async def fetch_openalex_retraction(client: OnlineClient, doi: str) -> bool:
    """Query OpenAlex solely for its ``is_retracted`` flag on ``doi``."""
    fetched = await client.fetch(openalex_work_url(doi), want_body=True)
    if fetched.outcome != FetchOutcome.AVAILABLE or fetched.response is None:
        return False
    try:
        work, retracted = parse_openalex_work_reply(fetched.response.body)
    except CrossrefReplyError:
        return False
    return retracted and work.doi.casefold() == doi.casefold()


async def fetch_work_from_providers(
    client: OnlineClient, reference: BibReferenceInput
) -> ProviderWorkResult:
    """Resolve DOI metadata across ``client.options.online_providers`` in configured order."""
    if not reference.doi:
        return ProviderWorkResult(None, Fetch(FetchOutcome.INPUT_UNAVAILABLE, ""), "Crossref")
    last_fetch = Fetch(
        FetchOutcome.INPUT_UNAVAILABLE,
        f"Configured online_providers ({', '.join(client.options.online_providers)}) do not "
        "support DOI work lookup.",
    )
    last_provider = ", ".join(client.options.online_providers) or "Crossref"
    for provider in client.options.online_providers:
        endpoint = _provider_work_endpoint(provider, reference.doi)
        if endpoint is None:
            continue
        label, url = endpoint
        last_provider = label
        fetched = await client.fetch(url, want_body=True)
        last_fetch = fetched
        if fetched.outcome != FetchOutcome.AVAILABLE or fetched.response is None:
            if fetched.outcome in {FetchOutcome.NOT_FOUND, FetchOutcome.GONE}:
                continue
            return ProviderWorkResult(None, fetched, label)
        try:
            work, retracted = _parse_provider_work(provider, fetched.response.body)
        except CrossrefReplyError as error:
            last_fetch = replace(fetched, outcome=error.outcome, message=error.reason)
            continue
        if work.doi.casefold() == reference.doi.casefold():
            return ProviderWorkResult(work, fetched, label, retracted)
        last_fetch = replace(
            fetched,
            outcome=FetchOutcome.IDENTIFIER_MISMATCH,
            message=f"{label} returned the record of a different DOI",
        )
    return ProviderWorkResult(None, last_fetch, last_provider)


def _candidate_identity(candidate: CrossrefCandidate) -> str:
    """Return a stable deduplication identifier for ``candidate``."""
    return (candidate.doi or candidate.locator or "").casefold()


def _search_provider_spec(provider: str, title: str):
    """Return ``(label, url, parser)`` for a title-search provider, or ``None``."""
    if provider == "crossref":
        return "Crossref", search_url(title), parse_search_reply
    if provider == "dblp":
        return "DBLP", dblp_search_url(title), parse_dblp_search_reply
    if provider == "openalex":
        return "OpenAlex", openalex_search_url(title), parse_openalex_search_reply
    return None


async def search_providers_by_title(
    client: OnlineClient, title: str
) -> tuple[list[GroundedCandidate], Fetch]:
    """Query configured search providers (crossref, dblp, openalex) and rank candidates."""
    local_norm = normalized_text(title)
    ranked: list[GroundedCandidate] = []
    seen_ids: set[str] = set()
    last_fetch = Fetch(FetchOutcome.INPUT_UNAVAILABLE, "")
    first_good_fetch: Fetch | None = None
    for provider in client.options.online_providers:
        spec = _search_provider_spec(provider, title)
        if spec is None:
            continue
        label, url, parser = spec
        fetched = await client.fetch(url, want_body=True)
        last_fetch = fetched
        if fetched.outcome != FetchOutcome.AVAILABLE or fetched.response is None:
            continue
        try:
            candidates = parser(fetched.response.body)
        except CrossrefReplyError as error:
            last_fetch = replace(fetched, outcome=error.outcome, message=error.reason)
            continue
        if first_good_fetch is None:
            first_good_fetch = fetched
        for item in candidates:
            ident = _candidate_identity(item)
            if not item.titles or not ident or ident in seen_ids:
                continue
            seen_ids.add(ident)
            sim = round(
                difflib.SequenceMatcher(None, local_norm, normalized_text(item.titles[0])).ratio(),
                3,
            )
            ranked.append(GroundedCandidate(item, sim, label))
    ranked.sort(key=lambda entry: (-entry.similarity, _candidate_identity(entry.candidate)))
    return ranked, (first_good_fetch if first_good_fetch is not None else last_fetch)


def _authors_overlap(local_fams: set[str], remote_authors: list[str] | None) -> bool | None:
    """Return True if family names overlap, False if disjoint, or None when uncorroborated."""
    if not local_fams or not remote_authors:
        return None
    remote_fams = {a.casefold() for a in remote_authors if a}
    if not remote_fams:
        return None
    return bool(local_fams & remote_fams)


async def check_citation_grounding(client: OnlineClient, reference: BibReferenceInput) -> Finding:
    """Verify a DOI-less entry against configured bibliographic search providers (``NET008``)."""
    rule = "online.citation_grounding"
    title = reference.values.get("title")
    if not title or not title.strip():
        return input_unavailable(
            rule, reference, "A literal title is required for DOI-less citation grounding."
        )
    ranked, fetched = await search_providers_by_title(client, title)
    if not ranked and fetched.outcome != FetchOutcome.AVAILABLE:
        return lookup_unavailable(rule, reference, fetched)
    close = [entry for entry in ranked if entry.similarity >= _GROUNDING_THRESHOLD]
    if not close:
        top_sim = ranked[0].similarity if ranked else 0.0
        return reference_finding(
            rule,
            reference,
            f"Entry {reference.key!r}: no close bibliographic match found across "
            f"{', '.join(client.options.online_providers)} (best title similarity {top_sim:.0%}).",
            status="failed",
            severity="warning",
            evidence=EvidenceKind.HEURISTIC,
            providers=list(client.options.online_providers),
            best_similarity=top_sim,
        )
    raw_author = reference.values.get("author")
    parsed_authors = parse_author_list(raw_author) if raw_author else None
    local_fams = (
        {f.last.casefold() for f in parsed_authors.names if f.last}
        if parsed_authors is not None
        else set()
    )
    # Check ALL close candidates so a title tie does not fail merely because candidates[0] differed.
    author_matched = [
        entry for entry in close if _authors_overlap(local_fams, entry.candidate.authors) is True
    ]
    if author_matched:
        chosen = author_matched[0]
        cand = chosen.candidate
        ident = cand.doi or cand.locator or ""
        return reference_finding(
            rule,
            reference,
            f"Entry {reference.key!r}: grounded in {chosen.provider} ({ident}, "
            f"title match {chosen.similarity:.0%}).",
            status="passed",
            severity="info",
            evidence=EvidenceKind.HEURISTIC,
            provider=chosen.provider,
            candidate_doi=cand.doi or None,
            candidate_locator=cand.locator,
            title_similarity=chosen.similarity,
        )
    explicitly_mismatched = [
        entry for entry in close if _authors_overlap(local_fams, entry.candidate.authors) is False
    ]
    best = close[0]
    cand = best.candidate
    if len(explicitly_mismatched) == len(close):
        return reference_finding(
            rule,
            reference,
            f"Entry {reference.key!r}: {best.provider} matched title {quoted(cand.titles)} "
            f"({best.similarity:.0%}) but authors do not overlap.",
            status="failed",
            severity="warning",
            evidence=EvidenceKind.HEURISTIC,
            provider=best.provider,
            candidate_doi=cand.doi or None,
            candidate_locator=cand.locator,
            title_similarity=best.similarity,
        )
    ident = cand.doi or cand.locator or ""
    return reference_finding(
        rule,
        reference,
        f"Entry {reference.key!r}: grounded in {best.provider} ({ident}, "
        f"title match {best.similarity:.0%}).",
        status="passed",
        severity="info",
        evidence=EvidenceKind.HEURISTIC,
        provider=best.provider,
        candidate_doi=cand.doi or None,
        candidate_locator=cand.locator,
        title_similarity=best.similarity,
    )
