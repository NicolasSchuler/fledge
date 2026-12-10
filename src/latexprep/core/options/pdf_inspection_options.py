"""Validated option schema for top-level PDF inspection acceptance policies.

Owns ``PdfInspectionOptions`` and ``configured_policy_rules``. Running the Poppler
inventories and evaluating the policies live in ``pdf_inspection``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import ClassVar

from ..errors import SettingsError
from ..rules.pdf_rule_names import PdfRule
from .option_config import (
    NONNEGATIVE_NUMBER,
    POSITIVE_INTEGER,
    POSITIVE_NUMBER,
    Bounds,
    require_text,
    require_unique_strings,
    validate_scalars,
)

_PDF_VERSION_RE = re.compile(r"^\d+\.\d+$")


def parse_pdf_version(value: str) -> tuple[int, int] | None:
    """Parse a ``major.minor`` PDF version string into a comparable integer pair."""
    cleaned = value.strip()
    if not _PDF_VERSION_RE.fullmatch(cleaned):
        return None
    major, minor = cleaned.split(".", 1)
    return int(major), int(minor)


@dataclass(frozen=True, slots=True)
class PdfInspectionOptions:
    """The acceptance policies of the PDF inspection; an unset option enables nothing.

    Lengths ending in ``_pt`` are PDF points. Construction raises ``SettingsError`` when a
    setting has the wrong type or lies outside its bounds, or only one of the expected page
    width and height is set.

    Attributes:
        FIELD_BOUNDS: The bounds :func:`validate_scalars` applies to the numeric settings.
        expected_page_width_pt: The expected page width; set together with the height.
        expected_page_height_pt: The expected page height; set together with the width.
        page_size_tolerance_pt: How far a page size may differ from the expected one, and
            how far the page sizes may spread when they must be consistent.
        require_consistent_page_size: Whether every page must have the same size, within
            the tolerance.
        min_image_dpi: The lowest effective resolution of a raster placement on both axes.
        exclude_image_masks: Whether ``mask`` and ``smask`` entries are excluded from raster
            resolution, distortion and encoding policies.
        require_embedded_fonts: Whether every reported font must be embedded.
        forbid_type3_fonts: Whether Type 3 fonts are forbidden.
        forbid_encryption: Whether the PDF must not be encrypted.
        forbid_forms: Whether the PDF must not hold a form.
        forbid_javascript: Whether the PDF must not hold JavaScript.
        forbid_attachments: Whether the PDF must not hold embedded files.
        allow_accessibility_associated_files: When ``forbid_attachments`` is enabled, allow
            PDF/UA-2 accessibility associated files (such as MathML ``.xml`` payloads).
        require_unicode_maps: Whether reported non-math fonts must carry a ToUnicode CMap.
        require_subset_fonts: Whether reported non-Type-3 fonts must be subsetted.
        allowed_font_families: Font base-name prefixes/families allowed in the PDF.
        forbidden_font_families: Font base-name prefixes/families forbidden in the PDF.
        min_pdf_version: Minimum PDF version (such as ``"1.4"``); unset means no minimum.
        max_pdf_version: Maximum PDF version (such as ``"1.7"``); unset means no maximum.
        max_image_aspect_distortion: The largest allowed ratio of an image placement's
            higher effective DPI to its lower one; it must be greater than ``1.0``, and
            unset means no limit.
        forbidden_image_encodings: Disallowed ``pdfimages`` encoding names (such as
            ``"jbig2"``, ``"jpx"``).
        max_image_bpc: Maximum allowed bits per component for raster images; unset means
            no limit.
        max_image_bytes: Maximum allowed compressed stream size in bytes for one raster
            image; unset means no limit.
        max_image_dpi: Maximum allowed effective DPI on either axis for a raster
            placement; unset means no limit.
    """

    FIELD_BOUNDS: ClassVar[dict[str, Bounds]] = {
        "expected_page_width_pt": POSITIVE_NUMBER,
        "expected_page_height_pt": POSITIVE_NUMBER,
        "page_size_tolerance_pt": NONNEGATIVE_NUMBER,
        "min_image_dpi": POSITIVE_NUMBER,
        "max_image_aspect_distortion": POSITIVE_NUMBER,
        "max_image_bpc": POSITIVE_INTEGER,
        "max_image_bytes": POSITIVE_INTEGER,
        "max_image_dpi": POSITIVE_NUMBER,
    }

    expected_page_width_pt: float | None = None
    expected_page_height_pt: float | None = None
    page_size_tolerance_pt: float = 1.0
    require_consistent_page_size: bool = False
    min_image_dpi: float | None = None
    exclude_image_masks: bool = False
    require_embedded_fonts: bool = False
    forbid_type3_fonts: bool = False
    forbid_encryption: bool = False
    forbid_forms: bool = False
    forbid_javascript: bool = False
    forbid_attachments: bool = False
    allow_accessibility_associated_files: bool = False
    require_unicode_maps: bool = False
    require_subset_fonts: bool = False
    allowed_font_families: tuple[str, ...] = ()
    forbidden_font_families: tuple[str, ...] = ()
    min_pdf_version: str | None = None
    max_pdf_version: str | None = None
    max_image_aspect_distortion: float | None = None
    forbidden_image_encodings: tuple[str, ...] = ()
    max_image_bpc: int | None = None
    max_image_bytes: int | None = None
    max_image_dpi: float | None = None

    def __post_init__(self) -> None:
        validate_scalars(self)
        if (self.expected_page_width_pt is None) != (self.expected_page_height_pt is None):
            raise SettingsError(
                "expected_page_width_pt and expected_page_height_pt must be set together",
                ("expected_page_width_pt", "expected_page_height_pt"),
            )
        if self.max_image_aspect_distortion is not None and self.max_image_aspect_distortion <= 1.0:
            raise SettingsError(
                "max_image_aspect_distortion must be greater than 1.0",
                ("max_image_aspect_distortion",),
            )
        if (
            self.min_image_dpi is not None
            and self.max_image_dpi is not None
            and self.min_image_dpi > self.max_image_dpi
        ):
            raise SettingsError(
                "min_image_dpi must not exceed max_image_dpi",
                ("min_image_dpi", "max_image_dpi"),
            )
        for name in (
            "allowed_font_families",
            "forbidden_font_families",
            "forbidden_image_encodings",
        ):
            require_unique_strings(name, getattr(self, name))
        self._validate_versions()

    def _validate_versions(self) -> None:
        """Validate ``min_pdf_version`` and ``max_pdf_version`` strings and ordering."""
        parsed: dict[str, tuple[int, int]] = {}
        for name in ("min_pdf_version", "max_pdf_version"):
            value = getattr(self, name)
            require_text(name, value, expected="a PDF version such as '1.7'", allow_none=True)
            if value is not None:
                version = parse_pdf_version(value)
                if version is None:
                    raise SettingsError(
                        f"{name} must be a PDF version in MAJOR.MINOR form (such as '1.7')",
                        (name,),
                    )
                parsed[name] = version
        if (
            "min_pdf_version" in parsed
            and "max_pdf_version" in parsed
            and parsed["min_pdf_version"] > parsed["max_pdf_version"]
        ):
            raise SettingsError(
                "min_pdf_version must not exceed max_pdf_version",
                ("min_pdf_version", "max_pdf_version"),
            )


def configured_policy_rules(options: PdfInspectionOptions, max_pages: int | None) -> list[str]:
    """Return the policy rules that ``options`` and ``max_pages`` enable, in report order.

    Args:
        options: The inspection options.
        max_pages: The page limit, or ``None``.

    Returns:
        The enabled policy rules.
    """
    values = {
        PdfRule.PAGE_LIMIT: max_pages is not None,
        PdfRule.PAGE_DIMENSIONS: options.expected_page_width_pt is not None,
        PdfRule.PAGE_SIZE_CONSISTENCY: options.require_consistent_page_size,
        PdfRule.IMAGE_RESOLUTION: options.min_image_dpi is not None,
        PdfRule.FONT_EMBEDDING: options.require_embedded_fonts,
        PdfRule.TYPE3_FONTS: options.forbid_type3_fonts,
        PdfRule.ENCRYPTION_POLICY: options.forbid_encryption,
        PdfRule.FORMS_POLICY: options.forbid_forms,
        PdfRule.JAVASCRIPT_POLICY: options.forbid_javascript,
        PdfRule.ATTACHMENTS_POLICY: options.forbid_attachments,
        PdfRule.UNICODE_MAPS: options.require_unicode_maps,
        PdfRule.FONT_SUBSETTING: options.require_subset_fonts,
        PdfRule.FONT_FAMILY_POLICY: bool(
            options.allowed_font_families or options.forbidden_font_families
        ),
        PdfRule.VERSION_POLICY: (
            options.min_pdf_version is not None or options.max_pdf_version is not None
        ),
        PdfRule.IMAGE_ASPECT_DISTORTION: options.max_image_aspect_distortion is not None,
        PdfRule.IMAGE_ENCODING_POLICY: bool(
            options.forbidden_image_encodings
            or options.max_image_bpc is not None
            or options.max_image_bytes is not None
            or options.max_image_dpi is not None
        ),
    }
    return [rule for rule, enabled in values.items() if enabled]
