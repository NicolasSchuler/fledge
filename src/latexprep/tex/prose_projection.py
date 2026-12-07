r"""Shared prose projections of an expanded LaTeX document.

Both local style checks (``checks.style``) and online prose checks (``checks.online``)
need to separate body prose from preamble, mathematics and non-prose LaTeX commands while
keeping exact character offsets into :attr:`ExpandedDocument.text`.

This module provides three aligned views built in one pass:

- :attr:`ProseProjection.prose` blanks the preamble, mathematics and non-prose command
  arguments while keeping control-sequence names in place (exact parity with the
  typography/wording suggestions such as ``STY202`` and ``STY301``).
- :attr:`ProseProjection.clean_prose` additionally blanks control-sequence names and
  structural braces (and turns ``~`` into a space) while keeping every character offset
  and newline identical, so external plain-text prose linters do not flag LaTeX macros.
- :attr:`ProseProjection.segments` partitions ``document.text[body_start:]`` into
  contiguous ``"text"`` and ``"markup"`` segments with ``interpret_as`` hints for
  annotated-text APIs such as LanguageTool's ``data`` parameter.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Literal

from ..core.cancellation import cancellation_point
from .expanded_document import ExpandedDocument
from .literal_text import HEADING_DEPTHS, TEXT_WRAPPERS
from .tex_commands import ALL_MATH_ENVIRONMENTS
from .tex_lexer import Command, Region, blank_regions
from .tex_spans import command_end, merge_spans

# Commands whose arguments are prose, with the position of the first such argument; the
# arguments of every other command hold keys, file names or values and are blanked.
PROSE_ARGUMENTS: dict[str, int] = {
    **dict.fromkeys(TEXT_WRAPPERS, 0),
    **dict.fromkeys(HEADING_DEPTHS, 0),
    **dict.fromkeys(("caption", "footnote", "footnotetext", "thanks", "abstract"), 0),
    "href": 1,
}

# Potential inline or display math delimiters; escaping is checked by backslash parity.
_MATH_DELIMITER = re.compile(r"\$\$?|\\[()[\]]")
_MATH_CLOSER = {"$$": "$$", "$": "$", "\\(": "\\)", "\\[": "\\]"}
_DISPLAY_OPENERS = frozenset({"$$", "\\["})
_ESCAPED_LITERALS = {"&": "&", "%": "%", "_": "_", "$": "$", "#": "#"}
_SPACE_COMMANDS = frozenset(
    {",", ";", ":", " ", "quad", "qquad", "enspace", "thinspace", "medspace", "thickspace"}
)
_ANNOTATED_ACCENT_COMMANDS = frozenset(
    {"'", "`", "^", '"', "~", "=", ".", "H", "c", "v", "u", "k", "r", "d", "b", "t"}
)
_REF_COMMANDS = frozenset({"ref", "pageref", "vref", "nameref"})
_EQREF_COMMANDS = frozenset({"eqref"})
_CLEVER_REF_COMMANDS = frozenset({"cref", "Cref", "autoref", "zcref"})
_CITE_COMMANDS = frozenset(
    {
        "cite",
        "citep",
        "citet",
        "citealp",
        "citealt",
        "citeauthor",
        "citeyear",
        "parencite",
        "textcite",
        "autocite",
        "footcite",
        "nocite",
    }
)
_BLOCK_BREAK_COMMANDS = frozenset({"item", "par", "maketitle", "tableofcontents"})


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
        prose: Body text with preamble, math and non-prose arguments blanked (command
            names preserved for LaTeX-aware style rules).
        clean_prose: Same length and newlines as ``prose``, with LaTeX command tokens and
            structural braces blanked for plain-text prose linters.
        display_dollars: Offsets where ``$$`` opens display mathematics in the body.
        body_start: Starting character offset of the document body in ``document.text``.
        segments: Contiguous partition of ``document.text[body_start:]`` whose ``raw``
            fields concatenate back to ``document.text[body_start:]`` verbatim.
    """

    prose: str
    clean_prose: str
    display_dollars: list[int]
    body_start: int
    segments: tuple[ProseSegment, ...]


def math_environment_spans(commands: Iterable[Command], size: int) -> list[tuple[int, int]]:
    r"""Find the math environments, from ``\begin`` to the end of the matching ``\end``.

    Args:
        commands: The commands of the text, in order.
        size: The length of the text, where an environment left open ends.

    Returns:
        The spans; an environment left open runs to the end of the text.
    """
    spans: list[tuple[int, int]] = []
    current: tuple[str, int] | None = None
    for command in commands:
        name = command.arguments[0].value.strip() if command.arguments else ""
        if current is None:
            if command.name == "begin" and name in ALL_MATH_ENVIRONMENTS:
                current = (name, command.start)
        elif command.name == "end" and name == current[0]:
            spans.append((current[1], command_end(command)))
            current = None
    if current is not None:
        spans.append((current[1], size))
    return spans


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


def _argument_spans(command: Command) -> list[tuple[int, int]]:
    """Return the spans of a command's options and of its arguments that hold no prose."""
    first_prose = PROSE_ARGUMENTS.get(command.name, len(command.arguments))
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


def _clean_prose(prose: str, body: list[Command]) -> str:
    """Blank LaTeX command names, structural braces and ties while keeping offsets exact."""
    size = len(prose)
    spans: list[tuple[int, int]] = []
    for command in body:
        cancellation_point()
        spans.append((command.start, _command_token_end(command, prose)))
        spans.extend(
            (max(0, option.start - 1), min(size, option.end + 1)) for option in command.options
        )
        first_prose = PROSE_ARGUMENTS.get(command.name, len(command.arguments))
        for index, arg in enumerate(command.arguments):
            if index < first_prose:
                spans.append((max(0, arg.start - 1), min(size, arg.end + 1)))
            else:
                if arg.start > 0:
                    spans.append((arg.start - 1, arg.start))
                if arg.end < size:
                    spans.append((arg.end, arg.end + 1))
    cleaned = blank_regions(prose, _regions(merge_spans(spans), size))
    return cleaned.translate(str.maketrans({"{": " ", "}": " ", "~": " "}))


def _command_interpret_as(command: Command) -> str:
    """Return the annotated-text ``interpretAs`` replacement for a non-prose command."""
    name = command.name
    if name in _ESCAPED_LITERALS:
        return _ESCAPED_LITERALS[name]
    if name in _SPACE_COMMANDS:
        return " "
    if name == "\\":
        return "\n"
    if name in _REF_COMMANDS:
        return "1"
    if name in _EQREF_COMMANDS:
        return "(1)"
    if name in _CLEVER_REF_COMMANDS:
        return "Section 1"
    if name in _CITE_COMMANDS:
        return "[1]"
    if name in _BLOCK_BREAK_COMMANDS or name in {"begin", "end"}:
        return "\n\n"
    return ""


def _collect_markup_spans(
    text: str,
    body: list[Command],
    math_env: list[tuple[int, int]],
    inline_math: list[tuple[int, int]],
    display_math: list[tuple[int, int]],
    body_start: int,
) -> list[tuple[int, int, str]]:
    """Collect ``(start, end, interpret_as)`` markup spans within ``text[body_start:]``."""
    size = len(text)
    items: list[tuple[int, int, str]] = []
    for start, end in (*math_env, *display_math):
        items.append((max(start, body_start), min(end, size), "\n\n"))
    for start, end in inline_math:
        items.append((max(start, body_start), min(end, size), "X"))
    for command in body:
        cancellation_point()
        token_end = _command_token_end(command, text)
        if command.name in PROSE_ARGUMENTS:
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
    prefix_hint = "\n\n" if is_heading else ""
    first_prose = PROSE_ARGUMENTS[command.name]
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
            items.append((arg.end, arg.end + 1, "\n\n" if is_heading else ""))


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
    if "\n\n" in left or "\n\n" in right:
        return "\n\n"
    return left + right


class _SegmentAccumulator:
    """Linear-time builder that coalesces adjacent segments of the same kind."""

    __slots__ = ("_has_para_break", "_hint_parts", "_kind", "_raw_parts", "_segments")

    def __init__(self) -> None:
        self._segments: list[ProseSegment] = []
        self._kind: Literal["text", "markup"] | None = None
        self._raw_parts: list[str] = []
        self._hint_parts: list[str] = []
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
                self._has_para_break = True
            elif not self._has_para_break:
                self._hint_parts.append(interpret_as)

    def _flush(self) -> None:
        if self._kind is None or not self._raw_parts:
            return
        raw = "".join(self._raw_parts)
        if self._kind == "text":
            self._segments.append(ProseSegment("text", raw))
        else:
            hint = "\n\n" if self._has_para_break else "".join(self._hint_parts)
            self._segments.append(ProseSegment("markup", raw, hint))
        self._kind = None
        self._raw_parts = []
        self._hint_parts = []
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
        byte-for-byte, whose ``clean_prose`` blanks LaTeX commands and braces for
        plain-text linters, and whose ``segments`` partition ``document.text[body_start:]``
        for annotated-text APIs.
    """
    body = [command for command in document.commands if command.start >= document.body_start]
    size = len(document.text)
    math_env = math_environment_spans(body, size)
    spans = [(0, document.body_start), *math_env]
    for command in body:
        cancellation_point()
        spans.extend(_argument_spans(command))
    # Arguments nest, so the spans are merged before the text is blanked once.
    text = blank_regions(document.text, _regions(merge_spans(spans), size))
    math_all, inline_math, display_math, displays = _math_spans(text)
    prose = blank_regions(text, _regions(math_all, len(text)))
    clean = _clean_prose(prose, body) if include_clean else ""
    if include_segments:
        markup_spans = _collect_markup_spans(
            document.text, body, math_env, inline_math, display_math, document.body_start
        )
        segments = _build_segments(document.text, document.body_start, markup_spans)
    else:
        segments = ()
    return ProseProjection(
        prose=prose,
        clean_prose=clean,
        display_dollars=displays,
        body_start=document.body_start,
        segments=segments,
    )
