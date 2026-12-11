"""Generate TOML settings reference and preset summary Markdown from ``Settings`` and ``RULES``.

Imported by ``scripts/generate_check_docs.py`` and ``tests/architecture/test_docs.py``.
Every option group, top-level flattened field, shared table, nested record dataclass,
validation bound, default value, Google-style ``Attributes:`` docstring, and related rule
code is introspected directly from the live Python schema so documentation cannot drift.
"""

from __future__ import annotations

import dataclasses
import inspect
import re
import types
from enum import StrEnum
from typing import Any, Literal, Union, get_args, get_origin, get_type_hints

from latexprep.core.options.option_config import Bounds
from latexprep.core.rules.rules import RULES
from latexprep.core.settings import (
    FORMATTING_KEYS,
    MAX_DEFAULT_JOBS,
    MAX_DEFAULT_RENDER_JOBS,
    OPTION_GROUP_TABLES,
    OPTION_TYPES,
    RENAMED_SETTINGS,
    SHARED_TABLES,
    Settings,
    toml_table,
)
from latexprep.workflow.config_loader import load_settings
from latexprep.workflow.rule_catalogue import DEFAULT, OPT_IN, rule_activation
from latexprep.workspace.presets import PRESETS, preset_names, preset_text

_RST_DOUBLE_TICK = re.compile(r"``([^`]+)``")
_RST_ROLE = re.compile(r":[a-z]+:`~?([^`]+)`")
_ANGLE_TAG = re.compile(r"<([A-Za-z][A-Za-z0-9_.-]*)>")
_COMMENTED_KEY = re.compile(r"^\s*#\s*([a-z][a-z0-9_]*)\s*=", re.MULTILINE)
# Defaults that follow the machine, stated in words instead of a machine-specific number.
_DYNAMIC_DEFAULTS: dict[tuple[str, str], str] = {
    ("Settings", "jobs"): f"*the number of CPUs, at most {MAX_DEFAULT_JOBS}*",
    ("Settings", "render_jobs"): f"*half the CPUs, between 1 and {MAX_DEFAULT_RENDER_JOBS}*",
}

RECORD_EXAMPLES: dict[str, str] = {
    "ComparisonOptions": (
        "[workflow.comparison]\nchannel_tolerance = 0\nmax_changed_pixel_ratio = 0.0"
    ),
    "DocumentOptions": (
        '[[workflow.documents]]\nname = "main"\nmain = "main.tex"\n'
        'source_directory = "."\ninclude = []'
    ),
    "FieldEdit": (
        '[[bibliography_transform.field_edits]]\nkey = "knuth1984"\nfield = "title"\n'
        'expected = "The TeXbook"\nreplacement = "The {TeX}book"\n'
        "# Use expected_absent = true when adding a missing field, or remove = true to delete."
    ),
    "HeadingExpectation": (
        '[[structure_checks.heading_expectations]]\npage = 1\nnumber = "1"\ntitle = "Introduction"'
    ),
    "MetadataEdit": (
        '[[metadata_privacy.edits]]\npath = "main.tex"\nfield = "hypersetup.pdfauthor"\n'
        'expected_before = "Jane Author"\nreplacement = "Anonymous"'
    ),
    "PdfContrastSample": (
        '[[rendered_pdf_artwork.contrast_samples]]\nname = "caption"\nminimum_ratio = 4.5\n'
        'foreground = { name = "fg", page = 1, left_pt = 72, top_pt = 100, right_pt = 90, '
        "bottom_pt = 110 }\n"
        'background = { name = "bg", page = 1, left_pt = 92, top_pt = 100, right_pt = 110, '
        "bottom_pt = 110 }"
    ),
    "PdfRegion": (
        '[[pdf_checks.text_size_regions]]\nname = "figure-1"\npage = 2\n'
        "left_pt = 72\ntop_pt = 120\nright_pt = 540\nbottom_pt = 360\nmin_text_size_pt = 8.0"
    ),
    "PdfSectionBudget": (
        '[[pdf_checks.section_budgets]]\nname = "main-body"\n'
        "start_page = 1\nend_page = 8\nmax_pages = 8"
    ),
    "ReviewRule": (
        '[[reporting.suppressions]]\ncode = "BLD006"\npath = "main.tex"\n'
        'line_start = 42\nreason = "Intentional wide URL in footnote"'
    ),
}


def _clean_rst(text: str) -> str:
    """Convert inline reStructuredText from Google docstrings into safe Markdown text."""
    single = " ".join(text.split())
    single = _RST_DOUBLE_TICK.sub(r"`\1`", single)
    single = _RST_ROLE.sub(r"`\1`", single)
    parts = single.split("`")
    for index in range(0, len(parts), 2):
        parts[index] = _ANGLE_TAG.sub(r"`<\1>`", parts[index])
    return "`".join(parts).replace("|", r"\|")


def parse_attribute_docs(cls: type) -> dict[str, str]:
    """Extract ``Attributes:`` field descriptions from a dataclass docstring.

    Raises:
        ValueError: A dataclass field lacks an ``Attributes:`` entry.
    """
    doc = inspect.getdoc(cls) or ""
    lines = doc.splitlines()
    try:
        attr_index = next(i for i, line in enumerate(lines) if line.strip() == "Attributes:")
    except StopIteration:
        attr_index = len(lines)
    entries: dict[str, list[str]] = {}
    current: str | None = None
    for line in lines[attr_index + 1 :]:
        if line and not line[0].isspace():
            break
        stripped = line.strip()
        if not stripped:
            continue
        indent = len(line) - len(line.lstrip())
        if indent <= 4 and ":" in stripped:
            name, rest = stripped.split(":", 1)
            if name.isidentifier():
                current = name
                entries[current] = [rest.strip()] if rest.strip() else []
                continue
        if current is not None:
            entries[current].append(stripped)
    docs = {name: _clean_rst(" ".join(parts)) for name, parts in entries.items()}
    missing = [
        field.name
        for field in dataclasses.fields(cls)
        if not field.name.startswith("_") and field.name not in docs
    ]
    if missing:
        raise ValueError(f"{cls.__name__} missing Attributes docstring for: {', '.join(missing)}")
    return docs


def _summary_line(cls: type) -> str:
    """Return the first line of ``cls``'s docstring formatted as Markdown."""
    doc = inspect.getdoc(cls) or ""
    first = doc.splitlines()[0] if doc else ""
    return _clean_rst(first)


def _lowercase_start(sentence: str) -> str:
    """Lowercase the first letter of ``sentence`` so it can continue another one.

    A first word in capitals, such as ``PDF``, keeps its case.
    """
    if sentence[1:2].isupper():
        return sentence
    return sentence[:1].lower() + sentence[1:]


def _discover_nested_records(annotation: Any, found: dict[str, type]) -> None:
    """Recursively collect dataclass types referenced inside ``annotation``."""
    if isinstance(annotation, type) and dataclasses.is_dataclass(annotation):
        found.setdefault(annotation.__name__, annotation)
        hints = get_type_hints(annotation)
        for item in dataclasses.fields(annotation):
            _discover_nested_records(hints[item.name], found)
        return
    for arg in get_args(annotation):
        _discover_nested_records(arg, found)


def nested_record_classes() -> dict[str, type]:
    """Return every nested record dataclass reachable from ``OPTION_TYPES``, sorted by name."""
    found: dict[str, type] = {}
    for cls in OPTION_TYPES.values():
        hints = get_type_hints(cls)
        for item in dataclasses.fields(cls):
            _discover_nested_records(hints[item.name], found)
    return dict(sorted(found.items()))


def all_documented_option_classes() -> list[type]:
    """Return ``Settings``, every option group class, and every nested record class."""
    seen: dict[str, type] = {"Settings": Settings}
    for cls in OPTION_TYPES.values():
        seen.setdefault(cls.__name__, cls)
    for name, cls in nested_record_classes().items():
        seen.setdefault(name, cls)
    return list(seen.values())


def _format_literal(args: tuple[Any, ...]) -> str:
    """Format a ``Literal[...]`` type as Markdown inline-code choices."""
    return r" \| ".join(f'`"{item}"`' if isinstance(item, str) else f"`{item}`" for item in args)


def _format_tuple_type(args: tuple[Any, ...]) -> str:
    """Format homogeneous or fixed-arity tuple annotations as TOML array descriptions."""
    if len(args) == 2 and args[1] is Ellipsis:
        inner = args[0]
        if get_origin(inner) is tuple:
            pair = get_args(inner)
            if len(pair) == 2:
                return f"array of [{_format_type(pair[0])}, {_format_type(pair[1])}] pairs"
        return f"array of {_format_type(inner)}"
    if args and all(item is args[0] for item in args):
        return f"{len(args)}-element array of {_format_type(args[0])}"
    return "array of (" + ", ".join(_format_type(item) for item in args) + ")"


def _format_type(annotation: Any) -> str:
    """Render a Python field annotation into a concise TOML-oriented type string."""
    origin = get_origin(annotation)
    if origin in (Union, types.UnionType):
        non_none = [arg for arg in get_args(annotation) if arg is not type(None)]
        if len(non_none) == 1:
            return _format_type(non_none[0])
        return r" \| ".join(_format_type(arg) for arg in non_none)
    if origin is Literal:
        return _format_literal(get_args(annotation))
    if origin is tuple:
        return _format_tuple_type(get_args(annotation))
    if isinstance(annotation, type):
        if issubclass(annotation, StrEnum):
            return r" \| ".join(f'`"{member.value}"`' for member in annotation)
        if dataclasses.is_dataclass(annotation):
            anchor = annotation.__name__.lower()
            return f"[`{annotation.__name__}`](#{anchor})"
        primitives = {bool: "boolean", int: "integer", float: "number", str: "string"}
        if annotation in primitives:
            return primitives[annotation]
        return f"`{annotation.__name__}`"
    return f"`{annotation}`"


def _format_number(value: float) -> str:
    """Format an int or float bound compactly, adding underscores for large integers."""
    if isinstance(value, int) or value.is_integer():
        integer = int(value)
        return f"{integer:_}" if abs(integer) >= 10_000 else str(integer)
    return str(value)


def _format_bounds(cls: type, field_name: str) -> str:
    """Format ``FIELD_BOUNDS`` constraints for ``cls.field_name``, or ``—`` when unbounded."""
    bounds: Bounds | None = getattr(cls, "FIELD_BOUNDS", {}).get(field_name)
    if bounds is None:
        return "—"
    low_op = ">" if bounds.exclusive_minimum else ">="
    if bounds.minimum is not None and bounds.maximum is not None:
        if bounds.exclusive_minimum:
            return f"`>{_format_number(bounds.minimum)}` and `<={_format_number(bounds.maximum)}`"
        return f"`{_format_number(bounds.minimum)}..{_format_number(bounds.maximum)}`"
    if bounds.minimum is not None:
        return f"`{low_op} {_format_number(bounds.minimum)}`"
    if bounds.maximum is not None:
        return f"`<= {_format_number(bounds.maximum)}`"
    return "—"


def _format_toml_value(value: Any) -> str:
    """Render a scalar or tuple default value in TOML syntax."""
    if value is None:
        return "*unset*"
    if isinstance(value, bool):
        return "`true`" if value else "`false`"
    if isinstance(value, int):
        return f"`{_format_number(value)}`"
    if isinstance(value, float):
        return f"`{value}`"
    if isinstance(value, str):
        return f'`"{value}"`'
    if isinstance(value, tuple):
        if not value:
            return "`[]`"
        items = ", ".join(_format_toml_value(item).strip("`") for item in value)
        return f"`[{items}]`"
    if dataclasses.is_dataclass(value):
        return f"default [`{type(value).__name__}`](#{type(value).__name__.lower()})"
    return f"`{value!r}`"


def _format_default(cls: type, field_obj: dataclasses.Field[Any], instance: Any | None) -> str:
    """Format the default value of ``field_obj`` without baking machine-specific values."""
    key = (cls.__name__, field_obj.name)
    if key in _DYNAMIC_DEFAULTS:
        return _DYNAMIC_DEFAULTS[key]
    if instance is not None:
        return _format_toml_value(getattr(instance, field_obj.name))
    if field_obj.default is not dataclasses.MISSING:
        return _format_toml_value(field_obj.default)
    if field_obj.default_factory is not dataclasses.MISSING:
        return _format_toml_value(field_obj.default_factory())
    return "*required*"


def _rules_by_setting() -> dict[tuple[str | None, str], list[str]]:
    """Reverse-index ``RULES`` to map ``(toml_table_or_None, field_name)`` to rule codes."""
    index: dict[tuple[str | None, str], set[str]] = {}
    for rule in RULES:
        for trigger in rule.triggers:
            table = None if trigger.group is None else toml_table(trigger.group)
            for name, _ in trigger.fields:
                index.setdefault((table, name), set()).add(rule.code)
            if trigger.online_gate and table is not None:
                index.setdefault((table, "online"), set()).add(rule.code)
        for group, name in rule.tuning_settings:
            table = None if group is None else toml_table(group)
            index.setdefault((table, name), set()).add(rule.code)
    return {key: sorted(codes) for key, codes in index.items()}


def _format_rule_codes(codes: list[str]) -> str:
    """Format a list of related rule codes as Markdown inline code, or ``—`` when empty."""
    return ", ".join(f"`{code}`" for code in codes) if codes else "—"


def _setting_rows(
    cls: type,
    *,
    table: str | None,
    instance: Any,
    rule_index: dict[tuple[str | None, str], list[str]],
    include: set[str] | None = None,
    exclude: set[str] | None = None,
) -> list[str]:
    """Render Markdown table rows for selected fields of ``cls``."""
    hints = get_type_hints(cls)
    docs = parse_attribute_docs(cls)
    rows: list[str] = []
    for item in dataclasses.fields(cls):
        if item.name.startswith("_"):
            continue
        if include is not None and item.name not in include:
            continue
        if exclude is not None and item.name in exclude:
            continue
        codes = _format_rule_codes(rule_index.get((table, item.name), []))
        cells = [
            f"`{item.name}`",
            _format_type(hints[item.name]),
            _format_default(cls, item, instance),
            _format_bounds(cls, item.name),
            codes,
            docs[item.name],
        ]
        rows.append("| " + " | ".join(cells) + " |")
    return rows


def _setting_table(rows: list[str]) -> str:
    """Wrap ``rows`` in the standard 6-column settings table header."""
    header = "| Setting | Type | Default | Constraints | Checks | Description |"
    divider = "| --- | --- | --- | --- | --- | --- |"
    return "\n".join([header, divider, *rows]) + "\n"


def _render_top_level_sections(
    defaults: Settings, rule_index: dict[tuple[str | None, str], list[str]]
) -> list[str]:
    """Render the top-level settings sections (general, formatting, manuscript, PDF)."""
    direct = {item.name for item in dataclasses.fields(Settings) if item.name not in OPTION_TYPES}
    sections = [
        (
            "General, build and runtime",
            "Top-level workflow, execution, sandbox and import limits.",
            Settings,
            defaults,
            direct,
            None,
        ),
        (
            "Formatting line layout",
            "These formatting settings are written at the top level, not inside "
            "`[formatting_options]`.",
            OPTION_TYPES["formatting_options"],
            defaults.formatting_options,
            set(FORMATTING_KEYS),
            None,
        ),
        (
            "Manuscript constraints",
            _summary_line(OPTION_TYPES["manuscript"]),
            OPTION_TYPES["manuscript"],
            defaults.manuscript,
            None,
            None,
        ),
        (
            "PDF inspection policies",
            _summary_line(OPTION_TYPES["pdf"]),
            OPTION_TYPES["pdf"],
            defaults.pdf,
            None,
            None,
        ),
    ]
    parts = ["## Top-level settings\n\n"]
    for heading, intro, cls, instance, include, exclude in sections:
        rows = _setting_rows(
            cls,
            table=None,
            instance=instance,
            rule_index=rule_index,
            include=include,
            exclude=exclude,
        )
        parts.append(f"### {heading}\n\n{intro}\n\n{_setting_table(rows)}\n")
    return parts


def _render_table_sections(
    defaults: Settings, rule_index: dict[tuple[str | None, str], list[str]]
) -> list[str]:
    """Render one subsection per TOML table in ``OPTION_GROUP_TABLES``."""
    shared_by_table: dict[str, list[str]] = {}
    for group, table in SHARED_TABLES.items():
        shared_by_table.setdefault(table, []).append(group)

    parts = ["## Configuration tables\n\n"]
    for table_name in sorted(OPTION_GROUP_TABLES):
        cls = OPTION_GROUP_TABLES[table_name]
        exclude = set(FORMATTING_KEYS) if table_name == "formatting_options" else None
        rows = _setting_rows(
            cls,
            table=table_name,
            instance=getattr(defaults, table_name),
            rule_index=rule_index,
            exclude=exclude,
        )
        notes = [_summary_line(cls)]
        if table_name == "formatting_options":
            notes.append(
                "`wrap_length` and `tab_size` are written at the top level, not in this table."
            )
        for extra_group in sorted(shared_by_table.get(table_name, ())):
            extra_cls = OPTION_TYPES[extra_group]
            notes.append(f"This table also sets {_lowercase_start(_summary_line(extra_cls))}")
            rows.extend(
                _setting_rows(
                    extra_cls,
                    table=table_name,
                    instance=getattr(defaults, extra_group),
                    rule_index=rule_index,
                )
            )
        parts.append(f"### `[{table_name}]`\n\n{' '.join(notes)}\n\n{_setting_table(rows)}\n")
    return parts


def _render_nested_record_sections() -> list[str]:
    """Render schemas and minimal TOML examples for every nested record dataclass."""
    records = nested_record_classes()
    missing_examples = sorted(set(records) - set(RECORD_EXAMPLES))
    if missing_examples:
        raise ValueError(f"Missing RECORD_EXAMPLES for: {', '.join(missing_examples)}")
    parts = [
        "## Nested record schemas\n\n",
        "Settings that hold tables of their own, such as `[workflow.comparison]` or "
        "`[[workflow.documents]]`, use the record schemas below.\n\n",
    ]
    for name, cls in records.items():
        hints = get_type_hints(cls)
        docs = parse_attribute_docs(cls)
        rows = [
            "| "
            + " | ".join(
                [
                    f"`{item.name}`",
                    _format_type(hints[item.name]),
                    _format_default(cls, item, None),
                    _format_bounds(cls, item.name),
                    docs[item.name],
                ]
            )
            + " |"
            for item in dataclasses.fields(cls)
            if not item.name.startswith("_")
        ]
        table = "\n".join(
            [
                "| Field | Type | Default | Constraints | Description |",
                "| --- | --- | --- | --- | --- |",
                *rows,
            ]
        )
        example = RECORD_EXAMPLES[name]
        parts.append(
            f"### {name}\n\n{_summary_line(cls)}\n\n{table}\n\n```toml\n{example}\n```\n\n"
        )
    return parts


def render_settings_reference() -> str:
    """Generate the complete settings reference body for ``docs/settings-reference.md``."""
    defaults = Settings()
    rule_index = _rules_by_setting()
    aliases = ", ".join(f"`{old}` (now `{new}`)" for old, new in sorted(RENAMED_SETTINGS.items()))
    summary = (
        f"The top-level settings come first, then the {len(OPTION_GROUP_TABLES)} configuration "
        f"tables in alphabetical order, then the {len(nested_record_classes())} record schemas "
        f"of nested tables. Former setting names that still work: {aliases}.\n\n"
    )
    parts = [
        summary,
        *_render_top_level_sections(defaults, rule_index),
        *_render_table_sections(defaults, rule_index),
        *_render_nested_record_sections(),
    ]
    return "".join(parts).rstrip("\n") + "\n"


def _preset_active_codes(defaults: Settings, settings: Settings) -> tuple[list[str], list[str]]:
    """Return ``(enabled_opt_in_codes, active_guard_codes)`` for a loaded preset."""
    top_level = settings.top_level_values()
    opt_in: list[str] = []
    guards: list[str] = []
    for rule in RULES:
        if rule.mandatory:
            if any(
                (
                    top_level[name]
                    if trigger.group is None
                    else getattr(getattr(settings, trigger.group), name)
                )
                != disabled
                for trigger in rule.triggers
                for name, disabled in trigger.fields
            ):
                guards.append(rule.code)
        elif (
            rule_activation(rule, defaults).kind == OPT_IN
            and rule_activation(rule, settings).kind == DEFAULT
        ):
            opt_in.append(rule.code)
    return sorted(opt_in), sorted(guards)


def _preset_placeholders(name: str) -> list[str]:
    """Extract commented placeholder setting names from a preset TOML file."""
    found = dict.fromkeys(_COMMENTED_KEY.findall(preset_text(name)))
    return list(found)


def _preset_behavior_notes(defaults: Settings, settings: Settings) -> list[str]:
    """Summarize non-check behavior overrides that a preset sets (advisory, tools, venue)."""
    notes: list[str] = []
    if settings.checks.advisory:
        codes = ", ".join(f"`{code}`" for code in settings.checks.advisory)
        notes.append(f"advisory: {codes}")
    if settings.missing_optional_tools != defaults.missing_optional_tools:
        notes.append(f'`missing_optional_tools = "{settings.missing_optional_tools}"`')
    if not settings.bbl_checks.venue_runs_index_tools:
        notes.append("`venue_runs_index_tools = false` (`TEX012` warns)")
    if not settings.bbl_checks.venue_runs_bibliography_tools:
        notes.append("`venue_runs_bibliography_tools = false` (`TEX009` warns)")
    return notes


def render_preset_table() -> str:
    """Generate the preset summary table for ``docs/configuration.md`` from shipped presets."""
    defaults = Settings()
    lines = [
        (
            "| Preset | Purpose | Active opt-in checks & transforms | "
            "Policy overrides & placeholders |"
        ),
        "| --- | --- | --- | --- |",
    ]
    for name in preset_names():
        settings = load_settings(None, {}, preset=name)
        opt_in, guards = _preset_active_codes(defaults, settings)
        active = [*(f"`{code}`" for code in opt_in), *(f"`{code}` (prepare)" for code in guards)]
        notes = _preset_behavior_notes(defaults, settings)
        placeholders = _preset_placeholders(name)
        if placeholders:
            shown = ", ".join(f"`{key}`" for key in placeholders)
            notes.append(f"placeholders: {shown}")
        lines.append(
            "| "
            + " | ".join(
                [
                    f"`{name}`",
                    PRESETS[name],
                    ", ".join(active) if active else "—",
                    "; ".join(notes) if notes else "—",
                ]
            )
            + " |"
        )
    return "\n".join(lines) + "\n"
