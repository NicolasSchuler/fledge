"""Rendered full-page margin-bleed measurement via grayscale page renders (``PDF225``).

Detects any rendered ink (including vector curves, rules, tables, and figures) falling
outside the configured printable margins, while exempting optional top header and bottom
footer bands.
"""

from __future__ import annotations

from collections.abc import Collection
from functools import partial
from pathlib import Path

from ...core.errors import PreparationError
from ...core.findings import Finding
from ...core.measurement_findings import MAX_SAMPLES, heuristic_finding, unavailable_finding
from ...core.options.pdf_check_options import PdfCheckOptions
from ...core.raster_pixels import InkMask
from ...core.rules.pdf_rule_names import PdfRule
from .geometry import (
    MAX_MEASUREMENT_DIMENSION,
    MAX_MEASUREMENT_PIXELS,
    POINTS_PER_INCH,
    RASTER_SIZE_TOLERANCE_PX,
    exceeds_measurement_raster,
    measurement_raster_size,
    read_measurement_raster,
)
from .tool_output import parse_page_sizes, require_rendered_pages
from .tools import PdfToolSession, page_boxes_argv


def _within_tolerance(actual: tuple[int, int], expected: tuple[int, int]) -> bool:
    """Return whether a render's pixel dimensions match ``expected`` within 1 px."""
    return all(
        abs(measured - target) <= RASTER_SIZE_TOLERANCE_PX
        for measured, target in zip(actual, expected, strict=True)
    )


def _bleed_edges(
    path: Path,
    *,
    expected: tuple[int, int],
    options: PdfCheckOptions,
    max_file_bytes: int,
) -> list[str]:
    """Return which page margins (``left``, ``top``, ``right``, ``bottom``) contain ink."""
    image = read_measurement_raster(path, channels=1, max_file_bytes=max_file_bytes)
    size = (image.width, image.height)
    if not (_within_tolerance(size, expected) or _within_tolerance(size[::-1], expected)):
        raise PreparationError("Rendered dimensions disagree with the page-size preflight")
    margins = options.rendered_printable_margins_pt
    assert margins is not None
    scale = options.raster_dpi / POINTS_PER_INCH
    left_px = max(0, int(margins[0] * scale) - 1)
    top_px = max(0, int(margins[1] * scale) - 1)
    right_px = max(0, int(margins[2] * scale) - 1)
    bottom_px = max(0, int(margins[3] * scale) - 1)
    exempt_top_px = max(0, int(options.rendered_margin_exempt_bands_pt[0] * scale))
    exempt_bottom_px = max(0, int(options.rendered_margin_exempt_bands_pt[1] * scale))
    mask = InkMask.from_gray(image, options.background_gray, options.ink_difference)
    width, height = image.width, image.height
    min_y = exempt_top_px
    max_y = max(min_y, height - exempt_bottom_px)
    edges: list[str] = []
    if left_px > 0 and mask.count((0, min_y, min(left_px, width), max_y)) > 0:
        edges.append("left")
    if top_px > min_y and mask.count((0, min_y, width, min(top_px, max_y))) > 0:
        edges.append("top")
    if right_px > 0 and mask.count((max(0, width - right_px), min_y, width, max_y)) > 0:
        edges.append("right")
    if (
        bottom_px > 0
        and max_y > height - bottom_px
        and mask.count((0, max(min_y, height - bottom_px), width, max_y)) > 0
    ):
        edges.append("bottom")
    return edges


async def measure_rendered_margin_bleed(
    session: PdfToolSession, pages: int, options: PdfCheckOptions, _rules: Collection[str]
) -> list[Finding]:
    """Inspect rendered pages for ink outside ``rendered_printable_margins_pt`` (``PDF225``)."""
    margins = options.rendered_printable_margins_pt
    if margins is None:
        return []
    try:
        require_rendered_pages(pages)
        sizes = await session.measure(
            "page_boxes",
            page_boxes_argv(pages),
            lambda result: parse_page_sizes(result.stdout, pages),
        )
    except (PreparationError, OSError) as error:
        return [unavailable_finding(PdfRule.RENDERED_MARGIN_BLEED, error, severity="warning")]
    violations: list[object] = []
    uncertain_pages: list[int] = []
    measured = 0
    for page, size in enumerate(sizes, 1):
        expected = measurement_raster_size(size, options.raster_dpi)
        if exceeds_measurement_raster(expected):
            return [
                unavailable_finding(
                    PdfRule.RENDERED_MARGIN_BLEED,
                    PreparationError(
                        f"Rendered page {page} exceeds {MAX_MEASUREMENT_DIMENSION}px / "
                        f"{MAX_MEASUREMENT_PIXELS:,}px measurement bounds"
                    ),
                    severity="warning",
                )
            ]
        try:
            edges = await session.render_page(
                f"margin-{page}",
                page,
                options.raster_dpi,
                partial(
                    _bleed_edges,
                    expected=expected,
                    options=options,
                    max_file_bytes=session.runner.limits.max_file_bytes,
                ),
                raster="gray",
            )
            measured += 1
            if edges:
                violations.append({"page": page, "bleed_edges": edges})
        except (PreparationError, OSError):
            uncertain_pages.append(page)
    return [
        heuristic_finding(
            PdfRule.RENDERED_MARGIN_BLEED,
            "Checked rendered page ink against configured printable margins.",
            violations[:MAX_SAMPLES],
            incomplete=bool(uncertain_pages) or measured == 0,
            total_violations=len(violations),
            details={
                "measured_pages": measured,
                "uncertain_pages": uncertain_pages,
                "margins_pt": list(margins),
                "exempt_bands_pt": list(options.rendered_margin_exempt_bands_pt),
                "raster_dpi": options.raster_dpi,
            },
        )
    ]
