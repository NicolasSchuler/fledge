"""Text measurements from Poppler's text boxes with optional MuPDF size refinement.

Coordinates are PDF points from the top-left of an unrotated, uncropped page. Poppler
text boxes do not describe images, outlines, clipping paths or semantics, so these
checks speak only for extractable text. A page whose coordinate frame cannot be aligned
is unmeasured, never passed. This module owns the three text-box measurements; the PDF
tools and their output formats belong to ``pdf_tools`` and ``pdf_tool_output``.
"""

from __future__ import annotations

import math
import xml.etree.ElementTree as ET
from collections.abc import Collection, Iterator
from dataclasses import dataclass
from statistics import median
from typing import NamedTuple

from ...core.errors import PreparationError
from ...core.findings import Finding, Severity
from ...core.measurement_findings import (
    MAX_SAMPLES,
    findings_or_unavailable,
    heuristic_finding,
    measurement_finding,
)
from ...core.options.pdf_check_options import PdfCheckOptions
from ...core.rules.pdf_rule_names import PdfRule
from .geometry import MAX_PAIR_CHECKS, contains, finite_number, intersection_area
from .paint_checks import effective_span_font_size
from .tool_output import PageFrames, page_frames, parse_mupdf_trace, parse_tool_xml
from .tools import (
    PdfToolSession,
    mupdf_trace_argv,
    page_boxes_argv,
    text_geometry_argv,
)

# Poppler reports a font size as a whole number of points even with -noroundcoord, so a
# size is only known to within half a point.
FONT_SIZE_ROUNDING_PT = 0.5
# A text-box page whose size differs from the page-box size by more than this is a
# different frame, and its boxes are not compared with regions.
_FRAME_SIZE_TOLERANCE_PT = 1.0
_LAYOUT_SCOPE = (
    "Extractable Poppler text boxes only. Outlined/raster text, figures, tables, "
    "equations and clipping paths are not identified semantically."
)


@dataclass(frozen=True, slots=True)
class _TextBox:
    """One nonempty Poppler text box.

    Attributes:
        page: The page number, from 1.
        index: The box's position among the page's text elements, from 1.
        box: The bounds as ``(left, top, right, bottom)`` in points.
        size: The reported font size in points.
    """

    page: int
    index: int
    box: tuple[float, float, float, float]
    size: float
    text: str = ""


@dataclass(frozen=True, slots=True)
class _TextPage:
    """One page of Poppler text boxes and the page size they were measured on.

    Attributes:
        page: The page number, from 1.
        width: The page width in points.
        height: The page height in points.
        boxes: The nonempty text boxes.
    """

    page: int
    width: float
    height: float
    boxes: tuple[_TextBox, ...]


def _text_pages(output: str, pages: int) -> list[_TextPage]:
    """Read the text boxes of every page from Poppler's XML output.

    Args:
        output: The XML that ``pdftohtml`` printed.
        pages: The number of pages the document has.

    Returns:
        One text page per page, in order.

    Raises:
        PreparationError: The XML lacks a valid page number or size, has ambiguous font
            sizes or an unmeasured text box, or does not list every page once in order.
    """
    root = parse_tool_xml(output, "pdf2xml")
    fonts: dict[str, float] = {}
    result = []
    for page in root.findall("page"):
        try:
            number = int(page.attrib["number"])
        except (KeyError, ValueError) as error:
            raise PreparationError("Text geometry lacks a valid page number") from error
        width, height = finite_number(page.get("width")), finite_number(page.get("height"))
        if min(width, height) <= 0:
            raise PreparationError("Text geometry contains an invalid page size")
        for font in page.findall("fontspec"):
            key = font.get("id")
            size = finite_number(font.get("size"))
            if key is None or size <= 0 or (key in fonts and fonts[key] != size):
                raise PreparationError("Text geometry contains ambiguous font-size identifiers")
            fonts[key] = size
        boxes = []
        for index, node in enumerate(page.findall("text"), 1):
            label_text = "".join(node.itertext()).strip()
            if not label_text:
                continue
            left, top = finite_number(node.get("left")), finite_number(node.get("top"))
            box_width, box_height = (
                finite_number(node.get("width")),
                finite_number(node.get("height")),
            )
            if min(box_width, box_height) <= 0 or node.get("font") not in fonts:
                raise PreparationError("Text geometry has unmeasured text size or bounds")
            boxes.append(
                _TextBox(
                    number,
                    index,
                    (left, top, left + box_width, top + box_height),
                    fonts[node.attrib["font"]],
                    label_text,
                )
            )
        result.append(_TextPage(number, width, height, tuple(boxes)))
    if [page.page for page in result] != list(range(1, pages + 1)):
        raise PreparationError("Text geometry did not report every page exactly once in order")
    return result


def _text_box_sample(box: _TextBox) -> dict[str, object]:
    """Describe a text box for a finding: its page, index, bounds and reported size."""
    return {
        "page": box.page,
        "text_box": box.index,
        "bounds_pt": box.box,
        "reported_size_pt": box.size,
    }


@dataclass(frozen=True, slots=True)
class _TextLayout:
    """Extracted text pages and the pages whose coordinate frame cannot be aligned.

    Attributes:
        pages: The text pages.
        unsupported: The numbers of the pages whose frame cannot be aligned.
        options: The PDF check options.
    """

    pages: tuple[_TextPage, ...]
    unsupported: frozenset[int]
    options: PdfCheckOptions

    def measurable_pages(self) -> Iterator[_TextPage]:
        """Yield the text pages whose coordinate frame is aligned."""
        return (page for page in self.pages if page.page not in self.unsupported)


class _BoxMinimum(NamedTuple):
    """The minimum text size that applies to one text box, and what the regions said.

    Attributes:
        minimum: The minimum in points, or ``None`` when none applies.
        regions_touched: The indexes of the configured regions that intersect the box.
        partly_in_region: Whether the box's size class is unknown.
    """

    minimum: float | None
    regions_touched: tuple[int, ...]
    # A region overlaps the box without containing it, so the box's size class is unknown.
    partly_in_region: bool


def _minimum_for_box(box: _TextBox, options: PdfCheckOptions) -> _BoxMinimum:
    """Find the strictest minimum of the regions containing ``box``, else the global one."""
    selected: list[float] = []
    touched: list[int] = []
    partly_in_region = False
    for index, region in enumerate(options.text_size_regions):
        if region.page != box.page or not intersection_area(region.box, box.box):
            continue
        touched.append(index)
        if not contains(region.box, box.box, options.geometry_tolerance_pt):
            partly_in_region = True
        elif region.min_text_size_pt is not None:
            selected.append(region.min_text_size_pt)
    minimum = max(selected) if selected else options.min_text_size_pt
    return _BoxMinimum(minimum, tuple(touched), partly_in_region)


def _trace_span_size(node: ET.Element, span: ET.Element) -> float | None:
    """Keep a missing or invalid span size as an explicit gap in the measurement."""
    transform = node.get("transform")
    if transform is not None and len(transform.split()) != 6:
        return None
    try:
        size = effective_span_font_size(node, span)
    except PreparationError:
        return None
    return size if size is not None and math.isfinite(size) and size > 0 else None


def exact_trace_font_sizes(trace_xml: str, pages: int) -> dict[int, tuple[float | None, ...]]:
    """Extract the sizes of all painted text spans, preserving unmeasurable spans and pages."""
    trace = parse_mupdf_trace(trace_xml, pages)
    sizes_by_page: dict[int, tuple[float | None, ...]] = {}
    for page_num, page in trace.pages:
        sizes: list[float | None] = []
        for node in page.iter():
            if node.tag in {"fill_text", "stroke_text"}:
                spans = node.findall("span")
                if not spans:
                    sizes.append(None)
                sizes.extend(_trace_span_size(node, span) for span in spans)
        sizes_by_page[page_num] = tuple(sizes)
    return sizes_by_page


def _refine_text_size_with_trace(
    finding: Finding, minimum: float, exact_by_page: dict[int, tuple[float | None, ...]]
) -> Finding:
    """Resolve global ``PDF202`` rounding ambiguity using exact float sizes from MuPDF."""
    violations: list[object] = []
    affected_pages: set[int] = set()
    unmeasured_pages: list[int] = []
    total = 0
    measured = 0
    for page_num, sizes in sorted(exact_by_page.items()):
        if not sizes or None in sizes:
            unmeasured_pages.append(page_num)
        for size in sizes:
            if size is None:
                continue
            measured += 1
            if size < minimum:
                total += 1
                affected_pages.add(page_num)
                if len(violations) < MAX_SAMPLES:
                    violations.append(
                        {"page": page_num, "exact_size_pt": size, "minimum_pt": minimum}
                    )
    if measured == 0:
        return finding
    return measurement_finding(
        PdfRule.RENDERED_TEXT_SIZE,
        "Compared exact MuPDF traced text sizes with configured minimum.",
        violations,
        total_violations=total,
        incomplete=bool(unmeasured_pages),
        details={
            "affected_pages": sorted(affected_pages),
            "unmeasured_pages": unmeasured_pages,
            "measured_text_spans": measured,
            "precision_pt": 0.0,
            "scope": "Exact float font sizes from MuPDF trace spans.",
        },
    )


def _text_size_finding(layout: _TextLayout) -> Finding:
    """Compare the reported text sizes with the configured minima.

    A size within the rounding precision of its minimum, a page without text, a box only
    partly in a region, a region that touches no box, or no measured box at all leaves
    the result incomplete.
    """
    options = layout.options
    violations: list[dict[str, object]] = []
    affected_pages: set[int] = set()
    uncertain = bool(layout.unsupported)
    measured = 0
    regions_seen: set[int] = set()
    for page in layout.measurable_pages():
        if not page.boxes and options.min_text_size_pt is not None:
            uncertain = True
        for box in page.boxes:
            applicable = _minimum_for_box(box, options)
            regions_seen.update(applicable.regions_touched)
            uncertain |= applicable.partly_in_region
            minimum = applicable.minimum
            if minimum is None:
                continue
            measured += 1
            if box.size + FONT_SIZE_ROUNDING_PT < minimum:
                violations.append({**_text_box_sample(box), "minimum_pt": minimum})
                affected_pages.add(box.page)
            elif box.size - FONT_SIZE_ROUNDING_PT < minimum:
                uncertain = True
    uncertain |= len(regions_seen) != len(options.text_size_regions) or measured == 0
    return measurement_finding(
        PdfRule.RENDERED_TEXT_SIZE,
        "Compared reported text sizes with configured minima.",
        violations,
        incomplete=uncertain,
        details={
            "affected_pages": sorted(affected_pages),
            "measured_text_boxes": measured,
            "unsupported_pages": sorted(layout.unsupported),
            "precision_pt": FONT_SIZE_ROUNDING_PT,
            "scope": _LAYOUT_SCOPE,
        },
    )


def _printable_regions(page: _TextPage, options: PdfCheckOptions) -> list[tuple[float, ...]]:
    """Return the printable regions configured for ``page``, else those its margins leave."""
    regions: list[tuple[float, ...]] = [
        region.box for region in options.printable_regions if region.page == page.page
    ]
    if options.printable_margins_pt is not None and not regions:
        left, top, right, bottom = options.printable_margins_pt
        regions = [(left, top, page.width - right, page.height - bottom)]
    return regions


def _printable_bounds_finding(layout: _TextLayout) -> Finding:
    """Check that every text box lies within a printable region of its page.

    A region for a missing page, a region that does not fit its page, a page without
    text or no measured box at all leaves the result incomplete.
    """
    options = layout.options
    violations: list[object] = []
    page_numbers = {page.page for page in layout.pages}
    uncertain = bool(layout.unsupported) or any(
        region.page not in page_numbers for region in options.printable_regions
    )
    measured = 0
    for page in layout.measurable_pages():
        regions = _printable_regions(page, options)
        if not regions:
            continue
        if any(
            box[0] >= box[2] or box[1] >= box[3] or box[2] > page.width or box[3] > page.height
            for box in regions
        ):
            uncertain = True
            continue
        if not page.boxes:
            uncertain = True
        for box in page.boxes:
            measured += 1
            if not any(
                contains(region, box.box, options.geometry_tolerance_pt) for region in regions
            ):
                violations.append(_text_box_sample(box))
    return heuristic_finding(
        PdfRule.PRINTABLE_TEXT_BOUNDS,
        "Checked text boxes against supplied printable regions.",
        violations,
        incomplete=uncertain or measured == 0,
        details={
            "measured_text_boxes": measured,
            "unsupported_pages": sorted(layout.unsupported),
            "tolerance_pt": options.geometry_tolerance_pt,
            "scope": _LAYOUT_SCOPE,
        },
    )


def _vertically_overlapping_pairs(
    layout: _TextLayout,
) -> Iterator[tuple[int, _TextBox, _TextBox]]:
    """Sweep each page top to bottom, pairing boxes whose vertical extents overlap.

    Yields:
        The page number and the two boxes of each pair, the upper one first.
    """
    for page in layout.measurable_pages():
        active: list[_TextBox] = []
        for box in sorted(page.boxes, key=lambda item: item.box[1]):
            active = [other for other in active if other.box[3] > box.box[1]]
            for other in active:
                yield page.page, other, box
            active.append(box)


def _overlap_finding(layout: _TextLayout, minimum_ratio: float) -> Finding:
    """Report pairs of text boxes that overlap by at least ``minimum_ratio``.

    The ratio is the intersection area over the area of the smaller box. More than
    ``MAX_PAIR_CHECKS`` comparisons leave the result incomplete.

    Args:
        layout: The text pages.
        minimum_ratio: The smallest area ratio that counts as an overlap.

    Returns:
        The overlap finding, with at most ``MAX_SAMPLES`` overlaps listed and all counted.
    """
    overlaps: list[object] = []
    comparisons = overlap_count = 0
    uncertain = bool(layout.unsupported)
    measured = sum(len(page.boxes) for page in layout.measurable_pages())
    for comparisons, (page, other, box) in enumerate(_vertically_overlapping_pairs(layout), 1):
        if comparisons > MAX_PAIR_CHECKS:
            uncertain = True
            break
        area = intersection_area(box.box, other.box)
        smaller = min(
            (item.box[2] - item.box[0]) * (item.box[3] - item.box[1]) for item in (box, other)
        )
        if area / smaller >= minimum_ratio:
            overlap_count += 1
            if len(overlaps) < MAX_SAMPLES:
                overlaps.append(
                    {
                        "page": page,
                        "text_boxes": [other.index, box.index],
                        "bounds_pt": [other.box, box.box],
                        "area_ratio": area / smaller,
                    }
                )
    return heuristic_finding(
        PdfRule.TEXT_OVERLAP,
        "Measured intersections between extractable text boxes.",
        overlaps,
        incomplete=uncertain or measured == 0,
        total_violations=overlap_count,
        details={
            "minimum_area_ratio": minimum_ratio,
            "comparisons": min(comparisons, MAX_PAIR_CHECKS),
            "scope": _LAYOUT_SCOPE
            + " Overlaps are candidates, including legitimate mathematical overlays.",
        },
    )


def _stranded_headings_finding(layout: _TextLayout) -> Finding:
    """Detect heading-sized text boxes isolated at the bottom of a page or column (``PDF231``)."""
    all_sizes = [box.size for page in layout.measurable_pages() for box in page.boxes]
    body_size = float(median(all_sizes)) if all_sizes else 0.0
    violations: list[object] = []
    for page in layout.measurable_pages():
        if not page.boxes:
            continue
        bottom_threshold = page.height * 0.85
        for box in page.boxes:
            if box.box[1] < bottom_threshold:
                continue
            if box.size <= body_size + 0.5 or len(box.text) > 120:
                continue
            # Check whether any non-heading body text follows below in the same horizontal band.
            has_following_body = any(
                other.box[1] >= box.box[3] - 1.0
                and other.size <= body_size + 0.5
                and other.box[0] < box.box[2] + 40.0
                and other.box[2] > box.box[0] - 40.0
                for other in page.boxes
                if other is not box
            )
            if not has_following_body:
                violations.append(
                    {
                        "page": page.page,
                        "text": box.text[:80],
                        "bounds_pt": box.box,
                        "reported_size_pt": box.size,
                        "median_body_size_pt": body_size,
                    }
                )
    return heuristic_finding(
        PdfRule.STRANDED_HEADINGS,
        "Checked Poppler text geometry for stranded headings near page or column bottoms.",
        violations[:MAX_SAMPLES],
        incomplete=bool(layout.unsupported) or not all_sizes,
        total_violations=len(violations),
        details={"median_body_size_pt": body_size, "scope": _LAYOUT_SCOPE},
    )


def _layout_findings(
    pages: list[_TextPage], frames: PageFrames, options: PdfCheckOptions
) -> tuple[list[Finding], float | None]:
    """Run the configured text-box measurements on the pages whose frame can be aligned.

    A page whose text-box size differs from its page-box size by more than
    ``_FRAME_SIZE_TOLERANCE_PT`` is unsupported, like the pages ``frames`` cannot align.

    Args:
        pages: The text pages.
        frames: The page boxes of every page.
        options: The PDF check options.

    Returns:
        One finding per configured measurement and the global threshold when a trace
        can resolve rounding uncertainty without applying regional or page exclusions.
    """
    unsupported = set(frames.unsupported_pages)
    for page, size in zip(pages, frames.sizes, strict=True):
        if (
            abs(page.width - size[0]) > _FRAME_SIZE_TOLERANCE_PT
            or abs(page.height - size[1]) > _FRAME_SIZE_TOLERANCE_PT
        ):
            unsupported.add(page.page)
    layout = _TextLayout(tuple(pages), frozenset(unsupported), options)
    result: list[Finding] = []
    if options.min_text_size_pt is not None or options.text_size_regions:
        result.append(_text_size_finding(layout))
    if options.printable_margins_pt is not None or options.printable_regions:
        result.append(_printable_bounds_finding(layout))
    if options.overlap_min_area_ratio is not None:
        result.append(_overlap_finding(layout, options.overlap_min_area_ratio))
    if options.check_stranded_headings:
        result.append(_stranded_headings_finding(layout))
    minimum = None if unsupported or options.text_size_regions else options.min_text_size_pt
    return result, minimum


_TEXT_GEOMETRY_UNAVAILABLE_SEVERITIES: dict[str, Severity] = {
    PdfRule.PRINTABLE_TEXT_BOUNDS: "warning",
    PdfRule.TEXT_OVERLAP: "warning",
    PdfRule.STRANDED_HEADINGS: "warning",
}


async def measure_text_geometry(
    session: PdfToolSession, pages: int, options: PdfCheckOptions, rules: Collection[str]
) -> list[Finding]:
    """Measure the configured text-box checks; each of ``rules`` is inconclusive on failure.

    Args:
        session: The session over the frozen document.
        pages: The number of pages.
        options: The PDF check options.
        rules: The configured text-box rules.

    Returns:
        The findings of the configured measurements.
    """

    async def measure() -> list[Finding]:
        """Read the page boxes, then measure the text boxes against them."""
        frames = await session.measure(
            "page-boxes", page_boxes_argv(pages), lambda result: page_frames(result.stdout, pages)
        )
        findings, minimum = await session.measure(
            "text-geometry",
            text_geometry_argv(),
            lambda result: _layout_findings(_text_pages(result.stdout, pages), frames, options),
            in_thread=True,
        )
        if minimum is None:
            return findings
        for index, item in enumerate(findings):
            if item.rule != PdfRule.RENDERED_TEXT_SIZE or item.status != "inconclusive":
                continue
            try:
                findings[index] = await session.measure(
                    "trace",
                    mupdf_trace_argv(pages),
                    lambda res, original=item: _refine_text_size_with_trace(
                        original, minimum, exact_trace_font_sizes(res.stdout, pages)
                    ),
                    in_thread=True,
                )
            except (PreparationError, OSError):
                # The optional trace could not resolve the original incomplete measurement.
                return findings
            break
        return findings

    return await findings_or_unavailable(
        rules, measure, severities=_TEXT_GEOMETRY_UNAVAILABLE_SEVERITIES
    )
