r"""Deterministic `.bib` hygiene checks: TeX escapes, authors, ISBN/ISSN, fields and ordering.

Owns:
- ``BIB114`` (``bibliography.tex_escapes``): unescaped ``&``, ``%``, ``#``, ``_`` in literal
  text fields and raw non-ASCII UTF-8 bytes under classic 8-bit BibTeX.
- ``BIB115`` (``bibliography.author_syntax``): malformed ``author``/``editor`` lists
  (literal ``et al.``, semicolon/ampersand separators, dangling ``and``, comma-separated
  multiple authors without ``and``, unbraced corporate/organizational names).
- ``BIB116`` (``bibliography.identifiers``): ISBN-10, ISBN-13, and ISSN checksums.
- ``BIB117`` (``bibliography.field_hygiene``): placeholder/invalid years, quoted 3-letter
  months, empty fields, single-hyphen numeric page ranges, over-braced whole titles, and
  reference-manager bloat fields.
- ``BIB118`` (``bibliography.bibtex_ordering``): classic BibTeX single-pass ``crossref``
  parent-before-child and ``@string`` use-before-define violations.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence

from ...core.findings import EvidenceKind, Finding
from ...core.options.bibliography_options import BibliographyOptions
from ...core.options.bibliography_transform_options import is_manager_bloat_field
from ...tex.bibtex_syntax import (
    BibDocument,
    Declaration,
    Entry,
    field_literal,
    plain_literal,
)
from ...tex.citation_graph import Uncertainty
from ._results import ResultCollector, SummarySpec, item_finding, located_finding
from .index import LocatedEntry
from .styles import MONTH_MACROS

_TEXT_ESCAPE_FIELDS = frozenset(
    {
        "title",
        "booktitle",
        "journal",
        "journaltitle",
        "publisher",
        "author",
        "editor",
        "organization",
        "institution",
        "school",
        "series",
        "address",
        "location",
        "note",
        "howpublished",
    }
)
_UNESCAPED_SPECIAL = re.compile(r"(?<!\\)(?:\\\\)*([&%#_])")
_INLINE_MATH = re.compile(r"\$[^$]*\$|\\\([^)]*\\\)")
_URL_COMMAND = re.compile(r"\\(?:url|href|nolinkurl|path)\s*\{[^{}]*\}")
_ID_SPLIT = re.compile(r"[,;/]+|\s+")
_ET_AL = re.compile(r"\bet\s+al\.?\b", re.IGNORECASE)
_DANGLING_AND = re.compile(r"^\s*and\b|\band\s*$|\band\s+and\b", re.IGNORECASE)
_NAME_SUFFIX = frozenset({"jr", "jr.", "sr", "sr.", "ii", "iii", "iv", "v", "phd", "md"})
_ORG_KEYWORDS = frozenset(
    {
        "organization",
        "organisation",
        "institute",
        "university",
        "association",
        "society",
        "committee",
        "consortium",
        "foundation",
        "department",
        "ministry",
        "commission",
        "council",
        "bureau",
        "agency",
        "laboratory",
        "laboratories",
        "corporation",
        "consortia",
        "team",
        "working group",
        "task force",
    }
)
_PLACEHOLDER_YEAR = re.compile(
    r"\b(?:to\s+appear|in\s+press|forthcoming|submitted|tbd|xxxx|20\d[x?]|19\d[x?])\b",
    re.IGNORECASE,
)
_EDTF_DATE = re.compile(r"^\d{4}(?:-\d{2}(?:-\d{2})?)?(?:/\d{4}(?:-\d{2}(?:-\d{2})?)?)?$")
_SINGLE_HYPHEN_PAGES = re.compile(r"^\s*[A-Za-z]*\d+\s*-\s*[A-Za-z]*\d+\s*$")


def _crossref_order_findings(documents: Sequence[BibDocument]) -> list[Finding]:
    """Flag classic BibTeX ``crossref`` entries whose target appears earlier in the files."""
    seen_entries: dict[str, tuple[BibDocument, Entry]] = {}
    findings: list[Finding] = []
    for document in documents:
        if not document.valid:
            continue
        for entry in document.entries:
            for bib_field in entry.fields_named("crossref"):
                target = plain_literal(bib_field)
                if target is None:
                    continue
                target_key = target.strip()
                if target_key in seen_entries:
                    parent_doc, parent_entry = seen_entries[target_key]
                    findings.append(
                        located_finding(
                            document,
                            "bibliography.bibtex_ordering",
                            f"Entry {entry.key!r} cross-references {target_key!r}, which appears "
                            f"earlier at {parent_doc.path}:{parent_doc.line(parent_entry.start)}; "
                            "classic BibTeX requires crossref parents after their children.",
                            bib_field.start,
                            severity="warning",
                            suggestion=(
                                f"Move {target_key!r} after {entry.key!r} in the .bib file "
                                "(or use biblatex/Biber)."
                            ),
                            details={
                                "kind": "crossref_order",
                                "entry": entry.key,
                                "target": target_key,
                            },
                        )
                    )
            seen_entries.setdefault(entry.key, (document, entry))
    return findings


def _string_order_for_field(
    document: BibDocument,
    bib_field,
    all_strings: set[str],
    defined: set[str],
    entry_key: str | None = None,
) -> list[Finding]:
    """Flag any ``@string`` macro in ``bib_field`` used before its definition."""
    findings: list[Finding] = []
    for atom in bib_field.atoms:
        if atom.kind != "macro":
            continue
        macro = atom.value.lower()
        if macro not in all_strings or macro in defined:
            continue
        who = f"Entry {entry_key!r} uses" if entry_key else "Declaration uses"
        details: dict[str, object] = {"kind": "string_order", "macro": atom.value}
        if entry_key:
            details["entry"] = entry_key
        findings.append(
            located_finding(
                document,
                "bibliography.bibtex_ordering",
                f"{who} @string macro {atom.value!r} before its definition; "
                "classic BibTeX is single-pass.",
                bib_field.start,
                severity="warning",
                suggestion="Move @string definitions before their first use.",
                details=details,
            )
        )
    return findings


def _string_order_findings(documents: Sequence[BibDocument]) -> list[Finding]:
    """Flag classic BibTeX ``@string`` macros used before they are defined."""
    all_strings = {
        bib_field.name
        for doc in documents
        if doc.valid
        for rec in doc.records
        if isinstance(rec, Declaration) and rec.kind == "string"
        for bib_field in rec.fields
    }
    defined: set[str] = set(MONTH_MACROS)
    findings: list[Finding] = []
    for document in documents:
        if not document.valid:
            continue
        for record in document.records:
            if isinstance(record, Declaration) and record.kind == "string":
                for bib_field in record.fields:
                    findings.extend(
                        _string_order_for_field(document, bib_field, all_strings, defined)
                    )
                    defined.add(bib_field.name)
            elif isinstance(record, Entry):
                for bib_field in record.fields:
                    findings.extend(
                        _string_order_for_field(
                            document, bib_field, all_strings, defined, entry_key=record.key
                        )
                    )
    return findings


def ordering_findings(
    documents: Sequence[BibDocument], *, is_biblatex: bool = False
) -> list[Finding]:
    """Check classic BibTeX single-pass ordering rules (``BIB118``)."""
    if is_biblatex:
        return []
    return [*_crossref_order_findings(documents), *_string_order_findings(documents)]


def _unescaped_specials_in_text(value: str) -> list[str]:
    """Return distinct unescaped TeX specials (``&``, ``%``, ``#``, ``_``) outside math/URLs."""
    masked = _URL_COMMAND.sub(" ", value)
    masked = _INLINE_MATH.sub(" ", masked)
    return sorted({match.group(1) for match in _UNESCAPED_SPECIAL.finditer(masked)})


def _raw_field_text(bib_field) -> str | None:
    """Return raw text of literal string atoms in ``bib_field`` without rejecting backslashes."""
    parts: list[str] = []
    for atom in bib_field.atoms:
        if atom.kind in {"literal", "number"}:
            parts.append(atom.value)
        else:
            return None
    return "".join(parts) if parts else None


def _tex_escape_issues(entry: Entry, *, classic_bibtex: bool) -> list[dict[str, object]]:
    """Inspect literal text fields of ``entry`` for unescaped TeX specials or non-ASCII bytes."""
    issues: list[dict[str, object]] = []
    for bib_field in entry.fields:
        if bib_field.name not in _TEXT_ESCAPE_FIELDS:
            continue
        literal = _raw_field_text(bib_field)
        if literal is None:
            continue
        specials = _unescaped_specials_in_text(literal)
        if specials:
            issues.append(
                {
                    "field": bib_field.name,
                    "reason": f"unescaped TeX special character(s): {', '.join(specials)}",
                }
            )
        if classic_bibtex and any(ord(ch) > 127 for ch in literal):
            issues.append(
                {
                    "field": bib_field.name,
                    "reason": "raw non-ASCII UTF-8 character(s) under classic 8-bit BibTeX",
                }
            )
    return issues


def _has_unbraced_separator(value: str, chars: str) -> bool:
    """Return whether any character in ``chars`` appears at brace depth 0."""
    depth = 0
    for index, ch in enumerate(value):
        if ch == "{" and (index == 0 or value[index - 1] != "\\"):
            depth += 1
        elif ch == "}" and (index == 0 or value[index - 1] != "\\"):
            depth = max(0, depth - 1)
        elif depth == 0 and ch in chars and (index == 0 or value[index - 1] != "\\"):
            return True
    return False


def _looks_like_unbraced_org(part: str) -> bool:
    """Return whether a single top-level author segment looks like an unbraced corporate author."""
    stripped = part.strip()
    if not stripped or (stripped.startswith("{") and stripped.endswith("}")):
        return False
    if "," in stripped:
        return False
    lowered = stripped.casefold()
    words = lowered.split()
    if len(words) < 2:
        return False
    return any(kw in lowered if " " in kw else kw in words for kw in _ORG_KEYWORDS)


def _split_top_level(value: str, sep: str, *, word: bool = False) -> list[str]:
    """Split ``value`` on ``sep`` only at brace depth 0."""
    pattern = re.compile(rf"\s+{re.escape(sep)}\s+", re.IGNORECASE) if word else None
    parts: list[str] = []
    depth = 0
    start = 0
    idx = 0
    while idx < len(value):
        ch = value[idx]
        if ch == "{" and (idx == 0 or value[idx - 1] != "\\"):
            depth += 1
        elif ch == "}" and (idx == 0 or value[idx - 1] != "\\"):
            depth = max(0, depth - 1)
        elif depth == 0:
            if pattern is not None:
                match = pattern.match(value, idx)
                if match:
                    parts.append(value[start : match.start()])
                    start = idx = match.end()
                    continue
            elif ch == sep:
                parts.append(value[start:idx])
                start = idx + 1
        idx += 1
    parts.append(value[start:])
    return parts


def _author_field_issues(name: str, value: str) -> list[dict[str, object]]:
    """Check one literal ``author`` or ``editor`` value for BibTeX name-list errors."""
    issues: list[dict[str, object]] = []
    if _ET_AL.search(value):
        issues.append({"field": name, "reason": "uses literal 'et al.' instead of 'and others'"})
    if _has_unbraced_separator(value, ";&"):
        issues.append(
            {"field": name, "reason": "uses ';' or '&' instead of 'and' to separate authors"}
        )
    if _DANGLING_AND.search(value):
        issues.append({"field": name, "reason": "has dangling or consecutive 'and' separator"})
    for part in _split_top_level(value, "and", word=True):
        comma_parts = [seg.strip() for seg in _split_top_level(part, ",") if seg.strip()]
        non_suffix = [seg for seg in comma_parts if seg.casefold() not in _NAME_SUFFIX]
        if len(comma_parts) >= 3 and len(non_suffix) >= 3:
            issues.append(
                {
                    "field": name,
                    "reason": "comma-separated author list appears to be missing 'and'",
                }
            )
            break
        if _looks_like_unbraced_org(part):
            issues.append(
                {
                    "field": name,
                    "reason": "multi-word organizational author is not wrapped in {...}",
                }
            )
            break
    return issues


def _is_ascii_digits(text: str) -> bool:
    """Return whether every character in ``text`` is an ASCII decimal digit ``0``-``9``."""
    return bool(text) and text.isascii() and text.isdigit()


def _valid_isbn10(digits: str) -> bool:
    """Return whether a 10-character ISBN-10 string satisfies its mod-11 checksum."""
    if len(digits) != 10 or not _is_ascii_digits(digits[:9]) or digits[9] not in "0123456789Xx":
        return False
    total = sum((10 - idx) * int(ch) for idx, ch in enumerate(digits[:9]))
    check = 10 if digits[9] in "Xx" else int(digits[9])
    return (total + check) % 11 == 0


def _valid_isbn13(digits: str) -> bool:
    """Return whether a 13-digit ISBN-13 string satisfies its mod-10 checksum."""
    if len(digits) != 13 or not _is_ascii_digits(digits) or not digits.startswith(("978", "979")):
        return False
    total = sum((1 if idx % 2 == 0 else 3) * int(ch) for idx, ch in enumerate(digits[:12]))
    return (10 - (total % 10)) % 10 == int(digits[12])


def _valid_issn(digits: str) -> bool:
    """Return whether an 8-character ISSN string satisfies its mod-11 checksum."""
    if len(digits) != 8 or not _is_ascii_digits(digits[:7]) or digits[7] not in "0123456789Xx":
        return False
    total = sum((8 - idx) * int(ch) for idx, ch in enumerate(digits[:7]))
    check = 10 if digits[7] in "Xx" else int(digits[7])
    return (total + check) % 11 == 0


def _split_identifiers(raw: str) -> list[str]:
    """Split multi-identifier ISBN/ISSN fields (comma/semicolon/whitespace separated)."""
    if "," in raw or ";" in raw or "/" in raw:
        parts = [item.strip() for item in re.split(r"[,;/]+", raw) if item.strip()]
        return parts or [raw.strip()]
    # Space-separated distinct identifiers (e.g. "978-0-306-40615-7 0-306-40615-2").
    space_parts = raw.strip().split()
    if len(space_parts) > 1 and all(
        len(re.sub(r"-+", "", part)) in {8, 10, 13} for part in space_parts
    ):
        return space_parts
    return [raw.strip()]


def _check_single_identifier(field_name: str, token: str) -> dict[str, object] | None:
    """Validate one ISBN or ISSN token and return an issue dict or ``None``."""
    cleaned = re.sub(r"[\s-]+", "", token)
    if field_name == "issn":
        return (
            None
            if _valid_issn(cleaned)
            else {"field": "issn", "reason": f"invalid ISSN checksum ({token})"}
        )
    if len(cleaned) == 10:
        return (
            None
            if _valid_isbn10(cleaned)
            else {"field": "isbn", "reason": f"invalid ISBN-10 checksum ({token})"}
        )
    if len(cleaned) == 13:
        return (
            None
            if _valid_isbn13(cleaned)
            else {"field": "isbn", "reason": f"invalid ISBN-13 checksum ({token})"}
        )
    return {"field": "isbn", "reason": f"malformed ISBN length ({token})"}


def _identifier_issues(entry: Entry) -> list[dict[str, object]]:
    """Validate literal ``isbn`` and ``issn`` fields on ``entry``."""
    issues: list[dict[str, object]] = []
    for bib_field in entry.fields:
        if bib_field.name not in {"isbn", "issn"}:
            continue
        literal = field_literal(bib_field)
        if literal is None or not literal.strip():
            continue
        for token in _split_identifiers(literal):
            issue = _check_single_identifier(bib_field.name, token)
            if issue is not None:
                issues.append(issue)
    return issues


def _is_fully_double_braced(raw: str) -> bool:
    """Return whether a title literal wraps the entire title in one extra ``{...}`` pair."""
    stripped = raw.strip()
    if len(stripped) < 4 or not (stripped.startswith("{") and stripped.endswith("}")):
        return False
    depth = 0
    for idx, ch in enumerate(stripped):
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0 and idx < len(stripped) - 1:
                return False
    return depth == 0 and " " in stripped


def _single_field_hygiene_issue(
    name: str, stripped: str, *, classic_bibtex: bool = True
) -> dict[str, object] | None:
    """Check one non-empty literal field value for hygiene issues."""
    if name == "year" and (
        _PLACEHOLDER_YEAR.search(stripped)
        or (classic_bibtex and not re.fullmatch(r"\d{4}", stripped))
    ):
        return {"field": "year", "reason": f"placeholder or non-4-digit year {stripped!r}"}
    if name == "date" and (
        _PLACEHOLDER_YEAR.search(stripped) or not _EDTF_DATE.fullmatch(stripped)
    ):
        return {"field": "date", "reason": f"placeholder or invalid EDTF date {stripped!r}"}
    if name == "month" and stripped.lower() in MONTH_MACROS:
        macro = stripped.lower()
        return {
            "field": "month",
            "reason": f"quoted/braced month {stripped!r} instead of BibTeX macro {macro}",
        }
    if name == "pages" and classic_bibtex and _SINGLE_HYPHEN_PAGES.fullmatch(stripped):
        return {
            "field": "pages",
            "reason": f"single hyphen in page range {stripped!r} (use -- for en-dash)",
        }
    if name == "title" and _is_fully_double_braced(stripped):
        return {
            "field": "title",
            "reason": "entire title is wrapped in double braces {{...}}, defeating style casing",
        }
    return None


def _field_hygiene_issues(entry: Entry, *, classic_bibtex: bool = True) -> list[dict[str, object]]:
    """Check one entry for placeholder years, quoted months, empty fields, titles and bloat."""
    issues: list[dict[str, object]] = []
    for bib_field in entry.fields:
        name = bib_field.name
        if is_manager_bloat_field(name):
            issues.append({"field": name, "reason": f"reference-manager bloat field {name!r}"})
            continue
        literal = field_literal(bib_field)
        if literal is None:
            continue
        stripped = literal.strip()
        if not stripped:
            issues.append({"field": name, "reason": f"empty field {name!r}"})
            continue
        problem = _single_field_hygiene_issue(name, stripped, classic_bibtex=classic_bibtex)
        if problem is not None:
            issues.append(problem)
    return issues


def _record_hygiene(
    rule: str,
    description: str,
    references: Sequence[LocatedEntry],
    uncertainties: Sequence[Uncertainty],
    results: ResultCollector,
    evaluator,
    *,
    evidence: EvidenceKind = EvidenceKind.DERIVED,
) -> None:
    """Run one entry-level hygiene check over ``references`` and append summary + item findings."""
    findings: list[Finding] = []
    for reference in references:
        problems = evaluator(reference)
        if not problems:
            continue
        reasons = "; ".join(f"{item['field']}: {item['reason']}" for item in problems[:3])
        findings.append(
            item_finding(
                rule,
                f"Entry {reference.entry.key!r} has hygiene issue(s): {reasons}.",
                "failed",
                reference=reference,
                severity="warning",
                evidence=evidence,
                details={"issues": problems},
            )
        )
    results.summarize(
        SummarySpec(rule, description),
        findings,
        len(references),
        list(uncertainties),
    )


def check_hygiene_fields(
    documents: Sequence[BibDocument],
    references: Sequence[LocatedEntry],
    uncertainties: Sequence[Uncertainty],
    options: BibliographyOptions,
    results: ResultCollector,
    *,
    bibtex_styles: Mapping[str, bool],
    declared_order: Sequence[str] | None = None,
) -> None:
    """Run enabled bibliography hygiene checks (``BIB114``-``BIB118``)."""
    if options.check_tex_escapes:
        _record_hygiene(
            "tex_escapes",
            "TeX escape and classic-BibTeX encoding hygiene",
            references,
            uncertainties,
            results,
            lambda ref: _tex_escape_issues(
                ref.entry, classic_bibtex=bibtex_styles.get(ref.document.path, False)
            ),
        )
    if options.check_author_syntax:
        _record_hygiene(
            "author_syntax",
            "Author and editor list syntax",
            references,
            uncertainties,
            results,
            lambda ref: [
                issue
                for name in ("author", "editor")
                for bib_field in ref.entry.fields_named(name)
                if (val := field_literal(bib_field)) is not None
                for issue in _author_field_issues(name, val)
            ],
            evidence=EvidenceKind.HEURISTIC,
        )
    if options.check_identifiers:
        _record_hygiene(
            "identifiers",
            "ISBN-10, ISBN-13 and ISSN checksum validation",
            references,
            uncertainties,
            results,
            lambda ref: _identifier_issues(ref.entry),
        )
    if options.check_field_hygiene:
        _record_hygiene(
            "field_hygiene",
            "Bibliography field hygiene (years, months, pages, titles, bloat fields)",
            references,
            uncertainties,
            results,
            lambda ref: _field_hygiene_issues(
                ref.entry, classic_bibtex=bibtex_styles.get(ref.document.path, True)
            ),
            evidence=EvidenceKind.HEURISTIC,
        )
    if options.check_bibtex_ordering:
        classic_docs = [doc for doc in documents if bibtex_styles.get(doc.path, True)]
        if declared_order is not None:
            rank = {path: idx for idx, path in enumerate(declared_order)}
            ordered_docs = sorted(
                classic_docs, key=lambda doc: (rank.get(doc.path, len(rank)), doc.path)
            )
            order_issues = ordering_findings(ordered_docs, is_biblatex=not ordered_docs)
        else:
            # Without a known cross-file declaration order, check each file independently
            # so alphabetical sorting never creates false cross-file ordering errors.
            order_issues = [
                finding
                for doc in classic_docs
                for finding in ordering_findings([doc], is_biblatex=False)
            ]
        results.summarize(
            SummarySpec("bibtex_ordering", "Classic BibTeX single-pass crossref and @string order"),
            order_issues,
            len(references),
            list(uncertainties),
        )
