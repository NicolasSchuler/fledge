"""Shared wordlists, language mapping and safe config staging for local prose linters.

Implements Tier 2 (strict allowlist validation + re-serialized staging for ``typos.toml``,
``.vale.ini`` and ``proselint.json``) and Tier 3 (synthesized wordlists and dictionary
staging for ``harper-cli``, ``hunspell`` and GNU ``diction``). Untrusted project files are
never handed raw to an external tool and symlinks or out-of-root paths are refused.
"""

from __future__ import annotations

import json
import os
import tomllib
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from ...core.errors import PreparationError
from ...core.file_safety import FileTooLargeError, read_project_wordlists, read_regular_file
from ...core.options.prose_check_options import ProseCheckOptions

MAX_CONFIG_BYTES = 64 * 1024
_MAX_WORDLIST_BYTES = 256 * 1024
_MAX_TOTAL_WORDS = 20_000
_MAX_HUNSPELL_FILE_BYTES = 16 * 1024 * 1024
_MAX_HUNSPELL_TOTAL_BYTES = 32 * 1024 * 1024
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


def read_bounded_bytes(
    path: Path, max_bytes: int, label: str, *, root: Path | None = None
) -> bytes:
    """Read a verified regular non-symlink file within ``max_bytes`` without pre-allocating."""
    try:
        return read_regular_file(path, max_bytes, root=root)
    except FileTooLargeError as error:
        raise PreparationError(f"{label} exceeds the {max_bytes}-byte limit") from error
    except OSError as error:
        raise PreparationError(f"{label} could not be read safely: {error}") from error


def read_bounded_text(path: Path, max_bytes: int, label: str, *, root: Path | None = None) -> str:
    """Read UTF-8 text from a verified regular non-symlink file within ``max_bytes``."""
    data = read_bounded_bytes(path, max_bytes, label, root=root)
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
        text = read_bounded_text(candidate, MAX_CONFIG_BYTES, f"project {name}", root=root_resolved)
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
    for wrong, right in options.typos_corrections:
        extend_words[wrong] = right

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
    text = read_bounded_text(candidate, MAX_CONFIG_BYTES, f"project {name}", root=root_resolved)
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


def resolve_proselint_checks(root: Path, options: ProseCheckOptions) -> tuple[dict[str, bool], int]:
    """Return the effective merged proselint ``(checks, max_errors)`` for staging & filtering."""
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
    for enabled in options.proselint_enabled_checks:
        checks[enabled] = True
    return checks, max(1, max_errors)


def stage_proselint_config(
    root: Path,
    work: Path,
    options: ProseCheckOptions,
) -> tuple[Path, list[str]]:
    """Build a safe ``work/proselint-config.json`` with explicit positive ``max_errors``."""
    checks, max_errors = resolve_proselint_checks(root, options)
    # Always emit a positive max_errors so proselint v0.16+ never defaults it to 0.
    payload = {"max_errors": max_errors, "checks": checks}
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
                raw = read_bounded_bytes(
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
    text = read_bounded_text(source, _MAX_WORDLIST_BYTES, "diction_phrase_file", root=root_resolved)
    dest = work / "diction-phrases.txt"
    dest.write_text(text, encoding="utf-8")
    return dest
