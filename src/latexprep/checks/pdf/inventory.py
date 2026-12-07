"""Bounded single-PDF inspection and explicitly configured acceptance policies.

Every inspection reads the same Poppler inventories (geometry, fonts, text, attachments
and images) and reports what they show; it then evaluates only the acceptance policies
the user configured. A failed measurement makes the observation and each of its
configured policies inconclusive, never a pass. The opt-in measurements that run only
when configured belong to ``pdf_checks``; this module is the always-on inventory.
"""

from __future__ import annotations

import math
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import NamedTuple

from ...core.errors import PreparationError
from ...core.findings import EvidenceKind, Finding
from ...core.measurement_findings import TOOL_FAILURE_SUGGESTION, unavailable_finding
from ...core.options.pdf_inspection_options import (
    PdfInspectionOptions as PdfInspectionOptions,
)
from ...core.options.pdf_inspection_options import (
    configured_policy_rules as configured_policy_rules,
)
from ...core.resource_budget import ResourceBudget
from ...core.rules.pdf_rule_names import PdfRule
from ...runtime.command_runner import CommandRunner
from ._inventory_policies import (
    extra_font_policy_findings,
    extra_image_policy_findings,
    garbled_text_finding,
    image_resolution_finding,
    parse_optional_int,
    parse_size_bytes,
    version_policy_finding,
)
from .job_sessions import PdfJobSessions
from .tool_output import (
    PdfFont,
    font_inventory,
    inventory_rows,
    normalized_text_pages,
    parse_page_sizes,
)
from .tools import (
    SharedPdfSession,
    ToolMeasurement,
    attachment_list_argv,
    font_inventory_argv,
    image_list_argv,
    layout_text_argv,
    page_boxes_argv,
    preflight_pdf,
    run_tool_measurements,
)

_POINT_UNIT = "PDF points (1/72 inch)"
# Placement kinds in the pdfimages -list type column: stencil is a one-bit /ImageMask image.
_IMAGE_TYPES = frozenset({"image", "stencil", "mask", "smask"})
# Columns of a pdfimages -list row: page num type width height color comp bpc enc interp
# object ID x-ppi y-ppi size ratio.
_IMAGE_INVENTORY_COLUMNS = 16
# The object column, and what an inline image, which has no object, shows there.
_OBJECT_COLUMN = 10
_INLINE_OBJECT = "[inline]"
# Placements below the minimum DPI that the message names; the rest are counted.
_MAX_LOW_DPI_LISTED = 8
_POLICY_SUGGESTIONS = {
    PdfRule.PAGE_LIMIT: "Review the total page budget, including references and appendices.",
    PdfRule.PAGE_DIMENSIONS: "Check the configured paper size and PDF page boxes.",
    PdfRule.PAGE_SIZE_CONSISTENCY: "Use a consistent page size, including inserted PDF pages.",
    PdfRule.IMAGE_RESOLUTION: "Use higher-resolution inputs or reduce the rendered raster size.",
    PdfRule.FONT_EMBEDDING: "Embed the listed font resources when generating the PDF or figures.",
    PdfRule.TYPE3_FONTS: "Replace the listed Type 3 font resources with an allowed font type.",
    PdfRule.ENCRYPTION_POLICY: "Export an unencrypted PDF when this policy is required.",
    PdfRule.FORMS_POLICY: "Remove form fields from a separate submission PDF copy.",
    PdfRule.JAVASCRIPT_POLICY: "Remove JavaScript from a separate submission PDF copy.",
    PdfRule.ATTACHMENTS_POLICY: "Remove embedded files from a separate submission PDF copy.",
}


class FontPolicyOutcome(NamedTuple):
    """The fonts of one inventory that break each font policy, in inventory order.

    Attributes:
        nonembedded: The fonts that are not embedded.
        type3: The Type 3 fonts.
        violations: The fonts that break an enabled policy.
    """

    nonembedded: list[PdfFont]
    type3: list[PdfFont]
    # Fonts that break a policy that is switched on; the observations above ignore the switches.
    violations: list[PdfFont]


def evaluate_font_policy(
    inventory: Sequence[PdfFont], *, require_embedded: bool, forbid_type3: bool
) -> FontPolicyOutcome:
    """Apply the embedding and Type 3 font policies to a ``font_inventory``.

    The single definition of a violating font for the manuscript PDF, where the policies
    are separate findings that each read their own list, and for input figures, which
    report the fonts breaking any enabled policy.

    Args:
        inventory: The fonts to check.
        require_embedded: Whether every font must be embedded.
        forbid_type3: Whether Type 3 fonts are forbidden.

    Returns:
        The nonembedded fonts, the Type 3 fonts and the fonts that break an enabled
        policy.
    """
    nonembedded = [font for font in inventory if not font.embedded]
    type3 = [font for font in inventory if font.is_type3]
    violations = [
        font
        for font in inventory
        if (require_embedded and not font.embedded) or (forbid_type3 and font.is_type3)
    ]
    return FontPolicyOutcome(nonembedded, type3, violations)


def _policy_finding(
    rule: PdfRule,
    message: str,
    *,
    violated: bool,
    details: dict[str, object],
    incomplete: bool = False,
) -> Finding:
    """Report the outcome of a configured policy, with its suggestion when it is violated.

    Args:
        rule: The policy rule.
        message: The message of the finding.
        violated: Whether the PDF breaks the policy.
        details: The details of the finding.
        incomplete: Whether the evidence is incomplete.

    Returns:
        A failed error when violated, else a passed info finding.
    """
    return Finding(
        rule,
        message,
        severity="error" if violated else "info",
        status="failed" if violated else "passed",
        evidence_kind=EvidenceKind.DERIVED,
        incomplete=incomplete,
        details=details,
        suggestion=_POLICY_SUGGESTIONS.get(rule) if violated else None,
    )


def _unavailable(rule: str, error: Exception) -> Finding:
    """Report ``rule`` as unavailable evidence, with the suggestion for a tool failure."""
    return unavailable_finding(rule, error, suggestion=TOOL_FAILURE_SUGGESTION)


@dataclass(frozen=True, slots=True)
class _InspectionContext:
    """What every inventory evaluation of one inspection shares.

    Attributes:
        pages: The number of pages of the PDF.
        options: The inspection options.
        configured_rules: The configured policy rules.
    """

    pages: int
    options: PdfInspectionOptions
    configured_rules: frozenset[str]


def _document_findings(
    pages: int, fields: dict[str, str], max_pages: int | None, options: PdfInspectionOptions
) -> list[Finding]:
    """Report the page count, the configured page limit and the document properties.

    Args:
        pages: The number of pages of the PDF.
        fields: The document properties.
        max_pages: The page limit, or ``None``.
        options: The inspection options.

    Returns:
        The findings.
    """
    findings = [
        Finding(
            PdfRule.PAGES,
            f"PDF contains {pages} pages.",
            severity="info",
            status="passed",
            details={"pages": pages, "scope": "Total pages, including references and appendices."},
        )
    ]
    if max_pages is not None:
        findings.append(
            _policy_finding(
                PdfRule.PAGE_LIMIT,
                f"PDF has {pages} total pages; configured maximum: {max_pages}.",
                violated=pages > max_pages,
                details={
                    "pages": pages,
                    "maximum": max_pages,
                    "scope": "All pages, including references and appendices.",
                },
            )
        )
    findings.append(
        Finding(
            PdfRule.METADATA,
            "PDF document properties were read.",
            severity="info",
            status="passed",
            details={"properties": fields},
        )
    )
    if (version_finding := version_policy_finding(fields, options)) is not None:
        findings.append(version_finding)
    return findings


def _geometry_findings(output: str, context: _InspectionContext) -> list[Finding]:
    """Report the page sizes and the configured page size policies.

    Args:
        output: The page box output of pdfinfo.
        context: What every inventory evaluation shares.

    Returns:
        The findings.

    Raises:
        PreparationError: The page sizes cannot be parsed.
    """
    options = context.options
    sizes = parse_page_sizes(output, context.pages)
    findings = [
        Finding(
            PdfRule.PAGE_GEOMETRY,
            "PDF page dimensions and boxes were read for every page.",
            severity="info",
            status="passed",
            details={"dimensions_pt": sizes, "boxes": output, "unit": _POINT_UNIT},
        )
    ]
    if options.expected_page_width_pt is not None and options.expected_page_height_pt is not None:
        expected = (options.expected_page_width_pt, options.expected_page_height_pt)
        differing = [
            page
            for page, size in enumerate(sizes, 1)
            if any(
                abs(value - target) > options.page_size_tolerance_pt
                for value, target in zip(size, expected, strict=True)
            )
        ]
        findings.append(
            _policy_finding(
                PdfRule.PAGE_DIMENSIONS,
                f"Expected {expected[0]:g} × {expected[1]:g} PDF points "
                f"within {options.page_size_tolerance_pt:g} points; "
                f"differing pages: {differing or 'none'}.",
                violated=bool(differing),
                details={
                    "expected_pt": expected,
                    "tolerance_pt": options.page_size_tolerance_pt,
                    "dimensions_pt": sizes,
                    "differing_pages": differing,
                    "unit": _POINT_UNIT,
                    "orientation": (
                        "Width and height are ordered as reported by pdfinfo; "
                        "not swapped automatically."
                    ),
                },
            )
        )
    if options.require_consistent_page_size:
        # Max-minus-min enforces the tolerance for every pair of pages, not
        # just against a reference page that could hide opposite deviations.
        spread = tuple(
            max(size[axis] for size in sizes) - min(size[axis] for size in sizes) for axis in (0, 1)
        )
        findings.append(
            _policy_finding(
                PdfRule.PAGE_SIZE_CONSISTENCY,
                f"Page width/height ranges span {spread[0]:g}/{spread[1]:g} PDF points; "
                f"maximum permitted spread: {options.page_size_tolerance_pt:g} points.",
                violated=any(value > options.page_size_tolerance_pt for value in spread),
                details={
                    "dimensions_pt": sizes,
                    "range_pt": spread,
                    "tolerance_pt": options.page_size_tolerance_pt,
                    "unit": _POINT_UNIT,
                },
            )
        )
    return findings


# pdfinfo prints the Form feature as "none", "AcroForm" or "XFA".
_FORM_PRESENCE = {"none": False, "acroform": True, "xfa": True}


def _feature_presence(name: str, value: str | None) -> bool | None:
    """Return whether pdfinfo reports a document feature present, or ``None`` if unrecognized.

    The other features print "no", or "yes" optionally followed by detail such as the
    encryption permissions.

    Args:
        name: The feature as pdfinfo names it, such as ``Form``.
        value: What pdfinfo printed for the feature, or ``None``.

    Returns:
        Whether the feature is present, or ``None`` when ``value`` is missing or
        unrecognized.
    """
    if value is None:
        return None
    value = value.lower()
    if name == "Form":
        return _FORM_PRESENCE.get(value)
    if value == "no":
        return False
    return True if re.match(r"yes(?:\s|$)", value) else None


class _Feature(NamedTuple):
    """A document feature pdfinfo reports, the rule that observes it and the policy on it.

    Attributes:
        name: The feature as pdfinfo names it.
        observation: The rule that reports the feature.
        policy: The rule of the policy that forbids the feature.
        forbidden: Whether the options forbid the feature.
    """

    name: str
    observation: PdfRule
    policy: PdfRule
    forbidden: Callable[[PdfInspectionOptions], bool]


_FEATURES = (
    _Feature(
        "Encrypted", PdfRule.ENCRYPTED, PdfRule.ENCRYPTION_POLICY, lambda o: o.forbid_encryption
    ),
    _Feature("Form", PdfRule.FORM, PdfRule.FORMS_POLICY, lambda o: o.forbid_forms),
    _Feature(
        "JavaScript", PdfRule.JAVASCRIPT, PdfRule.JAVASCRIPT_POLICY, lambda o: o.forbid_javascript
    ),
)


def _feature_findings(fields: dict[str, str], options: PdfInspectionOptions) -> list[Finding]:
    """Report each document feature and the configured policies that forbid one.

    Args:
        fields: The document properties.
        options: The inspection options.

    Returns:
        The observation of each feature, each followed by its policy when configured.
    """
    findings: list[Finding] = []
    for feature in _FEATURES:
        name = feature.name
        value = fields.get(name)
        present = _feature_presence(name, value)
        findings.append(
            Finding(
                feature.observation,
                f"{name}: {value}."
                if value is not None
                else f"{name} was not reported by pdfinfo.",
                severity="info" if present is not None else "warning",
                status="passed" if present is not None else "inconclusive",
                details={"value": value, "scope": "pdfinfo document-level feature reporting"},
            )
        )
        if not feature.forbidden(options):
            continue
        if present is None:
            findings.append(
                _unavailable(
                    feature.policy,
                    PreparationError(f"pdfinfo did not report a recognized {name} value"),
                )
            )
        else:
            findings.append(
                _policy_finding(
                    feature.policy,
                    f"{name}: {value}; the configured policy requires absence.",
                    violated=present,
                    details={
                        "value": value,
                        "scope": (
                            "pdfinfo document-level feature reporting; "
                            "arbitrary media/annotations are not covered."
                        ),
                    },
                )
            )
    return findings


def _font_reports(fonts: list[PdfFont]) -> list[dict[str, object]]:
    """Return the report rows of ``fonts``."""
    return [font.to_report() for font in fonts]


def _font_findings(output: str, context: _InspectionContext) -> list[Finding]:
    """Report the font inventory and the configured font policies.

    Args:
        output: The font inventory output of pdffonts.
        context: What every inventory evaluation shares.

    Returns:
        The findings.
    """
    options = context.options
    inventory = font_inventory(output)
    fonts = evaluate_font_policy(
        inventory,
        require_embedded=options.require_embedded_fonts,
        forbid_type3=options.forbid_type3_fonts,
    )
    missing = [font.name for font in fonts.nonembedded]
    findings = [
        Finding(
            PdfRule.FONTS,
            f"Inspected {len(inventory)} font resources; {len(missing)} are not embedded.",
            severity="warning" if missing else "info",
            status="failed" if missing else "passed",
            details={
                "fonts": _font_reports(inventory),
                "nonembedded": missing,
                "scope": (
                    "Font resources reported by pdffonts; "
                    "source-figure attribution is not established."
                ),
            },
        )
    ]
    if options.require_embedded_fonts:
        if not inventory:
            findings.append(
                _unavailable(
                    PdfRule.FONT_EMBEDDING,
                    PreparationError(
                        "No font resources were reported; an embedding requirement cannot "
                        "establish text/font coverage for outlined or image-only content"
                    ),
                )
            )
        else:
            findings.append(
                _policy_finding(
                    PdfRule.FONT_EMBEDDING,
                    f"Unembedded fonts: {', '.join(missing) or 'none'}; "
                    "all reported font resources must be embedded.",
                    violated=bool(missing),
                    details={"nonembedded": missing, "fonts": _font_reports(inventory)},
                )
            )
    if options.forbid_type3_fonts:
        type3 = fonts.type3
        findings.append(
            _policy_finding(
                PdfRule.TYPE3_FONTS,
                "Type 3 fonts: "
                f"{', '.join(font.name for font in type3) or 'none'}; "
                "the configured policy forbids Type 3.",
                violated=bool(type3),
                details={"type3_fonts": _font_reports(type3), "inspected_fonts": len(inventory)},
            )
        )
    findings.extend(extra_font_policy_findings(inventory, options))
    return findings


def _text_findings(output: str, context: _InspectionContext) -> list[Finding]:
    """Report the pages without extractable text.

    Args:
        output: The extracted text.
        context: What every inventory evaluation shares.

    Returns:
        One finding, inconclusive when a page has no text.
    """
    text_pages = normalized_text_pages(output, context.pages)
    empty = [page for page, value in enumerate(text_pages, 1) if not value.strip()]
    findings = [
        Finding(
            PdfRule.TEXT,
            "Extractable text is present on every page."
            if not empty
            else (
                "Some pages have no extractable text; image-only, blank, or outlined "
                "content may be intentional."
            ),
            severity="warning" if empty else "info",
            status="inconclusive" if empty else "passed",
            details={
                "extracted_characters": len(output),
                "pages_without_text": empty,
                "scope": "Text extraction, not OCR or semantic readability.",
            },
        )
    ]
    if (garbled := garbled_text_finding(text_pages)) is not None:
        findings.append(garbled)
    return findings


def _attachment_findings(output: str, context: _InspectionContext) -> list[Finding]:
    """Report the embedded files and the configured attachment policy.

    Args:
        output: The attachment list of pdfdetach.
        context: What every inventory evaluation shares.

    Returns:
        The findings.

    Raises:
        PreparationError: pdfdetach reported no count or an incomplete inventory.
    """
    match = re.search(r"^(\d+) embedded files\s*$", output, re.MULTILINE)
    if match is None:
        raise PreparationError("pdfdetach did not report its attachment count")
    count = int(match[1])
    entries_raw = re.findall(r"^(\d+):\s*(\S.*)$", output, re.MULTILINE)
    if [int(index) for index, _ in entries_raw] != list(range(1, count + 1)):
        raise PreparationError("pdfdetach did not return a complete attachment inventory")
    findings = [
        Finding(
            PdfRule.ATTACHMENTS,
            f"PDF contains {count} embedded files.",
            severity="info",
            status="passed",
            details={"count": count, "inventory": output},
        )
    ]
    if context.options.forbid_attachments:
        exempt: list[str] = []
        unverified_xml: list[str] = []
        if context.options.allow_accessibility_associated_files:
            for _, raw_name in entries_raw:
                cleaned = raw_name.strip()
                lowered = cleaned.lower()
                if lowered.endswith((".mml", ".mathml")) or (
                    lowered.endswith(".xml") and ("mathml" in lowered or "mml" in lowered)
                ):
                    exempt.append(cleaned)
                elif lowered.endswith(".xml"):
                    unverified_xml.append(cleaned)
        remaining = count - len(exempt) - len(unverified_xml)
        if remaining == 0 and unverified_xml:
            findings.append(
                Finding(
                    PdfRule.ATTACHMENTS_POLICY,
                    f"PDF contains {len(unverified_xml)} XML embedded file(s) whose PDF/UA "
                    "associated-file (/AF) status cannot be confirmed from pdfdetach alone.",
                    severity="error",
                    status="inconclusive",
                    evidence_kind=EvidenceKind.DERIVED,
                    incomplete=True,
                    details={
                        "count": count,
                        "disallowed_count": remaining,
                        "exempt_associated_files": exempt,
                        "unverified_xml_files": unverified_xml,
                        "inventory": output,
                    },
                )
            )
        else:
            findings.append(
                _policy_finding(
                    PdfRule.ATTACHMENTS_POLICY,
                    f"PDF contains {remaining + len(unverified_xml)} disallowed embedded files"
                    + (
                        f" ({len(exempt)} accessibility MathML associated file(s) exempt)"
                        if exempt
                        else ""
                    )
                    + "; configured maximum: 0.",
                    violated=(remaining + len(unverified_xml)) > 0,
                    details={
                        "count": count,
                        "disallowed_count": remaining + len(unverified_xml),
                        "exempt_associated_files": exempt,
                        "unverified_xml_files": unverified_xml,
                        "inventory": output,
                    },
                )
            )
    return findings


@dataclass(frozen=True, slots=True)
class RasterPlacement:
    """One row of the pdfimages inventory: a raster placed on a page, with full metadata.

    Attributes:
        page: The page number.
        number: The image number pdfimages reports.
        image_type: The placement kind, such as ``image`` or ``stencil``.
        width_px: The width of the image, in pixels.
        height_px: The height of the image, in pixels.
        x_dpi: The effective horizontal resolution.
        y_dpi: The effective vertical resolution.
        color_space: The color space column (such as ``rgb``, ``cmyk``, ``gray``, ``-``).
        components: Number of color components, or ``None``.
        bpc: Bits per component, or ``None``.
        encoding: The stream encoding (such as ``jpeg``, ``image``, ``jbig2``).
        interpolated: Whether interpolation is enabled, or ``None``.
        object_number: PDF object number, or ``None`` for inline images.
        object_id: PDF generation number, or ``None`` for inline images.
        size_bytes: Reported stream size in bytes, or ``None``.
        ratio: Reported compression ratio string (such as ``5.8%`` or ``-``).
    """

    page: int
    number: int
    image_type: str
    width_px: int
    height_px: int
    x_dpi: float
    y_dpi: float
    color_space: str = "-"
    components: int | None = None
    bpc: int | None = None
    encoding: str = "-"
    interpolated: bool | None = None
    object_number: int | None = None
    object_id: int | None = None
    size_bytes: int | None = None
    ratio: str = "-"

    @property
    def dpi_unknown(self) -> bool:
        """Whether a resolution is unknown, which pdfimages reports as zero."""
        return self.x_dpi == 0 or self.y_dpi == 0

    @property
    def lowest_dpi(self) -> float:
        """The lower of the two resolutions."""
        return min(self.x_dpi, self.y_dpi)

    @property
    def aspect_distortion(self) -> float | None:
        """Return ``max(x_dpi, y_dpi) / min(x_dpi, y_dpi)``, or ``None`` when DPI is unknown."""
        if self.dpi_unknown:
            return None
        return max(self.x_dpi, self.y_dpi) / min(self.x_dpi, self.y_dpi)

    def to_report(self) -> dict[str, object]:
        """Return the placement as a report row."""
        return {
            "page": self.page,
            "number": self.number,
            "type": self.image_type,
            "width_px": self.width_px,
            "height_px": self.height_px,
            "color_space": self.color_space,
            "components": self.components,
            "bpc": self.bpc,
            "encoding": self.encoding,
            "interpolated": self.interpolated,
            "object": self.object_number,
            "id": self.object_id,
            "x_dpi": self.x_dpi,
            "y_dpi": self.y_dpi,
            "size_bytes": self.size_bytes,
            "ratio": self.ratio,
        }


def _placement_reports(placements: list[RasterPlacement]) -> list[dict[str, object]]:
    """Return the report rows of ``placements``."""
    return [placement.to_report() for placement in placements]


def _inventory_values(line: str) -> list[str]:
    """Split one pdfimages inventory row into its columns.

    An inline image has no object, and pdfimages prints one ``[inline]`` across the
    object and ID columns, so that row has one value fewer; both columns then hold
    ``[inline]``.

    Args:
        line: The row.

    Returns:
        The values of all columns, in header order.

    Raises:
        PreparationError: The row has another number of values.
    """
    values = line.split()
    if len(values) == _IMAGE_INVENTORY_COLUMNS - 1 and values[_OBJECT_COLUMN] == _INLINE_OBJECT:
        values.insert(_OBJECT_COLUMN + 1, _INLINE_OBJECT)
    if len(values) != _IMAGE_INVENTORY_COLUMNS:
        raise PreparationError("pdfimages returned an unrecognized image inventory row")
    return values


def parse_image_inventory(output: str, pages: int) -> list[RasterPlacement]:
    """Parse the pdfimages inventory into raster placements.

    Inline images are placements like the others; the inventory does not keep their
    object numbers.

    Args:
        output: The image list of pdfimages.
        pages: The number of pages of the PDF.

    Returns:
        The placements, in inventory order.

    Raises:
        PreparationError: The header or a row is unrecognized, or a row holds invalid
            measurements.
    """
    inventory: list[RasterPlacement] = []
    header = (
        "page num type width height color comp bpc enc interp object ID x-ppi y-ppi size ratio"
    ).split()
    for line in inventory_rows(output, header, "pdfimages"):
        values = _inventory_values(line)
        try:
            interp_raw = values[9].lower()
            interpolated = True if interp_raw == "yes" else False if interp_raw == "no" else None
            placement = RasterPlacement(
                page=int(values[0]),
                number=int(values[1]),
                image_type=values[2],
                width_px=int(values[3]),
                height_px=int(values[4]),
                color_space=values[5],
                components=parse_optional_int(values[6]),
                bpc=parse_optional_int(values[7]),
                encoding=values[8],
                interpolated=interpolated,
                object_number=parse_optional_int(values[10]),
                object_id=parse_optional_int(values[11]),
                x_dpi=float(values[12]),
                y_dpi=float(values[13]),
                size_bytes=parse_size_bytes(values[14]),
                ratio=values[15],
            )
        except ValueError as error:
            raise PreparationError("pdfimages returned invalid image measurements") from error
        if (
            placement.page not in range(1, pages + 1)
            or placement.number < 0
            or min(placement.width_px, placement.height_px) < 1
            or placement.image_type not in _IMAGE_TYPES
            or not all(
                math.isfinite(dpi) and dpi >= 0 for dpi in (placement.x_dpi, placement.y_dpi)
            )
        ):
            raise PreparationError("pdfimages returned invalid image measurements")
        inventory.append(placement)
    return inventory


def _image_findings(output: str, context: _InspectionContext) -> list[Finding]:
    """Report the raster placements and the configured image policies.

    Args:
        output: The image list of pdfimages.
        context: What every inventory evaluation shares.

    Returns:
        The findings.

    Raises:
        PreparationError: The image list cannot be parsed.
    """
    inventory = parse_image_inventory(output, context.pages)
    findings = [
        Finding(
            PdfRule.IMAGES,
            f"Measured {len(inventory)} reported raster placements, including masks.",
            severity="info",
            status="passed",
            evidence_kind=EvidenceKind.DERIVED,
            details={
                "images": _placement_reports(inventory),
                "scope": (
                    "Effective x/y PPI and stream metadata from pdfimages for each reported "
                    "placement, including masks; vector artwork has no raster-DPI test."
                ),
            },
        )
    ]
    if context.options.min_image_dpi is not None:
        findings.append(
            image_resolution_finding(
                inventory,
                context.options.min_image_dpi,
                exclude_masks=context.options.exclude_image_masks,
            )
        )
    findings.extend(extra_image_policy_findings(inventory, context.options))
    return findings


def _inspection_measurements(context: _InspectionContext) -> tuple[ToolMeasurement, ...]:
    """Return the inventory commands, in report order; every one runs whatever is configured.

    Each also gates the policies that read it: when its command fails, its own
    ``*_unavailable`` observation and each configured policy of its are inconclusive.
    """

    def measurement(
        name: str,
        argv: list[str],
        unavailable: PdfRule,
        policies: tuple[PdfRule, ...],
        evaluate: Callable[[str, _InspectionContext], list[Finding]],
    ) -> ToolMeasurement:
        """Describe one inventory command and the rules its failure makes inconclusive.

        Args:
            name: The name of the measurement.
            argv: The command.
            unavailable: The rule that reports the command's failure.
            policies: The policies that read the command's output; only the configured
                ones are inconclusive when it fails.
            evaluate: Turns the command's output into findings.

        Returns:
            The measurement.
        """
        configured = (policy for policy in policies if policy in context.configured_rules)
        return ToolMeasurement(
            name,
            argv,
            (unavailable, *configured),
            lambda result: evaluate(result.stdout, context),
            suggestion=TOOL_FAILURE_SUGGESTION,
        )

    return (
        measurement(
            "geometry",
            page_boxes_argv(context.pages),
            PdfRule.GEOMETRY_UNAVAILABLE,
            (PdfRule.PAGE_DIMENSIONS, PdfRule.PAGE_SIZE_CONSISTENCY),
            _geometry_findings,
        ),
        measurement(
            "fonts",
            font_inventory_argv(),
            PdfRule.FONTS_UNAVAILABLE,
            (
                PdfRule.FONT_EMBEDDING,
                PdfRule.TYPE3_FONTS,
                PdfRule.UNICODE_MAPS,
                PdfRule.FONT_SUBSETTING,
                PdfRule.FONT_FAMILY_POLICY,
            ),
            _font_findings,
        ),
        measurement("text", layout_text_argv(), PdfRule.TEXT_UNAVAILABLE, (), _text_findings),
        measurement(
            "attachments",
            attachment_list_argv(),
            PdfRule.ATTACHMENTS_UNAVAILABLE,
            (PdfRule.ATTACHMENTS_POLICY,),
            _attachment_findings,
        ),
        measurement(
            "images",
            image_list_argv(),
            PdfRule.IMAGES_UNAVAILABLE,
            (
                PdfRule.IMAGE_RESOLUTION,
                PdfRule.IMAGE_ASPECT_DISTORTION,
                PdfRule.IMAGE_ENCODING_POLICY,
            ),
            _image_findings,
        ),
    )


def required_inspection_tools() -> set[str]:
    """Return the external tools of the inspection, which runs every measurement above.

    Each tool is the command of a measurement's argument list, so the set cannot drift
    from what the inspection runs; pdfinfo also reads the document properties first.
    """
    context = _InspectionContext(1, PdfInspectionOptions(), frozenset())
    return {"pdfinfo", *(item.argv[0] for item in _inspection_measurements(context))}


def _annotation_media_scope_finding() -> Finding:
    """Report that annotations and active media are outside the scope of this inspection."""
    return Finding(
        PdfRule.ANNOTATION_MEDIA_SCOPE,
        (
            "Arbitrary annotations and active media are not inspected by this "
            "Poppler adapter; their absence is unverified."
        ),
        # A scope disclaimer, not an observation: it must not make an otherwise
        # clean inspection an advisory outcome.
        severity="info",
        status="skipped",
        suggestion="Use a structural PDF checker before relying on these objects being absent.",
    )


async def inspect_pdf_inventory(
    pdf: Path,
    work: Path,
    runner: CommandRunner,
    max_pages: int | None = None,
    *,
    options: PdfInspectionOptions | None = None,
    budget: ResourceBudget | None = None,
    session: SharedPdfSession | None = None,
    sessions: PdfJobSessions | None = None,
) -> list[Finding]:
    """Measure a PDF and evaluate only explicitly configured acceptance constraints.

    Args:
        pdf: The PDF to inspect.
        work: The workspace, in which the PDF is frozen when there is no shared session.
        runner: Runs the PDF tools.
        max_pages: The page limit, or ``None``.
        options: The inspection options; ``None`` uses the defaults, which enable no policy.
        budget: The resource budget, or ``None``.
        session: A shared session for ``pdf``, which supplies the frozen PDF and remembered
            measurements; the ``pdf.tools`` finding still lists exactly the tools this
            inspection relied on.
        sessions: The job's PDF session registry, used when ``session`` is ``None`` to
            share frozen copies and measurements across checks of the same PDF.

    Returns:
        The findings, in report order.
    """
    options = options or PdfInspectionOptions()
    configured = configured_policy_rules(options, max_pages)
    if session is None and sessions is not None and sessions.serves(runner, budget):
        session = sessions.pdf(pdf).session
    # The inspection runs under exactly the supplied budget; its failures name the tool step.
    preflight = await preflight_pdf(
        pdf,
        work,
        runner,
        budget,
        [PdfRule.INSPECTION_UNAVAILABLE, *configured],
        default_to_runner_budget=False,
        suggestion=TOOL_FAILURE_SUGGESTION,
        session=session,
    )
    if isinstance(preflight, list):
        return preflight
    tools, fields, pages = preflight.session, preflight.fields, preflight.pages
    context = _InspectionContext(pages, options, frozenset(configured))
    geometry, *inventories = await run_tool_measurements(tools, _inspection_measurements(context))
    return [
        *_document_findings(pages, fields, max_pages, options),
        *geometry,
        *_feature_findings(fields, options),
        *(finding for findings in inventories for finding in findings),
        _annotation_media_scope_finding(),
        Finding(
            PdfRule.TOOLS,
            "PDF tool versions were recorded.",
            severity="info",
            status="passed",
            details={"tools": tools.tool_versions()},
        ),
    ]
