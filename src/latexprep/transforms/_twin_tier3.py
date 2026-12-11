r"""Context-bound Tier-3 block rewrite reconstruction for twin reconciliation.

Private helper for ``transforms.twin_sync``: enforces formatting, inline-comment and
mid-anchor safety guards, matches ``\ref`` slots using preceding label-noun context so bare
numbers never collide with percentages or quantities, allows repeated identical slots when
unformatted collisions are absent, and reconstructs LaTeX in a single left-to-right pass.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from ..core.text_edits import TextEdit
from ..core.twin_model import (
    CommentPolicy,
    TwinBlock,
    TwinBlockSyncOutcome,
    TwinFormat,
    TwinSlot,
)
from ..tex.twin_projection import escape_for_latex

_REF_SYNONYM_GROUPS: tuple[tuple[str, ...], ...] = (
    ("Table", "Tables", "Tab.", "Tabs."),
    ("Figure", "Figures", "Fig.", "Figs."),
    ("Section", "Sections", "Sec.", "Secs."),
    ("Equation", "Equations", "Eq.", "Eqs."),
    ("Algorithm", "Algorithms", "Alg.", "Algs."),
    ("Listing", "Listings", "Lst."),
    ("Chapter", "Chapters", "Ch.", "Chap."),
    ("Appendix", "Appendices", "App."),
    ("Theorem", "Theorems", "Thm."),
    ("Lemma", "Lemmas", "Lem."),
    ("Definition", "Definitions", "Def."),
)
_REF_NOUN_PATTERN: dict[str, str] = {}
for _group in _REF_SYNONYM_GROUPS:
    _alt = "|".join(re.escape(word) for word in _group)
    for _word in _group:
        _REF_NOUN_PATTERN[_word.casefold()] = f"(?:{_alt})"

_TRAILING_NOUN_RE = re.compile(r"([A-Za-z]+\.?)\s*$")
_MD_BOLD_RE = re.compile(r"\*\*(.+?)\*\*")
_MD_ITALIC_RE = re.compile(r"(?<!\*)\*(?!\*)(.+?)(?<!\*)\*(?!\*)")
_SENTENCE_BREAK_RE = re.compile(r"([.?!](?:\s*\[\d+(?:,\s*\d+)*\])?)\s+(?=[A-Z\"`(])")
_UNBRACED_CTRL_WORD_RE = re.compile(r"\\[A-Za-z@]+$")
_MD_SUPPORTED_FMT = frozenset({"emph", "textbf", "textit", "textsl"})


@dataclass(frozen=True, slots=True)
class ReconcileUnit:
    """Internal result of reconciling one block or structural alignment op."""

    outcome: TwinBlockSyncOutcome
    file: str
    edits: tuple[TextEdit, ...] = ()
    advisory: str | None = None
    absorbed_footnote_offsets: tuple[int, ...] = ()
    # Each occurrence of an included block owns its ordered run of new paragraphs or items.
    insertion_after: str | None = None


def conflict_unit(block: TwinBlock, code: str, reason: str, edited_body: str) -> ReconcileUnit:
    """Build a fail-closed Tier-4 conflict unit with zero ``TextEdit``s."""
    outcome = TwinBlockSyncOutcome(
        block_id=block.id,
        tier=4,
        file=block.file,
        start_line=block.start_line,
        end_line=block.end_line,
        note=f"Conflict ({code}): {reason}",
        conflict_code=code,
        twin_orig=block.twin_orig,
        twin_edited=edited_body,
        remediation=(
            "Edit this block directly in the .tex file or revert the conflicting token change."
        ),
    )
    return ReconcileUnit(outcome=outcome, file=block.file)


_SUPERSCRIPT_SET = frozenset("⁰¹²³⁴⁵⁶⁷⁸⁹")
_SUP_CLASS = "⁰¹²³⁴⁵⁶⁷⁸⁹"


def _token_boundary_pattern(token: str) -> str:
    """Build a boundary-safe regex matching ``token`` without substring collisions."""
    if not token:
        return ""
    escaped = re.escape(token)
    if all(ch in _SUPERSCRIPT_SET for ch in token):
        return rf"(?<![{_SUP_CLASS}]){escaped}(?![{_SUP_CLASS}])"
    if token.isascii() and token.isdigit():
        return rf"(?<![A-Za-z0-9_.-]){escaped}(?![A-Za-z0-9_%-]|\.\d)"
    left_alnum = token[0].isascii() and (token[0].isalnum() or token[0] == "_")
    right_alnum = token[-1].isascii() and (token[-1].isalnum() or token[-1] == "_")
    left = r"(?<![A-Za-z0-9_.-])" if left_alnum else ""
    right = r"(?![A-Za-z0-9_-]|\.[A-Za-z0-9])" if right_alnum else ""
    return f"{left}{escaped}{right}"


def _extract_ref_noun(context_before: str) -> str | None:
    r"""Return the label-noun regex pattern immediately before a ``\ref`` slot, if any."""
    match = _TRAILING_NOUN_RE.search(context_before)
    if match is None:
        return None
    return _REF_NOUN_PATTERN.get(match.group(1).casefold())


def _match_context_bound_refs(
    ref_slots: Sequence[TwinSlot],
    edited_body: str,
) -> tuple[list[tuple[int, int, TwinSlot]], set[int], str | None]:
    """Match ``ref`` slots bound to their preceding label noun (e.g. ``Table 1``)."""
    grouped: dict[tuple[str, str], list[TwinSlot]] = {}
    for slot in ref_slots:
        noun_pat = _extract_ref_noun(slot.context_before)
        if noun_pat is not None:
            grouped.setdefault((noun_pat, slot.token), []).append(slot)

    matched: list[tuple[int, int, TwinSlot]] = []
    claimed_ids: set[int] = set()
    for (noun_pat, tok), group in grouped.items():
        unique_raws = {slot.raw_tex.lstrip("~") for slot in group}
        if len(unique_raws) > 1:
            return [], set(), f"distinct references share '{tok}' under the same label noun"
        pat = re.compile(rf"\b(?i:{noun_pat})\s+({_token_boundary_pattern(tok)})")
        found = [(m.start(1), m.end(1)) for m in pat.finditer(edited_body)]
        if len(found) != len(group):
            return (
                [],
                set(),
                f"expected {len(group)} context-bound reference(s) for '{tok}', found {len(found)}",
            )
        for (start, end), slot in zip(found, group, strict=True):
            matched.append((start, end, slot))
            claimed_ids.add(slot.slot_id)
    return matched, claimed_ids, None


def _count_plain_token_occurrences(block: TwinBlock, token: str) -> int:
    """Count occurrences of ``token`` outside slot spans in ``block.twin_orig``."""
    slot_ranges = [(s.twin_start, s.twin_end) for s in block.slots]
    pat = re.compile(_token_boundary_pattern(token))
    count = 0
    for m in pat.finditer(block.twin_orig):
        if not any(s <= m.start() and m.end() <= e for s, e in slot_ranges):
            count += 1
    return count


def _match_remaining_slots(
    block: TwinBlock,
    remaining: Sequence[TwinSlot],
    edited_body: str,
    claimed_spans: Sequence[tuple[int, int]],
) -> tuple[list[tuple[int, int, TwinSlot]], str | None, str | None]:
    """Match all non-context-bound slots, allowing identical repeated slots safely."""
    grouped: dict[str, list[TwinSlot]] = {}
    for slot in remaining:
        grouped.setdefault(slot.token, []).append(slot)

    matched: list[tuple[int, int, TwinSlot]] = []
    for tok, group in grouped.items():
        unique_raws = {slot.raw_tex.lstrip("~") for slot in group}
        if len(unique_raws) > 1:
            return [], "ambiguous_slot", f"distinct LaTeX tokens share placeholder {tok!r}"
        if _count_plain_token_occurrences(block, tok) > 0:
            return (
                [],
                "ambiguous_slot",
                f"placeholder {tok!r} also appears as plain prose in this block",
            )
        pat = re.compile(_token_boundary_pattern(tok))
        found = [
            (m.start(), m.end())
            for m in pat.finditer(edited_body)
            if not any(not (m.end() <= cs or m.start() >= ce) for cs, ce in claimed_spans)
        ]
        if len(found) < len(group):
            return [], "missing_slot", f"missing protected token {tok!r}"
        if len(found) > len(group):
            return [], "ambiguous_slot", f"duplicated/ambiguous token {tok!r}"
        for (start, end), slot in zip(found, group, strict=True):
            matched.append((start, end, slot))
    return matched, None, None


def _convert_md_plain_slice(text: str, italic_cmd: str) -> str | None:
    """Convert balanced Markdown ``**bold**`` and ``*italic*`` in a plain slice to LaTeX."""
    escaped = escape_for_latex(text)
    escaped = _MD_BOLD_RE.sub(r"\\textbf{\1}", escaped)
    escaped = _MD_ITALIC_RE.sub(rf"\\{italic_cmd}{{\1}}", escaped)
    if "*" in escaped:
        return None
    return escaped


def _resolve_md_italic_cmd(block: TwinBlock) -> tuple[str | None, str | None]:
    """Choose the LaTeX italic command for Markdown Tier-3 reconstruction."""
    italic_cmds = {
        span.command for span in block.fmt_spans if span.command in {"emph", "textit", "textsl"}
    }
    if len(italic_cmds) > 1:
        return None, r"block mixes multiple italic commands (\emph and \textit)"
    if italic_cmds:
        return next(iter(italic_cmds)), None
    return "emph", None


def _needs_ctrl_space(prev_tex: str, next_tex: str) -> bool:
    """Return whether joining ``prev_tex`` and ``next_tex`` would merge a control word."""
    if not next_tex or not (next_tex[0].isalpha() or next_tex[0] == "@"):
        return False
    return _UNBRACED_CTRL_WORD_RE.search(prev_tex) is not None


def _render_plain_segment(text: str, fmt: TwinFormat, italic_cmd: str) -> str | None:
    """Render one plain prose segment to LaTeX for ``txt`` or ``md`` mode."""
    return _convert_md_plain_slice(text, italic_cmd) if fmt == "md" else escape_for_latex(text)


def _trim_tie_whitespace(parts: list[str], rendered_plain: str) -> str:
    """Strip a single trailing space/tie before a slot whose raw TeX begins with ``~``."""
    if rendered_plain.endswith((" ", "~")):
        return rendered_plain[:-1]
    if not rendered_plain and parts and parts[-1].endswith((" ", "~")):
        parts[-1] = parts[-1][:-1]
    return rendered_plain


def _rebuild_tier3_text(
    block: TwinBlock,
    edited_body: str,
    matched: Sequence[tuple[int, int, TwinSlot]],
    fmt: TwinFormat,
    italic_cmd: str,
    footnote_overrides: Mapping[int, str],
) -> tuple[str | None, tuple[int, ...]]:
    """Reconstruct ``raw_tex`` in a single left-to-right pass over disjoint slot matches."""
    ordered = sorted(matched, key=lambda item: item[0])
    if any(ordered[idx][0] < ordered[idx - 1][1] for idx in range(1, len(ordered))):
        return None, ()

    parts: list[str] = []
    absorbed_offsets: list[int] = []
    cursor = 0
    for start, end, slot in ordered:
        rendered_plain = _render_plain_segment(edited_body[cursor:start], fmt, italic_cmd)
        if rendered_plain is None:
            return None, ()
        if slot.tex_start in footnote_overrides:
            slot_tex = footnote_overrides[slot.tex_start]
            absorbed_offsets.append(block.inner_start_offset + slot.tex_start)
        else:
            slot_tex = slot.raw_tex
        if parts and _needs_ctrl_space(parts[-1], rendered_plain):
            rendered_plain = " " + rendered_plain
        if slot.lead_tie:
            rendered_plain = _trim_tie_whitespace(parts, rendered_plain)
        parts.extend((rendered_plain, slot_tex))
        cursor = end

    rendered_tail = _render_plain_segment(edited_body[cursor:], fmt, italic_cmd)
    if rendered_tail is None:
        return None, ()
    if parts and _needs_ctrl_space(parts[-1], rendered_tail):
        rendered_tail = " " + rendered_tail
    parts.append(rendered_tail)
    rebuilt = "".join(parts)
    if block.sentence_per_line and "\n\n" not in rebuilt:
        rebuilt = _SENTENCE_BREAK_RE.sub(r"\1\n", rebuilt)
    return rebuilt, tuple(absorbed_offsets)


def _check_tier3_guards(
    block: TwinBlock,
    fmt: TwinFormat,
    comment_policy: CommentPolicy,
) -> tuple[str | None, str | None, str | None]:
    """Validate formatting, comment, brace, slot and anchor guards before Tier-3 rewrite."""
    if any(not slot.token for slot in block.slots):
        return "ambiguous_slot", "block contains an empty-token protected LaTeX slot", None
    if any(anchor.kind == "brace" for anchor in block.anchors):
        return "fmt_boundary", "block contains bare LaTeX grouping braces", None
    if fmt == "txt" and block.fmt_spans:
        return "fmt_boundary", r"block contains \emph/\textbf wrappers", None
    if fmt == "md" and any(span.command not in _MD_SUPPORTED_FMT for span in block.fmt_spans):
        return "fmt_boundary", "block contains non-Markdown LaTeX formatting wrapper", None
    if any(comment.is_directive for comment in block.comments):
        return "inline_comment", "block contains a directive % comment", None
    if block.comments and comment_policy == "conflict":
        return (
            "inline_comment",
            "block contains inline % comment(s); rerun with --comment-policy hoist",
            None,
        )
    raw_len = len(block.raw_tex)
    if any(
        anchor.kind == "label"
        and anchor.tex_end <= raw_len
        and 0 < anchor.twin_pos < len(block.twin_orig)
        for anchor in block.anchors
    ):
        return "mid_anchor", r"block contains a mid-paragraph \label anchor", None
    if fmt == "md":
        italic_cmd, err = _resolve_md_italic_cmd(block)
        if err is not None:
            return "fmt_boundary", err, None
        return None, None, italic_cmd
    return None, None, "emph"


def _boundary_inner_labels(block: TwinBlock) -> tuple[str, str]:
    r"""Return leading and trailing inner ``\label`` anchors to preserve across Tier-3 rewrites."""
    raw_len = len(block.raw_tex)
    twin_len = len(block.twin_orig)
    leading = "".join(
        anchor.raw_tex
        for anchor in block.anchors
        if anchor.kind == "label" and anchor.tex_end <= raw_len and anchor.twin_pos == 0
    )
    trailing = "".join(
        anchor.raw_tex
        for anchor in block.anchors
        if anchor.kind == "label"
        and anchor.tex_end <= raw_len
        and anchor.twin_pos == twin_len
        and twin_len > 0
    )
    return leading, trailing


def reconcile_tier3(
    block: TwinBlock,
    edited_body: str,
    fmt: TwinFormat,
    comment_policy: CommentPolicy,
    footnote_overrides: Mapping[int, str],
) -> ReconcileUnit:
    """Reconcile a full-block rewrite using context-bound slot conservation."""
    code, err, italic_cmd = _check_tier3_guards(block, fmt, comment_policy)
    if code is not None or italic_cmd is None:
        return conflict_unit(
            block, code or "fmt_boundary", err or "cannot reconstruct", edited_body
        )

    ref_slots = [slot for slot in block.slots if slot.kind == "ref"]
    ref_matches, claimed_ids, ref_err = _match_context_bound_refs(ref_slots, edited_body)
    if ref_err is not None:
        return conflict_unit(block, "ref_collision", ref_err, edited_body)

    remaining = [slot for slot in block.slots if slot.slot_id not in claimed_ids]
    claimed_spans = [(s, e) for s, e, _ in ref_matches]
    other_matches, other_code, other_err = _match_remaining_slots(
        block, remaining, edited_body, claimed_spans
    )
    if other_code is not None:
        return conflict_unit(block, other_code, other_err or "slot mismatch", edited_body)

    rebuilt, absorbed_offsets = _rebuild_tier3_text(
        block, edited_body, [*ref_matches, *other_matches], fmt, italic_cmd, footnote_overrides
    )
    if rebuilt is None:
        return conflict_unit(
            block,
            "ambiguous_slot",
            "overlapping slots or unbalanced Markdown emphasis markers",
            edited_body,
        )

    leading_lbls, trailing_lbls = _boundary_inner_labels(block)
    rebuilt = f"{leading_lbls}{rebuilt}{trailing_lbls}"
    hoist_prefix = ""
    advisory: str | None = None
    if block.comments and comment_policy == "hoist":
        hoist_prefix = "\n".join(comment.raw_comment for comment in block.comments) + "\n"
        advisory = (
            f"Hoisted {len(block.comments)} inline comment(s) above {block.id} "
            f"({block.file}:{block.start_line})."
        )

    edit = TextEdit(block.inner_start_offset, block.inner_end_offset, hoist_prefix + rebuilt)
    outcome = TwinBlockSyncOutcome(
        block_id=block.id,
        tier=3,
        file=block.file,
        start_line=block.start_line,
        end_line=block.end_line,
        note=f"Tier-3 rewrite (all {len(block.slots)} slot(s) conserved)",
    )
    return ReconcileUnit(
        outcome=outcome,
        file=block.file,
        edits=(edit,),
        advisory=advisory,
        absorbed_footnote_offsets=absorbed_offsets,
    )
