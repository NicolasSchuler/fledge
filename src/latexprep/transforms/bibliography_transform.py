"""Explicit, atomic bibliography proposals for a supported literal source graph.

This module owns the settings that select the operations (``BibliographyTransformOptions``),
the fixed order in which the selected operations run, and the assembly of their result
into one ``BibliographyProposal``. The operations themselves are in ``bibliography_edits``
(.bib files only) and ``bibliography_keys`` (keys and pruning, which read the
manuscript's citations). DOI-prefix normalization is a separate, narrowly scoped
proposal over the integrity-checked files.

No input is written. Values, string definitions and comments are preserved unless
the caller explicitly selects their field/entry for removal or supplies a guarded
replacement. A merge means discard the named donor and retain the named target;
it never guesses work identity or combines metadata.
"""

from __future__ import annotations

from collections.abc import Callable, Collection
from dataclasses import dataclass, field
from pathlib import Path

from ..checks.bibliography.integrity import inspect_bibliography_integrity
from ..core.cancellation import cancellation_point
from ..core.findings import Finding
from ..core.options.bibliography_transform_options import (
    BibliographyTransformOptions as BibliographyTransformOptions,
)
from ..core.options.bibliography_transform_options import (
    FieldEdit as FieldEdit,
)
from ..core.report import Change, ChangeKind
from ..core.text_edits import TextEdit, apply_text_edits, unified_diff_text, with_bom
from ..tex.bibliography_files import BibliographyBudget, read_declared_bibliographies
from ..tex.bibtex_syntax import (
    MAX_BIB_ENTRIES,
    MAX_RESOURCE_FILES,
    MAX_RESOURCES_TOTAL_BYTES,
    BibDocument,
    read_doi,
)
from ..tex.citation_graph import (
    CitationGraph,
    build_citation_graph,
    graph_failures,
    require_directory,
)
from ..tex.expanded_document import reachable_sources
from ..tex.source_graph import SourceGraph
from ..tex.source_resolution import InstalledInputs
from ._edits import (
    edit_fields,
    format_entries,
    order_entries,
    remove_selected_fields,
)
from ._keys import map_keys, prune_unreachable
from ._proposal import BibliographyProposal, ProposalBlocked, require_valid

# Operations in rule-catalogue order (BIB201-BIB206). A failure before any step
# runs, such as graph selection or reading, is reported under the first requested one.
_CATALOGUE_ORDER = (
    "format_entries",
    "remove_fields",
    "cited_only",
    "key_mapping",
    "field_edits",
    "order_entries",
)

_DEFAULT_OPTIONS = BibliographyTransformOptions()


def _read_documents(root: Path, names: set[str]) -> dict[str, BibDocument]:
    """Read the declared resources; any file that is unusable, or unparsable, blocks.

    Args:
        root: The project directory the names are relative to.
        names: The project-relative names of the declared resources.

    Returns:
        The parsed documents by relative path.

    Raises:
        ProposalBlocked: A file cannot be read, a byte, file or entry limit is reached,
            a document uses bare carriage-return line endings, or a document does not
            parse completely.
    """
    budget = BibliographyBudget(
        max_total_bytes=MAX_RESOURCES_TOTAL_BYTES,
        max_files=MAX_RESOURCE_FILES,
        max_records=MAX_BIB_ENTRIES,
    )
    load = read_declared_bibliographies(root, names, budget)
    if load.problems:
        problem = load.problems[0]
        raise ProposalBlocked(f"{problem.message}.", path=problem.name)
    documents: dict[str, BibDocument] = {}
    for document in load.documents:
        if "\r" in document.text.replace("\r\n", ""):
            raise ProposalBlocked(
                f"{document.path} uses bare carriage-return line endings, which are not supported.",
                path=document.path,
            )
        documents[document.path] = require_valid(document)
    return documents


@dataclass(slots=True)
class _ProposalState:
    """The state that the selected operations transform in turn.

    Attributes:
        inspection: The source graph of the manuscript.
        graph: The citations of the selected sources.
        documents: The parsed .bib documents by relative path.
        options: The selected operations and their requests.
        originals: The text of each document as read, by relative path, to tell
            afterwards which ones changed.
        mapping: The key changes the key mapping applied.
        sources: The TeX sources the key mapping rewrote, by relative path, as stored in
            their files.
    """

    inspection: SourceGraph
    graph: CitationGraph
    documents: dict[str, BibDocument]
    options: BibliographyTransformOptions
    originals: dict[str, str]
    mapping: dict[str, str] = field(default_factory=dict)
    sources: dict[str, str] = field(default_factory=dict)
    observed_citations: Collection[str] | None = None
    observed_nocite_all: bool = False


def _open_proposal(
    root: Path,
    main: str | None,
    options: BibliographyTransformOptions,
    *,
    installed: InstalledInputs | None = None,
    observed_citations: Collection[str] | None = None,
    observed_nocite_all: bool = False,
) -> _ProposalState:
    """Select the manuscript and read its resources, or block with the reason.

    Args:
        root: The project directory.
        main: The main source to select, if given.
        options: The selected operations and their requests.
        installed: What the TeX installation said about bare input names, or ``None``.
        observed_citations: TeX-expanded citation keys from fresh build controls, if available.
        observed_nocite_all: Whether fresh build controls recorded nocite-all (``*``).

    Returns:
        The state before any operation runs.

    Raises:
        ProposalBlocked: No readable main source with supported literal bibliography
            resources is selected, the selected sources are incomplete, or a resource
            cannot be read.
    """
    inspection = SourceGraph.build(root, main, installed=installed)
    graph = build_citation_graph(inspection)
    scope_errors = graph_failures(inspection, reachable_sources(inspection))
    if inspection.main is None or not graph.resources or scope_errors:
        raise ProposalBlocked(
            scope_errors[0].message
            if scope_errors
            else "Select a readable main source with supported literal bibliography resources.",
            path=scope_errors[0].path if scope_errors else None,
        )
    documents = _read_documents(root, graph.resources)
    originals = {path: document.file_text for path, document in documents.items()}
    return _ProposalState(
        inspection,
        graph,
        documents,
        options,
        originals,
        observed_citations=observed_citations,
        observed_nocite_all=observed_nocite_all,
    )


def _apply_field_edits(state: _ProposalState) -> str:
    """Apply the guarded field edits and describe the result."""
    count = edit_fields(state.documents, state.options.field_edits, state.options.merge_keys)
    return f"Reviewed metadata edits change {count} resource(s)."


def _apply_field_removal(state: _ProposalState) -> str:
    """Remove selected (and optional manager bloat) fields and describe the result."""
    count = remove_selected_fields(
        state.documents,
        state.options.remove_fields,
        strip_manager_fields=state.options.strip_manager_fields,
    )
    return f"Proposed removal of {count} explicitly selected field(s)."


def _apply_key_mapping(state: _ProposalState) -> str:
    """Apply the key renames and merges, keep the map and sources, and describe the result."""
    options = state.options
    result = map_keys(
        state.inspection, state.graph, state.documents, options.key_renames, options.merge_keys
    )
    state.mapping, state.sources = result.mapping, result.sources
    return (
        f"Reviewed key mapping updates {result.citations_updated} literal citation(s); "
        f"{len(options.merge_keys)} donor entry/entries are removed."
    )


def _apply_pruning(state: _ProposalState) -> str:
    """Remove the entries that no mapped citation reaches and describe the result."""
    count = prune_unreachable(
        state.inspection,
        state.graph,
        state.documents,
        state.mapping,
        observed_citations=state.observed_citations,
        observed_nocite_all=state.observed_nocite_all,
    )
    return (
        f"Proposed removal of {count} unreachable entry/entries; "
        "nocite, relationships and all string declarations are retained."
    )


def _apply_ordering(state: _ProposalState) -> str:
    """Sort each document's entries by key and describe the result."""
    return f"Literal key ordering changes {order_entries(state.documents)} resource(s)."


def _apply_formatting(state: _ProposalState) -> str:
    """Give the entries a lossless field layout and describe the result."""
    return f"Lossless field layout changes {format_entries(state.documents)} resource(s)."


# Execution order of the selected operations, each named after the option that selects
# it. Field edits and removals address the original keys before key mapping renames
# them; pruning resolves mapped citations; ordering and layout come last.
_STEPS: tuple[tuple[str, Callable[[_ProposalState], str]], ...] = (
    ("field_edits", _apply_field_edits),
    ("remove_fields", _apply_field_removal),
    ("key_mapping", _apply_key_mapping),
    ("cited_only", _apply_pruning),
    ("order_entries", _apply_ordering),
    ("format_entries", _apply_formatting),
)


def _passed(operation: str, message: str) -> Finding:
    """Build the passed ``bibliography.<operation>`` finding that reports ``message``."""
    return Finding(f"bibliography.{operation}", message, severity="info", status="passed")


def _refusal(operation: str, error: ProposalBlocked) -> BibliographyProposal:
    """Build a proposal with no file, no change, and one finding: a partial plan is never exposed.

    Args:
        operation: The operation the finding is reported under.
        error: The block whose message, status and location the finding takes.

    Returns:
        The refused proposal.
    """
    finding = Finding(
        f"bibliography.{operation}",
        str(error),
        severity="error",
        status=error.status,
        path=error.path,
        line=error.line,
        suggestion=(
            "Resolve this condition and repeat the complete bibliography proposal; "
            "no requested transformation was returned."
        ),
    )
    return BibliographyProposal({}, [], [finding])


def _assemble(state: _ProposalState, findings: list[Finding]) -> BibliographyProposal:
    """Collect the changed files with a unified diff each, from the state after every step ran.

    Args:
        state: The state after every selected step ran.
        findings: The finding of each step.

    Returns:
        The changed .bib files and rewritten sources, a diff for each, and ``findings``.
    """
    after = {
        path: document.file_text
        for path, document in state.documents.items()
        if document.file_text != state.originals[path]
    }
    after.update(state.sources)
    before = dict(state.originals)
    for path in state.sources:
        source = state.inspection.sources[path]
        before[path] = with_bom(source.text, bom=source.bom)
    changes = [
        Change(
            path,
            kind=ChangeKind.BIBLIOGRAPHY_TRANSFORM,
            reason="Apply the explicitly selected bibliography edits.",
            diff=unified_diff_text(path, before[path], after[path]),
        )
        for path in sorted(after)
    ]
    return BibliographyProposal(
        {path: text.encode("utf-8") for path, text in after.items()}, changes, findings
    )


def _operation_selected(options: BibliographyTransformOptions, operation: str) -> bool:
    """Return whether ``operation`` is selected by ``options``."""
    if operation == "remove_fields":
        return bool(options.remove_fields or options.strip_manager_fields)
    return bool(getattr(options, operation))


def plan_bibliography(
    root: Path,
    main: str | None = None,
    options: BibliographyTransformOptions = _DEFAULT_OPTIONS,
    *,
    installed: InstalledInputs | None = None,
    observed_citations: Collection[str] | None = None,
    observed_nocite_all: bool = False,
) -> BibliographyProposal:
    r"""Return an all-or-nothing proposal for declared resources and literal uses.

    Only selected resources are considered. All-root transformations, dynamic
    citation execution, filtered bibliographies and inline-key rewrites are not
    supported (except that ``observed_citations`` from fresh build control files can
    supply TeX-expanded citation keys for safe ``cited_only`` pruning). Callers apply
    returned bytes only to their isolated working copy. A failure before any step runs,
    such as graph selection or reading, is reported under the first requested operation.

    Args:
        root: The project directory.
        main: The main source to select, if given.
        options: The selected operations and their requests.
        installed: What the TeX installation said about bare input names, or ``None``.
        observed_citations: TeX-expanded citation keys from fresh build ``.aux`` / ``.bcf``
            control files, when available.
        observed_nocite_all: Whether fresh build control files recorded ``\\nocite{*}``.

    Returns:
        The changed files, a diff for each and one passed finding per selected
        operation; or, when an operation is blocked, no file, no change and one finding
        that says why. With no operation selected the proposal is empty.

    Raises:
        PreparationError: An operation is selected and ``root`` is not a directory.
    """
    requested = [op for op in _CATALOGUE_ORDER if _operation_selected(options, op)]
    if not requested:
        return BibliographyProposal({}, [], [])
    require_directory(root, "Bibliography input")
    try:
        state = _open_proposal(
            root,
            main,
            options,
            installed=installed,
            observed_citations=observed_citations,
            observed_nocite_all=observed_nocite_all,
        )
    except ProposalBlocked as error:
        return _refusal(requested[0], error)
    findings: list[Finding] = []
    for operation, step in _STEPS:
        if not _operation_selected(options, operation):
            continue
        try:
            findings.append(_passed(operation, step(state)))
        except ProposalBlocked as error:
            return _refusal(operation, error)
    return _assemble(state, findings)


def normalize_dois(
    root: Path, main: str | None = None, *, installed: InstalledInputs | None = None
) -> BibliographyProposal:
    """Propose literal DOI prefix removal; callers explicitly select and apply it.

    Invalid files, files with bytes that are not UTF-8 and repeated DOI fields are left
    unchanged.

    Args:
        root: The project directory.
        main: The main source that narrows the inspected and proposed files exactly as
            it does for
            :func:`~latexprep.checks.bibliography.integrity.check_bibliography_integrity`.
        installed: What the TeX installation said about bare input and style names, or
            ``None``.

    Returns:
        Only the changed files, keyed by their relative POSIX path, with visible
        unified diffs, and the findings of
        :func:`~latexprep.checks.bibliography.integrity.check_bibliography_integrity`.

    Raises:
        PreparationError: ``root`` is not a directory.
    """
    documents, findings = inspect_bibliography_integrity(root, main, installed=installed)
    proposed: dict[str, bytes] = {}
    changes: list[Change] = []
    for document in documents:
        cancellation_point()
        if not document.valid or document.foreign_bytes:
            continue
        edits: list[TextEdit] = []
        for entry in document.entries:
            doi_fields = entry.fields_named("doi")
            if len(doi_fields) != 1:
                continue
            span = read_doi(doi_fields[0]).prefix_span
            if span is not None:
                edits.append(TextEdit(*span, ""))
        if not edits:
            continue
        updated = with_bom(apply_text_edits(document.text, edits), bom=document.bom)
        proposed[document.path] = updated.encode("utf-8")
        changes.append(
            Change(
                document.path,
                kind=ChangeKind.NORMALIZE_DOI,
                reason=f"Remove supported prefixes from {len(edits)} literal DOI field(s).",
                diff=unified_diff_text(document.path, document.file_text, updated),
            )
        )
    return BibliographyProposal(proposed, changes, findings)
