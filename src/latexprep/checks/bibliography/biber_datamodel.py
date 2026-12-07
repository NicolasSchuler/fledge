"""Opt-in Biber datamodel validation (``BIB119``) using sandboxed ``biber --tool``.

Runs ``biber --tool --validate-datamodel --nolog`` over each declared ``.bib`` file in a
disposable workspace without modifying originals.
"""

from __future__ import annotations

import re
from pathlib import Path

from ...build.biber_toolchain import prepare_biber
from ...core.errors import PreparationError, ToolUnavailableError
from ...core.file_safety import read_regular_file
from ...core.findings import EvidenceKind, Finding
from ...core.measurement_findings import unavailable_finding
from ...runtime.command_runner import CommandRunner
from ...runtime.runner import ToolRunner
from ...tex.analysed_source import AnalysedSource, reuse_or_analyse
from ...tex.bibliography_files import discover_bibliographies
from ...tex.citation_graph import selected_bibliography
from ...tex.tex_lexer import MAX_SOURCE_BYTES

_RULE = "bibliography.biber_datamodel"
_DATAMODEL_LINE = re.compile(r"^(WARN|ERROR)\s*-\s*(.+)$")
_MAX_WARNINGS = 50


def parse_biber_datamodel_output(output: str) -> list[dict[str, str]]:
    """Parse ``WARN - Datamodel: ...`` and ``ERROR - ...`` lines from Biber tool output."""
    issues: list[dict[str, str]] = []
    for line in output.splitlines():
        match = _DATAMODEL_LINE.match(line.strip())
        if not match:
            continue
        level, text = match.group(1), match.group(2).strip()
        if level == "ERROR" or "datamodel" in text.lower():
            issues.append({"level": level.lower(), "message": text[:200]})
    return issues


async def _resolve_biber_command(runner: CommandRunner, work: Path) -> str:
    """Return the sandbox-ready Biber executable path for ``runner``."""
    if not isinstance(runner, ToolRunner):
        return "biber"
    try:
        prepared = await prepare_biber(runner, work)
    except (ToolUnavailableError, PreparationError, OSError) as error:
        cause = error.__cause__
        if isinstance(cause, ToolUnavailableError):
            raise cause from error
        raise
    return str(prepared) if prepared is not None else "biber"


async def check_biber_datamodel(
    root: Path,
    main: str | None,
    work: Path,
    runner: CommandRunner,
    *,
    analysed: AnalysedSource | None = None,
) -> list[Finding]:
    """Run sandboxed ``biber --tool --validate-datamodel`` on declared ``.bib`` files."""
    analysis = reuse_or_analyse(root, main, analysed)
    selection = selected_bibliography(root, main, analysed=analysis)
    bib_names = (
        sorted(selection.resources)
        if selection.resources
        else sorted(discover_bibliographies(root))
    )
    if not bib_names:
        return [
            Finding(
                _RULE,
                "No .bib files were selected for Biber datamodel validation.",
                severity="info",
                status="passed",
                evidence_kind=EvidenceKind.DIRECT,
            )
        ]
    work.mkdir(parents=True, exist_ok=True)
    try:
        biber_cmd = await _resolve_biber_command(runner, work)
    except (ToolUnavailableError, PreparationError, OSError) as error:
        return [unavailable_finding(_RULE, error)]
    all_issues: list[dict[str, object]] = []
    validated_files: list[str] = []
    missing_files: list[str] = []
    for idx, name in enumerate(bib_names):
        src = root / name
        try:
            raw_bib = read_regular_file(src, MAX_SOURCE_BYTES, root=root)
        except OSError:
            missing_files.append(name)
            continue
        run_dir = work / f"bib-{idx}"
        run_dir.mkdir(parents=True, exist_ok=True)
        staged = run_dir / src.name
        staged.write_bytes(raw_bib)
        out_bib = run_dir / "validated.bib"
        argv = [
            biber_cmd,
            "--tool",
            "--validate-datamodel",
            "--nolog",
            f"--output-file={out_bib}",
            str(staged),
        ]
        try:
            result = await runner.run(argv, run_dir, work)
        except (ToolUnavailableError, PreparationError, OSError) as error:
            return [unavailable_finding(_RULE, error)]
        if result.timed_out or result.output_limited or result.resource_exceeded is not None:
            return [
                unavailable_finding(
                    _RULE, PreparationError("Biber datamodel validation exceeded resource limits")
                )
            ]
        combined = f"{result.stdout}\n{result.stderr}"
        parsed = parse_biber_datamodel_output(combined)
        if result.returncode != 0 and not parsed:
            return [
                unavailable_finding(
                    _RULE,
                    PreparationError(
                        f"Biber datamodel validation failed on {name} "
                        f"(exit status {result.returncode})"
                    ),
                )
            ]
        validated_files.append(name)
        all_issues.extend({"path": name, **issue} for issue in parsed)
    if all_issues:
        return [
            Finding(
                _RULE,
                f"Biber datamodel validation reported {len(all_issues)} issue(s) across "
                f"{len(validated_files)} .bib file(s).",
                severity="warning",
                status="failed",
                path=str(all_issues[0]["path"]),
                evidence_kind=EvidenceKind.DIRECT,
                incomplete=bool(missing_files),
                details={
                    "issues": all_issues[:_MAX_WARNINGS],
                    "total_issues": len(all_issues),
                    "missing_files": missing_files,
                },
            )
        ]
    if missing_files:
        return [
            Finding(
                _RULE,
                f"Biber datamodel validation could not read {len(missing_files)} selected "
                f".bib file(s): {', '.join(missing_files)}.",
                severity="warning",
                status="inconclusive",
                incomplete=True,
                evidence_kind=EvidenceKind.DIRECT,
                details={"files": validated_files, "missing_files": missing_files},
            )
        ]
    return [
        Finding(
            _RULE,
            f"Biber datamodel validation passed for {len(validated_files)} .bib file(s).",
            severity="info",
            status="passed",
            evidence_kind=EvidenceKind.DIRECT,
            details={"files": validated_files},
        )
    ]
