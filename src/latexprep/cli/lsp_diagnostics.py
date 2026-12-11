"""Editor diagnostics for a report: which findings an editor shows, where and how prominently.

Owns the mapping of a redacted report to the marks of each project file: the findings
are those the terminal report lists (``finding_views`` and ``suggestion_views``), a
finding without a usable place is put on the first line of an anchor file, and a mark
covers the written part of its line, or the exact words where a check recorded them.
Positions are counted with a function the caller supplies, because editors count the
characters of a line in different units.

Does not own: the language server protocol and its types (``lsp_server``), choosing the
project and running the checks (``lsp_project``), or the display text of a finding
(``finding_view``).
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Literal, NamedTuple

from ..core.documentation_links import DOCUMENTATION_URL
from ..core.file_safety import read_regular_file
from ..core.findings import INTERNAL_ERROR_RULE, DetailKey, Finding
from ..core.limits import MAX_SOURCE_BYTES
from ..core.path_safety import is_relative_posix_path
from ..core.report import RedactedReport
from ..core.rules.rules import BY_NAME
from ..core.text_safety import sanitize_terminal_text
from ._prose_report import is_compact_prose_view
from .finding_view import FindingView, finding_views, suggestion_views

DiagnosticSeverity = Literal["error", "warning", "information", "hint"]

# The page that lists every check, for a check without a page of its own.
CHECKS_PAGE = f"{DOCUMENTATION_URL}checks.html"
# The most places of one finding that become marks of their own; a finding that covers
# more is still reported in full by its message.
MAX_PLACES_PER_FINDING = 50
# The details keys under which a check lists the places of a finding that covers several.
_PLACE_LIST_KEYS = ("matches", DetailKey.VIOLATIONS)
_MATCHED_TEXT = "matched_text"
# Same Windows-1252 fallback table ``source_loading`` uses for non-UTF-8 LaTeX sources.
_FOREIGN_BYTE_TEXT = {
    0xDC00 + byte: bytes([byte]).decode("cp1252", "replace") for byte in range(0x80, 0x100)
}


@dataclass(frozen=True, slots=True, kw_only=True)
class FileDiagnostic:
    """One mark an editor shows on a line of a project file.

    Attributes:
        line: The line, counted from zero.
        start: Where the mark begins on the line, in the units the editor counts in.
        end: Where the mark ends on the line, in the same units.
        severity: How prominently the editor shows the mark.
        code: The check code, or the rule name of a result that has none.
        href: A page that explains the check, or ``None`` for a result that has none.
        message: What the check reports, followed by the next step.
    """

    line: int
    start: int
    end: int
    severity: DiagnosticSeverity
    code: str
    href: str | None
    message: str


class _Words(NamedTuple):
    """The words a check matched on a line.

    Attributes:
        column: The column of the first character, counted from one.
        text: The matched text.
    """

    column: int
    text: str


class _Place(NamedTuple):
    """Where one mark goes.

    Attributes:
        path: The file.
        line: The line, counted from zero.
        words: The words the check matched there, or ``None`` to mark the line.
    """

    path: Path
    line: int
    words: _Words | None = None


class _SavedLines:
    """The lines of the saved files that marks point into, each file read once."""

    def __init__(self) -> None:
        self._lines: dict[Path, tuple[str, ...]] = {}

    def line(self, path: Path, index: int) -> str:
        """Return line ``index`` of ``path``, or an empty line when the file has none.

        Lines end at a line feed only, as the checks count them, and a carriage return
        before it is not part of the line.

        Args:
            path: The file.
            index: The line, counted from zero.

        Returns:
            The text of the line without its line ending.
        """
        lines = self._lines.get(path)
        if lines is None:
            lines = self._lines[path] = _read_lines(path)
        return lines[index] if index < len(lines) else ""


def _read_lines(path: Path) -> tuple[str, ...]:
    """Read the lines of a saved file; a file that cannot be read has none."""
    try:
        raw = read_regular_file(path, MAX_SOURCE_BYTES)
    except OSError:
        return ()
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = raw.decode("utf-8-sig", "surrogateescape").translate(_FOREIGN_BYTE_TEXT)
    return tuple(line.removesuffix("\r") for line in text.split("\n"))


def _severity(view: FindingView) -> DiagnosticSeverity:
    """Choose how prominently a finding is shown, as the CI annotations do.

    A result under review is a hint. A result that follows from another one, a
    suggestion and a prose remark are information. An error is an error only when the
    paper is at fault: one that says Fledge could not check (including an internal
    defect in Fledge) is a warning.
    """
    finding = view.finding
    if view.review:
        return "hint"
    if (
        view.cause
        or finding.is_suggestion
        or finding.status == "passed"
        or is_compact_prose_view(view)
    ):
        return "information"
    if finding.severity == "error":
        if finding.prevents_checking or finding.rule == INTERNAL_ERROR_RULE:
            return "warning"
        return "error"
    return "warning" if finding.severity == "warning" else "information"


def _message(view: FindingView) -> str:
    """Compose the text of a mark: message, evidence, next step, review and cause."""
    parts = [view.message]
    if view.evidence:
        parts.append(f"Evidence: {view.evidence}")
    if view.next_step:
        parts.append(f"Next: {view.next_step}")
    if view.review:
        parts.append(f"{view.review}; original result retained")
    if view.cause:
        parts.append(f"Follows from {view.cause}.")
    # Messages quote file names and source text, which are untrusted.
    return sanitize_terminal_text("\n".join(parts))


def _href(finding: Finding) -> str | None:
    """Return the page that explains the finding's check, if it is a catalogued check."""
    rule = BY_NAME.get(finding.rule)
    if rule is None:
        return None
    return rule.reference_url or CHECKS_PAGE


class _ProjectFiles:
    """Resolves and validates project-relative finding paths once per report."""

    def __init__(self) -> None:
        self._resolved_bases: dict[Path, Path | None] = {}
        self._files: dict[tuple[Path, str], Path | None] = {}

    def _resolved_base(self, base: Path) -> Path | None:
        if base in self._resolved_bases:
            return self._resolved_bases[base]
        try:
            resolved = base.resolve()
        except OSError:
            resolved = None
        self._resolved_bases[base] = resolved
        return resolved

    def resolve(self, base: Path, relative: object) -> Path | None:
        """Return the regular file inside ``base`` that ``relative`` names, if any.

        Returns ``None`` when ``relative`` is unsafe, missing, a link, outside ``base``,
        or cannot be inspected due to an ``OSError``.
        """
        if not isinstance(relative, str) or not is_relative_posix_path(relative):
            return None
        key = (base, relative)
        if key in self._files:
            return self._files[key]
        resolved_base = self._resolved_base(base)
        if resolved_base is None:
            self._files[key] = None
            return None
        path = base.joinpath(*PurePosixPath(relative).parts)
        try:
            contained = (
                not path.is_symlink()
                and path.is_file()
                and path.resolve().is_relative_to(resolved_base)
            )
        except OSError:
            contained = False
        result = path if contained else None
        self._files[key] = result
        return result


def _line_index(line: object) -> int:
    """Return the zero-based index of a recorded line; a missing line is the first."""
    return line - 1 if type(line) is int and line > 0 else 0


def _words_from(mapping: Mapping[str, object]) -> _Words | None:
    """Return the matched words recorded in ``mapping``, when column and text are present."""
    column = mapping.get(DetailKey.COLUMN)
    text = mapping.get(_MATCHED_TEXT)
    if type(column) is int and column > 0 and isinstance(text, str) and text:
        return _Words(column, text)
    return None


def _matched_words(finding: Finding) -> _Words | None:
    """Return the words a check matched on the finding's line, when it recorded them."""
    return _words_from(finding.details)


def _listed_places(finding: Finding, base: Path, files: _ProjectFiles) -> Iterator[_Place]:
    """Yield the distinct places a finding without a place of its own lists in its details."""
    seen: set[_Place] = set()
    for key in _PLACE_LIST_KEYS:
        items = finding.details.get(key)
        if not isinstance(items, (list, tuple)) or not items:
            continue
        for item in items[:MAX_PLACES_PER_FINDING]:
            if not isinstance(item, Mapping):
                continue
            relative = item.get(DetailKey.PATH)
            if not isinstance(relative, str):
                relative = item.get("file")
            path = files.resolve(base, relative)
            if path is not None:
                place = _Place(path, _line_index(item.get(DetailKey.LINE)), _words_from(item))
                if place not in seen:
                    seen.add(place)
                    yield place
        if seen:
            return


def _places(finding: Finding, base: Path, anchor: Path, files: _ProjectFiles) -> list[_Place]:
    """Return where the marks of a finding go.

    Args:
        finding: The finding.
        base: The folder the finding's paths are relative to.
        anchor: The file that receives a finding without a usable place.
        files: Cache of validated project files.

    Returns:
        The finding's own place; else the places it lists; else the first line of
        ``anchor``.
    """
    own = files.resolve(base, finding.path)
    if own is not None:
        return [_Place(own, _line_index(finding.line), _matched_words(finding))]
    return list(_listed_places(finding, base, files)) or [_Place(anchor, 0)]


def _span(text: str, words: _Words | None) -> tuple[int, int]:
    """Return the part of a line to mark, as offsets in characters.

    Args:
        text: The line.
        words: The words a check matched on the line, if it recorded them.

    Returns:
        The matched words when the line holds them at their column; otherwise the line
        without the blanks around it, or the whole line when it is blank.
    """
    if words is not None and text.startswith(words.text, words.column - 1):
        return words.column - 1, words.column - 1 + len(words.text)
    written = text.strip()
    if not written:
        return 0, len(text)
    start = len(text) - len(text.lstrip())
    return start, start + len(written)


def _base(root: Path, finding: Finding, documents: Mapping[str, str]) -> Path:
    """Return the folder a finding's paths are relative to.

    A finding of one document of a multi-document project names files relative to that
    document's source directory, not to the project.
    """
    directory = documents.get(finding.document or "")
    return root if directory is None else root.joinpath(*PurePosixPath(directory).parts)


def report_diagnostics(
    report: RedactedReport,
    *,
    root: Path,
    anchor: Path,
    documents: Mapping[str, str],
    count_units: Callable[[str], int],
) -> dict[Path, list[FileDiagnostic]]:
    """Map the findings of a report to the marks of each file.

    Args:
        report: The redacted report of a run on the project.
        root: The project folder, spelled as the editor spells it.
        anchor: The file that receives every finding without a usable place.
        documents: The source directory of each configured document, by its name.
        count_units: Returns the length of a text in the units the editor counts
            positions in.

    Returns:
        The marks of each file that has any, in line order.
    """
    lines = _SavedLines()
    files = _ProjectFiles()
    marks: dict[Path, list[FileDiagnostic]] = {}
    views = [
        *finding_views(report, show_hidden=False),
        *suggestion_views(report, show_hidden=False),
    ]
    for view in views:
        finding = view.finding
        severity, message, href = _severity(view), _message(view), _href(finding)
        for place in _places(finding, _base(root, finding, documents), anchor, files):
            text = lines.line(place.path, place.line)
            start, end = _span(text, place.words)
            marks.setdefault(place.path, []).append(
                FileDiagnostic(
                    line=place.line,
                    start=count_units(text[:start]),
                    end=count_units(text[:end]),
                    severity=severity,
                    code=view.code,
                    href=href,
                    message=message,
                )
            )
    for diagnostics in marks.values():
        diagnostics.sort(key=lambda item: (item.line, item.start))
    return marks
