"""Validated option schema for opt-in source transformations (``[source_transforms]``).

Owns ``CommentPolicy`` and ``SourceTransformOptions``. Planning and proposing source edits
live in ``source_transform``.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Literal

from ..errors import SettingsError
from ..path_safety import is_relative_posix_path
from .option_config import require_pairs, validate_scalars

CommentPolicy = Literal["retain", "private", "all"]


def _require_relative_path(name: str, value: object) -> None:
    """Reject a value that is not a relative POSIX path within the project.

    Args:
        name: The option name that the error message and the error's field path use.
        value: The configured value to check.

    Raises:
        SettingsError: ``value`` is not a string holding a relative POSIX path without line
            breaks.
    """
    if not isinstance(value, str) or not is_relative_posix_path(
        value, normalized=False, characters="no_line_breaks"
    ):
        raise SettingsError(f"{name} must be a path relative to the project", (name,))


@dataclass(frozen=True, slots=True)
class SourceTransformOptions:
    r"""Which source transformations to propose; all are off by default.

    Construction raises ``SettingsError`` when a field fails its check.

    Attributes:
        comment_policy: Which comment bodies to remove: none (``"retain"``), those with an
            edit marker or privacy keyword (``"private"``), or every one (``"all"``).
        merge_inputs: Whether to merge literal ``\input`` lines into the main source.
        inline_bibliography: The project-relative ``.bbl`` file to inline for the
            ``\bibliography`` line, or ``None`` to inline nothing.
        filename_overrides: Pairs of project-relative paths, each a file and the name it
            takes in a flat layout.
        suppress_included_pdf_information: Whether to add
            ``SUPPRESS_INCLUDED_PDF_INFORMATION`` at the start of the main source, so that
            the built PDF does not carry each included PDF's information dictionary and
            file name.
    """

    comment_policy: CommentPolicy = "retain"
    merge_inputs: bool = False
    inline_bibliography: str | None = None
    filename_overrides: tuple[tuple[str, str], ...] = ()
    suppress_included_pdf_information: bool = False

    def __post_init__(self) -> None:
        validate_scalars(self)
        if self.inline_bibliography is not None:
            _require_relative_path("inline_bibliography", self.inline_bibliography)
            if PurePosixPath(self.inline_bibliography).suffix != ".bbl":
                raise SettingsError(
                    "inline_bibliography must be a project-relative .bbl path",
                    ("inline_bibliography",),
                )
        require_pairs(
            "filename_overrides",
            self.filename_overrides,
            first=_require_relative_path,
            second=_require_relative_path,
        )
