"""Optional external source-analysis tool tasks scheduled alongside source checks.

Owns scheduling for:
- ``chktex`` lint (``CHK001``)
- ``biber --tool --validate-datamodel`` (``BIB119``)
- ``texcount`` manuscript word-count limits (``MAN023``)
- ``typos`` / ``vale`` / ``harper-cli`` prose linting (``STY402``)
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from ..checks.bibliography.biber_datamodel import check_biber_datamodel
from ..checks.chktex.lint import CHKTEX_MEMORY_MB, lint_with_chktex
from ..checks.manuscript.word_count import check_manuscript_word_count
from ..checks.style.prose_lint import lint_prose_with_tool
from ..core.check_selection import suggestion_selected
from ..core.findings import Finding
from ..core.rules.chktex_rules import CHKTEX_WARNING
from ..tex.analysed_source import AnalysedSource
from .job_context import JobContext
from .scheduler import Task

CHKTEX_TASK_NAME = "chktex lint"
BIBER_DATAMODEL_TASK_NAME = "biber datamodel"
WORD_COUNT_TASK_NAME = "manuscript word count"
PROSE_LINTER_TASK_NAME = "prose linter"


def _shared_analysis(context: JobContext, root: Path, main: str | None) -> AnalysedSource:
    """Return the job's shared literal source analysis for ``root`` and ``main``."""
    return context.sources.get(root, main, installed=context.installed_inputs)


def optional_tool_tasks(
    context: JobContext,
    snapshot: Callable[[], Path],
    main: str | None,
) -> list[Task[list[Finding]]]:
    """Build opt-in external source-tool tasks for ``snapshot()``.

    Args:
        context: The job context with settings, work root and restricted runner.
        snapshot: Returns the source tree to check.
        main: The selected main file, or ``None``.

    Returns:
        The enabled optional tool tasks.
    """
    settings = context.settings
    tasks: list[Task[list[Finding]]] = []
    if main is not None and suggestion_selected(settings.checks, CHKTEX_WARNING.code):
        chktex_root, selected_main = snapshot(), main
        tasks.append(
            Task(
                CHKTEX_TASK_NAME,
                lambda: lint_with_chktex(
                    chktex_root,
                    selected_main,
                    context.work / "chktex",
                    context.runner,
                    analysed=_shared_analysis(context, chktex_root, selected_main),
                ),
                memory_mb=CHKTEX_MEMORY_MB,
            )
        )
    if settings.bibliography_checks.validate_biber_datamodel:
        tasks.append(
            Task(
                BIBER_DATAMODEL_TASK_NAME,
                lambda: check_biber_datamodel(
                    snapshot(),
                    main,
                    context.work / "biber-datamodel",
                    context.runner,
                    analysed=_shared_analysis(context, snapshot(), main),
                ),
                memory_mb=settings.build_memory_mb,
            )
        )
    mc = settings.manuscript_checks
    if main is not None and (
        mc.manuscript_min_words is not None or mc.manuscript_max_words is not None
    ):
        selected_main = main
        tasks.append(
            Task(
                WORD_COUNT_TASK_NAME,
                lambda: check_manuscript_word_count(
                    snapshot(),
                    selected_main,
                    context.work / "texcount",
                    context.runner,
                    mc,
                ),
            )
        )
    if main is not None and mc.check_prose_typos:
        selected_main = main
        tasks.append(
            Task(
                PROSE_LINTER_TASK_NAME,
                lambda: lint_prose_with_tool(
                    snapshot(),
                    selected_main,
                    context.work / "prose-lint",
                    context.runner,
                    tool=mc.prose_linter,
                    analysed=_shared_analysis(context, snapshot(), selected_main),
                ),
            )
        )
    return tasks
