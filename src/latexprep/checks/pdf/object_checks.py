"""Catalog-language, annotation and action policies read from qpdf's object data.

qpdf's JSON supplies the document's object structure: the resolved catalog, page
annotation arrays and every reachable dictionary. These checks speak only for what the
objects declare. They do not classify executable semantics, read content streams or
look at orphan objects. This module owns the three object policies; the object graph is
``pdf_qpdf_graph`` and running qpdf is ``pdf_tools``.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Mapping

from ...core.errors import PreparationError
from ...core.findings import Finding, Severity
from ...core.measurement_findings import heuristic_finding, measurement_finding, unavailable_finding
from ...core.options.pdf_check_options import PdfCheckOptions
from ...core.rules.pdf_rule_names import PdfRule
from ._object_policies import (
    bookmarks_finding,
    link_borders_finding,
    link_integrity_finding,
    optional_content_finding,
    pdfinfo_meta_argv,
    signatures_finding,
    transparency_finding,
    viewer_and_xmp_sync_finding,
)
from ._print_and_conformance import white_overprint_finding
from .qpdf_graph import QpdfObjectGraph
from .tool_output import MAX_PARSED_NODES
from .tools import PdfToolSession, ToolMeasurement, qpdf_objects_argv


def _language_finding(objects: QpdfObjectGraph, options: PdfCheckOptions) -> Finding:
    """Check the catalog's language declaration against the options.

    A declaration that is not a decoded text string makes the finding incomplete; the
    expected language is compared without regard to case.

    Args:
        objects: The object graph.
        options: The PDF check options, which may name the expected language.

    Returns:
        The finding, with a violation for a missing, empty or different language.
    """
    raw = objects.resolve(objects.root.get("/Lang"))
    language = raw[2:].strip() if isinstance(raw, str) and raw.startswith("u:") else None
    expected = options.expected_language
    violations: list[object] = []
    if raw is None or language == "":
        violations.append(
            "The PDF catalog declares no language"
            + (f"; the configured language is {expected!r}." if expected else ".")
        )
    elif (
        language is not None and expected is not None and language.casefold() != expected.casefold()
    ):
        violations.append(
            f"Catalog language {language!r} differs from the configured language {expected!r}."
        )
    return measurement_finding(
        PdfRule.DOCUMENT_LANGUAGE,
        "Checked the catalog language declaration.",
        violations,
        incomplete=raw is not None and language is None,
        details={
            "declared_language": language,
            "expected": expected,
            "scope": "Declaration presence/exact language-tag agreement, not the language of "
            "the prose.",
        },
    )


def _annotation_finding(objects: QpdfObjectGraph, options: PdfCheckOptions) -> Finding:
    """Report the page annotations whose subtype is forbidden.

    Args:
        objects: The object graph.
        options: The PDF check options, which list the forbidden annotation types.

    Returns:
        The finding, with a violation for every forbidden annotation.

    Raises:
        PreparationError: A page or annotation object is malformed, or the annotations
            exceed the traversal limit.
    """
    annotations: list[object] = []
    count = 0
    for page_number, page in enumerate(objects.pages, 1):
        if not isinstance(page, dict) or "object" not in page:
            raise PreparationError("qpdf page inventory lacks a page object reference")
        page_object = objects.dictionary(page["object"])
        values = objects.resolve(page_object.get("/Annots", []))
        if not isinstance(values, list):
            raise PreparationError("qpdf page annotation inventory is malformed")
        for value in values:
            annotation = objects.dictionary(value)
            subtype = objects.resolve(annotation.get("/Subtype"))
            if not isinstance(subtype, str) or not subtype.startswith("/"):
                raise PreparationError("An annotation has no measurable subtype")
            count += 1
            if count > MAX_PARSED_NODES:
                raise PreparationError("Page annotations exceed the bounded traversal limit")
            if subtype[1:] in options.forbidden_annotation_types:
                annotations.append({"page": page_number, "type": subtype[1:]})
    return measurement_finding(
        PdfRule.ANNOTATION_POLICY,
        "Inspected page annotation object subtypes.",
        annotations,
        details={
            "annotation_count": count,
            "forbidden_types": list(options.forbidden_annotation_types),
            "scope": "Page Annots arrays; content-stream drawings and inaccessible "
            "orphan objects excluded.",
        },
    )


def _action_finding(objects: QpdfObjectGraph, options: PdfCheckOptions) -> Finding:
    """Report reachable PDF action dictionaries whose action type (``/S``) is forbidden.

    Scoped to dictionaries carrying ``/Type /Action`` or attached to action keys
    (``/A``, ``/AA``, ``/OpenAction``, ``/Next``), avoiding false matches on structure
    elements or transparency groups that also use ``/S``.

    Args:
        objects: The object graph.
        options: The PDF check options, which list the forbidden action types.

    Returns:
        An advisory finding, with a candidate for every match.

    Raises:
        PreparationError: The traversal exceeds its bounds.
    """
    actions: list[object] = []
    for node in objects.action_dictionaries():
        subtype = objects.resolve(node.get("/S"))
        if (
            isinstance(subtype, str)
            and subtype.startswith("/")
            and subtype[1:] in options.forbidden_action_types
        ):
            actions.append(subtype[1:])
    return heuristic_finding(
        PdfRule.ACTION_POLICY,
        "Scanned reachable action dictionaries for configured action names.",
        actions,
        details={
            "forbidden_types": list(options.forbidden_action_types),
            "scope": "Reachable action dictionaries (/Type /Action, /A, /AA, /OpenAction, /Next); "
            "a match is an action candidate requiring context review. "
            "Opaque streams and unreferenced objects are excluded; no malware-free claim.",
        },
    )


# Each object check, and the severity of its finding when its evidence is unavailable.
_OBJECT_CHECKS: tuple[
    tuple[str, Callable[[QpdfObjectGraph, PdfCheckOptions], Finding], Severity], ...
] = (
    (PdfRule.DOCUMENT_LANGUAGE, _language_finding, "error"),
    (PdfRule.ANNOTATION_POLICY, _annotation_finding, "error"),
    (PdfRule.ACTION_POLICY, _action_finding, "warning"),
    (PdfRule.BOOKMARKS_POLICY, bookmarks_finding, "error"),
    (PdfRule.TRANSPARENCY_POLICY, transparency_finding, "error"),
    (PdfRule.OPTIONAL_CONTENT_POLICY, optional_content_finding, "error"),
    (PdfRule.SIGNATURES_POLICY, signatures_finding, "error"),
    (PdfRule.LINK_INTEGRITY, link_integrity_finding, "error"),
    (PdfRule.LINK_BORDERS, link_borders_finding, "warning"),
    (PdfRule.WHITE_OVERPRINT, white_overprint_finding, "error"),
)


def _object_findings(
    output: str,
    pages: int,
    options: PdfCheckOptions,
    rules: Collection[str],
    *,
    info_fields: Mapping[str, str] | None = None,
    xmp_output: str | None = None,
) -> list[Finding]:
    """Run the configured object checks on qpdf's output.

    A check whose part of the object graph is incomplete becomes unavailable evidence, and
    the other checks keep their observations.

    Args:
        output: The qpdf JSON output.
        pages: The number of pages of the PDF.
        options: The PDF check options.
        rules: The configured object rules.
        info_fields: Document properties from ``pdfinfo`` (for XMP sync).
        xmp_output: Raw XML output from ``pdfinfo -meta`` (for XMP sync).

    Returns:
        One finding per configured rule.

    Raises:
        PreparationError: The output is not complete, supported object data.
    """
    objects = QpdfObjectGraph(output, pages)
    # Preserve completed observations if another part of the object graph is incomplete.
    result = []
    for rule, check, unavailable_severity in _OBJECT_CHECKS:
        if rule not in rules:
            continue
        try:
            result.append(check(objects, options))
        except PreparationError as error:
            result.append(unavailable_finding(rule, error, severity=unavailable_severity))
    if PdfRule.VIEWER_AND_XMP_SYNC in rules:
        try:
            result.append(
                viewer_and_xmp_sync_finding(
                    objects, options, info_fields=info_fields, xmp_output=xmp_output
                )
            )
        except PreparationError as error:
            result.append(unavailable_finding(PdfRule.VIEWER_AND_XMP_SYNC, error))
    return result


async def measure_object_policies(
    session: PdfToolSession,
    pages: int,
    options: PdfCheckOptions,
    rules: Collection[str],
    *,
    info_fields: Mapping[str, str] | None = None,
) -> list[Finding]:
    """Measure the configured object policies; each of ``rules`` is inconclusive if qpdf fails.

    Args:
        session: The PDF tool session that runs qpdf.
        pages: The number of pages of the PDF.
        options: The PDF check options.
        rules: The configured object rules.
        info_fields: Document properties from ``pdfinfo``, used when ``require_xmp_info_sync``
            is enabled.

    Returns:
        One finding per configured rule.
    """
    xmp_output: str | None = None
    if PdfRule.VIEWER_AND_XMP_SYNC in rules and options.require_xmp_info_sync:
        try:
            xmp_output = await session.measure("xmp", pdfinfo_meta_argv(), lambda res: res.stdout)
        except (PreparationError, OSError):
            xmp_output = None
    severities: dict[str, Severity] = {
        **{str(rule): severity for rule, _, severity in _OBJECT_CHECKS},
        str(PdfRule.VIEWER_AND_XMP_SYNC): "error",
    }
    return await ToolMeasurement(
        "objects",
        qpdf_objects_argv(),
        tuple(rules),
        lambda result: _object_findings(
            result.stdout,
            pages,
            options,
            rules,
            info_fields=info_fields,
            xmp_output=xmp_output,
        ),
        severities=severities,
    ).run(session)
