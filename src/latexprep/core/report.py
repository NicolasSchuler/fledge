"""The report a job produces, with its outcome, changes and sanitized serialization.

This module owns what every command ends in: the ``Report``, its ``Outcome``, the
``Change`` and ``StageRecord`` entries, and the JSON layout described by
``docs/_static/report.schema.json``. How a report is displayed is in the renderer
modules; the findings it collects are in :mod:`latexprep.core.findings`.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Sequence
from dataclasses import KW_ONLY, asdict, dataclass, field, fields, replace
from enum import StrEnum
from typing import Any, Literal, NotRequired, TypedDict

from .findings import (
    REQUEST_ERROR_RULE,
    SEVERITIES,
    STATUSES,
    EvidenceKind,
    Finding,
    follows_stopped_build,
    stopped_build_stages,
)
from .package_inventory import (
    PACKAGE_FILE_STATUSES,
    InventoryRow,
    PackageInventory,
    PackageStatus,
)
from .redaction import REDACTED, freeze_data, mutable_data, redact_data, scrub_local_paths

# Increases only when a JSON report field is removed, renamed or changes meaning;
# new fields may appear within a version. docs/_static/report.schema.json describes it.
# Version 3 added the ``internal_error`` outcome and the ``suggestion`` severity, and moved
# runs that Fledge could not check from ``blocked`` to ``error``.
REPORT_SCHEMA_VERSION = 3


class ReportCommand(StrEnum):
    """The command that produced a report; serialized as its string value.

    Attributes:
        INSPECT: Source and bibliography inspection.
        CHECK: Full build and PDF check.
        PREPARE: Submission package preparation.
        BIB: Standalone bibliography check.
        FMT: Standalone formatting check.
        PDF: Standalone PDF check.
        DOCTOR: Local setup diagnostics.
    """

    INSPECT = "inspect"
    CHECK = "check"
    PREPARE = "prepare"
    BIB = "bib"
    FMT = "fmt"
    PDF = "pdf"
    DOCTOR = "doctor"


REPORT_COMMANDS: frozenset[str] = frozenset(ReportCommand)
# The scope of a report whose request was rejected before or while the job ran.
REQUEST_SCOPE = "request validation"
# The scope of a report whose job was cancelled or hit a defect before it finished.
UNFINISHED_SCOPE = "run did not finish"
# The scope of the content-free report that ``Report.redacted_copy`` returns in place of a
# report it cannot sanitize; publication recognises a withheld report by it.
WITHHELD_SCOPE = "report sanitization"
# Finding details describe what a check observed: their keys name the observation, as
# ``tokens`` names the words of a title, so a key's name never makes a detail a secret.
_DESCRIPTIVE_RECORDS = frozenset({"details"})
_PACKAGE_ARTIFACTS = frozenset({"archive", "sources", "pdf", "report"})


class Outcome(StrEnum):
    """The overall result of a job; serialized as its string value.

    Attributes:
        PASSED: Everything in the stated scope passed.
        PLANNED: A ``--dry-run`` plan; nothing was verified.
        PASSED_WITH_ADVISORIES: Required checks passed; warnings need review.
        ACCEPTED_EXCEPTIONS: Passed only because of reviewed exceptions in the settings.
        BLOCKED: The paper needs a fix: a required check failed or its evidence is
            incomplete because of the sources.
        ERROR: Fledge could not check: a tool, the sandbox, a time or resource limit, the
            input, the settings or writing the report failed.
        INTERNAL_ERROR: A defect in Fledge stopped the run.
        CANCELLED: The run was interrupted.
    """

    PASSED = "passed"
    PLANNED = "planned"
    PASSED_WITH_ADVISORIES = "passed_with_advisories"
    ACCEPTED_EXCEPTIONS = "accepted_exceptions"
    BLOCKED = "blocked"
    ERROR = "error"
    INTERNAL_ERROR = "internal_error"
    CANCELLED = "cancelled"

    @property
    def passed(self) -> bool:
        """Whether the run passed, with or without advisories or accepted exceptions."""
        return self in {
            Outcome.PASSED,
            Outcome.PASSED_WITH_ADVISORIES,
            Outcome.ACCEPTED_EXCEPTIONS,
        }


class ChangeKind(StrEnum):
    """The kind of edit a preparation change makes to the separate copy.

    Attributes:
        EXCLUDE: A file is left out of the copy.
        REMOVE: A file is removed, such as an input merged into the main source.
        MOVE: A file moves to another path, such as into the flat layout.
        REWRITE: The text of a file is rewritten.
        UNWRAP: The single ZIP wrapper directory is removed from the project root.
        FORMAT: A source file is formatted with ``tex-fmt``.
        BIBLIOGRAPHY_TRANSFORM: Selected bibliography edits are applied.
        NORMALIZE_DOI: A DOI is normalized.
        METADATA_SANITIZATION: Metadata is sanitized.
    """

    EXCLUDE = "exclude"
    REMOVE = "remove"
    MOVE = "move"
    REWRITE = "rewrite"
    UNWRAP = "unwrap"
    FORMAT = "format"
    BIBLIOGRAPHY_TRANSFORM = "bibliography_transform"
    NORMALIZE_DOI = "normalize_doi"
    METADATA_SANITIZATION = "metadata_sanitization"


class StageStatus(StrEnum):
    """How a stage ended.

    Scheduled tasks and builds report ``succeeded``, ``failed``, ``blocked`` or
    ``cancelled``; setup diagnostics report ``passed``, ``failed``, ``inconclusive`` or
    ``skipped``.

    Attributes:
        SUCCEEDED: A scheduled task or build finished cleanly.
        FAILED: A task, build or diagnostic step failed.
        BLOCKED: A scheduled task did not run because a prerequisite failed.
        CANCELLED: A scheduled task was cancelled.
        PASSED: A setup diagnostic step passed.
        INCONCLUSIVE: A setup diagnostic step could not decide.
        SKIPPED: A stage was deliberately skipped.
    """

    SUCCEEDED = "succeeded"
    FAILED = "failed"
    BLOCKED = "blocked"
    CANCELLED = "cancelled"
    PASSED = "passed"
    INCONCLUSIVE = "inconclusive"
    SKIPPED = "skipped"


# Plain string values remain accepted alongside StageStatus members for stage records.
StageStatusValue = (
    StageStatus
    | Literal["succeeded", "failed", "blocked", "cancelled", "passed", "inconclusive", "skipped"]
)


class StageName(StrEnum):
    """Shared stage names recorded in ``Report.stages`` and ``Finding.details['stage']``.

    Attributes:
        BASELINE: The baseline build of the unchanged sources.
        TRANSFORMED: The build after source and bibliography transformations.
        PREPARED: The build of the staged or flattened prepared sources.
        ARCHIVE: The build from a fresh archive extraction, or its archive policy check.
        BASELINE_VERSUS_PREPARED: Comparison between the baseline and prepared PDFs.
        SELECT_SUBMISSION_INPUTS: Selection of the final submission inputs.
        PREPARED_SUBMISSION_CHECKS: Submission checks on the prepared sources.
        FINAL_METADATA_SANITIZATION: Final PDF metadata sanitization checks.
        SANDBOX: Setup diagnostic sandbox probe.
        FORMATTING: Setup diagnostic formatting check.
    """

    BASELINE = "baseline"
    TRANSFORMED = "transformed"
    PREPARED = "prepared"
    ARCHIVE = "archive"
    BASELINE_VERSUS_PREPARED = "baseline versus prepared"
    SELECT_SUBMISSION_INPUTS = "select submission inputs"
    PREPARED_SUBMISSION_CHECKS = "prepared submission checks"
    FINAL_METADATA_SANITIZATION = "final metadata sanitization"
    SANDBOX = "sandbox"
    FORMATTING = "formatting"


_STAGE_NAMES = frozenset(StageName)


class StageRecord(TypedDict):
    """One task, build or diagnostic step in ``Report.stages``.

    Attributes:
        name: Identifies the stage.
        status: How the stage ended.
        command: The command the stage ran, if recorded.
        elapsed_seconds: How long the stage ran, in seconds.
        queue_seconds: How long the stage waited to start, in seconds.
        document: For a multi-document job, the document the stage belongs to.
    """

    name: str
    status: StageStatusValue
    command: NotRequired[list[str]]
    elapsed_seconds: NotRequired[float]
    queue_seconds: NotRequired[float]
    document: NotRequired[str]


def _restore_stages(stages: object, originals: Sequence[StageRecord]) -> tuple[StageRecord, ...]:
    """Keep known stage names and statuses, rejecting a missing or corrupted field.

    Args:
        stages: Sanitized stage dictionaries in their original order.
        originals: Original stages, used only for the defined names and statuses.

    Returns:
        The sanitized records with their control values restored.

    Raises:
        KeyError: Redaction replaced a required key.
        TypeError: A stage record is malformed.
        ValueError: A status is unknown or the stage count changed.
    """
    if not isinstance(stages, (list, tuple)):
        raise TypeError("invalid stages collection")
    for stage, original in zip(stages, originals, strict=True):
        if not isinstance(stage, dict) or not isinstance(stage.get("name"), str):
            raise TypeError("invalid stage record")
        if "status" not in stage:
            raise KeyError("status")
        stage["status"] = StageStatus(original["status"]).value
        if original["name"] in _STAGE_NAMES:
            stage["name"] = original["name"]
    return tuple(stages)


def _restore_artifacts(records: object, originals: dict[str, str]) -> dict[str, str]:
    """Restore only the fixed artifact kind, retaining sanitized document names and paths.

    Args:
        records: Pairs of the sanitized document prefix and one sanitized artifact entry.
        originals: The published artifacts in the same order.

    Returns:
        The sanitized paths indexed by their public artifact names.

    Raises:
        TypeError: A record is malformed.
        ValueError: Redaction lost an entry or made two names indistinguishable.
    """
    if not isinstance(records, list):
        raise TypeError("invalid artifacts collection")
    artifacts: dict[str, str] = {}
    for (document, entry), original in zip(records, originals, strict=True):
        if not isinstance(entry, dict):
            raise TypeError("invalid artifact record")
        [(name, path)] = entry.items()
        namespace, separator, kind = original.rpartition(".")
        if kind in _PACKAGE_ARTIFACTS:
            # A secret spanning the document and its suffix may have masked the
            # entire key. Appending the suffix to the prefix would reveal it again.
            if separator and not name.endswith(f".{kind}"):
                document = REDACTED
            name = f"{document}{separator}{kind}"
        elif namespace == "preview" and kind.isascii() and kind.isdecimal():
            name = original
        if name in artifacts:
            raise ValueError("ambiguous redacted artifact name")
        artifacts[name] = path
    return artifacts


@dataclass(frozen=True, slots=True)
class Change:
    """One edit a preparation makes, or would make, to the separate copy.

    The original input is never edited.

    Attributes:
        path: The source path inside the project.
        kind: The kind of edit.
        reason: Why the edit is made.
        destination: The path in the copy when the file moves.
        diff: The unified diff of a rewrite.
    """

    path: str
    _: KW_ONLY
    kind: ChangeKind
    reason: str
    destination: str | None = None
    diff: str | None = None


@dataclass(slots=True)
class Report:
    """What a command found, changed and did, as one serializable record.

    A report starts as ``Outcome.BLOCKED`` so that a run that never reaches its end
    fails closed instead of passing; whoever finishes the run sets the real outcome.
    ``settings``, ``tools`` and ``execution`` are descriptive records for people and
    scripts; renderers read the parts they need through
    :mod:`latexprep.core.execution_records`. Output goes through ``redacted_copy``,
    ``to_dict`` or ``to_json``, which remove credentials and generalize local paths.

    Attributes:
        command: The command that produced the report, one of ``REPORT_COMMANDS``.
        outcome: The overall result.
        scope: What the results cover.
        main: The selected main document, if any.
        findings: The findings of the run.
        changes: The edits made, or proposed, to the separate copy.
        settings: The descriptive record of the settings.
        tools: The descriptive record of the tools.
        stages: The tasks, builds and diagnostic steps.
        artifacts: The paths of the files the job published, by name.
        execution: The descriptive record of the execution.
        package_contents: The inventories of the prepared package contents.
    """

    command: str
    _: KW_ONLY
    outcome: Outcome = Outcome.BLOCKED
    scope: str = "source analysis"
    main: str | None = None
    findings: list[Finding] = field(default_factory=list)
    changes: list[Change] = field(default_factory=list)
    settings: dict[str, object] = field(default_factory=dict)
    tools: dict[str, object] = field(default_factory=dict)
    stages: list[StageRecord] = field(default_factory=list)
    artifacts: dict[str, str] = field(default_factory=dict)
    execution: dict[str, object] = field(default_factory=dict)
    package_contents: list[PackageInventory] = field(default_factory=list)

    @property
    def submission_written(self) -> bool:
        """Whether this preparation published a submission archive."""
        return _is_submission_written(self.command, self.artifacts)

    @property
    def is_request_error(self) -> bool:
        """Whether a rejected request or an input problem stopped the run before any check.

        Then the report holds nothing but request errors, so no check result describes the
        project: the input does not exist or cannot be read, an option or a setting is
        invalid, or the machine failed while the run started.
        """
        return _is_request_error(self.outcome, self.findings)

    def redacted_copy(self) -> RedactedReport:
        """Sanitize every output field together, including settings and tool inventories.

        Artifact paths keep their location; every other local path is generalized.

        Returns:
            The sanitized report, or a report without content that names the cause when
            the output cannot be sanitized safely.
        """
        try:
            raw_report = asdict(self)
        except RecursionError:
            return _withheld_report(self.command, _REDACTION_LIMIT_CAUSE)
        # Two artifact kinds can both redact to the same key. Scan each entry
        # separately and include its document prefix so only the kind needs restoring.
        if not isinstance(self.artifacts, dict) or not all(
            isinstance(name, str) and isinstance(path, str) for name, path in self.artifacts.items()
        ):
            return _withheld_report(self.command, "invalid_artifacts")
        raw_report["artifacts"] = [
            (name.rpartition(".")[0], {name: path}) for name, path in self.artifacts.items()
        ]
        values = redact_data(raw_report, descriptive_keys=_DESCRIPTIVE_RECORDS)
        if not isinstance(values, dict):
            return _withheld_report(self.command, _REDACTION_LIMIT_CAUSE)
        # Artifact paths name the files a job published, which callers and scripts open,
        # so they keep their location; every other local path is generalized.
        artifacts = values.get("artifacts")
        values = scrub_local_paths(values)
        if "artifacts" in values:
            values["artifacts"] = artifacts
        try:
            result = RedactedReport(**self._with_control_data(values))
        except (KeyError, TypeError, ValueError) as error:
            # A short credential can also occur in a schema key. Never reconstruct
            # from raw content or throw a diagnostic containing that content; the
            # error type alone tells such a collision or defect from an oversized report.
            return _withheld_report(self.command, type(error).__name__)
        return result

    def _with_control_data(self, values: dict[str, Any]) -> dict[str, Any]:
        """Restore the original enums and rule names in the redacted ``values``.

        These finite, application-defined enums and registered rule IDs are control data,
        not manuscript content (a password could be "passed"). Redaction returns plain
        strings, so the original enum members are restored; a value outside an enum
        raises, which withholds the report.

        Returns:
            ``values``, updated in place, with findings, changes, stages and package
            inventories restored as immutable tuples of typed records.

        Raises:
            TypeError: A nested structure was corrupted by redaction.
            ValueError: An original value lies outside its enum.
        """
        if self.command in REPORT_COMMANDS:
            values["command"] = self.command
        values["outcome"] = Outcome(self.outcome)
        for item, original in zip(values["findings"], self.findings, strict=True):
            if original.code is not None:
                item["rule"] = original.rule
            if original.severity in SEVERITIES:
                item["severity"] = original.severity
            if original.status in STATUSES:
                item["status"] = original.status
            item["evidence_kind"] = EvidenceKind(original.evidence_kind)
            item["incomplete"] = original.incomplete
        for item, original in zip(values["changes"], self.changes, strict=True):
            item["kind"] = ChangeKind(original.kind)
        values["findings"] = tuple(Finding(**item) for item in values["findings"])
        values["changes"] = tuple(Change(**item) for item in values["changes"])
        values["stages"] = _restore_stages(values["stages"], self.stages)
        values["artifacts"] = _restore_artifacts(values["artifacts"], self.artifacts)
        values["package_contents"] = _restore_package_contents(
            values["package_contents"], self.package_contents
        )
        for mapping_key in ("settings", "tools", "artifacts", "execution"):
            if not isinstance(values[mapping_key], dict):
                raise TypeError(f"invalid {mapping_key} mapping")
        return values

    def sorted_findings(self) -> list[Finding]:
        """Return the findings in a stable order that does not depend on the order checks ran in."""
        return _sorted_findings(self.findings)

    def to_dict(self) -> dict[str, object]:
        """Return the sanitized report in its JSON layout, with deterministic ordering."""
        return redacted_dict(redact_report(self))

    def to_json(self) -> str:
        """Return ``to_dict`` as indented UTF-8 JSON text ending in a newline."""
        return redacted_json(redact_report(self))


@dataclass(frozen=True, slots=True)
class RedactedReport:
    """An immutable snapshot of a report whose output fields were redacted together.

    Only pass it to the redacted renderers unchanged; a report with new input must go
    through redaction again.

    Attributes:
        command: The command that produced the report, one of ``REPORT_COMMANDS``.
        outcome: The overall result.
        scope: What the results cover.
        main: The selected main document, if any.
        findings: The findings of the run.
        changes: The edits made, or proposed, to the separate copy.
        settings: The descriptive record of the settings.
        tools: The descriptive record of the tools.
        stages: The tasks, builds and diagnostic steps.
        artifacts: The paths of the files the job published, by name.
        execution: The descriptive record of the execution.
        package_contents: The inventories of the prepared package contents.
    """

    command: str
    _: KW_ONLY
    outcome: Outcome = Outcome.BLOCKED
    scope: str = "source analysis"
    main: str | None = None
    findings: tuple[Finding, ...] = ()
    changes: tuple[Change, ...] = ()
    settings: dict[str, object] = field(default_factory=dict)
    tools: dict[str, object] = field(default_factory=dict)
    stages: tuple[StageRecord, ...] = ()
    artifacts: dict[str, str] = field(default_factory=dict)
    execution: dict[str, object] = field(default_factory=dict)
    package_contents: tuple[PackageInventory, ...] = ()

    def __post_init__(self) -> None:
        # A frozen dataclass prevents field reassignment. Also protect the containers
        # trusted by renderers, including the dictionaries inside a finding's details.
        for key in ("settings", "tools", "artifacts", "execution"):
            object.__setattr__(self, key, freeze_data(getattr(self, key)))
        object.__setattr__(self, "stages", tuple(freeze_data(item) for item in self.stages))
        object.__setattr__(self, "changes", tuple(self.changes))
        object.__setattr__(self, "package_contents", tuple(self.package_contents))
        snapshots = []
        for finding in self.findings:
            snapshot = replace(finding)
            object.__setattr__(snapshot, "details", freeze_data(snapshot.details))
            snapshots.append(snapshot)
        object.__setattr__(self, "findings", tuple(snapshots))

    @property
    def submission_written(self) -> bool:
        """Whether this preparation published a submission archive."""
        return _is_submission_written(self.command, self.artifacts)

    @property
    def is_request_error(self) -> bool:
        """Whether a rejected request or an input problem stopped the run before any check."""
        return _is_request_error(self.outcome, self.findings)

    def redacted_copy(self) -> RedactedReport:
        """Return ``self`` because every output field of this snapshot is already redacted."""
        return self

    def sorted_findings(self) -> list[Finding]:
        """Return the findings in a stable order that does not depend on the order checks ran in."""
        return _sorted_findings(self.findings)

    def to_dict(self) -> dict[str, object]:
        """Return the sanitized report in its JSON layout, with deterministic ordering."""
        return redacted_dict(self)

    def to_json(self) -> str:
        """Return ``to_dict`` as indented UTF-8 JSON text ending in a newline."""
        return redacted_json(self)


def _is_submission_written(command: str, artifacts: dict[str, str]) -> bool:
    """Return whether a ``prepare`` report published a submission archive."""
    return command == ReportCommand.PREPARE and any(
        name == "archive" or name.endswith(".archive") for name in artifacts
    )


def _is_request_error(outcome: Outcome, findings: Sequence[Finding]) -> bool:
    """Return whether the report contains only ``execution.request`` errors."""
    return (
        outcome == Outcome.ERROR
        and bool(findings)
        and all(finding.rule == REQUEST_ERROR_RULE for finding in findings)
    )


def _sorted_findings(findings: Iterable[Finding]) -> list[Finding]:
    """Return ``findings`` in a deterministic order independent of execution order."""
    return sorted(
        findings,
        key=lambda item: (
            item.document or "",
            item.stage or "",
            item.path or "",
            _page_order(item.page),
            item.line or 0,
            item.code or "",
            item.rule,
            item.message,
            item.status,
            item.severity,
            json.dumps(item.details, sort_keys=True, default=str),
        ),
    )


def _original_inventory_parts(original: object) -> tuple[object, Sequence[object]]:
    """Extract ``(status, files)`` from a ``PackageInventory`` or legacy dictionary."""
    if isinstance(original, PackageInventory):
        return original.status, original.files
    if isinstance(original, dict):
        files = original["files"]
        if not isinstance(files, (list, tuple)):
            raise TypeError("invalid original package inventory files")
        return original["status"], files
    raise TypeError("invalid original package inventory")


def _restore_inventory_row(row_item: object, original_row: object) -> InventoryRow:
    """Reconstruct one redacted ``InventoryRow`` with its control status restored."""
    if not isinstance(row_item, dict):
        raise TypeError("invalid package inventory row")
    if isinstance(original_row, InventoryRow):
        row_status: object = original_row.status
    elif isinstance(original_row, dict):
        row_status = original_row.get("status")
    else:
        raise TypeError("invalid original package inventory row")
    if isinstance(row_status, str) and row_status in PACKAGE_FILE_STATUSES:
        row_item["status"] = row_status
    reasons = row_item["reasons"]
    if not isinstance(reasons, (list, tuple)):
        raise TypeError("invalid package inventory reasons")
    row_item["reasons"] = tuple(reasons)
    return InventoryRow(**row_item)


def _restore_package_contents(
    raw_packages: object, originals: Sequence[object]
) -> tuple[PackageInventory, ...]:
    """Reconstruct ``PackageInventory`` records from redacted dictionaries."""
    if not isinstance(raw_packages, (list, tuple)):
        raise TypeError("invalid package_contents collection")
    restored: list[PackageInventory] = []
    for item, original in zip(raw_packages, originals, strict=True):
        if not isinstance(item, dict):
            raise TypeError("invalid package inventory record")
        raw_files = item["files"]
        if not isinstance(raw_files, (list, tuple)):
            raise TypeError("invalid package inventory files")
        original_status, original_files = _original_inventory_parts(original)
        rows = tuple(
            _restore_inventory_row(row_item, original_row)
            for row_item, original_row in zip(raw_files, original_files, strict=True)
        )
        restored.append(
            PackageInventory(
                document=item["document"],
                status=PackageStatus(original_status),
                files=rows,
                archive_bytes=item["archive_bytes"],
                overhead_bytes=item["overhead_bytes"],
            )
        )
    return tuple(restored)


def redact_report(report: Report | RedactedReport) -> RedactedReport:
    """Sanitize every output field once, before any of it is displayed or saved."""
    return report.redacted_copy()


def redacted_dict(public: RedactedReport) -> dict[str, object]:
    """Return the JSON layout of an already sanitized report, with deterministic ordering."""
    result: dict[str, object] = {
        "schema_version": REPORT_SCHEMA_VERSION,
        **{item.name: getattr(public, item.name) for item in fields(public)},
    }
    findings = [
        {**asdict(finding), "code": finding.code, "next_step": finding.next_step}
        for finding in public.sorted_findings()
    ]
    for finding in findings:
        # The explicit suggestion, if any, is the first choice of next_step.
        del finding["suggestion"]
    result["findings"] = findings
    result["changes"] = [
        asdict(change)
        for change in sorted(
            public.changes,
            key=lambda item: (item.path, item.kind, item.destination or "", item.reason),
        )
    ]
    raw_tools = result["tools"]
    assert isinstance(raw_tools, dict)
    result["tools"] = dict(sorted(raw_tools.items()))
    raw_stages = result["stages"]
    assert isinstance(raw_stages, (list, tuple))
    result["stages"] = sorted(raw_stages, key=lambda item: str(item["name"]))
    result["package_contents"] = [package.to_report() for package in public.package_contents]
    return mutable_data(result)


def redacted_json(public: RedactedReport) -> str:
    """Return ``redacted_dict`` as indented UTF-8 JSON text ending in a newline."""
    return json.dumps(redacted_dict(public), indent=2, ensure_ascii=False) + "\n"


# Why a report was withheld: its size or nesting exceeded the redaction limits.
_REDACTION_LIMIT_CAUSE = "redaction_limit"


def _withheld_report(command: str, cause: str) -> RedactedReport:
    """Build a report without content, for output that cannot be sanitized safely.

    Args:
        command: The command of the original report; one outside ``REPORT_COMMANDS``
            becomes ``inspect``.
        cause: ``redaction_limit`` or the name of the error that stopped sanitizing, so
            an oversized report and a defect are distinguishable; it never quotes
            content.

    Returns:
        An error report with one finding that names the cause.
    """
    if cause == _REDACTION_LIMIT_CAUSE:
        message = (
            "Report cannot be safely represented within redaction limits; "
            "raw details were withheld."
        )
        suggestion = "Reduce the selected checks or input size and repeat the job."
    else:
        message = (
            f"Report could not be safely sanitized (cause: {cause}); raw details were withheld."
        )
        suggestion = (
            "Repeat the job; if this persists, report the cause shown together with the command "
            "you ran. A very short credential-like value in your settings can also trigger it."
        )
    return RedactedReport(
        command if command in REPORT_COMMANDS else ReportCommand.INSPECT,
        outcome=Outcome.ERROR,
        scope=WITHHELD_SCOPE,
        findings=(
            Finding(
                "report.redaction_limit",
                message,
                severity="error",
                status="inconclusive",
                suggestion=suggestion,
                details={"cause": cause},
            ),
        ),
    )


def blocked_outcome(findings: Iterable[Finding]) -> Outcome:
    """Tell a paper that needs a fix from a run that Fledge could not check.

    Only blocking findings count. A result that merely restates others reported beside it
    (``Finding.is_follow_on``: the failure that stopped a build, or the summary of a
    multi-document preparation), and a result of the truncated log of a build that a tool,
    time or resource problem stopped (``follows_stopped_build``), decide nothing. A paper
    problem wins over a problem that prevented checking, so exit code 3 always means that
    the paper needs a fix.

    Args:
        findings: The open findings of a blocked run.

    Returns:
        ``Outcome.ERROR`` when every deciding blocking finding prevented checking, and
        ``Outcome.BLOCKED`` otherwise, also when no blocking finding decides.
    """
    findings = list(findings)
    stopped = stopped_build_stages(findings)
    deciding = [
        item
        for item in findings
        if item.is_blocking and not item.is_follow_on and not follows_stopped_build(item, stopped)
    ]
    if deciding and all(item.prevents_checking for item in deciding):
        return Outcome.ERROR
    return Outcome.BLOCKED


def outcome_from_findings(findings: list[Finding], *, blocked: bool) -> Outcome:
    """Classify a completed run: blocked, not checkable, passed with open warnings, or passed.

    Suggestions never change the outcome.

    Args:
        findings: The findings of the run; a warning that did not pass is open.
        blocked: Whether the run is blocked, whatever the findings say.

    Returns:
        ``Outcome.BLOCKED`` or ``Outcome.ERROR`` as :func:`blocked_outcome` decides for a
        blocked run, otherwise ``Outcome.PASSED_WITH_ADVISORIES`` or ``Outcome.PASSED``.
    """
    if blocked:
        return blocked_outcome(findings)
    if any(item.severity == "warning" and item.status != "passed" for item in findings):
        return Outcome.PASSED_WITH_ADVISORIES
    return Outcome.PASSED


def _page_order(page: object) -> tuple[int, int, str]:
    """Return a sort key that orders numeric pages by number before any other label."""
    if isinstance(page, int):
        return 0, page, ""
    if isinstance(page, str) and page.isdecimal():
        return 0, int(page), ""
    return 1, 0, str(page or "")
