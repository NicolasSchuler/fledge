"""The last steps of preparation: archive the sources, rebuild from the ZIP, run final checks.

``PackageVerification`` takes the shipped sources, writes the exact archive that will be
published, extracts it afresh, rebuilds the PDF from that extraction and runs the final
source and PDF checks on it. It returns a ``VerifiedPackage`` only when nothing blocks.
It does not select inputs, flatten sources or decide what is published.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from ..checks.submission.bundle_checks import (
    SubmissionOptions,
    check_bundle_policies,
    check_submission_archive,
)
from ..core.findings import Finding
from ..tex.analysed_source import AnalysedSource
from ..transforms.metadata_source_edits import check_sanitized_pdf_metadata
from ..workspace.import_budget import ImportLimits
from ..workspace.project import ImportedProject, import_project
from ..workspace.project_archive import create_archive
from .document_builds import ARCHIVE, build_stage
from .document_tasks import FinalExtraction, TaskName
from .job_context import JobContext
from .job_report import is_blocked, record_findings
from .pdf_tasks import final_pdf_tasks
from .publication import VerifiedPackage
from .scheduler import Scheduler, TaskResult
from .source_tasks import final_source_tasks, prepared_submission_options
from .task_reporting import DocumentPayload, PackageLayout, TaskReporter

_PREPARED_SUBMISSION_STAGE = "prepared submission checks"
_ARCHIVE_POLICY_STAGE = "archive"
_METADATA_STAGE = "final metadata sanitization"


@dataclass(frozen=True, slots=True)
class ShippedSources:
    """Selected and possibly flattened sources, rebuilt and matched against the baseline.

    Attributes:
        root: The folder of the sources.
        main: The main file, relative to ``root``.
        pdf: The PDF of the build that was matched against the baseline.
        path_mapping: The source-to-package names of a flattening; empty for the preserved
            layout.
        kept_generated: The suffixes of the generated files the package carries from the
            verified build. The archive rebuild runs without the tools that write them, so
            its match with ``pdf`` proves that the shipped files suffice.
    """

    root: Path
    main: str
    pdf: Path
    path_mapping: Mapping[str, str]
    kept_generated: frozenset[str] = frozenset()

    @property
    def layout(self) -> PackageLayout:
        """The folder of the sources and its path mapping, as a package layout."""
        return PackageLayout(self.root, self.path_mapping)


@dataclass(frozen=True, slots=True)
class PackageVerification:
    """Collaborators of the final steps.

    Attributes:
        context: The context of the job.
        reporter: Records the findings and inventories of the steps in the report.
        scheduler: Runs the final verification tasks.
        results: The scheduler's finished tasks, by name.
        reference: The PDF the researcher supplied for comparison, or ``None``.
    """

    context: JobContext
    reporter: TaskReporter
    scheduler: Scheduler
    results: Mapping[str, TaskResult[DocumentPayload]]
    reference: Path | None

    def _blocked(self) -> bool:
        """Return whether a finding in the report so far stops the job."""
        return is_blocked(self.reporter.report, self.context.settings)

    async def package_and_verify(self, shipped: ShippedSources) -> VerifiedPackage | None:
        """Write the archive, rebuild a fresh extraction and run the final checks.

        Args:
            shipped: The sources to archive.

        Returns:
            The verified package, or ``None`` when a step blocks.
        """
        submission = prepared_submission_options(self.context.settings, shipped.path_mapping)
        if not await self._check_prepared_submission(shipped, submission):
            return None
        archive = await self._create_archive_and_gate(shipped)
        if archive is None:
            return None
        extracted = await self._extract_archive(archive)
        return await self._rebuild_and_verify_extraction(shipped, archive, extracted, submission)

    async def _check_prepared_submission(
        self, shipped: ShippedSources, submission: SubmissionOptions
    ) -> bool:
        """Run the submission checks on the shipped sources; ``False`` when they block.

        Args:
            shipped: The sources to check.
            submission: The submission policy for the shipped layout.

        Returns:
            Whether the job may continue.
        """
        record_findings(
            self.reporter.report,
            await self.context.thread_operation(
                "prepared submission checks",
                check_bundle_policies,
                shipped.root,
                shipped.main,
                submission,
                analysed=AnalysedSource(
                    shipped.root, shipped.main, installed=self.context.installed_inputs
                ),
            ),
            _PREPARED_SUBMISSION_STAGE,
        )
        return not self._blocked()

    async def _create_archive_and_gate(self, shipped: ShippedSources) -> Path | None:
        """Write the ZIP and check its policy and size; ``None`` when either blocks.

        Args:
            shipped: The sources to archive.

        Returns:
            The archive, or ``None``.
        """
        context, settings, report = self.context, self.context.settings, self.reporter.report
        context.emit("Writing the ZIP")
        archive = context.work / "submission.zip"
        await context.thread_operation("create archive", create_archive, shipped.root, archive)
        self.reporter.record_inventory("prepared", shipped.layout, archive)
        record_findings(
            report,
            await context.thread_operation(
                "compressed archive policy",
                check_submission_archive,
                archive,
                settings.submission_checks,
            ),
            _ARCHIVE_POLICY_STAGE,
        )
        if self._blocked():
            return None
        archive_bytes = archive.stat().st_size
        if archive_bytes > settings.import_byte_limit:
            report.findings.append(
                Finding(
                    "package.archive_limit",
                    f"Prepared archive has {archive_bytes} bytes; the import size limit "
                    f"(max_import_bytes, or max_bytes when that is not set) is "
                    f"{settings.import_byte_limit}. It cannot be re-extracted for verification.",
                    severity="error",
                    status="failed",
                    suggestion="Reduce the shipped files or raise max_import_bytes explicitly.",
                )
            )
            return None
        return archive

    async def _extract_archive(self, archive: Path) -> ImportedProject:
        """Extract the archive into a fresh directory, as a recipient would."""
        context = self.context
        # The archive is our own bounded output; preserve byte/count limits without
        # rejecting legitimate highly compressible sources on ratio alone.
        limits = ImportLimits.from_settings(
            context.settings, max_ratio=context.settings.import_byte_limit
        )
        return await context.thread_operation(
            "extract archive",
            import_project,
            archive,
            context.work / "extracted",
            limits,
            unwrap=False,
            exclude_metadata=False,
        )

    async def _rebuild_and_verify_extraction(
        self,
        shipped: ShippedSources,
        archive: Path,
        extracted: ImportedProject,
        submission: SubmissionOptions,
    ) -> VerifiedPackage | None:
        """Rebuild from the extraction and run the final checks; ``None`` when anything blocks.

        Args:
            shipped: The sources that were archived.
            archive: The archive that was extracted.
            extracted: The fresh extraction of ``archive``.
            submission: The submission policy for the shipped layout.

        Returns:
            The verified package, or ``None``.
        """
        context, settings, report = self.context, self.context.settings, self.reporter.report
        final = await build_stage(
            context,
            self.reporter,
            extracted.root,
            shipped.main,
            ARCHIVE,
            kept_generated=shipped.kept_generated,
        )
        final_pdf = final.pdf
        if not final.success or final_pdf is None:
            return None
        extraction = FinalExtraction(
            extracted.root,
            shipped.main,
            shipped.pdf,
            final_pdf,
            submission,
            self.reference,
            recorder_inputs=(
                frozenset(final.recorder_project_inputs) if final.recorder_complete else None
            ),
        )
        await self.scheduler.execute(
            [*final_source_tasks(context, extraction), *final_pdf_tasks(context, extraction)]
        )
        # The extraction's source analysis is not needed again; free its graph.
        context.sources.clear()
        inspection = self.results.get(TaskName.FINAL_PDF_INSPECTION)
        pdf_findings = (
            inspection.value
            if inspection is not None
            and inspection.succeeded
            and isinstance(inspection.value, list)
            else []
        )
        record_findings(
            report,
            check_sanitized_pdf_metadata(pdf_findings, settings.metadata_privacy),
            _METADATA_STAGE,
        )
        report.scope = "selected preparation checks, visual/text preservation and fresh ZIP rebuild"
        blocked = self._blocked()
        self.reporter.record_inventory(
            "prepared" if blocked else "verified", shipped.layout, archive
        )
        return None if blocked else VerifiedPackage(shipped.root, archive, final_pdf)
