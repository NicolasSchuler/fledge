r"""Literal manuscript metadata and ``\DocumentMetadata`` extraction from expanded TeX.

Title, author, affiliation, email and corresponding-author declarations are read from
the expanded document without executing TeX. ``read_literal_metadata`` returns only
declarations that are unique, literal and not placeholders, with the reasons the rest
stay unresolved, so the PDF metadata check can compare against them.
``extract_metadata`` returns every declaration per field for manuscript policies.
``accessibility_metadata`` reads the ``\DocumentMetadata`` declaration before
``\documentclass`` that asks LaTeX for a tagged PDF with a document language; it is not
a test of the PDF's accessibility.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType

from .analysed_source import AnalysedSource, reuse_or_analyse
from .expanded_document import ExpandedDocument
from .literal_text import is_placeholder_text, key_value_items, plain_argument_text, plain_text
from .tex_commands import COMMAND_DEFINITION_COMMANDS, TYPESET_ARGUMENT_COMMANDS
from .tex_lexer import Argument, Command
from .tex_spans import (
    ARGUMENT_CONDITIONALS,
    MacroDefinition,
    conditional_branches,
    defined_names,
    macro_definitions,
    opens_conditional,
)
from .uncertainty_reasons import CONDITIONAL_FLOW, context_reasons

# Metadata field names and the commands that declare each.
METADATA_COMMANDS: Mapping[str, frozenset[str]] = MappingProxyType(
    {
        "title": frozenset({"title"}),
        "author": frozenset({"author"}),
        "affiliation": frozenset({"affiliation"}),
        "email": frozenset({"email"}),
        "corresponding_author": frozenset({"correspondingauthor"}),
    }
)
# Commands that print an ORCID identifier.
ORCID_COMMANDS = frozenset({"orcid", "ORCID", "orcidlink"})
# What a \DocumentMetadata declaration needs for an accessible PDF, as reported.
DOCUMENT_METADATA_COMMAND = "\\DocumentMetadata declaration"
LANGUAGE_KEY = "lang key"
TAGGING_KEY = "tagging=on or a PDF/UA pdfstandard"
# Venue kits that declare the title and the authors with commands of their own, as ICML's
# \icmltitle{…} and \icmlauthor{Name}{affiliation key} and asmeconf's \SetAuthors{…} do;
# the first argument is the field.
_VENUE_METADATA_COMMANDS: Mapping[str, frozenset[str]] = MappingProxyType(
    {
        "title": frozenset({"icmltitle"}),
        "author": frozenset({"icmlauthor", "SetAuthors"}),
    }
)
# A word that stands for a macro parameter while the macro's replacement text is read.
_PARAMETER_WORD = "fledgemacroparameter"
# A replacement text that ends in a control word may read the groups after the use.
_ENDS_IN_CONTROL_WORD = re.compile(r"\\(?:[A-Za-z@]+|.)\s*\Z", re.S)
_CONDITIONAL_WORDS = frozenset({"else", "or", "fi"})
# A conditional with an \else has two branches.
_THEN_AND_ELSE = 2
# Commands of the classes that mark an author with a footnote, affiliation or
# corresponding-author key: elsarticle's \corref, \fnref and \tnoteref, llncs's \inst.
_AUTHOR_MARKS = frozenset({"corref", "fnref", "tnoteref", "inst"})
# Commands of packages and the kernel that typeset only some of their arguments, or none:
# conditionals with braced branches, such as etoolbox's \iftoggle{blind}{Anonymous}{Name},
# and the kernel's argument droppers.
_SELECTING_COMMANDS = ARGUMENT_CONDITIONALS | {
    "@gobble",
    "@gobbletwo",
    "@gobblefour",
    "@firstoftwo",
    "@secondoftwo",
    "phantom",
    "hphantom",
    "vphantom",
}


@dataclass(frozen=True, slots=True)
class MetadataValue:
    r"""One declaration of a metadata field and what is unclear about it.

    Attributes:
        path: The source file of the declaration, or ``None``.
        line: The line of the declaration, or ``None``.
        value: The plain text of the declaration's argument.
        uncertainty: Why the argument or the control flow around it is unclear.
        placeholder: Whether the value is placeholder text.
        start: The offset of the declaration in the expanded document.
        literal: Whether the declaration gives literal text that a command beside it
            cannot take away: its only unclear constructs are commands of the class or
            packages, such as llncs's ``\inst``, not macros the project defines. Its value
            may still be unclear for a comparison with the PDF's properties.
        present: Whether it is literal, not placeholder text, and runs where it stands.
    """

    path: str | None
    line: int | None
    value: str
    uncertainty: list[str]
    placeholder: bool
    start: int
    literal: bool = False
    present: bool = False

    def as_dict(self) -> dict[str, object]:
        """Render the declaration as report details."""
        return {
            "path": self.path,
            "line": self.line,
            "value": self.value,
            "uncertainty": self.uncertainty,
            "placeholder": self.placeholder,
        }


@dataclass(frozen=True, slots=True)
class _PrintedArguments:
    """Which braced arguments of a use one definition of a macro is known to typeset.

    Attributes:
        parameters: How many braced arguments the definition reads.
        typed: The indexes, below ``parameters``, of the arguments its replacement text
            typesets whichever way its conditionals go.
        trailing: Whether groups after those arguments stay ordinary text: they do unless
            the replacement text ends in a control word that may read them.
    """

    parameters: int
    typed: frozenset[int]
    trailing: bool

    def prints(self, index: int) -> bool:
        """Return whether the argument at ``index`` of a use is typeset."""
        return index in self.typed if index < self.parameters else self.trailing


class _StandingText:
    r"""The literal text of a declaration that no construct in it can take away.

    A command of the class or a package, such as llncs's ``\inst`` or ``\orcidlink``, and
    a macro the project defines without arguments stand beside the text and leave it in
    place. A conditional may skip its text, so it is left out, and so are the arguments
    of a package conditional with braced branches (``\iftoggle``) and of a command that
    drops arguments (``\@gobble``); a stray ``\else`` or
    ``\fi`` and a project environment leave nothing certain. A project macro keeps the
    text of an argument only when every definition of it typesets that argument in each
    branch of its conditionals, as ``\newcommand\rev[1]{\ifshow{\color{blue}#1}\else#1\fi}``
    does; ``\newcommand\hide[1]{}`` drops it, and a macro whose definition Fledge cannot
    read may drop any argument. Inside such a definition a parameter counts as typeset
    only in a bare group or in the argument of a command that typesets its arguments
    (``TYPESET_ARGUMENT_COMMANDS``): what another command does with it is not known.

    Args:
        document: The expanded document.
    """

    def __init__(self, document: ExpandedDocument) -> None:
        self._document = document
        self._project = defined_names(document.commands)
        self._definitions: dict[str, list[MacroDefinition]] | None = None
        self._optional: set[int] = set()
        # ``None`` marks a macro whose arguments may all be dropped, also while it is read.
        self._printed: dict[str, list[_PrintedArguments] | None] = {}

    def of(self, command: Command) -> str:
        """Return the standing text of a declaration's first argument, whitespace collapsed.

        Text without a letter, such as a lone affiliation number, is no name or title, so
        it gives an empty result.
        """
        if not command.arguments:
            return ""
        argument = command.arguments[0]
        raw = self._blanked(argument.start, argument.end)
        if raw is None:
            return ""
        text, _ = plain_text(raw)
        return " ".join(text.split()) if any(char.isalpha() for char in text) else ""

    def _blanked(self, start: int, end: int) -> str | None:
        """Return the text between two offsets with its conditionals and dropped arguments blank.

        The identifier of an ORCID command and the key of an author mark are blank too:
        they are typeset, but they are no name.

        Args:
            start: The first offset.
            end: The offset just past the text.

        Returns:
            The text, as long as before, or ``None`` when nothing in it is certain.
        """
        document = self._document
        raw = list(document.text[start:end])
        blanked = [
            (begin, stop + len("\\fi"))
            for begin, stop in document.conditionals
            if start <= begin and stop + len("\\fi") <= end
        ]
        for begin, stop in blanked:
            raw[begin - start : stop - start] = " " * (stop - begin)
        for command in document.between(start, end):
            if any(begin <= command.start < stop for begin, stop in blanked):
                continue
            if self._uncertain(command):
                return None
            marks = command.arguments[:1] if _no_name(command) else []
            for argument in [*self._dropped(command), *marks]:
                stop = min(end, argument.end + 1)
                raw[argument.start - 1 - start : stop - start] = " " * (stop - argument.start + 1)
                blanked.append((argument.start - 1, stop))
        return "".join(raw)

    def _uncertain(self, command: Command) -> bool:
        """Return whether a command outside every closed conditional leaves nothing certain."""
        if command.named:
            return False
        # A stray branch word, or a command whose name is built where it stands.
        if opens_conditional(command) or command.name in _CONDITIONAL_WORDS | {"csname"}:
            return True
        return (
            command.name == "begin"
            and bool(command.arguments)
            and f"begin{{{command.arguments[0].value.strip()}}}" in self._project
        )

    def _dropped(self, command: Command, *, in_definition: bool = False) -> list[Argument]:
        """Return the arguments of a command that it may not typeset.

        Args:
            command: The command, in a declaration or in a replacement text.
            in_definition: Whether the command stands in the replacement text of a project
                macro, where only commands known to typeset their arguments keep them.

        Returns:
            The arguments that may be dropped.
        """
        if command.named:
            return []
        if command.name not in self._project:
            unknown = in_definition and command.name not in TYPESET_ARGUMENT_COMMANDS
            return list(command.arguments) if unknown or command.name in _SELECTING_COMMANDS else []
        definitions = self._printed_arguments(command.name)
        if definitions is None:
            return list(command.arguments)
        return [
            argument
            for index, argument in enumerate(command.arguments)
            if not all(definition.prints(index) for definition in definitions)
        ]

    def _printed_arguments(self, name: str) -> list[_PrintedArguments] | None:
        """Read which arguments each definition of a project macro typesets, once per name."""
        if name in self._printed:
            return self._printed[name]
        self._printed[name] = None
        if self._definitions is None:
            self._definitions, self._optional = _definitions_of(self._document)
        definitions = self._definitions.get(name)
        if not definitions:
            return None
        printed = [self._read_definition(definition) for definition in definitions]
        self._printed[name] = printed
        return printed

    def _read_definition(self, definition: MacroDefinition) -> _PrintedArguments:
        """Read which braced arguments one definition typesets."""
        # With an optional first argument, #1 is the option and the braced ones follow it.
        shift = 1 + int(definition.start in self._optional)
        typed = frozenset(
            index
            for index in range(definition.parameters)
            if self._always_typed(definition.start, definition.end, index + shift)
        )
        body = self._document.text[definition.start : definition.end]
        return _PrintedArguments(
            definition.parameters, typed, not _ENDS_IN_CONTROL_WORD.search(body)
        )

    def _always_typed(self, start: int, end: int, number: int) -> bool:
        """Return whether replacement text typesets parameter ``number`` whichever branch runs.

        Args:
            start: Where the replacement text, or a branch of it, starts.
            end: The offset just past it.
            number: The parameter number, as in ``#1``.

        Returns:
            ``True`` when the parameter is typeset outside every conditional, or in both
            branches of one; dropped by nothing the literal scan or a project macro drops.
        """
        document = self._document
        commands = document.between(start, end)
        raw = list(document.text[start:end])
        blanked: list[tuple[int, int]] = []
        for index, command in enumerate(commands):
            if command.named or any(begin <= command.start < stop for begin, stop in blanked):
                continue
            if opens_conditional(command):
                found = conditional_branches(commands, index)
                stop = end if found is None else min(end, found[1])
                branches = [] if found is None else found[0]
                if len(branches) == _THEN_AND_ELSE and all(
                    self._always_typed(begin, finish, number) for begin, finish in branches
                ):
                    return True
                raw[command.start - start : stop - start] = " " * (stop - command.start)
                blanked.append((command.start, stop))
                continue
            if self._uncertain(command):
                return False
            for argument in self._dropped(command, in_definition=True):
                stop = min(end, argument.end + 1)
                raw[argument.start - 1 - start : stop - start] = " " * (stop - argument.start + 1)
                blanked.append((argument.start - 1, stop))
        marked = re.sub(rf"(?<!#)#{number}(?!\d)", f" {_PARAMETER_WORD} ", "".join(raw))
        text, _ = plain_text(marked)
        return _PARAMETER_WORD in text.split()


def is_orcid_command(command: Command) -> bool:
    r"""Return whether a command takes an ORCID iD: ``\orcid``, llncs's ``\orcidID`` and others.

    Any command whose name holds "orcid" counts, so a class or project macro that passes
    an identifier on is read too.
    """
    return command.name in ORCID_COMMANDS or "orcid" in command.name.casefold()


def _no_name(command: Command) -> bool:
    r"""Return whether a command's first argument is typeset but names no one.

    An ORCID command's identifier, and the key of an author mark such as Elsevier's
    ``\corref{cor1}`` or llncs's ``\inst{1}``, stand beside a name; alone, they are no
    author.
    """
    return not command.named and (is_orcid_command(command) or command.name in _AUTHOR_MARKS)


def _definitions_of(
    document: ExpandedDocument,
) -> tuple[dict[str, list[MacroDefinition]], set[int]]:
    r"""Return the definitions of each name and the bodies that take an optional argument.

    Args:
        document: The expanded document.

    Returns:
        The readable definitions by name, and the offsets where the replacement text of a
        definition with an optional first argument (``\newcommand\x[2][default]{…}``)
        starts.
    """
    commands = document.commands
    definitions: dict[str, list[MacroDefinition]] = {}
    for definition in macro_definitions(document.text, commands):
        definitions.setdefault(definition.name, []).append(definition)
    optional = set()
    for index, command in enumerate(commands[:-1]):
        named = commands[index + 1]
        if command.name not in COMMAND_DEFINITION_COMMANDS or named.named_by != command.name:
            continue
        if named.arguments:
            options, body = named.options, named.arguments[0]
        elif len(command.arguments) > 1:
            options, body = command.options, command.arguments[1]
        else:
            continue
        if len(options) > 1:
            optional.add(body.start)
    return definitions, optional


def _argument_text(document: ExpandedDocument, command: Command) -> tuple[str, list[str]]:
    r"""Return a declaration's literal text and the constructs that leave it unclear.

    A conditional inside the argument whose branches type no text, such as
    ``\title{Study\ifdefined\final\thanks{Funding}\fi}``, leaves the rest as the value;
    one that may type text keeps the value unclear.

    Args:
        document: The expanded document.
        command: The declaration.

    Returns:
        The text and its unresolved constructs, as ``plain_argument_text`` gives them.
    """
    value, unknown = plain_argument_text(command)
    if not unknown or not command.arguments:
        return value, unknown
    argument = command.arguments[0]
    raw = list(document.text[argument.start : argument.end])
    blanked = False
    for start, end in document.conditionals:
        if not argument.start <= start < end < argument.end:
            continue
        stop = end + len("\\fi")
        if not _types_nothing(document, start, stop):
            return value, unknown
        raw[start - argument.start : stop - argument.start] = " " * (stop - start)
        blanked = True
    if not blanked:
        return value, unknown
    outside, unclear = plain_text("".join(raw))
    if outside.strip() and not unclear:
        return " ".join(outside.split()), []
    return value, unknown


def _types_nothing(document: ExpandedDocument, start: int, stop: int) -> bool:
    r"""Return whether a conditional's text holds nothing but its control words and notes.

    Args:
        document: The expanded document.
        start: The offset of the conditional's opening ``\if…``.
        stop: The offset just after its ``\fi``.

    Returns:
        ``True`` when, without its control words and named operands, the conditional
        gives no literal text and nothing unclear, as a lone ``\thanks`` does.
    """
    raw = list(document.text[start:stop])
    for command in document.between(start, stop):
        if command.named or opens_conditional(command) or command.name in {"else", "or", "fi"}:
            end = command.name_end
            raw[command.start - start : end - start] = " " * (end - command.start)
    text, unclear = plain_text("".join(raw))
    return not text.strip() and not unclear


def extract_metadata(
    document: ExpandedDocument,
) -> tuple[dict[str, list[MetadataValue]], list[str]]:
    """Read every declaration of each metadata field.

    A declaration is literal when text in it stands whatever the constructs beside it
    are (:class:`_StandingText`); a command the scan does not know leaves the value
    unclear for a comparison but does not take that text away.

    Args:
        document: The expanded document to read.

    Returns:
        The declarations of every field in ``METADATA_COMMANDS`` and its venue spellings,
        in source order, and the document's source-graph gaps.
    """
    values: dict[str, list[MetadataValue]] = {name: [] for name in METADATA_COMMANDS}
    declared = {
        command: name
        for name, commands in METADATA_COMMANDS.items()
        for command in commands | _VENUE_METADATA_COMMANDS.get(name, frozenset())
    }
    standing = _StandingText(document)
    for command in document.commands:
        name = declared.get(command.name)
        if name is None or command.named:
            continue
        value, unknown = _argument_text(document, command)
        placeholder = is_placeholder_text(value)
        kept = standing.of(command)
        literal = bool(kept)
        context = context_reasons(command, document.conditionals, "metadata")
        unknown.extend(context)
        location = document.location(command.start)
        values[name].append(
            MetadataValue(
                location.path,
                location.line,
                value,
                unknown,
                placeholder,
                command.start,
                literal,
                literal and not placeholder and not is_placeholder_text(kept) and not context,
            )
        )
    # Metadata lives in the preamble, so only the declarations' own arguments and the
    # control flow around each declaration bear on this reading; the source-graph gaps
    # matter only where a field was not found.
    return values, list(document.graph_uncertainty)


def read_literal_metadata(
    root: Path,
    main: str | None,
    fields: tuple[str, ...] | None = None,
    *,
    analysed: AnalysedSource | None = None,
) -> tuple[dict[str, str], list[str]]:
    """Return canonical, unambiguous literal values and any interpretation gaps.

    Only title/author/affiliation/email/correspondingauthor commands are supported.
    Multiple declarations may represent overwrites or repeated authors and are
    consequently not returned as a resolved PDF metadata value.

    Args:
        root: The project root to analyse.
        main: The main file as the caller named it; ``None`` selects the single document
            root.
        fields: The fields to read; when given, only their values and field-specific
            uncertainty are returned, while uncertainty about the source graph still
            applies to every selection. ``None`` reads every field.
        analysed: The source analysis of the same root and main file, shared with other
            checks.

    Returns:
        The value of each field with a single unclear-free, non-placeholder, non-empty
        declaration, and the sorted, distinct interpretation gaps.
    """
    metadata, reasons = extract_metadata(reuse_or_analyse(root, main, analysed).expanded)
    values: dict[str, str] = {}
    for key, declarations in metadata.items():
        if fields is not None and key not in fields:
            continue
        if len(declarations) > 1:
            reasons.append(f"multiple {key} declarations have unresolved combination semantics")
        for declaration in declarations:
            reasons.extend(declaration.uncertainty)
        if len(declarations) == 1:
            only = declarations[0]
            if not only.uncertainty and not only.placeholder and only.value:
                values[key] = only.value
    return values, sorted(set(reasons))


@dataclass(frozen=True, slots=True)
class AccessibilityMetadata:
    r"""What the ``\DocumentMetadata`` declaration says about a tagged, language-tagged PDF.

    Attributes:
        location: The path and line of the declaration, or of the main file without a line
            when there is none.
        missing: What is missing, in the order ``DOCUMENT_METADATA_COMMAND``,
            ``LANGUAGE_KEY``, ``TAGGING_KEY``; empty when nothing is.
        uncertainty: Why the declaration could not be read; when there is any, ``missing``
            is empty.
        offset: Where the declaration is in the expanded text, or else the class
            declaration before which it belongs; ``None`` without either.
    """

    location: dict[str, object]
    missing: list[str]
    uncertainty: list[str]
    offset: int | None = None


def _asks_for_tagging(items: list[tuple[str, str | None]]) -> bool:
    """Return whether ``key=value`` items switch tagging on or name a PDF/UA standard."""
    for key, value in items:
        words = (value or "").casefold().replace(" ", "")
        if key == "tagging" and words == "on":
            return True
        if key == "pdfstandard" and any(item.startswith("ua") for item in words.split(",")):
            return True
    return False


def accessibility_metadata(document: ExpandedDocument) -> AccessibilityMetadata:
    r"""Read the ``\DocumentMetadata`` declaration before ``\documentclass``.

    LaTeX reads the declaration only before the class. It asks for a tagged PDF with
    ``tagging=on`` or a PDF/UA ``pdfstandard``, and ``lang`` names the document language.
    A declaration inside a group or conditional, one with a nonliteral argument, a
    conditional before the class, and a document without a literal class declaration
    leave the result unclear.

    Args:
        document: The expanded document.

    Returns:
        What the declaration lacks, or why it could not be read.
    """
    main: dict[str, object] = {"path": document.graph.main, "line": None}
    class_offset = next(
        (command.start for command in document.commands if command.name == "documentclass"),
        None,
    )
    if class_offset is None:
        # Without the class declaration the preamble cannot be told from the body.
        return AccessibilityMetadata(
            main, [], document.graph_uncertainty or ["no literal \\documentclass declaration"]
        )
    declaration = next(
        (
            command
            for command in document.commands
            if command.name == "DocumentMetadata" and command.start < class_offset
        ),
        None,
    )
    reasons: list[str] = []
    if declaration is None:
        if any(start < class_offset for start, _ in document.conditionals):
            reasons.append(f"{CONDITIONAL_FLOW} before \\documentclass")
        missing = [] if reasons else [DOCUMENT_METADATA_COMMAND]
        return AccessibilityMetadata(main, missing, reasons, class_offset)
    location = document.located(declaration.start)
    reasons.extend(context_reasons(declaration, document.conditionals, "DocumentMetadata"))
    value = declaration.arguments[0].value if declaration.arguments else ""
    if "\\" in value or not declaration.arguments:
        reasons.append("DocumentMetadata is not a literal argument")
    if reasons:
        return AccessibilityMetadata(location, [], reasons, declaration.start)
    items = key_value_items(value)
    missing = [
        *([] if any(key == "lang" and item for key, item in items) else [LANGUAGE_KEY]),
        *([] if _asks_for_tagging(items) else [TAGGING_KEY]),
    ]
    return AccessibilityMetadata(location, missing, [], declaration.start)
