r"""Deterministic source-hygiene checks over the expanded document and selected source graph.

Implements package conflict detection (``TEX015``), distorted ``\includegraphics`` options
(``TEX016``), ``\label`` on unnumbered targets (``TEX017``), ``\footnote`` directly inside
tabular environments (``TEX018``), invisible/bidi Unicode characters (``TEX019``), and
user-configured ``extra_editing_commands`` (``TEX002``).
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from pathlib import Path

from ...core.file_safety import read_regular_file
from ...core.finding_text import location_label
from ...core.findings import EvidenceKind, Finding
from ...core.limits import MAX_FINDINGS_PER_RULE
from ...core.setting_choices import Engine
from ...tex.expanded_document import ExpandedDocument, Location, environment_regions
from ...tex.literal_text import (
    LABEL_COMMANDS,
    PACKAGE_COMMANDS,
    REFERENCE_COMMANDS,
    first_argument_names,
    key_value_items,
)
from ...tex.source_graph import SourceGraph
from ...tex.tex_commands import CITATION_COMMANDS, MANUSCRIPT_SUFFIXES
from ...tex.tex_lexer import MAX_SOURCE_BYTES, Command, split_argument_items
from ...tex.tex_protected_regions import source_regions
from ...tex.tex_spans import definition_spans, in_conditional, in_half_open_span

_MUTUAL_CONFLICTS: tuple[tuple[str, str, str], ...] = (
    ("natbib", "biblatex", "natbib and biblatex define conflicting citation systems"),
    ("cite", "natbib", "cite and natbib conflict; natbib handles sorting/compression itself"),
    ("cite", "biblatex", "cite is incompatible with biblatex"),
    ("subcaption", "subfigure", "subcaption conflicts with obsolete subfigure"),
    ("subcaption", "subfig", "subcaption conflicts with subfig"),
    ("subfigure", "subfig", "subfigure and subfig conflict"),
    ("algorithm2e", "algorithmicx", "algorithm2e conflicts with algorithmicx"),
    ("algorithm2e", "algpseudocode", "algorithm2e conflicts with algpseudocode"),
)
_UNICODE_ENGINES = frozenset({"xelatex", "lualatex"})
_LEGACY_ENCODING_PACKAGES = frozenset({"inputenc", "fontenc"})
_UNNUMBERED_MATH_ENVS = frozenset(
    {"equation*", "align*", "gather*", "multline*", "eqnarray*", "flalign*", "alignat*"}
)
_NUMBERED_MULTIROW_MATH_ENVS = frozenset(
    {"align", "gather", "multline", "eqnarray", "flalign", "alignat"}
)
_UNNUMBERED_SECTION_COMMANDS = frozenset(
    {"chapter", "section", "subsection", "subsubsection", "paragraph", "subparagraph"}
)
_TABULAR_ENVS = frozenset({"tabular", "tabular*", "tabularx", "tabulary", "array"})
_SAFE_FOOTNOTE_ENVS = frozenset({"minipage", "savenotes"})
_TABULAR_FOOTNOTE_PACKAGES = frozenset({"footnotehyper", "footnote"})
# Zero-width, soft-hyphen, mid-file BOM and bidi override/isolate code points.
_INVISIBLE_CHARS = re.compile(r"[\u200b-\u200f\u202a-\u202e\u2060\u2066-\u2069\u00ad\ufeff]")
_KEY_COMMANDS = LABEL_COMMANDS | REFERENCE_COMMANDS | CITATION_COMMANDS
_BIB_HEADER_NBSP = re.compile(r"@\w+\s*[{(][^,\n]*\u00a0|\b[A-Za-z0-9_-]+\u00a0+=")
_URL_COMMANDS = frozenset({"url", "href"})
_URL_LITERAL_CALL = re.compile(r"\\(url|nolinkurl)\s*\{(.*)\}\s*$", re.DOTALL)
_LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "0.0.0.0"})
_OVERLEAF_PROJECT = re.compile(r"overleaf\.com/project/", re.IGNORECASE)
_UNESCAPED_PERCENT_HASH = re.compile(r"(?<!\\)[%#]")


def _loc(location: Location) -> str:
    """Format a document location as ``path:line``."""
    return location_label(location.as_dict())


def _unconditional_package_loads(
    document: ExpandedDocument,
) -> list[tuple[str, str, int, Location]]:
    """Return ``(package, normalized_options, offset, location)`` for top-level preamble loads."""
    definitions = definition_spans(document.text, document.commands)
    loads: list[tuple[str, str, int, Location]] = []
    for command in document.commands:
        if command.start >= document.body_start:
            break
        if (
            command.name not in PACKAGE_COMMANDS
            or not command.arguments
            or command.depth
            or in_conditional(document.conditionals, command.start)
            or in_half_open_span(definitions, command.start)
            or first_argument_names(command) is None
        ):
            continue
        raw_opt = ",".join(group.value for group in command.options)
        norm_opt = ",".join(sorted(item.strip() for item in raw_opt.split(",") if item.strip()))
        location = document.location(command.start)
        loads.extend(
            (item.value, norm_opt, item.start, location)
            for item in split_argument_items(command.arguments[0])
        )
    return loads


def _option_clash_findings(
    by_name: dict[str, list[tuple[str, Location]]],
) -> list[Finding]:
    """Flag packages loaded again with options absent from their first load."""
    findings: list[Finding] = []
    for pkg, entries in by_name.items():
        if len(entries) < 2:
            continue
        first_opts = {item for item in entries[0][0].split(",") if item}
        clashing = [
            (opt, loc) for opt, loc in entries[1:] if {i for i in opt.split(",") if i} - first_opts
        ]
        if not clashing:
            continue
        location = clashing[0][1]
        shown = [opt for opt, _ in entries if opt]
        findings.append(
            Finding(
                "source.package_conflicts",
                f"Package {pkg} is loaded again with options not present on first load "
                f"({'; '.join(dict.fromkeys(shown))}), risking a LaTeX option clash.",
                severity="warning",
                status="failed",
                path=location.path,
                line=location.line,
                evidence_kind=EvidenceKind.DERIVED,
                suggestion=f"Merge options into a single \\usepackage[...]{{{pkg}}} declaration.",
                details={"kind": "option_clash", "package": pkg, "options": shown},
            )
        )
    return findings


def package_conflict_findings(document: ExpandedDocument, engine: Engine | None) -> list[Finding]:
    """Check for conflicting packages, Unicode-engine encoding packages and option clashes."""
    loads = _unconditional_package_loads(document)
    if not loads:
        return []
    by_name: dict[str, list[tuple[str, Location]]] = {}
    for pkg, opt, _, location in loads:
        by_name.setdefault(pkg, []).append((opt, location))
    findings: list[Finding] = []
    for first, second, reason in _MUTUAL_CONFLICTS:
        if first in by_name and second in by_name:
            loc1, loc2 = by_name[first][0][1], by_name[second][0][1]
            findings.append(
                Finding(
                    "source.package_conflicts",
                    f"Conflicting packages {first} ({_loc(loc1)}) and {second} ({_loc(loc2)}): "
                    f"{reason}.",
                    severity="warning",
                    status="failed",
                    path=loc2.path,
                    line=loc2.line,
                    evidence_kind=EvidenceKind.DERIVED,
                    suggestion=f"Keep only one of {first} and {second}.",
                    details={"kind": "mutual_conflict", "packages": [first, second]},
                )
            )
    if engine in _UNICODE_ENGINES:
        for pkg in sorted(_LEGACY_ENCODING_PACKAGES & set(by_name)):
            location = by_name[pkg][0][1]
            findings.append(
                Finding(
                    "source.package_conflicts",
                    f"{pkg} is loaded at {_loc(location)} under {engine}; Unicode engines use "
                    "fontspec instead of legacy 8-bit input/font encodings.",
                    severity="warning",
                    status="failed",
                    path=location.path,
                    line=location.line,
                    evidence_kind=EvidenceKind.DERIVED,
                    suggestion=f"Remove \\usepackage{{{pkg}}} when building with {engine}.",
                    details={"kind": "unicode_engine_legacy_encoding", "package": pkg},
                )
            )
    findings.extend(_option_clash_findings(by_name))
    return findings


def distorted_includegraphics_findings(document: ExpandedDocument) -> list[Finding]:
    r"""Flag ``\includegraphics`` setting width and height without ``keepaspectratio``."""
    definitions = definition_spans(document.text, document.commands)
    findings: list[Finding] = []
    for command in document.commands:
        if (
            command.name != "includegraphics"
            or not command.options
            or in_half_open_span(definitions, command.start)
        ):
            continue
        raw_options = command.options[0].value
        parsed = key_value_items(raw_options)
        if parsed is None:
            continue
        keys = {key.lower(): (None if value is None else value.lower()) for key, value in parsed}
        if "width" not in keys or "height" not in keys:
            continue
        keep = keys.get("keepaspectratio", "false")
        if "keepaspectratio" not in keys or keep == "false":
            location = document.location(command.start)
            target = command.arguments[0].value.strip() if command.arguments else ""
            findings.append(
                Finding(
                    "source.distorted_includegraphics",
                    "\\includegraphics sets both width and height without keepaspectratio"
                    + (f" for {target!r}" if target else "")
                    + "; this stretches the figure if the ratios differ.",
                    severity="warning",
                    status="failed",
                    path=location.path,
                    line=location.line,
                    evidence_kind=EvidenceKind.DERIVED,
                    suggestion=(
                        "Specify only width or height, or add keepaspectratio to "
                        "\\includegraphics options."
                    ),
                    details={"target": target, "options": raw_options},
                )
            )
    return findings


def _is_unnumbered_section_star(text: str, command: Command) -> bool:
    r"""Return whether ``command`` is a starred sectioning command such as ``\section*``."""
    if command.name not in _UNNUMBERED_SECTION_COMMANDS:
        return False
    after_name = command.start + 1 + len(command.name)
    return text[after_name : after_name + 1] == "*"


def _row_has_nonumber(segment: str) -> bool:
    r"""Return whether a single math row contains ``\nonumber`` or ``\notag``."""
    return bool(re.search(r"\\(?:nonumber|notag)(?![A-Za-z@])", segment))


def _row_has_tag(segment: str) -> bool:
    r"""Return whether a math row contains ``\tag`` or ``\tag*``."""
    return bool(re.search(r"\\tag\*?(?![A-Za-z@])", segment))


def _unnumbered_label_reason(
    document: ExpandedDocument,
    offset: int,
    starred_spans: Sequence[tuple[int, int]],
    numbered_math: Sequence[object],
    pending_unnumbered: str | None,
) -> str | None:
    """Return why a label at ``offset`` binds to an unnumbered target, or ``None``."""
    for start, end in starred_spans:
        if start <= offset < end:
            body = document.text[start:end]
            rel = offset - start
            row_start = body.rfind("\\\\", 0, rel)
            row_end = body.find("\\\\", rel)
            row = body[
                0 if row_start == -1 else row_start + 2 : len(body) if row_end == -1 else row_end
            ]
            return None if _row_has_tag(row) else "inside an unnumbered starred math environment"
    for region in numbered_math:
        start, end = getattr(region, "start", -1), getattr(region, "end", -1)
        if start <= offset < end:
            body = document.text[start:end]
            rel = offset - start
            row_start = body.rfind("\\\\", 0, rel)
            row_end = body.find("\\\\", rel)
            row = body[
                0 if row_start == -1 else row_start + 2 : len(body) if row_end == -1 else row_end
            ]
            return (
                "on a math row marked with \\nonumber/\\notag" if _row_has_nonumber(row) else None
            )
    return f"after unnumbered {pending_unnumbered}" if pending_unnumbered is not None else None


def unnumbered_label_findings(document: ExpandedDocument) -> list[Finding]:
    r"""Flag ``\label`` inside starred math, ``\nonumber`` rows, or after starred headings."""
    definitions = definition_spans(document.text, document.commands)
    starred_math, _ = environment_regions(document, _UNNUMBERED_MATH_ENVS)
    numbered_math, _ = environment_regions(document, _NUMBERED_MULTIROW_MATH_ENVS)
    starred_spans = [(region.start, region.end) for region in starred_math]
    findings: list[Finding] = []
    pending_unnumbered: str | None = None
    for command in document.commands:
        if command.start < document.body_start or in_half_open_span(definitions, command.start):
            continue
        if _is_unnumbered_section_star(document.text, command):
            pending_unnumbered = f"\\{command.name}*"
            continue
        if command.name in _UNNUMBERED_SECTION_COMMANDS or command.name in {
            "caption",
            "begin",
            "end",
            "item",
        }:
            pending_unnumbered = None
        if command.name not in LABEL_COMMANDS or not command.arguments:
            continue
        reason = _unnumbered_label_reason(
            document, command.start, starred_spans, numbered_math, pending_unnumbered
        )
        if reason is not None:
            label_name = command.arguments[0].value.strip()
            location = document.location(command.start)
            findings.append(
                Finding(
                    "source.unnumbered_label",
                    f"\\label{{{label_name}}} appears {reason} and will bind to the previous "
                    "numbered counter instead.",
                    severity="warning",
                    status="failed",
                    path=location.path,
                    line=location.line,
                    evidence_kind=EvidenceKind.DERIVED,
                    suggestion=(
                        "Remove the label, use a numbered heading/equation, or place the label "
                        "after a numbered target."
                    ),
                    details={"label": label_name, "reason": reason},
                )
            )
    return findings


def footnote_in_tabular_findings(document: ExpandedDocument) -> list[Finding]:
    r"""Flag ``\footnote`` directly inside tabular environments without safe wrappers/packages."""
    loaded_pkgs = {pkg for pkg, _, _, _ in _unconditional_package_loads(document)}
    if loaded_pkgs & _TABULAR_FOOTNOTE_PACKAGES:
        return []
    definitions = definition_spans(document.text, document.commands)
    tabulars, _ = environment_regions(document, _TABULAR_ENVS)
    if not tabulars:
        return []
    safe_wrappers, _ = environment_regions(document, _SAFE_FOOTNOTE_ENVS)
    tab_spans = [(region.start, region.end) for region in tabulars]
    safe_spans = [(region.start, region.end) for region in safe_wrappers]
    findings: list[Finding] = []
    for command in document.commands:
        if (
            command.name != "footnote"
            or command.start < document.body_start
            or in_half_open_span(definitions, command.start)
        ):
            continue
        # Only flag if the innermost enclosing tabular/safe wrapper is a tabular.
        enclosing_tab = [s for s in tab_spans if s[0] <= command.start < s[1]]
        if not enclosing_tab:
            continue
        innermost_tab = max(enclosing_tab, key=lambda span: span[0])
        # Exempt safe wrappers (minipage/savenotes) either inside the tabular around the
        # footnote OR enclosing the tabular itself.
        enclosing_safe = [
            s
            for s in safe_spans
            if (innermost_tab[0] <= s[0] <= command.start < s[1] <= innermost_tab[1])
            or (s[0] <= innermost_tab[0] and innermost_tab[1] <= s[1])
        ]
        if enclosing_safe:
            continue
        location = document.location(command.start)
        findings.append(
            Finding(
                "source.footnote_in_tabular",
                "\\footnote inside a tabular environment silently drops its footnote text in "
                "standard LaTeX.",
                severity="warning",
                status="failed",
                path=location.path,
                line=location.line,
                evidence_kind=EvidenceKind.DERIVED,
                suggestion=(
                    "Use \\footnotemark / \\footnotetext, wrap the table in a minipage or "
                    "savenotes environment, or load tablefootnote/footnotehyper."
                ),
            )
        )
    return findings


def _invisible_char_findings(name: str, text: str) -> list[Finding]:
    """Scan ``text`` incrementally for invisible/bidi Unicode characters."""
    findings: list[Finding] = []
    seen_lines: set[tuple[int, str]] = set()
    line = 1
    prev_offset = 0
    for match in _INVISIBLE_CHARS.finditer(text):
        pos = match.start()
        line += text.count("\n", prev_offset, pos)
        prev_offset = pos
        if match.group() == "\ufeff" and pos == 0:
            continue
        codepoint = f"U+{ord(match.group()):04X}"
        if (line, codepoint) in seen_lines:
            continue
        seen_lines.add((line, codepoint))
        if len(findings) >= MAX_FINDINGS_PER_RULE:
            break
        findings.append(
            Finding(
                "source.invisible_unicode",
                f"Invisible or bidi-control Unicode character {codepoint} in {name}:{line}.",
                severity="warning",
                status="failed",
                path=name,
                line=line,
                evidence_kind=EvidenceKind.DERIVED,
                suggestion=(
                    "Remove the invisible Unicode character (often introduced by copy-paste)."
                ),
                details={"codepoint": codepoint},
            )
        )
    return findings


def _scan_text_for_invisible(
    name: str, text: str, *, is_bib: bool, key_spans: Sequence[tuple[int, int]] = ()
) -> list[Finding]:
    """Scan one source or ``.bib`` text for invisible/bidi chars and NBSP in keys/syntax."""
    findings = _invisible_char_findings(name, text)
    seen_lines: set[tuple[int, str]] = set()
    if is_bib:
        for match in _BIB_HEADER_NBSP.finditer(text):
            line = text.count("\n", 0, match.start()) + 1
            if (line, "U+00A0") not in seen_lines:
                seen_lines.add((line, "U+00A0"))
                findings.append(
                    Finding(
                        "source.invisible_unicode",
                        f"Non-breaking space (U+00A0) in bibliography key or field header at "
                        f"{name}:{line}.",
                        severity="warning",
                        status="failed",
                        path=name,
                        line=line,
                        evidence_kind=EvidenceKind.DERIVED,
                        suggestion="Replace non-breaking spaces with ordinary ASCII spaces.",
                        details={"codepoint": "U+00A0"},
                    )
                )
    else:
        for start, end in key_spans:
            if "\u00a0" in text[start:end]:
                line = text.count("\n", 0, start) + 1
                if (line, "U+00A0") not in seen_lines:
                    seen_lines.add((line, "U+00A0"))
                    findings.append(
                        Finding(
                            "source.invisible_unicode",
                            f"Non-breaking space (U+00A0) inside a TeX label/reference/citation "
                            f"key at {name}:{line}.",
                            severity="warning",
                            status="failed",
                            path=name,
                            line=line,
                            evidence_kind=EvidenceKind.DERIVED,
                            suggestion="Replace the non-breaking space with ASCII or remove it.",
                            details={"codepoint": "U+00A0"},
                        )
                    )
    return findings


def invisible_unicode_findings(
    root: Path, graph: SourceGraph, selected: Iterable[str]
) -> list[Finding]:
    """Scan selected ``.tex`` and ``.bib`` files for invisible/zero-width/bidi Unicode chars."""
    findings: list[Finding] = []
    selected_set = set(selected)
    for name, source in sorted(graph.sources.items()):
        if name not in selected_set or Path(name).suffix.lower() not in MANUSCRIPT_SUFFIXES:
            continue
        key_spans = [
            (arg.start, arg.end)
            for cmd in source.commands
            if cmd.name in _KEY_COMMANDS
            for arg in cmd.arguments
        ]
        findings.extend(
            _scan_text_for_invisible(name, source.text, is_bib=False, key_spans=key_spans)
        )
    for name in sorted(selected_set | graph.dependencies):
        if Path(name).suffix.lower() != ".bib":
            continue
        path = graph.files.get(name)
        if path is None:
            continue
        try:
            raw = read_regular_file(path, MAX_SOURCE_BYTES, root=root)
            text = raw.decode("utf-8", errors="replace")
        except OSError:
            continue
        findings.extend(_scan_text_for_invisible(name, text, is_bib=True))
    return findings


def _url_targets_in_source(
    text: str, commands: Sequence[Command]
) -> list[tuple[str, str, int, bool]]:
    r"""Extract ``(command_name, url_text, offset, is_nested)`` from one raw TeX source."""
    definitions = definition_spans(text, commands)
    outer_arg_spans = [
        (arg.start, arg.end)
        for cmd in commands
        if cmd.name not in _URL_COMMANDS
        for arg in cmd.arguments
    ]
    targets: list[tuple[str, str, int, bool]] = []
    for command in commands:
        if (
            command.name != "href"
            or not command.arguments
            or in_half_open_span(definitions, command.start)
        ):
            continue
        nested = command.depth > 0 or any(s <= command.start < e for s, e in outer_arg_spans)
        targets.append(("href", command.arguments[0].value.strip(), command.start, nested))
    for region in source_regions(text).regions:
        if region.kind != "literal" or in_half_open_span(definitions, region.start):
            continue
        match = _URL_LITERAL_CALL.match(text[region.start : region.end])
        if not match:
            continue
        nested = any(s <= region.start < e for s, e in outer_arg_spans)
        targets.append((match.group(1), match.group(2).strip(), region.start, nested))
    targets.sort(key=lambda item: item[2])
    return targets


def _url_issue_reason(raw: str, *, nested: bool) -> str | None:
    """Return the hygiene failure reason for one literal URL target, or ``None`` if clean."""
    lowered = raw.lower()
    if lowered.startswith("file://"):
        return "uses a local file:// URI"
    if lowered.startswith("www."):
        return "omits the https:// scheme (starts with www.)"
    if _OVERLEAF_PROJECT.search(raw):
        return "points to a private Overleaf project URL"
    if any(f"://{host}" in lowered for host in _LOCAL_HOSTS):
        return "points to a localhost/loopback address"
    if nested and _UNESCAPED_PERCENT_HASH.search(raw):
        return "contains unescaped % or # inside a nested argument"
    return None


def url_hygiene_findings(graph: SourceGraph, selected: set[str]) -> list[Finding]:
    r"""Check ``\url`` and ``\href`` targets offline for draft or local URLs (``TEX020``)."""
    findings: list[Finding] = []
    for name, source in sorted(graph.sources.items()):
        if name not in selected or Path(name).suffix.lower() not in MANUSCRIPT_SUFFIXES:
            continue
        for cmd_name, raw, start, nested in _url_targets_in_source(source.text, source.commands):
            if not raw:
                continue
            reason = _url_issue_reason(raw, nested=nested)
            if reason is None:
                continue
            line = source.line_at(start)
            findings.append(
                Finding(
                    "source.url_hygiene",
                    f"\\{cmd_name} at {name}:{line} {reason}.",
                    severity="warning",
                    status="failed",
                    path=name,
                    line=line,
                    evidence_kind=EvidenceKind.DERIVED,
                    suggestion=(
                        "Use a public https:// URL, escape %/# inside moving arguments, "
                        "or remove local/editor links before submission."
                    ),
                    details={"command": cmd_name, "reason": reason},
                )
            )
    return findings


def extra_editing_command_findings(
    graph: SourceGraph, selected: set[str], extra_commands: Sequence[str]
) -> list[Finding]:
    """Report user-configured ``extra_editing_commands`` under ``TEX002``."""
    if not extra_commands:
        return []
    extra = frozenset(extra_commands)
    findings: list[Finding] = []
    for name, source in sorted(graph.sources.items()):
        if name not in selected or Path(name).suffix.lower() not in MANUSCRIPT_SUFFIXES:
            continue
        findings.extend(
            Finding(
                "source.edit_command",
                f"\\{command.name} matches configured extra_editing_commands.",
                path=name,
                line=command.line,
                evidence_kind=EvidenceKind.HEURISTIC,
            )
            for command in source.commands
            if command.name in extra
        )
    return findings
