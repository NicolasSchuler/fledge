"""One project's run: import, analysis, baseline, staged transformations and a verified package.

``run_document`` imports the input and selects its main file; ``DocumentRun`` carries
one selected document through its stages. Reporting (``task_reporting``), rebuilds
(``document_builds``), the final package verification (``package_verification``) and
main-file selection (``main_selection``) live in their own modules.
"""

from __future__ import annotations

from dataclasses import KW_ONLY, dataclass, field, replace
from pathlib import Path, PurePosixPath
from typing import TypeAlias, cast

from ..build.build_result import BuildResult
from ..build.engine_selection import choose_engine, read_engine_comment
from ..build.formatting import format_project
from ..build.tex_installation import ask_installation, identical_copies
from ..checks.pdf.comparison import COMPARISON_TOOLS
from ..checks.pdf.inventory import required_inspection_tools
from ..checks.submission.cross_doc_and_arxiv import external_document_aux_files_in_sources
from ..core.findings import Finding, has_blockers
from ..core.report import Outcome, Report
from ..core.settings import Settings
from ..tex.source_analysis import SourceAnalysis
from ..tex.source_resolution import InstalledInputs, installation_query
from ..transforms.figure_optimization import has_figure_optimizations, optimize_staged_figures
from .document_builds import PREPARED, TRANSFORMED, build_stage, repeat_baselines
from .document_tasks import (
    SourceTask,
    TaskName,
    baseline_build_task,
    baseline_pdf_tasks,
    compare_documents,
    source_analysis_tasks,
)
from .job_context import DocumentBackends, JobCommand, JobContext, import_input
from .job_report import is_blocked, job_outcome, record_findings
from .main_selection import select_main
from .package_inputs import (
    build_evidence,
    select_package_inputs,
    shipped_generated_files,
    shipped_generated_suffixes,
)
from .package_verification import PackageVerification, ShippedSources
from .publication import VerifiedPackage
from .review_policy import BASELINE_VERSUS_PREPARED_STAGE
from .scheduler import Scheduler, Task, TaskPayload, TaskResult
from .staging import (
    StagingBuildContext,
    apply_contents,
    flatten_sources,
    inline_bibliography_files,
    transform_sources,
    trees_identical,
)
from .task_reporting import InputSelection, PackageLayout, TaskReporter

_SELECT_SUBMISSION_INPUTS_STAGE = "select submission inputs"
# Rule names of the online checks all start with this; none means they never ran.
_ONLINE_RULE_PREFIX = "online."


_AnalysisTask: TypeAlias = SourceTask | Task[BuildResult] | Task[InputSelection]


def _retained_files(settings: Settings) -> set[str]:
    """Collect the files shipped although the build does not read them.

    Uses the requested (not check-filtered) settings: deselecting PKG104/PKG107
    removes their presence checks but never changes what the package contains.
    """
    return {
        *settings.package.include,
        *(name for name, _ in settings.submission_checks.required_deliverables),
        *(name for name, _ in settings.submission_checks.template_references),
    }


async def run_document(context: JobContext, report: Report) -> VerifiedPackage | None:
    """Inspect, check or prepare one project.

    The input is imported, a supplied reference PDF frozen and the main file selected
    before the document's stages run.

    Args:
        context: The job.
        report: The report that the run fills in.

    Returns:
        The package when it is ready to publish, otherwise ``None``.
    """
    request = context.request
    context.emit("Importing a separate project snapshot")
    imported = await import_input(context, report)
    reference = None
    if request.reference_pdf:
        reference = await context.thread_operation(
            "snapshot supplied PDF",
            context.runner.freeze_input,
            request.reference_pdf,
            context.work / "reference-input",
        )
    main = report.main = await select_main(context, report, imported.root)
    run = DocumentRun(
        context,
        report,
        imported=imported.root,
        reference=reference,
        main=main,
        retained=_retained_files(request.settings),
    )
    return await run.run()


@dataclass(slots=True)
class DocumentRun:
    """The changing state of one document's run; each stage is a method.

    Attributes:
        context: The job.
        report: The report that the run fills in.
        imported: The imported project, which the baseline builds and which input
            selection copies from.
        reference: The frozen copy of a supplied reference PDF, or ``None``.
        main: The selected main file; ``None`` when no main could be selected.
        retained: The files shipped although the build does not read them.
        completed: Every finished task's result, by task name, in the one place that tasks
            and stages read it from.
        reporter: Records task results, builds and inventories in ``report``.
        scheduler: Runs the tasks within the job's budget.
        verification: Packages the shipped sources and verifies the package.
    """

    context: JobContext
    report: Report
    _: KW_ONLY
    imported: Path
    reference: Path | None
    main: str | None
    retained: set[str]
    completed: dict[str, TaskResult[TaskPayload]] = field(default_factory=dict)
    reporter: TaskReporter = field(init=False)
    scheduler: Scheduler = field(init=False)
    verification: PackageVerification = field(init=False)

    def __post_init__(self) -> None:
        self.reporter = TaskReporter(
            self.report,
            self.settings,
            source_root=self.imported,
            main=self.main,
            document_name=self.context.request.document_name,
        )
        self.scheduler = Scheduler(self.context.budget, self.context.emit, self._on_result)
        self.verification = PackageVerification(
            self.context, self.reporter, self.scheduler, self.completed, self.reference
        )

    @property
    def settings(self) -> Settings:
        """The job's settings."""
        return self.context.settings

    @property
    def command(self) -> JobCommand:
        """The command the job runs."""
        return self.context.request.command

    def _on_result(self, result: TaskResult[TaskPayload]) -> None:
        """Keep a finished task's result and let the reporter collect it."""
        self.completed[result.name] = result
        self.reporter.collect(result)

    def _analysis_snapshot(self) -> Path:
        """Return the selected preparation inputs once their selection succeeded, else the import.

        The selection exists only for ``prepare``.
        """
        selection = self.completed.get(TaskName.SELECT_PREPARATION_INPUTS)
        if selection is not None and selection.succeeded:
            assert isinstance(selection.value, InputSelection)
            return selection.value.root
        return self.imported

    def _baseline_build(self) -> BuildResult:
        """Return the result of the baseline build task."""
        return cast("BuildResult", self.completed[TaskName.BASELINE_BUILD].value)

    def _baseline_pdf(self) -> Path:
        """Return the PDF of the baseline build, for tasks that start only after it succeeded."""
        pdf = self._baseline_build().pdf
        # Dependents start only after the baseline build succeeded with a PDF.
        assert pdf is not None
        return pdf

    async def run(self) -> VerifiedPackage | None:
        """Run the document's stages, once the TeX installation has said which inputs it holds.

        Returns:
            The package when preparation verified one, otherwise ``None``.
        """
        installed = await self._ask_installation()
        if installed is not None:
            self.context = replace(self.context, installed_inputs=installed)
            self.verification = replace(self.verification, context=self.context)
        return await self._run_stages()

    async def _ask_installation(self) -> InstalledInputs | None:
        r"""Ask the TeX installation about missing input names and the project's own classes.

        Returns:
            Its answer, an unanswered one when it cannot answer, or ``None`` when no name is
            missing and the project has no class or package file.
        """
        if self.main is None:
            return None
        query = await self.context.thread_operation(
            "installation input names", installation_query, self.imported
        )
        if not query.candidates and not query.packages:
            return None
        self.context.emit(
            f"Looking up {len(query.candidates)} missing input file(s) and "
            f"{len(query.packages)} class or package file(s) in the TeX installation"
        )
        work = self.context.work / "installation-lookup"
        answer = await self.context.backends.ask_installation(
            [*query.candidates, *query.packages], work, self.context.runner
        )
        if answer is None or not answer.answered or not query.packages:
            return answer
        identical = await self.context.thread_operation(
            "installed package copies",
            identical_copies,
            self.imported,
            query.packages,
            answer.found,
        )
        return replace(answer, identical=identical)

    async def _run_stages(self) -> VerifiedPackage | None:
        """Run the document's stages.

        Returns:
            The package when preparation verified one, otherwise ``None``.
        """
        report, settings = self.report, self.settings
        self._warm_pdf_tool_probes()
        await self.scheduler.execute(self._analysis_tasks())
        # Later stages read other trees; free the graphs the analysis tasks shared.
        self.context.sources.clear()
        if self.command is JobCommand.INSPECT:
            report.scope = "source and bibliography checks; compilation and PDF checks not run"
            report.outcome = job_outcome(report, settings)
            return None
        report.scope = "selected source, bibliography, privacy, isolated build and PDF checks"
        baseline = self.completed.get(TaskName.BASELINE_BUILD)
        if baseline is None or not baseline.succeeded or self.main is None:
            self._stop()
            return None
        if settings.workflow.baseline_runs > 1 and not is_blocked(report, settings):
            await repeat_baselines(
                self.context, self.reporter, self.imported, self.main, self._baseline_pdf()
            )
        if self.command is JobCommand.CHECK or is_blocked(report, settings):
            report.outcome = job_outcome(report, settings)
            self._note_online_checks_not_reached()
            return None
        return await self._prepare(self._baseline_build(), self.main)

    def _warm_pdf_tool_probes(self) -> None:
        """Start probing the PDF tools' versions now, while the baseline builds.

        The probes need no PDF, so they overlap the build instead of delaying the first
        measurement of each tool. Nothing is probed for ``inspect``, without a main file or
        when the job's builds and PDF checks are replaced by controlled ones, which never
        start a tool.
        """
        if (
            self.command is JobCommand.INSPECT
            or self.main is None
            or replace(self.context.backends, ask_installation=ask_installation)
            != DocumentBackends()
        ):
            return
        sessions = self.context.pdf_sessions
        if sessions is None:
            return
        tools = required_inspection_tools()
        if self.command is JobCommand.PREPARE and not self.context.request.dry_run:
            tools |= COMPARISON_TOOLS
        sessions.warm_tool_probes(tools)

    def _stop(self) -> None:
        """End the run without a package: blocked, with a note on online checks never reached."""
        self.report.outcome = Outcome.BLOCKED
        self._note_online_checks_not_reached()

    def _analysis_tasks(self) -> list[_AnalysisTask]:
        """Build the source, bibliography, privacy, baseline build and baseline PDF tasks.

        Without a main file, or for ``inspect``, only the source tasks run. For
        ``prepare``, the preparation inputs are selected after the baseline build, and the
        other checks wait for that selection.
        """
        sources = source_analysis_tasks(self.context, self._analysis_snapshot, self.main)
        if self.main is None or self.command is JobCommand.INSPECT:
            return list(sources)
        baseline = baseline_build_task(self.context, self.imported, self.main)
        checks: list[SourceTask] = [
            *sources,
            *baseline_pdf_tasks(
                self.context,
                self._baseline_build,
                self._baseline_pdf,
                self._analysis_snapshot,
                self.main,
                self.reference,
            ),
        ]
        if self.command is not JobCommand.PREPARE:
            return [baseline, *checks]
        main = self.main
        selection = Task.composite(
            TaskName.SELECT_PREPARATION_INPUTS,
            lambda: self._select_preparation_inputs(main),
            needs_success_of=(TaskName.BASELINE_BUILD,),
            is_success=lambda selected: not has_blockers(selected.findings),
        )
        # Wait for selection, but still analyze the full snapshot if it fails.
        waiting: list[SourceTask] = [
            replace(task, waits_for=(*task.waits_for, TaskName.SELECT_PREPARATION_INPUTS))
            for task in checks
        ]
        return [baseline, *waiting, selection]

    async def _select_preparation_inputs(self, main: str) -> InputSelection:
        """Copy the inputs the baseline build read, and the retained files, for preparation.

        Returns:
            The selected inputs under ``selected-inputs`` in the work directory, with the
            selection's changes, findings and inventory.
        """
        destination = self.context.work / "selected-inputs"
        baseline = self._baseline_build()
        selected = await self.context.thread_operation(
            "select preparation inputs",
            select_package_inputs,
            self.imported,
            destination,
            main,
            # Absent evidence (None) is a blocking diagnostic in select_package_inputs.
            build_evidence(
                baseline,
                self.retained | inline_bibliography_files(self.settings),
                self._shipped_suffixes(),
            ),
            installed=self.context.installed_inputs,
        )
        return InputSelection(destination, *selected)

    def _shipped_suffixes(self) -> frozenset[str]:
        """Return the suffixes of the generated files the package carries from its build."""
        return shipped_generated_suffixes(
            venue_runs_bibliography_tools=self.settings.bbl_checks.venue_runs_bibliography_tools
        )

    async def _prepare(self, baseline: BuildResult, main: str) -> VerifiedPackage | None:
        """Transform, ship and verify the document.

        A dry run stops after the transformations with a planned outcome.

        Args:
            baseline: The baseline build.
            main: The main file.

        Returns:
            The verified package, or ``None`` after stopping or for a dry run.
        """
        report = self.report
        prepared = await self._stage_transformations(baseline, main)
        if prepared is None:
            self._stop()
            return None
        if self.context.request.dry_run:
            self.reporter.record_inventory("proposed")
            report.scope = (
                "preparation plan; baseline inputs selected and transformations previewed; "
                "final input selection, layout and bundle not verified"
            )
            report.outcome = Outcome.PLANNED
            return None
        shipped = await self._ship(prepared, main)
        if shipped is None:
            self._stop()
            return None
        package = await self.verification.package_and_verify(shipped)
        if package is None:
            self._stop()
            return None
        report.outcome = job_outcome(report, self.settings)
        return package

    async def _stage_transformations(self, baseline: BuildResult, main: str) -> Path | None:
        """Apply the selected transformations and formatting to a staging copy.

        Formatting is applied only while nothing blocks, and only when it found no
        blocking problem.

        Args:
            baseline: The baseline build, whose recorded inputs count as dependencies.
            main: The main file.

        Returns:
            The staging copy, or ``None`` when the report is blocked.
        """
        context, settings, report = self.context, self.settings, self.report
        context.emit("Planning and applying selected transformations in staging")
        snapshot = self._analysis_snapshot()
        dependencies = set(baseline.recorder_project_inputs)
        analysis = self.completed[TaskName.SOURCE_CHECKS].value
        if isinstance(analysis, SourceAnalysis):
            dependencies.update(analysis.dependencies)
        self.retained.update(
            external_document_aux_files_in_sources(snapshot, dependencies | {main})
        )
        if settings.source_transforms.emit_arxiv_readme:
            self.retained.add("00README.json")
        resolved_engine = choose_engine(
            settings.engine, read_engine_comment(snapshot / main)
        ).engine
        bib_rec = baseline.tools.bibliography
        observed_citations = (
            bib_rec.evidence.observed_citations
            if bib_rec is not None
            and not bib_rec.evidence.uncertainty
            and bib_rec.evidence.control_files
            else None
        )
        observed_nocite_all = (
            bib_rec.evidence.observed_nocite_all
            if observed_citations is not None and bib_rec is not None
            else False
        )
        transformed = await context.thread_operation(
            "transform sources",
            transform_sources,
            snapshot,
            context.work,
            main,
            settings,
            dependencies,
            self.retained,
            installed=context.installed_inputs,
            build_context=StagingBuildContext(
                observed_citations=observed_citations,
                observed_nocite_all=observed_nocite_all,
                resolved_engine=resolved_engine,
            ),
        )
        report.changes.extend(transformed.changes)
        report.findings.extend(transformed.findings)
        prepared = transformed.prepared
        if has_figure_optimizations(settings.source_transforms) and not is_blocked(
            report, settings
        ):
            fig_opt = await optimize_staged_figures(
                prepared,
                context.work / "figure-opt",
                main,
                settings.source_transforms,
                context.runner,
            )
            report.changes.extend(fig_opt.changes)
            report.findings.extend(fig_opt.findings)
        if settings.apply_formatting and not is_blocked(report, settings):
            formatted = await format_project(
                prepared,
                context.work / "format-prepare",
                context.runner,
                settings.formatting_options,
                budget=context.budget,
                config_source=self.imported,
            )
            report.tools.update(formatted.tools)
            report.findings.extend(
                finding for finding in formatted.findings if finding.rule != "source.formatting"
            )
            report.changes.extend(formatted.changes)
            if not has_blockers(formatted.findings):
                await context.thread_operation(
                    "apply formatting",
                    apply_contents,
                    prepared,
                    formatted.contents,
                    originals=formatted.originals,
                )
        return None if is_blocked(report, settings) else prepared

    async def _transformed_build(self, prepared: Path, main: str) -> BuildResult | None:
        """Rebuild the staged sources, unless staging changed nothing and the baseline stands in.

        When the staged copy is byte for byte the tree it was copied from, the transformed
        build would repeat the baseline build on the same sources, so its result is the
        baseline's: the evidence, the PDF and the generated files carry over, and the stage
        is recorded as skipped. The archive rebuild still runs and still has to match, which
        is what proves that the shipped files suffice. Any change, or a baseline without
        complete dependency evidence, builds as usual.

        Args:
            prepared: The staging copy.
            main: The main file.

        Returns:
            The build result, or ``None`` when the build failed or produced no PDF.
        """
        context = self.context
        baseline = self._baseline_build()
        if (
            baseline.success
            and baseline.pdf is not None
            and baseline.submission_inputs is not None
            and await context.thread_operation(
                "compare staged sources",
                trees_identical,
                self._analysis_snapshot(),
                prepared,
            )
        ):
            context.emit("Staging changed nothing: the baseline build is reused")
            self.report.stages.append(
                {
                    "name": TRANSFORMED.label,
                    "status": "skipped",
                    "elapsed_seconds": 0.0,
                    "queue_seconds": 0.0,
                }
            )
            return baseline
        staged = await build_stage(context, self.reporter, prepared, main, TRANSFORMED)
        return staged if staged.success and staged.pdf is not None else None

    async def _compare_with_baseline(self, pdf: Path) -> None:
        """Compare the prepared document's PDF with the baseline PDF and record the findings.

        A prepared PDF that is the baseline PDF itself (the transformed rebuild was skipped
        and the layout is preserved) is not compared with itself.

        Args:
            pdf: The PDF of the build that matches the shipped sources.
        """
        if pdf == self._baseline_pdf():
            return
        record_findings(
            self.report,
            await compare_documents(
                self.context,
                self._baseline_pdf(),
                pdf,
                "compare-prepared",
                BASELINE_VERSUS_PREPARED_STAGE,
                options=self.settings.workflow.comparison,
            ),
            BASELINE_VERSUS_PREPARED_STAGE,
        )

    async def _ship(self, prepared: Path, main: str) -> ShippedSources | None:
        """Rebuild staging, select the shipped inputs, flatten and compare with the baseline.

        A flat layout is rebuilt once more from the flattened sources before the
        comparison.

        Args:
            prepared: The staging copy.
            main: The main file.

        Returns:
            The shipped sources, or ``None`` when a build failed or the report is blocked.
        """
        context, settings, report = self.context, self.settings, self.report
        staged = await self._transformed_build(prepared, main)
        if staged is None:
            return None
        context.emit("Selecting the transformed document's inputs for submission")
        shipment = context.work / "shipment"
        evidence = build_evidence(staged, self.retained, self._shipped_suffixes())
        selected = await context.thread_operation(
            "select submission inputs",
            select_package_inputs,
            prepared,
            shipment,
            main,
            evidence,
            installed=context.installed_inputs,
        )
        # The archive rebuild runs without the tools whose files the package carries, which
        # proves that the shipped files suffice.
        kept_generated = frozenset(
            PurePosixPath(name).suffix for name in shipped_generated_files(main, evidence)
        )
        self.reporter.record_selection(selected, _SELECT_SUBMISSION_INPUTS_STAGE)
        if is_blocked(report, settings):
            return None
        flattened = await context.thread_operation(
            "flatten selected inputs",
            flatten_sources,
            shipment,
            context.work,
            main,
            settings,
            installed=context.installed_inputs,
        )
        report.changes.extend(flattened.changes)
        report.findings.extend(flattened.findings)
        blocked = is_blocked(report, settings)
        layout = PackageLayout(flattened.root, flattened.path_mapping)
        self.reporter.record_inventory("incomplete" if blocked else "prepared", layout)
        if blocked:
            return None
        build = staged
        if settings.layout == "flat":
            build = await build_stage(
                context, self.reporter, flattened.root, flattened.main, PREPARED
            )
        pdf = build.pdf
        if not build.success or pdf is None:
            return None
        await self._compare_with_baseline(pdf)
        if is_blocked(report, settings):
            return None
        return ShippedSources(
            flattened.root, flattened.main, pdf, flattened.path_mapping, kept_generated
        )

    def _note_online_checks_not_reached(self) -> None:
        """Say when selected online checks never ran because the final extraction was not reached.

        Selected online checks run on the final extraction. Nothing is noted outside a
        preparation that is not a dry run, when online checks are off or none is selected,
        or when an online check already reported.
        """
        options, request = self.settings.online_checks, self.context.request
        if not options.online or request.command is not JobCommand.PREPARE or request.dry_run:
            return
        if any(finding.rule.startswith(_ONLINE_RULE_PREFIX) for finding in self.report.findings):
            return
        if not options.selected_rules:
            return
        self.report.findings.append(
            Finding(
                "online.not_reached",
                "Selected online checks run on the final archive extraction and were not run "
                "because preparation stopped earlier.",
                severity="info",
                status="skipped",
                suggestion="Resolve the blocking findings, or run `fledge check --online` "
                "for online evidence on the original sources.",
            )
        )
