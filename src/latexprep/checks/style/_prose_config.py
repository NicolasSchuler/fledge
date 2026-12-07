"""Shared wordlists, language mapping and safe config staging for local prose linters.

Implements Tier 2 (strict allowlist validation + re-serialized staging for ``typos.toml``,
``.vale.ini`` and ``proselint.json``) and Tier 3 (synthesized wordlists and dictionary
staging for ``harper-cli``, ``hunspell`` and GNU ``diction``). Untrusted project files are
never handed raw to an external tool and symlinks or out-of-root paths are refused.
"""

from __future__ import annotations

import configparser
import fnmatch
import json
import os
import re
import tomllib
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from ...core.errors import PreparationError
from ...core.file_safety import FileTooLargeError, read_project_wordlists, read_regular_file
from ...core.options.prose_check_options import ProseCheckOptions

_MAX_CONFIG_BYTES = 64 * 1024
_MAX_WORDLIST_BYTES = 256 * 1024
_MAX_TOTAL_WORDS = 20_000
_MAX_VALE_FILES = 500
_MAX_VALE_TOTAL_BYTES = 4 * 1024 * 1024
_MAX_HUNSPELL_FILE_BYTES = 16 * 1024 * 1024
_MAX_HUNSPELL_TOTAL_BYTES = 32 * 1024 * 1024
_ALLOWED_VALE_EXTENSIONS = frozenset({".yml", ".yaml", ".txt", ".dic", ".aff"})
# Harmless package metadata and OS finder files inside `vale sync` style folders.
_VALE_IGNORED_METADATA_FILES = frozenset(
    {".ds_store", "meta.json", "readme.md", "license", "license.md", "license.txt"}
)
_ALLOWED_TYPOS_DEFAULT_KEYS = frozenset(
    {
        "locale",
        "unicode",
        "ignore-hex",
        "identifier-leading-digits",
        "extend-ignore-re",
        "extend-ignore-words-re",
        "extend-ignore-identifiers-re",
        "extend-words",
        "extend-identifiers",
    }
)
_TYPOS_LOCALES = frozenset({"en", "en-us", "en-gb", "en-ca", "en-au"})
_HARPER_DIALECTS = {
    "en-us": "us",
    "en-gb": "uk",
    "en-ca": "ca",
    "en-au": "au",
    "en-in": "in",
    "en": "us",
}
_VALE_FORBIDDEN_SECTIONS = frozenset({"formats", "asciidoctor", "sphinx"})
_VALE_FORBIDDEN_KEYS = frozenset({"transform", "grammars"})
_VALE_SAFE_EXTENDS = frozenset(
    {
        "existence",
        "substitution",
        "occurrence",
        "repetition",
        "consistency",
        "conditional",
        "capitalization",
        "metric",
        "spelling",
        "sequence",
        "raw",
    }
)
_VALE_EXTENDS_RE = re.compile(r"""(?i)(?:^|[\s,{])["']?extends["']?\s*:\s*([^\r\n,}#]+)""")
_VALE_SCRIPT_KEY_RE = re.compile(r"""(?i)(?:^|[\s,{])["']?script["']?\s*:""")
_VALE_YAML_TAG_RE = re.compile(r"(?:^|[\s,:{[])!![A-Za-z0-9_./:-]+")
_VALE_DICPATH_RE = re.compile(r"""(?i)(?:^|[\s,{])["']?dicpath["']?\s*:\s*([^\r\n,}#]+)""")
_VALE_BRACE_GROUP_RE = re.compile(r"\{([^{}]+)\}")
_VALE_STYLE_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
_VALE_RULE_LEVELS = frozenset({"NO", "YES", "suggestion", "warning", "error"})
_SYSTEM_HUNSPELL_DIRS = (
    Path("/Library/Spelling"),
    Path("/usr/share/hunspell"),
    Path("/usr/share/myspell"),
)


@dataclass(frozen=True, slots=True)
class StagedHunspell:
    """Staged Hunspell personal dictionary, dictionary names and ``DICPATH``."""

    personal_dic: Path
    dictionaries: tuple[str, ...]
    dicpath: str


def typos_locale(language: str) -> str:
    """Map a BCP-47 ``language`` tag to a ``typos`` locale string."""
    lower = language.lower().replace("_", "-")
    if lower in _TYPOS_LOCALES:
        return lower
    primary = lower.split("-", 1)[0]
    return primary if primary in _TYPOS_LOCALES else "en"


def harper_dialect(language: str) -> str:
    """Map a BCP-47 ``language`` tag to a ``harper-cli`` ``-d`` dialect."""
    lower = language.lower().replace("_", "-")
    if lower in _HARPER_DIALECTS:
        return _HARPER_DIALECTS[lower]
    return _HARPER_DIALECTS.get(lower.split("-", 1)[0], "us")


def hunspell_default_dict(language: str) -> str:
    """Map a BCP-47 ``language`` tag to a default Hunspell dictionary stem."""
    parts = language.replace("_", "-").split("-")
    if len(parts) >= 2:
        return f"{parts[0].lower()}_{parts[1].upper()}"
    defaults = {"en": "en_US", "de": "de_DE", "fr": "fr_FR", "es": "es_ES", "nl": "nl_NL"}
    return defaults.get(parts[0].lower(), parts[0].lower())


def diction_language(language: str) -> str:
    """Map a BCP-47 tag to GNU ``diction -L`` (``C``, ``de``, ``en``, ``en_GB``, ``nl``)."""
    lower = language.lower().replace("_", "-")
    if lower == "en-gb":
        return "en_GB"
    primary = lower.split("-", 1)[0]
    if primary in {"en", "de", "nl"}:
        return primary
    return "C"


def style_language(language: str) -> str:
    """Map a BCP-47 ``language`` tag to GNU ``style -L`` (``de``, ``en``, ``nl``)."""
    primary = language.lower().replace("_", "-").split("-", 1)[0]
    return primary if primary in {"de", "en", "nl"} else "en"


def _read_bounded_bytes(
    path: Path, max_bytes: int, label: str, *, root: Path | None = None
) -> bytes:
    """Read a verified regular non-symlink file within ``max_bytes`` without pre-allocating."""
    try:
        return read_regular_file(path, max_bytes, root=root)
    except FileTooLargeError as error:
        raise PreparationError(f"{label} exceeds the {max_bytes}-byte limit") from error
    except OSError as error:
        raise PreparationError(f"{label} could not be read safely: {error}") from error


def _read_bounded_text(path: Path, max_bytes: int, label: str, *, root: Path | None = None) -> str:
    """Read UTF-8 text from a verified regular non-symlink file within ``max_bytes``."""
    data = _read_bounded_bytes(path, max_bytes, label, root=root)
    if b"\0" in data:
        raise PreparationError(f"{label} contains NUL bytes")
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError as error:
        raise PreparationError(f"{label} is not valid UTF-8 text: {error}") from error


def _resolve_project_file(root: Path, rel_path: str, *, max_bytes: int, label: str) -> Path:
    """Validate that ``rel_path`` stays strictly inside ``root`` without symlinks."""
    candidate_rel = Path(rel_path)
    if candidate_rel.is_absolute() or ".." in candidate_rel.parts:
        raise PreparationError(f"{label} {rel_path!r} must be a relative path inside the project")
    root_resolved = root.resolve()
    current = root_resolved
    for part in candidate_rel.parts:
        current = current / part
        if current.is_symlink():
            raise PreparationError(f"{label} {rel_path!r} must not traverse symbolic links")
    resolved = current.resolve()
    if not resolved.is_relative_to(root_resolved):
        raise PreparationError(f"{label} {rel_path!r} escapes the project root")
    if not resolved.is_file():
        raise PreparationError(f"{label} {rel_path!r} does not exist")
    if resolved.stat().st_size > max_bytes:
        raise PreparationError(f"{label} {rel_path!r} exceeds the {max_bytes}-byte limit")
    return resolved


def load_shared_wordlists(
    root: Path, options: ProseCheckOptions
) -> tuple[tuple[str, ...], list[str]]:
    """Combine ``options.accept_words`` and project-relative ``accept_wordlists``."""
    file_words, warnings = read_project_wordlists(
        root,
        options.accept_wordlists,
        max_bytes=_MAX_WORDLIST_BYTES,
        max_terms=_MAX_TOTAL_WORDS,
    )
    words: list[str] = list(options.accept_words)
    seen: set[str] = set(words)
    for word in file_words:
        if word in seen:
            continue
        if len(words) >= _MAX_TOTAL_WORDS:
            warnings.append(f"Wordlist limit ({_MAX_TOTAL_WORDS} terms) reached; truncated.")
            break
        seen.add(word)
        words.append(word)
    return tuple(words), warnings


# --- typos.toml ------------------------------------------------------------------------


def _toml_quote(value: str) -> str:
    """Serialize ``value`` as a basic TOML string."""
    return json.dumps(value, ensure_ascii=False)


def _toml_value(value: object) -> str | None:
    """Serialize a safe scalar or list of strings to TOML syntax."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, str):
        return _toml_quote(value)
    if isinstance(value, list) and all(isinstance(item, str) for item in value):
        return "[" + ", ".join(_toml_quote(item) for item in value) + "]"
    return None


def _filter_typos_table(name: str, table: object) -> tuple[dict[str, object], list[str]]:
    """Allowlist-filter one parsed ``typos`` configuration table."""
    if not isinstance(table, dict):
        raise PreparationError(f"Project {name} has invalid typos configuration")
    warnings: list[str] = []
    stripped = sorted(key for key in table if key != "default")
    if stripped:
        warnings.append(f"Ignored non-[default] typos sections from {name}: {', '.join(stripped)}.")
    default_tbl = table.get("default", {})
    if not isinstance(default_tbl, dict):
        raise PreparationError(f"Project {name} [default] table is invalid")
    safe = {k: v for k, v in default_tbl.items() if k in _ALLOWED_TYPOS_DEFAULT_KEYS}
    ignored = sorted(set(default_tbl) - _ALLOWED_TYPOS_DEFAULT_KEYS)
    if ignored:
        warnings.append(
            f"Ignored disallowed typos [default] keys from {name}: {', '.join(ignored)}."
        )
    return safe, warnings


def _load_project_typos_defaults(root: Path) -> tuple[dict[str, object], list[str]]:
    """Read and allowlist-filter a project ``typos.toml`` or ``pyproject.toml``."""
    root_resolved = root.resolve()
    for name in ("typos.toml", "_typos.toml", ".typos.toml", "pyproject.toml"):
        candidate = root_resolved / name
        if not candidate.exists():
            continue
        text = _read_bounded_text(
            candidate, _MAX_CONFIG_BYTES, f"project {name}", root=root_resolved
        )
        try:
            parsed = tomllib.loads(text)
        except (tomllib.TOMLDecodeError, RecursionError) as error:
            raise PreparationError(f"Could not parse project {name}: {error}") from error
        if name == "pyproject.toml":
            tool_section = parsed.get("tool")
            if not isinstance(tool_section, dict) or "typos" not in tool_section:
                continue
            return _filter_typos_table(name, tool_section["typos"])
        return _filter_typos_table(name, parsed)
    return {}, []


def _extract_string_map(raw: object) -> dict[str, str]:
    """Keep only ``str -> str`` entries from an optional TOML table."""
    if not isinstance(raw, dict):
        return {}
    return {k: v for k, v in raw.items() if isinstance(k, str) and isinstance(v, str)}


def _render_toml_string_section(header: str, mapping: dict[str, str]) -> list[str]:
    """Render one sorted TOML table of string-to-string pairs."""
    if not mapping:
        return []
    return [
        f"\n[{header}]",
        *(f"{_toml_quote(k)} = {_toml_quote(mapping[k])}" for k in sorted(mapping)),
    ]


def stage_typos_config(
    root: Path,
    work: Path,
    options: ProseCheckOptions,
    accept_words: Sequence[str],
) -> tuple[Path, list[str]]:
    """Write a clean standalone ``work/typos.toml`` layering project defaults and options."""
    defaults, warnings = (
        _load_project_typos_defaults(root) if options.use_project_configs else ({}, [])
    )
    defaults.setdefault("locale", typos_locale(options.language))
    extend_words = _extract_string_map(defaults.pop("extend-words", None))
    extend_ids = _extract_string_map(defaults.pop("extend-identifiers", None))
    for word in accept_words:
        extend_words.setdefault(word, word)

    lines = ["[default]"]
    lines.extend(
        f"{key} = {rendered}"
        for key in sorted(defaults)
        if (rendered := _toml_value(defaults[key])) is not None
    )
    lines.extend(_render_toml_string_section("default.extend-words", extend_words))
    lines.extend(_render_toml_string_section("default.extend-identifiers", extend_ids))
    config_path = work / "typos.toml"
    config_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return config_path, warnings


# --- harper-cli ------------------------------------------------------------------------


def stage_harper_workspace(work: Path, accept_words: Sequence[str]) -> tuple[Path, Path]:
    """Write Harper's plain user dictionary (no ``#`` comments) and empty file-dicts dir."""
    user_dict = work / "harper-user-dict.txt"
    clean_words = [word for word in accept_words if word and not word.startswith("#")]
    user_dict.write_text(("\n".join(clean_words) + "\n") if clean_words else "", encoding="utf-8")
    file_dicts_dir = work / "harper-file-dicts"
    file_dicts_dir.mkdir(parents=True, exist_ok=True)
    return user_dict, file_dicts_dir


# --- Vale (.vale.ini + offline styles + v3 vocabularies) -------------------------------


def _vale_accept_pattern(word: str) -> str:
    """Escape regex metacharacters; allow sentence-initial caps for plain lowercase terms."""
    if word.isalpha() and word.islower() and len(word) >= 2:
        return f"[{word[0].upper()}{word[0]}]{re.escape(word[1:])}"
    return re.escape(word)


def _vale_reject_pattern(word: str) -> str:
    """Escape regex metacharacters so rejected words match literally in Vale vocabularies."""
    return re.escape(word)


def _check_vale_yaml_extends(active_text: str, filename: str) -> None:
    """Ensure every ``extends`` directive names a safe built-in Vale extension point."""
    for match in _VALE_EXTENDS_RE.finditer(active_text):
        raw_val = match.group(1).strip()
        if any(ch in raw_val for ch in ("\\", "!", "&", "*")):
            raise PreparationError(
                f"Vale rule {filename!r} uses an unsupported 'extends' expression"
            )
        cleaned = raw_val.strip("\"'").strip().lower()
        if cleaned == "script" or cleaned not in _VALE_SAFE_EXTENDS:
            raise PreparationError(
                f"Vale rule {filename!r} uses unsupported 'extends: {cleaned or raw_val}', "
                "which Fledge refuses for safety"
            )


def _check_vale_yaml_dicpaths(active_text: str, filename: str) -> None:
    """Ensure every ``dicpath`` directive stays strictly relative inside ``StylesPath``."""
    for match in _VALE_DICPATH_RE.finditer(active_text):
        raw_val = match.group(1).strip()
        if any(ch in raw_val for ch in ("\\", "!", "&", "*")):
            raise PreparationError(
                f"Vale rule {filename!r} sets unsafe dicpath {raw_val!r} escaping StylesPath"
            )
        dicpath = raw_val.strip("\"'").strip()
        p = Path(dicpath)
        if not dicpath or p.is_absolute() or ".." in p.parts:
            raise PreparationError(
                f"Vale rule {filename!r} sets unsafe dicpath {dicpath!r} escaping StylesPath"
            )


def _validate_vale_yaml_bytes(raw: bytes, filename: str) -> None:
    """Refuse Tengo ``script`` rules, YAML tags, unknown ``extends`` and escaping ``dicpath``."""
    if b"\0" in raw:
        raise PreparationError(f"Vale rule file {filename!r} contains NUL bytes")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as error:
        raise PreparationError(
            f"Vale rule file {filename!r} is not valid UTF-8: {error}"
        ) from error
    active_text = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))
    if _VALE_YAML_TAG_RE.search(active_text):
        raise PreparationError(
            f"Vale rule {filename!r} uses explicit YAML tags, which Fledge refuses for safety"
        )
    if _VALE_SCRIPT_KEY_RE.search(active_text):
        raise PreparationError(
            f"Vale rule {filename!r} defines a 'script' directive, which Fledge refuses for safety"
        )
    _check_vale_yaml_extends(active_text, filename)
    _check_vale_yaml_dicpaths(active_text, filename)


def _copy_validated_vale_tree(
    source_dir: Path,
    dest_dir: Path,
    *,
    source_root: Path,
    budget: list[int],
) -> None:
    """Copy a bounded, symlink-free Vale style or vocab directory writing exact validated bytes."""
    if source_dir.is_symlink() or not source_dir.is_dir():
        raise PreparationError(
            f"Vale directory {source_dir.name!r} must be a non-symlink directory"
        )
    dest_dir.mkdir(parents=True, exist_ok=True)
    for entry in sorted(source_dir.iterdir()):
        if entry.is_symlink():
            raise PreparationError(f"Vale styles must not contain symbolic links ({entry.name!r})")
        target = dest_dir / entry.name
        if entry.is_dir():
            _copy_validated_vale_tree(entry, target, source_root=source_root, budget=budget)
            continue
        if not entry.is_file() or entry.name.lower() in _VALE_IGNORED_METADATA_FILES:
            continue
        if entry.suffix.lower() not in _ALLOWED_VALE_EXTENSIONS:
            raise PreparationError(
                f"Unsupported file type {entry.name!r} inside Vale styles directory"
            )
        remaining = _MAX_VALE_TOTAL_BYTES - budget[1]
        if budget[0] + 1 > _MAX_VALE_FILES or remaining < 0:
            raise PreparationError("Vale styles directory exceeds file count or byte limits")
        raw = _read_bounded_bytes(entry, remaining, f"Vale file {entry.name!r}", root=source_root)
        budget[0] += 1
        budget[1] += len(raw)
        if entry.suffix.lower() in {".yml", ".yaml"}:
            _validate_vale_yaml_bytes(raw, entry.name)
        target.write_bytes(raw)


@dataclass(frozen=True, slots=True)
class _ProjectValeIni:
    """Validated fields extracted from a project ``.vale.ini``."""

    styles_path: Path | None = None
    styles: tuple[str, ...] = ()
    vocabs: tuple[str, ...] = ()
    overrides: tuple[tuple[str, str], ...] = ()
    min_level: str | None = None
    warnings: tuple[str, ...] = ()


def _resolve_vale_styles_path(
    root: Path, ini_name: str, raw_styles_path: str | None
) -> Path | None:
    """Validate and resolve a project ``StylesPath`` strictly inside ``root``."""
    if not raw_styles_path:
        return None
    rel = Path(raw_styles_path)
    if rel.is_absolute() or ".." in rel.parts:
        raise PreparationError(
            f"Project {ini_name} StylesPath {raw_styles_path!r} escapes project root"
        )
    candidate = root / rel
    if candidate.is_symlink() or not candidate.resolve().is_relative_to(root.resolve()):
        raise PreparationError(
            f"Project {ini_name} StylesPath {raw_styles_path!r} must stay inside root"
        )
    return candidate if candidate.is_dir() else None


def _parse_vale_style_list(value: str, ini_name: str) -> list[str]:
    """Validate and split a comma-separated Vale ``BasedOnStyles`` list."""
    styles: list[str] = []
    for style in (item.strip() for item in value.split(",") if item.strip()):
        if not _VALE_STYLE_NAME_RE.fullmatch(style):
            raise PreparationError(f"Invalid style name {style!r} in {ini_name}")
        if style not in styles:
            styles.append(style)
    return styles


def _expand_simple_braces(pattern: str) -> list[str]:
    """Expand one level of ``{a,b}`` glob alternation used in ``.vale.ini`` section headers."""
    match = _VALE_BRACE_GROUP_RE.search(pattern)
    if match is None:
        return [pattern]
    prefix = pattern[: match.start()]
    suffix = pattern[match.end() :]
    out: list[str] = []
    for option in match.group(1).split(","):
        out.extend(_expand_simple_braces(f"{prefix}{option.strip()}{suffix}"))
        if len(out) >= 32:
            break
    return out


def _vale_section_applies(section: str) -> bool:
    """Return whether a ``.vale.ini`` section glob applies to ``.txt`` or ``.tex`` prose."""
    if section in {"*", "*.txt", "*.tex"}:
        return True
    if section == "__root__":
        return False
    for expanded in _expand_simple_braces(section):
        if fnmatch.fnmatchcase("prose.txt", expanded) or fnmatch.fnmatchcase("main.tex", expanded):
            return True
    return False


def _extract_vale_section_rules(
    parser: configparser.RawConfigParser, ini_name: str
) -> tuple[list[str], dict[str, str], list[str]]:
    """Extract safe styles and rule overrides from sections matching ``.txt`` or ``.tex``."""
    styles: list[str] = []
    overrides: dict[str, str] = {}
    ignored_sections: list[str] = []
    for section in parser.sections():
        if section == "__root__":
            continue
        if not _vale_section_applies(section):
            ignored_sections.append(section)
            continue
        for key, value in parser[section].items():
            low = key.lower()
            if low in _VALE_FORBIDDEN_KEYS:
                raise PreparationError(f"Project {ini_name} defines forbidden {key!r}")
            if low == "lang" and not value.strip().lower().startswith("en"):
                raise PreparationError(
                    f"Project {ini_name} sets unsupported non-English Lang {value!r}"
                )
            if low == "basedonstyles":
                styles = _merge_unique(styles, _parse_vale_style_list(value, ini_name))
            elif "." in key and value.strip() in _VALE_RULE_LEVELS:
                overrides[key.strip()] = value.strip()
    warnings = (
        [
            f"Ignored non-LaTeX/text sections in {ini_name}: "
            + ", ".join(f"[{s}]" for s in ignored_sections[:5])
            + "."
        ]
        if ignored_sections
        else []
    )
    return styles, overrides, warnings


def _parse_project_vale_ini(root: Path) -> _ProjectValeIni:
    """Validate and parse project ``.vale.ini`` / ``_vale.ini`` if present."""
    root_resolved = root.resolve()
    ini_path = next(
        (
            root_resolved / name
            for name in (".vale.ini", "_vale.ini")
            if (root_resolved / name).exists()
        ),
        None,
    )
    if ini_path is None:
        return _ProjectValeIni()
    text = _read_bounded_text(
        ini_path, _MAX_CONFIG_BYTES, f"project {ini_path.name}", root=root_resolved
    )
    parser = configparser.RawConfigParser(interpolation=None, strict=False)
    parser.optionxform = str  # type: ignore[assignment]
    try:
        parser.read_string("[__root__]\n" + text)
    except configparser.Error as error:
        raise PreparationError(f"Could not parse project {ini_path.name}: {error}") from error

    for section in parser.sections():
        if section.lower() in _VALE_FORBIDDEN_SECTIONS:
            raise PreparationError(f"Project {ini_path.name} defines forbidden [{section}] section")
    root_sec = parser["__root__"]
    warnings: list[str] = []
    for key in root_sec:
        if key.lower() in _VALE_FORBIDDEN_KEYS:
            raise PreparationError(f"Project {ini_path.name} defines forbidden {key!r} directive")
        if key.lower() == "packages":
            warnings.append(f"Ignored Packages directive in {ini_path.name} (offline mode).")

    styles_path = _resolve_vale_styles_path(
        root_resolved, ini_path.name, _ini_get_ci(root_sec, "StylesPath")
    )
    raw_vocab = _ini_get_ci(root_sec, "Vocab") or ""
    vocabs = [v.strip() for v in raw_vocab.split(",") if v.strip()]
    for vocab in vocabs:
        if not _VALE_STYLE_NAME_RE.fullmatch(vocab):
            raise PreparationError(f"Invalid Vocab name {vocab!r} in {ini_path.name}")
    styles, overrides, section_warnings = _extract_vale_section_rules(parser, ini_path.name)
    warnings.extend(section_warnings)
    return _ProjectValeIni(
        styles_path=styles_path,
        styles=tuple(styles),
        vocabs=tuple(vocabs),
        overrides=tuple(overrides.items()),
        min_level=_ini_get_ci(root_sec, "MinAlertLevel"),
        warnings=tuple(warnings),
    )


def _ini_get_ci(section: configparser.SectionProxy, target: str) -> str | None:
    """Case-insensitive lookup inside a case-preserving configparser section."""
    low = target.lower()
    for key, value in section.items():
        if key.lower() == low:
            return value.strip()
    return None


def _require_unlinked_subdir(root: Path, *parts: str) -> Path | None:
    """Step through ``parts`` below ``root`` rejecting any symbolic link or root escape."""
    current = root
    for part in parts:
        current = current / part
        if current.is_symlink():
            raise PreparationError(
                f"Vale styles directory must not contain symbolic links ({part!r})"
            )
        if not current.exists():
            return None
        if not current.is_dir() or not current.resolve().is_relative_to(root):
            raise PreparationError(f"Vale directory {part!r} escapes configured StylesPath")
    return current


def _stage_vale_styles_from(
    source_root: Path,
    dest_styles_dir: Path,
    style_names: Sequence[str],
    vocab_names: Sequence[str],
    *,
    budget: list[int],
) -> None:
    """Stage requested style folders and v3 vocabularies from ``source_root``."""
    resolved_root = source_root.resolve()
    for style in style_names:
        if style == "Vale":
            continue
        style_src = _require_unlinked_subdir(resolved_root, style)
        if style_src is not None:
            _copy_validated_vale_tree(
                style_src, dest_styles_dir / style, source_root=resolved_root, budget=budget
            )
    vocabs_root = _require_unlinked_subdir(resolved_root, "config", "vocabularies")
    if vocabs_root is not None:
        for vocab in vocab_names:
            if vocab == "Fledge":
                continue
            vocab_src = _require_unlinked_subdir(resolved_root, "config", "vocabularies", vocab)
            if vocab_src is not None:
                _copy_validated_vale_tree(
                    vocab_src,
                    dest_styles_dir / "config" / "vocabularies" / vocab,
                    source_root=resolved_root,
                    budget=budget,
                )


def _merge_unique(base: Sequence[str], extras: Sequence[str]) -> list[str]:
    """Return ``base`` followed by unseen items from ``extras`` preserving order."""
    return list(dict.fromkeys((*base, *extras)))


def stage_vale_workspace(
    root: Path,
    work: Path,
    options: ProseCheckOptions,
    accept_words: Sequence[str],
) -> tuple[Path, list[str]]:
    """Create a validated offline ``work/.vale.ini`` and ``work/vale-styles/`` workspace."""
    styles_dir = work / "vale-styles"
    fledge_vocab = styles_dir / "config" / "vocabularies" / "Fledge"
    fledge_vocab.mkdir(parents=True, exist_ok=True)
    accept_lines = [_vale_accept_pattern(word) for word in accept_words if word]
    (fledge_vocab / "accept.txt").write_text(
        ("\n".join(accept_lines) + "\n") if accept_lines else "", encoding="utf-8"
    )
    reject_lines = [_vale_reject_pattern(word) for word in options.reject_words if word]
    (fledge_vocab / "reject.txt").write_text(
        ("\n".join(reject_lines) + "\n") if reject_lines else "", encoding="utf-8"
    )

    proj = _parse_project_vale_ini(root) if options.use_project_configs else _ProjectValeIni()
    styles = _merge_unique(options.vale_styles, proj.styles)
    vocabs = _merge_unique(("Fledge",), proj.vocabs)
    overrides = {**dict(proj.overrides), **dict(options.vale_rule_levels)}
    min_level = (
        proj.min_level
        if proj.min_level in {"suggestion", "warning", "error"}
        and options.vale_min_alert_level == "suggestion"
        else options.vale_min_alert_level
    )
    budget = [0, 0]
    warnings = list(proj.warnings)
    if proj.styles_path is not None:
        _stage_vale_styles_from(proj.styles_path, styles_dir, styles, vocabs, budget=budget)
    if options.vale_styles_path:
        user_styles_root = Path(options.vale_styles_path).expanduser().resolve()
        if not user_styles_root.is_dir():
            raise PreparationError(
                f"Configured vale_styles_path does not exist: {options.vale_styles_path}"
            )
        _stage_vale_styles_from(user_styles_root, styles_dir, styles, vocabs, budget=budget)
        effective_styles = styles
    else:
        default_user_styles = Path.home() / ".local" / "share" / "vale" / "styles"
        if default_user_styles.is_dir() and not default_user_styles.is_symlink():
            # Only fill styles/vocabs not already staged from the project so user-local
            # defaults never clobber project-vendored styles.
            missing_styles = [s for s in styles if s != "Vale" and not (styles_dir / s).is_dir()]
            missing_vocabs = [
                v
                for v in vocabs
                if v != "Fledge" and not (styles_dir / "config" / "vocabularies" / v).is_dir()
            ]
            if missing_styles or missing_vocabs:
                _stage_vale_styles_from(
                    default_user_styles, styles_dir, missing_styles, missing_vocabs, budget=budget
                )
        effective_styles = [s for s in styles if s == "Vale" or (styles_dir / s).is_dir()] or [
            "Vale"
        ]
        omitted = [s for s in styles if s != "Vale" and s not in effective_styles]
        if omitted:
            warnings.append(
                f"Skipped missing Vale style(s): {', '.join(omitted)} "
                "(set prose_checks.vale_styles_path or install them in ~/.local/share/vale/styles)"
            )

    ini_lines = [
        "StylesPath = vale-styles",
        f"MinAlertLevel = {min_level}",
        f"Vocab = {', '.join(vocabs)}",
        "",
        "[*.txt]",
        f"BasedOnStyles = {', '.join(effective_styles)}",
        *(f"{key} = {overrides[key]}" for key in sorted(overrides)),
    ]
    vale_ini = work / ".vale.ini"
    vale_ini.write_text("\n".join(ini_lines) + "\n", encoding="utf-8")
    return vale_ini, warnings


# --- proselint -------------------------------------------------------------------------


def _load_project_proselint_config(root: Path) -> tuple[dict[str, bool], int | None]:
    """Read and validate an optional project ``proselint.json`` / ``.proselintrc.json``."""
    root_resolved = root.resolve()
    candidate = next(
        (
            root_resolved / name
            for name in ("proselint.json", ".proselintrc.json")
            if (root_resolved / name).exists()
        ),
        None,
    )
    if candidate is None:
        return {}, None
    name = candidate.name
    text = _read_bounded_text(candidate, _MAX_CONFIG_BYTES, f"project {name}", root=root_resolved)
    try:
        parsed = json.loads(text)
    except (json.JSONDecodeError, RecursionError) as error:
        raise PreparationError(f"Could not parse project {name}: {error}") from error
    if not isinstance(parsed, dict):
        raise PreparationError(f"Project {name} must be a JSON object")
    extra_keys = sorted(set(parsed) - {"checks", "max_errors"})
    if extra_keys:
        raise PreparationError(f"Project {name} contains unsupported keys: {', '.join(extra_keys)}")
    checks: dict[str, bool] = {}
    raw_checks = parsed.get("checks")
    if raw_checks is not None:
        if not isinstance(raw_checks, dict) or not all(
            isinstance(k, str) and isinstance(v, bool) for k, v in raw_checks.items()
        ):
            raise PreparationError(f"Project {name} 'checks' must map strings to booleans")
        checks.update(raw_checks)
    raw_max = parsed.get("max_errors")
    if raw_max is not None and (
        isinstance(raw_max, bool) or not isinstance(raw_max, int) or raw_max < 1
    ):
        raise PreparationError(f"Project {name} 'max_errors' must be a positive integer")
    return checks, raw_max


def stage_proselint_config(
    root: Path,
    work: Path,
    options: ProseCheckOptions,
) -> tuple[Path, list[str]]:
    """Build a safe ``work/proselint-config.json`` with explicit positive ``max_errors``."""
    checks, proj_max = (
        _load_project_proselint_config(root) if options.use_project_configs else ({}, None)
    )
    max_errors = (
        min(proj_max, options.proselint_max_errors)
        if proj_max is not None
        else options.proselint_max_errors
    )
    for disabled in options.proselint_disabled_checks:
        checks[disabled] = False

    # Always emit a positive max_errors so proselint v0.16+ never defaults it to 0.
    payload = {"max_errors": max(1, max_errors), "checks": checks}
    cfg_path = work / "proselint-config.json"
    cfg_path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return cfg_path, []


# --- Hunspell & GNU diction ------------------------------------------------------------


def _user_hunspell_dirs() -> tuple[Path, ...]:
    """Return standard per-user Hunspell dictionary folders (such as macOS ~/Library/Spelling)."""
    home = Path.home()
    return (home / "Library" / "Spelling", home / ".local" / "share" / "hunspell")


def _stage_hunspell_files_from(
    source_dirs: Sequence[Path],
    staged_dir: Path,
    stems: Sequence[str],
    *,
    require_dirs_exist: bool,
) -> bool:
    """Copy complete non-symlink ``.dic``/``.aff`` pairs into ``staged_dir`` under budget."""
    total_copied = 0
    copied_any = False
    for raw_dir in source_dirs:
        if raw_dir.is_symlink() or not raw_dir.is_dir():
            if require_dirs_exist:
                raise PreparationError(
                    f"Configured hunspell_dictionary_paths entry missing: {raw_dir}"
                )
            continue
        src_dir = raw_dir.resolve()
        for stem in stems:
            dic_name, aff_name = f"{stem}.dic", f"{stem}.aff"
            if (staged_dir / dic_name).exists() and (staged_dir / aff_name).exists():
                continue
            dic_entry, aff_entry = src_dir / dic_name, src_dir / aff_name
            if not (
                dic_entry.exists()
                and not dic_entry.is_symlink()
                and dic_entry.is_file()
                and aff_entry.exists()
                and not aff_entry.is_symlink()
                and aff_entry.is_file()
            ):
                continue
            pair_bytes: list[tuple[str, bytes]] = []
            for name, entry in ((dic_name, dic_entry), (aff_name, aff_entry)):
                remaining = min(_MAX_HUNSPELL_FILE_BYTES, _MAX_HUNSPELL_TOTAL_BYTES - total_copied)
                if remaining < 0:
                    raise PreparationError(
                        "Configured Hunspell dictionaries exceed the aggregate size limit"
                    )
                raw = _read_bounded_bytes(
                    entry, remaining, f"Hunspell dictionary file {name!r}", root=src_dir
                )
                total_copied += len(raw)
                pair_bytes.append((name, raw))
            staged_dir.mkdir(parents=True, exist_ok=True)
            for name, raw in pair_bytes:
                (staged_dir / name).write_bytes(raw)
            copied_any = True
    return copied_any


def stage_hunspell_workspace(
    work: Path,
    options: ProseCheckOptions,
    accept_words: Sequence[str],
) -> StagedHunspell:
    """Stage Hunspell personal dictionary and selected ``.dic``/``.aff`` files under caps."""
    personal_dic = work / "personal.dic"
    # Personal dictionary format has NO word-count header; forbidden words take a leading '*'.
    lines = [word for word in accept_words if word and "\n" not in word and "\r" not in word]
    lines.extend(
        f"*{word}"
        for word in options.reject_words
        if word and "\n" not in word and "\r" not in word
    )
    personal_dic.write_text(("\n".join(lines) + "\n") if lines else "", encoding="utf-8")

    dictionaries = options.hunspell_dictionaries or (hunspell_default_dict(options.language),)
    search_dirs: list[str] = []
    staged_dir = work / "hunspell-dicts"
    if options.hunspell_dictionary_paths:
        explicit_dirs = [
            Path(raw_dir).expanduser() for raw_dir in options.hunspell_dictionary_paths
        ]
        _stage_hunspell_files_from(explicit_dirs, staged_dir, dictionaries, require_dirs_exist=True)
        staged_dir.mkdir(parents=True, exist_ok=True)
        search_dirs.append(str(staged_dir))
    elif _stage_hunspell_files_from(
        _user_hunspell_dirs(), staged_dir, dictionaries, require_dirs_exist=False
    ):
        search_dirs.append(str(staged_dir))

    search_dirs.extend(str(d) for d in _SYSTEM_HUNSPELL_DIRS if d.is_dir())

    return StagedHunspell(
        personal_dic=personal_dic,
        dictionaries=dictionaries,
        dicpath=os.pathsep.join(search_dirs),
    )


def stage_diction_phrase_file(root: Path, work: Path, options: ProseCheckOptions) -> Path | None:
    """Validate and stage an optional project-relative GNU ``diction`` phrase file."""
    if not options.diction_phrase_file:
        return None
    root_resolved = root.resolve()
    source = _resolve_project_file(
        root_resolved,
        options.diction_phrase_file,
        max_bytes=_MAX_WORDLIST_BYTES,
        label="diction_phrase_file",
    )
    text = _read_bounded_text(
        source, _MAX_WORDLIST_BYTES, "diction_phrase_file", root=root_resolved
    )
    dest = work / "diction-phrases.txt"
    dest.write_text(text, encoding="utf-8")
    return dest
