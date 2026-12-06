"""Validated option schema for PDF structure checks (``[structure_checks]``).

Owns ``HeadingExpectation`` and ``StructureOptions``. Inspecting the tagged PDF structure
tree and expected headings lives in ``pdf_structure_checks``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import ClassVar

from ..errors import SettingsError
from ..limits import MAX_INSPECTION_PAGES
from .option_config import Bounds, require_records, validate_scalars

# Configuration bound on explicit heading expectations (not on the page they may name).
_MAX_HEADING_EXPECTATIONS = 300
_MAX_HEADING_TITLE_CHARACTERS = 256
_MAX_HEADING_NUMBER_CHARACTERS = 64


def _require_single_line(name: str, value: object, max_length: int) -> None:
    """Refuse a setting that is not one line of at most ``max_length`` characters.

    Args:
        name: The setting named in the error.
        value: The value to check.
        max_length: The most characters allowed.

    Raises:
        SettingsError: ``value`` is not a string, is too long, has surrounding spaces or
            contains a control character.
    """
    if (
        not isinstance(value, str)
        or len(value) > max_length
        or value != value.strip()
        or any(ord(character) < 32 for character in value)
    ):
        raise SettingsError(
            f"{name} must be one line of at most {max_length} characters "
            "without surrounding spaces",
            (name,),
        )


@dataclass(frozen=True, slots=True)
class HeadingExpectation:
    """One configured heading: the line of text expected on a page.

    Construction raises ``SettingsError`` when the page lies outside the inspected range,
    the title or the number is not one line, or the title is empty.

    Attributes:
        FIELD_BOUNDS: The bounds :func:`validate_scalars` applies to ``page``.
        page: The page, from 1, on which the heading is expected.
        title: The heading's title.
        number: The heading's number, which precedes the title; it may be empty.
    """

    FIELD_BOUNDS: ClassVar[dict[str, Bounds]] = {"page": Bounds(1, MAX_INSPECTION_PAGES)}

    page: int
    title: str
    number: str

    def __post_init__(self) -> None:
        validate_scalars(self)
        _require_single_line("title", self.title, _MAX_HEADING_TITLE_CHARACTERS)
        _require_single_line("number", self.number, _MAX_HEADING_NUMBER_CHARACTERS)
        if not self.title:
            raise SettingsError("title must not be empty", ("title",))


@dataclass(frozen=True, slots=True)
class StructureOptions:
    """The PDF structure checks to run and the headings to expect.

    These are the PDF keys of ``[structure_checks]``; the same table also holds the
    ``AuthorRecordOptions`` keys, which ``config_loader`` reads separately. Construction
    raises ``SettingsError`` when a switch is not a boolean, or the heading expectations
    are not a tuple of ``HeadingExpectation`` records, are too many, or repeat a page and
    title.

    Attributes:
        heading_expectations: The headings to expect.
        require_structure_tree: Whether the PDF must have a structure tree.
        check_table_structure: Whether to check tagged tables.
        check_link_structure: Whether to check Link tags against link annotations.
        require_figure_alt: Whether every tagged Figure needs alternative text.
        check_structure_references: Whether to check parent links and marked-content
            references.
    """

    heading_expectations: tuple[HeadingExpectation, ...] = ()
    require_structure_tree: bool = False
    check_table_structure: bool = False
    check_link_structure: bool = False
    require_figure_alt: bool = False
    check_structure_references: bool = False

    def __post_init__(self) -> None:
        validate_scalars(self)
        require_records(
            "heading_expectations",
            self.heading_expectations,
            HeadingExpectation,
            max_items=_MAX_HEADING_EXPECTATIONS,
            distinct_by=lambda heading: (heading.page, heading.title),
            distinct_description="page and title",
        )
