"""Report and sync outcome records for ``fledge twin`` commands.

Private helper for ``core.twin_model``: holds the immutable JSON-serializable report
dataclasses for ``twin export``, ``twin sync`` and ``twin status``, re-exported by
``core.twin_model`` so callers share one public vocabulary.

The original records can carry source text for an explicitly requested patch.
Use ``redacted_copy()`` before displaying a report or ``to_dict()`` for JSON.
Both methods raise ``PreparationError`` if a complete scan exceeds the redaction limits.
"""

from __future__ import annotations

from dataclasses import astuple, dataclass, fields
from typing import Any, Literal

from .errors import PreparationError
from .redaction import redact_data
from .report import Outcome

TWIN_REPORT_SCHEMA_VERSION = 1
TwinFormat = Literal["txt", "md"]


def _require_non_negative_int(data: dict[str, object], key: str, context: str) -> int:
    """Read a required non-negative non-boolean integer field from ``data``."""
    value = data.get(key)
    if isinstance(value, bool) or not isinstance(value, int):
        raise PreparationError(f"Twin manifest {context}.{key} must be an integer.")
    if value < 0:
        raise PreparationError(f"Twin manifest {context}.{key} must be non-negative.")
    return value


@dataclass(frozen=True, slots=True)
class TwinSkippedSummary:
    """Counts of LaTeX regions deliberately omitted from twin export."""

    conditional_blocks: int = 0
    dead_regions: int = 0
    non_syncable_blocks: int = 0

    def to_dict(self) -> dict[str, object]:
        """Return a JSON-serializable dictionary of skipped region counts."""
        return {
            "conditional_blocks": self.conditional_blocks,
            "dead_regions": self.dead_regions,
            "non_syncable_blocks": self.non_syncable_blocks,
        }

    @classmethod
    def from_dict(cls, raw: object, context: str) -> TwinSkippedSummary:
        """Deserialize skipped region counts from a manifest mapping."""
        if not isinstance(raw, dict):
            raise PreparationError(f"Twin manifest {context} must be a JSON object.")
        data = {str(key): item for key, item in raw.items()}
        return cls(
            conditional_blocks=_require_non_negative_int(data, "conditional_blocks", context),
            dead_regions=_require_non_negative_int(data, "dead_regions", context),
            non_syncable_blocks=_require_non_negative_int(data, "non_syncable_blocks", context),
        )


@dataclass(frozen=True, slots=True)
class TwinBlockSyncOutcome:
    """Reconciliation result for one block (or structural insertion/deletion)."""

    block_id: str
    tier: int
    file: str
    start_line: int
    end_line: int
    note: str
    conflict_code: str | None = None
    twin_orig: str | None = None
    twin_edited: str | None = None
    remediation: str | None = None

    def to_dict(self) -> dict[str, object]:
        """Return a JSON-serializable dictionary for this block sync outcome."""
        data: dict[str, object] = {
            "block_id": self.block_id,
            "tier": self.tier,
            "file": self.file,
            "start_line": self.start_line,
            "end_line": self.end_line,
            "note": self.note,
        }
        if self.conflict_code is not None:
            data["conflict_code"] = self.conflict_code
        if self.twin_orig is not None:
            data["twin_orig"] = self.twin_orig
        if self.twin_edited is not None:
            data["twin_edited"] = self.twin_edited
        if self.remediation is not None:
            data["remediation"] = self.remediation
        return data


@dataclass(frozen=True, slots=True)
class TwinFilePatch:
    """Unified diff and edit count computed for one LaTeX source file."""

    file: str
    edit_count: int
    diff: str

    def to_dict(self) -> dict[str, object]:
        """Return a JSON-serializable dictionary for this file patch."""
        return {"file": self.file, "edit_count": self.edit_count, "diff": self.diff}


@dataclass(frozen=True, slots=True)
class TwinExportReport:
    """Outcome and summary metadata returned by ``fledge twin export``."""

    outcome: Outcome
    main_file: str
    format: TwinFormat
    twin_path: str
    manifest_path: str
    block_count: int
    slot_count: int
    source_files: tuple[str, ...]
    skipped_summary: TwinSkippedSummary
    advisories: tuple[str, ...] = ()

    def redacted_copy(self) -> TwinExportReport:
        """Return the sanitized summary, keeping the chosen format and skipped counts."""
        values = _redacted_fields(self)
        values["format"] = self.format
        values["skipped_summary"] = self.skipped_summary
        return TwinExportReport(**values)

    def to_dict(self) -> dict[str, object]:
        """Return the sanitized JSON payload for CLI ``--json`` output."""
        public = self.redacted_copy()
        return {
            "schema_version": TWIN_REPORT_SCHEMA_VERSION,
            "command": "twin export",
            "outcome": public.outcome.value,
            "main_file": public.main_file,
            "format": public.format,
            "twin_path": public.twin_path,
            "manifest_path": public.manifest_path,
            "block_count": public.block_count,
            "slot_count": public.slot_count,
            "source_files": list(public.source_files),
            "skipped_summary": public.skipped_summary.to_dict(),
            "advisories": list(public.advisories),
        }


@dataclass(frozen=True, slots=True)
class TwinSyncReport:
    """Outcome, block decisions, patches and verification status for ``fledge twin sync``."""

    outcome: Outcome
    main_file: str
    twin_path: str
    manifest_path: str
    applied: bool
    output_dir: str | None
    backup_dir: str | None
    patch_file: str | None
    stale_files: tuple[str, ...]
    block_outcomes: tuple[TwinBlockSyncOutcome, ...]
    file_patches: tuple[TwinFilePatch, ...]
    verified_parse: bool
    verified_commands: bool
    verified_build: bool | None
    advisories: tuple[str, ...] = ()
    error: str | None = None

    def tier_counts(self) -> dict[int, int]:
        """Return counts of blocks reconciled at Tiers 1, 2, 3 and 4."""
        counts = {1: 0, 2: 0, 3: 0, 4: 0}
        for item in self.block_outcomes:
            if item.tier in counts:
                counts[item.tier] += 1
        return counts

    def redacted_copy(self) -> TwinSyncReport:
        """Sanitize patches, conflicts and paths together, leaving the edit plan untouched."""
        values = _redacted_fields(self)
        values["block_outcomes"] = tuple(
            TwinBlockSyncOutcome(*item) for item in values["block_outcomes"]
        )
        values["file_patches"] = tuple(TwinFilePatch(*item) for item in values["file_patches"])
        return TwinSyncReport(**values)

    def to_dict(self) -> dict[str, object]:
        """Return the sanitized JSON payload for CLI ``--json`` output."""
        public = self.redacted_copy()
        counts = public.tier_counts()
        return {
            "schema_version": TWIN_REPORT_SCHEMA_VERSION,
            "command": "twin sync",
            "outcome": public.outcome.value,
            "main_file": public.main_file,
            "twin_path": public.twin_path,
            "manifest_path": public.manifest_path,
            "applied": public.applied,
            "output_dir": public.output_dir,
            "backup_dir": public.backup_dir,
            "patch_file": public.patch_file,
            "stale_files": list(public.stale_files),
            "tier_counts": {str(k): v for k, v in counts.items()},
            "block_outcomes": [item.to_dict() for item in public.block_outcomes],
            "file_patches": [patch.to_dict() for patch in public.file_patches],
            "verified_parse": public.verified_parse,
            "verified_commands": public.verified_commands,
            "verified_build": public.verified_build,
            "advisories": list(public.advisories),
            "error": public.error,
        }


@dataclass(frozen=True, slots=True)
class TwinStatusReport:
    """Freshness and pending-change summary returned by ``fledge twin status``."""

    outcome: Outcome
    main_file: str
    twin_path: str
    manifest_path: str
    twin_exists: bool
    twin_modified: bool
    stale_files: tuple[str, ...]
    unchanged_blocks: int
    changed_blocks: int
    conflict_blocks: int
    advisories: tuple[str, ...] = ()
    error: str | None = None

    def redacted_copy(self) -> TwinStatusReport:
        """Return the sanitized freshness summary."""
        return TwinStatusReport(**_redacted_fields(self))

    def to_dict(self) -> dict[str, object]:
        """Return the sanitized JSON payload for CLI ``--json`` output."""
        public = self.redacted_copy()
        data: dict[str, object] = {
            "schema_version": TWIN_REPORT_SCHEMA_VERSION,
            "command": "twin status",
            "outcome": public.outcome.value,
            "main_file": public.main_file,
            "twin_path": public.twin_path,
            "manifest_path": public.manifest_path,
            "twin_exists": public.twin_exists,
            "twin_modified": public.twin_modified,
            "stale_files": list(public.stale_files),
            "unchanged_blocks": public.unchanged_blocks,
            "changed_blocks": public.changed_blocks,
            "conflict_blocks": public.conflict_blocks,
            "advisories": list(public.advisories),
        }
        if public.error is not None:
            data["error"] = public.error
        return data


def _redacted_fields(
    report: TwinExportReport | TwinSyncReport | TwinStatusReport,
) -> dict[str, Any]:
    """Scan all twin report values together, keeping field names outside the text scan.

    The nested records also become tuples in dataclass field order. This lets a
    credential discovered in a diff mask a value in another field without ever
    renaming a field such as ``diff``.

    Args:
        report: The original twin report, including any source diffs.

    Returns:
        Sanitized constructor arguments with the original outcome.

    Raises:
        PreparationError: The complete report cannot be redacted within the scan limits.
    """
    cleaned = redact_data(astuple(report))
    if not isinstance(cleaned, tuple):
        raise PreparationError(
            "Twin report withheld because it exceeds redaction limits. "
            "Check any requested outputs before retrying."
        )
    values = {item.name: value for item, value in zip(fields(report), cleaned, strict=True)}
    values["outcome"] = report.outcome
    return values
