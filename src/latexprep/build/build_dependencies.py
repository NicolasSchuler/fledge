"""Bounded fresh build evidence: the recorder trace and latexmk's rule database.

The TeX recorder includes generated files and omits backend-only inputs. Combine
it with latexmk's rule database, whose version 4 writer emits both generated and
rewritten sections for every rule. Neither format has an end-of-file checksum;
completion here means bounded, structurally complete current-build evidence.
``collect_submission_dependencies`` joins the two into the original project inputs a
submission needs, or says why it cannot. Class and package headers are
``package_headers``'s work and bibliography control files ``bibliography_controls``'s;
all are read as literal text, and no project or package source is executed.
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import Enum, auto
from pathlib import Path
from typing import NamedTuple

from ..core.errors import PreparationError
from ..core.file_safety import FileTooLargeError, open_regular_file, read_regular_file
from ..core.path_safety import is_link_free_regular_file
from ..core.setting_choices import Engine
from .build_workspace import BuildLayout
from .generated_files import BIBLIOGRAPHY_SUFFIX, generated_kind, production_hint

_MAX_ROWS = 50_000
_MAX_RULES = 256
# Characters in one path of the evidence files; the file system's own limit is similar.
_MAX_PATH_CHARS = 4096
_NUMBER = r"(?:\d+(?:\.\d*)?|\.\d+)"
_HEADER = re.compile(
    rf'\["([^"\r\n]+)"\] ({_NUMBER}) "([^"\r\n]*)" "([^"\r\n]*)" '
    rf'"([^"\r\n]*)" ({_NUMBER}) (-?\d+)'
)
_INPUT = re.compile(rf'"([^"\r\n]+)" ({_NUMBER}) (-?\d+) ([0-9a-fA-F]{{32}}|0) "([^"\r\n]*)"')
_PATH_ROW = re.compile(r'"([^"\r\n]+)"')
_RECORDER_KINDS = frozenset({"PWD", "INPUT", "OUTPUT"})
# The style file that the glossaries package records in the .aux file; use the first
# record per line and the last matching line, as in the controlled glossary rules.
_GLOSSARY_STYLE_RECORD = re.compile(rb"^[^\n]*?\\@istfilename\{([^{}\n]+)\}", re.MULTILINE)
_XINDY_STYLE_SUFFIX = b".xdy"
# The suffix of each list the controlled glossary rules handle, with that of its tool input.
_XINDY_LIST_INPUTS = {".gls": ".glo", ".acr": ".acn"}


class _DatabaseSection(Enum):
    """The part of latexmk's rule database that the reader is in.

    Attributes:
        START: Before the first rule.
        SOURCES: The inputs of the current rule, after its header line.
        GENERATED: The files the current rule generates, after ``(generated)``.
        REWRITTEN: The files the current rule rewrites, after ``(rewritten before read)``.
    """

    START = auto()
    SOURCES = auto()
    GENERATED = auto()
    REWRITTEN = auto()


@dataclass(slots=True)
class _LatexmkRule:
    """One rule of latexmk's database, as far as it has been read.

    Attributes:
        name: The rule name, such as the engine.
        source: The rule's source file as written.
        destination: The rule's destination file as written.
        ran: Whether latexmk ran the rule. latexmk also records rules it created but
            never ran, such as a BibTeX rule while no .bib file exists; those generated
            nothing.
        inputs: Each input file as written, with the name of the rule that produces it,
            empty when no rule does.
        missing: The inputs latexmk recorded as absent (size -1), as written: files the
            run looked for that never existed, such as a nomenclature no tool wrote.
        generated: The files listed as generated or rewritten, as written.
    """

    name: str
    source: str
    destination: str
    ran: bool = True
    inputs: list[tuple[str, str]] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)
    generated: set[str] = field(default_factory=set)


class RecordedPath(NamedTuple):
    """A recorder path as written, and as an absolute path from the build directory.

    Attributes:
        recorded: The path as the recorder wrote it, without TeX's quotes.
        absolute: The path made absolute against the build directory and normalised
            lexically.
    """

    recorded: str
    absolute: Path


@dataclass(frozen=True, slots=True)
class RecorderTrace:
    """The TeX recorder (.fls) of one build, read once.

    Attributes:
        inputs: The paths of the INPUT rows, in the recorded order.
        outputs: The absolute paths of the OUTPUT rows.
        defect: The first deviation from complete, well-formed evidence, or ``None``. With a
            defect the paths still describe what the build read, but they cannot
            establish the files needed for a submission.
    """

    inputs: tuple[RecordedPath, ...]
    outputs: frozenset[Path]
    defect: str | None


@dataclass(frozen=True, slots=True)
class SubmissionDependencies:
    """The original project inputs a submission needs, or why they cannot be established.

    Attributes:
        inputs: The project-relative original inputs, or ``None`` when the evidence is
            incomplete.
        rules: The names of the latexmk rules consulted.
        generated_inputs: The number of inputs that were generated files or written by the
            build's own tooling.
        toolchain_inputs: The number of inputs read from the toolchain or the build's tool
            state.
        uncertainty: When ``inputs`` is ``None``, what is missing or inconsistent.
        generated_reads: The generated files the build read, relative to the output
            directory or project that holds them, for example ``main.bbl`` written by
            BibTeX or Biber.
        generated_files: Where each generated file the build read lies, by its name in
            ``generated_reads``, except the lists in ``xindy_lists``; preparation ships the
            index and glossary files from here.
        never_created: Lists missing from the document despite nonempty tool inputs, such
            as ``main.nls`` when nomencl's makeindex step did not run. Includes empty xindy
            lists; names are relative to the output or project directory.
        xindy_lists: The subset that was empty because no usable xindy list was supplied.
            The isolated build does not run xindy.
        workspace: The trusted ancestor of the generated files, if collected from a build.
    """

    inputs: set[str] | None
    rules: tuple[str, ...] = ()
    generated_inputs: int = 0
    toolchain_inputs: int = 0
    uncertainty: tuple[str, ...] = ()
    generated_reads: frozenset[str] = frozenset()
    generated_files: Mapping[str, Path] = field(default_factory=dict)
    never_created: tuple[str, ...] = ()
    xindy_lists: tuple[str, ...] = ()
    workspace: Path | None = None

    def to_details(self) -> dict[str, object]:
        """Build the report entry: what was consulted, and the counts or the uncertainty.

        Returns:
            The report entry; the rules, project inputs and counts appear only when the
            evidence is complete, and the never-created generated files only when there
            are some.
        """
        details: dict[str, object] = {
            "complete": self.inputs is not None,
            "evidence": ["TeX recorder", "latexmk dependency database"],
            "coverage": "Original project inputs observed by TeX and latexmk build rules.",
        }
        if self.inputs is not None:
            details.update(
                rules=list(self.rules),
                project_inputs=sorted(self.inputs),
                generated_inputs=self.generated_inputs,
                toolchain_inputs=self.toolchain_inputs,
            )
        if self.never_created:
            details["never_created"] = list(self.never_created)
        details["uncertainty"] = list(self.uncertainty)
        return details


@dataclass(frozen=True, slots=True)
class DependencyRequest:
    """One finished build, as ``collect_submission_dependencies`` needs to see it.

    Attributes:
        layout: Where the build lived.
        main: The main file, relative to the project.
        engine: The TeX engine, which names the primary output and the latexmk rule.
        recorder: The build's recorder trace, or ``None``.
        recorder_complete: Whether the build's checks accepted ``recorder`` as complete.
        resource_roots: The directories the toolchain may read from; an input below one
            counts as a toolchain input.
        max_bytes: The most bytes read from latexmk's rule database.
        owned_inputs: The files the build's own tooling wrote; reading one counts as a
            generated input.
        tool_state: Where the runner kept the state of this build's tools, or ``None``.
            What they wrote there and read back, such as the font cache of luaotfload, is
            not part of the submission: an input below it counts as a toolchain input.
    """

    layout: BuildLayout
    main: str
    engine: Engine
    recorder: RecorderTrace | None
    recorder_complete: bool
    resource_roots: tuple[Path, ...]
    max_bytes: int
    owned_inputs: tuple[Path, ...] = ()
    tool_state: Path | None = None


def _read_owned_bytes(path: Path, root: Path, max_bytes: int) -> bytes:
    """Read at most ``max_bytes`` of a regular file reached through no link below ``root``.

    Args:
        path: The file to read.
        root: The directory from which no link may lead to ``path``.
        max_bytes: The most bytes the file may hold.

    Returns:
        The contents of the file.

    Raises:
        PreparationError: The file is missing, linked, not regular or unreadable, or holds
            more than ``max_bytes``.
    """
    try:
        return read_regular_file(path, max_bytes, root=root)
    except FileTooLargeError:
        raise PreparationError(f"{path.name} exceeds the dependency evidence size limit") from None
    except OSError:
        raise PreparationError(f"{path.name} is missing or is not an owned regular file") from None


def _read_evidence_lines(path: Path, root: Path, max_bytes: int) -> list[str]:
    """Read an owned evidence file as UTF-8 lines.

    Args:
        path: The file to read.
        root: The directory from which no link may lead to ``path``.
        max_bytes: The most bytes the file may hold.

    Returns:
        The lines of the file, without line breaks.

    Raises:
        PreparationError: The file cannot be read as by :func:`_read_owned_bytes`, is
            empty, has an incomplete final line or holds more than ``_MAX_ROWS`` lines.
        UnicodeDecodeError: The file is not UTF-8.
    """
    data = _read_owned_bytes(path, root, max_bytes)
    if not data or not data.endswith(b"\n"):
        raise PreparationError(f"{path.name} is empty or has an incomplete final line")
    rows = data.decode("utf-8").splitlines()
    if len(rows) > _MAX_ROWS:
        raise PreparationError(f"{path.name} exceeds the dependency evidence row limit")
    return rows


def _unchecked_absolute_path(value: str, cwd: Path) -> Path:
    """Make a recorded path absolute against ``cwd`` without checking its spelling.

    Args:
        value: The path as recorded.
        cwd: The directory a relative path is read from.

    Returns:
        The absolute, lexically normalised path.
    """
    path = Path(value)
    # Normalised lexically: a recorded path is never resolved through links.
    return Path(os.path.normpath(path if path.is_absolute() else cwd / path))


def _absolute_path(value: str, cwd: Path) -> Path:
    """Make a recorded path absolute against ``cwd`` once its spelling is checked.

    Args:
        value: The path as recorded.
        cwd: The directory a relative path is read from.

    Returns:
        The absolute, lexically normalised path.

    Raises:
        PreparationError: The path is empty, longer than ``_MAX_PATH_CHARS`` characters
            or contains a control character.
    """
    if not value or len(value) > _MAX_PATH_CHARS or any(ord(char) < 32 for char in value):
        raise PreparationError("Dependency evidence contains an invalid or oversized path")
    return _unchecked_absolute_path(value, cwd)


@dataclass(slots=True)
class _FirstDefect:
    """Remembers the first deviation from complete, well-formed evidence.

    Attributes:
        problem: The first problem noted, or ``None``.
    """

    problem: str | None = None

    def note(self, problem: str) -> None:
        """Record ``problem`` unless an earlier one is already recorded."""
        self.problem = self.problem or problem


class _RecorderRow(NamedTuple):
    """One recorder line, split into its kind and path.

    Attributes:
        kind: ``PWD``, ``INPUT`` or ``OUTPUT``.
        value: The path as written, without TeX's quotes.
        absolute: The path made absolute against the build directory.
    """

    kind: str
    value: str
    absolute: Path


def _unquoted(value: str, number: int, defects: _FirstDefect) -> str:
    """Strip the quotes TeX adds around recorder paths that contain spaces.

    Args:
        value: The path as written in the recorder.
        number: The line number, for the defect message.
        defects: Where an unbalanced or empty quoted path is noted.

    Returns:
        The path without quotes; an unbalanced quote is stripped as well.
    """
    if not (value.startswith('"') or value.endswith('"')):
        return value
    if len(value) < 3 or not (value.startswith('"') and value.endswith('"')):
        defects.note(f"Malformed quoted recorder path at line {number}")
        return value.strip('"')
    return value[1:-1]


def _parse_recorder_row(
    row: str, number: int, cwd: Path, defects: _FirstDefect
) -> _RecorderRow | None:
    """Parse one recorder line as kind, path and absolute path.

    A path that fails the checks of :func:`_absolute_path` is noted as a defect and
    still made absolute.

    Args:
        row: The recorder line.
        number: The line number, for defect messages.
        cwd: The build directory that relative paths are read from.
        defects: Where malformed lines and paths are noted.

    Returns:
        The parsed line, or ``None`` for a malformed line to skip.
    """
    kind, separator, value = row.partition(" ")
    if not separator or kind not in _RECORDER_KINDS:
        defects.note(f"Malformed TeX recorder record at line {number}")
        return None
    value = _unquoted(value, number, defects)
    try:
        absolute = _absolute_path(value, cwd)
    except PreparationError as error:
        defects.note(str(error))
        absolute = _unchecked_absolute_path(value, cwd)
    return _RecorderRow(kind, value, absolute)


def read_recorder_trace(path: Path, root: Path, cwd: Path, max_bytes: int) -> RecorderTrace:
    """Read the recorder once; only an absent, foreign or oversized file is refused.

    Every INPUT row is kept even when the trace is malformed, so build checks
    still see what was read; the first defect withholds submission evidence.

    Args:
        path: The recorder file.
        root: The directory from which no link may lead to ``path``.
        cwd: The build directory: relative paths are read from it, and the recorded
            working directory must match it.
        max_bytes: The most bytes the recorder may hold.

    Returns:
        The trace, with the first defect it shows.

    Raises:
        PreparationError: The file is absent, linked, not regular, unreadable or larger
            than ``max_bytes``.
    """
    data = _read_owned_bytes(path, root, max_bytes)
    defects = _FirstDefect()
    if not data or not data.endswith(b"\n"):
        defects.note(f"{path.name} is empty or has an incomplete final line")
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as error:
        defects.note(str(error))
        text = data.decode("utf-8", errors="replace")
    rows = text.splitlines()
    if len(rows) > _MAX_ROWS:
        defects.note(f"{path.name} exceeds the dependency evidence row limit")
    inputs: list[RecordedPath] = []
    outputs: set[Path] = set()
    for number, row in enumerate(rows, 1):
        parsed = _parse_recorder_row(row, number, cwd, defects)
        if parsed is None:
            continue
        if parsed.kind == "PWD":
            if parsed.absolute != cwd:
                defects.note("TeX recorder working directory does not match the build")
        elif parsed.kind == "INPUT":
            inputs.append(RecordedPath(parsed.value, parsed.absolute))
        else:
            outputs.add(parsed.absolute)
    return RecorderTrace(tuple(inputs), frozenset(outputs), defects.problem)


def _rule_from_header(header: re.Match[str], rules: list[_LatexmkRule]) -> _LatexmkRule:
    """Start the rule a database header line names, if it is a new rule that did not fail.

    A rule latexmk never ran (run time zero) is kept and marked as such: latexmk records
    one, for example, for a supplied .bbl while no .bib file exists, or for a backend it
    is told not to run.

    Args:
        header: The match of the header line.
        rules: The rules read so far.

    Returns:
        The new rule, without inputs or generated files yet.

    Raises:
        PreparationError: The name repeats, ``_MAX_RULES`` rules were already read, the
            rule's last run failed, or it has no source or destination.
    """
    name, run_time, source, destination, _base, _check_time, last_result = header.groups()
    if any(rule.name == name for rule in rules) or len(rules) >= _MAX_RULES:
        raise PreparationError("Dependency database contains duplicate or too many rules")
    if last_result != "0":
        raise PreparationError(f"Dependency rule {name!r} did not complete successfully")
    if not source or not destination:
        raise PreparationError(f"Dependency rule {name!r} has no source or destination")
    return _LatexmkRule(name, source, destination, ran=float(run_time) > 0)


def _read_rule_row(
    rule: _LatexmkRule, section: _DatabaseSection, row: str, number: int
) -> _DatabaseSection:
    """Apply one line inside a rule to it, and return the section the next line is in.

    Args:
        rule: The rule the line belongs to; it receives the input or generated file.
        section: The section the line is in.
        row: The stripped line.
        number: The line number, for error messages.

    Returns:
        The section the next line is in.

    Raises:
        PreparationError: The line is malformed for its section, or an input has a size
            below -1.
    """
    match section:
        case _DatabaseSection.SOURCES if row == "(generated)":
            return _DatabaseSection.GENERATED
        case _DatabaseSection.GENERATED if row == "(rewritten before read)":
            return _DatabaseSection.REWRITTEN
        case _DatabaseSection.SOURCES if record := _INPUT.fullmatch(row):
            filename, _time, size, _digest, producer = record.groups()
            if int(size) < -1:
                raise PreparationError(f"Invalid dependency input size at line {number}")
            # Size -1: the file did not exist when latexmk last checked, so it was not read.
            if int(size) == -1:
                rule.missing.append(filename)
            else:
                rule.inputs.append((filename, producer))
        case _DatabaseSection.GENERATED | _DatabaseSection.REWRITTEN if (
            record := _PATH_ROW.fullmatch(row)
        ):
            rule.generated.add(record[1])
        case _:
            raise PreparationError(f"Malformed dependency database record at line {number}")
    return section


def _check_rule_graph(rules: list[_LatexmkRule], section: _DatabaseSection) -> None:
    """Check that every rule has inputs and every producer an input names is a rule.

    Args:
        rules: The rules of the database.
        section: The section the last line was in; only a complete rewritten section
            ends the database.

    Raises:
        PreparationError: There are no rules, the last rule is incomplete, a rule that ran
            has no inputs, or an input names a producer that is not a rule of the database.
    """
    if not rules or section is not _DatabaseSection.REWRITTEN:
        raise PreparationError("Dependency database lacks complete rule sections")
    names = {rule.name for rule in rules}
    for rule in rules:
        if rule.ran and not rule.inputs:
            raise PreparationError(f"Dependency rule {rule.name!r} has no recorded inputs")
        for _filename, producer in rule.inputs:
            if producer and producer not in names:
                raise PreparationError(f"Dependency database references missing rule {producer!r}")


def _parse_latexmk_database(rows: list[str]) -> list[_LatexmkRule]:
    """Parse the lines of a version 4 latexmk rule database.

    Args:
        rows: The lines of the database; there is at least one.

    Returns:
        The rules in database order.

    Raises:
        PreparationError: The database has another version, a record is malformed or
            incomplete, or a rule or the rule graph fails its checks.
    """
    if rows[0] != "# Fdb version 4":
        raise PreparationError("Only latexmk dependency database version 4 is supported")
    rules: list[_LatexmkRule] = []
    section = _DatabaseSection.START
    for number, raw in enumerate(rows[1:], 2):
        row = raw.strip()
        if header := _HEADER.fullmatch(row):
            if section not in {_DatabaseSection.START, _DatabaseSection.REWRITTEN}:
                raise PreparationError(f"Dependency database rule is incomplete at line {number}")
            rules.append(_rule_from_header(header, rules))
            section = _DatabaseSection.SOURCES
        elif not rules:
            raise PreparationError(f"Malformed dependency database record at line {number}")
        else:
            section = _read_rule_row(rules[-1], section, row, number)
    _check_rule_graph(rules, section)
    return rules


@dataclass(slots=True)
class _ObservedPaths:
    """Absolute paths the build read and the paths it generated, built up from the evidence.

    Attributes:
        inputs: The absolute paths the build read.
        generated: The absolute paths the build generated.
    """

    inputs: set[Path]
    generated: set[Path]


@dataclass(slots=True)
class _ClassifiedInputs:
    """The inputs of a build, sorted by where they came from.

    Attributes:
        project_inputs: The original project files, relative to the project.
        generated_files: The generated files read, by their name relative to the project or
            the output folder that holds them, with their absolute paths.
        generated_count: The number of generated or tool-written inputs.
        toolchain_count: The number of inputs below a toolchain or tool-state directory.
    """

    project_inputs: set[str] = field(default_factory=set)
    generated_files: dict[str, Path] = field(default_factory=dict)
    generated_count: int = 0
    toolchain_count: int = 0

    def add_generated(self, name: str, path: Path) -> None:
        """Count the generated file ``name`` at ``path`` as read."""
        self.generated_count += 1
        self.generated_files[name] = path


def _expected_primary(request: DependencyRequest) -> Path:
    """Return the file the engine writes first: ``.xdv`` for XeLaTeX, ``.pdf`` otherwise."""
    suffix = ".xdv" if request.engine == "xelatex" else ".pdf"
    return request.layout.output / (Path(request.main).stem + suffix)


def _verify_primary_output(request: DependencyRequest) -> _ObservedPaths:
    """Check the recorder shows the main file read and the primary output written.

    Args:
        request: The finished build.

    Returns:
        The recorder's inputs and outputs, as the start of the observed paths.

    Raises:
        PreparationError: The recorder evidence is missing, incomplete or defective, or
            it does not show the main file read or the primary output written.
    """
    recorder = request.recorder
    if recorder is None or not request.recorder_complete:
        raise PreparationError("The selected build has no complete TeX recorder evidence")
    if recorder.defect is not None:
        raise PreparationError(recorder.defect)
    observed = _ObservedPaths({item.absolute for item in recorder.inputs}, set(recorder.outputs))
    if request.layout.project / request.main not in observed.inputs:
        raise PreparationError("TeX recorder does not contain the selected main source")
    if _expected_primary(request) not in observed.generated:
        raise PreparationError("TeX recorder does not establish completion of the primary output")
    return observed


def _read_primary_rule(request: DependencyRequest) -> list[_LatexmkRule]:
    """Read latexmk's rule database and check its engine rule is this build's main to PDF.

    Args:
        request: The finished build.

    Returns:
        Every rule of the database.

    Raises:
        PreparationError: The database cannot be read or parsed, or its engine rule does
            not take the main file to the expected primary output or does not record
            reading the main file.
        UnicodeDecodeError: The database is not UTF-8.
    """
    layout = request.layout
    stem = Path(request.main).stem
    main_path = layout.project / request.main
    rules = _parse_latexmk_database(
        _read_evidence_lines(layout.output / f"{stem}.fdb_latexmk", layout.work, request.max_bytes)
    )
    primary = next((rule for rule in rules if rule.name == request.engine), None)
    if primary is None or _absolute_path(primary.source, layout.cwd) != main_path:
        raise PreparationError("Dependency database does not identify the selected main and engine")
    if not primary.ran:
        raise PreparationError(f"Dependency rule {primary.name!r} did not run")
    if _absolute_path(primary.destination, layout.cwd) != _expected_primary(request):
        raise PreparationError("Dependency database primary output does not match the build")
    if main_path not in {_absolute_path(path, layout.cwd) for path, _ in primary.inputs}:
        raise PreparationError("Dependency database does not record reading the selected main")
    return rules


def _merge_rule_evidence(
    request: DependencyRequest,
    rules: list[_LatexmkRule],
    observed: _ObservedPaths,
    preserved: Mapping[str, Path],
) -> None:
    """Add the sources, inputs and outputs of every rule that ran to what the recorder showed.

    An input that a rule produces counts as generated, unless that rule never ran or
    kept a supplied file unchanged. A rule that never ran contributes nothing.

    Args:
        request: The finished build.
        rules: The rules of latexmk's database.
        observed: The paths seen so far; updated in place.
        preserved: The destination of each controlled rule that kept a seeded xindy list,
            by rule name. latexmk records the destination even when the rule does not write.

    Raises:
        PreparationError: A rule's generated files lack its destination, the main file
            counts as generated, or a path fails the checks of :func:`_absolute_path`.
    """
    cwd = request.layout.cwd
    never_ran = {rule.name for rule in rules if not rule.ran}
    for rule in rules:
        if not rule.ran:
            continue
        observed.inputs.add(_absolute_path(rule.source, cwd))
        destinations = {_absolute_path(path, cwd) for path in rule.generated}
        if _absolute_path(rule.destination, cwd) not in destinations:
            raise PreparationError(f"Dependency rule {rule.name!r} lacks its generated output")
        kept = preserved.get(rule.name)
        observed.generated.update(path for path in destinations if path != kept)
        for filename, producer in rule.inputs:
            path = _absolute_path(filename, cwd)
            observed.inputs.add(path)
            if producer and producer not in never_ran and path != preserved.get(producer):
                observed.generated.add(path)
    if request.layout.project / request.main in observed.generated:
        raise PreparationError("The selected main source was marked as a generated file")


def _supplied_original(layout: BuildLayout, relative: str) -> bool:
    """Return whether ``relative`` is a regular, link-free file in the build copy and the source.

    Args:
        layout: The build's layout.
        relative: The project-relative name.

    Returns:
        ``True`` when both copies are plain files.
    """
    return is_link_free_regular_file(
        layout.project, layout.project / relative
    ) and is_link_free_regular_file(layout.source, layout.source / relative)


def _with_production_hint(problem: str, name: str) -> str:
    """Append what the generated file ``name`` holds and which tool writes it to ``problem``.

    Args:
        problem: The sentence that names the problem, without a final period.
        name: The file, as the message names it.

    Returns:
        The message, with the hint and the remedy when ``name`` is a generated file.
    """
    hint = production_hint(name)
    if hint is None:
        return problem
    return f"{problem}; {hint}: ship {name} beside the main file, or let the build run that tool"


def _classify_project_path(
    layout: BuildLayout, path: Path, observed: _ObservedPaths, result: _ClassifiedInputs
) -> None:
    """Count an input inside the build copy as generated or as an original project file.

    Args:
        layout: The build's layout.
        path: The input, below ``layout.project``.
        observed: Every path the build read and generated.
        result: The classification so far; updated in place.

    Raises:
        PreparationError: The input is neither generated nor a plain original file.
    """
    relative = path.relative_to(layout.project).as_posix()
    if path in observed.generated:
        result.add_generated(relative, path)
    elif _supplied_original(layout, relative):
        result.project_inputs.add(relative)
    else:
        raise PreparationError(
            _with_production_hint(
                "Observed project input is missing, generated without evidence, "
                f"or unsafe: {relative}",
                relative,
            )
        )


def _classify_output_path(
    layout: BuildLayout, path: Path, observed: _ObservedPaths, result: _ClassifiedInputs
) -> None:
    """Count an input inside the output folder as generated or as a seeded supplied file.

    A copy that ``build_workspace`` seeded and no rule rewrote stands for the supplied
    file it copies, which the build therefore needs.

    Args:
        layout: The build's layout.
        path: The input, below ``layout.output``.
        observed: Every path the build read and generated.
        result: The classification so far; updated in place.

    Raises:
        PreparationError: No rule generated the input and it is no seeded copy of a
            plain supplied file.
    """
    name = path.relative_to(layout.output).as_posix()
    if path in observed.generated:
        result.add_generated(name, path)
        return
    original = layout.seeded.get(path)
    if original is not None and _supplied_original(layout, original):
        result.project_inputs.add(original)
        return
    raise PreparationError(
        _with_production_hint(
            f"The build read {name} from its output folder, but no build rule generated it",
            name,
        )
    )


def _classify_inputs(request: DependencyRequest, observed: _ObservedPaths) -> _ClassifiedInputs:
    """Sort every input into an original project file, a generated file or a toolchain file.

    The build's own tool state counts as toolchain: the font cache luaotfload writes
    under ``TEXMFVAR`` and reads back is neither an original input nor a generated
    file to ship.

    Args:
        request: The finished build.
        observed: Every path the build read and generated.

    Returns:
        The original project inputs, the generated files read and the counts.

    Raises:
        PreparationError: An input is none of these, or an original is missing or
            linked, which makes the evidence unusable.
    """
    layout = request.layout
    roots = tuple(root.resolve() for root in request.resource_roots)
    if request.tool_state is not None:
        roots += (request.tool_state.resolve(),)
    owned = set(request.owned_inputs)
    result = _ClassifiedInputs()
    for path in sorted(observed.inputs):
        if path.is_relative_to(layout.project):
            _classify_project_path(layout, path, observed, result)
        elif path.is_relative_to(layout.output):
            _classify_output_path(layout, path, observed, result)
        elif path in owned and is_link_free_regular_file(layout.project.parent, path):
            result.generated_count += 1
        else:
            # Resolved once per input, not once per root: a TeX Live tree is deep in links.
            resolved = path.resolve()
            if not any(resolved.is_relative_to(root) for root in roots):
                raise PreparationError(
                    f"Observed input is outside declared source/toolchain paths: {path}"
                )
            result.toolchain_count += 1
    return result


def _never_created(request: DependencyRequest, rules: list[_LatexmkRule]) -> tuple[str, ...]:
    """Find the index and glossary files the run looked for that no tool wrote.

    Only files whose tool input has entries count: a ``main.nls`` is missing from the
    document when ``main.nlo`` holds entries, not when the nomenclature is empty.
    Bibliographies are left to the citation checks of the build log.

    Args:
        request: The finished build.
        rules: The rules of latexmk's database.

    Returns:
        The never-created files, relative to the output folder or, outside it, to the
        project, sorted.
    """
    layout, found = request.layout, set()
    for rule in rules:
        if not rule.ran:
            continue
        for filename in rule.missing:
            kind = generated_kind(filename)
            if kind is None or Path(filename).suffix == BIBLIOGRAPHY_SUFFIX:
                continue
            try:
                path = _absolute_path(filename, layout.cwd)
            except PreparationError:
                continue
            base = layout.output if path.is_relative_to(layout.output) else layout.project
            if path.is_relative_to(base) and any(
                _has_entries(path.with_suffix(suffix), layout.work) for suffix in kind.tool_inputs
            ):
                found.add(path.relative_to(base).as_posix())
    return tuple(sorted(found))


def _file_size(path: Path, root: Path) -> int | None:
    """Return the size of a readable regular file under ``root``, or ``None``."""
    try:
        with open_regular_file(path, root=root) as (_, size):
            return size
    except OSError:
        return None


def _has_entries(path: Path, root: Path) -> bool:
    """Return whether ``path`` is a non-empty regular file under ``root``."""
    return (_file_size(path, root) or 0) > 0


def _xindy_rule_outputs(request: DependencyRequest, rules: list[_LatexmkRule]) -> dict[str, Path]:
    """Map controlled glossary rules to outputs whose final auxiliary file specifies xindy.

    An xindy style in the auxiliary file means the rule keeps an existing list or makes
    a placeholder instead of running makeindex. latexmk records either as rule output.

    Args:
        request: The finished build.
        rules: The rules of latexmk's database.

    Returns:
        The matching rules that ran, mapped to their destinations in the output folder.
    """
    layout, outputs = request.layout, {}
    for rule in rules:
        suffix = Path(rule.destination).suffix
        tool_input = _XINDY_LIST_INPUTS.get(suffix)
        if not rule.ran or tool_input is None:
            continue
        if not rule.name.startswith(f"cusdep {tool_input[1:]} {suffix[1:]} "):
            continue
        path = _absolute_path(rule.destination, layout.cwd)
        if path.is_relative_to(layout.output) and _records_xindy_style(
            path.with_suffix(".aux"), layout.work, request.max_bytes
        ):
            outputs[rule.name] = path
    return outputs


def _empty_xindy_lists(
    request: DependencyRequest, rule_outputs: Mapping[str, Path], reads: set[Path]
) -> tuple[str, ...]:
    """Name empty xindy lists with entries to print, even if no rule ran for a supplied list."""
    layout = request.layout
    known = set(rule_outputs.values())
    empty = []
    for path in known | (layout.seeded.keys() & reads):
        tool_input = _XINDY_LIST_INPUTS.get(path.suffix)
        if tool_input is None or _file_size(path, layout.work) != 0:
            continue
        if path not in known and not _records_xindy_style(
            path.with_suffix(".aux"), layout.work, request.max_bytes
        ):
            continue
        if _has_entries(path.with_suffix(tool_input), layout.work):
            empty.append(path.relative_to(layout.output).as_posix())
    return tuple(sorted(empty))


def _records_xindy_style(aux: Path, root: Path, max_bytes: int) -> bool:
    """Return whether the last glossary style that ``aux`` records is a style for xindy.

    Args:
        aux: The ``.aux`` file of the build.
        root: The directory from which no link may lead to ``aux``.
        max_bytes: The most bytes read; a larger or unreadable file records no style.

    Returns:
        Whether the style file named last ends in ``.xdy``.
    """
    try:
        records = _GLOSSARY_STYLE_RECORD.findall(_read_owned_bytes(aux, root, max_bytes))
    except PreparationError:
        return False
    return bool(records) and records[-1].endswith(_XINDY_STYLE_SUFFIX)


def _matches_supplied_list(request: DependencyRequest, path: Path) -> bool:
    """Verify the final bytes: an earlier pass may have run makeindex before the style was xindy."""
    layout = request.layout
    if (name := layout.seeded.get(path)) is None:
        return False
    return _read_owned_bytes(path, layout.work, request.max_bytes) == _read_owned_bytes(
        layout.source / name, layout.source, request.max_bytes
    )


def collect_submission_dependencies(request: DependencyRequest) -> SubmissionDependencies:
    """Return the original project inputs of a build, or ``None`` with an actionable uncertainty.

    Any error from reading or checking the evidence becomes the uncertainty; nothing is
    raised for it.

    Args:
        request: The finished build.

    Returns:
        The dependencies, with the rules consulted and the counts, or without inputs and
        with the reason when the evidence cannot establish them.
    """
    try:
        observed = _verify_primary_output(request)
        rules = _read_primary_rule(request)
        xindy_outputs = _xindy_rule_outputs(request, rules)
        preserved = {
            name: path
            for name, path in xindy_outputs.items()
            if _matches_supplied_list(request, path)
        }
        _merge_rule_evidence(request, rules, observed, preserved)
        classified = _classify_inputs(request, observed)
    except (OSError, UnicodeError, ValueError, PreparationError) as error:
        return SubmissionDependencies(None, uncertainty=(str(error),))
    xindy = _empty_xindy_lists(request, xindy_outputs, observed.inputs)
    return SubmissionDependencies(
        classified.project_inputs,
        rules=tuple(rule.name for rule in rules if rule.ran),
        generated_inputs=classified.generated_count,
        toolchain_inputs=classified.toolchain_count,
        generated_reads=frozenset(classified.generated_files),
        # An empty list left for xindy is no generated list to ship.
        generated_files={
            name: path for name, path in classified.generated_files.items() if name not in xindy
        },
        never_created=tuple(sorted({*_never_created(request, rules), *xindy})),
        xindy_lists=xindy,
        workspace=request.layout.work,
    )
