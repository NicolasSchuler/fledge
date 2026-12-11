"""The options of a job command and how they are layered into ``Settings``.

Owns ``CommandOptions``, the values a job command was given, and
``resolve_command_settings``, which adds command-line check selection to the validated
project settings. The command line and the language server both resolve their
settings here, so a project is checked under the same settings in either.

Does not own: the Click options that fill ``CommandOptions`` (``cli_options``), reading
and validating a settings file (``latexprep.workflow``) or finding it
(``workspace.config_discovery``).
"""

from __future__ import annotations

from dataclasses import dataclass, fields, replace
from pathlib import Path

from ..core.errors import PreparationError, RequestError, SettingsError
from ..core.execution_records import record_settings_source
from ..core.report import Report
from ..core.rules.rules import RULES
from ..core.settings import SETTING_NAMES, Settings
from ..workflow import (
    JobCommand,
    ResolvedSettings,
    command_runs_rule,
    load_project_settings,
)
from ..workspace.config_discovery import ConfigDiscoveryError, select_config
from .report_formats import OutputFormat, resolve_output_format

__all__ = [
    "CommandOptions",
    "load_command_settings",
    "resolve_command_settings",
    "settings_suggestion",
    "suggest_selectors",
]


@dataclass(frozen=True, kw_only=True, slots=True)
class CommandOptions:
    """The options of a job command; options another command lacks keep their defaults.

    An option that sets a setting and is ``None`` leaves that setting alone; see
    :meth:`setting_overrides`.

    Attributes:
        command: The job command.
        source: The input: a source folder or ZIP file, or a PDF for ``pdf check``.
        config: The value of ``--config``.
        isolated: Whether ``--isolated`` was given.
        json_output: Whether ``--json`` was given.
        output_format: The value of ``--output-format``.
        html_report: The value of ``--html-report``.
        preview_output: The value of ``--preview-output``.
        diagnostics: The value of ``--diagnostics``.
        report: The value of ``--json-report``.
        quiet: Whether ``--quiet`` was given.
        show_passed: Whether ``--show-passed`` was given.
        show_files: Whether ``--show-files`` was given.
        jobs: The value of ``--jobs``.
        build_jobs: The value of ``--build-jobs``.
        render_jobs: The value of ``--render-jobs``.
        job_timeout_seconds: The value of ``--job-timeout-seconds``.
        timeout_seconds: The value of ``--timeout-seconds``.
        select_checks: The selectors given with ``--select``.
        ignore_checks: The selectors given with ``--ignore``.
        suggest: Whether ``--suggest`` was given.
        missing_optional_tools: The value of ``--missing-optional-tools``.
        preset: The value of ``--preset``.
        online: ``True`` for ``--online``, ``False`` for ``--offline``, ``None`` when neither was
            given.
        main: The value of ``--main``.
        engine: The value of ``--engine``.
        bibliography_backend: The value of ``--bibliography-backend``.
        reference_pdf: The value of ``--reference-pdf``.
        max_pages: The value of ``--max-pages``.
        output: The value of ``--output``.
        layout: The value of ``--layout``.
        apply_formatting: ``True`` for ``--format``, ``False`` for ``--no-format``, ``None`` when
            neither was given.
        normalize_doi: ``True`` for ``--normalize-doi``, ``False`` for ``--no-normalize-doi``,
            ``None`` when neither was given.
        cleanup: ``True`` for ``--cleanup``, ``False`` for ``--no-cleanup``, ``None`` when neither
            was given.
        dry_run: Whether ``--dry-run`` was given.
        diff: Whether ``--diff`` was given.
        force: Whether ``--force`` was given.
    """

    command: JobCommand
    source: Path
    config: Path | None = None
    isolated: bool = False
    json_output: bool = False
    output_format: str | None = None
    html_report: Path | None = None
    preview_output: Path | None = None
    diagnostics: Path | None = None
    report: Path | None = None
    quiet: bool = False
    show_passed: bool = False
    show_files: bool = False
    jobs: int | None = None
    build_jobs: int | None = None
    render_jobs: int | None = None
    job_timeout_seconds: int | None = None
    timeout_seconds: int | None = None
    select_checks: tuple[str, ...] = ()
    ignore_checks: tuple[str, ...] = ()
    suggest: bool = False
    missing_optional_tools: str | None = None
    emit_bib_edits: Path | None = None
    preset: str | tuple[str, ...] | None = None
    online: bool | None = None
    main: str | None = None
    engine: str | None = None
    bibliography_backend: str | None = None
    reference_pdf: Path | None = None
    max_pages: int | None = None
    output: Path | None = None
    layout: str | None = None
    apply_formatting: bool | None = None
    normalize_doi: bool | None = None
    cleanup: bool | None = None
    dry_run: bool = False
    diff: bool = False
    force: bool = False

    def setting_overrides(self) -> dict[str, object]:
        """Collect the settings given on the command line.

        An omitted option leaves its setting alone.

        Returns:
            The value of each given option that sets the top-level setting of the same
            name, by setting name.
        """
        return {
            name: value for name in _SETTING_OPTIONS if (value := getattr(self, name)) is not None
        }

    def setting_options(self) -> list[str]:
        """Write the settings given on the command line back as command-line words.

        Returns:
            The option and value of each setting in :meth:`setting_overrides`, in the
            order of the fields; a switch is written in its on or off form alone.
        """
        words: list[str] = []
        for name, value in self.setting_overrides().items():
            flag = _setting_flag(name)
            if isinstance(value, bool):
                words.append(flag if value else f"--no-{flag.removeprefix('--')}")
            else:
                words += [flag, str(value)]
        return words

    def output_choice(self) -> OutputFormat:
        """Choose the format of the final report.

        Returns:
            JSON for ``--json``, otherwise the ``--output-format`` choice, which defaults
            to the terminal format.

        Raises:
            click.UsageError: ``--json`` and ``--output-format`` do not agree.
        """
        return resolve_output_format(self.output_format, json_output=self.json_output)


# Command options that set the top-level setting of the same name.
_SETTING_OPTIONS = tuple(item.name for item in fields(CommandOptions) if item.name in SETTING_NAMES)
# Settings whose command-line option is not the setting name in kebab case.
_SETTING_FLAGS = {"apply_formatting": "--format"}


def _setting_flag(name: str) -> str:
    """Name the command-line option that sets the top-level setting ``name``.

    Returns:
        The option, such as ``--engine`` for ``engine``; for a switch, the form that turns
        it on.
    """
    return _SETTING_FLAGS.get(name, f"--{name.replace('_', '-')}")


def _preset_label(preset: str | tuple[str, ...] | None) -> str | None:
    """Format one or more preset names for reports and error suggestions."""
    if not preset:
        return None
    if isinstance(preset, str):
        return preset
    return ",".join(preset)


def settings_suggestion(
    names: tuple[str, ...],
    overrides: dict[str, object],
    config_path: Path | None,
    preset: str | tuple[str, ...] | None,
) -> str:
    """Name where each setting at fault in a validation error was supplied.

    Args:
        names: The settings at fault.
        overrides: The settings given on the command line.
        config_path: The settings file in use, if any.
        preset: The preset(s) in use, if any.

    Returns:
        A next step that names the command-line option, settings file or preset of each
        setting at fault; when none can be named, one that asks to correct the settings
        file or the options.
    """
    preset_label = _preset_label(preset)
    sources = []
    for name in names:
        if name in overrides:
            sources.append(f"{_setting_flag(name)} on the command line")
        elif config_path is not None and preset_label is not None:
            sources.append(f"{name} in {config_path} or the {preset_label} preset")
        elif config_path is not None:
            sources.append(f"{name} in {config_path}")
        elif preset_label is not None:
            sources.append(f"{name} in the {preset_label} preset")
    if sources:
        return f"Change {'; '.join(sources)}, then rerun the command."
    if config_path is not None:
        return f"Correct the settings in {config_path}, then rerun the command."
    return "Correct the options named above, then rerun the command."


def suggest_selectors(command: JobCommand) -> tuple[str, ...]:
    """Return every built-in suggestion code that ``command`` can run.

    ``CHK001`` (optional external ``chktex``) stays opt-in via ``--select CHK001`` so
    ``--suggest`` never depends on external linters. Every returned code has
    ``suggestion=True``, so ``--suggest`` never changes exit status.
    """
    return tuple(
        sorted(
            rule.code
            for rule in RULES
            if rule.suggestion and rule.code != "CHK001" and command_runs_rule(command, rule.code)
        )
    )


def load_command_settings(options: CommandOptions, report: Report) -> Settings:
    """Return only the settings for callers that do not need the selected path.

    Args:
        options: The options of the command.
        report: The report that records where the settings came from.

    Returns:
        The settings of the job.

    Raises:
        RequestError: A setting or a check selector is invalid.
    """
    return resolve_command_settings(options, report).settings


def resolve_command_settings(options: CommandOptions, report: Report) -> ResolvedSettings:
    """Apply command-line selectors to the authorized settings and retain their origin.

    Record the source even when the file is invalid. The job gets the original path
    directly, independent of how the report presents it.

    Args:
        options: The options of the command.
        report: The report that records where the settings came from.

    Returns:
        The settings of the job and their source.

    Raises:
        RequestError: A setting or a check selector is invalid.
    """
    preset_arg = options.preset or None

    def record_source(path: Path | None) -> None:
        """Record the chosen or unreadable file and preset for diagnostics."""
        record_settings_source(
            report.execution,
            config_path=str(path) if path is not None else None,
            preset=_preset_label(preset_arg),
        )

    try:
        selection = select_config(options.source, options.config, isolated=options.isolated)
    except ConfigDiscoveryError as error:
        record_source(error.path)
        raise
    record_source(selection.path)
    overrides = options.setting_overrides()
    try:
        resolved = load_project_settings(
            selection, overrides, preset=preset_arg, online=options.online
        )
    except RequestError:
        raise
    except PreparationError as error:
        names = error.settings if isinstance(error, SettingsError) else ()
        raise RequestError(
            str(error), settings_suggestion(names, overrides, selection.path, preset_arg)
        ) from error
    settings = resolved.settings
    if options.select_checks or options.ignore_checks:
        try:
            checks = settings.checks.with_command_line(options.select_checks, options.ignore_checks)
        except PreparationError as error:
            raise RequestError(
                str(error),
                "Correct the selector and rerun the command; fledge rule CODE explains "
                "a single check.",
            ) from error
        settings = replace(settings, checks=checks)
    if options.suggest and (extra := suggest_selectors(options.command)):
        merged = tuple(dict.fromkeys((*settings.checks.select, *extra)))
        settings = replace(settings, checks=replace(settings.checks, select=merged))
    return replace(resolved, settings=settings)
