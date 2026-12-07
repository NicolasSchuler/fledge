"""Validated option schema for opt-in source transformations (``[source_transforms]``).

Owns ``CommentPolicy`` and ``SourceTransformOptions``. Planning and proposing source edits
live in ``source_transform``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import ClassVar, Literal

from ..errors import SettingsError
from ..path_safety import is_relative_posix_path
from .option_config import (
    POSITIVE_INTEGER,
    Bounds,
    TextFormat,
    require_pairs,
    require_unique_strings,
    validate_scalars,
)

CommentPolicy = Literal["retain", "private", "all"]
_IF_NAME = TextFormat(re.compile(r"if[A-Za-z@]*"), "a TeX conditional name such as 'ifdraft'")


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
        strip_dead_regions: Whether to strip ``\begin{comment}...\end{comment}``,
            ``\iffalse...\fi`` and trailing text after ``\end{document}``/``\endinput``
            from prepared source copies.
        dead_region_if_exceptions: Conditional names (without leading backslash) excluded
            from dead-region stripping.
        emit_arxiv_readme: Whether ``prepare`` writes a deterministic ``00README.json``
            declaring the main file and resolved TeX compiler in the prepared submission copy.
        optimize_pdf_figures: Whether ``prepare`` recompresses copied PDF figures via ``qpdf``.
        optimize_raster_figures: Whether ``prepare`` optimizes copied PNG/JPEG figures
            (lossless PNG recompression, optional downscaling, optional alpha-safe PNG-to-JPEG).
        raster_max_dimension_px: Optional maximum pixel width/height when downscaling rasters.
        raster_allowlist: Optional relative paths restricting which raster figures are optimized.
        convert_opaque_png_to_jpeg: Whether opaque PNGs may be converted to JPEG when smaller.
        convert_svg_to_pdf: Whether ``prepare`` converts copied SVG figures to PDF via Inkscape.
        externalize_tikz: Whether ``prepare`` configures TikZ externalization in staged copies.
    """

    FIELD_BOUNDS: ClassVar[dict[str, Bounds]] = {"raster_max_dimension_px": POSITIVE_INTEGER}

    comment_policy: CommentPolicy = "retain"
    merge_inputs: bool = False
    inline_bibliography: str | None = None
    filename_overrides: tuple[tuple[str, str], ...] = ()
    suppress_included_pdf_information: bool = False
    strip_dead_regions: bool = False
    dead_region_if_exceptions: tuple[str, ...] = ()
    emit_arxiv_readme: bool = False
    optimize_pdf_figures: bool = False
    optimize_raster_figures: bool = False
    raster_max_dimension_px: int | None = None
    raster_allowlist: tuple[str, ...] = ()
    convert_opaque_png_to_jpeg: bool = False
    convert_svg_to_pdf: bool = False
    externalize_tikz: bool = False

    def __post_init__(self) -> None:
        validate_scalars(self)
        require_unique_strings(
            "dead_region_if_exceptions", self.dead_region_if_exceptions, item_format=_IF_NAME
        )
        for item in self.raster_allowlist:
            _require_relative_path("raster_allowlist", item)
        if len(set(self.raster_allowlist)) != len(self.raster_allowlist):
            raise SettingsError("raster_allowlist contains duplicate paths", ("raster_allowlist",))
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
