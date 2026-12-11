r"""Multi-file unmasked prose block segmentation and .aux numbering extraction over expanded TeX.

Uses ``ExpandedDocument.segments`` only for source-order splicing across ``\input`` and
``\include`` boundaries, always slicing raw bytes from unmasked ``ParsedSource.text`` so
``\url{...}`` arguments and inline ``%`` comments stay intact. Reads sibling ``.aux`` files
for real section/figure/table/citation numbers when present and falls back to document order.
"""

from __future__ import annotations

import re
from bisect import bisect_right
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

from ..core.cancellation import cancellation_point
from ..core.errors import PreparationError
from ..core.twin_model import TwinBlockKind, TwinExportOptions, TwinSkippedSummary
from ._twin_metadata import (
    AuxMetadata,
    extract_citation_authors,
    extract_zero_arg_macros,
    read_aux_metadata,
)
from .analysed_source import AnalysedSource
from .dead_regions import dead_spans_for_expanded
from .expanded_document import ExpandedDocument, SourceSegment
from .literal_text import HEADING_DEPTHS
from .prose_projection import math_environment_spans
from .source_loading import ParsedSource
from .tex_commands import DRAWING_ENVIRONMENTS
from .tex_lexer import Command
from .tex_spans import command_end, definition_spans, in_half_open_span, merge_spans

__all__ = [
    "AuxMetadata",
    "DocumentSegmentation",
    "RawTwinBlock",
    "extract_citation_authors",
    "extract_zero_arg_macros",
    "read_aux_metadata",
    "segment_document",
]

_FLOAT_ENVIRONMENTS: dict[str, str] = {
    "figure": "Figure",
    "figure*": "Figure",
    "wrapfigure": "Figure",
    "subfigure": "Figure",
    "table": "Table",
    "table*": "Table",
    "wraptable": "Table",
    "subtable": "Table",
    "algorithm": "Algorithm",
    "algorithm*": "Algorithm",
    "listing": "Listing",
    "listing*": "Listing",
}

_LIST_ENVIRONMENTS: dict[str, str] = {
    "itemize": "itemize",
    "enumerate": "enumerate",
    "description": "description",
    "itemize*": "itemize",
    "enumerate*": "enumerate",
    "description*": "description",
}

_OPAQUE_ENVIRONMENTS = DRAWING_ENVIRONMENTS | frozenset(
    "IEEEeqnarray IEEEeqnarray* empheq mathpar prooftree "
    "tabular tabular* tabularx tabulary tabu longtable longtabu supertabular "
    "xtabular array tblr longtblr talltblr thebibliography algorithmicx "
    "IEEEkeywords keywords filecontents filecontents*".split()
)

_ZERO_ARG_BARRIER_COMMANDS = frozenset(
    "maketitle tableofcontents listoffigures listoftables appendix "
    "newpage clearpage cleardoublepage pagebreak nopagebreak par "
    "smallskip medskip bigskip centering raggedright raggedleft "
    "hrule hline toprule midrule bottomrule phantomsection noindent indent".split()
)
_ONE_ARG_BARRIER_COMMANDS = frozenset(
    "title author date thanks affil IEEEauthorblockN IEEEauthorblockA "
    "bibliographystyle bibliography printbibliography addbibresource "
    "vspace includegraphics thispagestyle pagestyle".split()
)
_TWO_ARG_BARRIER_COMMANDS = frozenset("setlength setcounter addtocounter".split())
_DEF_BARRIER_COMMANDS = frozenset(
    "renewcommand newcommand providecommand DeclareRobustCommand".split()
)
_BARRIER_COMMANDS = (
    _ZERO_ARG_BARRIER_COMMANDS
    | _ONE_ARG_BARRIER_COMMANDS
    | _TWO_ARG_BARRIER_COMMANDS
    | _DEF_BARRIER_COMMANDS
)

_LEADING_LAYOUT_RE = re.compile(
    r"^(?:[ \t]*\\(?:noindent|indent|smallskip|medskip|bigskip|centering|"
    r"raggedright|raggedleft|ignorespaces|leavevmode)\b\*?[ \t]*\n?)+"
)
_DISPLAY_MATH_RE = re.compile(r"(?<!\\)(?:\\\\)*(\$\$|\\\[)")


@dataclass(frozen=True, slots=True)
class RawTwinBlock:
    """One segmented unmasked source unit ready for inline twin projection."""

    kind: TwinBlockKind
    file: str
    start_offset: int
    end_offset: int
    inner_start_offset: int
    inner_end_offset: int
    start_line: int
    end_line: int
    raw_tex: str
    syncable: bool = True
    non_syncable_reason: str | None = None
    heading_level: int | None = None
    list_kind: str | None = None
    list_depth: int = 0
    item_index: int = 0
    float_kind: str | None = None
    float_number: str | None = None
    footnote_number: int | None = None
    trailing_labels: tuple[tuple[str, int, int], ...] = ()
    synthetic_text: str | None = None


@dataclass(frozen=True, slots=True)
class DocumentSegmentation:
    """Complete unmasked segmentation and numbering context for one manuscript."""

    main_file: str
    blocks: tuple[RawTwinBlock, ...]
    skipped: TwinSkippedSummary
    aux: AuxMetadata
    fallback_labels: dict[str, str]
    fallback_label_families: dict[str, str]
    macros: dict[str, str]
    citation_authors: dict[str, str]
    footnote_numbers: dict[tuple[str, int], int] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class _ExclusionData:
    """Computed exclusion spans and skipped counts for one expanded document."""

    excluded: list[tuple[int, int]]
    hard_excluded: list[tuple[int, int]]
    all_dead: list[tuple[int, int]]
    all_conds: list[tuple[int, int]]
    dead: list[tuple[int, int]]
    conds: list[tuple[int, int]]
    math_env: list[tuple[int, int]]
    skipped: TwinSkippedSummary


def _find_unescaped_closer(text: str, closer: str, start: int) -> int:
    r"""Find ``closer`` at or after ``start`` without matching escaped ``\\]`` or ``\$``."""
    pos = start
    while True:
        idx = text.find(closer, pos)
        if idx == -1:
            return -1
        backslashes = 0
        probe = idx - 1
        while probe >= 0 and text[probe] == "\\":
            backslashes += 1
            probe -= 1
        if backslashes % 2 == 0:
            return idx
        pos = idx + 1


def _display_math_spans(
    text: str,
    base_offset: int = 0,
    skip_spans: Sequence[tuple[int, int]] = (),
) -> list[tuple[int, int]]:
    r"""Find ``$$...$$`` and ``\[...\]`` display-math spans outside ``skip_spans``."""
    spans: list[tuple[int, int]] = []
    pos = 0
    size = len(text)
    while pos < size:
        match = _DISPLAY_MATH_RE.search(text, pos)
        if match is None:
            break
        opener = match.group(1)
        start = match.start(1)
        if in_half_open_span(skip_spans, base_offset + start):
            pos = match.end()
            continue
        closer = "$$" if opener == "$$" else "\\]"
        close_idx = _find_unescaped_closer(text, closer, match.end())
        if close_idx == -1:
            spans.append((start, size))
            break
        end = close_idx + len(closer)
        spans.append((start, end))
        pos = end
    return spans


def _opaque_environment_spans(commands: Sequence[Command], size: int) -> list[tuple[int, int]]:
    """Find outermost spans of opaque non-prose environments."""
    spans: list[tuple[int, int]] = []
    current: tuple[str, int] | None = None
    depth = 0
    for command in commands:
        name = command.arguments[0].value.strip() if command.arguments else ""
        if current is None:
            if command.name == "begin" and name in _OPAQUE_ENVIRONMENTS:
                current = (name, command.start)
                depth = 1
        elif command.name == "begin" and name == current[0]:
            depth += 1
        elif command.name == "end" and name == current[0]:
            depth -= 1
            if depth == 0:
                spans.append((current[1], command_end(command)))
                current = None
    if current is not None:
        spans.append((current[1], size))
    return spans


def _source_location(
    segments: Sequence[SourceSegment], exp_start: int, exp_end: int
) -> tuple[str, int, int] | None:
    """Map an expanded span strictly contained in one ``SourceSegment`` to file offsets."""
    for seg in segments:
        if seg.start <= exp_start and exp_end <= seg.end:
            delta_s = exp_start - seg.start
            delta_e = exp_end - seg.start
            return seg.path, seg.source_start + delta_s, seg.source_start + delta_e
    return None


def _line_brace_delta(masked_line: str) -> int:
    """Return the net unescaped ``{`` minus ``}`` count in ``masked_line``."""
    delta = 0
    idx = 0
    size = len(masked_line)
    while idx < size:
        ch = masked_line[idx]
        if ch == "\\" and idx + 1 < size:
            idx += 2
            continue
        if ch == "{":
            delta += 1
        elif ch == "}":
            delta -= 1
        idx += 1
    return delta


def _split_tex_paragraphs(
    raw_text: str, masked_text: str, base_offset: int
) -> list[tuple[int, int]]:
    """Split ``raw_text`` on top-level TeX blank lines (never inside open ``{...}`` groups)."""
    spans: list[tuple[int, int]] = []
    para_start: int | None = None
    para_end = 0
    cursor = 0
    brace_depth = 0
    for line in raw_text.splitlines(keepends=True):
        line_start = cursor
        cursor += len(line)
        masked_line = masked_text[line_start:cursor]
        if not line.strip() and brace_depth <= 0:
            if para_start is not None:
                spans.append((base_offset + para_start, base_offset + para_end))
                para_start = None
            continue
        if para_start is None and line.strip():
            para_start = line_start
        if para_start is not None:
            para_end = cursor
        brace_depth = max(0, brace_depth + _line_brace_delta(masked_line))
    if para_start is not None:
        spans.append((base_offset + para_start, base_offset + para_end))
    return spans


def _trim_paragraph_span(source: ParsedSource, start: int, end: int) -> tuple[int, int] | None:
    r"""Trim outer whitespace and leading layout switches like ``\noindent`` from a span."""
    text = source.text[start:end]
    inner_start = start + (len(text) - len(text.lstrip()))
    layout_match = _LEADING_LAYOUT_RE.match(source.text[inner_start:end])
    if layout_match is not None:
        inner_start += layout_match.end()
    while inner_start < end and source.text[inner_start].isspace():
        inner_start += 1
    inner_end = end
    while inner_end > inner_start and source.text[inner_end - 1].isspace():
        inner_end -= 1
    if inner_start >= inner_end or not source.masked[inner_start:inner_end].strip():
        return None
    return inner_start, inner_end


def _arg_outer_end(source_text: str, arg_end: int) -> int:
    """Return offset just past a braced argument's closing ``}``."""
    return arg_end + 1 if arg_end < len(source_text) and source_text[arg_end] == "}" else arg_end


def _extract_detached_footnotes(
    source: ParsedSource,
    file_path: str,
    host_start: int,
    host_end: int,
    footnote_counter: list[int],
    footnote_numbers: dict[tuple[str, int], int],
    *,
    include_footnotes: bool,
) -> tuple[list[RawTwinBlock], int]:
    r"""Extract top-level ``\footnote`` bodies inside ``source[host_start:host_end]``."""
    blocks: list[RawTwinBlock] = []
    non_syncable = 0
    fn_spans: list[tuple[int, int]] = []
    for cmd in source.commands:
        if cmd.start < host_start:
            continue
        if cmd.start >= host_end:
            break
        if cmd.name not in {"footnote", "footnotetext"} or not cmd.arguments:
            continue
        arg = cmd.arguments[0]
        outer_s = cmd.start
        outer_e = _arg_outer_end(source.masked, arg.end)
        if outer_e > host_end:
            continue
        if any(s <= outer_s and outer_e <= e for s, e in fn_spans):
            non_syncable += 1
            continue
        fn_spans.append((outer_s, outer_e))
        footnote_counter[0] += 1
        fn_num = footnote_counter[0]
        footnote_numbers[(file_path, outer_s)] = fn_num
        if not include_footnotes or arg.start >= arg.end:
            continue
        blocks.append(
            RawTwinBlock(
                kind="footnote",
                file=file_path,
                start_offset=outer_s,
                end_offset=outer_e,
                inner_start_offset=arg.start,
                inner_end_offset=arg.end,
                start_line=source.line_at(arg.start),
                end_line=source.line_at(max(arg.start, arg.end - 1)),
                raw_tex=source.text[arg.start : arg.end],
                footnote_number=fn_num,
            )
        )
    return blocks, non_syncable


def _trailing_labels_after(
    commands: Sequence[Command],
    cmd_index: int,
    expanded: ExpandedDocument,
    seg_path: str,
    seg_start_exp: int,
    seg_src_start: int,
) -> tuple[tuple[tuple[str, int, int], ...], int]:
    r"""Consume ``\label{...}`` commands immediately following a heading or caption."""
    end_exp = command_end(commands[cmd_index])
    labels: list[tuple[str, int, int]] = []
    next_idx = cmd_index + 1
    while next_idx < len(commands):
        nxt = commands[next_idx]
        if nxt.name != "label" or not nxt.arguments:
            break
        if expanded.text[end_exp : nxt.start].strip():
            break
        nxt_end = command_end(nxt)
        loc = _source_location(expanded.segments, nxt.start, nxt_end)
        if loc is None or loc[0] != seg_path:
            break
        rel_s = nxt.start - seg_start_exp + seg_src_start
        rel_e = nxt_end - seg_start_exp + seg_src_start
        labels.append((expanded.graph.sources[seg_path].text[rel_s:rel_e], rel_s, rel_e))
        end_exp = nxt_end
        next_idx += 1
    return tuple(labels), end_exp


def _collect_title_block(
    expanded: ExpandedDocument,
    dead_spans: Sequence[tuple[int, int]],
    cond_spans: Sequence[tuple[int, int]],
    def_spans: Sequence[tuple[int, int]],
) -> RawTwinBlock | None:
    r"""Locate the document's top-level ``\title{...}`` command if present."""
    for cmd in expanded.commands:
        if cmd.name != "title" or not cmd.arguments:
            continue
        if (
            in_half_open_span(dead_spans, cmd.start)
            or in_half_open_span(cond_spans, cmd.start)
            or in_half_open_span(def_spans, cmd.start)
        ):
            continue
        arg = cmd.arguments[0]
        cmd_outer_end = _arg_outer_end(expanded.text, arg.end)
        loc = _source_location(expanded.segments, cmd.start, cmd_outer_end)
        inner_loc = _source_location(expanded.segments, arg.start, arg.end)
        if loc is None or inner_loc is None or loc[0] != inner_loc[0]:
            return None
        source = expanded.graph.sources[loc[0]]
        return RawTwinBlock(
            kind="title",
            file=loc[0],
            start_offset=loc[1],
            end_offset=loc[2],
            inner_start_offset=inner_loc[1],
            inner_end_offset=inner_loc[2],
            start_line=source.line_at(inner_loc[1]),
            end_line=source.line_at(max(inner_loc[1], inner_loc[2] - 1)),
            raw_tex=source.text[inner_loc[1] : inner_loc[2]],
            heading_level=1,
        )
    return None


@dataclass(slots=True)
class _ListFrame:
    """One active list environment frame on the segmentation stack."""

    kind: str
    count: int = 0


@dataclass(slots=True)
class _WalkState:
    """Mutable state carried while walking body commands and prose gaps."""

    expanded: ExpandedDocument
    options: TwinExportOptions
    aux: AuxMetadata
    blocks: list[RawTwinBlock]
    fallback_labels: dict[str, str]
    fallback_families: dict[str, str]
    float_stack: list[str]
    list_stack: list[_ListFrame]
    counters: dict[str, int]
    footnote_counter: list[int]
    footnote_numbers: dict[tuple[str, int], int]
    non_syncable: int = 0
    pending_list_item: tuple[str, int, int] | None = None

    def bump(self, family: str) -> str:
        """Increment and return the document-order counter for ``family``."""
        self.counters[family] = self.counters.get(family, 0) + 1
        return str(self.counters[family])

    def current_float_kind(self, cmd: Command) -> str:
        """Infer the float label (``Figure``/``Table``) for a caption command."""
        if cmd.name == "captionof" and cmd.arguments:
            raw = cmd.arguments[0].value.strip().lower()
            return _FLOAT_ENVIRONMENTS.get(raw, raw.capitalize() or "Figure")
        return self.float_stack[-1] if self.float_stack else "Figure"


def _subtract_exclusions(
    exp_start: int, exp_end: int, excluded: Sequence[tuple[int, int]]
) -> list[tuple[int, int]]:
    """Split ``[exp_start, exp_end)`` around disjoint ``excluded`` spans."""
    pieces: list[tuple[int, int]] = []
    cursor = exp_start
    for ex_s, ex_e in excluded:
        if ex_e <= exp_start or ex_s >= exp_end:
            continue
        if ex_s > cursor:
            pieces.append((cursor, ex_s))
        cursor = max(cursor, min(ex_e, exp_end))
    if cursor < exp_end:
        pieces.append((cursor, exp_end))
    return pieces


def _literal_block_spans(source: ParsedSource, start: int, end: int) -> list[tuple[int, int]]:
    r"""Find literal environments and multiline literals intersecting a raw source slice.

    The lexer blanks both the body and its delimiters, so the expanded command
    stream has no ``\begin`` or ``\end`` to search. Inline literals remain atomic slots.

    Args:
        source: The file that owns the offsets.
        start: The slice's first character.
        end: The exclusive end of the slice.

    Returns:
        The ordered source ranges that cannot be included in editable blocks.
    """
    spans = []
    first = bisect_right(source.regions, start, key=lambda region: region.end)
    for index in range(first, len(source.regions)):
        region = source.regions[index]
        if region.start >= end:
            break
        if region.is_environment(source.text) or (
            region.kind == "literal" and source.text.find("\n", region.start, region.end) >= 0
        ):
            spans.append((region.start, region.end))
    return spans


def _emit_segment_paragraphs(state: _WalkState, seg: SourceSegment, sub_s: int, sub_e: int) -> None:
    """Emit trimmed paragraphs from one segment slice ``[sub_s, sub_e)``."""
    source = state.expanded.graph.sources[seg.path]
    src_s = seg.source_start + (sub_s - seg.start)
    src_e = seg.source_start + (sub_e - seg.start)
    literals = _literal_block_spans(source, src_s, src_e)
    for start, end in _subtract_exclusions(src_s, src_e, literals):
        for para_s, para_e in _split_tex_paragraphs(
            source.text[start:end], source.masked[start:end], start
        ):
            trimmed = _trim_paragraph_span(source, para_s, para_e)
            if trimmed is not None:
                _append_prose_block(state, source, seg.path, trimmed[0], trimmed[1])


def _emit_prose_gap(
    state: _WalkState,
    exp_start: int,
    exp_end: int,
    excluded: Sequence[tuple[int, int]],
) -> None:
    """Emit paragraph and list-item blocks from ``expanded.text[exp_start:exp_end]``."""
    if exp_start >= exp_end:
        return
    for p_start, p_end in _subtract_exclusions(exp_start, exp_end, excluded):
        for seg in state.expanded.segments:
            sub_s = max(p_start, seg.start)
            sub_e = min(p_end, seg.end)
            if sub_s < sub_e:
                _emit_segment_paragraphs(state, seg, sub_s, sub_e)


def _append_footnotes_for_span(
    state: _WalkState, source: ParsedSource, file_path: str, inner_s: int, inner_e: int
) -> None:
    """Register and optionally attach detached footnotes inside ``[inner_s, inner_e)``."""
    fn_blocks, bad = _extract_detached_footnotes(
        source,
        file_path,
        inner_s,
        inner_e,
        state.footnote_counter,
        state.footnote_numbers,
        include_footnotes=state.options.include_footnotes,
    )
    state.non_syncable += bad
    state.blocks.extend(fn_blocks)


def _append_prose_block(
    state: _WalkState,
    source: ParsedSource,
    file_path: str,
    inner_s: int,
    inner_e: int,
) -> None:
    """Append one paragraph or list-item block plus any detached footnote blocks."""
    kind: TwinBlockKind = "paragraph"
    list_kind: str | None = None
    list_depth = len(state.list_stack)
    item_index = 0
    if state.pending_list_item is not None:
        list_kind, list_depth, item_index = state.pending_list_item
        kind = "list_item"
        state.pending_list_item = None
    elif state.list_stack:
        list_kind = state.list_stack[-1].kind

    state.blocks.append(
        RawTwinBlock(
            kind=kind,
            file=file_path,
            start_offset=inner_s,
            end_offset=inner_e,
            inner_start_offset=inner_s,
            inner_end_offset=inner_e,
            start_line=source.line_at(inner_s),
            end_line=source.line_at(max(inner_s, inner_e - 1)),
            raw_tex=source.text[inner_s:inner_e],
            list_kind=list_kind,
            list_depth=list_depth,
            item_index=item_index,
        )
    )
    _append_footnotes_for_span(state, source, file_path, inner_s, inner_e)


def _record_label_fallback(
    state: _WalkState, labels: Sequence[tuple[str, int, int]], number: str, family: str
) -> str:
    """Record fallback label numbers and return any overriding ``.aux`` number."""
    resolved_num = number
    for raw_lbl, _, _ in labels:
        match = re.search(r"\\label\{([^}]+)\}", raw_lbl)
        if not match:
            continue
        key = match.group(1).strip()
        state.fallback_labels.setdefault(key, number)
        state.fallback_families.setdefault(key, family)
        if key in state.aux.labels:
            resolved_num = state.aux.labels[key]
    return resolved_num


def _handle_heading_command(
    state: _WalkState,
    cmd: Command,
    cmd_index: int,
    body_cmds: Sequence[Command],
) -> int:
    """Emit a heading block and return the expanded end offset consumed."""
    if not cmd.arguments:
        return cmd.name_end
    arg = cmd.arguments[0]
    end_exp = _arg_outer_end(state.expanded.text, arg.end)
    loc = _source_location(state.expanded.segments, cmd.start, end_exp)
    inner_loc = _source_location(state.expanded.segments, arg.start, arg.end)
    if loc is None or inner_loc is None or loc[0] != inner_loc[0]:
        return end_exp
    if cmd.name in {"section", "subsection", "subsubsection", "chapter", "part"}:
        state.bump("Section")
    seg = next(s for s in state.expanded.segments if s.start <= cmd.start and end_exp <= s.end)
    trailing, end_exp = _trailing_labels_after(
        body_cmds, cmd_index, state.expanded, loc[0], seg.start, seg.source_start
    )
    _record_label_fallback(state, trailing, str(state.counters.get("Section", 1)), "Section")
    if not state.options.include_headings:
        return end_exp
    source = state.expanded.graph.sources[loc[0]]
    level = min(4, max(2, HEADING_DEPTHS.get(cmd.name, 2) + 1))
    state.blocks.append(
        RawTwinBlock(
            kind="heading",
            file=loc[0],
            start_offset=loc[1],
            end_offset=seg.source_start + (end_exp - seg.start),
            inner_start_offset=inner_loc[1],
            inner_end_offset=inner_loc[2],
            start_line=source.line_at(inner_loc[1]),
            end_line=source.line_at(max(inner_loc[1], inner_loc[2] - 1)),
            raw_tex=source.text[inner_loc[1] : inner_loc[2]],
            heading_level=level,
            trailing_labels=trailing,
        )
    )
    _append_footnotes_for_span(state, source, loc[0], inner_loc[1], inner_loc[2])
    return end_exp


def _handle_caption_command(
    state: _WalkState,
    cmd: Command,
    cmd_index: int,
    body_cmds: Sequence[Command],
) -> int:
    """Emit a caption block and return the expanded end offset consumed."""
    arg_idx = 1 if cmd.name == "captionof" else 0
    if len(cmd.arguments) <= arg_idx:
        return command_end(cmd)
    arg = cmd.arguments[arg_idx]
    end_exp = _arg_outer_end(state.expanded.text, arg.end)
    loc = _source_location(state.expanded.segments, cmd.start, end_exp)
    inner_loc = _source_location(state.expanded.segments, arg.start, arg.end)
    if loc is None or inner_loc is None or loc[0] != inner_loc[0]:
        return end_exp
    float_kind = state.current_float_kind(cmd)
    float_num = state.bump(float_kind)
    seg = next(s for s in state.expanded.segments if s.start <= cmd.start and end_exp <= s.end)
    trailing, end_exp = _trailing_labels_after(
        body_cmds, cmd_index, state.expanded, loc[0], seg.start, seg.source_start
    )
    source = state.expanded.graph.sources[loc[0]]
    inner_text = source.text[inner_loc[1] : inner_loc[2]]
    inner_lbls = tuple((m.group(0), 0, 0) for m in re.finditer(r"\\label\{([^}]+)\}", inner_text))
    float_num = _record_label_fallback(state, (*inner_lbls, *trailing), float_num, float_kind)
    if not state.options.include_captions:
        return end_exp
    state.blocks.append(
        RawTwinBlock(
            kind="caption",
            file=loc[0],
            start_offset=loc[1],
            end_offset=seg.source_start + (end_exp - seg.start),
            inner_start_offset=inner_loc[1],
            inner_end_offset=inner_loc[2],
            start_line=source.line_at(inner_loc[1]),
            end_line=source.line_at(max(inner_loc[1], inner_loc[2] - 1)),
            raw_tex=inner_text,
            float_kind=float_kind,
            float_number=float_num,
            trailing_labels=trailing,
        )
    )
    _append_footnotes_for_span(state, source, loc[0], inner_loc[1], inner_loc[2])
    return end_exp


def _handle_env_command(state: _WalkState, cmd: Command) -> None:
    r"""Update float/list/abstract stacks for ``\begin`` or ``\end``."""
    env_name = cmd.arguments[0].value.strip() if cmd.arguments else ""
    if cmd.name == "begin":
        if env_name in _FLOAT_ENVIRONMENTS:
            state.float_stack.append(_FLOAT_ENVIRONMENTS[env_name])
        elif env_name in _LIST_ENVIRONMENTS:
            state.list_stack.append(_ListFrame(_LIST_ENVIRONMENTS[env_name]))
        elif env_name == "abstract":
            loc = _source_location(state.expanded.segments, cmd.start, command_end(cmd))
            if loc is not None:
                source = state.expanded.graph.sources[loc[0]]
                state.blocks.append(
                    RawTwinBlock(
                        kind="abstract_header",
                        file=loc[0],
                        start_offset=loc[1],
                        end_offset=loc[2],
                        inner_start_offset=loc[1],
                        inner_end_offset=loc[2],
                        start_line=source.line_at(loc[1]),
                        end_line=source.line_at(loc[1]),
                        raw_tex="",
                        syncable=False,
                        non_syncable_reason="synthetic abstract heading",
                        synthetic_text="Abstract",
                    )
                )
        return
    if env_name in _FLOAT_ENVIRONMENTS and state.float_stack:
        state.float_stack.pop()
    elif env_name in _LIST_ENVIRONMENTS and state.list_stack:
        state.list_stack.pop()
        state.pending_list_item = None


def _handle_item_command(state: _WalkState, cmd: Command) -> int:
    r"""Register a pending ``\item`` block and return the expanded end offset consumed."""
    end_exp = cmd.name_end
    for opt in cmd.options:
        end_exp = max(end_exp, opt.end + 1)
    if state.options.include_lists and state.list_stack:
        top = state.list_stack[-1]
        top.count += 1
        state.pending_list_item = (top.kind, len(state.list_stack), top.count)
    return end_exp


def _collect_fallback_equation_labels(
    state: _WalkState,
    body_cmds: Sequence[Command],
    math_env: Sequence[tuple[int, int]],
) -> None:
    r"""Record document-order fallback numbers for ``\label`` inside math environments."""
    eq_num = 0
    for start, end in math_env:
        for cmd in body_cmds:
            if cmd.name == "label" and cmd.arguments and start <= cmd.start < end:
                eq_num += 1
                key = cmd.arguments[0].value.strip()
                state.fallback_labels.setdefault(key, str(eq_num))
                state.fallback_families.setdefault(key, "Equation")


def _barrier_command_end(text: str, cmd: Command) -> int:
    """Return expanded end offset of a barrier command without swallowing following prose groups."""
    if cmd.name in _ZERO_ARG_BARRIER_COMMANDS:
        end = cmd.name_end
        if end < len(text) and text[end] == "*":
            end += 1
        return end
    if cmd.name in _ONE_ARG_BARRIER_COMMANDS:
        end = cmd.name_end
        for opt in cmd.options:
            end = max(end, opt.end + 1)
        if cmd.arguments:
            end = max(end, _arg_outer_end(text, cmd.arguments[0].end))
        return end
    if cmd.name in _TWO_ARG_BARRIER_COMMANDS:
        end = cmd.name_end
        for arg in cmd.arguments[:2]:
            end = max(end, _arg_outer_end(text, arg.end))
        return end
    return command_end(cmd)


def _build_exclusions(
    expanded: ExpandedDocument,
    body_cmds: Sequence[Command],
) -> _ExclusionData:
    """Compute excluded expanded spans and skipped-region summary counts."""
    size = len(expanded.text)
    all_dead = merge_spans(dead_spans_for_expanded(expanded.text, expanded.commands))
    all_conds = merge_spans(
        (s, e) for s, e in expanded.conditionals if not in_half_open_span(all_dead, s)
    )
    dead = merge_spans(
        (max(s, expanded.body_start), min(e, size)) for s, e in all_dead if e > expanded.body_start
    )
    conds = merge_spans(
        (max(s, expanded.body_start), min(e, size)) for s, e in all_conds if e > expanded.body_start
    )
    defs = merge_spans(definition_spans(expanded.text, expanded.commands))
    hard_excluded = merge_spans((*dead, *conds, *defs))
    math_env = math_environment_spans(body_cmds, size)
    display = _display_math_spans(
        expanded.text[expanded.body_start :],
        base_offset=expanded.body_start,
        skip_spans=hard_excluded,
    )
    display_shifted = [(s + expanded.body_start, e + expanded.body_start) for s, e in display]
    opaque_envs = _opaque_environment_spans(body_cmds, size)
    excluded = merge_spans((*hard_excluded, *math_env, *display_shifted, *opaque_envs))
    skipped = TwinSkippedSummary(conditional_blocks=len(conds), dead_regions=len(dead))
    return _ExclusionData(
        excluded, hard_excluded, all_dead, all_conds, dead, conds, math_env, skipped
    )


def _validate_expandable(analysis: AnalysedSource) -> tuple[ExpandedDocument, str]:
    """Validate that ``analysis`` expanded cleanly and has only UTF-8 document files."""
    expanded = analysis.expanded
    if expanded is None:
        raise PreparationError("Could not expand the selected LaTeX manuscript.")
    if expanded.parse_limit_exceeded:
        raise PreparationError("Manuscript exceeded Fledge's bounded TeX parse limit.")
    main_file = expanded.graph.main
    if not main_file:
        raise PreparationError("No single main LaTeX file could be selected.")
    for path in sorted({seg.path for seg in expanded.segments}):
        source = expanded.graph.sources.get(path)
        if source is not None and source.foreign:
            raise PreparationError(
                f"Source file {path!r} is not valid UTF-8 and cannot be round-tripped safely."
            )
    return expanded, main_file


def _flush_if_outside_float(
    state: _WalkState, cursor: int, end_exp: int, excluded: Sequence[tuple[int, int]]
) -> None:
    """Emit prose before ``end_exp`` unless currently inside a float or disabled list."""
    if state.float_stack or (state.list_stack and not state.options.include_lists):
        return
    _emit_prose_gap(state, cursor, end_exp, excluded)


def _dispatch_body_command(
    state: _WalkState,
    cmd: Command,
    idx: int,
    body_cmds: Sequence[Command],
    cursor: int,
    excl: _ExclusionData,
) -> int:
    """Process one structural body command and return the updated expanded cursor."""
    if in_half_open_span(excl.hard_excluded, cmd.start):
        return cursor
    is_caption = cmd.name in {"caption", "captionof", "subcaption"}
    if in_half_open_span(excl.excluded, cmd.start) and not is_caption:
        return cursor
    if cmd.name in HEADING_DEPTHS:
        _emit_prose_gap(state, cursor, cmd.start, excl.excluded)
        return _handle_heading_command(state, cmd, idx, body_cmds)
    if is_caption:
        _flush_if_outside_float(state, cursor, cmd.start, excl.excluded)
        return _handle_caption_command(state, cmd, idx, body_cmds)
    if cmd.name in {"begin", "end"}:
        _flush_if_outside_float(state, cursor, cmd.start, excl.excluded)
        _handle_env_command(state, cmd)
        return max(cursor, command_end(cmd))
    if cmd.name == "item":
        _flush_if_outside_float(state, cursor, cmd.start, excl.excluded)
        return max(cursor, _handle_item_command(state, cmd))
    if cmd.name in _BARRIER_COMMANDS:
        _flush_if_outside_float(state, cursor, cmd.start, excl.excluded)
        return max(cursor, _barrier_command_end(state.expanded.text, cmd))
    return cursor


def _walk_body(state: _WalkState, body_cmds: Sequence[Command], excl: _ExclusionData) -> None:
    """Walk all body commands and trailing prose gaps in source order."""
    cursor = state.expanded.body_start
    for idx, cmd in enumerate(body_cmds):
        cancellation_point()
        if cmd.start < cursor:
            continue
        cursor = _dispatch_body_command(state, cmd, idx, body_cmds, cursor, excl)
    _flush_if_outside_float(state, cursor, len(state.expanded.text), excl.excluded)


def segment_document(
    analysis: AnalysedSource,
    options: TwinExportOptions,
    *,
    aux_path: Path | None = None,
    use_aux: bool = True,
    aux_override: AuxMetadata | None = None,
) -> DocumentSegmentation:
    """Segment an analysed multi-file LaTeX manuscript into unmasked prose blocks."""
    expanded, main_file = _validate_expandable(analysis)
    aux = (
        aux_override
        if aux_override is not None
        else read_aux_metadata(analysis.root, main_file, aux_path=aux_path, use_aux=use_aux)
    )
    macros = extract_zero_arg_macros(analysis, options.macros)
    citation_authors = extract_citation_authors(analysis)

    body_cmds = [cmd for cmd in expanded.commands if cmd.start >= expanded.body_start]
    excl = _build_exclusions(expanded, body_cmds)
    defs = merge_spans(definition_spans(expanded.text, expanded.commands))

    blocks: list[RawTwinBlock] = []
    footnote_counter = [0]
    footnote_numbers: dict[tuple[str, int], int] = {}
    state = _WalkState(
        expanded=expanded,
        options=options,
        aux=aux,
        blocks=blocks,
        fallback_labels={},
        fallback_families={},
        float_stack=[],
        list_stack=[],
        counters={},
        footnote_counter=footnote_counter,
        footnote_numbers=footnote_numbers,
    )
    if options.include_headings:
        title_block = _collect_title_block(expanded, excl.all_dead, excl.all_conds, defs)
        if title_block is not None:
            blocks.append(title_block)
            title_src = expanded.graph.sources[title_block.file]
            _append_footnotes_for_span(
                state,
                title_src,
                title_block.file,
                title_block.inner_start_offset,
                title_block.inner_end_offset,
            )

    _collect_fallback_equation_labels(state, body_cmds, excl.math_env)
    _walk_body(state, body_cmds, excl)

    skipped = TwinSkippedSummary(
        conditional_blocks=excl.skipped.conditional_blocks,
        dead_regions=excl.skipped.dead_regions,
        non_syncable_blocks=state.non_syncable,
    )
    return DocumentSegmentation(
        main_file=main_file,
        blocks=tuple(state.blocks),
        skipped=skipped,
        aux=aux,
        fallback_labels=state.fallback_labels,
        fallback_label_families=state.fallback_families,
        macros=macros,
        citation_authors=citation_authors,
        footnote_numbers=state.footnote_numbers,
    )
