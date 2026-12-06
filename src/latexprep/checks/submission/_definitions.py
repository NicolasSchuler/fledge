r"""The definitions of a project that may change what a submission field says.

A supported spelling such as ``\&`` or ``\title`` does not establish meaning when the
project defines it, so the fields that use such a command need manual review. This
module finds those definitions in the selected sources of an expanded document; it
converts no text.
"""

from __future__ import annotations

import re
from collections.abc import Collection
from typing import NamedTuple

from ...tex.expanded_document import ExpandedDocument, package_code_sources
from ...tex.tex_commands import MACRO_DEFINITION_COMMANDS, PRIMITIVE_DEFINITION_COMMANDS
from ...tex.tex_lexer import Command

# Document-text grammar, unlike the lexer's package-code CONTROL_SEQUENCE: "@" is
# not a letter, and a control symbol may be any character, including a line break.
TEXT_CONTROL_SEQUENCE = re.compile(r"\\([A-Za-z]+|.)", re.S)
# Prefixes of a definition, which define nothing themselves.
_PREFIXES = frozenset({"global", "long", "protected", "outer"})
# Characters after a primitive definition that it cannot make active: groups, parameters
# and comments.
_NEVER_ACTIVE = frozenset("{}#%")


class _DefinedTarget(NamedTuple):
    """What one definition command defines: a command/environment name or an active character.

    Attributes:
        name: The defined command or environment name, or ``None``.
        active_character: The character made active by a primitive definition, or ``None``.
    """

    name: str | None = None
    active_character: str | None = None


class LocalDefinitions(NamedTuple):
    """Commands, environments and active characters defined by the project itself.

    Attributes:
        redefined: Names of defined commands and environments.
        active_characters: Characters that primitive definitions make active.
    """

    redefined: frozenset[str]
    active_characters: frozenset[str]


def _defined_target(masked: str, command: Command) -> _DefinedTarget:
    r"""Return what one definition command defines: a command or environment, or a character.

    A primitive definition followed by a brace, a parameter or a comment makes no character
    active.

    Args:
        masked: The masked text of the file that holds the command.
        command: A definition command other than a prefix such as ``\global``.

    Returns:
        The defined command/environment name or active character, if any.
    """
    if command.arguments and command.name not in PRIMITIVE_DEFINITION_COMMANDS:
        target = command.arguments[0].value.strip()
    else:
        target = masked[command.name_end :].lstrip()
    token = TEXT_CONTROL_SEQUENCE.match(target)
    if token is not None:
        return _DefinedTarget(name=token.group(1))
    if (
        target
        and command.name in PRIMITIVE_DEFINITION_COMMANDS
        and target[0] not in _NEVER_ACTIVE
        and not target[0].isalnum()
    ):
        return _DefinedTarget(active_character=target[0])
    if "environment" in command.name.casefold() and re.fullmatch(r"[A-Za-z]+", target):
        return _DefinedTarget(name=target)
    return _DefinedTarget()


def local_definitions(
    document: ExpandedDocument, declarations: Collection[str]
) -> LocalDefinitions:
    r"""Return the commands, environments and active characters that the project itself defines.

    Conditional or order-dependent activation is not inferred. The document class, such
    as a shipped ``llncs.cls``, defines how ``\title`` or ``\\`` is typeset, not what the
    field says, so its definitions do not count. A package loaded only with
    ``\usepackage``, such as a venue's ``.sty``, likewise defines how the declarations of
    the fields are typeset, so its definitions of them do not count; its other
    definitions, such as the author's text macros, do, and so does every definition in
    the paper's ``.tex`` files. A prefix such as ``\global`` defines nothing itself.

    Args:
        document: The expanded document whose selected sources are scanned.
        declarations: The commands and environments that declare a field, such as
            ``title`` and ``abstract``.

    Returns:
        The names of the defined commands and environments, and the characters that
        primitive definitions make active.
    """
    redefined: set[str] = set()
    active_characters: set[str] = set()
    packages = package_code_sources(document.graph, document.selected)
    for path in document.selected:
        source = document.graph.sources.get(path)
        if source is None or path.endswith(".cls"):
            continue
        for command in source.commands:
            if command.name not in MACRO_DEFINITION_COMMANDS or command.name in _PREFIXES:
                continue
            target = _defined_target(source.masked, command)
            if target.active_character is not None:
                active_characters.add(target.active_character)
            elif target.name is not None and not (path in packages and target.name in declarations):
                redefined.add(target.name)
    return LocalDefinitions(frozenset(redefined), frozenset(active_characters))
