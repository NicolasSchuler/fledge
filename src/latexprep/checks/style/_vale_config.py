"""Safe offline ``.vale.ini``, style-tree and vocabulary staging for Vale.

Validates every staged YAML rule file with a fail-closed column-0 structural check so
Tengo ``script`` rules, YAML tags, escaped/quoted root keys, duplicate keys and escaping
``dicpath`` directives are refused before Vale ever sees them, while legitimate indented
regex patterns (``swap``, ``tokens``, ``exceptions``) pass unmodified.
"""

from __future__ import annotations

import configparser
import fnmatch
import re
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from importlib import resources
from pathlib import Path

from ...core.errors import PreparationError
from ...core.options.prose_check_options import ProseCheckOptions
from ._prose_config import MAX_CONFIG_BYTES, read_bounded_bytes, read_bounded_text

_MAX_VALE_FILES = 500
_MAX_VALE_TOTAL_BYTES = 4 * 1024 * 1024
_MAX_VALE_DEPTH = 16
_ALLOWED_VALE_EXTENSIONS = frozenset({".yml", ".yaml", ".txt", ".dic", ".aff"})
# Harmless package metadata and OS finder files inside `vale sync` style folders.
_VALE_IGNORED_METADATA_FILES = frozenset(
    {
        ".ds_store",
        "meta.json",
        "readme.md",
        "license",
        "license.md",
        "license.txt",
        "notice",
        "notice.md",
        "notice.txt",
    }
)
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
_VALE_ROOT_KEY_RE = re.compile(r"^([A-Za-z][A-Za-z0-9_-]*):(.*)$")
_VALE_INLINE_TAG_RE = re.compile(r"(?:^|[\s,:{[])(?:!![A-Za-z0-9_./:-]+|!<[^>\s]+>)")
_VALE_BRACE_GROUP_RE = re.compile(r"\{([^{}]+)\}")
_VALE_STYLE_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
_VALE_RULE_LEVELS = frozenset({"NO", "YES", "suggestion", "warning", "error"})
_VALE_FORBIDDEN_VALUE_CHARS = frozenset("\\!&*[]{}|>")
BUNDLED_VALE_STYLES = frozenset({"FledgeAcademic"})
ENGLISH_ONLY_VALE_STYLES = frozenset({"Vale"}) | BUNDLED_VALE_STYLES
_VALE_RESERVED_STYLES = ENGLISH_ONLY_VALE_STYLES
_VALE_RESERVED_CANONICAL = {name.lower(): name for name in _VALE_RESERVED_STYLES}
_VALE_RESERVED_STYLES_LOWER = frozenset(_VALE_RESERVED_CANONICAL) | {"config"}
_VALE_RESERVED_VOCABS_LOWER = frozenset({"fledge"})


def _vale_accept_pattern(word: str) -> str:
    """Escape regex metacharacters; allow sentence-initial caps for plain lowercase terms."""
    if word.isalpha() and word.islower() and len(word) >= 2:
        return f"[{word[0].upper()}{word[0]}]{re.escape(word[1:])}"
    return re.escape(word)


def _vale_reject_pattern(word: str) -> str:
    """Escape regex metacharacters so rejected words match literally in Vale vocabularies."""
    return re.escape(word)


def _strip_yaml_inline_comment(raw_rest: str) -> str:
    """Strip an unquoted trailing YAML comment (`` #...``) from a single-line scalar."""
    text = raw_rest.strip()
    if text.startswith("#"):
        return ""
    for idx, ch in enumerate(text):
        if ch == "#" and idx > 0 and text[idx - 1] in (" ", "\t"):
            return text[:idx].strip()
    return text


def _unquote_simple_yaml_scalar(raw_value: str, filename: str, key: str) -> str:
    """Unquote a simple single-line YAML scalar after refusing escapes, tags and anchors."""
    if not raw_value or any(ch in _VALE_FORBIDDEN_VALUE_CHARS for ch in raw_value):
        raise PreparationError(f"Vale rule {filename!r} uses an unsupported '{key}' expression")
    if raw_value[0] in ("'", '"'):
        if len(raw_value) < 2 or raw_value[-1] != raw_value[0]:
            raise PreparationError(f"Vale rule {filename!r} has an unclosed quoted '{key}' value")
        return raw_value[1:-1].strip()
    if "'" in raw_value or '"' in raw_value:
        raise PreparationError(f"Vale rule {filename!r} uses unexpected quotes in '{key}'")
    return raw_value


def _validate_vale_extends_value(raw_rest: str, filename: str) -> None:
    """Validate that a root ``extends:`` value names a single safe built-in Vale type."""
    cleaned = _unquote_simple_yaml_scalar(
        _strip_yaml_inline_comment(raw_rest), filename, "extends"
    ).lower()
    if cleaned == "script" or cleaned not in _VALE_SAFE_EXTENDS:
        raise PreparationError(
            f"Vale rule {filename!r} uses unsupported 'extends: {cleaned or raw_rest.strip()}', "
            "which Fledge refuses for safety"
        )


def _validate_vale_dicpath_value(raw_rest: str, filename: str) -> None:
    """Validate that a root ``dicpath:`` stays strictly relative inside ``StylesPath``."""
    dicpath = _unquote_simple_yaml_scalar(_strip_yaml_inline_comment(raw_rest), filename, "dicpath")
    path = Path(dicpath)
    if not dicpath or path.is_absolute() or ".." in path.parts:
        raise PreparationError(
            f"Vale rule {filename!r} sets unsafe dicpath {dicpath!r} escaping StylesPath"
        )


def _validate_root_line(
    line: str,
    filename: str,
    seen_root_keys: set[str],
) -> tuple[str, int]:
    """Validate one column-0 mapping key line; return ``(key_lower, extends_increment)``."""
    match = _VALE_ROOT_KEY_RE.match(line)
    if match is None:
        raise PreparationError(
            f"Vale rule {filename!r} uses unsupported top-level YAML syntax, "
            "which Fledge refuses for safety"
        )
    key_low = match.group(1).lower()
    raw_rest = match.group(2)
    if raw_rest and raw_rest[0] not in (" ", "\t"):
        raise PreparationError(
            f"Vale rule {filename!r} uses unsupported top-level YAML syntax, "
            "which Fledge refuses for safety"
        )
    if key_low in seen_root_keys:
        raise PreparationError(f"Vale rule {filename!r} duplicates top-level key {key_low!r}")
    seen_root_keys.add(key_low)
    if key_low == "script":
        raise PreparationError(
            f"Vale rule {filename!r} defines a 'script' directive, which Fledge refuses for safety"
        )
    if key_low == "extends":
        _validate_vale_extends_value(raw_rest, filename)
        return key_low, 1
    if key_low == "dicpath":
        _validate_vale_dicpath_value(raw_rest, filename)
        return key_low, 0
    trimmed_rest = raw_rest.lstrip()
    if trimmed_rest.startswith(("!!", "!<")):
        raise PreparationError(
            f"Vale rule {filename!r} uses explicit YAML tags, which Fledge refuses for safety"
        )
    return key_low, 0


def _decode_vale_yaml_bytes(raw: bytes, filename: str) -> str:
    """Decode UTF-8 (with optional BOM) YAML bytes after rejecting NUL bytes."""
    if b"\0" in raw:
        raise PreparationError(f"Vale rule file {filename!r} contains NUL bytes")
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError as error:
        raise PreparationError(
            f"Vale rule file {filename!r} is not valid UTF-8: {error}"
        ) from error


def _reject_inline_yaml_tag(line: str, filename: str) -> None:
    """Reject explicit YAML tags (``!!type`` or ``!<uri>``) on any non-comment line."""
    if _VALE_INLINE_TAG_RE.search(line):
        raise PreparationError(
            f"Vale rule {filename!r} uses explicit YAML tags, which Fledge refuses for safety"
        )


def validate_vale_yaml_bytes(raw: bytes, filename: str) -> None:
    """Fail-closed structural validator for a Vale YAML rule file.

    Refuses NUL bytes, invalid UTF-8, tab indentation, YAML directives, multi-document
    streams, root flow collections, quoted/escaped/tagged/aliased/duplicate root keys,
    Tengo ``script`` directives, missing/unknown ``extends`` values, indented continuations
    of ``extends`` or ``dicpath``, and ``dicpath`` escapes outside ``StylesPath``.
    """
    text = _decode_vale_yaml_bytes(raw, filename)
    seen_doc_start = False
    seen_root_keys: set[str] = set()
    extends_count = 0
    current_root_key: str | None = None

    for line in text.splitlines():
        indent_len = len(line) - len(line.lstrip(" \t"))
        if "\t" in line[:indent_len]:
            raise PreparationError(
                f"Vale rule {filename!r} uses tab indentation, which Fledge refuses for safety"
            )
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if indent_len == 0:
            if stripped == "---":
                if seen_doc_start or seen_root_keys:
                    raise PreparationError(
                        f"Vale rule {filename!r} contains multiple YAML document markers"
                    )
                seen_doc_start = True
                continue
            if (stripped == "-" or stripped.startswith("- ")) and current_root_key not in {
                None,
                "extends",
                "dicpath",
            }:
                _reject_inline_yaml_tag(line, filename)
                continue
            current_root_key, inc = _validate_root_line(line, filename, seen_root_keys)
            extends_count += inc
            continue
        if current_root_key is None or current_root_key in {"extends", "dicpath"}:
            raise PreparationError(f"Vale rule {filename!r} uses unsupported multiline YAML syntax")
        _reject_inline_yaml_tag(line, filename)

    if extends_count != 1:
        raise PreparationError(
            f"Vale rule {filename!r} must declare exactly one safe 'extends' directive"
        )


def _copy_validated_vale_tree(
    source_dir: Path,
    dest_dir: Path,
    *,
    source_root: Path,
    budget: list[int],
    depth: int = 0,
) -> None:
    """Copy a bounded, symlink-free Vale style or vocab directory writing exact validated bytes."""
    if depth > _MAX_VALE_DEPTH:
        raise PreparationError("Vale styles directory exceeds maximum nesting depth")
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
            _copy_validated_vale_tree(
                entry, target, source_root=source_root, budget=budget, depth=depth + 1
            )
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
        raw = read_bounded_bytes(entry, remaining, f"Vale file {entry.name!r}", root=source_root)
        budget[0] += 1
        budget[1] += len(raw)
        if entry.suffix.lower() in {".yml", ".yaml"}:
            validate_vale_yaml_bytes(raw, entry.name)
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
    """Validate, canonicalize reserved names and split a Vale ``BasedOnStyles`` list."""
    styles: list[str] = []
    seen_lower: set[str] = set()
    for style in (item.strip() for item in value.split(",") if item.strip()):
        if not _VALE_STYLE_NAME_RE.fullmatch(style):
            raise PreparationError(f"Invalid style name {style!r} in {ini_name}")
        low = style.lower()
        if low == "config":
            raise PreparationError(f"Reserved style name {style!r} is not allowed in {ini_name}")
        canonical = _VALE_RESERVED_CANONICAL.get(low, style)
        if low not in seen_lower:
            seen_lower.add(low)
            styles.append(canonical)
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


def _ini_get_ci(section: configparser.SectionProxy, target: str) -> str | None:
    """Case-insensitive lookup inside a case-preserving configparser section."""
    low = target.lower()
    for key, value in section.items():
        if key.lower() == low:
            return value.strip()
    return None


def _parse_vale_vocab_list(raw_vocab: str, ini_name: str) -> list[str]:
    """Validate and deduplicate project ``Vocab`` names while skipping reserved ``Fledge``."""
    vocabs: list[str] = []
    seen_lower: set[str] = set()
    for vocab in (v.strip() for v in raw_vocab.split(",") if v.strip()):
        if not _VALE_STYLE_NAME_RE.fullmatch(vocab):
            raise PreparationError(f"Invalid Vocab name {vocab!r} in {ini_name}")
        low = vocab.lower()
        if low in _VALE_RESERVED_VOCABS_LOWER or low in seen_lower:
            continue
        seen_lower.add(low)
        vocabs.append(vocab)
    return vocabs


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
    text = read_bounded_text(
        ini_path, MAX_CONFIG_BYTES, f"project {ini_path.name}", root=root_resolved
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
    vocabs = _parse_vale_vocab_list(_ini_get_ci(root_sec, "Vocab") or "", ini_path.name)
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
        if style.lower() in _VALE_RESERVED_STYLES_LOWER:
            continue
        style_src = _require_unlinked_subdir(resolved_root, style)
        if style_src is not None:
            _copy_validated_vale_tree(
                style_src, dest_styles_dir / style, source_root=resolved_root, budget=budget
            )
    vocabs_root = _require_unlinked_subdir(resolved_root, "config", "vocabularies")
    if vocabs_root is not None:
        for vocab in vocab_names:
            if vocab.lower() in _VALE_RESERVED_VOCABS_LOWER:
                continue
            vocab_src = _require_unlinked_subdir(resolved_root, "config", "vocabularies", vocab)
            if vocab_src is not None:
                _copy_validated_vale_tree(
                    vocab_src,
                    dest_styles_dir / "config" / "vocabularies" / vocab,
                    source_root=resolved_root,
                    budget=budget,
                )


def _stage_bundled_vale_style(style: str, dest_dir: Path, *, budget: list[int]) -> None:
    """Stage one shipped pure-YAML Vale style from package resources."""
    style_root = resources.files("latexprep").joinpath("vale_styles", style)
    dest_dir.mkdir(parents=True, exist_ok=True)
    for entry in sorted(style_root.iterdir(), key=lambda item: item.name):
        if not entry.is_file() or not entry.name.endswith((".yml", ".yaml")):
            continue
        raw = entry.read_bytes()
        remaining = _MAX_VALE_TOTAL_BYTES - budget[1]
        if budget[0] + 1 > _MAX_VALE_FILES or len(raw) > remaining:
            raise PreparationError("Vale styles directory exceeds file count or byte limits")
        validate_vale_yaml_bytes(raw, entry.name)
        budget[0] += 1
        budget[1] += len(raw)
        (dest_dir / entry.name).write_bytes(raw)


def _merge_unique(base: Sequence[str], extras: Sequence[str]) -> list[str]:
    """Return ``base`` followed by unseen items from ``extras`` preserving order (case-safe)."""
    out: list[str] = []
    seen_lower: set[str] = set()
    for item in (*base, *extras):
        low = item.lower()
        canonical = _VALE_RESERVED_CANONICAL.get(low, item)
        if low not in seen_lower:
            seen_lower.add(low)
            out.append(canonical)
    return out


def _default_user_vale_styles_dirs() -> tuple[Path, ...]:
    """Return platform-appropriate default user Vale style directories."""
    home = Path.home()
    xdg_default = home / ".local" / "share" / "vale" / "styles"
    if sys.platform == "darwin":
        return (home / "Library" / "Application Support" / "vale" / "styles", xdg_default)
    return (xdg_default,)


def effective_vale_styles_for_root(
    root: Path, options: ProseCheckOptions
) -> tuple[str, ...] | None:
    """Return merged configured + project Vale styles, or ``None`` if project config is invalid."""
    if not options.use_project_configs:
        return tuple(_merge_unique(options.vale_styles, ()))
    try:
        proj = _parse_project_vale_ini(root)
    except PreparationError:
        return None
    return tuple(_merge_unique(options.vale_styles, proj.styles))


def _stage_user_vale_styles(
    options: ProseCheckOptions,
    styles_dir: Path,
    styles: Sequence[str],
    vocabs: Sequence[str],
    *,
    budget: list[int],
) -> None:
    """Stage styles/vocabs from ``vale_styles_path`` or platform default user style directories."""
    if options.vale_styles_path:
        user_styles_root = Path(options.vale_styles_path).expanduser().resolve()
        if not user_styles_root.is_dir():
            raise PreparationError(
                f"Configured vale_styles_path does not exist: {options.vale_styles_path}"
            )
        _stage_vale_styles_from(user_styles_root, styles_dir, styles, vocabs, budget=budget)
        return
    for user_dir in _default_user_vale_styles_dirs():
        if not user_dir.is_dir() or user_dir.is_symlink():
            continue
        missing_styles = [
            s
            for s in styles
            if s.lower() not in _VALE_RESERVED_STYLES_LOWER and not (styles_dir / s).is_dir()
        ]
        missing_vocabs = [
            v
            for v in vocabs
            if v.lower() not in _VALE_RESERVED_VOCABS_LOWER
            and not (styles_dir / "config" / "vocabularies" / v).is_dir()
        ]
        if missing_styles or missing_vocabs:
            _stage_vale_styles_from(
                user_dir, styles_dir, missing_styles, missing_vocabs, budget=budget
            )


def _select_staged_styles_and_vocabs(
    styles: Sequence[str],
    vocabs: Sequence[str],
    styles_dir: Path,
    language: str,
    warnings: list[str],
) -> tuple[list[str], list[str]]:
    """Filter staged styles and vocabs to entries present on disk and compatible with language."""
    primary = language.lower().replace("_", "-").split("-", 1)[0]
    candidate_styles = [
        s
        for s in styles
        if s.lower() != "config" and (primary == "en" or s not in ENGLISH_ONLY_VALE_STYLES)
    ]
    effective_styles = [
        s for s in candidate_styles if s in _VALE_RESERVED_STYLES or (styles_dir / s).is_dir()
    ]
    omitted_styles = [
        s for s in candidate_styles if s not in _VALE_RESERVED_STYLES and s not in effective_styles
    ]
    if omitted_styles:
        hint_dir = (
            "~/Library/Application Support/vale/styles or ~/.local/share/vale/styles"
            if sys.platform == "darwin"
            else "~/.local/share/vale/styles"
        )
        warnings.append(
            f"Skipped missing Vale style(s): {', '.join(omitted_styles)} "
            f"(set prose_checks.vale_styles_path or install them in {hint_dir})"
        )
    if not effective_styles:
        if primary != "en":
            raise PreparationError(
                f"No non-English Vale styles were found on disk for language {language!r}"
            )
        effective_styles = ["Vale"]

    effective_vocabs = [
        v for v in vocabs if v == "Fledge" or (styles_dir / "config" / "vocabularies" / v).is_dir()
    ]
    omitted_vocabs = [v for v in vocabs if v != "Fledge" and v not in effective_vocabs]
    if omitted_vocabs:
        warnings.append(f"Skipped missing Vale vocabulary(ies): {', '.join(omitted_vocabs)}.")
    return effective_styles, effective_vocabs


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
    primary = options.language.lower().replace("_", "-").split("-", 1)[0]
    if primary == "en":
        for bundled in styles:
            if bundled in BUNDLED_VALE_STYLES:
                _stage_bundled_vale_style(bundled, styles_dir / bundled, budget=budget)
    if proj.styles_path is not None:
        _stage_vale_styles_from(proj.styles_path, styles_dir, styles, vocabs, budget=budget)
    _stage_user_vale_styles(options, styles_dir, styles, vocabs, budget=budget)
    effective_styles, effective_vocabs = _select_staged_styles_and_vocabs(
        styles, vocabs, styles_dir, options.language, warnings
    )

    ini_lines = [
        "StylesPath = vale-styles",
        f"MinAlertLevel = {min_level}",
        f"Vocab = {', '.join(effective_vocabs)}",
        "",
        "[*.txt]",
        f"BasedOnStyles = {', '.join(effective_styles)}",
        *(f"{key} = {overrides[key]}" for key in sorted(overrides)),
    ]
    vale_ini = work / ".vale.ini"
    vale_ini.write_text("\n".join(ini_lines) + "\n", encoding="utf-8")
    return vale_ini, warnings
