r"""What an online check may send: bibliography entries and source links, bounded.

This module owns the choice of inputs for the online checks. Entries come from the
bibliography resources that the selected literal source graph declares (or, without a
document root, every local .bib file), and links from configured addresses and the
literal ``\url``, ``\nolinkurl`` and ``\href`` commands of the same graph. Only the
bounded literal values a lookup needs are kept, never a whole file. Whatever could not
be inspected is returned as a gap, so that a check can say its coverage is incomplete
instead of looking complete. It makes no request.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import NamedTuple

from ...core.cancellation import cancellation_point
from ...core.limits import MIB
from ...core.options.online_options import OnlineOptions
from ...tex.analysed_source import AnalysedSource, reuse_or_analyse
from ...tex.bibliography_files import (
    BibliographyBudget,
    discover_bibliographies,
    read_declared_bibliographies,
)
from ...tex.bibtex_syntax import (
    DOI_PATTERN,
    BibDocument,
    Entry,
    ParsedBibFiles,
    field_literal,
    read_doi,
)
from ...tex.citation_graph import require_directory, resource_declarations
from ...tex.expanded_document import reachable_sources
from ...tex.source_graph import SourceGraph
from ...tex.tex_lexer import (
    Command,
    ParseLimitExceeded,
    blank_regions,
    comment_starts,
    scan_commands,
    source_regions,
)

MAX_BIB_BYTES = 2 * MIB
MAX_INPUT_BYTES = 16 * MIB
MAX_REFERENCES = 2000
# Longest literal value of one field that is read for a lookup.
_MAX_VALUE_CHARACTERS = 8192
_LINK_COMMANDS = frozenset({"url", "nolinkurl", "href"})
# \url and \nolinkurl arguments are literal text to the lexer; here they are what is sought.
_URL_LITERAL = re.compile(r"\\(?:url|nolinkurl)\b")


@dataclass(frozen=True, slots=True)
class BibReferenceInput:
    """One bibliography entry or link as far as an online check may use it.

    Attributes:
        key: The entry's citation key, or a label for a link.
        path: The file the entry or link was read from, or ``None`` for a configured link.
        line: The line of the entry or link, or ``None``.
        kind: The entry type, or ``url`` for a link.
        values: The literal field values without braces (``None`` where a field is repeated, a
            macro or markup).
        doi: The entry's DOI when it is unique and well formed, else ``None``.
        author_text: The author list as written, braces included, because they mark names
            that stay whole.
    """

    key: str
    path: str | None
    line: int | None
    kind: str
    values: dict[str, str | None]
    doi: str | None = None
    author_text: str | None = None


class OnlineInputs(NamedTuple):
    """The entries and links to check, and the reasons why some inputs were not read.

    Attributes:
        references: The bibliography entries to check.
        links: The configured and literal source links to check.
        gaps: The sorted, distinct reasons why some inputs were not read.
    """

    references: list[BibReferenceInput]
    links: list[BibReferenceInput]
    gaps: list[str]


def _bibliography_names(root: Path, inspection: SourceGraph, gaps: list[str]) -> list[str]:
    """Name the selected graph's declared resources, or every .bib file without a document root.

    Args:
        root: The project root.
        inspection: The selected source graph.
        gaps: Receives the reasons why some resources could not be resolved.

    Returns:
        The bibliography files to read, or an empty list when a document root declares
        no resolvable resource.
    """
    resources, resource_reasons = (
        resource_declarations(inspection, reachable_sources(inspection))
        if inspection.main
        else (set(), [])
    )
    if resources:
        gaps.extend(resource_reasons)
        return sorted(resources)
    if not inspection.roots:
        # A bibliography-only directory states its own scope: every local file.
        return discover_bibliographies(root)
    gaps.append(
        "The selected source graph declares no resolvable bibliography resource; "
        "no entry was requested"
    )
    return []


def entry_reference(document: BibDocument, entry: Entry) -> BibReferenceInput:
    """Extract the bounded literal values a lookup may share; a repeated field becomes unknown.

    Args:
        document: The bibliography file that holds the entry.
        entry: The entry to read.

    Returns:
        The entry as a reference; its DOI is kept only when it is unique and matches
        ``DOI_PATTERN``.
    """
    values: dict[str, str | None] = {}
    doi = None
    author_text = None
    for item in entry.fields:
        if item.name in values:
            values[item.name] = None
            if item.name == "doi":
                doi = None
            if item.name == "author":
                author_text = None
            continue
        value = field_literal(item, max_chars=_MAX_VALUE_CHARACTERS)
        values[item.name] = None if value is None else value.replace("{", "").replace("}", "")
        if item.name == "author":
            author_text = value
        if item.name == "doi":
            doi = read_doi(item).identifier
            if doi is not None and DOI_PATTERN.fullmatch(doi) is None:
                doi = None
    return BibReferenceInput(
        entry.key,
        document.path,
        document.line(entry.start),
        entry.entry_type,
        values,
        doi,
        author_text,
    )


def _bibliography_references(
    root: Path, names: list[str], gaps: list[str], shared: ParsedBibFiles
) -> list[BibReferenceInput]:
    """Read the entries of the named bibliography files, up to ``MAX_REFERENCES``.

    Args:
        root: The project root.
        names: The bibliography files to read.
        gaps: Receives the read problems, files with incomplete syntax and an exceeded
            entry bound.
        shared: The files of ``root`` that other checks have parsed already.

    Returns:
        The entries of the valid files, in file and source order.
    """
    budget = BibliographyBudget(max_file_bytes=MAX_BIB_BYTES, max_total_bytes=MAX_INPUT_BYTES)
    load = read_declared_bibliographies(root, names, budget, shared=shared)
    gaps.extend(problem.message for problem in load.problems)
    references: list[BibReferenceInput] = []
    for document in load.documents:
        if not document.valid:
            gaps.append(f"{document.path}: bibliography syntax is incomplete")
            continue
        for entry in document.entries:
            cancellation_point()
            if len(references) >= MAX_REFERENCES:
                gaps.append(f"Online bibliography scan exceeded its {MAX_REFERENCES}-entry bound")
                break
            references.append(entry_reference(document, entry))
    return references


def _link_commands(text: str) -> list[Command]:
    r"""Scan the commands of ``text`` with its comments blanked and its \url arguments readable."""
    regions = source_regions(text).regions
    kept = [
        region
        for region in regions
        if region.kind == "comment" or _URL_LITERAL.match(text, region.start) is None
    ]
    return scan_commands(blank_regions(text, kept), comment_starts(regions))


def _source_links(
    graph: SourceGraph, options: OnlineOptions, gaps: list[str]
) -> list[BibReferenceInput]:
    """Collect configured and literal source URLs, up to the link bound.

    Args:
        graph: The selected source graph, including the ranges reached by its walk.
        options: The online options, which list the configured links.
        gaps: Receives the reasons why link coverage is incomplete.

    Returns:
        The configured links first, then the literal source links in file and source
        order.
    """
    links = [
        BibReferenceInput(f"configured link {index}", None, None, "url", {"url": url})
        for index, url in enumerate(options.online_replication_urls, 1)
    ]
    if graph.main is None or graph.uncertainties:
        gaps.append("Literal source-link coverage is incomplete in the selected source graph")
    gaps.extend(
        rf"{name}:{line}: tokens after \endinput on the same line may still run; "
        "that suffix was not checked for URLs"
        for name, line in graph.buffered_endinputs
    )
    ranges = (
        (name, start, end)
        for name, spans in sorted(graph.active_ranges.items())
        for start, end in spans
    )
    for name, start, end in ranges:
        cancellation_point()
        source = graph.sources[name]
        line_offset = source.line_at(start) - 1
        try:
            commands = _link_commands(source.text[start:end])
        except ParseLimitExceeded:
            gaps.append(f"{name}: URL command arguments are incomplete")
            continue
        for command in commands:
            if command.name in _LINK_COMMANDS and command.arguments:
                value = command.arguments[0].value
                if any(char in value for char in "{}\\") or command.depth:
                    gaps.append(f"{name}: an indirect or grouped URL command was not requested")
                    continue
                line = command.line + line_offset
                links.append(BibReferenceInput("source link", name, line, "url", {"url": value}))
                if len(links) >= MAX_REFERENCES:
                    gaps.append(f"Source-link scan exceeded its {MAX_REFERENCES}-link bound")
                    return links
    return links


def collect_inputs(
    root: Path,
    main: str | None,
    options: OnlineOptions,
    *,
    analysed: AnalysedSource | None = None,
) -> OnlineInputs:
    """Read the entries and links that the selected online checks would send.

    Everything that cannot be read, apart from ``root`` itself, becomes a gap.

    Args:
        root: The project root.
        main: The main file as the caller named it; ``None`` selects the single document
            root.
        options: The online options, which decide whether entries and links are read.
        analysed: The source analysis of the same root and main file, shared with other
            checks.

    Returns:
        The entries, the links and the gaps.

    Raises:
        PreparationError: ``root`` is not a directory.
    """
    require_directory(root, "Online reference input")
    gaps: list[str] = []
    # Both bibliography entries and source links are scoped by the selected graph.
    analysis = reuse_or_analyse(root, main, analysed)
    inspection = analysis.graph
    references = (
        _bibliography_references(
            root, _bibliography_names(root, inspection, gaps), gaps, analysis.bib_files
        )
        if options.reads_bibliography
        else []
    )
    links = _source_links(inspection, options, gaps) if options.online_replication_links else []
    return OnlineInputs(references, links, sorted(set(gaps)))
