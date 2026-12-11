r"""Camera-ready manuscript policies: boilerplate, revision colors and required commands.

All checks are opt-in under ``[manuscript_checks]``, publisher-neutral, and run on the
expanded literal document without executing TeX.
"""

from __future__ import annotations

import re
from bisect import bisect_left
from collections.abc import Iterator

from ...core.finding_weight import Weight
from ...core.findings import EvidenceKind, Finding
from ...core.options.manuscript_check_options import ManuscriptCheckOptions
from ...tex.dead_regions import dead_spans_for_expanded
from ...tex.expanded_document import ExpandedDocument
from ...tex.tex_lexer import read_group, skip_trivia
from ...tex.tex_spans import in_conditional, in_half_open_span
from .policy_kernel import CheckOutcome, Policy, Reading, policy_finding

# Unfilled template placeholders and anonymization residue common across camera-ready submissions.
_BOILERPLATE_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("template author placeholder", re.compile(r"\b(?:Author Name|First Author|Second Author)\b")),
    ("template institution placeholder", re.compile(r"\b(?:University of XYZ|Institution Name)\b")),
    ("placeholder identifier", re.compile(r"\bXXXX-XXXX\b")),
    ("ACM template placeholder", re.compile(r"\bWoodstock\s*['\u2019]18\b")),
    ("anonymization placeholder", re.compile(r"\bAnonymous Author\(?s?\)?\b", re.IGNORECASE)),
    ("anonymous repository link", re.compile(r"anonymous\.4open\.science", re.IGNORECASE)),
    ("placeholder email", re.compile(r"\b(?:your@email\.com|first\.author@|author@example\.)")),
    ("Lorem ipsum placeholder", re.compile(r"\bLorem ipsum\b", re.IGNORECASE)),
)
_NEUTRAL_COLORS = frozenset({"black", "white", "gray", "grey", "darkgray", "lightgray"})
_ADVISORY_WEIGHT = Weight("warning", "warning", EvidenceKind.HEURISTIC)
_BOILERPLATE_POLICY = Policy(
    "manuscript.template_boilerplate",
    "Checked active manuscript text for template boilerplate and anonymization residue.",
    weight=_ADVISORY_WEIGHT,
)
_REVISION_COLOR_POLICY = Policy(
    "manuscript.revision_colors",
    "Checked document body for revision-colored prose (\\textcolor / \\color).",
    weight=_ADVISORY_WEIGHT,
)
_REQUIRED_COMMANDS_POLICY = Policy(
    "manuscript.required_commands",
    "Checked active source for user-configured required TeX commands.",
)
_FLOAT_LIMITS_POLICY = Policy(
    "manuscript.float_limits",
    "Checked figure, table, and combined float counts against configured limits.",
)
_FIGURE_ENVS = frozenset({"figure", "figure*"})
_TABLE_ENVS = frozenset({"table", "table*"})
_URL_CMD_PREFIX = re.compile(r"\\(?:url|nolinkurl)(?![A-Za-z@])\*?")


def _extract_literal_url(text: str, start: int, end: int) -> str | None:
    r"""Extract the inner URL text of a masked ``\url`` or ``\nolinkurl`` literal region."""
    match = _URL_CMD_PREFIX.match(text, start, end)
    if match is None:
        return None
    cursor = skip_trivia(text, match.end())
    if cursor < end and text[cursor] == "[":
        option = read_group(text, cursor, "[", "]")
        if option is not None and option.end < end:
            cursor = skip_trivia(text, option.end + 1)
    if cursor >= end:
        return None
    if text[cursor] == "{":
        argument = read_group(text, cursor)
        if argument is not None and argument.end < end:
            return argument.value
        return text[cursor + 1 : end]
    delimiter = text[cursor]
    close = text.find(delimiter, cursor + 1, end)
    return text[cursor + 1 : close] if close >= 0 else text[cursor + 1 : end]


def _literal_urls(document: ExpandedDocument) -> Iterator[tuple[int, str]]:
    r"""Recover masked URL arguments at their expanded offsets. \href stays visible in prose."""
    for segment in document.segments:
        source = document.graph.sources.get(segment.path)
        if source is None:
            continue
        regions = source.regions
        start = segment.source_start
        end = start + segment.end - segment.start
        first = bisect_left(regions, start, key=lambda region: region.start)
        for index in range(first, len(regions)):
            region = regions[index]
            if region.start >= end:
                break
            if region.kind == "literal":
                url = _extract_literal_url(source.text, region.start, min(region.end, end))
                if url:
                    yield segment.start + region.start - start, url


def _url_boilerplate_hits(
    reading: Reading,
    dead: list[tuple[int, int]],
    seen: set[tuple[str | None, int | None, str]],
) -> list[dict[str, object]]:
    """Scan URL literals outside definitions and inactive branches."""
    document = reading.document
    hits: list[dict[str, object]] = []
    for offset, url in _literal_urls(document):
        if in_half_open_span(reading.definitions, offset) or in_half_open_span(dead, offset):
            continue
        loc = document.location(offset)
        for label, pattern in _BOILERPLATE_PATTERNS:
            found = pattern.search(url)
            key = (loc.path, loc.line, label)
            if found and key not in seen:
                seen.add(key)
                hits.append({**loc.as_dict(), "kind": label, "match": found.group(0)[:60]})
    return hits


def _boilerplate_finding(reading: Reading) -> Finding:
    """Detect template placeholder strings and anonymization residue (``MAN020``)."""
    document = reading.document
    dead = dead_spans_for_expanded(document.text, document.commands)
    violations: list[dict[str, object]] = []
    seen: set[tuple[str | None, int | None, str]] = set()
    for label, pattern in _BOILERPLATE_PATTERNS:
        for match in pattern.finditer(document.text):
            if in_half_open_span(reading.definitions, match.start()) or in_half_open_span(
                dead, match.start()
            ):
                continue
            loc = document.location(match.start())
            key = (loc.path, loc.line, label)
            if key not in seen:
                seen.add(key)
                violations.append({**loc.as_dict(), "kind": label, "match": match.group(0)[:60]})
    violations.extend(_url_boilerplate_hits(reading, dead, seen))
    return policy_finding(
        _BOILERPLATE_POLICY,
        CheckOutcome(violations, []),
        failure=f"Found {len(violations)} template placeholder or anonymization residue match(es)",
    )


def _revision_colors_finding(reading: Reading) -> Finding:
    r"""Detect non-neutral ``\textcolor`` / ``\color`` calls in the document body (``MAN021``)."""
    document = reading.document
    dead = dead_spans_for_expanded(document.text, document.commands)
    violations: list[dict[str, object]] = []
    for command in document.commands:
        if (
            command.start < document.body_start
            or command.name not in {"textcolor", "color"}
            or not command.arguments
            or in_half_open_span(reading.definitions, command.start)
            or in_half_open_span(dead, command.start)
        ):
            continue
        color_name = command.arguments[0].value.strip().lower()
        if not color_name or color_name in _NEUTRAL_COLORS:
            continue
        loc = document.location(command.start)
        violations.append({**loc.as_dict(), "command": f"\\{command.name}", "color": color_name})
    return policy_finding(
        _REVISION_COLOR_POLICY,
        CheckOutcome(violations, []),
        failure=f"Found {len(violations)} colored-prose revision candidate(s)",
    )


def _required_commands_finding(reading: Reading, required: tuple[str, ...]) -> Finding:
    """Check that every command in ``required`` appears in active source (``MAN022``)."""
    document = reading.document
    dead = dead_spans_for_expanded(document.text, document.commands)
    unconditional_present: set[str] = set()
    conditional_present: set[str] = set()
    for command in document.commands:
        if in_half_open_span(reading.definitions, command.start) or in_half_open_span(
            dead, command.start
        ):
            continue
        if in_conditional(document.conditionals, command.start):
            conditional_present.add(command.name)
        else:
            unconditional_present.add(command.name)
    present = unconditional_present | conditional_present
    missing = [name for name in required if name not in present]
    conditional_only = [
        name
        for name in required
        if name not in unconditional_present and name in conditional_present
    ]
    violations = [{"command": "\\" + name, "reason": "not declared"} for name in missing]
    uncertainties = list(document.graph_uncertainty) if missing else []
    if conditional_only:
        cond_names = ", ".join("\\" + name for name in conditional_only)
        uncertainties.append(
            f"Required command(s) only appear inside conditional branches: {cond_names}"
        )
    missing_names = ", ".join("\\" + name for name in missing)
    return policy_finding(
        _REQUIRED_COMMANDS_POLICY,
        CheckOutcome(violations, uncertainties),
        failure=f"Missing {len(missing)} required command(s): {missing_names}",
        details={"required": list(required), "missing": missing},
    )


def _float_limits_finding(reading: Reading, options: ManuscriptCheckOptions) -> Finding:
    """Enforce ``max_figures``, ``max_tables``, and ``max_floats`` (``MAN024``)."""
    document = reading.document
    dead = dead_spans_for_expanded(document.text, document.commands)
    figures = tables = 0
    conditional_floats = 0
    for command in document.commands:
        if (
            command.start < document.body_start
            or command.name != "begin"
            or not command.arguments
            or in_half_open_span(reading.definitions, command.start)
            or in_half_open_span(dead, command.start)
        ):
            continue
        env = command.arguments[0].value.strip()
        if env not in _FIGURE_ENVS and env not in _TABLE_ENVS:
            continue
        if in_conditional(document.conditionals, command.start):
            conditional_floats += 1
            continue
        if env in _FIGURE_ENVS:
            figures += 1
        else:
            tables += 1
    floats = figures + tables
    violations: list[dict[str, object]] = []
    if options.max_figures is not None and figures > options.max_figures:
        violations.append({"kind": "figures", "count": figures, "limit": options.max_figures})
    if options.max_tables is not None and tables > options.max_tables:
        violations.append({"kind": "tables", "count": tables, "limit": options.max_tables})
    if options.max_floats is not None and floats > options.max_floats:
        violations.append({"kind": "floats", "count": floats, "limit": options.max_floats})
    uncertainties = list(document.graph_uncertainty)
    if conditional_floats:
        uncertainties.append(
            f"{conditional_floats} float environment(s) appear inside unresolved conditionals"
        )
    parts = [f"{v['kind']} {v['count']} > {v['limit']}" for v in violations]
    return policy_finding(
        _FLOAT_LIMITS_POLICY,
        CheckOutcome(violations, uncertainties),
        failure=f"Float count limit exceeded: {', '.join(parts)}",
        details={
            "figures": figures,
            "tables": tables,
            "floats": floats,
            "conditional_floats": conditional_floats,
            "max_figures": options.max_figures,
            "max_tables": options.max_tables,
            "max_floats": options.max_floats,
        },
    )


def camera_ready_checks(reading: Reading, options: ManuscriptCheckOptions) -> list[Finding]:
    """Run opt-in camera-ready manuscript checks (``MAN020``-``MAN022``, ``MAN024``)."""
    findings: list[Finding] = []
    if options.check_template_boilerplate:
        findings.append(_boilerplate_finding(reading))
    if options.check_revision_colors:
        findings.append(_revision_colors_finding(reading))
    if options.required_commands:
        findings.append(_required_commands_finding(reading, options.required_commands))
    if (
        options.max_figures is not None
        or options.max_tables is not None
        or options.max_floats is not None
    ):
        findings.append(_float_limits_finding(reading, options))
    return findings
