"""Strict allowlist validator and clean synthesizer for ``tex-fmt.toml``.

Mirrors Fledge's ``.chktexrc`` trust boundary: a project's ``tex-fmt.toml`` is read
within strict size and symlink bounds, parsed with stdlib ``tomllib``, checked against
an allowlist of the ten pure formatting style keys (refusing execution/mode keys such as
``stdin``, ``check``, ``print``, ``verbosity`` and invalid ``wrap-chars`` that panic
``tex-fmt``), layered with ``FormattingOptions``, and re-serialized into a clean
workspace-local file passed via ``--config``.
"""

from __future__ import annotations

import json
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from ..core.file_safety import FileTooLargeError, read_regular_file
from ..core.limits import KIB
from ..core.options.formatting_options import (
    MAX_TAB_SIZE,
    MAX_TEXFMT_ENV_LIST,
    MAX_TEXFMT_WRAP_CHARS,
    MAX_WRAP_LENGTH,
    MIN_WRAP_LENGTH,
    TEXFMT_ENV_NAME,
    FormattingOptions,
    is_valid_wrap_char,
)

TEXFMT_CONFIG_NAME = "tex-fmt.toml"
MAX_TEXFMT_CONFIG_BYTES = 64 * KIB

_ALLOWED_STYLE_KEYS = frozenset(
    {
        "wrap",
        "wraplen",
        "wrapmin",
        "tabsize",
        "tabchar",
        "format-tables",
        "lists",
        "verbatims",
        "no-indent-envs",
        "wrap-chars",
    }
)
_FORBIDDEN_MODE_KEYS = frozenset({"stdin", "check", "print", "verbosity"})
_DEFAULT_FORMATTING = FormattingOptions()


@dataclass(frozen=True, slots=True)
class ProjectTexfmtConfig:
    """Validated formatting style values read from a project's ``tex-fmt.toml``."""

    wrap: bool | None = None
    wraplen: int | None = None
    wrapmin: int | None = None
    tabsize: int | None = None
    tabchar: Literal["space", "tab"] | None = None
    format_tables: bool | None = None
    lists: tuple[str, ...] = ()
    verbatims: tuple[str, ...] = ()
    no_indent_envs: tuple[str, ...] = ()
    wrap_chars: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class TexfmtConfigOutcome:
    """Result of reading and judging ``<source>/tex-fmt.toml``."""

    config: ProjectTexfmtConfig | None = None
    refusal: str | None = None


@dataclass(frozen=True, slots=True)
class EffectiveTexfmtConfig:
    """Complete style configuration serialized into a clean workspace ``tex-fmt.toml``."""

    wrap: bool
    wraplen: int
    wrapmin: int | None
    tabsize: int
    tabchar: Literal["space", "tab"]
    format_tables: bool
    lists: tuple[str, ...]
    verbatims: tuple[str, ...]
    no_indent_envs: tuple[str, ...]
    wrap_chars: tuple[str, ...]


class _TexfmtConfigRefused(Exception):
    """Raised internally on the first disallowed construct in ``tex-fmt.toml``."""


def _require_bool(table: dict[str, object], key: str) -> bool | None:
    if key not in table:
        return None
    value = table[key]
    if type(value) is not bool:
        raise _TexfmtConfigRefused(f"{key!r} must be a boolean")
    return value


def _require_int_bounds(
    table: dict[str, object], key: str, *, minimum: int, maximum: int | None = None
) -> int | None:
    if key not in table:
        return None
    value = table[key]
    if type(value) is not int or value < minimum or (maximum is not None and value > maximum):
        limit = f"between {minimum} and {maximum}" if maximum is not None else f"at least {minimum}"
        raise _TexfmtConfigRefused(f"{key!r} must be an integer {limit}")
    return value


def _require_env_list(table: dict[str, object], key: str) -> tuple[str, ...]:
    if key not in table:
        return ()
    value = table[key]
    if not isinstance(value, list) or len(value) > MAX_TEXFMT_ENV_LIST:
        raise _TexfmtConfigRefused(
            f"{key!r} must be a list of at most {MAX_TEXFMT_ENV_LIST} environment names"
        )
    items: list[str] = []
    for entry in value:
        if not isinstance(entry, str) or not TEXFMT_ENV_NAME.fullmatch(entry):
            raise _TexfmtConfigRefused(f"{key!r} contains an invalid environment name {entry!r}")
        if entry not in items:
            items.append(entry)
    return tuple(items)


def _require_wrap_chars(table: dict[str, object]) -> tuple[str, ...]:
    if "wrap-chars" not in table:
        return ()
    value = table["wrap-chars"]
    if not isinstance(value, list) or len(value) > MAX_TEXFMT_WRAP_CHARS:
        raise _TexfmtConfigRefused(
            f"'wrap-chars' must be a list of at most {MAX_TEXFMT_WRAP_CHARS} single characters"
        )
    items: list[str] = []
    for entry in value:
        if not is_valid_wrap_char(entry):
            raise _TexfmtConfigRefused(
                "'wrap-chars' entries must each be a single printable character "
                "(multi-character or empty values cause tex-fmt to panic)"
            )
        assert isinstance(entry, str)
        if entry not in items:
            items.append(entry)
    return tuple(items)


def _validate_texfmt_table(table: dict[str, object]) -> ProjectTexfmtConfig:
    """Validate parsed ``tex-fmt.toml`` keys and bounds strictly."""
    forbidden = sorted(_FORBIDDEN_MODE_KEYS & set(table))
    if forbidden:
        raise _TexfmtConfigRefused(f"sets disallowed execution/mode key(s) {', '.join(forbidden)}")
    unknown = sorted(set(table) - _ALLOWED_STYLE_KEYS)
    if unknown:
        raise _TexfmtConfigRefused(f"sets unsupported key(s) {', '.join(unknown)}")
    wrap = _require_bool(table, "wrap")
    format_tables = _require_bool(table, "format-tables")
    wraplen = _require_int_bounds(
        table, "wraplen", minimum=MIN_WRAP_LENGTH, maximum=MAX_WRAP_LENGTH
    )
    wrapmin = _require_int_bounds(table, "wrapmin", minimum=1, maximum=MAX_WRAP_LENGTH)
    if wraplen is not None and wrapmin is not None and wrapmin > wraplen:
        raise _TexfmtConfigRefused("'wrapmin' cannot exceed 'wraplen'")
    tabsize = _require_int_bounds(table, "tabsize", minimum=1, maximum=MAX_TAB_SIZE)
    tabchar: Literal["space", "tab"] | None = None
    if "tabchar" in table:
        raw_tabchar = table["tabchar"]
        if not isinstance(raw_tabchar, str) or raw_tabchar not in {"space", "tab"}:
            raise _TexfmtConfigRefused("'tabchar' must be 'space' or 'tab'")
        tabchar = "tab" if raw_tabchar == "tab" else "space"
    return ProjectTexfmtConfig(
        wrap=wrap,
        wraplen=wraplen,
        wrapmin=wrapmin,
        tabsize=tabsize,
        tabchar=tabchar,
        format_tables=format_tables,
        lists=_require_env_list(table, "lists"),
        verbatims=_require_env_list(table, "verbatims"),
        no_indent_envs=_require_env_list(table, "no-indent-envs"),
        wrap_chars=_require_wrap_chars(table),
    )


def judge_texfmt_config(data: bytes) -> TexfmtConfigOutcome:
    """Parse and validate raw ``tex-fmt.toml`` bytes."""
    if b"\0" in data:
        return TexfmtConfigOutcome(refusal="contains a NUL byte")
    try:
        parsed = tomllib.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, tomllib.TOMLDecodeError, RecursionError, ValueError) as error:
        return TexfmtConfigOutcome(refusal=f"is not valid UTF-8 TOML ({error})")
    if not isinstance(parsed, dict):
        return TexfmtConfigOutcome(refusal="must be a TOML table")
    try:
        return TexfmtConfigOutcome(config=_validate_texfmt_table(parsed))
    except _TexfmtConfigRefused as error:
        return TexfmtConfigOutcome(refusal=str(error))


def read_project_texfmt_config(source: Path) -> TexfmtConfigOutcome:
    """Find, read within bounds, and validate ``<source>/tex-fmt.toml``."""
    candidate = source / TEXFMT_CONFIG_NAME
    if candidate.is_symlink():
        return TexfmtConfigOutcome(refusal="is a symbolic link, which Fledge refuses to read")
    if not candidate.exists():
        return TexfmtConfigOutcome()
    try:
        data = read_regular_file(candidate, MAX_TEXFMT_CONFIG_BYTES, root=source)
    except FileTooLargeError:
        return TexfmtConfigOutcome(
            refusal=f"exceeds the {MAX_TEXFMT_CONFIG_BYTES // KIB} KiB configuration size limit"
        )
    except OSError as error:
        cause = (error.strerror or type(error).__name__).lower()
        return TexfmtConfigOutcome(refusal=f"could not be read ({cause})")
    return judge_texfmt_config(data)


def _merge_unique(first: tuple[str, ...], second: tuple[str, ...]) -> tuple[str, ...]:
    """Combine two string tuples while preserving first-seen order."""
    return tuple(dict.fromkeys((*first, *second)))


def _has_extended_options(options: FormattingOptions) -> bool:
    """Return whether ``options`` enables any tex-fmt setting beyond wraplen/tabsize."""
    return any(
        (
            options.wrap is not None,
            options.wrap_min is not None,
            options.use_tabs is not None,
            options.format_tables is not None,
            options.lists,
            options.verbatims,
            options.no_indent_envs,
            options.wrap_chars,
        )
    )


def build_effective_texfmt_config(
    options: FormattingOptions, project: ProjectTexfmtConfig | None
) -> EffectiveTexfmtConfig | None:
    """Layer ``options`` over validated ``project`` style settings, or ``None`` for defaults."""
    if project is None and not _has_extended_options(options):
        return None
    proj = project or ProjectTexfmtConfig()
    explicit = options.explicit_line_fields
    wraplen = (
        options.wrap_length
        if (
            "wrap_length" in explicit
            or options.wrap_length != _DEFAULT_FORMATTING.wrap_length
            or proj.wraplen is None
        )
        else proj.wraplen
    )
    tabsize = (
        options.tab_size
        if (
            "tab_size" in explicit
            or options.tab_size != _DEFAULT_FORMATTING.tab_size
            or proj.tabsize is None
        )
        else proj.tabsize
    )
    wrap = (
        options.wrap if options.wrap is not None else (proj.wrap if proj.wrap is not None else True)
    )
    tabchar: Literal["space", "tab"] = (
        ("tab" if options.use_tabs else "space")
        if options.use_tabs is not None
        else (proj.tabchar if proj.tabchar is not None else "space")
    )
    format_tables = (
        options.format_tables
        if options.format_tables is not None
        else (proj.format_tables if proj.format_tables is not None else False)
    )
    raw_wrapmin = options.wrap_min if options.wrap_min is not None else proj.wrapmin
    wrapmin = min(raw_wrapmin, wraplen) if raw_wrapmin is not None else None
    merged_wrap_chars = _merge_unique(proj.wrap_chars, options.wrap_chars)
    if merged_wrap_chars and " " not in merged_wrap_chars:
        # tex-fmt replaces its default [" "] breakpoint list when wrap-chars is set; preserve
        # ordinary ASCII space wrapping alongside added breakpoints such as CJK punctuation.
        merged_wrap_chars = (" ", *merged_wrap_chars)
    return EffectiveTexfmtConfig(
        wrap=wrap,
        wraplen=wraplen,
        wrapmin=wrapmin,
        tabsize=tabsize,
        tabchar=tabchar,
        format_tables=format_tables,
        lists=_merge_unique(proj.lists, options.lists),
        verbatims=_merge_unique(proj.verbatims, options.verbatims),
        no_indent_envs=_merge_unique(proj.no_indent_envs, options.no_indent_envs),
        wrap_chars=merged_wrap_chars,
    )


def _toml_string_list(values: tuple[str, ...]) -> str:
    return "[" + ", ".join(json.dumps(item, ensure_ascii=False) for item in values) + "]"


def serialize_texfmt_toml(config: EffectiveTexfmtConfig) -> str:
    """Serialize ``config`` into a clean, execution-locked ``tex-fmt.toml`` document."""
    lines = [
        f"wrap = {'true' if config.wrap else 'false'}",
        f"wraplen = {config.wraplen}",
        f"tabsize = {config.tabsize}",
        f'tabchar = "{config.tabchar}"',
        f"format-tables = {'true' if config.format_tables else 'false'}",
    ]
    if config.wrapmin is not None:
        lines.append(f"wrapmin = {config.wrapmin}")
    if config.lists:
        lines.append(f"lists = {_toml_string_list(config.lists)}")
    if config.verbatims:
        lines.append(f"verbatims = {_toml_string_list(config.verbatims)}")
    if config.no_indent_envs:
        lines.append(f"no-indent-envs = {_toml_string_list(config.no_indent_envs)}")
    if config.wrap_chars:
        lines.append(f"wrap-chars = {_toml_string_list(config.wrap_chars)}")
    lines.extend(
        (
            "check = false",
            "print = true",
            "stdin = false",
            'verbosity = "warn"',
        )
    )
    return "\n".join(lines) + "\n"
