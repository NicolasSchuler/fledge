"""Opt-in offline prose linting (``STY402``) and GNU ``style`` readability (``STY403``).

Runs one or more sandboxed local prose linters (``typos``, ``vale``, ``harper-cli``,
``hunspell``, ``proselint``, GNU ``diction``, or offline ``languagetool`` CLI) over
:attr:`ProseProjection.clean_prose` and maps every hit back to exact ``.tex`` file and
line numbers as non-blocking advisory findings. GNU ``style`` readability metrics and
per-sentence complexity alerts report under dedicated rule ``STY403``
(``style.prose_readability``).
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

from ...core.errors import PreparationError, ToolUnavailableError
from ...core.findings import DetailKey, EvidenceKind, Finding
from ...core.limits import MAX_FINDINGS_PER_RULE
from ...core.measurement_findings import unavailable_finding
from ...core.options.manuscript_check_options import ManuscriptCheckOptions, ProseLinter
from ...core.options.prose_check_options import LocalProseLinter, ProseCheckOptions
from ...runtime.command_runner import CommandRunner
from ...tex.analysed_source import AnalysedSource, reuse_or_analyse
from ...tex.expanded_document import ExpandedDocument
from ...tex.prose_projection import extract_prose_projection
from ._prose_adapters import (
    AdapterResult,
    ProseHit,
    run_harper,
    run_hunspell,
    run_typos,
    run_vale,
)
from ._prose_config import load_shared_wordlists
from ._prose_extra_adapters import (
    StyleReadabilityResult,
    run_diction,
    run_gnu_style,
    run_languagetool_cli,
    run_proselint,
)

_TYPOS_RULE = "style.prose_typos"
_READABILITY_RULE = "style.prose_readability"


def active_local_prose_linters(
    manuscript_options: ManuscriptCheckOptions | None,
    prose_options: ProseCheckOptions | None,
) -> tuple[LocalProseLinter, ...]:
    """Return the deduplicated ordered list of active ``STY402`` local prose linters."""
    ordered: list[LocalProseLinter] = []
    if prose_options is not None:
        for tool in prose_options.linters:
            if tool not in ordered:
                ordered.append(tool)
    if (
        manuscript_options is not None
        and manuscript_options.check_prose_typos
        and manuscript_options.prose_linter not in ordered
    ):
        ordered.append(manuscript_options.prose_linter)
    return tuple(ordered)


async def _dispatch_linter(
    tool: LocalProseLinter,
    root: Path,
    tool_work: Path,
    runner: CommandRunner,
    prose: str,
    options: ProseCheckOptions,
    accept_words: Sequence[str],
) -> AdapterResult:
    """Invoke the adapter for one local prose linter."""
    if tool == "typos":
        return await run_typos(root, tool_work, runner, prose, options, accept_words)
    if tool == "harper-cli":
        return await run_harper(tool_work, runner, prose, options, accept_words)
    if tool == "vale":
        return await run_vale(root, tool_work, runner, prose, options, accept_words)
    if tool == "hunspell":
        return await run_hunspell(tool_work, runner, prose, options, accept_words)
    if tool == "proselint":
        return await run_proselint(root, tool_work, runner, prose, options)
    if tool == "diction":
        return await run_diction(root, tool_work, runner, prose, options)
    return await run_languagetool_cli(tool_work, runner, prose, options, accept_words)


def _hits_to_findings(
    document: ExpandedDocument,
    rule: str,
    tool: str,
    hits: Sequence[ProseHit],
    *,
    clean_message: str,
    emit_clean_pass: bool = True,
) -> list[Finding]:
    """Map normalized :class:`ProseHit` entries back to exact ``.tex`` source locations."""
    findings: list[Finding] = []
    max_offset = max(0, len(document.text) - 1)
    for hit in hits[:MAX_FINDINGS_PER_RULE]:
        loc = document.location(min(max(0, hit.offset), max_offset))
        details: dict[str, object] = {"tool": tool}
        if hit.rule_id:
            details["linter_rule"] = hit.rule_id
        if hit.details:
            details.update(hit.details)
        findings.append(
            Finding(
                rule,
                f"{tool}: {hit.message}",
                severity="warning",
                status="failed",
                path=loc.path,
                line=loc.line,
                evidence_kind=EvidenceKind.HEURISTIC,
                suggestion=hit.suggestion,
                details=details,
            )
        )
    hidden = len(hits) - MAX_FINDINGS_PER_RULE
    if hidden > 0:
        noun = "suggestion is" if hidden == 1 else "suggestions are"
        findings.append(
            Finding(
                rule,
                f"{tool}: {hidden} more prose {noun} not listed.",
                severity="warning",
                status="failed",
                path=document.graph.main,
                evidence_kind=EvidenceKind.HEURISTIC,
                details={"tool": tool, "not_listed": hidden},
            )
        )
    if not findings and emit_clean_pass:
        findings.append(
            Finding(
                rule,
                clean_message,
                severity="info",
                status="passed",
                evidence_kind=EvidenceKind.HEURISTIC,
                details={"tool": tool},
            )
        )
    return findings


def _warning_notes(
    rule: str,
    tool: str,
    warnings: Sequence[str],
    main_path: str | None,
    *,
    incomplete: bool = False,
) -> list[Finding]:
    """Turn non-fatal adapter/config warnings into advisory info or inconclusive findings."""
    if incomplete:
        return [
            Finding(
                rule,
                f"{tool}: {note}",
                severity="warning",
                status="inconclusive",
                incomplete=True,
                path=main_path,
                evidence_kind=EvidenceKind.HEURISTIC,
                details={"tool": tool, "note": note},
            )
            for note in warnings
        ]
    return [
        Finding(
            rule,
            f"{tool}: {note}",
            severity="info",
            status="passed",
            path=main_path,
            evidence_kind=EvidenceKind.HEURISTIC,
            details={"tool": tool, "note": note},
        )
        for note in warnings
    ]


async def _run_one_linter(
    tool: LocalProseLinter,
    root: Path,
    work: Path,
    runner: CommandRunner,
    document: ExpandedDocument,
    prose: str,
    options: ProseCheckOptions,
    accept_words: Sequence[str],
) -> list[Finding]:
    """Run one linter in its own subdirectory and wrap errors as inconclusive findings."""
    tool_work = work / tool
    try:
        adapter_res = await _dispatch_linter(
            tool, root, tool_work, runner, prose, options, accept_words
        )
    except ToolUnavailableError as error:
        return [
            unavailable_finding(
                _TYPOS_RULE,
                error,
                severity="warning",
                details={"tool": tool, DetailKey.MISSING_TOOLS: [tool]},
            )
        ]
    except (PreparationError, OSError, ValueError, RecursionError) as error:
        return [
            unavailable_finding(
                _TYPOS_RULE,
                error,
                severity="warning",
                details={"tool": tool},
            )
        ]
    findings = _hits_to_findings(
        document,
        _TYPOS_RULE,
        tool,
        adapter_res.hits,
        clean_message=f"No prose typo suggestions reported by {tool}.",
        emit_clean_pass=not adapter_res.incomplete,
    )
    findings.extend(
        _warning_notes(
            _TYPOS_RULE,
            tool,
            adapter_res.warnings,
            document.graph.main,
            incomplete=adapter_res.incomplete,
        )
    )
    if adapter_res.incomplete and not adapter_res.warnings and not findings:
        findings.append(
            Finding(
                _TYPOS_RULE,
                f"{tool}: Reported incomplete results.",
                severity="warning",
                status="inconclusive",
                incomplete=True,
                path=document.graph.main,
                evidence_kind=EvidenceKind.HEURISTIC,
                details={"tool": tool},
            )
        )
    return findings


async def lint_prose_with_tools(
    root: Path,
    main: str,
    work: Path,
    runner: CommandRunner,
    *,
    manuscript_options: ManuscriptCheckOptions | None = None,
    prose_options: ProseCheckOptions | None = None,
    analysed: AnalysedSource | None = None,
) -> list[Finding]:
    """Run all configured offline prose linters over extracted body prose (``STY402``)."""
    options = prose_options or ProseCheckOptions()
    linters = active_local_prose_linters(manuscript_options, options)
    if not linters:
        return []
    analysis = reuse_or_analyse(root, main, analysed)
    document = analysis.expanded
    if document is None:
        return []
    prose = extract_prose_projection(document, include_segments=False).clean_prose
    accept_words, wordlist_warnings = load_shared_wordlists(root, options)
    findings: list[Finding] = [
        Finding(
            _TYPOS_RULE,
            note,
            severity="warning",
            status="inconclusive",
            path=document.graph.main,
            evidence_kind=EvidenceKind.HEURISTIC,
            details={"outcome": "wordlist_skipped"},
        )
        for note in wordlist_warnings
    ]
    work.mkdir(parents=True, exist_ok=True)
    work = work.resolve()
    for tool in linters:
        findings.extend(
            await _run_one_linter(tool, root, work, runner, document, prose, options, accept_words)
        )
    return findings


async def lint_prose_with_tool(
    root: Path,
    main: str,
    work: Path,
    runner: CommandRunner,
    *,
    tool: ProseLinter = "typos",
    analysed: AnalysedSource | None = None,
) -> list[Finding]:
    """Backward-compatible single-tool entry point for ``STY402``."""
    return await lint_prose_with_tools(
        root,
        main,
        work,
        runner,
        prose_options=ProseCheckOptions(linters=(tool,)),
        analysed=analysed,
    )


def _metrics_summary_finding(
    document: ExpandedDocument,
    result: StyleReadabilityResult,
) -> Finding:
    """Summarize parsed GNU ``style`` readability metrics as an informational finding."""
    metrics = result.metrics
    parts: list[str] = []
    for key, label in (
        ("kincaid", "Kincaid"),
        ("ari", "ARI"),
        ("flesch", "Flesch"),
        ("fog", "Fog"),
        ("smog", "SMOG"),
        ("words", "words"),
        ("sentences", "sentences"),
    ):
        if key in metrics:
            parts.append(f"{label}={metrics[key]}")
    if "passive_pct" in metrics:
        parts.append(f"passive={metrics['passive_pct']}%")
    summary = ", ".join(parts) if parts else "no readability scores parsed"
    return Finding(
        _READABILITY_RULE,
        f"style: Readability summary ({summary}).",
        severity="info",
        status="passed",
        path=document.graph.main,
        evidence_kind=EvidenceKind.HEURISTIC,
        details={"tool": "style", "metrics": metrics},
    )


async def check_prose_readability(
    root: Path,
    main: str,
    work: Path,
    runner: CommandRunner,
    *,
    prose_options: ProseCheckOptions | None = None,
    analysed: AnalysedSource | None = None,
) -> list[Finding]:
    """Run GNU ``style`` readability metrics and sentence alerts (``STY403``)."""
    options = prose_options or ProseCheckOptions()
    if not options.readability_enabled:
        return []
    analysis = reuse_or_analyse(root, main, analysed)
    document = analysis.expanded
    if document is None:
        return []
    prose = extract_prose_projection(document, include_segments=False).clean_prose
    work.mkdir(parents=True, exist_ok=True)
    style_work = work.resolve() / "style"
    try:
        result = await run_gnu_style(style_work, runner, prose, options)
    except ToolUnavailableError as error:
        return [
            unavailable_finding(
                _READABILITY_RULE,
                error,
                severity="warning",
                details={"tool": "style", DetailKey.MISSING_TOOLS: ["style"]},
            )
        ]
    except (PreparationError, OSError, ValueError, RecursionError) as error:
        return [
            unavailable_finding(
                _READABILITY_RULE,
                error,
                severity="warning",
                details={"tool": "style"},
            )
        ]
    findings: list[Finding] = []
    if options.style_report_metrics and result.metrics:
        findings.append(_metrics_summary_finding(document, result))
    if result.hits:
        findings.extend(
            _hits_to_findings(
                document,
                _READABILITY_RULE,
                "style",
                result.hits,
                clean_message="No readability sentence alerts reported by style.",
            )
        )
    elif not findings:
        findings.append(
            Finding(
                _READABILITY_RULE,
                "No readability sentence alerts reported by style.",
                severity="info",
                status="passed",
                path=document.graph.main,
                evidence_kind=EvidenceKind.HEURISTIC,
                details={"tool": "style", "metrics": result.metrics},
            )
        )
    return findings
