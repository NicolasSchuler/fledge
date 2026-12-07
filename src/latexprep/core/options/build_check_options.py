"""Validated option schema for opt-in build evidence checks (``[build_checks]``).

Owns ``BuildCheckOptions`` and its TeX Live year bounds. Evaluating build evidence lives
in ``build_checks``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from functools import partial
from typing import ClassVar

from ..errors import SettingsError
from .option_config import (
    NONNEGATIVE_NUMBER,
    Bounds,
    TextFormat,
    require_pairs,
    require_text,
    require_unique_strings,
    validate_scalars,
)

# The first TeX Live release was 1996; the upper bound only rejects an obvious typo.
MIN_TEXLIVE_YEAR = 1996
MAX_TEXLIVE_YEAR = 2100
# A literal class or package filename, as the recorder and the kernel report it.
PACKAGE_FILENAME = re.compile(r"[A-Za-z0-9_.-]+\.(?:cls|sty)")
# LaTeX release dates are written YYYY/MM/DD or YYYY-MM-DD.
_DECLARED_DATE = re.compile(r"\d{4}[-/]\d{2}[-/]\d{2}")
_PACKAGE_FILENAME_FORMAT = TextFormat(PACKAGE_FILENAME, "a literal .sty or .cls filename")
_PACKAGE_FILENAME_TEXT = partial(
    require_text, expected=_PACKAGE_FILENAME_FORMAT.description, pattern=PACKAGE_FILENAME
)


def parse_declared_date(value: str) -> date | None:
    """Parse a LaTeX release date such as 2025/01/31; ``None`` when absent or invalid."""
    if not _DECLARED_DATE.fullmatch(value):
        return None
    try:
        return date.fromisoformat(value.replace("/", "-"))
    except ValueError:
        return None


def _require_declared_date(name: str, value: object) -> None:
    """Check that a setting holds a declared release date.

    Args:
        name: The setting name, for the error.
        value: The value to check.

    Raises:
        SettingsError: The value is not a string date written YYYY-MM-DD or YYYY/MM/DD.
    """
    if not isinstance(value, str) or parse_declared_date(value) is None:
        raise SettingsError(f"{name} must be a date written YYYY-MM-DD or YYYY/MM/DD", (name,))


@dataclass(frozen=True, slots=True)
class BuildCheckOptions:
    """The opt-in checks over build evidence and their explicit policies.

    Construction raises ``SettingsError`` when a value has the wrong type or is out of
    bounds, a filename is not a literal .sty or .cls name or is repeated, a date is not
    written YYYY-MM-DD or YYYY/MM/DD, a package is both required and forbidden, or a
    required package is missing from the allowlist.

    Attributes:
        FIELD_BOUNDS: The bounds :func:`validate_scalars` applies to
            ``overfull_tolerance_pt`` and ``expected_texlive_year``.
        overfull_tolerance_pt: The largest overfull box allowed, in TeX points, or
            ``None`` to skip the tolerance check.
        inventory_loaded_packages: Whether to report every class and package file the
            build recorder observed.
        inventory_loaded_options: Whether the options of loaded packages are inventoried;
            a build that collected no option evidence then gets an unavailable finding.
        allowed_loaded_packages: The class and package filenames the build may load, or
            ``None`` for no allowlist.
        forbidden_loaded_packages: The class and package filenames the build must not
            load.
        required_loaded_packages: The class and package filenames the build must load.
        minimum_package_dates: Pairs of a class or package filename and the earliest
            release date its header may declare.
        check_local_package_shadows: Whether to look up a system counterpart of every
            loaded local class or package.
        expected_texlive_year: The TeX Live release the build should use, or ``None`` to
            only record the distribution.
        max_build_passes: Maximum latexmk compilation passes (1 to 10, default 5).
        bibtex_min_crossrefs: Optional ``-min-crossrefs`` threshold passed to BibTeX
            (1 to 10000), or ``None`` for BibTeX's built-in default.
    """

    FIELD_BOUNDS: ClassVar[dict[str, Bounds]] = {
        "overfull_tolerance_pt": NONNEGATIVE_NUMBER,
        "expected_texlive_year": Bounds(MIN_TEXLIVE_YEAR, MAX_TEXLIVE_YEAR),
        "max_build_passes": Bounds(1, 10),
        "bibtex_min_crossrefs": Bounds(1, 10_000),
    }

    overfull_tolerance_pt: float | None = None
    inventory_loaded_packages: bool = False
    inventory_loaded_options: bool = False
    allowed_loaded_packages: tuple[str, ...] | None = None
    forbidden_loaded_packages: tuple[str, ...] = ()
    required_loaded_packages: tuple[str, ...] = ()
    minimum_package_dates: tuple[tuple[str, str], ...] = ()
    check_local_package_shadows: bool = False
    expected_texlive_year: int | None = None
    max_build_passes: int = 5
    bibtex_min_crossrefs: int | None = None

    def __post_init__(self) -> None:
        validate_scalars(self)
        for name in (
            "allowed_loaded_packages",
            "forbidden_loaded_packages",
            "required_loaded_packages",
        ):
            require_unique_strings(
                name,
                getattr(self, name),
                item_format=_PACKAGE_FILENAME_FORMAT,
                allow_none=name == "allowed_loaded_packages",
            )
        require_pairs(
            "minimum_package_dates",
            self.minimum_package_dates,
            first=_PACKAGE_FILENAME_TEXT,
            second=_require_declared_date,
        )
        if set(self.required_loaded_packages) & set(self.forbidden_loaded_packages):
            raise SettingsError(
                "A loaded package cannot be both required and forbidden",
                ("required_loaded_packages", "forbidden_loaded_packages"),
            )
        if self.allowed_loaded_packages is not None and set(self.required_loaded_packages) - set(
            self.allowed_loaded_packages
        ):
            raise SettingsError(
                "required_loaded_packages must all appear in allowed_loaded_packages",
                ("required_loaded_packages", "allowed_loaded_packages"),
            )
