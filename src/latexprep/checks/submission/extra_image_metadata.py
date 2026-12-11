"""Bounded SVG, EPS, TIFF and WebP metadata readers for submission privacy checks."""

from __future__ import annotations

import re
import struct
import xml.etree.ElementTree as ET
from typing import Final

from ...core.errors import PreparationError
from ...core.tiff_support import read_tiff_header
from .image_metadata_decoders import ImageScanLimits, MetadataText

_SVG_COMMENT_RE: Final = re.compile(r"<!--(.*?)-->", re.DOTALL)
_EPS_DSC_HEADER_RE: Final = re.compile(
    rb"^%%(Creator|Title|Author|For|CreationDate|DocumentData|BoundingBox):\s*(.+)$",
    re.MULTILINE,
)
_TIFF_GPS_IFD_TAG: Final = 0x8825
_TIFF_XMP_TAG: Final = 700
_MAX_TIFF_IFDS: Final = 64
_TIFF_TEXT_TAGS: Final = {
    0x010E: "ImageDescription",
    0x010F: "Make",
    0x0110: "Model",
    0x0131: "Software",
    0x013B: "Artist",
    0x013C: "HostComputer",
    0x8298: "Copyright",
}
_SVG_METADATA_TAGS: Final = frozenset(
    {"title", "desc", "metadata", "creator", "publisher", "subject", "description", "rights"}
)


def svg_metadata(data: bytes, limits: ImageScanLimits) -> MetadataText:
    """Decode XML comments, title/desc/metadata tags and creator attributes from an SVG file."""
    text = MetadataText(limits)
    decoded = data.decode("utf-8", errors="replace")
    if "<!ENTITY" in decoded.upper():
        raise PreparationError("SVG file contains unsupported XML entity declarations")
    for match in _SVG_COMMENT_RE.finditer(decoded):
        comment = match.group(1).strip()
        if comment:
            text.append("SVG comment", comment)
    try:
        root = ET.fromstring(decoded)
    except ET.ParseError as error:
        raise PreparationError("SVG file is not well-formed XML") from error
    for elem in root.iter():
        local = elem.tag.rsplit("}", 1)[-1].lower()
        if local in _SVG_METADATA_TAGS:
            body = " ".join("".join(elem.itertext()).split()).strip()
            if body:
                text.append(f"SVG <{local}>", body)
        for attr_name, attr_val in elem.attrib.items():
            attr_local = attr_name.rsplit("}", 1)[-1].lower()
            if attr_local in {"docname", "export-filename", "version"} and attr_val.strip():
                text.append(f"SVG @{attr_local}", attr_val.strip())
    return text


def eps_metadata(data: bytes, limits: ImageScanLimits) -> MetadataText:
    """Decode PostScript DSC metadata headers (``%%Creator``, ``%%Title``, etc.) from EPS."""
    text = MetadataText(limits)
    head = data[: min(len(data), limits.max_block_bytes)]
    if not head.startswith((b"%!PS-Adobe", b"\xc5\xd0\xd3\xc6")):
        raise PreparationError("EPS file lacks a PostScript/DOS-EPS header")
    for match in _EPS_DSC_HEADER_RE.finditer(head):
        field_name = match.group(1).decode("ascii", errors="replace")
        value = match.group(2).decode("latin-1", errors="replace").strip()
        if value:
            text.append(f"EPS %%{field_name}", value)
    return text


def _read_tiff_entry(
    data: bytes, endian: str, pos: int, text: MetadataText, channel_prefix: str
) -> None:
    """Decode one 12-byte TIFF IFD entry into ``text`` when it carries metadata."""
    tag, kind, length, val_field = struct.unpack_from(f"{endian}HHII", data, pos)
    if tag == _TIFF_GPS_IFD_TAG:
        if kind != 4 or length != 1 or not 8 <= val_field <= len(data) - 6:
            raise PreparationError("TIFF GPS directory reference is invalid")
        text.append(f"{channel_prefix} EXIF GPS", "GPS coordinate IFD present")
        return
    label = "XMP" if tag == _TIFF_XMP_TAG else _TIFF_TEXT_TAGS.get(tag)
    if label is None:
        return
    supported = (1, 2, 7) if tag == _TIFF_XMP_TAG else (2,)
    if kind not in supported or length == 0:
        raise PreparationError("TIFF metadata field has an invalid type or length")
    if length > text.limits.max_block_bytes:
        raise PreparationError("TIFF metadata field exceeds the scan limit")
    start = pos + 8 if length <= 4 else val_field
    if start < 8 or start + length > len(data):
        raise PreparationError("TIFF metadata field extends outside the file")
    value = data[start : start + length].rstrip(b"\x00").decode("utf-8").strip()
    if value:
        text.append(f"{channel_prefix} {label}", value)


def _tiff_directory(data: bytes, endian: str, offset: int) -> tuple[range, int]:
    """Return all entry positions and the next directory offset after validating their bounds."""
    if offset < 8 or offset + 2 > len(data):
        raise PreparationError("TIFF directory offset is invalid")
    (count,) = struct.unpack_from(f"{endian}H", data, offset)
    if count > 4096:
        raise PreparationError("TIFF IFD entry count exceeds limit")
    start = offset + 2
    end = start + 12 * count
    if end + 4 > len(data):
        raise PreparationError("TIFF directory entries or next directory pointer are truncated")
    (next_offset,) = struct.unpack_from(f"{endian}I", data, end)
    return range(start, end, 12), next_offset


def decode_tiff_block(data: bytes, text: MetadataText, *, channel_prefix: str = "TIFF") -> None:
    """Walk TIFF/EXIF IFDs boundedly, decoding text/XMP/GPS tags and EXIF IFD1 thumbnails."""
    endian, ifd_offset = read_tiff_header(data)
    visited: set[int] = set()
    while True:
        if ifd_offset in visited:
            raise PreparationError("TIFF directory chain is cyclic")
        if len(visited) >= _MAX_TIFF_IFDS:
            raise PreparationError("TIFF directory count exceeds the scan limit")
        visited.add(ifd_offset)
        entries, next_ifd = _tiff_directory(data, endian, ifd_offset)
        for pos in entries:
            _read_tiff_entry(data, endian, pos, text, channel_prefix)
        if next_ifd == 0:
            return
        if channel_prefix != "TIFF" and len(visited) == 1:
            text.append(f"{channel_prefix} EXIF Thumbnail", "Embedded IFD1 thumbnail present")
        ifd_offset = next_ifd


def tiff_metadata(data: bytes, limits: ImageScanLimits) -> MetadataText:
    """Decode metadata tags, XMP, and GPS from a TIFF file (multi-page aware)."""
    text = MetadataText(limits)
    decode_tiff_block(data, text, channel_prefix="TIFF")
    return text


def webp_metadata(data: bytes, limits: ImageScanLimits) -> MetadataText:
    """Decode ``EXIF`` and ``XMP `` chunks from a RIFF WebP container."""
    if len(data) < 12 or data[:4] != b"RIFF" or data[8:12] != b"WEBP":
        raise PreparationError("WebP file lacks a valid RIFF/WEBP header")
    text = MetadataText(limits)
    pos = 12
    chunks = 0
    while pos + 8 <= len(data) and chunks < 4096:
        chunks += 1
        fourcc = data[pos : pos + 4]
        (size,) = struct.unpack_from("<I", data, pos + 4)
        payload_start = pos + 8
        payload_end = payload_start + size
        if payload_end > len(data):
            raise PreparationError("WebP chunk extends past end of file")
        payload = data[payload_start:payload_end]
        if fourcc == b"XMP ":
            if size > limits.max_block_bytes:
                raise PreparationError("WebP XMP chunk exceeds scan limit")
            try:
                text.append("WebP XMP", payload.decode("utf-8"))
            except UnicodeDecodeError as error:
                raise PreparationError("WebP XMP metadata is not valid UTF-8") from error
        elif fourcc == b"EXIF":
            tiff_bytes = payload[6:] if payload.startswith(b"Exif\x00\x00") else payload
            decode_tiff_block(tiff_bytes, text, channel_prefix="WebP")
        pos = payload_end + (size % 2)
    if pos < len(data):
        if chunks >= 4096:
            raise PreparationError("WebP chunk count exceeded scan limit")
        raise PreparationError("Truncated WebP chunk header")
    return text
