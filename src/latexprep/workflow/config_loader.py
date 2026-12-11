"""Loading and layering validated settings from presets, files, TOML text and overrides.

Owns the precedence presets < settings file < command-line overrides, former setting-name
aliases, relative path resolution, and applying check selection to produce effective
settings. The ``Settings`` schema itself lives in ``settings``, and finding/reading the
settings file lives in ``config_discovery``.
"""

from __future__ import annotations

import re
import tomllib
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from ..core.errors import PreparationError, RequestError, SettingsError
from ..core.options.bibliography_transform_options import FieldEdit
from ..core.options.formatting_options import FormattingOptions
from ..core.options.manuscript_constraint_options import ManuscriptConstraintOptions
from ..core.options.option_config import (
    closest_names,
    read_option_groups,
    read_options,
    read_top_level_options,
    with_suggestions,
)
from ..core.options.pdf_inspection_options import PdfInspectionOptions
from ..core.settings import (
    FLATTENED_GROUPS,
    FORMATTING_KEYS,
    OPTION_GROUP_TABLES,
    OPTION_TYPES,
    RENAMED_SETTINGS,
    SETTING_NAMES,
    SHARED_TABLES,
    TOP_LEVEL_FIELDS,
    Settings,
)
from ..workspace.config_discovery import ConfigSelection, read_settings_file
from ..workspace.presets import preset_values
from .check_policy import unselected_policy_updates


def _build_field_edit(
    label: str, key: object, field_name: object, expected: object, replacement: object
) -> FieldEdit:
    """Construct a :class:`FieldEdit` and attach ``label`` to any validation error."""
    try:
        return FieldEdit(key, field_name, expected, replacement)  # type: ignore[arg-type]
    except SettingsError as error:
        raise SettingsError(
            f"Invalid {label}: {error}", ("bibliography_transform.field_edits",)
        ) from error


def _parse_field_edit_row(row: object, label: str) -> object:
    """Normalize one ``bibliography_transform.field_edits`` row from a table or 4-sequence."""
    if isinstance(row, (list, tuple)):
        if len(row) != 4:
            raise SettingsError(
                f"{label} needs key, field, expected and replacement",
                ("bibliography_transform.field_edits",),
            )
        return _build_field_edit(label, *row)
    if not isinstance(row, dict):
        return row
    allowed = {"key", "field", "expected", "expected_absent", "replacement", "remove"}
    if set(row) - allowed or not {"key", "field"} <= set(row):
        raise PreparationError(
            f"{label}: Bibliography field-edit tables require key, field "
            "and explicit before/after choices"
        )
    if ("expected" in row) == (row.get("expected_absent") is True):
        raise PreparationError(f"{label}: Field edit requires expected or expected_absent=true")
    if ("replacement" in row) == (row.get("remove") is True):
        raise PreparationError(f"{label}: Field edit requires replacement or remove=true")
    for name in ("expected_absent", "remove"):
        if name in row and row[name] is not True:
            raise PreparationError(f"{label}: Field edit {name} must be true when specified")
    return _build_field_edit(
        label, row["key"], row["field"], row.get("expected"), row.get("replacement")
    )


def _bibliography_edit_tables(value: object) -> object:
    """Turn the field-edit entries of ``bibliography_transform`` into ``FieldEdit`` records.

    TOML has no null: named edit tables express absent fields explicitly, and legacy
    four-element string lists remain supported for backwards compatibility.

    Args:
        value: The raw ``bibliography_transform`` table value.

    Returns:
        ``value`` with each table or 4-item list row of ``field_edits`` as a
        :class:`FieldEdit`; any other value is returned unchanged.

    Raises:
        PreparationError: A field-edit table lacks ``key`` or ``field``, has other keys,
            does not choose exactly one of ``expected`` and ``expected_absent = true`` or
            of ``replacement`` and ``remove = true``, or gives either flag a value other
            than true.
        SettingsError: A field-edit row has an invalid shape or field value.
    """
    if not isinstance(value, dict) or not isinstance(value.get("field_edits"), list):
        return value
    rows = [
        _parse_field_edit_row(row, f"bibliography_transform.field_edits[{index}]")
        for index, row in enumerate(value["field_edits"])
    ]
    return {**value, "field_edits": rows}


def effective_settings(settings: Settings) -> Settings:
    """Disable unselected configured policies without changing the user's Settings.

    Unchanged objects are returned by identity, including the default ALL policy.

    Args:
        settings: The user's validated settings.

    Returns:
        ``settings`` with unselected configured policies disabled, or ``settings`` itself
        when nothing changes.
    """
    updates = unselected_policy_updates(settings.top_level_values(), settings.checks)
    return settings.with_top_level_values(updates) if updates else settings


def _unknown_settings_error(
    unknown: list[str], known: frozenset[str], path: Path | None
) -> RequestError:
    """Build the error for unknown settings, suggesting the closest valid names.

    Args:
        unknown: The unknown names.
        known: The valid top-level settings.
        path: The settings file, which the message names, or ``None``.

    Returns:
        The error; its next step lists every valid setting when a name has no suggestion.
    """
    guesses = closest_names(unknown, known)
    where = f" in {path}" if path is not None else ""
    message = f"Unknown setting(s){where}: " + with_suggestions(unknown, guesses)
    fix = f"Rename or remove {'it' if len(unknown) == 1 else 'them'}{where}."
    if len(guesses) < len(unknown):
        fix += f" Valid top-level settings: {', '.join(sorted(known))}."
    return RequestError(message, fix)


def _layer_preset(preset: dict[str, object], selected: dict[str, object]) -> dict[str, object]:
    """Let the settings file override the preset; a table overrides it key by key."""
    merged = dict(preset)
    for key, value in selected.items():
        base = merged.get(key)
        if isinstance(base, dict) and isinstance(value, dict):
            value = {**base, **value}
        merged[key] = value
    return merged


def _current_names(values: Mapping[str, object]) -> dict[str, Any]:
    """Accept each former setting name as an alias of its replacement, but not both.

    Args:
        values: Raw setting values keyed by current or former setting names.

    Returns:
        The values under their current names.

    Raises:
        SettingsError: A setting is given under both names.
    """
    result: dict[str, Any] = {}
    for name, value in values.items():
        current = RENAMED_SETTINGS.get(name, name)
        if current in result:
            former = next(old for old, new in RENAMED_SETTINGS.items() if new == current)
            raise SettingsError(f"Set {current} only; {former} is its former name", (current,))
        result[current] = value
    return result


def _as_written(error: SettingsError, written: Mapping[str, str]) -> SettingsError:
    """Rename each renamed setting in ``error`` as the settings file spells it.

    Validation works with current names, so without this a file with ``[pdf_artwork]``
    would be told about ``rendered_pdf_artwork``, a key it never wrote.

    Args:
        error: The error of validation.
        written: The former name the file uses, by current setting name.

    Returns:
        The error with the former names, or ``error`` itself when nothing was renamed.
    """
    if not written:
        return error
    names = re.compile(r"(?<![\w.])(" + "|".join(map(re.escape, written)) + r")(?!\w)")
    return SettingsError(
        names.sub(lambda match: written[match.group()], str(error)),
        tuple(written.get(name, name) for name in error.settings),
    )


def _line_format(values: dict[str, Any], table: object) -> dict[str, Any]:
    """Take the top-level wrap_length and tab_size, which belong to the formatting options.

    Args:
        values: The top-level values; the two settings are removed from them.
        table: The ``formatting_options`` table as written.

    Returns:
        The two settings that were given.

    Raises:
        SettingsError: ``table`` sets either of them.
    """
    if isinstance(table, dict) and (nested := sorted(set(FORMATTING_KEYS) & set(table))):
        raise SettingsError(
            f"Set {', '.join(nested)} at the top level, not in formatting_options",
            (*nested, "formatting_options"),
        )
    return {name: values.pop(name) for name in FORMATTING_KEYS if name in values}


def _read_option_tables(remaining: dict[str, Any], line_format: dict[str, Any]) -> dict[str, Any]:
    """Read option-group tables from ``remaining`` and merge validated ``line_format``."""
    # Validate top-level wrap_length/tab_size first so errors keep their top-level names.
    validated_line = read_top_level_options(FormattingOptions, line_format) if line_format else None
    tables: dict[str, Any] = {}
    for name, kind in OPTION_GROUP_TABLES.items():
        if name not in remaining:
            continue
        value = remaining.pop(name)
        if name == "bibliography_transform":
            value = _bibliography_edit_tables(value)
        elif name == "formatting_options" and line_format and isinstance(value, dict):
            value = {**value, **line_format}
        sharing = [group for group, table in SHARED_TABLES.items() if table == name]
        if sharing:
            kinds = [kind, *(OPTION_TYPES[group] for group in sharing)]
            tables.update(
                zip([name, *sharing], read_option_groups(kinds, value, name), strict=True)
            )
        else:
            tables[name] = read_options(kind, value, name)
    if line_format:
        explicit = tuple(sorted(line_format))
        base = tables.get("formatting_options", validated_line)
        assert base is not None
        tables["formatting_options"] = replace(base, _explicit_line_fields=explicit)
    return tables


def _build_settings(values: Mapping[str, Any], path: Path | None) -> Settings:
    """Construct Settings from TOML-layout values that use only current names.

    Args:
        values: The values; left unchanged, because the keys are consumed from a copy.
        path: The settings file, from whose directory relative file references are
            resolved, or ``None``.

    Returns:
        The validated settings.

    Raises:
        SettingsError: A value is invalid.
    """
    remaining = dict(values)
    line_format = _line_format(remaining, remaining.get("formatting_options"))
    tables = _read_option_tables(remaining, line_format)
    grouped: dict[str, dict[str, Any]] = {group: {} for group in FLATTENED_GROUPS}
    for name in [name for name in remaining if TOP_LEVEL_FIELDS.get(name) in grouped]:
        grouped[TOP_LEVEL_FIELDS[name]][name] = remaining.pop(name)
    if isinstance(metadata := remaining.get("match_source_pdf_metadata"), list):
        remaining["match_source_pdf_metadata"] = tuple(metadata)
    settings = Settings(
        **remaining,
        **tables,
        manuscript=read_top_level_options(ManuscriptConstraintOptions, grouped["manuscript"]),
        pdf=read_top_level_options(PdfInspectionOptions, grouped["pdf"]),
    )
    return settings if path is None else _resolve_relative_paths(settings, path.parent)


def _resolve_relative_paths(settings: Settings, directory: Path) -> Settings:
    """Resolve file references in a settings file from that file's directory."""

    def resolved(name: str) -> str:
        """Resolve ``name``, after expanding a leading ``~``, against ``directory``."""
        return str((directory / Path(name).expanduser()).resolve())

    workflow, submission, prose, pdf_checks = (
        settings.workflow,
        settings.submission_checks,
        settings.prose_checks,
        settings.pdf_checks,
    )
    return replace(
        settings,
        workflow=replace(
            workflow,
            documents=tuple(
                replace(document, reference_pdf=resolved(document.reference_pdf))
                if document.reference_pdf is not None
                else document
                for document in workflow.documents
            ),
        ),
        submission_checks=replace(
            submission,
            template_references=tuple(
                (project, resolved(reference))
                for project, reference in submission.template_references
            ),
        ),
        prose_checks=replace(
            prose,
            vale_styles_path=(
                resolved(prose.vale_styles_path) if prose.vale_styles_path is not None else None
            ),
            hunspell_dictionary_paths=tuple(
                resolved(path) for path in prose.hunspell_dictionary_paths
            ),
        ),
        pdf_checks=replace(
            pdf_checks,
            verapdf_profile_file=(
                resolved(pdf_checks.verapdf_profile_file)
                if pdf_checks.verapdf_profile_file is not None
                else None
            ),
            ink_coverage_icc_profile=(
                resolved(pdf_checks.ink_coverage_icc_profile)
                if pdf_checks.ink_coverage_icc_profile is not None
                else None
            ),
        ),
    )


def _preset_names(preset: str | Sequence[str] | None) -> tuple[str, ...]:
    """Normalize one preset name, a sequence of names, or ``None`` into a tuple."""
    if preset is None:
        return ()
    if isinstance(preset, str):
        return (preset,)
    return tuple(preset)


def _settings_from_values(
    values: Mapping[str, object],
    overrides: Mapping[str, object],
    *,
    path: Path | None,
    preset: str | Sequence[str] | None,
) -> Settings:
    """Validate settings from the values of a file, preset(s) and overrides.

    Multiple presets are layered left to right, the file values override the presets, and
    the overrides that are not ``None`` override both. Former setting names are accepted,
    and an error names each setting as the file spells it.

    Args:
        values: The raw values of the settings file.
        overrides: Values from the command line or the API; ``None`` means not given.
        path: The settings file, or ``None``.
        preset: One preset name, a sequence of preset names applied left to right, or
            ``None``.

    Returns:
        The validated settings.

    Raises:
        RequestError: A setting is unknown.
        SettingsError: A value is invalid or a setting is given under two names.
    """
    selected = _current_names(values)
    presets = _preset_names(preset)
    if presets:
        combined: dict[str, object] = {}
        for name in presets:
            combined = _layer_preset(combined, _current_names(preset_values(name)))
        selected = _layer_preset(combined, selected)
    # An override of None means "not given", so it cannot conflict with its alias.
    requested = _current_names(
        {key: value for key, value in overrides.items() if value is not None}
    )
    named = {RENAMED_SETTINGS.get(key, key) for key in overrides}
    unknown = (set(selected) | named) - SETTING_NAMES
    if unknown:
        raise _unknown_settings_error(sorted(unknown), SETTING_NAMES, path)
    selected.update(requested)
    try:
        return _build_settings(selected, path)
    except SettingsError as error:
        # A setting the command line or the API supplied is named as it was given.
        written = {
            RENAMED_SETTINGS[name]: name
            for name in values
            if name in RENAMED_SETTINGS and RENAMED_SETTINGS[name] not in requested
        }
        raise _as_written(error, written) from error


def load_settings(
    path: Path | None,
    overrides: Mapping[str, object],
    *,
    preset: str | Sequence[str] | None = None,
) -> Settings:
    """Layer optional preset(s), then one selected file, then non-``None`` CLI/API overrides.

    Args:
        path: The selected settings file, or ``None``.
        overrides: Values from the command line or the API; ``None`` means not given.
        preset: One preset name, a sequence of preset names applied left to right, or
            ``None``.

    Returns:
        The validated settings.

    Raises:
        RequestError: The file does not exist, or a setting is unknown.
        SettingsError: A value is invalid.
        PreparationError: The file cannot be read or is not valid TOML.
    """
    values = read_settings_file(path) if path is not None else {}
    return _settings_from_values(values, overrides, path=path, preset=preset)


@dataclass(frozen=True, slots=True)
class ResolvedSettings:
    """Validated settings and the file used to derive them.

    Attributes:
        settings: The settings authorized for the job.
        config_path: The chosen file, or ``None`` if no file applies.
    """

    settings: Settings
    config_path: Path | None


def load_project_settings(
    selection: ConfigSelection,
    overrides: Mapping[str, object],
    *,
    preset: str | Sequence[str] | None = None,
    online: bool | None = None,
) -> ResolvedSettings:
    """Validate and authorize a single snapshot of the selected project settings.

    Only the project's own choices require the discovery guard. The effective online
    flag also matters because a user can enable a service configured by the project.

    Args:
        selection: The settings file and how it was selected.
        overrides: Top-level values supplied by the caller.
        preset: Optional preset names to apply before the file.
        online: The caller's online or offline choice, if any.

    Returns:
        The authorized settings and their source.

    Raises:
        PreparationError: The settings cannot be read or validated.
        RequestError: The file requires explicit trust.
    """
    raw = selection.read()
    settings = _settings_from_values(raw, overrides, path=selection.path, preset=preset)
    if online is not None:
        settings = replace(settings, online_checks=replace(settings.online_checks, online=online))
    if selection.autodiscovered and selection.path is not None:
        _check_autodiscovered_values(
            selection.path, raw, effective_online=settings.online_checks.online
        )
    return ResolvedSettings(settings, selection.path)


def _outside_config_root(raw_path: object, config_root: Path) -> bool:
    """Return whether a raw configured path resolves outside ``config_root``."""
    if not isinstance(raw_path, str):
        return False
    return not (config_root / Path(raw_path).expanduser()).resolve().is_relative_to(config_root)


def _refuse_outside_root(
    config_path: Path,
    config_root: Path,
    setting: str,
    paths: Iterable[object],
) -> None:
    """Reject any configured host path in ``paths`` that escapes ``config_root``."""
    if any(_outside_config_root(item, config_root) for item in paths):
        raise RequestError(
            f"Auto-discovered settings file {config_path.name!r} cannot point "
            f"{setting} outside the project directory.",
            f"Pass --config {config_path} explicitly to trust external paths, or "
            f"keep {setting} inside the project folder.",
        )


def _check_autodiscovered_paths(config_path: Path, raw: Mapping[str, object]) -> None:
    """Refuse host filesystem path escapes in an auto-discovered project settings file."""
    config_root = config_path.parent.resolve()
    pdf_raw = raw.get("pdf_checks")
    pdf_table: Mapping[str, object] = pdf_raw if isinstance(pdf_raw, dict) else {}
    prose_raw = raw.get("prose_checks")
    prose_table: Mapping[str, object] = prose_raw if isinstance(prose_raw, dict) else {}
    workflow_raw = raw.get("workflow")
    workflow_table: Mapping[str, object] = workflow_raw if isinstance(workflow_raw, dict) else {}
    sub_raw = raw.get("submission_checks")
    sub_table: Mapping[str, object] = sub_raw if isinstance(sub_raw, dict) else {}

    _refuse_outside_root(
        config_path,
        config_root,
        "pdf_checks.ink_coverage_icc_profile",
        (pdf_table.get("ink_coverage_icc_profile"),),
    )
    _refuse_outside_root(
        config_path,
        config_root,
        "prose_checks.vale_styles_path",
        (prose_table.get("vale_styles_path"),),
    )
    hunspell_paths = prose_table.get("hunspell_dictionary_paths")
    if isinstance(hunspell_paths, (list, tuple)):
        _refuse_outside_root(
            config_path, config_root, "prose_checks.hunspell_dictionary_paths", hunspell_paths
        )
    documents = workflow_table.get("documents")
    if isinstance(documents, (list, tuple)):
        _refuse_outside_root(
            config_path,
            config_root,
            "workflow.documents.reference_pdf",
            (doc.get("reference_pdf") for doc in documents if isinstance(doc, dict)),
        )
    templates = sub_table.get("template_references")
    if isinstance(templates, (list, tuple)):
        _refuse_outside_root(
            config_path,
            config_root,
            "submission_checks.template_references",
            (pair[1] for pair in templates if isinstance(pair, (list, tuple)) and len(pair) == 2),
        )


def check_autodiscovered_config_safety(
    config_path: Path,
    *,
    effective_online: bool,
) -> None:
    """Refuse privilege- or boundary-expanding settings in an auto-discovered config file.

    This standalone check reads the current file. Use :func:`load_project_settings` to
    validate and authorize the settings used for a job together.

    Args:
        config_path: Auto-discovered project settings file (not passed via ``--config``).
        effective_online: Whether online checks are active for this command run.

    Raises:
        RequestError: The auto-discovered file requests prose upload, custom LanguageTool
            endpoints, executable veraPDF XML profiles, or out-of-project host paths.
    """
    _check_autodiscovered_values(
        config_path, read_settings_file(config_path), effective_online=effective_online
    )


def _check_autodiscovered_values(
    config_path: Path, raw: Mapping[str, object], *, effective_online: bool
) -> None:
    """Check only the project's own values before permitting a job to use them.

    Args:
        config_path: The discovered file.
        raw: The table used to build the settings, before presets and overrides.
        effective_online: Whether online checks are active for this command.

    Raises:
        RequestError: The project requests privileges requiring explicit trust.
    """
    online_raw = raw.get("online_checks")
    online_table: Mapping[str, object] = online_raw if isinstance(online_raw, dict) else {}
    pdf_raw = raw.get("pdf_checks")
    pdf_table: Mapping[str, object] = pdf_raw if isinstance(pdf_raw, dict) else {}

    raw_online_lt = bool(online_table.get("online_languagetool"))
    raw_online = bool(online_table.get("online"))
    if online_table.get("languagetool_server_url") is not None or (
        raw_online_lt and (effective_online or raw_online)
    ):
        raise RequestError(
            f"Auto-discovered settings file {config_path.name!r} cannot enable "
            "online_languagetool or set languagetool_server_url, because that authorizes "
            "sending manuscript prose to an external or configured endpoint.",
            f"Pass --config {config_path} explicitly to trust this configuration file, or "
            "remove online_languagetool and languagetool_server_url from the project config.",
        )
    if pdf_table.get("verapdf_profile_file") is not None:
        raise RequestError(
            f"Auto-discovered settings file {config_path.name!r} cannot set "
            "pdf_checks.verapdf_profile_file, because custom veraPDF XML profiles evaluate "
            "executable rule expressions inside the veraPDF JVM.",
            f"Pass --config {config_path} explicitly to trust a custom veraPDF profile, or "
            "use a built-in pdf_checks.verapdf_profile flavour.",
        )
    _check_autodiscovered_paths(config_path, raw)


def parse_settings_text(text: str, path: Path) -> Settings:
    """Validate settings text as ``load_settings`` would read it from the file ``path``.

    Args:
        text: The TOML text.
        path: The settings file the text stands for; relative file references are
            resolved from its directory.

    Returns:
        The validated settings.

    Raises:
        PreparationError: The text is not valid TOML.
        RequestError: A setting is unknown.
        SettingsError: A value is invalid.
    """
    try:
        values = tomllib.loads(text)
    except tomllib.TOMLDecodeError as error:
        raise PreparationError(f"Cannot read settings {path}: {error}") from error
    return _settings_from_values(values, {}, path=path, preset=None)
