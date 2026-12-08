"""Optional external source-analysis tool tasks scheduled alongside source checks.

Owns scheduling for:
- ``chktex`` lint (``CHK001``)
- ``biber --tool --validate-datamodel`` (``BIB119``)
- ``texcount`` manuscript word-count limits (``MAN023``)
- local offline prose linters (``STY402``) and GNU ``style`` readability (``STY403``)
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from ..checks.bibliography.biber_datamodel import check_biber_datamodel
from ..checks.chktex.lint import CHKTEX_MEMORY_MB, lint_with_chktex
from ..checks.manuscript.word_count import check_manuscript_word_count
from ..checks.style.prose_lint import (
    active_local_prose_linters,
    check_prose_readability,
    effective_local_prose_linters,
    lint_prose_with_tools,
)
from ..core.check_selection import suggestion_selected
from ..core.findings import Finding
from ..core.limits import DEFAULT_LEASE_MEMORY_MB
from ..core.rules.chktex_rules import CHKTEX_WARNING
from ..core.settings import COORDINATOR_MEMORY_MB
from ..tex.analysed_source import AnalysedSource
from .job_context import JobContext
from .scheduler import Task

CHKTEX_TASK_NAME = "chktex lint"
BIBER_DATAMODEL_TASK_NAME = "biber datamodel"
WORD_COUNT_TASK_NAME = "manuscript word count"
PROSE_LINTER_TASK_NAME = "prose linter"
PROSE_READABILITY_TASK_NAME = "prose readability"

# Peak RSS headroom (MiB) needed by each local prose linter under strict monitoring.
# harper-cli holds its English dictionary and AST in RAM (~192 MiB on a 400-line paper);
# vale/typos/hunspell/proselint/diction/style need >64 MiB headroom on full manuscripts.
_LOCAL_PROSE_LINTER_MEMORY_MB: dict[str, int] = {
    "harper-cli": 256,
    "vale": 128,
    "typos": 128,
    "hunspell": 128,
    "proselint": 128,
    "diction": 128,
}
_READABILITY_MEMORY_MB = 128


def _admissible_task_memory_mb(
    requested_mb: int, *, build_memory_mb: int, total_memory_mb: int
) -> int:
    """Clamp a task memory lease to usable job memory and the per-command limit."""
    usable_mb = max(DEFAULT_LEASE_MEMORY_MB, total_memory_mb - COORDINATOR_MEMORY_MB)
    ceiling_mb = min(usable_mb, build_memory_mb)
    return min(max(DEFAULT_LEASE_MEMORY_MB, requested_mb), ceiling_mb)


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
                    options=settings.manuscript_checks,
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
                    options=settings.bibliography_checks,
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
    pc = settings.prose_checks
    active_linters = active_local_prose_linters(mc, pc)
    if main is not None and active_linters:
        selected_main = main
        runnable_linters = effective_local_prose_linters(mc, pc)
        requested_mb = max(
            (
                pc.languagetool_cli_memory_mb
                if name == "languagetool"
                else _LOCAL_PROSE_LINTER_MEMORY_MB.get(name, DEFAULT_LEASE_MEMORY_MB)
                for name in runnable_linters
            ),
            default=DEFAULT_LEASE_MEMORY_MB,
        )
        prose_memory_mb = _admissible_task_memory_mb(
            requested_mb,
            build_memory_mb=settings.build_memory_mb,
            total_memory_mb=settings.memory_mb,
        )
        tasks.append(
            Task(
                PROSE_LINTER_TASK_NAME,
                lambda: lint_prose_with_tools(
                    snapshot(),
                    selected_main,
                    context.work / "prose-lint",
                    context.runner,
                    manuscript_options=mc,
                    prose_options=pc,
                    analysed=_shared_analysis(context, snapshot(), selected_main),
                ),
                memory_mb=prose_memory_mb,
            )
        )
    if main is not None and pc.readability_enabled:
        selected_main = main
        readability_memory_mb = _admissible_task_memory_mb(
            _READABILITY_MEMORY_MB,
            build_memory_mb=settings.build_memory_mb,
            total_memory_mb=settings.memory_mb,
        )
        tasks.append(
            Task(
                PROSE_READABILITY_TASK_NAME,
                lambda: check_prose_readability(
                    snapshot(),
                    selected_main,
                    context.work / "prose-readability",
                    context.runner,
                    prose_options=pc,
                    analysed=_shared_analysis(context, snapshot(), selected_main),
                ),
                memory_mb=readability_memory_mb,
            )
        )
    return tasks
