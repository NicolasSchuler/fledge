"""The request, settings and resources every stage of one job shares.

Report bookkeeping lives in ``job_report`` and choosing the main file in
``main_selection``; this module holds only what every stage reads or calls.
"""

from __future__ import annotations

import inspect
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field, replace
from enum import StrEnum
from pathlib import Path
from typing import ParamSpec, Protocol, TypeVar, Unpack

from ..build.build_result import BuildResult
from ..build.latexmk_build import BuildOptions, build_project
from ..build.tex_installation import (
    InstallationCache as InstallationCache,
)
from ..build.tex_installation import (
    ask_installation,
)
from ..checks.online.http_session import OnlineRequestBudget
from ..checks.pdf.comparison import compare_pdfs
from ..checks.pdf.inventory import PdfInspectionOptions, inspect_pdf_inventory
from ..checks.pdf.job_sessions import PdfJobSessions
from ..checks.pdf.tools import SharedPdfSession
from ..core.cancellation import run_in_thread
from ..core.errors import PreparationError
from ..core.findings import Finding
from ..core.options.workflow_options import ComparisonOptions
from ..core.pdf_previews import PdfPreviewCollector, PdfPreviewStore
from ..core.report import Report
from ..core.resource_budget import ResourceBudget
from ..core.setting_choices import EngineSetting
from ..core.settings import Settings
from ..runtime.command_runner import CommandRunner
from ..runtime.runner import ToolRunner
from ..tex.analysed_source import AnalysedSource, AnalysedSourceCache
from ..tex.source_resolution import InstalledInputs
from ..workspace.import_budget import ImportLimits
from ..workspace.project import ImportedProject, import_project
from .pdf_pipeline import PdfCheckSettings
from .progress import JobProgress

P = ParamSpec("P")
R = TypeVar("R")


class JobCommand(StrEnum):
    """The job an interface requests; each value is the command name in reports.

    Attributes:
        INSPECT: Check sources and bibliography without running TeX.
        CHECK: Build the PDF and check the sources and the PDF.
        PREPARE: Create a verified submission copy of the paper.
        BIBLIOGRAPHY: Bibliography checks, named ``bib``.
        FORMAT: Check tex-fmt formatting without changing any file, named ``fmt``.
        PDF: Check a PDF without its source project.
    """

    INSPECT = "inspect"
    CHECK = "check"
    PREPARE = "prepare"
    BIBLIOGRAPHY = "bib"
    FORMAT = "fmt"
    PDF = "pdf"


# Commands that run the source workflow on one or more selected documents.
DOCUMENT_COMMANDS = frozenset({JobCommand.INSPECT, JobCommand.CHECK, JobCommand.PREPARE})
# Commands that can export page previews, and so need a directory to save them in.
PREVIEW_COMMANDS = frozenset({JobCommand.CHECK, JobCommand.PDF, JobCommand.PREPARE})


@dataclass(frozen=True, slots=True)
class JobRequest:
    """What an interface asks of one job: the command, its input, settings and destinations.

    Construction raises ``PreparationError`` when the command is unknown; interfaces may
    pass the command's string value, which construction converts.

    Attributes:
        command: The job to run.
        source: The input the job reads: a project, or the PDF of a standalone PDF check.
        settings: The settings of the job.
        output: The directory a ``prepare`` job publishes to, or ``None``.
        dry_run: Whether a ``prepare`` job only plans its changes and publishes nothing.
        reference_pdf: A supplied PDF to compare the built or inspected PDF with, or
            ``None``.
        preview_output: The directory that receives page previews, or ``None``.
        pdf_previews: The store that collects page previews, or ``None`` when no previews
            were requested.
        document_name: The configured name of the document when the request is one
            document of a multi-document job, else ``None``.
        force: Whether an output or preview directory that Fledge published earlier may be
            replaced, once the new run has succeeded.
        settings_file: The settings file that ``settings`` were read from, or ``None``.
            The source identity-term scan leaves it out while it lies in the input folder
            and does not ship: it lists the terms, so it would always match them.
    """

    command: JobCommand
    source: Path
    settings: Settings
    output: Path | None = None
    dry_run: bool = False
    reference_pdf: Path | None = None
    preview_output: Path | None = None
    pdf_previews: PdfPreviewStore | None = None
    document_name: str | None = None
    force: bool = False
    settings_file: Path | None = None

    def __post_init__(self) -> None:
        # Interfaces may pass the command's string value; an unknown one fails up front.
        try:
            command = JobCommand(self.command)
        except ValueError as error:
            raise PreparationError(f"Unknown job command: {self.command}") from error
        object.__setattr__(self, "command", command)


class BuildBackend(Protocol):
    """Builds one LaTeX document in an isolated workspace."""

    def __call__(
        self,
        source: Path,
        main: str,
        work: Path,
        engine: EngineSetting,
        runner: ToolRunner,
        **options: Unpack[BuildOptions],
    ) -> Awaitable[BuildResult]:
        """Build ``main`` from ``source`` in ``work`` using ``engine`` and ``runner``."""
        ...


class PdfInspector(Protocol):
    """Measures one PDF and evaluates its configured acceptance constraints."""

    def __call__(
        self,
        pdf: Path,
        work: Path,
        runner: CommandRunner,
        max_pages: int | None = None,
        *,
        options: PdfInspectionOptions | None = None,
        budget: ResourceBudget | None = None,
        session: SharedPdfSession | None = None,
        sessions: PdfJobSessions | None = None,
    ) -> Awaitable[list[Finding]]:
        """Inspect ``pdf`` in ``work`` using ``runner``."""
        ...


class PdfComparator(Protocol):
    """Compares two PDFs by page count, text and render."""

    def __call__(
        self,
        left: Path,
        right: Path,
        work: Path,
        runner: CommandRunner,
        *,
        budget: ResourceBudget | None = None,
        options: ComparisonOptions | None = None,
        previews: PdfPreviewCollector | None = None,
        sessions: PdfJobSessions | None = None,
    ) -> Awaitable[list[Finding]]:
        """Compare ``left`` with ``right`` in ``work`` using ``runner``."""
        ...


class InstallationLookup(Protocol):
    """Asks the TeX installation which bare input and package names it holds."""

    def __call__(
        self,
        names: Sequence[str],
        work: Path,
        runner: CommandRunner,
    ) -> Awaitable[InstalledInputs | None]:
        """Resolve ``names`` against the TeX installation using ``work`` and ``runner``."""
        ...


def _supports_sessions(callback: Callable[..., object]) -> bool:
    """Determine once whether an older PDF backend accepts shared job sessions."""
    try:
        parameters = inspect.signature(callback).parameters
    except (TypeError, ValueError):
        return False
    return any(
        param.kind == inspect.Parameter.VAR_KEYWORD
        or (
            param.name == "sessions"
            and param.kind
            in {inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.KEYWORD_ONLY}
        )
        for param in parameters.values()
    )


@dataclass(frozen=True, slots=True)
class DocumentBackends:
    """The tool-driven operations a document's tasks call; the defaults run the real tools.

    This is the injection point for the slow tool-driven operations of a document job:
    building a document, inspecting a PDF, comparing two PDFs and querying the TeX
    installation. Each takes and returns what the function it defaults to does, so a
    controlled replacement needs no patching of module globals. ``run_job`` accepts one
    and hands it to every stage and document of the job.

    Attributes:
        build: Builds a document; defaults to :func:`build_project`.
        inspect_pdf: Inspects a built PDF. Final inspection must report a passed
            ``pdf.pages`` finding. Defaults to :func:`inspect_pdf_inventory`.
        compare_pdfs: Compares two PDFs. Return one complete finding per dimension
            (``compare.page_count``, ``compare.text``, ``compare.rendering``), marking a
            measured difference as a failed error. Defaults to :func:`compare_pdfs`.
        inspector_sessions: Whether the inspector accepts the shared session registry.
        comparator_sessions: Whether the comparator accepts the shared session registry.
        ask_installation: Queries the TeX installation for bare inputs and packages;
            defaults to :func:`ask_installation`.
    """

    build: BuildBackend = build_project
    inspect_pdf: PdfInspector = inspect_pdf_inventory
    compare_pdfs: PdfComparator = compare_pdfs
    ask_installation: InstallationLookup = ask_installation
    inspector_sessions: bool = field(init=False, repr=False)
    comparator_sessions: bool = field(init=False, repr=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "inspector_sessions", _supports_sessions(self.inspect_pdf))
        object.__setattr__(self, "comparator_sessions", _supports_sessions(self.compare_pdfs))


@dataclass(frozen=True, slots=True)
class JobContext:
    """What every stage of one job reads.

    A document of a multi-document job has its own context and so its own analyses.

    Attributes:
        request: The request the job runs.
        settings: The effective settings.
        work: The job's private working directory.
        runner: The restricted tool runner of the job.
        budget: The resource budget that leases are taken from.
        emit: Reports a progress message.
        sources: The source analysis of each project root the job's checks read, so that
            checks of the same sources share one graph.
        backends: The operations that drive real tools.
        pdf_sessions: The job's shared PDF session and digest registry, or ``None``.
        online_requests: The request counter shared by all documents of this job.
        installed_inputs: What the TeX installation said about bare input names and
            bundled classes, or ``None`` when it was not asked.
    """

    request: JobRequest
    settings: Settings
    work: Path
    runner: ToolRunner
    budget: ResourceBudget
    emit: JobProgress = field(default_factory=JobProgress)
    sources: AnalysedSourceCache = field(default_factory=AnalysedSourceCache)
    backends: DocumentBackends = field(default_factory=DocumentBackends)
    pdf_sessions: PdfJobSessions | None = None
    installed_inputs: InstalledInputs | None = None
    online_requests: OnlineRequestBudget = field(default_factory=OnlineRequestBudget)

    def analysis(self, root: Path, main: str | None) -> AnalysedSource:
        """Share a source analysis keyed by the tree, main file and installed inputs."""
        return self.sources.get(root, main, installed=self.installed_inputs)

    async def thread_operation(
        self, name: str, function: Callable[P, R], /, *args: P.args, **kwargs: P.kwargs
    ) -> R:
        """Run a blocking reader or writer in a worker thread under a default lease.

        Args:
            name: The name of the lease, which also names the operation.
            function: The blocking function to run.
            *args: The positional arguments of ``function``.
            **kwargs: The keyword arguments of ``function``.

        Returns:
            What ``function`` returns.
        """
        async with self.budget.lease(name):
            return await run_in_thread(function, *args, **kwargs)

    @property
    def preview_serial(self) -> bool:
        """Whether comparisons must run one at a time.

        Comparisons that collect previews share one store, so they cannot overlap.
        """
        return self.request.pdf_previews is not None

    def previews(self, stage: str) -> PdfPreviewCollector | None:
        """Open a preview collector for one PDF comparison when previews were requested.

        Args:
            stage: The comparison the previews belong to.

        Returns:
            The collector, labelled with the document name, or ``None`` when no previews
            were requested.
        """
        store = self.request.pdf_previews
        return None if store is None else store.for_comparison(stage, self.request.document_name)


def pdf_check_settings(settings: Settings) -> PdfCheckSettings:
    """Gather the options of the configured PDF checks from the settings.

    Identity terms reach the PDF privacy check only while ``PRV002`` is enabled.

    Args:
        settings: The effective settings.

    Returns:
        The options of the PDF check pipeline.
    """
    privacy = settings.submission_checks
    if not settings.checks.enabled("PRV002"):
        # Source and rendered-PDF identity policies share terms but have separate codes.
        privacy = replace(privacy, identity_terms=())
    return PdfCheckSettings(
        max_pages=settings.max_pages,
        inspection=settings.pdf,
        details=settings.pdf_checks,
        rendered_artwork=settings.rendered_pdf_artwork,
        figure_artwork=settings.included_figure_artwork,
        structure=settings.structure_checks,
        privacy=privacy,
        match_source_metadata=settings.match_source_pdf_metadata,
    )


async def import_input(
    context: JobContext,
    report: Report,
    *,
    operation: str = "import project",
    directory: str = "import",
) -> ImportedProject:
    """Import a separate snapshot of the input; its findings and changes enter the report.

    Args:
        context: The job context, whose request names the input and whose settings bound
            the import.
        report: The report that receives the import's findings and changes.
        operation: The name of the lease the import runs under.
        directory: The folder under the job's working directory that receives the snapshot.

    Returns:
        The imported project.
    """
    imported = await context.thread_operation(
        operation,
        import_project,
        context.request.source,
        context.work / directory,
        ImportLimits.from_settings(context.settings),
    )
    report.findings.extend(imported.findings)
    report.changes.extend(imported.changes)
    return imported
