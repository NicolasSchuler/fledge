"""Pure domain models for package content inventories.

These immutable records describe which project files belong to a prepared package, their
inclusion or exclusion reasons, and measured sizes. Selecting files and reconciling them
against folders or ZIP archives lives in :mod:`latexprep.workflow.package_inventory`.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Literal, get_args

PackageFileStatus = Literal["included", "excluded"]
PACKAGE_FILE_STATUSES: frozenset[str] = frozenset(get_args(PackageFileStatus))


class PackageStatus(StrEnum):
    """How far a prepared package's inventory got.

    Attributes:
        PROPOSED: Initial selection and planned changes; final layout and ZIP not verified.
        PREPARED: Final files were observed, but package verification has not passed.
        VERIFIED: Exact archive was observed and full package verification passed.
        INCOMPLETE: Selection or preparation was interrupted or blocked.
    """

    PROPOSED = "proposed"
    PREPARED = "prepared"
    VERIFIED = "verified"
    INCOMPLETE = "incomplete"


@dataclass(frozen=True, slots=True)
class InventoryRow:
    """One source file's place in the package.

    Attributes:
        source: The original project-relative name.
        path: The name in the package, which a flattening may change.
        status: Whether the file is in the package.
        reasons: Why the file is included or excluded.
        size_bytes: The size of the file, or ``None`` when unknown.
        compressed_bytes: The compressed size in the archive, or ``None`` when unknown.
    """

    source: str
    path: str
    status: PackageFileStatus
    reasons: tuple[str, ...] = ()
    size_bytes: int | None = None
    compressed_bytes: int | None = None

    def to_report(self) -> dict[str, object]:
        """Return the row as a report dictionary."""
        return {
            "source": self.source,
            "path": self.path,
            "status": self.status,
            "reasons": list(self.reasons),
            "size_bytes": self.size_bytes,
            "compressed_bytes": self.compressed_bytes,
        }


@dataclass(frozen=True, slots=True)
class PackageInventory:
    """Every file of the project with its place in the package, and the archive's overhead.

    Attributes:
        document: The document the package is for, or ``None``.
        status: How far the package got: proposed, prepared, verified or incomplete.
        files: A row for every file, in the order of the source names.
        archive_bytes: The size of the exact archive, or ``None`` when no archive was read.
        overhead_bytes: The archive bytes beyond the compressed payload of its files, or
            ``None`` when no archive was read.
    """

    document: str | None
    status: PackageStatus
    files: tuple[InventoryRow, ...]
    archive_bytes: int | None = None
    overhead_bytes: int | None = None

    def to_report(self) -> dict[str, object]:
        """Return the inventory as a report dictionary."""
        return {
            "document": self.document,
            "status": self.status,
            "files": [row.to_report() for row in self.files],
            "archive_bytes": self.archive_bytes,
            "overhead_bytes": self.overhead_bytes,
        }
