r"""Dead-region privacy scan over ``\begin{comment}``, ``\iffalse...\fi`` and trailing text.

Implements ``PRV008`` (``privacy.dead_regions``): scans dead TeX regions for private note
markers, configured identity terms (honoring ``identity_term_matching``) and credential-shaped
secrets without copying matched text into reports.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path

from ...core.file_scan import ByteBudget
from ...core.findings import Finding
from ...core.options.submission_options import SubmissionOptions
from ...core.redaction import redact_secrets
from ...tex.comment_markers import MarkerCategory, marker_pattern
from ...tex.dead_regions import find_dead_regions
from ...tex.tex_commands import ROOT_SUFFIXES
from ._scan_findings import ScanLimits, ScanRule, scan_finding
from .content_scan import find_secrets, term_matches

_DEAD_MARKER = marker_pattern(
    MarkerCategory.EDIT_MARKER,
    MarkerCategory.PRIVACY_KEYWORD,
    MarkerCategory.REVIEW_CORRESPONDENCE,
    MarkerCategory.DISTRIBUTION_RESTRICTION,
    MarkerCategory.PRIVATE_NOTE,
)
_SCOPE = (
    "Dead TeX regions (\\begin{comment}...\\end{comment}, \\iffalse...\\fi, and trailing text "
    "after \\end{document} or \\endinput) in shipped TeX files."
)


def _describe(matches: Sequence[Mapping[str, object]], count: str) -> str:
    """Format the summary message for ``PRV008`` without echoing matched text."""
    kinds = sorted({str(item["kind"]) for item in matches})
    return f"Dead TeX regions contain leftover or private content ({count}): {', '.join(kinds)}."


def dead_regions_finding(
    files: Mapping[str, Path],
    inventory_issues: list[str],
    options: SubmissionOptions,
    limits: ScanLimits,
) -> Finding:
    """Scan shipped TeX files for leftover/private content inside dead regions (``PRV008``)."""
    matches: list[dict[str, object]] = []
    issues = list(inventory_issues)
    budget = ByteBudget()
    for name, path in sorted(files.items()):
        if Path(name).suffix.lower() not in ROOT_SUFFIXES:
            continue
        try:
            text = budget.read(path).decode("utf-8", errors="replace")
        except OSError:
            issues.append(f"Could not read TeX file for dead-region scan: {redact_secrets(name)}")
            continue
        for region in find_dead_regions(text):
            snippet = text[region.start : region.end]
            reasons: list[str] = []
            if _DEAD_MARKER.search(snippet):
                reasons.append("private or editing marker")
            if options.identity_terms and term_matches(snippet, options):
                reasons.append("configured identity term")
            if find_secrets(snippet, 1):
                reasons.append("credential-shaped secret")
            if not reasons and region.kind in {"comment_env", "trailing"} and snippet.strip():
                reasons.append("non-empty dead block")
            if reasons:
                matches.append(
                    {
                        "path": name,
                        "line": region.line,
                        "kind": region.kind,
                        "reasons": reasons,
                    }
                )
    rule = ScanRule("privacy.dead_regions", _SCOPE, advisory=True, describe=_describe)
    return scan_finding(rule, matches, issues, limits)
