"""Extended qpdf object-graph and XMP policies (PDF217-PDF224).

Covers bookmarks/outlines (``PDF217``), transparency (``PDF218``), optional content groups
(``PDF219``), digital signatures (``PDF220``), link destination & URI integrity (``PDF221``),
visible link border boxes (``PDF222``), ``qpdf --check`` structural integrity (``PDF223``),
and ``DisplayDocTitle`` / XMP-vs-InfoDict synchronization (``PDF224``).
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from collections.abc import Collection, Mapping
from urllib.parse import urlparse

from ...core.errors import PreparationError
from ...core.findings import Finding
from ...core.measurement_findings import heuristic_finding, measurement_finding, unavailable_finding
from ...core.options.pdf_check_options import PdfCheckOptions
from ...core.rules.pdf_rule_names import PdfRule
from .qpdf_graph import QpdfObjectGraph, normalize_dest_key
from .tool_output import MAX_PARSED_NODES
from .tools import DOCUMENT, PdfToolSession

_NON_NORMAL_BLEND_MODES = frozenset(
    {
        "/Multiply",
        "/Screen",
        "/Overlay",
        "/Darken",
        "/Lighten",
        "/ColorDodge",
        "/ColorBurn",
        "/HardLight",
        "/SoftLight",
        "/Difference",
        "/Exclusion",
        "/Hue",
        "/Saturation",
        "/Color",
        "/Luminosity",
    }
)
_DRAFT_URL_HOST_PREFIXES = ("localhost", "127.0.0.1", "0.0.0.0")
_OVERLEAF_PROJECT_RE = re.compile(r"overleaf\.com/project/", re.IGNORECASE)
_XML_NS = {
    "dc": "http://purl.org/dc/elements/1.1/",
    "rdf": "http://www.w3.org/1999/02/22-rdf-syntax-ns#",
}


def qpdf_check_argv() -> list[str]:
    """Build the ``qpdf --check`` structural validation command."""
    return ["qpdf", "--check", DOCUMENT]


def pdfinfo_meta_argv() -> list[str]:
    """Build the ``pdfinfo -meta`` XMP metadata command."""
    return ["pdfinfo", "-meta", DOCUMENT]


def _unicode_string(value: object) -> str | None:
    """Return the text of a qpdf ``u:`` string, or ``None``."""
    return value[2:] if isinstance(value, str) and value.startswith("u:") else None


def bookmarks_finding(objects: QpdfObjectGraph, options: PdfCheckOptions) -> Finding:
    """Evaluate bookmark presence policies via ``/Root /Outlines`` (``PDF217``)."""
    outlines = objects.resolve(objects.root.get("/Outlines"))
    has_bookmarks = False
    count: int | None = None
    if isinstance(outlines, dict):
        raw_count = outlines.get("/Count")
        if isinstance(raw_count, int):
            count = raw_count
        has_bookmarks = outlines.get("/First") is not None or (count is not None and count != 0)
    violations: list[object] = []
    if options.forbid_bookmarks and has_bookmarks:
        violations.append("PDF catalog contains bookmarks/outlines (/Outlines)")
    if options.require_bookmarks and not has_bookmarks:
        violations.append("PDF catalog lacks non-empty bookmarks/outlines (/Outlines)")
    return measurement_finding(
        PdfRule.BOOKMARKS_POLICY,
        "Checked PDF catalog bookmarks (/Outlines).",
        violations,
        details={
            "has_bookmarks": has_bookmarks,
            "outline_count": count,
            "forbid_bookmarks": options.forbid_bookmarks,
            "require_bookmarks": options.require_bookmarks,
        },
    )


def _is_alpha_less_than_one(value: object) -> bool:
    """Return whether a PDF numeric opacity value is strictly less than 1."""
    return isinstance(value, (int, float)) and not isinstance(value, bool) and float(value) < 1.0


def _transparency_reasons(node: dict[str, object], objects: QpdfObjectGraph) -> list[str]:
    """Return transparency features declared by one reachable dictionary."""
    reasons: list[str] = []
    if _is_alpha_less_than_one(node.get("/CA")):
        reasons.append(f"/CA {node['/CA']}")
    if _is_alpha_less_than_one(node.get("/ca")):
        reasons.append(f"/ca {node['/ca']}")
    smask = objects.resolve(node.get("/SMask"))
    if smask is not None and smask != "/None":
        reasons.append("/SMask")
    bm = objects.resolve(node.get("/BM"))
    if isinstance(bm, str) and bm in _NON_NORMAL_BLEND_MODES:
        reasons.append(f"/BM {bm}")
    elif isinstance(bm, list) and any(item in _NON_NORMAL_BLEND_MODES for item in bm):
        reasons.append("/BM non-Normal")
    return reasons


def transparency_finding(objects: QpdfObjectGraph, _options: PdfCheckOptions) -> Finding:
    """Evaluate ``forbid_transparency`` over reachable graphics-state/XObject dicts (``PDF218``)."""
    violations: list[object] = []
    for node in objects.reachable_dictionaries():
        reasons = _transparency_reasons(node, objects)
        if reasons:
            violations.append(
                {
                    "type": node.get("/Type") or node.get("/Subtype") or "dictionary",
                    "features": reasons,
                }
            )
    return measurement_finding(
        PdfRule.TRANSPARENCY_POLICY,
        "Inspected reachable PDF dictionaries for transparency operators (/CA, /ca, /SMask, /BM).",
        violations,
        details={
            "scope": "Reachable ExtGState/XObject transparency declarations; plain opaque page "
            "/Group dictionaries without alpha < 1 or non-Normal blend modes are excluded.",
        },
    )


def optional_content_finding(objects: QpdfObjectGraph, _options: PdfCheckOptions) -> Finding:
    """Evaluate ``forbid_optional_content`` via ``/Root /OCProperties`` (``PDF219``)."""
    oc = objects.resolve(objects.root.get("/OCProperties"))
    layers: list[str] = []
    if isinstance(oc, dict):
        ocgs = objects.resolve(oc.get("/OCGs"))
        if isinstance(ocgs, list):
            for entry in ocgs[:64]:
                resolved = objects.resolve(entry)
                if isinstance(resolved, dict):
                    name = _unicode_string(objects.resolve(resolved.get("/Name")))
                    layers.append(name or "unnamed layer")
    violations: list[object] = (
        [f"PDF declares optional content layers (/OCProperties): {len(layers)} layer(s)"]
        if isinstance(oc, dict)
        else []
    )
    return measurement_finding(
        PdfRule.OPTIONAL_CONTENT_POLICY,
        "Checked PDF catalog for optional content groups (/OCProperties).",
        violations,
        details={"has_optional_content": isinstance(oc, dict), "layers": layers},
    )


def signatures_finding(objects: QpdfObjectGraph, _options: PdfCheckOptions) -> Finding:
    """Evaluate ``forbid_signatures`` over reachable signature fields/dicts (``PDF220``)."""
    violations: list[object] = [
        {"kind": str(node.get("/Type") or node.get("/FT")), "reason": "digital signature"}
        for node in objects.reachable_dictionaries()
        if node.get("/FT") == "/Sig" or node.get("/Type") == "/Sig"
    ]
    perms = objects.resolve(objects.root.get("/Perms"))
    if isinstance(perms, dict) and any(key in perms for key in ("/DocMDP", "/UR3")):
        violations.append({"kind": "/Perms", "reason": "certification/usage-rights signature"})
    return measurement_finding(
        PdfRule.SIGNATURES_POLICY,
        "Checked reachable PDF objects for digital signatures.",
        violations,
        details={"scope": "Reachable /FT /Sig fields, /Type /Sig dictionaries and /Perms entries."},
    )


def _check_uri_value(uri: str) -> str | None:
    """Return why a link annotation URI looks broken or draft-only, or ``None``."""
    stripped = uri.strip()
    if not stripped:
        return "empty link URI"
    lowered = stripped.lower()
    if lowered.startswith("file://"):
        return "local file:// URI"
    if lowered.startswith("www."):
        return "scheme-less www.* URI"
    if _OVERLEAF_PROJECT_RE.search(stripped):
        return "Overleaf project editor URL"
    try:
        parsed = urlparse(stripped)
        host = (parsed.hostname or "").lower()
    except ValueError:
        return "malformed link URI"
    if host in _DRAFT_URL_HOST_PREFIXES:
        return f"local host URI ({host})"
    return None


def _check_goto_dest(
    objects: QpdfObjectGraph,
    raw_dest: object,
    page_refs: set[str],
    named_dests: dict[str, object],
) -> str | None:
    """Validate an internal GoTo destination against page refs and named destinations."""
    dest = objects.resolve(raw_dest)
    if dest is None or dest == [] or dest in ("u:", "b:", "/"):
        return "empty GoTo destination"
    if isinstance(dest, str):
        key = normalize_dest_key(dest)
        if key not in named_dests:
            return f"missing named destination {key!r}"
        dest = named_dests[key]
        if isinstance(dest, dict) and "/D" in dest:
            dest = objects.resolve(dest["/D"])
    if not isinstance(dest, list) or len(dest) < 2:
        return "malformed GoTo destination array"
    if not isinstance(dest[0], str) or dest[0] not in page_refs:
        return "GoTo destination targets an invalid or missing page"
    return None


def link_integrity_finding(objects: QpdfObjectGraph, _options: PdfCheckOptions) -> Finding:
    """Check link annotations for broken GoTo destinations or bad URIs (``PDF221``)."""
    page_refs = objects.page_reference_set()
    named_dests = objects.named_destinations()
    violations: list[object] = []
    link_count = 0
    for page_num, page in enumerate(objects.pages, 1):
        if not isinstance(page, dict) or "object" not in page:
            raise PreparationError("qpdf page inventory lacks a page object reference")
        page_dict = objects.dictionary(page["object"])
        annots = objects.resolve(page_dict.get("/Annots", []))
        if not isinstance(annots, list):
            continue
        for raw in annots:
            annot = objects.dictionary(raw)
            if annot.get("/Subtype") != "/Link":
                continue
            link_count += 1
            if link_count > MAX_PARSED_NODES:
                raise PreparationError("Link annotations exceed the bounded traversal limit")
            reason = _link_annotation_problem(objects, annot, page_refs, named_dests)
            if reason is not None:
                violations.append({"page": page_num, "reason": reason})
    return measurement_finding(
        PdfRule.LINK_INTEGRITY,
        "Inspected PDF link annotations for broken internal destinations and draft/local URIs.",
        violations,
        details={"link_count": link_count, "named_destination_count": len(named_dests)},
    )


def _link_annotation_problem(
    objects: QpdfObjectGraph,
    annot: dict[str, object],
    page_refs: set[str],
    named_dests: dict[str, object],
) -> str | None:
    """Return a violation description for one ``/Subtype /Link`` annotation, or ``None``."""
    if "/Dest" in annot:
        return _check_goto_dest(objects, annot["/Dest"], page_refs, named_dests)
    if "/A" not in annot:
        return "link annotation has neither /Dest nor /A action"
    action = objects.dictionary(annot["/A"])
    kind = action.get("/S")
    if kind == "/GoTo":
        if "/D" not in action:
            return "GoTo link action lacks /D destination"
        return _check_goto_dest(objects, action["/D"], page_refs, named_dests)
    if kind == "/URI":
        uri = _unicode_string(objects.resolve(action.get("/URI")))
        return "link URI is unreadable" if uri is None else _check_uri_value(uri)
    return None


def _has_visible_link_border(objects: QpdfObjectGraph, annot: dict[str, object]) -> bool:
    """Return whether a ``/Link`` annotation draws a visible border box."""
    bs = objects.resolve(annot.get("/BS"))
    if isinstance(bs, dict) and "/W" in bs:
        width = bs["/W"]
        return isinstance(width, (int, float)) and float(width) > 0
    border = objects.resolve(annot.get("/Border"))
    if isinstance(border, list) and len(border) >= 3:
        width = border[2]
        return isinstance(width, (int, float)) and float(width) > 0
    # Per PDF 1.7 Table 164, absent /Border defaults to [0 0 1] (a 1 pt visible rectangle).
    return True


def link_borders_finding(objects: QpdfObjectGraph, _options: PdfCheckOptions) -> Finding:
    """Flag ``/Link`` annotations with visible rectangular borders (``PDF222``)."""
    violations: list[object] = []
    link_count = 0
    for page_num, page in enumerate(objects.pages, 1):
        if not isinstance(page, dict) or "object" not in page:
            raise PreparationError("qpdf page inventory lacks a page object reference")
        page_dict = objects.dictionary(page["object"])
        annots = objects.resolve(page_dict.get("/Annots", []))
        if not isinstance(annots, list):
            continue
        for raw in annots:
            annot = objects.dictionary(raw)
            if annot.get("/Subtype") != "/Link":
                continue
            link_count += 1
            if _has_visible_link_border(objects, annot):
                violations.append({"page": page_num, "border": annot.get("/Border")})
    return heuristic_finding(
        PdfRule.LINK_BORDERS,
        "Inspected PDF link annotations for visible default border rectangles.",
        violations,
        details={
            "link_count": link_count,
            "scope": "Link /Border and /BS /W entries; default absent /Border is 1 pt.",
        },
    )


def _extract_xmp_fields(xmp_xml: str) -> dict[str, str]:
    """Extract ``dc:title`` and ``dc:creator`` text from ``pdfinfo -meta`` XMP output."""
    start = xmp_xml.find("<")
    if start == -1:
        return {}
    xml_text = xmp_xml[start:]
    if "<!ENTITY" in xml_text.upper():
        raise PreparationError("XMP metadata contains unsupported entity declarations")
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return {}
    extracted: dict[str, str] = {}
    for field_name, tag in (("Title", "dc:title"), ("Author", "dc:creator")):
        parts = [
            " ".join(li.text.split())
            for elem in root.findall(f".//{tag}", _XML_NS)
            for li in elem.findall(".//rdf:li", _XML_NS)
            if li.text and li.text.strip()
        ]
        if parts:
            extracted[field_name] = ", ".join(parts)
    return extracted


def viewer_and_xmp_sync_finding(
    objects: QpdfObjectGraph,
    options: PdfCheckOptions,
    *,
    info_fields: Mapping[str, str] | None = None,
    xmp_output: str | None = None,
) -> Finding:
    """Check ``/ViewerPreferences /DisplayDocTitle`` and XMP-vs-InfoDict sync (``PDF224``)."""
    violations: list[object] = []
    incomplete = False
    display_title: object = None
    if options.require_display_doc_title:
        vp = objects.resolve(objects.root.get("/ViewerPreferences"))
        display_title = vp.get("/DisplayDocTitle") if isinstance(vp, dict) else None
        if display_title is not True:
            violations.append(
                "/ViewerPreferences /DisplayDocTitle is not true (PDF/UA requirement)"
            )
    xmp_fields: dict[str, str] = {}
    if options.require_xmp_info_sync:
        if xmp_output is None:
            incomplete = True
        else:
            xmp_fields = _extract_xmp_fields(xmp_output)
            info = info_fields or {}
            for key in ("Title", "Author"):
                info_val = " ".join(info.get(key, "").split())
                xmp_val = xmp_fields.get(key, "")
                if (info_val or xmp_val) and info_val != xmp_val:
                    violations.append(
                        f"{key} differs between InfoDict ({info_val!r}) and XMP ({xmp_val!r})"
                    )
    return measurement_finding(
        PdfRule.VIEWER_AND_XMP_SYNC,
        "Checked PDF viewer preferences (DisplayDocTitle) and XMP-vs-InfoDict consistency.",
        violations,
        incomplete=incomplete,
        details={
            "display_doc_title": display_title,
            "xmp_fields": xmp_fields,
            "require_display_doc_title": options.require_display_doc_title,
            "require_xmp_info_sync": options.require_xmp_info_sync,
        },
    )


async def measure_structural_integrity(
    session: PdfToolSession, _pages: int, _options: PdfCheckOptions, _rules: Collection[str]
) -> list[Finding]:
    """Run ``qpdf --check`` and fail on structural errors or warnings (``PDF223``)."""
    from ...core.errors import ToolUnavailableError

    try:
        await session.run("structure_check", qpdf_check_argv())
    except ToolUnavailableError as error:
        return [unavailable_finding(PdfRule.STRUCTURAL_INTEGRITY, error)]
    except PreparationError as error:
        message = str(error)
        # qpdf exits 2 on errors and 3 on warnings/repairs.
        if message.startswith(("qpdf failed (2):", "qpdf failed (3):")):
            lines = [line.strip() for line in message.splitlines() if line.strip()]
            return [
                measurement_finding(
                    PdfRule.STRUCTURAL_INTEGRITY,
                    "qpdf --check reported structural errors or warnings.",
                    lines[:10],
                    details={"diagnostics": lines[:20]},
                )
            ]
        return [unavailable_finding(PdfRule.STRUCTURAL_INTEGRITY, error)]
    except OSError as error:
        return [unavailable_finding(PdfRule.STRUCTURAL_INTEGRITY, error)]
    return [
        measurement_finding(
            PdfRule.STRUCTURAL_INTEGRITY,
            "qpdf --check reported no structural errors or warnings.",
            [],
            details={"exit_code": 0},
        )
    ]
