"""Literal citations, bibliography declarations and styles of one selected manuscript.

This module owns what the TeX side says: which keys the selected sources cite, which
bibliography resources and BibTeX styles they declare, and which constructs make that
evidence incomplete (``Uncertainty``). It is shared by bibliography checks,
transformations, generated-bibliography (.bbl) checks and online lookups. Only the
bounded literal source graph is read: TeX is not executed, macros are not expanded,
and a bibliography backend's inheritance, filters and reference sections are not
applied. Constructs outside that subset become uncertainties instead of evidence.
What the .bib files say about themselves lives in ``bibliography_index``.
"""

from __future__ import annotations

import functools
import re
from bisect import bisect_left
from collections import defaultdict
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass, field, replace
from itertools import pairwise
from pathlib import Path, PurePosixPath
from typing import NamedTuple

from ..core.cancellation import cancellation_point
from ..core.errors import PreparationError
from ..core.file_safety import read_regular_file
from ..core.findings import Finding
from ..core.options.bibliography_options import KEY_LIST_FIELDS as KEY_LIST_FIELDS
from .analysed_source import AnalysedSource, reuse_or_analyse
from .expanded_document import commands_before_end, package_code_sources, reachable_sources
from .literal_text import PACKAGE_COMMANDS, first_argument_names
from .source_file_commands import (
    BIBLIOGRAPHY_RESOURCE_COMMANDS,
)
from .source_findings import can_hide_citations
from .source_graph import (
    INCOMPLETE_GRAPH_RULES,
    ROOT_AMBIGUOUS_RULE,
    ROOT_MISSING_RULE,
    ArgumentLocation,
    SourceGraph,
)
from .source_loading import ParsedSource
from .tex_commands import (
    ARGUMENT_SPECIFICATION_DEFINITIONS,
    CITATION_COMMANDS,
    CITATION_STYLE_COMMANDS,
    COMMAND_DEFINITION_COMMANDS,
    MULTICITE_COMMANDS,
    PRIMITIVE_DEFINITION_COMMANDS,
)
from .tex_lexer import Argument, Command, split_argument_items
from .tex_spans import (
    MacroDefinition,
    conditional_spans,
    defined_names,
    definition_spans,
    in_conditional,
    in_half_open_span,
    macro_definitions,
    runs_in_place,
)

_RESOURCE_COMMANDS = BIBLIOGRAPHY_RESOURCE_COMMANDS
# Entry fields that inherit metadata or refer to a parent entry.
INHERITANCE_FIELDS = frozenset({"crossref", "xref", "xdata"})
# Entry fields that name other entries' keys.
RELATIONSHIP_FIELDS = INHERITANCE_FIELDS | {"related", "entryset"}
_MAX_LISTED_UNCERTAINTIES = 32
# A multicite command with this many arguments and options together goes beyond what the
# lexical scan reads reliably.
_MULTICITE_LEXICAL_LIMIT = 6
_DEFINITIONS = COMMAND_DEFINITION_COMMANDS | PRIMITIVE_DEFINITION_COMMANDS
# Expansion, category codes and bibliography-backend declarations can reach any
# citation; no lexical argument inspection bounds what they may later execute.
_EXECUTION = frozenset(
    {
        "csname",
        "catcode",
        "directlua",
        "DeclareCiteCommand",
        "DeclareMultiCiteCommand",
        "DeclareSourcemap",
        "DeclareStyleSourcemap",
        "DeclareDatamodelEntryfields",
    }
)
_DYNAMIC = _DEFINITIONS | _EXECUTION
# Substrings that make a command name or a definition body citation-relevant. A
# plain \newcommand{\R}{\mathbb{R}} cannot influence bibliography evidence.
_BIBLIOGRAPHY_MARKERS = ("bibitem", "addbibresource", "bibliography")
_CITATION_MARKERS = ("cite", *_BIBLIOGRAPHY_MARKERS)
_FILTERS = frozenset(
    {
        "defbibfilter",
        "defbibcheck",
        "DeclareBibliographyCategory",
        "addtocategory",
        "DeclareEntrySet",
        "includeonly",
        "refsection",
        "refsegment",
    }
)
# Source findings that leave no selected document; each is a blocking error.
_ROOT_FAILURES = frozenset({ROOT_AMBIGUOUS_RULE, ROOT_MISSING_RULE, "source.main_invalid"})
# The uncertainty of a graph without a selected main source; reports name its cause by it.
NO_MAIN_SOURCE = "A unique readable main source could not be selected"


@dataclass(frozen=True, slots=True)
class Uncertainty:
    """Why evidence is incomplete; ``already_reported`` marks a restated source error.

    A blocking source error is reported by the source checks themselves, so a
    bibliography summary whose only uncertainty restates it can be collapsed.

    Attributes:
        message: What makes the evidence incomplete.
        already_reported: Whether the message restates a blocking source error.
        citation_expansion: Whether observed citation keys alone resolve the gap.
    """

    message: str
    already_reported: bool = False
    citation_expansion: bool = False


# Routine package machinery says nothing about the manuscript's citations. Observed
# keys can resolve missing citation expansions, but never resource or backend behavior.
_DEFINITION_GAP = Uncertainty(
    "a macro definition of citation markup is not expanded", citation_expansion=True
)
_RESOURCE_DEFINITION_GAP = Uncertainty("a macro definition of bibliography markup is not expanded")
_EXECUTION_GAP = Uncertainty("macro or category-code execution is not expanded")
_ENDINPUT_GAP = Uncertainty("endinput token buffering is unverified")
_PACKAGE_MACHINERY_GAPS = frozenset(
    {_DEFINITION_GAP, _RESOURCE_DEFINITION_GAP, _EXECUTION_GAP, _ENDINPUT_GAP}
)


def bounded_uncertainties(items: Iterable[Uncertainty]) -> list[Uncertainty]:
    """Merge uncertainties into distinct messages in sorted order, up to a listing limit.

    A message is already reported when any of its occurrences is. Observed citations
    can clear a group only when they resolve every occurrence. Keep unresolved gaps
    visible ahead of citation-only gaps when the sample is truncated.

    Args:
        items: The uncertainties to merge.

    Returns:
        The distinct uncertainties sorted by message, with those beyond the listing limit
        replaced by one that counts them.
    """
    reported: dict[str, Uncertainty] = {}
    for item in items:
        previous = reported.get(item.message)
        if previous is not None:
            item = Uncertainty(
                item.message,
                already_reported=previous.already_reported or item.already_reported,
                citation_expansion=previous.citation_expansion and item.citation_expansion,
            )
        reported[item.message] = item
    unique = [reported[message] for message in sorted(reported)]
    if len(unique) > _MAX_LISTED_UNCERTAINTIES:
        unique.sort(key=lambda item: item.citation_expansion)
        omitted = unique[_MAX_LISTED_UNCERTAINTIES:]
        return [
            *sorted(unique[:_MAX_LISTED_UNCERTAINTIES], key=lambda item: item.message),
            Uncertainty(
                f"{len(omitted)} further uncertainties omitted",
                citation_expansion=all(item.citation_expansion for item in omitted),
            ),
        ]
    return unique


def uncertainty_messages(items: Iterable[Uncertainty]) -> list[str]:
    """List the messages of the uncertainties."""
    return [item.message for item in items]


class Citation(NamedTuple):
    """One literal citation key and the source line that cites it.

    Attributes:
        key: The cited key.
        path: The source that cites it.
        line: The line of the citation.
    """

    key: str
    path: str
    line: int


@dataclass(slots=True)
class CitationGraph:
    """Literal citation evidence of one selected main source.

    Attributes:
        main: The selected main source, if any.
        resources: The bibliography resources the selected sources declare.
        citations: The literal citations.
        inline_keys: The keys that ``bibitem`` commands in the sources define rather than
            a bibliography resource.
        nocite_all: Whether a ``nocite`` of ``*`` cites every entry.
        uncertainties: The gaps in the citation evidence itself.
        unused_uncertainties: Further gaps that only weaken claims that an entry is
            unused.
        uses_biblatex: Whether a selected source declares a biblatex resource or
            package.
    """

    main: str | None
    resources: set[str] = field(default_factory=set)
    citations: list[Citation] = field(default_factory=list)
    inline_keys: set[str] = field(default_factory=set)
    nocite_all: bool = False
    uncertainties: list[Uncertainty] = field(default_factory=list)
    unused_uncertainties: list[Uncertainty] = field(default_factory=list)
    uses_biblatex: bool = False

    @property
    def reasons(self) -> list[str]:
        """The messages of ``uncertainties``."""
        return uncertainty_messages(self.uncertainties)

    @property
    def uncertainties_after_observation(self) -> list[Uncertainty]:
        """Return the citation gaps that persist after observing expanded keys in a build.

        Key evidence resolves citation expansion alone. Resource and backend gaps
        remain, as do the separate print filters in ``unused_uncertainties``.
        """
        return [gap for gap in self.uncertainties if not gap.citation_expansion]

    @property
    def unused_reasons(self) -> list[str]:
        """The messages of ``unused_uncertainties``."""
        return uncertainty_messages(self.unused_uncertainties)


def resource_declarations(
    inspection: SourceGraph, selected: set[str], *, inspected_bbl: str | None = None
) -> tuple[set[str], list[str]]:
    """Resolve literal bibliography resource declarations in the selected sources.

    Args:
        inspection: The source graph of the manuscript.
        selected: The selected sources, by relative path.
        inspected_bbl: The shipped .bbl whose keys this check reads directly, if any.

    Returns:
        The resolved resources, and a reason for each declaration that could not be
        resolved. A resource that BibTeX reads from the TeX installation, such as
        ``IEEEabrv.bib``, is resolved but not a project resource (``installed_resources``).
    """
    resources: set[str] = set()
    reasons: list[str] = []
    installed = _installed_resource_keys(inspection)
    for name in sorted(selected):
        cancellation_point()
        for command in commands_before_end(inspection.sources[name]):
            if command.name not in _RESOURCE_COMMANDS or not command.arguments:
                continue
            for argument in split_argument_items(
                command.arguments[0], comma_separated=command.name == "bibliography"
            ):
                target = inspection.references.get(
                    ArgumentLocation(name, argument.start, argument.end)
                )
                if target and target[1] in _RESOURCE_COMMANDS:
                    resources.add(target[0])
                elif reason := _unread_resource_reason(
                    inspection, installed, (name, command.start, argument.value), inspected_bbl
                ):
                    reasons.append(f"{name}:{command.line}: {reason}")
    return resources, reasons


def _unread_resource_reason(
    inspection: SourceGraph,
    installed: dict[tuple[str, int, str], str],
    key: tuple[str, int, str],
    inspected_bbl: str | None,
) -> str | None:
    """Say why the entries of a bibliography resource that no project file holds are unknown.

    Args:
        inspection: The source graph of the manuscript.
        installed: The installation path of each resource found there, by its argument.
        key: The file, command offset and name of the resource's argument.
        inspected_bbl: The shipped .bbl whose keys this check reads directly, if any.

    Returns:
        The reason, or ``None`` for an installation file that holds only ``@string``
        abbreviations, which hides no entry.
    """
    if (shipped := inspection.shipped_bibliographies.get(key)) is not None:
        if shipped == inspected_bbl:
            return None
        database = key[2] if key[2].endswith(".bib") else key[2] + ".bib"
        return (
            f"{database} is not in the project; the build reads the shipped "
            f"{shipped}, whose entries are not inspected"
        )
    if key in installed:
        if _string_definitions_only(installed[key]):
            return None
        return (
            f"{PurePosixPath(installed[key]).name} from the TeX installation holds entries "
            "that are not inspected"
        )
    return "bibliography resource could not be resolved"


# An entry or other record that is not an @string, @comment or @preamble declaration.
_ENTRY_RECORD = re.compile(rb"@[ \t]*(?!string\b|comment\b|preamble\b)[A-Za-z]", re.IGNORECASE)
_MAX_INSTALLED_BIB_BYTES = 16 * 1024 * 1024


@functools.lru_cache(maxsize=32)
def _string_definitions_only(path: str) -> bool:
    """Return whether an installation .bib file holds only abbreviations, as IEEEabrv.bib does.

    Its entries are not inspected, so a citation of one stays uncertain; a file that
    cannot be read is treated as holding entries.
    """
    try:
        data = read_regular_file(Path(path), _MAX_INSTALLED_BIB_BYTES)
    except OSError:
        return False
    return _ENTRY_RECORD.search(data) is None


def _installed_resource_keys(inspection: SourceGraph) -> dict[tuple[str, int, str], str]:
    """Return the installation path of each bibliography resource found there, by its argument.

    Args:
        inspection: The source graph of the manuscript.

    Returns:
        The path, keyed by the file, command offset and name of each reference.
    """
    return {
        (item.path, item.command.start, item.reference): item.installed
        for item in inspection.system_references
        if item.command.name in _RESOURCE_COMMANDS and item.installed is not None
    }


def installed_resources(inspection: SourceGraph, selected: set[str]) -> list[str]:
    """Return the installation paths of the selected sources' bibliography resources.

    Args:
        inspection: The source graph of the manuscript.
        selected: The selected sources, by relative path.

    Returns:
        The distinct paths in source order.
    """
    keys = _installed_resource_keys(inspection)
    return list(dict.fromkeys(path for key, path in keys.items() if key[0] in selected))


class StyleReference(NamedTuple):
    r"""A ``\bibliographystyle`` name and the project .bst file it resolved to, if any.

    Attributes:
        name: The style name, without surrounding white space.
        local_file: The project .bst file it resolved to, or ``None``.
    """

    name: str
    local_file: str | None


class BibliographySelection(NamedTuple):
    """What one selected main source declares about its bibliography.

    Attributes:
        resources: The declared bibliography resources; ``None`` when the whole tree is in
            scope.
        styles: The named BibTeX styles; ``None`` when no selected document could be read, so
            the BibTeX style in use is unknown.
        installed: The installation paths of declared resources that the TeX installation
            provides, such as IEEE's ``IEEEabrv.bib``.
    """

    resources: set[str] | None
    styles: list[StyleReference] | None
    installed: tuple[str, ...] = ()


def bibliography_styles(inspection: SourceGraph, selected: set[str]) -> list[StyleReference]:
    """List the BibTeX styles named by the selected sources, in source order.

    Args:
        inspection: The source graph of the manuscript.
        selected: The selected sources, by relative path.

    Returns:
        A reference for each style command, with the project .bst file it resolved to.
    """
    styles: list[StyleReference] = []
    for name in sorted(selected):
        cancellation_point()
        for command in commands_before_end(inspection.sources[name]):
            if command.name != "bibliographystyle" or not command.arguments:
                continue
            argument = command.arguments[0]
            target = inspection.references.get(ArgumentLocation(name, argument.start, argument.end))
            local = target[0] if target and target[1] == "bibliographystyle" else None
            styles.append(StyleReference(argument.value.strip(), local))
    return styles


def _declares_biblatex(command: Command) -> bool:
    """Recognize a resource declaration or package import that indicates biblatex."""
    return command.name == "addbibresource" or (
        command.name in PACKAGE_COMMANDS and "biblatex" in (first_argument_names(command) or [])
    )


def uses_biblatex(graph: SourceGraph, selected: set[str]) -> bool:
    """Return whether a selected source declares an ``addbibresource`` or loads biblatex.

    Args:
        graph: The literal source graph.
        selected: The selected sources to search.

    Returns:
        ``True`` when the document uses biblatex.
    """
    return any(
        _declares_biblatex(command)
        for name in selected
        for command in commands_before_end(graph.sources[name])
    )


def selected_bibliography(
    root: Path, main: str | None, *, analysed: AnalysedSource | None = None
) -> BibliographySelection:
    """Find the resources and styles that one selected literal graph declares.

    An unselectable main source or a declaration that cannot be resolved keeps the
    documented whole-tree scope instead of silently narrowing the inspected files.

    Args:
        root: The project directory.
        main: The main source, relative to ``root``, or ``None`` when none is selected.
        analysed: A source analysis of the same root and main file shared with other
            checks; without one the graph is built here.

    Returns:
        The declared resources and styles; ``None`` where unavailable.
    """
    if main is None:
        return BibliographySelection(None, None)
    inspection = reuse_or_analyse(root, main, analysed).graph
    if inspection.main is None:
        return BibliographySelection(None, None)
    selected = reachable_sources(inspection)
    resources, _ = resource_declarations(inspection, selected)
    return BibliographySelection(
        resources or None,
        bibliography_styles(inspection, selected),
        tuple(installed_resources(inspection, selected)),
    )


def require_directory(root: Path, purpose: str) -> None:
    """Refuse a project root that is not a directory, naming ``purpose`` and the fix.

    Args:
        root: The project root.
        purpose: What the directory is for, named in the error.

    Raises:
        PreparationError: ``root`` is not a directory.
    """
    if not root.is_dir():
        raise PreparationError(
            f"{purpose} must be a directory, but {root} is not. "
            "Pass the project folder that holds the manuscript and its .bib files."
        )


def graph_failures(inspection: SourceGraph, selected: set[str]) -> list[Finding]:
    """List the unresolved source findings that leave the selected sources incomplete.

    A problem with a file that cannot hold citations or bibliography declarations, such
    as a missing figure, is not a gap in the citation evidence and is left out.

    Args:
        inspection: The source graph of the manuscript.
        selected: The selected sources, by relative path.

    Returns:
        The findings about the selected sources, the files they reference or the main
        file whose rules mark an incomplete graph, that did not pass and that can hide
        citations. A referenced file that could not be read is never selected, so its own
        finding is reached through the reference. Inside package code
        (``package_code_sources``), only a bibliography resource the scan cannot follow
        counts.
    """
    referenced = {
        target for (name, _, _), (target, _) in inspection.references.items() if name in selected
    }
    scope = selected | referenced | {inspection.main}
    package_code = package_code_sources(inspection, selected)
    # A resolved lookup-order or conditional dependency is evidence, not a gap.
    return [
        item
        for item in inspection.findings
        if item.path in scope
        and item.rule in INCOMPLETE_GRAPH_RULES
        and item.status != "passed"
        and can_hide_citations(item)
        and (item.path not in package_code or item.details.get("command") in _RESOURCE_COMMANDS)
    ]


def citation_source_errors(inspection: SourceGraph) -> list[Finding]:
    """List the blocking source errors that leave the citation evidence of the main incomplete.

    These are the errors that bibliography checks only restate (see
    ``Uncertainty.already_reported``) about files that can hide citations, such as a
    missing input file. Without a selected main source there are none: checks that work
    without one, such as ``bib check``, then cover every bibliography file instead.

    Args:
        inspection: The source graph of the manuscript.

    Returns:
        The findings, in the graph's order.
    """
    selected = reachable_sources(inspection)
    if inspection.main not in selected:
        return []
    return [item for item in graph_failures(inspection, selected) if item.is_blocking]


def citation_keys(value: str) -> list[str] | None:
    """Split a literal comma-separated key list; return ``None`` if any key is not literal."""
    keys = [part.strip() for part in value.split(",")]
    if not keys or any(
        not key or any(char.isspace() or char in "\\{}#$^~&%\x00" for char in key) for key in keys
    ):
        return None
    return keys


def _cites_by_name(name: str) -> bool:
    r"""Return whether a command's name says it may add citations or bibliography entries.

    A style switch such as ``\citestyle`` or ``\setcitestyle`` does not.
    """
    return name not in CITATION_STYLE_COMMANDS and _citation_marked(name)


def _citation_marked(text: str) -> bool:
    """Return whether a command name or definition body can reach citation machinery."""
    lowered = text.lower()
    return any(marker in lowered for marker in _CITATION_MARKERS)


def _invoked_name(command: Command) -> str:
    """Name the command, environment, or literal command used through an indirect name."""
    if command.arguments:
        value = command.arguments[0].value.strip()
        if command.name in {"begin", "end"}:
            return f"begin{{{value}}}"
        if command.name == "@nameuse":
            return value
    return command.name


def _argument_specification_bodies(commands: list[Command]) -> Iterator[MacroDefinition]:
    """Locate replacement bodies when the definition has an explicit argument specification."""
    for declaration, named in pairwise(commands):
        if declaration.name not in ARGUMENT_SPECIFICATION_DEFINITIONS:
            continue
        if named.named_by != declaration.name:
            continue
        arguments = named.arguments or declaration.arguments[1:]
        if len(arguments) >= 2:
            body = arguments[1]
            yield MacroDefinition(named.name, body.start, body.end)


class _Wrappers(NamedTuple):
    """Project-defined macros and environments that reach citations or bibliography commands.

    Attributes:
        citation: Definitions that reach only citation commands (resolved by observed keys).
        resource: Definitions that reach bibliography/bibitem commands (never resolved by
            observed keys alone).
    """

    citation: set[str]
    resource: set[str]


def _bibliography_by_name(name: str) -> bool:
    """Return whether ``name`` names a bibliography resource or inline ``bibitem`` command."""
    lowered = name.lower()
    return any(marker in lowered for marker in _BIBLIOGRAPHY_MARKERS)


def _reachable_wrappers(callers: dict[str, set[str]], seeds: list[str]) -> set[str]:
    """Return every local definition that can transitively reach any command in ``seeds``."""
    pending = list(seeds)
    wrappers: set[str] = set()
    while pending:
        cancellation_point()
        new = callers[pending.pop()] - wrappers
        wrappers.update(new)
        pending.extend(new)
    return wrappers


def _citation_wrappers(inspection: SourceGraph, sources: dict[str, list[Command]]) -> _Wrappers:
    """Find local definitions that can reach citations or bibliography commands."""
    callers: dict[str, set[str]] = defaultdict(set)
    for path, commands in sources.items():
        cancellation_point()
        starts = [command.start for command in commands]
        definitions = [
            *macro_definitions(inspection.sources[path].masked, commands),
            *_argument_specification_bodies(commands),
        ]
        for definition in definitions:
            first = bisect_left(starts, definition.start)
            last = bisect_left(starts, definition.end)
            for command in commands[first:last]:
                callers[_invoked_name(command)].add(definition.name)
    resource_seeds = [name for name in callers if _bibliography_by_name(name)]
    citation_seeds = [name for name in callers if _cites_by_name(name)]
    resource = _reachable_wrappers(callers, resource_seeds)
    citation = _reachable_wrappers(callers, citation_seeds) - resource
    return _Wrappers(citation, resource)


def _definition_gap(markup: str) -> Uncertainty:
    """Distinguish a citation wrapper from a definition that could supply resources or keys."""
    lowered = markup.lower()
    if any(marker in lowered for marker in _BIBLIOGRAPHY_MARKERS):
        return _RESOURCE_DEFINITION_GAP
    return _DEFINITION_GAP


def _execution_gaps(command: Command, spans: list[tuple[int, int]]) -> Iterator[Uncertainty]:
    """Describe the constructs around one command that lexical inspection cannot follow.

    Args:
        command: The command to inspect.
        spans: The conditional spans of its source.

    Yields:
        A description of each construct that is not followed.
    """
    if command.named:
        # A name that a conditional test only compares, as in llncs.cls's
        # \ifx\citeauthoryear\undefined, runs nothing; a definition of one changes
        # what later citations do, as \def\cite does.
        if command.named_by in _DEFINITIONS and _cites_by_name(command.name):
            yield _definition_gap(command.name)
        return
    if command.name == "subfile":
        yield Uncertainty("subfile bibliography content context is unsupported")
    if _cites_by_name(command.name) and in_conditional(spans, command.start):
        yield Uncertainty("conditional citation or bibliography execution is not expanded")
    if command.name in _DEFINITIONS:
        markup = " ".join(item.value for item in (*command.arguments, *command.options))
        if _citation_marked(markup):
            yield _definition_gap(markup)
    if command.name in _EXECUTION:
        yield _EXECUTION_GAP
    if command.name == "endinput":
        # Tokens on its physical line may still run, even though lexical
        # traversal deliberately stops before them.
        yield _ENDINPUT_GAP
    if command.name in _FILTERS or (
        command.name == "begin"
        and command.arguments
        and command.arguments[0].value.strip() in {"refsection", "refsegment"}
    ):
        yield Uncertainty("bibliography scope/filter is unsupported")


def _citation_shape_gaps(
    command: Command, arguments: Sequence[Argument], *, multicite: bool, in_place: bool
) -> Iterator[str]:
    """Describe what is unverified about the arguments and placement of a citation command.

    Args:
        command: The citation command.
        arguments: The arguments that hold its keys.
        multicite: Whether the command is a multicite command.
        in_place: Whether the citation runs where it stands (``runs_in_place``).

    Yields:
        A description of each unverified aspect.
    """
    if not arguments:
        yield "citation has no supported key argument"
    if not in_place:
        yield "grouped citation execution is unverified"
    if multicite and len(command.arguments) + len(command.options) >= _MULTICITE_LEXICAL_LIMIT:
        yield "multicite exceeds lexical argument coverage"


def _wrapper_uncertainty(command: Command, wrappers: _Wrappers) -> Uncertainty | None:
    """Return the uncertainty if ``command`` invokes a local citation or bibliography wrapper."""
    invoked = _invoked_name(command)
    if invoked in wrappers.resource:
        return Uncertainty(
            f"bibliography-bearing command \\{command.name} is not expanded",
            citation_expansion=False,
        )
    if invoked in wrappers.citation:
        return Uncertainty(
            f"citation-bearing command \\{command.name} is not expanded",
            citation_expansion=True,
        )
    return None


def _read_citation(
    graph: CitationGraph,
    name: str,
    source: ParsedSource,
    command: Command,
    *,
    in_place: bool,
    wrappers: _Wrappers,
) -> Iterator[Uncertainty]:
    r"""Record the literal keys of a citation or \bibitem; yield what stays unverified.

    A ``nocite`` of ``*`` sets ``nocite_all``, and the keys of a ``bibitem`` become
    inline keys. A command that is neither is read only to report an unsupported
    citation-like command.

    Args:
        graph: The graph that receives the keys.
        name: The source that holds the command, by relative path.
        source: The parsed source.
        command: The command to read.
        in_place: Whether the command runs where it stands (``runs_in_place``).
        wrappers: Project-defined commands and environments that reach citations or
            bibliography declarations.

    Yields:
        A structured uncertainty for each unverified aspect of the command.
    """
    if (wrapped := _wrapper_uncertainty(command, wrappers)) is not None:
        yield wrapped
        return
    lowered = command.name.lower()
    multicite = lowered in MULTICITE_COMMANDS
    inline = command.name == "bibitem"
    if not inline and lowered not in CITATION_COMMANDS and not multicite:
        if (
            "cite" in lowered
            and command.name not in _DYNAMIC
            and command.name not in CITATION_STYLE_COMMANDS
        ):
            yield Uncertainty(
                f"unsupported citation-like command \\{command.name}",
                citation_expansion=True,
            )
        return
    arguments = command.arguments if multicite else command.arguments[:1]
    for reason in _citation_shape_gaps(command, arguments, multicite=multicite, in_place=in_place):
        yield Uncertainty(reason, citation_expansion=not inline)
    for argument in arguments:
        keys = citation_keys(argument.value)
        if keys is None or source.text[argument.start : argument.end] != argument.value:
            yield Uncertainty("citation key contains dynamic markup", citation_expansion=not inline)
            continue
        for key in keys:
            if key == "*" and lowered == "nocite":
                graph.nocite_all = True
            elif inline:
                graph.inline_keys.add(key)
            else:
                graph.citations.append(Citation(key, name, command.line))


def build_citation_graph(
    inspection: SourceGraph, *, inspected_bbl: str | None = None
) -> CitationGraph:
    """Collect the literal citations, resources and evidence gaps of the selected main.

    Args:
        inspection: The source graph of the manuscript.
        inspected_bbl: The shipped .bbl whose keys this check reads directly, if any.

    Returns:
        The citation graph; without a selected main source, it holds only the
        uncertainty that says so.
    """
    graph = CitationGraph(inspection.main)
    selected = reachable_sources(inspection)
    if inspection.main not in selected:
        graph.uncertainties.append(
            Uncertainty(
                NO_MAIN_SOURCE,
                already_reported=not inspection.main
                and any(
                    item.rule in _ROOT_FAILURES and item.is_blocking for item in inspection.findings
                ),
            )
        )
    if not inspection.main:
        return graph
    uncertainties = [
        *graph.uncertainties,
        *(
            Uncertainty(f"{item.path}: {item.message}", already_reported=item.is_blocking)
            for item in graph_failures(inspection, selected)
        ),
    ]
    resources, resource_reasons = resource_declarations(
        inspection, selected, inspected_bbl=inspected_bbl
    )
    graph.resources.update(resources)
    uncertainties.extend(map(Uncertainty, resource_reasons))
    unused: list[Uncertainty] = []
    package_code = package_code_sources(inspection, selected)
    # What the project defines may drop its arguments; a venue class's own commands do not.
    defined = frozenset(
        defined_names(
            command
            for name in selected
            if not name.endswith(".cls")
            for command in inspection.sources[name].commands
        )
    )
    commands_by_path = {
        name: commands_before_end(inspection.sources[name]) for name in sorted(selected)
    }
    wrappers = _citation_wrappers(inspection, commands_by_path)
    for name, commands in commands_by_path.items():
        cancellation_point()
        source = inspection.sources[name]
        spans = conditional_spans(source.commands)
        definitions = definition_spans(source.masked, source.commands)
        for command in commands:
            graph.uses_biblatex |= _declares_biblatex(command)
            if name in package_code and in_half_open_span(definitions, command.start):
                # A definition body in package code runs only where the macro is used, and
                # a use of a citation-bearing macro in the document text is a gap there.
                continue
            gaps = list(_execution_gaps(command, spans))
            if not command.named:
                gaps.extend(
                    _read_citation(
                        graph,
                        name,
                        source,
                        command,
                        in_place=runs_in_place(command, definitions, defined),
                        wrappers=wrappers,
                    )
                )
            if name in package_code:
                # Package code keeps its citation and resource gaps, but its macro and
                # category-code machinery is not a gap in the manuscript's citations.
                gaps = [gap for gap in gaps if gap not in _PACKAGE_MACHINERY_GAPS]
            uncertainties.extend(
                replace(gap, message=f"{name}:{command.line}: {gap.message}") for gap in gaps
            )
            if command.name == "printbibliography" and command.options:
                unused.append(
                    Uncertainty(
                        f"{name}:{command.line}: bibliography print filters/options "
                        "are not interpreted"
                    )
                )
    graph.uncertainties = bounded_uncertainties(uncertainties)
    graph.unused_uncertainties = bounded_uncertainties(unused)
    return graph
