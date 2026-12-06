"""Write a staged project folder as a reproducible submission ZIP archive.

Packaging uses DEFLATE level 9, the DOS epoch and Unix modes 0644 for files and 0755
for folders, independent of source timestamps and modes, and sorts entries by name, so
the same files always give the same bytes (with the same zlib version). Images that are
already compressed (PNG and JPEG) are stored without recompression: deflating them again
costs time and saves almost nothing. Every file is read through the link-refusing walk
of ``project``, and an archive is never written over an existing file. Reading an
archive back is ``project``'s work.
"""

from __future__ import annotations

import os
import stat
import sys
import zipfile
from pathlib import Path
from typing import BinaryIO

from ..core.cancellation import cancellation_point
from ..core.errors import PreparationError
from ..core.limits import IO_CHUNK_BYTES
from .project import (
    DIRECTORY_FLAGS,
    discard_on_failure,
    folder_entries,
    new_destination,
    open_regular,
    plain_reason,
    source_path,
)
from .project_names import ProjectEntry
from .zip_validation import DOS_DIRECTORY_ATTRIBUTE

_COMPRESSION_LEVEL = 9
# Suffixes of formats whose content is already compressed; such entries are stored.
_STORED_SUFFIXES = frozenset({".png", ".jpg", ".jpeg"})
_FILE_MODE = 0o644
_DIRECTORY_MODE = 0o755
# The "created by" system code of a ZIP entry that carries Unix modes.
_UNIX_SYSTEM = 3


def create_archive(root: Path, archive: Path) -> None:
    """Write every staged file and directory without a wrapper or an overwrite.

    Args:
        root: The staged project folder.
        archive: The ZIP file to create; it must not exist and must lie outside ``root``.

    Raises:
        PreparationError: ``root`` is not a directory, ``archive`` exists or lies inside
            ``root``, or reading a file or writing the archive failed.
    """
    try:
        source = source_path(root)
        if not source.is_dir:
            raise PreparationError("Archive input must be a directory.")
        target = new_destination(source.path, archive, source_is_dir=True)
        directory_fd = os.open(source.path, DIRECTORY_FLAGS)
        try:
            entries = folder_entries(directory_fd)
            stream = target.open("xb")
            with discard_on_failure(target), stream:
                _write_archive(stream, directory_fd, entries)
        finally:
            os.close(directory_fd)
    except (OSError, zipfile.BadZipFile, zipfile.LargeZipFile) as error:
        raise PreparationError(
            f"Could not create submission archive: {plain_reason(error)}"
        ) from error


def _is_stored(entry: ProjectEntry) -> bool:
    """Return whether ``entry`` is a file in an already-compressed format, stored as it is."""
    return not entry.is_dir and Path(entry.path).suffix.lower() in _STORED_SUFFIXES


def _entry_info(entry: ProjectEntry) -> zipfile.ZipInfo:
    """Build the archive record of one entry: fixed date, modes and compression method."""
    info = zipfile.ZipInfo(entry.path + ("/" if entry.is_dir else ""))
    info.create_system = _UNIX_SYSTEM
    if _is_stored(entry):
        info.compress_type = zipfile.ZIP_STORED
    else:
        info.compress_type = zipfile.ZIP_DEFLATED
        # Byte-identical archives also require the same zlib version.
        if sys.version_info >= (3, 13):
            info.compress_level = _COMPRESSION_LEVEL
        else:  # No public per-entry level setter before Python 3.13.
            info._compresslevel = _COMPRESSION_LEVEL  # pyrefly: ignore[missing-attribute]
    info.file_size = entry.size
    mode = stat.S_IFDIR | _DIRECTORY_MODE if entry.is_dir else stat.S_IFREG | _FILE_MODE
    info.external_attr = mode << 16 | (DOS_DIRECTORY_ATTRIBUTE if entry.is_dir else 0)
    return info


def _write_archive(stream: BinaryIO, directory_fd: int, entries: list[ProjectEntry]) -> None:
    """Write the entries, sorted by name, as a ZIP archive to ``stream``.

    Cancellation is checked before every entry and every chunk read.

    Args:
        stream: The new archive file.
        directory_fd: The open staged folder that entry paths are relative to.
        entries: The files and directories to store.
    """
    with zipfile.ZipFile(stream, "w", compression=zipfile.ZIP_DEFLATED) as zipped:
        for entry in sorted(entries, key=lambda item: item.path + ("/" if item.is_dir else "")):
            cancellation_point()
            with zipped.open(_entry_info(entry), "w") as writer:
                if not entry.is_dir:
                    with open_regular(directory_fd, entry.path) as reader:
                        while chunk := reader.read(IO_CHUNK_BYTES):
                            cancellation_point()
                            writer.write(chunk)
                        cancellation_point()
