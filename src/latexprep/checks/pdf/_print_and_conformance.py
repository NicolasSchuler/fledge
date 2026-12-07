"""Optional veraPDF, Ghostscript ink_cov, rich-black text and overprint PDF checks.

Owns:
- ``PDF406`` (``pdf.verapdf_conformance``): sandboxed ``verapdf --flavour <profile> --format json``.
- ``PDF227`` (``pdf.ink_coverage``) and ``PDF228`` (``pdf.color_pages``): sandboxed
  ``gs -q -o - -dSAFER -dBATCH -dNOPAUSE -sDEVICE=ink_cov``.
- ``PDF229`` (``pdf.rich_black_text``): MuPDF trace CMYK rich-black text detection.
- ``PDF230`` (``pdf.white_overprint``): qpdf ExtGState ``/OP``/``/op`` overprint detection.
"""

from __future__ import annotations

import json
import re
from collections.abc import Collection
from pathlib import Path

from ...core.errors import PreparationError, ToolUnavailableError
from ...core.file_safety import read_regular_file
from ...core.findings import EvidenceKind, Finding, Severity
from ...core.limits import MIB
from ...core.measurement_findings import heuristic_finding, measurement_finding, unavailable_finding
from ...core.options.pdf_check_options import InkCoverageBox, PdfCheckOptions
from ...core.rules.pdf_rule_names import PdfRule
from ...runtime.command_runner import RunOptions
from ...runtime.jvm_launcher import (
    JVM_MIN_MEMORY_MB,
    JVM_OPEN_FILES,
    build_verapdf_jvm_argv,
    resolve_verapdf_jvm,
)
from ...runtime.runner import ToolRunner
from .geometry import finite_number
from .qpdf_graph import QpdfObjectGraph
from .tool_output import TracedDocument
from .tools import (
    DOCUMENT,
    PdfToolSession,
    ToolMeasurement,
    pdf_tool_version_argv,
    refuse_reported_errors,
)

_INK_COV_LINE = re.compile(
    r"^\s*([0-9]+(?:\.[0-9]+)?)\s+([0-9]+(?:\.[0-9]+)?)\s+"
    r"([0-9]+(?:\.[0-9]+)?)\s+([0-9]+(?:\.[0-9]+)?)\s+CMYK\s+OK\s*$"
)
_COLOR_EPSILON = 0.05  # Ghostscript ink_cov reports percentages in [0, 100].
_MAX_SAMPLES = 20
_MAX_VERAPDF_PROFILE_BYTES = 2 * MIB
_MAX_ICC_PROFILE_BYTES = 16 * MIB
_XML_UNSAFE_DECLARATION_RE = re.compile(rb"<!\s*(?:DOCTYPE|ENTITY)\b", re.IGNORECASE)
_GS_MAX_BITMAP_BYTES = 33_554_432


def verapdf_argv(
    profile: str | None,
    *,
    profile_file: str | None = None,
    max_failures_displayed: int = 10,
) -> list[str]:
    """Build the sandboxed ``verapdf`` command line for a built-in or custom XML profile."""
    argv = ["verapdf"]
    if profile_file is not None:
        argv.extend(["--profile", profile_file])
    elif profile is not None:
        argv.extend(["--flavour", profile])
    argv.extend(
        [
            "--format",
            "json",
            "--maxfailuresdisplayed",
            str(max_failures_displayed),
            "--loglevel",
            "1",
            DOCUMENT,
        ]
    )
    return argv


def gs_ink_cov_argv(
    *,
    dpi: int = 75,
    box: InkCoverageBox = "crop",
    icc_profile: str | None = None,
) -> list[str]:
    """Build the hardened sandboxed Ghostscript ``ink_cov`` command line."""
    argv = [
        "gs",
        "-q",
        "-P-",
        "-dSAFER",
        "-dBATCH",
        "-dNOPAUSE",
        "-dNOPROMPT",
        "-dNumRenderingThreads=1",
        f"-dMaxBitmap={_GS_MAX_BITMAP_BYTES}",
    ]
    if icc_profile is not None:
        argv.append(f"--permit-file-read={icc_profile}")
    argv.extend(["-o", "-", "-sDEVICE=ink_cov", f"-r{dpi}"])
    if box == "crop":
        argv.append("-dUseCropBox")
    elif box == "trim":
        argv.append("-dUseTrimBox")
    if icc_profile is not None:
        argv.append(f"-sOutputICCProfile={icc_profile}")
    argv.extend(["-f", DOCUMENT])
    return argv


def _extract_verapdf_failures(validation: dict[str, object]) -> list[dict[str, object]]:
    """Extract failed clause summaries from a veraPDF JSON validationResult entry."""
    details = validation.get("details")
    if not isinstance(details, dict):
        return []
    summaries = details.get("ruleSummaries")
    if not isinstance(summaries, list):
        return []
    violations: list[dict[str, object]] = []
    for item in summaries:
        if not isinstance(item, dict) or item.get("ruleStatus") == "PASSED":
            continue
        violations.append(
            {
                "clause": str(item.get("clause") or ""),
                "test_number": item.get("testNumber"),
                "failed_checks": item.get("failedChecks"),
                "description": str(item.get("description") or "")[:160],
            }
        )
    return violations


def _parse_verapdf_output(output: str, profile: str) -> list[Finding]:
    """Parse veraPDF JSON output into one ``PDF406`` finding."""
    try:
        data = json.loads(output)
        jobs = data.get("report", {}).get("jobs", [])
        if not isinstance(jobs, list) or not jobs:
            raise ValueError("veraPDF JSON contained no job entries")
        results = jobs[0].get("validationResult")
        validation = results[0] if isinstance(results, list) and results else results
        if not isinstance(validation, dict) or "compliant" not in validation:
            raise ValueError("veraPDF JSON lacked a validationResult.compliant field")
    except (ValueError, TypeError, KeyError, AttributeError) as error:
        raise PreparationError(f"Could not parse veraPDF JSON output: {error}") from error
    compliant = bool(validation["compliant"])
    violations = [] if compliant else _extract_verapdf_failures(validation)
    if not compliant and not violations:
        violations = [{"clause": "non-compliant", "description": f"PDF failed veraPDF {profile}"}]
    return [
        measurement_finding(
            PdfRule.VERAPDF_CONFORMANCE,
            f"Validated PDF against veraPDF profile {profile!r}.",
            violations[:_MAX_SAMPLES],
            total_violations=len(violations),
            details={
                "profile": profile,
                "compliant": compliant,
                "statement": str(validation.get("statement") or ""),
            },
        )
    ]


def _verapdf_memory_mb(session: PdfToolSession, requested_mb: int) -> int:
    """Clamp requested veraPDF JVM memory to runner limits and active budget ceiling."""
    wanted = max(JVM_MIN_MEMORY_MB, requested_mb)
    ceilings = [session.runner.limits.max_memory_mb]
    if (budget := session.budget or session.runner.budget) is not None:
        held = budget.current_lease if session.budget is None else None
        ceilings.append(held.memory_mb if held is not None else budget.available_memory_mb)
    return min(wanted, *ceilings)


def _freeze_verapdf_profile(
    session: PdfToolSession, raw_path: str, stage_dir: Path, inputs_dir: Path
) -> Path:
    """Validate once and freeze a custom veraPDF XML profile under a fixed literal basename."""
    candidate = Path(raw_path)
    if candidate.is_symlink() or not candidate.is_file():
        raise PreparationError("veraPDF profile file must be an existing regular non-symlink file")
    data = read_regular_file(candidate, _MAX_VERAPDF_PROFILE_BYTES)
    if b"\0" in data or _XML_UNSAFE_DECLARATION_RE.search(data):
        raise PreparationError(
            "veraPDF profile XML must not contain NUL bytes, DOCTYPE, or ENTITY declarations"
        )
    stage_dir.mkdir(parents=True, exist_ok=True)
    staged = stage_dir / "verapdf-profile.xml"
    staged.write_bytes(data)
    return session.runner.freeze_input(staged, inputs_dir)


def _verapdf_error_message(returncode: int) -> str:
    """Return an actionable diagnostic message for non-validation veraPDF exit codes."""
    if returncode == 3:
        return (
            "veraPDF ran out of memory (exit status 3); raise pdf_checks.verapdf_memory_mb "
            "and build_memory_mb"
        )
    if returncode == 8:
        return "veraPDF cannot validate an encrypted PDF (exit status 8)"
    return f"veraPDF failed with exit status {returncode}"


def _evaluate_verapdf_result(result: object, label: str) -> list[Finding]:
    """Validate veraPDF exit status and JSON stdout, returning ``PDF406`` findings."""
    if (
        getattr(result, "timed_out", False)
        or getattr(result, "output_limited", False)
        or getattr(result, "resource_exceeded", None) is not None
    ):
        raise PreparationError("veraPDF did not complete within resource limits")
    returncode = int(getattr(result, "returncode", 1))
    if returncode not in {0, 1}:
        raise PreparationError(_verapdf_error_message(returncode))
    stdout = str(getattr(result, "stdout", ""))
    stderr = str(getattr(result, "stderr", ""))
    if returncode == 1 and not stdout.lstrip().startswith("{"):
        first_err = next((line.strip() for line in stderr.splitlines() if line.strip()), "")
        detail = f": {first_err[:200]}" if first_err else ""
        raise PreparationError(f"veraPDF failed before producing JSON output{detail}")
    return _parse_verapdf_output(stdout, label)


async def measure_verapdf_conformance(
    session: PdfToolSession, _pages: int, options: PdfCheckOptions, rules: Collection[str]
) -> list[Finding]:
    """Run sandboxed veraPDF conformance validation (``PDF406``)."""
    profile = options.verapdf_profile
    profile_file = options.verapdf_profile_file
    if (profile is None and profile_file is None) or PdfRule.VERAPDF_CONFORMANCE not in rules:
        return []
    label = profile if profile is not None else Path(profile_file or "custom.xml").name
    pdf_path = session.inputs["document"]
    run_dir = (session.work / f"verapdf-{profile or 'custom'}").resolve()
    cmd_work = run_dir / "run"
    cmd_work.mkdir(parents=True, exist_ok=True)
    readonly_inputs: list[Path] = [pdf_path]
    frozen_profile: Path | None = None
    if profile_file is not None:
        try:
            frozen_profile = _freeze_verapdf_profile(
                session, profile_file, run_dir / "staged", run_dir / "inputs"
            )
        except (PreparationError, OSError) as error:
            return [unavailable_finding(PdfRule.VERAPDF_CONFORMANCE, error)]
        readonly_inputs.append(frozen_profile)
    raw_argv = verapdf_argv(
        profile,
        profile_file=str(frozen_profile) if frozen_profile is not None else None,
        max_failures_displayed=options.verapdf_max_failures_displayed,
    )
    app_args = [str(pdf_path) if token == DOCUMENT else token for token in raw_argv[1:]]
    memory_mb = _verapdf_memory_mb(session, options.verapdf_memory_mb)
    jvm_tmp = cmd_work / "jvm-tmp"
    jvm_home = cmd_work / "jvm-home"
    jvm_tmp.mkdir(parents=True, exist_ok=True)
    (jvm_home / "verapdf" / "config").mkdir(parents=True, exist_ok=True)
    try:
        spec = resolve_verapdf_jvm() if isinstance(session.runner, ToolRunner) else None
    except ToolUnavailableError as error:
        return [unavailable_finding(PdfRule.VERAPDF_CONFORMANCE, error)]
    if spec is not None:
        argv = build_verapdf_jvm_argv(
            spec,
            app_args,
            tmp_dir=jvm_tmp,
            home_dir=jvm_home,
            memory_mb=memory_mb,
        )
        run_options = RunOptions(
            jvm_mode=True,
            open_files=JVM_OPEN_FILES,
            extra_env=(("APPDATA", str(jvm_home)),),
        )
    else:
        argv = ["verapdf", *app_args]
        run_options = RunOptions(extra_env=(("APPDATA", str(jvm_home)),))
    try:
        async with session.lease(f"verapdf:{label}", memory_mb=memory_mb):
            result = await session.runner.run(
                argv,
                cmd_work,
                cmd_work,
                readonly_inputs=tuple(readonly_inputs),
                memory_mb=memory_mb,
                options=run_options,
            )
        return _evaluate_verapdf_result(result, label)
    except (ToolUnavailableError, PreparationError, OSError) as error:
        return [unavailable_finding(PdfRule.VERAPDF_CONFORMANCE, error)]


def parse_gs_ink_cov(output: str, pages: int) -> list[tuple[int, float, float, float, float]]:
    """Parse Ghostscript ``ink_cov`` stdout into ``(page, c, m, y, k)`` tuples."""
    rows: list[tuple[int, float, float, float, float]] = []
    for line in output.splitlines():
        match = _INK_COV_LINE.match(line)
        if not match:
            continue
        c, m, y, k = (finite_number(match.group(idx)) for idx in range(1, 5))
        rows.append((len(rows) + 1, c, m, y, k))
    if len(rows) != pages:
        raise PreparationError(
            f"Ghostscript ink_cov returned {len(rows)} page(s), expected {pages}"
        )
    return rows


def _ink_cov_findings(
    output: str, pages: int, options: PdfCheckOptions, rules: Collection[str]
) -> list[Finding]:
    """Evaluate ``PDF227`` (ink coverage limit) and ``PDF228`` (color page inventory)."""
    rows = parse_gs_ink_cov(output, pages)
    findings: list[Finding] = []
    if PdfRule.INK_COVERAGE in rules and options.max_ink_coverage_pct is not None:
        limit = options.max_ink_coverage_pct
        violations: list[object] = []
        max_seen = 0.0
        for page_num, c, m, y, k in rows:
            # Ghostscript -sDEVICE=ink_cov outputs per-channel page-mean percentages (0..100).
            tac_pct = round(c + m + y + k, 2)
            max_seen = max(max_seen, tac_pct)
            if tac_pct > limit:
                violations.append(
                    {
                        "page": page_num,
                        "mean_ink_pct": tac_pct,
                        "total_ink_pct": tac_pct,
                        "limit_pct": limit,
                        "cmyk_pct": [c, m, y, k],
                    }
                )
        findings.append(
            measurement_finding(
                PdfRule.INK_COVERAGE,
                f"Measured page-mean CMYK ink coverage against {limit:g}% limit via Ghostscript "
                "(ink_cov reports page-wide average coverage, not local peak TAC).",
                violations[:_MAX_SAMPLES],
                total_violations=len(violations),
                details={
                    "limit_pct": limit,
                    "max_ink_pct": max_seen,
                    "pages_measured": pages,
                    "metric": "page_mean_cmyk_pct",
                },
            )
        )
    if PdfRule.COLOR_PAGES in rules and options.report_color_pages:
        color_pages = [page_num for page_num, c, m, y, _ in rows if max(c, m, y) > _COLOR_EPSILON]
        grayscale_pages = [
            page_num for page_num in range(1, pages + 1) if page_num not in color_pages
        ]
        findings.append(
            Finding(
                PdfRule.COLOR_PAGES,
                f"Ghostscript ink inventory: {len(color_pages)} color page(s), "
                f"{len(grayscale_pages)} grayscale page(s).",
                severity="info",
                status="passed",
                evidence_kind=EvidenceKind.DIRECT,
                details={
                    "color_pages": color_pages,
                    "grayscale_pages": grayscale_pages,
                    "color_page_count": len(color_pages),
                    "total_pages": pages,
                },
            )
        )
    return findings


def _freeze_icc_profile(
    session: PdfToolSession, raw_path: str, stage_dir: Path, inputs_dir: Path
) -> Path:
    """Validate once and freeze a custom ``.icc`` / ``.icm`` profile under a safe basename."""
    candidate = Path(raw_path)
    if candidate.is_symlink() or not candidate.is_file():
        raise PreparationError("ICC color profile must be an existing regular non-symlink file")
    data = read_regular_file(candidate, _MAX_ICC_PROFILE_BYTES)
    stage_dir.mkdir(parents=True, exist_ok=True)
    staged = stage_dir / "output-profile.icc"
    staged.write_bytes(data)
    frozen = session.runner.freeze_input(staged, inputs_dir)
    if any(ch in ":*" for ch in str(frozen)):
        raise PreparationError(
            "Frozen ICC profile path contains characters Ghostscript interprets as path delimiters"
        )
    return frozen


async def measure_ink_coverage(
    session: PdfToolSession, pages: int, options: PdfCheckOptions, rules: Collection[str]
) -> list[Finding]:
    """Run sandboxed Ghostscript ``ink_cov`` for ``PDF227`` and ``PDF228``."""
    severities: dict[str, Severity] = {
        str(PdfRule.INK_COVERAGE): "error",
        str(PdfRule.COLOR_PAGES): "warning",
    }
    if options.ink_coverage_icc_profile is None:
        return await ToolMeasurement(
            "gs-ink-cov",
            gs_ink_cov_argv(dpi=options.ink_coverage_dpi, box=options.ink_coverage_box),
            tuple(rules),
            lambda result: _ink_cov_findings(result.stdout, pages, options, rules),
            severities=severities,
        ).run(session)
    pdf_path = session.inputs["document"]
    run_dir = (session.work / "gs-ink-cov-icc").resolve()
    version_work = run_dir / "version"
    cmd_work = run_dir / "run"
    version_work.mkdir(parents=True, exist_ok=True)
    cmd_work.mkdir(parents=True, exist_ok=True)
    try:
        frozen_icc = _freeze_icc_profile(
            session, options.ink_coverage_icc_profile, run_dir / "staged", run_dir / "inputs"
        )
        raw_argv = gs_ink_cov_argv(
            dpi=options.ink_coverage_dpi,
            box=options.ink_coverage_box,
            icc_profile=str(frozen_icc),
        )
        argv = [str(pdf_path) if token == DOCUMENT else token for token in raw_argv]
        memory_mb = session.measurement_memory_mb(raw_argv)
        async with session.lease("gs-ink-cov", memory_mb=memory_mb):
            session.versions["gs"] = await session.runner.tool_version(
                pdf_tool_version_argv("gs"), version_work
            )
            result = await session.runner.run(
                argv,
                cmd_work,
                cmd_work,
                readonly_inputs=(pdf_path, frozen_icc),
                memory_mb=memory_mb,
            )
        if (reason := result.failure_reason("gs")) is not None:
            raise PreparationError(reason)
        refuse_reported_errors(result.stderr, "gs")
        return _ink_cov_findings(result.stdout, pages, options, rules)
    except (ToolUnavailableError, PreparationError, OSError) as error:
        return [
            unavailable_finding(rule, error, severity=severities.get(rule, "error"))
            for rule in rules
        ]


def rich_black_text_finding(trace: TracedDocument) -> Finding:
    """Detect CMYK rich-black text in MuPDF trace pages (``PDF229``)."""
    violations: list[object] = []
    for page_number, page in trace.pages:
        for node in page.iter("fill_text"):
            if node.get("colorspace") != "DeviceCMYK":
                continue
            raw_color = (node.get("color") or "").split()
            if len(raw_color) != 4:
                continue
            try:
                c, m, y, k = (finite_number(part) for part in raw_color)
            except PreparationError:
                continue
            if k > 0.5 and (c + m + y) > 0.1:
                violations.append(
                    {
                        "page": page_number,
                        "cmyk": [c, m, y, k],
                        "reason": "CMYK rich-black text (K>0.5 with C+M+Y>0.1)",
                    }
                )
    return heuristic_finding(
        PdfRule.RICH_BLACK_TEXT,
        "Scanned MuPDF text trace for 4-plate CMYK rich-black text.",
        violations[:_MAX_SAMPLES],
        total_violations=len(violations),
        details={"scope": "MuPDF fill_text DeviceCMYK operations with K>0.5 and C+M+Y>0.1."},
    )


def white_overprint_finding(objects: QpdfObjectGraph, _options: PdfCheckOptions) -> Finding:
    """Inspect reachable ExtGState dictionaries for ``/OP true`` / ``/op true`` (``PDF230``)."""
    violations: list[object] = [
        {
            "op_stroke": bool(node.get("/OP")),
            "op_fill": bool(node.get("/op")),
            "opm": node.get("/OPM"),
            "reason": (
                "overprint enabled in ExtGState (verify white/light elements are not affected)"
            ),
        }
        for node in objects.reachable_dictionaries()
        if node.get("/OP") is True or node.get("/op") is True
    ]
    return heuristic_finding(
        PdfRule.WHITE_OVERPRINT,
        "Checked reachable PDF ExtGState dictionaries for overprint states (advisory candidate).",
        violations[:_MAX_SAMPLES],
        total_violations=len(violations),
        details={
            "scope": (
                "Reachable PDF ExtGState /OP and /op overprint flags; does not prove white "
                "paint uses the state."
            )
        },
    )
