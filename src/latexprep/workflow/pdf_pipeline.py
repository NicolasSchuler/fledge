"""Run the configured PDF check groups together, for a source project or a lone PDF.

The groups (the opt-in measurements, privacy, included figures, artwork, structure, and
for a lone PDF the inspection and comparison) run concurrently within the CPU slots of the
shared budget. The groups that measure the checked PDF share one ``SharedPdfSession``: it
freezes the PDF once, on first use, and remembers each read-only measurement, so a tool
runs once per PDF however many groups need its output; each group still has its own
working directory and tool record. The remembered output is released when the run ends.
The included figures are other PDFs, and the comparison reads two PDFs under side names,
so each of them freezes its own. This module bridges the source project to the PDF checks
(expected metadata and included figures) and decides which settings a lone PDF cannot
honor. Composite groups hold no reservation of their own; only the tool commands and file
reads inside them do.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Collection, Sequence
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass, field, replace
from functools import partial
from pathlib import Path
from typing import NamedTuple, ParamSpec, TypeVar

from ..checks.pdf.artwork import inspect_artwork_inputs, inspect_pdf_artwork
from ..checks.pdf.comparison import compare_pdfs
from ..checks.pdf.inventory import PdfInspectionOptions, inspect_pdf_inventory
from ..checks.pdf.job_sessions import PdfJobSessions
from ..checks.pdf.measurements import (
    extract_pdf_evidence,
    inspect_included_pdf_figures,
    measure_pdf_policies,
)
from ..checks.pdf.structure_checks import StructureOptions, inspect_pdf_structure
from ..checks.pdf.tools import SharedPdfSession
from ..checks.submission.bundle_checks import (
    BuiltPdfRole,
    check_included_pdf_information,
    check_pdf_identity,
)
from ..core.cancellation import bounded_map, run_in_thread
from ..core.errors import PreparationError, ToolUnavailableError
from ..core.findings import Finding, has_blockers
from ..core.options.pdf_artwork_options import PdfArtworkOptions, artwork_checks_enabled
from ..core.options.pdf_check_options import (
    MAX_FIGURE_INPUTS,
    PdfCheckOptions,
    figure_font_checks_enabled,
)
from ..core.options.submission_options import SubmissionOptions
from ..core.pdf_previews import PdfPreviewCollector
from ..core.resource_budget import ResourceBudget
from ..core.rules.pdf_rule_names import PdfRule
from ..runtime.command_runner import CommandRunner
from ..tex.analysed_source import AnalysedSource, reuse_or_analyse
from ..tex.literal_metadata import read_literal_metadata


@dataclass(frozen=True, slots=True, kw_only=True)
class PdfCheckSettings:
    """The options of every configured PDF check group.

    Attributes:
        max_pages: The page limit of the basic inspection, or ``None``.
        inspection: The options of the basic inspection of a lone PDF.
        details: The configured PDF measurements.
        rendered_artwork: The artwork options of the checked PDF.
        figure_artwork: The artwork options of the included PDF figures.
        structure: The options of the structure checks.
        privacy: The privacy options of the rendered PDF; its identity terms are empty when
            PDF identity (PRV002) is unselected.
        match_source_metadata: The metadata fields whose expected PDF value is read from
            the literal source.
        built_pdf_role: Which PDF of the job is checked: the one ``check`` builds, the
            baseline that ``prepare`` builds from the unchanged sources, or the PDF that
            ``prepare`` publishes. What included PDFs left in a baseline that is not
            published is reported as information only.
    """

    max_pages: int | None = None
    inspection: PdfInspectionOptions = field(default_factory=PdfInspectionOptions)
    details: PdfCheckOptions = field(default_factory=PdfCheckOptions)
    rendered_artwork: PdfArtworkOptions = field(default_factory=PdfArtworkOptions)
    figure_artwork: PdfArtworkOptions = field(default_factory=PdfArtworkOptions)
    structure: StructureOptions = field(default_factory=StructureOptions)
    privacy: SubmissionOptions = field(default_factory=SubmissionOptions)
    match_source_metadata: tuple[str, ...] = ()
    built_pdf_role: BuiltPdfRole = BuiltPdfRole.BUILT


@dataclass(frozen=True, slots=True)
class _PdfCheckContext:
    """One PDF, its private workspace, the settings and the frozen copy its groups share.

    Attributes:
        pdf: The checked PDF.
        work: The private workspace.
        runner: Runs the PDF tools.
        settings: The options of every check group.
        budget: The shared resource budget.
        session: The frozen copy and remembered measurements that the groups share.
        job_owned: Whether ``session`` belongs to the job, which releases it when the job
            ends, rather than to this run.
        sessions: The job's PDF session registry, if any.
    """

    pdf: Path
    work: Path
    runner: CommandRunner
    settings: PdfCheckSettings
    budget: ResourceBudget
    session: SharedPdfSession
    job_owned: bool = False
    sessions: PdfJobSessions | None = None

    @classmethod
    def of(
        cls,
        pdf: Path,
        work: Path,
        runner: CommandRunner,
        settings: PdfCheckSettings,
        budget: ResourceBudget,
        sessions: PdfJobSessions | None = None,
    ) -> _PdfCheckContext:
        """Return the context of ``pdf``, whose shared session freezes it below ``work``.

        When ``sessions`` is given, the session comes from that registry and is shared with
        every other look at the same PDF; otherwise it is this run's own.

        Args:
            pdf: The checked PDF.
            work: The private workspace.
            runner: Runs the PDF tools.
            settings: The options of every check group.
            budget: The shared resource budget.
            sessions: The job's PDF session registry, or ``None``.

        Returns:
            The context.
        """
        if sessions is not None and sessions.serves(runner, budget):
            return cls(
                pdf, work, runner, settings, budget, sessions.pdf(pdf).session, True, sessions
            )
        session = SharedPdfSession(pdf, work / _SHARED_DOCUMENT, runner, budget)
        return cls(pdf, work, runner, settings, budget, session)

    def run_scope(self) -> AbstractContextManager[object]:
        """Return the scope of one pipeline run, which releases a session it owns when it ends."""
        return nullcontext() if self.job_owned else self.session


_P = ParamSpec("_P")
_T = TypeVar("_T")
# The shared frozen copy of the checked PDF lives in this directory of the workspace; each
# group writes to a directory of its own name.
_SHARED_DOCUMENT = "document"


class _FigureInputs(NamedTuple):
    """Literal PDF figures of the selected source graph, and whether the set is complete.

    Attributes:
        paths: The figures, in name order.
        complete: Whether the source graph establishes the complete set.
    """

    paths: tuple[Path, ...]
    complete: bool


async def _read(
    budget: ResourceBudget,
    name: str,
    function: Callable[_P, _T],
    /,
    *args: _P.args,
    **kwargs: _P.kwargs,
) -> _T:
    """Run a blocking source read in a worker thread under a lease of the shared budget.

    Args:
        budget: The shared resource budget.
        name: The name of the lease.
        function: The blocking read.
        *args: The positional arguments of ``function``.
        **kwargs: The keyword arguments of ``function``.

    Returns:
        What ``function`` returns.
    """
    async with budget.lease(name):
        return await run_in_thread(function, *args, **kwargs)


def _figure_inputs(source: AnalysedSource) -> _FigureInputs:
    """Find the literal PDF figures of the selected source graph, and whether the set is complete.

    The set is complete when the graph has a main file, no uncertainties and no blocking
    findings.
    """
    inspection = source.graph
    figures = tuple(
        source.root / name
        for name in sorted(
            {
                target
                for target, command in inspection.references.values()
                if command == "includegraphics" and Path(target).suffix.lower() == ".pdf"
            }
        )
    )
    complete = bool(inspection.main) and not inspection.uncertainties
    complete = complete and not has_blockers(inspection.findings)
    return _FigureInputs(figures, complete)


def _extraction_failure_reason(error: Exception) -> str:
    """Return a cause of an extraction failure that is safe to report.

    Tool errors can quote the document, so only a missing tool is named and every other
    failure keeps its raw message out of the report.
    """
    if isinstance(error, ToolUnavailableError):
        return f"{error.tool} is not installed"
    return (
        "a PDF tool did not complete normally; the raw tool message is withheld "
        "because it can quote the document"
    )


def _with_extraction_failure(finding: Finding, reason: str) -> Finding:
    """Tell an incomplete scan why its evidence is missing, unlike a text-free PDF.

    Args:
        finding: A finding of the privacy scan.
        reason: Why the extraction failed, safe to report.

    Returns:
        The finding with the reason, or the finding unchanged when it is complete.
    """
    if not finding.incomplete:
        return finding
    return replace(
        finding,
        message=f"{finding.message} Extraction failed: {reason}.",
        suggestion=finding.suggestion
        or "Make sure Poppler's pdftotext and pdfinfo are installed and can read this PDF, "
        "then repeat the check.",
        details={**finding.details, "extraction_failure": reason},
    )


async def _inspect_pdf_privacy(context: _PdfCheckContext) -> list[Finding]:
    """Scan the PDF for what included PDFs left in it, then its text and metadata if configured.

    The scan of included-PDF information always runs; the identity and secret scans of the
    extracted text and metadata run only when configured. When extraction fails, their
    findings say why without quoting the tool's message.
    """
    budget = context.budget
    privacy_options = context.settings.privacy
    included = await _read(
        budget,
        "included PDF information",
        check_included_pdf_information,
        context.pdf,
        privacy_options,
        role=context.settings.built_pdf_role,
    )
    if not (privacy_options.identity_terms or privacy_options.scan_secrets):
        return included
    failure = None
    try:
        text, metadata = await extract_pdf_evidence(
            context.pdf,
            context.work / "privacy",
            context.runner,
            budget=budget,
            session=context.session,
        )
    except (PreparationError, OSError) as error:
        # Tool errors can contain document fragments. The checker explains missing evidence
        # without copying raw tool output into an identity/credential report.
        text, metadata = "", {}
        failure = _extraction_failure_reason(error)
    findings = await _read(
        budget, "PDF privacy", check_pdf_identity, text, metadata, privacy_options
    )
    if failure is None:
        return [*included, *findings]
    return [*included, *(_with_extraction_failure(finding, failure) for finding in findings)]


async def _inspect_pdf_artwork(context: _PdfCheckContext) -> list[Finding]:
    """Run the configured artwork measurements on the checked PDF."""
    return await inspect_pdf_artwork(
        context.pdf,
        context.work / "artwork",
        context.runner,
        options=context.settings.rendered_artwork,
        budget=context.budget,
        session=context.session,
    )


async def _inspect_pdf_structure(context: _PdfCheckContext) -> list[Finding]:
    """Run the configured structure checks on the checked PDF."""
    return await inspect_pdf_structure(
        context.pdf,
        context.work / "structure",
        context.runner,
        context.settings.structure,
        context.budget,
        session=context.session,
    )


async def _inspect_pdf_basics(context: _PdfCheckContext) -> list[Finding]:
    """Run the basic inspection of the checked PDF."""
    settings = context.settings
    return await inspect_pdf_inventory(
        context.pdf,
        context.work / "basic",
        context.runner,
        settings.max_pages,
        options=settings.inspection,
        budget=context.budget,
        session=context.session,
    )


async def _inspect_pdf_details(context: _PdfCheckContext) -> list[Finding]:
    """Run the configured measurements on the checked PDF."""
    return await measure_pdf_policies(
        context.pdf,
        context.work / "details",
        context.runner,
        options=context.settings.details,
        budget=context.budget,
        session=context.session,
    )


async def _compare_with_reference(
    context: _PdfCheckContext, reference: Path | None, previews: PdfPreviewCollector | None
) -> list[Finding]:
    """Compare the checked PDF with ``reference``, if one is given.

    Args:
        context: The checked PDF and what its groups share.
        reference: The PDF to compare with, or ``None``.
        previews: Collects the comparison's previews, or ``None``.

    Returns:
        The comparison findings; none without a reference.
    """
    if reference is None:
        return []
    return await compare_pdfs(
        reference,
        context.pdf,
        context.work / "comparison",
        context.runner,
        budget=context.budget,
        previews=previews,
        sessions=context.sessions,
    )


async def _run_groups(
    groups: Sequence[Callable[[], Awaitable[list[Finding]]]], budget: ResourceBudget
) -> list[Finding]:
    """Run the check groups concurrently within the CPU slots of ``budget``.

    Args:
        groups: The check groups.
        budget: The shared resource budget.

    Returns:
        The findings of every group, in the order of ``groups``.
    """
    results = await bounded_map(groups, lambda function: function(), limit=budget.cpu_slots)
    return [finding for group in results for finding in group]


def _source_metadata_finding(name: str, main: str, reasons: list[str]) -> Finding:
    """Report a source metadata field that cannot be resolved as one literal value.

    Args:
        name: The metadata field.
        main: The main file.
        reasons: Why the source metadata could not be resolved.

    Returns:
        An inconclusive error.
    """
    return Finding(
        PdfRule.METADATA_AGREEMENT,
        f"Source {name} cannot be resolved as one literal metadata value.",
        severity="error",
        status="inconclusive",
        path=main,
        details={"field": name, "interpretation_gaps": reasons},
        suggestion="Provide one unambiguous literal declaration, or configure "
        "an explicit expected PDF value instead of source matching.",
    )


async def _inspect_pdf_details_with_source_metadata(
    context: _PdfCheckContext, source: AnalysedSource, main: str
) -> list[Finding]:
    """Run the configured measurements, with expected metadata resolved from literal sources.

    A value read from the source replaces a configured expected value of the same field.

    Args:
        context: The checked PDF and what its groups share.
        source: The analysed source project.
        main: The main file.

    Returns:
        The findings of fields that cannot be resolved, then those of the measurements.
    """
    settings, budget = context.settings, context.budget
    options = settings.details
    findings = []
    if settings.match_source_metadata:
        metadata, reasons = await _read(
            budget,
            "source metadata",
            read_literal_metadata,
            source.root,
            main,
            settings.match_source_metadata,
            analysed=source,
        )
        expected = dict(options.expected_metadata)
        for name in settings.match_source_metadata:
            if reasons or name not in metadata:
                findings.append(_source_metadata_finding(name, main, reasons))
            else:
                expected[name.title()] = metadata[name]
        options = replace(options, expected_metadata=tuple(sorted(expected.items())))
    findings.extend(
        await measure_pdf_policies(
            context.pdf,
            context.work / "details",
            context.runner,
            options=options,
            budget=budget,
            session=context.session,
        )
    )
    return findings


def _font_scope_finding(main: str, paths: tuple[Path, ...], *, exhaustive: bool) -> Finding | None:
    """Report what the source graph says about the figure fonts, when it is not measured.

    Args:
        main: The main file.
        paths: The literal PDF figures of the source graph.
        exhaustive: Whether ``paths`` is the complete set, within the figure limit.

    Returns:
        An inconclusive error when the set is not exhaustive, a pass when there is no
        figure, else ``None``.
    """
    if not exhaustive:
        return Finding(
            PdfRule.INCLUDED_FIGURE_FONTS,
            "The complete set of included PDF figures could not be established "
            f"within the supported source and {MAX_FIGURE_INPUTS}-figure limits.",
            severity="error",
            status="inconclusive",
            path=main,
        )
    if not paths:
        return Finding(
            PdfRule.INCLUDED_FIGURE_FONTS,
            "No literal PDF figure inputs in the selected source graph.",
            severity="info",
            status="passed",
            path=main,
        )
    return None


def _artwork_scope_finding(main: str) -> Finding:
    """Report that the measured artwork inputs are not an exhaustive inventory."""
    return Finding(
        PdfRule.ARTWORK_INPUT_SCOPE,
        "The full set of PDF artwork inputs could not be established; "
        "measured inputs are not an exhaustive inventory.",
        severity="error",
        status="inconclusive",
        path=main,
    )


def _relative_to_source(findings: list[Finding], root: Path) -> list[Finding]:
    """Make the finding paths under ``root`` relative to it.

    This keeps locations actionable after temporary workspaces have been removed.
    """
    return [
        replace(finding, path=Path(finding.path).relative_to(root).as_posix())
        if finding.path and Path(finding.path).is_relative_to(root)
        else finding
        for finding in findings
    ]


def _recorder_figure_inputs(root: Path, recorder_inputs: Collection[str]) -> _FigureInputs:
    """Return the existing PDF figures recorded by a complete TeX build trace."""
    figures = tuple(
        root / name
        for name in sorted(
            {
                name
                for name in recorder_inputs
                if Path(name).suffix.lower() == ".pdf" and (root / name).is_file()
            }
        )
    )
    return _FigureInputs(figures, True)


async def _inspect_included_figures(
    context: _PdfCheckContext,
    source: AnalysedSource,
    main: str,
    *,
    recorder_inputs: Collection[str] | None = None,
) -> list[Finding]:
    """Apply the font and artwork policies to each included PDF figure of the build or source graph.

    When a complete build recorder trace (``recorder_inputs``) is supplied, it establishes
    the exact set of included PDF figures without inheriting unrelated source-graph
    uncertainties. Otherwise the literal source graph is used. At most
    ``MAX_FIGURE_INPUTS`` figures are inspected.

    Args:
        context: The checked PDF and what its groups share.
        source: The analysed source project.
        main: The main file.
        recorder_inputs: Project-relative inputs recorded by a complete TeX build, or
            ``None`` to fall back to the literal source graph.

    Returns:
        The scope findings, then the measured findings with source-relative paths.
    """
    settings, budget, runner, work = context.settings, context.budget, context.runner, context.work
    figure_fonts = figure_font_checks_enabled(settings.details)
    figure_artwork = artwork_checks_enabled(settings.figure_artwork)
    if not (figure_fonts or figure_artwork):
        return []
    if recorder_inputs is not None:
        paths, complete = await _read(
            budget, "included PDF recorder", _recorder_figure_inputs, source.root, recorder_inputs
        )
    else:
        paths, complete = await _read(budget, "included PDF graph", _figure_inputs, source)
    exhaustive = complete and len(paths) <= MAX_FIGURE_INPUTS
    inspected = paths[:MAX_FIGURE_INPUTS]
    findings = []
    if (
        figure_fonts
        and (scope := _font_scope_finding(main, paths, exhaustive=exhaustive)) is not None
    ):
        findings.append(scope)
    measured = await inspect_included_pdf_figures(
        inspected, work / "figures", runner, options=settings.details, budget=budget
    )
    if figure_artwork:
        if not exhaustive:
            findings.append(_artwork_scope_finding(main))
        measured.extend(
            await inspect_artwork_inputs(
                inspected,
                work / "artwork-inputs",
                runner,
                options=settings.figure_artwork,
                budget=budget,
            )
        )
    return [*findings, *_relative_to_source(measured, source.root)]


async def run_project_pdf_checks(  # noqa: PLR0913 - preserves standalone positional signature with explicit sessions
    pdf: Path,
    root: Path,
    main: str,
    work: Path,
    runner: CommandRunner,
    settings: PdfCheckSettings,
    budget: ResourceBudget,
    *,
    analysed: AnalysedSource | None = None,
    sessions: PdfJobSessions | None = None,
    recorder_inputs: Collection[str] | None = None,
) -> list[Finding]:
    """Inspect frozen PDF inputs; read source metadata only under shared admission.

    Args:
        pdf: The PDF built from the source project.
        root: The source project.
        main: The main file, relative to ``root``.
        work: The workspace of the checks.
        runner: Runs the PDF tools.
        settings: The options of every check group.
        budget: The shared resource budget.
        analysed: Shares the source analysis of the same root and main file with other
            checks; the metadata and figure groups share one either way.
        sessions: The job's PDF session registry, or ``None``.
        recorder_inputs: Project-relative inputs recorded by a complete TeX build trace,
            used to scope included PDF figure checks without source-graph uncertainty.

    Returns:
        The findings of every group.
    """
    context = _PdfCheckContext.of(pdf, work, runner, settings, budget, sessions)
    source = reuse_or_analyse(root, main, analysed)
    with context.run_scope():
        return await _run_groups(
            [
                partial(_inspect_pdf_details_with_source_metadata, context, source, main),
                partial(_inspect_pdf_privacy, context),
                partial(
                    _inspect_included_figures,
                    context,
                    source,
                    main,
                    recorder_inputs=recorder_inputs,
                ),
                partial(_inspect_pdf_artwork, context),
                partial(_inspect_pdf_structure, context),
            ],
            budget,
        )


def _source_only_findings(settings: PdfCheckSettings) -> list[Finding]:
    """Report the settings that need a source project as skipped.

    They are not failures, and a lone PDF gives no evidence for them.
    """
    source_only = []
    if settings.match_source_metadata:
        source_only.append((PdfRule.METADATA_AGREEMENT, "Source-to-PDF metadata comparison"))
    if figure_font_checks_enabled(settings.details):
        source_only.append((PdfRule.INCLUDED_FIGURE_FONTS, "Input-figure font inspection"))
    if artwork_checks_enabled(settings.figure_artwork):
        source_only.append((PdfRule.ARTWORK_INPUT_SCOPE, "Input-figure artwork inspection"))
    return [
        Finding(
            rule,
            f"{subject} requires a source project; not run for a standalone PDF.",
            severity="info",
            status="skipped",
        )
        for rule, subject in source_only
    ]


async def run_standalone_pdf_checks(
    pdf: Path,
    work: Path,
    runner: CommandRunner,
    settings: PdfCheckSettings,
    budget: ResourceBudget,
    reference: Path | None = None,
    *,
    previews: PdfPreviewCollector | None = None,
    sessions: PdfJobSessions | None = None,
) -> list[Finding]:
    """Run PDF-only constraints without implying that a source bundle was checked.

    Args:
        pdf: The PDF to check.
        work: The workspace of the checks.
        runner: Runs the PDF tools.
        settings: The options of every check group.
        budget: The shared resource budget.
        reference: A PDF to compare with, or ``None``.
        previews: Collects the comparison's previews, or ``None``.
        sessions: The job's PDF session registry, or ``None``.

    Returns:
        The findings of every group, then a skipped finding for each setting that needs a
        source project.
    """
    context = _PdfCheckContext.of(pdf, work, runner, settings, budget, sessions)
    with context.run_scope():
        findings = await _run_groups(
            [
                partial(_inspect_pdf_basics, context),
                partial(_inspect_pdf_details, context),
                partial(_inspect_pdf_privacy, context),
                partial(_compare_with_reference, context, reference, previews),
                partial(_inspect_pdf_artwork, context),
                partial(_inspect_pdf_structure, context),
            ],
            budget,
        )
    return [*findings, *_source_only_findings(settings)]
