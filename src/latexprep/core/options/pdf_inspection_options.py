"""Validated option schema for top-level PDF inspection acceptance policies.

Owns ``PdfInspectionOptions`` and ``configured_policy_rules``. Running the Poppler
inventories and evaluating the policies live in ``pdf_inspection``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import ClassVar

from ..errors import SettingsError
from ..rules.pdf_rule_names import PdfRule
from .option_config import NONNEGATIVE_NUMBER, POSITIVE_NUMBER, Bounds, validate_scalars


@dataclass(frozen=True, slots=True)
class PdfInspectionOptions:
    """The acceptance policies of the PDF inspection; an unset option enables nothing.

    Lengths ending in ``_pt`` are PDF points. Construction raises ``SettingsError`` when a
    setting has the wrong type or lies outside its bounds, or only one of the expected page
    width and height is set.

    Attributes:
        FIELD_BOUNDS: The bounds :func:`validate_scalars` applies to the page size, tolerance
            and image resolution settings.
        expected_page_width_pt: The expected page width; set together with the height.
        expected_page_height_pt: The expected page height; set together with the width.
        page_size_tolerance_pt: How far a page size may differ from the expected one, and
            how far the page sizes may spread when they must be consistent.
        require_consistent_page_size: Whether every page must have the same size, within
            the tolerance.
        min_image_dpi: The lowest effective resolution of a raster placement on both axes.
        require_embedded_fonts: Whether every reported font must be embedded.
        forbid_type3_fonts: Whether Type 3 fonts are forbidden.
        forbid_encryption: Whether the PDF must not be encrypted.
        forbid_forms: Whether the PDF must not hold a form.
        forbid_javascript: Whether the PDF must not hold JavaScript.
        forbid_attachments: Whether the PDF must not hold embedded files.
    """

    FIELD_BOUNDS: ClassVar[dict[str, Bounds]] = {
        "expected_page_width_pt": POSITIVE_NUMBER,
        "expected_page_height_pt": POSITIVE_NUMBER,
        "page_size_tolerance_pt": NONNEGATIVE_NUMBER,
        "min_image_dpi": POSITIVE_NUMBER,
    }

    expected_page_width_pt: float | None = None
    expected_page_height_pt: float | None = None
    page_size_tolerance_pt: float = 1.0
    require_consistent_page_size: bool = False
    min_image_dpi: float | None = None
    require_embedded_fonts: bool = False
    forbid_type3_fonts: bool = False
    forbid_encryption: bool = False
    forbid_forms: bool = False
    forbid_javascript: bool = False
    forbid_attachments: bool = False

    def __post_init__(self) -> None:
        validate_scalars(self)
        if (self.expected_page_width_pt is None) != (self.expected_page_height_pt is None):
            raise SettingsError(
                "expected_page_width_pt and expected_page_height_pt must be set together",
                ("expected_page_width_pt", "expected_page_height_pt"),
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
    }
    return [rule for rule, enabled in values.items() if enabled]
