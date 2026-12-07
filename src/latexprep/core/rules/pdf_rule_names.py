"""The names of the ``pdf.*`` rules reported for the manuscript PDF and its input figures.

A rule name is the identity a finding carries and the key the rule catalogue is looked up
by, so it is written once, here. ``OPERATIONAL_PDF_RULES`` are the names without a
catalogue entry: observations of what was read, and diagnostics of why a measurement could
not run. They report facts rather than check a requirement, so they have no public code.
The artwork and comparison checks keep their own names in their own modules.
"""

from __future__ import annotations

from enum import StrEnum


class PdfRule(StrEnum):
    """The names of the ``pdf.*`` rules, grouped by the module that reports them.

    Attributes:
        SECTION_PAGE_BUDGET: Section page budgets.
        RENDERED_TEXT_SIZE: Reported rendered text size.
        PRINTABLE_TEXT_BOUNDS: Printable text bounds.
        TEXT_OVERLAP: Text overlap candidates.
        SPARSE_PAGES: Sparse rendered page candidates.
        REQUIRED_METADATA: Required PDF metadata.
        METADATA_AGREEMENT: Expected PDF metadata agreement.
        TAGGING_PRESENCE: PDF tagging presence.
        DOCUMENT_LANGUAGE: PDF language declaration.
        ANNOTATION_POLICY: PDF annotation type policy.
        ACTION_POLICY: PDF action-name candidates.
        INCLUDED_FIGURE_FONTS: Included PDF figure fonts.
        STROKE_WIDTH: Transformed PDF stroke width.
        COLOR_SPACE_POLICY: Rendering color-space policy.
        ASSUMED_TEXT_CONTRAST: Text contrast against supplied background.
        GRAYSCALE_SEPARATION: Grayscale color separation candidates.
        BOOKMARKS_POLICY: PDF bookmarks/outlines presence policy.
        TRANSPARENCY_POLICY: PDF transparency and blending policy.
        OPTIONAL_CONTENT_POLICY: PDF optional content groups (layers) policy.
        SIGNATURES_POLICY: PDF digital signature policy.
        LINK_INTEGRITY: PDF link destination and URI integrity.
        LINK_BORDERS: PDF link annotation visible border boxes.
        STRUCTURAL_INTEGRITY: PDF structural integrity via qpdf --check.
        VIEWER_AND_XMP_SYNC: PDF DisplayDocTitle and XMP-vs-InfoDict synchronization.
        RENDERED_MARGIN_BLEED: Rendered page-margin ink bleed candidates.
        INVISIBLE_TEXT: Hidden, invisible, or micro-font text candidates.
        VERAPDF_CONFORMANCE: veraPDF ISO PDF/UA and PDF/A conformance validation.
        INK_COVERAGE: Ghostscript CMYK total area ink coverage limit.
        COLOR_PAGES: Ghostscript per-page color vs grayscale page inventory.
        RICH_BLACK_TEXT: MuPDF CMYK 4-plate rich-black text candidates.
        WHITE_OVERPRINT: qpdf ExtGState overprint policy.
        STRANDED_HEADINGS: Stranded headings at column or page bottoms.
        PAGE_LIMIT: Total PDF page limit.
        PAGE_DIMENSIONS: Expected PDF page dimensions.
        PAGE_SIZE_CONSISTENCY: Consistent PDF page dimensions.
        IMAGE_RESOLUTION: Minimum effective image resolution.
        FONT_EMBEDDING: Embedded PDF fonts.
        TYPE3_FONTS: Type 3 PDF fonts.
        ENCRYPTION_POLICY: PDF encryption.
        FORMS_POLICY: PDF forms.
        JAVASCRIPT_POLICY: PDF JavaScript.
        ATTACHMENTS_POLICY: Embedded PDF attachments.
        UNICODE_MAPS: PDF font ToUnicode CMap presence.
        FONT_SUBSETTING: PDF font subsetting policy.
        FONT_FAMILY_POLICY: PDF font family allow/deny policy.
        VERSION_POLICY: PDF compatibility version policy.
        IMAGE_ASPECT_DISTORTION: Raster aspect-ratio distortion policy.
        IMAGE_ENCODING_POLICY: Raster encoding, bit-depth, byte-size and DPI policy.
        GARBLED_TEXT: Garbled or control-character extracted text.
        EXPECTED_HEADINGS: Explicit rendered heading expectations.
        TABLE_STRUCTURE: Tagged table row and cell structure.
        LINK_STRUCTURE: Link tag and annotation associations.
        FIGURE_ALTERNATIVE_TEXT: Nonempty tagged Figure alternative text.
        STRUCTURE_REFERENCES: Structure tree and marked-content reference integrity.
        PAGES: The page count.
        METADATA: The document properties.
        PAGE_GEOMETRY: The page dimensions and boxes.
        ENCRYPTED: Whether the PDF is encrypted.
        FORM: Whether the PDF holds a form.
        JAVASCRIPT: Whether the PDF holds JavaScript.
        FONTS: The font resources and which are not embedded.
        TEXT: Whether every page has extractable text.
        ATTACHMENTS: The embedded files.
        IMAGES: The raster placements.
        ANNOTATION_MEDIA_SCOPE: That annotations and active media are not inspected.
        TOOLS: The versions of the PDF tools.
        INSPECTION_UNAVAILABLE: The inspection could not run.
        GEOMETRY_UNAVAILABLE: The page geometry could not be read.
        FONTS_UNAVAILABLE: The font inventory could not be read.
        TEXT_UNAVAILABLE: The text could not be extracted.
        ATTACHMENTS_UNAVAILABLE: The embedded files could not be listed.
        IMAGES_UNAVAILABLE: The raster placements could not be listed.
        ARTWORK_INPUT_SCOPE: Whether the included PDF figures measured for artwork are the
            complete set.
    """

    # Configured measurements (pdf_checks).
    SECTION_PAGE_BUDGET = "pdf.section_page_budget"
    RENDERED_TEXT_SIZE = "pdf.rendered_text_size"
    PRINTABLE_TEXT_BOUNDS = "pdf.printable_text_bounds"
    TEXT_OVERLAP = "pdf.text_overlap"
    SPARSE_PAGES = "pdf.sparse_pages"
    REQUIRED_METADATA = "pdf.required_metadata"
    METADATA_AGREEMENT = "pdf.metadata_agreement"
    TAGGING_PRESENCE = "pdf.tagging_presence"
    DOCUMENT_LANGUAGE = "pdf.document_language"
    ANNOTATION_POLICY = "pdf.annotation_policy"
    ACTION_POLICY = "pdf.action_policy"
    INCLUDED_FIGURE_FONTS = "pdf.included_figure_fonts"
    STROKE_WIDTH = "pdf.stroke_width"
    COLOR_SPACE_POLICY = "pdf.color_space_policy"
    ASSUMED_TEXT_CONTRAST = "pdf.assumed_text_contrast"
    GRAYSCALE_SEPARATION = "pdf.grayscale_separation"
    BOOKMARKS_POLICY = "pdf.bookmarks_policy"
    TRANSPARENCY_POLICY = "pdf.transparency_policy"
    OPTIONAL_CONTENT_POLICY = "pdf.optional_content_policy"
    SIGNATURES_POLICY = "pdf.signatures_policy"
    LINK_INTEGRITY = "pdf.link_integrity"
    LINK_BORDERS = "pdf.link_borders"
    STRUCTURAL_INTEGRITY = "pdf.structural_integrity"
    VIEWER_AND_XMP_SYNC = "pdf.viewer_and_xmp_sync"
    RENDERED_MARGIN_BLEED = "pdf.rendered_margin_bleed"
    INVISIBLE_TEXT = "pdf.invisible_text"
    VERAPDF_CONFORMANCE = "pdf.verapdf_conformance"
    INK_COVERAGE = "pdf.ink_coverage"
    COLOR_PAGES = "pdf.color_pages"
    RICH_BLACK_TEXT = "pdf.rich_black_text"
    WHITE_OVERPRINT = "pdf.white_overprint"
    STRANDED_HEADINGS = "pdf.stranded_headings"
    # Acceptance policies of the PDF inspection (pdf_inspection).
    PAGE_LIMIT = "pdf.page_limit"
    PAGE_DIMENSIONS = "pdf.page_dimensions"
    PAGE_SIZE_CONSISTENCY = "pdf.page_size_consistency"
    IMAGE_RESOLUTION = "pdf.image_resolution"
    FONT_EMBEDDING = "pdf.font_embedding"
    TYPE3_FONTS = "pdf.type3_fonts"
    ENCRYPTION_POLICY = "pdf.encryption_policy"
    FORMS_POLICY = "pdf.forms_policy"
    JAVASCRIPT_POLICY = "pdf.javascript_policy"
    ATTACHMENTS_POLICY = "pdf.attachments_policy"
    UNICODE_MAPS = "pdf.unicode_maps"
    FONT_SUBSETTING = "pdf.font_subsetting"
    FONT_FAMILY_POLICY = "pdf.font_family_policy"
    VERSION_POLICY = "pdf.version_policy"
    IMAGE_ASPECT_DISTORTION = "pdf.image_aspect_distortion"
    IMAGE_ENCODING_POLICY = "pdf.image_encoding_policy"
    GARBLED_TEXT = "pdf.garbled_text"
    # Tagged-structure and heading checks (pdf_structure_checks).
    EXPECTED_HEADINGS = "pdf.expected_headings"
    TABLE_STRUCTURE = "pdf.table_structure"
    LINK_STRUCTURE = "pdf.link_structure"
    FIGURE_ALTERNATIVE_TEXT = "pdf.figure_alternative_text"
    STRUCTURE_REFERENCES = "pdf.structure_references"
    # Operational observations of the PDF inspection.
    PAGES = "pdf.pages"
    METADATA = "pdf.metadata"
    PAGE_GEOMETRY = "pdf.page_geometry"
    ENCRYPTED = "pdf.encrypted"
    FORM = "pdf.form"
    JAVASCRIPT = "pdf.javascript"
    FONTS = "pdf.fonts"
    TEXT = "pdf.text"
    ATTACHMENTS = "pdf.attachments"
    IMAGES = "pdf.images"
    ANNOTATION_MEDIA_SCOPE = "pdf.annotation_media_scope"
    TOOLS = "pdf.tools"
    # Operational diagnostics: a measurement that could not run or be read.
    INSPECTION_UNAVAILABLE = "pdf.inspection_unavailable"
    GEOMETRY_UNAVAILABLE = "pdf.geometry_unavailable"
    FONTS_UNAVAILABLE = "pdf.fonts_unavailable"
    TEXT_UNAVAILABLE = "pdf.text_unavailable"
    ATTACHMENTS_UNAVAILABLE = "pdf.attachments_unavailable"
    IMAGES_UNAVAILABLE = "pdf.images_unavailable"
    # The scope of the included-figure artwork inputs, reported by the check pipeline.
    ARTWORK_INPUT_SCOPE = "pdf.artwork_input_scope"


OPERATIONAL_PDF_RULES = frozenset(
    {
        PdfRule.PAGES,
        PdfRule.METADATA,
        PdfRule.PAGE_GEOMETRY,
        PdfRule.ENCRYPTED,
        PdfRule.FORM,
        PdfRule.JAVASCRIPT,
        PdfRule.FONTS,
        PdfRule.TEXT,
        PdfRule.ATTACHMENTS,
        PdfRule.IMAGES,
        PdfRule.ANNOTATION_MEDIA_SCOPE,
        PdfRule.TOOLS,
        PdfRule.INSPECTION_UNAVAILABLE,
        PdfRule.GEOMETRY_UNAVAILABLE,
        PdfRule.FONTS_UNAVAILABLE,
        PdfRule.TEXT_UNAVAILABLE,
        PdfRule.ATTACHMENTS_UNAVAILABLE,
        PdfRule.IMAGES_UNAVAILABLE,
        PdfRule.ARTWORK_INPUT_SCOPE,
    }
)
