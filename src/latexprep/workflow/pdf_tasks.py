"""Construct PDF tasks with the build prerequisites and preview ordering they require."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Collection
from dataclasses import replace
from pathlib import Path

from ..build.build_result import BuildResult
from ..checks.build.build_checks import check_local_package_shadows
from ..checks.submission.bundle_checks import BuiltPdfRole
from ..core.findings import Finding
from .document_backends import compare_documents, inspect_document
from .document_tasks import FinalExtraction, TaskName
from .job_context import JobCommand, JobContext, pdf_check_settings
from .pdf_pipeline import run_project_pdf_checks
from .scheduler import Task


def _configured_pdf_checks(
    context: JobContext,
    pdf: Path,
    root: Path,
    main: str,
    directory: str,
    role: BuiltPdfRole,
    *,
    recorder_inputs: Collection[str] | None = None,
) -> Awaitable[list[Finding]]:
    """Run configured PDF checks of ``pdf`` with expected values from ``root``."""
    return run_project_pdf_checks(
        pdf,
        root,
        main,
        context.work / directory,
        context.runner,
        replace(pdf_check_settings(context.settings), built_pdf_role=role),
        context.budget,
        analysed=context.analysis(root, main),
        sessions=context.pdf_sessions,
        recorder_inputs=recorder_inputs,
    )


def baseline_pdf_tasks(
    context: JobContext,
    baseline: Callable[[], BuildResult],
    baseline_pdf: Callable[[], Path],
    snapshot: Callable[[], Path],
    main: str,
    reference: Path | None,
) -> list[Task[list[Finding]]]:
    """Build the tasks that check the successful baseline build and its PDF.

    Each task starts only after the baseline build succeeded. The package shadow check
    and the comparison with a reference PDF are included only when they apply.

    Args:
        context: The job.
        baseline: Returns the baseline build result.
        baseline_pdf: Returns the baseline PDF.
        snapshot: Returns the source tree of the baseline.
        main: The main file.
        reference: The PDF the researcher supplied for comparison, or ``None``.

    Returns:
        The tasks.
    """
    settings, work, runner, budget = context.settings, context.work, context.runner, context.budget

    def after_baseline(
        name: TaskName, run: Callable[[], Awaitable[list[Finding]]]
    ) -> Task[list[Finding]]:
        """Make a composite task that starts only after the baseline build succeeded."""
        return Task.composite(name, run, needs_success_of=(TaskName.BASELINE_BUILD,))

    # prepare publishes the PDF rebuilt from its archive, not this baseline.
    role = (
        BuiltPdfRole.BASELINE
        if context.request.command is JobCommand.PREPARE
        else BuiltPdfRole.BUILT
    )
    tasks = [
        after_baseline(
            TaskName.BASELINE_CONFIGURED_PDF_CHECKS,
            lambda: _configured_pdf_checks(
                context,
                baseline_pdf(),
                snapshot(),
                main,
                "additional-baseline",
                role,
                recorder_inputs=(
                    frozenset(baseline().recorder_project_inputs)
                    if baseline().recorder_complete
                    else None
                ),
            ),
        )
    ]
    if settings.build_checks.check_local_package_shadows:
        tasks.append(
            after_baseline(
                TaskName.BASELINE_PACKAGE_SHADOWS,
                lambda: check_local_package_shadows(
                    baseline(), work / "shadows-baseline", runner, budget=budget
                ),
            )
        )
    tasks.append(
        after_baseline(
            TaskName.BASELINE_PDF_INSPECTION,
            lambda: inspect_document(context, baseline_pdf(), work / "inspect-baseline"),
        )
    )
    if reference is not None:
        tasks.append(
            after_baseline(
                TaskName.REFERENCE_VERSUS_BASELINE,
                lambda: compare_documents(
                    context,
                    reference,
                    baseline_pdf(),
                    "reference-baseline",
                    TaskName.REFERENCE_VERSUS_BASELINE.value,
                ),
            )
        )
    return tasks


def final_pdf_tasks(context: JobContext, extraction: FinalExtraction) -> list[Task[list[Finding]]]:
    """Build the tasks that check the rebuilt PDF.

    The PDF is compared with the prepared PDF and, when one was supplied, with the
    reference PDF; when previews are collected one at a time, the reference comparison
    waits for the other.
    """
    work = context.work
    root, main, final_pdf = extraction.root, extraction.main, extraction.final_pdf
    tasks = [
        Task.composite(
            TaskName.PREPARED_VERSUS_ARCHIVE,
            lambda: compare_documents(
                context,
                extraction.staged_pdf,
                final_pdf,
                "compare-archive",
                TaskName.PREPARED_VERSUS_ARCHIVE.value,
            ),
        ),
        Task.composite(
            TaskName.FINAL_PDF_INSPECTION,
            lambda: inspect_document(context, final_pdf, work / "inspect-final", final=True),
        ),
        Task.composite(
            TaskName.FINAL_CONFIGURED_PDF_CHECKS,
            lambda: _configured_pdf_checks(
                context,
                final_pdf,
                root,
                main,
                "additional-final",
                BuiltPdfRole.PUBLISHED,
                recorder_inputs=extraction.recorder_inputs,
            ),
        ),
    ]
    if extraction.reference is not None:
        reference = extraction.reference
        tasks.append(
            Task.composite(
                TaskName.REFERENCE_VERSUS_ARCHIVE,
                lambda: compare_documents(
                    context,
                    reference,
                    final_pdf,
                    "reference-final",
                    TaskName.REFERENCE_VERSUS_ARCHIVE.value,
                ),
                # Comparisons that collect previews share one store; run them one at a time.
                waits_for=(TaskName.PREPARED_VERSUS_ARCHIVE,) if context.preview_serial else (),
            )
        )
    return tasks
