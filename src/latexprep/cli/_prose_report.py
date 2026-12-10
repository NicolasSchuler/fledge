"""Compact, readable prose and readability presentation for terminal, HTML and CI reports.

Partitions non-blocking editorial prose warnings (``STY402``, ``STY403``, ``NET010``)
away from structural/blocking findings at display time (after ``review_policy`` has
already matched per-file/per-line decisions), collapses repeated unknown words into a
copyable ``accept_words = [...]`` digest, and renders explicitly requested readability
summaries on a concise 80-column line.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass

from rich.console import Console
from rich.padding import Padding
from rich.text import Text

from ..core.findings import Finding
from ..core.report import RedactedReport
from ..core.rules.rules import BY_NAME
from ..core.text_safety import sanitize_terminal_text
from ._text import check_code_html, escape_html
from .finding_view import FindingView

PROSE_REPORT_RULES = frozenset(
    {"style.prose_typos", "style.prose_readability", "online.languagetool"}
)
MAX_PROSE_CI_ANNOTATIONS = 20
_MAX_ACCEPT_SNIPPET_WORDS = 12
_SPELLING_LINTER_RULES = frozenset({"hunspell.spelling", "Vale.Spelling", "SpellCheck"})


@dataclass(frozen=True, slots=True)
class UnknownWordGroup:
    """Display-time digest of repeated identical unknown-word hits (case-exact)."""

    word: str
    count: int
    total_locations: int
    locations: tuple[str, ...]
    tools: tuple[str, ...]
    suggestions: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class ProseDisplayBundle:
    """Display-time layout of non-blocking prose findings, unknown words and truncation."""

    inline_items: tuple[FindingView, ...]
    unknown_groups: tuple[UnknownWordGroup, ...]
    accept_candidates: tuple[str, ...]
    truncation_notes: tuple[FindingView, ...]


def _one_line(value: str) -> str:
    """Sanitize ``value`` onto a single terminal-safe line."""
    return (
        sanitize_terminal_text(value).replace("\r", "\\r").replace("\n", "\\n").replace("\t", "\\t")
    )


def is_readability_summary(finding: Finding) -> bool:
    """Return whether ``finding`` is an explicitly requested GNU ``style`` summary."""
    return (
        finding.rule == "style.prose_readability"
        and finding.status == "passed"
        and finding.details.get("readability_summary") is True
    )


def is_compact_prose_view(view: FindingView) -> bool:
    """Return whether ``view`` belongs in the compact non-blocking prose section."""
    finding = view.finding
    return (
        finding.rule in PROSE_REPORT_RULES
        and finding.status == "failed"
        and finding.severity == "warning"
        and not view.review
        and not view.cause
    )


def extract_readability_summaries(report: RedactedReport) -> list[Finding]:
    """Extract all readability summary findings from ``report`` regardless of pass hiding."""
    return [finding for finding in report.findings if is_readability_summary(finding)]


def prose_tool_name(finding: Finding) -> str:
    """Return the short tool label for a prose/readability finding."""
    tool = finding.details.get("tool")
    if isinstance(tool, str) and tool:
        return tool
    if finding.rule == "online.languagetool":
        return "languagetool"
    return "prose"


def partition_prose_views(
    views: Sequence[FindingView],
) -> tuple[list[FindingView], list[FindingView], list[FindingView]]:
    """Split ``views`` into ``(main_views, prose_items, truncation_notes)``.

    Blocking errors, missing tools, inconclusive findings, reviewed prose findings and
    ``NET008`` disclosures remain in ``main_views`` untouched.
    """
    main_views: list[FindingView] = []
    prose_items: list[FindingView] = []
    truncation_notes: list[FindingView] = []
    for view in views:
        if is_readability_summary(view.finding):
            continue
        if not is_compact_prose_view(view):
            main_views.append(view)
            continue
        if "not_listed" in view.finding.details:
            truncation_notes.append(view)
        else:
            prose_items.append(view)
    prose_items.sort(
        key=lambda v: (
            v.finding.document or "",
            v.finding.path or "",
            v.finding.line or 0,
            prose_tool_name(v.finding),
            v.code,
        )
    )
    return main_views, prose_items, truncation_notes


def _unknown_word_token(finding: Finding) -> str | None:
    """Extract an exact single-word unknown/spelling token when ``finding`` is a spelling hit."""
    details = finding.details
    linter_rule = str(details.get("linter_rule") or details.get("rule_id") or "")
    is_spelling = (
        linter_rule in _SPELLING_LINTER_RULES
        or details.get("issue_type") == "misspelling"
        or details.get("category") == "TYPOS"
        or details.get("harper_kind") == "Spelling"
    )
    if not is_spelling:
        return None
    for key in ("matched_text", "word"):
        val = details.get(key)
        if isinstance(val, str) and val and not any(ch.isspace() for ch in val):
            return val
    return None


def _has_replacements(finding: Finding) -> bool:
    """Return whether ``finding`` carries concrete replacement candidates."""
    for key in ("suggestions", "replacements", "corrections"):
        val = finding.details.get(key)
        if isinstance(val, list) and val:
            return True
    return False


def _short_location(finding: Finding) -> str:
    """Format a compact ``[doc: ]file:line[:col]`` location string."""
    path = finding.path or ""
    if not path:
        return finding.document or ""
    loc = path
    if isinstance(finding.line, int) and not isinstance(finding.line, bool) and finding.line > 0:
        col = finding.details.get("column")
        if isinstance(col, int) and not isinstance(col, bool) and col > 0:
            loc = f"{path}:{finding.line}:{col}"
        else:
            loc = f"{path}:{finding.line}"
    if doc := finding.document:
        return f"{doc}: {loc}"
    return loc


def _readability_summary_text(summary: Finding) -> str:
    """Format one readability summary line with its owning document when multi-document."""
    if doc := summary.document:
        return f"{doc}: {summary.message}"
    return summary.message


def _short_prose_body(view: FindingView) -> tuple[str, str | None]:
    """Strip duplicate tool prefixes and decide whether ``next_step`` adds concrete value."""
    finding = view.finding
    tool = prose_tool_name(finding)
    body = view.message
    prefix = f"{tool}: "
    if body.startswith(prefix):
        body = body[len(prefix) :]
    elif finding.rule == "online.languagetool" and body.startswith("LanguageTool "):
        body = body[len("LanguageTool ") :]
    rule = BY_NAME.get(finding.rule)
    generic_fix = rule.fix if rule is not None else None
    next_step = view.next_step
    if not next_step or next_step == generic_fix:
        return body, None
    if " -> " in body and next_step.startswith("Replace "):
        return body, None
    if next_step == body:
        return body, None
    return body, next_step


def _collect_group_suggestions(items: Sequence[FindingView]) -> tuple[str, ...]:
    """Collect up to 3 deduplicated replacement suggestions across grouped unknown-word hits."""
    suggs: list[str] = []
    for item in items:
        for key in ("suggestions", "replacements", "corrections"):
            raw = item.finding.details.get(key)
            if not isinstance(raw, list):
                continue
            for candidate in raw[:2]:
                text = str(candidate)
                if text and text not in suggs:
                    suggs.append(text)
    return tuple(suggs[:3])


def _build_unknown_word_group(word: str, items: Sequence[FindingView]) -> UnknownWordGroup:
    """Summarize repeated occurrences of one exact-case unknown word."""
    locs = tuple(dict.fromkeys(loc for item in items if (loc := _short_location(item.finding))))
    tools = tuple(dict.fromkeys(prose_tool_name(item.finding) for item in items))
    return UnknownWordGroup(
        word=word,
        count=len(items),
        total_locations=len(locs),
        locations=locs[:3],
        tools=tools,
        suggestions=_collect_group_suggestions(items),
    )


def build_prose_display_bundle(
    prose_items: Sequence[FindingView],
    truncation_notes: Sequence[FindingView],
) -> ProseDisplayBundle:
    """Collapse repeated unknown words at display time and collect ``accept_words`` terms."""
    by_word: dict[str, list[FindingView]] = {}
    for view in prose_items:
        token = _unknown_word_token(view.finding)
        if token is not None:
            by_word.setdefault(token, []).append(view)

    collapsed_words = {word for word, items in by_word.items() if len(items) >= 2}
    inline_items = tuple(
        view for view in prose_items if _unknown_word_token(view.finding) not in collapsed_words
    )
    unknown_groups = [
        _build_unknown_word_group(word, by_word[word])
        for word in sorted(collapsed_words, key=lambda w: (-len(by_word[w]), w))
    ]
    accept_candidates: list[str] = [group.word for group in unknown_groups]
    accept_candidates.extend(
        word
        for word, items in sorted(by_word.items())
        if word not in collapsed_words and not any(_has_replacements(i.finding) for i in items)
    )
    return ProseDisplayBundle(
        inline_items=inline_items,
        unknown_groups=tuple(unknown_groups),
        accept_candidates=tuple(accept_candidates[:_MAX_ACCEPT_SNIPPET_WORDS]),
        truncation_notes=tuple(truncation_notes),
    )


def format_accept_words_toml(words: Sequence[str]) -> str:
    """Render a copy-pasteable TOML ``accept_words = [...]`` snippet."""
    rendered = ", ".join(json.dumps(word, ensure_ascii=False) for word in words)
    return f"accept_words = [{rendered}]"


def print_prose_section(
    prose_items: Sequence[FindingView],
    truncation_notes: Sequence[FindingView],
    readability_summaries: Sequence[Finding],
    console: Console,
) -> None:
    """Render readability summaries and compact prose warnings to the terminal console."""
    if not prose_items and not truncation_notes and not readability_summaries:
        return
    if not prose_items and not truncation_notes:
        console.print()
        for summary in readability_summaries:
            console.print(
                Text(_one_line(_readability_summary_text(summary)), style="cyan"), overflow="fold"
            )
        return

    console.print(Text("\nProse and readability (advisory warnings — never block)", style="bold"))
    for summary in readability_summaries:
        console.print(
            Padding(
                Text(_one_line(_readability_summary_text(summary)), style="cyan"), (0, 0, 0, 2)
            ),
            overflow="fold",
        )
    bundle = build_prose_display_bundle(prose_items, truncation_notes)
    for view in bundle.inline_items:
        _print_inline_prose_item(view, console)
    if bundle.unknown_groups:
        _print_unknown_word_groups(bundle.unknown_groups, console)
    if bundle.accept_candidates:
        snippet = format_accept_words_toml(bundle.accept_candidates)
        console.print(
            Padding(
                Text(f"Add valid terms to [prose_checks]: {_one_line(snippet)}", style="dim"),
                (0, 0, 0, 2),
            ),
            overflow="fold",
        )
    for note in bundle.truncation_notes:
        console.print(
            Padding(
                Text(_one_line(note.message), style="dim"),
                (0, 0, 0, 2),
            ),
            overflow="fold",
        )


def _print_inline_prose_item(view: FindingView, console: Console) -> None:
    """Print one concise prose finding on a single line plus optional concrete next step."""
    tool = prose_tool_name(view.finding)
    loc = _short_location(view.finding)
    body, next_step = _short_prose_body(view)
    line = Text()
    if loc:
        line.append(_one_line(loc) + "  ", style="dim")
    line.append(f"{view.code} ", style="yellow")
    line.append(f"[{_one_line(tool)}]  ", style="cyan")
    line.append(_one_line(body))
    console.print(Padding(line, (0, 0, 0, 2)), overflow="fold")
    if next_step:
        console.print(
            Padding(Text(f"Next: {_one_line(next_step)}", style="dim"), (0, 0, 0, 4)),
            overflow="fold",
        )


def _print_unknown_word_groups(groups: Sequence[UnknownWordGroup], console: Console) -> None:
    """Print grouped repeated unknown-word lines."""
    console.print(Padding(Text("Repeated unknown words:", style="yellow"), (0, 0, 0, 2)))
    for group in groups:
        loc_text = ", ".join(group.locations)
        extra = max(0, group.total_locations - len(group.locations))
        more = f" (+{extra} more)" if extra > 0 else ""
        sugg_text = f" -> {', '.join(group.suggestions)}" if group.suggestions else ""
        line = Text()
        line.append(f"{_one_line(group.word)!r}", style="bold")
        line.append(f" ({group.count}x", style="yellow")
        if loc_text:
            line.append(f": {_one_line(loc_text)}{more}", style="dim")
        line.append(")", style="yellow")
        if sugg_text:
            line.append(_one_line(sugg_text))
        console.print(Padding(line, (0, 0, 0, 4)), overflow="fold")


def prose_section_html(
    prose_items: Sequence[FindingView],
    truncation_notes: Sequence[FindingView],
    readability_summaries: Sequence[Finding],
) -> list[str]:
    """Render readability strip and compact prose table for the offline HTML report."""
    if not prose_items and not truncation_notes and not readability_summaries:
        return []
    parts = ['<section id="prose-readability"><h2>Prose and readability</h2>']
    if prose_items or truncation_notes:
        parts.append("<p>Advisory prose warnings (never block publication).</p>")
    parts.extend(
        f'<p class="readability-summary">{escape_html(_readability_summary_text(summary))}</p>'
        for summary in readability_summaries
    )
    bundle = build_prose_display_bundle(prose_items, truncation_notes)
    if bundle.inline_items:
        parts.append(
            '<div class="file-table"><table><caption>Prose and readability warnings</caption>'
            '<thead><tr><th scope="col">Location</th><th scope="col">Check</th>'
            '<th scope="col">Tool</th><th scope="col">Issue</th>'
            '<th scope="col">Suggestion</th></tr></thead><tbody>'
        )
        for view in bundle.inline_items:
            body, next_step = _short_prose_body(view)
            parts.append(
                f"<tr><td>{escape_html(_short_location(view.finding))}</td>"
                f"<td>{check_code_html(view.finding)}</td>"
                f"<td>{escape_html(prose_tool_name(view.finding))}</td>"
                f"<td>{escape_html(body)}</td>"
                f"<td>{escape_html(next_step or '')}</td></tr>"
            )
        parts.append("</tbody></table></div>")
    if bundle.unknown_groups:
        parts.append("<h3>Repeated unknown words</h3><ul>")
        for group in bundle.unknown_groups:
            locs = ", ".join(group.locations)
            extra = max(0, group.total_locations - len(group.locations))
            more = f" (+{extra} more)" if extra > 0 else ""
            sugg = (
                f" &rarr; {escape_html(', '.join(group.suggestions))}" if group.suggestions else ""
            )
            parts.append(
                f"<li><code>{escape_html(group.word)}</code> ({group.count}x"
                + (f": {escape_html(locs)}{more}" if locs else "")
                + f"){sugg}</li>"
            )
        parts.append("</ul>")
    if bundle.accept_candidates:
        snippet = format_accept_words_toml(bundle.accept_candidates)
        parts.append(
            f"<p>Add valid terms to <code>[prose_checks]</code>:</p>"
            f"<pre>{escape_html(snippet)}</pre>"
        )
    parts.extend(f"<p>{escape_html(note.message)}</p>" for note in bundle.truncation_notes)
    parts.append("</section>")
    return parts
