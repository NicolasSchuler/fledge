"""Options of the metadata privacy checks: selected source edits and identity terms.

Owns ``MetadataEdit`` (one explicit literal replacement in a TeX source), the
``metadata_privacy`` settings table, the text normalization the checks match identity
terms with, and the recognition of home-folder paths in metadata text.

Does not own the checks themselves: ``metadata_source_edits`` proposes the edits and
rechecks the final PDF properties, ``image_metadata`` scans the metadata of PNG, JPEG and
PDF figures, and ``submission_checks`` scans what the built PDF copied from included PDFs.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Final, Literal, NamedTuple

from ..errors import PreparationError, SettingsError
from ..path_safety import ROOT_SUFFIXES, is_relative_posix_path
from ..text_safety import is_unsafe_character
from .option_config import (
    require_records,
    require_text,
    require_unique_strings,
    validate_scalars,
)

MetadataField = Literal[
    "title",
    "author",
    "email",
    "affiliation",
    "hypersetup.pdftitle",
    "hypersetup.pdfauthor",
    "hypersetup.pdfsubject",
    "hypersetup.pdfkeywords",
]

_MAX_EDITS: Final = 256  # selected source metadata edits
_MAX_IDENTITY_TERMS: Final = 256
_MAX_TERM_CHARACTERS: Final = 1024  # characters in one identity term
_MAX_EDIT_TEXT_CHARACTERS: Final = 65536  # characters in an edit's expected or replacement text
# A home folder in a path: macOS /Users/<name>, Linux /home/<name>, and Windows
# <drive>:\Users\<name> or Documents and Settings\<name>, with either slash. The shared and
# default folders name no person.
_HOME_FOLDER_PATH: Final = re.compile(
    r"(?<![\w.])(?:"
    r"(?P<macos>/Users/)"
    r"|(?P<linux>/home/)"
    r"|(?P<windows>[A-Za-z]:[\\/]+(?:Users|Documents and Settings)[\\/]+)"
    r")(?P<name>[^\\/\s:*?\"<>|]+)(?:[\\/]|$)",
    re.IGNORECASE,
)
_SHARED_FOLDER_NAMES: Final = frozenset(
    {"shared", "public", "default", "default user", "all users", "guest"}
)
_HOME_FOLDER_KINDS: Final = {
    "macos": "macOS home folder",
    "linux": "Linux home folder",
    "windows": "Windows user folder",
}
_TEX_SPECIAL_CHARACTERS: Final = "\\{}%#$&^~"
_ALLOWED_WHITESPACE: Final = "\r\n\t"


class FieldTarget(NamedTuple):
    r"""Where a selected field lives in the source and in the final PDF.

    Attributes:
        command: A TeX command such as ``\author``, without its backslash.
        hyperref_key: A key inside ``\hypersetup{...}``.
        pdf_property: The PDF document-information property the field sets.
    """

    command: str | None = None
    hyperref_key: str | None = None
    pdf_property: str | None = None


FIELD_TARGETS: Final[dict[str, FieldTarget]] = {
    "title": FieldTarget(command="title"),
    "author": FieldTarget(command="author"),
    "email": FieldTarget(command="email"),
    "affiliation": FieldTarget(command="affiliation"),
    "hypersetup.pdftitle": FieldTarget(hyperref_key="pdftitle", pdf_property="Title"),
    "hypersetup.pdfauthor": FieldTarget(hyperref_key="pdfauthor", pdf_property="Author"),
    "hypersetup.pdfsubject": FieldTarget(hyperref_key="pdfsubject", pdf_property="Subject"),
    "hypersetup.pdfkeywords": FieldTarget(hyperref_key="pdfkeywords", pdf_property="Keywords"),
}


def normalize_for_matching(value: str) -> str:
    """Compatibility-fold, casefold and collapse whitespace, for comparing text to a term.

    Args:
        value: The text to normalize.

    Returns:
        The NFKC-normalized, casefolded text with runs of whitespace as single spaces.
    """
    return " ".join(unicodedata.normalize("NFKC", value).casefold().split())


def home_folder_path_kind(value: str) -> str | None:
    """Name the kind of personal home-folder path in ``value``, such as ``/Users/<name>/``.

    Shared and default folders such as ``/Users/Shared`` name no person and do not count.

    Args:
        value: Metadata text, such as a title or a file name.

    Returns:
        ``"macOS home folder"``, ``"Linux home folder"`` or ``"Windows user folder"`` for
        the first personal path, or ``None`` when ``value`` holds none. The folder's name
        is never returned, so callers cannot echo it.
    """
    for match in _HOME_FOLDER_PATH.finditer(value):
        if match["name"].strip().casefold() not in _SHARED_FOLDER_NAMES:
            kind = next(group for group in _HOME_FOLDER_KINDS if match[group])
            return _HOME_FOLDER_KINDS[kind]
    return None


def is_literal_metadata_text(value: str) -> bool:
    """Return whether ``value`` is plain text: no TeX specials and no unsafe characters.

    Line ends and tabs are the only control characters allowed.
    """
    return not any(char in value for char in _TEX_SPECIAL_CHARACTERS) and not any(
        is_unsafe_character(char) and char not in _ALLOWED_WHITESPACE for char in value
    )


@dataclass(frozen=True, slots=True)
class MetadataEdit:
    """One explicit replacement of a metadata declaration in a TeX source file.

    The edit applies only when the declaration holds ``expected_before`` exactly.
    Construction raises ``SettingsError`` when the path is not a safe relative TeX
    manuscript path, the field is not supported, or either text is not bounded plain
    literal text.

    Attributes:
        path: The project-relative path of the TeX source file.
        field: The metadata field to replace.
        expected_before: The exact text the declaration must hold.
        replacement: The text that replaces it.
    """

    path: str
    field: MetadataField
    expected_before: str
    replacement: str

    def __post_init__(self) -> None:
        require_text("path", self.path, expected="a safe relative TeX manuscript path")
        if not is_relative_posix_path(self.path, characters="literal") or (
            PurePosixPath(self.path).suffix.lower() not in ROOT_SUFFIXES
        ):
            raise SettingsError("path must be a safe relative TeX manuscript path", ("path",))
        validate_scalars(self)
        for name in ("expected_before", "replacement"):
            value = getattr(self, name)
            require_text(
                name,
                value,
                expected="bounded plain literal text",
                max_length=_MAX_EDIT_TEXT_CHARACTERS,
                allow_blank=True,
            )
            if not is_literal_metadata_text(value):
                raise SettingsError(
                    f"{name} must be plain literal text without TeX commands or control characters",
                    (name,),
                )

    @property
    def target(self) -> FieldTarget:
        """Where the field lives in the source and in the final PDF."""
        return FIELD_TARGETS[self.field]

    @property
    def command(self) -> str | None:
        """The TeX command that declares the field, or ``None`` for a hyperref key."""
        return self.target.command

    @property
    def hyperref_key(self) -> str | None:
        r"""The ``\hypersetup`` key that declares the field, or ``None`` for a command."""
        return self.target.hyperref_key

    @property
    def pdf_property(self) -> str | None:
        """The PDF property the field sets (``Title``, ``Author`` ...), if it sets one."""
        return self.target.pdf_property

    @property
    def label(self) -> str:
        """How messages name the field: its command or hyperref key."""
        key = self.hyperref_key
        return f"hyperref key {key}" if key is not None else f"\\{self.command}"


@dataclass(frozen=True, slots=True)
class MetadataPrivacyOptions:
    """Selected source edits, and the identity terms that image metadata must not contain.

    Construction raises ``SettingsError`` when the edits or terms are invalid, too many or
    repeated (two edits of the same field in the same file count as repeated), and
    ``PreparationError`` when edits of one PDF property select different replacements.

    Attributes:
        edits: The selected source metadata edits, at most one per file and field.
        image_identity_terms: The identity terms that image metadata must not contain.
        strip_image_metadata: Whether ``prepare`` strips metadata chunks from copied PNG and
            JPEG figures (``PRV106``).
    """

    edits: tuple[MetadataEdit, ...] = ()
    image_identity_terms: tuple[str, ...] = ()
    strip_image_metadata: bool = False

    def __post_init__(self) -> None:
        validate_scalars(self)
        require_records(
            "edits",
            self.edits,
            MetadataEdit,
            max_items=_MAX_EDITS,
            distinct_by=lambda edit: (edit.path, edit.field),
            distinct_description="source metadata field",
        )
        require_unique_strings(
            "image_identity_terms",
            self.image_identity_terms,
            max_items=_MAX_IDENTITY_TERMS,
            max_length=_MAX_TERM_CHARACTERS,
            allow_surrounding_whitespace=True,
        )
        expected: dict[str, str] = {}
        for edit in self.edits:
            if edit.pdf_property is not None:
                if edit.field in expected and expected[edit.field] != edit.replacement:
                    raise PreparationError("Selected edits disagree on one final PDF property")
                expected[edit.field] = edit.replacement
