"""Construct source checks for the imported project and fresh archive extraction."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, replace
from pathlib import Path

from ..build.engine_selection import choose_engine, read_engine_comment
from ..checks.bibliography.checks import check_bibliography_coverage_and_fields
from ..checks.bibliography.integrity import check_bibliography_integrity
from ..checks.manuscript.author_records import check_author_records
from ..checks.manuscript.constraints import check_manuscript_constraints
from ..checks.manuscript.structure_checks import check_manuscript_structure
from ..checks.online.checks import OnlineProseContext, check_online_references
from ..checks.style.suggestions import STYLE_CODES, style_suggestions
from ..checks.submission.bundle_checks import check_bundle_policies
from ..checks.submission.image_metadata import check_image_metadata
from ..checks.submission.readiness_checks import check_submission_readiness
from ..core.cancellation import run_in_thread
from ..core.check_selection import CheckSelection, suggestion_selected
from ..core.errors import PreparationError
from ..core.findings import Finding
from ..core.options.manuscript_check_options import ManuscriptCheckOptions
from ..core.options.submission_options import SubmissionOptions
from ..core.setting_choices import Engine
from ..core.settings import Settings
from ..tex.analysed_source import AnalysedSource, reuse_or_analyse
from ..tex.source_analysis import SourceAnalysis, analyze_sources
from .document_tasks import CheckedSources, FinalExtraction, FinalTask, SourceTask, TaskName
from .job_context import JobCommand, JobContext
from .optional_tool_tasks import optional_tool_tasks
from .package_inputs import unshipped_settings_file
from .scheduler import Task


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
    return run_in_thread(analyze_sources, root, main, analysed=context.analysis(root, main))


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
        analysed=context.analysis(root, main),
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
    return run_in_thread(_final_source_findings, root, main, settings, context.analysis(root, main))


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
    return run_in_thread(spec.run, root, main, context.settings, context.analysis(root, main))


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
    return check_online_references(
        root,
        main,
        options=context.settings.online_checks,
        budget=context.budget,
        request_budget=context.online_requests,
        analysed=context.analysis(root, main),
        prose_context=OnlineProseContext(options=context.settings.prose_checks),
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


def final_source_tasks(context: JobContext, extraction: FinalExtraction) -> list[FinalTask]:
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
                    analysed=context.analysis(root, main),
                    options=settings.bibliography_checks,
                ),
                memory_mb=settings.build_memory_mb,
            )
        )
    return tasks
