r"""Aux numbering, zero-argument macro and BibTeX author extraction for prose twins.

Private helper for ``tex.twin_segments``: reads optional sibling ``.aux`` files (including
bounded ``\@input`` children) to recover real rendered section/figure/table/citation numbers,
collects safe zero-argument literal macros from manuscript ``.tex`` sources (skipping ``.cls``
and ``.sty`` package files), and formats BibTeX first-author labels for textual citations.
"""

from __future__ import annotations

import posixpath
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

from ..core.errors import PreparationError
from ..core.file_safety import read_regular_file
from ..core.limits import MIB
from ..core.path_safety import is_relative_posix_path
from ..core.twin_model import sha256_bytes
from .analysed_source import AnalysedSource
from .bibliography_files import (
    BibliographyBudget,
    read_declared_bibliographies,
)
from .bibtex_names import parse_author_list
from .bibtex_syntax import Entry, field_literal
from .expanded_document import package_code_sources
from .literal_text import HEADING_DEPTHS
from .source_loading import MAX_SOURCE_BYTES
from .tex_spans import macro_definitions

_MAX_AUX_DEPTH = 16
_MAX_AUX_FILES = 64
_MAX_AUX_TOTAL_BYTES = 16 * MIB

_RESERVED_MACRO_NAMES = frozenset(HEADING_DEPTHS) | frozenset(
    "title author date thanks affil IEEEauthorblockN IEEEauthorblockA maketitle "
    "tableofcontents listoffigures listoftables appendix bibliographystyle bibliography "
    "printbibliography addbibresource newpage clearpage cleardoublepage pagebreak "
    "nopagebreak par vspace smallskip medskip bigskip centering raggedright raggedleft "
    "hrule hline toprule midrule bottomrule includegraphics setlength setcounter "
    "addtocounter renewcommand newcommand providecommand DeclareRobustCommand "
    "phantomsection thispagestyle pagestyle noindent indent emph textbf textit texttt "
    "textrm textsf textsc textsl underline cite citet citep textcite parencite ref "
    "eqref cref Cref autoref pageref caption captionof subcaption footnote footnotetext "
    "url href begin end item".split()
)

_SAFE_MACRO_BODY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 .,:;/+\-_()']{0,79}$")
_AUX_INPUT_RE = re.compile(r"\\@input\{([^}]+)\}")

_FAMILY_FROM_ANCHOR = (
    ("section", "Section"),
    ("subsection", "Section"),
    ("subsubsection", "Section"),
    ("chapter", "Chapter"),
    ("appendix", "Appendix"),
    ("figure", "Figure"),
    ("subfigure", "Figure"),
    ("table", "Table"),
    ("subtable", "Table"),
    ("equation", "Equation"),
    ("ams", "Equation"),
    ("algorithm", "Algorithm"),
    ("alg", "Algorithm"),
    ("lstlisting", "Listing"),
    ("listing", "Listing"),
)

_FAMILY_FROM_PREFIX = (
    ("sec:", "Section"),
    ("subsec:", "Section"),
    ("ch:", "Chapter"),
    ("chap:", "Chapter"),
    ("app:", "Appendix"),
    ("fig:", "Figure"),
    ("sfig:", "Figure"),
    ("tab:", "Table"),
    ("tbl:", "Table"),
    ("eq:", "Equation"),
    ("eqn:", "Equation"),
    ("alg:", "Algorithm"),
    ("lst:", "Listing"),
    ("thm:", "Theorem"),
    ("lem:", "Lemma"),
    ("def:", "Definition"),
)


@dataclass(frozen=True, slots=True)
class AuxMetadata:
    """Resolved label numbers, label counter families and citation labels from ``.aux``."""

    labels: dict[str, str]
    label_families: dict[str, str]
    bibcites: dict[str, str]
    aux_used: str | None = None
    aux_sha256: str | None = None
    label_pages: dict[str, str] = field(default_factory=dict)


def _read_balanced_group(text: str, start: int) -> tuple[str, int] | None:
    """Read one ``{...}`` group beginning at ``start``, returning ``(inner, after_end)``."""
    if start >= len(text) or text[start] != "{":
        return None
    depth = 0
    idx = start
    size = len(text)
    while idx < size:
        ch = text[idx]
        if ch == "\\" and idx + 1 < size:
            idx += 2
            continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return text[start + 1 : idx], idx + 1
        idx += 1
    return None


def _clean_aux_number(raw_num: str) -> str:
    r"""Strip common LaTeX boxing wrappers such as ``\mbox {II-A}`` from an aux number."""
    cleaned = raw_num.strip()
    for prefix in ("\\mbox ", "\\mbox", "\\hbox ", "\\hbox", "\\protect "):
        if cleaned.startswith(prefix):
            rest = cleaned[len(prefix) :].strip()
            if rest.startswith("{") and rest.endswith("}"):
                cleaned = rest[1:-1].strip()
    return cleaned.strip("{} ")


def _infer_family(key: str, anchor: str) -> str | None:
    """Infer a human-readable counter family from a hyperref anchor or label key prefix."""
    lower_anchor = anchor.strip().lower()
    for prefix, family in _FAMILY_FROM_ANCHOR:
        if lower_anchor.startswith(prefix):
            return family
    lower_key = key.strip().lower()
    for prefix, family in _FAMILY_FROM_PREFIX:
        if lower_key.startswith(prefix):
            return family
    return None


def _parse_newlabel_fields(inner: str) -> list[str]:
    """Read up to five braced fields from the body of a ``.aux`` ``newlabel`` payload."""
    fields: list[str] = []
    pos = 0
    while pos < len(inner) and len(fields) < 5:
        while pos < len(inner) and inner[pos].isspace():
            pos += 1
        grp = _read_balanced_group(inner, pos)
        if grp is None:
            break
        fields.append(grp[0])
        pos = grp[1]
    return fields


def _parse_bibcite_label(raw_payload: str) -> str:
    r"""Extract a printable citation label from plain or natbib ``\bibcite`` payloads."""
    stripped = raw_payload.strip()
    if stripped.startswith("{"):
        sub = _parse_newlabel_fields(stripped)
        if len(sub) == 1 and sub[0].lstrip().startswith("{"):
            sub = _parse_newlabel_fields(sub[0])
        if sub:
            primary = _clean_aux_number(sub[0])
            if primary:
                return primary
            if len(sub) >= 3:
                author = _clean_aux_number(sub[2])
                year = _clean_aux_number(sub[1])
                return f"{author} {year}".strip()
    return _clean_aux_number(stripped)


def _parse_aux_newlabels(
    text: str,
    labels: dict[str, str],
    families: dict[str, str],
    label_pages: dict[str, str],
) -> None:
    r"""Extract ``\newlabel`` counter numbers, pages and families from ``.aux`` text."""
    for match in re.finditer(r"\\newlabel\{([^}]+)\}", text):
        key = match.group(1).strip()
        outer = _read_balanced_group(text, match.end())
        if outer is None:
            continue
        fields = _parse_newlabel_fields(outer[0])
        if not fields:
            continue
        num = _clean_aux_number(fields[0])
        if num and key not in labels:
            labels[key] = num
        if len(fields) >= 2 and (page := _clean_aux_number(fields[1])):
            label_pages.setdefault(key, page)
        anchor = fields[3] if len(fields) >= 4 else ""
        if (family := _infer_family(key, anchor)) and key not in families:
            families[key] = family


def _parse_aux_text(
    text: str,
    labels: dict[str, str],
    families: dict[str, str],
    bibcites: dict[str, str],
    label_pages: dict[str, str],
) -> None:
    r"""Extract ``\newlabel`` and ``\bibcite`` entries from one ``.aux`` file's text."""
    _parse_aux_newlabels(text, labels, families, label_pages)
    for match in re.finditer(r"\\bibcite\{([^}]+)\}", text):
        key = match.group(1).strip()
        grp = _read_balanced_group(text, match.end())
        if grp is None:
            continue
        label = _parse_bibcite_label(grp[0])
        if label and key not in bibcites:
            bibcites[key] = label


def _resolve_aux_target(
    root: Path, main_file: str, aux_path: Path | None
) -> tuple[Path, str, bool] | None:
    """Resolve the primary ``.aux`` file path, display label and whether it is project-internal."""
    root_resolved = root.resolve()
    if aux_path is not None:
        if aux_path.is_symlink():
            raise PreparationError(f"Refused symlinked .aux file: {aux_path}")
        if not aux_path.is_file():
            raise PreparationError(f"Requested .aux file does not exist: {aux_path}")
        try:
            label = aux_path.resolve().relative_to(root_resolved).as_posix()
            return aux_path, label, True
        except ValueError:
            return aux_path, aux_path.name, False
    candidate = root_resolved / Path(main_file).with_suffix(".aux")
    if candidate.is_file() and not candidate.is_symlink():
        return candidate, candidate.relative_to(root_resolved).as_posix(), True
    return None


def _enqueue_aux_inputs(
    text: str,
    depth: int,
    root_resolved: Path,
    visited: set[str],
    total_bytes: list[int],
    queue: list[tuple[str, int]],
) -> None:
    r"""Follow bounded ``\@input`` directives strictly inside ``root_resolved``."""
    if depth >= _MAX_AUX_DEPTH:
        return
    for match in _AUX_INPUT_RE.finditer(text):
        if len(visited) >= _MAX_AUX_FILES or total_bytes[0] >= _MAX_AUX_TOTAL_BYTES:
            break
        sub_name = match.group(1).strip()
        if not is_relative_posix_path(sub_name, normalized=False, characters="no_controls"):
            continue
        norm_name = posixpath.normpath(sub_name)
        if not is_relative_posix_path(norm_name, normalized=True, characters="no_controls"):
            continue
        if norm_name in visited:
            continue
        visited.add(norm_name)
        remaining = _MAX_AUX_TOTAL_BYTES - total_bytes[0]
        if remaining <= 0:
            break
        try:
            sub_bytes = read_regular_file(
                root_resolved / norm_name,
                min(MAX_SOURCE_BYTES, remaining),
                root=root_resolved,
            )
        except OSError:
            continue
        total_bytes[0] += len(sub_bytes)
        queue.append((sub_bytes.decode("utf-8", errors="replace"), depth + 1))


def read_aux_metadata(
    root: Path,
    main_file: str,
    *,
    aux_path: Path | None = None,
    use_aux: bool = True,
) -> AuxMetadata:
    """Read label and citation numbers from a sibling or explicit ``.aux`` file."""
    labels: dict[str, str] = {}
    families: dict[str, str] = {}
    bibcites: dict[str, str] = {}
    label_pages: dict[str, str] = {}
    if not use_aux:
        return AuxMetadata(labels, families, bibcites, label_pages=label_pages)
    resolved = _resolve_aux_target(root, main_file, aux_path)
    if resolved is None:
        return AuxMetadata(labels, families, bibcites, label_pages=label_pages)

    primary_path, primary_label, is_internal = resolved
    root_resolved = root.resolve()
    read_root = root_resolved if is_internal else None
    try:
        primary_bytes = read_regular_file(
            root_resolved / primary_label if is_internal else primary_path,
            MAX_SOURCE_BYTES,
            root=read_root,
        )
    except OSError as error:
        if aux_path is not None:
            raise PreparationError(f"Could not read .aux file {aux_path}: {error}") from error
        return AuxMetadata(labels, families, bibcites, label_pages=label_pages)

    primary_sha = sha256_bytes(primary_bytes)
    visited: set[str] = {primary_label}
    total_bytes = [len(primary_bytes)]
    queue: list[tuple[str, int]] = [(primary_bytes.decode("utf-8", errors="replace"), 0)]
    while queue:
        text, depth = queue.pop(0)
        _parse_aux_text(text, labels, families, bibcites, label_pages)
        _enqueue_aux_inputs(text, depth, root_resolved, visited, total_bytes, queue)

    return AuxMetadata(
        labels=labels,
        label_families=families,
        bibcites=bibcites,
        aux_used=primary_label,
        aux_sha256=primary_sha,
        label_pages=label_pages,
    )


def _ordered_manuscript_sources(analysis: AnalysedSource) -> list[str]:
    """Return non-package manuscript source names in document expansion order."""
    graph = analysis.graph
    expanded = analysis.expanded
    selected = expanded.selected if expanded is not None else set(graph.visited)
    pkg_files = package_code_sources(graph, selected)
    allowed = selected - pkg_files
    ordered: list[str] = []
    seen: set[str] = set()
    if expanded is not None:
        for seg in expanded.segments:
            if seg.path in allowed and seg.path not in seen:
                seen.add(seg.path)
                ordered.append(seg.path)
    ordered.extend(sorted(allowed - seen))
    return ordered


def extract_zero_arg_macros(
    analysis: AnalysedSource,
    configured: Sequence[tuple[str, str]] = (),
) -> dict[str, str]:
    """Collect safe zero-argument literal text macros from manuscript sources plus config."""
    macros: dict[str, str] = {}
    seen_defs: set[str] = set()
    ambiguous: set[str] = set()
    graph = analysis.graph
    for name in _ordered_manuscript_sources(analysis):
        source = graph.sources.get(name)
        if source is None:
            continue
        for defn in macro_definitions(source.masked, source.commands):
            if defn.name.startswith("begin{") or "@" in defn.name:
                continue
            if defn.name in _RESERVED_MACRO_NAMES:
                continue
            body = source.text[defn.start : defn.end].strip()
            safe = defn.parameters == 0 and _SAFE_MACRO_BODY_RE.fullmatch(body) is not None
            if defn.name in seen_defs:
                if not safe or macros.get(defn.name) != body:
                    ambiguous.add(defn.name)
                    macros.pop(defn.name, None)
                continue
            seen_defs.add(defn.name)
            if safe and defn.name not in ambiguous:
                macros[defn.name] = body
    for key, value in configured:
        macros[key.lstrip("\\")] = value
    return macros


def _format_entry_author(entry: Entry) -> str | None:
    """Format a BibTeX entry's author list as ``Last``, ``A and B`` or ``A et al.``."""
    author_fields = entry.fields_named("author") or entry.fields_named("editor")
    if not author_fields:
        return None
    raw_value = field_literal(author_fields[0])
    if not raw_value:
        return None
    parsed = parse_author_list(raw_value)
    if parsed is None or not parsed.names:
        return None
    if len(parsed.names) == 1 and not parsed.truncated:
        return parsed.names[0].full
    if len(parsed.names) == 2 and not parsed.truncated:
        return f"{parsed.names[0].full} and {parsed.names[1].full}"
    return f"{parsed.names[0].full} et al."


def extract_citation_authors(analysis: AnalysedSource) -> dict[str, str]:
    r"""Build a ``bib_key -> formatted author`` lookup for textual citations like ``\citet``."""
    authors: dict[str, str] = {}
    bib_names = sorted(
        name for name in analysis.graph.dependencies if name.lower().endswith(".bib")
    )
    if not bib_names:
        return authors
    loaded = read_declared_bibliographies(
        analysis.root,
        bib_names,
        BibliographyBudget(max_files=32, max_records=20_000),
        shared=analysis.bib_files,
    )
    for document in loaded.documents:
        for record in document.records:
            if isinstance(record, Entry):
                formatted = _format_entry_author(record)
                if formatted:
                    authors[record.key] = formatted
    return authors
