r"""Opt-in manuscript word-count check via sandboxed TeXcount (``MAN023``).

Runs hardened ``texcount`` on a disposable workspace copy of the project so safe
``%TC:ignore`` and ``%TC:group`` directives and ``\input`` trees are honored accurately,
while refusing ``%TC:template`` spoofing, ``%TC:fileinclude``, Perl 2-argument ``open()``
pipe/path escapes, and Perl glob metacharacters in ``main``.
"""

from __future__ import annotations

import re
import secrets
import shutil
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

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
_FORBIDDEN_TC_DIRECTIVE_RE = re.compile(
    r"%+TC:[\t\f\v ]*(newtemplate|template|fileinclude|insert|subst)\b", re.IGNORECASE
)
_LINE_BREAK_RE = re.compile(r"\r\n|\n|\r")
_UNSAFE_INCLUDE_RE = re.compile(
    r"(?:^|[^\\])(?:\\\\)*\\(?:input|include|subfile|InputIfFileExists)"
    r"\s*(?:\{([^}]*)\}|([^\s{}%]+))"
)
_IMPORT_INCLUDE_RE = re.compile(
    r"(?:^|[^\\])(?:\\\\)*\\(?:sub)?(?:import|includefrom|inputfrom)\*?"
    r"\s*\{([^}]*)\}\s*\{([^}]*)\}"
)
_TEXCOUNT_DIAGNOSTIC_ERROR_RE = re.compile(
    r"Unknown state key|Invalid TC|Invalid option", re.IGNORECASE
)
_PERL_UNSAFE_PATH_CHARS = frozenset('|<>+"*?[]{}~\0\r\n')
# Only stage TeX/text inputs that TeXcount can legitimately read (plus ``main`` itself).
# Skipping binary media (PDF/PNG/JPG/etc.) and TeX class/package files (.cls/.sty/.bst)
# avoids blowing ByteBudget on large figures and false-positiving on template internals.
_TEXCOUNT_STAGE_SUFFIXES = frozenset(
    {
        "",
        ".tex",
        ".ltx",
        ".latex",
        ".inc",
        ".txt",
        ".bbl",
        ".tikz",
        ".pgf",
        ".pdf_tex",
        ".eps_tex",
        ".ps_tex",
        ".tab",
        ".tbl",
    }
)


@dataclass(frozen=True, slots=True)
class TexcountSummary:
    """Structured word-count summary parsed from a nonce-delimited TeXcount template line."""

    total: int
    text_words: int
    header_words: int
    caption_words: int
    headers: int
    floats: int
    inline_math: int
    display_math: int
    errors: int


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


def parse_texcount_template(output: str, token: str) -> TexcountSummary:
    """Parse the nonce-tagged ``-template`` summary emitted by hardened ``texcount``.

    Raises:
        PreparationError: The expected nonce line is missing, malformed, or reports errors.
    """
    prefix = f"{token}|"
    matched_fields: list[str] | None = None
    for line in output.splitlines():
        stripped = line.strip()
        if stripped.startswith(prefix):
            matched_fields = stripped.split("|")[1:]
    if matched_fields is None or len(matched_fields) != 9:
        raise PreparationError("Could not parse total word count from TeXcount output")
    try:
        values = [int(item) for item in matched_fields]
    except ValueError as error:
        raise PreparationError("TeXcount summary contained non-numeric counts") from error
    if any(value < 0 for value in values):
        raise PreparationError("TeXcount summary contained negative counts")
    summary = TexcountSummary(*values)
    if summary.errors > 0:
        raise PreparationError(
            f"TeXcount reported {summary.errors} error(s); word count is incomplete"
        )
    return summary


def _strip_tex_comment(line: str) -> str:
    """Return ``line`` up to its first unescaped ``%`` comment marker."""
    idx = 0
    while idx < len(line):
        if line[idx] == "%":
            backslashes = 0
            probe = idx - 1
            while probe >= 0 and line[probe] == "\\":
                backslashes += 1
                probe -= 1
            if backslashes % 2 == 0:
                return line[:idx]
        idx += 1
    return line


def _is_unsafe_include_target(target: str) -> bool:
    """Return whether a TeX include target could trigger Perl 2-arg ``open()`` or path escape."""
    cleaned = target.strip()
    if not cleaned:
        return False
    if any(ch in _PERL_UNSAFE_PATH_CHARS or ord(ch) < 32 for ch in cleaned):
        return True
    if cleaned.startswith(("/", "\\", "~", "@", "-")):
        return True
    parts = cleaned.replace("\\", "/").split("/")
    return ".." in parts


def _scan_staged_tex_for_texcount_hazards(rel: str, data: bytes) -> None:
    """Refuse forbidden ``%TC:`` directives and unsafe include targets in any staged file."""
    text = data.decode("utf-8", errors="replace")
    lines = _LINE_BREAK_RE.split(text)
    stripped_lines: list[str] = []
    for line_no, line in enumerate(lines, start=1):
        directive = _FORBIDDEN_TC_DIRECTIVE_RE.search(line)
        if directive is not None:
            raise PreparationError(
                f"TeXcount refused forbidden directive %TC:{directive.group(1)} "
                f"in {rel} (line {line_no})"
            )
        stripped_lines.append(_strip_tex_comment(line))
    active_text = "\n".join(stripped_lines)
    for match in _UNSAFE_INCLUDE_RE.finditer(active_text):
        target = match.group(1) if match.group(1) is not None else match.group(2)
        if target is not None and _is_unsafe_include_target(target):
            line_no = active_text.count("\n", 0, match.start()) + 1
            raise PreparationError(
                f"TeXcount refused unsafe include target in {rel} (line {line_no})"
            )
    for match in _IMPORT_INCLUDE_RE.finditer(active_text):
        for group_idx in (1, 2):
            if _is_unsafe_include_target(match.group(group_idx)):
                line_no = active_text.count("\n", 0, match.start()) + 1
                raise PreparationError(
                    f"TeXcount refused unsafe include target in {rel} (line {line_no})"
                )


def _should_stage_for_texcount(rel: str, main: str) -> bool:
    """Return whether project file ``rel`` should be staged and hazard-scanned for TeXcount."""
    if rel == main:
        return True
    return PurePosixPath(rel).suffix.lower() in _TEXCOUNT_STAGE_SUFFIXES


def _stage_project_safely(root: Path, staged: Path, main: str) -> None:
    """Copy TeX/text project files within budget into ``staged`` and screen TeXcount hazards."""
    if staged.exists():
        shutil.rmtree(staged)
    staged.mkdir(parents=True, exist_ok=True)
    files, _ = inventory_files(root)
    budget = ByteBudget()
    for rel, path in sorted(files.items()):
        if not _should_stage_for_texcount(rel, main):
            continue
        data = budget.read(path)
        _scan_staged_tex_for_texcount_hazards(rel, data)
        dest = staged / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)


def _normalize_macro_spec(spec: str) -> str:
    """Normalize a validated TeXcount macro rule into whitespace-free bracketed syntax."""
    raw = spec.strip()
    inner = raw[1:-1] if raw.startswith("[") and raw.endswith("]") else raw
    parts = [part.strip() for part in inner.split(",")]
    return "[" + ",".join(parts) + "]"


def _synthesize_texcount_options(work: Path, options: ManuscriptCheckOptions) -> Path | None:
    """Write validated declarative macro/environment rules to ``work/texcount.opt``."""
    if not options.word_count_macro_rules and not options.word_count_env_rules:
        return None
    lines: list[str] = []
    for macro, spec in options.word_count_macro_rules:
        prefixed = macro if macro.startswith("\\") else f"\\{macro}"
        lines.append(f"%macro {prefixed} {_normalize_macro_spec(spec)}")
    for env_name, state in options.word_count_env_rules:
        lines.append(f"%envir {env_name} [] {state.strip()}")
    opt_path = (work / "texcount.opt").resolve()
    opt_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return opt_path


def _build_texcount_argv(
    main_filename: str,
    work: Path,
    options: ManuscriptCheckOptions,
    token: str,
) -> list[str]:
    """Build the hardened ``texcount`` command line with nonce-tagged summary template."""
    include_flag = "-merge" if options.word_count_include_mode == "merge" else "-inc"
    sum_flag = (
        f"-sum={','.join(str(weight) for weight in options.word_count_weights)}"
        if options.word_count_weights is not None
        else "-sum"
    )
    argv = ["texcount", include_flag, "-total", sum_flag, "-q", "-nc", "-utf8"]
    if options.word_count_include_bibliography:
        argv.append("-incbib")
    opt_file = _synthesize_texcount_options(work, options)
    if opt_file is not None:
        argv.append(f"-opt={opt_file}")
    argv.append(f"-template={token}|{{SUM}}|{{1}}|{{2}}|{{3}}|{{4}}|{{5}}|{{6}}|{{7}}|{{ERR}}\n")
    argv.append(f"./{main_filename}")
    return argv


def _validate_texcount_main(main: str) -> None:
    """Reject Perl 2-arg ``open()``, glob, and option-prefix metacharacters in ``main``."""
    if (
        not main
        or main != main.strip()
        or any(ch in _PERL_UNSAFE_PATH_CHARS or ord(ch) < 32 for ch in main)
    ):
        raise PreparationError(
            "Main filename contains characters that TeXcount interprets as Perl globs or open modes"
        )
    parts = PurePosixPath(main).parts
    if not parts or any(part in {"", ".", ".."} or part.startswith(("-", "@")) for part in parts):
        raise PreparationError("Main filename is not a safe relative path for TeXcount")


def _parse_texcount_result(result: object, token: str) -> TexcountSummary:
    """Validate TeXcount command completion, parser diagnostics, and nonce output."""
    if (
        getattr(result, "timed_out", False)
        or getattr(result, "output_limited", False)
        or getattr(result, "resource_exceeded", None) is not None
    ):
        raise PreparationError("TeXcount exceeded resource limits")
    returncode = getattr(result, "returncode", 1)
    if returncode != 0:
        raise PreparationError(f"TeXcount failed with exit status {returncode}")
    stdout = str(getattr(result, "stdout", ""))
    stderr = str(getattr(result, "stderr", ""))
    diagnostic = _TEXCOUNT_DIAGNOSTIC_ERROR_RE.search(f"{stdout}\n{stderr}")
    if diagnostic is not None:
        raise PreparationError(
            f"TeXcount reported an option or state parser error ({diagnostic.group(0)})"
        )
    return parse_texcount_template(stdout, token)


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
    work.mkdir(parents=True, exist_ok=True)
    work_resolved = work.resolve()
    staged = work_resolved / "project"
    try:
        _validate_texcount_main(main)
        _stage_project_safely(root, staged, main)
    except (PreparationError, OSError) as error:
        return [unavailable_finding(_RULE, error)]
    main_posix = PurePosixPath(main)
    run_cwd = (staged / main_posix.parent).resolve()
    if not run_cwd.is_relative_to(staged) or not run_cwd.is_dir():
        return [
            unavailable_finding(
                _RULE, PreparationError("Main file directory could not be staged for TeXcount")
            )
        ]
    token = f"FLTC{secrets.token_hex(8)}"
    argv = _build_texcount_argv(main_posix.name, work_resolved, options, token)
    try:
        result = await runner.run(argv, run_cwd, work_resolved)
        summary = _parse_texcount_result(result, token)
    except (ToolUnavailableError, PreparationError, OSError) as error:
        return [unavailable_finding(_RULE, error)]
    words = summary.total
    details: dict[str, object] = {
        "words": words,
        "min_words": min_words,
        "max_words": max_words,
        "include_mode": options.word_count_include_mode,
        "breakdown": {
            "text_words": summary.text_words,
            "header_words": summary.header_words,
            "caption_words": summary.caption_words,
            "headers": summary.headers,
            "floats": summary.floats,
            "inline_math": summary.inline_math,
            "display_math": summary.display_math,
        },
    }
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
                details=details,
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
            details=details,
        )
    ]
