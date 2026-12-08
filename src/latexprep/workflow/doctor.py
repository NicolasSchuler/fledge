"""Bounded setup diagnostics using application-owned sources and normal isolation.

Owns the ``fledge doctor`` job: it checks which tools are installed, starts a command in
the sandbox, and builds and inspects a tiny built-in document with each selected engine
and bibliography backend. It never reads or compiles a researcher's manuscript, and a
pass says nothing about the manuscript. The command-line adapter is ``doctor_command``.
"""

from __future__ import annotations

import asyncio
import shutil
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import NamedTuple, NotRequired, TypedDict

from ..build.build_result import BuildResult
from ..build.engine_selection import DEFAULT_ENGINE
from ..build.formatting import FormattingOptions, format_project
from ..build.latexmk_build import build_project
from ..checks.chktex.lint import CHKTEX
from ..checks.pdf.comparison import COMPARISON_TOOLS, compare_pdfs
from ..checks.pdf.inventory import inspect_pdf_inventory, required_inspection_tools
from ..checks.pdf.job_sessions import PdfJobSessions
from ..checks.pdf.structure_checks import required_structure_tools
from ..checks.pdf.tools import PDF_TOOLS, pdf_tool_version_argv
from ..checks.style.prose_lint import (
    effective_local_prose_linters,
    style_supported_for_language,
)
from ..core.check_selection import suggestion_selected
from ..core.errors import PreparationError, ToolUnavailableError
from ..core.execution_records import (
    CONFIG_PATH_KEY,
    PROJECT_KEY,
    DoctorExecutionRecord,
    record_bibliography_exercised,
    record_doctor_metadata,
    record_execution_statistics,
)
from ..core.findings import DetailKey, Finding, has_blockers
from ..core.options.pdf_artwork_options import required_artwork_tools
from ..core.options.pdf_check_options import required_pdf_check_tools
from ..core.report import (
    Outcome,
    RedactedReport,
    Report,
    ReportCommand,
    StageName,
    StageStatus,
    outcome_from_findings,
)
from ..core.resource_budget import ResourceBudget, ResourceClass
from ..core.rules.chktex_rules import CHKTEX_WARNING
from ..core.setting_choices import BibliographyBackend, Engine
from ..core.settings import COORDINATOR_MEMORY_MB, Settings
from ..runtime.command_runner import RunOptions, ToolVersion
from ..runtime.jvm_launcher import (
    JVM_OPEN_FILES,
    build_jvm_jar_argv,
    build_verapdf_jvm_argv,
    resolve_jvm_jar_tool,
    resolve_verapdf_jvm,
)
from ..runtime.runner import ToolRunner
from ..runtime.tool_versions import verified_version
from ..runtime.toolchain import install_hint
from .job_execution import JobDeadlineExceeded, JobExecution

# The built-in PDF stage inspects and compares one document, so these tools are required.
_PDF_PIPELINE_TOOLS = frozenset(required_inspection_tools() | COMPARISON_TOOLS)
_BIBLIOGRAPHY_BACKENDS: tuple[BibliographyBackend, ...] = ("bibtex", "biber")
# The bullet of the list is set in the text-companion font (TS1), which TeX Live has as
# Type 1 only in cm-super; without it the fixture fails with the bitmap-font hint, as the
# first manuscript with a list would.
_DOCUMENT = (
    "\\documentclass{article}\n\\begin{document}\nFledge setup test.\n"
    "\\begin{itemize}\n\\item A list item.\n\\end{itemize}\n"
)
# A complete entry, so that BibTeX has no missing journal to note (BLD015).
_REFERENCE = (
    "@article{doctor,author={Example, Alice},title={Setup test},"
    "journal={Journal of Setup Tests},year={2026}}\n"
)
_SANDBOX_BACKENDS = {"darwin": "macOS sandbox-exec", "linux": "Linux Bubblewrap"}
# The PDF findings that show the built-in PDF was inspected, extracted and rendered.
_PDF_EVIDENCE_RULES = frozenset({"pdf.pages", "pdf.text", "compare.text", "compare.rendering"})


class ToolInventory(TypedDict):
    """What doctor learned about one tool; this is the entry of ``Report.tools``.

    Attributes:
        installed: Whether the tool is on ``PATH``.
        executable: Where the tool was found, or where it ran from once its version was
            verified; ``None`` when it is missing.
        required: Whether the run must find the tool.
        version_verified: Whether the tool printed its version under restricted execution.
        exercised: Whether a passed stage used the tool.
        version: The version lines the tool printed, once verified.
        version_arguments: The arguments that printed the version, once verified.
    """

    installed: bool
    executable: str | None
    required: bool
    version_verified: bool
    exercised: bool
    version: NotRequired[list[str]]
    version_arguments: NotRequired[list[str]]


@dataclass(slots=True)
class _DoctorRun:
    """Everything one diagnostic run shares: where it writes, what it runs with, what it saw.

    Attributes:
        report: The report the run fills in.
        root: The run's workspace.
        settings: The settings the run diagnoses.
        runner: Runs the tools under restricted execution.
        budget: The resource budget that grants build leases.
        emit: Receives short status messages.
        required: The tools the run must find.
        tools: What the run learned about each tool.
        pdf_sessions: The job's shared PDF session and digest registry, or ``None``.
    """

    report: Report
    root: Path
    settings: Settings
    runner: ToolRunner
    budget: ResourceBudget
    emit: Callable[[str], None]
    required: frozenset[str]
    tools: dict[str, ToolInventory]
    pdf_sessions: PdfJobSessions | None = None

    def ready(self, names: set[str]) -> bool:
        """Return whether every tool is installed and, apart from biber, has a verified version."""
        return all(
            self.tools[name]["installed"]
            and (name == "biber" or self.tools[name]["version_verified"])
            for name in names
        )

    def mark_exercised(self, names: set[str]) -> None:
        """Mark the tools that a passed stage used."""
        for name in names:
            self.tools[name]["exercised"] = True

    def add_stage(self, name: str, status: StageStatus) -> None:
        """Record a stage and its status in the report."""
        self.report.stages.append({"name": name, "status": status.value})

    def skip_stage(self, name: str) -> None:
        """Record a stage as skipped."""
        self.add_stage(name, StageStatus.SKIPPED)

    def record_stage(self, name: str, findings: list[Finding], *, required: bool = True) -> bool:
        """Treat absent setup evidence as a blocker, or as an advisory for optional stages.

        Every finding that failed, was inconclusive or was skipped, other than a scope
        disclaimer, fails the stage and becomes a ``doctor.fixture_failed`` finding; a
        passed stage adds a ``doctor.fixture_passed`` finding instead.

        Args:
            name: The stage.
            findings: The findings of the stage's operations.
            required: Whether a failure is an error rather than a warning.

        Returns:
            Whether the stage passed.
        """
        bad = [
            item
            for item in findings
            if item.status in {"failed", "inconclusive", "skipped"} and not item.is_scope_disclaimer
        ]
        self.add_stage(name, StageStatus.FAILED if bad else StageStatus.PASSED)
        if bad:
            self.report.findings.extend(
                _failed_fixture_finding(name, item, required=required) for item in bad
            )
            return False
        self.report.findings.append(
            Finding(
                "doctor.fixture_passed",
                f"Built-in setup fixture: {name} passed.",
                severity="info",
                status="passed",
                details={DetailKey.STAGE.value: name},
            )
        )
        return True


def _failed_fixture_finding(stage: str, item: Finding, *, required: bool) -> Finding:
    """Build the doctor finding for a failing result of a built-in fixture stage.

    Args:
        stage: The stage.
        item: The failing result.
        required: Whether the stage is required; an optional stage reports a warning that
            says only papers that need its tools are affected.

    Returns:
        A ``doctor.fixture_failed`` finding with the status of ``item``.
    """
    advisory = "" if required else " Only papers that need this stage's tools are affected."
    return Finding(
        "doctor.fixture_failed",
        f"Built-in setup fixture, {stage}: {item.message}",
        severity="error" if required else "warning",
        status=item.status,
        suggestion=(item.suggestion + " " if item.suggestion else "")
        + "Repair the local toolchain or execution limits and rerun fledge doctor. This "
        "result does not diagnose your manuscript." + advisory,
        details={DetailKey.STAGE.value: stage, "diagnostic_rule": item.rule, **item.details},
    )


def diagnostic_engines(settings: Settings) -> tuple[Engine, ...]:
    """List every distinct engine selected for configured documents, so each is exercised.

    The setup fixture has no ``% !TEX program`` comment, so the ``auto`` setting builds it
    with pdfLaTeX, as it would build a manuscript without one.

    Returns:
        The engines in sorted order; only ``settings.engine`` without configured documents.
    """
    selected = {document.engine or settings.engine for document in settings.workflow.documents} or {
        settings.engine
    }
    return tuple(sorted({DEFAULT_ENGINE if name == "auto" else name for name in selected}))


def _build_tool_names(engine: Engine, backend: str | None = None) -> set[str]:
    """List the tools one build with ``engine`` runs, and the bibliography ``backend`` if any."""
    names = {"latexmk", engine}
    if engine == "xelatex":
        names.add("xdvipdfmx")
    if backend is not None:
        names.add(backend)
    return names


class SelectedTools(NamedTuple):
    """The tools a diagnostic run must find and the optional ones its settings select.

    Attributes:
        required: The tools the run must find.
        optional: The optional tools that are not required.
    """

    required: set[str]
    optional: set[str]


def _optional_source_and_transform_tools(settings: Settings) -> set[str]:
    """Return optional external tools enabled by source, prose, or figure settings."""
    optional: set[str] = set()
    if suggestion_selected(settings.checks, CHKTEX_WARNING.code):
        optional.add(CHKTEX)
    optional.update(
        effective_local_prose_linters(settings.manuscript_checks, settings.prose_checks)
    )
    if settings.prose_checks.readability_enabled and style_supported_for_language(
        settings.prose_checks.language
    ):
        optional.add("style")
    if settings.bibliography_checks.validate_biber_datamodel:
        optional.add("biber")
    mc = settings.manuscript_checks
    if mc.manuscript_min_words is not None or mc.manuscript_max_words is not None:
        optional.add("texcount")
    st = settings.source_transforms
    if st.optimize_pdf_figures:
        optional.add("qpdf")
    if st.optimize_raster_figures and (
        st.raster_max_dimension_px is not None
        or st.convert_opaque_png_to_jpeg
        or st.raster_strip_metadata
        or st.raster_colorspace is not None
    ):
        optional.add("magick")
    if st.convert_svg_to_pdf:
        optional.add("inkscape")
    return optional


def selected_tools(settings: Settings) -> SelectedTools:
    """List the tools a diagnostic run must find, and the optional ones the settings select.

    Returns:
        The required tools, and the optional tools that are not required.
    """
    required = set(_PDF_PIPELINE_TOOLS)
    for engine in diagnostic_engines(settings):
        required |= _build_tool_names(engine)
    # Optional measurement adapters are advisory here; a version probe cannot
    # establish that a configured manuscript measurement is supported.
    optional: set[str] = set()
    if settings.bibliography_backend != "auto":
        required.add(settings.bibliography_backend)
    else:
        # The automatic strategy runs whichever backend a paper needs, so each
        # installed backend is exercised; a missing one is only an advisory.
        optional.update(_BIBLIOGRAPHY_BACKENDS)
    if settings.apply_formatting:
        required.add("tex-fmt")
    # Each adapter names the tools its configured checks run; those beyond the pipeline
    # (qpdf, MuPDF, pdftohtml) are advisory.
    optional.update(
        required_pdf_check_tools(settings.pdf_checks)
        | required_structure_tools(settings.structure_checks)
        | required_artwork_tools(settings.rendered_pdf_artwork)
        | required_artwork_tools(settings.included_figure_artwork)
        | _optional_source_and_transform_tools(settings)
    )
    optional -= required
    return SelectedTools(required, optional)


def _version_command(name: str) -> list[str]:
    """Return the command that makes the tool ``name`` print its version."""
    if name == "latexmk":
        return [name, "-norc", "-v"]
    if name in PDF_TOOLS:
        return pdf_tool_version_argv(name)
    return [name, "--version"]


def _fixture(source: Path, backend: str) -> None:
    """Write the built-in fixture into the new directory ``source``.

    For ``bibtex`` and ``biber`` the document cites a reference in that backend's style,
    and every backend other than ``auto`` adds the reference file.
    """
    source.mkdir()
    document = _DOCUMENT
    if backend == "bibtex":
        document += "\\cite{doctor}\\bibliographystyle{plain}\\bibliography{references}\n"
    elif backend == "biber":
        document = document.replace(
            "\\begin{document}",
            "\\usepackage[backend=biber]{biblatex}\n"
            "\\addbibresource{references.bib}\n\\begin{document}",
        )
        document += "\\cite{doctor}\\printbibliography\n"
    (source / "main.tex").write_text(document + "\\end{document}\n", encoding="utf-8")
    if backend != "auto":
        (source / "references.bib").write_text(_REFERENCE, encoding="utf-8")


def _execution_metadata(settings: Settings) -> DoctorExecutionRecord:
    """Describe this run for ``Report.execution``; the run adds its statistics at the end."""
    return DoctorExecutionRecord(
        engines=diagnostic_engines(settings),
        manuscript_compiled=False,
        bibliography_backend=settings.bibliography_backend,
        bibliography_exercised=False,
        optional_adapters="installation/version only; configured measurements not exercised",
        sandbox_backend=_SANDBOX_BACKENDS.get(sys.platform, "unavailable"),
    )


def _survey_tools(
    report: Report, required: set[str], optional: set[str]
) -> dict[str, ToolInventory]:
    """Find which tools are installed, with a finding for each missing one.

    Args:
        report: The report that receives the inventory and the findings.
        required: The tools the run must find; a missing one is an error.
        optional: The optional tools; a missing one is a warning.

    Returns:
        The inventory of every tool, by name.
    """
    tools: dict[str, ToolInventory] = {}
    for name in sorted(required | optional):
        executable = shutil.which(name)
        tools[name] = {
            "installed": executable is not None,
            "executable": executable,
            "required": name in required,
            "version_verified": False,
            "exercised": False,
        }
        report.tools[name] = tools[name]
        if executable is None:
            hint = install_hint(name)
            how = f" ({hint})" if hint else ""
            report.findings.append(
                Finding(
                    "doctor.tool_missing",
                    f"{'Required' if name in required else 'Optional'} "
                    f"tool is unavailable: {name}.",
                    severity="error" if name in required else "warning",
                    status="inconclusive",
                    suggestion=(
                        f"Install {name} explicitly{how} and ensure it is on PATH, then rerun "
                        "fledge doctor."
                    ),
                    details={"tool": name, "required": name in required},
                )
            )
    return tools


def _record_version(inventory: ToolInventory, version: ToolVersion) -> None:
    """Add the version a tool printed under restricted execution to its inventory."""
    inventory["version"] = list(version.version)
    inventory["executable"] = version.executable
    inventory["version_arguments"] = list(version.version_arguments)
    inventory["version_verified"] = True


def _deadline_finding(settings: Settings) -> Finding:
    """Build the finding for a run that exceeded the job deadline."""
    return Finding(
        "execution.deadline",
        f"Setup diagnostics exceeded the {settings.job_timeout_seconds}-second job deadline.",
        severity="error",
        status="inconclusive",
        suggestion="Adjust job_timeout_seconds in your config and rerun fledge doctor.",
    )


def _execution_unavailable_finding(error: Exception) -> Finding:
    """Build the finding for a run that local execution could not complete."""
    return Finding(
        "doctor.execution_unavailable",
        f"Setup diagnostics could not complete: {error}",
        severity="error",
        status="inconclusive",
        suggestion="Resolve the local execution failure and rerun "
        "fledge doctor. No manuscript was compiled.",
    )


def _resource_failure_finding(failure: str) -> Finding:
    """Build the finding for a resource limit, or its accounting, that failed."""
    return Finding(
        "execution.resources",
        f"Setup diagnostics could not satisfy the runtime resource checks: {failure}",
        severity="error",
        status="inconclusive",
        suggestion="Resolve the stated resource or accounting failure, adjust "
        "the relevant memory or temporary-space limit if needed, and rerun "
        "fledge doctor.",
    )


async def run_doctor(
    settings: Settings | None = None,
    *,
    progress: Callable[[str], None] | None = None,
    config_path: Path | None = None,
    project: Path | None = None,
) -> RedactedReport:
    """Diagnose selected setup; never read or compile a user's manuscript.

    A missed deadline, a local execution failure and a resource failure are findings in
    the report.

    Args:
        settings: The settings whose tools and engines are diagnosed; the defaults when
            ``None``.
        progress: Receives short status messages.
        config_path: The configuration file selected for the diagnostic run, if any;
            recorded in ``Report.execution`` before redaction.
        project: The project folder or ZIP whose configuration was selected, if any;
            recorded in ``Report.execution`` before redaction.

    Returns:
        The sanitized report.

    Raises:
        asyncio.CancelledError: The run was cancelled.
    """
    settings = settings or Settings()
    report = Report(ReportCommand.DOCTOR, scope="setup diagnostics with a built-in fixture")
    report.settings = settings.to_dict()
    record_doctor_metadata(report.execution, _execution_metadata(settings))
    report.execution[CONFIG_PATH_KEY] = str(config_path) if config_path is not None else None
    report.execution[PROJECT_KEY] = str(project) if project is not None else None
    selected = selected_tools(settings)
    tools = _survey_tools(report, selected.required, selected.optional)
    execution = JobExecution(settings)
    try:
        with execution.workspace("fledge-doctor-") as root:
            async with execution.bounded(root):
                run = _DoctorRun(
                    report=report,
                    root=root,
                    settings=settings,
                    runner=execution.runner,
                    budget=execution.budget,
                    emit=progress or (lambda _message: None),
                    required=frozenset(selected.required),
                    tools=tools,
                    pdf_sessions=execution.pdf_sessions,
                )
                await _diagnose(run)
    except JobDeadlineExceeded:
        report.findings.append(_deadline_finding(settings))
    except asyncio.CancelledError:
        report.outcome = Outcome.CANCELLED
        raise
    except (PreparationError, OSError) as error:
        report.findings.append(_execution_unavailable_finding(error))
    finally:
        for name, version in execution.runner.tool_versions.items():
            if name in tools:
                _record_version(tools[name], version)
        record_execution_statistics(report.execution, execution.statistics())
        # job_scope takes a final sample on exit. A late limit or accounting
        # failure invalidates setup evidence even if every fixture operation passed.
        if resource_failure := execution.runner.statistics().resource_exceeded:
            report.findings.append(_resource_failure_finding(resource_failure))
    report.outcome = outcome_from_findings(report.findings, blocked=has_blockers(report.findings))
    return report.redacted_copy()


async def _probe_sandbox(run: _DoctorRun) -> bool:
    """Start a built-in command under restricted execution.

    Returns:
        Whether the command ran; ``False`` when the sandbox refuses.
    """
    run.emit("Testing restricted execution with a built-in command")
    work = run.root / "sandbox"
    work.mkdir()
    try:
        result = await run.runner.run(["true"], cwd=work, workspace=work)
        if (reason := result.failure_reason("the sandbox probe")) is not None:
            raise PreparationError(reason)
    except PreparationError as error:
        run.report.findings.append(
            Finding(
                "doctor.sandbox_unavailable",
                f"Restricted execution is unavailable: {error}",
                severity="error",
                status="inconclusive",
                suggestion="Run on a host where macOS sandbox-exec or Linux Bubblewrap with user "
                "namespaces can start. Fledge never falls back to unrestricted execution.",
            )
        )
        run.add_stage(StageName.SANDBOX, StageStatus.INCONCLUSIVE)
        return False
    run.add_stage(StageName.SANDBOX, StageStatus.PASSED)
    run.report.findings.append(
        Finding(
            "doctor.sandbox",
            "Restricted execution started successfully.",
            severity="info",
            status="passed",
        )
    )
    return True


def _jvm_probe_memory_mb(run: _DoctorRun, tool_label: str) -> int:
    """Return a bounded memory allocation for a JVM tool version probe."""
    probe_memory_mb = min(
        256,
        run.settings.build_memory_mb,
        max(1, run.settings.memory_mb - COORDINATOR_MEMORY_MB),
    )
    if probe_memory_mb < 128:
        raise PreparationError(
            f"{tool_label} version probe requires at least 128 MiB, but current "
            f"memory limits leave {probe_memory_mb} MiB."
        )
    return probe_memory_mb


async def _probe_jvm_version(run: _DoctorRun, name: str, workspace: Path) -> ToolVersion | None:
    """Probe a JVM-backed tool (``languagetool`` or ``verapdf``) directly via OpenJDK."""
    if name == "languagetool":
        try:
            spec = resolve_jvm_jar_tool("languagetool", "languagetool-commandline.jar")
        except ToolUnavailableError:
            return None
        if spec is None:
            return None
        probe_memory_mb = _jvm_probe_memory_mb(run, "LanguageTool")
        jvm_tmp, jvm_home = workspace / "jvm-tmp", workspace / "jvm-home"
        jvm_tmp.mkdir(parents=True, exist_ok=True)
        jvm_home.mkdir(parents=True, exist_ok=True)
        argv = build_jvm_jar_argv(
            spec, ["--version"], tmp_dir=jvm_tmp, home_dir=jvm_home, memory_mb=probe_memory_mb
        )
        result = await run.runner.run(
            argv,
            cwd=workspace,
            workspace=workspace,
            memory_mb=probe_memory_mb,
            options=RunOptions(jvm_mode=True, open_files=JVM_OPEN_FILES),
        )
        return verified_version(
            [str(spec.java_executable), "-jar", str(spec.jar_path), "--version"],
            spec.java_executable,
            result,
        )
    if name == "verapdf":
        try:
            vp_spec = resolve_verapdf_jvm()
        except ToolUnavailableError:
            return None
        if vp_spec is None:
            return None
        probe_memory_mb = _jvm_probe_memory_mb(run, "veraPDF")
        jvm_tmp, jvm_home = workspace / "jvm-tmp", workspace / "jvm-home"
        jvm_tmp.mkdir(parents=True, exist_ok=True)
        (jvm_home / "verapdf" / "config").mkdir(parents=True, exist_ok=True)
        argv = build_verapdf_jvm_argv(
            vp_spec, ["--version"], tmp_dir=jvm_tmp, home_dir=jvm_home, memory_mb=probe_memory_mb
        )
        result = await run.runner.run(
            argv,
            cwd=workspace,
            workspace=workspace,
            memory_mb=probe_memory_mb,
            options=RunOptions(
                jvm_mode=True,
                open_files=JVM_OPEN_FILES,
                extra_env=(("APPDATA", str(jvm_home)),),
            ),
        )
        return verified_version(
            [
                str(vp_spec.java_executable),
                "-classpath",
                str(vp_spec.base_dir / "bin" / "*"),
                vp_spec.main_class,
                "--version",
            ],
            vp_spec.java_executable,
            result,
        )
    return None


async def _probe_one_version(run: _DoctorRun, name: str) -> ToolVersion:
    """Probe the version of one installed tool inside its own workspace."""
    workspace = run.root / f"version-{name}"
    if name in {"languagetool", "verapdf"}:
        jvm_version = await _probe_jvm_version(run, name, workspace)
        if jvm_version is not None:
            return jvm_version
    try:
        return await run.runner.tool_version(_version_command(name), workspace)
    except PreparationError:
        if name == "proselint":
            return await run.runner.tool_version(["proselint", "version"], workspace)
        raise


async def _verify_tool_versions(run: _DoctorRun) -> None:
    """Ask each installed tool, apart from biber, for its version under restricted execution.

    The probes run at the same time, each in its own folder; their findings are recorded in
    the order of the tools.
    """
    # Biber needs the runtime's sealed toolchain preparation during build.
    names = [
        name for name, inventory in run.tools.items() if inventory["installed"] and name != "biber"
    ]
    for name in names:
        (run.root / f"version-{name}").mkdir()
    outcomes = await asyncio.gather(
        *(_probe_one_version(run, name) for name in names),
        return_exceptions=True,
    )
    for name, outcome in zip(names, outcomes, strict=True):
        if isinstance(outcome, ToolVersion):
            _record_version(run.tools[name], outcome)
        elif isinstance(outcome, PreparationError):
            run.report.findings.append(
                Finding(
                    "doctor.tool_unavailable",
                    f"Installed tool {name} could not report its "
                    f"version under restricted execution: {outcome}",
                    severity="error" if name in run.required else "warning",
                    status="inconclusive",
                    suggestion=f"Repair {name} or its sandbox-accessible resources and rerun "
                    "fledge doctor.",
                    details={"tool": name, "required": name in run.required},
                )
            )
        else:
            # A defect, a cancellation or a refused sandbox is not an unavailable tool.
            raise outcome


async def _diagnose_formatting(run: _DoctorRun, source: Path) -> None:
    """Format the built-in source with tex-fmt, when formatting is configured and available."""
    if not (run.settings.apply_formatting and run.ready({"tex-fmt"})):
        return
    run.emit("Testing formatting on the built-in source")
    # The configured line format, without project exclusions or blank-line policy.
    formatted = await format_project(
        source,
        run.root / "format",
        run.runner,
        FormattingOptions(
            wrap_length=run.settings.formatting_options.wrap_length,
            tab_size=run.settings.formatting_options.tab_size,
            use_project_config=False,
        ),
        budget=run.budget,
    )
    # A stable style difference is evidence that the formatter ran successfully.
    findings = [
        item
        for item in formatted.findings
        if (item.rule, item.status, item.severity) != ("source.formatting", "failed", "warning")
    ]
    complete = bool(formatted.contents) or any(
        item.rule == "source.formatting" and item.status == "passed" for item in findings
    )
    if not complete and not has_blockers(findings):
        findings.append(
            Finding(
                "doctor.format_evidence",
                "Formatter produced no source output.",
                severity="error",
                status="inconclusive",
            )
        )
    if run.record_stage(StageName.FORMATTING, findings):
        run.mark_exercised({"tex-fmt"})


async def _build_fixture(
    run: _DoctorRun, source: Path, engine: Engine, backend: BibliographyBackend, label: str
) -> tuple[BuildResult, list[Finding]]:
    """Build the fixture in ``source`` under a build lease.

    A build that produced no PDF always carries a blocking finding, even if the build
    reported none.

    Args:
        run: The diagnostic run.
        source: The fixture's directory.
        engine: The TeX engine.
        backend: The bibliography backend.
        label: Names the lease and the build directory.

    Returns:
        The build result and its findings.
    """
    async with run.budget.lease(
        f"doctor {label}", memory_mb=run.settings.build_memory_mb, kind=ResourceClass.BUILD
    ):
        built = await build_project(
            source,
            "main.tex",
            run.root / f"build-{label}",
            engine,
            run.runner,
            bibliography_backend=backend,
        )
    findings = built.findings
    if (not built.success or built.pdf is None) and not has_blockers(findings):
        findings = [
            *findings,
            Finding(
                "doctor.build_failed",
                "Build did not produce a successful PDF result.",
                severity="error",
            ),
        ]
    return built, findings


async def _compile_stage(run: _DoctorRun, source: Path, engine: Engine) -> Path | None:
    """Compile the fixture with ``engine``.

    Args:
        run: The diagnostic run.
        source: The fixture's directory.
        engine: The TeX engine.

    Returns:
        The PDF if the stage passed, otherwise ``None``.
    """
    backend = run.settings.bibliography_backend
    tools = _build_tool_names(engine, None if backend == "auto" else backend)
    stage = f"{engine}: compilation"
    if not run.ready(tools):
        run.skip_stage(stage)
        return None
    run.emit(f"Compiling the built-in setup fixture with {engine}")
    # No bibliography in auto's fixture. Select BibTeX isolation so the normal builder
    # does not warm up an unused installed Biber.
    built, findings = await _build_fixture(
        run, source, engine, "bibtex" if backend == "auto" else backend, engine
    )
    passed = run.record_stage(stage, findings)
    if not built.success or not passed or built.pdf is None:
        return None
    run.mark_exercised(tools)
    record_bibliography_exercised(run.report.execution, exercised=backend != "auto")
    return built.pdf


async def _pdf_pipeline_stage(run: _DoctorRun, engine: Engine, pdf: Path) -> None:
    """Inspect, extract text from and render the built PDF, and compare it with itself."""
    stage = f"{engine}: PDF pipeline"
    if not run.ready(set(_PDF_PIPELINE_TOOLS)):
        run.skip_stage(stage)
        return
    run.emit(f"Inspecting, extracting text and rendering the built-in {engine} PDF")
    inspected = await inspect_pdf_inventory(
        pdf,
        run.root / f"inspect-{engine}",
        run.runner,
        budget=run.budget,
        sessions=run.pdf_sessions,
    )
    compared = await compare_pdfs(
        pdf,
        pdf,
        run.root / f"compare-{engine}",
        run.runner,
        budget=run.budget,
        sessions=run.pdf_sessions,
    )
    seen = {item.rule for item in [*inspected, *compared] if item.status == "passed"}
    if not _PDF_EVIDENCE_RULES.issubset(seen):
        compared.append(
            Finding(
                "doctor.pdf_evidence",
                "Required page, text or rendered evidence is incomplete.",
                severity="error",
                status="inconclusive",
            )
        )
    if run.record_stage(stage, [*inspected, *compared]):
        run.mark_exercised(set(_PDF_PIPELINE_TOOLS))


async def _diagnose_bibliographies(run: _DoctorRun) -> None:
    """Compile a tiny cited document through each installed backend as an optional stage.

    Biber on macOS runs from a prepared toolchain copy, the most host-specific
    part of a build, so this is where a broken installation shows up first.
    """
    engine = diagnostic_engines(run.settings)[0]
    for backend in _BIBLIOGRAPHY_BACKENDS:
        stage = f"{engine}: {backend} bibliography"
        tools = _build_tool_names(engine, backend)
        if not run.ready(tools):
            run.skip_stage(stage)
            continue
        source = run.root / f"source-{backend}"
        _fixture(source, backend)
        run.emit(f"Compiling the built-in {backend} bibliography fixture with {engine}")
        built, findings = await _build_fixture(run, source, engine, backend, backend)
        if run.record_stage(stage, findings, required=False) and built.success:
            run.mark_exercised(tools)
            record_bibliography_exercised(run.report.execution, exercised=True)


async def _diagnose(run: _DoctorRun) -> None:
    """Run every diagnostic stage; without a working sandbox nothing else can be tried."""
    if not await _probe_sandbox(run):
        return
    await _verify_tool_versions(run)
    source = run.root / "source"
    _fixture(source, run.settings.bibliography_backend)
    await _diagnose_formatting(run, source)
    for engine in diagnostic_engines(run.settings):
        if (pdf := await _compile_stage(run, source, engine)) is not None:
            await _pdf_pipeline_stage(run, engine, pdf)
    if run.settings.bibliography_backend == "auto":
        await _diagnose_bibliographies(run)
