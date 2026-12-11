#!/usr/bin/env python3
"""Regenerate check, settings, preset, suggestion and optional-tool tables in ``docs/``.

Run ``python scripts/generate_check_docs.py`` after changing a rule, setting, preset or
optional tool; use ``--check`` to fail when any generated section is out of date (used by
tests and CI).
"""

from __future__ import annotations

import importlib.util
import re
import sys
from collections import Counter
from collections.abc import Callable
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = Path(__file__).resolve().parent
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from latexprep.checks.pdf.tools import PDF_TOOLS  # noqa: E402
from latexprep.cli.operational_titles import OPERATIONAL_TITLES  # noqa: E402
from latexprep.core.rules.rule_definition import Rule  # noqa: E402
from latexprep.core.rules.rules import OPERATIONAL_RULE_NAMES, RULES  # noqa: E402
from latexprep.core.setting_choices import OPTIONAL_TOOLS  # noqa: E402
from latexprep.core.settings import Settings  # noqa: E402
from latexprep.workflow.rule_catalogue import (  # noqa: E402
    ALWAYS,
    DEFAULT,
    OPT_IN,
    SUGGESTION,
    activation_options,
    guard_activation_options,
    rule_activation,
    rule_commands,
)


def _load_settings_doc_gen() -> Any:
    """Load the sibling ``_settings_doc_gen.py`` helper without mutating ``sys.path``."""
    path = SCRIPTS_DIR / "_settings_doc_gen.py"
    spec = importlib.util.spec_from_file_location("_settings_doc_gen", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_SETTINGS_GEN = _load_settings_doc_gen()

DOCUMENT = ROOT / "docs" / "checks.md"
SETTINGS_DOCUMENT = ROOT / "docs" / "settings-reference.md"
CONFIGURATION_DOCUMENT = ROOT / "docs" / "configuration.md"
REPORTS_DOCUMENT = ROOT / "docs" / "reports.md"
WORKFLOW_REFERENCE_DOCUMENT = ROOT / "docs" / "workflow-reference.md"

BEGIN = "% Begin generated catalogue: run scripts/generate_check_docs.py; do not edit by hand.\n"
END = "% End generated catalogue.\n"
BEGIN_FAMILIES = (
    "% Begin generated families: run scripts/generate_check_docs.py; do not edit by hand.\n"
)
END_FAMILIES = "% End generated families.\n"
BEGIN_OPERATIONAL = (
    "% Begin generated operational: run scripts/generate_check_docs.py; do not edit by hand.\n"
)
END_OPERATIONAL = "% End generated operational.\n"
BEGIN_SETTINGS = (
    "% Begin generated settings: run scripts/generate_check_docs.py; do not edit by hand.\n"
)
END_SETTINGS = "% End generated settings.\n"
BEGIN_PRESETS = (
    "% Begin generated presets: run scripts/generate_check_docs.py; do not edit by hand.\n"
)
END_PRESETS = "% End generated presets.\n"
BEGIN_SUGGESTIONS = (
    "% Begin generated suggestions: run scripts/generate_check_docs.py; do not edit by hand.\n"
)
END_SUGGESTIONS = "% End generated suggestions.\n"
BEGIN_OPTIONAL_TOOLS = (
    "% Begin generated optional-tools: run scripts/generate_check_docs.py; do not edit by hand.\n"
)
END_OPTIONAL_TOOLS = "% End generated optional-tools.\n"

# Characters that Markdown would read as syntax in a rule's plain title, description or
# fix: escapes, code spans, emphasis, links, raw HTML, entities, table cells, and the math
# and strikethrough of GitHub's renderer. A backslash makes each one print as itself.
_MARKDOWN_SYNTAX = re.compile(r"([\\`*_\[\]<>&|$~])")

FAMILY_ORDER: tuple[str, ...] = (
    "TEX",
    "MAN",
    "BIB",
    "BLD",
    "STY",
    "CHK",
    "PRV",
    "PKG",
    "PDF",
    "NET",
    "CMP",
    "FMT",
    "RPT",
)

FAMILY_DESCRIPTIONS: dict[str, str] = {
    "TEX": (
        "Source diagnostics, literal manuscript constraints, source transforms (`TEX2xx`) "
        "and source-graph gaps (`TEX3xx`)"
    ),
    "MAN": "Manuscript metadata, author records, declarations, float structure and word/count caps",
    "BIB": (
        "Bibliography integrity, citation coverage, metadata hygiene, Biber datamodel and "
        "transform guards (`BIB2xx`)"
    ),
    "BLD": (
        "TeX build log problems, engine and font discovery, overflow tolerance, loaded-package "
        "policies and backend checks"
    ),
    "STY": (
        "Style suggestions (obsolete LaTeX, references, typography, spelling, PDF tagging), "
        "opt-in offline prose linting (`STY402`) and readability analysis (`STY403`)"
    ),
    "CHK": "Optional `chktex` LaTeX lint warnings, reported as suggestions",
    "PRV": (
        "Identity terms, privacy hints, figure/included-PDF metadata, lossless image metadata "
        "stripping, dead regions, secrets and shell escape"
    ),
    "PKG": (
        "Flattening safety, filenames, deliverables, archive limits, arXiv manifests, "
        "figure optimization (`PKG203`) and packaging"
    ),
    "PDF": (
        "Page limits, page size, fonts, raster policies, text geometry, object/link policies, "
        "artwork, ink coverage, tagged structure and veraPDF conformance"
    ),
    "NET": (
        "Opt-in online DOI, metadata, citation grounding, notice, link health and LanguageTool "
        "prose checks"
    ),
    "CMP": "PDF preservation comparisons (`CMP001`–`CMP003`) and repeat-build stability (`CMP101`)",
    "FMT": "Read-only `tex-fmt` diff reporting (`FMT001`) and formatting safety guards",
    "RPT": "Scoped review decision validation (`RPT101`–`RPT102`) and diagnostic export notices",
}

OPTIONAL_TOOL_DESCRIPTIONS: dict[str, str] = {
    "biber": (
        "Biblatex `.bib` datamodel validation (`biber --tool --validate-datamodel`) "
        "and Biber builds"
    ),
    "chktex": "LaTeX style linting reported as suggestions; see [lint with chktex](chktex.md)",
    "diction": 'Opt-in wordiness and cliche checking (`prose_checks.linters = ["diction"]`)',
    "gs": "Ghostscript per-page CMYK total ink coverage and color-page inventory",
    "harper-cli": (
        'Opt-in offline prose grammar and typo linting (`prose_checks.linters = ["harper-cli"]`)'
    ),
    "hunspell": ('Opt-in dictionary-backed spell-checking (`prose_checks.linters = ["hunspell"]`)'),
    "inkscape": "Opt-in copy-only SVG-to-PDF conversion during `prepare`",
    "languagetool": (
        'Optional offline LanguageTool CLI (`prose_checks.linters = ["languagetool"]`; '
        "see also `NET010` for LanguageTool Plus / server HTTP API)"
    ),
    "magick": "ImageMagick raster figure optimization/downscaling during `prepare`",
    "mutool": (
        "MuPDF paint and drawing traces (stroke width, color space, contrast, clipping, "
        "rich black, invisible text)"
    ),
    "pdftohtml": (
        "Poppler text geometry (rendered text size, printable text bounds, text overlap, "
        "stranded headings)"
    ),
    "proselint": ('Opt-in editorial prose linting (`prose_checks.linters = ["proselint"]`)'),
    "qpdf": (
        "PDF object, annotation, action, bookmark, transparency, link, structure-tree, "
        "integrity and figure optimization checks"
    ),
    "style": (
        "Opt-in GNU `style` readability metrics and sentence alerts "
        "(`prose_checks.check_readability`)"
    ),
    "tex-fmt": (
        "Read-only LaTeX formatting checks (`fledge fmt`) and opt-in formatting during `prepare`"
    ),
    "texcount": (
        "Opt-in manuscript word-count bounds (`manuscript_min_words` / `manuscript_max_words`)"
    ),
    "typos": 'Opt-in prose typo linting (`prose_checks.linters = ["typos"]`)',
    "vale": (
        'Opt-in offline Vale style-pack and vocabulary linting (`prose_checks.linters = ["vale"]`)'
    ),
    "verapdf": "Opt-in ISO PDF/UA and PDF/A conformance validation (`pdf_checks.verapdf_profile`)",
}

_DOCTOR_PROBED_OPTIONAL_TOOLS: frozenset[str] = frozenset(
    {
        *PDF_TOOLS,
        "biber",
        "chktex",
        "inkscape",
        "magick",
        "tex-fmt",
        "texcount",
        "typos",
        "vale",
        "harper-cli",
        "hunspell",
        "proselint",
        "diction",
        "style",
        "languagetool",
    }
)


def _cell(text: str) -> str:
    """Return plain rule text as one table cell that renders exactly as written."""
    return _MARKDOWN_SYNTAX.sub(r"\\\1", " ".join(text.split()))


def _compact_code_list(codes: list[str]) -> str:
    """Compress consecutive numeric rule codes in the same family into ranges."""
    if not codes:
        return "—"
    ordered = sorted(set(codes))
    spans: list[str] = []
    start = prev = ordered[0]
    for code in ordered[1:]:
        same_family = code[:3] == prev[:3]
        consecutive = same_family and int(code[3:]) == int(prev[3:]) + 1
        if consecutive:
            prev = code
            continue
        spans.append(_format_span(start, prev))
        start = prev = code
    spans.append(_format_span(start, prev))
    return ", ".join(spans)


def _format_span(start: str, end: str) -> str:
    """Format a single code or a contiguous code span."""
    if start == end:
        return f"`{start}`"
    if int(end[3:]) == int(start[3:]) + 1:
        return f"`{start}`, `{end}`"
    return f"`{start}`–`{end}`"


def _scope_traits_cell(rule: Rule) -> str:
    """Build the ``Scope & traits`` cell for one rule row."""
    parts = [", ".join(f"`{cmd}`" for cmd in rule_commands(rule))]
    if rule.reviewable:
        parts.append("reviewable")
    if rule.optional_tools:
        label = "tool" if len(rule.optional_tools) == 1 else "tools"
        tools = ", ".join(f"`{tool}`" for tool in rule.optional_tools)
        parts.append(f"{label}: {tools}")
    if guards := guard_activation_options(rule, markdown=True):
        parts.append(f"when configured: {' or '.join(guards)}")
    if rule.reference_url:
        parts.append(f"[Ref]({rule.reference_url})")
    return "; ".join(parts)


def _code_cell(code: str) -> str:
    """Return a rule's code cell, which gives the code its own anchor on the page.

    The MyST inline attribute ``{#tex005}`` becomes ``id="tex005"`` on the code, the
    address that ``check_url`` in ``latexprep.core.documentation_links`` hands out.
    """
    return f"`{code}`{{#{code.lower()}}}"


def _table(rules: list[tuple[Rule, str]], *, with_setting: bool) -> str:
    columns = [
        "Code",
        "Check and scope",
        *(["Enabled by"] if with_setting else []),
        "Scope & traits",
        "Typical fix",
    ]
    lines = ["| " + " | ".join(columns) + " |", "|" + " --- |" * len(columns)]
    for rule, setting in rules:
        cells = [_code_cell(rule.code), f"**{_cell(rule.title)}.** {_cell(rule.description)}"]
        if with_setting:
            cells.append(setting)
        cells.append(_scope_traits_cell(rule))
        cells.append(_cell(rule.fix))
        lines.append("| " + " | ".join(cells) + " |")
    return "\n".join(lines) + "\n"


SECTIONS = (
    (
        DEFAULT,
        "On by default",
        "These {count} checks run without any configuration whenever the command reaches the "
        "evidence they need. Turn one off with `[checks] ignore`.",
    ),
    (
        OPT_IN,
        "Opt-in checks",
        "These {count} checks need the settings or command in the *Enabled by* column. "
        "Use a preset or `fledge.toml` to supply settings. Each alternative joined by *or* "
        "is sufficient to configure the check; settings joined by *and* go together, "
        "in one table where indicated. Unqualified settings go at the top level. "
        "The catalogue uses current names; see [renamed settings]"
        "(upgrade.md#upgrade-renamed-settings) for accepted aliases and the "
        "[settings reference](settings-reference.md) for every field and bound. "
        "Checks still need the relevant command and evidence: "
        "`[rendered_pdf_artwork]` applies to the manuscript PDF, while `[included_figure_artwork]` "
        "needs a source project with included PDF figures.",
    ),
    (
        SUGGESTION,
        "Suggestions",
        "These {count} checks give style advice. They run only when selected beside `ALL`, by "
        "code, family or prefix (for example `--select ALL --select STY`, or "
        '`select = ["ALL", "STY"]` in `[checks]`), or with `--suggest` (which enables every '
        "built-in suggestion except `CHK001`). They are reported in a section of their own and "
        "never change the outcome or the exit code; a `% fledge: ignore CODE` comment silences "
        "one occurrence.",
    ),
    (
        ALWAYS,
        "Always enforced",
        "These {count} guards protect reading, transforming, building and publishing the "
        "prepared copy, and report what Fledge could not read or follow. They apply whenever "
        "their stage runs, and ignoring their code does not switch them off.",
    ),
)


def generated_families() -> str:
    """Generate the family count and coverage table for ``docs/checks.md``."""
    defaults = Settings()
    counts: dict[str, Counter[str]] = {}
    for rule in RULES:
        family = rule.code.rstrip("0123456789")
        counts.setdefault(family, Counter())[rule_activation(rule, defaults).kind] += 1
    unknown = sorted(set(counts) - set(FAMILY_DESCRIPTIONS))
    if unknown:
        raise ValueError(f"Missing FAMILY_DESCRIPTIONS for: {', '.join(unknown)}")
    ordered = [*FAMILY_ORDER, *sorted(set(counts) - set(FAMILY_ORDER))]
    lines = [
        "| Family | Total | Default | Opt-in | Suggestions | Always | What it covers |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    for family in ordered:
        if family not in counts:
            continue
        bucket = counts[family]
        total = sum(bucket.values())
        lines.append(
            f"| `{family}` | {total} | {bucket[DEFAULT]} | {bucket[OPT_IN]} | "
            f"{bucket[SUGGESTION]} | {bucket[ALWAYS]} | {FAMILY_DESCRIPTIONS[family]} |"
        )
    return "\n".join(lines) + "\n"


def generated() -> str:
    """Generate the four rule catalogue tables for ``docs/checks.md``."""
    defaults = Settings()
    grouped: dict[str, list[tuple[Rule, str]]] = {kind: [] for kind, _, _ in SECTIONS}
    for rule in RULES:
        activation = rule_activation(rule, defaults)
        setting = " or ".join(activation_options(activation, markdown=True))
        if activation.note:
            setting = f"{setting}. {activation.note}"
        grouped[activation.kind].append((rule, setting))
    parts = []
    for kind, heading, intro in SECTIONS:
        rules = grouped[kind]
        parts.append(f"### {heading}\n\n{intro.format(count=len(rules))}\n\n")
        parts.append(_table(rules, with_setting=kind in {OPT_IN, SUGGESTION}))
        parts.append("\n")
    return "".join(parts).rstrip("\n") + "\n"


def generated_operational() -> str:
    """Generate the operational diagnostics table for ``docs/checks.md``."""
    missing = sorted(OPERATIONAL_RULE_NAMES - set(OPERATIONAL_TITLES))
    if missing:
        raise ValueError(f"Missing OPERATIONAL_TITLES for: {', '.join(missing)}")
    lines = [
        f"These {len(OPERATIONAL_RULE_NAMES)} operational diagnostics report runtime, sandbox, "
        "import, limit and build-stage events (`code` is `null` in JSON reports). They cannot be "
        "selected, ignored or waived.\n",
        "| Diagnostic rule | Description |",
        "| --- | --- |",
    ]
    lines.extend(
        f"| `{name}` | {_cell(OPERATIONAL_TITLES[name])} |"
        for name in sorted(OPERATIONAL_RULE_NAMES)
    )
    return "\n".join(lines) + "\n"


def _suggestion_needs(rules: list[Rule]) -> str:
    """Describe the command or tool requirement for one group of suggestions."""
    tools = sorted({tool for rule in rules for tool in rule.optional_tools})
    if tools:
        return ", ".join(f"`{tool}`" for tool in tools) + " installed"
    commands = {cmd for rule in rules for cmd in rule_commands(rule)}
    if "inspect" not in commands and "bib check" not in commands:
        return "A build (`check` or `prepare`)"
    if "bib check" in commands:
        return "Sources (`inspect`, `check`, `prepare`, or `bib check`)"
    return "Sources only"


def generated_suggestions() -> str:
    """Generate the suggestions overview table for ``docs/reports.md``."""
    all_by_prefix: dict[str, list[Rule]] = {}
    for rule in RULES:
        all_by_prefix.setdefault(rule.code[:4], []).append(rule)
    groups: dict[str, list[Rule]] = {}
    for rule in RULES:
        if rule.suggestion:
            groups.setdefault(rule.code[:4], []).append(rule)
    order = {"STY": 0, "BIB": 1, "BLD": 2, "CHK": 3}
    sorted_prefixes = sorted(groups, key=lambda key: (order.get(key[:3], 99), key))
    lines = [
        "| Selector / codes | `--suggest` | What they cover | Needs |",
        "| --- | --- | --- | --- |",
    ]
    for prefix in sorted_prefixes:
        items = sorted(groups[prefix], key=lambda rule: rule.code)
        pure_prefix = len(items) > 1 and all(r.suggestion for r in all_by_prefix[prefix])
        codes = _compact_code_list([item.code for item in items])
        selector = f"`{prefix}` ({codes})" if pure_prefix else codes
        in_suggest = "No (`--select ALL --select CHK001`)" if prefix == "CHK0" else "Yes"
        titles = "; ".join(_cell(item.title) for item in items)
        lines.append(f"| {selector} | {in_suggest} | {titles} | {_suggestion_needs(items)} |")
    return "\n".join(lines) + "\n"


def generated_optional_tools() -> str:
    """Generate the optional external tools table for ``docs/workflow-reference.md``."""
    tools = sorted(OPTIONAL_TOOLS | {"biber"})
    missing = sorted(set(tools) - set(OPTIONAL_TOOL_DESCRIPTIONS))
    if missing:
        raise ValueError(f"Missing OPTIONAL_TOOL_DESCRIPTIONS for: {', '.join(missing)}")
    rules_by_tool: dict[str, list[str]] = {tool: [] for tool in tools}
    for rule in RULES:
        for tool in rule.optional_tools:
            rules_by_tool.setdefault(tool, []).append(rule.code)
    lines = [
        "| Tool | Checks / transforms | Probed by `doctor` | Purpose |",
        "| --- | --- | --- | --- |",
    ]
    for tool in tools:
        probed = "Yes" if tool in _DOCTOR_PROBED_OPTIONAL_TOOLS else "No (checked on demand)"
        codes = _compact_code_list(rules_by_tool[tool])
        lines.append(f"| `{tool}` | {codes} | {probed} | {OPTIONAL_TOOL_DESCRIPTIONS[tool]} |")
    return "\n".join(lines) + "\n"


def _replace_block(document: str, begin: str, end: str, body: str) -> str:
    """Replace the text between ``begin`` and ``end`` markers with ``body``."""
    start = document.index(begin) + len(begin)
    finish = document.index(end, start)
    return document[:start] + "\n" + body + "\n" + document[finish:]


def render(document: str) -> str:
    """Render every generated block in ``docs/checks.md``."""
    rendered = _replace_block(document, BEGIN, END, generated())
    if BEGIN_FAMILIES in rendered:
        rendered = _replace_block(rendered, BEGIN_FAMILIES, END_FAMILIES, generated_families())
    if BEGIN_OPERATIONAL in rendered:
        rendered = _replace_block(
            rendered, BEGIN_OPERATIONAL, END_OPERATIONAL, generated_operational()
        )
    return rendered


def render_settings_document(document: str) -> str:
    """Render ``docs/settings-reference.md``."""
    return _replace_block(
        document, BEGIN_SETTINGS, END_SETTINGS, _SETTINGS_GEN.render_settings_reference()
    )


def render_configuration_document(document: str) -> str:
    """Render the generated preset summary in ``docs/configuration.md``."""
    return _replace_block(document, BEGIN_PRESETS, END_PRESETS, _SETTINGS_GEN.render_preset_table())


def render_reports_document(document: str) -> str:
    """Render the generated suggestions summary in ``docs/reports.md``."""
    return _replace_block(document, BEGIN_SUGGESTIONS, END_SUGGESTIONS, generated_suggestions())


def render_workflow_reference_document(document: str) -> str:
    """Render the generated optional-tools table in ``docs/workflow-reference.md``."""
    return _replace_block(
        document, BEGIN_OPTIONAL_TOOLS, END_OPTIONAL_TOOLS, generated_optional_tools()
    )


TARGETS: tuple[tuple[Path, Callable[[str], str]], ...] = (
    (DOCUMENT, render),
    (SETTINGS_DOCUMENT, render_settings_document),
    (CONFIGURATION_DOCUMENT, render_configuration_document),
    (REPORTS_DOCUMENT, render_reports_document),
    (WORKFLOW_REFERENCE_DOCUMENT, render_workflow_reference_document),
)


def main(arguments: list[str]) -> int:
    """Regenerate all target documents, or verify they are up to date with ``--check``."""
    check_only = "--check" in arguments
    stale: list[Path] = []
    for path, renderer in TARGETS:
        current = path.read_text(encoding="utf-8")
        expected = renderer(current)
        if current != expected:
            if check_only:
                stale.append(path)
            else:
                path.write_text(expected, encoding="utf-8")
    if stale:
        names = ", ".join(str(path.relative_to(ROOT)) for path in stale)
        print(
            f"Generated documentation is out of date ({names}); run scripts/generate_check_docs.py",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
