r"""LaTeX-aware academic prose style suggestions (``STY316``, ``STY404`` to ``STY406``).

Each check reads :attr:`StyleContext.prose` (where preamble, dead regions, mathematics,
comments and non-prose arguments are blanked) with narrow, high-precision patterns:

- ``STY316`` (``style.abbreviation_spacing``): sentence spacing after ``e.g.``, ``i.e.``,
  ``cf.`` and ``vs.`` before a continuing lowercase word, command or opening parenthesis.
- ``STY404`` (``style.acronym_hygiene``): acronyms explicitly defined via
  ``Full Name (ACR)`` that are never used again in their scope (abstract and body scoped
  separately), plus redundant-noun RAS syndrome (``ACR <final_word_of_expansion>``).
- ``STY405`` (``style.crossref_naming``): mixing manual full and abbreviated reference
  prefixes (``Figure`` vs ``Fig.``, ``Section`` vs ``Sec.``, ``Table`` vs ``Tab.``,
  ``Equation`` vs ``Eq.``) mid-sentence before ``\ref``/``\eqref``.
- ``STY406`` (``style.latin_abbreviations``): unambiguous malformed Latin abbreviations
  (``et. al``, ``et al`` without period, ``i.e``/``e.g`` missing period, ``c.f.``,
  ``and etc.``).
"""

from __future__ import annotations

import bisect
import re

from ...core.cancellation import cancellation_point
from ...tex.dead_regions import dead_spans_for_expanded
from ...tex.expanded_document import environment_regions
from ...tex.literal_text import HEADING_DEPTHS
from ...tex.tex_spans import command_end, definition_spans, in_half_open_span
from .support import Occurrence, StyleContext

_SPACE = r"(?:[ \t]+(?:\r?\n[ \t]*)?|\r?\n[ \t]*)"
_ABBREV_SPACE = re.compile(
    rf"(?<![\w\\])(?P<abbr>e\.g\.|i\.e\.|cf\.|vs\.)(?P<space>{_SPACE})(?=[a-z\\(\[])"
)

_ACRONYM_DEF = re.compile(
    r"(?P<prefix>(?:\b[A-Za-z][A-Za-z'-]{1,30}[ \t]+){2,7})\((?P<acr>[A-Z][A-Z0-9]{1,6})\)"
)
_EXCLUDED_ACRONYMS = frozenset(
    {
        "II",
        "III",
        "IV",
        "VI",
        "VII",
        "VIII",
        "IX",
        "XI",
        "XII",
        "CO2",
        "H2O",
        "O2",
        "N2",
        "NO2",
        "SO2",
        "CH4",
        "NH3",
        "KB",
        "MB",
        "GB",
        "TB",
        "MS",
        "NS",
        "HZ",
        "KHZ",
        "MHZ",
        "GHZ",
        "US",
        "UK",
        "EU",
        "ID",
        "OK",
        "OR",
        "IN",
        "ON",
        "TO",
        "BY",
        "OF",
        "AS",
        "IS",
        "AT",
        "IT",
        "NO",
        "SO",
        "IF",
        "DO",
        "GO",
        "UP",
        "AN",
        "BE",
        "WE",
        "HE",
        "ME",
        "MY",
    }
)
_STOPWORDS = frozenset({"of", "the", "for", "and", "in", "on", "to", "a", "an", "with", "by"})

_CROSSREF_FAMILIES: tuple[tuple[str, str], ...] = (
    ("Figure", "Fig."),
    ("Section", "Sec."),
    ("Table", "Tab."),
    ("Equation", "Eq."),
)
_CROSSREF_SEP = r"(?:~|\\[ \t]+|[ \t]+)"
_CROSSREF_PATTERNS: tuple[tuple[str, re.Pattern[str], str, re.Pattern[str]], ...] = tuple(
    (
        full,
        re.compile(rf"(?<![\\\w]){re.escape(full)}{_CROSSREF_SEP}\\(?:eq)?ref(?![A-Za-z@])"),
        abbr,
        re.compile(rf"(?<![\\\w]){re.escape(abbr)}{_CROSSREF_SEP}\\(?:eq)?ref(?![A-Za-z@])"),
    )
    for full, abbr in _CROSSREF_FAMILIES
)
_QUOTED_SPAN = re.compile(r"``[^`\n]{1,160}''|\"[^\"\n]{1,160}\"")
_ACRONYM_TOKEN = re.compile(r"(?<![\\\w])([A-Z][A-Z0-9]{1,6})(s)?(?!\w)")
_FOLLOWING_WORD = re.compile(r"[ \t]+([A-Za-z]+)(?!\w)")
_BLANK_LINE = re.compile(r"\n[ \t]*\n")
_BLOCK_BOUNDARY_COMMANDS = frozenset(HEADING_DEPTHS) | frozenset(
    {"item", "par", "\\", "begin", "end", "caption", "captionof", "subcaption"}
)

_MALFORMED_LATIN: tuple[tuple[re.Pattern[str], str, str], ...] = (
    (
        re.compile(r"(?<![\\\w])et\.\s*al\.?(?!\w)", re.IGNORECASE),
        "'et' is a complete Latin word and never takes a period.",
        "Write 'et al.' instead.",
    ),
    (
        re.compile(
            r"(?<![\\\w])et(?:[ \t~]+|\r?\n[ \t]*)al"
            r"(?=(?:[,;:\)\]]|(?:[ \t~]+|\r?\n[ \t]*)\\cite|(?:[ \t]+|\r?\n[ \t]*)[a-z]))",
            re.IGNORECASE,
        ),
        "'al.' is an abbreviation (alii) and requires a period.",
        "Write 'et al.' instead.",
    ),
    (
        re.compile(r"(?<![\\\w])(?P<form>[Ii]\.e|[Ee]\.g)(?=[,;: \t])"),
        "Latin abbreviation is missing its closing period.",
        "Write 'i.e.' or 'e.g.' with both periods.",
    ),
    (
        re.compile(r"(?<![\\\w])[Cc]\.f\.(?!\w)"),
        "Latin 'confer' is one word and abbreviates as 'cf.', not 'c.f.'.",
        "Write 'cf.' instead.",
    ),
    (
        re.compile(r"(?<![\\\w])and(?:[ \t]+|\r?\n[ \t]*)etc\.?(?!\w)", re.IGNORECASE),
        "'etc.' already means 'and the rest'; 'and etc.' is redundant.",
        "Write 'etc.' alone.",
    ),
)


def _enclosing_group_end(text: str, pos: int) -> int:
    """Return the offset of the ``}`` closing the brace group containing ``pos``."""
    depth = 1
    idx = pos
    size = len(text)
    while idx < size:
        ch = text[idx]
        if ch == "\\":
            idx += 2
            continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return idx
        idx += 1
    return size


def _collect_frenchspacing_switches(
    context: StyleContext,
) -> tuple[list[tuple[int, bool]], list[tuple[int, int, bool]]]:
    r"""Return top-level and group-scoped ``\frenchspacing`` / ``\nonfrenchspacing`` switches."""
    doc = context.document
    definitions = definition_spans(doc.text, doc.commands)
    dead = dead_spans_for_expanded(doc.text, doc.commands)
    top_switches: list[tuple[int, bool]] = []
    scoped_switches: list[tuple[int, int, bool]] = []
    for command in doc.commands:
        if command.named or command.name not in {"frenchspacing", "nonfrenchspacing"}:
            continue
        if in_half_open_span(definitions, command.start) or in_half_open_span(dead, command.start):
            continue
        is_french = command.name == "frenchspacing"
        if command.depth == 0:
            top_switches.append((command.start, is_french))
        else:
            group_end = _enclosing_group_end(doc.text, command.name_end)
            scoped_switches.append((command.start, group_end, is_french))
    return top_switches, scoped_switches


def _is_frenchspacing_at(
    offset: int,
    top_switches: list[tuple[int, bool]],
    scoped_switches: list[tuple[int, int, bool]],
) -> bool:
    r"""Return whether ``\frenchspacing`` is in effect at ``offset``."""
    active = False
    idx = bisect.bisect_left(top_switches, (offset, False)) - 1
    if idx >= 0:
        active = top_switches[idx][1]
    for start, group_end, state in scoped_switches:
        if start >= offset:
            break
        if offset < group_end:
            active = state
    return active


def abbreviation_spacing(context: StyleContext) -> list[Occurrence]:
    r"""Find ``e.g.``, ``i.e.``, ``cf.`` and ``vs.`` followed by sentence-ending space.

    Skips positions where ``\frenchspacing`` is active and American ``e.g.,`` / ``i.e.,``
    forms where a comma follows the period.
    """
    top_switches, scoped_switches = _collect_frenchspacing_switches(context)
    occurrences: list[Occurrence] = []
    for match in _ABBREV_SPACE.finditer(context.prose):
        if context.comment_between(match.start("space"), match.end("space")):
            continue
        if _is_frenchspacing_at(match.start(), top_switches, scoped_switches):
            continue
        abbr = match.group("abbr")
        occurrences.append(
            Occurrence(
                match.start(),
                f"The space after '{abbr}' is set as sentence-ending space, "
                "but the sentence continues.",
                suggestion=rf"Write {abbr}\ before a word, or {abbr}~ for an unbreakable space.",
                details={"abbreviation": abbr},
            )
        )
    return occurrences


def _plausible_expansion(prefix: str, acr: str) -> str | None:
    """Return the expansion's final word when ``prefix`` plausibly expands ``acr``."""
    raw_words = [w.strip("'") for w in prefix.split() if w.strip("'")]
    if len(raw_words) < 2:
        return None
    final_word = raw_words[-1].lower()
    if final_word in _STOPWORDS or len(final_word) < 3 or not final_word.isalpha():
        return None
    letters = [ch for ch in acr if ch.isalpha()]
    if len(letters) < 2:
        return None
    tokens: list[str] = []
    for word in raw_words:
        parts = [part for part in word.split("-") if part]
        tokens.extend(parts or [word])
    if len(tokens) < len(letters) or tokens[-1][0].upper() != letters[-1]:
        return None
    letter_idx = len(letters) - 2
    for tok in reversed(tokens[:-1]):
        if letter_idx < 0:
            break
        if tok[0].upper() == letters[letter_idx]:
            letter_idx -= 1
        elif tok.lower() not in _STOPWORDS:
            return None
    return final_word if letter_idx < 0 else None


def _index_acronym_tokens(
    prose: str,
    scope_start: int,
    scope_end: int,
    excluded_ranges: list[tuple[int, int]],
) -> dict[str, list[tuple[int, int, bool]]]:
    """Index uppercase acronym occurrences in one pass: ``acr -> [(start, end, is_plural)]``."""
    index: dict[str, list[tuple[int, int, bool]]] = {}
    for match in _ACRONYM_TOKEN.finditer(prose, scope_start, scope_end):
        start = match.start()
        if any(s <= start < e for s, e in excluded_ranges):
            continue
        index.setdefault(match.group(1), []).append((start, match.end(), bool(match.group(2))))
    return index


def _check_acronym_scope(
    prose: str,
    scope_start: int,
    scope_end: int,
    excluded_ranges: list[tuple[int, int]],
) -> list[Occurrence]:
    """Check unused acronym definitions and RAS syndrome within one prose scope."""
    token_index = _index_acronym_tokens(prose, scope_start, scope_end, excluded_ranges)
    occurrences: list[Occurrence] = []
    seen_defs: set[str] = set()
    for match in _ACRONYM_DEF.finditer(prose, scope_start, scope_end):
        cancellation_point()
        def_pos = match.start("acr")
        if any(s <= def_pos < e for s, e in excluded_ranges):
            continue
        acr = match.group("acr")
        if acr in _EXCLUDED_ACRONYMS or acr in seen_defs:
            continue
        final_word = _plausible_expansion(match.group("prefix"), acr)
        if final_word is None:
            continue
        seen_defs.add(acr)
        uses = token_index.get(acr, ())
        first_after = bisect.bisect_left(uses, (match.end(), 0, False))
        if first_after >= len(uses):
            occurrences.append(
                Occurrence(
                    def_pos,
                    f"Acronym '{acr}' is defined here but never used again in this scope.",
                    suggestion=f"Remove the parenthetical '({acr})' if the abbreviation is unused.",
                    details={"acronym": acr, "kind": "defined_once"},
                )
            )
            continue
        accepted_nouns = {final_word, final_word + "s"}
        for u_start, u_end, is_plural in uses[first_after:]:
            if is_plural:
                continue
            next_word = _FOLLOWING_WORD.match(prose, u_end)
            if next_word is not None and next_word.group(1).lower() in accepted_nouns:
                phrase = prose[u_start : next_word.end()]
                occurrences.append(
                    Occurrence(
                        u_start,
                        f"Redundant noun after acronym: '{phrase}' repeats "
                        f"'{final_word}' from the expansion of '{acr}'.",
                        suggestion=f"Write '{acr}' alone instead of '{phrase}'.",
                        details={
                            "acronym": acr,
                            "repeated_word": final_word,
                            "kind": "ras_syndrome",
                        },
                    )
                )
    return occurrences


def acronym_hygiene(context: StyleContext) -> list[Occurrence]:
    """Flag unused ``Full Name (ACR)`` definitions and RAS syndrome (``STY404``)."""
    prose = context.prose
    size = len(prose)
    body_start = context.document.body_start
    regions, _ = environment_regions(context.document, frozenset({"abstract"}))
    abs_spans = sorted(
        (max(body_start, r.start), min(size, r.end)) for r in regions if r.end > r.start
    )
    occurrences: list[Occurrence] = []
    for start, end in abs_spans:
        occurrences.extend(_check_acronym_scope(prose, start, end, []))
    occurrences.extend(_check_acronym_scope(prose, body_start, size, abs_spans))
    return sorted(occurrences, key=lambda occ: occ.offset)


def _block_boundary_ends(context: StyleContext) -> frozenset[int]:
    """Return final-character offsets of heading, list-item and block-boundary commands."""
    ends: set[int] = set()
    body_start = context.document.body_start
    for command in context.document.commands:
        if command.start < body_start:
            continue
        if command.name in _BLOCK_BOUNDARY_COMMANDS:
            end = command_end(command)
            if end > 0:
                ends.add(end - 1)
    return frozenset(ends)


def _is_sentence_initial(
    prose: str,
    offset: int,
    body_start: int,
    block_ends: frozenset[int],
) -> bool:
    """Return whether ``offset`` starts a sentence, paragraph, heading or list item."""
    idx = offset - 1
    while idx >= body_start and prose[idx] in " \t\r\n":
        idx -= 1
    if idx < body_start:
        return True
    if _BLANK_LINE.search(prose, idx + 1, offset) is not None:
        return True
    if idx in block_ends:
        return True
    while idx >= body_start and prose[idx] == "}":
        if idx in block_ends:
            return True
        idx -= 1
    if idx < body_start:
        return True
    return prose[idx] in ".?!:"


def crossref_naming(context: StyleContext) -> list[Occurrence]:
    r"""Flag mixing full and abbreviated manual reference prefixes mid-sentence (``STY405``)."""
    prose = context.prose
    body_start = context.document.body_start
    block_ends = _block_boundary_ends(context)
    quoted = [(m.start(), m.end()) for m in _QUOTED_SPAN.finditer(prose)]
    occurrences: list[Occurrence] = []
    for full, full_pat, abbr, abbr_pat in _CROSSREF_PATTERNS:
        cancellation_point()
        full_mid = [
            m.start()
            for m in full_pat.finditer(prose)
            if not _is_sentence_initial(prose, m.start(), body_start, block_ends)
            and not any(s <= m.start() < e for s, e in quoted)
        ]
        abbr_mid = [
            m.start()
            for m in abbr_pat.finditer(prose)
            if not _is_sentence_initial(prose, m.start(), body_start, block_ends)
            and not any(s <= m.start() < e for s, e in quoted)
        ]
        if len(full_mid) > 1 and len(abbr_mid) > 1:
            rarer = full_mid if len(full_mid) < len(abbr_mid) else abbr_mid
            occurrences.append(
                Occurrence(
                    rarer[0],
                    f"Mid-sentence cross-references mix '{full}' ({len(full_mid)}) and "
                    f"'{abbr}' ({len(abbr_mid)}).",
                    suggestion=(
                        f"Use either '{full}~\\ref' or '{abbr}~\\ref' consistently mid-sentence "
                        "(or switch to cleveref \\cref)."
                    ),
                    details={full: len(full_mid), abbr: len(abbr_mid)},
                )
            )
    return sorted(occurrences, key=lambda occ: occ.offset)


def latin_abbreviations(context: StyleContext) -> list[Occurrence]:
    """Flag unambiguous malformed Latin abbreviations (``STY406``)."""
    occurrences: list[Occurrence] = []
    for pattern, reason, fix in _MALFORMED_LATIN:
        cancellation_point()
        occurrences.extend(
            Occurrence(
                match.start(),
                f"Malformed Latin abbreviation '{match.group()}': {reason}",
                suggestion=fix,
                details={"matched": match.group()},
            )
            for match in pattern.finditer(context.prose)
        )
    return sorted(occurrences, key=lambda occ: occ.offset)
