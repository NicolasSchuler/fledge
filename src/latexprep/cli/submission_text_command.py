"""CLI adapter for source-only submission text export.

Previews the title, abstract and keywords of a paper in the form a submission system
asks for them, or prints one field ready to paste. Reading and converting the text is in
``submission_text``; no TeX compilation or network access is involved.
"""

from __future__ import annotations

import json
from dataclasses import asdict
from pathlib import Path
from tempfile import TemporaryDirectory

import click
from rich.text import Text

from ..checks.submission.submission_text import FIELD_NAMES, SubmissionField, read_submission_text
from ..core.errors import PreparationError
from ..core.report import Outcome
from ..core.text_safety import escape_single_line_text
from ..workflow import load_settings
from ..workspace.config_discovery import resolve_config_path
from ..workspace.import_budget import ImportLimits
from ..workspace.project import import_project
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

# Increases only when a field of the JSON output is removed, renamed or changes meaning;
# new fields may appear within a version.
SUBMISSION_TEXT_SCHEMA_VERSION = 1

SUBMISSION_TEXT_EXAMPLES = (
    ("fledge submission-text paper", "Preview the title, abstract and keywords."),
    ("fledge submission-text paper --field abstract", "Print the abstract, ready to paste."),
)


def _read_fields(
    source: Path, main: str | None, config: Path | None, *, isolated: bool
) -> dict[str, SubmissionField]:
    """Import the project into a temporary folder and read its submission fields.

    Args:
        source: The project folder or ZIP archive to import.
        main: The main file named on the command line, or ``None`` to use the settings.
        config: The configuration file named on the command line, or ``None`` to discover
            one.
        isolated: Whether to skip the search for a settings file.

    Returns:
        The submission fields by name, as :func:`read_submission_text` reads them.
    """
    settings = load_settings(resolve_config_path(source, config, isolated=isolated), {"main": main})
    with TemporaryDirectory(prefix="fledge-submission-text-") as temporary:
        limits = ImportLimits.from_settings(settings)
        imported = import_project(source, Path(temporary) / "project", limits)
        return read_submission_text(imported.root, settings.main)


def _print_fields(fields: dict[str, SubmissionField]) -> None:
    """Print the preview: each field with its status, candidates and review notes."""
    console = stdout_console()
    for name, value in fields.items():
        console.print(Text(f"{name.capitalize()} ({value.status})", style="bold"))
        console.print(Text(value.draft))
        for candidate in value.candidates:
            console.print(Text("Candidate: " + candidate))
        for issue in value.issues:
            console.print(Text("Review: " + issue))


def _print_one_field(name: str, fields: dict[str, SubmissionField]) -> None:
    """Print a ready field as one line; otherwise explain on stderr and exit as blocked.

    Args:
        name: The name of the field to print.
        fields: The submission fields by name.

    Raises:
        click.exceptions.Exit: The field is not ready; the exit code is that of
            ``Outcome.BLOCKED``.
    """
    selected = fields[name]
    if selected.status == "ready":
        click.echo(selected.draft)
        return
    click.echo(f"{name}: {selected.status}; no copy-ready text exported.", err=True)
    for issue in selected.issues:
        click.echo(f"  {issue}", err=True)
    raise click.exceptions.Exit(exit_code_for(Outcome.BLOCKED))


_SUBMISSION_TEXT_HELP = (
    "Preview title, abstract and keywords, or export one ready field as a single line."
    "\n\n"
    "INPUT is a project folder or ZIP, or its main .tex file. No TeX compilation or "
    "network access is used."
)


@click.command(
    "submission-text",
    cls=FledgeCommand,
    short_help="Preview title, abstract and keywords for a submission form.",
    help=_SUBMISSION_TEXT_HELP,
    examples=SUBMISSION_TEXT_EXAMPLES,
)
@input_argument
@main_option
@click.option(
    "--field",
    type=click.Choice(FIELD_NAMES),
    help="Print only this field as one line of text ready to paste; the exit code is 3 "
    "when it is not ready.",
)
@click.option(
    "--json", "json_output", is_flag=True, help="Return all fields and readiness details."
)
@quiet_option
@settings_file_options
@debug_option
def submission_text_command(
    source: Path,
    main: str | None,
    field: str | None,
    *,
    json_output: bool,
    quiet: bool,
    config: Path | None,
    isolated: bool,
) -> None:
    """Preview title, abstract and keywords, or export one ready field as a single line.

    Args:
        source: Project folder, ZIP archive, or main ``.tex`` file.
        main: Optional main ``.tex`` path relative to ``source``.
        field: Optional single field name to print as one line ready to paste.
        json_output: Whether to print all fields and readiness metadata as JSON.
        quiet: Whether to suppress informational input notes on stderr.
        config: Explicit TOML settings file, or ``None`` to discover one.
        isolated: Whether to ignore discovered settings files and use defaults.

    Raises:
        click.UsageError: Incompatible options were combined (such as ``--json`` with
            ``--field``, or ``--config`` with ``--isolated``).
        click.exceptions.Exit: Reading failed (error exit code) or a requested or
            previewed field is unresolved (blocked exit code).
    """
    if json_output and field is not None:
        raise click.UsageError("--json returns all fields; do not combine it with --field")
    reject_config_with_isolated(config, isolated=isolated)
    source, main, note = choose_input(source, main)
    if note is not None and not quiet:
        click.echo(note, err=True)
    try:
        fields = _read_fields(source, main, config, isolated=isolated)
    except (PreparationError, OSError) as error:
        message = escape_single_line_text(f"Cannot export submission text: {error}")
        click.echo(message, err=True)
        if json_output:
            # A script that parses standard output gets an object it can recognize.
            payload = {"schema_version": SUBMISSION_TEXT_SCHEMA_VERSION, "error": message}
            click.echo(json.dumps(payload, ensure_ascii=False, indent=2))
        raise click.exceptions.Exit(exit_code_for(Outcome.ERROR)) from error
    if json_output:
        payload = {
            "schema_version": SUBMISSION_TEXT_SCHEMA_VERSION,
            "fields": {name: asdict(value) for name, value in fields.items()},
        }
        click.echo(json.dumps(payload, ensure_ascii=False, indent=2))
    elif field is not None:
        _print_one_field(field, fields)
        return
    else:
        _print_fields(fields)
    if any(value.status == "unresolved" for value in fields.values()):
        raise click.exceptions.Exit(exit_code_for(Outcome.BLOCKED))
