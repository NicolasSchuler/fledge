"""Validated option schema for explicit bibliography transformations.

Owns ``BibliographyTransformOptions``. Computing proposals lives in
``bibliography_transform``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from ..errors import SettingsError
from .bibliography_options import KEY_LIST_FIELDS, LOWERCASE_NAME
from .option_config import (
    TextFormat,
    require_pairs,
    require_text,
    require_unique_strings,
    validate_scalars,
)

_KEY = re.compile(r"(?!\*$)[^\s\\{}#$^~&%\x00-\x1f\x7f\"'(),=]+")
_FIELD_NAME_FORMAT = TextFormat(LOWERCASE_NAME, "a lowercase field name")
MANAGER_BLOAT_FIELDS = frozenset(
    {
        "file",
        "local-url",
        "mendeley-groups",
        "mendeley-tags",
        "readstatus",
        "groups",
        "owner",
        "timestamp",
        "date-added",
        "date-modified",
    }
)
MANAGER_BLOAT_PREFIXES = ("bdsk-file-", "bdsk-url-")


def is_manager_bloat_field(name: str) -> bool:
    """Return whether ``name`` is a reference-manager private/export bloat field."""
    lowered = name.lower()
    return lowered in MANAGER_BLOAT_FIELDS or lowered.startswith(MANAGER_BLOAT_PREFIXES)


def _require_key(name: str, value: object) -> None:
    """Reject a value that is not a literal BibTeX key.

    Args:
        name: The setting path that the error message names.
        value: The value to check.

    Raises:
        SettingsError: ``value`` is not a literal BibTeX key.
    """
    require_text(name, value, expected="a literal BibTeX key", pattern=_KEY)


def _validate_field_edit_parts(
    label: str, key: object, name: object, expected: object, replacement: object
) -> None:
    """Validate the four components of one guarded field edit.

    Args:
        label: The setting path that error messages name.
        key: The citation key of the entry to edit.
        name: The lowercase name of the field to edit.
        expected: The expected current literal value, or ``None``.
        replacement: The replacement literal value, or ``None``.

    Raises:
        SettingsError: A component has an invalid type or value, or ``name`` is a
            relationship field.
    """
    _require_key(f"{label} key", key)
    require_text(
        f"{label} field",
        name,
        expected=_FIELD_NAME_FORMAT.description,
        pattern=_FIELD_NAME_FORMAT.pattern,
    )
    for part, value in (("expected", expected), ("replacement", replacement)):
        require_text(f"{label} {part}", value, allow_blank=True, allow_none=True)
    if isinstance(name, str) and name in KEY_LIST_FIELDS:
        raise SettingsError(
            f"{label} edits the relationship field {name}; use key_renames or merge_keys",
            ("field_edits",),
        )


@dataclass(frozen=True, slots=True)
class FieldEdit:
    """One guarded edit of a bibliography field.

    Expected and replacement are literal contents, including any TeX brace protection.
    ``None`` means an absent field; a ``None`` replacement removes the selected field.

    Attributes:
        key: The citation key of the entry to edit.
        field: The lowercase name of the field to edit.
        expected: The current literal value the edit expects; leave it unset and write
            ``expected_absent = true`` when the field must be absent.
        replacement: The new literal value; leave it unset and write ``remove = true``
            to remove the field.
    """

    key: str
    field: str
    expected: str | None = None
    replacement: str | None = None

    def __post_init__(self) -> None:
        _validate_field_edit_parts(
            "field_edits", self.key, self.field, self.expected, self.replacement
        )


def _normalize_field_edit(row: object, label: str) -> FieldEdit:
    """Validate and normalize one guarded field edit from a ``FieldEdit`` or 4-tuple.

    Args:
        row: A :class:`FieldEdit` instance or a ``(key, field, expected, replacement)``
            tuple.
        label: The setting path that error messages name.

    Returns:
        The validated :class:`FieldEdit`.

    Raises:
        SettingsError: ``row`` is neither a :class:`FieldEdit` nor a 4-tuple, or holds an
            invalid value.
    """
    if isinstance(row, FieldEdit):
        _validate_field_edit_parts(label, row.key, row.field, row.expected, row.replacement)
        return row
    if not isinstance(row, tuple) or len(row) != 4:
        raise SettingsError(f"{label} needs key, field, expected and replacement", ("field_edits",))
    key, name, expected, replacement = row
    _validate_field_edit_parts(label, key, name, expected, replacement)
    assert isinstance(key, str)
    assert isinstance(name, str)
    assert expected is None or isinstance(expected, str)
    assert replacement is None or isinstance(replacement, str)
    return FieldEdit(key, name, expected, replacement)


@dataclass(frozen=True, slots=True)
class BibliographyTransformOptions:
    """Which bibliography transformations to propose; all are off by default.

    Relationship fields must use key mappings instead of metadata edits. Construction
    raises ``SettingsError`` when a value breaks its rule, such as a relationship field
    in ``remove_fields`` or a malformed key pair or field edit.

    Attributes:
        format_entries: Whether to give the entries a lossless field layout.
        remove_fields: The names of the fields to remove; relationship fields are not
            accepted.
        cited_only: Whether to remove the entries that no citation reaches.
        key_renames: Pairs of an old key and its new key.
        merge_keys: Pairs of a donor key and the target key that replaces it.
        field_edits: Guarded edits of single bibliography fields. Expected and replacement
            are literal contents, including any TeX brace protection;
            ``expected_absent = true`` stands for an absent field, and ``remove = true``
            removes the selected field.
        order_entries: Whether to sort each document's entries by key.
        strip_manager_fields: Whether to strip reference-manager bloat fields (``file``,
            ``local-url``, ``bdsk-file-*``, ``mendeley-groups``, etc.) from copied ``.bib`` files.
    """

    format_entries: bool = False
    remove_fields: tuple[str, ...] = ()
    cited_only: bool = False
    key_renames: tuple[tuple[str, str], ...] = ()
    merge_keys: tuple[tuple[str, str], ...] = ()
    field_edits: tuple[FieldEdit, ...] = ()
    order_entries: bool = False
    strip_manager_fields: bool = False

    def __post_init__(self) -> None:
        validate_scalars(self)
        require_unique_strings("remove_fields", self.remove_fields, item_format=_FIELD_NAME_FORMAT)
        related = sorted(set(self.remove_fields) & KEY_LIST_FIELDS)
        if related:
            raise SettingsError(
                f"remove_fields cannot remove relationship fields ({', '.join(related)}); "
                "use key_renames or merge_keys",
                ("remove_fields",),
            )
        for name in ("key_renames", "merge_keys"):
            require_pairs(name, getattr(self, name), first=_require_key, second=_require_key)
        self._validate_field_edits()

    def _validate_field_edits(self) -> None:
        """Check every guarded field edit row and coerce legacy 4-tuples to :class:`FieldEdit`.

        Raises:
            SettingsError: ``field_edits`` is not a tuple, or a row does not hold four
                items, has a malformed key, field or value, edits a relationship field
                or a field that ``remove_fields`` removes, or repeats a key and field.
        """
        if not isinstance(self.field_edits, tuple):
            raise SettingsError(
                "field_edits must be a list of guarded field edits", ("field_edits",)
            )
        seen: set[tuple[str, str]] = set()
        normalized: list[FieldEdit] = []
        coerced = False
        for index, row in enumerate(self.field_edits):
            label = f"field_edits[{index}]"
            edit = _normalize_field_edit(row, label)
            coerced = coerced or not isinstance(row, FieldEdit)
            if edit.field in self.remove_fields:
                raise SettingsError(
                    f"{label} edits {edit.field}, which remove_fields also removes",
                    ("field_edits",),
                )
            if (edit.key, edit.field) in seen:
                raise SettingsError(
                    f"field_edits lists {edit.field} of {edit.key} more than once",
                    ("field_edits",),
                )
            seen.add((edit.key, edit.field))
            normalized.append(edit)
        if coerced:
            object.__setattr__(self, "field_edits", tuple(normalized))

    @property
    def key_mapping(self) -> bool:
        """Whether any key is renamed or merged."""
        return bool(self.key_renames or self.merge_keys)
