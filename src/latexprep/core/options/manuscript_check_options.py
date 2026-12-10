"""The ``[manuscript_checks]`` settings: which opt-in manuscript policies run.

Each option switches on one literal-source policy (package allowlist, output drivers,
abstract rules, heading structure, metadata, accessibility metadata, floats, line
numbers) or supplies the value a policy compares against. This module owns only the
options and their validation; the policies themselves are in the
``manuscript_*_checks`` modules.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import ClassVar, Literal

from ..errors import SettingsError
from .option_config import (
    POSITIVE_INTEGER,
    Bounds,
    TextFormat,
    literal_list,
    require_choice,
    require_integers,
    require_pairs,
    require_text,
    require_unique_strings,
    validate_scalars,
)
from .prose_check_options import LocalProseLinter

_COMMAND_NAME = TextFormat(
    re.compile(r"[A-Za-z@]+"), "a TeX command name without a leading backslash"
)
_TEXCOUNT_MACRO_NAME = TextFormat(
    re.compile(r"\\?[A-Za-z]+"),
    "a TeXcount macro name (ASCII letters with optional leading backslash)",
)
_TEXCOUNT_ENV_NAME = TextFormat(
    re.compile(r"[A-Za-z0-9_]+"),
    "a TeXcount environment name (ASCII letters, digits, or underscores)",
)
_TEXCOUNT_OPTION_PREFIXES = frozenset({"option", "opt", "optional"})
_TEXCOUNT_MACRO_STATES = frozenset(
    {
        "ignore",
        "text",
        "word",
        "w",
        "wd",
        "header",
        "heading",
        "head",
        "headertext",
        "headerword",
        "hword",
        "hw",
        "hwd",
        "float",
        "table",
        "figure",
        "other",
        "otherword",
        "oword",
        "ow",
        "owd",
        "inline",
        "inlinemath",
        "imath",
        "eq",
        "displaymath",
        "dsmath",
        "dmath",
        "ds",
        "ismath",
        "isfloat",
        "x",
        "xx",
        "xxx",
        "xall",
        "nooption",
        "nooptions",
        "noopt",
        "noopts",
        "autooption",
        "autooptions",
        "autoopt",
        "autoopts",
        "0",
        "1",
        "2",
        "3",
        "4",
        "5",
        "6",
        "7",
        "-1",
        "-2",
        "-3",
        "-4",
    }
)
_TEXCOUNT_ENV_STATES = frozenset(
    {
        "ignore",
        "text",
        "word",
        "w",
        "header",
        "headerword",
        "float",
        "other",
        "otherword",
        "inline",
        "inlinemath",
        "displaymath",
        "ismath",
        "isfloat",
        "x",
        "xx",
        "xxx",
        "xall",
        "0",
        "1",
        "2",
        "3",
        "4",
        "5",
        "6",
        "7",
        "-1",
        "-2",
        "-3",
        "-4",
    }
)
_MAX_TEXCOUNT_MACRO_ARGS = 8
_MAX_CHKTEX_WARNING_ID = 49

AbbreviationPolicy = Literal["forbid", "define"]
WordCountIncludeMode = Literal["separate", "merge"]
ChktexQuoteStyle = Literal["logical", "traditional"]
ProseLinter = LocalProseLinter


def _require_texcount_macro_name(name: str, value: object) -> None:
    """Validate a TeXcount macro rule key."""
    require_text(
        name, value, expected=_TEXCOUNT_MACRO_NAME.description, pattern=_TEXCOUNT_MACRO_NAME.pattern
    )


def _is_valid_texcount_macro_token(token: str) -> bool:
    """Return whether one comma-separated TeXcount macro argument token is valid."""
    if ":" in token:
        prefix, _, state = token.partition(":")
        return prefix in _TEXCOUNT_OPTION_PREFIXES and state in _TEXCOUNT_MACRO_STATES
    return token in _TEXCOUNT_MACRO_STATES


def _require_texcount_macro_spec(name: str, value: object) -> None:
    """Validate a TeXcount macro rule such as ``'ignore'`` or ``'[option:ignore,text]'``."""
    require_text(name, value, expected="a TeXcount macro state or bracketed state list")
    assert isinstance(value, str)
    raw = value.strip()
    inner = raw[1:-1] if raw.startswith("[") and raw.endswith("]") else raw
    if not inner:
        raise SettingsError(f"{name} must specify at least one TeXcount argument state", (name,))
    parts = [part.strip() for part in inner.split(",")]
    if len(parts) > _MAX_TEXCOUNT_MACRO_ARGS or any(
        not _is_valid_texcount_macro_token(part) for part in parts
    ):
        raise SettingsError(
            f"{name} contains an unsupported TeXcount state (use real TeXcount state keys such "
            "as 'ignore', 'text', 'header', 'float', 'inlinemath', 'displaymath', or "
            "'option:<state>' for optional arguments)",
            (name,),
        )


def _require_texcount_env_name(name: str, value: object) -> None:
    """Validate a TeXcount environment rule key."""
    require_text(
        name, value, expected=_TEXCOUNT_ENV_NAME.description, pattern=_TEXCOUNT_ENV_NAME.pattern
    )


def _require_texcount_env_state(name: str, value: object) -> None:
    """Validate a TeXcount environment state."""
    require_choice(name, value, sorted(_TEXCOUNT_ENV_STATES))


# Sectioning commands and their depth; \section has depth one.
HEADING_DEPTHS = {
    "part": -1,
    "chapter": 0,
    "section": 1,
    "subsection": 2,
    "subsubsection": 3,
    "paragraph": 4,
    "subparagraph": 5,
}
# Valid metadata field names accepted by ``required_metadata`` (keys of ``METADATA_COMMANDS``).
METADATA_FIELD_NAMES = frozenset(
    {"title", "author", "affiliation", "email", "corresponding_author"}
)


@dataclass(frozen=True, slots=True)
class ManuscriptCheckOptions:
    r"""Which opt-in manuscript policies run, and the values they compare against.

    Construction raises ``SettingsError`` when a value is invalid or repeated, when
    ``allowed_packages`` holds anything but single literal package names, or when line
    numbers are both required and forbidden.

    Attributes:
        FIELD_BOUNDS: The bounds :func:`validate_scalars` applies to ``max_heading_depth``,
            which must be a heading depth.
        allowed_packages: The direct packages the allowlist policy accepts; unset means
            no allowlist. An allowlist also produces the package inventory.
        inventory_packages: Whether to report the direct package inventory.
        check_layout_manipulation: Whether to report layout override candidates.
        forbid_abstract_citations: Whether citation commands in the abstract fail.
        abstract_abbreviation_policy: ``forbid`` reports every uppercase abbreviation in
            the abstract, ``define`` only those without a definition candidate; unset
            switches the advisory off.
        abstract_abbreviation_exceptions: Abbreviations the abstract policy never reports.
        max_heading_depth: The deepest heading level allowed; unset means no limit.
        check_empty_sections: Whether to report section subtrees with no observable content.
        check_hardcoded_references: Whether to report hard-coded figure, table, section and
            equation numbers.
        required_metadata: The metadata fields that must have a literal value.
        check_orcid: Whether to check the syntax and checksum of literal ORCID identifiers.
        required_declarations: The names of the declarations that must be present as a
            nonempty section or ``\declaration{name}{text}``.
        require_float_captions: Whether every figure and table needs a nonempty caption.
        require_float_labels: Whether every figure and table needs a label.
        check_float_label_order: Whether a float label must follow the caption.
        require_float_references: Whether every float needs an external reference.
        check_float_reference_order: Whether floats must be first referenced in source order.
        require_figure_descriptions: Whether every figure needs a usable ``Description``.
        require_line_numbers: Whether literal line-number activation is required.
        forbid_line_numbers: Whether literal line-number activation is forbidden.
        forbid_output_drivers: Whether driver options such as ``pdftex`` on graphicx or
            hyperref, and packages that work with one driver only, are reported.
        require_document_metadata: Whether a ``\DocumentMetadata`` declaration with a
            language and tagging is required.
        check_template_boilerplate: Whether to scan active text for template placeholders
            and anonymization residue (``MAN020``).
        check_revision_colors: Whether to scan the document body for colored revision prose
            (``MAN021``).
        required_commands: Command names (without leading backslash) that must appear in
            active source (``MAN022``).
        manuscript_min_words: Minimum total word count enforced via ``TeXcount`` (``MAN023``).
        manuscript_max_words: Maximum total word count enforced via ``TeXcount`` (``MAN023``).
        word_count_include_mode: Whether ``TeXcount`` counts included files separately
            (``"separate"``, ``-inc``) or merges them in place (``"merge"``, ``-merge``,
            allowing ``%TC:ignore`` around ``\input``).
        word_count_weights: Seven nonnegative integer weights for ``TeXcount``
            ``-sum=w1,w2,w3,w4,w5,w6,w7`` (text words, header words, caption/other words,
            header count, float count, inline math, display math); unset passes ``-sum``
            with TeXcount's own weights.
        word_count_include_bibliography: Pass ``-incbib`` so ``TeXcount`` includes
            bibliography text.
        word_count_macro_rules: Pairs of a macro and its rule, written into a Fledge-owned
            ``texcount -opt=...`` file (for example ``["todo", "[ignore]"]``).
        word_count_env_rules: Pairs of an environment and its state, written into a
            Fledge-owned ``texcount -opt=...`` file (for example ``["algorithm", "ignore"]``).
        check_prose_typos: Whether to lint extracted body prose with ``prose_linter``
            (``STY402``, non-blocking suggestions; legacy alias for ``prose_checks.linters``).
        prose_linter: Optional prose linter tool (for example ``"typos"``, ``"vale"``,
            ``"harper-cli"``, ``"hunspell"``, ``"proselint"``, ``"diction"``, or
            ``"languagetool"``).
        max_figures: Maximum allowed number of figure environments (``MAN024``).
        max_tables: Maximum allowed number of table environments (``MAN024``).
        max_floats: Maximum allowed combined number of figures and tables (``MAN024``).
        chktex_disable_warnings: ChkTeX warning numbers to suppress (``-n<N>``) after any
            validated ``.chktexrc``.
        chktex_enable_warnings: ChkTeX warning numbers to enable (``-w<N>``) after any
            validated ``.chktexrc``.
        chktex_check_preamble: Explicit override for ChkTeX preamble checking before
            ``\begin{document}``: ``true`` passes ``-H1``, ``false`` passes ``-H0``, and
            unset preserves ChkTeX's default (or project ``.chktexrc``).
        chktex_ignore_inline_suppressions: Pass ``-L`` so ChkTeX ignores inline
            ``% chktex`` / ``% chktex-file`` suppression comments.
        chktex_quote_style: Optional ChkTeX ``QuoteStyle`` override (``"logical"`` or
            ``"traditional"``).
    """

    # Heading depths run from part (-1) to subparagraph (5).
    FIELD_BOUNDS: ClassVar[dict[str, Bounds]] = {
        "max_heading_depth": Bounds(min(HEADING_DEPTHS.values()), max(HEADING_DEPTHS.values())),
        "manuscript_min_words": POSITIVE_INTEGER,
        "manuscript_max_words": POSITIVE_INTEGER,
        "max_figures": Bounds(0, None),
        "max_tables": Bounds(0, None),
        "max_floats": Bounds(0, None),
    }

    allowed_packages: tuple[str, ...] | None = None
    inventory_packages: bool = False
    check_layout_manipulation: bool = False
    forbid_abstract_citations: bool = False
    abstract_abbreviation_policy: AbbreviationPolicy | None = None
    abstract_abbreviation_exceptions: tuple[str, ...] = ()
    max_heading_depth: int | None = None
    check_empty_sections: bool = False
    check_hardcoded_references: bool = False
    required_metadata: tuple[str, ...] = ()
    check_orcid: bool = False
    required_declarations: tuple[str, ...] = ()
    require_float_captions: bool = False
    require_float_labels: bool = False
    check_float_label_order: bool = False
    require_float_references: bool = False
    check_float_reference_order: bool = False
    require_figure_descriptions: bool = False
    require_line_numbers: bool = False
    forbid_line_numbers: bool = False
    forbid_output_drivers: bool = False
    require_document_metadata: bool = False
    check_template_boilerplate: bool = False
    check_revision_colors: bool = False
    required_commands: tuple[str, ...] = ()
    manuscript_min_words: int | None = None
    manuscript_max_words: int | None = None
    word_count_include_mode: WordCountIncludeMode = "separate"
    word_count_weights: tuple[int, ...] | None = None
    word_count_include_bibliography: bool = False
    word_count_macro_rules: tuple[tuple[str, str], ...] = ()
    word_count_env_rules: tuple[tuple[str, str], ...] = ()
    check_prose_typos: bool = False
    prose_linter: ProseLinter = "typos"
    max_figures: int | None = None
    max_tables: int | None = None
    max_floats: int | None = None
    chktex_disable_warnings: tuple[int, ...] = ()
    chktex_enable_warnings: tuple[int, ...] = ()
    chktex_check_preamble: bool | None = None
    chktex_ignore_inline_suppressions: bool = False
    chktex_quote_style: ChktexQuoteStyle | None = None

    def __post_init__(self) -> None:
        validate_scalars(self)
        if (
            self.manuscript_min_words is not None
            and self.manuscript_max_words is not None
            and self.manuscript_min_words > self.manuscript_max_words
        ):
            raise SettingsError(
                "manuscript_min_words cannot exceed manuscript_max_words",
                ("manuscript_min_words", "manuscript_max_words"),
            )
        if self.require_line_numbers and self.forbid_line_numbers:
            raise SettingsError(
                "Choose require_line_numbers or forbid_line_numbers, not both",
                ("require_line_numbers", "forbid_line_numbers"),
            )
        require_unique_strings("allowed_packages", self.allowed_packages, allow_none=True)
        for name in ("abstract_abbreviation_exceptions", "required_declarations"):
            require_unique_strings(name, getattr(self, name))
        require_unique_strings(
            "required_commands", self.required_commands, item_format=_COMMAND_NAME
        )
        require_unique_strings(
            "required_metadata", self.required_metadata, choices=METADATA_FIELD_NAMES
        )
        if self.allowed_packages is not None and any(
            literal_list(value) != [value] for value in self.allowed_packages
        ):
            raise SettingsError(
                "allowed_packages must contain single literal package names", ("allowed_packages",)
            )
        self._validate_word_count()
        self._validate_chktex()

    def _validate_word_count(self) -> None:
        """Validate declarative TeXcount weights and macro/environment rules."""
        if self.word_count_weights is not None:
            require_integers("word_count_weights", self.word_count_weights, minimum=0)
            if len(self.word_count_weights) != 7:
                raise SettingsError(
                    "word_count_weights must contain exactly 7 nonnegative integers",
                    ("word_count_weights",),
                )
            if sum(self.word_count_weights) <= 0:
                raise SettingsError(
                    "word_count_weights must include at least one positive weight",
                    ("word_count_weights",),
                )
        require_pairs(
            "word_count_macro_rules",
            self.word_count_macro_rules,
            first=_require_texcount_macro_name,
            second=_require_texcount_macro_spec,
        )
        require_pairs(
            "word_count_env_rules",
            self.word_count_env_rules,
            first=_require_texcount_env_name,
            second=_require_texcount_env_state,
        )

    def _validate_chktex(self) -> None:
        """Validate declarative ChkTeX warning override lists."""
        for field_name in ("chktex_disable_warnings", "chktex_enable_warnings"):
            values = getattr(self, field_name)
            require_integers(field_name, values, minimum=1, maximum=_MAX_CHKTEX_WARNING_ID)
            if len(set(values)) != len(values):
                raise SettingsError(
                    f"{field_name} contains duplicate warning numbers", (field_name,)
                )
        if set(self.chktex_disable_warnings) & set(self.chktex_enable_warnings):
            raise SettingsError(
                "A ChkTeX warning number cannot be both disabled and enabled",
                ("chktex_disable_warnings", "chktex_enable_warnings"),
            )
