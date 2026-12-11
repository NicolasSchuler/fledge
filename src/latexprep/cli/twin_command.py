"""``fledge twin`` CLI group (``export``, ``sync``, ``status``), diff rendering and exit codes.

Exposes the overwrite-in-place LaTeX prose twin workflow: export a clean ``.txt`` or ``.md``
twin with its sidecar manifest, edit in place with external writing tools, inspect freshness,
and reconcile prose edits back to surgical LaTeX patches or verified updates.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Literal

import click
from rich.text import Text

from ..core.errors import PreparationError, RequestError
from ..core.redaction import LIMIT_REDACTION, redact_data
from ..core.report import Outcome
from ..core.settings import Settings
from ..core.text_safety import escape_single_line_text, sanitize_terminal_text
from ..core.twin_model import (
    TWIN_REPORT_SCHEMA_VERSION,
    CommentPolicy,
    TwinExportOptions,
    TwinExportReport,
    TwinFormat,
    TwinStatusReport,
    TwinSyncReport,
)
from ..workflow import (
    TwinExportRequest,
    TwinStatusRequest,
    TwinSyncRequest,
    export_twin,
    load_project_settings,
    sync_twin,
    twin_status,
)
from ..workspace.config_discovery import select_config
from .cli_inputs import choose_input
from .cli_options import FledgeCommand, input_argument
from .command_options import (
    debug_option,
    main_option,
    quiet_option,
    reject_config_with_isolated,
    settings_file_options,
)
from .exit_codes import exit_code_for
from .terminal_console import stdout_console
from .terminal_report import one_line

TwinReportFormat = Literal["terminal", "compact", "json"]

_DIFF_STYLES = (("+++", "bold"), ("---", "bold"), ("@@", "cyan"), ("+", "green"), ("-", "red"))

TWIN_EXPORT_EXAMPLES = (
    ("fledge twin export paper", "Export paper/main.twin.txt and its sidecar manifest."),
    ("fledge twin export paper --format md", "Export a Markdown twin for Superhuman Docs."),
)
TWIN_SYNC_EXAMPLES = (
    ("fledge twin sync paper --diff", "Preview LaTeX patches without editing any file."),
    ("fledge twin sync paper --apply", "Apply verified edits atomically with backups."),
    (
        "fledge twin sync paper --twin ~/Downloads/main.twin.docx --diff",
        "Reconcile a Grammarly Web .docx download.",
    ),
)
TWIN_STATUS_EXAMPLES = (
    ("fledge twin status paper", "Show source freshness and pending twin edits."),
)


def _styled_diff(diff: str) -> Text:
    """Style a unified diff for terminal output with red deletions and green additions."""
    text = Text()
    for index, line in enumerate(sanitize_terminal_text(diff.rstrip()).split("\n")):
        style = next((color for prefix, color in _DIFF_STYLES if line.startswith(prefix)), "")
        text.append("\n" if index else "")
        text.append(line, style=style)
    return text


def _resolve_report_format(
    output_format: TwinReportFormat | None, *, json_output: bool
) -> TwinReportFormat:
    """Resolve ``--output-format`` and ``--json``, rejecting incompatible combinations."""
    if json_output and output_format is not None and output_format != "json":
        raise click.UsageError("--json cannot be combined with a different --output-format")
    if json_output:
        return "json"
    return output_format or "terminal"


def _load_twin_settings(
    source: Path, main: str | None, config: Path | None, *, isolated: bool
) -> Settings:
    """Load the project settings under the same trust rules as a job.

    Args:
        source: The input folder or archive.
        main: The requested main file, if any.
        config: The explicitly trusted file, if any.
        isolated: Whether to skip discovery.

    Returns:
        The authorized settings for the twin.

    Raises:
        PreparationError: The settings could not be read, validated or authorized.
    """
    selection = select_config(source, config, isolated=isolated)
    return load_project_settings(selection, {"main": main}).settings


def _emit_error(command: str, error: Exception, *, report_format: TwinReportFormat) -> int:
    """Print an expected error and return the appropriate Fledge exit code."""
    suggestion = error.suggestion if isinstance(error, RequestError) else None
    cleaned = redact_data((str(error), suggestion))
    message, suggestion = cleaned if isinstance(cleaned, tuple) else (LIMIT_REDACTION, None)
    message = escape_single_line_text(message)
    click.echo(f"Error: {message}", err=True)
    if suggestion:
        click.echo(f"Next: {escape_single_line_text(suggestion)}", err=True)
    if report_format == "json":
        payload = {
            "schema_version": TWIN_REPORT_SCHEMA_VERSION,
            "command": command,
            "outcome": Outcome.ERROR.value,
            "error": message,
        }
        click.echo(json.dumps(payload, indent=2, ensure_ascii=False))
    return exit_code_for(Outcome.ERROR)


def _render_export(report: TwinExportReport, *, json_output: bool) -> None:
    """Render a twin export report in JSON or Rich terminal format."""
    if json_output:
        click.echo(json.dumps(report.to_dict(), indent=2, ensure_ascii=False))
        return
    report = report.redacted_copy()
    console = stdout_console()
    console.print(Text(f"Exported prose twin ({report.format})", style="bold green"))
    console.print(Text(f"  Twin:     {one_line(report.twin_path)}"))
    console.print(Text(f"  Manifest: {one_line(report.manifest_path)}"))
    console.print(
        Text(
            f"  Scope:    {report.block_count} blocks, {report.slot_count} protected slots "
            f"across {len(report.source_files)} file(s)"
        )
    )
    for note in report.advisories:
        console.print(Text(f"  Note:     {one_line(note)}", style="yellow"))


def _emit_compact_sync_footer(report: TwinSyncReport, *, show_diff: bool) -> None:
    """Print optional error, artifact paths, advisories and diffs in compact sync mode."""
    for label, value in (
        ("error", report.error),
        ("output", report.output_dir),
        ("patch", report.patch_file),
        ("backup", report.backup_dir),
    ):
        if value:
            click.echo(f"{label}: {one_line(value)}")
    for note in report.advisories:
        click.echo(f"note: {one_line(note)}")
    if show_diff:
        for patch in report.file_patches:
            click.echo(sanitize_terminal_text(patch.diff.rstrip()))


def _render_sync_compact(report: TwinSyncReport, *, show_diff: bool) -> None:
    """Render a deterministic line-oriented compact sync report."""
    counts = report.tier_counts()
    click.echo(
        f"{report.outcome.value} | "
        f"tier1={counts[1]} tier2={counts[2]} tier3={counts[3]} conflicts={counts[4]} | "
        f"applied={str(report.applied).lower()} main={one_line(report.main_file)}"
    )
    if report.stale_files:
        click.echo("stale: " + ", ".join(one_line(f) for f in report.stale_files))
    for item in report.block_outcomes:
        if item.tier > 1:
            click.echo(
                f"{one_line(item.block_id)} tier={item.tier} "
                f"{one_line(item.file)}:{item.start_line} | {one_line(item.note)}"
            )
    _emit_compact_sync_footer(report, show_diff=show_diff)


def _print_sync_outcomes(console, report: TwinSyncReport) -> None:
    """Print changed and conflicted block summaries for terminal output."""
    for item in report.block_outcomes:
        if item.tier in {2, 3}:
            line = (
                f"  [{one_line(item.block_id)}] {one_line(item.file)}:{item.start_line} - "
                f"{one_line(item.note)}"
            )
            console.print(Text(line, style="cyan"))
        elif item.tier == 4:
            line = (
                f"  [{one_line(item.block_id)}] {one_line(item.file)}:{item.start_line} - "
                f"{one_line(item.note)}"
            )
            console.print(Text(line, style="red"))
            if item.remediation:
                console.print(Text(f"    Next: {one_line(item.remediation)}", style="dim"))


def _print_sync_artifacts(console, report: TwinSyncReport) -> None:
    """Print verification errors, written outputs and advisories."""
    if report.error:
        console.print(Text(f"  Verification: {one_line(report.error)}", style="red"))
    if report.applied and report.backup_dir:
        console.print(
            Text(f"  Applied in place. Backups: {one_line(report.backup_dir)}", style="green")
        )
    if report.output_dir:
        console.print(
            Text(f"  Patched copy written to: {one_line(report.output_dir)}", style="green")
        )
    if report.patch_file:
        console.print(Text(f"  Patch written to: {one_line(report.patch_file)}"))
    for note in report.advisories:
        console.print(Text(f"  Note: {one_line(note)}", style="yellow"))


def _render_sync_terminal(report: TwinSyncReport, *, show_diff: bool) -> None:
    """Render a human-readable Rich terminal sync report."""
    console = stdout_console()
    counts = report.tier_counts()
    style = "bold green" if report.outcome.passed else "bold red"
    console.print(Text(f"Twin sync: {report.outcome.value}", style=style))
    console.print(
        Text(
            f"  Blocks: {counts[1]} unchanged, {counts[2]} surgical (Tier 2), "
            f"{counts[3]} rewritten (Tier 3), {counts[4]} conflicts (Tier 4)"
        )
    )
    if report.stale_files:
        stale_joined = ", ".join(one_line(f) for f in report.stale_files)
        console.print(Text(f"  Stale .tex files changed since export: {stale_joined}", style="red"))
    _print_sync_outcomes(console, report)
    _print_sync_artifacts(console, report)
    if show_diff:
        for patch in report.file_patches:
            console.print(_styled_diff(patch.diff))


def _render_sync(
    report: TwinSyncReport, *, report_format: TwinReportFormat, show_diff: bool
) -> None:
    """Render a twin sync report in the chosen format."""
    if report_format == "json":
        click.echo(json.dumps(report.to_dict(), indent=2, ensure_ascii=False))
    elif report_format == "compact":
        _render_sync_compact(report.redacted_copy(), show_diff=show_diff)
    else:
        _render_sync_terminal(report.redacted_copy(), show_diff=show_diff)


def _render_status(report: TwinStatusReport, *, report_format: TwinReportFormat) -> None:
    """Render a twin status report in the chosen format."""
    if report_format == "json":
        click.echo(json.dumps(report.to_dict(), indent=2, ensure_ascii=False))
        return
    report = report.redacted_copy()
    if report_format == "compact":
        click.echo(
            f"{report.outcome.value} | changed={report.changed_blocks} "
            f"conflicts={report.conflict_blocks} stale={len(report.stale_files)} | "
            f"twin={one_line(report.twin_path)}"
        )
        if report.error:
            click.echo(f"error: {one_line(report.error)}")
        for note in report.advisories:
            click.echo(f"note: {one_line(note)}")
        return
    console = stdout_console()
    style = "bold green" if report.outcome.passed else "bold red"
    console.print(Text(f"Twin status: {report.outcome.value}", style=style))
    console.print(Text(f"  Twin:     {one_line(report.twin_path)}"))
    console.print(Text(f"  Manifest: {one_line(report.manifest_path)}"))
    if report.stale_files:
        stale_joined = ", ".join(one_line(f) for f in report.stale_files)
        console.print(Text(f"  Stale files: {stale_joined}", style="red"))
    else:
        console.print(
            Text(
                f"  Blocks:   {report.unchanged_blocks} unchanged, "
                f"{report.changed_blocks} pending edits, {report.conflict_blocks} conflicts"
            )
        )
    if report.error:
        console.print(Text(f"  Verification: {one_line(report.error)}", style="red"))
    for note in report.advisories:
        console.print(Text(f"  Note:     {one_line(note)}", style="yellow"))


@click.group(
    "twin",
    short_help="Export and sync an editable prose twin for external writing tools.",
)
def twin_command() -> None:
    """Export clean prose twins (.txt or .md) and mirror edits back to LaTeX safely."""


@twin_command.command(
    "export",
    cls=FledgeCommand,
    short_help="Export a LaTeX manuscript to an editable prose twin.",
    examples=TWIN_EXPORT_EXAMPLES,
)
@input_argument
@main_option
@click.option(
    "-f",
    "--format",
    "twin_format",
    type=click.Choice(["txt", "md"]),
    default="txt",
    show_default=True,
    help="Output prose format: txt for TextEdit/Grammarly, md for Superhuman Docs.",
)
@click.option(
    "-o",
    "--output",
    type=click.Path(dir_okay=False, path_type=Path),
    help="Destination twin file; defaults to <project>/<main_stem>.twin.<format>.",
)
@click.option(
    "--manifest",
    "manifest_path",
    type=click.Path(dir_okay=False, path_type=Path),
    help="Explicit sidecar manifest path; defaults under .fledge-twin/.",
)
@click.option(
    "--aux",
    "aux_path",
    type=click.Path(dir_okay=False, path_type=Path),
    help="Read section, float and citation numbers from this .aux file.",
)
@click.option("--no-aux", is_flag=True, help="Ignore sibling .aux files and use document order.")
@click.option(
    "--include-captions/--no-captions",
    default=True,
    show_default=True,
    help="Include figure and table captions as editable blocks.",
)
@click.option(
    "--include-footnotes/--no-footnotes",
    default=True,
    show_default=True,
    help="Detach footnotes into editable blocks below their paragraph.",
)
@click.option(
    "--include-headings/--no-headings",
    default=True,
    show_default=True,
    help="Include section and subsection headings.",
)
@click.option(
    "--include-lists/--no-lists",
    default=True,
    show_default=True,
    help="Include itemize and enumerate list items.",
)
@click.option("--force", is_flag=True, help="Overwrite an existing twin file.")
@click.option("--json", "json_output", is_flag=True, help="Print the export summary as JSON.")
@quiet_option
@settings_file_options
@debug_option
def twin_export_command(**kwargs: Any) -> int:
    """Export a clean .txt or .md prose twin alongside its sidecar manifest."""
    source: Path = kwargs["source"]
    main: str | None = kwargs["main"]
    twin_format: TwinFormat = kwargs["twin_format"]
    aux_path: Path | None = kwargs["aux_path"]
    no_aux: bool = kwargs["no_aux"]
    config: Path | None = kwargs["config"]
    isolated: bool = kwargs["isolated"]
    json_output: bool = kwargs["json_output"]
    if aux_path is not None and no_aux:
        raise click.UsageError("--aux cannot be combined with --no-aux")
    reject_config_with_isolated(config, isolated=isolated)
    choice = choose_input(source, main)
    if choice.note is not None and not kwargs["quiet"]:
        click.echo(escape_single_line_text(redact_data(choice.note)), err=True)
    report_format: TwinReportFormat = "json" if json_output else "terminal"
    try:
        settings = _load_twin_settings(choice.source, choice.main, config, isolated=isolated)
        options = TwinExportOptions(
            format=twin_format,
            include_captions=kwargs["include_captions"],
            include_footnotes=kwargs["include_footnotes"],
            include_headings=kwargs["include_headings"],
            include_lists=kwargs["include_lists"],
        )
        report = export_twin(
            TwinExportRequest(
                source=choice.source,
                main=choice.main,
                options=options,
                output=kwargs["output"],
                manifest_path=kwargs["manifest_path"],
                aux_path=aux_path,
                use_aux=not no_aux,
                force=kwargs["force"],
                settings=settings,
            )
        )
        _render_export(report, json_output=json_output)
    except BrokenPipeError:
        raise
    except (RequestError, PreparationError, OSError) as error:
        return _emit_error("twin export", error, report_format=report_format)
    return exit_code_for(report.outcome)


@twin_command.command(
    "sync",
    cls=FledgeCommand,
    short_help="Reconcile prose twin edits back into LaTeX patches or updates.",
    examples=TWIN_SYNC_EXAMPLES,
)
@input_argument
@main_option
@click.option(
    "--twin",
    "twin_path",
    type=click.Path(dir_okay=False, path_type=Path),
    help="Edited twin file (.txt, .md or Grammarly Web .docx); auto-discovered by default.",
)
@click.option(
    "--manifest",
    "manifest_path",
    type=click.Path(dir_okay=False, path_type=Path),
    help="Explicit sidecar manifest path.",
)
@click.option("--diff", "show_diff", is_flag=True, help="Print unified diffs of planned edits.")
@click.option(
    "--patch-out",
    "patch_out",
    type=click.Path(dir_okay=False, path_type=Path),
    help="Write combined unified diff to FILE.",
)
@click.option(
    "--apply",
    "apply_edits",
    is_flag=True,
    help="Apply verified edits atomically in place (creates backups under .fledge-twin/).",
)
@click.option(
    "-o",
    "--output",
    "output_dir",
    type=click.Path(file_okay=False, path_type=Path),
    help="Write a complete patched copy to DIR outside INPUT instead of editing in place.",
)
@click.option(
    "--skip-conflicts",
    is_flag=True,
    help="Apply clean Tier-2/Tier-3 blocks while leaving Tier-4 conflict blocks untouched.",
)
@click.option(
    "--comment-policy",
    type=click.Choice(["conflict", "hoist"]),
    default="conflict",
    show_default=True,
    help="How Tier-3 full-block rewrites handle inline % comments.",
)
@click.option(
    "--verify-build",
    is_flag=True,
    help="Run 'fledge check' on a staged patched copy before committing edits.",
)
@click.option(
    "--output-format",
    "output_format",
    type=click.Choice(["terminal", "compact", "json"]),
    default=None,
    help="Report format printed on stdout.",
)
@click.option("--json", "json_output", is_flag=True, help="Print the sync report as JSON.")
@click.option("--force", is_flag=True, help="Replace an existing --output folder or --patch-out.")
@quiet_option
@settings_file_options
@debug_option
def twin_sync_command(**kwargs: Any) -> int:
    """Reconcile an edited twin back to verified LaTeX diffs (read-only unless --apply)."""
    apply_edits: bool = kwargs["apply_edits"]
    output_dir: Path | None = kwargs["output_dir"]
    if apply_edits and output_dir is not None:
        raise click.UsageError("--apply cannot be combined with --output")
    report_format = _resolve_report_format(
        kwargs["output_format"], json_output=kwargs["json_output"]
    )
    config: Path | None = kwargs["config"]
    isolated: bool = kwargs["isolated"]
    reject_config_with_isolated(config, isolated=isolated)
    choice = choose_input(kwargs["source"], kwargs["main"])
    if choice.note is not None and not kwargs["quiet"]:
        click.echo(escape_single_line_text(redact_data(choice.note)), err=True)
    try:
        settings = _load_twin_settings(choice.source, choice.main, config, isolated=isolated)
        comment_policy: CommentPolicy = kwargs["comment_policy"]
        report = sync_twin(
            TwinSyncRequest(
                source=choice.source,
                main=choice.main,
                twin_path=kwargs["twin_path"],
                manifest_path=kwargs["manifest_path"],
                apply=apply_edits,
                output_dir=output_dir,
                patch_out=kwargs["patch_out"],
                skip_conflicts=kwargs["skip_conflicts"],
                comment_policy=comment_policy,
                verify_build=kwargs["verify_build"],
                force=kwargs["force"],
                settings=settings,
            )
        )
        _render_sync(report, report_format=report_format, show_diff=kwargs["show_diff"])
    except BrokenPipeError:
        raise
    except (RequestError, PreparationError, OSError) as error:
        return _emit_error("twin sync", error, report_format=report_format)
    return exit_code_for(report.outcome)


@twin_command.command(
    "status",
    cls=FledgeCommand,
    short_help="Show twin freshness, stale source files and pending edits.",
    examples=TWIN_STATUS_EXAMPLES,
)
@input_argument
@main_option
@click.option(
    "--twin",
    "twin_path",
    type=click.Path(dir_okay=False, path_type=Path),
    help="Twin file to inspect; auto-discovered by default.",
)
@click.option(
    "--manifest",
    "manifest_path",
    type=click.Path(dir_okay=False, path_type=Path),
    help="Explicit sidecar manifest path.",
)
@click.option(
    "--output-format",
    "output_format",
    type=click.Choice(["terminal", "compact", "json"]),
    default=None,
    help="Report format printed on stdout.",
)
@click.option("--json", "json_output", is_flag=True, help="Print status as JSON.")
@quiet_option
@settings_file_options
@debug_option
def twin_status_command(**kwargs: Any) -> int:
    """Inspect source SHA-256 freshness and pending edits in the active prose twin."""
    report_format = _resolve_report_format(
        kwargs["output_format"], json_output=kwargs["json_output"]
    )
    config: Path | None = kwargs["config"]
    isolated: bool = kwargs["isolated"]
    reject_config_with_isolated(config, isolated=isolated)
    choice = choose_input(kwargs["source"], kwargs["main"])
    if choice.note is not None and not kwargs["quiet"]:
        click.echo(escape_single_line_text(redact_data(choice.note)), err=True)
    try:
        settings = _load_twin_settings(choice.source, choice.main, config, isolated=isolated)
        report = twin_status(
            TwinStatusRequest(
                source=choice.source,
                main=choice.main,
                twin_path=kwargs["twin_path"],
                manifest_path=kwargs["manifest_path"],
                settings=settings,
            )
        )
        _render_status(report, report_format=report_format)
    except BrokenPipeError:
        raise
    except (RequestError, PreparationError, OSError) as error:
        return _emit_error("twin status", error, report_format=report_format)
    return exit_code_for(report.outcome)
