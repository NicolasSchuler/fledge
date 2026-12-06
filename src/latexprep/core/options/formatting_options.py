"""Validated option schema for TeX formatting (``[formatting_options]``).

Owns ``FormattingOptions`` and its line-wrap, tab-size and blank-line validation rules.
Running tex-fmt and judging its output live in ``formatting``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import ClassVar, Literal

from ..errors import SettingsError
from ..path_safety import is_relative_posix_path
from .option_config import Bounds, require_unique_strings, validate_scalars

MIN_WRAP_LENGTH = 20
MAX_TAB_SIZE = 16
BlankLines = Literal["formatter", "preserve", "collapse"]


@dataclass(frozen=True, slots=True)
class FormattingOptions:
    """How tex-fmt is run and judged: exclusions, blank-line policy, wrap length, tab size.

    Construction raises ``SettingsError`` when a value is invalid, ``exclude`` repeats an
    entry, or an ``exclude`` entry is not a glob pattern relative to the project.

    Attributes:
        FIELD_BOUNDS: The bounds :func:`validate_scalars` applies to ``wrap_length`` and
            ``tab_size``.
        exclude: Glob patterns, relative to the project, of sources not to format.
        blank_lines: The blank-line policy: ``formatter`` leaves blank lines to tex-fmt,
            ``preserve`` rejects a proposal that moves a paragraph separator, and
            ``collapse`` keeps one blank line of every unprotected run.
        wrap_length: The line length tex-fmt wraps at (``--wraplen``).
        tab_size: The indentation width tex-fmt uses (``--tabsize``).
    """

    FIELD_BOUNDS: ClassVar[dict[str, Bounds]] = {
        "wrap_length": Bounds(MIN_WRAP_LENGTH),
        "tab_size": Bounds(1, MAX_TAB_SIZE),
    }

    exclude: tuple[str, ...] = ()
    blank_lines: BlankLines = "formatter"
    # Read from the top-level wrap_length and tab_size settings.
    wrap_length: int = 80
    tab_size: int = 2

    def __post_init__(self) -> None:
        validate_scalars(self)
        require_unique_strings("exclude", self.exclude, allow_surrounding_whitespace=True)
        if any(
            not is_relative_posix_path(pattern, normalized=False, characters="no_line_breaks")
            for pattern in self.exclude
        ):
            raise SettingsError(
                "exclude entries must be glob patterns relative to the project", ("exclude",)
            )
