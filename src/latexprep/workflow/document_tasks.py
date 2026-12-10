"""Scheduled tasks of one document and the build and comparison adapters they share.

Builders return tasks for the source analysis, the baseline build and its PDF
checks, and the final verification of a fresh archive extraction. Paths that
are only known once a prerequisite finished are read when the task starts.
"""

from __future__ import annotations

import inspect
from collections.abc import Awaitable, Callable, Collection, Mapping
from dataclasses import dataclass, replace
from enum import StrEnum
from pathlib import Path
from typing import Any, NamedTuple, TypeAlias

from ..build.build_result import BuildResult
from ..build.engine_selection import choose_engine, read_engine_comment
from ..build.latexmk_build import SELECTABLE_BUILD_ERRORS, BuildOptions
from ..checks.bibliography.checks import check_bibliography_coverage_and_fields
from ..checks.bibliography.integrity import check_bibliography_integrity
from ..checks.build.build_checks import check_local_package_shadows
from ..checks.manuscript.author_records import check_author_records
from ..checks.manuscript.constraints import check_manuscript_constraints
from ..checks.manuscript.structure_checks import check_manuscript_structure
from ..checks.online.checks import OnlineProseContext, check_online_references
from ..checks.style.suggestions import STYLE_CODES, style_suggestions
from ..checks.submission.bundle_checks import BuiltPdfRole, check_bundle_policies
from ..checks.submission.generated_file_checks import never_created_findings
from ..checks.submission.image_metadata import check_image_metadata
from ..checks.submission.readiness_checks import check_submission_readiness
from ..core.cancellation import run_in_thread
from ..core.check_selection import CheckSelection, suggestion_selected
from ..core.errors import PreparationError
from ..core.findings import Finding
from ..core.options.manuscript_check_options import ManuscriptCheckOptions
from ..core.options.submission_options import SubmissionOptions
from ..core.options.workflow_options import ComparisonOptions
from ..core.resource_budget import ResourceClass
from ..core.setting_choices import Engine
from ..core.settings import Settings
from ..tex.analysed_source import AnalysedSource, reuse_or_analyse
from ..tex.source_analysis import SourceAnalysis, analyze_sources
from .job_context import JobCommand, JobContext, pdf_check_settings
from .optional_tool_tasks import optional_tool_tasks
from .package_inputs import unshipped_settings_file
from .pdf_pipeline import run_project_pdf_checks
from .scheduler import Task


class TaskName(StrEnum):
    """Scheduled job tasks; each value is also the stage name in reports.

    Attributes:
        SOURCE_CHECKS: The source analysis.
        BIBLIOGRAPHY_CHECKS: The bibliography integrity checks.
        BIBLIOGRAPHY_COVERAGE: The bibliography coverage and field checks.
        MANUSCRIPT_DETAILS: The manuscript policy checks.
        STYLE_SUGGESTIONS: The optional ``STY`` style suggestions, scheduled only when
            at least one style suggestion code is explicitly selected.
        IMAGE_METADATA_PRIVACY: The image metadata privacy check.
        AUTHOR_FIELDS: The per-author field checks.
        SOURCE_SUBMISSION_CHECKS: The privacy and bundle checks of the original sources.
        ONLINE_REFERENCES: The online reference checks of the original sources.
        MANUSCRIPT_CHECKS: The manuscript checks, which need a selected main file.
        SUBMISSION_READINESS: The submission-readiness advisories.
        CHKTEX_LINT: The optional chktex lint, which runs only when CHK001 is selected.
        BASELINE_BUILD: The build of the unchanged sources.
        BASELINE_CONFIGURED_PDF_CHECKS: The configured PDF checks of the baseline PDF.
        BASELINE_PACKAGE_SHADOWS: The local package shadow check of the baseline build.
        BASELINE_PDF_INSPECTION: The inspection of the baseline PDF.
        REFERENCE_VERSUS_BASELINE: The comparison of the supplied PDF with the baseline.
        SELECT_PREPARATION_INPUTS: The selection of the inputs that preparation copies.
        FINAL_SOURCE_CHECKS: The source checks of the fresh archive extraction.
        FINAL_ONLINE_REFERENCES: The online reference checks of the fresh extraction.
        PREPARED_VERSUS_ARCHIVE: The comparison of the prepared PDF with the PDF rebuilt
            from the archive.
        FINAL_PDF_INSPECTION: The inspection of the rebuilt PDF.
        FINAL_CONFIGURED_PDF_CHECKS: The configured PDF checks of the rebuilt PDF.
        FINAL_SUBMISSION_CHECKS: The submission checks of the fresh extraction.
        REFERENCE_VERSUS_ARCHIVE: The comparison of the supplied PDF with the rebuilt PDF.
    """

    SOURCE_CHECKS = "source checks"
    BIBLIOGRAPHY_CHECKS = "bibliography checks"
    BIBLIOGRAPHY_COVERAGE = "bibliography coverage and fields"
    MANUSCRIPT_DETAILS = "manuscript details"
    STYLE_SUGGESTIONS = "style suggestions"
    IMAGE_METADATA_PRIVACY = "image metadata privacy"
    AUTHOR_FIELDS = "per-author fields"
    SOURCE_SUBMISSION_CHECKS = "source privacy and bundle checks"
    ONLINE_REFERENCES = "online reference checks"
    MANUSCRIPT_CHECKS = "manuscript checks"
    SUBMISSION_READINESS = "submission readiness"
    CHKTEX_LINT = "chktex lint"
    BASELINE_BUILD = "baseline build"
    BASELINE_CONFIGURED_PDF_CHECKS = "baseline configured PDF checks"
    BASELINE_PACKAGE_SHADOWS = "baseline local package shadows"
    BASELINE_PDF_INSPECTION = "baseline PDF inspection"
    REFERENCE_VERSUS_BASELINE = "supplied PDF versus baseline"
    SELECT_PREPARATION_INPUTS = "select preparation inputs"
    FINAL_SOURCE_CHECKS = "final source checks"
    FINAL_ONLINE_REFERENCES = "final online reference checks"
    PREPARED_VERSUS_ARCHIVE = "prepared versus archive rebuild"
    FINAL_PDF_INSPECTION = "final PDF inspection"
    FINAL_CONFIGURED_PDF_CHECKS = "final configured PDF checks"
    FINAL_SUBMISSION_CHECKS = "final submission checks"
    REFERENCE_VERSUS_ARCHIVE = "supplied PDF versus archive rebuild"


# The stage name of the baseline build in reports, whether the build finished or crashed,
# so that reports and review decisions see one name for it.
BASELINE_STAGE = "baseline"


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


def _accepts_keyword(callback: object, name: str) -> bool:
    """Return whether ``callback`` accepts keyword argument ``name`` or ``**kwargs``."""
    target = getattr(callback, "side_effect", None)
    inspected = target if callable(target) else callback
    try:
        signature = inspect.signature(inspected)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return False
    return any(
        parameter.kind is inspect.Parameter.VAR_KEYWORD
        or (
            parameter.name == name
            and parameter.kind
            in (inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.KEYWORD_ONLY)
        )
        for parameter in signature.parameters.values()
    )


def _call_compare_pdfs(
    context: JobContext,
    left: Path,
    right: Path,
    directory: str,
    stage: str,
    options: ComparisonOptions | None,
) -> Awaitable[list[Finding]]:
    """Invoke ``context.backends.compare_pdfs``, passing ``sessions`` only when accepted."""
    kwargs: dict[str, Any] = {
        "budget": context.budget,
        "options": options,
        "previews": context.previews(stage),
    }
    if _accepts_keyword(context.backends.compare_pdfs, "sessions"):
        kwargs["sessions"] = context.pdf_sessions
    return context.backends.compare_pdfs(
        left,
        right,
        context.work / directory,
        context.runner,
        **kwargs,
    )


def _call_inspect_pdf(context: JobContext, pdf: Path, work: Path) -> Awaitable[list[Finding]]:
    """Invoke ``context.backends.inspect_pdf``, passing ``sessions`` only when accepted."""
    kwargs: dict[str, Any] = {
        "options": context.settings.pdf,
        "budget": context.budget,
    }
    if _accepts_keyword(context.backends.inspect_pdf, "sessions"):
        kwargs["sessions"] = context.pdf_sessions
    return context.backends.inspect_pdf(
        pdf,
        work,
        context.runner,
        context.settings.max_pages,
        **kwargs,
    )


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
    return await _call_compare_pdfs(context, left, right, directory, stage, options)


def source_submission_options(settings: Settings) -> SubmissionOptions:
    """Return the submission options for source checks; identity terms only while PRV001 runs."""
    options = settings.submission_checks
    # Source and rendered-PDF identity policies share terms but have separate codes.
    return options if settings.checks.enabled("PRV001") else replace(options, identity_terms=())


def prepared_submission_options(
    settings: Settings, path_mapping: Mapping[str, str]
) -> SubmissionOptions:
    """Return the submission options for the shipped sources, with paths in their flattened names.

    Args:
        settings: The job settings.
        path_mapping: The flattened name of each original path; the required deliverables
            and template references are renamed with it, and names it lacks are kept.

    Returns:
        The options of :func:`source_submission_options` with the renamed paths.
    """
    return replace(
        source_submission_options(settings),
        required_deliverables=tuple(
            (path_mapping.get(name, name), kind)
            for name, kind in settings.submission_checks.required_deliverables
        ),
        template_references=tuple(
            (path_mapping.get(name, name), reference)
            for name, reference in settings.submission_checks.template_references
        ),
    )


def source_readiness_findings(
    root: Path, main: str | None, settings: Settings, analysed: AnalysedSource | None = None
) -> list[Finding]:
    """Check the sources under ``root`` for the submission-readiness advisories.

    Args:
        root: The source tree.
        main: The main file, or ``None``.
        settings: The job settings.
        analysed: The shared source analysis, if there is one.

    Returns:
        The findings of the readiness checks.
    """
    return check_submission_readiness(
        root,
        main,
        settings.bbl_checks,
        required_color_space=settings.included_figure_artwork.required_color_space,
        engine=_document_engine(root, main, settings),
        analysed=analysed,
    )


def _document_engine(root: Path, main: str | None, settings: Settings) -> Engine | None:
    """Return the engine the document builds with, chosen as the build chooses it.

    Args:
        root: The source tree.
        main: The main file, or ``None``.
        settings: The job settings.

    Returns:
        The engine setting, else the main file's ``% !TEX program`` comment, else pdfLaTeX;
        ``None`` when the setting is ``auto`` and there is no main file to read.
    """
    if main is None:
        return None if settings.engine == "auto" else settings.engine
    return choose_engine(settings.engine, read_engine_comment(root / main)).engine


def _selected_main(main: str | None) -> str:
    """Return the main file for a check that is scheduled only once a main file was selected.

    Returns:
        ``main``.

    Raises:
        PreparationError: No main file was selected.
    """
    if main is None:
        raise PreparationError("This check needs a selected main file")
    return main


_DEFAULT_MANUSCRIPT_OPTIONS = ManuscriptCheckOptions()


def selected_style_codes(selection: CheckSelection | None) -> frozenset[str]:
    """Return the style suggestions that a selector other than ``ALL`` selects.

    Args:
        selection: The check selection, or ``None`` for none.

    Returns:
        The selected ``STY`` codes; none without a selection.
    """
    if selection is None:
        return frozenset()
    return frozenset(code for code in STYLE_CODES if suggestion_selected(selection, code))


def check_style_suggestions(
    root: Path,
    main: str | None,
    options: ManuscriptCheckOptions = _DEFAULT_MANUSCRIPT_OPTIONS,
    *,
    analysed: AnalysedSource | None = None,
    selection: CheckSelection | None = None,
) -> list[Finding]:
    """Run the selected ``STY`` style suggestions over the expanded document.

    Args:
        root: The project root to analyse.
        main: The main file as the caller named it; ``None`` selects the single document
            root.
        options: The manuscript policy options whose active policies supersede overlapping
            style suggestions (``MAN018`` and ``MAN019``).
        analysed: The source analysis of the same root and main file, shared with other
            checks; without one the document is expanded here.
        selection: The check selection, whose explicit selectors choose the style
            suggestions to run; ``None`` runs none.

    Returns:
        The findings of the selected style suggestions, or an empty list when none is
        selected.
    """
    codes = selected_style_codes(selection)
    if not codes:
        return []
    document = reuse_or_analyse(root, main, analysed).expanded
    return style_suggestions(
        document,
        codes,
        output_drivers_checked=options.forbid_output_drivers,
        document_metadata_checked=options.require_document_metadata,
    )


@dataclass(frozen=True, slots=True)
class SourceCheckSpec:
    """Declarative specification of one source check run on the original and final copies.

    Attributes:
        task: The task, which is also the stage name in reports.
        run: The check, called with the root, the main file, the settings and the source
            analysis shared by every check of the same root and main file.
        needs_main: Whether the check needs a selected main file; on the original sources
            it is scheduled only after a main file was selected.
        enabled: Optional predicate on ``Settings``; when provided and returning ``False``,
            the check is omitted from scheduled tasks and from final source verification.
    """

    task: TaskName
    run: Callable[[Path, str | None, Settings, AnalysedSource], list[Finding]]
    needs_main: bool = False
    enabled: Callable[[Settings], bool] | None = None

    def is_enabled(self, settings: Settings) -> bool:
        """Return whether this check should run for ``settings``."""
        return self.enabled is None or self.enabled(settings)


# The checks of the document's sources apart from the source analysis itself and the
# submission policy, which take other inputs on the original and the final copy. The
# initial tasks and the final verification both run exactly these checks, so a new
# source check is added here and to ``TaskName`` only.
SOURCE_CHECK_SPECS: tuple[SourceCheckSpec, ...] = (
    SourceCheckSpec(
        TaskName.BIBLIOGRAPHY_CHECKS,
        lambda root, main, settings, analysed: check_bibliography_integrity(
            root, main, analysed=analysed, selection=settings.checks
        ),
    ),
    SourceCheckSpec(
        TaskName.BIBLIOGRAPHY_COVERAGE,
        lambda root, main, settings, analysed: check_bibliography_coverage_and_fields(
            root, main, settings.bibliography_checks, analysed=analysed
        ),
    ),
    SourceCheckSpec(
        TaskName.MANUSCRIPT_DETAILS,
        lambda root, main, settings, analysed: check_manuscript_structure(
            root, main, settings.manuscript_checks, analysed=analysed
        ),
    ),
    SourceCheckSpec(
        TaskName.STYLE_SUGGESTIONS,
        lambda root, main, settings, analysed: check_style_suggestions(
            root,
            main,
            settings.manuscript_checks,
            analysed=analysed,
            selection=settings.checks,
        ),
        enabled=lambda settings: bool(selected_style_codes(settings.checks)),
    ),
    SourceCheckSpec(
        TaskName.IMAGE_METADATA_PRIVACY,
        lambda root, main, settings, analysed: check_image_metadata(
            root,
            settings.metadata_privacy,
            main=main,
            analysed=analysed,
            report_home_paths=settings.checks.enabled("PRV104"),
        ),
    ),
    SourceCheckSpec(
        TaskName.AUTHOR_FIELDS,
        lambda root, main, settings, analysed: check_author_records(
            root, main, settings.author_records, analysed=analysed
        ),
    ),
    SourceCheckSpec(
        TaskName.MANUSCRIPT_CHECKS,
        lambda root, main, settings, analysed: check_manuscript_constraints(
            root, _selected_main(main), settings.manuscript, analysed=analysed
        ),
        needs_main=True,
    ),
    SourceCheckSpec(TaskName.SUBMISSION_READINESS, source_readiness_findings, needs_main=True),
)


class CheckedSources(NamedTuple):
    """A source check's findings and the snapshot their locations refer to.

    Attributes:
        root: The checked source tree that finding paths are relative to.
        findings: The findings produced by inspecting ``root``.
    """

    root: Path
    findings: list[Finding]


SourceTask: TypeAlias = Task[SourceAnalysis] | Task[list[Finding]]
FinalTask: TypeAlias = Task[CheckedSources] | Task[list[Finding]]


def _final_source_findings(
    root: Path, main: str, settings: Settings, analysed: AnalysedSource
) -> CheckedSources:
    """Re-evaluate the actual shipped sources after all transformations.

    Args:
        root: The extracted sources.
        main: The main file.
        settings: The job settings.
        analysed: The shared source analysis.

    Returns:
        The source root and the findings of the analysis and source checks.
    """
    findings = list(analyze_sources(root, main, analysed=analysed).findings)
    for spec in SOURCE_CHECK_SPECS:
        if spec.is_enabled(settings):
            findings.extend(spec.run(root, main, settings, analysed))
    return CheckedSources(root, findings)


def _original_submission_options(settings: Settings, command: JobCommand) -> SubmissionOptions:
    """Return the submission policy for the original sources of ``command``.

    For ``prepare``, the filename, extension and deliverable constraints are dropped,
    because they target the transformed output.
    """
    submission = source_submission_options(settings)
    if command is JobCommand.PREPARE:
        # These constraints target the transformed output, which may rename or remove files.
        submission = replace(
            submission,
            filename_max_length=None,
            filename_allowed_characters=None,
            allowed_extensions=(),
            required_deliverables=(),
        )
    return submission


def _shared_analysis(context: JobContext, root: Path, main: str | None) -> AnalysedSource:
    """Return the job's shared source analysis of ``root`` and ``main``."""
    return context.sources.get(root, main, installed=context.installed_inputs)


def _analyse_sources(
    context: JobContext, root: Path, main: str | None
) -> Awaitable[SourceAnalysis]:
    """Run :func:`analyze_sources` in a worker thread on the job's shared analysis of ``root``.

    Args:
        context: The job, which shares the analysis.
        root: The source tree.
        main: The main file, or ``None``.

    Returns:
        An awaitable of the source analysis.
    """
    return run_in_thread(
        analyze_sources, root, main, analysed=_shared_analysis(context, root, main)
    )


def _submission_checks(
    context: JobContext,
    root: Path,
    main: str | None,
    options: SubmissionOptions,
    *,
    settings_file: str | None = None,
) -> Awaitable[list[Finding]]:
    """Run :func:`check_bundle_policies` in a worker thread on the shared analysis of ``root``.

    Args:
        context: The job, which shares the analysis.
        root: The source tree.
        main: The main file, or ``None``.
        options: The submission check options.
        settings_file: The project path of the settings file that the identity-term scan
            leaves out, or ``None``.

    Returns:
        An awaitable of the check's findings.
    """
    return run_in_thread(
        check_bundle_policies,
        root,
        main,
        options,
        analysed=_shared_analysis(context, root, main),
        settings_file=settings_file,
    )


def _final_sources(
    context: JobContext, root: Path, main: str, settings: Settings
) -> Awaitable[CheckedSources]:
    """Run :func:`_final_source_findings` in a worker thread on the shared analysis of ``root``.

    Args:
        context: The job, which shares the analysis.
        root: The extracted source tree.
        main: The main file.
        settings: The job settings.

    Returns:
        An awaitable of the checked sources.
    """
    return run_in_thread(
        _final_source_findings, root, main, settings, _shared_analysis(context, root, main)
    )


def _run_source_check(
    context: JobContext, spec: SourceCheckSpec, root: Path, main: str | None
) -> Awaitable[list[Finding]]:
    """Run one source check in a worker thread on the job's shared analysis of ``root``.

    Args:
        context: The job, which shares the analysis and supplies the settings.
        spec: The source check specification.
        root: The source tree.
        main: The main file, or ``None``.

    Returns:
        An awaitable of the check's findings.
    """
    return run_in_thread(
        spec.run, root, main, context.settings, _shared_analysis(context, root, main)
    )


def _online_references(
    context: JobContext, root: Path, main: str | None
) -> Awaitable[list[Finding]]:
    """Check the online references of the sources under ``root``, sharing their analysis.

    Args:
        context: The job, which shares the analysis and supplies the online options and
            the budget.
        root: The source tree.
        main: The main file, or ``None``.

    Returns:
        An awaitable of the findings.
    """
    kwargs: dict[str, Any] = {
        "options": context.settings.online_checks,
        "budget": context.budget,
        "analysed": _shared_analysis(context, root, main),
    }
    if _accepts_keyword(check_online_references, "prose_context"):
        kwargs["prose_context"] = OnlineProseContext(options=context.settings.prose_checks)
    return check_online_references(root, main, **kwargs)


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
    kwargs: dict[str, Any] = {
        "analysed": _shared_analysis(context, root, main),
        "sessions": context.pdf_sessions,
    }
    if recorder_inputs is not None and _accepts_keyword(run_project_pdf_checks, "recorder_inputs"):
        kwargs["recorder_inputs"] = recorder_inputs
    return run_project_pdf_checks(
        pdf,
        root,
        main,
        context.work / directory,
        context.runner,
        replace(pdf_check_settings(context.settings), built_pdf_role=role),
        context.budget,
        **kwargs,
    )


def source_analysis_tasks(
    context: JobContext, snapshot: Callable[[], Path], main: str | None
) -> list[SourceTask]:
    """Build the source, bibliography, manuscript and privacy check tasks of ``snapshot()``.

    Checks that need a main file are left out without one. The online reference checks
    are included unless the job prepares a package for real, which checks them once on
    the final extraction instead. The chktex lint is included only when CHK001 is selected.

    Args:
        context: The job.
        snapshot: Returns the source tree to check; it is called when a task starts, and
            once while the tasks are built for the chktex lint.
        main: The main file, or ``None``.

    Returns:
        The tasks.
    """
    request, settings = context.request, context.settings
    tasks: list[SourceTask] = [
        Task(
            TaskName.SOURCE_CHECKS,
            lambda: _analyse_sources(context, snapshot(), main),
        ),
        *(
            Task(
                spec.task,
                lambda spec=spec: _run_source_check(context, spec, snapshot(), main),
            )
            for spec in SOURCE_CHECK_SPECS
            if spec.is_enabled(settings) and (main is not None or not spec.needs_main)
        ),
    ]
    submission = _original_submission_options(settings, request.command)
    settings_file = unshipped_settings_file(request)
    tasks.append(
        Task(
            TaskName.SOURCE_SUBMISSION_CHECKS,
            lambda: _submission_checks(
                context, snapshot(), main, submission, settings_file=settings_file
            ),
        )
    )
    tasks.extend(optional_tool_tasks(context, snapshot, main))
    # A released package needs evidence about its transformed references. Run
    # online checks once per document, on the final extraction for preparation,
    # without spending a second request allowance on the original snapshot.
    if request.command is not JobCommand.PREPARE or request.dry_run:
        tasks.append(
            Task.composite(
                TaskName.ONLINE_REFERENCES,
                lambda: _online_references(context, snapshot(), main),
            )
        )
    return tasks


async def _baseline_build(context: JobContext, source: Path, main: str) -> BuildResult:
    """Build the unchanged sources, adding the lists the build looked for but never got.

    Args:
        context: The job.
        source: The source tree to build.
        main: The main file to build.

    Returns:
        The build result, with a ``source.generated_lists`` warning for every index,
        glossary or nomenclature file that no tool wrote although the document has entries
        for it, including a glossary written for xindy, which the build does not run.
    """
    result = await build_document(context, source, main, "baseline")
    dependencies = result.tools.submission_dependencies
    if dependencies is not None:
        extra = never_created_findings(
            dependencies.never_created, main, xindy=dependencies.xindy_lists
        )
        if extra:
            return replace(result, findings=[*result.findings, *extra])
    return result


def baseline_build_task(context: JobContext, source: Path, main: str) -> Task[BuildResult]:
    """Build the task that builds ``main`` from ``source`` in the ``baseline`` directory.

    The task holds a build lease and succeeds only when the build succeeded with a PDF.

    Args:
        context: The job.
        source: The source tree to build.
        main: The main file to build.

    Returns:
        The scheduled baseline build task.
    """
    return Task(
        TaskName.BASELINE_BUILD,
        lambda: _baseline_build(context, source, main),
        memory_mb=context.settings.build_memory_mb,
        kind=ResourceClass.BUILD,
        is_success=lambda value: value.success and value.pdf is not None,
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
            lambda: _call_inspect_pdf(context, baseline_pdf(), work / "inspect-baseline"),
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


@dataclass(frozen=True, slots=True)
class FinalExtraction:
    """The fresh extraction of the archive, and the PDFs its verification compares.

    Attributes:
        root: The directory of the extraction.
        main: The main file.
        staged_pdf: The PDF of the prepared sources.
        final_pdf: The PDF rebuilt from the extraction.
        submission: The submission policy for the extracted sources.
        reference: The PDF the researcher supplied for comparison, or ``None``.
    """

    root: Path
    main: str
    staged_pdf: Path
    final_pdf: Path
    submission: SubmissionOptions
    reference: Path | None
    recorder_inputs: frozenset[str] | None = None


def final_verification_tasks(context: JobContext, extraction: FinalExtraction) -> list[FinalTask]:
    """Build the tasks that check the fresh archive extraction and its rebuilt PDF."""
    return [*_final_source_tasks(context, extraction), *_final_pdf_tasks(context, extraction)]


def _final_source_tasks(context: JobContext, extraction: FinalExtraction) -> list[FinalTask]:
    """Build the tasks that check the extracted sources."""
    root, main, settings = extraction.root, extraction.main, context.settings
    tasks: list[FinalTask] = [
        Task(
            TaskName.FINAL_SOURCE_CHECKS,
            lambda: _final_sources(context, root, main, settings),
        ),
        Task.composite(
            TaskName.FINAL_ONLINE_REFERENCES,
            lambda: _online_references(context, root, main),
        ),
        Task(
            TaskName.FINAL_SUBMISSION_CHECKS,
            lambda: _submission_checks(context, root, main, extraction.submission),
        ),
    ]
    if settings.bibliography_checks.validate_biber_datamodel:
        from ..checks.bibliography.biber_datamodel import check_biber_datamodel

        tasks.append(
            Task(
                "final biber datamodel",
                lambda: check_biber_datamodel(
                    root,
                    main,
                    context.work / "final-biber-datamodel",
                    context.runner,
                    analysed=_shared_analysis(context, root, main),
                    options=settings.bibliography_checks,
                ),
                memory_mb=settings.build_memory_mb,
            )
        )
    return tasks


def _final_pdf_tasks(context: JobContext, extraction: FinalExtraction) -> list[Task[list[Finding]]]:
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
            lambda: _call_inspect_pdf(context, final_pdf, work / "inspect-final"),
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
