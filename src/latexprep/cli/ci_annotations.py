"""GitHub Actions workflow annotations for a report, one escaped command per line.

Each annotation is titled with the check code and its title. A result that follows from
another one, a suggestion, a passed result and a result under review become notices, so
the errors and warnings that need a decision stand out. GitHub resolves an annotation's
file relative to the repository root. Add the configured source directory to paths
relative to a document, then locate the project with ``RenderOptions.annotation_prefix``.
A final notice carries the verdict.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import PurePosixPath

from ..core.path_safety import is_relative_posix_path
from ..core.report import RedactedReport, Report, redact_report
from ..core.text_safety import escape_annotation_text
from ._prose_report import MAX_PROSE_CI_ANNOTATIONS, is_compact_prose_view
from .finding_view import (
    DEFAULT_RENDER_OPTIONS,
    FindingView,
    RenderOptions,
    finding_views,
    not_run_summaries,
    suggestion_views,
    verdict_line,
)


def render_ci_annotations(
    report: Report | RedactedReport, *, options: RenderOptions = DEFAULT_RENDER_OPTIONS
) -> str:
    """Render a report as GitHub Actions annotations.

    The report is redacted first, and each untrusted finding occupies one physical line.

    Args:
        report: The report to render.
        options: The render options; ``show_passed`` also shows the hidden findings and
            ``annotation_prefix`` locates the project in the repository.

    Returns:
        The annotation commands, one per line.
    """
    return render_redacted_ci_annotations(redact_report(report), options=options)


def _level(view: FindingView) -> str:
    """Choose the annotation command of a finding: error, warning or notice."""
    finding = view.finding
    if (
        view.review
        or view.cause
        or finding.status == "passed"
        or finding.is_suggestion
        or is_compact_prose_view(view)
    ):
        return "notice"
    return {"error": "error", "warning": "warning"}.get(finding.severity, "notice")


def _document_prefixes(public: RedactedReport, prefix: str) -> dict[str, str | None]:
    """Locate each configured document relative to the repository.

    Args:
        public: The report whose settings identify the documents.
        prefix: The project directory relative to the repository.

    Returns:
        The prefix for each document. An unsafe or ambiguous location maps to
        ``None`` so no file is annotated for that document.
    """
    workflow = public.settings.get("workflow")
    documents = workflow.get("documents") if isinstance(workflow, Mapping) else None
    if not isinstance(documents, (list, tuple)):
        return {}
    prefixes: dict[str, str | None] = {}
    for item in documents:
        if (
            not isinstance(item, Mapping)
            or not isinstance(name := item.get("name"), str)
            or not name
        ):
            continue
        directory = item.get("source_directory", ".")
        if (
            name in prefixes
            or not isinstance(directory, str)
            or not is_relative_posix_path(
                directory, normalized=False, allow_current=True, characters="literal"
            )
        ):
            prefixes[name] = None
            continue
        prefixes[name] = "/".join(PurePosixPath(prefix, directory).parts)
    return prefixes


def _file_fields(view: FindingView, prefix: str | None) -> list[str]:
    """Return the ``file`` and ``line`` fields of a finding's annotation, if it has a file.

    Args:
        view: The finding's view.
        prefix: The source directory relative to the repository, or ``None`` if unsafe.

    Returns:
        The escaped fields; none when the finding names no safe relative file.
    """
    finding = view.finding
    if (
        prefix is None
        or not finding.path
        or not is_relative_posix_path(finding.path, characters="literal")
    ):
        return []
    path = f"{prefix}/{finding.path}" if prefix else finding.path
    if not is_relative_posix_path(path, characters="literal"):
        return []
    fields = ["file=" + escape_annotation_text(path, property_value=True)]
    if type(finding.line) is int and finding.line > 0:
        fields.append(f"line={finding.line}")
        col = finding.details.get("column")
        if type(col) is int and col > 0:
            fields.append(f"col={col}")
    return fields


def _annotation(view: FindingView, prefix: str | None) -> str:
    """Write the annotation command of one finding.

    Args:
        view: The finding's view.
        prefix: The source directory relative to the repository, or ``None`` if unsafe.

    Returns:
        The escaped annotation command, on one line.
    """
    finding = view.finding
    title = f"{view.code} {view.title}" + (" (suggestion)" if finding.is_suggestion else "")
    fields = ["title=" + escape_annotation_text(title, property_value=True)]
    fields += _file_fields(view, prefix)
    message = f"{finding.severity}/{view.status_label}: {view.message}"
    if view.cause:
        message = f"Follows from {view.cause}. {message}"
    if view.evidence:
        message += f" | Evidence: {view.evidence}"
    if view.review:
        message += f" | {view.review}; original result retained"
    if view.next_step:
        message += f" | Next: {view.next_step}"
    return f"::{_level(view)} {','.join(fields)}::{escape_annotation_text(message)}"


def render_redacted_ci_annotations(
    public: RedactedReport, *, options: RenderOptions = DEFAULT_RENDER_OPTIONS
) -> str:
    """Render a report that was already redacted as GitHub Actions annotations.

    The findings come first, each cause before what follows from it, then the checks
    that did not run, the suggestions and a closing notice with the verdict.

    Args:
        public: The redacted report.
        options: The render options; ``show_passed`` also shows the hidden findings and
            ``annotation_prefix`` locates the project in the repository.

    Returns:
        The annotation commands, one per line.
    """
    views = finding_views(public, show_hidden=options.show_passed)
    prefix = options.annotation_prefix.strip("/")
    documents = _document_prefixes(public, prefix)

    def annotate(view: FindingView) -> str:
        """Locate a finding in its document or in the project as a whole."""
        doc = view.finding.document
        target_prefix = documents.get(doc) if (doc and documents) else prefix
        return _annotation(view, target_prefix)

    lines: list[str] = []
    prose_emitted = 0
    prose_omitted = 0
    for view in views:
        if is_compact_prose_view(view):
            if prose_emitted >= MAX_PROSE_CI_ANNOTATIONS:
                prose_omitted += 1
                continue
            prose_emitted += 1
        lines.append(annotate(view))
    if prose_omitted:
        lines.append(
            "::notice title=Prose checks::"
            + escape_annotation_text(
                f"{prose_omitted} additional prose warning"
                f"{'' if prose_omitted == 1 else 's'} omitted from CI annotations."
            )
        )
    lines.extend(
        f"::notice title=Not run::{escape_annotation_text(line)}"
        for line in not_run_summaries(public)
    )
    lines.extend(
        annotate(view) for view in suggestion_views(public, show_hidden=options.show_passed)
    )
    lines.append(
        "::notice title="
        + escape_annotation_text(f"Fledge {public.command}", property_value=True)
        + "::"
        + escape_annotation_text(verdict_line(public, views))
    )
    return "\n".join(lines)
