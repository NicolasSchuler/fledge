"""Adapt document build and PDF backends to workflow requests and evidence requirements."""

from __future__ import annotations

from pathlib import Path
from typing import TypedDict

from ..build.build_result import BuildResult
from ..build.latexmk_build import SELECTABLE_BUILD_ERRORS, BuildOptions
from ..checks.pdf.job_sessions import PdfJobSessions
from ..core.findings import Finding
from ..core.options.workflow_options import ComparisonOptions
from ..core.rules.pdf_rule_names import PdfRule
from .job_context import JobContext

_COMPARISONS = ("compare.page_count", "compare.text", "compare.rendering")


class _SessionOptions(TypedDict, total=False):
    """The one optional keyword added after the initial backend interface."""

    sessions: PdfJobSessions | None


async def build_document(
    context: JobContext,
    tree: Path,
    main: str,
    directory: str,
    *,
    kept_generated: frozenset[str] = frozenset(),
) -> BuildResult:
    """Build ``main`` from ``tree`` in the new workspace directory ``directory``.

    The build uses the job's backend, settings and runner, and ignores the build log
    checks that the settings disable.

    Args:
        context: The job.
        tree: The source tree to build.
        main: The main file to build.
        directory: The name of the workspace directory, under the job's work directory.
        kept_generated: The suffixes of shipped generated files whose tools the build must
            not run; passed to the backend only when there are some.

    Returns:
        The build result.
    """
    settings = context.settings
    options: BuildOptions = {
        "bibliography_backend": settings.bibliography_backend,
        "inventory_loaded_options": settings.build_checks.inventory_loaded_options,
        "ignored_log_checks": tuple(
            code for code in sorted(SELECTABLE_BUILD_ERRORS) if not settings.checks.enabled(code)
        ),
    }
    if kept_generated:
        options["kept_generated"] = kept_generated
    if settings.build_checks.max_build_passes != 5:
        options["max_build_passes"] = settings.build_checks.max_build_passes
    if settings.build_checks.bibtex_min_crossrefs is not None:
        options["bibtex_min_crossrefs"] = settings.build_checks.bibtex_min_crossrefs
    return await context.backends.build(
        tree,
        main,
        context.work / directory,
        settings.engine,
        context.runner,
        **options,
    )


async def inspect_document(
    context: JobContext, pdf: Path, work: Path, *, final: bool = False
) -> list[Finding]:
    """Require a completed page inventory before accepting a rebuilt archive."""
    backends = context.backends
    sessions: _SessionOptions = (
        {"sessions": context.pdf_sessions} if backends.inspector_sessions else {}
    )
    findings = await backends.inspect_pdf(
        pdf,
        work,
        context.runner,
        context.settings.max_pages,
        options=context.settings.pdf,
        budget=context.budget,
        **sessions,
    )
    pages = [item for item in findings if item.rule == PdfRule.PAGES]
    if not final or (len(pages) == 1 and pages[0].status == "passed" and not pages[0].incomplete):
        return findings
    if any(item.rule == PdfRule.INSPECTION_UNAVAILABLE and item.is_blocking for item in findings):
        return findings
    return [
        *findings,
        Finding(
            PdfRule.INSPECTION_UNAVAILABLE,
            "The final PDF inspection did not establish a page count.",
            severity="error",
            status="inconclusive",
            incomplete=True,
            suggestion="Check that the PDF inspector reports the page count of the rebuilt PDF.",
        ),
    ]


def _comparison_findings(findings: list[Finding]) -> list[Finding]:
    """Require a complete decision for each dimension before review policy is applied.

    A measured difference remains eligible for review at the permitted stage.
    Missing or conflicting results cannot be accepted as a measured difference.
    """
    if any(item.rule == "compare.unavailable" and item.is_blocking for item in findings):
        return findings
    missing: list[str] = []
    for rule in _COMPARISONS:
        results = [item for item in findings if item.rule == rule]
        if len(results) != 1 or results[0].incomplete:
            missing.append(rule)
            continue
        result = results[0]
        if result.status != "passed" and not (result.status == "failed" and result.is_blocking):
            missing.append(rule)
    if not missing:
        return findings
    return [
        *findings,
        Finding(
            "compare.unavailable",
            f"Missing or incomplete PDF comparison results for {', '.join(missing)}.",
            severity="error",
            status="inconclusive",
            incomplete=True,
            details={"missing_comparisons": missing},
            suggestion="Check that the PDF comparator returns page count, text and render results.",
        ),
    ]


async def compare_documents(
    context: JobContext,
    left: Path,
    right: Path,
    directory: str,
    stage: str,
    *,
    options: ComparisonOptions | None = None,
) -> list[Finding]:
    """Compare two PDFs in ``directory``, collecting previews for ``stage`` when requested.

    Args:
        context: The job, whose backend compares the PDFs.
        left: The first PDF.
        right: The second PDF.
        directory: The name of the workspace directory, under the job's work directory.
        stage: The stage whose previews are collected.
        options: The comparison options passed to the backend.

    Returns:
        The findings of the comparison.
    """
    backends = context.backends
    sessions: _SessionOptions = (
        {"sessions": context.pdf_sessions} if backends.comparator_sessions else {}
    )
    findings = await backends.compare_pdfs(
        left,
        right,
        context.work / directory,
        context.runner,
        budget=context.budget,
        options=options,
        previews=context.previews(stage),
        **sessions,
    )
    return _comparison_findings(findings)
