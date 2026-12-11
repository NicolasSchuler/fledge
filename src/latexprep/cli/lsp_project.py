"""The project a document belongs to in an editor, and one check of that project.

Owns what a language server decides before and around a job: which folder is the
project of an opened file (``project_root``), which options the editor may set
(``parse_server_options``), which main file a run uses when the settings name none
(``guessed_main``), and one source-only run whose every failure is a finding in its
report (``check_project``). The settings are those ``fledge inspect`` would use for the
project folder, and a run is always offline.

Does not own: the protocol and the scheduling of runs (``lsp_server``), or turning a
report into marks (``lsp_diagnostics``).
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path

from ..core.errors import PreparationError, RequestError
from ..core.file_safety import read_regular_file
from ..core.limits import MAX_SOURCE_BYTES
from ..core.path_safety import ROOT_SUFFIXES, contained_relative_name
from ..core.report import UNFINISHED_SCOPE, RedactedReport, Report, redact_report
from ..core.settings import Settings
from ..tex.tex_lexer import ParseLimitExceeded, scan_source_commands
from ..workflow import (
    DocumentBackends,
    InstallationCache,
    JobCommand,
    JobRequest,
    ResolvedSettings,
    run_job,
)
from ..workspace.config_discovery import ConfigDiscoveryError, resolve_config_path
from .command_options import record_job_failure
from .command_settings import CommandOptions, resolve_command_settings

# The options an editor may set; each exists on the command line only as a flag.
_PRESETS = "presets"
_SUGGEST = "suggest"
_OPTIONS_HINT = (
    f"In the editor's settings for Fledge, set only {_PRESETS} (a list of preset names) "
    f"and {_SUGGEST} (true or false)."
)
_FAILURE_HINT = "Correct the project or its settings file, then save the file again."


def _failure_hint(resolved: ResolvedSettings | None, root: Path) -> str:
    """Return the next step after a check that could not run.

    Without a settings file the checked folder is the one open in the editor, which
    may hold far more than the paper; the hint then says how to choose the folder.

    Args:
        resolved: The settings and their source, or ``None`` if resolution failed.
        root: The project folder that was checked.

    Returns:
        The next step to suggest.
    """
    if resolved is not None and resolved.config_path is None:
        return (
            f"No settings file applies, so the whole folder '{root.name}' was checked. "
            "If the paper is only a part of it, put a fledge.toml beside the paper "
            f"('fledge init' writes one). {_FAILURE_HINT}"
        )
    return _FAILURE_HINT


@dataclass(frozen=True, slots=True, kw_only=True)
class ServerOptions:
    """What an editor asks of every run, beyond the project's settings file.

    Attributes:
        presets: The example presets applied beneath the settings file, in order.
        suggest: Whether the optional suggestions run as well.
    """

    presets: tuple[str, ...] = ()
    suggest: bool = False


@dataclass(frozen=True, slots=True)
class ProjectCheck:
    """The result of one run on a project.

    Attributes:
        report: The redacted report; a run that could not start or finish says so in a
            finding.
        main: The main file the run guessed because the settings name none, else
            ``None``; the next run of the project may reuse it.
        documents: The source directory of each configured document, by its name.
    """

    report: RedactedReport
    main: str | None = None
    documents: Mapping[str, str] = field(default_factory=dict)


def parse_server_options(raw: object) -> ServerOptions:
    """Read the options an editor sent when it started the server.

    Args:
        raw: The options as the editor sent them, or ``None`` when it sent none.

    Returns:
        The options.

    Raises:
        RequestError: The options are not an object, name an unknown option, or hold a
            value of the wrong type.
    """
    if raw is None:
        return ServerOptions()
    if not isinstance(raw, Mapping):
        raise RequestError("The server options are not a table of options.", _OPTIONS_HINT)
    unknown = sorted(str(name) for name in raw if name not in {_PRESETS, _SUGGEST})
    if unknown:
        raise RequestError(f"Unknown server option(s): {', '.join(unknown)}", _OPTIONS_HINT)
    presets = raw.get(_PRESETS, ())
    if not isinstance(presets, (list, tuple)) or not all(isinstance(name, str) for name in presets):
        raise RequestError(f"The server option {_PRESETS} is not a list of names.", _OPTIONS_HINT)
    suggest = raw.get(_SUGGEST, False)
    if not isinstance(suggest, bool):
        raise RequestError(f"The server option {_SUGGEST} is not true or false.", _OPTIONS_HINT)
    return ServerOptions(presets=tuple(presets), suggest=suggest)


def _declares_document(path: Path, *, require_body: bool = False) -> bool:
    r"""Return whether a TeX file declares a standalone document class.

    ``subfiles`` chapters (``\documentclass[...]{subfiles}``) are excluded because they
    belong to a parent document. When ``require_body`` is set, ``\begin{document}`` is
    also required so split preamble files such as ``header.tex`` do not override the
    project's main file. A file that cannot be read or scanned declares none.
    """
    if path.suffix.lower() not in ROOT_SUFFIXES:
        return False
    try:
        raw = read_regular_file(path, MAX_SOURCE_BYTES)
        # Fast byte filter avoids decoding and lexing ordinary fragments and body files.
        if b"\\documentclass" not in raw:
            return False
        commands = scan_source_commands(raw.decode("utf-8-sig", "replace"))
    except (OSError, ParseLimitExceeded):
        return False
    has_class = False
    has_body = False
    for command in commands:
        if command.name == "documentclass":
            document_class = command.arguments[0].value.strip() if command.arguments else ""
            if document_class != "subfiles":
                has_class = True
        elif command.begins("document"):
            has_body = True
        if has_class and (has_body or not require_body):
            return True
    return False


def _spelled_parent(document: Path, resolved_target: Path) -> Path:
    """Return the parent of ``document`` resolving to ``resolved_target``, else the target."""
    for parent in document.parents:
        try:
            if parent.resolve() == resolved_target:
                return parent
        except OSError:
            continue
    return resolved_target


def _settings_folder(document: Path) -> Path | None:
    """Return the folder of the settings file that applies to a document, as it is spelled.

    The search resolves links, and an editor names a file as its user opened it. The
    folder returned is therefore the parent of ``document`` that resolves to the folder
    of the settings file, so that a file below it has the path the editor uses.

    Args:
        document: The file, as the editor spells its path.

    Returns:
        The folder containing the selected or unreadable settings file, or ``None``
        when no such file could be located.
    """
    try:
        found = resolve_config_path(document)
    except ConfigDiscoveryError as error:
        # A run from an ancestor would skip the file that stopped the search.
        found = error.path
    except (PreparationError, OSError):
        return None
    if found is None:
        return None
    return _spelled_parent(document, found.parent)


def _holding_folder(document: Path, folders: Sequence[Path]) -> Path | None:
    """Return the innermost folder of ``folders`` that holds ``document``, keeping its spelling.

    Matches lexically first; if none matches lexically (for example when one side went
    through a symlink such as ``/tmp`` vs ``/private/tmp``), resolves both sides and maps
    the deepest match back to the corresponding parent of ``document``.
    """
    holding = [folder for folder in folders if document.is_relative_to(folder)]
    if holding:
        return max(holding, key=lambda folder: len(folder.parts))
    if not folders:
        return None
    try:
        resolved_document = document.resolve()
    except OSError:
        return None
    resolved_holding: list[Path] = []
    for folder in folders:
        try:
            resolved_folder = folder.resolve()
        except OSError:
            continue
        if resolved_document.is_relative_to(resolved_folder):
            resolved_holding.append(resolved_folder)
    if not resolved_holding:
        return None
    deepest = max(resolved_holding, key=lambda folder: len(folder.parts))
    return _spelled_parent(document, deepest)


def project_root(document: Path, folders: Sequence[Path]) -> Path | None:
    """Choose the project folder of a document an editor opened or saved.

    Args:
        document: The file, as the editor spells its path.
        folders: The folders open in the editor.

    Returns:
        The folder of the settings file that applies to the document; else the innermost
        open folder that holds it; else its own folder when the file is a document of its
        own; else ``None``, and the document is not checked.
    """
    settings_folder = _settings_folder(document)
    if settings_folder is not None:
        return settings_folder
    holding = _holding_folder(document, folders)
    if holding is not None:
        return holding
    return document.parent if _declares_document(document) else None


def _relative_in_project(root: Path, document: Path) -> str | None:
    """Return the POSIX path of ``document`` relative to ``root``, resolving links on fallback."""
    if document.is_relative_to(root):
        return document.relative_to(root).as_posix()
    try:
        return contained_relative_name(root, document)
    except OSError:
        return None


def guessed_main(
    settings: Settings, root: Path, document: Path, remembered: str | None
) -> str | None:
    """Choose the main file of a run whose settings name none.

    Args:
        settings: The settings of the project.
        root: The project folder.
        document: The file that was opened or saved.
        remembered: The main file an earlier run of the project guessed, if any.

    Returns:
        ``None`` when the settings name a main file or documents, which always win.
        Otherwise the document, if it is a complete document of its own; else the
        remembered main file, if it still exists; else ``None``, and the job chooses
        the only document of the project or reports that there are several.
    """
    if settings.main is not None or settings.workflow.documents:
        return None
    relative = _relative_in_project(root, document)
    if relative is not None and _declares_document(document, require_body=True):
        return relative
    if remembered is not None and (root / remembered).is_file():
        return remembered
    return None


def _prepare_settings(
    root: Path,
    document: Path,
    chosen: ServerOptions,
    remembered: str | None,
    report: Report,
) -> tuple[ResolvedSettings, str | None, dict[str, str]]:
    """Load project settings and choose a guessed main file on a worker thread."""
    command = CommandOptions(
        command=JobCommand.INSPECT,
        source=root,
        preset=chosen.presets or None,
        suggest=chosen.suggest,
        online=False,
    )
    resolved = resolve_command_settings(command, report)
    main = guessed_main(resolved.settings, root, document, remembered)
    if main is not None:
        resolved = replace(resolved, settings=replace(resolved.settings, main=main))
    documents = {item.name: item.source_directory for item in resolved.settings.workflow.documents}
    return resolved, main, documents


async def check_project(
    root: Path,
    document: Path,
    options: object,
    remembered: str | None = None,
    *,
    installation_cache: InstallationCache | None = None,
) -> ProjectCheck:
    """Run the source checks on a project and return their report.

    The settings are layered as the command line layers them for the project folder,
    with the editor's options in place of command-line flags, and online checks are off
    whatever the settings file says. Nothing but a cancellation is raised: a rejected
    option, an invalid settings file, a project that cannot be imported and a defect
    are findings of the report.

    Args:
        root: The project folder.
        document: The file that was opened or saved.
        options: The options the editor sent when it started the server, unparsed.
        remembered: The main file an earlier run of the project guessed, if any.
        installation_cache: Optional per-server cache of TeX installation lookups.

    Returns:
        The report with the main file the run guessed and the configured documents.
    """
    report = Report(JobCommand.INSPECT.value, scope=UNFINISHED_SCOPE)
    main: str | None = None
    documents: dict[str, str] = {}
    resolved: ResolvedSettings | None = None
    job_started = False
    public: RedactedReport | None = None
    try:
        chosen = parse_server_options(options)
        resolved, main, documents = await asyncio.to_thread(
            _prepare_settings, root, document, chosen, remembered, report
        )
        backends = (
            DocumentBackends(ask_installation=installation_cache)
            if installation_cache is not None
            else None
        )
        job_started = True
        request = JobRequest(
            JobCommand.INSPECT,
            root,
            resolved.settings,
            settings_file=resolved.config_path,
        )
        public = await run_job(request, None, report, backends=backends)
    except Exception as error:  # noqa: BLE001 - recorded as a job failure with its cause
        record_job_failure(report, error, _failure_hint(resolved, root), job_started=job_started)
    if public is None:
        public = await asyncio.to_thread(redact_report, report)
    return ProjectCheck(public, main, documents)
