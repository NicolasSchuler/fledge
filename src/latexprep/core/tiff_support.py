"""TIFF byte order and first directory offset shared by privacy scans and EXIF edits."""

from __future__ import annotations

import struct

from .errors import PreparationError


def read_tiff_header(data: bytes) -> tuple[str, int]:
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
