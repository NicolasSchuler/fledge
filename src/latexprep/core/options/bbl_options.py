"""Validated option schema for shipped generated-bibliography (``.bbl``) checks.

Owns ``BblOptions`` and ``validate_bbl_format_version``, which a settings file writes inside
the ``[submission_checks]`` table. Reading and checking ``.bbl`` files live in
``bbl_checks``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from ..setting_choices import ENGINES, Engine
from .option_config import TextFormat, require_text, require_unique_strings, validate_scalars

_BBL_FORMAT_VERSION = re.compile(r"[0-9]{1,4}(?:\.[0-9]{1,4}){0,3}")
_COMMAND_NAME = TextFormat(
    re.compile(r"[A-Za-z@]+"), "a TeX command name without a leading backslash"
)


def validate_bbl_format_version(value: object) -> None:
    """Reject a biblatex .bbl format version that is not a short dotted number, or ``None``.

    Args:
        value: The configured format version to validate.

    Raises:
        SettingsError: ``value`` is neither ``None`` nor a short dotted number.
    """
    require_text(
        "biblatex_bbl_format_version",
        value,
        expected='a version such as "3.3", as written on the second line of a biblatex .bbl file',
        pattern=_BBL_FORMAT_VERSION,
        allow_none=True,
    )


@dataclass(frozen=True, slots=True)
class BblOptions:
    """Which checks of the shipped .bbl run, and what the receiving service does itself.

    Construction raises ``SettingsError`` when a flag is not a boolean, the format version
    is malformed or an engine is unknown or repeated.

    Attributes:
        check_bbl_coverage: Whether to compare the shipped .bbl's keys with the citations.
        require_bbl: Whether a missing .bbl is a warning instead of a scope note.
        biblatex_bbl_format_version: The biblatex .bbl format version the target service
            expects, as on the second line of a biblatex .bbl; unset skips the format
            check.
        venue_runs_bibliography_tools: Whether the receiving service runs BibTeX or Biber
            when no .bbl is uploaded. When it does not, preparation ships the .bbl its
            verified build generated, and a missing .bbl is a warning, as with
            ``require_bbl``.
        venue_runs_index_tools: Whether the receiving service runs makeindex and
            makeglossaries. When it does not, as at arXiv, a missing generated index or
            glossary file is a warning; preparation ships the ones its build generated
            either way.
        venue_engines: The engines the receiving service compiles with; empty when not
            known. A document built with another engine gets a warning.
        extra_editing_commands: Additional project-specific editing macro names (without
            leading backslash) to flag under ``TEX002``.
    """

    check_bbl_coverage: bool = False
    require_bbl: bool = False
    biblatex_bbl_format_version: str | None = None
    venue_runs_bibliography_tools: bool = True
    venue_runs_index_tools: bool = True
    venue_engines: tuple[Engine, ...] = ()
    extra_editing_commands: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        validate_scalars(self)
        validate_bbl_format_version(self.biblatex_bbl_format_version)
        require_unique_strings("venue_engines", self.venue_engines, choices=ENGINES)
        require_unique_strings(
            "extra_editing_commands", self.extra_editing_commands, item_format=_COMMAND_NAME
        )

    @property
    def bbl_required(self) -> bool:
        """Whether a missing .bbl is a warning: required explicitly, or the venue rebuilds none."""
        return self.require_bbl or not self.venue_runs_bibliography_tools
