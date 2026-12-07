"""Opt-in LanguageTool Plus / server prose check (``NET010`` / ``online.languagetool``).

Sends extracted body prose to ``https://api.languagetoolplus.com/v2/check`` (or an
explicitly configured ``online_checks.languagetool_server_url``) using LanguageTool's
``data`` annotated-text format so inline math and LaTeX markup do not trigger false
grammar errors. Credentials are read strictly from environment variables
(``FLEDGE_LANGUAGETOOL_USERNAME`` and ``FLEDGE_LANGUAGETOOL_API_KEY``), never stored in
configuration files and never written to logs, findings or reports.
"""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from ...core.errors import PreparationError
from ...core.file_safety import read_project_wordlists
from ...core.findings import EvidenceKind, Finding
from ...core.languagetool_schema import (
    DEFAULT_MAX_CHUNK_UTF16,
    AnnotatedChunk,
    LanguageToolMatch,
    PlainProseChunk,
    Utf16IndexMap,
    chunk_annotated_segments,
    chunk_plain_prose,
    parse_languagetool_json,
)
from ...core.limits import MAX_FINDINGS_PER_RULE
from ...core.options.online_options import FetchOutcome, NetworkFailure, OnlineOptions
from ...core.options.prose_check_options import ProseCheckOptions
from ...tex.expanded_document import ExpandedDocument
from ...tex.prose_projection import extract_prose_projection
from .findings import fetch_details, fetch_summary, outcome_suggestion
from .http_session import Fetch, OnlineClient
from .public_url import parse_languagetool_url, redact_url

RULE_NAME = "online.languagetool"
LANGUAGETOOL_PLUS_URL = "https://api.languagetoolplus.com/v2/check"
ENV_USERNAME = "FLEDGE_LANGUAGETOOL_USERNAME"
ENV_API_KEY = "FLEDGE_LANGUAGETOOL_API_KEY"


@dataclass(frozen=True, slots=True)
class _Credentials:
    """Optional LanguageTool credentials read from the process environment."""

    username: str | None = None
    api_key: str | None = None


def _resolve_credentials(
    canonical_endpoint: str,
    *,
    env: Mapping[str, str],
) -> tuple[_Credentials | None, Finding | None]:
    """Read Plus env credentials exclusively for the canonical LanguageTool Plus endpoint.

    Ambient ``FLEDGE_LANGUAGETOOL_USERNAME`` and ``FLEDGE_LANGUAGETOOL_API_KEY`` are never
    attached to custom HTTPS or loopback servers so credentials cannot leak across targets.
    """
    if canonical_endpoint != LANGUAGETOOL_PLUS_URL:
        return _Credentials(), None
    username = (env.get(ENV_USERNAME) or "").strip()
    api_key = (env.get(ENV_API_KEY) or "").strip()
    if bool(username) != bool(api_key):
        return None, Finding(
            RULE_NAME,
            "LanguageTool credentials are incomplete: both "
            f"{ENV_USERNAME} and {ENV_API_KEY} must be set together.",
            severity="warning",
            status="inconclusive",
            suggestion=(
                f"Export both {ENV_USERNAME} and {ENV_API_KEY}, or unset both when "
                "using an unauthenticated local server."
            ),
            details={
                "outcome": "credentials_incomplete",
                "endpoint": redact_url(canonical_endpoint),
            },
        )
    if not (username and api_key):
        return None, Finding(
            RULE_NAME,
            f"LanguageTool Plus requires {ENV_USERNAME} and {ENV_API_KEY} in the environment.",
            severity="warning",
            status="inconclusive",
            suggestion=(
                f"Set {ENV_USERNAME} and {ENV_API_KEY} before rerunning with --online, "
                "or set online_checks.languagetool_server_url to a local server."
            ),
            details={"outcome": "credentials_missing", "endpoint": redact_url(canonical_endpoint)},
        )
    return _Credentials(username=username, api_key=api_key), None


def _base_form_fields(
    options: OnlineOptions,
    prose_options: ProseCheckOptions,
    credentials: _Credentials,
) -> list[tuple[str, str]]:
    """Build the common LanguageTool ``/v2/check`` POST form fields."""
    fields: list[tuple[str, str]] = [
        ("language", prose_options.language),
        ("level", prose_options.languagetool_level.lower()),
        ("inputLogging", "no"),
    ]
    if credentials.username and credentials.api_key:
        fields.append(("username", credentials.username))
        fields.append(("apiKey", credentials.api_key))
    if prose_options.languagetool_mother_tongue:
        fields.append(("motherTongue", prose_options.languagetool_mother_tongue))
    if prose_options.languagetool_disabled_rules:
        fields.append(("disabledRules", ",".join(prose_options.languagetool_disabled_rules)))
    if prose_options.languagetool_enabled_rules:
        fields.append(("enabledRules", ",".join(prose_options.languagetool_enabled_rules)))
    if prose_options.languagetool_disabled_categories:
        fields.append(
            ("disabledCategories", ",".join(prose_options.languagetool_disabled_categories))
        )
    if prose_options.languagetool_enabled_categories:
        fields.append(
            ("enabledCategories", ",".join(prose_options.languagetool_enabled_categories))
        )
    if prose_options.languagetool_enabled_only:
        fields.append(("enabledOnly", "true"))
    if options.languagetool_dicts:
        fields.append(("dicts", ",".join(options.languagetool_dicts)))
    return fields


def _fetch_failure_finding(fetched: Fetch, chunk_index: int, total_chunks: int) -> Finding:
    """Convert an unsuccessful LanguageTool POST into an actionable inconclusive finding."""
    status = fetched.response.status if fetched.response else None
    details: dict[str, object] = {
        **fetch_details(fetched),
        "chunk": chunk_index + 1,
        "total_chunks": total_chunks,
    }
    if status == 413:
        details["outcome"] = "payload_too_large"
        return Finding(
            RULE_NAME,
            f"LanguageTool rejected chunk {chunk_index + 1}/{total_chunks} as too large "
            "(HTTP 413).",
            severity="warning",
            status="inconclusive",
            incomplete=True,
            suggestion="Split very large paragraphs or check your LanguageTool server text limit.",
            details=details,
        )
    if status in {401, 403}:
        return Finding(
            RULE_NAME,
            f"{fetch_summary('LanguageTool request', fetched)} (HTTP {status}); "
            "remaining chunks were not sent.",
            severity="warning",
            status="inconclusive",
            incomplete=True,
            suggestion=(
                f"Verify {ENV_USERNAME} and {ENV_API_KEY} and check your LanguageTool Plus "
                "account quota."
            ),
            details=details,
        )
    return Finding(
        RULE_NAME,
        f"{fetch_summary('LanguageTool request', fetched)}; remaining chunks were not sent.",
        severity="warning",
        status="inconclusive",
        incomplete=True,
        suggestion=outcome_suggestion(fetched),
        details=details,
    )


def _match_is_accepted_spelling(
    match: LanguageToolMatch,
    chunk_text: str,
    py_start: int,
    py_end: int,
    accept_words: frozenset[str],
) -> bool:
    """Return whether a spelling match targets an explicitly accepted term."""
    if not accept_words:
        return False
    if match.issue_type != "misspelling" and match.category_id != "TYPOS":
        return False
    token = chunk_text[py_start:py_end]
    return token in accept_words


def _match_finding(
    document: ExpandedDocument,
    match: LanguageToolMatch,
    offset: int,
) -> Finding:
    """Convert one :class:`LanguageToolMatch` into a non-blocking warning finding."""
    clamped = min(max(offset, 0), max(0, len(document.text) - 1))
    location = document.location(clamped)
    headline = match.short_message or match.message
    message = f"LanguageTool ({match.rule_id}): {headline}"
    if match.replacements:
        suggestion = "Replace with: " + ", ".join(repr(r) for r in match.replacements[:3])
    else:
        suggestion = match.message
    return Finding(
        RULE_NAME,
        message,
        severity="warning",
        status="failed",
        path=location.path,
        line=location.line,
        evidence_kind=EvidenceKind.HEURISTIC,
        suggestion=suggestion,
        details={
            "rule_id": match.rule_id,
            "category": match.category_id,
            "issue_type": match.issue_type,
            "replacements": list(match.replacements[:3]),
            "is_premium": match.is_premium,
        },
    )


def _build_chunks(
    document: ExpandedDocument,
    *,
    use_annotated_text: bool,
) -> list[AnnotatedChunk] | list[PlainProseChunk]:
    """Extract and chunk body prose in either annotated-text or plain-prose mode."""
    projection = extract_prose_projection(document)
    if use_annotated_text:
        return chunk_annotated_segments(
            projection.segments,
            base_offset=projection.body_start,
            max_utf16_units=DEFAULT_MAX_CHUNK_UTF16,
        )
    return chunk_plain_prose(
        projection.clean_prose[projection.body_start :],
        base_offset=projection.body_start,
        max_utf16_units=DEFAULT_MAX_CHUNK_UTF16,
    )


def _chunk_payload_field(chunk: AnnotatedChunk | PlainProseChunk) -> tuple[str, str]:
    """Return the ``("data", ...)`` or ``("text", ...)`` form field for ``chunk``."""
    if isinstance(chunk, AnnotatedChunk):
        return ("data", json.dumps({"annotation": list(chunk.annotation)}, ensure_ascii=False))
    return ("text", chunk.text)


def _chunk_text(chunk: AnnotatedChunk | PlainProseChunk) -> str:
    """Return the exact string LanguageTool counts UTF-16 match offsets against."""
    return chunk.raw_text if isinstance(chunk, AnnotatedChunk) else chunk.text


async def check_online_languagetool(
    client: OnlineClient,
    document: ExpandedDocument | None,
    *,
    root: Path | None = None,
    prose_options: ProseCheckOptions | None = None,
    env: Mapping[str, str] | None = None,
) -> list[Finding]:
    """Check body prose against LanguageTool Plus or an opt-in LanguageTool server.

    Args:
        client: Shared bounded :class:`OnlineClient`.
        document: Expanded manuscript document, or ``None`` if the source could not be read.
        root: Project root for resolving shared ``accept_wordlists`` files, if available.
        prose_options: Shared ``[prose_checks]`` language and LanguageTool rule settings.
        env: Process environment mapping (injectable for pure unit testing).

    Returns:
        Findings under ``online.languagetool`` (``NET010``).
    """
    options = client.options
    prose_opts = prose_options or ProseCheckOptions()
    endpoint = options.languagetool_server_url or LANGUAGETOOL_PLUS_URL
    try:
        target, _ = parse_languagetool_url(endpoint)
    except NetworkFailure as error:
        return [
            Finding(
                RULE_NAME,
                f"LanguageTool endpoint rejected: {error}",
                severity="warning",
                status="inconclusive",
                details={"outcome": error.outcome.value, "endpoint": redact_url(endpoint)},
            )
        ]

    credentials, cred_finding = _resolve_credentials(
        target.url, env=os.environ if env is None else env
    )
    if cred_finding is not None or credentials is None:
        return [cred_finding] if cred_finding is not None else []

    if document is None or document.parse_limit_exceeded:
        return [
            Finding(
                RULE_NAME,
                "LanguageTool check skipped: the manuscript body could not be expanded.",
                severity="warning",
                status="inconclusive",
                incomplete=True,
                details={"outcome": "input_unavailable"},
            )
        ]

    if not document.has_body_opener:
        return [
            Finding(
                RULE_NAME,
                "LanguageTool check skipped: no \\begin{document} boundary was found, so "
                "preamble declarations cannot be separated safely from body prose.",
                severity="warning",
                status="inconclusive",
                incomplete=True,
                details={"outcome": "body_boundary_unknown"},
            )
        ]

    chunks = _build_chunks(document, use_annotated_text=options.languagetool_use_annotated_text)
    if not chunks:
        if document.graph_uncertainty:
            return [
                Finding(
                    RULE_NAME,
                    "LanguageTool coverage is incomplete: "
                    + "; ".join(document.graph_uncertainty[:3]),
                    severity="warning",
                    status="inconclusive",
                    incomplete=True,
                    details={
                        "outcome": "input_coverage_incomplete",
                        "reasons": list(document.graph_uncertainty),
                    },
                )
            ]
        return [
            Finding(
                RULE_NAME,
                "No body prose found to send to LanguageTool.",
                severity="info",
                status="skipped",
                details={"outcome": "not_applicable"},
            )
        ]

    return await _run_languagetool_chunks(
        client, document, chunks, target.url, prose_opts, credentials, root=root
    )


def _map_chunk_matches(
    document: ExpandedDocument,
    chunk: AnnotatedChunk | PlainProseChunk,
    matches: tuple[LanguageToolMatch, ...],
    *,
    accept_words: frozenset[str],
    match_findings: list[Finding],
    hidden: int,
    chunk_num: int,
    total_chunks: int,
) -> tuple[int, Finding | None]:
    """Map one chunk's matches to source findings, returning ``(hidden, malformed_note)``."""
    raw_text = _chunk_text(chunk)
    index_map = Utf16IndexMap(raw_text)
    for match in matches:
        try:
            py_start = index_map.to_py_index(match.offset_utf16, strict=True)
            py_end = index_map.to_py_index(match.offset_utf16 + match.length_utf16, strict=True)
        except PreparationError as error:
            return hidden, Finding(
                RULE_NAME,
                f"LanguageTool returned an invalid match range on chunk "
                f"{chunk_num}/{total_chunks}: {error}",
                severity="warning",
                status="inconclusive",
                incomplete=True,
                details={"outcome": FetchOutcome.MALFORMED.value, "chunk": chunk_num},
            )
        if _match_is_accepted_spelling(match, raw_text, py_start, py_end, accept_words):
            continue
        if len(match_findings) >= MAX_FINDINGS_PER_RULE:
            hidden += 1
            continue
        match_findings.append(_match_finding(document, match, chunk.base_offset + py_start))
    return hidden, None


def _initial_languagetool_notes(
    document: ExpandedDocument, wordlist_warnings: list[str]
) -> list[Finding]:
    """Build upfront incomplete-coverage and wordlist notes before sending requests."""
    notes: list[Finding] = []
    if document.graph_uncertainty:
        notes.append(
            Finding(
                RULE_NAME,
                "LanguageTool coverage is incomplete: " + "; ".join(document.graph_uncertainty[:3]),
                severity="warning",
                status="inconclusive",
                incomplete=True,
                details={
                    "outcome": "input_coverage_incomplete",
                    "reasons": list(document.graph_uncertainty),
                },
            )
        )
    if wordlist_warnings:
        notes.append(
            Finding(
                RULE_NAME,
                "LanguageTool wordlist note: " + "; ".join(wordlist_warnings[:3]),
                severity="warning",
                status="inconclusive",
                details={"outcome": "wordlist_warning", "warnings": wordlist_warnings},
            )
        )
    return notes


async def _run_languagetool_chunks(
    client: OnlineClient,
    document: ExpandedDocument,
    chunks: list[AnnotatedChunk] | list[PlainProseChunk],
    endpoint: str,
    prose_opts: ProseCheckOptions,
    credentials: _Credentials,
    *,
    root: Path | None = None,
) -> list[Finding]:
    """Submit chunks sequentially to LanguageTool and assemble bounded findings."""
    base_fields = _base_form_fields(client.options, prose_opts, credentials)
    extra_words: tuple[str, ...] = ()
    wordlist_warnings: list[str] = []
    if root is not None and prose_opts.accept_wordlists:
        extra_words, wordlist_warnings = read_project_wordlists(root, prose_opts.accept_wordlists)
    accept_words = frozenset((*prose_opts.accept_words, *extra_words))
    match_findings: list[Finding] = []
    notes = _initial_languagetool_notes(document, wordlist_warnings)
    hidden = 0
    total = len(chunks)

    for idx, chunk in enumerate(chunks):
        fetched = await client.post_form(
            endpoint,
            [*base_fields, _chunk_payload_field(chunk)],
            allow_loopback=True,
        )
        if fetched.outcome != FetchOutcome.AVAILABLE or fetched.response is None:
            notes.append(_fetch_failure_finding(fetched, idx, total))
            break
        try:
            parsed = parse_languagetool_json(fetched.response.body)
        except PreparationError as error:
            notes.append(
                Finding(
                    RULE_NAME,
                    f"LanguageTool returned an unreadable reply on chunk {idx + 1}/{total}: "
                    f"{error}",
                    severity="warning",
                    status="inconclusive",
                    incomplete=True,
                    details={"outcome": FetchOutcome.MALFORMED.value, "chunk": idx + 1},
                )
            )
            break
        if parsed.incomplete_results:
            notes.append(
                Finding(
                    RULE_NAME,
                    f"LanguageTool reported incomplete results on chunk {idx + 1}/{total}"
                    + (f" ({parsed.incomplete_reason})" if parsed.incomplete_reason else "."),
                    severity="warning",
                    status="inconclusive",
                    incomplete=True,
                    details={"outcome": "incomplete_results", "chunk": idx + 1},
                )
            )
        hidden, malformed_note = _map_chunk_matches(
            document,
            chunk,
            parsed.matches,
            accept_words=accept_words,
            match_findings=match_findings,
            hidden=hidden,
            chunk_num=idx + 1,
            total_chunks=total,
        )
        if malformed_note is not None:
            notes.append(malformed_note)
            break

    if hidden:
        match_findings.append(
            Finding(
                RULE_NAME,
                f"{hidden} more LanguageTool {'issue is' if hidden == 1 else 'issues are'} "
                "not listed.",
                severity="warning",
                status="failed",
                path=document.graph.main,
                evidence_kind=EvidenceKind.HEURISTIC,
                details={"not_listed": hidden},
            )
        )
    if not match_findings and not notes:
        return [
            Finding(
                RULE_NAME,
                f"No grammar, spelling or style issues reported by LanguageTool "
                f"({total} {'chunk' if total == 1 else 'chunks'} checked).",
                severity="info",
                status="passed",
                evidence_kind=EvidenceKind.HEURISTIC,
                details={"chunks": total, "endpoint": redact_url(endpoint)},
            )
        ]
    return [*match_findings, *notes]
