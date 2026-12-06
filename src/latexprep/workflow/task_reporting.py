"""How the tasks, builds and input selections of one document enter its report.

``TaskReporter`` turns each finished scheduler task, each rebuild and each input
selection into findings, stage records, tool versions and package inventory rows of
one ``Report``. It does not decide what runs, whether the job continues, or what the
outcome is.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import NamedTuple

from ..build.build_log import log_tail
from ..build.build_result import BuildResult
from ..checks.build.build_checks import (
    check_build_details,
    check_tex_distribution,
    qualify_citation_findings,
)
from ..core.execution_records import record_silenced_suggestions
from ..core.findings import DetailKey, Finding, has_blockers
from ..core.report import Change, Report, StageStatus
from ..core.settings import Settings
from ..runtime.toolchain_help import explain_missing_toolchain
from ..tex.inline_suppressions import split_silenced_suggestions
from ..tex.source_graph import ROOT_AMBIGUOUS_RULE, ROOT_MISSING_RULE
from .document_tasks import BASELINE_STAGE, TaskName
from .job_report import record_findings
from .package_inputs import InputSelectionResult
from .package_inventory import (
    InventoryRow,
    PackageObservation,
    PackageStatus,
    PackageStatusInput,
    assemble_package_inventory,
)
from .scheduler import TaskResult, TaskStatus
from .task_findings import blocked_task_finding, failed_task_finding

# Tasks whose findings enter the report without a stage tag, as do those of the source
# analysis. An untagged copy is the initial analysis: ``finding_view.merge_stage_copies``
# lets it stand for the identical copies that the final source checks repeat, and omits
# them. Every other task tags its findings with its own name.
_UNTAGGED_FINDING_TASKS = frozenset({TaskName.BIBLIOGRAPHY_CHECKS, TaskName.MANUSCRIPT_CHECKS})
# Root-selection findings of the source analysis, which repeat what main selection
# reports when it found no single main file, with its candidates.
_ROOT_SELECTION_RULES = frozenset({ROOT_AMBIGUOUS_RULE, ROOT_MISSING_RULE})


class InputSelection(NamedTuple):
    """The inputs copied for preparation, with the selection's changes and evidence.

    Attributes:
        root: The folder the selected inputs were copied to.
        changes: The changes the selection made.
        findings: The findings of the selection.
        inventory: The package inventory rows of the selection.
    """

    root: Path
    changes: list[Change]
    findings: list[Finding]
    inventory: list[InventoryRow]


@dataclass(frozen=True, slots=True)
class PackageLayout:
    """The files that make up a package: their root, and how flattening renamed them.

    Attributes:
        root: The folder that holds the package files.
        path_mapping: The package name of each source file a flattening renamed.
    """

    root: Path
    # Source-to-package names of a flattening; empty for the preserved layout.
    path_mapping: Mapping[str, str]


class TaskReporter:
    """A writer that puts the results of one document's run into its report.

    Args:
        settings: The settings of the document, which builds are checked against.
        source_root: The original project root, which the package inventory reads missing
            source sizes from.
        main: The main file as the caller named it, or ``None`` when main selection runs.
        document_name: The configured name of the document, which the package inventory
            uses instead of the main file when it is given.

    Attributes:
        report: The report the results are written into.
    """

    def __init__(
        self,
        report: Report,
        settings: Settings,
        *,
        source_root: Path,
        main: str | None,
        document_name: str | None,
    ) -> None:
        self.report = report
        self._settings = settings
        self._source_root = source_root
        self._main = main
        # The inventory names the document by its configured name, else by its main file.
        self._inventory_document = document_name or main
        self._selections: list[list[InventoryRow]] = []

    def collect(self, result: TaskResult) -> None:
        """Report a finished task: its stage record, and its findings or its failure.

        A finished baseline build is recorded as a build, and the result of input selection
        as a selection; a task blocked by a failed prerequisite gets a skipped finding, a
        failed task an inconclusive one.

        Args:
            result: The result of the finished task.
        """
        if result.name == TaskName.BASELINE_BUILD and result.value is not None:
            self.record_build(
                result.value,
                BASELINE_STAGE,
                elapsed_seconds=result.elapsed_seconds,
                queue_seconds=result.queue_seconds,
            )
            return
        self._record_stage(result)
        if result.name == TaskName.SELECT_PREPARATION_INPUTS and result.value is not None:
            self._collect_input_selection(result.value)
        elif result.status is TaskStatus.BLOCKED:
            # The failed prerequisite already reports its own blocking finding.
            self.report.findings.append(blocked_task_finding(result))
        elif not result.succeeded:
            self.report.findings.append(failed_task_finding(result))
        else:
            self._collect_findings(result)

    def _record_stage(self, result: TaskResult) -> None:
        """Append the stage record of a task: its name, status and timing.

        The baseline build has one stage name whether it finished or crashed.

        Args:
            result: The result of the task.
        """
        # The baseline build has one stage name whether it finished or crashed.
        name = BASELINE_STAGE if result.name == TaskName.BASELINE_BUILD else result.name
        self.report.stages.append(
            {
                "name": name,
                "status": result.status.value,
                "elapsed_seconds": result.elapsed_seconds,
                "queue_seconds": result.queue_seconds,
            }
        )

    def _collect_findings(self, result: TaskResult) -> None:
        """Add the findings of a task that succeeded to the report.

        Source-check findings enter untagged, without the root-selection findings when main
        selection already reported them. Bibliography and manuscript check findings also enter
        untagged; every other task tags its findings with its own name.

        Args:
            result: The result of the task.
        """
        if result.value is None:
            return
        if result.name == TaskName.SOURCE_CHECKS:
            findings = result.value.findings
            if self._main is None:
                # Main selection already reported the same ambiguity with its candidates.
                findings = [item for item in findings if item.rule not in _ROOT_SELECTION_RULES]
            self.report.findings.extend(self._unsilenced(findings))
        elif result.name in _UNTAGGED_FINDING_TASKS:
            self.report.findings.extend(self._unsilenced(result.value))
        elif result.name == TaskName.FINAL_SOURCE_CHECKS:
            checked = result.value
            record_findings(
                self.report, self._unsilenced(checked.findings, checked.root), result.name
            )
        else:
            record_findings(self.report, self._unsilenced(result.value), result.name)

    def _unsilenced(
        self, findings: Iterable[Finding], source_root: Path | None = None
    ) -> list[Finding]:
        """Drop suggestions silenced in the sources where they were found, recording them.

        Args:
            findings: The findings of a task.
            source_root: The analyzed snapshot, defaulting to the original import.

        Returns:
            The findings without the silenced suggestions.
        """
        kept, silenced = split_silenced_suggestions(
            list(findings), source_root if source_root is not None else self._source_root
        )
        if silenced:
            record_silenced_suggestions(
                self.report.execution, [item.to_report() for item in silenced]
            )
        return kept

    def _collect_input_selection(self, selection: InputSelection) -> None:
        """Record the changes, inventory and findings of the preparation input selection.

        The inventory is incomplete when the selection's findings block preparation, and
        proposed otherwise.

        Args:
            selection: The inputs the selection copied, with its changes and evidence.
        """
        self.report.changes.extend(selection.changes)
        self._selections.append(selection.inventory)
        # Record the inventory from this selection's evidence, without duplicating findings.
        self.record_inventory(
            PackageStatus.INCOMPLETE if has_blockers(selection.findings) else PackageStatus.PROPOSED
        )
        record_findings(self.report, selection.findings, TaskName.SELECT_PREPARATION_INPUTS.value)

    def record_selection(self, selected: InputSelectionResult, stage: str) -> None:
        """Record a selection's changes and findings under ``stage``; keep its inventory.

        Args:
            selected: The result of the input selection.
            stage: The stage name the findings are tagged with.
        """
        self.report.changes.extend(selected.changes)
        self._selections.append(selected.inventory)
        record_findings(self.report, selected.findings, stage)

    def record_inventory(
        self,
        status: PackageStatusInput,
        layout: PackageLayout | None = None,
        archive: Path | None = None,
    ) -> None:
        """Describe the package contents so far; ``layout`` and ``archive`` once they exist.

        Args:
            status: The status of the package inventory.
            layout: The files of the package and how flattening renamed them, or ``None``
                before they exist.
            archive: The package archive, or ``None`` before it exists.
        """
        self.report.package_contents = [
            assemble_package_inventory(
                selections=self._selections,
                changes=self.report.changes,
                source_root=self._source_root,
                observation=PackageObservation(
                    layout.root if layout else None,
                    archive,
                    layout.path_mapping if layout else None,
                ),
                document=self._inventory_document,
                status=status,
            )
        ]

    def record_build(
        self,
        result: BuildResult,
        stage: str,
        *,
        elapsed_seconds: float,
        queue_seconds: float,
        source_root: Path | None = None,
    ) -> bool:
        """Record a build's findings, tools, stage entry and timing on ``self.report``.

        Qualifies citation and reference warnings after a TeX error, enriches missing
        toolchain findings, filters inline-silenced suggestions against ``source_root``,
        and runs configured ``check_build_details``. At the baseline stage, checks the
        TeX distribution once when the toolchain is present. A build that produced no PDF
        gets an inconclusive ``build.<stage>`` finding (with a log tail if none is
        attached yet) unless a missing toolchain already explains it, and all failed-build
        observations are tagged with the document name.

        Args:
            result: The finished build result.
            stage: The stage name of the build, recorded in ``stages`` and on its findings.
            elapsed_seconds: Wall-clock duration of the build.
            queue_seconds: Time spent waiting for a resource lease before starting.
            source_root: The source tree read by the build, defaulting to the original
                import.

        Returns:
            ``True`` when the build succeeded and produced a PDF; ``False`` otherwise.
        """
        report, settings = self.report, self._settings
        findings = explain_missing_toolchain(
            qualify_citation_findings(result.findings, build_succeeded=result.success),
            settings.engine,
        )
        toolchain_missing = any(DetailKey.MISSING_TOOLS in finding.details for finding in findings)
        observations = [
            *self._unsilenced(findings, source_root),
            *check_build_details(result, settings.build_checks),
        ]
        if stage == BASELINE_STAGE and not toolchain_missing:
            # One observation per document: later builds use the same toolchain. Without
            # TeX the missing-toolchain finding already explains the absent version.
            observations.append(check_tex_distribution(result, settings.build_checks))
        report.tools.update(result.tools.to_report())
        built = result.success and result.pdf is not None
        report.stages.append(
            {
                "name": stage,
                "status": StageStatus.SUCCEEDED.value if built else StageStatus.FAILED.value,
                "command": result.command,
                "elapsed_seconds": round(elapsed_seconds, 6),
                "queue_seconds": round(queue_seconds, 6),
            }
        )
        # A missing toolchain is already reported once; a failed-build finding would repeat it.
        if not built and not toolchain_missing:
            observations.append(
                Finding(
                    f"build.{stage}",
                    f"Required {stage} build did not succeed",
                    severity="error",
                    status="inconclusive",
                    details=_failed_build_details(result, findings),
                )
            )
        if not built:
            # Keep tool failures and unlocated log messages in the same document as
            # the failed build's other log findings.
            observations = [
                replace(
                    item, details={**item.details, DetailKey.DOCUMENT: self._inventory_document}
                )
                for item in observations
            ]
        record_findings(report, observations, stage)
        return built


def _failed_build_details(result: BuildResult, findings: list[Finding]) -> dict[str, object]:
    """Return the log tail of a failed build, unless one of its findings already carries it.

    ``build.failed`` and ``build.missing_pdf`` attach the tail when latexmk exits with an
    error or leaves no PDF. When latexmk exits normally and error-level log findings
    fail the build, no finding does, so the stage's own finding carries it: the report
    promises a failed build's finding the last lines of the TeX log, once.

    Args:
        result: The result of the failed build.
        findings: The findings recorded for the build.

    Returns:
        The details with the ``log_tail`` entry, or no details when the build has no log or
        a finding already carries the tail.
    """
    if not result.log or any(DetailKey.LOG_TAIL in finding.details for finding in findings):
        return {}
    return {DetailKey.LOG_TAIL.value: log_tail(result.log)}
