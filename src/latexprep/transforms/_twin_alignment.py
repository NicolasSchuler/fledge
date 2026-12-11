"""Paragraph-resilient block alignment handling splits, merges, insertions and deletions.

Private helper for ``transforms.twin_sync``: parses edited ``.txt`` or ``.md`` twin files
into normalized chunks, anchors unchanged blocks using Patience-style unique matching, aligns
remaining gaps via Wagner-Fischer dynamic programming, and detects ``1 -> k`` paragraph splits
and ``k -> 1`` paragraph merges without index-shift cascades.
"""

from __future__ import annotations

import difflib
import re
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from ..core.errors import PreparationError
from ..core.twin_model import TwinBlock, TwinFormat, normalize_for_match

_INVISIBLE_CHARS = ("\u200b", "\ufeff")
_MAX_DP_CELLS = 250_000
_UNICODE_WORD_RE = re.compile(r"[^\W_]+", re.UNICODE)
_MD_HEADING_RE = re.compile(r"^(#{1,6})\s+(.*)$")
_MD_CAPTION_RE = re.compile(r"^>\s*\*\*([A-Za-z]+\s+\S+\s+caption:)\*\*\s*(.*)$")
_TXT_CAPTION_RE = re.compile(r"^([A-Za-z]+\s+\S+\s+caption:)\s*(.*)$")
_MD_FOOTNOTE_RE = re.compile(r"^>\s*\*\*(Footnote\s+\d+:)\*\*\s*(.*)$")
_TXT_FOOTNOTE_RE = re.compile(r"^(Footnote\s+\d+:)\s*(.*)$")
_LIST_LINE_RE = re.compile(r"^([ \t]*)(?:(-|\*)|(\d+)\.)\s+(.*)$")

AlignmentKind = Literal["match", "split", "merge", "delete", "insert"]


@dataclass(frozen=True, slots=True)
class EditedChunk:
    """One parsed block from an edited twin document."""

    kind_hint: str | None
    prefix: str
    body_text: str
    list_kind: str | None = None
    list_depth: int = 0
    raw_text: str = ""


def chunk_text_for_block(block: TwinBlock, chunk: EditedChunk) -> str:
    """Return ``chunk``'s body text, restoring any false structural prefix for plain blocks."""
    if chunk.raw_text and chunk.kind_hint is not None:
        compatible = chunk.kind_hint == block.kind or (
            chunk.kind_hint == "heading" and block.kind in {"title", "abstract_header"}
        )
        if not compatible and not block.render_prefix:
            return chunk.raw_text
    return chunk.body_text


@dataclass(frozen=True, slots=True)
class AlignmentOp:
    """One aligned correspondence between manifest blocks and edited twin chunks."""

    kind: AlignmentKind
    block_indices: tuple[int, ...]
    chunk_indices: tuple[int, ...]


def _parse_single_chunk(raw_block: str, fmt: TwinFormat) -> EditedChunk:
    """Parse structural prefixes (headings, captions, footnotes) from one non-list block."""
    text = raw_block.strip()
    if fmt == "md":
        if (m := _MD_CAPTION_RE.match(text)) is not None:
            return EditedChunk("caption", m.group(1) + " ", m.group(2).strip(), raw_text=text)
        if (m := _MD_FOOTNOTE_RE.match(text)) is not None:
            return EditedChunk("footnote", m.group(1) + " ", m.group(2).strip(), raw_text=text)
        if (m := _MD_HEADING_RE.match(text)) is not None:
            return EditedChunk("heading", m.group(1) + " ", m.group(2).strip(), raw_text=text)
    else:
        if (m := _TXT_CAPTION_RE.match(text)) is not None:
            return EditedChunk("caption", m.group(1) + " ", m.group(2).strip(), raw_text=text)
        if (m := _TXT_FOOTNOTE_RE.match(text)) is not None:
            return EditedChunk("footnote", m.group(1) + " ", m.group(2).strip(), raw_text=text)
    return EditedChunk(None, "", text, raw_text=text)


def _split_list_or_plain(raw_block: str, fmt: TwinFormat) -> list[EditedChunk]:
    """Decompose a raw paragraph block into individual list items or one prose chunk."""
    lines = [line for line in raw_block.splitlines() if line.strip()]
    if not lines:
        return []
    if _LIST_LINE_RE.match(lines[0]) is None:
        collapsed = " ".join(line.strip() for line in lines)
        return [_parse_single_chunk(collapsed, fmt)]

    chunks: list[EditedChunk] = []
    current_prefix = ""
    current_kind: str | None = None
    current_depth = 1
    current_parts: list[str] = []
    for line in lines:
        match = _LIST_LINE_RE.match(line)
        if match is not None:
            if current_parts:
                body_str = " ".join(current_parts).strip()
                chunks.append(
                    EditedChunk(
                        "list_item",
                        current_prefix,
                        body_str,
                        list_kind=current_kind,
                        list_depth=current_depth,
                        raw_text=f"{current_prefix.lstrip()}{body_str}",
                    )
                )
            indent, bullet, number, body = match.groups()
            current_depth = (len(indent.replace("\t", "  ")) // 2) + 1
            current_kind = "enumerate" if number is not None else "itemize"
            current_prefix = f"{indent}{number + '.' if number is not None else bullet} "
            current_parts = [body.strip()]
        else:
            current_parts.append(line.strip())
    if current_parts:
        body_str = " ".join(current_parts).strip()
        chunks.append(
            EditedChunk(
                "list_item",
                current_prefix,
                body_str,
                list_kind=current_kind,
                list_depth=current_depth,
                raw_text=f"{current_prefix.lstrip()}{body_str}",
            )
        )
    return chunks


def parse_edited_twin(text: str, fmt: TwinFormat) -> tuple[list[EditedChunk], list[str]]:
    """Normalize an edited twin file and split it into typed ``EditedChunk`` items."""
    advisories: list[str] = []
    cleaned = text.removeprefix("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    stripped_count = 0
    for ch in _INVISIBLE_CHARS:
        count = cleaned.count(ch)
        if count:
            stripped_count += count
            cleaned = cleaned.replace(ch, "")
    if stripped_count:
        advisories.append(
            f"Stripped {stripped_count} invisible Unicode format character(s) from the edited twin."
        )
    raw_blocks = [part for part in re.split(r"\n[ \t]*\n+", cleaned.strip()) if part.strip()]
    chunks: list[EditedChunk] = []
    for raw_block in raw_blocks:
        chunks.extend(_split_list_or_plain(raw_block, fmt))
    return chunks, advisories


def _word_tokens(text: str) -> list[str]:
    """Return Unicode-aware case-folded word tokens from ``text`` for resilient similarity."""
    norm = normalize_for_match(text).casefold()
    words = _UNICODE_WORD_RE.findall(norm)
    if len(words) <= 1 and len(norm) >= 4:
        # CJK and no-space scripts: fall back to character bigrams for accurate similarity.
        compact = "".join(ch for ch in norm if not ch.isspace())
        if len(compact) >= 2:
            return [compact[i : i + 2] for i in range(len(compact) - 1)]
    return words


def _word_similarity(left: str, right: str) -> float:
    """Compute word-level similarity resilient to clause reordering, casing and scripts."""
    if not left and not right:
        return 1.0
    if not left or not right:
        return 0.0
    left_norm = normalize_for_match(left).casefold()
    right_norm = normalize_for_match(right).casefold()
    if left_norm == right_norm:
        return 1.0
    left_words = _word_tokens(left_norm)
    right_words = _word_tokens(right_norm)
    if not left_words or not right_words:
        return difflib.SequenceMatcher(None, left_norm, right_norm, autojunk=False).ratio()
    if left_words == right_words:
        return 1.0
    seq = difflib.SequenceMatcher(None, left_words, right_words, autojunk=False).ratio()
    left_set = set(left_words)
    right_set = set(right_words)
    bag = len(left_set & right_set) / len(left_set | right_set)
    return max(seq, bag)


def _kind_compatibility(block: TwinBlock, chunk: EditedChunk) -> float:
    """Score structural compatibility between a manifest block and an edited chunk."""
    if chunk.kind_hint is None:
        return 1.0 if block.kind in {"paragraph", "heading", "title", "abstract_header"} else 0.5
    if chunk.kind_hint == block.kind:
        return 1.0
    if chunk.kind_hint == "heading" and block.kind in {"title", "abstract_header"}:
        return 1.0
    if block.kind == "paragraph" and not block.render_prefix and chunk.raw_text:
        return 0.6
    return 0.0


def _slot_jaccard(block: TwinBlock, text: str) -> float:
    """Measure overlap of manifest slot tokens found inside ``text``."""
    if not block.slots:
        return 1.0
    tokens = {slot.token for slot in block.slots if slot.token}
    if not tokens:
        return 1.0
    present = sum(1 for tok in tokens if tok in text)
    return present / len(tokens)


def _pair_similarity(block: TwinBlock, chunk: EditedChunk) -> float:
    """Return weighted similarity in ``[0.0, 1.0]`` for DP gap alignment."""
    candidate_text = chunk_text_for_block(block, chunk)
    word_sim = _word_similarity(block.twin_orig, candidate_text)
    kind_sim = _kind_compatibility(block, chunk)
    if not block.slots:
        return 0.80 * word_sim + 0.20 * kind_sim
    return 0.60 * word_sim + 0.20 * kind_sim + 0.20 * _slot_jaccard(block, candidate_text)


def _norm_block_matches_chunk(block: TwinBlock, chunk: EditedChunk) -> bool:
    """Return whether ``block`` and ``chunk`` have identical normalized text."""
    return normalize_for_match(block.twin_orig) == normalize_for_match(
        chunk_text_for_block(block, chunk)
    )


def _strip_equal_edges(
    blocks: Sequence[TwinBlock],
    chunks: Sequence[EditedChunk],
    b_start: int,
    b_end: int,
    c_start: int,
    c_end: int,
) -> tuple[list[AlignmentOp], int, int, int, int, list[AlignmentOp]]:
    """Peel identical leading and trailing block/chunk runs in O(N) before DP alignment."""
    prefix: list[AlignmentOp] = []
    while (
        b_start < b_end
        and c_start < c_end
        and _norm_block_matches_chunk(blocks[b_start], chunks[c_start])
    ):
        prefix.append(AlignmentOp("match", (b_start,), (c_start,)))
        b_start += 1
        c_start += 1
    suffix: list[AlignmentOp] = []
    while (
        b_start < b_end
        and c_start < c_end
        and _norm_block_matches_chunk(blocks[b_end - 1], chunks[c_end - 1])
    ):
        suffix.append(AlignmentOp("match", (b_end - 1,), (c_end - 1,)))
        b_end -= 1
        c_end -= 1
    suffix.reverse()
    return prefix, b_start, b_end, c_start, c_end, suffix


def _patience_anchors(
    blocks: Sequence[TwinBlock],
    chunks: Sequence[EditedChunk],
    b_start: int,
    b_end: int,
    c_start: int,
    c_end: int,
) -> list[tuple[int, int]]:
    """Find longest increasing sequence of uniquely matched normalized block/chunk pairs."""
    b_norms = [normalize_for_match(blocks[i].twin_orig) for i in range(b_start, b_end)]
    c_norms = [normalize_for_match(chunks[j].body_text) for j in range(c_start, c_end)]
    b_counts = Counter(b_norms)
    c_counts = Counter(c_norms)

    chunk_index_by_norm = {
        norm: c_start + idx for idx, norm in enumerate(c_norms) if c_counts[norm] == 1
    }
    candidates = [
        (b_start + idx, chunk_index_by_norm[norm])
        for idx, norm in enumerate(b_norms)
        if b_counts[norm] == 1 and norm in chunk_index_by_norm
    ]
    if not candidates:
        return []

    # Longest increasing subsequence on chunk index preserves monotonic order.
    tails: list[int] = []
    tail_pos: list[int] = []
    prev = [-1] * len(candidates)
    for pos, (_, c_idx) in enumerate(candidates):
        lo, hi = 0, len(tails)
        while lo < hi:
            mid = (lo + hi) // 2
            if tails[mid] < c_idx:
                lo = mid + 1
            else:
                hi = mid
        if lo == len(tails):
            tails.append(c_idx)
            tail_pos.append(pos)
        else:
            tails[lo] = c_idx
            tail_pos[lo] = pos
        if lo > 0:
            prev[pos] = tail_pos[lo - 1]

    anchors: list[tuple[int, int]] = []
    cur = tail_pos[-1]
    while cur != -1:
        anchors.append(candidates[cur])
        cur = prev[cur]
    anchors.reverse()
    return anchors


def _traceback_gap(
    back: Sequence[Sequence[str]], b_start: int, c_start: int, m: int, n: int
) -> list[AlignmentOp]:
    """Reconstruct ordered gap alignment operations from a DP backpointer table."""
    ops: list[AlignmentOp] = []
    i, j = m, n
    while i > 0 or j > 0:
        step = back[i][j]
        if step == "mat":
            ops.append(AlignmentOp("match", (b_start + i - 1,), (c_start + j - 1,)))
            i -= 1
            j -= 1
        elif step == "del":
            ops.append(AlignmentOp("delete", (b_start + i - 1,), ()))
            i -= 1
        else:
            ops.append(AlignmentOp("insert", (), (c_start + j - 1,)))
            j -= 1
    ops.reverse()
    return ops


def _align_gap_dp(
    blocks: Sequence[TwinBlock],
    chunks: Sequence[EditedChunk],
    b_start: int,
    b_end: int,
    c_start: int,
    c_end: int,
    *,
    max_dp_cells: int = _MAX_DP_CELLS,
) -> list[AlignmentOp]:
    """Align one unmatched gap ``blocks[b_start:b_end]`` vs ``chunks[c_start:c_end]``."""
    prefix, b_start, b_end, c_start, c_end, suffix = _strip_equal_edges(
        blocks, chunks, b_start, b_end, c_start, c_end
    )
    m = b_end - b_start
    n = c_end - c_start
    if m == 0:
        mid = [AlignmentOp("insert", (), (c_start + j,)) for j in range(n)]
        return [*prefix, *mid, *suffix]
    if n == 0:
        mid = [AlignmentOp("delete", (b_start + i,), ()) for i in range(m)]
        return [*prefix, *mid, *suffix]
    if m * n > max_dp_cells:
        raise PreparationError(
            f"Edited twin diverged too widely to align safely ({m} source blocks vs {n} edited "
            "chunks in one unmatched region). Re-export the twin or sync smaller batches."
        )

    min_match = 0.35
    dp = [[0.0] * (n + 1) for _ in range(m + 1)]
    back: list[list[str]] = [[""] * (n + 1) for _ in range(m + 1)]
    for i in range(1, m + 1):
        back[i][0] = "del"
    for j in range(1, n + 1):
        back[0][j] = "ins"

    for i in range(1, m + 1):
        block = blocks[b_start + i - 1]
        for j in range(1, n + 1):
            sim = _pair_similarity(block, chunks[c_start + j - 1])
            best, step = dp[i - 1][j], "del"
            if dp[i][j - 1] > best:
                best, step = dp[i][j - 1], "ins"
            if sim >= min_match and dp[i - 1][j - 1] + sim > best:
                best, step = dp[i - 1][j - 1] + sim, "mat"
            dp[i][j], back[i][j] = best, step
    return [*prefix, *_traceback_gap(back, b_start, c_start, m, n), *suffix]


def _try_combine_split_leading(
    ops: Sequence[AlignmentOp],
    idx: int,
    blocks: Sequence[TwinBlock],
    chunks: Sequence[EditedChunk],
) -> tuple[AlignmentOp, int] | None:
    """Detect a ``1 -> k`` split where inserted chunks precede a matched second half."""
    if ops[idx].kind != "insert":
        return None
    cursor = idx
    leading: list[int] = []
    while cursor < len(ops) and ops[cursor].kind == "insert":
        leading.append(ops[cursor].chunk_indices[0])
        cursor += 1
    if cursor >= len(ops) or ops[cursor].kind != "match":
        return None
    b_idx = ops[cursor].block_indices[0]
    block = blocks[b_idx]
    if not block.syncable:
        return None
    m_chunk = ops[cursor].chunk_indices[0]
    base_sim = _word_similarity(block.twin_orig, chunk_text_for_block(block, chunks[m_chunk]))
    collected = [m_chunk]
    used_start = len(leading)
    for pos in range(len(leading) - 1, -1, -1):
        cand = [leading[pos], *collected]
        joined = " ".join(chunk_text_for_block(block, chunks[c]) for c in cand)
        new_sim = _word_similarity(block.twin_orig, joined)
        if new_sim >= max(0.60, base_sim + 0.12):
            collected = cand
            base_sim = new_sim
            used_start = pos
        else:
            break
    if len(collected) > 1 and used_start == 0:
        return AlignmentOp("split", (b_idx,), tuple(collected)), cursor + 1
    return None


def _try_combine_split(
    ops: Sequence[AlignmentOp],
    idx: int,
    blocks: Sequence[TwinBlock],
    chunks: Sequence[EditedChunk],
) -> tuple[AlignmentOp, int] | None:
    """Detect a ``1 -> k`` split around a matched block (trailing or leading inserts)."""
    leading = _try_combine_split_leading(ops, idx, blocks, chunks)
    if leading is not None:
        return leading
    op = ops[idx]
    if op.kind != "match" or idx + 1 >= len(ops) or ops[idx + 1].kind != "insert":
        return None
    b_idx = op.block_indices[0]
    block = blocks[b_idx]
    if not block.syncable:
        return None
    collected = list(op.chunk_indices)
    base_sim = _word_similarity(block.twin_orig, chunk_text_for_block(block, chunks[collected[0]]))
    cursor = idx + 1
    while cursor < len(ops) and ops[cursor].kind == "insert":
        cand_chunks = [*collected, ops[cursor].chunk_indices[0]]
        joined = " ".join(chunk_text_for_block(block, chunks[c]) for c in cand_chunks)
        new_sim = _word_similarity(block.twin_orig, joined)
        if new_sim >= max(0.60, base_sim + 0.12):
            collected = cand_chunks
            base_sim = new_sim
            cursor += 1
        else:
            break
    if len(collected) > 1:
        return AlignmentOp("split", (b_idx,), tuple(collected)), cursor
    return None


def _try_combine_merge(
    ops: Sequence[AlignmentOp],
    idx: int,
    blocks: Sequence[TwinBlock],
    chunks: Sequence[EditedChunk],
) -> tuple[AlignmentOp, int] | None:
    """Detect a ``k -> 1`` merge where two or more adjacent blocks collapse into one chunk."""
    op = ops[idx]
    if idx + 1 >= len(ops):
        return None
    nxt = ops[idx + 1]
    if op.kind == "match" and nxt.kind == "delete":
        b_indices = [op.block_indices[0], nxt.block_indices[0]]
        c_idx = op.chunk_indices[0]
    elif op.kind == "delete" and nxt.kind == "match":
        b_indices = [op.block_indices[0], nxt.block_indices[0]]
        c_idx = nxt.chunk_indices[0]
    else:
        return None
    if (
        b_indices[1] != b_indices[0] + 1
        or not blocks[b_indices[0]].syncable
        or not blocks[b_indices[1]].syncable
    ):
        return None
    chunk_text = chunk_text_for_block(blocks[b_indices[0]], chunks[c_idx])
    single_sim = max(
        _word_similarity(blocks[b_indices[0]].twin_orig, chunk_text),
        _word_similarity(blocks[b_indices[1]].twin_orig, chunk_text),
    )
    merged_orig = f"{blocks[b_indices[0]].twin_orig} {blocks[b_indices[1]].twin_orig}"
    merged_sim = _word_similarity(merged_orig, chunk_text)
    if merged_sim < max(0.60, single_sim + 0.12):
        return None
    cursor = idx + 2
    while cursor < len(ops) and ops[cursor].kind == "delete":
        next_b = ops[cursor].block_indices[0]
        if next_b != b_indices[-1] + 1 or not blocks[next_b].syncable:
            break
        cand_orig = f"{merged_orig} {blocks[next_b].twin_orig}"
        cand_sim = _word_similarity(cand_orig, chunk_text)
        if cand_sim >= merged_sim + 0.05:
            b_indices.append(next_b)
            merged_orig = cand_orig
            merged_sim = cand_sim
            cursor += 1
        else:
            break
    return AlignmentOp("merge", tuple(b_indices), (c_idx,)), cursor


def _try_combine_replacement(
    ops: Sequence[AlignmentOp],
    idx: int,
    blocks: Sequence[TwinBlock],
    chunks: Sequence[EditedChunk],
) -> tuple[AlignmentOp, int] | None:
    """Pair an adjacent unmatched delete+insert into one indivisible match replacement."""
    if idx + 1 >= len(ops):
        return None
    first, second = ops[idx], ops[idx + 1]
    if first.kind == "delete" and second.kind == "insert":
        b_idx, c_idx = first.block_indices[0], second.chunk_indices[0]
    elif first.kind == "insert" and second.kind == "delete":
        b_idx, c_idx = second.block_indices[0], first.chunk_indices[0]
    else:
        return None
    block = blocks[b_idx]
    chunk = chunks[c_idx]
    if not block.syncable or _kind_compatibility(block, chunk) <= 0.0:
        return None
    return AlignmentOp("match", (b_idx,), (c_idx,)), idx + 2


def _detect_splits_and_merges(
    ops: list[AlignmentOp],
    blocks: Sequence[TwinBlock],
    chunks: Sequence[EditedChunk],
) -> list[AlignmentOp]:
    """Fold adjacent match/insert, match/delete and delete/insert ops cleanly."""
    result: list[AlignmentOp] = []
    idx = 0
    while idx < len(ops):
        split = _try_combine_split(ops, idx, blocks, chunks)
        if split is not None:
            result.append(split[0])
            idx = split[1]
            continue
        merged = _try_combine_merge(ops, idx, blocks, chunks)
        if merged is not None:
            result.append(merged[0])
            idx = merged[1]
            continue
        replaced = _try_combine_replacement(ops, idx, blocks, chunks)
        if replaced is not None:
            result.append(replaced[0])
            idx = replaced[1]
            continue
        result.append(ops[idx])
        idx += 1
    return result


def align_blocks(
    blocks: Sequence[TwinBlock],
    chunks: Sequence[EditedChunk],
    *,
    max_dp_cells: int = _MAX_DP_CELLS,
) -> list[AlignmentOp]:
    """Align manifest ``blocks`` to edited twin ``chunks`` across splits, merges and edits."""
    prefix, b_start, b_end, c_start, c_end, suffix = _strip_equal_edges(
        blocks, chunks, 0, len(blocks), 0, len(chunks)
    )
    anchors = _patience_anchors(blocks, chunks, b_start, b_end, c_start, c_end)
    raw_ops: list[AlignmentOp] = list(prefix)
    prev_b = b_start
    prev_c = c_start
    for b_idx, c_idx in anchors:
        raw_ops.extend(
            _align_gap_dp(blocks, chunks, prev_b, b_idx, prev_c, c_idx, max_dp_cells=max_dp_cells)
        )
        raw_ops.append(AlignmentOp("match", (b_idx,), (c_idx,)))
        prev_b = b_idx + 1
        prev_c = c_idx + 1
    raw_ops.extend(
        _align_gap_dp(blocks, chunks, prev_b, b_end, prev_c, c_end, max_dp_cells=max_dp_cells)
    )
    raw_ops.extend(suffix)
    return _detect_splits_and_merges(raw_ops, blocks, chunks)
