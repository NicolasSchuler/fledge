r"""Editorial polish style suggestions (``STY204``, ``STY308``-``STY315``).

Non-blocking suggestions covering author-year citation semantics, duplicate words and
citation keys, font-switch argument leaks, bare math operators and math ellipses, table
hygiene, float caption placement, heading hierarchy gaps, long URL wrapping, and compact
editorial checks (space before ``\label``, prose ``\\``, footnote punctuation consistency,
and missing ``T1`` font encoding under pdfLaTeX).
"""

from __future__ import annotations

import re
from collections.abc import Sequence

from ...core.cancellation import cancellation_point
from ...tex.expanded_document import environment_regions
from ...tex.literal_text import HEADING_DEPTHS, PACKAGE_COMMANDS, first_argument_names
from ...tex.tex_commands import CITATION_COMMANDS, with_capitalized_forms
from ...tex.tex_lexer import Command, source_regions
from ...tex.tex_protected_regions import protected_spans
from .support import Occurrence, StyleContext, math_environment_spans

_CITE_NAMES = with_capitalized_forms(CITATION_COMMANDS)
_FONT_SWITCHES = frozenset(
    {
        "em",
        "bfseries",
        "itshape",
        "ttfamily",
        "scshape",
        "sffamily",
        "rmfamily",
        "upshape",
        "mdseries",
    }
)
_BARE_MATH_OP = re.compile(
    r"(?<![\\A-Za-z])"
    r"(sin|cos|tan|cot|sec|csc|arcsin|arccos|arctan|sinh|cosh|tanh|"
    r"log|ln|exp|max|min|lim|sup|inf|arg|det|dim|gcd|ker|Pr)"
    r"(?=(?:\s*[\(\[_^]|\s+[A-Za-z]))"
)
_DUPLICATE_WORD = re.compile(r"\b([A-Za-z]{2,})\s+\1\b", re.IGNORECASE)
_PREPOSITION_CITEP = re.compile(
    r"\b(?:by|in|of|from|see|per|with)\s+\\(?:citep|parencite)\b", re.IGNORECASE
)
_PAREN_CITET = re.compile(r"\(\s*\\(?:citet|Citet|textcite|Textcite)\b")
_TABLE_ENVS = frozenset({"tabular", "tabular*", "tabularx", "tabulary", "longtable"})
_ASCII_MINUS_CELL = re.compile(r"(?:^|[&\s])(-\d+(?:\.\d+)?)")
_URL_ARG_RE = re.compile(r"\\(?:url|href)\s*\{([^{}\s]+)\}")
_MATH_DELIM = re.compile(r"(?<!\\)(?:\$\$?|\\[()[\]])")
_MATH_CLOSER = {"$$": "$$", "$": "$", "\\(": "\\)", "\\[": "\\]"}
_PROSE_NEWLINE_EXEMPT_ENVS = frozenset(
    {
        "tabular",
        "tabular*",
        "tabularx",
        "tabulary",
        "longtable",
        "array",
        "matrix",
        "pmatrix",
        "bmatrix",
        "vmatrix",
        "Bmatrix",
        "Vmatrix",
        "cases",
        "dcases",
        "align",
        "align*",
        "alignat",
        "alignat*",
        "flalign",
        "flalign*",
        "gather",
        "gather*",
        "multline",
        "multline*",
        "eqnarray",
        "eqnarray*",
        "split",
        "aligned",
        "gathered",
        "verse",
        "center",
        "flushleft",
        "flushright",
        "titlepage",
        "tabbing",
        "algorithmic",
        "IEEEeqnarray",
    }
)
_TEXT_IN_MATH = re.compile(r"\\(?:text|mathrm|operatorname|mbox|hbox)\s*\{[^{}]*\}")
_FOOTNOTE_BEFORE_PUNCT = re.compile(r"\\footnote\s*\{[^{}]*\}\s*[.,;:]")
_FOOTNOTE_AFTER_PUNCT = re.compile(r"[.,;:]\s*\\footnote\s*\{[^{}]*\}")
_LONG_URL_LIMIT = 60


def _loaded_packages(context: StyleContext) -> set[str]:
    """Return every literal package name loaded in ``context.document``."""
    packages: set[str] = set()
    for command in context.document.commands:
        if command.name in PACKAGE_COMMANDS:
            packages.update(first_argument_names(command) or ())
    return packages


def _body_commands(context: StyleContext) -> list[Command]:
    """Return commands occurring at or after ``body_start``."""
    start = context.document.body_start
    return [cmd for cmd in context.document.commands if cmd.start >= start]


def author_year_citations(context: StyleContext) -> list[Occurrence]:
    r"""Check author-year citation semantics and mixed ``\cite`` usage (``STY204``)."""
    doc = context.document
    body_text = doc.text[doc.body_start :]
    occurrences = [
        Occurrence(
            doc.body_start + match.start(),
            f"Parenthetical citation after a preposition ({match.group(0)}).",
            suggestion=r"Use \citet or \textcite when authors are part of the sentence.",
        )
        for match in _PREPOSITION_CITEP.finditer(body_text)
    ]
    occurrences.extend(
        Occurrence(
            doc.body_start + match.start(),
            f"Textual citation wrapped in literal parentheses ({match.group(0)}).",
            suggestion=r"Use \citep or \parencite instead of (\citet{...}).",
        )
        for match in _PAREN_CITET.finditer(body_text)
    )
    body = _body_commands(context)
    has_typed = any(cmd.name in {"citet", "citep", "Citet", "Citep"} for cmd in body)
    if has_typed:
        occurrences.extend(
            Occurrence(
                cmd.start,
                r"Bare \cite mixed with \citet/\citep in the same manuscript.",
                suggestion=r"Use \citep or \citet consistently for author-year citations.",
            )
            for cmd in body
            if cmd.name == "cite"
        )
    return sorted(occurrences, key=lambda occ: occ.offset)


def duplicate_words_and_cite_keys(context: StyleContext) -> list[Occurrence]:
    r"""Detect consecutive duplicate words and duplicate keys within one ``\cite`` (``STY308``)."""
    occurrences: list[Occurrence] = []
    raw_text = context.document.text
    for match in _DUPLICATE_WORD.finditer(context.prose):
        # Skip matches whose gap contained blanked math/commands in raw source (e.g. "and $a$ and").
        gap = raw_text[match.end(1) : match.end() - len(match.group(1))]
        if gap.strip():
            continue
        word = match.group(1)
        occurrences.append(
            Occurrence(
                match.start(),
                f"Repeated consecutive word {word!r} in prose.",
                suggestion=f"Remove the duplicate word {word!r}.",
                details={"word": word},
            )
        )
    for cmd in _body_commands(context):
        if cmd.name not in _CITE_NAMES or not cmd.arguments:
            continue
        raw_keys = [part.strip() for part in cmd.arguments[0].value.split(",") if part.strip()]
        seen: set[str] = set()
        dups: list[str] = []
        for key in raw_keys:
            if key in seen and key not in dups:
                dups.append(key)
            seen.add(key)
        if dups:
            occurrences.append(
                Occurrence(
                    cmd.start,
                    f"Duplicate citation key(s) inside \\{cmd.name}: {', '.join(dups)}.",
                    suggestion="List each citation key once inside the citation command.",
                    details={"duplicates": dups},
                )
            )
    return sorted(occurrences, key=lambda occ: occ.offset)


def font_switch_arguments(context: StyleContext) -> list[Occurrence]:
    r"""Flag font declarations used with a brace argument such as ``\bfseries{x}`` (``STY309``)."""
    occurrences: list[Occurrence] = []
    for cmd in _body_commands(context):
        if cmd.name not in _FONT_SWITCHES or not cmd.arguments:
            continue
        occurrences.append(
            Occurrence(
                cmd.start,
                f"\\{cmd.name} is a declaration switch, not a command taking an argument; "
                f"\\{cmd.name}{{...}} leaks formatting past the closing brace.",
                suggestion=(
                    r"Use \emph{...} or {\em ...}"
                    if cmd.name == "em"
                    else f"Write {{\\{cmd.name} ...}} or the matching \\text..{{...}} command."
                ),
                details={"command": cmd.name},
            )
        )
    return occurrences


def _inline_math_spans(text: str, start_offset: int) -> list[tuple[int, int]]:
    """Find inline and display math spans in ``text`` offset by ``start_offset``."""
    spans: list[tuple[int, int]] = []
    opener: tuple[str, int] | None = None
    for match in _MATH_DELIM.finditer(text):
        token, pos = match.group(), match.start()
        if opener is None:
            if token in _MATH_CLOSER:
                opener = (token, pos)
            continue
        if token == _MATH_CLOSER[opener[0]]:
            spans.append((start_offset + opener[1], start_offset + match.end()))
            opener = None
        elif opener[0] == "$" and token == "$$":
            spans.append((start_offset + opener[1], start_offset + pos + 1))
            opener = ("$", pos + 1)
    return spans


def math_operators_and_ellipses(context: StyleContext) -> list[Occurrence]:
    r"""Detect bare math operator names and bare ``...`` ellipses in math spans (``STY310``)."""
    doc = context.document
    body_start = doc.body_start
    body = _body_commands(context)
    env_spans = math_environment_spans(body, len(doc.text))
    inline_spans = _inline_math_spans(doc.text[body_start:], body_start)
    all_spans = sorted({*env_spans, *inline_spans})
    occurrences: list[Occurrence] = []
    for start, end in all_spans:
        cancellation_point()
        raw = doc.text[start:end]
        # Mask \text{...}/\mathrm{...}/\operatorname{...} preserving offsets.
        masked = _TEXT_IN_MATH.sub(lambda m: " " * len(m.group(0)), raw)
        for match in _BARE_MATH_OP.finditer(masked):
            op = match.group(1)
            occurrences.append(
                Occurrence(
                    start + match.start(),
                    f"Bare math operator {op!r} inside math mode; TeX sets it in italic variables.",
                    suggestion=f"Write \\{op} instead of {op}.",
                    details={"operator": op},
                )
            )
        occurrences.extend(
            Occurrence(
                start + match.start(),
                "Bare '...' ellipsis inside math mode.",
                suggestion=r"Use \dots, \ldots, or \cdots inside math mode.",
            )
            for match in re.finditer(r"(?<!\.)\.\.\.(?!\.)", masked)
        )
    return sorted(occurrences, key=lambda occ: occ.offset)


def _check_tabular_region(
    doc_text: str,
    opener: Command,
    start: int,
    end: int,
    commands: Sequence[Command],
    *,
    has_booktabs: bool,
) -> list[Occurrence]:
    """Inspect one tabular region for booktabs conflicts and ASCII minus signs."""
    occurrences: list[Occurrence] = []
    if has_booktabs:
        col_spec = opener.arguments[-1].value if len(opener.arguments) >= 2 else ""
        if "|" in col_spec:
            occurrences.append(
                Occurrence(
                    start,
                    "Vertical rule '|' in tabular column specification alongside booktabs.",
                    suggestion="Remove vertical rules when styling tables with booktabs.",
                )
            )
        occurrences.extend(
            Occurrence(
                cmd.start,
                r"\hline used in a table while booktabs is loaded.",
                suggestion=r"Use \toprule, \midrule, and \bottomrule from booktabs.",
            )
            for cmd in commands
            if cmd.name == "hline"
        )
    snippet = doc_text[start:end]
    for match in _ASCII_MINUS_CELL.finditer(snippet):
        prefix_len = match.start(1) - match.start()
        before = snippet[: match.start() + prefix_len]
        # Skip if already inside inline math ($...$).
        if before.count("$") % 2 == 1:
            continue
        occurrences.append(
            Occurrence(
                start + match.start(1),
                f"ASCII hyphen used as minus sign ({match.group(1)}) in table cell.",
                suggestion=f"Write ${match.group(1)}$ or use an siunitx S column.",
                details={"value": match.group(1)},
            )
        )
    return occurrences


def table_hygiene(context: StyleContext) -> list[Occurrence]:
    r"""Check booktabs + vertical rules/``\hline``, ``\resizebox`` tables, and minus signs."""
    doc = context.document
    has_booktabs = "booktabs" in _loaded_packages(context)
    occurrences: list[Occurrence] = []
    regions, _ = environment_regions(doc, _TABLE_ENVS)
    for region in regions:
        cancellation_point()
        occurrences.extend(
            _check_tabular_region(
                doc.text,
                region.command,
                region.start,
                region.end,
                region.commands,
                has_booktabs=has_booktabs,
            )
        )
    for cmd in _body_commands(context):
        if cmd.name == "resizebox" and len(cmd.arguments) >= 3:
            body_arg = cmd.arguments[2].value
            if r"\begin{tabular" in body_arg:
                occurrences.append(
                    Occurrence(
                        cmd.start,
                        r"\resizebox wraps tabular, scaling font sizes inconsistently.",
                        suggestion=(
                            r"Adjust \tabcolsep, column types (tabularx/p{...}), or font size "
                            r"(\small/\footnotesize) instead of \resizebox."
                        ),
                    )
                )
    return sorted(occurrences, key=lambda occ: occ.offset)


def float_caption_placement(context: StyleContext) -> list[Occurrence]:
    r"""Check conventional caption placement in figures (below) and tables (above) (``STY312``)."""
    doc = context.document
    occurrences: list[Occurrence] = []
    table_regions, _ = environment_regions(doc, frozenset({"table", "table*"}))
    for region in table_regions:
        caption_pos = next((c.start for c in region.commands if c.name == "caption"), None)
        body_pos = next(
            (
                c.start
                for c in region.commands
                if c.name == "begin" and c.arguments and c.arguments[0].value.strip() in _TABLE_ENVS
            ),
            None,
        )
        if caption_pos is not None and body_pos is not None and caption_pos > body_pos:
            occurrences.append(
                Occurrence(
                    caption_pos,
                    "Table caption appears below the tabular body; publication convention places "
                    "table captions above the table.",
                    suggestion=r"Move \caption above \begin{tabular} (and keep \label after it).",
                )
            )
    figure_regions, _ = environment_regions(doc, frozenset({"figure", "figure*"}))
    for region in figure_regions:
        caption_pos = next((c.start for c in region.commands if c.name == "caption"), None)
        graphic_pos = next(
            (
                c.start
                for c in region.commands
                if c.name == "includegraphics"
                or (
                    c.name == "begin"
                    and c.arguments
                    and c.arguments[0].value.strip() == "tikzpicture"
                )
            ),
            None,
        )
        if caption_pos is not None and graphic_pos is not None and caption_pos < graphic_pos:
            occurrences.append(
                Occurrence(
                    caption_pos,
                    "Figure caption appears above the graphic; publication convention places "
                    "figure captions below the figure.",
                    suggestion=r"Move \caption below the figure (keeping \label after it).",
                )
            )
    return sorted(occurrences, key=lambda occ: occ.offset)


def heading_hierarchy(context: StyleContext) -> list[Occurrence]:
    r"""Detect skipped heading levels such as ``\section`` to ``\subsubsection`` (``STY313``)."""
    occurrences: list[Occurrence] = []
    prev_depth: int | None = None
    prev_name = ""
    for cmd in _body_commands(context):
        depth = HEADING_DEPTHS.get(cmd.name)
        if depth is None:
            continue
        if prev_depth is not None and depth > prev_depth + 1:
            occurrences.append(
                Occurrence(
                    cmd.start,
                    f"Heading level skipped from \\{prev_name} to \\{cmd.name}; skipped heading "
                    "levels break document outline and PDF/UA-2 accessibility hierarchy.",
                    suggestion="Use consecutive heading levels without skipping intermediate ones.",
                    details={"previous": prev_name, "current": cmd.name},
                )
            )
        prev_depth = depth
        prev_name = cmd.name
    return occurrences


def long_url_wrapping(context: StyleContext) -> list[Occurrence]:
    r"""Flag long literal URLs (>60 chars) when ``xurl`` or ``breakurl`` is not loaded."""
    packages = _loaded_packages(context)
    if packages & {"xurl", "breakurl"}:
        return []
    doc = context.document
    occurrences: list[Occurrence] = []
    seen_offsets: set[int] = set()
    for segment in doc.segments:
        source = doc.graph.sources.get(segment.path)
        if source is None:
            continue
        scan = source_regions(source.text)
        comment_spans = [(r.start, r.end) for r in scan.regions if r.kind == "comment"]
        prot_spans = list(protected_spans(source.text, scan).spans)
        source_end = segment.source_start + (segment.end - segment.start)
        for match in _URL_ARG_RE.finditer(source.text):
            pos = match.start()
            if not (segment.source_start <= pos < source_end):
                continue
            if _in_any_span(pos, comment_spans) or any(s < pos < e for s, e in prot_spans):
                continue
            offset = segment.start + (pos - segment.source_start)
            if offset < doc.body_start or offset in seen_offsets:
                continue
            target = match.group(1).strip()
            if len(target) > _LONG_URL_LIMIT and ("http://" in target or "https://" in target):
                seen_offsets.add(offset)
                occurrences.append(
                    Occurrence(
                        offset,
                        f"Long URL ({len(target)} chars) without xurl/breakurl may overflow.",
                        suggestion=r"Load \usepackage{xurl} before hyperref for clean URL breaks.",
                        details={"length": len(target)},
                    )
                )
    return sorted(occurrences, key=lambda occ: occ.offset)


def _exempt_newline_spans(context: StyleContext) -> list[tuple[int, int]]:
    r"""Return spans where ``\\`` line breaks are normal (tables, math, poetry, alignment)."""
    regions, _ = environment_regions(context.document, _PROSE_NEWLINE_EXEMPT_ENVS)
    spans = [(r.start, r.end) for r in regions]
    spans.extend(
        (cmd.arguments[0].start, cmd.arguments[-1].end)
        for cmd in context.document.commands
        if cmd.name in {"title", "author", "institute", "affiliation", "address"} and cmd.arguments
    )
    return spans


def _in_any_span(offset: int, spans: list[tuple[int, int]]) -> bool:
    """Return whether ``offset`` lies inside any ``(start, end)`` span."""
    return any(start <= offset < end for start, end in spans)


def editorial_misc(context: StyleContext) -> list[Occurrence]:
    r"""Space before ``\label``, prose ``\\``, footnote punctuation, and missing ``T1``."""
    doc = context.document
    occurrences: list[Occurrence] = []
    exempt_spans = _exempt_newline_spans(context)
    body_start = doc.body_start
    for cmd in _body_commands(context):
        if cmd.name == "label" and cmd.start > body_start:
            prev = doc.text[cmd.start - 1]
            if prev in {" ", "\t"} and not context.comment_between(cmd.start - 1, cmd.start):
                occurrences.append(
                    Occurrence(
                        cmd.start,
                        r"Whitespace before \label may introduce an extra space or bad break.",
                        suggestion=r"Attach \label directly after the token or end line with %.",
                    )
                )
        elif cmd.name == "\\" and not _in_any_span(cmd.start, exempt_spans):
            occurrences.append(
                Occurrence(
                    cmd.start,
                    r"Manual \\ line break in body prose; use a blank line for a new paragraph.",
                    suggestion="Replace prose \\\\ with a blank line between paragraphs.",
                )
            )
    body_text = doc.text[body_start:]
    before_matches = list(_FOOTNOTE_BEFORE_PUNCT.finditer(body_text))
    after_matches = list(_FOOTNOTE_AFTER_PUNCT.finditer(body_text))
    if before_matches and after_matches:
        rarer = before_matches if len(before_matches) <= len(after_matches) else after_matches
        occurrences.append(
            Occurrence(
                body_start + rarer[0].start(),
                f"Inconsistent footnote punctuation placement ({len(after_matches)} after vs "
                f"{len(before_matches)} before punctuation).",
                suggestion="Place footnotes consistently relative to punctuation.",
            )
        )
    packages = _loaded_packages(context)
    has_unicode_font = bool(packages & {"fontspec", "unicode-math"})
    has_t1 = any(
        cmd.name in PACKAGE_COMMANDS
        and "fontenc" in (first_argument_names(cmd) or ())
        and any("T1" in opt.value for opt in cmd.options)
        for cmd in doc.commands
    )
    needs_t1 = "inputenc" in packages or any(ord(ch) > 127 for ch in body_text)
    if needs_t1 and not has_unicode_font and not has_t1:
        docclass = next((c for c in doc.commands if c.name == "documentclass"), None)
        if docclass is not None:
            occurrences.append(
                Occurrence(
                    docclass.start,
                    r"No \usepackage[T1]{fontenc} found (needed under pdfLaTeX for proper "
                    "copy-paste and hyphenation of accented words).",
                    suggestion=r"Add \usepackage[T1]{fontenc} under pdfLaTeX.",
                )
            )
    return sorted(occurrences, key=lambda occ: occ.offset)
