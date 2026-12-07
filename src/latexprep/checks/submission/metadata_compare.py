r"""Compare extracted manuscript submission fields against a portal metadata JSON file.

Supports ``fledge submission-text --compare-metadata submission.json`` without modifying
sources, executing TeX, or accessing the network.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from ...core.errors import PreparationError
from ...core.file_safety import read_regular_file
from ...tex.dead_regions import find_dead_regions
from ...tex.expanded_document import expand_document
from ...tex.literal_text import plain_text
from ...tex.source_graph import SourceGraph
from ...tex.tex_lexer import MAX_SOURCE_BYTES
from ...tex.tex_spans import definition_spans, in_half_open_span
from .submission_text import SubmissionField

_AUTHOR_SEP = re.compile(r"\\(?:and|And|AND)\b")
_AUTHOR_NOISE = re.compile(r"\\(?:thanks|inst|affil|affiliation|orcidID|email)\s*\{[^{}]*\}")
_WS = re.compile(r"\s+")
_RECOGNIZED_FIELDS = ("title", "abstract", "keywords", "authors")


@dataclass(frozen=True, slots=True)
class MetadataMismatch:
    """One field discrepancy between manuscript TeX and a portal JSON payload."""

    field: str
    reason: str
    manuscript: str
    portal: str


def _normalize(text: str) -> str:
    """Collapse internal whitespace and strip leading/trailing whitespace."""
    return _WS.sub(" ", text).strip()


def extract_literal_authors(root: Path, main: str | None) -> list[str]:
    r"""Extract literal author names from active ``\author{...}`` declarations.

    Skips macro definitions and dead regions (``\iffalse`` / ``comment`` / trailing).
    An author expression containing unresolved TeX macros is omitted rather than silently
    compared as a truncated fragment (call :func:`extract_author_status` to detect that).
    """
    authors, _ = extract_author_status(root, main)
    return authors


def extract_author_status(root: Path, main: str | None) -> tuple[list[str], bool]:
    r"""Return ``(authors, has_unresolved)`` from active ``\author{...}`` commands."""
    graph = SourceGraph.build(root, main)
    if graph.main is None:
        return [], False
    document = expand_document(root, graph.main, graph)
    definitions = definition_spans(document.text, document.commands)
    dead_spans = [(r.start, r.end) for r in find_dead_regions(document.text)]
    authors: list[str] = []
    unresolved = False
    for command in document.commands:
        if (
            command.name != "author"
            or not command.arguments
            or in_half_open_span(definitions, command.start)
            or in_half_open_span(dead_spans, command.start)
        ):
            continue
        cleaned_arg = _AUTHOR_NOISE.sub("", command.arguments[0].value)
        for chunk in _AUTHOR_SEP.split(cleaned_arg):
            rendered, remaining = plain_text(chunk)
            if remaining:
                unresolved = True
                continue
            name = _normalize(rendered)
            if name:
                authors.append(name)
    return authors, unresolved


def load_portal_metadata(path: Path) -> dict[str, object]:
    """Read and validate a portal metadata JSON file."""
    try:
        raw = read_regular_file(path, MAX_SOURCE_BYTES).decode("utf-8")
        data = json.loads(raw)
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise PreparationError(f"Could not read portal metadata JSON {path}: {error}") from error
    if not isinstance(data, dict):
        raise PreparationError("Portal metadata JSON must be an object with field names as keys")
    return data


def _compare_authors(
    manuscript_authors: list[str], portal_raw: object, *, authors_unresolved: bool = False
) -> MetadataMismatch | None:
    """Compare extracted author names against a portal list or comma-separated string."""
    if isinstance(portal_raw, list) and all(isinstance(item, str) for item in portal_raw):
        portal_list = [_normalize(item) for item in portal_raw if _normalize(item)]
    elif isinstance(portal_raw, str):
        portal_list = [_normalize(part) for part in portal_raw.split(",") if _normalize(part)]
    else:
        return MetadataMismatch(
            "authors",
            "portal authors value must be a string or list of strings",
            ", ".join(manuscript_authors),
            repr(portal_raw),
        )
    if authors_unresolved:
        return MetadataMismatch(
            "authors",
            "manuscript authors contain unresolved macros and cannot be confirmed "
            "against portal metadata",
            ", ".join(manuscript_authors),
            ", ".join(portal_list),
        )
    ms_norm = [name.casefold() for name in manuscript_authors]
    portal_norm = [name.casefold() for name in portal_list]
    if ms_norm != portal_norm:
        return MetadataMismatch(
            "authors",
            "manuscript authors do not match portal metadata",
            ", ".join(manuscript_authors),
            ", ".join(portal_list),
        )
    return None


def _parse_portal_text_field(key: str, raw_portal: object) -> tuple[str | None, str | None]:
    """Validate one portal text/keyword field and return ``(text, type_error)``."""
    if isinstance(raw_portal, str):
        return _normalize(raw_portal), None
    if (
        key == "keywords"
        and isinstance(raw_portal, list)
        and all(isinstance(item, str) for item in raw_portal)
    ):
        return ", ".join(_normalize(item) for item in raw_portal if _normalize(item)), None
    expected = "a string or list of strings" if key == "keywords" else "a string"
    return None, f"portal {key} value must be {expected}"


def compare_submission_metadata(
    fields: Mapping[str, SubmissionField],
    portal: Mapping[str, object],
    *,
    manuscript_authors: list[str] | None = None,
    authors_unresolved: bool = False,
) -> list[MetadataMismatch]:
    """Compare extracted submission fields and authors against portal metadata JSON."""
    compared = [key for key in _RECOGNIZED_FIELDS if key in portal]
    if not compared:
        return [
            MetadataMismatch(
                "portal",
                "portal metadata JSON contains none of the recognized fields "
                "(title, abstract, keywords, authors)",
                "",
                ", ".join(sorted(str(k) for k in portal)),
            )
        ]
    mismatches: list[MetadataMismatch] = []
    for key in ("title", "abstract", "keywords"):
        if key not in portal:
            continue
        portal_text, type_error = _parse_portal_text_field(key, portal[key])
        field = fields.get(key)
        if type_error is not None:
            mismatches.append(
                MetadataMismatch(
                    key,
                    type_error,
                    field.draft if field is not None else "",
                    repr(portal[key]),
                )
            )
            continue
        assert portal_text is not None
        if field is None or field.status != "ready":
            status = field.status if field is not None else "missing"
            mismatches.append(
                MetadataMismatch(
                    key,
                    f"manuscript {key} is {status} and cannot be confirmed against portal metadata",
                    field.draft if field is not None else "",
                    portal_text,
                )
            )
            continue
        ms_text = _normalize(field.draft)
        if ms_text.casefold() != portal_text.casefold():
            mismatches.append(
                MetadataMismatch(
                    key,
                    f"manuscript {key} differs from portal metadata",
                    ms_text,
                    portal_text,
                )
            )
    if "authors" in portal:
        mismatch = _compare_authors(
            manuscript_authors or [], portal["authors"], authors_unresolved=authors_unresolved
        )
        if mismatch is not None:
            mismatches.append(mismatch)
    return mismatches
