"""Validated option schema for top-level manuscript declaration constraints.

Owns ``ManuscriptConstraintOptions``. Evaluating the constraints against the scanned
source graph lives in ``manuscript``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import ClassVar

from ..errors import SettingsError
from .option_config import (
    NONNEGATIVE_INTEGER,
    Bounds,
    literal_list,
    require_text,
    require_unique_strings,
    validate_scalars,
)


@dataclass(frozen=True, slots=True)
class ManuscriptConstraintOptions:
    """The constraints a manuscript must meet; an unset value is not checked.

    Construction raises ``SettingsError`` when a value is invalid or repeated, a class or
    package entry is not a single literal name, a minimum lies above its maximum, or a
    class option is both required and forbidden.

    Attributes:
        FIELD_BOUNDS: The bounds :func:`validate_scalars` applies to the word and keyword
            counts; each must be a nonnegative integer.
        expected_document_class: The document class the manuscript must declare.
        required_class_options: The class options that must be declared.
        forbidden_class_options: The class options that must not be declared.
        forbidden_packages: The packages that must not be declared directly.
        require_abstract: Whether one nonempty abstract is required.
        abstract_min_words: The fewest source words the abstract may have.
        abstract_max_words: The most source words the abstract may have.
        keywords_min_count: The fewest keyword phrases allowed.
        keywords_max_count: The most keyword phrases allowed.
        required_sections: The headings that must be present.
    """

    # Word and keyword counts; zero is a valid limit.
    FIELD_BOUNDS: ClassVar[dict[str, Bounds]] = {
        "abstract_min_words": NONNEGATIVE_INTEGER,
        "abstract_max_words": NONNEGATIVE_INTEGER,
        "keywords_min_count": NONNEGATIVE_INTEGER,
        "keywords_max_count": NONNEGATIVE_INTEGER,
    }

    expected_document_class: str | None = None
    required_class_options: tuple[str, ...] = ()
    forbidden_class_options: tuple[str, ...] = ()
    forbidden_packages: tuple[str, ...] = ()
    require_abstract: bool = False
    abstract_min_words: int | None = None
    abstract_max_words: int | None = None
    keywords_min_count: int | None = None
    keywords_max_count: int | None = None
    required_sections: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        validate_scalars(self)
        document_class = self.expected_document_class
        require_text(
            "expected_document_class",
            document_class,
            expected="a single nonempty class name",
            allow_none=True,
        )
        if document_class is not None and literal_list(document_class) != [document_class]:
            raise SettingsError(
                "expected_document_class must be a single nonempty class name",
                ("expected_document_class",),
            )
        for name in (
            "required_class_options",
            "forbidden_class_options",
            "forbidden_packages",
            "required_sections",
        ):
            require_unique_strings(name, getattr(self, name))
        for name in ("required_class_options", "forbidden_class_options", "forbidden_packages"):
            for value in getattr(self, name):
                if literal_list(value) != [value]:
                    raise SettingsError(
                        f"{name} entry {value!r} must be a single literal name "
                        "without commas or TeX commands",
                        (name,),
                    )
        for lower_name, upper_name in (
            ("abstract_min_words", "abstract_max_words"),
            ("keywords_min_count", "keywords_max_count"),
        ):
            lower, upper = getattr(self, lower_name), getattr(self, upper_name)
            if lower is not None and upper is not None and lower > upper:
                raise SettingsError(
                    f"{lower_name} must not exceed {upper_name}", (lower_name, upper_name)
                )
        both = sorted(set(self.required_class_options) & set(self.forbidden_class_options))
        if both:
            raise SettingsError(
                f"Class option {', '.join(map(repr, both))} is in both required_class_options "
                "and forbidden_class_options",
                ("required_class_options", "forbidden_class_options"),
            )
