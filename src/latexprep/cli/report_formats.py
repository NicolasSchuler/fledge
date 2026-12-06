"""Report output formats, their registry and the dispatch commands use to write a final report.

A report is redacted once and every format is rendered from that one redacted copy.
``REPORT_FORMATS`` is the single source of truth describing each ``OutputFormat``: its CLI
name, renderer, optional styled console writer, file-saving CLI flags and extension, and
format capabilities (such as trailing newlines and PDF page previews). The places a report
names for its reader, the settings file and the files of CI annotations, are worked out
here from the real paths, before redaction generalizes them.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from types import MappingProxyType
from typing import Protocol

import click
from rich.console import Console

from ..core.report import RedactedReport, Report, redact_report, redacted_json
from .ci_annotations import render_redacted_ci_annotations
from .compact_report import render_redacted_compact
from .finding_view import DEFAULT_RENDER_OPTIONS, RenderOptions
from .html_report import render_redacted_html
from .terminal_report import brief_status, print_redacted_report, render_redacted_terminal

# A path that climbs more directories than this from the working directory is shown whole.
_MAX_PARENT_STEPS = 2
# The repository root of a GitHub Actions job, which annotation paths are relative to.
_WORKSPACE_VARIABLE = "GITHUB_WORKSPACE"


class OutputFormat(StrEnum):
    """How a command writes its final report to standard output.

    Attributes:
        TERMINAL: Text for the terminal, printed with styling to the console.
        COMPACT: Short plain records.
        JSON: The JSON report.
        HTML: The HTML report.
        CI: CI annotations.
    """

    TERMINAL = "terminal"
    COMPACT = "compact"
    JSON = "json"
    HTML = "html"
    CI = "ci"


class DocumentRenderer(Protocol):
    """Render an already redacted report into text for one output format."""

    def __call__(
        self,
        report: RedactedReport,
        *,
        options: RenderOptions = DEFAULT_RENDER_OPTIONS,
        preview_images: Mapping[str, bytes] | None = None,
    ) -> str:
        """Render ``report`` as text."""
        ...


class ConsoleWriter(Protocol):
    """Write an already redacted report directly to a terminal console."""

    def __call__(
        self,
        report: RedactedReport,
        console: Console,
        *,
        options: RenderOptions = DEFAULT_RENDER_OPTIONS,
    ) -> None:
        """Write ``report`` to ``console``."""
        ...


@dataclass(frozen=True, slots=True, kw_only=True)
class ReportFormatSpec:
    """Declarative specification of one report output format.

    Attributes:
        format: The ``OutputFormat`` member this specification describes.
        name: The CLI value accepted by ``--output-format``.
        renderer: Callable that renders a redacted report into text.
        console_writer: Callable that writes styled output directly to a Rich console, or
            ``None`` when standard output receives the rendered text.
        file_option: Primary CLI flag that writes this format to a file (such as
            ``--json-report``), or ``None`` if the format is stdout-only.
        file_option_aliases: Additional CLI aliases for ``file_option`` (such as
            ``("--report",)``).
        file_extension: Default filename suffix for saved files (such as ``".json"``), or
            ``None`` if the format is stdout-only.
        ends_with_newline: Whether the rendered text already ends with a trailing newline,
            so ``click.echo`` does not append another.
        needs_pdf_previews: Whether rendering this format embeds PDF page previews.
        supports_stdout_reuse: Whether a document saved to disk in this format can be
            reused directly when printing the same format to standard output.
    """

    format: OutputFormat
    name: str
    renderer: DocumentRenderer
    console_writer: ConsoleWriter | None = None
    file_option: str | None = None
    file_option_aliases: tuple[str, ...] = ()
    file_extension: str | None = None
    ends_with_newline: bool = False
    needs_pdf_previews: bool = False
    supports_stdout_reuse: bool = False

    @property
    def file_option_flags(self) -> tuple[str, ...]:
        """All CLI flags for saving this format to a file, primary flag first."""
        if self.file_option is None:
            return ()
        return (self.file_option, *self.file_option_aliases)

    @property
    def uses_console(self) -> bool:
        """Whether stdout writing goes through a styled Rich console writer."""
        return self.console_writer is not None


def _render_terminal(
    report: RedactedReport,
    *,
    options: RenderOptions = DEFAULT_RENDER_OPTIONS,
    preview_images: Mapping[str, bytes] | None = None,
) -> str:
    """Render a redacted report as unstyled terminal text."""
    del preview_images
    return render_redacted_terminal(report, options=options)


def _render_compact(
    report: RedactedReport,
    *,
    options: RenderOptions = DEFAULT_RENDER_OPTIONS,
    preview_images: Mapping[str, bytes] | None = None,
) -> str:
    """Render a redacted report as compact plain records."""
    del preview_images
    return render_redacted_compact(report, options=options)


def _render_json(
    report: RedactedReport,
    *,
    options: RenderOptions = DEFAULT_RENDER_OPTIONS,
    preview_images: Mapping[str, bytes] | None = None,
) -> str:
    """Render a redacted report as indented JSON."""
    del options, preview_images
    return redacted_json(report)


def _render_html(
    report: RedactedReport,
    *,
    options: RenderOptions = DEFAULT_RENDER_OPTIONS,
    preview_images: Mapping[str, bytes] | None = None,
) -> str:
    """Render a redacted report as an offline HTML page."""
    del options
    return render_redacted_html(report, preview_images=preview_images)


def _render_ci(
    report: RedactedReport,
    *,
    options: RenderOptions = DEFAULT_RENDER_OPTIONS,
    preview_images: Mapping[str, bytes] | None = None,
) -> str:
    """Render a redacted report as CI annotations."""
    del preview_images
    return render_redacted_ci_annotations(report, options=options)


def _write_terminal(
    report: RedactedReport,
    console: Console,
    *,
    options: RenderOptions = DEFAULT_RENDER_OPTIONS,
) -> None:
    """Write a redacted report to ``console``, or a brief status to stderr."""
    if (status := brief_status(report)) is not None:
        # A rejected request or a cancelled run says nothing about the paper: one short
        # message on stderr, as for a usage error, and nothing on stdout.
        click.echo(status, err=True)
        return
    print_redacted_report(report, console, options=options)


REPORT_FORMATS: Mapping[OutputFormat, ReportFormatSpec] = MappingProxyType(
    {
        OutputFormat.TERMINAL: ReportFormatSpec(
            format=OutputFormat.TERMINAL,
            name=OutputFormat.TERMINAL.value,
            renderer=_render_terminal,
            console_writer=_write_terminal,
        ),
        OutputFormat.COMPACT: ReportFormatSpec(
            format=OutputFormat.COMPACT,
            name=OutputFormat.COMPACT.value,
            renderer=_render_compact,
        ),
        OutputFormat.JSON: ReportFormatSpec(
            format=OutputFormat.JSON,
            name=OutputFormat.JSON.value,
            renderer=_render_json,
            file_option="--json-report",
            file_option_aliases=("--report",),
            file_extension=".json",
            ends_with_newline=True,
            supports_stdout_reuse=True,
        ),
        OutputFormat.HTML: ReportFormatSpec(
            format=OutputFormat.HTML,
            name=OutputFormat.HTML.value,
            renderer=_render_html,
            file_option="--html-report",
            file_extension=".html",
            needs_pdf_previews=True,
            supports_stdout_reuse=True,
        ),
        OutputFormat.CI: ReportFormatSpec(
            format=OutputFormat.CI,
            name=OutputFormat.CI.value,
            renderer=_render_ci,
        ),
    }
)

OUTPUT_FORMAT_CHOICES: tuple[str, ...] = tuple(spec.name for spec in REPORT_FORMATS.values())


def get_report_format(output_format: OutputFormat | str) -> ReportFormatSpec:
    """Return the :class:`ReportFormatSpec` for ``output_format``.

    Args:
        output_format: An ``OutputFormat`` member or its CLI name.

    Returns:
        The format specification from ``REPORT_FORMATS``.

    Raises:
        ValueError: ``output_format`` is not a known report format.
    """
    return REPORT_FORMATS[OutputFormat(output_format)]


def resolve_output_format(
    output_format: str | OutputFormat | None = None, *, json_output: bool = False
) -> OutputFormat:
    """Resolve ``--json`` and ``--output-format`` into one ``OutputFormat``.

    Args:
        output_format: The ``--output-format`` value, or ``None`` for the default.
        json_output: Whether ``--json`` was given.

    Returns:
        ``OutputFormat.JSON`` for ``--json``, otherwise the chosen format, defaulting to
        ``OutputFormat.TERMINAL``.

    Raises:
        click.UsageError: ``--json`` and ``--output-format`` do not agree.
    """
    if not json_output:
        return OutputFormat(output_format or OutputFormat.TERMINAL)
    if output_format not in {None, OutputFormat.JSON, OutputFormat.JSON.value}:
        raise click.UsageError("--json conflicts with the chosen --output-format")
    return OutputFormat.JSON


def render_redacted_document(
    report: RedactedReport,
    output_format: OutputFormat,
    *,
    options: RenderOptions = DEFAULT_RENDER_OPTIONS,
    preview_images: Mapping[str, bytes] | None = None,
) -> str:
    """Render an already redacted report as text; the terminal format has no styling.

    Args:
        report: The redacted report.
        output_format: The format to render.
        options: Rendering choices for the terminal, compact and CI formats.
        preview_images: PDF preview images for the HTML format.

    Returns:
        The rendered document.
    """
    spec = get_report_format(output_format)
    return spec.renderer(report, options=options, preview_images=preview_images)


def render_document(
    report: Report | RedactedReport,
    output_format: OutputFormat,
    *,
    options: RenderOptions = DEFAULT_RENDER_OPTIONS,
    preview_images: Mapping[str, bytes] | None = None,
) -> str:
    """Render the report as text; the terminal format is rendered without styling.

    Args:
        report: The report to redact and render.
        output_format: The format to render.
        options: Rendering choices, as for :func:`render_redacted_document`.
        preview_images: PDF preview images for the HTML format.

    Returns:
        The rendered document.
    """
    return render_redacted_document(
        redact_report(report), output_format, options=options, preview_images=preview_images
    )


def write_redacted_report(
    report: RedactedReport,
    output_format: OutputFormat,
    *,
    console: Console,
    options: RenderOptions = DEFAULT_RENDER_OPTIONS,
    preview_images: Mapping[str, bytes] | None = None,
    document: str | None = None,
) -> None:
    """Write the final, already redacted report to standard output.

    Args:
        report: The redacted report.
        output_format: The format to write. The terminal format prints styled text to
            ``console``; every other format is echoed as plain text.
        console: The console for the terminal format.
        options: Rendering choices, as for :func:`render_redacted_document`.
        preview_images: PDF preview images for the HTML format.
        document: Text the caller already rendered in ``output_format`` from this exact
            report, such as a saved JSON or HTML file; when ``None`` the report is
            rendered here. The terminal format does not use it.
    """
    spec = get_report_format(output_format)
    if spec.console_writer is not None:
        spec.console_writer(report, console, options=options)
        return
    if document is None:
        document = spec.renderer(report, options=options, preview_images=preview_images)
    click.echo(document, nl=not spec.ends_with_newline)


def write_report(
    report: Report | RedactedReport,
    output_format: OutputFormat,
    *,
    console: Console,
    options: RenderOptions = DEFAULT_RENDER_OPTIONS,
    preview_images: Mapping[str, bytes] | None = None,
    document: str | None = None,
) -> None:
    """Redact ``report`` once, then write it to standard output as ``write_redacted_report``.

    Args:
        report: The report to redact and write.
        output_format: The format to write.
        console: The console for the terminal format.
        options: Rendering choices, as for :func:`render_redacted_document`.
        preview_images: PDF preview images for the HTML format.
        document: Text already rendered from this exact report, as for
            :func:`write_redacted_report`.
    """
    write_redacted_report(
        redact_report(report),
        output_format,
        console=console,
        options=options,
        preview_images=preview_images,
        document=document,
    )


def working_directory_path(path: str | Path) -> str:
    """Name a file as the user can open it from the working directory.

    Args:
        path: An absolute path.

    Returns:
        The path relative to the working directory when it is inside it or at most
        ``_MAX_PARENT_STEPS`` directories above, otherwise the absolute path.
    """
    absolute = Path(path)
    try:
        relative = Path(os.path.relpath(absolute, Path.cwd()))
    except ValueError:  # another drive on Windows
        return str(absolute)
    if relative.parts.count("..") > _MAX_PARENT_STEPS:
        return str(absolute)
    return relative.as_posix()


def annotation_prefix(source: Path) -> str:
    """Return the directory of a project relative to the repository root, for CI annotations.

    GitHub resolves the file of an annotation relative to the repository root, which is
    ``GITHUB_WORKSPACE`` in a job and the working directory elsewhere, while findings
    name files relative to the project.

    Args:
        source: The input of the run.

    Returns:
        The project directory relative to the root, in POSIX form; empty when the input
        is a ZIP, is the root itself or lies outside it.
    """
    if not source.is_dir():
        return ""
    root = Path(os.environ.get(_WORKSPACE_VARIABLE) or Path.cwd()).resolve()
    try:
        relative = source.resolve().relative_to(root)
    except ValueError:
        return ""
    return "" if relative == Path() else relative.as_posix()
