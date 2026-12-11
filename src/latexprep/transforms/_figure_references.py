r"""Validate all figure substitutions in a staging copy before removing any original.

Read source offsets from the selected TeX graph. Rebuild that graph in a private
directory with the proposed source bytes and file names, so introducing a PDF
cannot silently redirect an unrelated suffixless figure reference.
"""

from __future__ import annotations

import posixpath
import tempfile
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import NamedTuple

from ..core.cancellation import cancellation_point
from ..core.file_safety import (
    read_file_prefix,
    read_regular_file,
    write_new_file,
    write_sibling_temporary,
)
from ..core.findings import has_blockers
from ..core.report import Change, ChangeKind
from ..core.text_edits import TextEdit, apply_text_edits, unified_diff_text
from ..tex.project_files import path_comparison_key
from ..tex.source_file_commands import is_literal_text
from ..tex.source_graph import ArgumentLocation, FileReference, SourceGraph
from ..tex.source_resolution import InstalledInputs
from ..tex.tex_lexer import Argument
from ..tex.tex_spans import conditional_spans, in_conditional, in_half_open_span

_SHIPPED_BBL_PREFIX_BYTES = 256 * 1024
_SVG_CONFIG_COMMANDS = frozenset({"svgpath", "svgsetup"})
_SAFE_INCLUDEGRAPHICS_KEYS = frozenset(
    {
        "alt",
        "angle",
        "bb",
        "bbllx",
        "bblly",
        "bburx",
        "bbury",
        "clip",
        "command",
        "decodearray",
        "draft",
        "ext",
        "height",
        "hiresbb",
        "interpolate",
        "keepaspectratio",
        "natheight",
        "natwidth",
        "origin",
        "page",
        "pagebox",
        "quiet",
        "read",
        "scale",
        "totalheight",
        "trim",
        "type",
        "viewport",
        "width",
    }
)


def write_staged_bytes(target: Path, data: bytes) -> None:
    """Write a staged file through a temporary sibling so readers see complete bytes."""
    tmp_path = write_sibling_temporary(target, data, private=True)
    try:
        tmp_path.replace(target)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise


class _Conversion(NamedTuple):
    """One conversion waiting for the TeX reference checks.

    Attributes:
        target: Project-relative destination of the converted image.
        output: The converter's validated result in the private workspace.
        size: The number of bytes accepted from the converter.
        reason: The edit description for the report.
    """

    target: str
    output: Path
    size: int
    reason: str

    @property
    def removes_original(self) -> bool:
        """Whether the conversion replaces the old image instead of adding a PDF."""
        return self.target.endswith(".jpg")


class ConversionResult(NamedTuple):
    """Changes applied and conversions declined during reference validation.

    Attributes:
        changes: Each changed image and the source diffs.
        declined: The number of images kept in their original format.
        reason: The reason for declining conversions, if any.
    """

    changes: list[Change]
    declined: int = 0
    reason: str = ""


def _can_follow_references(graph: SourceGraph) -> bool:
    """Return whether every gap is an SVG command that the converter checks separately."""
    return (
        graph.main is not None
        and not graph.buffered_endinputs
        and not graph.unparsed
        and not has_blockers(graph.findings)
        and not any(source.foreign for source in graph.sources.values())
        and all(
            gap.rule == "source.unsupported_command" and gap.details.get("command") == "includesvg"
            for gap in graph.uncertainties
        )
    )


def _has_safe_includegraphics_options(options: Sequence[Argument]) -> bool:
    r"""Return whether every option on ``\includesvg`` is a safe ``\includegraphics`` key."""
    if len(options) > 1:
        return False
    for option in options:
        for raw_item in option.value.split(","):
            entry = raw_item.strip()
            if not entry:
                continue
            key = entry.split("=", 1)[0].strip()
            if not key or key not in _SAFE_INCLUDEGRAPHICS_KEYS:
                return False
    return True


def _svg_references(graph: SourceGraph) -> dict[ArgumentLocation, tuple[str, TextEdit]] | None:
    r"""Resolve the supported literal subset of ``\includesvg`` in the main directory.

    The source graph deliberately leaves SVG's generated TeX outside its subset.
    Accept only active, top-level, literal references to existing project files
    without ``\svgpath``/``\svgsetup`` or ``svg``-only options.
    Preserve the original spacing and options by replacing just the command name.

    Returns:
        The resolved source and command edit for each argument, or ``None`` when
        resolution would depend on unsupported context.
    """
    references: dict[ArgumentLocation, tuple[str, TextEdit]] = {}
    for path in sorted(graph.visited):
        source = graph.sources[path]
        active = graph.active_ranges.get(path, ())
        conditionals = conditional_spans(source.commands)
        for cmd in source.commands:
            if not in_half_open_span(active, cmd.start):
                continue
            if cmd.name in _SVG_CONFIG_COMMANDS and not cmd.named:
                return None
            if cmd.name != "includesvg":
                continue
            if (
                cmd.depth
                or cmd.named
                or not cmd.arguments
                or in_conditional(conditionals, cmd.start)
                or not _has_safe_includegraphics_options(cmd.options)
            ):
                return None
            argument = cmd.arguments[0].stripped()
            name = argument.value
            if not is_literal_text(name) or source.text[argument.start : argument.end] != name:
                return None
            filename = name if name.lower().endswith(".svg") else name + ".svg"
            target = posixpath.normpath(posixpath.join(graph.cwd, filename))
            if target not in graph.files or graph.files[target].is_symlink():
                return None
            location = ArgumentLocation(path, argument.start, argument.end)
            references[location] = target, TextEdit(cmd.start, cmd.name_end, r"\includegraphics")
    return references


def _reference_order(
    references: dict[ArgumentLocation, FileReference],
) -> list[tuple[str, FileReference]]:
    """Compare every resolved target in source order without depending on shifted offsets."""
    return [(loc.path, ref) for loc, ref in sorted(references.items())]


def _populate_candidate_files(
    graph: SourceGraph,
    root: Path,
    conversions: dict[str, _Conversion],
    rewritten: dict[str, bytes],
) -> set[str] | None:
    """Populate ``root`` with proposed source bytes, shipped ``.bbl`` prefixes and placeholders."""
    seen_keys: set[str] = set()
    shipped_bbls = set(graph.shipped_bibliographies.values())
    for name in graph.files:
        cancellation_point()
        if name in conversions and conversions[name].removes_original:
            continue
        seen_keys.add(path_comparison_key(name))
        target = root / name
        target.parent.mkdir(parents=True, exist_ok=True)
        if name in rewritten:
            target.write_bytes(rewritten[name])
        elif name in graph.sources:
            target.write_bytes(graph.sources[name].encode())
        elif name in shipped_bbls:
            try:
                target.write_bytes(read_file_prefix(graph.files[name], _SHIPPED_BBL_PREFIX_BYTES))
            except OSError:
                return None
        else:
            target.touch()
    return seen_keys


def _verify_candidate(
    graph: SourceGraph,
    directory: Path,
    conversions: dict[str, _Conversion],
    rewritten: dict[str, bytes],
    expected: dict[ArgumentLocation, FileReference],
    *,
    installed: InstalledInputs | None = None,
) -> bool:
    """Return whether every command resolves to the intended file after the proposed changes.

    Resolution reads TeX sources and shipped ``.bbl`` prefixes. Represent other opaque files
    by their names so this check never duplicates the project's figures or large resources.
    """
    with tempfile.TemporaryDirectory(dir=directory, prefix="references-") as tmp:
        root = Path(tmp)
        seen_keys = _populate_candidate_files(graph, root, conversions, rewritten)
        if seen_keys is None:
            return False
        for conversion in conversions.values():
            key = path_comparison_key(conversion.target)
            target = root / conversion.target
            if key in seen_keys or target.exists():
                return False
            seen_keys.add(key)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.touch(exist_ok=False)
        candidate = SourceGraph.build(root, graph.main, scope="selected", installed=installed)
        return _can_follow_references(candidate) and _reference_order(
            candidate.references
        ) == _reference_order(expected)


def _rewrite_sources(
    graph: SourceGraph,
    references: dict[ArgumentLocation, FileReference],
    svg: dict[ArgumentLocation, tuple[str, TextEdit]],
    conversions: dict[str, _Conversion],
) -> tuple[dict[str, bytes], list[Change]]:
    """Plan all source edits together and update the expected targets at their original offsets."""
    edits: dict[str, list[TextEdit]] = defaultdict(list)
    for location, reference in references.items():
        if reference.target not in conversions:
            continue
        destination = conversions[reference.target].target
        value = posixpath.relpath(destination, graph.cwd or ".")
        if location in svg:
            edits[location.path].append(svg[location][1])
        edits[location.path].append(TextEdit(location.start, location.end, value))
        references[location] = FileReference(destination, "includegraphics")
    contents: dict[str, bytes] = {}
    changes: list[Change] = []
    for name, replacements in edits.items():
        source = graph.sources[name]
        text = apply_text_edits(source.text, replacements)
        contents[name] = source.encode(text)
        changes.append(
            Change(
                name,
                kind=ChangeKind.REWRITE,
                reason="Update resolved references to converted figures.",
                diff=unified_diff_text(name, source.text, text),
            )
        )
    return contents, changes


def _apply_conversions(
    prepared: Path,
    files: dict[str, Path],
    conversions: dict[str, _Conversion],
    rewritten: dict[str, bytes],
) -> list[Change]:
    """Install verified images and rewrites in the staging copy before removing replaced PNGs."""
    changes = []
    for conversion in conversions.values():
        destination = prepared / conversion.target
        converted = read_regular_file(
            conversion.output, conversion.size, root=conversion.output.parent
        )
        if len(converted) != conversion.size:
            raise OSError("Staged figure conversion is incomplete.")
        write_new_file(destination, converted)
        files[conversion.target] = destination
        changes.append(Change(conversion.target, kind=ChangeKind.REWRITE, reason=conversion.reason))
    for name, content in rewritten.items():
        write_staged_bytes(files[name], content)
    for name, conversion in conversions.items():
        if conversion.removes_original:
            files[name].unlink()
            del files[name]
            changes.append(
                Change(name, kind=ChangeKind.REMOVE, reason=f"Replaced by {conversion.target}.")
            )
    return changes


@dataclass(slots=True)
class FigureConversions:
    """Stage successful conversions and validate their references once per batch.

    Attributes:
        directory: The private output directory, separate from the prepared files.
    """

    directory: Path
    _pending: dict[str, _Conversion] = field(default_factory=dict, init=False)
    _target_keys: set[str] = field(default_factory=set, init=False)

    def has_target_key(self, target: str) -> bool:
        """Return whether an existing pending conversion claims ``target`` case-insensitively."""
        return path_comparison_key(target) in self._target_keys

    def add(self, original: str, target: str, data: bytes, reason: str) -> None:
        """Keep validated bytes outside the staging copy until all references are known."""
        output = self.directory / f"converted-{len(self._pending)}"
        write_staged_bytes(output, data)
        self._pending[original] = _Conversion(target, output, len(data), reason)
        self._target_keys.add(path_comparison_key(target))

    def apply(
        self,
        prepared: Path,
        main: str,
        files: dict[str, Path],
        *,
        installed: InstalledInputs | None = None,
    ) -> ConversionResult:
        """Apply verified conversions and report any unsafe substitutions without modifying them.

        Args:
            prepared: The private project copy.
            main: The document's main source relative to the project root.
            files: The current staged inventory, updated for each conversion.
            installed: Optional TeX installation lookup shared with the job.

        Returns:
            The changes and any reason for keeping an original image.
        """
        if not self._pending:
            return ConversionResult([])
        graph = SourceGraph.build(prepared, main, scope="selected", installed=installed)
        svg = _svg_references(graph) if _can_follow_references(graph) else None
        if svg is None:
            return ConversionResult(
                [], len(self._pending), "Source references could not be resolved safely."
            )
        expected = dict(graph.references)
        for location, (target, _) in svg.items():
            if target in self._pending:
                expected[location] = FileReference(target, "includegraphics")
        used = {ref.target for ref in expected.values() if ref.command == "includegraphics"}
        other = {ref.target for ref in expected.values() if ref.command != "includegraphics"}
        conversions = {
            name: item
            for name, item in self._pending.items()
            if name in used and name not in other and is_literal_text(item.target)
        }
        declined = len(self._pending) - len(conversions)
        reason = "An image has no unambiguous, editable graphics reference." if declined else ""
        if not conversions:
            return ConversionResult([], declined, reason)
        rewritten, changes = _rewrite_sources(graph, expected, svg, conversions)
        if not _verify_candidate(
            graph, self.directory, conversions, rewritten, expected, installed=installed
        ):
            return ConversionResult(
                [],
                len(self._pending),
                "A converted image would change which files the document reads.",
            )
        changes.extend(_apply_conversions(prepared, files, conversions, rewritten))
        return ConversionResult(changes, declined, reason)
