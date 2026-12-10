"""The option schema of the configured PDF measurements, and which checks it enables.

``PdfCheckOptions`` holds every opt-in measurement of the manuscript PDF; a measurement
that is not configured does not run and reports nothing. The validation here is what a
settings file is checked against at load time. This module owns the schema only: the
measurements live in the ``pdf_*_checks`` modules. ``PdfRegion`` and the shared bounds
below are also the schema of the artwork options.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import ClassVar, Literal

from ..errors import SettingsError
from ..limits import MAX_MEASUREMENT_DPI, MIN_MEASUREMENT_DPI
from ..rules.pdf_rule_names import PdfRule
from .option_config import (
    EIGHT_BIT_MAXIMUM,
    EIGHT_BIT_VALUE,
    NONNEGATIVE_NUMBER,
    NONZERO_FRACTION,
    POSITIVE_INTEGER,
    POSITIVE_NUMBER,
    Bounds,
    TextFormat,
    require_choice,
    require_integers,
    require_numbers,
    require_pairs,
    require_records,
    require_text,
    require_unique_strings,
    validate_scalars,
)

# Document-information properties that pdfinfo reports and PDF metadata checks compare.
METADATA_FIELDS = frozenset({"Title", "Author", "Subject", "Keywords", "Creator", "Producer"})

# How a rendered page is sampled for ink, as the pdf_checks and rendered/included artwork
# tables spell it: the resolution, the paper gray value and the gray difference that counts
# as ink. The defaults differ between those tables; the limits do not.
RASTER_SAMPLING_BOUNDS = {
    "raster_dpi": Bounds(MIN_MEASUREMENT_DPI, MAX_MEASUREMENT_DPI),
    "background_gray": EIGHT_BIT_VALUE,
    "ink_difference": Bounds(1, EIGHT_BIT_MAXIMUM),
}
# WCAG contrast ratios run from 1:1 (identical colors) to 21:1 (black on white).
CONTRAST_RATIO_BOUNDS = Bounds(1, 21)
# Entries in one configured list of regions, section budgets or contrast samples.
MAX_REGIONS_PER_POLICY = 300
# Literal PDF figures of the source graph that are inspected for fonts or artwork.
MAX_FIGURE_INPUTS = 300
# Slack, in points, allowed when a text box is compared with the edge of a region or margin.
DEFAULT_GEOMETRY_TOLERANCE_PT = 0.5

# Rules measured from one evidence source; required_pdf_check_tools maps them to tools.
TEXT_GEOMETRY_RULES = frozenset(
    {
        PdfRule.RENDERED_TEXT_SIZE,
        PdfRule.PRINTABLE_TEXT_BOUNDS,
        PdfRule.TEXT_OVERLAP,
        PdfRule.STRANDED_HEADINGS,
    }
)
OBJECT_STRUCTURE_RULES = frozenset(
    {
        PdfRule.DOCUMENT_LANGUAGE,
        PdfRule.ANNOTATION_POLICY,
        PdfRule.ACTION_POLICY,
        PdfRule.BOOKMARKS_POLICY,
        PdfRule.TRANSPARENCY_POLICY,
        PdfRule.OPTIONAL_CONTENT_POLICY,
        PdfRule.SIGNATURES_POLICY,
        PdfRule.LINK_INTEGRITY,
        PdfRule.LINK_BORDERS,
        PdfRule.VIEWER_AND_XMP_SYNC,
        PdfRule.WHITE_OVERPRINT,
    }
)
PAINT_TRACE_RULES = frozenset(
    {
        PdfRule.STROKE_WIDTH,
        PdfRule.COLOR_SPACE_POLICY,
        PdfRule.ASSUMED_TEXT_CONTRAST,
        PdfRule.GRAYSCALE_SEPARATION,
        PdfRule.INVISIBLE_TEXT,
        PdfRule.RICH_BLACK_TEXT,
    }
)
INK_COVERAGE_RULES = frozenset({PdfRule.INK_COVERAGE, PdfRule.COLOR_PAGES})
InkCoverageBox = Literal["crop", "media", "trim"]
VERAPDF_PROFILES = frozenset(
    {"ua2", "ua1", "wt1a", "wt1r", "1a", "1b", "2a", "2b", "2u", "3a", "3b", "3u", "4", "4e", "4f"}
)
# A PDF name as /Name is written, without the slash: annotation subtypes and action types.
_PDF_NAME = re.compile(r"[A-Za-z][A-Za-z0-9]*")


@dataclass(frozen=True, slots=True)
class PdfRegion:
    """A named rectangle in top-left PDF points on one page.

    Construction raises ``SettingsError`` when the name is blank, a number has the wrong type
    or lies outside its bounds, or the right or bottom edge does not lie beyond the left or
    top edge.

    Attributes:
        FIELD_BOUNDS: The bounds :func:`validate_scalars` applies to the page, the edges and
            ``min_text_size_pt``.
        name: The name of the region in findings.
        page: The 1-based page number.
        left_pt: The left edge.
        top_pt: The top edge.
        right_pt: The right edge, right of ``left_pt``.
        bottom_pt: The bottom edge, below ``top_pt``.
        min_text_size_pt: The smallest text size allowed in the region; every text size
            region needs one, and other regions ignore it.
    """

    FIELD_BOUNDS: ClassVar[dict[str, Bounds]] = {
        "page": POSITIVE_INTEGER,
        "left_pt": NONNEGATIVE_NUMBER,
        "top_pt": NONNEGATIVE_NUMBER,
        "right_pt": NONNEGATIVE_NUMBER,
        "bottom_pt": NONNEGATIVE_NUMBER,
        "min_text_size_pt": POSITIVE_NUMBER,
    }

    name: str
    page: int
    left_pt: float
    top_pt: float
    right_pt: float
    bottom_pt: float
    min_text_size_pt: float | None = None

    def __post_init__(self) -> None:
        require_text("name", self.name)
        validate_scalars(self)
        if self.left_pt >= self.right_pt or self.top_pt >= self.bottom_pt:
            raise SettingsError(
                "A region needs right_pt greater than left_pt and bottom_pt greater than top_pt"
            )

    @property
    def box(self) -> tuple[float, float, float, float]:
        """The region as ``(left, top, right, bottom)`` points."""
        return self.left_pt, self.top_pt, self.right_pt, self.bottom_pt


@dataclass(frozen=True, slots=True)
class PdfSectionBudget:
    """A page budget for one named, inclusive page range of the PDF.

    Construction raises ``SettingsError`` when the name is blank, a number has the wrong type
    or lies outside its bounds, or ``end_page`` is before ``start_page``.

    Attributes:
        FIELD_BOUNDS: The bounds :func:`validate_scalars` applies to the page numbers and
            ``max_pages``.
        name: The name of the section in findings.
        start_page: The first page of the range.
        end_page: The last page of the range, not before ``start_page``.
        max_pages: The page budget of the section.
    """

    FIELD_BOUNDS: ClassVar[dict[str, Bounds]] = {
        "start_page": POSITIVE_INTEGER,
        "end_page": POSITIVE_INTEGER,
        "max_pages": POSITIVE_INTEGER,
    }

    name: str
    start_page: int
    end_page: int
    max_pages: int

    def __post_init__(self) -> None:
        require_text("name", self.name)
        validate_scalars(self)
        if self.start_page > self.end_page:
            raise SettingsError("end_page must not be before start_page")


@dataclass(frozen=True, slots=True)
class PdfCheckOptions:
    """Every opt-in measurement of the manuscript PDF; an unset option enables nothing.

    Construction raises ``SettingsError`` when a setting has the wrong type or lies outside
    its bounds, a list is malformed or too long, a text size region lacks its minimum, or
    ``min_text_contrast`` is set without ``contrast_background_rgb``.

    Attributes:
        FIELD_BOUNDS: The bounds :func:`validate_scalars` applies to the sampling, size,
            ratio, contrast and tolerance settings.
        section_budgets: The page budgets of named page ranges.
        min_text_size_pt: The smallest reported text size allowed anywhere.
        text_size_regions: Regions with a minimum text size of their own.
        printable_margins_pt: The margins that text boxes are compared with, as
            [left, top, right, bottom] points.
        printable_regions: The regions that text boxes must lie inside.
        overlap_min_area_ratio: The intersection area ratio from which two text boxes are
            an overlap candidate.
        geometry_tolerance_pt: The slack allowed when a text box is compared with the edge
            of a region or margin.
        min_page_ink_ratio: The smallest share of a rendered page that ink must cover.
        sparse_page_exemptions: The pages exempt from the sparse page check.
        raster_dpi: The resolution of rendered pages.
        background_gray: The paper gray value, 0 to 255.
        ink_difference: The gray difference from the paper that counts as ink.
        required_metadata: The PDF metadata fields that must be present and nonempty.
        expected_metadata: The expected value of each named metadata field, as
            [field, value] pairs.
        require_tagged: Whether the PDF must be reported as tagged.
        require_language: Whether the catalog must declare a language.
        expected_language: The language tag the catalog must declare; unset accepts any
            tag.
        forbidden_annotation_types: The annotation subtypes that must not occur, as PDF
            names without a leading slash.
        forbidden_action_types: The action types that must not occur, as PDF names without
            a leading slash.
        min_stroke_width_pt: The thinnest stroke allowed.
        allowed_color_spaces: The color-space names that rendering may use.
        min_text_contrast: The lowest contrast ratio of text against
            ``contrast_background_rgb``; requires it.
        contrast_background_rgb: The assumed uniform background, as [red, green, blue]
            components from 0 to 1.
        min_grayscale_luminance_difference: The smallest luminance difference between
            distinct colors of a page.
        require_embedded_figure_fonts: Whether the fonts of included PDF figures must be
            embedded.
        forbid_type3_figure_fonts: Whether included PDF figures must not use Type 3 fonts.
        forbid_bookmarks: Whether PDF bookmarks/outlines (``/Outlines``) are forbidden.
        require_bookmarks: Whether non-empty PDF bookmarks/outlines are required.
        forbid_transparency: Whether PDF transparency (``/CA``/``/ca < 1``, ``/SMask``,
            non-Normal ``/BM``) is forbidden.
        forbid_optional_content: Whether optional content layers (``/OCProperties``) are
            forbidden.
        forbid_signatures: Whether PDF digital signature fields/dictionaries are forbidden.
        check_link_destinations: Whether link annotations (GoTo destinations and URIs) are
            checked for broken/draft targets.
        forbid_link_borders: Whether visible link annotation border boxes are forbidden.
        check_pdf_structure_integrity: Whether ``qpdf --check`` structural validation runs.
        require_display_doc_title: Whether ``/ViewerPreferences /DisplayDocTitle true`` is
            required.
        require_xmp_info_sync: Whether XMP ``dc:title``/``dc:creator`` must match InfoDict.
        rendered_printable_margins_pt: Margins ``[left, top, right, bottom]`` checked against
            rendered page ink via ``pdftoppm``.
        rendered_margin_exempt_bands_pt: ``[top_pt, bottom_pt]`` header/footer band heights
            exempt from rendered margin bleed checks.
        detect_invisible_text: Whether hidden, transparent, or micro-font text is flagged.
        min_visible_font_size_pt: Minimum font size in points below which traced text is
            flagged as micro-font text when ``detect_invisible_text`` is enabled.
        verapdf_profile: ISO PDF/UA or PDF/A validation profile passed to optional veraPDF
            (such as ``ua2``, ``ua1``, ``wt1r``, ``2b``, or ``4``); unset runs veraPDF only
            when ``verapdf_profile_file`` is set.
        verapdf_profile_file: Optional path to a custom veraPDF XML validation profile
            passed via ``--profile`` (mutually exclusive with ``verapdf_profile``).
        verapdf_max_failures_displayed: Maximum failed checks reported per rule by
            veraPDF (1 to 1000, default 10) to keep JSON output bounded.
        verapdf_memory_mb: Memory budget in MiB allocated to sandboxed veraPDF JVM runs
            (256 to 8192, default 512).
        max_ink_coverage_pct: Maximum per-page CMYK total area ink coverage percentage
            measured via optional Ghostscript (1 to 400); unset means no limit.
        report_color_pages: Whether optional Ghostscript inventories pages using non-zero
            cyan, magenta, or yellow ink.
        ink_coverage_dpi: Ghostscript rendering DPI for ``ink_cov`` (36 to 300, default 75).
        ink_coverage_box: PDF page box measured by Ghostscript ``ink_cov`` (``"crop"``,
            ``"media"``, or ``"trim"``; default ``"crop"``).
        ink_coverage_icc_profile: Optional ``.icc`` / ``.icm`` output color profile passed
            to Ghostscript ``-sOutputICCProfile`` as a frozen read-only input.
        forbid_rich_black_text: Whether MuPDF traces flag CMYK body text painted in rich
            black instead of pure black.
        forbid_white_overprint: Whether ``qpdf`` rejects reachable ``ExtGState`` dictionaries
            with overprint enabled (``/OP true`` or ``/op true``).
        check_stranded_headings: Whether ``pdftohtml`` text geometry flags heading-sized text
            isolated near the bottom of a page or column.
    """

    FIELD_BOUNDS: ClassVar[dict[str, Bounds]] = {
        **RASTER_SAMPLING_BOUNDS,
        "min_text_size_pt": POSITIVE_NUMBER,
        "geometry_tolerance_pt": NONNEGATIVE_NUMBER,
        "overlap_min_area_ratio": NONZERO_FRACTION,
        "min_page_ink_ratio": NONZERO_FRACTION,
        "min_grayscale_luminance_difference": NONZERO_FRACTION,
        "min_stroke_width_pt": POSITIVE_NUMBER,
        "min_text_contrast": CONTRAST_RATIO_BOUNDS,
        "min_visible_font_size_pt": POSITIVE_NUMBER,
        "max_ink_coverage_pct": Bounds(1, 400),
        "verapdf_max_failures_displayed": Bounds(1, 1000),
        "verapdf_memory_mb": Bounds(256, 8192),
        "ink_coverage_dpi": Bounds(36, 300),
    }

    section_budgets: tuple[PdfSectionBudget, ...] = ()
    min_text_size_pt: float | None = None
    text_size_regions: tuple[PdfRegion, ...] = ()
    printable_margins_pt: tuple[float, float, float, float] | None = None
    printable_regions: tuple[PdfRegion, ...] = ()
    overlap_min_area_ratio: float | None = None
    geometry_tolerance_pt: float = DEFAULT_GEOMETRY_TOLERANCE_PT
    min_page_ink_ratio: float | None = None
    sparse_page_exemptions: tuple[int, ...] = ()
    raster_dpi: int = 36
    background_gray: int = 255
    ink_difference: int = 5
    required_metadata: tuple[str, ...] = ()
    expected_metadata: tuple[tuple[str, str], ...] = ()
    require_tagged: bool = False
    require_language: bool = False
    expected_language: str | None = None
    forbidden_annotation_types: tuple[str, ...] = ()
    forbidden_action_types: tuple[str, ...] = ()
    min_stroke_width_pt: float | None = None
    allowed_color_spaces: tuple[str, ...] = ()
    min_text_contrast: float | None = None
    contrast_background_rgb: tuple[float, float, float] | None = None
    min_grayscale_luminance_difference: float | None = None
    require_embedded_figure_fonts: bool = False
    forbid_type3_figure_fonts: bool = False
    forbid_bookmarks: bool = False
    require_bookmarks: bool = False
    forbid_transparency: bool = False
    forbid_optional_content: bool = False
    forbid_signatures: bool = False
    check_link_destinations: bool = False
    forbid_link_borders: bool = False
    check_pdf_structure_integrity: bool = False
    require_display_doc_title: bool = False
    require_xmp_info_sync: bool = False
    rendered_printable_margins_pt: tuple[float, float, float, float] | None = None
    rendered_margin_exempt_bands_pt: tuple[float, float] = (0.0, 0.0)
    detect_invisible_text: bool = False
    min_visible_font_size_pt: float = 2.0
    verapdf_profile: str | None = None
    verapdf_profile_file: str | None = None
    verapdf_max_failures_displayed: int = 10
    verapdf_memory_mb: int = 512
    max_ink_coverage_pct: float | None = None
    report_color_pages: bool = False
    ink_coverage_dpi: int = 75
    ink_coverage_box: InkCoverageBox = "crop"
    ink_coverage_icc_profile: str | None = None
    forbid_rich_black_text: bool = False
    forbid_white_overprint: bool = False
    check_stranded_headings: bool = False

    def __post_init__(self) -> None:
        validate_scalars(self)
        self._validate_regions()
        self._validate_geometry()
        self._validate_contrast()
        self._validate_metadata()
        self._validate_names()

    def _validate_regions(self) -> None:
        """Check the section budgets and regions; every text size region needs its minimum.

        Raises:
            SettingsError: A list is not a tuple of budgets or regions, is too long, or holds
                a text size region without ``min_text_size_pt``.
        """
        require_records(
            "section_budgets",
            self.section_budgets,
            PdfSectionBudget,
            max_items=MAX_REGIONS_PER_POLICY,
        )
        for name in ("text_size_regions", "printable_regions"):
            require_records(name, getattr(self, name), PdfRegion, max_items=MAX_REGIONS_PER_POLICY)
        if any(region.min_text_size_pt is None for region in self.text_size_regions):
            raise SettingsError(
                "Every text_size_regions entry needs min_text_size_pt", ("text_size_regions",)
            )

    def _validate_geometry(self) -> None:
        """Check the printable margins and the sparse page exemptions.

        Raises:
            SettingsError: The margins are not four nonnegative numbers, or an exemption is
                not a page number.
        """
        require_numbers(
            "printable_margins_pt",
            self.printable_margins_pt,
            count=4,
            minimum=0,
            description="(left, top, right, bottom)",
            allow_none=True,
        )
        require_numbers(
            "rendered_printable_margins_pt",
            self.rendered_printable_margins_pt,
            count=4,
            minimum=0,
            description="(left, top, right, bottom)",
            allow_none=True,
        )
        require_numbers(
            "rendered_margin_exempt_bands_pt",
            self.rendered_margin_exempt_bands_pt,
            count=2,
            minimum=0,
            description="(top_band, bottom_band)",
        )
        require_integers("sparse_page_exemptions", self.sparse_page_exemptions, minimum=1)
        if self.forbid_bookmarks and self.require_bookmarks:
            raise SettingsError(
                "forbid_bookmarks and require_bookmarks cannot both be enabled",
                ("forbid_bookmarks", "require_bookmarks"),
            )

    def _validate_contrast(self) -> None:
        """Check the contrast background, which ``min_text_contrast`` requires.

        Raises:
            SettingsError: The background is not three numbers from 0 to 1, or
                ``min_text_contrast`` is set without it.
        """
        require_numbers(
            "contrast_background_rgb",
            self.contrast_background_rgb,
            count=3,
            minimum=0,
            maximum=1,
            description="(red, green, blue)",
            allow_none=True,
        )
        if self.min_text_contrast is not None and self.contrast_background_rgb is None:
            raise SettingsError(
                "min_text_contrast requires contrast_background_rgb",
                ("min_text_contrast", "contrast_background_rgb"),
            )

    def _validate_metadata(self) -> None:
        """Check the metadata fields and the expected language.

        Raises:
            SettingsError: A field is unknown or repeated, an expected value is blank, or the
                expected language is blank.
        """
        require_unique_strings("required_metadata", self.required_metadata, choices=METADATA_FIELDS)
        require_pairs(
            "expected_metadata",
            self.expected_metadata,
            first=partial(require_choice, choices=sorted(METADATA_FIELDS)),
            second=require_text,
        )
        require_text("expected_language", self.expected_language, allow_none=True)

    def _validate_names(self) -> None:
        """Check the forbidden PDF names and the allowed color spaces.

        Raises:
            SettingsError: A forbidden type is not a PDF name, or a list repeats an entry.
        """
        for name in ("forbidden_annotation_types", "forbidden_action_types"):
            require_unique_strings(
                name,
                getattr(self, name),
                item_format=TextFormat(_PDF_NAME, "a PDF name without a leading slash"),
            )
        require_unique_strings(
            "allowed_color_spaces", self.allowed_color_spaces, allow_surrounding_whitespace=True
        )
        if self.verapdf_profile is not None:
            require_choice(
                "verapdf_profile",
                self.verapdf_profile,
                choices=sorted(VERAPDF_PROFILES),
            )
        if self.verapdf_profile is not None and self.verapdf_profile_file is not None:
            raise SettingsError(
                "Choose verapdf_profile or verapdf_profile_file, not both",
                ("verapdf_profile", "verapdf_profile_file"),
            )
        if self.verapdf_profile_file is not None:
            require_text("verapdf_profile_file", self.verapdf_profile_file)
            if (
                any(ord(ch) < 32 for ch in self.verapdf_profile_file)
                or Path(self.verapdf_profile_file).suffix.lower() != ".xml"
            ):
                raise SettingsError(
                    "verapdf_profile_file must be a path to a .xml validation profile",
                    ("verapdf_profile_file",),
                )
        if self.ink_coverage_icc_profile is not None:
            require_text("ink_coverage_icc_profile", self.ink_coverage_icc_profile)
            if any(ord(ch) < 32 for ch in self.ink_coverage_icc_profile) or Path(
                self.ink_coverage_icc_profile
            ).suffix.lower() not in {".icc", ".icm"}:
                raise SettingsError(
                    "ink_coverage_icc_profile must be a path to a .icc or .icm color profile",
                    ("ink_coverage_icc_profile",),
                )


def configured_pdf_check_rules(options: PdfCheckOptions) -> list[str]:
    """Return the rules ``options`` enables, in the order their findings are reported."""
    settings = {
        PdfRule.SECTION_PAGE_BUDGET: bool(options.section_budgets),
        PdfRule.RENDERED_TEXT_SIZE: options.min_text_size_pt is not None
        or bool(options.text_size_regions),
        PdfRule.PRINTABLE_TEXT_BOUNDS: options.printable_margins_pt is not None
        or bool(options.printable_regions),
        PdfRule.TEXT_OVERLAP: options.overlap_min_area_ratio is not None,
        PdfRule.SPARSE_PAGES: options.min_page_ink_ratio is not None,
        PdfRule.REQUIRED_METADATA: bool(options.required_metadata),
        PdfRule.METADATA_AGREEMENT: bool(options.expected_metadata),
        PdfRule.TAGGING_PRESENCE: options.require_tagged,
        PdfRule.DOCUMENT_LANGUAGE: options.require_language
        or options.expected_language is not None,
        PdfRule.ANNOTATION_POLICY: bool(options.forbidden_annotation_types),
        PdfRule.ACTION_POLICY: bool(options.forbidden_action_types),
        PdfRule.STROKE_WIDTH: options.min_stroke_width_pt is not None,
        PdfRule.COLOR_SPACE_POLICY: bool(options.allowed_color_spaces),
        PdfRule.ASSUMED_TEXT_CONTRAST: options.min_text_contrast is not None,
        PdfRule.GRAYSCALE_SEPARATION: options.min_grayscale_luminance_difference is not None,
        PdfRule.BOOKMARKS_POLICY: options.forbid_bookmarks or options.require_bookmarks,
        PdfRule.TRANSPARENCY_POLICY: options.forbid_transparency,
        PdfRule.OPTIONAL_CONTENT_POLICY: options.forbid_optional_content,
        PdfRule.SIGNATURES_POLICY: options.forbid_signatures,
        PdfRule.LINK_INTEGRITY: options.check_link_destinations,
        PdfRule.LINK_BORDERS: options.forbid_link_borders,
        PdfRule.STRUCTURAL_INTEGRITY: options.check_pdf_structure_integrity,
        PdfRule.VIEWER_AND_XMP_SYNC: (
            options.require_display_doc_title or options.require_xmp_info_sync
        ),
        PdfRule.RENDERED_MARGIN_BLEED: options.rendered_printable_margins_pt is not None,
        PdfRule.INVISIBLE_TEXT: options.detect_invisible_text,
        PdfRule.VERAPDF_CONFORMANCE: (
            options.verapdf_profile is not None or options.verapdf_profile_file is not None
        ),
        PdfRule.INK_COVERAGE: options.max_ink_coverage_pct is not None,
        PdfRule.COLOR_PAGES: options.report_color_pages,
        PdfRule.RICH_BLACK_TEXT: options.forbid_rich_black_text,
        PdfRule.WHITE_OVERPRINT: options.forbid_white_overprint,
        PdfRule.STRANDED_HEADINGS: options.check_stranded_headings,
    }
    return [name for name, enabled in settings.items() if enabled]


def figure_font_checks_enabled(options: PdfCheckOptions) -> bool:
    """Return whether an input-figure font policy is configured.

    Input-figure font policies need the source graph's included PDF figures.
    """
    return options.require_embedded_figure_fonts or options.forbid_type3_figure_fonts


def required_pdf_check_tools(options: PdfCheckOptions) -> set[str]:
    """Return the external tools the configured measurements run, for setup diagnostics."""
    rules = set(configured_pdf_check_rules(options))
    tools = {"pdfinfo"} if rules else set()
    if rules & TEXT_GEOMETRY_RULES:
        tools.add("pdftohtml")
    if rules & OBJECT_STRUCTURE_RULES or PdfRule.STRUCTURAL_INTEGRITY in rules:
        tools.add("qpdf")
    if rules & PAINT_TRACE_RULES:
        tools.add("mutool")
    if PdfRule.VERAPDF_CONFORMANCE in rules:
        tools.add("verapdf")
    if rules & INK_COVERAGE_RULES:
        tools.add("gs")
    if options.min_page_ink_ratio is not None or options.rendered_printable_margins_pt is not None:
        tools.add("pdftoppm")
    if figure_font_checks_enabled(options):
        tools.add("pdffonts")
    return tools
