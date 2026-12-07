"""Settings of the offline bibliography checks, validated when they are constructed.

This module owns ``BibliographyOptions`` and the rules for its entry-type and field
requirement lists. It runs no check and reads no file; ``bibliography_checks`` and the
other bibliography modules read these options.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import ClassVar

from ..errors import SettingsError
from .option_config import (
    NONZERO_FRACTION,
    POSITIVE_INTEGER,
    Bounds,
    TextFormat,
    require_pairs,
    require_text,
    require_unique_strings,
    validate_scalars,
)

# Lowercase entry-type and field names accepted in option tables.
LOWERCASE_NAME = re.compile(r"[a-z][a-z0-9_-]*")
# Fields holding literal key lists: relationships and biblatex's alternate keys.
KEY_LIST_FIELDS = frozenset({"crossref", "xref", "xdata", "related", "entryset", "ids"})

_ENTRY_TYPE_OR_ANY = TextFormat(
    re.compile(rf"\*|{LOWERCASE_NAME.pattern}"), "a lowercase entry type or '*'"
)
_ENTRY_TYPE_NAME = TextFormat(LOWERCASE_NAME, "a lowercase entry type")
_FIELD_NAME = TextFormat(LOWERCASE_NAME, "a lowercase field name")
# A field name, or alternatives of which one suffices, such as "doi|url".
_FIELD_OR_ALTERNATIVES = TextFormat(
    re.compile(rf"{LOWERCASE_NAME.pattern}(?:\|{LOWERCASE_NAME.pattern})*"),
    "a lowercase field name or alternatives such as 'doi|url'",
)


def _require_entry_type(name: str, value: object) -> None:
    """Reject a value that is neither a lowercase entry type nor ``'*'``.

    Args:
        name: The setting path that the error message names.
        value: The value to check.

    Raises:
        SettingsError: ``value`` is not a lowercase entry type or ``'*'``.
    """
    require_text(
        name, value, expected=_ENTRY_TYPE_OR_ANY.description, pattern=_ENTRY_TYPE_OR_ANY.pattern
    )


def _require_field_alternatives(name: str, specs: object) -> None:
    """Reject field requirements that are not distinct field names or alternatives.

    Each entry is a lowercase field name, or alternatives of which one suffices, such as
    ``"doi|url"``.

    Args:
        name: The setting path that the error messages name.
        specs: The field requirements of one entry type.

    Raises:
        SettingsError: ``specs`` is not a tuple of distinct, well-formed entries, lists
            no field, or has an entry that repeats an alternative.
    """
    require_unique_strings(name, specs, item_format=_FIELD_OR_ALTERNATIVES)
    if not isinstance(specs, tuple) or not specs:
        raise SettingsError(f"{name} must list at least one field", (name,))
    for spec in specs:
        alternatives = spec.split("|")
        if len(set(alternatives)) != len(alternatives):
            raise SettingsError(f"{name} entry {spec!r} repeats an alternative", (name,))


@dataclass(frozen=True, slots=True)
class BibliographyOptions:
    """Which offline bibliography checks run and how strictly; all values are immutable.

    Construction raises ``SettingsError`` when a value breaks its rule: a scalar of the
    wrong type or out of bounds, or a malformed or repeated entry type or field
    requirement.

    Attributes:
        FIELD_BOUNDS: The bounds :func:`validate_scalars` applies to
            ``fuzzy_duplicate_threshold``.
        check_citation_coverage: Whether to resolve citation keys against the declared
            bibliography resources.
        check_uncited_entries: Whether to report entries that no citation reaches.
        all_roots: Whether citation usage is unioned across every root instead of taken
            from one root.
        required_fields: Pairs of an entry type (or ``'*'``) and the fields it must have;
            a field may be alternatives such as ``"doi|url"``.
        doi_entry_types: The entry types (or ``'*'``) whose missing DOI is reported.
        check_page_ranges: Whether to check the syntax of page ranges.
        check_urls: Whether to check the syntax of URLs.
        check_capitalization: Whether to flag title capitalization that a style may lose.
        check_fuzzy_duplicates: Whether to look for entries with similar titles.
        fuzzy_duplicate_threshold: The title similarity at or above which two entries
            are reported as possible duplicates, greater than 0 and at most 1.
        check_tex_escapes: Whether to flag unescaped TeX specials (``&``, ``%``, ``#``, ``_``)
            in literal text fields and raw non-ASCII bytes under classic BibTeX.
        check_author_syntax: Whether to flag malformed ``author``/``editor`` name lists
            (literal ``et al.``, semicolon/ampersand separators, dangling ``and``, unbraced orgs).
        check_identifiers: Whether to validate ISBN-10, ISBN-13, and ISSN checksums.
        check_field_hygiene: Whether to flag placeholder years, quoted month names, empty fields,
            single-hyphen page ranges, over-braced whole titles, and reference-manager bloat fields.
        check_bibtex_ordering: Whether to flag classic single-pass BibTeX ordering errors
            (``crossref`` parent before child and ``@string`` used before definition).
        validate_biber_datamodel: Whether to run ``biber --tool --validate-datamodel`` on
            selected ``.bib`` files (``BIB119``).
        biber_no_std_macros: Pass ``--nostdmacros`` to Biber datamodel validation so
            standard month macros are not implicitly predefined.
        biber_no_xname: Pass ``--noxname`` to Biber datamodel validation to disable
            extended name parsing heuristics.
        biber_extra_entry_types: Additional lowercase entry types (such as ``"software"``
            or ``"dataset"``) synthesized into a temporary Fledge-owned Biber datamodel.
        biber_extra_fields: Additional lowercase literal fields synthesized into a
            temporary Fledge-owned Biber datamodel for all entry types.
        max_references: Maximum allowed count of cited/included bibliography entries (``BIB120``).
    """

    FIELD_BOUNDS: ClassVar[dict[str, Bounds]] = {
        "fuzzy_duplicate_threshold": NONZERO_FRACTION,
        "max_references": POSITIVE_INTEGER,
    }

    check_citation_coverage: bool = True
    check_uncited_entries: bool = True
    all_roots: bool = False
    required_fields: tuple[tuple[str, tuple[str, ...]], ...] = ()
    doi_entry_types: tuple[str, ...] = ()
    check_page_ranges: bool = True
    check_urls: bool = True
    check_capitalization: bool = False
    check_fuzzy_duplicates: bool = False
    fuzzy_duplicate_threshold: float = 0.93
    check_tex_escapes: bool = False
    check_author_syntax: bool = False
    check_identifiers: bool = False
    check_field_hygiene: bool = False
    check_bibtex_ordering: bool = False
    validate_biber_datamodel: bool = False
    biber_no_std_macros: bool = False
    biber_no_xname: bool = False
    biber_extra_entry_types: tuple[str, ...] = ()
    biber_extra_fields: tuple[str, ...] = ()
    max_references: int | None = None

    def __post_init__(self) -> None:
        validate_scalars(self)
        require_unique_strings(
            "doi_entry_types", self.doi_entry_types, item_format=_ENTRY_TYPE_OR_ANY
        )
        require_unique_strings(
            "biber_extra_entry_types", self.biber_extra_entry_types, item_format=_ENTRY_TYPE_NAME
        )
        require_unique_strings(
            "biber_extra_fields", self.biber_extra_fields, item_format=_FIELD_NAME
        )
        require_pairs(
            "required_fields",
            self.required_fields,
            first=_require_entry_type,
            second=_require_field_alternatives,
        )

    @property
    def any_enabled(self) -> bool:
        """Whether any check runs; ``all_roots`` and the threshold only refine them."""
        return any(
            (
                self.check_citation_coverage,
                self.check_uncited_entries,
                self.required_fields,
                self.doi_entry_types,
                self.check_page_ranges,
                self.check_urls,
                self.check_capitalization,
                self.check_fuzzy_duplicates,
                self.check_tex_escapes,
                self.check_author_syntax,
                self.check_identifiers,
                self.check_field_hygiene,
                self.check_bibtex_ordering,
                self.validate_biber_datamodel,
                self.max_references is not None,
            )
        )
