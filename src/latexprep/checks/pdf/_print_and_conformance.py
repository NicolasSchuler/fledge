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

from ...core.errors import PreparationError, ToolUnavailableError
from ...core.findings import EvidenceKind, Finding, Severity
from ...core.measurement_findings import heuristic_finding, measurement_finding, unavailable_finding
from ...core.options.pdf_check_options import PdfCheckOptions
from ...core.rules.pdf_rule_names import PdfRule
from .geometry import finite_number
from .qpdf_graph import QpdfObjectGraph
from .tool_output import TracedDocument
from .tools import DOCUMENT, PdfToolSession, ToolMeasurement

_INK_COV_LINE = re.compile(
    r"^\s*([0-9]+(?:\.[0-9]+)?)\s+([0-9]+(?:\.[0-9]+)?)\s+"
    r"([0-9]+(?:\.[0-9]+)?)\s+([0-9]+(?:\.[0-9]+)?)\s+CMYK\s+OK\s*$"
)
_COLOR_EPSILON = 0.05  # Ghostscript ink_cov reports percentages in [0, 100].
_MAX_SAMPLES = 20


def verapdf_argv(profile: str) -> list[str]:
    """Build the sandboxed ``verapdf`` command line for one ISO profile."""
    return ["verapdf", "--flavour", profile, "--format", "json", DOCUMENT]


def gs_ink_cov_argv() -> list[str]:
    """Build the sandboxed Ghostscript ``ink_cov`` command line."""
    return [
        "gs",
        "-q",
        "-o",
        "-",
        "-dSAFER",
        "-dBATCH",
        "-dNOPAUSE",
        "-sDEVICE=ink_cov",
        DOCUMENT,
    ]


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


async def measure_verapdf_conformance(
    session: PdfToolSession, _pages: int, options: PdfCheckOptions, rules: Collection[str]
) -> list[Finding]:
    """Run sandboxed veraPDF conformance validation (``PDF406``)."""
    profile = options.verapdf_profile
    if profile is None or PdfRule.VERAPDF_CONFORMANCE not in rules:
        return []
    pdf_path = session.inputs["document"]
    raw_argv = verapdf_argv(profile)
    argv = [str(pdf_path) if token == DOCUMENT else token for token in raw_argv]
    run_dir = session.work / f"verapdf-{profile}"
    run_dir.mkdir(parents=True, exist_ok=True)
    try:
        async with session.lease(
            f"verapdf:{profile}", memory_mb=session.measurement_memory_mb(raw_argv)
        ):
            # Use the per-invocation run_dir as writable workspace so it never overlaps
            # session.work / "inputs" where the frozen read-only PDF lives.
            result = await session.runner.run(
                argv, run_dir, run_dir, readonly_inputs=(pdf_path,)
            )
    except (ToolUnavailableError, PreparationError, OSError) as error:
        return [unavailable_finding(PdfRule.VERAPDF_CONFORMANCE, error)]
    if result.timed_out or result.output_limited or result.resource_exceeded is not None:
        return [
            unavailable_finding(
                PdfRule.VERAPDF_CONFORMANCE,
                PreparationError("veraPDF did not complete within resource limits"),
            )
        ]
    if result.returncode not in {0, 1}:
        return [
            unavailable_finding(
                PdfRule.VERAPDF_CONFORMANCE,
                PreparationError(f"veraPDF failed with exit status {result.returncode}"),
            )
        ]
    try:
        return _parse_verapdf_output(result.stdout, profile)
    except PreparationError as error:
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


async def measure_ink_coverage(
    session: PdfToolSession, pages: int, options: PdfCheckOptions, rules: Collection[str]
) -> list[Finding]:
    """Run sandboxed Ghostscript ``ink_cov`` for ``PDF227`` and ``PDF228``."""
    severities: dict[str, Severity] = {
        str(PdfRule.INK_COVERAGE): "error",
        str(PdfRule.COLOR_PAGES): "warning",
    }
    return await ToolMeasurement(
        "gs-ink-cov",
        gs_ink_cov_argv(),
        tuple(rules),
        lambda result: _ink_cov_findings(result.stdout, pages, options, rules),
        severities=severities,
    ).run(session)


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
