"""Opt-in prose spell/typo linting over ``StyleContext.prose`` (``STY402``).

Runs sandboxed ``typos``, ``vale``, or ``harper-cli`` on the blanked prose projection of
the expanded document (preserving offsets and newlines) and maps every hit back to exact
source file and line numbers as non-blocking advisory findings.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from ...core.errors import PreparationError, ToolUnavailableError
from ...core.findings import EvidenceKind, Finding
from ...core.limits import MAX_FINDINGS_PER_RULE
from ...core.measurement_findings import unavailable_finding
from ...core.options.manuscript_check_options import ProseLinter
from ...runtime.command_runner import CommandRunner
from ...tex.analysed_source import AnalysedSource, reuse_or_analyse
from ...tex.expanded_document import ExpandedDocument
from .support import StyleContext

_RULE = "style.prose_typos"
_HARPER_LINE_RE = re.compile(r"^[^:]+:(\d+):(\d+):\s*(.+)$")


def _line_starts(text: str) -> list[int]:
    """Return 0-based character offset of each 1-based line in ``text``."""
    starts = [0]
    for idx, ch in enumerate(text):
        if ch == "\n":
            starts.append(idx + 1)
    return starts


def _offset_for_line_col(starts: list[int], line: int, col: int) -> int:
    """Convert 1-based ``(line, col)`` in ``prose`` to a character offset."""
    line_idx = max(0, min(line - 1, len(starts) - 1))
    return starts[line_idx] + max(0, col - 1)


def _byte_offset_to_char_col(prose_lines: list[str], line: int, byte_offset: int) -> int:
    """Convert a 0-based UTF-8 byte offset within 1-based ``line`` into a 1-based char column."""
    if not prose_lines:
        return 1
    line_text = prose_lines[max(0, min(line - 1, len(prose_lines) - 1))]
    raw = line_text.encode("utf-8")
    prefix = raw[: max(0, min(byte_offset, len(raw)))]
    return len(prefix.decode("utf-8", errors="ignore")) + 1


def _parse_typos_json(output: str, prose: str) -> list[tuple[int, int, str, str]]:
    """Parse ``typos --format json`` NDJSON lines into ``(line, col, message, suggestion)``."""
    prose_lines = prose.splitlines()
    hits: list[tuple[int, int, str, str]] = []
    for raw_line in output.splitlines():
        stripped = raw_line.strip()
        if not stripped:
            continue
        try:
            item = json.loads(stripped)
        except json.JSONDecodeError as error:
            raise PreparationError(f"Could not parse typos JSON output: {error}") from error
        if not isinstance(item, dict) or item.get("type") != "typo":
            continue
        line = int(item.get("line_num") or 1)
        byte_offset = int(item.get("byte_offset") or 0)
        col = _byte_offset_to_char_col(prose_lines, line, byte_offset)
        typo = str(item.get("typo") or "")
        corrections = item.get("corrections")
        corr_text = ", ".join(str(c) for c in corrections) if isinstance(corrections, list) else ""
        msg = f"Possible typo {typo!r}" + (f" -> {corr_text}" if corr_text else "")
        sugg = f"Replace {typo!r} with {corr_text}." if corr_text else "Review spelling."
        hits.append((line, col, msg, sugg))
    return hits


def _parse_vale_json(output: str) -> list[tuple[int, int, str, str]]:
    """Parse ``vale --output=JSON`` output into ``(line, col, message, suggestion)``."""
    stripped = output.strip()
    if not stripped:
        raise PreparationError("Vale produced empty JSON output")
    try:
        data = json.loads(stripped)
    except json.JSONDecodeError as error:
        raise PreparationError(f"Could not parse Vale JSON output: {error}") from error
    if not isinstance(data, dict):
        raise PreparationError("Vale JSON output is not an object")
    hits: list[tuple[int, int, str, str]] = []
    for entries in data.values():
        if not isinstance(entries, list):
            continue
        for item in entries:
            if not isinstance(item, dict):
                continue
            line = int(item.get("Line") or 1)
            span = item.get("Span")
            col = int(span[0]) if isinstance(span, list) and span else 1
            msg = str(item.get("Message") or "Prose lint note")
            check = str(item.get("Check") or "vale")
            hits.append((line, col, f"{check}: {msg}", "Review the Vale prose suggestion."))
    return hits


def _parse_harper_json(output: str) -> list[tuple[int, int, str, str]]:
    """Parse ``harper-cli lint --format json`` output into ``(line, col, message, suggestion)``."""
    stripped = output.strip()
    if not stripped:
        return []
    try:
        data = json.loads(stripped)
    except json.JSONDecodeError as error:
        raise PreparationError(f"Could not parse harper-cli JSON output: {error}") from error
    if not isinstance(data, list):
        raise PreparationError("harper-cli JSON output is not a list")
    hits: list[tuple[int, int, str, str]] = []
    for file_entry in data:
        if not isinstance(file_entry, dict):
            continue
        lints = file_entry.get("lints")
        if not isinstance(lints, list):
            continue
        for item in lints:
            if not isinstance(item, dict):
                continue
            line = int(item.get("line") or 1)
            col = int(item.get("column") or 1)
            rule = str(item.get("rule") or "harper")
            msg = str(item.get("message") or "Prose lint note")
            suggestions = item.get("suggestions")
            sugg = (
                "; ".join(str(s) for s in suggestions[:3])
                if isinstance(suggestions, list) and suggestions
                else "Review the Harper grammar/spelling suggestion."
            )
            hits.append((line, col, f"{rule}: {msg}", sugg))
    return hits


def _parse_harper_output(output: str) -> list[tuple[int, int, str, str]]:
    """Parse ``harper-cli lint --format json`` (or compact) output."""
    stripped = output.strip()
    if stripped.startswith("["):
        return _parse_harper_json(stripped)
    hits: list[tuple[int, int, str, str]] = []
    for raw_line in output.splitlines():
        match = _HARPER_LINE_RE.match(raw_line.strip())
        if match:
            hits.append(
                (
                    int(match.group(1)),
                    int(match.group(2)),
                    match.group(3).strip(),
                    "Review the Harper grammar/spelling suggestion.",
                )
            )
    if stripped and not hits:
        raise PreparationError("Could not parse harper-cli output")
    return hits


def _linter_argv(tool: ProseLinter, prose_file: Path) -> list[str]:
    """Return the sandboxed command line for the chosen prose linter."""
    if tool == "typos":
        return ["typos", "--format", "json", str(prose_file)]
    if tool == "vale":
        return ["vale", "--output=JSON", str(prose_file)]
    return ["harper-cli", "lint", "--format", "json", "--quiet", str(prose_file)]


def _allowed_exit_codes(tool: ProseLinter) -> frozenset[int]:
    """Return normal exit codes for ``tool`` (distinguishing lint hits from runtime errors)."""
    if tool == "typos":
        return frozenset({0, 2})
    return frozenset({0, 1})


def _parse_linter_output(
    tool: ProseLinter, output: str, prose: str
) -> list[tuple[int, int, str, str]]:
    """Dispatch output parsing for ``typos``, ``vale``, or ``harper-cli``."""
    if tool == "typos":
        return _parse_typos_json(output, prose)
    if tool == "vale":
        return _parse_vale_json(output)
    return _parse_harper_output(output)


def _hits_to_findings(
    document: ExpandedDocument,
    prose: str,
    tool: ProseLinter,
    hits: list[tuple[int, int, str, str]],
) -> list[Finding]:
    """Map prose-space line/col hits back to exact ``.tex`` source locations."""
    starts = _line_starts(prose)
    findings: list[Finding] = []
    for line, col, message, suggestion in hits[:MAX_FINDINGS_PER_RULE]:
        offset = _offset_for_line_col(starts, line, col)
        loc = document.location(min(offset, max(0, len(document.text) - 1)))
        findings.append(
            Finding(
                _RULE,
                f"{tool}: {message}",
                severity="warning",
                status="failed",
                path=loc.path,
                line=loc.line,
                evidence_kind=EvidenceKind.HEURISTIC,
                suggestion=suggestion,
                details={"tool": tool},
            )
        )
    if not findings:
        findings.append(
            Finding(
                _RULE,
                f"No prose typo suggestions reported by {tool}.",
                severity="info",
                status="passed",
                evidence_kind=EvidenceKind.HEURISTIC,
                details={"tool": tool},
            )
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
    """Run ``typos``, ``vale``, or ``harper-cli`` over ``StyleContext.prose`` (``STY402``)."""
    analysis = reuse_or_analyse(root, main, analysed)
    document = analysis.expanded
    if document is None:
        return []
    prose = StyleContext(document).prose
    work.mkdir(parents=True, exist_ok=True)
    prose_file = work / "prose.txt"
    prose_file.write_text(prose, encoding="utf-8")
    argv = _linter_argv(tool, prose_file)
    try:
        result = await runner.run(argv, work, work)
    except (ToolUnavailableError, PreparationError, OSError) as error:
        return [unavailable_finding(_RULE, error, severity="warning")]
    if result.timed_out or result.output_limited or result.resource_exceeded is not None:
        return [
            unavailable_finding(
                _RULE,
                PreparationError(f"{tool} exceeded resource limits"),
                severity="warning",
            )
        ]
    if result.returncode not in _allowed_exit_codes(tool):
        return [
            unavailable_finding(
                _RULE,
                PreparationError(f"{tool} failed with exit status {result.returncode}"),
                severity="warning",
            )
        ]
    try:
        hits = _parse_linter_output(tool, result.stdout, prose)
    except PreparationError as error:
        return [unavailable_finding(_RULE, error, severity="warning")]
    if result.returncode != 0 and not hits:
        return [
            unavailable_finding(
                _RULE,
                PreparationError(
                    f"{tool} exited with status {result.returncode} without parseable hits"
                ),
                severity="warning",
            )
        ]
    return _hits_to_findings(document, prose, tool, hits)
