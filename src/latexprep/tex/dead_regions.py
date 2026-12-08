r"""Locate TeX dead regions: ``\begin{comment}``, ``\iffalse...\fi`` and post-``\end{document}``.

Shared by both privacy scanning (``PRV008``) and copy-only source transformation
(``source_transforms.strip_dead_regions``). Protected literal regions (verbatim, listings)
and macro definition bodies are never treated as dead regions.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass

from .tex_lexer import Command, scan_source_commands, source_regions
from .tex_protected_regions import protected_spans
from .tex_spans import (
    conditional_spans,
    definition_spans,
    in_half_open_span,
    opens_conditional,
    stops_source,
)

_COMMENT_ENV = re.compile(
    r"\\begin\{comment\}(?P<body>.*?)\\end\{comment\}",
    re.DOTALL,
)


@dataclass(frozen=True, slots=True)
class DeadRegion:
    r"""One dead region in a TeX source file.

    Attributes:
        kind: ``"comment_env"``, ``"iffalse"``, or ``"trailing"``.
        start: Start character offset of the dead content (inclusive).
        end: End character offset of the dead content (exclusive).
        line: 1-based line number where the dead region begins.
        strip_spans: Non-overlapping ``(start, end)`` character spans to delete when
            stripping this region while preserving any live ``\\else`` branch. Empty
            means fall back to ``((start, end),)``.
    """

    kind: str
    start: int
    end: int
    line: int
    strip_spans: tuple[tuple[int, int], ...] = ()

    @property
    def removal_spans(self) -> tuple[tuple[int, int], ...]:
        """Return the ordered character spans to delete for copy-only stripping."""
        return self.strip_spans or ((self.start, self.end),)


def _comment_env_regions(
    text: str,
    protected: Sequence[tuple[int, int]],
    comments: Sequence[tuple[int, int]],
    definitions: Sequence[tuple[int, int]],
) -> list[DeadRegion]:
    r"""Find ``\begin{comment}...\end{comment}`` regions outside comments/verbatim/defs."""
    found: list[DeadRegion] = []
    for match in _COMMENT_ENV.finditer(text):
        start = match.start()
        # The lexer marks ``\begin{comment}...\end{comment}`` itself as a literal protected span;
        # only skip when strictly nested inside an enclosing verbatim/protected span, % comment,
        # or macro definition body.
        if (
            any(s < start < e for s, e in protected)
            or in_half_open_span(comments, start)
            or in_half_open_span(definitions, start)
        ):
            continue
        found.append(DeadRegion("comment_env", start, match.end(), text.count("\n", 0, start) + 1))
    return found


def _match_iffalse_block(
    commands: Sequence[Command],
    index: int,
    exceptions: frozenset[str],
) -> tuple[tuple[int, int], tuple[tuple[int, int], ...], int] | None:
    r"""Find the dead span, strip spans and next command index for ``commands[index]``."""
    opener = commands[index]
    depth = 0
    else_end: int | None = None
    else_pos: int | None = None
    for pos in range(index + 1, len(commands)):
        cmd = commands[pos]
        if cmd.named:
            continue
        if opens_conditional(cmd) and cmd.name not in exceptions:
            depth += 1
        elif cmd.name == "fi":
            if depth > 0:
                depth -= 1
                continue
            fi_start, fi_end = cmd.start, cmd.name_end
            if else_end is not None and else_pos is not None:
                # \iffalse DEAD \else LIVE \fi: only DEAD is dead; strip opener..\else and \fi.
                # Resume scanning inside the live \else branch so nested \iffalse blocks are found.
                return (
                    (opener.start, else_end),
                    ((opener.start, else_end), (fi_start, fi_end)),
                    else_pos + 1,
                )
            return ((opener.start, fi_end), ((opener.start, fi_end),), pos + 1)
        elif cmd.name == "else" and depth == 0 and else_end is None:
            else_end = cmd.name_end
            else_pos = pos
    return None


def _iffalse_regions(
    text: str,
    commands: Sequence[Command],
    definitions: Sequence[tuple[int, int]],
    if_exceptions: frozenset[str],
) -> list[DeadRegion]:
    r"""Find balanced ``\iffalse...\fi`` blocks, preserving any live ``\else`` branch."""
    if "iffalse" in if_exceptions:
        return []
    found: list[DeadRegion] = []
    idx = 0
    while idx < len(commands):
        cmd = commands[idx]
        if (
            cmd.name == "iffalse"
            and not cmd.named
            and not in_half_open_span(definitions, cmd.start)
        ):
            matched = _match_iffalse_block(commands, idx, if_exceptions)
            if matched is not None:
                (dead_start, dead_end), strip_spans, next_idx = matched
                found.append(
                    DeadRegion(
                        "iffalse",
                        dead_start,
                        dead_end,
                        text.count("\n", 0, dead_start) + 1,
                        strip_spans=strip_spans,
                    )
                )
                idx = next_idx
                continue
        idx += 1
    return found


def _terminator_end(command: Command) -> int:
    r"""Return the end offset of ``\end{document}`` (after ``}``) or ``\endinput``."""
    if command.name == "end" and command.arguments:
        return command.arguments[0].end + 1
    return command.name_end


def _trailing_region(
    text: str,
    commands: Sequence[Command],
    definitions: Sequence[tuple[int, int]],
    conditionals: Sequence[tuple[int, int]],
) -> DeadRegion | None:
    r"""Find non-whitespace trailing content after top-level ``\end{document}`` or ``\endinput``."""
    for command in commands:
        if in_half_open_span(definitions, command.start):
            continue
        if not stops_source(command, conditionals):
            continue
        tail_start = _terminator_end(command)
        tail = text[tail_start:]
        if not tail.strip():
            return None
        # Check whether private/dead text sits on the same line as the terminator.
        nl = text.find("\n", tail_start)
        same_line = text[tail_start:] if nl == -1 else text[tail_start:nl]
        if same_line.strip():
            scan_start = tail_start
            strip_start = tail_start
        else:
            assert nl != -1
            scan_start = nl + 1
            strip_start = nl + 1
            if scan_start >= len(text) or not text[scan_start:].strip():
                return None
        return DeadRegion(
            "trailing",
            scan_start,
            len(text),
            text.count("\n", 0, scan_start) + 1,
            strip_spans=((strip_start, len(text)),),
        )
    return None


def find_dead_regions(text: str, *, if_exceptions: Sequence[str] = ()) -> list[DeadRegion]:
    """Return non-overlapping dead regions in ``text`` in source order."""
    scan = source_regions(text)
    protected = protected_spans(text, scan).spans
    comments = [(start, end) for start, end, kind in scan.regions if kind == "comment"]
    commands = scan_source_commands(text)
    definitions = definition_spans(text, commands)
    conditionals = conditional_spans(commands)
    exceptions = frozenset(if_exceptions)
    raw = [
        *_comment_env_regions(text, protected, comments, definitions),
        *_iffalse_regions(text, commands, definitions, exceptions),
    ]
    trailing = _trailing_region(text, commands, definitions, conditionals)
    if trailing is not None:
        raw.append(trailing)
    raw.sort(key=lambda item: (item.start, -item.end))
    # Drop nested/overlapping regions so edits stay disjoint.
    disjoint: list[DeadRegion] = []
    for region in raw:
        if disjoint and region.start < disjoint[-1].end:
            continue
        disjoint.append(region)
    return disjoint


def _expand_standalone_line_span(text: str, start: int, end: int) -> tuple[int, int]:
    r"""Consume one trailing newline when ``text[start:end]`` occupies complete line(s).

    Prevents deleting a standalone dead block from leaving behind a new blank line
    (which TeX would interpret as a ``\par`` break).
    """
    line_start = text.rfind("\n", 0, start)
    prefix = text[0 if line_start == -1 else line_start + 1 : start]
    if prefix.strip():
        return start, end
    if text[end : end + 2] == "\r\n":
        return (0 if line_start == -1 else line_start + 1), end + 2
    if text[end : end + 1] == "\n":
        return (0 if line_start == -1 else line_start + 1), end + 1
    return start, end


def dead_region_removal_spans(text: str, regions: Sequence[DeadRegion]) -> list[tuple[int, int]]:
    """Compute sorted, disjoint ``(start, end)`` deletion spans for ``regions`` in ``text``."""
    raw_spans: list[tuple[int, int]] = []
    for region in regions:
        for raw_start, raw_end in region.removal_spans:
            raw_spans.append(
                (raw_start, raw_end)
                if region.kind == "trailing"
                else _expand_standalone_line_span(text, raw_start, raw_end)
            )
    raw_spans.sort()
    disjoint: list[tuple[int, int]] = []
    for start, end in raw_spans:
        if disjoint and start < disjoint[-1][1]:
            prev_start, prev_end = disjoint[-1]
            disjoint[-1] = (prev_start, max(prev_end, end))
        else:
            disjoint.append((start, end))
    return disjoint


def dead_spans_for_expanded(text: str, commands: Sequence[Command]) -> list[tuple[int, int]]:
    r"""Return disjoint dead ``(start, end)`` spans for an already-expanded document.

    Comments and verbatim environments (including ``comment``) are already masked in
    :attr:`ExpandedDocument.text`; reusing ``commands`` finds ``\iffalse...\fi`` dead
    branches (preserving any live ``\else`` branch) without re-lexing the text.
    """
    definitions = definition_spans(text, commands)
    regions = _iffalse_regions(text, commands, definitions, frozenset())
    return [(region.start, region.end) for region in regions]
