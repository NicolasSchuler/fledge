"""Opt-in Biber datamodel validation (``BIB119``) using sandboxed ``biber --tool``.

Runs ``biber --tool --noconf --validate-datamodel --nolog`` over each declared ``.bib``
file in a disposable workspace without modifying originals or adopting untrusted project
``biber.conf`` files.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from pathlib import Path, PurePosixPath

from ...build.biber_toolchain import prepare_biber
from ...core.errors import PreparationError, ToolUnavailableError
from ...core.file_safety import read_regular_file
from ...core.findings import EvidenceKind, Finding
from ...core.measurement_findings import unavailable_finding
from ...core.options.bibliography_options import BibliographyOptions
from ...runtime.command_runner import CommandRunner
from ...runtime.runner import ToolRunner
from ...tex.analysed_source import AnalysedSource, reuse_or_analyse
from ...tex.bibliography_files import discover_bibliographies
from ...tex.citation_graph import selected_bibliography
from ...tex.tex_lexer import MAX_SOURCE_BYTES

_RULE = "bibliography.biber_datamodel"
_DATAMODEL_LINE = re.compile(r"^(WARN|ERROR)\s*-\s*(.+)$")
_MAX_WARNINGS = 50
_PROJECT_BIBER_CONFIG_NAMES = ("biber.conf", ".biber.conf")
# Standard BibLaTeX fields attached to user-declared custom entry types (such as
# ``@software`` or ``@dataset``) so normal bibliographic metadata validates cleanly.
_STANDARD_EXTRA_ENTRY_FIELDS = (
    "author",
    "editor",
    "title",
    "subtitle",
    "titleaddon",
    "maintitle",
    "booktitle",
    "journaltitle",
    "publisher",
    "organization",
    "institution",
    "howpublished",
    "version",
    "note",
    "addendum",
    "date",
    "year",
    "month",
    "location",
    "address",
    "doi",
    "url",
    "urldate",
    "eprint",
    "eprinttype",
    "eprintclass",
    "isbn",
    "issn",
    "pages",
    "volume",
    "number",
    "series",
    "edition",
    "type",
    "language",
    "keywords",
    "abstract",
    "shorthand",
)


def build_biber_datamodel_xml(
    extra_entry_types: tuple[str, ...], extra_fields: tuple[str, ...]
) -> str:
    """Synthesize a DOCTYPE-free Biber ``<config><datamodel>`` XML document."""
    config = ET.Element("config")
    datamodel = ET.SubElement(config, "datamodel")
    if extra_entry_types:
        entrytypes = ET.SubElement(datamodel, "entrytypes")
        for entry_type in extra_entry_types:
            ET.SubElement(entrytypes, "entrytype").text = entry_type
    if extra_fields:
        fields = ET.SubElement(datamodel, "fields")
        for field_name in extra_fields:
            field_el = ET.SubElement(fields, "field", {"fieldtype": "field", "datatype": "literal"})
            field_el.text = field_name
        global_entryfields = ET.SubElement(datamodel, "entryfields")
        for field_name in extra_fields:
            ET.SubElement(global_entryfields, "field").text = field_name
    for entry_type in extra_entry_types:
        entryfields = ET.SubElement(datamodel, "entryfields")
        ET.SubElement(entryfields, "entrytype").text = entry_type
        for field_name in _STANDARD_EXTRA_ENTRY_FIELDS:
            ET.SubElement(entryfields, "field").text = field_name
    ET.indent(config, space="  ")
    body = ET.tostring(config, encoding="unicode")
    return f'<?xml version="1.0" encoding="UTF-8"?>\n{body}\n'


def _ignored_project_biber_configs(root: Path, main: str | None) -> list[Finding]:
    """Emit informational notes when a project contains ``biber.conf`` / ``.biber.conf``."""
    folders = [PurePosixPath(".")]
    if main is not None:
        parent = PurePosixPath(main).parent
        if parent not in folders:
            folders.insert(0, parent)
    notes: list[Finding] = []
    for folder in folders:
        for name in _PROJECT_BIBER_CONFIG_NAMES:
            rel = (folder / name).as_posix()
            candidate = root / rel
            if candidate.exists() or candidate.is_symlink():
                notes.append(
                    Finding(
                        _RULE,
                        f"{rel} is not loaded: Fledge runs Biber with --noconf because raw "
                        "biber.conf files can execute arbitrary Perl. Configure custom entry "
                        "types or fields via bibliography_checks.biber_extra_entry_types / "
                        "biber_extra_fields instead.",
                        severity="info",
                        status="passed",
                        path=rel,
                        evidence_kind=EvidenceKind.DIRECT,
                        details={"ignored_project_config": rel},
                    )
                )
    return notes


def parse_biber_datamodel_output(output: str) -> list[dict[str, str]]:
    """Parse ``WARN - Datamodel: ...`` and ``ERROR - ...`` lines from Biber tool output."""
    issues: list[dict[str, str]] = []
    for line in output.splitlines():
        match = _DATAMODEL_LINE.match(line.strip())
        if not match:
            continue
        level, text = match.group(1), match.group(2).strip()
        if level == "ERROR" or "datamodel" in text.lower():
            issues.append({"level": level.lower(), "message": text[:200]})
    return issues


async def _resolve_biber_command(runner: CommandRunner, work: Path) -> str:
    """Return the sandbox-ready Biber executable path for ``runner``."""
    if not isinstance(runner, ToolRunner):
        return "biber"
    try:
        prepared = await prepare_biber(runner, work)
    except (ToolUnavailableError, PreparationError, OSError) as error:
        cause = error.__cause__
        if isinstance(cause, ToolUnavailableError):
            raise cause from error
        raise
    return str(prepared) if prepared is not None else "biber"


def _biber_tool_argv(
    biber_cmd: str,
    staged: Path,
    out_bib: Path,
    run_dir: Path,
    options: BibliographyOptions,
) -> list[str]:
    """Build the hardened ``biber --tool --noconf`` argv for one staged ``.bib`` file."""
    argv = [biber_cmd, "--tool", "--noconf", "--validate-datamodel", "--nolog"]
    if options.biber_no_std_macros:
        argv.append("--nostdmacros")
    if options.biber_no_xname:
        argv.append("--noxname")
    if options.biber_extra_entry_types or options.biber_extra_fields:
        datamodel_conf = (run_dir / "fledge-datamodel.conf").resolve()
        datamodel_conf.write_text(
            build_biber_datamodel_xml(options.biber_extra_entry_types, options.biber_extra_fields),
            encoding="utf-8",
        )
        argv.append(f"--configfile={datamodel_conf}")
    argv.extend([f"--output-file={out_bib.resolve()}", str(staged.resolve())])
    return argv


async def check_biber_datamodel(
    root: Path,
    main: str | None,
    work: Path,
    runner: CommandRunner,
    *,
    options: BibliographyOptions | None = None,
    analysed: AnalysedSource | None = None,
) -> list[Finding]:
    """Run sandboxed ``biber --tool --noconf --validate-datamodel`` on declared ``.bib`` files."""
    opts = options or BibliographyOptions()
    analysis = reuse_or_analyse(root, main, analysed)
    selection = selected_bibliography(root, main, analysed=analysis)
    bib_names = (
        sorted(selection.resources)
        if selection.resources
        else sorted(discover_bibliographies(root))
    )
    ignored_notes = _ignored_project_biber_configs(root, main)
    if not bib_names:
        return [
            Finding(
                _RULE,
                "No .bib files were selected for Biber datamodel validation.",
                severity="info",
                status="passed",
                evidence_kind=EvidenceKind.DIRECT,
            ),
            *ignored_notes,
        ]
    work.mkdir(parents=True, exist_ok=True)
    work_resolved = work.resolve()
    toolchain_dir = work_resolved / "toolchain"
    toolchain_dir.mkdir(parents=True, exist_ok=True)
    try:
        biber_cmd = await _resolve_biber_command(runner, toolchain_dir)
    except (ToolUnavailableError, PreparationError, OSError) as error:
        return [unavailable_finding(_RULE, error)]
    all_issues: list[dict[str, object]] = []
    validated_files: list[str] = []
    missing_files: list[str] = []
    for idx, name in enumerate(bib_names):
        src = root / name
        try:
            raw_bib = read_regular_file(src, MAX_SOURCE_BYTES, root=root)
        except OSError:
            missing_files.append(name)
            continue
        run_dir = work_resolved / f"bib-{idx}"
        run_dir.mkdir(parents=True, exist_ok=True)
        staged = run_dir / src.name
        staged.write_bytes(raw_bib)
        out_bib = run_dir / "validated.bib"
        argv = _biber_tool_argv(biber_cmd, staged, out_bib, run_dir, opts)
        try:
            result = await runner.run(argv, run_dir, run_dir)
        except (ToolUnavailableError, PreparationError, OSError) as error:
            return [unavailable_finding(_RULE, error)]
        if result.timed_out or result.output_limited or result.resource_exceeded is not None:
            return [
                unavailable_finding(
                    _RULE, PreparationError("Biber datamodel validation exceeded resource limits")
                )
            ]
        combined = f"{result.stdout}\n{result.stderr}"
        parsed = parse_biber_datamodel_output(combined)
        if result.returncode != 0 and not parsed:
            return [
                unavailable_finding(
                    _RULE,
                    PreparationError(
                        f"Biber datamodel validation failed on {name} "
                        f"(exit status {result.returncode})"
                    ),
                )
            ]
        validated_files.append(name)
        all_issues.extend({"path": name, **issue} for issue in parsed)
    if all_issues:
        primary = Finding(
            _RULE,
            f"Biber datamodel validation reported {len(all_issues)} issue(s) across "
            f"{len(validated_files)} .bib file(s).",
            severity="warning",
            status="failed",
            path=str(all_issues[0]["path"]),
            evidence_kind=EvidenceKind.DIRECT,
            incomplete=bool(missing_files),
            details={
                "issues": all_issues[:_MAX_WARNINGS],
                "total_issues": len(all_issues),
                "missing_files": missing_files,
            },
        )
        return [primary, *ignored_notes]
    if missing_files:
        primary = Finding(
            _RULE,
            f"Biber datamodel validation could not read {len(missing_files)} selected "
            f".bib file(s): {', '.join(missing_files)}.",
            severity="warning",
            status="inconclusive",
            incomplete=True,
            evidence_kind=EvidenceKind.DIRECT,
            details={"files": validated_files, "missing_files": missing_files},
        )
        return [primary, *ignored_notes]
    return [
        Finding(
            _RULE,
            f"Biber datamodel validation passed for {len(validated_files)} .bib file(s).",
            severity="info",
            status="passed",
            evidence_kind=EvidenceKind.DIRECT,
            details={"files": validated_files},
        ),
        *ignored_notes,
    ]
