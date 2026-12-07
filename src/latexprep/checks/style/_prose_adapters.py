"""Sandboxed adapters for ``typos``, ``harper-cli``, ``vale`` and ``hunspell``."""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

from ...core.errors import PreparationError
from ...core.options.prose_check_options import ProseCheckOptions
from ...runtime.command_runner import CommandResult, CommandRunner, RunOptions
from ._prose_config import (
    harper_dialect,
    stage_harper_workspace,
    stage_hunspell_workspace,
    stage_typos_config,
    stage_vale_workspace,
)

_HARPER_LINE_RE = re.compile(r"^[^:]+:(\d+):(\d+):\s*(.+)$")
_HARPER_UNKNOWN_RULE_RE = re.compile(r"Warning:\s+Cannot\s+\w+\s+unknown\s+rule.*")
_HUNSPELL_AMPER_RE = re.compile(r"^&\s+(\S+)\s+\d+\s+(\d+):\s*(.*)$")
_HUNSPELL_HASH_RE = re.compile(r"^#\s+(\S+)\s+(\d+)\s*$")
# Hunspell < 1.7.6 truncates lines over 4,096 UTF-8 bytes; wrap safely by encoded byte length.
_HUNSPELL_MAX_LINE_BYTES = 3800


@dataclass(frozen=True, slots=True)
class ProseHit:
    """One normalized hit returned by any local prose linter or readability checker.

    Attributes:
        offset: 0-based character offset in ``ExpandedDocument.text``.
        message: Human-readable diagnostic message.
        suggestion: Actionable fix suggestion.
        rule_id: Tool-specific rule or check identifier when available.
        details: Optional extra metadata merged into ``Finding.details``.
    """

    offset: int
    message: str
    suggestion: str
    rule_id: str | None = None
    details: dict[str, object] | None = None


@dataclass(slots=True)
class AdapterResult:
    """Hits plus non-fatal advisory notes produced by one tool invocation."""

    hits: list[ProseHit] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    incomplete: bool = False


def safe_int(value: object, default: int, *, field_name: str, tool: str) -> int:
    """Parse an integer diagnostic field strictly, raising :class:`PreparationError` on junk."""
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, int):
        raise PreparationError(f"{tool} returned non-integer {field_name}: {value!r}")
    return value


def line_starts(text: str) -> list[int]:
    """Return 0-based character offset of each 1-based line in ``text``."""
    starts = [0]
    for idx, ch in enumerate(text):
        if ch == "\n":
            starts.append(idx + 1)
    return starts


def offset_for_line_col(starts: list[int], line: int, col: int) -> int:
    """Convert 1-based ``(line, col)`` in prose text to a 0-based character offset."""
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


def _extract_error_hint(raw_text: str) -> str:
    """Extract a readable single-line error summary from plain text or pretty-printed JSON."""
    stripped = raw_text.strip()
    if not stripped:
        return ""
    if stripped.startswith("{"):
        try:
            parsed = json.loads(stripped)
        except (json.JSONDecodeError, RecursionError):
            parsed = None
        if isinstance(parsed, dict):
            for key in ("Text", "text", "message", "error"):
                val = parsed.get(key)
                if isinstance(val, str) and val.strip():
                    return val.strip().splitlines()[0][:160]
    lines = [line.strip() for line in stripped.splitlines() if line.strip()]
    return lines[0][:160] if lines else ""


def check_result_ok(tool: str, result: CommandResult, allowed_exit_codes: frozenset[int]) -> None:
    """Raise :class:`PreparationError` when ``result`` timed out, hit limits or exited badly."""
    if result.timed_out or result.output_limited or result.resource_exceeded:
        raise PreparationError(f"{tool} did not complete within resource limits")
    if result.returncode not in allowed_exit_codes:
        detail = _extract_error_hint(result.stderr or result.stdout)
        hint = f": {detail}" if detail else ""
        raise PreparationError(f"{tool} exited with code {result.returncode}{hint}")


# --- typos -----------------------------------------------------------------------------


def parse_typos_json(output: str, prose: str) -> list[ProseHit]:
    """Parse ``typos --format json`` NDJSON lines into :class:`ProseHit` entries."""
    starts = line_starts(prose)
    prose_lines = prose.splitlines()
    hits: list[ProseHit] = []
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
        line = safe_int(item.get("line_num"), 1, field_name="line_num", tool="typos")
        byte_offset = safe_int(item.get("byte_offset"), 0, field_name="byte_offset", tool="typos")
        col = _byte_offset_to_char_col(prose_lines, line, byte_offset)
        typo = str(item.get("typo") or "")
        corrections = item.get("corrections")
        corr_list = [str(c) for c in corrections] if isinstance(corrections, list) else []
        corr_text = ", ".join(corr_list)
        msg = f"Possible typo {typo!r}" + (f" -> {corr_text}" if corr_text else "")
        sugg = f"Replace {typo!r} with {corr_text}." if corr_text else "Review spelling."
        hits.append(
            ProseHit(
                offset=offset_for_line_col(starts, line, col),
                message=msg,
                suggestion=sugg,
                rule_id="typo",
                details={"typo": typo, "corrections": corr_list[:5]},
            )
        )
    return hits


async def run_typos(
    root: Path,
    work: Path,
    runner: CommandRunner,
    prose: str,
    options: ProseCheckOptions,
    accept_words: Sequence[str],
) -> AdapterResult:
    """Run ``typos`` with a staged isolated config over ``prose``."""
    work.mkdir(parents=True, exist_ok=True)
    work = work.resolve()
    prose_file = work / "prose.txt"
    prose_file.write_text(prose, encoding="utf-8")
    config_path, warnings = stage_typos_config(root, work, options, accept_words)
    argv = [
        "typos",
        "--format",
        "json",
        "--isolated",
        "--no-check-filenames",
        "--no-ignore",
        "--sort",
        "-j",
        "1",
        "--color",
        "never",
        "--config",
        str(config_path),
        str(prose_file),
    ]
    result = await runner.run(argv, work, work)
    check_result_ok("typos", result, frozenset({0, 2}))
    return AdapterResult(hits=parse_typos_json(result.stdout, prose), warnings=warnings)


# --- harper-cli ------------------------------------------------------------------------


def parse_harper_output(output: str, prose: str) -> list[ProseHit]:
    """Parse ``harper-cli lint --format json`` (or compact) output into hits."""
    starts = line_starts(prose)
    stripped = output.strip()
    if not stripped:
        return []
    if stripped.startswith("["):
        return _parse_harper_json(stripped, starts)
    hits: list[ProseHit] = []
    for raw_line in output.splitlines():
        match = _HARPER_LINE_RE.match(raw_line.strip())
        if match:
            hits.append(
                ProseHit(
                    offset=offset_for_line_col(starts, int(match.group(1)), int(match.group(2))),
                    message=match.group(3).strip(),
                    suggestion="Review the Harper grammar/spelling suggestion.",
                    rule_id="harper",
                )
            )
    if not hits:
        raise PreparationError("Could not parse harper-cli output")
    return hits


def _parse_harper_json(stripped: str, starts: list[int]) -> list[ProseHit]:
    """Parse ``harper-cli lint --format json`` array output."""
    try:
        data = json.loads(stripped)
    except json.JSONDecodeError as error:
        raise PreparationError(f"Could not parse harper-cli JSON output: {error}") from error
    if not isinstance(data, list):
        raise PreparationError("harper-cli JSON output is not a list")
    hits: list[ProseHit] = []
    for file_entry in data:
        if not isinstance(file_entry, dict):
            continue
        lints = file_entry.get("lints")
        if not isinstance(lints, list):
            continue
        for item in lints:
            if not isinstance(item, dict):
                continue
            line = safe_int(item.get("line"), 1, field_name="line", tool="harper-cli")
            col = safe_int(item.get("column"), 1, field_name="column", tool="harper-cli")
            rule = str(item.get("rule") or "harper")
            msg = str(item.get("message") or "Prose lint note")
            suggestions = item.get("suggestions")
            sugg_list = [str(s) for s in suggestions[:3]] if isinstance(suggestions, list) else []
            sugg = (
                "; ".join(sugg_list)
                if sugg_list
                else "Review the Harper grammar/spelling suggestion."
            )
            hits.append(
                ProseHit(
                    offset=offset_for_line_col(starts, line, col),
                    message=f"{rule}: {msg}",
                    suggestion=sugg,
                    rule_id=rule,
                    details={"suggestions": sugg_list} if sugg_list else None,
                )
            )
    return hits


async def run_harper(
    work: Path,
    runner: CommandRunner,
    prose: str,
    options: ProseCheckOptions,
    accept_words: Sequence[str],
) -> AdapterResult:
    """Run ``harper-cli`` inside an isolated ``HOME`` with staged dictionary and dialect."""
    work.mkdir(parents=True, exist_ok=True)
    work = work.resolve()
    prose_file = work / "prose.txt"
    prose_file.write_text(prose, encoding="utf-8")
    user_dict, file_dicts = stage_harper_workspace(work, accept_words)
    ignore_rules = list(options.harper_ignore_rules)
    # Blanking LaTeX commands/math leaves runs of spaces (and spaces before punctuation);
    # suppress Spaces/NoFrenchSpaces noise unless the user explicitly requested them.
    for blanking_rule in ("Spaces", "NoFrenchSpaces"):
        if blanking_rule not in options.harper_only_rules and blanking_rule not in ignore_rules:
            ignore_rules.append(blanking_rule)
    argv = [
        "harper-cli",
        "lint",
        "--format",
        "json",
        "--quiet",
        "--no-parallel",
        "-d",
        harper_dialect(options.language),
        "-u",
        str(user_dict),
        "-f",
        str(file_dicts),
    ]
    for rule in ignore_rules:
        argv.extend(["--ignore", rule])
    for rule in options.harper_only_rules:
        argv.extend(["--only", rule])
    argv.append(str(prose_file))
    result = await runner.run(argv, work, work, options=RunOptions(provide_isolated_home=True))
    check_result_ok("harper-cli", result, frozenset({0, 1}))
    warnings = [
        match.group(0).strip() for match in _HARPER_UNKNOWN_RULE_RE.finditer(result.stderr or "")
    ]
    return AdapterResult(hits=parse_harper_output(result.stdout, prose), warnings=warnings)


# --- Vale ------------------------------------------------------------------------------


def parse_vale_json(output: str, prose: str) -> list[ProseHit]:
    """Parse ``vale --output=JSON`` output into :class:`ProseHit` entries."""
    stripped = output.strip()
    if not stripped:
        raise PreparationError("Vale produced empty JSON output")
    try:
        data = json.loads(stripped)
    except json.JSONDecodeError as error:
        raise PreparationError(f"Could not parse Vale JSON output: {error}") from error
    if not isinstance(data, dict):
        raise PreparationError("Vale JSON output is not an object")
    starts = line_starts(prose)
    hits: list[ProseHit] = []
    for entries in data.values():
        if not isinstance(entries, list):
            continue
        for item in entries:
            if not isinstance(item, dict):
                continue
            line = safe_int(item.get("Line"), 1, field_name="Line", tool="vale")
            span = item.get("Span")
            col = (
                safe_int(span[0], 1, field_name="Span[0]", tool="vale")
                if isinstance(span, list) and span
                else 1
            )
            msg = str(item.get("Message") or "Prose lint note")
            check = str(item.get("Check") or "vale")
            severity = str(item.get("Severity") or "")
            link = str(item.get("Link") or "")
            action = item.get("Action") if isinstance(item.get("Action"), dict) else {}
            params = action.get("Params") if isinstance(action.get("Params"), list) else []
            sugg = (
                "Suggested replacement: " + ", ".join(str(p) for p in params[:3])
                if params
                else "Review the Vale prose suggestion."
            )
            details: dict[str, object] = {}
            if severity:
                details["vale_severity"] = severity
            if link:
                details["link"] = link
            hits.append(
                ProseHit(
                    offset=offset_for_line_col(starts, line, col),
                    message=f"{check}: {msg}",
                    suggestion=sugg,
                    rule_id=check,
                    details=details or None,
                )
            )
    return hits


async def run_vale(
    root: Path,
    work: Path,
    runner: CommandRunner,
    prose: str,
    options: ProseCheckOptions,
    accept_words: Sequence[str],
) -> AdapterResult:
    """Run offline ``vale`` with staged ``.vale.ini``, styles and v3 ``Fledge`` vocab."""
    work.mkdir(parents=True, exist_ok=True)
    work = work.resolve()
    prose_file = work / "prose.txt"
    prose_file.write_text(prose, encoding="utf-8")
    vale_ini, warnings = stage_vale_workspace(root, work, options, accept_words)
    argv = [
        "vale",
        "--no-global",
        f"--config={vale_ini}",
        "--output=JSON",
        str(prose_file),
    ]
    result = await runner.run(argv, work, work)
    check_result_ok("vale", result, frozenset({0, 1}))
    return AdapterResult(hits=parse_vale_json(result.stdout, prose), warnings=warnings)


# --- Hunspell --------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _HunspellSegment:
    """One stdin line sent to ``hunspell -a`` and its exact origin in ``prose``."""

    line_num: int
    col_offset: int
    text: str


def _split_line_by_utf8_bytes(line: str, max_bytes: int) -> list[tuple[int, str]]:
    """Split ``line`` into ``(char_offset, chunk)`` pieces each ``<= max_bytes`` UTF-8 bytes."""
    if len(line.encode("utf-8")) <= max_bytes:
        return [(0, line)]
    pieces: list[tuple[int, str]] = []
    cursor = 0
    total = len(line)
    while cursor < total:
        # Advance character-by-character tracking exact UTF-8 byte count and last space break.
        byte_count = 0
        end = cursor
        last_space_end: int | None = None
        while end < total:
            ch = line[end]
            ch_bytes = len(ch.encode("utf-8"))
            if byte_count + ch_bytes > max_bytes and end > cursor:
                break
            byte_count += ch_bytes
            end += 1
            if ch == " ":
                last_space_end = end
        if end < total and last_space_end is not None and last_space_end > cursor:
            end = last_space_end
        pieces.append((cursor, line[cursor:end]))
        cursor = end
    return pieces


def prepare_hunspell_stdin(prose: str) -> tuple[str, list[_HunspellSegment]]:
    """Build terse ``hunspell -a`` stdin with ``^`` escaping and UTF-8 byte-bounded wrapping."""
    segments: list[_HunspellSegment] = []
    out_lines: list[str] = ["!"]
    # Reserve 2 bytes for the leading '^' escape and trailing '\n'.
    payload_limit = _HUNSPELL_MAX_LINE_BYTES - 2
    # Split strictly on '\n' so line numbers stay 1:1 with line_starts(prose) even if
    # form feeds (\f) or Unicode line separators (\u2028) appear in prose.
    raw_lines = prose.split("\n")
    if raw_lines and raw_lines[-1] == "" and prose.endswith("\n"):
        raw_lines = raw_lines[:-1]
    for line_idx, raw_line in enumerate(raw_lines, start=1):
        line = raw_line.replace("\r", " ")
        for col_offset, chunk in _split_line_by_utf8_bytes(line, payload_limit):
            segments.append(_HunspellSegment(line_idx, col_offset, chunk))
            out_lines.append("^" + chunk)
    return "\n".join(out_lines) + "\n", segments


def _resolve_hunspell_col(segment_text: str, raw_offset: int, orig: str) -> int:
    """Map Hunspell's ``offset`` (after ``^``) via code-point first, then UTF-8 byte fallback."""
    pos = max(0, raw_offset - 1)
    if segment_text[pos : pos + len(orig)] == orig:
        return pos
    raw_bytes = ("^" + segment_text).encode("utf-8")
    clamped = max(1, min(raw_offset, len(raw_bytes)))
    char_pos = len(raw_bytes[:clamped].decode("utf-8", errors="ignore")) - 1
    if char_pos >= 0 and segment_text[char_pos : char_pos + len(orig)] == orig:
        return char_pos
    found = segment_text.find(orig, max(0, pos - 4))
    return found if found != -1 else pos


def parse_hunspell_output(
    output: str,
    prose: str,
    segments: Sequence[_HunspellSegment],
) -> list[ProseHit]:
    """Parse terse ``hunspell -a`` stdout into exact :class:`ProseHit` entries."""
    starts = line_starts(prose)
    hits: list[ProseHit] = []
    lines = output.splitlines()
    start_idx = 1 if lines and lines[0].startswith("@(#)") else 0
    seg_idx = 0
    for raw_line in lines[start_idx:]:
        if not raw_line:
            seg_idx += 1
            continue
        if seg_idx >= len(segments):
            break
        seg = segments[seg_idx]
        if (match := _HUNSPELL_AMPER_RE.match(raw_line)) is not None:
            orig, raw_off, rest = match.group(1), int(match.group(2)), match.group(3)
            suggestions = [s.strip() for s in rest.split(",") if s.strip()][:5]
            col_0 = seg.col_offset + _resolve_hunspell_col(seg.text, raw_off, orig)
            sugg = (
                "Replace with: " + ", ".join(repr(s) for s in suggestions[:3])
                if suggestions
                else "Review spelling."
            )
            hits.append(
                ProseHit(
                    offset=offset_for_line_col(starts, seg.line_num, col_0 + 1),
                    message=f"Unknown word {orig!r}"
                    + (f" -> {', '.join(suggestions[:3])}" if suggestions else ""),
                    suggestion=sugg,
                    rule_id="hunspell.spelling",
                    details={"word": orig, "suggestions": suggestions},
                )
            )
        elif (match := _HUNSPELL_HASH_RE.match(raw_line)) is not None:
            orig, raw_off = match.group(1), int(match.group(2))
            col_0 = seg.col_offset + _resolve_hunspell_col(seg.text, raw_off, orig)
            hits.append(
                ProseHit(
                    offset=offset_for_line_col(starts, seg.line_num, col_0 + 1),
                    message=f"Unknown word {orig!r} (no suggestions)",
                    suggestion="Check spelling or add the term to prose_checks.accept_words.",
                    rule_id="hunspell.spelling",
                    details={"word": orig, "suggestions": []},
                )
            )
    return hits


async def run_hunspell(
    work: Path,
    runner: CommandRunner,
    prose: str,
    options: ProseCheckOptions,
    accept_words: Sequence[str],
) -> AdapterResult:
    """Run ``hunspell -a -i UTF-8`` over stdin with staged personal dict and ``DICPATH``."""
    work.mkdir(parents=True, exist_ok=True)
    work = work.resolve()
    staged = stage_hunspell_workspace(work, options, accept_words)
    stdin_text, segments = prepare_hunspell_stdin(prose)
    argv = [
        "hunspell",
        "-a",
        "-i",
        "UTF-8",
        "-d",
        ",".join(staged.dictionaries),
        "-p",
        str(staged.personal_dic),
    ]
    extra_env = (("DICPATH", staged.dicpath),) if staged.dicpath else ()
    result = await runner.run(
        argv,
        work,
        work,
        options=RunOptions(stdin_text=stdin_text, extra_env=extra_env, provide_isolated_home=False),
    )
    if result.returncode != 0 and "Can't open affix or dictionary" in (result.stderr or ""):
        dicts = ", ".join(staged.dictionaries)
        raise PreparationError(
            f"Hunspell dictionary not found ({dicts}). Install dictionary files in "
            "/Library/Spelling (macOS) or /usr/share/hunspell (Linux), or set "
            "prose_checks.hunspell_dictionary_paths."
        )
    check_result_ok("hunspell", result, frozenset({0}))
    return AdapterResult(hits=parse_hunspell_output(result.stdout, prose, segments))
