r"""Bounded, source-only submission fields; unresolved content remains visible.

Owns extracting and converting a manuscript's ``title``, ``abstract``, and ``keywords``
declarations from an expanded literal source graph into single-line plain-text drafts
(``SubmissionField``, ``convert_text``, ``read_submission_text``). Uses a deliberately
small grammar without executing TeX: unknown macros, non-trivial math, locally defined
commands, active characters, and ambiguous or conditional declarations stay visible as
review issues rather than being guessed or silently dropped.

Does not own: the ``fledge submission-text`` CLI adapter (``submission_text_command``),
expanding ``\input`` trees (``expanded_document``), or scanning project macro definitions
(``submission_definitions``).
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import ClassVar, Literal, NamedTuple, final, get_args

from ...core.text_safety import escape_single_line_text, is_unsafe_character
from ...tex.expanded_document import (
    ExpandedDocument,
    environment_regions,
    expand_document,
)
from ...tex.literal_text import ACCENT_MARKS, KEYWORD_ENVIRONMENTS, LETTER_COMMANDS, TEXT_WRAPPERS
from ...tex.tex_commands import OBSOLETE_FONT_SWITCHES
from ...tex.tex_lexer import (
    MAX_ARGUMENT_CHARS,
    Argument,
    Command,
    ParseLimitExceeded,
    read_group,
    scan_source_commands,
    skip_space,
)
from ...tex.tex_spans import (
    conditional_branches,
    definition_spans,
    in_conditional,
    in_half_open_span,
    merge_spans,
    opens_conditional,
)
from ._definitions import TEXT_CONTROL_SEQUENCE, local_definitions

FieldName = Literal["title", "abstract", "keywords"]
FIELD_NAMES: tuple[FieldName, ...] = get_args(FieldName)
FieldStatus = Literal["ready", "empty", "missing", "unresolved"]
# The commands and environments that declare a field.
_FIELD_DECLARATIONS = frozenset(FIELD_NAMES) | KEYWORD_ENVIRONMENTS

_ACCENTS = ACCENT_MARKS
_SYMBOLS = {
    "LaTeX": "LaTeX",
    "TeX": "TeX",
    **LETTER_COMMANDS,
    "textendash": "–",
    "textemdash": "—",
}
_GREEK = dict(
    zip(
        "alpha beta gamma delta epsilon theta lambda mu pi rho sigma tau phi psi omega".split(),
        "α β γ δ ε θ λ μ π ρ σ τ φ ψ ω".split(),
        strict=True,
    )
)
# Inline mathematics that reads as plain text: no scripts, fractions or macros.
_PLAIN_MATH = re.compile(r"[A-Za-z0-9α-ω\s=+−.,()<>/\-]+")
_VERBATIM_URL_COMMANDS = frozenset({"url", "nolinkurl", "path"})
# Wrappers that restore ordinary punctuation inside typewriter text.
_ROMAN_WRAPPERS = frozenset({"textrm", "textsf", "textnormal"})
# Font switches that keep punctuation as typed, and those that restore ordinary punctuation.
_TYPEWRITER_SWITCHES = frozenset({"ttfamily", "tt"})
_ROMAN_SWITCHES = frozenset({"normalfont", "rmfamily", "sffamily", "rm", "sf"})
# Commands that change how the text that follows looks, not what it says: font shape,
# series, family and size, the obsolete two-letter switches, and paragraph switches.
_FONT_SWITCHES = frozenset(
    {
        *"em itshape slshape scshape upshape bfseries mdseries protect noindent".split(),
        *"tiny scriptsize footnotesize small normalsize large Large LARGE huge Huge".split(),
        *_TYPEWRITER_SWITCHES,
        *_ROMAN_SWITCHES,
        *OBSOLETE_FONT_SWITCHES,
    }
)
_LIGATURES = (("---", "—"), ("--", "–"), ("``", "“"), ("''", "”"))
# Line breaks take an optional bracketed length or priority; other spacing does not,
# so a bracket after them is ordinary text.
_LINE_BREAK_COMMANDS = frozenset({"\\", "linebreak"})
_MAX_GROUP_DEPTH = 32


@dataclass(frozen=True, slots=True)
class SubmissionField:
    """One field's copy-ready draft, or why it cannot be exported as is.

    Attributes:
        status: Whether the field is ready, empty, missing or unresolved.
        draft: The converted text of the single declaration; empty when there is not
            exactly one.
        locations: The path and line of each declaration.
        issues: The review notes that keep the field from being ready, sorted and without
            repeats.
        candidates: The draft of every declaration when there are several; empty otherwise.
    """

    status: FieldStatus
    draft: str = ""
    locations: list[dict[str, object]] = field(default_factory=list)
    issues: list[str] = field(default_factory=list)
    candidates: list[str] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class _ConversionContext:
    r"""What holds for one field and for the groups nested inside it.

    Attributes:
        keyword_separators: Whether ``\sep`` and ``\and`` separate keywords with ``"; "``
            instead of a space.
        redefined_commands: The commands the project defines, which are kept verbatim and
            reported.
        literal_punctuation: Whether ligatures and quote pairs stay as typed.
        depth: How deeply the current group is nested in the field.
    """

    keyword_separators: bool = False
    redefined_commands: frozenset[str] = frozenset()
    # Typewriter text keeps "--" and quote pairs as typed.
    literal_punctuation: bool = False
    depth: int = 0

    def nested(self, *, literal_punctuation: bool) -> _ConversionContext:
        """Return the context of a group nested one level deeper.

        Args:
            literal_punctuation: Whether the nested group keeps ligatures and quote pairs as
                typed.

        Returns:
            A copy of this context with the depth increased by one.
        """
        return replace(self, depth=self.depth + 1, literal_punctuation=literal_punctuation)


class _ControlWord(NamedTuple):
    """A control sequence in the field and the first group that follows it.

    Attributes:
        start: The offset of the backslash.
        name: The name of the control sequence, without the backslash.
        stop: The offset just after the name.
        cursor: The offset after any spaces that follow the name.
        argument: The group that starts at ``cursor``, or ``None``.
    """

    start: int
    name: str
    stop: int
    cursor: int
    argument: Argument | None


def _mask_comments(value: str) -> str:
    r"""Blank comments so their braces do not delimit groups, keeping every offset.

    Escaped characters such as ``\%`` and the verbatim arguments of URL commands are not
    comments and stay as they are.

    Args:
        value: The field text.

    Returns:
        The text with each comment replaced by spaces up to its line break.
    """
    masked = list(value)
    cursor = 0
    while cursor < len(value):
        if value[cursor] == "\\":
            token = TEXT_CONTROL_SEQUENCE.match(value, cursor)
            if token and token.group(1) in _VERBATIM_URL_COMMANDS:
                literal = read_group(value, skip_space(value, token.end()))
                if literal is not None:
                    cursor = literal.end + 1
                    continue
            cursor += 2
        elif value[cursor] == "%":
            end = value.find("\n", cursor)
            end = len(value) if end < 0 else end
            masked[cursor:end] = " " * (end - cursor)
            cursor = end
        else:
            cursor += 1
    return "".join(masked)


_Handler = Callable[["_Converter", _ControlWord], int]


def _handler_table(*groups: tuple[Iterable[str], _Handler]) -> dict[str, _Handler]:
    """Map every command name to its handler; a name in two groups is a programming error.

    Args:
        *groups: Pairs of command names and the handler that converts them.

    Returns:
        The handler of each command name.

    Raises:
        RuntimeError: A command name appears in more than one group.
    """
    table: dict[str, _Handler] = {}
    for names, handler in groups:
        for name in names:
            if name in table:
                raise RuntimeError(f"Command \\{name} is assigned to more than one text handler")
            table[name] = handler
    return table


@final
class _Converter:
    r"""Converts one field or group; unknown constructs are kept verbatim and reported.

    Attributes:
        value: The text of the field or group being converted.
        context: What holds for this group; ``\normalfont`` changes it for the rest of the
            group.
        out: The converted pieces so far.
        issues: The review notes so far.
    """

    def __init__(self, value: str, context: _ConversionContext) -> None:
        self.value = value
        self.context = context
        self.out: list[str] = []
        self.issues: list[str] = []
        self._grouped = value
        # The lexer's view of the field, read once a conditional needs it.
        self._commands: list[Command] | None = None

    def convert(self) -> tuple[str, list[str]]:
        """Convert the text, reporting what needs manual review.

        Text nested deeper than ``_MAX_GROUP_DEPTH`` groups or longer than
        ``MAX_ARGUMENT_CHARS`` is returned unconverted with a single issue. Unsafe
        characters other than line breaks and tabs are reported, because the draft shows
        them as escapes and is never copy-ready.

        Returns:
            The converted fragments joined with their whitespace intact, and any issues.
        """
        value = self.value
        if self.context.depth > _MAX_GROUP_DEPTH or len(value) > MAX_ARGUMENT_CHARS:
            return value, ["Text exceeds bounded conversion limits"]
        # The draft shows these characters as escapes, so the export is never copy-ready.
        if any(is_unsafe_character(char) and char not in "\n\r\t" for char in value):
            self.issues.append(
                "Unsupported control, directional, private-use or unassigned character "
                "needs manual review"
            )
        # Payloads keep their comments for conversion; only group matching skips them.
        self._grouped = _mask_comments(value)
        position = 0
        while position < len(value):
            position = self._step(position)
        return "".join(self.out), self.issues

    def _group(self, start: int, opening: str = "{", closing: str = "}") -> Argument | None:
        """Read the balanced group at ``start``, ignoring delimiters inside comments.

        Args:
            start: The offset of the opening delimiter.
            opening: The opening delimiter.
            closing: The closing delimiter.

        Returns:
            The group with its value taken from the text with comments, or ``None`` when no
            balanced group starts there.
        """
        argument = read_group(self._grouped, start, opening, closing)
        if argument is not None:
            return replace(argument, value=self.value[argument.start : argument.end])
        return None

    def _step(self, position: int) -> int:
        """Convert the comment, math, command, group or character at ``position``.

        An unclosed group and an unmatched closing brace are reported and kept as characters.

        Args:
            position: The offset of the construct.

        Returns:
            The offset after the construct.
        """
        match self.value[position]:
            case "%":
                return self._comment(position)
            case "$":
                return self._math(position)
            case "\\":
                return self._control_sequence(position)
            case "{":
                argument = self._group(position)
                if argument is not None:
                    return self._nested(
                        argument, literal_punctuation=self.context.literal_punctuation
                    )
                self.issues.append("Unclosed group")
            case "}":
                self.issues.append("Unmatched closing brace")
        return self._character(position)

    def _character(self, position: int) -> int:
        """Convert one plain character.

        A tie becomes a space, and dash and quote ligatures become their typographic
        characters unless punctuation stays literal.

        Args:
            position: The offset of the character.

        Returns:
            The offset after the character or ligature.
        """
        char = self.value[position]
        if char == "~":
            self.out.append(" ")
            return position + 1
        if not self.context.literal_punctuation:
            for ligature, replacement in _LIGATURES:
                if self.value.startswith(ligature, position):
                    self.out.append(replacement)
                    return position + len(ligature)
        self.out.append(char)
        return position + 1

    def _comment(self, position: int) -> int:
        """Skip a comment, its line break and the spaces and tabs that start the next line.

        Args:
            position: The offset of the ``%``.

        Returns:
            The offset of the next text after the comment.
        """
        value = self.value
        end = value.find("\n", position)
        position = len(value) if end < 0 else end + 1
        while position < len(value) and value[position] in " \t":
            position += 1
        return position

    def _math(self, position: int) -> int:
        """Convert inline math that reads as plain text; keep the rest verbatim and report it.

        Greek letter commands the project does not define become their letters. Scripts,
        fractions, other macros and unclosed mathematics are kept as typed, with an issue.

        Args:
            position: The offset of the opening ``$``.

        Returns:
            The offset after the closing ``$``, or the end of the text when there is none.
        """
        value = self.value
        end = position + 1
        while end < len(value) and (value[end] != "$" or value[end - 1] == "\\"):
            end += 1
        fragment = value[position : min(end + 1, len(value))]
        math = value[position + 1 : end]
        for name, symbol in _GREEK.items():
            if name not in self.context.redefined_commands:
                math = re.sub(r"\\" + name + r"\b", symbol, math)
        # No scripts, fractions, macros, displays, or implicit symbol substitutions. An
        # escaped percent sign, as in $20.5\%$, reads as plain text; a bare one starts a
        # comment.
        plain = math.replace("\\%", "")
        if end < len(value) and plain.strip() and _PLAIN_MATH.fullmatch(plain):
            self.out.append(math.replace("\\%", "%"))
        else:
            self.out.append(fragment)
            self.issues.append("Mathematics needs manual conversion: " + fragment)
        return min(end + 1, len(value))

    def _nested(self, argument: Argument, *, literal_punctuation: bool) -> int:
        """Convert a group in a context one level deeper and add its text and issues.

        Args:
            argument: The group to convert.
            literal_punctuation: Whether the group keeps ligatures and quote pairs as typed.

        Returns:
            The offset after the group's closing delimiter.
        """
        context = self.context.nested(literal_punctuation=literal_punctuation)
        text, issues = _Converter(argument.value, context).convert()
        self.out.append(text)
        self.issues.extend(issues)
        return argument.end + 1

    def _control_sequence(self, position: int) -> int:
        """Convert the control sequence at ``position`` with its handler.

        A command the project defines is kept verbatim, and so is one without a handler; both
        are reported. A trailing backslash is kept and reported.

        Args:
            position: The offset of the backslash.

        Returns:
            The offset after the converted construct.
        """
        token = TEXT_CONTROL_SEQUENCE.match(self.value, position)
        if token is None:
            self.out.append("\\")
            self.issues.append("Trailing backslash")
            return position + 1
        stop = token.end()
        cursor = skip_space(self.value, stop)
        word = _ControlWord(position, token.group(1), stop, cursor, self._group(cursor))
        if word.name.startswith("if") and (end := self._conditional(word)) is not None:
            return end
        if word.name in self.context.redefined_commands:
            return self._redefined(word)
        handler = self._HANDLERS.get(word.name)
        if handler is None:
            return self._unsupported(word, self._after_argument(word))
        return handler(self, word)

    def _conditional(self, word: _ControlWord) -> int | None:
        r"""Convert a conditional whose branches give the same text, or report it.

        ``\iftrue`` and ``\iffalse`` take their branch. Any other conditional, such as
        ``\ifdefined\cameraready\thanks{…}\fi``, is resolved when every branch converts to
        the same text without issues, since then its test does not matter; otherwise it is
        kept verbatim and reported.

        Args:
            word: The control sequence, whose name starts with ``if``.

        Returns:
            The offset after the matching ``\fi``, or ``None`` when ``word`` opens no
            conditional whose branches can be read, which leaves it to the other handlers.
        """
        if self._commands is None:
            try:
                self._commands = scan_source_commands(self.value)
            except ParseLimitExceeded:
                self._commands = []
        index = next(
            (index for index, item in enumerate(self._commands) if item.start == word.start), None
        )
        if index is None or not opens_conditional(self._commands[index]):
            return None
        found = conditional_branches(self._commands, index)
        if found is None:
            return None
        branches, end = found
        if word.name == "iftrue":
            branches = branches[:1]
        elif word.name == "iffalse":
            branches = branches[1:]
        elif len(branches) == 1:
            # Without \else, the conditional may give nothing at all.
            branches.append((end, end))
        texts = [self._branch_text(start, stop) for start, stop in branches] or [("", [])]
        if len(texts) > 1:
            # A space already written before the conditional makes any leading space
            # in a branch redundant. Trailing spaces can still separate the next word.
            leading_space = bool(self.out and self.out[-1][-1:].isspace())
            texts = [
                (re.sub(r"\s+", " ", text.lstrip() if leading_space else text), issues)
                for text, issues in texts
            ]
        if len({text for text, _ in texts}) == 1 and not any(issues for _, issues in texts):
            self.out.append(texts[0][0])
        else:
            self.out.append(self.value[word.start : end])
            self.issues.append("Conditional text needs manual review: \\" + word.name)
        return end

    def _branch_text(self, start: int, stop: int) -> tuple[str, list[str]]:
        """Convert one branch of a conditional in a context of its own."""
        context = self.context.nested(literal_punctuation=self.context.literal_punctuation)
        return _Converter(self.value[skip_space(self.value, start) : stop], context).convert()

    def _note(self, word: _ControlWord) -> int:
        r"""Drop a note that is not text of this field.

        That is a title note, ``\thanks{…}``, or the ``\keywords{…}`` that LNCS papers
        place inside their abstract, which is read as its own field.

        Args:
            word: The note command.

        Returns:
            The offset after its argument; a note without one is kept and reported.
        """
        if word.argument is None:
            return self._unsupported(word, word.stop)
        return word.argument.end + 1

    def _after_argument(self, word: _ControlWord) -> int:
        """Return the offset after the group following ``word``, or after its name without one."""
        return word.argument.end + 1 if word.argument is not None else word.stop

    def _unsupported(self, word: _ControlWord, end: int) -> int:
        """Keep an unknown fragment whole and report its command.

        The draft text never invents the meaning of a command it does not know.

        Args:
            word: The unsupported control sequence.
            end: The offset where the fragment ends.

        Returns:
            ``end``.
        """
        # Preserve an unknown fragment whole so draft text never invents its meaning.
        self.out.append(self.value[word.start : end])
        self.issues.append("Unsupported command: \\" + word.name)
        return end

    def _redefined(self, word: _ControlWord) -> int:
        r"""Keep a command the project defines verbatim with its argument, and report it.

        A locally defined ``\href`` keeps both of its groups.

        Args:
            word: The locally defined control sequence.

        Returns:
            The offset after the kept fragment.
        """
        end = self._after_argument(word)
        if word.name == "href" and word.argument is not None:
            second = self._group(skip_space(self.value, end))
            if second is not None:
                end = second.end + 1
        self.out.append(self.value[word.start : end])
        self.issues.append("Locally defined command needs manual review: \\" + word.name)
        return end

    def _wrapper(self, word: _ControlWord) -> int:
        r"""Convert the argument of a text wrapper, or the second argument of ``\href``.

        ``\texttt`` keeps punctuation literal, the roman and sans-serif wrappers restore
        ordinary punctuation, and the others keep the punctuation of their group. A wrapper
        without its argument is kept verbatim and reported.

        Args:
            word: The wrapper command.

        Returns:
            The offset after the converted argument.
        """
        argument = word.argument
        if word.name == "href" and argument is not None:
            argument = self._group(skip_space(self.value, argument.end + 1))
        if argument is None:
            return self._unsupported(word, word.stop)
        literal_punctuation = word.name not in _ROMAN_WRAPPERS and (
            self.context.literal_punctuation or word.name == "texttt"
        )
        return self._nested(argument, literal_punctuation=literal_punctuation)

    def _url(self, word: _ControlWord) -> int:
        """Keep the verbatim argument of a URL command as typed.

        A URL command without an argument is kept verbatim and reported.

        Args:
            word: The URL command.

        Returns:
            The offset after the argument.
        """
        if word.argument is None:
            return self._unsupported(word, word.stop)
        self.out.append(word.argument.value)
        return word.argument.end + 1

    def _accent(self, word: _ControlWord) -> int:
        r"""Accent a single letter, given as the command's argument or as the next character.

        ``\i`` and ``\j`` count as letters unless the project defines them. Anything else is
        kept verbatim and reported.

        Args:
            word: The accent command.

        Returns:
            The offset after the accented letter or the kept fragment.
        """
        argument = word.argument
        letter = (
            argument.value if argument is not None else self.value[word.cursor : word.cursor + 1]
        )
        if letter in {r"\i", r"\j"} and letter[1:] not in self.context.redefined_commands:
            letter = letter[1:]
        if len(letter) == 1 and letter.isalpha():
            self.out.append(unicodedata.normalize("NFC", letter + _ACCENTS[word.name]))
            return argument.end + 1 if argument is not None else word.cursor + 1
        return self._unsupported(word, self._after_argument(word))

    def _symbol(self, word: _ControlWord) -> int:
        """Write the character a symbol command stands for.

        Args:
            word: The symbol command.

        Returns:
            The offset after the command and the spaces that follow it.
        """
        self.out.append(_SYMBOLS[word.name])
        return word.cursor

    def _escaped_character(self, word: _ControlWord) -> int:
        r"""Write the character that an escaped special character such as ``\%`` stands for.

        Args:
            word: The control symbol.

        Returns:
            The offset just after it.
        """
        self.out.append(word.name)
        return word.stop

    def _space(self, word: _ControlWord) -> int:
        r"""Write the space a spacing or line-break command stands for.

        A line break also consumes its optional bracketed argument, and ``\sep`` and ``\and``
        write ``"; "`` in keyword fields.

        Args:
            word: The spacing command.

        Returns:
            The offset after the command, its following spaces and any optional argument.
        """
        cursor = word.cursor
        if word.name in _LINE_BREAK_COMMANDS and self.value[cursor : cursor + 1] == "[":
            option = self._group(cursor, "[", "]")
            if option is not None:
                cursor = option.end + 1
        if self.context.keyword_separators and word.name in {"sep", "and"}:
            # A separator follows its keyword directly: "one; two", not "one ; two".
            while self.out and not self.out[-1].strip():
                self.out.pop()
            if self.out:
                self.out[-1] = self.out[-1].rstrip()
            self.out.append("; ")
        else:
            self.out.append(" ")
        return cursor

    def _font_switch(self, word: _ControlWord) -> int:
        r"""Drop a font, size or paragraph switch, which changes how text looks, not what it says.

        A typewriter switch (``\ttfamily``, ``\tt``) keeps punctuation as typed, as
        ``\texttt`` does, and ``\normalfont`` and the roman and sans-serif switches restore
        ordinary punctuation.

        Args:
            word: The font switch.

        Returns:
            The offset after the command and the spaces that follow it.
        """
        # Recursive group conversion keeps the switch local to its enclosing group, just
        # like a wrapper's argument.
        if word.name in _TYPEWRITER_SWITCHES:
            self.context = replace(self.context, literal_punctuation=True)
        elif word.name in _ROMAN_SWITCHES:
            self.context = replace(self.context, literal_punctuation=False)
        return word.cursor

    # The command groups are disjoint, so each name has exactly one handler.
    _HANDLERS: ClassVar[dict[str, _Handler]] = _handler_table(
        (TEXT_WRAPPERS | {"text", "href"}, _wrapper),
        (_VERBATIM_URL_COMMANDS, _url),
        (_ACCENTS, _accent),
        (_SYMBOLS, _symbol),
        ("%&#_{}$", _escaped_character),
        (("par", "newline", "linebreak", "\\", " ", ",", ";", "sep", "and"), _space),
        (_FONT_SWITCHES, _font_switch),
        (("thanks", "keywords"), _note),
    )


def convert_text(
    value: str,
    *,
    keyword_separators: bool = False,
    redefined_commands: frozenset[str] = frozenset(),
) -> tuple[str, list[str]]:
    r"""Convert a deliberately small grammar without executing or dropping unknown TeX.

    Args:
        value: The TeX text of a field.
        keyword_separators: Whether ``\sep`` and ``\and`` separate keywords with ``"; "``.
        redefined_commands: The commands the project defines, which are kept verbatim and
            reported.

    Returns:
        The single-line draft and the issues that need manual review.
    """
    context = _ConversionContext(keyword_separators, redefined_commands)
    draft, issues = _Converter(value, context).convert()
    if len(value) <= MAX_ARGUMENT_CHARS:
        draft = unicodedata.normalize("NFC", " ".join(draft.split()))
    return escape_single_line_text(draft), sorted(
        {escape_single_line_text(issue) for issue in issues}
    )


class _Declaration(NamedTuple):
    """One source declaration of a field: its command offset and raw text span.

    Attributes:
        position: The offset of the declaring command in the expanded text.
        start: The offset where the field's raw text starts.
        end: The offset where the field's raw text ends.
        reasons: Why the declaration needs manual review.
    """

    position: int
    start: int
    end: int
    reasons: list[str]


def _original_text(document: ExpandedDocument) -> str:
    """Return the raw source behind the masked expanded text, at the same offsets."""
    return "".join(
        document.graph.sources[segment.path].text[
            segment.source_start : segment.source_start + segment.end - segment.start
        ]
        for segment in document.segments
    )


def _field_definition_spans(document: ExpandedDocument) -> list[tuple[int, int]]:
    """Return the definition bodies, with literal let assignments delimited exactly.

    The general definition span can conservatively consume a later group on the
    same line after a primitive assignment. For field extraction, delimit literal
    let assignments so following declarations remain visible.

    Args:
        document: The expanded document.

    Returns:
        The merged half-open spans of the definitions in the expanded text.
    """
    text = document.text
    spans = definition_spans(
        text, [command for command in document.commands if command.name not in {"let", "futurelet"}]
    )
    for command in document.commands:
        if command.name not in {"let", "futurelet"}:
            continue
        cursor = command.name_end
        for _ in range(3 if command.name == "futurelet" else 2):
            cursor = skip_space(text, cursor)
            if text[cursor : cursor + 1] == "=":
                cursor = skip_space(text, cursor + 1)
            token = TEXT_CONTROL_SEQUENCE.match(text, cursor)
            cursor = token.end() if token is not None else cursor + 1
        spans.append((command.start, cursor))
    return merge_spans(spans)


def _declarations(document: ExpandedDocument) -> dict[str, list[_Declaration]]:
    """Find the command and environment declarations of each field, outside definition bodies.

    Declarations inside a group or macro argument, inside a conditional or without a
    literal argument record why they need review.

    Args:
        document: The expanded document.

    Returns:
        The declarations of each field name, possibly none.
    """
    definitions = _field_definition_spans(document)
    declarations: dict[str, list[_Declaration]] = {name: [] for name in FIELD_NAMES}
    for command in document.commands:
        if command.name not in declarations or in_half_open_span(definitions, command.start):
            continue
        reasons = []
        if command.depth:
            reasons.append("Declaration inside a group or macro argument")
        if in_conditional(document.conditionals, command.start):
            reasons.append("Conditional declaration")
        argument = command.arguments[0] if command.arguments else None
        if argument is None:
            reasons.append("Missing literal argument")
            span = (command.start, command.start)
        else:
            span = (argument.start, argument.end)
        declarations[command.name].append(_Declaration(command.start, *span, reasons))
    for name, environments in (("abstract", {"abstract"}), ("keywords", KEYWORD_ENVIRONMENTS)):
        regions, reasons = environment_regions(document, environments)
        for region in regions:
            if in_half_open_span(definitions, region.command.start):
                continue
            # The lexer records every following group as a possible argument.
            # An environment name consumes only its first group; preserve any
            # ordinary grouped prose immediately following it.
            start = region.command.arguments[0].end + 1
            declarations[name].append(
                _Declaration(
                    region.command.start, start, region.end, [*reasons, *region.uncertainty]
                )
            )
    return declarations


def _field_status(declarations: int, issues: list[str], draft: str) -> FieldStatus:
    """Return the status of a field from its declarations, issues and draft.

    Args:
        declarations: The number of declarations.
        issues: The review notes of the field.
        draft: The converted text of the single declaration.

    Returns:
        ``missing`` without declarations or issues, ``unresolved`` with issues or several
        declarations, otherwise ``ready`` or ``empty`` by the draft.
    """
    if not declarations:
        return "unresolved" if issues else "missing"
    if declarations != 1 or issues:
        return "unresolved"
    return "ready" if draft else "empty"


@dataclass(frozen=True, slots=True)
class _FieldReader:
    """What every field draws on: the document, its raw text and local definitions.

    Attributes:
        document: The expanded document.
        original: The raw source behind the expanded text, at the same offsets.
        shared_issues: The review notes that apply to every field.
        redefined_commands: The commands and environments the project defines.
        active_characters: The characters the project makes active.
    """

    document: ExpandedDocument
    original: str
    shared_issues: list[str]
    redefined_commands: frozenset[str]
    active_characters: frozenset[str]

    def convert(self, name: str, declaration: _Declaration) -> tuple[str, list[str]]:
        """Convert the raw text of one declaration of a field.

        Active characters can change tokenization and even punctuation inside math, so a
        declaration that uses one is kept whitespace-collapsed but unconverted, with an issue
        for each such character.

        Args:
            name: The name of the field; keyword fields separate keywords with ``"; "``.
            declaration: The declaration to convert.

        Returns:
            The draft and the issues of the declaration.
        """
        raw_text = self.original[declaration.start : declaration.end]
        used_active = self.active_characters.intersection(raw_text)
        if used_active:
            # Active characters can change tokenization and even punctuation
            # inside math. Preserve the field instead of guessing where the
            # locally assigned meaning is in force.
            return escape_single_line_text(" ".join(raw_text.split())), [
                "Locally defined active character needs manual review: " + char
                for char in sorted(used_active)
            ]
        return convert_text(
            raw_text,
            keyword_separators=name == "keywords",
            redefined_commands=self.redefined_commands,
        )

    def read_field(self, name: str, declarations: list[_Declaration]) -> SubmissionField:
        """Read one field from its declarations.

        Args:
            name: The name of the field.
            declarations: The declarations of the field.

        Returns:
            The field, with a draft only when there is exactly one declaration and the drafts
            as candidates when there are several.
        """
        issues = list(self.shared_issues)
        drafts = []
        locations: list[dict[str, object]] = []
        for declaration in declarations:
            draft, unknown = self.convert(name, declaration)
            if name in self.redefined_commands:
                issues.append("Locally defined declaration needs manual review: " + name)
            drafts.append(draft)
            location = self.document.location(declaration.position)
            path = escape_single_line_text(location.path) if location.path is not None else None
            locations.append({"path": path, "line": location.line})
            issues.extend([*declaration.reasons, *unknown])
        if len(declarations) > 1:
            issues.append("Multiple declarations require explicit source clarification")
        draft = drafts[0] if len(drafts) == 1 else ""
        return SubmissionField(
            _field_status(len(declarations), issues, draft),
            draft,
            locations,
            sorted({escape_single_line_text(issue) for issue in issues}),
            drafts if len(drafts) > 1 else [],
        )


def read_submission_text(root: Path, main: str | None = None) -> dict[str, SubmissionField]:
    """Read unique declarations, preserving raw source behind the shared masked lexer.

    Args:
        root: The project root.
        main: The main file relative to the project root, or ``None`` to select the single
            document root.

    Returns:
        Each field, by name, in the order of ``FIELD_NAMES``.
    """
    document = expand_document(root, main)
    redefined, active_characters = local_definitions(document, _FIELD_DECLARATIONS)
    # The text of a source that is not UTF-8 is read as Windows-1252, which may not be what
    # the paper prints, so no field is offered as ready to paste.
    sources = document.graph.sources
    foreign = sorted(
        name for name in document.selected if name in sources and sources[name].foreign
    )
    reader = _FieldReader(
        document,
        _original_text(document),
        # A conditional matters to a field only where it encloses a declaration of it, which
        # that declaration reports, or a file input, which is a graph gap.
        [
            *document.graph_uncertainty,
            *(
                f"{name}: not valid UTF-8, so its text may differ from the paper"
                for name in foreign
            ),
        ],
        redefined,
        active_characters,
    )
    declarations = _declarations(document)
    return {name: reader.read_field(name, declarations[name]) for name in FIELD_NAMES}
