"""The offline HTML report: escaped evidence and no executable or remote resources.

Owns the page structure and the findings, changes and package sections. The PDF
previews and region diagrams are in ``html_report_previews`` and ``html_report_regions``,
the style sheet in ``report.css``. Every value shown passes through ``escape_html``,
and each check code links to its entry in the published check catalogue.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from functools import cache
from importlib import resources

from ..core.package_inventory import PackageStatus
from ..core.report import RedactedReport, Report, redact_report
from ._previews import pdf_previews_html
from ._prose_report import (
    extract_readability_summaries,
    partition_prose_views,
    prose_section_html,
)
from ._regions import regions_html
from ._text import check_code_html, escape_html
from .finding_view import (
    FindingView,
    finding_views,
    not_run_summaries,
    outcome_title,
    result_counts,
    size_label,
    suggestion_views,
    verdict_line,
)


@cache
def load_stylesheet() -> str:
    """Load the report's style sheet, packaged as ``report.css``."""
    return resources.files("latexprep").joinpath("report.css").read_text(encoding="utf-8")


def _diff_html(diff: str, path: str) -> str:
    """Show a unified diff as a before/after table; ``path`` names the file in its caption.

    Args:
        diff: The unified diff.
        path: The changed file.

    Returns:
        The escaped HTML table.
    """
    rows = []
    for line in diff.splitlines():
        if line.startswith(("---", "+++", "@@")):
            rows.append(f'<tr><td colspan="2" class="context">{escape_html(line)}</td></tr>')
        elif line.startswith("-"):
            rows.append(f'<tr><td class="removed">{escape_html(line[1:])}</td><td></td></tr>')
        elif line.startswith("+"):
            rows.append(f'<tr><td></td><td class="added">{escape_html(line[1:])}</td></tr>')
        else:
            content = escape_html(line[1:] if line.startswith(" ") else line)
            rows.append(f"<tr><td>{content}</td><td>{content}</td></tr>")
    return (
        f'<table class="diff"><caption>Changes to {escape_html(path)}</caption>'
        '<thead><tr><th scope="col">Before</th><th scope="col">After</th></tr></thead><tbody>'
        + "".join(rows)
        + "</tbody></table>"
    )


def _package_contents_html(report: RedactedReport) -> str:
    """Show each package's files and selection reasons, or nothing without package contents."""
    if not report.package_contents:
        return ""
    parts = ['<h2 id="package-contents">What is in the submission?</h2>']
    for package in report.package_contents:
        rows = package.files
        included = sum(row.status == "included" for row in rows)
        parts.append(
            f"<section><h3>{escape_html(package.document or 'Submission')}</h3>"
            f"<p><strong>{escape_html(package.status)}</strong> contents: "
            f"{included} included, {len(rows) - included} excluded.</p>"
        )
        if package.status is PackageStatus.PROPOSED:
            parts.append(
                "<p>Initial selection and planned changes; final layout and ZIP not verified.</p>"
            )
        elif package.status is PackageStatus.INCOMPLETE:
            parts.append(
                "<p>Selection is incomplete. These rows are not a verified package inventory.</p>"
            )
        elif package.status is PackageStatus.PREPARED:
            parts.append("<p>Files were prepared; final package verification has not passed.</p>")
        if package.archive_bytes is not None:
            parts.append(
                f"<p>ZIP: {size_label(package.archive_bytes)}; "
                f"archive overhead: {size_label(package.overhead_bytes)}.</p>"
            )
        parts.append(
            '<div class="file-table"><table><caption>Files and selection reasons</caption>'
            '<thead><tr><th scope="col">Status</th><th scope="col">Source → package</th>'
            '<th scope="col">Reason</th><th scope="col">File / compressed size</th>'
            "</tr></thead><tbody>"
        )
        for row in rows:
            path = escape_html(row.source)
            if row.path != row.source:
                path += "<br>→ " + escape_html(row.path)
            parts.append(
                f"<tr><td>{escape_html(row.status)}</td><td>{path}</td>"
                f"<td>{'<br>'.join(escape_html(reason) for reason in row.reasons)}</td>"
                f"<td>{size_label(row.size_bytes)}<br>"
                f"{size_label(row.compressed_bytes)}</td></tr>"
            )
        parts.append("</tbody></table></div></section>")
    return "".join(parts)


def _finding_html(view: FindingView, index: int, report: RedactedReport) -> list[str]:
    """Show one finding as an article; a follow-on is marked and names its cause.

    Args:
        view: The finding's view.
        index: The number of the article, which gives it its ``id``.
        report: The redacted report, for the region diagrams.

    Returns:
        The HTML parts of the article.
    """
    finding = view.finding
    css = ' class="follow-on"' if view.cause else ""
    parts = [
        f'<article id="finding-{index}"{css}><h3>{check_code_html(finding)} — '
        f"{escape_html(view.title)}</h3><p>{escape_html(finding.severity)} / "
        f"{escape_html(view.status_label)}</p>",
        f'<p class="location">{escape_html(view.location)}</p>',
    ]
    if view.cause:
        parts.append(
            f'<p class="cause">Follows from {escape_html(view.cause)}; it usually clears '
            "once that is fixed.</p>"
        )
    parts.append(f"<p>{escape_html(view.message)}</p>")
    if view.evidence:
        parts.append(f"<p>Evidence: {escape_html(view.evidence)}</p>")
    if view.review:
        parts.append(f'<p class="review">{escape_html(view.review)}. Original result retained.</p>')
    if view.next_step:
        parts.append(f"<p><strong>Next action:</strong> {escape_html(view.next_step)}</p>")
    parts.append(regions_html(finding, report))
    parts.append(
        "<details><summary>Recorded evidence</summary><pre>"
        + escape_html(
            json.dumps(
                {"evidence_kind": finding.evidence_kind, **finding.details},
                indent=2,
                ensure_ascii=False,
                sort_keys=True,
            )
        )
        + "</pre></details></article>"
    )
    return parts


def _findings_html(report: RedactedReport, views: list[FindingView]) -> list[str]:
    """Show every finding, including hidden ones, and the checks that did not run.

    Args:
        report: The redacted report.
        views: The finding views of every finding but the suggestions.

    Returns:
        The HTML parts of the findings section.
    """
    parts = ["<h2>Findings and actions</h2>"]
    main_views, prose_items, truncation_notes = partition_prose_views(views)
    readability_summaries = extract_readability_summaries(report)
    for index, view in enumerate(main_views, 1):
        parts.extend(_finding_html(view, index, report))
    parts.extend(prose_section_html(prose_items, truncation_notes, readability_summaries))
    if not_run := not_run_summaries(report):
        parts.append(
            "<section><h3>Checks that did not run</h3>"
            + "".join(f"<p>{escape_html(line)}</p>" for line in not_run)
            + "</section>"
        )
    if not report.findings:
        parts.append("<p>No findings were recorded within this scope.</p>")
    return parts


def _suggestions_html(report: RedactedReport, first_index: int) -> list[str]:
    """Show the suggestions in a section of their own, or nothing without suggestions.

    Args:
        report: The redacted report.
        first_index: The number of the first suggestion's article.

    Returns:
        The HTML parts of the suggestions section.
    """
    views = suggestion_views(report, show_hidden=True)
    if not views:
        return []
    parts = [
        '<h2 id="suggestions">Suggestions</h2><p>Optional advice; suggestions never change '
        "the result or the exit code.</p>"
    ]
    for index, view in enumerate(views, first_index):
        parts.extend(_finding_html(view, index, report))
    return parts


def _changes_html(report: RedactedReport) -> list[str]:
    """Show the proposed or applied changes with their diffs.

    Returns:
        The HTML parts of the changes section; none without changes.
    """
    if not report.changes:
        return []
    parts = [
        "<h2>Proposed or applied changes</h2><p>Diff excerpts show recorded changes; "
        "unchanged portions of each file may be omitted.</p>"
    ]
    for change in report.changes:
        parts.append(
            f"<section><h3>{escape_html(change.path)}</h3><p>{escape_html(change.kind)}: "
            f"{escape_html(change.reason)}</p>"
        )
        if change.destination:
            parts.append(f"<p>Destination: {escape_html(change.destination)}</p>")
        if change.diff:
            parts.append(_diff_html(change.diff, change.path))
        parts.append("</section>")
    return parts


def render_html(
    report: Report | RedactedReport, *, preview_images: Mapping[str, bytes] | None = None
) -> str:
    """Render one offline document with escaped evidence and no executable resources.

    The report is redacted first.

    Args:
        report: The report to render.
        preview_images: The explicit preview store: PNG images by image id, for the PDF
            differences section.

    Returns:
        The HTML document.
    """
    return render_redacted_html(redact_report(report), preview_images=preview_images)


def _page_title(report: RedactedReport) -> str:
    """Title the page with the command and, when known, the document the report is about."""
    title = f"Fledge {report.command} report"
    return f"{title}: {report.main}" if report.main else title


def _run_details_html(report: RedactedReport) -> str:
    """Show the run's settings, stages, tools, artifacts and execution record as JSON."""
    return (
        "<details><summary>Run settings, stages, tools and artifacts</summary><pre>"
        + escape_html(
            json.dumps(
                {
                    "settings": report.settings,
                    "stages": report.stages,
                    "tools": report.tools,
                    "artifacts": report.artifacts,
                    "execution": report.execution,
                },
                indent=2,
                ensure_ascii=False,
                sort_keys=True,
            )
        )
        + "</pre></details>"
    )


def render_redacted_html(
    report: RedactedReport, *, preview_images: Mapping[str, bytes] | None = None
) -> str:
    """Render a report that was already redacted together with other exported text.

    Args:
        report: The redacted report.
        preview_images: The explicit preview store: PNG images by image id, for the PDF
            differences section.

    Returns:
        The HTML document.
    """
    views = finding_views(report, show_hidden=True)
    header = [
        '<!doctype html><html lang="en"><head><meta charset="utf-8">',
        '<meta name="viewport" content="width=device-width,initial-scale=1">',
        '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; '
        "style-src 'unsafe-inline'; img-src data:; base-uri 'none'; form-action 'none'\">",
        f"<title>{escape_html(_page_title(report))}</title>"
        f"<style>{load_stylesheet()}</style></head><body>",
        f"<header><h1>{escape_html(outcome_title(report.outcome))}</h1>",
        f"<p>{escape_html(report.scope)}</p>",
        f'<p class="counts">{escape_html(result_counts(report))}</p>',
        f'<p class="verdict">{escape_html(verdict_line(report, views))}</p>',
        "<p>Results cover the stated checks. Review decisions retain the original evidence; "
        "they do not prove compliance or supply missing verification.</p>",
    ]
    if report.main:
        header.append(f"<p>Document: {escape_html(report.main)}</p>")
    header.append("</header><main>")
    parts = [
        *header,
        pdf_previews_html(report, preview_images or {}),
        _package_contents_html(report),
        *_findings_html(report, views),
        *_suggestions_html(report, len(views) + 1),
        *_changes_html(report),
        _run_details_html(report),
        "</main></body></html>\n",
    ]
    return "".join(parts)
