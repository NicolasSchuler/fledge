r"""Optional style suggestions about the manuscript sources: the ``STY`` family.

A suggestion is advice the author may decline. It never changes the outcome or the exit
code, it runs only when a selector other than ``ALL`` selects its code, family or prefix,
and a ``% fledge: ignore CODE`` comment silences one occurrence. This module runs the
selected checks over one expanded document and owns the smallest of them:

``style_obsolete``     obsolete packages and driver options, obsolete commands (``STY1xx``)
``style_references``   unused labels, doubled reference names, ``\ref`` to equations (``STY2xx``)
``style_typography``   ties, "et al.", ranges, quotes, ellipses, footnotes, citations (``STY3xx``)
this module            float placement (``STY103``, ``STY104``), spelling variants
                       (``STY401``) and accessibility metadata (``STY501``)

Every check reads the literal source without executing TeX, so a suggestion may be wrong
where macros change what the source means.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Collection

from ...core.cancellation import cancellation_point
from ...core.findings import Finding
from ...core.rules.rules import BY_CODE
from ...tex.expanded_document import ExpandedDocument, environment_regions
from ...tex.literal_metadata import accessibility_metadata
from ...tex.manuscript_vocabulary import FLOAT_ENVIRONMENTS
from .academic_prose import (
    abbreviation_spacing,
    acronym_hygiene,
    crossref_naming,
    latin_abbreviations,
)
from .editorial import (
    author_year_citations,
    duplicate_words_and_cite_keys,
    editorial_misc,
    float_caption_placement,
    font_switch_arguments,
    heading_hierarchy,
    long_url_wrapping,
    math_operators_and_ellipses,
    table_hygiene,
)
from .obsolete import obsolete_commands, obsolete_packages
from .references import doubled_reference_names, equation_references, unused_labels
from .support import (
    Occurrence,
    StyleContext,
    not_checked_finding,
    occurrence_findings,
    unread_document_reasons,
)
from .typography import (
    consecutive_citations,
    ellipses,
    et_al_spacing,
    hyphen_ranges,
    spaced_footnotes,
    straight_quotes,
    untied_references,
)

# Spelling pairs: two spellings of one term, each with its inflected forms. British and
# American spellings, and the open and closed compound, mixed in one document read as
# carelessness. Keep the list short and unambiguous: "analyses" is left out, because it
# is also the plural of "analysis" in both spellings.
_SPELLING_PAIRS = (
    ("behaviour", r"behaviours?|behavioural(?:ly)?", "behavior", r"behaviors?|behavioral(?:ly)?"),
    ("modelling", r"modell(?:ing|ed|er|ers)", "modeling", r"model(?:ing|ed|er|ers)"),
    ("analyse", r"analys(?:e|ed|ing)", "analyze", r"analyz(?:e|es|ed|ing)"),
    ("colour", r"colours?|coloured|colouring", "color", r"colors?|colored|coloring"),
    ("centre", r"centres?|centred", "center", r"centers?|centered"),
    ("labelled", r"labell(?:ed|ing)", "labeled", r"label(?:ed|ing)"),
    (
        "optimise",
        r"optimis(?:e|es|ed|ing|ation|ations|er)",
        "optimize",
        r"optimiz(?:e|es|ed|ing|ation|ations|er)",
    ),
    ("normalise", r"normalis(?:e|es|ed|ing|ation)", "normalize", r"normaliz(?:e|es|ed|ing|ation)"),
    (
        "generalise",
        r"generalis(?:e|es|ed|ing|ation)",
        "generalize",
        r"generaliz(?:e|es|ed|ing|ation)",
    ),
    (
        "regularise",
        r"regularis(?:e|es|ed|ing|ation)",
        "regularize",
        r"regulariz(?:e|es|ed|ing|ation)",
    ),
    ("visualise", r"visualis(?:e|es|ed|ing|ation)", "visualize", r"visualiz(?:e|es|ed|ing|ation)"),
    (
        "characterise",
        r"characteris(?:e|es|ed|ing|ation)",
        "characterize",
        r"characteriz(?:e|es|ed|ing|ation)",
    ),
    (
        "parameterise",
        r"parameteris(?:e|es|ed|ing|ation)",
        "parameterize",
        r"parameteriz(?:e|es|ed|ing|ation)",
    ),
    ("summarise", r"summaris(?:e|es|ed|ing)", "summarize", r"summariz(?:e|es|ed|ing)"),
    (
        "initialise",
        r"initialis(?:e|es|ed|ing|ation)",
        "initialize",
        r"initializ(?:e|es|ed|ing|ation)",
    ),
    (
        "standardise",
        r"standardis(?:e|es|ed|ing|ation)",
        "standardize",
        r"standardiz(?:e|es|ed|ing|ation)",
    ),
    ("minimise", r"minimis(?:e|es|ed|ing|ation)", "minimize", r"minimiz(?:e|es|ed|ing|ation)"),
    ("maximise", r"maximis(?:e|es|ed|ing|ation)", "maximize", r"maximiz(?:e|es|ed|ing|ation)"),
    ("data set", r"data[\s~]+sets?", "dataset", r"datasets?"),
)
_HYPHENATED_COMPOUND = re.compile(r"(?<![\\\w-])([A-Za-z]{2,16})-([A-Za-z]{2,16})(?![\w-])")
_CLOSED_WORD = re.compile(r"(?<![\\\w-])([A-Za-z]{4,32})(?![\w-])")
# Distinct-meaning hyphenated vs closed word pairs never treated as spelling variants.
_EXCLUDED_COMPOUND_PAIRS = frozenset(
    {
        "co-op",
        "de-sert",
        "pre-sent",
        "pro-ject",
        "re-call",
        "re-cite",
        "re-count",
        "re-cover",
        "re-create",
        "re-dress",
        "re-fine",
        "re-form",
        "re-fuse",
        "re-lay",
        "re-lease",
        "re-mark",
        "re-move",
        "re-pair",
        "re-place",
        "re-ply",
        "re-press",
        "re-search",
        "re-sent",
        "re-serve",
        "re-sign",
        "re-solve",
        "re-sort",
        "re-store",
        "re-treat",
        "re-turn",
        "sub-ject",
    }
)


def _word(pattern: str) -> re.Pattern[str]:
    """Compile a spelling pattern as a whole word, in any case, never a command name."""
    return re.compile(rf"(?<![\\\w])(?:{pattern})(?!\w)", re.IGNORECASE)


_SPELLING_PATTERNS = tuple(
    (first, _word(first_pattern), second, _word(second_pattern))
    for first, first_pattern, second, second_pattern in _SPELLING_PAIRS
)


def _here_only_floats(context: StyleContext) -> list[Occurrence]:
    r"""Find figures and tables whose placement option is ``h`` alone.

    Args:
        context: The document.

    Returns:
        One occurrence per float, at its ``\begin``.
    """
    return [
        Occurrence(
            command.start,
            f"The {command.arguments[0].value.strip()} is placed with [h] alone; LaTeX turns "
            "that into [ht] when the float does not fit, and may then move it far away.",
            suggestion="Use [htbp], or leave the placement to LaTeX.",
        )
        for command in context.document.commands
        if command.name == "begin"
        and command.arguments
        and command.arguments[0].value.strip() in FLOAT_ENVIRONMENTS
        and command.options
        and command.options[0].value.strip() == "h"
    ]


def _centered_floats(context: StyleContext) -> list[Occurrence]:
    r"""Find center environments inside figures and tables, where ``\centering`` is meant.

    Args:
        context: The document.

    Returns:
        One occurrence per center environment, at its ``\begin``.
    """
    regions, _ = environment_regions(context.document, FLOAT_ENVIRONMENTS)
    return [
        Occurrence(
            command.start,
            f"A center environment inside a {region.kind} adds vertical space above and "
            "below its content.",
            suggestion=r"Use \centering at the start of the float instead.",
        )
        for region in regions
        for command in region.commands
        if command.begins("center")
    ]


def _hyphenated_vs_closed_variants(prose: str) -> list[Occurrence]:
    """Find hyphenated compounds (``pre-trained``) mixed with their closed form (``pretrained``)."""
    hyphen_offsets: dict[str, list[int]] = {}
    for match in _HYPHENATED_COMPOUND.finditer(prose):
        token = match.group().lower()
        if token in _EXCLUDED_COMPOUND_PAIRS:
            continue
        hyphen_offsets.setdefault(token, []).append(match.start())
    if not hyphen_offsets:
        return []
    cancellation_point()
    needed_closed = {h.replace("-", "") for h in hyphen_offsets}
    closed_offsets: dict[str, list[int]] = {}
    for match in _CLOSED_WORD.finditer(prose):
        word = match.group(1).lower()
        if word in needed_closed:
            closed_offsets.setdefault(word, []).append(match.start())
    occurrences: list[Occurrence] = []
    for hyphenated, h_offsets in sorted(hyphen_offsets.items()):
        cancellation_point()
        closed = hyphenated.replace("-", "")
        c_offsets = closed_offsets.get(closed)
        if not c_offsets:
            continue
        rarer = h_offsets if len(h_offsets) < len(c_offsets) else c_offsets
        occurrences.append(
            Occurrence(
                rarer[0],
                f"Both {hyphenated!r} ({len(h_offsets)}) and {closed!r} "
                f"({len(c_offsets)}) occur; one spelling reads more consistently.",
                suggestion=f"Use either {hyphenated!r} or {closed!r} throughout.",
                details={hyphenated: len(h_offsets), closed: len(c_offsets)},
            )
        )
    return occurrences


def _spelling_variants(context: StyleContext) -> list[Occurrence]:
    """Find terms spelled in two ways in one document, such as behaviour and behavior.

    Args:
        context: The document.

    Returns:
        One occurrence per pair found in both spellings, at the first use of the rarer one.
    """
    prose = context.prose
    occurrences = []
    for first, first_pattern, second, second_pattern in _SPELLING_PATTERNS:
        cancellation_point()
        first_offsets = [match.start() for match in first_pattern.finditer(prose)]
        second_offsets = [match.start() for match in second_pattern.finditer(prose)]
        if not first_offsets or not second_offsets:
            continue
        rarer = first_offsets if len(first_offsets) < len(second_offsets) else second_offsets
        occurrences.append(
            Occurrence(
                rarer[0],
                f"Both {first!r} ({len(first_offsets)}) and {second!r} "
                f"({len(second_offsets)}) occur; one spelling reads more consistently.",
                suggestion=f"Use either {first!r} or {second!r} throughout.",
                details={first: len(first_offsets), second: len(second_offsets)},
            )
        )
    occurrences.extend(_hyphenated_vs_closed_variants(prose))
    return sorted(occurrences, key=lambda occurrence: occurrence.offset)


def _accessibility_metadata(context: StyleContext) -> list[Occurrence]:
    r"""Report a ``\DocumentMetadata`` declaration that lacks a language or tagging, if any.

    Args:
        context: The document.

    Returns:
        One occurrence when something is missing; none when the declaration is complete or
        could not be read.
    """
    metadata = accessibility_metadata(context.document)
    if not metadata.missing or metadata.offset is None:
        return []
    return [
        Occurrence(
            metadata.offset,
            "The document does not ask LaTeX for a tagged PDF with a language; missing: "
            + ", ".join(metadata.missing)
            + ".",
            suggestion=r"Before \documentclass, write \DocumentMetadata{lang=en, "
            "pdfstandard=ua-2, tagging=on} with the document's language, and build with a "
            "current LaTeX release.",
            details={"missing": metadata.missing},
        )
    ]


StyleCheck = Callable[[StyleContext], list[Occurrence]]
# Every style suggestion by code, in reporting order.
_CHECKS: dict[str, StyleCheck] = {
    "STY101": obsolete_packages,
    "STY102": obsolete_commands,
    "STY103": _here_only_floats,
    "STY104": _centered_floats,
    "STY201": unused_labels,
    "STY202": doubled_reference_names,
    "STY203": equation_references,
    "STY204": author_year_citations,
    "STY301": untied_references,
    "STY302": et_al_spacing,
    "STY303": hyphen_ranges,
    "STY304": straight_quotes,
    "STY305": ellipses,
    "STY306": spaced_footnotes,
    "STY307": consecutive_citations,
    "STY308": duplicate_words_and_cite_keys,
    "STY309": font_switch_arguments,
    "STY310": math_operators_and_ellipses,
    "STY311": table_hygiene,
    "STY312": float_caption_placement,
    "STY313": heading_hierarchy,
    "STY314": long_url_wrapping,
    "STY315": editorial_misc,
    "STY316": abbreviation_spacing,
    "STY401": _spelling_variants,
    "STY404": acronym_hygiene,
    "STY405": crossref_naming,
    "STY406": latin_abbreviations,
    "STY501": _accessibility_metadata,
}
STYLE_CODES = tuple(_CHECKS)


def style_suggestions(
    document: ExpandedDocument,
    selected: Collection[str],
    *,
    output_drivers_checked: bool = False,
    document_metadata_checked: bool = False,
) -> list[Finding]:
    """Run the selected style suggestions over one expanded document.

    Args:
        document: The expanded document.
        selected: The codes of the suggestions to run; other codes are ignored.
        output_drivers_checked: Whether the output driver policy (``MAN018``) runs, which
            then reports driver options and psfig instead of ``STY101``.
        document_metadata_checked: Whether the accessibility metadata policy (``MAN019``)
            runs, which then replaces ``STY501``.

    Returns:
        The suggestions, by code and then in source order. When the document's commands
        could not be read, one inconclusive finding per selected suggestion says so instead.
    """
    codes = [
        code
        for code in _CHECKS
        if code in selected and not (code == "STY501" and document_metadata_checked)
    ]
    unread = unread_document_reasons(document)
    if unread:
        return [not_checked_finding(document, BY_CODE[code].name, unread) for code in codes]
    context = StyleContext(document)
    findings: list[Finding] = []
    for code in codes:
        check = _CHECKS[code]
        if code == "STY101":
            occurrences = obsolete_packages(context, drivers=not output_drivers_checked)
        else:
            occurrences = check(context)
        findings.extend(occurrence_findings(document, BY_CODE[code].name, occurrences))
    return findings
