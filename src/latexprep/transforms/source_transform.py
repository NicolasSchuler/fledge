r"""Opt-in, copy-only source transformations for a bounded literal TeX subset.

Four transformations, each a proposal that is computed without writing anything:
removing comment bodies, merging literal ``\input`` lines into the main source, inlining
a generated ``.bbl`` for a ``\bibliography`` line, and adding one line at the start of
the main source that keeps pdfTeX and LuaTeX from copying the information dictionary and
file name of each included PDF into the output. Merging and inlining need a complete
dependency graph (``SourceGraph.is_complete``); comment removal needs every source to be
readable. A proposal with any blocking finding yields no contents at all.

Every proposal still requires the workflow's baseline/prepared PDF comparison.
Token expansion, arbitrary catcodes and semantic equivalence are not inferred. What
must stay untouched is defined by ``tex_protected_regions``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import NamedTuple

from ..core.findings import Finding, Status, has_blockers
from ..core.limits import MIB
from ..core.options.source_transform_options import (
    CommentPolicy as CommentPolicy,
)
from ..core.options.source_transform_options import (
    SourceTransformOptions as SourceTransformOptions,
)
from ..core.report import Change, ChangeKind
from ..core.text_edits import TextEdit, apply_text_edits, unified_diff_text
from ..tex.comment_markers import MarkerCategory, marker_pattern
from ..tex.dead_regions import dead_region_removal_spans, find_dead_regions
from ..tex.source_analysis import lint_sources
from ..tex.source_findings import listed_names
from ..tex.source_graph import ArgumentLocation, SourceGraph
from ..tex.source_resolution import InstalledInputs
from ..tex.tex_commands import ROOT_SUFFIXES
from ..tex.tex_lexer import (
    MAX_SOURCE_BYTES,
    MAX_TOTAL_SOURCE_BYTES,
    Command,
    ParseLimitExceeded,
    mask_literals,
    scan_source_commands,
    source_regions,
)
from ..tex.tex_protected_regions import protected_spans
from ..tex.tex_spans import in_half_open_span

_PRIVATE = marker_pattern(MarkerCategory.EDIT_MARKER, MarkerCategory.PRIVACY_KEYWORD)
_COMMENT_RULE = "source.comment_removal"
_MERGE_RULE = "source.merge_inputs"
_INLINE_RULE = "source.inline_bibliography"
_SUPPRESSION_RULE = "source.suppress_included_pdf_information"
# The line that keeps included PDFs' information out of the output. pdfTeX's
# \pdfsuppressptexinfo and LuaTeX's \pdfvariable suppressoptionalinfo are bit masks whose
# bits 1, 2, 4 and 8 omit PTEX.Fullbanner, PTEX.FileName, PTEX.PageNumber and PTEX.InfoDict;
# pdfTeX's -1 sets only those, and LuaTeX's 15 leaves the document's own Creator, Producer,
# dates and ID in place. LuaTeX is tested first because packages such as luatex85 define a
# \pdfsuppressptexinfo macro there whose -1 would also drop those entries. XeTeX defines
# neither, and its xdvipdfmx driver copies none of this information. The engine is tested
# with the kernel's \@ifundefined, available before \documentclass, rather than a TeX
# \if...\fi conditional, which the manuscript checks of the prepared sources would read
# as conditional control flow that hides declarations.
SUPPRESS_INCLUDED_PDF_INFORMATION = (
    r"\makeatletter\@ifundefined{pdfvariable}"
    r"{\@ifundefined{pdfsuppressptexinfo}{}{\pdfsuppressptexinfo=-1\relax}}"
    r"{\pdfvariable suppressoptionalinfo 15\relax}\makeatother"
)
# A main source that already sets either mask is left as it is.
_SUPPRESSION_SETTINGS = re.compile(r"\\pdfsuppressptexinfo(?![A-Za-z@])|suppressoptionalinfo")
# Commands that read files or depend on where they run. Input merging moves text into
# another file, so a command in this set would mean something else after the merge.
# (``\end`` is judged separately: only ``\end{document}`` is a problem.)
_FORBIDDEN_IN_MERGED_INPUT = frozenset(
    {
        "include",
        "import",
        "subimport",
        "inputfrom",
        "subinputfrom",
        "subfile",
        "subfileinclude",
        "endinput",
        "jobname",
        "inputlineno",
    }
)
# Commands that make an inlined bibliography unusable: file reads and biblatex data.
_BIBLIOGRAPHY_BLOCKERS = frozenset(
    {"input", "include", "addbibresource", "entry", "refsection", "endinput"}
)


@dataclass(slots=True)
class SourceTransformPlan:
    """Proposed bytes, removals and diffs for the selected transformations.

    Attributes:
        contents: The proposed bytes of each rewritten file.
        originals: The bytes each rewritten file had when it was planned, so a later write
            can refuse a file that changed in between.
        changes: The reviewable changes: rewrites with their diffs, and removals.
        findings: The findings of planning, including the ones that explain a rejection.
        removals: The files to remove from the package because they were merged.
        removal_originals: The bytes each removed file had when it was planned, so a later
            removal can refuse a file that changed in between.
    """

    contents: dict[str, bytes] = field(default_factory=dict)
    originals: dict[str, bytes] = field(default_factory=dict)
    changes: list[Change] = field(default_factory=list)
    findings: list[Finding] = field(default_factory=list)
    removals: set[str] = field(default_factory=set)
    removal_originals: dict[str, bytes] = field(default_factory=dict)

    def reject(self) -> None:
        """Drop every proposal, keeping the findings that explain why."""
        self.contents.clear()
        self.originals.clear()
        self.changes.clear()
        self.removals.clear()
        self.removal_originals.clear()


def _problem(
    plan: SourceTransformPlan,
    rule: str,
    message: str,
    path: str | None = None,
    *,
    status: Status = "inconclusive",
    suggestion: str | None = None,
    details: dict[str, object] | None = None,
) -> None:
    """Add an error finding to ``plan``.

    Args:
        plan: The plan that receives the finding.
        rule: The rule name of the finding.
        message: The message of the finding.
        path: The file the finding is about, if any.
        status: The status of the finding.
        suggestion: The suggestion the finding carries, if any.
        details: The details of the finding; ``None`` records none.
    """
    plan.findings.append(
        Finding(
            rule,
            message,
            severity="error",
            status=status,
            path=path,
            suggestion=suggestion,
            details=details or {},
        )
    )


def _require_complete_graph(
    graph: SourceGraph, plan: SourceTransformPlan, rule: str, action: str
) -> bool:
    """Return whether ``action`` may proceed: the graph has no gap and no blocking finding.

    A graph with gaps cannot say which files a rewrite would touch. The problem is
    ``failed`` when the graph has an error (a missing file) and ``inconclusive`` when it
    only has constructs the scan could not follow.

    Args:
        graph: The dependency graph of the project.
        plan: The plan that receives the problem when the graph is incomplete.
        rule: The rule name of the problem.
        action: The transformation's name, used at the start of the message.

    Returns:
        ``True`` when the graph is complete; otherwise ``False``, after adding the problem.
    """
    if graph.is_complete:
        return True
    _problem(
        plan,
        rule,
        f"{action} requires a complete unambiguous literal dependency graph.",
        status="failed" if has_blockers(graph.findings) else "inconclusive",
    )
    return False


class _CommentRemoval(NamedTuple):
    """The result of removing comment bodies from one text.

    Attributes:
        text: The text without the removed comment bodies.
        removed: The number of comment bodies removed.
        uncertain: Whether the protected regions of the text could not be determined with
            certainty, such as for an unclosed region.
    """

    text: str
    removed: int
    uncertain: bool


def _remove_comments(text: str, policy: str) -> _CommentRemoval:
    """Remove the bodies of the comments ``policy`` selects, outside protected spans.

    Each ``%`` and its line terminator are kept.

    Args:
        text: The source text.
        policy: ``"private"`` to remove only comments with an edit marker or privacy
            keyword; any other value removes every comment body.

    Returns:
        ``text`` without the selected comment bodies, the number removed, and whether the
        protected spans were uncertain.
    """
    scan = source_regions(text)
    protected = protected_spans(text, scan)
    edits: list[TextEdit] = []
    for start, end, kind in scan.regions:
        if kind != "comment" or in_half_open_span(protected.spans, start):
            continue
        if policy == "private" and not _PRIVATE.search(text[start:end]):
            continue
        # Retain '%' and its original line terminator: removing either may join
        # tokens, introduce a space, or turn a comment-only line into a paragraph.
        if end > start + 1:
            edits.append(TextEdit(start + 1, end, ""))
    return _CommentRemoval(apply_text_edits(text, edits), len(edits), protected.uncertain)


def _command_comments(text: str) -> str:
    r"""Return the comments of ``text``, each ended by its own line break.

    Each comment is followed by ``"\r\n"`` when the text has one after it, else ``"\n"``.
    """
    comments = []
    for start, end, kind in source_regions(text).regions:
        if kind == "comment":
            newline = "\r\n" if text[end : end + 2] == "\r\n" else "\n"
            comments.append(text[start:end] + newline)
    return "".join(comments)


def _prevents_merging(command: Command, *, in_main: bool) -> bool:
    r"""Return whether this command has file or execution semantics that input merging cannot keep.

    An ``\end`` closes an environment and is fine, except ``\end{document}``, which only
    the main file may contain. An ``\end`` without an argument also prevents merging.

    Args:
        command: The command to judge.
        in_main: Whether the command is in the main file.

    Returns:
        ``True`` when the command prevents merging.
    """
    if command.name == "end":
        return not command.arguments or (not in_main and command.ends("document", exact=True))
    return command.name in _FORBIDDEN_IN_MERGED_INPUT


class _OwnLine(NamedTuple):
    """The line holding a command, as offsets into the text.

    Attributes:
        start: Where the line starts.
        command_end: Where the command ends.
        end: Where the line ends; the end of the text when no line break follows.
    """

    start: int
    # Just after the command's argument and closing brace.
    command_end: int
    # Just after the line break.
    end: int


def _own_line(text: str, command: Command) -> _OwnLine | None:
    r"""Return the line of ``command`` when nothing but comments shares it, else ``None``.

    The command's first argument is its file; a bare ``\input name`` has no closing brace.

    Args:
        text: The source text that holds the command.
        command: The command, which must have at least one argument.

    Returns:
        The offsets of the line, or ``None`` when other text shares it.
    """
    argument = command.arguments[0]
    start = text.rfind("\n", 0, command.start) + 1
    line_break = text.find("\n", argument.end)
    end = len(text) if line_break < 0 else line_break + 1
    command_end = argument.end + (text[argument.end : argument.end + 1] == "}")
    tail = text[command_end:end]
    comment = next(
        (region.start for region in source_regions(tail).regions if region.kind == "comment"),
        len(tail),
    )
    if text[start : command.start].strip() or tail[:comment].strip():
        return None
    return _OwnLine(start, command_end, end)


class _Merge(NamedTuple):
    r"""One planned merge of an input file.

    Attributes:
        edit: The edit that replaces the ``\input`` line by the file's expanded text.
        target: The project path of the merged file.
        location: The inspected reference site that this edit replaces.
    """

    edit: TextEdit
    target: str
    location: ArgumentLocation


class _InputMerger:
    r"""Splices the files named by literal ``\input`` lines into the main source, recursively.

    A problem is added to the plan as an error finding and stops further merging.

    Attributes:
        graph: The complete dependency graph of the project.
        texts: The proposed text of each source, in which the proposal is built.
        plan: The plan that receives the findings and the removals.
        expanded_bytes: The UTF-8 size of all merged replacements so far.
        merged: The files expanded into the main source and proposed for removal.
        rewritten: The original reference sites replaced in the expansion.
    """

    def __init__(
        self, graph: SourceGraph, texts: dict[str, str], plan: SourceTransformPlan
    ) -> None:
        self.graph = graph
        self.texts = texts
        self.plan = plan
        self.expanded_bytes = 0
        self.merged: set[str] = set()
        self.rewritten: set[ArgumentLocation] = set()

    def run(self) -> None:
        """Merge the inputs of the main file and record the outcome in the plan.

        Remove a merged file only when no live reference to it survives the expansion.
        """
        main = self.graph.main
        if main is None:
            return
        self.texts[main] = self.expand(main, ())
        if self._blocked():
            return
        for location, reference in self.graph.references.items():
            if reference.target in self.merged and location not in self.rewritten:
                self._problem(
                    f"Cannot remove merged input {reference.target!r}: "
                    f"an unrewritten \\{reference.command} still references it.",
                    location.path,
                )
                return
        self.plan.removals.update(self.merged)
        self.plan.findings.append(
            Finding(
                _MERGE_RULE,
                f"Planned recursive merging of {len(self.merged)} literal input files.",
                severity="info",
                status="passed",
                details={"files": sorted(self.merged)},
            )
        )

    def _problem(self, message: str, path: str | None = None) -> None:
        """Add a merge problem to the plan.

        Args:
            message: The message of the finding.
            path: The file the finding is about, if any.
        """
        _problem(self.plan, _MERGE_RULE, message, path)

    def _blocked(self) -> bool:
        """Return whether the plan already has a blocking finding."""
        return has_blockers(self.plan.findings)

    def expand(self, name: str, stack: tuple[str, ...]) -> str:
        r"""Return the proposed text of ``name`` with its ``\input`` lines replaced by their files.

        A command that prevents merging is reported as a problem. Once the plan is blocked,
        or the merged text exceeds ``MAX_TOTAL_SOURCE_BYTES``, the text is returned without
        further edits.

        Args:
            name: The project path of the source to expand.
            stack: The files being expanded around this one, outermost first, so that a cycle
                can be recognized.

        Returns:
            The proposed text of ``name`` after merging.
        """
        source = self.graph.sources[name]
        text = self.texts[name]
        if self._blocked():
            return text
        # Comments may already have changed offsets, so parse this proposal. Comment
        # removal deletes only bodies the lexer masks anyway, so the proposal has the
        # inspected command sequence; pair each command with its inspected original.
        edits: list[TextEdit] = []
        for index, command in enumerate(scan_source_commands(text)):
            if self._blocked():
                break
            if _prevents_merging(command, in_main=name == self.graph.main):
                self._problem(
                    f"\\{command.name} has file or execution semantics "
                    "outside standalone input merging.",
                    name,
                )
                continue
            if command.name != "input":
                continue
            original = source.commands[index] if index < len(source.commands) else None
            merge = self._input_merge(name, text, command, original, stack)
            if merge is None:
                continue
            self.expanded_bytes += len(merge.edit.replacement.encode("utf-8"))
            if self.expanded_bytes > MAX_TOTAL_SOURCE_BYTES:
                self._problem(
                    "Merged sources exceed the "
                    f"{MAX_TOTAL_SOURCE_BYTES // MIB} MiB expansion limit.",
                    name,
                )
                return text
            edits.append(merge.edit)
            self.merged.add(merge.target)
            self.rewritten.add(merge.location)
        return apply_text_edits(text, edits)

    def _input_merge(
        self,
        name: str,
        text: str,
        command: Command,
        original: Command | None,
        stack: tuple[str, ...],
    ) -> _Merge | None:
        r"""Return the edit that merges one ``\input`` line, or ``None`` after a problem.

        The edit replaces the line by its file. The command must be direct and literal, match
        its inspected original, resolve to a target outside ``stack`` that is UTF-8 and
        newline-terminated, and occupy its own line. Comments on that line are kept around the
        merged text.

        Args:
            name: The project path of the file that holds the command.
            text: The proposed text of that file.
            command: The ``\input`` command scanned from the proposed text.
            original: The command at the same position in the inspected source, if any.
            stack: The files being expanded around this one, outermost first.

        Returns:
            The edit and the merged file, or ``None`` after adding a problem.
        """
        if not command.arguments or command.depth:
            self._problem("Only direct literal input commands can be merged.", name)
            return None
        if (
            original is None
            or original.name != "input"
            or original.line != command.line
            or not original.arguments
        ):
            self._problem("Input position could not be reconciled after comment edits.", name)
            return None
        located = original.arguments[0].stripped()
        location = ArgumentLocation(name, located.start, located.end)
        reference = self.graph.references.get(location)
        if reference is None or reference.target in stack:
            self._problem("Input target or execution order is unresolved.", name)
            return None
        target = reference.target
        if target not in self.texts or not self.texts[target].endswith(("\n", "\r")):
            self._problem("Merged input files must be UTF-8 and newline-terminated.", target)
            return None
        line = _own_line(text, command)
        if line is None:
            self._problem(
                "Only input commands occupying their own source line can be merged.", name
            )
            return None
        leading = _command_comments(text[line.start : line.command_end])
        trailing = _command_comments(text[line.command_end : line.end])
        replacement = leading + self.expand(target, (*stack, name)) + trailing
        return _Merge(TextEdit(line.start, line.end, replacement), target, location)


def _merge_inputs(graph: SourceGraph, texts: dict[str, str], plan: SourceTransformPlan) -> None:
    r"""Plan the merging of literal ``\input`` lines into the main source.

    Merging needs a complete graph with a single document root.

    Args:
        graph: The dependency graph of the project.
        texts: The proposed text of each source, updated in place.
        plan: The plan that receives the findings and the removals.
    """
    if not _require_complete_graph(graph, plan, _MERGE_RULE, "Input merging"):
        return
    if graph.other_roots():
        _problem(plan, _MERGE_RULE, "Input merging supports one document root per package.")
        return
    _InputMerger(graph, texts, plan).run()


def _is_standalone_bibtex_environment(commands: list[Command]) -> bool:
    """Return whether the commands hold one ``thebibliography`` environment and no data reads.

    The environment opens once and closes once, after it opens, and no command reads a
    file or holds biblatex data.
    """
    starts = [command for command in commands if command.begins("thebibliography", exact=True)]
    ends = [command for command in commands if command.ends("thebibliography", exact=True)]
    return (
        len(starts) == 1
        and len(ends) == 1
        and starts[0].start < ends[0].start
        and not any(command.name in _BIBLIOGRAPHY_BLOCKERS for command in commands)
    )


def _bibliography_commands(
    graph: SourceGraph, texts: dict[str, str], plan: SourceTransformPlan
) -> list[tuple[str, Command]]:
    r"""Return every ``\bibliography`` command of the files that stay in the package.

    A biblatex command is reported as a problem on the way: inlining supports BibTeX only.

    Args:
        graph: The dependency graph of the project.
        texts: The proposed text of each source.
        plan: The plan whose removals are skipped and which receives the problems.

    Returns:
        Each file and ``\bibliography`` command found in it.
    """
    found = []
    for name in graph.visited - plan.removals:
        for command in scan_source_commands(texts[name]):
            if command.name in {"addbibresource", "printbibliography"}:
                _problem(
                    plan, _INLINE_RULE, "Biblatex bibliography inlining is not supported.", name
                )
            if command.name == "bibliography":
                found.append((name, command))
    return found


def _inline_bibliography(
    graph: SourceGraph, texts: dict[str, str], path: str, plan: SourceTransformPlan
) -> None:
    r"""Plan replacing the single ``\bibliography`` line by the generated bibliography.

    Inlining needs a complete graph, a readable bibliography that holds one standalone
    BibTeX ``thebibliography`` environment, and exactly one direct literal
    ``\bibliography`` command with an argument on its own line. Comments on that line are
    kept around the inlined text.

    Args:
        graph: The dependency graph of the project.
        texts: The proposed text of each source, updated in place.
        path: The project path of the generated ``.bbl`` file.
        plan: The plan that receives the findings.
    """
    if not _require_complete_graph(graph, plan, _INLINE_RULE, "Bibliography inlining"):
        return
    if path not in graph.sources or path not in texts:
        _problem(
            plan,
            _INLINE_RULE,
            "The selected generated bibliography is missing or unreadable.",
            path,
            status="failed",
        )
        return
    text = texts[path]
    if not _is_standalone_bibtex_environment(scan_source_commands(text)):
        _problem(
            plan,
            _INLINE_RULE,
            "Inlining requires a standalone BibTeX thebibliography environment; "
            "biblatex data and nested file inputs are unsupported.",
            path,
        )
        return
    locations = _bibliography_commands(graph, texts, plan)
    if len(locations) != 1 or locations[0][1].depth:
        _problem(
            plan,
            _INLINE_RULE,
            "Inlining requires exactly one direct literal bibliography command.",
        )
        return
    name, command = locations[0]
    if not command.arguments:
        _problem(
            plan, _INLINE_RULE, "The bibliography command has no literal database argument.", name
        )
        return
    target = texts[name]
    line = _own_line(target, command)
    if line is None:
        _problem(
            plan, _INLINE_RULE, "The bibliography command must occupy its own source line.", name
        )
        return
    leading = _command_comments(target[line.start : line.command_end])
    trailing = _command_comments(target[line.command_end : line.end])
    texts[name] = (
        target[: line.start] + leading + text.rstrip("\r\n") + "\n" + trailing + target[line.end :]
    )
    plan.findings.append(
        Finding(
            _INLINE_RULE,
            "Planned literal generated-bibliography inlining.",
            severity="info",
            status="passed",
            path=name,
            details={"bibliography": path},
        )
    )


def _remove_file_comments(
    graph: SourceGraph,
    texts: dict[str, str],
    name: str,
    policy: CommentPolicy,
    plan: SourceTransformPlan,
) -> None:
    r"""Plan the comment removal of one document source, or record why it cannot be done.

    Dynamic lexical commands (``\catcode``, ``\scantokens``, ``\csname``) and an
    unclosed literal or protected region prevent the removal.

    Args:
        graph: The dependency graph of the project.
        texts: The proposed text of each source, updated in place.
        name: The project path of the source.
        policy: Which comment bodies to remove.
        plan: The plan that receives the findings.
    """
    commands = graph.sources[name].commands
    if any(command.name in {"catcode", "scantokens", "csname"} for command in commands):
        _problem(plan, _COMMENT_RULE, "Dynamic lexical behavior prevents comment removal.", name)
        return
    removal = _remove_comments(texts[name], policy)
    if removal.uncertain:
        _problem(
            plan,
            _COMMENT_RULE,
            "An unclosed literal or protected region prevents comment removal.",
            name,
        )
        return
    texts[name] = removal.text
    plan.findings.append(
        Finding(
            _COMMENT_RULE,
            f"Planned removal of {removal.removed} comment bodies; percent signs, "
            "line terminators, directives and license blocks are retained.",
            severity="info",
            status="passed",
            path=name,
            details={"removed_comments": removal.removed},
        )
    )


def _plan_comment_removal(
    graph: SourceGraph,
    texts: dict[str, str],
    policy: CommentPolicy,
    plan: SourceTransformPlan,
) -> None:
    """Plan comment removal in every document source; the others are copied verbatim.

    Sources that could not be parsed, and document sources that are not UTF-8 and so
    have no proposed text, are reported as a problem, since comment removal needs to read
    every source file and to rewrite the document sources.

    Args:
        graph: The dependency graph of the project.
        texts: The proposed text of each source, updated in place.
        policy: Which comment bodies to remove.
        plan: The plan that receives the findings.
    """
    # A document source that is not UTF-8 was read, but its text does not encode back to
    # its bytes, so its comments cannot be removed either.
    unchangeable = {
        name
        for name in graph.sources.keys() - texts.keys()
        if PurePosixPath(name).suffix.lower() in ROOT_SUFFIXES
    }
    unparsed = sorted(graph.unparsed | unchangeable)
    if unparsed:
        _problem(
            plan,
            _COMMENT_RULE,
            "Some source files could not be parsed or changed safely: "
            f"{listed_names(unparsed)}. Comment removal needs to read and rewrite every "
            "source file.",
            suggestion="Make these files readable UTF-8 text without symbolic links, or leave "
            "them out of the package, then prepare again.",
            details={"files": unparsed},
        )
    for name in list(texts):
        # Comment editing stays inside authored document sources; class, style and
        # generated template internals are copied verbatim.
        if PurePosixPath(name).suffix.lower() in ROOT_SUFFIXES:
            _remove_file_comments(graph, texts, name, policy, plan)


def _after_leading_comments(text: str) -> int:
    r"""Return the offset after the leading comment and blank lines of a source.

    A ``%&`` format line and ``% !TEX`` magic comments are read only at the very start of
    a file, by TeX itself, latexmk and editors, so nothing is inserted before them.
    """
    offset = 0
    for line in text.splitlines(keepends=True):
        stripped = line.strip()
        if stripped and not stripped.startswith("%"):
            break
        offset += len(line)
    return offset


def _skip_document_metadata(text: str, offset: int) -> int:
    r"""Return the offset past a leading ``\DocumentMetadata{...}`` declaration, if present.

    LaTeX requires ``\DocumentMetadata`` to appear before every other command (including
    ``\pdfsuppressptexinfo``). When it stands at ``offset``, advance past its balanced
    brace argument and any following comment or blank lines so the suppression line sits
    in front of ``\documentclass`` without shifting any line number.
    """
    prefix = "\\DocumentMetadata"
    tail = text[offset:]
    leading = len(tail) - len(tail.lstrip(" \t"))
    start = offset + leading
    if not text.startswith(prefix, start):
        return offset
    pos = start + len(prefix)
    while pos < len(text) and text[pos] in " \t\r\n":
        pos += 1
    if pos >= len(text) or text[pos] != "{":
        return offset
    depth = 0
    while pos < len(text):
        char = text[pos]
        if char == "\\":
            pos += 2
            continue
        if char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                pos += 1
                break
        pos += 1
    else:
        return offset
    line_end = text.find("\n", pos)
    after = len(text) if line_end == -1 else line_end + 1
    return after + _after_leading_comments(text[after:])


def _plan_suppression(main: str, texts: dict[str, str], plan: SourceTransformPlan) -> None:
    r"""Plan the suppression at the start of the main source's first line after its comments.

    It goes in front of that line, usually ``\documentclass`` (and after any leading
    ``\DocumentMetadata{...}`` declaration), rather than on a line of its own, so that
    every line keeps its number: findings about the prepared copy then name the same lines
    as findings about the original.

    A main source that already sets either suppression mask outside comments and literal
    regions is left unchanged, and the finding says so.

    Args:
        main: The project path of the main source.
        texts: The proposed text of each source, updated in place.
        plan: The plan that receives the finding, or the problem when the main source
            could not be read.
    """
    text = texts.get(main)
    if text is None:
        _problem(
            plan,
            _SUPPRESSION_RULE,
            "The main source could not be read or is not UTF-8, so the suppression line "
            "cannot be added.",
            main,
        )
        return
    if _SUPPRESSION_SETTINGS.search(mask_literals(text)):
        plan.findings.append(
            Finding(
                _SUPPRESSION_RULE,
                f"{main} already sets the suppression of included-PDF information; "
                "nothing was added.",
                severity="info",
                status="passed",
                path=main,
                details={"inserted": False},
            )
        )
        return
    offset = _skip_document_metadata(text, _after_leading_comments(text))
    newline = "\r\n" if "\r\n" in text else "\n"
    # A last comment line without a line end would otherwise swallow the inserted line.
    before = newline if offset and text[offset - 1] not in "\r\n" else ""
    texts[main] = text[:offset] + before + SUPPRESS_INCLUDED_PDF_INFORMATION + text[offset:]
    line = text.count("\n", 0, offset) + (2 if before else 1)
    plan.findings.append(
        Finding(
            _SUPPRESSION_RULE,
            f"Planned a setting at the start of {main}:{line} that keeps included PDFs' "
            "information "
            "dictionaries and file names out of the PDF built by pdfLaTeX or LuaLaTeX.",
            severity="info",
            status="passed",
            path=main,
            line=line,
            details={"inserted": True, "text": SUPPRESS_INCLUDED_PDF_INFORMATION},
        )
    )


def _materialize(graph: SourceGraph, texts: dict[str, str], plan: SourceTransformPlan) -> None:
    """Turn the proposed texts into bytes, originals, removals and reviewable changes.

    A transformed source over ``MAX_SOURCE_BYTES`` is a problem and stops the conversion.

    Args:
        graph: The dependency graph whose sources hold the original texts.
        texts: The proposed text of each source.
        plan: The plan that receives the contents, originals, changes and problems.
    """
    for name in sorted(plan.removals):
        plan.removal_originals[name] = graph.sources[name].encode()
        plan.changes.append(
            Change(
                name,
                kind=ChangeKind.REMOVE,
                reason="Input contents were merged into the main source copy.",
            )
        )
    for name, text in texts.items():
        source = graph.sources[name]
        if name in plan.removals or text == source.text:
            continue
        encoded = source.encode(text)
        if len(encoded) > MAX_SOURCE_BYTES:
            _problem(
                plan,
                _MERGE_RULE,
                f"Transformed source exceeds the {MAX_SOURCE_BYTES // MIB} MiB per-file limit.",
                name,
            )
            break
        plan.contents[name] = encoded
        plan.originals[name] = source.encode()
        plan.changes.append(
            Change(
                name,
                kind=ChangeKind.REWRITE,
                reason="Apply explicitly selected source transformations.",
                diff=unified_diff_text(name, source.text, text),
            )
        )


def _plan_dead_region_removal(
    texts: dict[str, str], options: SourceTransformOptions, plan: SourceTransformPlan
) -> None:
    """Strip dead TeX regions from ``texts`` in place and record informational findings."""
    for name in list(texts):
        if PurePosixPath(name).suffix.lower() not in ROOT_SUFFIXES:
            continue
        text = texts[name]
        dead = find_dead_regions(text, if_exceptions=options.dead_region_if_exceptions)
        if not dead:
            continue
        edits = [TextEdit(start, end, "") for start, end in dead_region_removal_spans(text, dead)]
        texts[name] = apply_text_edits(text, edits)
        plan.findings.append(
            Finding(
                _COMMENT_RULE,
                f"Planned removal of {len(dead)} dead region(s) in {name}.",
                severity="info",
                status="passed",
                path=name,
                details={"removed_dead_regions": len(dead)},
            )
        )


def _has_selected_transform(options: SourceTransformOptions) -> bool:
    """Return whether ``options`` requests at least one copy-only source transformation."""
    return (
        options.comment_policy != "retain"
        or options.strip_dead_regions
        or options.merge_inputs
        or options.inline_bibliography is not None
        or options.suppress_included_pdf_information
    )


def _plan_structural_transforms(
    graph: SourceGraph,
    texts: dict[str, str],
    options: SourceTransformOptions,
    plan: SourceTransformPlan,
) -> None:
    """Run merge-inputs and inline-bibliography transformations within bounded parse limits."""
    try:
        if options.merge_inputs:
            _merge_inputs(graph, texts, plan)
        if options.inline_bibliography:
            _inline_bibliography(graph, texts, options.inline_bibliography, plan)
    except (ParseLimitExceeded, RecursionError):
        _problem(
            plan,
            _MERGE_RULE if options.merge_inputs else _INLINE_RULE,
            "Transformation exceeded the bounded literal parsing limits.",
        )


def plan_source_transforms(
    root: Path,
    main: str,
    options: SourceTransformOptions,
    *,
    installed: InstalledInputs | None = None,
) -> SourceTransformPlan:
    """Return proposed bytes/removals/diffs without writing or deleting any file.

    A plan with a blocking finding is rejected, so it holds findings but no proposal.

    Args:
        root: The project directory.
        main: The project path of the main file.
        options: The transformations to propose.
        installed: What the TeX installation said about bare input names and bundled
            classes, or ``None``.

    Returns:
        The plan; it is empty when no transformation is selected.
    """
    plan = SourceTransformPlan()
    if not _has_selected_transform(options):
        return plan
    graph = SourceGraph.build(root, main, installed=installed)
    if graph.main is None:
        # The same source findings that source analysis reports for an unusable main.
        plan.findings.extend([*graph.findings, *lint_sources(graph)])
        return plan
    # A source that is not valid UTF-8 is read for the checks and never rewritten: it gets
    # no proposed text, so every transformation leaves it out or reports that it cannot.
    texts = {name: source.text for name, source in graph.sources.items() if not source.foreign}
    if options.comment_policy != "retain":
        _plan_comment_removal(graph, texts, options.comment_policy, plan)
    _plan_structural_transforms(graph, texts, options, plan)
    if options.strip_dead_regions and not has_blockers(plan.findings):
        _plan_dead_region_removal(texts, options, plan)
    if options.suppress_included_pdf_information and not has_blockers(plan.findings):
        _plan_suppression(graph.main, texts, plan)
    if not has_blockers(plan.findings):
        _materialize(graph, texts, plan)
    if has_blockers(plan.findings):
        plan.reject()
    return plan
