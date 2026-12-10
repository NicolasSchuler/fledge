"""Validated ``Settings`` schema, defaults and TOML table mapping.

Owns what the settings are called, their defaults, their cross-field validation and how
option groups map to TOML tables. Finding, reading and layering settings files, presets
and command-line overrides live in ``config_loader``.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field, fields, is_dataclass, replace
from typing import Any, ClassVar, get_type_hints

from .check_selection import CheckSelection
from .errors import SettingsError
from .limits import (
    DEFAULT_BUILD_MEMORY_MB,
    DEFAULT_MAX_FOLDER_LEVELS,
    DEFAULT_MAX_PROJECT_BYTES,
    DEFAULT_TOOL_TIMEOUT_SECONDS,
    MAX_PROJECT_ENTRIES,
    WORKSPACE_TOTAL_FILE_LIMITS,
)
from .options.author_record_options import AuthorRecordOptions
from .options.bbl_options import BblOptions
from .options.bibliography_options import BibliographyOptions
from .options.bibliography_transform_options import BibliographyTransformOptions
from .options.build_check_options import BuildCheckOptions
from .options.formatting_options import FormattingOptions
from .options.manuscript_check_options import ManuscriptCheckOptions
from .options.manuscript_constraint_options import ManuscriptConstraintOptions
from .options.metadata_privacy import MetadataPrivacyOptions
from .options.online_options import CONTACT_EMAIL_PLACEHOLDER, OnlineOptions
from .options.option_config import (
    POSITIVE_INTEGER,
    Bounds,
    require_text,
    require_unique_strings,
    validate_scalars,
)
from .options.pdf_artwork_options import PdfArtworkOptions
from .options.pdf_check_options import PdfCheckOptions
from .options.pdf_inspection_options import PdfInspectionOptions
from .options.prose_check_options import ProseCheckOptions
from .options.reporting_options import ReportingOptions
from .options.source_transform_options import SourceTransformOptions
from .options.structure_options import StructureOptions
from .options.submission_options import SubmissionOptions
from .options.workflow_options import PackageOptions, WorkflowOptions
from .setting_choices import BibliographyBackend, EngineSetting, Layout, MissingOptionalTools

# Memory reserved for the coordinating process beside every build reservation.
COORDINATOR_MEMORY_MB = 128
# Upper bound of jobs, build_jobs and render_jobs.
MAX_CONCURRENCY = 64
# The largest defaults of jobs and render_jobs, which otherwise follow the CPU count. A
# 60-page prepare took 32 s with 2 and 1 and 18 s with 4 and 4, for 12 MB more peak
# memory and a byte-identical ZIP; more workers than that add little to one paper.
# Every operation still reserves its memory from memory_mb, so on a machine with many
# CPUs and a small memory budget the extra workers wait instead of overcommitting.
MAX_DEFAULT_JOBS = 4
MAX_DEFAULT_RENDER_JOBS = 4
MIN_MEMORY_MB = 256
MIN_BUILD_MEMORY_MB = 128
# 9999-12-31T23:59:59Z, the last second with a four-digit year.
MAX_SOURCE_DATE_EPOCH = 253_402_300_799

# Former setting names, still accepted and normalized to their replacements.
RENAMED_SETTINGS: dict[str, str] = {
    "pdf_artwork": "rendered_pdf_artwork",
    "figure_artwork": "included_figure_artwork",
    "format": "apply_formatting",
}

# Source-document fields whose value a PDF property may be required to match.
_PDF_METADATA_SOURCES = ("title", "author")


def usable_cpu_count() -> int:
    """Count the CPUs this process may run on, at least one.

    The CPU affinity mask counts where the platform has one (Linux), so a container or a
    ``taskset`` limit lowers the count; elsewhere every CPU of the machine counts.

    Returns:
        The number of CPUs available to this process, at least 1.
    """
    process_count = getattr(os, "process_cpu_count", None)  # Python 3.13 and later
    if process_count is not None:
        return max(1, process_count() or 1)
    if hasattr(os, "sched_getaffinity"):
        return max(1, len(os.sched_getaffinity(0)))
    return max(1, os.cpu_count() or 1)


def default_jobs() -> int:
    """Return the default of ``jobs``: the CPU count, at most ``MAX_DEFAULT_JOBS``."""
    return min(MAX_DEFAULT_JOBS, usable_cpu_count())


def default_render_jobs() -> int:
    """Return the default of ``render_jobs``: half the CPUs, from 1 to ``MAX_DEFAULT_RENDER_JOBS``.

    Each page renderer is a separate process, so half the CPUs leaves room for the checks
    that run beside the renders.

    Returns:
        The default number of concurrent page renderers.
    """
    return min(MAX_DEFAULT_RENDER_JOBS, max(1, usable_cpu_count() // 2))


@dataclass(frozen=True, slots=True, kw_only=True)
class Settings:
    """Validated settings of one job.

    ``manuscript`` and ``pdf`` hold constraints that TOML and reports spell as
    top-level keys, as do ``formatting_options.wrap_length`` and ``tab_size``.
    ``author_records`` and ``bbl_checks`` are written inside the ``structure_checks`` and
    ``submission_checks`` tables (see ``SHARED_TABLES``), and reports record them there.
    Construction raises ``SettingsError`` when an option group is not a settings table, a
    value is invalid, or two settings conflict.

    Attributes:
        FIELD_BOUNDS: The bounds :func:`validate_scalars` applies to the numeric settings.
        checks: The check selection.
        structure_checks: The options of the structure checks.
        author_records: The options of the per-author field checks.
        metadata_privacy: The options of the image metadata privacy check.
        formatting_options: The formatting options.
        source_transforms: The options of the source transformations.
        bibliography_transform: The options of the bibliography transformation.
        rendered_pdf_artwork: The artwork policy for the rendered document.
        included_figure_artwork: The artwork policy for each included PDF figure.
        reporting: The review decisions and reporting options.
        workflow: The workflow options, including ``workflow.documents``.
        package: The options of the package contents.
        bibliography_checks: The options of the bibliography checks.
        build_checks: The options of the build checks.
        manuscript_checks: The options of the manuscript checks.
        prose_checks: The options of the local prose linters, readability checks and
            shared LanguageTool settings.
        online_checks: The options of the online checks.
        pdf_checks: The options of the configured PDF checks.
        submission_checks: The options of the submission checks.
        bbl_checks: The options of the ``.bbl`` checks.
        manuscript: The manuscript constraints.
        pdf: The PDF inspection constraints.
        match_source_pdf_metadata: The source-document fields (``title``, ``author``)
            that a PDF property must match.
        main: The main file, or ``None``.
        layout: The package layout.
        engine: The TeX engine, or ``auto`` to follow the main file's ``% !TEX program``
            comment and otherwise build with pdfLaTeX.
        bibliography_backend: The bibliography tool, or ``auto``.
        apply_formatting: Whether preparation applies the formatting (``--format``).
        normalize_doi: Whether preparation normalizes DOIs.
        cleanup: Whether preparation removes debris (``--no-cleanup`` turns it off).
        jobs: The shared CPU slots; by default the CPU count, at most
            ``MAX_DEFAULT_JOBS`` (see :func:`default_jobs`).
        build_jobs: How many builds may overlap.
        render_jobs: How many page-pair renderers may run at once; by default half the
            CPUs, from 1 to ``MAX_DEFAULT_RENDER_JOBS`` (see :func:`default_render_jobs`).
        memory_mb: The memory shared by all running tools, in MiB.
        build_memory_mb: The memory of one build command, in MiB.
        timeout_seconds: The time limit of one tool command, in seconds.
        job_timeout_seconds: The deadline of the whole job, in seconds.
        max_temporary_bytes: The temporary data the whole job may hold, in bytes.
        source_date_epoch: A fixed source date for the builds, in seconds since the
            epoch, or ``None``.
        max_files: How many files and folders together an import may hold.
        max_bytes: The fallback of the two byte limits below.
        max_import_bytes: The combined size of an import, or ``None`` for ``max_bytes``.
        max_generated_file_bytes: The size of any one file a tool writes or opens, or ``None``
            for ``max_bytes``.
        max_depth: How many folder levels an import may hold.
        max_pages: The page limit of the document, or ``None``.
        missing_optional_tools: How to treat checks whose optional external tool
            (such as ``qpdf``, ``mutool``, ``pdftohtml``, ``verapdf`` or ``gs``) is not
            installed: ``fail`` (exit 4), ``warn`` (downgrade errors to warnings) or
            ``skip`` (record as an informational skipped note).
    """

    FIELD_BOUNDS: ClassVar[dict[str, Bounds]] = {
        "jobs": Bounds(1, MAX_CONCURRENCY),
        "build_jobs": Bounds(1, MAX_CONCURRENCY),
        "render_jobs": Bounds(1, MAX_CONCURRENCY),
        "memory_mb": Bounds(MIN_MEMORY_MB),
        "build_memory_mb": Bounds(MIN_BUILD_MEMORY_MB),
        "timeout_seconds": POSITIVE_INTEGER,
        "job_timeout_seconds": POSITIVE_INTEGER,
        "max_temporary_bytes": POSITIVE_INTEGER,
        "source_date_epoch": Bounds(0, MAX_SOURCE_DATE_EPOCH),
        "max_files": POSITIVE_INTEGER,
        "max_bytes": POSITIVE_INTEGER,
        "max_import_bytes": POSITIVE_INTEGER,
        "max_generated_file_bytes": POSITIVE_INTEGER,
        "max_depth": POSITIVE_INTEGER,
        "max_pages": POSITIVE_INTEGER,
    }

    checks: CheckSelection = field(default_factory=CheckSelection)
    structure_checks: StructureOptions = field(default_factory=StructureOptions)
    author_records: AuthorRecordOptions = field(default_factory=AuthorRecordOptions)
    metadata_privacy: MetadataPrivacyOptions = field(default_factory=MetadataPrivacyOptions)
    formatting_options: FormattingOptions = field(default_factory=FormattingOptions)
    source_transforms: SourceTransformOptions = field(default_factory=SourceTransformOptions)
    bibliography_transform: BibliographyTransformOptions = field(
        default_factory=BibliographyTransformOptions
    )
    rendered_pdf_artwork: PdfArtworkOptions = field(default_factory=PdfArtworkOptions)
    included_figure_artwork: PdfArtworkOptions = field(default_factory=PdfArtworkOptions)
    reporting: ReportingOptions = field(default_factory=ReportingOptions)
    workflow: WorkflowOptions = field(default_factory=WorkflowOptions)
    package: PackageOptions = field(default_factory=PackageOptions)
    bibliography_checks: BibliographyOptions = field(default_factory=BibliographyOptions)
    build_checks: BuildCheckOptions = field(default_factory=BuildCheckOptions)
    manuscript_checks: ManuscriptCheckOptions = field(default_factory=ManuscriptCheckOptions)
    prose_checks: ProseCheckOptions = field(default_factory=ProseCheckOptions)
    online_checks: OnlineOptions = field(default_factory=OnlineOptions)
    pdf_checks: PdfCheckOptions = field(default_factory=PdfCheckOptions)
    submission_checks: SubmissionOptions = field(default_factory=SubmissionOptions)
    bbl_checks: BblOptions = field(default_factory=BblOptions)
    manuscript: ManuscriptConstraintOptions = field(default_factory=ManuscriptConstraintOptions)
    pdf: PdfInspectionOptions = field(default_factory=PdfInspectionOptions)
    match_source_pdf_metadata: tuple[str, ...] = ()
    main: str | None = None
    layout: Layout = "preserve"
    engine: EngineSetting = "auto"
    bibliography_backend: BibliographyBackend = "auto"
    apply_formatting: bool = False
    normalize_doi: bool = False
    cleanup: bool = True
    jobs: int = field(default_factory=default_jobs)
    build_jobs: int = 1
    render_jobs: int = field(default_factory=default_render_jobs)
    memory_mb: int = 2048
    build_memory_mb: int = DEFAULT_BUILD_MEMORY_MB
    timeout_seconds: int = DEFAULT_TOOL_TIMEOUT_SECONDS
    job_timeout_seconds: int = 600
    max_temporary_bytes: int = 2_147_483_648
    source_date_epoch: int | None = None
    max_files: int = MAX_PROJECT_ENTRIES
    # ``max_bytes`` is the default of both byte limits below; read them through
    # ``import_byte_limit`` and ``generated_file_byte_limit``, which apply that fallback.
    max_bytes: int = DEFAULT_MAX_PROJECT_BYTES
    max_import_bytes: int | None = None
    max_generated_file_bytes: int | None = None
    max_depth: int = DEFAULT_MAX_FOLDER_LEVELS
    max_pages: int | None = None
    missing_optional_tools: MissingOptionalTools = "fail"

    def __post_init__(self) -> None:
        for name, kind in OPTION_TYPES.items():
            if not isinstance(getattr(self, name), kind):
                raise SettingsError(f"{name} must be a settings table", (name,))
        validate_scalars(self)
        require_unique_strings(
            "match_source_pdf_metadata",
            self.match_source_pdf_metadata,
            choices=_PDF_METADATA_SOURCES,
        )
        require_text("main", self.main, expected="a nonempty relative filename", allow_none=True)
        self._validate_combinations()

    def _validate_combinations(self) -> None:
        """Reject settings that contradict each other.

        Raises:
            SettingsError: Two settings conflict, or a byte or memory limit leaves too
                little room for another; ``settings`` names those at fault.
        """
        if self.workflow.documents and self.main is not None:
            raise SettingsError(
                "Choose workflow.documents or one main, not both", ("workflow", "main")
            )
        if self.source_transforms.filename_overrides and self.layout != "flat":
            raise SettingsError(
                "filename_overrides requires layout='flat'", ("source_transforms", "layout")
            )
        if {name.title() for name in self.match_source_pdf_metadata} & {
            name for name, _ in self.pdf_checks.expected_metadata
        }:
            raise SettingsError(
                "Choose source matching or an explicit expected PDF value for each metadata field",
                ("match_source_pdf_metadata", "pdf_checks"),
            )
        if self.import_byte_limit > WORKSPACE_TOTAL_FILE_LIMITS * self.generated_file_byte_limit:
            raise SettingsError(
                f"max_import_bytes ({self.import_byte_limit}) must not exceed "
                f"{WORKSPACE_TOTAL_FILE_LIMITS} times max_generated_file_bytes "
                f"({self.generated_file_byte_limit}): a tool workspace holds at most that much "
                "in total, and the copy of the sources counts toward it. Lower "
                "max_import_bytes or raise max_generated_file_bytes (each is max_bytes unless "
                "set)",
                ("max_import_bytes", "max_generated_file_bytes"),
            )
        if self.build_memory_mb + COORDINATOR_MEMORY_MB > self.memory_mb:
            raise SettingsError(
                f"memory_mb must allow build_memory_mb plus {COORDINATOR_MEMORY_MB} MiB "
                "for the coordinator",
                ("memory_mb", "build_memory_mb"),
            )
        if (
            "languagetool" in self.prose_checks.linters
            and self.prose_checks.languagetool_cli_memory_mb > self.build_memory_mb
        ):
            raise SettingsError(
                f"prose_checks.languagetool_cli_memory_mb "
                f"({self.prose_checks.languagetool_cli_memory_mb} MiB) cannot exceed "
                f"build_memory_mb ({self.build_memory_mb} MiB)",
                ("prose_checks", "build_memory_mb"),
            )
        if (
            self.pdf_checks.verapdf_profile is not None
            or self.pdf_checks.verapdf_profile_file is not None
        ) and self.pdf_checks.verapdf_memory_mb > self.build_memory_mb:
            raise SettingsError(
                f"pdf_checks.verapdf_memory_mb ({self.pdf_checks.verapdf_memory_mb} MiB) "
                f"cannot exceed build_memory_mb ({self.build_memory_mb} MiB)",
                ("pdf_checks", "build_memory_mb"),
            )

    @property
    def import_byte_limit(self) -> int:
        """Combined size of the files of one project or archive import and of its build copy.

        ``max_import_bytes`` when set, otherwise ``max_bytes``.
        """
        return self.max_bytes if self.max_import_bytes is None else self.max_import_bytes

    @property
    def generated_file_byte_limit(self) -> int:
        """Size of the largest single file a tool command may write or read.

        ``max_generated_file_bytes`` when set, otherwise ``max_bytes``.
        """
        if self.max_generated_file_bytes is None:
            return self.max_bytes
        return self.max_generated_file_bytes

    def to_dict(self) -> dict[str, object]:
        """Return the settings in their TOML layout, as reports record them.

        A configured ``online_contact_email`` is replaced by a placeholder: it is a personal
        address that a shared report, HTML file or diagnostics bundle must not carry.
        """
        values = asdict(self)
        if values["online_checks"]["online_contact_email"]:
            values["online_checks"]["online_contact_email"] = CONTACT_EMAIL_PLACEHOLDER
        formatting = values["formatting_options"]
        formatting.pop("_explicit_line_fields", None)
        line_format = {name: formatting.pop(name) for name in FORMATTING_KEYS}
        for group, table in SHARED_TABLES.items():
            values[table] = {**values[table], **values[group]}
        return {
            **{
                name: value
                for name, value in values.items()
                if name not in FLATTENED_GROUPS and name not in SHARED_TABLES
            },
            **line_format,
            **values["manuscript"],
            **values["pdf"],
        }

    def top_level_values(self) -> dict[str, object]:
        """List every top-level TOML setting with its value; a table maps to its option object."""
        values = {
            item.name: getattr(self, item.name)
            for item in fields(self)
            if item.name not in FLATTENED_GROUPS
        }
        for name, group in TOP_LEVEL_FIELDS.items():
            values[name] = getattr(getattr(self, group), name)
        return values

    def with_top_level_values(self, updates: Mapping[str, object]) -> Settings:
        """Return a copy with top-level TOML settings replaced.

        Args:
            updates: The new values, named as ``top_level_values`` names them.

        Returns:
            The copy.
        """
        changes: dict[str, Any] = {
            name: value for name, value in updates.items() if name not in TOP_LEVEL_FIELDS
        }
        grouped: dict[str, dict[str, object]] = {}
        for name, value in updates.items():
            if name in TOP_LEVEL_FIELDS:
                grouped.setdefault(TOP_LEVEL_FIELDS[name], {})[name] = value
        for group, values in grouped.items():
            current = changes.get(group, getattr(self, group))
            if group == "formatting_options":
                explicit = tuple(
                    sorted(set(current.explicit_line_fields) | (set(values) & set(FORMATTING_KEYS)))
                )
                changes[group] = replace(current, **values, _explicit_line_fields=explicit)
            else:
                changes[group] = replace(current, **values)
        return replace(self, **changes)


# Option groups whose fields are top-level TOML keys rather than a table.
FLATTENED_GROUPS = ("manuscript", "pdf")
# Option groups that a settings file writes inside another group's table, mapped to that
# table: the author-record options of the author_records module are in ``[structure_checks]``
# and the .bbl options of bbl_checks in ``[submission_checks]``. Each module keeps the
# options of its own feature; only this schema knows where the file spells them.
SHARED_TABLES: dict[str, str] = {
    "author_records": "structure_checks",
    "bbl_checks": "submission_checks",
}
# Formatting options spelled as top-level TOML keys.
FORMATTING_KEYS = ("wrap_length", "tab_size")
TOP_LEVEL_FIELDS: dict[str, str] = {
    **{item.name: "manuscript" for item in fields(ManuscriptConstraintOptions)},
    **{item.name: "pdf" for item in fields(PdfInspectionOptions)},
    **dict.fromkeys(FORMATTING_KEYS, "formatting_options"),
}
# Every option-object field of Settings, and those read from a TOML table.
OPTION_TYPES: dict[str, type] = {
    name: kind
    for name, kind in get_type_hints(Settings).items()
    if isinstance(kind, type) and is_dataclass(kind)
}
OPTION_GROUP_TABLES: dict[str, type] = {
    name: kind
    for name, kind in OPTION_TYPES.items()
    if name not in FLATTENED_GROUPS and name not in SHARED_TABLES
}
# The top-level TOML settings, in their current spelling.
SETTING_NAMES: frozenset[str] = frozenset(
    {
        item.name
        for item in fields(Settings)
        if item.name not in FLATTENED_GROUPS and item.name not in SHARED_TABLES
    }
    | set(TOP_LEVEL_FIELDS)
)


def toml_table(group: str) -> str:
    """Name the TOML table in which a settings file writes the option group ``group``."""
    return SHARED_TABLES.get(group, group)


def setting_key(group: str | None, name: str) -> str:
    """Name a setting as a settings file spells it: ``table.name``, or ``name`` at the top level.

    Args:
        group: The option group that holds the setting, or ``None`` for a top-level setting.
        name: The field name.

    Returns:
        The dotted key, with the group replaced by the TOML table that holds it.
    """
    return name if group is None else f"{toml_table(group)}.{name}"
