"""Typed records of the ``Report.execution`` entries that jobs write and renderers show.

``Report.execution`` is a free-form record that jobs fill in and that JSON carries as it
is. The few entries a renderer shows have one definition here: the typed records, the
``record_*`` functions that a job writes them with, and the readers that give them back,
so a renderer never re-checks dictionary shapes. A malformed or missing entry reads as
absent rather than failing the report. Entries that no renderer reads, such as resource
statistics, are not described here.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

# The ``area`` of the entry that counts every opt-in check not named individually.
OTHER_OPT_IN_AREA = "other_opt_in_checks"

# The keys of the entries in ``Report.execution``, shared by the writers and the readers.
CONFIG_PATH_KEY = "config_path"
PRESET_KEY = "preset"
PROJECT_KEY = "project"
EFFECTIVE_SETTINGS_KEY = "effective_settings"
CHECK_SELECTION_KEY = "check_selection"
NOT_CHECKED_KEY = "not_checked"
PDF_PREVIEWS_KEY = "pdf_previews"
SILENCED_SUGGESTIONS_KEY = "silenced_suggestions"
DIAGNOSTIC_EXPORT_KEY = "diagnostic_export"
BIBLIOGRAPHY_EXERCISED_KEY = "bibliography_exercised"


@dataclass(frozen=True, slots=True)
class CheckSelectionRecord:
    """The check selectors a run used: ``select``, ``ignore`` and ``advisory``.

    Attributes:
        select: The ``--select`` selectors.
        ignore: The ``--ignore`` selectors.
        always_enforced: The codes of the guards that selection cannot switch off.
        advisory: The selectors of the checks reported as warnings (``checks.advisory``).
    """

    select: tuple[str, ...]
    ignore: tuple[str, ...]
    always_enforced: tuple[str, ...] = ()
    advisory: tuple[str, ...] = ()

    def to_report(self) -> dict[str, object]:
        """Return the entry as ``Report.execution`` carries it."""
        return {
            "select": list(self.select),
            "ignore": list(self.ignore),
            "advisory": list(self.advisory),
            "always_enforced_when_applicable": list(self.always_enforced),
        }


@dataclass(frozen=True, slots=True)
class NotCheckedArea:
    """Opt-in checks a run did not perform because its settings left them off.

    Attributes:
        area: The name of the area; ``OTHER_OPT_IN_AREA`` stands for all remaining opt-in
            checks.
        label: The name of the area that reports show.
        codes: The check codes.
        settings: The setting names that would activate the checks.
    """

    area: str
    label: str
    codes: tuple[str, ...]
    settings: tuple[str, ...]

    def to_report(self) -> dict[str, object]:
        """Return the entry as ``Report.execution`` carries it."""
        return {
            "area": self.area,
            "label": self.label,
            "codes": list(self.codes),
            "settings": list(self.settings),
        }


@dataclass(frozen=True, slots=True)
class DoctorExecutionRecord:
    """Setup diagnostic metadata recorded in ``Report.execution`` by ``doctor``.

    Attributes:
        engines: The TeX engines diagnosed.
        manuscript_compiled: Whether any user manuscript was compiled (always ``False``).
        bibliography_backend: The configured bibliography backend setting.
        bibliography_exercised: Whether a bibliography fixture build succeeded.
        optional_adapters: Scope note explaining how optional adapters are checked.
        sandbox_backend: Name of the host sandbox backend, or ``"unavailable"``.
    """

    engines: tuple[str, ...]
    manuscript_compiled: bool
    bibliography_backend: str
    bibliography_exercised: bool
    optional_adapters: str
    sandbox_backend: str

    def to_report(self) -> dict[str, object]:
        """Return the metadata as ``Report.execution`` carries it."""
        return {
            "engines": list(self.engines),
            "manuscript_compiled": self.manuscript_compiled,
            "bibliography_backend": self.bibliography_backend,
            BIBLIOGRAPHY_EXERCISED_KEY: self.bibliography_exercised,
            "optional_adapters": self.optional_adapters,
            "sandbox_backend": self.sandbox_backend,
        }


@dataclass(frozen=True, slots=True)
class DiagnosticExportRecord:
    """Origin metadata added to ``Report.execution`` by diagnostic bundle exports.

    Attributes:
        source_outcome: The outcome of the source report before wrapping it as blocked.
        source_scope: The scope of the source report before wrapping.
    """

    source_outcome: str
    source_scope: str

    def to_report(self) -> dict[str, object]:
        """Return the entry as ``Report.execution`` carries it."""
        return {
            "source_outcome": self.source_outcome,
            "source_scope": self.source_scope,
        }


@dataclass(frozen=True, slots=True)
class ExecutionRecords:
    """The execution entries a renderer shows, read from ``Report.execution``.

    Attributes:
        config_path: The settings file the run used, or ``None``.
        preset: The preset the run used, or ``None``.
        check_selection: The check selectors the run used, or ``None`` when not recorded.
        not_checked: The opt-in areas the run left unchecked.
        silenced_suggestions: How many suggestions a ``% fledge: ignore`` comment silenced.
        project: The project path recorded for a setup diagnostic run, or ``None``.
        settings_source_recorded: Whether ``config_path`` was explicitly recorded in
            ``Report.execution``, distinguishing recorded defaults from an absent header.
    """

    config_path: str | None = None
    preset: str | None = None
    check_selection: CheckSelectionRecord | None = None
    not_checked: tuple[NotCheckedArea, ...] = ()
    silenced_suggestions: int = 0
    project: str | None = None
    settings_source_recorded: bool = False


def record_settings_source(
    execution: dict[str, object], *, config_path: str | None, preset: str | None
) -> None:
    """Record which settings file and preset a run used; ``None`` means it used none.

    Args:
        execution: The ``Report.execution`` mapping to update in place.
        config_path: The discovered or explicit configuration file path, or ``None``.
        preset: The applied preset name, or ``None``.
    """
    execution[CONFIG_PATH_KEY] = config_path
    execution[PRESET_KEY] = preset


def record_effective_settings(
    execution: dict[str, object], effective_settings: Mapping[str, object]
) -> None:
    """Record effective settings when they differ from the requested settings."""
    execution[EFFECTIVE_SETTINGS_KEY] = dict(effective_settings)


def record_execution_statistics(
    execution: dict[str, object], statistics: Mapping[str, object]
) -> None:
    """Merge runtime and resource statistics into ``Report.execution``."""
    execution.update(statistics)


def record_doctor_metadata(execution: dict[str, object], metadata: DoctorExecutionRecord) -> None:
    """Record setup-diagnostic metadata in ``Report.execution``."""
    execution.update(metadata.to_report())


def record_bibliography_exercised(execution: dict[str, object], *, exercised: bool) -> None:
    """Record whether setup diagnostics exercised a bibliography backend."""
    execution[BIBLIOGRAPHY_EXERCISED_KEY] = exercised


def with_diagnostic_export(
    execution: Mapping[str, object], export: DiagnosticExportRecord
) -> dict[str, object]:
    """Return a copy of ``execution`` with the diagnostic export envelope metadata added."""
    return {**execution, DIAGNOSTIC_EXPORT_KEY: export.to_report()}


def record_check_selection(execution: dict[str, object], selection: CheckSelectionRecord) -> None:
    """Record the check selectors a run used."""
    execution[CHECK_SELECTION_KEY] = selection.to_report()


def record_not_checked(execution: dict[str, object], areas: Sequence[NotCheckedArea]) -> None:
    """Record the opt-in areas a run left unchecked, which may be none."""
    execution[NOT_CHECKED_KEY] = [area.to_report() for area in areas]


def record_silenced_suggestions(
    execution: dict[str, object], silenced: Sequence[Mapping[str, object]]
) -> None:
    """Add suggestions that comments in the sources silenced to the run's record of them."""
    records = execution.setdefault(SILENCED_SUGGESTIONS_KEY, [])
    if isinstance(records, list):
        records.extend(dict(item) for item in silenced)


def merge_document_execution(
    execution: dict[str, object], child_execution: Mapping[str, object], *, document: str
) -> None:
    """Merge a child document's silenced suggestions into the combined report execution.

    Args:
        execution: The combined ``Report.execution`` mapping to update in place.
        child_execution: One document's ``Report.execution`` mapping.
        document: The child document identifier attached to each merged entry.
    """
    silenced = child_execution.get(SILENCED_SUGGESTIONS_KEY)
    if isinstance(silenced, list):
        record_silenced_suggestions(
            execution,
            [{**item, "document": document} for item in silenced if isinstance(item, Mapping)],
        )


def record_pdf_previews(execution: dict[str, object], summary: Mapping[str, object]) -> None:
    """Record the summary of the page-preview comparisons that ``pdf_previews`` collected."""
    execution[PDF_PREVIEWS_KEY] = dict(summary)


def read_pdf_previews_summary(execution: Mapping[str, object]) -> Mapping[str, object] | None:
    """Return the raw ``execution.pdf_previews`` summary mapping, or ``None`` if absent."""
    summary = execution.get(PDF_PREVIEWS_KEY)
    return summary if isinstance(summary, Mapping) else None


def _strings(value: object) -> tuple[str, ...] | None:
    """Return the items of a list as strings, or ``None`` when ``value`` is not a list."""
    if not isinstance(value, (list, tuple)):
        return None
    return tuple(map(str, value))


def read_check_selection(value: object) -> CheckSelectionRecord | None:
    """Read the selectors in an ``execution.check_selection`` entry, or ``None`` if it is malformed.

    A missing ``select`` reads as ``ALL`` and a missing ``ignore`` or ``advisory`` as none.
    """
    if not isinstance(value, Mapping):
        return None
    select = _strings(value.get("select", ["ALL"]))
    ignore = _strings(value.get("ignore", []))
    if select is None or ignore is None:
        return None
    always_enforced = _strings(value.get("always_enforced_when_applicable")) or ()
    advisory = _strings(value.get("advisory")) or ()
    return CheckSelectionRecord(select, ignore, always_enforced, advisory)


def read_not_checked(entries: object) -> tuple[NotCheckedArea, ...]:
    """Read the areas in an ``execution.not_checked`` entry; items without a label are skipped."""
    if not isinstance(entries, (list, tuple)):
        return ()
    areas = []
    for item in entries:
        if not isinstance(item, Mapping) or "label" not in item:
            continue
        areas.append(
            NotCheckedArea(
                area=str(item.get("area", "")),
                label=str(item["label"]),
                codes=_strings(item.get("codes")) or (),
                settings=_strings(item.get("settings")) or (),
            )
        )
    return tuple(areas)


def _text(value: object) -> str | None:
    """Return ``value`` when it is a non-empty string, otherwise ``None``."""
    return value if isinstance(value, str) and value else None


def read_execution_records(execution: Mapping[str, object]) -> ExecutionRecords:
    """Read the entries renderers show from ``Report.execution``."""
    return ExecutionRecords(
        config_path=_text(execution.get(CONFIG_PATH_KEY)),
        preset=_text(execution.get(PRESET_KEY)),
        check_selection=read_check_selection(execution.get(CHECK_SELECTION_KEY)),
        not_checked=read_not_checked(execution.get(NOT_CHECKED_KEY)),
        silenced_suggestions=len(silenced)
        if isinstance(silenced := execution.get(SILENCED_SUGGESTIONS_KEY), list)
        else 0,
        project=_text(execution.get(PROJECT_KEY)),
        settings_source_recorded=CONFIG_PATH_KEY in execution,
    )
