"""Validated option schema for TeX formatting (``[formatting_options]``).

Owns ``FormattingOptions`` and its line-wrap, tab-size, blank-line and ``tex-fmt``
validation rules. Running tex-fmt and judging its output live in ``formatting``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import ClassVar, Literal

from ..errors import SettingsError
from ..path_safety import is_relative_posix_path
from .option_config import (
    Bounds,
    TextFormat,
    require_unique_strings,
    validate_scalars,
)

MIN_WRAP_LENGTH = 20
MAX_WRAP_LENGTH = 1000
MAX_TAB_SIZE = 16
MAX_TEXFMT_ENV_LIST = 128
MAX_TEXFMT_WRAP_CHARS = 64
BlankLines = Literal["formatter", "preserve", "collapse"]
TEXFMT_ENV_NAME = re.compile(r"[A-Za-z0-9*_-]+")
_ENV_NAME_FORMAT = TextFormat(TEXFMT_ENV_NAME, "a TeX environment name")


def is_valid_wrap_char(value: object) -> bool:
    """Return whether ``value`` is a single printable Unicode character for ``wrap-chars``."""
    return isinstance(value, str) and len(value) == 1 and ord(value) >= 32 and value != "\x7f"


@dataclass(frozen=True, slots=True)
class FormattingOptions:
    """How tex-fmt is run and judged: exclusions, blank-line policy, and tex-fmt style knobs.

    Construction raises ``SettingsError`` when a value is invalid, a list repeats an
    entry, ``wrap_min`` exceeds ``wrap_length``, or an ``exclude`` entry is not a glob
    pattern relative to the project.

    Attributes:
        FIELD_BOUNDS: The bounds :func:`validate_scalars` applies to ``wrap_length``,
            ``wrap_min`` and ``tab_size``.
        exclude: Glob patterns, relative to the project, of sources not to format.
        blank_lines: The blank-line policy: ``formatter`` leaves blank lines to tex-fmt,
            ``preserve`` rejects a proposal that moves a paragraph separator, and
            ``collapse`` keeps one blank line of every unprotected run.
        wrap_length: The line length tex-fmt wraps at (``--wraplen``).
        tab_size: The indentation width tex-fmt uses (``--tabsize``).
        wrap: Whether tex-fmt wraps long lines (``wrap`` in ``tex-fmt.toml``), or ``None``
            to adopt the project ``tex-fmt.toml`` setting (defaulting to ``true``).
        wrap_min: Minimum wrapped line length (``wrapmin`` in ``tex-fmt.toml``), or ``None``
            to let tex-fmt derive it from ``wrap_length``.
        use_tabs: Whether tex-fmt indents with tabs instead of spaces (``tabchar``), or
            ``None`` to adopt the project ``tex-fmt.toml`` setting (defaulting to spaces).
        format_tables: Whether tex-fmt aligns ``&`` columns in tabular environments, or
            ``None`` to adopt the project ``tex-fmt.toml`` setting (defaulting to ``false``).
        lists: Extra list environment names extended onto tex-fmt's built-in list envs.
        verbatims: Extra verbatim/literal environment names left untouched by tex-fmt.
        no_indent_envs: Extra environment names whose bodies are not indented.
        wrap_chars: Extra single-character wrap breakpoints (such as CJK punctuation).
        use_project_config: Whether to validate and adopt a project-root ``tex-fmt.toml``
            using Fledge's strict style-only allowlist.
    """

    FIELD_BOUNDS: ClassVar[dict[str, Bounds]] = {
        "wrap_length": Bounds(MIN_WRAP_LENGTH, MAX_WRAP_LENGTH),
        "wrap_min": Bounds(1, MAX_WRAP_LENGTH),
        "tab_size": Bounds(1, MAX_TAB_SIZE),
    }

    exclude: tuple[str, ...] = ()
    blank_lines: BlankLines = "formatter"
    # Read from the top-level wrap_length and tab_size settings.
    wrap_length: int = 80
    tab_size: int = 2
    wrap: bool | None = None
    wrap_min: int | None = None
    use_tabs: bool | None = None
    format_tables: bool | None = None
    lists: tuple[str, ...] = ()
    verbatims: tuple[str, ...] = ()
    no_indent_envs: tuple[str, ...] = ()
    wrap_chars: tuple[str, ...] = ()
    use_project_config: bool = True
    _explicit_line_fields: tuple[str, ...] = field(default=(), repr=False, compare=False)

    @property
    def explicit_line_fields(self) -> tuple[str, ...]:
        """Return which of ``wrap_length`` / ``tab_size`` were explicitly configured."""
        return self._explicit_line_fields

    def __post_init__(self) -> None:
        validate_scalars(self)
        if self.wrap_min is not None and self.wrap_min > self.wrap_length:
            raise SettingsError("wrap_min cannot exceed wrap_length", ("wrap_min", "wrap_length"))
        require_unique_strings("exclude", self.exclude, allow_surrounding_whitespace=True)
        if any(
            not is_relative_posix_path(pattern, normalized=False, characters="no_line_breaks")
            for pattern in self.exclude
        ):
            raise SettingsError(
                "exclude entries must be glob patterns relative to the project", ("exclude",)
            )
        for field_name in ("lists", "verbatims", "no_indent_envs"):
            values = getattr(self, field_name)
            require_unique_strings(field_name, values, item_format=_ENV_NAME_FORMAT)
            if len(values) > MAX_TEXFMT_ENV_LIST:
                raise SettingsError(
                    f"{field_name} cannot contain more than {MAX_TEXFMT_ENV_LIST} entries",
                    (field_name,),
                )
        require_unique_strings("wrap_chars", self.wrap_chars, allow_surrounding_whitespace=True)
        if len(self.wrap_chars) > MAX_TEXFMT_WRAP_CHARS:
            raise SettingsError(
                f"wrap_chars cannot contain more than {MAX_TEXFMT_WRAP_CHARS} entries",
                ("wrap_chars",),
            )
        if any(not is_valid_wrap_char(ch) for ch in self.wrap_chars):
            raise SettingsError(
                "wrap_chars entries must each be a single printable character",
                ("wrap_chars",),
            )
