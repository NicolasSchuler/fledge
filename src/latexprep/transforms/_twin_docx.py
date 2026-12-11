"""Bounded stdlib .docx XML paragraph reader for optional Grammarly Web export readback.

Private helper for ``transforms.twin_sync``: reads paragraph text out of a ``.docx``
archive using Python's stdlib ``zipfile``, ``xml.parsers.expat`` and
``xml.etree.ElementTree`` with strict file-size caps, stored/deflate compression allowlist,
symlink rejection, nesting depth cap and encoding-independent DTD/entity refusal before XML
parsing. Supports both Transitional and Strict OOXML, preserves Word Track Changes
insertions (``<w:ins>``), omits deletions/move-sources (``<w:del>``, ``<w:moveFrom>``),
avoids duplicating nested paragraphs and preserves basic bold/italic styling for Markdown.
"""

from __future__ import annotations

import io
import zipfile
import zlib
from pathlib import Path
from xml.etree import ElementTree as ET
from xml.parsers import expat

from ..core.errors import PreparationError
from ..core.file_safety import read_regular_file
from ..core.limits import IO_CHUNK_BYTES, MIB
from ..core.twin_model import TwinFormat

MAX_DOCX_BYTES = 16 * MIB
MAX_DOCUMENT_XML_BYTES = 32 * MIB
_MAX_XML_DEPTH = 256
_ALLOWED_COMPRESSION = {zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED}
_ENCRYPTED_FLAGS = 0x01 | 0x40
_WORD_NAMESPACES = (
    "http://schemas.openxmlformats.org/wordprocessingml/2006/main",
    "http://purl.oclc.org/ooxml/wordprocessingml/main",
)
_MC_NS = "http://schemas.openxmlformats.org/markup-compatibility/2006"
_TAG_MC_FALLBACK = f"{{{_MC_NS}}}Fallback"


def _validate_xml_safety(xml_bytes: bytes) -> None:
    """Reject DTD/entity declarations (any encoding) and excessive XML nesting depth."""
    depth = [0]

    def _refuse(*_args: object) -> None:
        raise PreparationError("Refused .docx XML containing DOCTYPE or ENTITY declarations.")

    def _start(_name: str, _attrs: dict[str, str]) -> None:
        depth[0] += 1
        if depth[0] > _MAX_XML_DEPTH:
            raise PreparationError("The word/document.xml entry exceeds the XML depth limit.")

    def _end(_name: str) -> None:
        depth[0] -= 1

    parser = expat.ParserCreate()
    parser.StartDoctypeDeclHandler = _refuse
    parser.EntityDeclHandler = _refuse
    parser.UnparsedEntityDeclHandler = _refuse
    parser.ExternalEntityRefHandler = lambda *_a: (_refuse(), 0)[1]
    parser.StartElementHandler = _start
    parser.EndElementHandler = _end
    try:
        for start in range(0, len(xml_bytes), IO_CHUNK_BYTES):
            parser.Parse(xml_bytes[start : start + IO_CHUNK_BYTES], False)
        parser.Parse(b"", True)
    except expat.ExpatError as error:
        raise PreparationError(f"Could not parse word/document.xml: {error}") from error


def _is_toggle_on(rpr: ET.Element, tag: str, val_attr: str) -> bool:
    """Return whether a WordprocessingML boolean toggle property (``<w:b>``/``<w:i>``) is on."""
    prop = rpr.find(tag)
    if prop is None:
        return False
    val = prop.attrib.get(val_attr)
    if val is None:
        return True
    return val.lower() not in {"0", "false", "off", "none"}


def _run_style(run: ET.Element, ns: str) -> tuple[bool, bool]:
    """Return ``(bold, italic)`` style flags for a ``<w:r>`` element."""
    rpr = run.find(f"{{{ns}}}rPr")
    if rpr is None:
        return False, False
    val_attr = f"{{{ns}}}val"
    return (
        _is_toggle_on(rpr, f"{{{ns}}}b", val_attr),
        _is_toggle_on(rpr, f"{{{ns}}}i", val_attr),
    )


def _collect_run_segments(
    element: ET.Element,
    ns: str,
    style: tuple[bool, bool],
    segments: list[tuple[tuple[bool, bool], str]],
) -> None:
    """Collect visible ``(style, text)`` fragments inside one ``<w:p>`` without nested ``<w:p>``."""
    tag = element.tag
    skip_tags = {
        f"{{{ns}}}del",
        f"{{{ns}}}delText",
        f"{{{ns}}}moveFrom",
        f"{{{ns}}}rPr",
        f"{{{ns}}}pPr",
        f"{{{ns}}}txbxContent",
        _TAG_MC_FALLBACK,
    }
    if tag in skip_tags:
        return
    next_style = _run_style(element, ns) if tag == f"{{{ns}}}r" else style
    if tag == f"{{{ns}}}t" and element.text:
        segments.append((next_style, element.text))
    elif tag == f"{{{ns}}}tab":
        segments.append((next_style, "\t"))
    elif tag in {f"{{{ns}}}br", f"{{{ns}}}cr"}:
        segments.append(((False, False), "\n"))
    for child in element:
        if child.tag == f"{{{ns}}}p":
            continue
        _collect_run_segments(child, ns, next_style, segments)


def _format_styled_span(text: str, *, bold: bool, italic: bool) -> str:
    """Wrap ``text`` in Markdown bold/italic delimiters, keeping outer spaces outside."""
    if not (bold or italic) or not text.strip():
        return text
    lead = text[: len(text) - len(text.lstrip())]
    trail = text[len(text.rstrip()) :]
    core = text.strip()
    if bold and italic:
        return f"{lead}***{core}***{trail}"
    if bold:
        return f"{lead}**{core}**{trail}"
    return f"{lead}*{core}*{trail}"


def _render_paragraph(para: ET.Element, ns: str, fmt: TwinFormat) -> str:
    """Render one ``<w:p>`` element to plain text or styled Markdown."""
    segments: list[tuple[tuple[bool, bool], str]] = []
    _collect_run_segments(para, ns, (False, False), segments)
    if not segments:
        return ""
    if fmt != "md":
        return "".join(text for _, text in segments).strip()
    merged: list[tuple[tuple[bool, bool], str]] = []
    for style, text in segments:
        if merged and merged[-1][0] == style:
            merged[-1] = (style, merged[-1][1] + text)
        else:
            merged.append((style, text))
    rendered = "".join(
        _format_styled_span(text, bold=bold, italic=italic) for (bold, italic), text in merged
    )
    return rendered.strip()


def _collect_body_paragraphs(node: ET.Element, ns: str, out: list[ET.Element]) -> None:
    """Walk ``<w:body>`` once in order, skipping deletions and nested text-box duplicates."""
    skip_tags = {
        f"{{{ns}}}del",
        f"{{{ns}}}moveFrom",
        f"{{{ns}}}txbxContent",
        _TAG_MC_FALLBACK,
    }
    for child in node:
        if child.tag in skip_tags:
            continue
        if child.tag == f"{{{ns}}}p":
            out.append(child)
        else:
            _collect_body_paragraphs(child, ns, out)


def _read_document_xml(archive_bytes: bytes) -> bytes:
    """Extract bounded ``word/document.xml`` bytes from a ``.docx`` ZIP payload."""
    try:
        with zipfile.ZipFile(io.BytesIO(archive_bytes), "r") as zf:
            try:
                info = zf.getinfo("word/document.xml")
            except KeyError as error:
                raise PreparationError(
                    "The .docx file does not contain word/document.xml."
                ) from error
            if info.flag_bits & _ENCRYPTED_FLAGS:
                raise PreparationError("Encrypted .docx archives are not supported.")
            if info.compress_type not in _ALLOWED_COMPRESSION:
                raise PreparationError("Unsupported compression method in .docx archive.")
            if info.file_size > MAX_DOCUMENT_XML_BYTES:
                raise PreparationError(
                    "The word/document.xml entry exceeds the 32 MiB bounded read limit."
                )
            with zf.open(info, "r") as stream:
                xml_bytes = stream.read(MAX_DOCUMENT_XML_BYTES + 1)
    except (
        zipfile.BadZipFile,
        zipfile.LargeZipFile,
        zlib.error,
        EOFError,
        RuntimeError,
    ) as error:
        raise PreparationError(f"Could not open .docx archive: {error}") from error
    if len(xml_bytes) > MAX_DOCUMENT_XML_BYTES:
        raise PreparationError("The word/document.xml entry exceeds the 32 MiB bounded read limit.")
    return xml_bytes


def _detect_word_namespace(root: ET.Element) -> str:
    """Validate that ``root`` is a recognized Transitional or Strict ``<w:document>``."""
    for ns in _WORD_NAMESPACES:
        if root.tag == f"{{{ns}}}document":
            return ns
    raise PreparationError(
        f"Unrecognized .docx root element {root.tag!r}; expected WordprocessingML document."
    )


def read_docx_text(path: Path, *, fmt: TwinFormat = "txt") -> str:
    """Read a ``.docx`` file and return paragraphs separated by blank lines.

    Args:
        path: Regular, non-symlink path to the ``.docx`` file.
        fmt: Target twin format (``"md"`` preserves basic bold/italic run styling).

    Returns:
        UTF-8 paragraph text ready for twin parsing and block alignment.

    Raises:
        PreparationError: The file cannot be read, exceeds limits, contains XML DTD/entity
            declarations, or is malformed or unrecognized OOXML.
    """
    try:
        raw_bytes = read_regular_file(path, MAX_DOCX_BYTES)
    except OSError as error:
        raise PreparationError(f"Could not read .docx file {path}: {error}") from error
    xml_bytes = _read_document_xml(raw_bytes)
    _validate_xml_safety(xml_bytes)
    try:
        root = ET.fromstring(xml_bytes)
    except ET.ParseError as error:
        raise PreparationError(f"Could not parse word/document.xml: {error}") from error

    ns = _detect_word_namespace(root)
    body = root.find(f"{{{ns}}}body")
    if body is None:
        raise PreparationError("The .docx word/document.xml does not contain a <w:body> element.")

    para_elements: list[ET.Element] = []
    _collect_body_paragraphs(body, ns, para_elements)
    paragraphs = [line for para in para_elements if (line := _render_paragraph(para, ns, fmt))]
    return "\n\n".join(paragraphs) + ("\n" if paragraphs else "")
