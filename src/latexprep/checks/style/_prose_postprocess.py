"""Post-processing, language gating and fair bounded selection for local prose linters.

Provides pure helpers shared within ``checks.style``:

- Language compatibility checks so English-only tools (``typos``, ``harper-cli``,
  ``proselint``, and stock ``Vale.Spelling``) and 3-language GNU tools (``diction``,
  ``style``) skip cleanly on unsupported languages instead of silently running English rules.
- Synthetic placeholder span filtering so hits wholly inside in-place placeholders are
  dropped without suppressing line-granular metrics or real surrounding prose hits.
- Proselint prefix filtering covering both modern v0.16 and legacy v0.13/v0.14 check paths.
- Fair distinct-issue bounded selection, with at most half of the listing for spelling
  while other hits wait, preserving individual occurrence-level hits so per-file/per-line
  review suppressions continue to match accurately.
"""

from __future__ import annotations

import bisect
from collections.abc import Sequence

from ...tex.tex_spans import merge_spans
from ._prose_adapters import ProseHit

_ENGLISH_ONLY_TOOLS = frozenset({"typos", "harper-cli", "proselint"})
_ENGLISH_ONLY_VALE_STYLES_LOWER = frozenset({"vale", "fledgeacademic"})
_GNU_SUPPORTED_LANGUAGES = frozenset({"en", "de", "nl"})
_SPELLING_RULE_IDS = frozenset({"typo", "SpellCheck", "Vale.Spelling", "hunspell.spelling"})
_SPELLING_HARPER_KINDS = frozenset({"Spelling", "Typo"})
_GRAMMAR_HARPER_KINDS = frozenset(
    {"Grammar", "Agreement", "Capitalization", "Punctuation", "Miscellaneous"}
)


def unsupported_language_reason(
    tool: str,
    language: str,
    *,
    vale_styles: Sequence[str] = ("Vale",),
) -> str | None:
    """Return an explanation when ``tool`` cannot meaningfully check ``language``, else ``None``."""
    primary = language.lower().replace("_", "-").split("-", 1)[0]
    if tool in _ENGLISH_ONLY_TOOLS and primary != "en":
        return f"{tool} only supports English prose; skipped for language {language!r}."
    if (
        tool == "vale"
        and primary != "en"
        and all(style.lower() in _ENGLISH_ONLY_VALE_STYLES_LOWER for style in vale_styles)
    ):
        return (
            "Vale's built-in and bundled styles only support English prose; "
            f"skipped for language {language!r}."
        )
    if tool in {"diction", "style"} and primary not in _GNU_SUPPORTED_LANGUAGES:
        return (
            f"GNU {tool} only supports English, German and Dutch prose; "
            f"skipped for language {language!r}."
        )
    return None


def _span_covered_by_placeholders(
    hit_start: int,
    hit_end: int,
    merged: Sequence[tuple[int, int]],
    starts: Sequence[int],
    prose: str | None,
) -> bool:
    """Return whether ``[hit_start, hit_end)`` covers only synthetic placeholder text."""
    if prose is None:
        idx = bisect.bisect_right(starts, hit_start) - 1
        return idx >= 0 and merged[idx][0] <= hit_start and hit_end <= merged[idx][1]
    cursor = hit_start
    touched = False
    limit = min(hit_end, len(prose))
    while cursor < limit:
        while cursor < limit and prose[cursor].isspace():
            cursor += 1
        if cursor >= limit:
            break
        idx = bisect.bisect_right(starts, cursor) - 1
        if idx < 0 or merged[idx][1] <= cursor:
            return False
        touched = True
        cursor = merged[idx][1]
    return touched


def filter_placeholder_hits(
    hits: Sequence[ProseHit],
    placeholder_spans: Sequence[tuple[int, int]],
    *,
    prose: str | None = None,
) -> list[ProseHit]:
    """Drop hits whose positive span covers only synthetic placeholder text."""
    if not hits or not placeholder_spans:
        return list(hits)
    merged = merge_spans(placeholder_spans)
    starts = [span[0] for span in merged]
    kept: list[ProseHit] = []
    for hit in hits:
        if hit.length <= 0:
            kept.append(hit)
            continue
        if not _span_covered_by_placeholders(
            hit.offset, hit.offset + hit.length, merged, starts, prose
        ):
            kept.append(hit)
    return kept


def filter_proselint_disabled_hits(
    hits: Sequence[ProseHit],
    disabled_checks: Sequence[str],
    *,
    enabled_checks: Sequence[str] = (),
) -> list[ProseHit]:
    """Filter proselint hits matching disabled prefixes unless overridden by a deeper enable."""
    if not hits or not disabled_checks:
        return list(hits)
    kept: list[ProseHit] = []
    for hit in hits:
        rule_id = hit.rule_id or ""
        if _proselint_rule_disabled(rule_id, disabled_checks, enabled_checks):
            continue
        kept.append(hit)
    return kept


def _longest_prefix_match(rule_id: str, prefixes: Sequence[str]) -> int:
    """Return length of the most specific prefix matching ``rule_id``, or ``-1``."""
    best = -1
    for prefix in prefixes:
        if rule_id == prefix or rule_id.startswith(prefix + "."):
            best = max(best, len(prefix))
    return best


def _proselint_rule_disabled(
    rule_id: str,
    disabled_checks: Sequence[str],
    enabled_checks: Sequence[str],
) -> bool:
    """Return whether ``rule_id`` is disabled when child overrides parent specificity."""
    if not rule_id:
        return False
    disabled_len = _longest_prefix_match(rule_id, disabled_checks)
    if disabled_len < 0:
        return False
    enabled_len = _longest_prefix_match(rule_id, enabled_checks)
    return disabled_len >= enabled_len


def _hit_priority_tier(hit: ProseHit) -> int:
    """Rank spelling/typo (0) ahead of grammar (1) ahead of style (2)."""
    details = hit.details or {}
    rule_id = hit.rule_id or ""
    if (
        rule_id in _SPELLING_RULE_IDS
        or details.get("issue_type") == "misspelling"
        or details.get("category") == "TYPOS"
        or details.get("harper_kind") in _SPELLING_HARPER_KINDS
    ):
        return 0
    if (
        details.get("issue_type") == "grammar"
        or details.get("harper_kind") in _GRAMMAR_HARPER_KINDS
    ):
        return 1
    return 2


def select_bounded_hits(
    hits: Sequence[ProseHit],
    max_findings: int,
) -> tuple[list[ProseHit], int]:
    """Select at most ``max_findings`` individual hits fairly across distinct issues.

    Spelling hits fill at most half of the selection while grammar and style hits are
    waiting, so a long tail of unknown jargon cannot hide every other suggestion; a share
    one side does not use goes to the other. Within each side, selection round-robins
    across distinct ``(rule_id, matched_text_or_message)`` groups ordered by priority tier
    (spelling -> grammar -> style) and first appearance, so repeated jargon cannot crowd
    out a real typo later in the manuscript. The selected occurrence-level hits are
    returned in document order so per-file/per-line review rules still match.
    """
    if max_findings <= 0:
        return [], len(hits)
    if len(hits) <= max_findings:
        return list(hits), 0
    tiered = [(_hit_priority_tier(hit), index, hit) for index, hit in enumerate(hits)]
    spelling = [entry for entry in tiered if entry[0] == 0]
    other = [entry for entry in tiered if entry[0] != 0]
    spelling_quota = min(len(spelling), max_findings - min(len(other), max_findings // 2))
    selected = _round_robin_hits(spelling, spelling_quota) + _round_robin_hits(
        other, max_findings - spelling_quota
    )
    selected.sort(key=lambda pair: (pair[1].offset, pair[0]))
    return [hit for _, hit in selected], len(hits) - len(selected)


def _round_robin_hits(
    tiered: Sequence[tuple[int, int, ProseHit]], limit: int
) -> list[tuple[int, ProseHit]]:
    """Take up to ``limit`` ``(index, hit)`` pairs, one per distinct issue in each round."""
    if limit <= 0 or not tiered:
        return []
    groups: dict[tuple[str, str], list[tuple[int, ProseHit]]] = {}
    group_priority: dict[tuple[str, str], tuple[int, int]] = {}
    for tier, index, hit in tiered:
        key = (hit.rule_id or "", hit.matched_text or hit.message)
        if key not in groups:
            groups[key] = []
            group_priority[key] = (tier, index)
        groups[key].append((index, hit))

    queues = [groups[key] for key in sorted(groups, key=group_priority.__getitem__)]
    cursors = [0] * len(queues)
    selected: list[tuple[int, ProseHit]] = []
    while len(selected) < limit:
        progressed = False
        for idx, queue in enumerate(queues):
            pos = cursors[idx]
            if pos < len(queue):
                selected.append(queue[pos])
                cursors[idx] = pos + 1
                progressed = True
                if len(selected) >= limit:
                    break
        if not progressed:
            break
    return selected
