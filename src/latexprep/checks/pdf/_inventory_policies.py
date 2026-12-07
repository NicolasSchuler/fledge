"""Additional Poppler-inventory policies over already-parsed PDF metadata, fonts, text and images.

Every check here reuses data that ``pdfinfo``, ``pdffonts``, ``pdftotext`` and
``pdfimages -list`` already collect during the mandatory PDF inspection, adding zero extra
subprocess calls.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Protocol, TypeVar

from ...core.errors import PreparationError
from ...core.findings import EvidenceKind, Finding
from ...core.measurement_findings import TOOL_FAILURE_SUGGESTION, unavailable_finding
from ...core.options.pdf_inspection_options import PdfInspectionOptions, parse_pdf_version
from ...core.rules.pdf_rule_names import PdfRule
from .tool_output import PdfFont

_SUBSET_PREFIX = re.compile(r"^[A-Z]{6}\+")
# Classic TeX math symbol fonts that historically omit a /ToUnicode CMap without breaking
# prose copy-paste.
_MATH_SYMBOL_FONT = re.compile(
    r"^(?:CM(?:SY|EX|MI|BSY|MIB)|MS(?:AM|BM)|EU(?:SM|EX|FM|RB)|RSFS|WASY|STMARY|LASY|ESINT|BBM)",
    re.IGNORECASE,
)
_SIZE_TOKEN = re.compile(r"^(\d+(?:\.\d+)?)([BKMG])$", re.IGNORECASE)
_SIZE_UNITS = {"B": 1, "K": 1024, "M": 1024**2, "G": 1024**3}
# Replacement char (U+FFFD) or unexpected C0 control chars (excluding whitespace \t\n\v\f\r).
_GARBLED_CHARS = re.compile(r"[\ufffd\x00-\x08\x0e-\x1f]")
_MASK_TYPES = frozenset({"mask", "smask"})
_MAX_LISTED = 8


class ImageRow(Protocol):
    """Subset of ``RasterPlacement`` fields used by extra raster policies."""

    @property
    def page(self) -> int:
        """Page number."""

    @property
    def number(self) -> int:
        """Image number."""

    @property
    def image_type(self) -> str:
        """Placement kind."""

    @property
    def x_dpi(self) -> float:
        """Horizontal effective DPI."""

    @property
    def y_dpi(self) -> float:
        """Vertical effective DPI."""

    @property
    def bpc(self) -> int | None:
        """Bits per component."""

    @property
    def encoding(self) -> str:
        """Stream encoding."""

    @property
    def size_bytes(self) -> int | None:
        """Stream size in bytes."""

    @property
    def dpi_unknown(self) -> bool:
        """Whether x or y DPI is unknown."""

    @property
    def aspect_distortion(self) -> float | None:
        """Ratio of larger to smaller axis DPI, or ``None`` if unknown."""

    def to_report(self) -> dict[str, object]:
        """Serialize the image placement row."""


def parse_size_bytes(raw: str) -> int | None:
    """Parse a ``pdfimages -list`` size token such as ``8764B``, ``666K`` or ``1.2M``."""
    token = raw.strip()
    if token in {"", "-"}:
        return None
    match = _SIZE_TOKEN.fullmatch(token)
    if match is None:
        return None
    return round(float(match[1]) * _SIZE_UNITS[match[2].upper()])


def parse_optional_int(raw: str) -> int | None:
    """Parse a non-negative integer cell from ``pdfimages -list``, or ``None`` for ``-``/inline."""
    token = raw.strip()
    if not token or token in {"-", "[inline]"}:
        return None
    return int(token)


def font_base_name(name: str) -> str:
    """Strip a PDF subset tag prefix such as ``ABCDEF+`` from a font resource name."""
    return _SUBSET_PREFIX.sub("", name)


def is_math_symbol_font(name: str) -> bool:
    """Return whether ``name`` matches a classic TeX math symbol font prefix."""
    return _MATH_SYMBOL_FONT.match(font_base_name(name)) is not None


def _matches_family(base_name: str, patterns: Sequence[str]) -> bool:
    """Return whether ``base_name`` matches any configured family name case-insensitively."""
    lowered = base_name.casefold()
    return any(pattern.casefold() in lowered for pattern in patterns)


def _policy(
    rule: PdfRule,
    message: str,
    *,
    violated: bool,
    suggestion: str,
    details: dict[str, object],
    incomplete: bool = False,
) -> Finding:
    """Build a standard derived policy finding."""
    return Finding(
        rule,
        message,
        severity="error" if violated else "info",
        status="failed" if violated else "passed",
        evidence_kind=EvidenceKind.DERIVED,
        incomplete=incomplete,
        details=details,
        suggestion=suggestion if violated else None,
    )


def version_policy_finding(fields: dict[str, str], options: PdfInspectionOptions) -> Finding | None:
    """Evaluate ``min_pdf_version`` / ``max_pdf_version`` against ``pdfinfo``'s ``PDF version``."""
    if options.min_pdf_version is None and options.max_pdf_version is None:
        return None
    raw = fields.get("PDF version")
    parsed = parse_pdf_version(raw) if raw is not None else None
    if raw is None or parsed is None:
        return unavailable_finding(
            PdfRule.VERSION_POLICY,
            PreparationError("pdfinfo did not report a recognized PDF version"),
            suggestion=TOOL_FAILURE_SUGGESTION,
        )
    min_ver = parse_pdf_version(options.min_pdf_version) if options.min_pdf_version else None
    max_ver = parse_pdf_version(options.max_pdf_version) if options.max_pdf_version else None
    too_low = min_ver is not None and parsed < min_ver
    too_high = max_ver is not None and parsed > max_ver
    limits = []
    if options.min_pdf_version is not None:
        limits.append(f"min {options.min_pdf_version}")
    if options.max_pdf_version is not None:
        limits.append(f"max {options.max_pdf_version}")
    return _policy(
        PdfRule.VERSION_POLICY,
        f"PDF version is {raw.strip()}; configured range: {', '.join(limits)}.",
        violated=too_low or too_high,
        suggestion=(
            "Set the engine's PDF minor version (for example \\pdfminorversion) or re-export "
            "the PDF within the required version range."
        ),
        details={
            "version": raw.strip(),
            "min_pdf_version": options.min_pdf_version,
            "max_pdf_version": options.max_pdf_version,
        },
    )


def _unicode_maps_finding(inventory: Sequence[PdfFont]) -> Finding:
    """Evaluate ``require_unicode_maps`` over ``pdffonts`` inventory (``PDF110``)."""
    if not inventory:
        return unavailable_finding(
            PdfRule.UNICODE_MAPS,
            PreparationError("No font resources were reported; ToUnicode coverage is unknown"),
            suggestion=TOOL_FAILURE_SUGGESTION,
        )
    missing = [
        font for font in inventory if not font.unicode_map and not is_math_symbol_font(font.name)
    ]
    exempt = [font for font in inventory if not font.unicode_map and is_math_symbol_font(font.name)]
    names = [font.name for font in missing]
    return _policy(
        PdfRule.UNICODE_MAPS,
        f"Fonts without a ToUnicode CMap: {', '.join(names[:_MAX_LISTED]) or 'none'}"
        + (f" (+{len(names) - _MAX_LISTED} more)" if len(names) > _MAX_LISTED else "")
        + f"; {len(inventory)} font resources inspected ({len(exempt)} classic TeX math symbol "
        "font(s) exempt).",
        violated=bool(missing),
        suggestion=(
            "Add \\input{glyphtounicode}\\pdfgentounicode=1 in the preamble (pdfLaTeX) or "
            "re-export figures with Unicode-mapped outline fonts."
        ),
        details={
            "missing_unicode_map": [font.to_report() for font in missing],
            "exempt_math_fonts": [font.name for font in exempt],
            "inspected_fonts": len(inventory),
        },
    )


def _subset_fonts_finding(inventory: Sequence[PdfFont]) -> Finding:
    """Evaluate ``require_subset_fonts`` over ``pdffonts`` inventory (``PDF111``)."""
    if not inventory:
        return unavailable_finding(
            PdfRule.FONT_SUBSETTING,
            PreparationError("No font resources were reported; font subsetting is unknown"),
            suggestion=TOOL_FAILURE_SUGGESTION,
        )
    unsubset = [font for font in inventory if not font.subset and not font.is_type3]
    names = [font.name for font in unsubset]
    return _policy(
        PdfRule.FONT_SUBSETTING,
        f"Non-subsetted fonts: {', '.join(names[:_MAX_LISTED]) or 'none'}"
        + (f" (+{len(names) - _MAX_LISTED} more)" if len(names) > _MAX_LISTED else "")
        + f"; {len(inventory)} font resources inspected (Type 3 fonts exempt).",
        violated=bool(unsubset),
        suggestion="Enable font subsetting when exporting the PDF or included PDF figures.",
        details={
            "unsubset_fonts": [font.to_report() for font in unsubset],
            "inspected_fonts": len(inventory),
        },
    )


def _font_family_finding(inventory: Sequence[PdfFont], options: PdfInspectionOptions) -> Finding:
    """Evaluate ``allowed_font_families`` / ``forbidden_font_families`` (``PDF112``)."""
    if not inventory:
        return unavailable_finding(
            PdfRule.FONT_FAMILY_POLICY,
            PreparationError("No font resources were reported; font families cannot be checked"),
            suggestion=TOOL_FAILURE_SUGGESTION,
        )
    disallowed = [
        font
        for font in inventory
        if options.allowed_font_families
        and not _matches_family(font_base_name(font.name), options.allowed_font_families)
    ]
    forbidden = [
        font
        for font in inventory
        if options.forbidden_font_families
        and _matches_family(font_base_name(font.name), options.forbidden_font_families)
    ]
    violating = list(dict.fromkeys((*disallowed, *forbidden)))
    names = [font_base_name(font.name) for font in violating]
    return _policy(
        PdfRule.FONT_FAMILY_POLICY,
        f"Fonts outside configured family policy: {', '.join(names[:_MAX_LISTED]) or 'none'}"
        + (f" (+{len(names) - _MAX_LISTED} more)" if len(names) > _MAX_LISTED else "")
        + f"; {len(inventory)} font resources inspected.",
        violated=bool(violating),
        suggestion="Use the required font families in the manuscript and included PDF figures.",
        details={
            "allowed_font_families": list(options.allowed_font_families),
            "forbidden_font_families": list(options.forbidden_font_families),
            "violations": [font.to_report() for font in violating],
            "inspected_fonts": len(inventory),
        },
    )


def extra_font_policy_findings(
    inventory: Sequence[PdfFont], options: PdfInspectionOptions
) -> list[Finding]:
    """Evaluate ToUnicode, subsetting and font-family policies on ``pdffonts`` inventory."""
    findings: list[Finding] = []
    if options.require_unicode_maps:
        findings.append(_unicode_maps_finding(inventory))
    if options.require_subset_fonts:
        findings.append(_subset_fonts_finding(inventory))
    if options.allowed_font_families or options.forbidden_font_families:
        findings.append(_font_family_finding(inventory, options))
    return findings


def garbled_text_finding(text_pages: Sequence[str]) -> Finding | None:
    """Detect replacement (U+FFFD) or non-whitespace C0 control characters in extracted PDF text."""
    affected: list[dict[str, object]] = []
    for page_number, text in enumerate(text_pages, 1):
        matches = _GARBLED_CHARS.findall(text)
        if matches:
            codes = sorted({f"U+{ord(ch):04X}" for ch in matches})
            affected.append({"page": page_number, "count": len(matches), "codepoints": codes})
    if not affected:
        return None
    pages = ", ".join(str(item["page"]) for item in affected[:_MAX_LISTED])
    return Finding(
        PdfRule.GARBLED_TEXT,
        f"Extracted PDF text contains replacement or control characters on page(s) {pages}; "
        "copy-paste and search may be corrupted.",
        severity="warning",
        status="failed",
        evidence_kind=EvidenceKind.DERIVED,
        suggestion=(
            "Check font encoding and ToUnicode mappings (for pdfLaTeX add "
            "\\input{glyphtounicode}\\pdfgentounicode=1) and re-export affected PDF figures."
        ),
        details={"affected_pages": affected},
    )


def _aspect_distortion_finding(
    placements: Sequence[ImageRow], max_ratio: float, *, exclude_masks: bool
) -> Finding:
    """Evaluate ``max_image_aspect_distortion`` over raster placements (``PDF114``)."""
    unknown = [item for item in placements if item.dpi_unknown]
    distorted = [
        item
        for item in placements
        if (ratio := item.aspect_distortion) is not None and ratio > max_ratio
    ]
    if unknown and not distorted:
        return Finding(
            PdfRule.IMAGE_ASPECT_DISTORTION,
            "No usable x/y DPI for raster placements on pages "
            f"{', '.join(sorted({str(item.page) for item in unknown}))}; "
            f"configured maximum aspect distortion: {max_ratio:g}.",
            severity="error",
            status="inconclusive",
            evidence_kind=EvidenceKind.DERIVED,
            incomplete=True,
            suggestion="Inspect the listed raster placements for usable DPI.",
            details={
                "max_aspect_distortion": max_ratio,
                "unmeasured": [item.to_report() for item in unknown],
                "includes_masks": not exclude_masks,
            },
        )
    shown = "; ".join(
        f"page {item.page} image {item.number}: {item.x_dpi:g} × {item.y_dpi:g} DPI "
        f"({item.aspect_distortion:.2f}x)"
        for item in distorted[:_MAX_LISTED]
        if item.aspect_distortion is not None
    )
    return _policy(
        PdfRule.IMAGE_ASPECT_DISTORTION,
        f"Maximum raster aspect distortion {max_ratio:g}x; {len(placements)} placements "
        "inspected. Distorted: " + (shown or "none"),
        violated=bool(distorted),
        incomplete=bool(unknown),
        suggestion=(
            "Avoid setting both width and height without keepaspectratio on \\includegraphics, "
            "or re-export the figure at its natural aspect ratio."
        ),
        details={
            "max_aspect_distortion": max_ratio,
            "distorted": [item.to_report() for item in distorted],
            "unmeasured": [item.to_report() for item in unknown],
            "inspected_placements": len(placements),
            "includes_masks": not exclude_masks,
        },
    )


def _check_numeric_limit(
    value: float | None, limit: float | None, metric: str, label: str
) -> tuple[str | None, str | None]:
    """Check one optional numeric image metric against its upper limit."""
    if limit is None:
        return None, None
    if value is None:
        return None, metric
    if value > limit:
        return f"{value:g} {label} > {limit:g}", None
    return None, None


def _evaluate_image_limits(
    item: ImageRow, options: PdfInspectionOptions, forbidden_enc: set[str]
) -> tuple[list[str], list[str]]:
    """Return ``(violation_reasons, missing_metrics)`` for one raster placement."""
    reasons: list[str] = []
    missing: list[str] = []
    if forbidden_enc and item.encoding.casefold() in forbidden_enc:
        reasons.append(f"encoding {item.encoding}")
    checks = (
        (item.bpc, options.max_image_bpc, "bpc", "bpc"),
        (item.size_bytes, options.max_image_bytes, "size", "bytes"),
        (
            None if item.dpi_unknown else max(item.x_dpi, item.y_dpi),
            options.max_image_dpi,
            "dpi",
            "DPI",
        ),
    )
    for value, limit, metric, label in checks:
        reason, gap = _check_numeric_limit(value, limit, metric, label)
        if reason is not None:
            reasons.append(reason)
        elif gap is not None:
            missing.append(gap)
    return reasons, missing


def _image_encoding_finding(
    placements: Sequence[ImageRow], options: PdfInspectionOptions
) -> Finding:
    """Evaluate encoding, bit-depth, byte-size and max-DPI policies (``PDF115``)."""
    forbidden_enc = {enc.casefold() for enc in options.forbidden_image_encodings}
    violations: list[dict[str, object]] = []
    unmeasured: list[dict[str, object]] = []
    for item in placements:
        reasons, missing_metrics = _evaluate_image_limits(item, options, forbidden_enc)
        if reasons:
            violations.append({**item.to_report(), "reasons": reasons})
        elif missing_metrics:
            unmeasured.append({**item.to_report(), "missing_metrics": missing_metrics})
    if unmeasured and not violations:
        return Finding(
            PdfRule.IMAGE_ENCODING_POLICY,
            f"Could not measure configured image limits on {len(unmeasured)} of "
            f"{len(placements)} raster placement(s).",
            severity="error",
            status="inconclusive",
            evidence_kind=EvidenceKind.DERIVED,
            incomplete=True,
            suggestion="Inspect the listed raster placements with pdfimages -list.",
            details={
                "violations": [],
                "unmeasured": unmeasured[:_MAX_LISTED],
                "inspected_placements": len(placements),
                "includes_masks": not options.exclude_image_masks,
            },
        )
    shown = "; ".join(
        f"page {row['page']} image {row['number']} ({', '.join(row['reasons'])})"
        for row in violations[:_MAX_LISTED]
        if isinstance(row["reasons"], list)
    )
    return _policy(
        PdfRule.IMAGE_ENCODING_POLICY,
        f"Checked {len(placements)} raster placements against image encoding/size/bpc/DPI limits. "
        f"Violations: {shown or 'none'}.",
        violated=bool(violations),
        suggestion="Re-encode or downsample the listed raster images to meet configured limits.",
        details={
            "violations": violations,
            "unmeasured": unmeasured[:_MAX_LISTED],
            "inspected_placements": len(placements),
            "includes_masks": not options.exclude_image_masks,
            "forbidden_image_encodings": list(options.forbidden_image_encodings),
            "max_image_bpc": options.max_image_bpc,
            "max_image_bytes": options.max_image_bytes,
            "max_image_dpi": options.max_image_dpi,
        },
    )


_ImageRowT = TypeVar("_ImageRowT", bound=ImageRow)


def filter_masks(placements: Sequence[_ImageRowT], *, exclude_masks: bool) -> list[_ImageRowT]:
    """Return ``placements``, dropping ``mask`` and ``smask`` entries when ``exclude_masks``."""
    if not exclude_masks:
        return list(placements)
    return [item for item in placements if item.image_type not in _MASK_TYPES]


def image_resolution_finding(
    inventory: Sequence[ImageRow], minimum_dpi: float, *, exclude_masks: bool = False
) -> Finding:
    """Compare the resolution of every raster placement with ``minimum_dpi`` (``PDF103``)."""
    checked = filter_masks(inventory, exclude_masks=exclude_masks)
    unknown = [item for item in checked if item.dpi_unknown]
    low = [item for item in checked if 0 < min(item.x_dpi, item.y_dpi) < minimum_dpi]
    if unknown and not low:
        return Finding(
            PdfRule.IMAGE_RESOLUTION,
            "No usable DPI for raster placements on pages "
            f"{', '.join(sorted({str(item.page) for item in unknown}))}; "
            f"configured minimum: {minimum_dpi:g} DPI.",
            severity="error",
            status="inconclusive",
            evidence_kind=EvidenceKind.DERIVED,
            suggestion="Inspect the listed raster placements for usable DPI.",
            incomplete=True,
            details={
                "minimum_dpi": minimum_dpi,
                "unmeasured": [item.to_report() for item in unknown],
                "includes_masks": not exclude_masks,
            },
        )
    shown = "; ".join(
        f"page {item.page} image {item.number}: {item.x_dpi} × {item.y_dpi} DPI"
        for item in low[:_MAX_LISTED]
    )
    hidden = len(low) - _MAX_LISTED
    return _policy(
        PdfRule.IMAGE_RESOLUTION,
        f"Minimum {minimum_dpi:g} DPI on both axes; "
        f"{len(checked)} raster placements inspected. Below minimum: "
        + (shown or "none")
        + (f"; plus {hidden} more" if hidden > 0 else ""),
        violated=bool(low),
        suggestion="Use higher-resolution inputs or reduce the rendered raster size.",
        details={
            "minimum_dpi": minimum_dpi,
            "below_minimum": [item.to_report() for item in low],
            "unmeasured": [item.to_report() for item in unknown],
            "inspected_placements": len(checked),
            "includes_masks": not exclude_masks,
        },
        incomplete=bool(unknown),
    )


def extra_image_policy_findings(
    inventory: Sequence[ImageRow], options: PdfInspectionOptions
) -> list[Finding]:
    """Evaluate aspect-distortion and image-encoding/size/bpc/DPI policies."""
    placements = filter_masks(inventory, exclude_masks=options.exclude_image_masks)
    findings: list[Finding] = []
    if options.max_image_aspect_distortion is not None:
        findings.append(
            _aspect_distortion_finding(
                placements,
                options.max_image_aspect_distortion,
                exclude_masks=options.exclude_image_masks,
            )
        )
    if (
        options.forbidden_image_encodings
        or options.max_image_bpc is not None
        or options.max_image_bytes is not None
        or options.max_image_dpi is not None
    ):
        findings.append(_image_encoding_finding(placements, options))
    return findings
