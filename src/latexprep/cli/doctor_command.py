"""CLI adapter for bounded local setup diagnostics.

Resolves the settings file for an optional project path or ``--config`` option, applies
any ``--engine`` override, runs :func:`latexprep.workflow.doctor.run_doctor`, and writes the
redacted terminal or JSON setup report. The terminal report is followed by the verified
tool version table and, after a pass, the command that checks a paper next.
"""

from __future__ import annotations

import asyncio
import shlex
from collections.abc import Mapping
from dataclasses import replace
from pathlib import Path

import click
from rich.console import Console
from rich.table import Table
from rich.text import Text

from ..core.findings import cancelled_finding
from ..core.report import UNFINISHED_SCOPE, RedactedReport, Report, redact_report
from ..core.setting_choices import ENGINES, Engine
from ..core.text_safety import sanitize_terminal_text
from ..workflow import load_settings, run_doctor
from ..workspace.config_discovery import resolve_config_path
from .cli_options import FledgeCommand
from .command_options import (
    debug_option,
    discard_closed_stdout,
    quiet_option,
    record_cancellation,
    record_job_failure,
    reject_config_with_isolated,
    settings_file_options,
)
from .exit_codes import exit_code_for
from .finding_view import RenderOptions
from .report_formats import get_report_format, resolve_output_format, write_redacted_report
from .terminal_console import stderr_console, stdout_console
from .terminal_progress import TerminalProgress
from .terminal_report import print_next_step

DOCTOR_EXAMPLES = (
    ("fledge doctor", "Test TeX and the PDF tools with the default settings."),
    ("fledge doctor paper", "Test the engines that the settings of paper choose."),
    ("fledge doctor --engine lualatex", "Test one engine instead of the configured ones."),
)


def _tool_summary(record: object) -> str:
    """Describe one tool of a setup report: its first version line, or why there is none.

    Args:
        record: The entry of ``Report.tools`` that doctor wrote for the tool.

    Returns:
        The version line, "not found" or "version not verified", followed by "(optional)"
        for a tool the run did not need.
    """
    if not isinstance(record, Mapping):
        return "unknown"
    version = record.get("version")
    if not record.get("installed"):
        text = "not found"
    elif isinstance(version, list) and version and isinstance(version[0], str):
        text = version[0]
    else:
        text = "version not verified"
    return f"{text} (optional)" if record.get("required") is False else text


def print_tool_versions(tools: Mapping[str, object], console: Console) -> None:
    """List each tool doctor looked for with its version, after the setup report.

    Args:
        tools: The tools of the setup report, by name.
        console: The console that prints the list.
    """
    if not tools:
        return
    table = Table(title="Tools", title_justify="left", box=None, padding=(0, 2, 0, 2))
    table.add_column("Tool", style="bold", no_wrap=True)
    table.add_column("Version")
    for name in sorted(tools):
        table.add_row(
            Text(sanitize_terminal_text(name)),
            Text(sanitize_terminal_text(_tool_summary(tools[name]))),
        )
    console.print()
    console.print(table)


def _shell_path(path: Path) -> str:
    """Quote a path for the shell, writing the home folder as ``~`` as the tool list does.

    Other folders, such as the temporary one that the tool list shows as ``<tmp>``, stay as
    given, so the command can still be run.
    """
    try:
        inside_home = path.relative_to(Path.home())
    except (ValueError, RuntimeError):  # outside the home folder, or no home folder
        return shlex.quote(str(path))
    if inside_home == Path():
        return "~"
    return f"~/{shlex.quote(inside_home.as_posix())}"


def next_step_after_doctor(project: Path | None) -> str:
    """Suggest how to check a paper once the setup passed: ``fledge inspect`` on it.

    Args:
        project: The INPUT of the doctor run, or ``None``; the step names it when given and
            otherwise explains the placeholder PATH.

    Returns:
        The step, with a given INPUT shell-quoted and a home folder in it written as ``~``.
    """
    if project is None:
        return "fledge inspect PATH, where PATH is your paper's folder or ZIP"
    return f"fledge inspect {_shell_path(project)}"


@click.command(
    "doctor",
    cls=FledgeCommand,
    short_help="Test that your TeX setup works.",
    help=(
        "Test the local setup with a tiny built-in document.\n\n"
        "INPUT, a project folder or ZIP, selects the settings that apply to it. With no "
        "INPUT, defaults apply unless --config is supplied. Every configured document "
        "engine is exercised. Your manuscript is never compiled or changed. A pass covers "
        "the built-in fixture, not project packages, custom classes, or venue compliance."
    ),
    examples=DOCTOR_EXAMPLES,
)
@click.argument(
    "project",
    required=False,
    metavar="[INPUT]",
    type=click.Path(exists=True, path_type=Path),
)
@click.option(
    "--engine",
    type=click.Choice(ENGINES),
    help="TeX engine to test instead of the configured one "
    "(default pdflatex unless a settings file chooses another).",
)
@settings_file_options
@debug_option
@click.option("--json", "json_output", is_flag=True, help="Print the structured setup report.")
@quiet_option
def doctor_command(
    project: Path | None,
    engine: Engine | None,
    config: Path | None,
    *,
    isolated: bool,
    json_output: bool,
    quiet: bool,
) -> int:
    """Test the local setup with a tiny built-in document and print the setup report.

    Args:
        project: Optional project folder or ZIP used only to discover settings.
        engine: Optional TeX engine override replacing the configured engine(s).
        config: Explicit settings file path, or ``None`` to discover one.
        isolated: Whether to ignore project-discovered settings files.
        json_output: Whether to print the structured JSON report instead of terminal output.
        quiet: Whether to suppress progress messages on stderr.

    Returns:
        The process exit code corresponding to the setup report's outcome.
    """
    reject_config_with_isolated(config, isolated=isolated)
    failure_report = Report("doctor", scope=UNFINISHED_SCOPE)
    finished: Report | RedactedReport = failure_report
    job_started = False
    try:
        selected = (
            resolve_config_path(project or Path.cwd(), config, isolated=isolated)
            if project is not None or config is not None
            else None
        )
        settings = load_settings(selected, {"engine": engine})
        if engine is not None and settings.workflow.documents:
            documents = tuple(
                replace(document, engine=engine) for document in settings.workflow.documents
            )
            settings = replace(settings, workflow=replace(settings.workflow, documents=documents))
        job_started = True
        with TerminalProgress(stderr_console(), quiet=quiet) as progress:
            if selected is None and project is None:
                finished = asyncio.run(run_doctor(settings, progress=progress))
            else:
                finished = asyncio.run(
                    run_doctor(settings, progress=progress, config_path=selected, project=project)
                )
    except (KeyboardInterrupt, asyncio.CancelledError):
        record_cancellation(
            failure_report,
            cancelled_finding(
                "Setup diagnostics were cancelled.", "Rerun fledge doctor when ready."
            ),
        )
        finished = failure_report
    except Exception as error:  # noqa: BLE001 - recorded as a job failure with its cause
        record_job_failure(
            failure_report,
            error,
            "Correct the selected settings or configuration path and rerun fledge doctor.",
            job_started=job_started,
        )
        finished = failure_report
    # One redacted copy of the finished report feeds both the report and the tool list.
    public = redact_report(finished)
    output_format = resolve_output_format(json_output=json_output)
    try:
        console = stdout_console()
        write_redacted_report(
            public,
            output_format,
            console=console,
            options=RenderOptions(show_passed=True),
        )
        if get_report_format(output_format).uses_console:
            print_tool_versions(public.tools, console)
            if public.outcome.passed:
                console.print()
                print_next_step(next_step_after_doctor(project), console)
    except BrokenPipeError:
        # The reader of stdout stopped early; the verdict is still the exit code.
        discard_closed_stdout()
    return exit_code_for(public.outcome)
