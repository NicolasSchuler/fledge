"""Sandboxed adapters for ``proselint``, GNU ``diction``, GNU ``style`` and ``languagetool`` CLI."""

from __future__ import annotations

import bisect
import json
import re
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from ...core.errors import PreparationError, ToolUnavailableError
from ...core.languagetool_schema import Utf16IndexMap, parse_languagetool_json
from ...core.options.prose_check_options import ProseCheckOptions
from ...runtime.command_runner import CommandRunner, RunOptions
from ...runtime.jvm_launcher import (
    JVM_MIN_MEMORY_MB,
    JVM_OPEN_FILES,
    build_jvm_jar_argv,
    resolve_jvm_jar_tool,
)
from ._prose_adapters import (
    AdapterResult,
    ProseHit,
    check_result_ok,
    line_starts,
    offset_for_line_col,
    safe_int,
)
from ._prose_config import (
    diction_language,
    stage_diction_phrase_file,
    stage_proselint_config,
    style_language,
)

_VERSION_PAIR_RE = re.compile(r"(\d+)\.(\d+)")
# Matches GNU diction/style 1.11 ("file:line: msg") and 1.14 ("file:line.col-end.col: msg").
_GNU_LOC_RE = re.compile(r"^.+?:(\d+)(?:\.(\d+)(?:-\d+\.\d+)?)?:\s*(.*)$")
_DICTION_BRACKET_RE = re.compile(r"\[([^\[\]]+?)\]")
_ASCII_TRANSLATION = str.maketrans(
    {
        "\u2018": "'",
        "\u2019": "'",
        "\u201c": '"',
        "\u201d": '"',
        "\u2013": "-",
        "\u2014": "-",
        "\u2026": ".",
        "\u00a0": " ",
        "\u2009": " ",
        "\u202f": " ",
    }
)
_STYLE_FLOAT_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("kincaid", re.compile(r"Kincaid:\s*(-?\d+(?:\.\d+)?)")),
    ("ari", re.compile(r"ARI:\s*(-?\d+(?:\.\d+)?)")),
    ("coleman_liau", re.compile(r"Coleman-Liau:\s*(-?\d+(?:\.\d+)?)")),
    ("flesch", re.compile(r"Flesch Index:\s*(-?\d+(?:\.\d+)?)")),
    ("fog", re.compile(r"Fog Index:\s*(-?\d+(?:\.\d+)?)")),
    ("lix", re.compile(r"Lix:\s*(-?\d+(?:\.\d+)?)")),
    ("smog", re.compile(r"SMOG-Grading:\s*(-?\d+(?:\.\d+)?)")),
)
_STYLE_INT_PATTERNS: tuple[tuple[str, tuple[re.Pattern[str], ...]], ...] = (
    ("words", (re.compile(r"\b(\d+)\s+words\b"),)),
    ("sentences", (re.compile(r"\b(\d+)\s+sentences\b"),)),
    (
        "passive_pct",
        (
            # GNU style 1.11/1.14 actual printf: "25% (1) passive sentences".
            re.compile(r"\b(\d+)%\s*\(\d+\)\s+passive sentences\b"),
            re.compile(r"passive sentences\s+(\d+)%"),
        ),
    ),
    (
        "nominalizations",
        (
            # GNU style 1.11/1.14 actual printf: "nominalizations 3% (2)".
            re.compile(r"nominalizations\s+\d+(?:\.\d+)?%\s*\((\d+)\)"),
            re.compile(r"\b(\d+)\s+nominalizations?\b"),
        ),
    ),
)
# Hard token ceiling in LanguageTool's CommandLineParser.java:36.
_LANGUAGETOOL_MAX_CLI_ARGS = 14


@dataclass(frozen=True, slots=True)
class StyleReadabilityResult:
    """Output of GNU ``style`` readability analysis (``STY403``)."""

    metrics: dict[str, object]
    hits: list[ProseHit]
    warnings: list[str]


# --- proselint (v0.16+ modern and v0.13/v0.14 legacy) ----------------------------------


async def _proselint_is_modern(work: Path, runner: CommandRunner) -> bool:
    """Detect whether the installed ``proselint`` is v0.16+ (modern) or v0.13/v0.14."""
    version_text = ""
    try:
        info = await runner.tool_version(["proselint", "--version"], work)
        version_text = " ".join(info.version)
    except PreparationError:
        try:
            info = await runner.tool_version(["proselint", "version"], work)
            version_text = " ".join(info.version)
        except PreparationError:
            return True
    match = _VERSION_PAIR_RE.search(version_text)
    if not match:
        return True
    return (int(match.group(1)), int(match.group(2))) >= (0, 16)


def _proselint_hit_from_legacy(item: dict[str, object], starts: list[int]) -> ProseHit:
    """Convert one proselint v0.13/v0.14 error object into a :class:`ProseHit`."""
    line = safe_int(item.get("line"), 1, field_name="line", tool="proselint")
    col = safe_int(item.get("column"), 1, field_name="column", tool="proselint")
    check = str(item.get("check") or "proselint")
    msg = str(item.get("message") or "Proselint note")
    repl = item.get("replacements")
    sugg = (
        f"Consider replacing with {repl!r}."
        if isinstance(repl, str) and repl
        else ("Review the proselint editorial suggestion.")
    )
    return ProseHit(
        offset=offset_for_line_col(starts, line, col),
        message=f"{check}: {msg}",
        suggestion=sugg,
        rule_id=check,
    )


def _proselint_hit_from_modern(item: dict[str, object], starts: list[int]) -> ProseHit:
    """Convert one proselint v0.16+ diagnostic object into a :class:`ProseHit`."""
    pos = item.get("pos")
    if isinstance(pos, list) and len(pos) >= 2:
        line = safe_int(pos[0], 1, field_name="pos[0]", tool="proselint")
        col = safe_int(pos[1], 1, field_name="pos[1]", tool="proselint")
    else:
        line, col = 1, 1
    check = str(item.get("check_path") or item.get("check") or "proselint")
    msg = str(item.get("message") or "Proselint note")
    repl = item.get("replacements")
    if isinstance(repl, list) and repl:
        sugg = "Consider replacing with: " + ", ".join(repr(str(r)) for r in repl[:3])
    elif isinstance(repl, str) and repl:
        sugg = f"Consider replacing with {repl!r}."
    else:
        sugg = "Review the proselint editorial suggestion."
    return ProseHit(
        offset=offset_for_line_col(starts, line, col),
        message=f"{check}: {msg}",
        suggestion=sugg,
        rule_id=check,
    )


def parse_proselint_json(output: str, prose: str) -> list[ProseHit]:
    """Parse either proselint v0.16+ (``result``) or legacy v0.13/v0.14 (``data.errors``) JSON."""
    stripped = output.strip()
    if not stripped:
        return []
    try:
        payload = json.loads(stripped)
    except json.JSONDecodeError as error:
        raise PreparationError(f"Could not parse proselint JSON output: {error}") from error
    if not isinstance(payload, dict):
        raise PreparationError("proselint JSON output is not an object")
    starts = line_starts(prose)
    hits: list[ProseHit] = []
    if isinstance(payload.get("result"), dict):
        for entry in payload["result"].values():
            if not isinstance(entry, dict):
                continue
            file_error = entry.get("error")
            if file_error:
                raise PreparationError(f"proselint reported an error: {file_error}")
            diagnostics = entry.get("diagnostics")
            if isinstance(diagnostics, list):
                hits.extend(
                    _proselint_hit_from_modern(item, starts)
                    for item in diagnostics
                    if isinstance(item, dict)
                )
        return hits
    data = payload.get("data")
    if isinstance(data, dict) and isinstance(data.get("errors"), list):
        hits.extend(
            _proselint_hit_from_legacy(item, starts)
            for item in data["errors"]
            if isinstance(item, dict)
        )
        return hits
    raise PreparationError("proselint JSON output has an unrecognized schema")


async def run_proselint(
    root: Path,
    work: Path,
    runner: CommandRunner,
    prose: str,
    options: ProseCheckOptions,
) -> AdapterResult:
    """Run ``proselint`` (v0.16+ or legacy) under an isolated ``HOME`` with ``PYTHONUTF8=1``."""
    work.mkdir(parents=True, exist_ok=True)
    work = work.resolve()
    prose_file = work / "prose.txt"
    prose_file.write_text(prose, encoding="utf-8")
    config_path, warnings = stage_proselint_config(root, work, options)
    modern = await _proselint_is_modern(work, runner)
    if modern:
        argv = [
            "proselint",
            "check",
            "--output-format",
            "json",
            "--config",
            str(config_path),
            str(prose_file),
        ]
    else:
        argv = ["proselint", "--json", "--config", str(config_path), str(prose_file)]
    result = await runner.run(
        argv,
        work,
        work,
        options=RunOptions(provide_isolated_home=True, extra_env=(("PYTHONUTF8", "1"),)),
    )
    check_result_ok("proselint", result, frozenset({0, 1}))
    if result.returncode == 1 and not result.stdout.strip():
        first_err = next((line.strip() for line in result.stderr.splitlines() if line.strip()), "")
        detail = f": {first_err[:200]}" if first_err else ""
        raise PreparationError(f"proselint exited with status 1 and no JSON output{detail}")
    return AdapterResult(hits=parse_proselint_json(result.stdout, prose), warnings=warnings)


# --- GNU diction & style (ASCII-safe normalization, 1.11 + 1.14 parsers) ---------------


def normalize_ascii_for_gnu(prose: str) -> str:
    """Fold UTF-8 prose to ASCII and guard leading ``#`` while preserving 1:1 line numbers."""
    out_lines: list[str] = []
    for line in prose.split("\n"):
        folded = unicodedata.normalize("NFKD", line.translate(_ASCII_TRANSLATION))
        ascii_line = "".join(
            ch if 32 <= ord(ch) < 127 or ch == "\t" else ("" if unicodedata.combining(ch) else " ")
            for ch in folded
        )
        # GNU diction/style sentence.c interprets '#' at column 0 as a cpp #line directive.
        if ascii_line.startswith("#"):
            ascii_line = " " + ascii_line
        out_lines.append(ascii_line)
    return "\n".join(out_lines)


def _group_gnu_records(output: str) -> list[tuple[int, int, str]]:
    """Group ``file:line:`` / ``file:line.col-end.col:`` records including wrapped continuations."""
    records: list[tuple[int, int, str]] = []
    current: tuple[int, int, list[str]] | None = None
    for raw_line in output.splitlines():
        if not raw_line.strip():
            if current is not None:
                records.append((current[0], current[1], " ".join(current[2])))
                current = None
            continue
        match = _GNU_LOC_RE.match(raw_line)
        if match is not None:
            if current is not None:
                records.append((current[0], current[1], " ".join(current[2])))
            line_num = int(match.group(1))
            col_num = int(match.group(2)) if match.group(2) else 1
            current = (line_num, col_num, [match.group(3).strip()])
        elif current is not None:
            current[2].append(raw_line.strip())
    if current is not None:
        records.append((current[0], current[1], " ".join(current[2])))
    return records


def _find_diction_phrase_offset(
    norm_prose: str,
    norm_starts: list[int],
    prose_starts: list[int],
    start_line: int,
    start_col: int,
    phrase: str,
    search_from: int,
) -> tuple[int, int]:
    """Locate a flagged ``diction`` phrase in ``norm_prose`` and map back to ``prose``."""
    base_norm = offset_for_line_col(norm_starts, start_line, start_col)
    window_start = max(base_norm, search_from)
    tokens = phrase.split()
    if not tokens:
        return offset_for_line_col(prose_starts, start_line, start_col), window_start
    pattern = re.compile(r"\s+".join(re.escape(tok) for tok in tokens), re.IGNORECASE)
    found = pattern.search(norm_prose, window_start, window_start + 1500)
    if found is None:
        return offset_for_line_col(prose_starts, start_line, start_col), window_start
    norm_pos = found.start()
    line_idx = bisect.bisect_right(norm_starts, norm_pos) - 1
    col_0 = norm_pos - norm_starts[line_idx]
    return offset_for_line_col(prose_starts, line_idx + 1, col_0 + 1), found.end()


def parse_diction_output(output: str, prose: str) -> list[ProseHit]:
    """Parse GNU ``diction -s`` output (versions 1.11 and 1.14) into phrase-located hits."""
    prose_starts = line_starts(prose)
    norm_prose = normalize_ascii_for_gnu(prose)
    norm_starts = line_starts(norm_prose)
    hits: list[ProseHit] = []
    for line_num, col_num, sentence in _group_gnu_records(output):
        matches = list(_DICTION_BRACKET_RE.finditer(sentence))
        if not matches:
            continue
        cursor = offset_for_line_col(norm_starts, line_num, col_num)
        for bracket in matches:
            content = bracket.group(1).strip()
            if "->" in content:
                phrase, _, advice = content.partition("->")
                phrase, advice = phrase.strip(), advice.strip()
                msg = f"Wordy/cliche phrase {phrase!r} -> {advice}"
                sugg = f"Consider replacing {phrase!r}: {advice}."
            else:
                phrase = content
                msg = f"Flagged phrase {content!r}"
                sugg = f"Consider rewording {content!r}."
            offset, cursor = _find_diction_phrase_offset(
                norm_prose, norm_starts, prose_starts, line_num, col_num, phrase, cursor
            )
            hits.append(ProseHit(offset=offset, message=msg, suggestion=sugg, rule_id="diction"))
    return hits


async def run_diction(
    root: Path,
    work: Path,
    runner: CommandRunner,
    prose: str,
    options: ProseCheckOptions,
) -> AdapterResult:
    """Run GNU ``diction`` over ASCII-normalized ``prose``."""
    work.mkdir(parents=True, exist_ok=True)
    work = work.resolve()
    ascii_file = work / "prose.txt"
    ascii_file.write_text(normalize_ascii_for_gnu(prose), encoding="utf-8")
    phrase_file = stage_diction_phrase_file(root, work, options)
    argv = ["diction", "-s", "-L", diction_language(options.language)]
    if options.diction_beginner:
        argv.append("-b")
    if options.diction_ignore_double_words:
        argv.append("-d")
    if phrase_file is not None:
        argv.extend(["-f", str(phrase_file)])
    argv.append(str(ascii_file))
    result = await runner.run(argv, work, work)
    check_result_ok("diction", result, frozenset({0}))
    return AdapterResult(hits=parse_diction_output(result.stdout, prose))


def parse_style_metrics(output: str) -> dict[str, object]:
    """Extract numeric readability metrics from GNU ``style`` summary output."""
    metrics: dict[str, object] = {}
    for key, pattern in _STYLE_FLOAT_PATTERNS:
        if (match := pattern.search(output)) is not None:
            metrics[key] = float(match.group(1))
    for key, patterns in _STYLE_INT_PATTERNS:
        for pattern in patterns:
            if (match := pattern.search(output)) is not None:
                metrics[key] = int(match.group(1))
                break
    return metrics


def _parse_style_sentences(
    output: str,
    prose: str,
    *,
    kind: str,
    label: str,
    suggestion: str,
) -> list[ProseHit]:
    """Parse GNU ``style`` per-sentence alert lines into :class:`ProseHit` entries."""
    starts = line_starts(prose)
    hits: list[ProseHit] = []
    for line_num, col_num, sentence in _group_gnu_records(output):
        excerpt = sentence if len(sentence) <= 90 else sentence[:87] + "..."
        hits.append(
            ProseHit(
                offset=offset_for_line_col(starts, line_num, col_num),
                message=f"{label}: {excerpt}",
                suggestion=suggestion,
                rule_id=f"style.{kind}",
                details={"readability_alert": kind},
            )
        )
    return hits


def _style_alert_specs(options: ProseCheckOptions) -> list[tuple[list[str], str, str, str]]:
    """Build ``(flags, kind, label, suggestion)`` specs for enabled GNU ``style`` alerts."""
    specs: list[tuple[list[str], str, str, str]] = []
    if options.style_max_sentence_words is not None:
        limit = options.style_max_sentence_words
        specs.append(
            (
                ["-l", str(limit)],
                "long_sentence",
                f"Sentence exceeds {limit} words",
                "Split the sentence or tighten wording for readability.",
            )
        )
    if options.style_max_ari is not None:
        limit_ari = options.style_max_ari
        specs.append(
            (
                ["-r", f"{limit_ari:g}"],
                "high_ari",
                f"Sentence readability grade (ARI) exceeds {limit_ari:g}",
                "Simplify sentence structure or vocabulary to lower reading grade.",
            )
        )
    if options.style_report_passive:
        specs.append(
            (
                ["-p"],
                "passive_voice",
                "Sentence uses passive voice",
                "Consider rewriting in active voice where clearer.",
            )
        )
    if options.style_report_nominalizations:
        specs.append(
            (
                ["-N"],
                "nominalization",
                "Sentence contains nominalization",
                "Consider replacing nominalizations with direct verbs.",
            )
        )
    return specs


async def run_gnu_style(
    work: Path,
    runner: CommandRunner,
    prose: str,
    options: ProseCheckOptions,
) -> StyleReadabilityResult:
    """Run GNU ``style`` for document readability metrics and optional sentence alerts."""
    work.mkdir(parents=True, exist_ok=True)
    work = work.resolve()
    ascii_file = work / "prose.txt"
    ascii_file.write_text(normalize_ascii_for_gnu(prose), encoding="utf-8")
    lang = style_language(options.language)
    metrics: dict[str, object] = {}
    hits: list[ProseHit] = []
    alert_specs = _style_alert_specs(options)

    if options.style_report_metrics or not alert_specs:
        summary_res = await runner.run(["style", "-L", lang, str(ascii_file)], work, work)
        check_result_ok("style", summary_res, frozenset({0}))
        metrics = parse_style_metrics(summary_res.stdout)

    for flags, kind, label, suggestion in alert_specs:
        res = await runner.run(["style", "-L", lang, *flags, str(ascii_file)], work, work)
        check_result_ok("style", res, frozenset({0}))
        if not metrics and options.style_report_metrics:
            metrics = parse_style_metrics(res.stdout)
        hits.extend(
            _parse_style_sentences(res.stdout, prose, kind=kind, label=label, suggestion=suggestion)
        )
    return StyleReadabilityResult(metrics=metrics, hits=hits, warnings=[])


# --- Offline LanguageTool CLI (shared JSON parser & JVM launcher) ----------------------


def build_languagetool_cli_args(prose_file: Path, options: ProseCheckOptions) -> list[str]:
    """Build LanguageTool CLI flags within its hard 14-token argument limit."""
    args: list[str] = ["--json", "-c", "utf-8", "-l", options.language]
    if options.languagetool_mother_tongue:
        args.extend(["-m", options.languagetool_mother_tongue])
    if options.languagetool_level != "default":
        # LanguageTool CLI requires UPPERCASE level names (unlike lowercase in the HTTP API).
        args.extend(["--level", options.languagetool_level.upper()])
    disabled_rules = list(options.languagetool_disabled_rules)
    if not options.languagetool_enabled_only and "WHITESPACE_RULE" not in disabled_rules:
        disabled_rules.append("WHITESPACE_RULE")
    if disabled_rules:
        args.extend(["-d", ",".join(disabled_rules)])
    if options.languagetool_enabled_rules:
        args.extend(["-e", ",".join(options.languagetool_enabled_rules)])
    if options.languagetool_disabled_categories:
        args.extend(["--disablecategories", ",".join(options.languagetool_disabled_categories)])
    if options.languagetool_enabled_categories:
        args.extend(["--enablecategories", ",".join(options.languagetool_enabled_categories)])
    if options.languagetool_enabled_only:
        args.append("-eo")
    args.append(str(prose_file))
    if len(args) > _LANGUAGETOOL_MAX_CLI_ARGS:
        raise PreparationError(
            f"LanguageTool CLI accepts at most {_LANGUAGETOOL_MAX_CLI_ARGS} arguments "
            f"(built {len(args)}). Combine rule/category options or use the online/server "
            "LanguageTool API (online_checks.online_languagetool)."
        )
    return args


def _effective_languagetool_memory_mb(runner: CommandRunner, requested_mb: int) -> int:
    """Clamp LanguageTool CLI memory to the runner's runtime limit and active task lease."""
    cap = requested_mb
    limits = getattr(runner, "limits", None)
    max_mem = getattr(limits, "max_memory_mb", None) if limits is not None else None
    if isinstance(max_mem, int) and not isinstance(max_mem, bool):
        cap = min(cap, max_mem)
    budget = getattr(runner, "budget", None)
    lease = getattr(budget, "current_lease", None) if budget is not None else None
    lease_mem = getattr(lease, "memory_mb", None) if lease is not None else None
    if isinstance(lease_mem, int) and not isinstance(lease_mem, bool):
        cap = min(cap, lease_mem)
    if cap < JVM_MIN_MEMORY_MB:
        raise PreparationError(
            f"LanguageTool CLI requires at least {JVM_MIN_MEMORY_MB} MiB of memory, "
            f"but only {cap} MiB is available under the current memory limits."
        )
    return cap


async def run_languagetool_cli(
    work: Path,
    runner: CommandRunner,
    prose: str,
    options: ProseCheckOptions,
    accept_words: Sequence[str],
) -> AdapterResult:
    """Run offline ``languagetool --json`` via bounded direct JVM launch (or wrapper fallback)."""
    work.mkdir(parents=True, exist_ok=True)
    work = work.resolve()
    prose_file = work / "prose.txt"
    prose_file.write_text(prose, encoding="utf-8")
    lt_args = build_languagetool_cli_args(prose_file, options)

    jvm_tmp = work / "jvm-tmp"
    jvm_home = work / "jvm-home"
    jvm_tmp.mkdir(parents=True, exist_ok=True)
    jvm_home.mkdir(parents=True, exist_ok=True)

    spec = None
    try:
        spec = resolve_jvm_jar_tool("languagetool", "languagetool-commandline.jar")
    except ToolUnavailableError:
        spec = None

    effective_memory_mb = _effective_languagetool_memory_mb(
        runner, options.languagetool_cli_memory_mb
    )
    argv = (
        build_jvm_jar_argv(
            spec,
            lt_args,
            tmp_dir=jvm_tmp,
            home_dir=jvm_home,
            memory_mb=effective_memory_mb,
        )
        if spec is not None
        else ["languagetool", *lt_args]
    )
    result = await runner.run(
        argv,
        work,
        work,
        memory_mb=effective_memory_mb,
        options=RunOptions(jvm_mode=(spec is not None), open_files=JVM_OPEN_FILES),
    )
    check_result_ok("languagetool", result, frozenset({0}))
    parsed = parse_languagetool_json(result.stdout)
    index_map = Utf16IndexMap(prose)
    accept_set = frozenset(accept_words)
    hits: list[ProseHit] = []
    for match in parsed.matches:
        py_start = index_map.to_py_index(match.offset_utf16, strict=True)
        py_end = index_map.to_py_index(match.offset_utf16 + match.length_utf16, strict=True)
        if (
            accept_set
            and (match.issue_type == "misspelling" or match.category_id == "TYPOS")
            and prose[py_start:py_end] in accept_set
        ):
            continue
        headline = match.short_message or match.message
        sugg = (
            "Replace with: " + ", ".join(repr(r) for r in match.replacements[:3])
            if match.replacements
            else match.message
        )
        hits.append(
            ProseHit(
                offset=py_start,
                message=f"{match.rule_id}: {headline}",
                suggestion=sugg,
                rule_id=match.rule_id,
                details={
                    "category": match.category_id,
                    "issue_type": match.issue_type,
                    "replacements": list(match.replacements[:3]),
                },
            )
        )
    warnings: list[str] = []
    if parsed.incomplete_results:
        warnings.append(
            "LanguageTool CLI reported incomplete results"
            + (f": {parsed.incomplete_reason}" if parsed.incomplete_reason else ".")
        )
    return AdapterResult(hits=hits, warnings=warnings, incomplete=parsed.incomplete_results)
