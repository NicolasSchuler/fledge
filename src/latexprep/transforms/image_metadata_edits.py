"""Remove metadata from copied PNG and JPEG files while preserving pixels and orientation."""

from __future__ import annotations

import struct
import zlib
from typing import Final

from ..core.errors import PreparationError
from ..core.png_support import PNG_SIGNATURE, iter_png_chunks
from ..core.tiff_support import read_tiff_header

_PNG_STRIP_CHUNKS: Final = frozenset({b"tEXt", b"zTXt", b"iTXt", b"eXIf", b"tIME"})
_TIFF_ORIENTATION_TAG: Final = 0x0112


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
        endian, ifd_offset = read_tiff_header(tiff)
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
    """Build a minimal 36-byte JPEG APP1 segment (32-byte payload) carrying EXIF Orientation."""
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
        raise PreparationError("Truncated JPEG marker stream")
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


def _filter_jpeg_metadata_segment(marker: int, segment: bytes, out: bytearray) -> int:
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
    saw_eoi = False
    while pos + 1 < len(data):
        marker, pos = _next_jpeg_marker(data, pos)
        if marker == 0xD9:
            out += b"\xff\xd9"
            saw_eoi = True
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
    if not saw_eoi:
        raise PreparationError("Truncated JPEG file missing EOI marker")
    return bytes(out), removed
