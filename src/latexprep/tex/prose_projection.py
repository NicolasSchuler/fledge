r"""Shared prose projections of an expanded LaTeX document.

Both local style checks (``checks.style``) and online prose checks (``checks.online``)
need to separate body prose from preamble, mathematics, dead regions and non-prose LaTeX
commands while keeping exact character offsets into :attr:`ExpandedDocument.text`.

This module provides three aligned views built in one pass:

- :attr:`ProseProjection.prose` blanks the preamble, proven-dead conditional branches,
  mathematics and non-prose command arguments while keeping control-sequence names in place
  (exact parity with the typography/wording suggestions such as ``STY202`` and ``STY301``).
- :attr:`ProseProjection.clean_prose` additionally blanks control-sequence names,
  non-prose environments and structural braces, composes inline accents/escapes/soft
  hyphens in place, and writes same-length placeholders for inline math, citations,
  references, acronyms, units and inline code while keeping every character offset and
  newline identical.
- :attr:`ProseProjection.segments` partitions ``document.text[body_start:]`` into
  contiguous ``"text"`` and ``"markup"`` segments with ``interpret_as`` hints for
  annotated-text APIs such as LanguageTool's ``data`` parameter.
"""

from __future__ import annotations

import bisect
import re
import unicodedata
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Literal

from ..core.cancellation import cancellation_point
from .dead_regions import dead_spans_for_expanded
from .expanded_document import ExpandedDocument
from .literal_text import (
    ACCENT_MARKS,
    HEADING_DEPTHS,
    LETTER_COMMANDS,
    LIST_REFERENCE_COMMANDS,
    RANGE_REFERENCE_COMMANDS,
    REFERENCE_COMMANDS,
    TEXT_WRAPPERS,
)
from .tex_commands import (
    ALL_MATH_ENVIRONMENTS,
    DRAWING_ENVIRONMENTS,
    MULTICITE_COMMANDS,
    PRINTED_CITATION_COMMANDS,
    with_capitalized_forms,
)
from .tex_lexer import Command, Region, blank_regions
from .tex_spans import command_end, in_half_open_span, merge_spans

# Commands whose arguments are prose for StyleContext.prose, with the index of the first
# prose argument; all earlier arguments hold keys, file names or values and are blanked.
PROSE_ARGUMENTS: dict[str, int] = {
    **dict.fromkeys(TEXT_WRAPPERS, 0),
    **dict.fromkeys(HEADING_DEPTHS, 0),
    **dict.fromkeys(("caption", "footnote", "footnotetext", "thanks", "abstract"), 0),
    "href": 1,
}

# Linter/online prose-argument table: keeps \texttt as non-prose inline code ("code") and
# recognises common prose wrappers (\enquote, \textcolor, \captionof, \subcaption, \parbox).
_LINTER_PROSE_ARGUMENTS: dict[str, int] = {
    **{name: index for name, index in PROSE_ARGUMENTS.items() if name != "texttt"},
    "enquote": 0,
    "textquote": 0,
    "hl": 0,
    "uline": 0,
    "subcaption": 0,
    "captionof": 1,
    "textcolor": 1,
    "parbox": 1,
    "colorbox": 1,
    "fcolorbox": 2,
}

_FOOTNOTE_COMMANDS = frozenset({"footnote", "footnotetext", "thanks"})

# Non-prose environments skipped in clean_prose and segments (preserving inner \caption args).
_EXTRA_MATH_ENVIRONMENTS = frozenset(
    {"IEEEeqnarray", "IEEEeqnarray*", "empheq", "mathpar", "prooftree"}
)
_TABLE_ENVIRONMENTS = frozenset(
    "tabular tabular* tabularx tabulary tabu longtable longtabu "
    "supertabular xtabular array tblr longtblr talltblr".split()
)
_NON_PROSE_ENVIRONMENTS = (
    DRAWING_ENVIRONMENTS
    | _EXTRA_MATH_ENVIRONMENTS
    | _TABLE_ENVIRONMENTS
    | frozenset({"thebibliography", "algorithmicx"})
)

# Potential inline or display math delimiters; escaping is checked by backslash parity.
_MATH_DELIMITER = re.compile(r"\$\$?|\\[()[\]]")
_MATH_CLOSER = {"$$": "$$", "$": "$", "\\(": "\\)", "\\[": "\\]"}
_DISPLAY_OPENERS = frozenset({"$$", "\\["})
_TRAILING_MATH_TAIL = re.compile(
    r"(?:\s|\\(?:label|tag\*?|eqref)\s*\{[^}]*\}|\\(?:nonumber|notag|quad|qquad|[,;:!]))+$"
)
_ESCAPED_LITERALS = {"&": "&", "%": "%", "_": "_", "$": "$", "#": "#"}
_SPACE_COMMANDS = frozenset(
    {",", ";", ":", " ", "quad", "qquad", "enspace", "thinspace", "medspace", "thickspace"}
)
_ANNOTATED_ACCENT_COMMANDS = frozenset(
    {"'", "`", "^", '"', "~", "=", ".", "H", "c", "v", "u", "k", "r", "d", "b", "t"}
)
_CLEVER_REF_COMMANDS = LIST_REFERENCE_COMMANDS | RANGE_REFERENCE_COMMANDS | frozenset({"autoref"})
_EQREF_COMMANDS = frozenset({"eqref"})
_PLAIN_REF_COMMANDS = REFERENCE_COMMANDS - _CLEVER_REF_COMMANDS - _EQREF_COMMANDS
_AUTHOR_CITE_COMMANDS = with_capitalized_forms(
    {"citet", "textcite", "citeauthor", "citealt", "citealp", "textcites"}
)
_BRACKET_CITE_COMMANDS = (
    with_capitalized_forms(PRINTED_CITATION_COMMANDS | MULTICITE_COMMANDS) - _AUTHOR_CITE_COMMANDS
)
_SINGULAR_ACRO_COMMANDS = frozenset(
    "ac acs acl acf acsu aclu Ac Acl Acf Acs gls Gls GLS acrshort acrlong acrfull".split()
)
_PLURAL_ACRO_COMMANDS = frozenset("acp acsp aclp acfp Acp glspl Glspl acrshortpl acrlongpl".split())
_UNIT_SIUNITX_COMMANDS = frozenset({"si", "unit"})
_VALUE_SIUNITX_COMMANDS = frozenset({"SI", "qty", "num", "ang", "SIrange", "qtyrange", "numrange"})
_BLOCK_BREAK_COMMANDS = frozenset({"item", "par", "maketitle", "tableofcontents"})
_RIGHT_ATTACH_PUNCT = frozenset(".,;:?!)]")
_WORD_STOP_CHARS = frozenset(" \t\r\n.,;:?!()[]\"'`~")

_PLACEHOLDER_TABLE: dict[str, tuple[str, ...]] = {
    **dict.fromkeys(_AUTHOR_CITE_COMMANDS, ("Author",)),
    **dict.fromkeys(_BRACKET_CITE_COMMANDS, ("[1]",)),
    **dict.fromkeys(_CLEVER_REF_COMMANDS, ("Section 1", "Sec. 1", "1")),
    **dict.fromkeys(_EQREF_COMMANDS, ("(1)", "1")),
    **dict.fromkeys(_PLAIN_REF_COMMANDS, ("1",)),
    **dict.fromkeys(_PLURAL_ACRO_COMMANDS, ("terms", "term")),
    **dict.fromkeys(_SINGULAR_ACRO_COMMANDS, ("term",)),
    **dict.fromkeys(_UNIT_SIUNITX_COMMANDS, ("kg",)),
    **dict.fromkeys(_VALUE_SIUNITX_COMMANDS, ("5",)),
    "texttt": ("code",),
}

_INTERPRET_AS_TABLE: dict[str, str] = {
    **_ESCAPED_LITERALS,
    **dict.fromkeys(_SPACE_COMMANDS, " "),
    "\\": "\n",
    **dict.fromkeys(_PLAIN_REF_COMMANDS, "1"),
    **dict.fromkeys(_EQREF_COMMANDS, "(1)"),
    **dict.fromkeys(_CLEVER_REF_COMMANDS, "Section 1"),
    **dict.fromkeys(_AUTHOR_CITE_COMMANDS, "Author"),
    **dict.fromkeys(_BRACKET_CITE_COMMANDS, "[1]"),
    **dict.fromkeys(_PLURAL_ACRO_COMMANDS, "terms"),
    **dict.fromkeys(_SINGULAR_ACRO_COMMANDS, "term"),
    **dict.fromkeys(_UNIT_SIUNITX_COMMANDS, "kg"),
    **dict.fromkeys(_VALUE_SIUNITX_COMMANDS, "5"),
    "texttt": "code",
    **dict.fromkeys(_BLOCK_BREAK_COMMANDS | {"begin", "end"}, "\n\n"),
}


@dataclass(frozen=True, slots=True)
class ProseSegment:
    r"""One contiguous slice of body text classified as prose text or LaTeX markup.

    Attributes:
        kind: ``"text"`` for prose checked directly, or ``"markup"`` for LaTeX syntax.
        raw: Exact slice of ``ExpandedDocument.text`` covered by this segment.
        interpret_as: Plain-text substitute for ``"markup"`` segments (for example
            ``"X"`` for inline mathematics or ``"\n\n"`` for display equations).
    """

    kind: Literal["text", "markup"]
    raw: str
    interpret_as: str = ""


@dataclass(frozen=True, slots=True)
class ProseProjection:
    """Aligned prose projections of one :class:`ExpandedDocument`.

    Attributes:
        prose: Body text with preamble, dead regions, math and non-prose arguments blanked
            (command names preserved for LaTeX-aware style rules).
        clean_prose: Same length and newlines as ``prose``, with LaTeX command tokens,
            non-prose environments and structural braces blanked, inline escapes/accents
            composed in place, and synthetic placeholders written for math/citations/refs.
        display_dollars: Offsets where ``$$`` opens display mathematics in the body.
        body_start: Starting character offset of the document body in ``document.text``.
        segments: Contiguous partition of ``document.text[body_start:]`` whose ``raw``
            fields concatenate back to ``document.text[body_start:]`` verbatim.
        placeholder_spans: Sorted ``(start, end)`` spans in ``clean_prose`` that hold
            synthetic placeholders (used to filter hits wholly inside synthetic text).
        composed_word_spans: Sorted ``(clean_start, clean_end, source_start)`` entries for
            left-padded composed words so hit offsets map back to their original source column.
    """

    prose: str
    clean_prose: str
    display_dollars: list[int]
    body_start: int
    segments: tuple[ProseSegment, ...]
    placeholder_spans: tuple[tuple[int, int], ...] = ()
    composed_word_spans: tuple[tuple[int, int, int], ...] = ()

    def to_source_offset(self, offset: int) -> int:
        """Map a ``clean_prose`` offset back to the originating ``document.text`` offset."""
        if not self.composed_word_spans:
            return offset
        idx = bisect.bisect_right(self.composed_word_spans, offset, key=lambda span: span[0]) - 1
        if idx >= 0:
            clean_start, clean_end, source_start = self.composed_word_spans[idx]
            if clean_start <= offset < clean_end:
                return source_start + (offset - clean_start)
        return offset


def math_environment_spans(commands: Iterable[Command], size: int) -> list[tuple[int, int]]:
    r"""Find the math environments, from ``\begin`` to the end of the matching ``\end``.

    Args:
        commands: The commands of the text, in order.
        size: The length of the text, where an environment left open ends.

    Returns:
        The spans; an environment left open runs to the end of the text.
    """
    return _environment_spans(commands, ALL_MATH_ENVIRONMENTS, size)


def _environment_spans(
    commands: Iterable[Command], names: frozenset[str], size: int
) -> list[tuple[int, int]]:
    r"""Find outermost matching ``\begin{name}...\end{name}`` spans for ``names``."""
    spans: list[tuple[int, int]] = []
    current: tuple[str, int] | None = None
    depth = 0
    for command in commands:
        name = command.arguments[0].value.strip() if command.arguments else ""
        if current is None:
            if command.name == "begin" and name in names:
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


def _caption_prose_holes(commands: Sequence[Command]) -> list[tuple[int, int]]:
    r"""Return merged ``(start, end)`` prose spans for ``\caption`` and ``\captionof``."""
    holes: list[tuple[int, int]] = []
    for command in commands:
        arg_idx = 0 if command.name == "caption" else (1 if command.name == "captionof" else -1)
        if arg_idx >= 0 and len(command.arguments) > arg_idx:
            arg = command.arguments[arg_idx]
            if arg.end > arg.start:
                holes.append((arg.start, arg.end))
    return merge_spans(holes)


def _subtract_holes(
    env_spans: Sequence[tuple[int, int]], holes: Sequence[tuple[int, int]]
) -> list[tuple[int, int]]:
    """Split ``env_spans`` around sorted disjoint ``holes``."""
    result: list[tuple[int, int]] = []
    for start, end in env_spans:
        cursor = start
        for hole_start, hole_end in holes:
            if hole_end <= start or hole_start >= end:
                continue
            if hole_start > cursor:
                result.append((cursor, hole_start))
            cursor = max(cursor, min(hole_end, end))
        if cursor < end:
            result.append((cursor, end))
    return result


def _non_prose_skip_spans(commands: Sequence[Command], size: int) -> list[tuple[int, int]]:
    r"""Return non-prose environment spans split around inner ``\caption`` prose arguments."""
    env_spans = _environment_spans(commands, _NON_PROSE_ENVIRONMENTS, size)
    if not env_spans:
        return []
    holes = _caption_prose_holes(commands)
    return _subtract_holes(env_spans, holes) if holes else env_spans


def _preceding_backslashes(text: str, pos: int) -> int:
    """Count consecutive backslashes immediately before ``pos`` in ``text``."""
    count = 0
    idx = pos - 1
    while idx >= 0 and text[idx] == "\\":
        count += 1
        idx -= 1
    return count


def _unescaped_math_tokens(text: str) -> Iterable[tuple[str, int, int]]:
    """Yield ``(token, start, end)`` for every unescaped math delimiter in ``text``."""
    for match in _MATH_DELIMITER.finditer(text):
        start = match.start()
        if _preceding_backslashes(text, start) % 2 == 0:
            yield match.group(), start, match.end()


def _math_spans(
    text: str,
) -> tuple[list[tuple[int, int]], list[tuple[int, int]], list[tuple[int, int]], list[int]]:
    r"""Find inline and display mathematics delimited by dollars, ``\(`` or ``\[``.

    Uses exact preceding-backslash parity so ``\\$x$`` (a TeX line break followed by
    inline math) opens math while ``\$`` and ``\\(`` stay literal.

    Returns:
        ``(all_spans, inline_spans, display_spans, display_dollar_offsets)``.
    """
    all_spans: list[tuple[int, int]] = []
    inline_spans: list[tuple[int, int]] = []
    display_spans: list[tuple[int, int]] = []
    displays: list[int] = []
    opener: tuple[str, int] | None = None

    def _record(token: str, start: int, end: int) -> None:
        span = (start, end)
        all_spans.append(span)
        if token in _DISPLAY_OPENERS:
            display_spans.append(span)
        else:
            inline_spans.append(span)

    for token, start, end in _unescaped_math_tokens(text):
        if opener is None:
            if token in _MATH_CLOSER:
                opener = (token, start)
                if token == "$$":
                    displays.append(start)
            continue
        if token == _MATH_CLOSER[opener[0]]:
            _record(opener[0], opener[1], end)
            opener = None
        elif opener[0] == "$" and token == "$$":
            # "$a$$b$": the first dollar closes the inline formula, the second opens one.
            _record("$", opener[1], start + 1)
            opener = ("$", start + 1)
    if opener is not None:
        _record(opener[0], opener[1], len(text))
    return all_spans, inline_spans, display_spans, displays


def _display_math_trailing_punct(raw: str) -> str:
    """Return trailing sentence punctuation inside a display-math block, or ``""``."""
    is_delimited = len(raw) >= 4 and (
        (raw.startswith("$$") and raw.endswith("$$"))
        or (raw.startswith("\\[") and raw.endswith("\\]"))
    )
    if is_delimited:
        inner = raw[2:-2]
    else:
        begin_end = raw.find("}")
        end_pos = raw.rfind("\\end")
        if begin_end == -1 or end_pos <= begin_end:
            return ""
        inner = raw[begin_end + 1 : end_pos]
    trimmed = _TRAILING_MATH_TAIL.sub("", inner.rstrip()).rstrip()
    if trimmed and trimmed[-1] in ".,;?!":
        return trimmed[-1]
    return ""


def _argument_spans(command: Command, prose_table: dict[str, int]) -> list[tuple[int, int]]:
    """Return the spans of a command's options and of its arguments that hold no prose."""
    first_prose = prose_table.get(command.name, len(command.arguments))
    blanked = (*command.options, *command.arguments[:first_prose])
    return [(argument.start, argument.end) for argument in blanked]


def _regions(spans: Iterable[tuple[int, int]], size: int) -> list[Region]:
    """Turn ``(start, end)`` spans into regions for :func:`blank_regions`, clipped to ``size``."""
    return [Region(start, min(end, size), "literal") for start, end in spans if start < size]


def _command_token_end(command: Command, text: str) -> int:
    """Return the offset just after ``command``'s control sequence and optional ``*``."""
    end = command.name_end
    if end < len(text) and text[end] == "*":
        end += 1
    return end


def _placeholder_candidates(command: Command) -> tuple[str, ...]:
    """Return ordered same-length placeholder candidates for a non-prose command."""
    return _PLACEHOLDER_TABLE.get(command.name, ())


def _write_placeholder(
    buf: list[str],
    start: int,
    end: int,
    candidates: Sequence[str],
    placeholder_spans: list[tuple[int, int]],
) -> None:
    """Write the first fitting placeholder inside ``buf[start:end]`` without touching newlines."""
    if start >= end or not candidates:
        return
    size = len(buf)
    left_attach = start > 0 and buf[start - 1] in "([{" and (end >= size or buf[end] in " \t\r\n")
    # Split [start, end) into contiguous non-newline sub-spans.
    runs: list[tuple[int, int]] = []
    run_start = start
    for idx in range(start, end):
        if buf[idx] == "\n":
            if idx > run_start:
                runs.append((run_start, idx))
            run_start = idx + 1
    if end > run_start:
        runs.append((run_start, end))
    if not runs:
        return
    ordered_runs = runs if left_attach else list(reversed(runs))
    for token in candidates:
        tlen = len(token)
        for seg_start, seg_end in ordered_runs:
            if seg_end - seg_start < tlen:
                continue
            pos = seg_start if left_attach else seg_end - tlen
            buf[pos : pos + tlen] = list(token)
            placeholder_spans.append((start, end))
            return


def _inline_compose_edit(command: Command, text: str) -> tuple[int, int, str] | None:
    """Return ``(start, end, replacement)`` for an inline escape, soft hyphen, accent or letter."""
    size = len(text)
    name = command.name
    if name in _ESCAPED_LITERALS:
        return (command.start, _command_token_end(command, text), _ESCAPED_LITERALS[name])
    if name == "-":
        return (command.start, _command_token_end(command, text), "")
    if name in LETTER_COMMANDS:
        start = command.start
        end = _command_token_end(command, text)
        if end + 1 < size and text[end : end + 2] == "{}":
            end += 2
        elif start > 0 and end < size and text[start - 1] == "{" and text[end] == "}":
            start -= 1
            end += 1
        return (start, end, LETTER_COMMANDS[name])
    if name in ACCENT_MARKS:
        return _accent_compose_edit(command, text, ACCENT_MARKS[name])
    return None


def _accent_compose_edit(
    command: Command, text: str, combining_mark: str
) -> tuple[int, int, str] | None:
    """Resolve one LaTeX accent command (braced or unbraced) into an NFC Unicode string."""
    size = len(text)
    start = command.start
    if command.arguments:
        arg = command.arguments[0]
        raw_base = arg.value.strip()
        base = raw_base[1:] if raw_base in {"\\i", "\\j"} else raw_base
        if len(base) != 1 or not base.isalpha():
            return None
        end = min(size, arg.end + 1)
    else:
        end = command.name_end
        if end >= size or not text[end].isalpha():
            return None
        base = text[end]
        end += 1
    if start > 0 and end < size and text[start - 1] == "{" and text[end] == "}":
        start -= 1
        end += 1
    composed = unicodedata.normalize("NFC", base + combining_mark)
    return (start, end, composed) if len(composed) <= end - start else None


def _collect_inline_edits(
    source_text: str,
    commands: Sequence[Command],
) -> tuple[list[tuple[int, int, str]], set[int]]:
    """Collect inline compose edits and their handled ``command.start`` offsets."""
    handled: set[int] = set()
    edits: list[tuple[int, int, str]] = []
    for command in commands:
        edit = _inline_compose_edit(command, source_text)
        if edit is not None:
            edits.append(edit)
            handled.add(command.start)
    edits.sort()
    return edits, handled


def _apply_inline_compositions(
    buf: list[str],
    edits: Sequence[tuple[int, int, str]],
) -> tuple[tuple[int, int, int], ...]:
    """Compose escapes, soft hyphens, accents and letters in place inside visible word runs."""
    if not edits:
        return ()
    size = len(buf)
    groups: list[tuple[int, int, list[tuple[int, int, str]]]] = []
    for start, end, repl in edits:
        w_start = start
        while w_start > 0 and buf[w_start - 1] not in _WORD_STOP_CHARS:
            w_start -= 1
        w_end = end
        while w_end < size and buf[w_end] not in _WORD_STOP_CHARS:
            w_end += 1
        if groups and w_start <= groups[-1][1]:
            prev_s, prev_e, prev_edits = groups[-1]
            merged_edits = [*prev_edits, (start, end, repl)]
            groups[-1] = (min(prev_s, w_start), max(prev_e, w_end), merged_edits)
        else:
            groups.append((w_start, w_end, [(start, end, repl)]))
    shifted: list[tuple[int, int, int]] = []
    for w_start, w_end, word_edits in groups:
        entry = _rewrite_composed_word(buf, w_start, w_end, word_edits)
        if entry is not None:
            shifted.append(entry)
    return tuple(shifted)


def _rewrite_composed_word(
    buf: list[str],
    w_start: int,
    w_end: int,
    word_edits: Sequence[tuple[int, int, str]],
) -> tuple[int, int, int] | None:
    """Rewrite one single-line word in ``buf[w_start:w_end]`` keeping exact character length."""
    orig_len = w_end - w_start
    if "\n" in buf[w_start:w_end]:
        return None
    parts: list[str] = []
    cursor = w_start
    for start, end, repl in word_edits:
        if start < cursor:
            continue
        parts.append("".join(buf[cursor:start]))
        parts.append(repl)
        cursor = end
    parts.append("".join(buf[cursor:w_end]))
    rebuilt = "".join(parts)
    if len(rebuilt) > orig_len:
        return None
    pad = orig_len - len(rebuilt)
    size = len(buf)
    pad_left = (
        pad > 0
        and w_end < size
        and buf[w_end] in _RIGHT_ATTACH_PUNCT
        and (w_start == 0 or buf[w_start - 1] in " \t\n")
    )
    padded = (" " * pad + rebuilt) if pad_left else (rebuilt + " " * pad)
    buf[w_start:w_end] = list(padded)
    return (w_start + pad, w_end, w_start) if pad_left else None


def _collect_clean_command_actions(
    source_text: str,
    body: Sequence[Command],
    handled: set[int],
) -> tuple[list[tuple[int, int]], list[tuple[int, int]], list[tuple[int, int, tuple[str, ...]]]]:
    """Collect blank spans, footnote paren positions and placeholder jobs for ``body``."""
    size = len(source_text)
    spans: list[tuple[int, int]] = []
    footnote_parens: list[tuple[int, int]] = []
    placeholder_jobs: list[tuple[int, int, tuple[str, ...]]] = []
    for command in body:
        cancellation_point()
        if command.start in handled:
            continue
        token_end = _command_token_end(command, source_text)
        spans.append((command.start, token_end))
        spans.extend(
            (max(0, option.start - 1), min(size, option.end + 1)) for option in command.options
        )
        _collect_clean_argument_spans(command, size, spans, footnote_parens)
        candidates = _placeholder_candidates(command)
        if candidates:
            full_end = min(size, max(token_end, command_end(command)))
            placeholder_jobs.append((command.start, full_end, candidates))
    return spans, footnote_parens, placeholder_jobs


def _collect_clean_argument_spans(
    command: Command,
    size: int,
    spans: list[tuple[int, int]],
    footnote_parens: list[tuple[int, int]],
) -> None:
    """Record brace/argument blank spans and footnote delimiter positions for one command."""
    first_prose = _LINTER_PROSE_ARGUMENTS.get(command.name, len(command.arguments))
    for index, arg in enumerate(command.arguments):
        if index < first_prose:
            spans.append((max(0, arg.start - 1), min(size, arg.end + 1)))
        elif command.name in _FOOTNOTE_COMMANDS:
            footnote_parens.append((arg.start - 1, arg.end))
        else:
            if arg.start > 0:
                spans.append((arg.start - 1, arg.start))
            if arg.end < size:
                spans.append((arg.end, arg.end + 1))


def _apply_blanking_and_footnotes(
    buf: list[str],
    spans: Sequence[tuple[int, int]],
    footnote_parens: Sequence[tuple[int, int]],
) -> None:
    """Blank command spans and braces/ties in ``buf`` and mark footnote bounds with parens."""
    size = len(buf)
    for start, end in merge_spans(spans):
        for idx in range(max(0, start), min(size, end)):
            if buf[idx] != "\n":
                buf[idx] = " "
    for idx, ch in enumerate(buf):
        if ch in "{}~":
            buf[idx] = " "
    for open_pos, close_pos in footnote_parens:
        if 0 <= open_pos < size and buf[open_pos] != "\n":
            buf[open_pos] = "("
        if 0 <= close_pos < size and buf[close_pos] != "\n":
            buf[close_pos] = ")"


def _clean_prose(
    linter_prose: str,
    source_text: str,
    body: Sequence[Command],
    inline_math: Sequence[tuple[int, int]],
    display_math: Sequence[tuple[int, int]],
) -> tuple[str, tuple[tuple[int, int], ...], tuple[tuple[int, int, int], ...]]:
    """Build ``clean_prose`` with in-place placeholders, footnote parens and composed words."""
    buf = list(linter_prose)
    edits, handled = _collect_inline_edits(source_text, body)
    spans, footnote_parens, placeholder_jobs = _collect_clean_command_actions(
        source_text, body, handled
    )
    _apply_blanking_and_footnotes(buf, spans, footnote_parens)
    composed_word_spans = _apply_inline_compositions(buf, edits)

    placeholder_spans: list[tuple[int, int]] = []
    for start, end, candidates in placeholder_jobs:
        _write_placeholder(buf, start, end, candidates, placeholder_spans)
    for start, end in inline_math:
        _write_placeholder(buf, start, end, ("X",), placeholder_spans)
    for start, end in display_math:
        if "\n" not in source_text[start:end]:
            punct = _display_math_trailing_punct(source_text[start:end])
            _write_placeholder(buf, start, end, (f"X{punct}", "X"), placeholder_spans)

    placeholder_spans.sort()
    return "".join(buf), tuple(placeholder_spans), composed_word_spans


def _command_interpret_as(command: Command) -> str:
    """Return the annotated-text ``interpretAs`` replacement for a non-prose command."""
    return _INTERPRET_AS_TABLE.get(command.name, "")


def _collect_markup_spans(
    text: str,
    body: Sequence[Command],
    dead_spans: Sequence[tuple[int, int]],
    non_prose_skips: Sequence[tuple[int, int]],
    math_env: Sequence[tuple[int, int]],
    inline_math: Sequence[tuple[int, int]],
    display_math: Sequence[tuple[int, int]],
    body_start: int,
) -> list[tuple[int, int, str]]:
    """Collect ``(start, end, interpret_as)`` markup spans within ``text[body_start:]``."""
    size = len(text)
    items: list[tuple[int, int, str]] = []
    for start, end in dead_spans:
        items.append((max(start, body_start), min(end, size), ""))
    for start, end in non_prose_skips:
        items.append((max(start, body_start), min(end, size), "\n\n"))
    for start, end in (*math_env, *display_math):
        clipped_s, clipped_e = max(start, body_start), min(end, size)
        punct = _display_math_trailing_punct(text[clipped_s:clipped_e])
        hint = f" X{punct}\n\n" if punct else "\n\n"
        items.append((clipped_s, clipped_e, hint))
    for start, end in inline_math:
        items.append((max(start, body_start), min(end, size), "X"))
    for command in body:
        cancellation_point()
        token_end = _command_token_end(command, text)
        if command.name in _LINTER_PROSE_ARGUMENTS:
            _collect_prose_command_markup(command, token_end, size, items)
        elif command.name in _ANNOTATED_ACCENT_COMMANDS and command.arguments:
            items.append((command.start, token_end, ""))
            arg = command.arguments[0]
            if arg.start > 0:
                items.append((arg.start - 1, arg.start, ""))
            if arg.end < size:
                items.append((arg.end, arg.end + 1, ""))
        else:
            full_end = max(token_end, command_end(command))
            items.append((command.start, min(full_end, size), _command_interpret_as(command)))
    return items


def _collect_prose_command_markup(
    command: Command,
    token_end: int,
    size: int,
    items: list[tuple[int, int, str]],
) -> None:
    """Emit markup spans for a prose-wrapping command while leaving inner prose as text."""
    is_heading = command.name in HEADING_DEPTHS
    is_footnote = command.name in _FOOTNOTE_COMMANDS
    prefix_hint = "\n\n" if is_heading else (" (" if is_footnote else "")
    suffix_hint = "\n\n" if is_heading else (")" if is_footnote else "")
    first_prose = _LINTER_PROSE_ARGUMENTS[command.name]
    prefix_end = token_end
    for option in command.options:
        prefix_end = max(prefix_end, min(size, option.end + 1))
    for arg in command.arguments[:first_prose]:
        prefix_end = max(prefix_end, min(size, arg.end + 1))
    items.append((command.start, prefix_end, prefix_hint))
    for arg in command.arguments[first_prose:]:
        if arg.start > 0:
            items.append((arg.start - 1, arg.start, ""))
        if arg.end < size:
            items.append((arg.end, arg.end + 1, suffix_hint))


def _resolve_non_overlapping(
    spans: list[tuple[int, int, str]], body_start: int, size: int
) -> list[tuple[int, int, str]]:
    """Sort and flatten markup spans so no two overlap (outer spans take priority)."""
    ordered = sorted(
        ((max(s, body_start), min(e, size), hint) for s, e, hint in spans if e > s),
        key=lambda item: (item[0], -(item[1] - item[0])),
    )
    resolved: list[tuple[int, int, str]] = []
    for start, end, hint in ordered:
        if not resolved:
            resolved.append((start, end, hint))
            continue
        prev_start, prev_end, prev_hint = resolved[-1]
        if start >= prev_end:
            resolved.append((start, end, hint))
        elif end > prev_end:
            resolved[-1] = (prev_start, end, _combine_hints(prev_hint, hint))
    return resolved


def _combine_hints(left: str, right: str) -> str:
    """Combine adjacent markup ``interpret_as`` hints without duplicating paragraph breaks."""
    if not left:
        return right
    if not right:
        return left
    if "\n\n" in left and "\n\n" in right:
        return left.split("\n\n", 1)[0] + "\n\n" + right.rsplit("\n\n", 1)[1]
    return left + right


class _SegmentAccumulator:
    """Linear-time builder that coalesces adjacent segments of the same kind."""

    __slots__ = (
        "_after_para_parts",
        "_has_para_break",
        "_hint_parts",
        "_kind",
        "_raw_parts",
        "_segments",
    )

    def __init__(self) -> None:
        self._segments: list[ProseSegment] = []
        self._kind: Literal["text", "markup"] | None = None
        self._raw_parts: list[str] = []
        self._hint_parts: list[str] = []
        self._after_para_parts: list[str] = []
        self._has_para_break = False

    def add(self, kind: Literal["text", "markup"], raw: str, interpret_as: str = "") -> None:
        """Append one fragment, flushing only when ``kind`` changes."""
        if not raw:
            return
        if self._kind is not None and self._kind != kind:
            self._flush()
        self._kind = kind
        self._raw_parts.append(raw)
        if kind == "markup" and interpret_as:
            if "\n\n" in interpret_as:
                prefix, _, suffix = interpret_as.partition("\n\n")
                if prefix and not self._has_para_break:
                    self._hint_parts.append(prefix)
                self._has_para_break = True
                if suffix:
                    self._after_para_parts.append(suffix)
            elif self._has_para_break:
                self._after_para_parts.append(interpret_as)
            else:
                self._hint_parts.append(interpret_as)

    def _flush(self) -> None:
        if self._kind is None or not self._raw_parts:
            return
        raw = "".join(self._raw_parts)
        if self._kind == "text":
            self._segments.append(ProseSegment("text", raw))
        else:
            hint = (
                "".join(self._hint_parts) + "\n\n" + "".join(self._after_para_parts)
                if self._has_para_break
                else "".join(self._hint_parts)
            )
            self._segments.append(ProseSegment("markup", raw, hint))
        self._kind = None
        self._raw_parts = []
        self._hint_parts = []
        self._after_para_parts = []
        self._has_para_break = False

    def finish(self) -> tuple[ProseSegment, ...]:
        """Flush any buffered run and return all coalesced segments."""
        self._flush()
        return tuple(self._segments)


def _emit_plain_slice(acc: _SegmentAccumulator, raw: str) -> None:
    """Append a non-markup slice, turning ties ``~`` and bare braces into markup hints."""
    cursor = 0
    for idx, ch in enumerate(raw):
        if ch in "~{}":
            if idx > cursor:
                acc.add("text", raw[cursor:idx])
            acc.add("markup", ch, " " if ch == "~" else "")
            cursor = idx + 1
    if cursor < len(raw):
        acc.add("text", raw[cursor:])


def _build_segments(
    text: str,
    body_start: int,
    markup_spans: list[tuple[int, int, str]],
) -> tuple[ProseSegment, ...]:
    """Partition ``text[body_start:]`` into coalesced ``text`` and ``markup`` segments."""
    size = len(text)
    resolved = _resolve_non_overlapping(markup_spans, body_start, size)
    acc = _SegmentAccumulator()
    cursor = body_start
    for start, end, hint in resolved:
        if start > cursor:
            _emit_plain_slice(acc, text[cursor:start])
        acc.add("markup", text[start:end], hint)
        cursor = end
    if cursor < size:
        _emit_plain_slice(acc, text[cursor:size])
    return acc.finish()


def _slice_cached_projection(
    cached: ProseProjection, *, include_clean: bool, include_segments: bool
) -> ProseProjection:
    """Project a cached full :class:`ProseProjection` down to the requested fields."""
    return ProseProjection(
        prose=cached.prose,
        clean_prose=cached.clean_prose if include_clean else "",
        display_dollars=cached.display_dollars,
        body_start=cached.body_start,
        segments=cached.segments if include_segments else (),
        placeholder_spans=cached.placeholder_spans if include_clean else (),
        composed_word_spans=cached.composed_word_spans if include_clean else (),
    )


def extract_prose_projection(
    document: ExpandedDocument,
    *,
    include_clean: bool = True,
    include_segments: bool = True,
) -> ProseProjection:
    """Build aligned ``prose``, ``clean_prose`` and annotated ``segments`` for ``document``.

    Args:
        document: The expanded document whose body is projected.
        include_clean: Whether to compute ``clean_prose`` (skip when only ``prose`` is
            needed, such as in :class:`StyleContext`).
        include_segments: Whether to compute annotated ``segments`` (skip when only plain
            or cleaned prose is needed).

    Returns:
        A :class:`ProseProjection` whose ``prose`` matches :attr:`StyleContext.prose`
        byte-for-byte, whose ``clean_prose`` prepares plain text with in-place placeholders
        for local linters, and whose ``segments`` partition ``document.text[body_start:]``
        for annotated-text APIs.
    """
    cache_key = (include_clean, include_segments)
    cached = document._projections.get(cache_key)
    if isinstance(cached, ProseProjection):
        return cached
    full = document._projections.get((True, True))
    if isinstance(full, ProseProjection):
        view = _slice_cached_projection(
            full, include_clean=include_clean, include_segments=include_segments
        )
        document._projections[cache_key] = view
        return view

    size = len(document.text)
    dead_spans = merge_spans(
        (max(s, document.body_start), min(e, size))
        for s, e in dead_spans_for_expanded(document.text, document.commands)
        if e > document.body_start
    )
    body = [
        command
        for command in document.commands
        if command.start >= document.body_start and not in_half_open_span(dead_spans, command.start)
    ]
    math_env = math_environment_spans(body, size)
    base_spans = [(0, document.body_start), *dead_spans, *math_env]

    prose_spans = [*base_spans]
    for command in body:
        cancellation_point()
        prose_spans.extend(_argument_spans(command, PROSE_ARGUMENTS))
    prose_text = blank_regions(document.text, _regions(merge_spans(prose_spans), size))
    math_all, _, _, displays = _math_spans(prose_text)
    prose = blank_regions(prose_text, _regions(math_all, len(prose_text)))

    clean = ""
    placeholder_spans: tuple[tuple[int, int], ...] = ()
    composed_word_spans: tuple[tuple[int, int, int], ...] = ()
    segments: tuple[ProseSegment, ...] = ()
    if include_clean or include_segments:
        non_prose_skips = merge_spans(_non_prose_skip_spans(body, size))
        linter_body = [
            command for command in body if not in_half_open_span(non_prose_skips, command.start)
        ]
        linter_spans = [*base_spans, *non_prose_skips]
        for command in linter_body:
            cancellation_point()
            linter_spans.extend(_argument_spans(command, _LINTER_PROSE_ARGUMENTS))
        linter_text = blank_regions(document.text, _regions(merge_spans(linter_spans), size))
        l_math_all, l_inline_math, l_display_math, _ = _math_spans(linter_text)
        linter_prose = blank_regions(linter_text, _regions(l_math_all, len(linter_text)))
        opaque_spans = merge_spans((*linter_spans, *l_math_all))
        visible_body = [
            command for command in linter_body if not in_half_open_span(opaque_spans, command.start)
        ]
        if include_clean:
            clean, placeholder_spans, composed_word_spans = _clean_prose(
                linter_prose, document.text, visible_body, l_inline_math, l_display_math
            )
        if include_segments:
            markup_spans = _collect_markup_spans(
                document.text,
                visible_body,
                dead_spans,
                non_prose_skips,
                math_env,
                l_inline_math,
                l_display_math,
                document.body_start,
            )
            segments = _build_segments(document.text, document.body_start, markup_spans)

    projection = ProseProjection(
        prose=prose,
        clean_prose=clean,
        display_dollars=displays,
        body_start=document.body_start,
        segments=segments,
        placeholder_spans=placeholder_spans,
        composed_word_spans=composed_word_spans,
    )
    document._projections[cache_key] = projection
    return projection
