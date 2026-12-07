"""Native Python metadata decoders for SVG, EPS, TIFF, WebP and lossless PNG/JPEG stripping.

All decoders are strictly bounded (no XML entity expansion, no pixel decoding) and return
``MetadataText`` compatible with ``image_metadata_decoders``. Lossless metadata strippers
remove text/EXIF/XMP/IPTC/comment segments from copied PNG and JPEG bytes without re-encoding
pixels, preserving APNG/color chunks and non-default EXIF orientation.
"""

from __future__ import annotations

import re
import struct
import xml.etree.ElementTree as ET
import zlib
from typing import Final

from .errors import PreparationError
from .image_metadata_decoders import ImageScanLimits, MetadataText
from .png_support import PNG_SIGNATURE, iter_png_chunks

_SVG_COMMENT_RE: Final = re.compile(r"<!--(.*?)-->", re.DOTALL)
_EPS_DSC_HEADER_RE: Final = re.compile(
    rb"^%%(Creator|Title|Author|For|CreationDate|DocumentData|BoundingBox):\s*(.+)$",
    re.MULTILINE,
)
_PNG_STRIP_CHUNKS: Final = frozenset({b"tEXt", b"zTXt", b"iTXt", b"eXIf", b"tIME"})
_TIFF_ORIENTATION_TAG: Final = 0x0112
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


def _read_tiff_header(data: bytes) -> tuple[str, int]:
    """Validate a TIFF header and return ``(endian_char, first_ifd_offset)``."""
    if len(data) < 8:
        raise PreparationError("TIFF header is truncated")
    endian = "<" if data[:2] == b"II" else ">" if data[:2] == b"MM" else ""
    if not endian:
        raise PreparationError("TIFF byte-order mark is invalid")
    magic, first_ifd = struct.unpack_from(f"{endian}HI", data, 2)
    if magic != 42:
        raise PreparationError("TIFF magic number is invalid")
    return endian, first_ifd


def _read_tiff_entry(
    data: bytes, endian: str, pos: int, text: MetadataText, channel_prefix: str
) -> None:
    """Decode one 12-byte TIFF IFD entry into ``text`` when it carries metadata."""
    tag, kind, length, val_field = struct.unpack_from(f"{endian}HHII", data, pos)
    if tag == _TIFF_GPS_IFD_TAG and val_field:
        text.append(f"{channel_prefix} EXIF GPS", "GPS coordinate IFD present")
    elif tag == _TIFF_XMP_TAG and length > 0 and val_field + length <= len(data):
        xmp = data[val_field : val_field + min(length, text.limits.max_block_bytes)]
        text.append(f"{channel_prefix} XMP", xmp.decode("utf-8", errors="replace"))
    elif tag in _TIFF_TEXT_TAGS and kind == 2 and length > 0:
        raw = (
            data[pos + 8 : pos + 8 + length]
            if length <= 4
            else data[val_field : val_field + length]
            if val_field + length <= len(data)
            else b""
        )
        value = raw.rstrip(b"\x00").decode("utf-8", errors="replace").strip()
        if value:
            text.append(f"{channel_prefix} {_TIFF_TEXT_TAGS[tag]}", value)


def decode_tiff_block(data: bytes, text: MetadataText, *, channel_prefix: str = "TIFF") -> None:
    """Walk TIFF/EXIF IFDs boundedly, decoding text/XMP/GPS tags and EXIF IFD1 thumbnails."""
    endian, ifd_offset = _read_tiff_header(data)
    visited: set[int] = set()
    is_exif_block = channel_prefix != "TIFF"
    ifd_index = 0
    while ifd_offset > 0 and ifd_offset + 2 <= len(data):
        if ifd_offset in visited:
            break
        if len(visited) >= _MAX_TIFF_IFDS:
            text.limit(f"{channel_prefix} IFD count exceeded scan limit")
            break
        visited.add(ifd_offset)
        (count,) = struct.unpack_from(f"{endian}H", data, ifd_offset)
        if count > 4096:
            raise PreparationError("TIFF IFD entry count exceeds limit")
        pos = ifd_offset + 2
        for _ in range(count):
            if pos + 12 > len(data):
                text.limit(f"{channel_prefix} IFD entry truncated")
                return
            _read_tiff_entry(data, endian, pos, text, channel_prefix)
            pos += 12
        if pos + 4 > len(data):
            break
        (next_ifd,) = struct.unpack_from(f"{endian}I", data, pos)
        if is_exif_block and ifd_index == 0 and 0 < next_ifd < len(data):
            text.append(f"{channel_prefix} EXIF Thumbnail", "Embedded IFD1 thumbnail present")
        ifd_offset = next_ifd
        ifd_index += 1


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
            text.append("WebP XMP", payload.decode("utf-8", errors="replace"))
        elif fourcc == b"EXIF":
            tiff_bytes = payload[6:] if payload.startswith(b"Exif\x00\x00") else payload
            if len(tiff_bytes) >= 8 and tiff_bytes[:2] in {b"II", b"MM"}:
                decode_tiff_block(tiff_bytes, text, channel_prefix="WebP")
        pos = payload_end + (size % 2)
    if pos + 8 <= len(data):
        text.limit("WebP chunk count exceeded scan limit")
    return text


def strip_png_metadata(data: bytes) -> tuple[bytes, int]:
    """Strip text, EXIF, and timestamp chunks from PNG bytes losslessly.

    Preserves all rendering, color-management and animation chunks (including APNG
    ``acTL``/``fcTL``/``fdAT``, ``iCCP``, ``cICP``, ``sBIT``).

    Returns:
        ``(cleaned_bytes, removed_chunk_count)``.
    """
    if not data.startswith(PNG_SIGNATURE):
        raise PreparationError("Not a valid PNG file")
    out = bytearray(PNG_SIGNATURE)
    removed = 0
    for chunk_type, chunk_data in iter_png_chunks(data, max_chunks=4096):
        if chunk_type in _PNG_STRIP_CHUNKS:
            removed += 1
            continue
        out += struct.pack(">I", len(chunk_data))
        out += chunk_type
        out += chunk_data
        out += struct.pack(">I", zlib.crc32(chunk_type + chunk_data) & 0xFFFFFFFF)
    return bytes(out), removed


def _extract_exif_orientation(app1_payload: bytes) -> int | None:
    r"""Return EXIF Orientation (1..8) from an ``Exif\x00\x00`` APP1 payload, or ``None``."""
    if not app1_payload.startswith(b"Exif\x00\x00"):
        return None
    tiff = app1_payload[6:]
    try:
        endian, ifd_offset = _read_tiff_header(tiff)
    except PreparationError:
        return None
    if ifd_offset <= 0 or ifd_offset + 2 > len(tiff):
        return None
    (count,) = struct.unpack_from(f"{endian}H", tiff, ifd_offset)
    pos = ifd_offset + 2
    for _ in range(min(count, 4096)):
        if pos + 12 > len(tiff):
            break
        tag, kind, length = struct.unpack_from(f"{endian}HHI", tiff, pos)
        if tag == _TIFF_ORIENTATION_TAG and kind == 3 and length == 1:
            (orient,) = struct.unpack_from(f"{endian}H", tiff, pos + 8)
            return orient if 1 <= orient <= 8 else None
        pos += 12
    return None


def _minimal_orientation_app1(orientation: int) -> bytes:
    """Build a minimal 32-byte JPEG APP1 segment carrying ONLY EXIF Orientation."""
    # Exif\0\0 + II + 42 + offset 8 + 1 entry (tag 0x0112, SHORT=3, count=1, value) + next=0
    body = b"Exif\x00\x00" + struct.pack(
        "<2sHIHHHIHHI",
        b"II",
        42,
        8,
        1,
        _TIFF_ORIENTATION_TAG,
        3,
        1,
        orientation,
        0,
        0,
    )
    return bytes((0xFF, 0xE1)) + struct.pack(">H", len(body) + 2) + body


def _next_jpeg_marker(data: bytes, pos: int) -> tuple[int, int]:
    """Read the next JPEG marker byte starting at ``pos`` and return ``(marker, next_pos)``."""
    if data[pos] != 0xFF:
        raise PreparationError("Malformed JPEG marker stream")
    while pos < len(data) and data[pos] == 0xFF:
        pos += 1
    if pos >= len(data):
        return 0xD9, pos
    return data[pos], pos + 1


def _scan_entropy_data(data: bytes, start: int) -> int:
    """Advance past entropy-coded scan data (handling 0xFF00 stuffing and RST0-RST7 markers)."""
    pos = start
    end = len(data)
    while pos < end:
        ff = data.find(b"\xff", pos)
        if ff == -1 or ff + 1 >= end:
            return end
        nxt = data[ff + 1]
        if nxt == 0x00 or 0xD0 <= nxt <= 0xD7:
            pos = ff + 2
            continue
        if nxt == 0xFF:
            pos = ff + 1
            continue
        return ff
    return end


def _filter_jpeg_metadata_segment(
    marker: int, segment: bytes, out: bytearray
) -> int:
    """Strip or orientation-minimize a JPEG COM/APP1/APP13 segment; return 1 if changed."""
    payload = segment[2:]
    orient = _extract_exif_orientation(payload) if marker == 0xE1 else None
    if orient is not None and orient != 1:
        minimal = _minimal_orientation_app1(orient)
        out += minimal
        return 1 if payload != minimal[4:] else 0
    return 1


def strip_jpeg_metadata(data: bytes) -> tuple[bytes, int]:
    """Strip COM, APP1 (EXIF/XMP), and APP13 (IPTC) segments from JPEG bytes losslessly.

    Handles multi-scan progressive JPEGs through EOI so inter-scan metadata is also removed,
    and preserves non-default EXIF orientation (values 2..8) in a minimal orientation-only
    APP1 segment so visual presentation never rotates or flips.

    Returns:
        ``(cleaned_bytes, removed_segment_count)``.
    """
    if len(data) < 2 or data[:2] != b"\xff\xd8":
        raise PreparationError("Not a valid JPEG file")
    out = bytearray(b"\xff\xd8")
    pos = 2
    removed = 0
    while pos + 1 < len(data):
        marker, pos = _next_jpeg_marker(data, pos)
        if marker == 0xD9:
            out += b"\xff\xd9"
            break
        if 0xD0 <= marker <= 0xD7 or marker == 0x01:
            out += bytes((0xFF, marker))
            continue
        if pos + 2 > len(data):
            raise PreparationError("Truncated JPEG segment length")
        (seg_len,) = struct.unpack_from(">H", data, pos)
        if seg_len < 2 or pos + seg_len > len(data):
            raise PreparationError("Invalid JPEG segment length")
        seg_end = pos + seg_len
        if marker == 0xDA:
            entropy_end = _scan_entropy_data(data, seg_end)
            out += bytes((0xFF, marker)) + data[pos:entropy_end]
            pos = entropy_end
            continue
        if marker in {0xFE, 0xE1, 0xED}:
            removed += _filter_jpeg_metadata_segment(marker, data[pos:seg_end], out)
        else:
            out += bytes((0xFF, marker)) + data[pos:seg_end]
        pos = seg_end
    return bytes(out), removed
