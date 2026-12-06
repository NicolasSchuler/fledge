"""Validated option schema for explicit preamble author-record contracts.

Owns ``AuthorRecordOptions``, which a settings file writes inside the
``[structure_checks]`` table. Preamble scanning lives in ``author_records``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from ..errors import SettingsError
from .option_config import TextFormat, require_text, require_unique_strings

# At most this many associated commands, such as affiliation or email, may be required of
# each author record.
_MAX_AUTHOR_FIELDS = 32
_COMMAND = re.compile(r"[A-Za-z][A-Za-z@]{0,63}")


@dataclass(frozen=True, slots=True)
class AuthorRecordOptions:
    """The command that opens an author record and the commands each record must contain.

    Construction raises ``SettingsError`` when a command name is malformed, a field is
    repeated or there are too many, or the fields list the author command itself.

    Attributes:
        author_command: The record-opening command, without the backslash.
        required_author_fields: The associated commands, without the backslash, that each
            record must contain; an empty tuple disables the check.
    """

    author_command: str = "author"
    required_author_fields: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        require_text(
            "author_command",
            self.author_command,
            expected="a command name without the backslash",
            pattern=_COMMAND,
        )
        require_unique_strings(
            "required_author_fields",
            self.required_author_fields,
            max_items=_MAX_AUTHOR_FIELDS,
            item_format=TextFormat(_COMMAND, "a command name without the backslash"),
        )
        if self.author_command in self.required_author_fields:
            raise SettingsError(
                "required_author_fields must not list the author_command itself",
                ("required_author_fields", "author_command"),
            )
