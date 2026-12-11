"""Several explicitly selected documents of one project, each checked and packaged independently.

``run_documents`` imports one shared project snapshot and schedules each configured
entry of ``workflow.documents`` through :func:`latexprep.workflow.document_run.run_document` with
its own staged files, settings and review rules. Each document's findings, changes,
stages and inventories are merged into the combined report labelled by document name.
"""

from __future__ import annotations

import asyncio
from collections import Counter
from dataclasses import replace
from pathlib import Path

from ..core.cancellation import bounded_map
from ..core.defects import REPORT_DEFECT_SUGGESTION, is_expected_failure, summarize_traceback
from ..core.errors import PreparationError
from ..core.execution_records import merge_document_execution
from ..core.findings import DOCUMENT_SUMMARY_RULE, DetailKey, Finding
from ..core.options.workflow_options import DocumentOptions
from ..core.report import Outcome, Report, StageName, StageStatus
from ..core.settings import Settings
from .document_run import run_document
from .document_tasks import TaskName
from .job_context import DOCUMENT_COMMANDS, JobCommand, JobContext, JobRequest, import_input
from .job_report import is_blocked, job_outcome, select_and_review
from .publication import DocumentResult
from .review_policy import ReportingOptions, ReviewRule
from .staging import stage_document


def _document_settings(settings: Settings, document: DocumentOptions) -> Settings:
    """Derive the settings of one document: its main file and engine, no nested documents."""
    return replace(
        settings,
        main=document.main,
        engine=document.engine or settings.engine,
        workflow=replace(settings.workflow, documents=()),
    )


def _document_rules(rules: tuple[ReviewRule, ...], name: str) -> tuple[ReviewRule, ...]:
    """Select the review decisions for every document or this one, no longer document-specific."""
    # A global and a document-scoped decision may become identical in this document.
    return tuple(
        dict.fromkeys(
            replace(rule, document=None) for rule in rules if rule.document in {None, name}
        )
    )


def _document_reporting(reporting: ReportingOptions, name: str) -> ReportingOptions:
    """Keep the accepted exceptions and suppressions that apply to the document ``name``."""
    return replace(
        reporting,
        accepted_exceptions=_document_rules(reporting.accepted_exceptions, name),
        suppressions=_document_rules(reporting.suppressions, name),
    )


def _staged_settings_file(
    request: JobRequest, document: DocumentOptions, staged: Path
) -> Path | None:
    """Return where the project's settings file lies among a document's staged files.

    Args:
        request: The request of the whole project.
        document: The document, whose source directory the staged files mirror.
        staged: The folder of the document's staged files.

    Returns:
        The path the settings file has under ``staged``, or ``None`` when the request
        names none or the file lies outside the document's source directory.
    """
    if request.settings_file is None:
        return None
    source_directory = (request.source.resolve() / document.source_directory).resolve()
    try:
        return staged / request.settings_file.resolve().relative_to(source_directory)
    except ValueError:
        return None


def _failed_document_finding(error: Exception, document: DocumentOptions) -> Finding:
    """Say why one selected document could not be checked or packaged.

    Expected failures point at the document's own settings (the command-line
    advice of the underlying error does not apply to ``workflow.documents``). A
    defect is reported as one, with its traceback frames, instead of passing for
    an input problem.

    Args:
        error: The error that stopped the document.
        document: The document's settings.

    Returns:
        An inconclusive ``package.document`` error.
    """
    if not is_expected_failure(error):
        return Finding(
            "package.document",
            f"Document {document.name} stopped unexpectedly: {type(error).__name__}: {error}",
            severity="error",
            status="inconclusive",
            suggestion=REPORT_DEFECT_SUGGESTION,
            details={"traceback": list(summarize_traceback(error))},
        )
    if isinstance(error, PreparationError):
        suggestion = (
            f"Check the settings of document '{document.name}' under workflow.documents "
            "(main, source_directory, include, reference_pdf) and the files they select, "
            "then run the command again."
        )
    else:
        suggestion = (
            "Check that the input files are readable and the temporary directory has free "
            "space, then run the command again."
        )
    return Finding(
        "package.document",
        str(error),
        severity="error",
        status="inconclusive",
        suggestion=suggestion,
    )


async def _run_document(
    context: JobContext, shared_root: Path, document: DocumentOptions, child: Report
) -> DocumentResult:
    """Check, and for preparation verify, one document from the shared import.

    The document's files are selected from ``shared_root`` and run as a child job with the
    document's own settings and review decisions. A failure becomes a finding that blocks
    this document only.

    Args:
        context: The parent job.
        shared_root: The shared import of the project.
        document: The document's settings.
        child: The report, retained even if the document is interrupted.

    Returns:
        The document's name, report and verified package; the package is ``None`` when the
        run failed or verified none.
    """
    request = context.request
    settings = _document_settings(context.settings, document)
    child.settings = settings.to_dict()
    settings = replace(settings, reporting=_document_reporting(settings.reporting, document.name))
    try:
        source = await context.thread_operation(
            f"select {document.name} files",
            stage_document,
            shared_root,
            context.work / "selected" / document.name,
            document,
        )
        child_request = replace(
            request,
            source=source,
            settings=_document_settings(request.settings, document),
            reference_pdf=Path(document.reference_pdf) if document.reference_pdf else None,
            document_name=document.name,
            settings_file=_staged_settings_file(request, document, source),
        )
        child_work = context.work / "documents" / document.name
        child_work.mkdir(parents=True)
        child_context = JobContext(
            child_request,
            settings,
            child_work,
            context.runner,
            context.budget,
            replace(context.emit, document=document.name),
            backends=context.backends,
            pdf_sessions=context.pdf_sessions,
            online_requests=context.online_requests,
        )
        package = await run_document(child_context, child)
    except Exception as error:  # noqa: BLE001 - one failed document becomes a finding; the rest run
        child.findings.append(_failed_document_finding(error, document))
        child.outcome = Outcome.BLOCKED
        package = None
    finally:
        select_and_review(child, settings)
    return DocumentResult(document.name, child, package)


def _merge_document(report: Report, name: str, child: Report) -> None:
    """Add one document's results to the combined report, labelled with its name."""
    report.findings.extend(
        replace(item, details={**item.details, DetailKey.DOCUMENT.value: name})
        for item in child.findings
    )
    report.changes.extend(
        replace(
            change,
            path=f"{name}/{change.path}",
            destination=f"{name}/{change.destination}" if change.destination else None,
        )
        for change in child.changes
    )
    report.stages.extend(
        {**stage, "name": f"{name}: {stage['name']}", "document": name} for stage in child.stages
    )
    report.tools.update(child.tools)
    report.package_contents.extend(child.package_contents)
    merge_document_execution(report.execution, child.execution, document=name)


def _document_scope(documents: list[DocumentResult], *, dry_run: bool) -> str:
    """Summarize completed stages from the individual document reports.

    Args:
        documents: Each document's result, including documents that stopped early.
        dry_run: Whether preparation was limited to a plan.

    Returns:
        Counts of documents reaching each milestone. A successful stage can still
        have findings that block the document.
    """
    completed: Counter[str] = Counter()
    for document in documents:
        completed.update(
            {
                stage["name"]
                for stage in document.report.stages
                if stage["status"] == StageStatus.SUCCEEDED
            }
        )
    milestones = (
        (TaskName.SOURCE_CHECKS, "source checks"),
        (TaskName.BIBLIOGRAPHY_CHECKS, "bibliography checks"),
        (StageName.BASELINE, "baseline builds"),
        (TaskName.BASELINE_PDF_INSPECTION, "baseline PDF inspections"),
        (StageName.ARCHIVE, "archive rebuilds"),
    )
    counts = [
        f"{label} for {completed[stage]} of {len(documents)}"
        for stage, label in milestones
        if completed[stage]
    ]
    scope = (
        "completed " + ", ".join(counts) + " selected documents"
        if counts
        else "no document checks completed"
    )
    return ("preparation plan only, " if dry_run else "") + scope


async def run_documents(context: JobContext, report: Report) -> list[DocumentResult]:
    """Check, and for preparation verify, every configured document from one shared import.

    The documents run concurrently up to the ``jobs`` setting, one at a time when
    previews are collected serially. A preparation that is not a dry run adds a
    ``package.independent_documents`` finding that fails unless every document package
    was verified. That summary never decides the outcome by itself: a document blocked by
    the paper makes the run blocked, and one that Fledge could not check an error.

    Args:
        context: The job.
        report: The combined report, which receives every document's results and the
            job's scope and outcome.

    Returns:
        One result per document; none when the shared import blocked the job.

    Raises:
        PreparationError: The command does not support ``workflow.documents``.
    """
    request, settings = context.request, context.settings
    if request.command not in DOCUMENT_COMMANDS:
        # ``run_job`` routes only these commands here; the others ignore workflow.documents.
        raise PreparationError("workflow.documents is supported by inspect, check and prepare")
    imported = await import_input(
        context, report, operation="import shared document snapshot", directory="shared-import"
    )
    if is_blocked(report, settings):
        report.outcome = Outcome.BLOCKED
        return []
    children: dict[str, Report] = {}

    async def run(document: DocumentOptions) -> DocumentResult:
        """Retain even unfinished reports, without starting more work after a resource failure."""
        if context.runner.monitor.failure is not None:
            raise asyncio.CancelledError
        child = children[document.name] = Report(request.command.value)
        return await _run_document(context, imported.root, document, child)

    try:
        documents = await bounded_map(
            settings.workflow.documents, run, limit=1 if context.preview_serial else settings.jobs
        )
    finally:
        # bounded_map has drained every worker, including its cancellation cleanup.
        # Only evidence is merged on unwind: the verified package list never escapes.
        for document in settings.workflow.documents:
            if (child := children.get(document.name)) is not None:
                _merge_document(report, document.name, child)
    verified = all(document.package is not None for document in documents)
    if request.command is JobCommand.PREPARE and not request.dry_run:
        report.findings.append(
            Finding(
                DOCUMENT_SUMMARY_RULE,
                f"{len(documents)} selected document packages independently verified."
                if verified
                else "At least one selected document package failed verification; "
                "no package will be released.",
                severity="info" if verified else "error",
                status="passed" if verified else "failed",
                details={
                    "documents": [
                        {
                            "name": item.name,
                            "outcome": item.report.outcome,
                            "verified": item.package is not None,
                        }
                        for item in documents
                    ]
                },
            )
        )
    report.scope = _document_scope(documents, dry_run=request.dry_run)
    report.outcome = (
        Outcome.PLANNED
        if request.dry_run and not is_blocked(report, settings)
        else job_outcome(report, settings)
    )
    return documents
