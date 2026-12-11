"""Inspecting a project's sources without editing them: roots, dependencies and lint.

``discover_roots`` is the cheap preflight that finds literal document roots.
``analyze_sources`` and ``analyze_selected_sources`` build the literal dependency graph
(``source_graph``) and report its findings, the files the selected document reads, and
whether the graph is complete; ``lint_sources`` adds heuristic manuscript findings.
The graph is a lexical subset, not a TeX interpreter, so completeness means "nothing
the subset could not follow", not "nothing else is read". Planning a flat layout is
``flat_layout``.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

from ..core.file_safety import read_regular_file
from ..core.findings import EvidenceKind, Finding
from .analysed_source import AnalysedSource, reuse_or_analyse
from .comment_markers import MarkerCategory, marker_pattern
from .literal_text import LABEL_COMMANDS, REFERENCE_COMMANDS, reference_labels
from .project_files import project_files
from .source_file_commands import is_literal_text
from .source_findings import MAX_LISTED_LINES
from .source_graph import SourceGraph
from .source_loading import ParsedSource, SourceScans, document_roots
from .source_resolution import InstalledInputs
from .tex_commands import MANUSCRIPT_SUFFIXES, ROOT_SUFFIXES
from .tex_lexer import (
    MAX_SOURCE_BYTES,
    Command,
    ParseLimitExceeded,
    scan_source_commands,
)

# Active manuscript text is matched case-sensitively: lowercase "todo" or "xxx" can be
# ordinary words of the manuscript, unlike the capitalised markers.
_EDIT_MARKER = marker_pattern(
    MarkerCategory.EDIT_MARKER,
    MarkerCategory.TO_BE_DETERMINED,
    MarkerCategory.UNCERTAINTY_MARK,
    ignore_case=False,
)
# Ordinary formatting such as \textcolor is not an editing marker.
_EDIT_COMMANDS = frozenset(
    {
        "todo",
        "TODO",
        "hl",
        "added",
        "deleted",
        "replaced",
        "showframe",
        "linenumbers",
        "SetWatermarkText",
        "draftwatermark",
        # latexdiff markup commands
        "DIFadd",
        "DIFdel",
        "DIFaddbegin",
        "DIFdelbegin",
        "DIFmodbegin",
        "DIFaddFL",
        "DIFdelFL",
        "DIFaddtex",
        "DIFdeltex",
        # fixme / todonotes / changes / strikeout / placeholder / partial compilation
        "fxnote",
        "fxwarning",
        "fxerror",
        "fxfatal",
        "listoffixmes",
        "missingfigure",
        "listoftodos",
        "sout",
        "xout",
        "st",
        "lipsum",
        "blindtext",
        "Blindtext",
        "blinddocument",
        "chcomment",
        "listofchanges",
        "includeonly",
    }
)
# Review packages that leave visible markup unless disabled (fixme defaults to final and is
# only active when passed draft; todonotes is disabled only by the disable option).
_ACTIVE_REVIEW_PACKAGES = frozenset({"todonotes", "changes"})
_REVIEW_DISABLE_OPTIONS: dict[str, frozenset[str]] = {
    "todonotes": frozenset({"disable"}),
    "changes": frozenset({"final", "disable"}),
}
_DUMMY_FIGURE_PREFIXES = ("example-image", "example-grid-")


@dataclass(frozen=True, slots=True)
class SourceAnalysis:
    """What source inspection found for one project: roots, main file, findings, reads.

    Attributes:
        roots: The literal document roots.
        main: The selected main file, if any.
        findings: The findings of the graph and of lint.
        dependencies: The files the selected document reads.
        complete: Whether the graph of the selected document is complete.
    """

    roots: list[str]
    main: str | None
    findings: list[Finding] = field(default_factory=list)
    dependencies: set[str] = field(default_factory=set)
    # Completeness is bounded by the supported literal subset, not arbitrary TeX execution.
    complete: bool = False


def discover_roots(root: Path, *, scans: SourceScans | None = None) -> list[str]:
    r"""Find literal document roots, as :func:`document_roots` defines them.

    Oversized, linked and unreadable files are skipped. A file that is not valid UTF-8
    is read with its undecodable bytes replaced, only to find its commands: whether a
    file is the main file does not depend on its encoding, and the commands that decide
    it are ASCII. Full analysis still refuses such a file and reports it (TEX301), as it
    reports the other skipped sources. This preflight resolves only the literal
    ``\input`` and ``\include`` names between candidates and never chooses between
    several plausible entry points.

    Args:
        root: The project folder.
        scans: Optional scans shared with subsequent reads in the same job.

    Returns:
        The project-relative paths of the roots.
    """
    commands_by_name: dict[str, list[Command]] = {}
    for name, path in project_files(root).items():
        if path.suffix.lower() not in ROOT_SUFFIXES:
            continue
        try:
            raw = read_regular_file(path, MAX_SOURCE_BYTES)
            text = raw.decode("utf-8-sig", "replace")
            commands_by_name[name] = (
                scans.scan(path, text).commands if scans is not None else scan_source_commands(text)
            )
        except (OSError, ParseLimitExceeded):
            continue
    return document_roots(commands_by_name)


def _manuscript_sources(graph: SourceGraph) -> Iterator[tuple[str, ParsedSource]]:
    """Yield the sources lint reads: authored manuscript text, visited from a main if one is set.

    Yields:
        The project path and the parsed source of each file.
    """
    for name, source in graph.sources.items():
        if graph.main and name not in graph.visited:
            continue
        # Template internals are not authored manuscript text.
        if Path(name).suffix.lower() in MANUSCRIPT_SUFFIXES:
            yield name, source


def _package_edit_findings(name: str, command: Command) -> list[Finding]:
    r"""Report draft/demo graphics, mwe, or active review packages loaded via ``\usepackage``."""
    if command.name not in {"usepackage", "RequirePackage"} or not command.arguments:
        return []
    packages = [item.strip() for item in command.arguments[0].value.split(",") if item.strip()]
    options = {
        opt.split("=", 1)[0].strip().lower()
        for group in command.options
        for opt in group.value.split(",")
        if opt.strip()
    }
    findings: list[Finding] = []
    for pkg in packages:
        if pkg == "mwe":
            findings.append(
                Finding(
                    "source.edit_command",
                    "\\usepackage{mwe} loads placeholder example figures for drafts.",
                    path=name,
                    line=command.line,
                    evidence_kind=EvidenceKind.HEURISTIC,
                )
            )
        elif pkg in {"graphicx", "graphics"} and (bad := sorted(options & {"demo", "draft"})):
            findings.append(
                Finding(
                    "source.edit_command",
                    f"\\usepackage[{', '.join(bad)}]{{{pkg}}} replaces figures with "
                    "placeholder boxes.",
                    path=name,
                    line=command.line,
                    evidence_kind=EvidenceKind.HEURISTIC,
                )
            )
        elif pkg == "fixme" and "draft" in options:
            findings.append(
                Finding(
                    "source.edit_command",
                    "\\usepackage[draft]{fixme} is loaded in draft mode and may produce "
                    "visible editing markup.",
                    path=name,
                    line=command.line,
                    evidence_kind=EvidenceKind.HEURISTIC,
                )
            )
        elif pkg in _ACTIVE_REVIEW_PACKAGES and not (options & _REVIEW_DISABLE_OPTIONS[pkg]):
            findings.append(
                Finding(
                    "source.edit_command",
                    f"\\usepackage{{{pkg}}} is loaded without a disable/final option and may "
                    "produce visible editing markup.",
                    path=name,
                    line=command.line,
                    evidence_kind=EvidenceKind.HEURISTIC,
                )
            )
    return findings


def _dummy_figure_finding(name: str, command: Command) -> Finding | None:
    r"""Report ``\includegraphics`` referencing a TeX Live ``example-image*`` placeholder."""
    if command.name != "includegraphics" or not command.arguments:
        return None
    target = Path(command.arguments[0].value.strip()).stem.lower()
    if any(target == prefix or target.startswith(prefix) for prefix in _DUMMY_FIGURE_PREFIXES):
        return Finding(
            "source.edit_command",
            f"\\includegraphics{{{command.arguments[0].value.strip()}}} references a "
            "placeholder example image.",
            path=name,
            line=command.line,
            evidence_kind=EvidenceKind.HEURISTIC,
        )
    return None


def _edit_findings(name: str, source: ParsedSource) -> list[Finding]:
    """Report editing markers in the active text and commands that print editing markup.

    Args:
        name: The project path of the source.
        source: The parsed source.

    Returns:
        One heuristic finding per marker and per editing command.
    """
    findings = [
        Finding(
            "source.edit_marker",
            f"Possible unfinished editing or placeholder text: {match.group()!r}.",
            path=name,
            line=source.line_at(match.start()),
            evidence_kind=EvidenceKind.HEURISTIC,
        )
        for match in _EDIT_MARKER.finditer(source.masked)
    ]
    for command in source.commands:
        if command.name in _EDIT_COMMANDS:
            findings.append(
                Finding(
                    "source.edit_command",
                    f"\\{command.name} may produce visible editing markup or layout diagnostics.",
                    path=name,
                    line=command.line,
                    evidence_kind=EvidenceKind.HEURISTIC,
                )
            )
        findings.extend(_package_edit_findings(name, command))
        if (dummy := _dummy_figure_finding(name, command)) is not None:
            findings.append(dummy)
    return findings


def _defined_labels(source: ParsedSource) -> list[tuple[str, int]]:
    """List the literal labels a source defines, with their lines."""
    labels = []
    for command in source.commands:
        if command.name in LABEL_COMMANDS and command.arguments:
            value = command.arguments[0].value.strip()
            if is_literal_text(value):
                labels.append((value, command.line))
    return labels


def _referenced_labels(source: ParsedSource) -> list[tuple[str, int]]:
    r"""List the literal labels a source refers to, with their lines.

    cleveref and zref-clever lists name each label, and ``\crefrange`` its two ends.
    """
    references = []
    for command in source.commands:
        if command.name in REFERENCE_COMMANDS:
            references.extend(
                (argument.value, command.line)
                for argument in reference_labels(command)
                if is_literal_text(argument.value)
            )
    return references


def _duplicate_label_findings(labels: dict[str, list[tuple[str, int]]]) -> list[Finding]:
    """Report every definition of a label that is defined more than once.

    Args:
        labels: The path and line of each definition, by label.

    Returns:
        One finding per definition. When the location list is bounded, each finding
        keeps its own path and line, a sample of locations and the full count.
    """
    findings: list[Finding] = []
    for label, locations in labels.items():
        if len(locations) < 2:
            continue
        sample = locations[:MAX_LISTED_LINES]
        truncated = len(sample) < len(locations)
        for name, line in locations:
            details: dict[str, object] = {
                "label": label,
                "locations": [
                    {"path": path, "line": location_line} for path, location_line in sample
                ],
            }
            if truncated:
                details["location_count"] = len(locations)
            findings.append(
                Finding(
                    "source.duplicate_label",
                    f"Label {label!r} has multiple definitions in the source graph.",
                    path=name,
                    line=line,
                    evidence_kind=EvidenceKind.HEURISTIC,
                    incomplete=truncated,
                    details=details,
                )
            )
    return findings


def lint_sources(graph: SourceGraph) -> list[Finding]:
    """Find heuristic manuscript issues: editing markers, duplicate labels, unresolved references.

    With a selected main file, only sources visited from it are checked. Labels and
    references belong to one document, so without a main file they are not checked: a
    project with several documents, such as a paper and its marked-up revision, would
    otherwise see each label defined twice and resolve references against other documents.
    """
    findings: list[Finding] = []
    labels: dict[str, list[tuple[str, int]]] = defaultdict(list)
    references: list[tuple[str, str, int]] = []
    for name, source in _manuscript_sources(graph):
        findings.extend(_edit_findings(name, source))
        if graph.main is None:
            continue
        for label, line in _defined_labels(source):
            labels[label].append((name, line))
        references.extend((label, name, line) for label, line in _referenced_labels(source))
    findings.extend(_duplicate_label_findings(labels))
    findings.extend(
        Finding(
            "source.unresolved_reference",
            f"Reference {label!r} has no definition in the inspected source graph.",
            path=name,
            line=line,
            evidence_kind=EvidenceKind.HEURISTIC,
            suggestion="Confirm with compilation; dynamic labels are not interpreted.",
            details={"label": label},
        )
        for label, name, line in references
        if label not in labels
    )
    return findings


def analyze_sources(
    root: Path,
    main: str | None = None,
    *,
    analysed: AnalysedSource | None = None,
    installed: InstalledInputs | None = None,
) -> SourceAnalysis:
    """Inspect a selected root and report literal dependencies without editing files.

    The result holds copies of the graph's roots and dependencies, so a shared graph
    stays unchanged by whoever edits them. Uncertainties in files outside the selected
    document's graph are left out.

    Args:
        root: The project folder.
        main: The selected main file, if any.
        analysed: Shares the source analysis of the same root and main file with other
            checks; without one the graph is built here.
        installed: What the TeX installation said about bare input names and bundled
            classes, or ``None`` when it was not asked (or when ``analysed`` carries it).

    Returns:
        The analysis; it is complete when the main file was visited, no uncertainty
        within its graph remains and no finding is an error.
    """
    graph = (
        reuse_or_analyse(root, main, analysed)
        if installed is None
        else reuse_or_analyse(root, main, analysed, installed=installed)
    ).graph
    return _analysis(graph)


def analyze_selected_sources(
    root: Path, main: str, *, installed: InstalledInputs | None = None
) -> SourceAnalysis:
    """Inspect only sources reached from an explicit main, leaving other sources unread.

    Dependencies and completeness describe the supported literal subset. Runtime
    input evidence and isolated rebuild verification remain necessary for packaging.

    Args:
        root: The project folder.
        main: The explicit main file.
        installed: What the TeX installation said about bare input names and bundled
            classes, or ``None``.

    Returns:
        The analysis; it is complete when the main file was visited, the graph has no
        uncertainty and no finding is an error.
    """
    return _analysis(SourceGraph.build(root, main, scope="selected", installed=installed))


def _analysis(graph: SourceGraph) -> SourceAnalysis:
    """Keep uncertainties reached by the walk, including sources it failed to parse.

    Project-wide root discovery can encounter failures unrelated to the selected
    document. A dependency alone does not establish that its contents are TeX source.
    """
    outside = {
        id(item)
        for item in graph.uncertainties
        if graph.main is not None and item.path is not None and item.path not in graph.reached
    }
    findings = [
        *(item for item in graph.findings if id(item) not in outside),
        *lint_sources(graph),
    ]
    return SourceAnalysis(
        list(graph.roots),
        graph.main,
        findings,
        set(graph.dependencies),
        complete=graph.main in graph.visited
        and all(id(item) in outside for item in graph.uncertainties)
        and not any(finding.severity == "error" for finding in findings),
    )
