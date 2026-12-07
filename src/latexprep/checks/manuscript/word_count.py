r"""Opt-in manuscript word-count check via sandboxed TeXcount (``MAN023``).

Runs ``texcount -inc -sum -q -brief <main>`` on a disposable workspace copy of the project
so ``%TC:ignore`` and ``%TC:group`` directives and ``\input`` trees are honored accurately.
"""

from __future__ import annotations

import re
import shutil
from pathlib import Path

from ...core.errors import PreparationError, ToolUnavailableError
from ...core.file_scan import ByteBudget, inventory_files
from ...core.findings import EvidenceKind, Finding
from ...core.measurement_findings import unavailable_finding
from ...core.options.manuscript_check_options import ManuscriptCheckOptions
from ...runtime.command_runner import CommandRunner

_RULE = "manuscript.word_count"
# TeXcount -sum -brief prints "<total>+<headers>+<captions> (...)" or "<total>: <file>".
_BRIEF_TOTAL_RE = re.compile(r"^\s*(\d+)(?:\+(\d+)\+(\d+))?")
_TEXCOUNT_ERRORS_RE = re.compile(r"\(errors:(\d+)\)")


def parse_texcount_brief(output: str) -> int:
    """Extract the total word count reported by ``texcount -inc -sum -q -brief``.

    Raises:
        PreparationError: TeXcount reported parsing/file errors or produced no total.
    """
    error_match = _TEXCOUNT_ERRORS_RE.search(output)
    if error_match and int(error_match.group(1)) > 0:
        raise PreparationError(
            f"TeXcount reported {error_match.group(1)} error(s); word count is incomplete"
        )
    totals: list[int] = []
    for line in output.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        match = _BRIEF_TOTAL_RE.match(stripped)
        if match:
            totals.append(int(match.group(1)))
    if not totals:
        raise PreparationError("Could not parse total word count from TeXcount output")
    return totals[-1]


def _stage_project_safely(root: Path, staged: Path) -> None:
    """Copy regular project files within budget into ``staged`` without following symlinks."""
    if staged.exists():
        shutil.rmtree(staged)
    staged.mkdir(parents=True, exist_ok=True)
    files, _ = inventory_files(root)
    budget = ByteBudget()
    for rel, path in sorted(files.items()):
        data = budget.read(path)
        dest = staged / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)


async def check_manuscript_word_count(
    root: Path,
    main: str,
    work: Path,
    runner: CommandRunner,
    options: ManuscriptCheckOptions,
) -> list[Finding]:
    """Enforce ``manuscript_min_words`` / ``manuscript_max_words`` via TeXcount (``MAN023``)."""
    min_words = options.manuscript_min_words
    max_words = options.manuscript_max_words
    if min_words is None and max_words is None:
        return []
    staged = work / "project"
    try:
        _stage_project_safely(root, staged)
    except (PreparationError, OSError) as error:
        return [unavailable_finding(_RULE, error)]
    safe_main = f"./{main}" if main.startswith("-") else main
    argv = ["texcount", "-inc", "-sum", "-q", "-brief", safe_main]
    try:
        result = await runner.run(argv, staged, work)
    except (ToolUnavailableError, PreparationError, OSError) as error:
        return [unavailable_finding(_RULE, error)]
    if result.timed_out or result.output_limited or result.resource_exceeded is not None:
        return [unavailable_finding(_RULE, PreparationError("TeXcount exceeded resource limits"))]
    if result.returncode != 0:
        return [
            unavailable_finding(
                _RULE, PreparationError(f"TeXcount failed with exit status {result.returncode}")
            )
        ]
    try:
        words = parse_texcount_brief(result.stdout)
    except PreparationError as error:
        return [unavailable_finding(_RULE, error)]
    violations: list[str] = []
    if min_words is not None and words < min_words:
        violations.append(f"{words} words is below minimum {min_words}")
    if max_words is not None and words > max_words:
        violations.append(f"{words} words exceeds maximum {max_words}")
    if violations:
        return [
            Finding(
                _RULE,
                f"Manuscript word count ({words} words) violates limit: {'; '.join(violations)}.",
                severity="error",
                status="failed",
                path=main,
                evidence_kind=EvidenceKind.DIRECT,
                details={
                    "words": words,
                    "min_words": min_words,
                    "max_words": max_words,
                },
            )
        ]
    return [
        Finding(
            _RULE,
            f"Manuscript word count via TeXcount is {words} words (within configured limits).",
            severity="info",
            status="passed",
            path=main,
            evidence_kind=EvidenceKind.DIRECT,
            details={"words": words, "min_words": min_words, "max_words": max_words},
        )
    ]
