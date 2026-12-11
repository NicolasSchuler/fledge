"""Stroke-width, color-space, text-contrast and grayscale-separation measurements.

MuPDF's trace lists the drawing operations of each page with their color spaces,
colors and transforms. These checks read only what the operations declare: opaque
DeviceRGB and DeviceGray colors under an explicit sRGB assumption, and uniformly scaled
strokes. They do not see raster pixels, outlined text, ICC conversion, compositing or the
real page background, and never establish accessibility. This module owns the four paint
measurements; the trace parser is ``pdf_tool_output`` and running mutool is ``pdf_tools``.
"""

from __future__ import annotations

import math
import xml.etree.ElementTree as ET
from collections.abc import Collection, Iterator, Sequence
from dataclasses import dataclass, field
from itertools import combinations
from typing import NamedTuple

from ...core.errors import PreparationError
from ...core.findings import Finding, Severity
from ...core.measurement_findings import MAX_SAMPLES, heuristic_finding, measurement_finding
from ...core.options.pdf_check_options import PdfCheckOptions
from ...core.rules.pdf_rule_names import PdfRule
from ._print_and_conformance import rich_black_text_finding
from .geometry import (
    MAX_PAIR_CHECKS,
    finite_number,
    relative_luminance,
    wcag_contrast_ratio,
)
from .tool_output import COLOR_OPERATIONS, TracedDocument, parse_mupdf_trace
from .tools import PdfToolSession, ToolMeasurement, mupdf_trace_argv

Rgb = tuple[float, float, float]

# Distinct colors kept for one page; a page with more is only partly compared.
MAX_PAGE_PALETTE_COLORS = 256
_STROKE_OPERATIONS = frozenset({"stroke_path", "stroke_text"})
_TEXT_OPERATIONS = frozenset({"fill_text", "stroke_text"})
# Operations that blend with what is below them, so a nominal color is not the visible one.
_COMPOSITING_TAGS = frozenset({"group", "mask", "tile"})
# Tolerances for deciding that a stroke transform scales both axes equally and at right angles.
_SCALE_RELATIVE_TOLERANCE = 1e-6
_SCALE_ABSOLUTE_TOLERANCE = 1e-8
_ORTHOGONALITY_TOLERANCE = 1e-6


def _simple_rgb(node: ET.Element) -> Rgb | None:
    """Interpret only opaque DeviceRGB/Gray values under an explicit sRGB assumption.

    Returns:
        The color as sRGB components from 0 to 1, or ``None`` for any other color.

    Raises:
        PreparationError: The alpha or a color component is not a finite number.
    """
    if finite_number(node.get("alpha", "1")) != 1:
        return None
    values = tuple(finite_number(value) for value in node.get("color", "").split())
    if node.get("colorspace") == "DeviceGray" and len(values) == 1:
        values = values * 3
    elif node.get("colorspace") != "DeviceRGB":
        return None
    if len(values) != 3 or any(value < 0 or value > 1 for value in values):
        return None
    return values[0], values[1], values[2]


class _Stroke(NamedTuple):
    """One stroke operation's width as written, and as placed when that is measurable.

    Attributes:
        effective_width: The width after placement, in points; ``None`` for hairlines (their
            width depends on the output device) and for transforms that scale the axes
            unequally (their width depends on the path direction).
        source_width: The width as written.
        transform: The six numbers of the stroke's transform.
    """

    effective_width: float | None
    source_width: float
    transform: list[float]


def _stroke_measurement(node: ET.Element) -> _Stroke:
    """Measure one stroke operation's width as written and as placed.

    Returns:
        The stroke's widths and transform.

    Raises:
        PreparationError: The width or the transform is missing or invalid.
    """
    width = finite_number(node.get("linewidth"))
    transform = [finite_number(value) for value in node.get("transform", "").split()]
    if len(transform) != 6 or width < 0:
        raise PreparationError("MuPDF stroke measurement lacks a valid transform/width")
    a, b, c, d, _, _ = transform
    scale_x, scale_y = math.hypot(a, b), math.hypot(c, d)
    uniform = math.isclose(
        scale_x, scale_y, rel_tol=_SCALE_RELATIVE_TOLERANCE, abs_tol=_SCALE_ABSOLUTE_TOLERANCE
    ) and math.isclose(
        a * c + b * d, 0, abs_tol=max(1, scale_x * scale_y) * _ORTHOGONALITY_TOLERANCE
    )
    if scale_x == 0 or scale_y == 0:
        return _Stroke(None, width, transform)
    if width == 0:
        return _Stroke(0.0, 0.0, transform)
    if not uniform:
        return _Stroke(None, width, transform)
    return _Stroke(width * scale_x, width, transform)


def _stroke_width_finding(trace: TracedDocument, minimum: float) -> Finding:
    """Compare the placed width of every stroke with ``minimum``.

    Args:
        trace: The MuPDF trace.
        minimum: The thinnest stroke allowed, in points.

    Returns:
        An advisory finding, incomplete when a stroke cannot be measured or there is none.

    Raises:
        PreparationError: A stroke has no valid width or transform.
    """
    strokes: list[object] = []
    uncertain = False
    count = 0
    for number, page in trace.pages:
        for node in page.iter():
            if node.tag not in _STROKE_OPERATIONS:
                continue
            count += 1
            stroke = _stroke_measurement(node)
            if stroke.effective_width is None:
                uncertain = True
            elif stroke.effective_width < minimum:
                strokes.append(
                    {
                        "page": number,
                        "effective_width_pt": stroke.effective_width,
                        "source_width": stroke.source_width,
                        "transform": stroke.transform,
                        "hairline": stroke.source_width == 0,
                    }
                )
    return heuristic_finding(
        PdfRule.STROKE_WIDTH,
        "Compared uniformly transformed stroke widths with the supplied minimum.",
        strokes,
        incomplete=uncertain or count == 0,
        details={
            "stroke_count": count,
            "minimum_pt": minimum,
            "scope": "Stroke operators including placement scale; raster lines "
            "and filled outlines "
            "are excluded. Hairlines and nonuniform transforms are unmeasured.",
        },
    )


def _color_space_finding(trace: TracedDocument, allowed: Sequence[str]) -> Finding:
    """Compare the color-space name of every painted operation with ``allowed``.

    Args:
        trace: The MuPDF trace.
        allowed: The color-space names that rendering may use.

    Returns:
        The finding, incomplete when an operation names no color space or there is none.
    """
    colors: list[object] = []
    uncertain = False
    count = 0
    for number, page in trace.pages:
        for node in page.iter():
            if node.tag not in COLOR_OPERATIONS:
                continue
            space = node.get("colorspace")
            if space is None:
                uncertain = True
                continue
            count += 1
            if space not in allowed:
                colors.append({"page": number, "operation": node.tag, "color_space": space})
    return measurement_finding(
        PdfRule.COLOR_SPACE_POLICY,
        "Compared rendered operation color-space names with the supplied list.",
        colors,
        incomplete=uncertain or count == 0,
        details={
            "measured_operations": count,
            "allowed": list(allowed),
            "scope": "MuPDF rendering color-space names; source encoding, contrast, color-only "
            "meaning and perceptual accessibility are not established.",
        },
    )


@dataclass(slots=True)
class _TextContrast:
    """The text operations compared with the assumed background.

    Attributes:
        violations: The text operations whose contrast is too low.
        measured: The number of text operations compared.
        uncertain: Whether some text could not be compared, or the trace blends.
    """

    violations: list[object] = field(default_factory=list)
    measured: int = 0
    uncertain: bool = False


def _measure_text_contrast(
    trace: TracedDocument, minimum: float, background: Rgb, *, uncertain: bool
) -> _TextContrast:
    """Compare each text operation's opaque color with the supplied background.

    Args:
        trace: The MuPDF trace.
        minimum: The lowest contrast ratio allowed.
        background: The assumed uniform background.
        uncertain: Whether the result starts uncertain, as when the trace blends.

    Returns:
        The comparison.

    Raises:
        PreparationError: A color component is not a finite number.
    """
    result = _TextContrast(uncertain=uncertain)
    background_luminance = relative_luminance(background)
    for number, page in trace.pages:
        for node in page.iter():
            if node.tag not in _TEXT_OPERATIONS:
                continue
            foreground = _simple_rgb(node)
            if foreground is None or not node.findall(".//g"):
                result.uncertain = True
                continue
            result.measured += 1
            ratio = wcag_contrast_ratio(relative_luminance(foreground), background_luminance)
            if ratio < minimum:
                result.violations.append(
                    {"page": number, "foreground_rgb": foreground, "contrast_ratio": ratio}
                )
    return result


@dataclass(slots=True)
class _PagePalettes:
    """The distinct opaque colors of each page, in page order, each sorted.

    Attributes:
        pages: The page number and the sorted colors of every page.
        uncertain: Whether some colors could not be kept or interpreted, or the trace
            blends.
    """

    pages: list[tuple[int, list[Rgb]]] = field(default_factory=list)
    uncertain: bool = False

    @property
    def entries(self) -> int:
        """The number of colors across all pages."""
        return sum(len(colors) for _, colors in self.pages)


def _page_palettes(trace: TracedDocument, *, uncertain: bool) -> _PagePalettes:
    """Collect each page's painted colors, capped at ``MAX_PAGE_PALETTE_COLORS``.

    Args:
        trace: The MuPDF trace.
        uncertain: Whether the result starts uncertain, as when the trace blends.

    Returns:
        The palettes.

    Raises:
        PreparationError: A color component is not a finite number.
    """
    result = _PagePalettes(uncertain=uncertain)
    for number, page in trace.pages:
        palette: set[Rgb] = set()
        for node in page.iter():
            if node.tag not in COLOR_OPERATIONS:
                continue
            rgb = _simple_rgb(node)
            if rgb is not None and (len(palette) < MAX_PAGE_PALETTE_COLORS or rgb in palette):
                palette.add(rgb)
            else:
                result.uncertain = True
        result.pages.append((number, sorted(palette)))
    return result


@dataclass(slots=True)
class _PairScan:
    """How many color pairs were compared, and whether more existed than the cap allows.

    Attributes:
        compared: The number of pairs compared.
        capped: Whether more pairs existed than the cap allows.
    """

    compared: int = 0
    capped: bool = False


def _close_pairs(
    palettes: _PagePalettes, minimum_difference: float, scan: _PairScan
) -> Iterator[tuple[int, Rgb, Rgb, float]]:
    """Yield each pair of colors of a page whose luminance is closer than allowed.

    At most ``MAX_PAIR_CHECKS`` pairs are compared overall.

    Args:
        palettes: The distinct colors of each page.
        minimum_difference: The smallest luminance difference allowed.
        scan: Counts the compared pairs and records whether the cap was reached.

    Yields:
        ``(page, first, second, luminance difference)`` for each pair closer than
        ``minimum_difference``.
    """
    for number, colors in palettes.pages:
        luminances = [(color, relative_luminance(color)) for color in colors]
        for (first, first_luminance), (second, second_luminance) in combinations(luminances, 2):
            if scan.compared >= MAX_PAIR_CHECKS:
                scan.capped = True
                return
            scan.compared += 1
            difference = abs(first_luminance - second_luminance)
            if difference < minimum_difference:
                yield number, first, second, difference


def _is_opaque_normal_group(node: ET.Element) -> bool:
    """Return whether a ``<group>`` element is an explicit opaque normal wrapper."""
    alpha_raw = node.get("alpha")
    if alpha_raw is None:
        return False
    blend = node.get("blendmode")
    return finite_number(alpha_raw) == 1.0 and blend in {None, "Normal"}


def _has_compositing(trace: TracedDocument) -> bool:
    """Return whether any operation blends: nominal colors then say little about visible ones."""
    return any(
        node.tag in _COMPOSITING_TAGS
        and not (node.tag == "group" and _is_opaque_normal_group(node))
        for node in trace.root.iter()
    )


def _text_contrast_finding(options: PdfCheckOptions, contrast: _TextContrast) -> Finding:
    """Report the text colors that contrast too little with the assumed background."""
    return heuristic_finding(
        PdfRule.ASSUMED_TEXT_CONTRAST,
        "Compared opaque text colors with the supplied background.",
        contrast.violations,
        incomplete=contrast.uncertain or contrast.measured == 0,
        details={
            "measured_text_operations": contrast.measured,
            "minimum_ratio": options.min_text_contrast,
            "assumed_background_rgb": options.contrast_background_rgb,
            "scope": "DeviceRGB/Gray treated as sRGB on a user-asserted uniform background. "
            "Actual backgrounds, raster/outlined text, alpha blending, soft masks, "
            "ICC conversion and semantic accessibility are not established.",
        },
    )


def _separation_finding(palettes: _PagePalettes, minimum_difference: float) -> Finding:
    """Report the pairs of colors of a page whose nominal luminance is too close.

    Args:
        palettes: The distinct colors of each page.
        minimum_difference: The smallest luminance difference allowed.

    Returns:
        An advisory finding with samples of the close pairs, incomplete when the palettes
        are uncertain or empty or the comparisons were capped.
    """
    scan = _PairScan()
    samples: list[object] = []
    total = 0
    for page, first, second, difference in _close_pairs(palettes, minimum_difference, scan):
        total += 1
        if len(samples) < MAX_SAMPLES:
            samples.append(
                {"page": page, "colors_rgb": [first, second], "luminance_difference": difference}
            )
    return heuristic_finding(
        PdfRule.GRAYSCALE_SEPARATION,
        "Compared distinct observed page colors by nominal luminance.",
        samples,
        incomplete=palettes.uncertain or scan.capped or palettes.entries == 0,
        total_violations=total,
        details={
            "page_palette_entries": palettes.entries,
            "compared_pairs": scan.compared,
            "minimum_difference": minimum_difference,
            "scope": "Opaque DeviceRGB/Gray colors treated as sRGB. A close pair is advisory; "
            "semantic color-only encoding, visual proximity and perceptual discrimination "
            "are not inferred. Raster colors, ICC conversion and compositing are unmeasured.",
        },
    )


def _contrast_findings(trace: TracedDocument, options: PdfCheckOptions) -> list[Finding]:
    """Return the configured text contrast and grayscale separation findings.

    A trace with an operation that blends makes both findings uncertain.
    """
    result: list[Finding] = []
    compositing = _has_compositing(trace)
    if options.min_text_contrast is not None:
        background = options.contrast_background_rgb
        assert background is not None, "min_text_contrast is only valid with a background"
        contrast = _measure_text_contrast(
            trace, options.min_text_contrast, background, uncertain=compositing
        )
        result.append(_text_contrast_finding(options, contrast))
    if options.min_grayscale_luminance_difference is not None:
        palettes = _page_palettes(trace, uncertain=compositing)
        result.append(_separation_finding(palettes, options.min_grayscale_luminance_difference))
    return result


def _ctm_linear(text_node: ET.Element) -> tuple[float, float, float, float] | None:
    """Return the linear 2x2 part of ``text_node``'s CTM, or ``None`` if malformed."""
    raw = text_node.get("transform")
    if raw is None:
        return 1.0, 0.0, 0.0, 1.0
    parts = raw.split()
    if len(parts) != 6:
        return None
    ca, cb, cc, cd = (finite_number(part) for part in parts[:4])
    finite_number(parts[4])
    finite_number(parts[5])
    return ca, cb, cc, cd


def effective_span_font_size(text_node: ET.Element, span: ET.Element) -> float | None:
    """Return effective placed font size in points from MuPDF ``trm`` and ``transform``."""
    ctm = _ctm_linear(text_node)
    if ctm is None:
        return None
    ca, cb, cc, cd = ctm
    raw_trm = span.get("trm")
    if raw_trm is not None:
        parts = raw_trm.split()
        if len(parts) != 4:
            return None
        ta, tb, tc, td = (finite_number(part) for part in parts)
        sx = math.hypot(ta * ca + tb * cc, ta * cb + tb * cd)
        sy = math.hypot(tc * ca + td * cc, tc * cb + td * cd)
        size = min(sx, sy) if sx > 0 and sy > 0 else max(sx, sy)
        return size if size > 0 else None
    raw_size = span.get("size")
    if raw_size is not None:
        base = finite_number(raw_size)
        if base <= 0:
            return None
        sx = math.hypot(ca, cb)
        sy = math.hypot(cc, cd)
        scale = min(sx, sy) if sx > 0 and sy > 0 else max(sx, sy)
        size = base * scale
        return size if size > 0 else None
    return None


def _invisible_text_finding(trace: TracedDocument, min_font_size_pt: float) -> Finding:
    """Detect hidden (Tr 3), near-transparent, or micro-font text in MuPDF trace (``PDF226``)."""
    violations: list[object] = []
    for page_number, page in trace.pages:
        for node in page.iter():
            if node.tag == "ignore_text":
                violations.append(
                    {"page": page_number, "reason": "invisible rendering mode (Tr 3)"}
                )
                continue
            if node.tag in _TEXT_OPERATIONS:
                alpha = finite_number(node.get("alpha", "1"))
                if alpha < 0.05:
                    violations.append(
                        {"page": page_number, "reason": f"near-transparent text (alpha={alpha:g})"}
                    )
                for span in node.findall("span"):
                    size = effective_span_font_size(node, span)
                    if size is not None and 0 < size < min_font_size_pt:
                        reason = f"micro-font text ({size:g} pt < {min_font_size_pt:g} pt)"
                        violations.append({"page": page_number, "reason": reason, "size_pt": size})
    return heuristic_finding(
        PdfRule.INVISIBLE_TEXT,
        "Scanned MuPDF text trace for hidden, transparent, or micro-font text.",
        violations[:MAX_SAMPLES],
        total_violations=len(violations),
        details={
            "min_visible_font_size_pt": min_font_size_pt,
            "scope": "MuPDF ignore_text (Tr 3), alpha < 0.05, and traced font sizes below "
            "min_visible_font_size_pt.",
        },
    )


def _trace_findings(output: str, pages: int, options: PdfCheckOptions) -> list[Finding]:
    """Parse the MuPDF trace and return the configured paint findings.

    Args:
        output: The trace output of mutool.
        pages: The number of pages of the PDF.
        options: The PDF check options.

    Returns:
        The findings: stroke width, color space, text contrast, grayscale separation and
        invisible text.

    Raises:
        PreparationError: The trace cannot be parsed or holds an invalid measurement.
    """
    trace = parse_mupdf_trace(output, pages)
    result: list[Finding] = []
    if options.min_stroke_width_pt is not None:
        result.append(_stroke_width_finding(trace, options.min_stroke_width_pt))
    if options.allowed_color_spaces:
        result.append(_color_space_finding(trace, options.allowed_color_spaces))
    result.extend(_contrast_findings(trace, options))
    if options.detect_invisible_text:
        result.append(_invisible_text_finding(trace, options.min_visible_font_size_pt))
    if options.forbid_rich_black_text:
        result.append(rich_black_text_finding(trace))
    return result


_PAINT_UNAVAILABLE_SEVERITIES: dict[str, Severity] = {
    PdfRule.STROKE_WIDTH: "warning",
    PdfRule.ASSUMED_TEXT_CONTRAST: "warning",
    PdfRule.GRAYSCALE_SEPARATION: "warning",
    PdfRule.INVISIBLE_TEXT: "warning",
    PdfRule.RICH_BLACK_TEXT: "warning",
}


async def measure_paint_trace(
    session: PdfToolSession, pages: int, options: PdfCheckOptions, rules: Collection[str]
) -> list[Finding]:
    """Measure the configured paint findings; each of ``rules`` is inconclusive if mutool fails.

    Args:
        session: The PDF tool session that runs mutool.
        pages: The number of pages of the PDF.
        options: The PDF check options.
        rules: The configured paint rules.

    Returns:
        The findings.
    """
    return await ToolMeasurement(
        "trace",
        mupdf_trace_argv(pages),
        tuple(rules),
        lambda result: _trace_findings(result.stdout, pages, options),
        severities=_PAINT_UNAVAILABLE_SEVERITIES,
    ).run(session)
