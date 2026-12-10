"""The ``[prose_checks]`` settings: local prose linters, shared wordlists and readability.

This table governs multi-linter local prose checking (``STY402``), GNU ``style``
readability analysis (``STY403``), and the shared language/rule settings reused by the
opt-in LanguageTool Plus online check (``NET010``) and optional offline LanguageTool CLI.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import ClassVar, Literal, get_args

from ..errors import SettingsError
from .option_config import (
    Bounds,
    TextFormat,
    require_choice,
    require_pairs,
    require_text,
    require_unique_strings,
    validate_scalars,
)

LocalProseLinter = Literal[
    "typos",
    "vale",
    "harper-cli",
    "hunspell",
    "proselint",
    "diction",
    "languagetool",
]
LOCAL_PROSE_LINTERS: tuple[LocalProseLinter, ...] = get_args(LocalProseLinter)

ValeAlertLevel = Literal["suggestion", "warning", "error"]
_VALE_RULE_LEVELS = frozenset({"NO", "YES", "suggestion", "warning", "error"})

LanguageToolLevel = Literal[
    "default",
    "picky",
    "academic",
    "clarity",
    "professional",
    "creative",
    "customer",
    "jobapp",
    "objective",
    "elegant",
]

_LANGUAGE_TAG = re.compile(r"[A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,8})*")
_STYLE_NAME = TextFormat(
    re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*"),
    "a Vale style name (letters, digits, '.', '_' or '-')",
)
_VALE_RULE_KEY = re.compile(r"[A-Za-z0-9_*][A-Za-z0-9_.*-]*")
_HARPER_RULE_NAME = TextFormat(
    re.compile(r"[A-Za-z][A-Za-z0-9_]*"),
    "a Harper rule name (letters, digits and '_')",
)
_HUNSPELL_DICT_NAME = TextFormat(
    re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*"),
    "a Hunspell dictionary name (for example 'en_US' or 'de_DE')",
)
_PROSELINT_CHECK_NAME = TextFormat(
    re.compile(r"[a-z][a-z0-9_.]*"),
    "a proselint check path (for example 'typography.symbols')",
)
_LANGUAGETOOL_ID = TextFormat(
    re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*"),
    "a LanguageTool rule or category identifier",
)
_SINGLE_LINE_TERM = TextFormat(
    re.compile(r"[^\r\n\x00]+"),
    "a single-line term without line breaks",
)
_MAX_WORDS = 20_000
_MAX_WORDLISTS = 32
_MAX_RULE_OVERRIDES = 512


def _check_vale_rule_key(location: str, value: object) -> None:
    """Validate one Vale rule selector key in ``vale_rule_levels``."""
    require_text(
        location,
        value,
        expected="a Vale rule key (for example 'Vale.Spelling' or 'Vale.*')",
        pattern=_VALE_RULE_KEY,
        max_length=128,
    )


def _check_vale_rule_level(location: str, value: object) -> None:
    """Validate one Vale rule severity override value in ``vale_rule_levels``."""
    require_choice(location, value, tuple(sorted(_VALE_RULE_LEVELS)))


def _check_single_line_term(location: str, value: object) -> None:
    """Validate one single-line correction key or replacement in ``typos_corrections``."""
    require_text(
        location,
        value,
        expected="a nonempty single-line term without line breaks",
        pattern=_SINGLE_LINE_TERM.pattern,
        max_length=128,
    )


@dataclass(frozen=True, slots=True)
class ProseCheckOptions:
    """Configuration for multi-linter prose checks, readability and LanguageTool rules.

    Construction raises ``SettingsError`` when a value is invalid, repeated, or violates
    cross-field LanguageTool / wordlist constraints.

    Attributes:
        FIELD_BOUNDS: Numeric limits validated by :func:`validate_scalars`.
        linters: Ordered local prose linters to run under ``STY402``.
        language: Primary BCP-47 language tag (for example ``"en-US"``, ``"en-GB"``,
            ``"de-DE"``) mapped to every configured prose tool.
        accept_words: Academic jargon and proper nouns accepted across all local linters.
        accept_wordlists: Project-relative plain-text wordlist files (one term per line,
            ``#`` comments ignored).
        reject_words: Terms explicitly flagged by tools that support reject lists (Vale,
            Hunspell).
        use_project_configs: Whether to adopt validated project-local ``typos.toml``,
            ``.vale.ini`` and ``proselint.json`` files.
        vale_styles_path: Optional local directory containing offline Vale style packs.
        vale_styles: Vale styles to activate under ``[*.txt]``; the default, ``["Vale"]``,
            is the style built into Vale.
        vale_min_alert_level: Minimum Vale alert level to report.
        vale_rule_levels: Explicit ``[rule_pattern, level]`` overrides layered into Vale.
        harper_ignore_rules: Harper rule names passed via ``--ignore``.
        harper_only_rules: Harper rule names passed via ``--only``.
        harper_enable_rules: Default-off Harper rule names enabled alongside standard rules.
        hunspell_dictionaries: Explicit Hunspell dictionary names (defaults from
            ``language``, for example ``"en_US"``).
        hunspell_dictionary_paths: Optional local directories holding ``.dic``/``.aff``
            pairs staged into Hunspell's ``DICPATH``.
        hunspell_warn_rare_words: Pass ``-r`` to Hunspell to warn on rare dictionary words.
        typos_corrections: Explicit ``[wrong, right]`` replacements layered into
            ``typos.toml`` ``[default.extend-words]``.
        proselint_disabled_checks: Proselint check paths to disable in the staged config.
        proselint_enabled_checks: Proselint check paths to explicitly enable (child overrides
            parent disabled prefix).
        proselint_max_errors: Positive maximum findings limit written to proselint config.
        diction_beginner: Pass ``-b`` (report common beginner mistakes) to GNU ``diction``.
        diction_ignore_double_words: Pass ``-d`` (skip repeated-word checks already
            covered by ``STY308``) to GNU ``diction``.
        diction_phrase_file: Optional project-relative custom phrase file for ``diction``.
        diction_no_default_file: Pass ``-n`` to GNU ``diction`` (requires
            ``diction_phrase_file``).
        check_readability: Whether to run GNU ``style`` readability analysis (``STY403``).
        style_max_sentence_words: Flag sentences longer than this word count (``style -l``).
        style_max_ari: Flag sentences with ARI above this threshold (``style -r``).
        style_max_passive_pct: Warn when overall document passive-voice percentage exceeds
            this limit (``0..100``).
        style_max_avg_sentence_words: Warn when document average sentence length exceeds
            this limit (``1..200``).
        style_report_passive: Flag sentences using passive voice (``style -p``).
        style_report_nominalizations: Flag sentences with nominalizations (``style -N``).
        style_report_metrics: Emit the document readability summary finding when
            ``STY403`` runs.
        languagetool_mother_tongue: Optional native language tag for false-friend rules.
        languagetool_level: LanguageTool strictness/style level (lowercase in HTTP API,
            automatically uppercased for offline CLI).
        languagetool_disabled_rules: LanguageTool rule IDs to disable.
        languagetool_enabled_rules: LanguageTool rule IDs to enable.
        languagetool_disabled_categories: LanguageTool category IDs to disable.
        languagetool_enabled_categories: LanguageTool category IDs to enable.
        languagetool_enabled_only: Run only explicitly enabled LanguageTool rules/categories.
        languagetool_cli_memory_mb: Memory lease (MiB) for optional offline LanguageTool CLI.
    """

    FIELD_BOUNDS: ClassVar[dict[str, Bounds]] = {
        "proselint_max_errors": Bounds(1, 10_000),
        "style_max_sentence_words": Bounds(1, 1_000),
        "style_max_ari": Bounds(0, 100),
        "style_max_passive_pct": Bounds(0, 100),
        "style_max_avg_sentence_words": Bounds(1, 200),
        "languagetool_cli_memory_mb": Bounds(256, 8_192),
    }

    linters: tuple[LocalProseLinter, ...] = ()
    language: str = "en-US"
    accept_words: tuple[str, ...] = ()
    accept_wordlists: tuple[str, ...] = ()
    reject_words: tuple[str, ...] = ()
    use_project_configs: bool = True

    vale_styles_path: str | None = None
    vale_styles: tuple[str, ...] = ("Vale",)
    vale_min_alert_level: ValeAlertLevel = "suggestion"
    vale_rule_levels: tuple[tuple[str, str], ...] = ()

    harper_ignore_rules: tuple[str, ...] = ()
    harper_only_rules: tuple[str, ...] = ()
    harper_enable_rules: tuple[str, ...] = ()

    hunspell_dictionaries: tuple[str, ...] = ()
    hunspell_dictionary_paths: tuple[str, ...] = ()
    hunspell_warn_rare_words: bool = False

    typos_corrections: tuple[tuple[str, str], ...] = ()

    proselint_disabled_checks: tuple[str, ...] = ()
    proselint_enabled_checks: tuple[str, ...] = ()
    proselint_max_errors: int = 200

    diction_beginner: bool = False
    diction_ignore_double_words: bool = True
    diction_phrase_file: str | None = None
    diction_no_default_file: bool = False

    check_readability: bool = False
    style_max_sentence_words: int | None = None
    style_max_ari: float | None = None
    style_max_passive_pct: float | None = None
    style_max_avg_sentence_words: float | None = None
    style_report_passive: bool = False
    style_report_nominalizations: bool = False
    style_report_metrics: bool = True

    languagetool_mother_tongue: str | None = None
    languagetool_level: LanguageToolLevel = "default"
    languagetool_disabled_rules: tuple[str, ...] = ()
    languagetool_enabled_rules: tuple[str, ...] = ()
    languagetool_disabled_categories: tuple[str, ...] = ()
    languagetool_enabled_categories: tuple[str, ...] = ()
    languagetool_enabled_only: bool = False
    languagetool_cli_memory_mb: int = 512

    def __post_init__(self) -> None:
        validate_scalars(self)
        self._validate_shared_fields()
        self._validate_tool_fields()
        self._validate_languagetool_fields()

    def _validate_shared_fields(self) -> None:
        """Validate language, linter list and shared wordlists."""
        require_unique_strings("linters", self.linters, choices=frozenset(LOCAL_PROSE_LINTERS))
        require_text(
            "language",
            self.language,
            expected="a BCP-47 language tag (such as 'en-US' or 'de-DE')",
            pattern=_LANGUAGE_TAG,
            max_length=32,
        )
        require_unique_strings(
            "accept_words",
            self.accept_words,
            item_format=_SINGLE_LINE_TERM,
            max_items=_MAX_WORDS,
        )
        require_unique_strings("accept_wordlists", self.accept_wordlists, max_items=_MAX_WORDLISTS)
        require_unique_strings(
            "reject_words",
            self.reject_words,
            item_format=_SINGLE_LINE_TERM,
            max_items=_MAX_WORDS,
        )
        overlap = set(self.accept_words) & set(self.reject_words)
        if overlap:
            sample = ", ".join(sorted(overlap)[:3])
            raise SettingsError(
                f"accept_words and reject_words cannot list the same term(s): {sample}",
                ("accept_words", "reject_words"),
            )

    def _validate_tool_fields(self) -> None:
        """Validate Vale, Harper, Hunspell, Proselint and GNU diction fields."""
        require_text(
            "vale_styles_path",
            self.vale_styles_path,
            expected="a nonempty directory path",
            allow_none=True,
        )
        require_unique_strings(
            "vale_styles", self.vale_styles, item_format=_STYLE_NAME, max_items=64
        )
        if not self.vale_styles:
            raise SettingsError("vale_styles must name at least one style", ("vale_styles",))
        require_pairs(
            "vale_rule_levels",
            self.vale_rule_levels,
            first=_check_vale_rule_key,
            second=_check_vale_rule_level,
            unique_first=True,
            max_items=_MAX_RULE_OVERRIDES,
        )
        require_unique_strings(
            "harper_ignore_rules",
            self.harper_ignore_rules,
            item_format=_HARPER_RULE_NAME,
            max_items=_MAX_RULE_OVERRIDES,
        )
        require_unique_strings(
            "harper_only_rules",
            self.harper_only_rules,
            item_format=_HARPER_RULE_NAME,
            max_items=_MAX_RULE_OVERRIDES,
        )
        require_unique_strings(
            "harper_enable_rules",
            self.harper_enable_rules,
            item_format=_HARPER_RULE_NAME,
            max_items=_MAX_RULE_OVERRIDES,
        )
        if set(self.harper_ignore_rules) & set(self.harper_only_rules):
            raise SettingsError(
                "harper_ignore_rules and harper_only_rules cannot overlap",
                ("harper_ignore_rules", "harper_only_rules"),
            )
        if set(self.harper_ignore_rules) & set(self.harper_enable_rules):
            raise SettingsError(
                "harper_ignore_rules and harper_enable_rules cannot overlap",
                ("harper_ignore_rules", "harper_enable_rules"),
            )
        if self.harper_only_rules and self.harper_enable_rules:
            raise SettingsError(
                "harper_only_rules and harper_enable_rules cannot be combined "
                "(list opt-in rules directly in harper_only_rules)",
                ("harper_only_rules", "harper_enable_rules"),
            )
        require_unique_strings(
            "hunspell_dictionaries",
            self.hunspell_dictionaries,
            item_format=_HUNSPELL_DICT_NAME,
            max_items=16,
        )
        require_unique_strings(
            "hunspell_dictionary_paths", self.hunspell_dictionary_paths, max_items=16
        )
        require_pairs(
            "typos_corrections",
            self.typos_corrections,
            first=_check_single_line_term,
            second=_check_single_line_term,
            unique_first=True,
            max_items=_MAX_RULE_OVERRIDES,
        )
        require_unique_strings(
            "proselint_disabled_checks",
            self.proselint_disabled_checks,
            item_format=_PROSELINT_CHECK_NAME,
            max_items=_MAX_RULE_OVERRIDES,
        )
        require_unique_strings(
            "proselint_enabled_checks",
            self.proselint_enabled_checks,
            item_format=_PROSELINT_CHECK_NAME,
            max_items=_MAX_RULE_OVERRIDES,
        )
        if set(self.proselint_disabled_checks) & set(self.proselint_enabled_checks):
            raise SettingsError(
                "proselint_disabled_checks and proselint_enabled_checks cannot list the same check",
                ("proselint_disabled_checks", "proselint_enabled_checks"),
            )
        require_text(
            "diction_phrase_file",
            self.diction_phrase_file,
            expected="a nonempty project-relative file path",
            allow_none=True,
        )
        if self.diction_no_default_file and not self.diction_phrase_file:
            raise SettingsError(
                "diction_no_default_file requires diction_phrase_file",
                ("diction_no_default_file", "diction_phrase_file"),
            )

    def _validate_languagetool_fields(self) -> None:
        """Validate shared LanguageTool options and cross-field constraints."""
        require_text(
            "languagetool_mother_tongue",
            self.languagetool_mother_tongue,
            expected="a BCP-47 language tag (such as 'de-DE' or 'fr')",
            pattern=_LANGUAGE_TAG,
            max_length=32,
            allow_none=True,
        )
        for name in (
            "languagetool_disabled_rules",
            "languagetool_enabled_rules",
            "languagetool_disabled_categories",
            "languagetool_enabled_categories",
        ):
            require_unique_strings(
                name,
                getattr(self, name),
                item_format=_LANGUAGETOOL_ID,
                max_items=_MAX_RULE_OVERRIDES,
            )
        if self.languagetool_enabled_only:
            if not (self.languagetool_enabled_rules or self.languagetool_enabled_categories):
                raise SettingsError(
                    "languagetool_enabled_only requires languagetool_enabled_rules or "
                    "languagetool_enabled_categories",
                    (
                        "languagetool_enabled_only",
                        "languagetool_enabled_rules",
                        "languagetool_enabled_categories",
                    ),
                )
            if self.languagetool_disabled_rules or self.languagetool_disabled_categories:
                raise SettingsError(
                    "languagetool_enabled_only cannot be combined with disabled rules or "
                    "disabled categories",
                    (
                        "languagetool_enabled_only",
                        "languagetool_disabled_rules",
                        "languagetool_disabled_categories",
                    ),
                )

    @property
    def readability_enabled(self) -> bool:
        """Whether any GNU ``style`` readability policy (``STY403``) is enabled."""
        return bool(
            self.check_readability
            or self.style_max_sentence_words is not None
            or self.style_max_ari is not None
            or self.style_max_passive_pct is not None
            or self.style_max_avg_sentence_words is not None
            or self.style_report_passive
            or self.style_report_nominalizations
        )
