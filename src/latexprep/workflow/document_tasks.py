"""Shared stage names, task results and verification inputs for one document."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import NamedTuple, TypeAlias

from ..core.findings import Finding
from ..core.options.submission_options import SubmissionOptions
from ..tex.source_analysis import SourceAnalysis
from .scheduler import Task


class TaskName(StrEnum):
    """Scheduled job tasks; each value is also the stage name in reports.

    Attributes:
        SOURCE_CHECKS: The source analysis.
        BIBLIOGRAPHY_CHECKS: The bibliography integrity checks.
        BIBLIOGRAPHY_COVERAGE: The bibliography coverage and field checks.
        MANUSCRIPT_DETAILS: The manuscript policy checks.
        STYLE_SUGGESTIONS: The optional ``STY`` style suggestions, scheduled only when
            at least one style suggestion code is explicitly selected.
        IMAGE_METADATA_PRIVACY: The image metadata privacy check.
        AUTHOR_FIELDS: The per-author field checks.
        SOURCE_SUBMISSION_CHECKS: The privacy and bundle checks of the original sources.
        ONLINE_REFERENCES: The online reference checks of the original sources.
        MANUSCRIPT_CHECKS: The manuscript checks, which need a selected main file.
        SUBMISSION_READINESS: The submission-readiness advisories.
        CHKTEX_LINT: The optional chktex lint, which runs only when CHK001 is selected.
        BASELINE_BUILD: The build of the unchanged sources.
        BASELINE_CONFIGURED_PDF_CHECKS: The configured PDF checks of the baseline PDF.
        BASELINE_PACKAGE_SHADOWS: The local package shadow check of the baseline build.
        BASELINE_PDF_INSPECTION: The inspection of the baseline PDF.
        REFERENCE_VERSUS_BASELINE: The comparison of the supplied PDF with the baseline.
        SELECT_PREPARATION_INPUTS: The selection of the inputs that preparation copies.
        FINAL_SOURCE_CHECKS: The source checks of the fresh archive extraction.
        FINAL_ONLINE_REFERENCES: The online reference checks of the fresh extraction.
        PREPARED_VERSUS_ARCHIVE: The comparison of the prepared PDF with the PDF rebuilt
            from the archive.
        FINAL_PDF_INSPECTION: The inspection of the rebuilt PDF.
        FINAL_CONFIGURED_PDF_CHECKS: The configured PDF checks of the rebuilt PDF.
        FINAL_SUBMISSION_CHECKS: The submission checks of the fresh extraction.
        REFERENCE_VERSUS_ARCHIVE: The comparison of the supplied PDF with the rebuilt PDF.
    """

    SOURCE_CHECKS = "source checks"
    BIBLIOGRAPHY_CHECKS = "bibliography checks"
    BIBLIOGRAPHY_COVERAGE = "bibliography coverage and fields"
    MANUSCRIPT_DETAILS = "manuscript details"
    STYLE_SUGGESTIONS = "style suggestions"
    IMAGE_METADATA_PRIVACY = "image metadata privacy"
    AUTHOR_FIELDS = "per-author fields"
    SOURCE_SUBMISSION_CHECKS = "source privacy and bundle checks"
    ONLINE_REFERENCES = "online reference checks"
    MANUSCRIPT_CHECKS = "manuscript checks"
    SUBMISSION_READINESS = "submission readiness"
    CHKTEX_LINT = "chktex lint"
    BASELINE_BUILD = "baseline build"
    BASELINE_CONFIGURED_PDF_CHECKS = "baseline configured PDF checks"
    BASELINE_PACKAGE_SHADOWS = "baseline local package shadows"
    BASELINE_PDF_INSPECTION = "baseline PDF inspection"
    REFERENCE_VERSUS_BASELINE = "supplied PDF versus baseline"
    SELECT_PREPARATION_INPUTS = "select preparation inputs"
    FINAL_SOURCE_CHECKS = "final source checks"
    FINAL_ONLINE_REFERENCES = "final online reference checks"
    PREPARED_VERSUS_ARCHIVE = "prepared versus archive rebuild"
    FINAL_PDF_INSPECTION = "final PDF inspection"
    FINAL_CONFIGURED_PDF_CHECKS = "final configured PDF checks"
    FINAL_SUBMISSION_CHECKS = "final submission checks"
    REFERENCE_VERSUS_ARCHIVE = "supplied PDF versus archive rebuild"


# The stage name of the baseline build in reports, whether the build finished or crashed,
# so that reports and review decisions see one name for it.
BASELINE_STAGE = "baseline"


class CheckedSources(NamedTuple):
    """A source check's findings and the snapshot their locations refer to.

    Attributes:
        root: The checked source tree that finding paths are relative to.
        findings: The findings produced by inspecting ``root``.
    """

    root: Path
    findings: list[Finding]


SourceTask: TypeAlias = Task[SourceAnalysis] | Task[list[Finding]]
FinalTask: TypeAlias = Task[CheckedSources] | Task[list[Finding]]


@dataclass(frozen=True, slots=True)
class FinalExtraction:
    """The fresh extraction of the archive, and the PDFs its verification compares.

    Attributes:
        root: The directory of the extraction.
        main: The main file.
        staged_pdf: The PDF of the prepared sources.
        final_pdf: The PDF rebuilt from the extraction.
        submission: The submission policy for the extracted sources.
        reference: The PDF the researcher supplied for comparison, or ``None``.
    """

    root: Path
    main: str
    staged_pdf: Path
    final_pdf: Path
    submission: SubmissionOptions
    reference: Path | None
    recorder_inputs: frozenset[str] | None = None
