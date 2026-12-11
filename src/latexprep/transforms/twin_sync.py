r"""Four-tier twin-to-LaTeX reconciliation, unified diffs and post-patch parse verification.

Reconciles an edited ``.txt`` or ``.md`` twin (or text extracted from ``.docx``) against a
validated :class:`TwinManifest` without modifying source files on disk. Produces per-file
:class:`TextEdit` lists, unified diffs, conflict diagnostics and an ``AnalysedSource``
protected-command-stream and brace-balance verification verdict.
"""

from __future__ import annotations

import difflib
import itertools
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path

from ..core.errors import PreparationError
from ..core.file_safety import read_regular_file
from ..core.text_edits import TextEdit, apply_text_edits, unified_diff_text
from ..core.twin_model import (
    CommentPolicy,
    TwinAnchor,
    TwinBlock,
    TwinBlockSyncOutcome,
    TwinCommentAnchor,
    TwinFilePatch,
    TwinFormat,
    TwinFormatSpan,
    TwinManifest,
    TwinSlot,
    normalize_for_match,
    sha256_bytes,
    sha256_text,
)
from ..tex.source_loading import MAX_SOURCE_BYTES
from ..tex.twin_projection import (
    ProjectedBlock,
    escape_for_latex,
    reproject_block_for_sync,
)
from ._twin_alignment import (
    AlignmentOp,
    EditedChunk,
    align_blocks,
    chunk_text_for_block,
    parse_edited_twin,
)
from ._twin_docx import read_docx_text
from ._twin_tier3 import ReconcileUnit, conflict_unit, reconcile_tier3
from ._twin_verify import verify_patched_sources as verify_patched_sources

_WORD_TOK_RE = re.compile(r"\S+|\s+")
_UNBRACED_CTRL_WORD_RE = re.compile(r"\\[A-Za-z@]+$")


@dataclass(frozen=True, slots=True)
class SyncPlan:
    """In-memory reconciliation result ready for read-only reporting or atomic apply."""

    stale_files: tuple[str, ...]
    block_outcomes: tuple[TwinBlockSyncOutcome, ...]
    file_patches: tuple[TwinFilePatch, ...]
    patched_texts: dict[str, str]
    verified_parse: bool
    verified_commands: bool
    verification_error: str | None
    advisories: tuple[str, ...]


def read_twin_file(path: Path, *, fmt: TwinFormat = "txt") -> str:
    """Read an edited ``.txt``, ``.md`` or ``.docx`` twin file safely within bounded limits."""
    if path.suffix.lower() == ".docx":
        return read_docx_text(path, fmt=fmt)
    try:
        raw_bytes = read_regular_file(path, MAX_SOURCE_BYTES)
    except OSError as error:
        raise PreparationError(f"Could not read twin file {path}: {error}") from error
    try:
        return raw_bytes.decode("utf-8")
    except UnicodeDecodeError as error:
        raise PreparationError(f"Twin file {path} is not valid UTF-8: {error}") from error


def check_source_freshness(root: Path, manifest: TwinManifest) -> tuple[list[str], dict[str, str]]:
    """Verify every manifest source file against disk SHA-256 and return decoded texts."""
    stale: list[str] = []
    texts: dict[str, str] = {}
    root_resolved = root.resolve()
    for rel, record in sorted(manifest.source_files.items()):
        full = root_resolved / rel
        try:
            raw_bytes = read_regular_file(full, MAX_SOURCE_BYTES, root=root_resolved)
        except OSError:
            stale.append(rel)
            continue
        if sha256_bytes(raw_bytes) != record.sha256:
            stale.append(rel)
        texts[rel] = raw_bytes.decode("utf-8", errors="replace").removeprefix("\ufeff")
    return stale, texts


def _validate_blocks_against_sources(
    manifest: TwinManifest, source_texts: Mapping[str, str]
) -> None:
    """Verify every manifest block's offsets and raw slice match the fresh source text."""
    for block in manifest.blocks:
        src = source_texts.get(block.file)
        if src is None:
            raise PreparationError(
                f"Twin manifest block {block.id} references unloaded source {block.file!r}."
            )
        if block.end_offset > len(src):
            raise PreparationError(
                f"Twin manifest block {block.id} offsets exceed source length of {block.file!r}."
            )
        if (
            block.syncable
            and src[block.inner_start_offset : block.inner_end_offset] != block.raw_tex
        ):
            raise PreparationError(
                f"Twin manifest block {block.id} raw_tex does not match {block.file!r} at "
                f"[{block.inner_start_offset}, {block.inner_end_offset})."
            )


def _apply_newline_style(text: str, newline_style: str) -> str:
    r"""Convert ``\n`` in newly generated replacement text to ``newline_style``."""
    if newline_style == "\r\n":
        return text.replace("\r\n", "\n").replace("\n", "\r\n")
    return text


def _refine_word_opcodes(orig: str, edited: str) -> list[tuple[str, int, int, int, int]]:
    """Compute minimal character-level diff spans via word-level SequenceMatcher alignment."""
    orig_toks = list(_WORD_TOK_RE.finditer(orig))
    edit_toks = list(_WORD_TOK_RE.finditer(edited))
    matcher = difflib.SequenceMatcher(
        None,
        [m.group(0) for m in orig_toks],
        [m.group(0) for m in edit_toks],
        autojunk=False,
    )
    ops: list[tuple[str, int, int, int, int]] = []
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            continue
        o_s = orig_toks[i1].start() if i1 < len(orig_toks) else len(orig)
        o_e = orig_toks[i2 - 1].end() if i2 > i1 else o_s
        e_s = edit_toks[j1].start() if j1 < len(edit_toks) else len(edited)
        e_e = edit_toks[j2 - 1].end() if j2 > j1 else e_s
        while o_s < o_e and e_s < e_e and orig[o_s] == edited[e_s]:
            o_s += 1
            e_s += 1
        while o_s < o_e and e_s < e_e and orig[o_e - 1] == edited[e_e - 1]:
            o_e -= 1
            e_e -= 1
        ops.append((tag, o_s, o_e, e_s, e_e))
    return ops


def _needs_ctrl_space(raw_tex: str, tex_pos: int, replacement: str) -> bool:
    """Return whether inserting ``replacement`` at ``tex_pos`` would merge a control word."""
    if not replacement or not (replacement[0].isalpha() or replacement[0] == "@"):
        return False
    return _UNBRACED_CTRL_WORD_RE.search(raw_tex[:tex_pos]) is not None


def _overlaps_comment(block: TwinBlock, tex_s: int, tex_e: int) -> bool:
    """Return whether ``[tex_s, tex_e)`` overlaps any inline comment anchor in ``block``."""
    return any(
        not (tex_e <= comment.tex_start or tex_s >= comment.tex_end) for comment in block.comments
    )


def _overlaps_anchor_or_slot(block: TwinBlock, tex_s: int, tex_e: int) -> bool:
    """Return whether ``[tex_s, tex_e)`` overlaps any inner anchor, brace or slot."""
    raw_len = len(block.raw_tex)
    for anchor in block.anchors:
        if anchor.tex_end <= raw_len and not (tex_e <= anchor.tex_start or tex_s >= anchor.tex_end):
            return True
    return any(not (tex_e <= slot.tex_start or tex_s >= slot.tex_end) for slot in block.slots)


def _has_unescaped_brace(slice_text: str) -> bool:
    """Return whether ``slice_text`` contains any unescaped ``{`` or ``}`` character."""
    idx = 0
    size = len(slice_text)
    while idx < size:
        ch = slice_text[idx]
        if ch == "\\" and idx + 1 < size:
            idx += 2
            continue
        if ch in "{}":
            return True
        idx += 1
    return False


def _is_slot_word_char(ch: str) -> bool:
    """Return whether ``ch`` could lexically extend an adjacent numeric/code placeholder."""
    return ch.isalnum() or ch == "_"


_STRICT_BOUNDARY_SLOT_KINDS = frozenset(
    {"ref", "cref", "cite", "code", "url", "math", "opaque", "footnote_anchor"}
)


def _is_strict_boundary_slot(block: TwinBlock, origin: object | None) -> bool:
    """Return whether ``origin`` belongs to a slot whose token must not be lexically extended."""
    if origin is None or getattr(origin, "kind", None) != "slot":
        return False
    slot_id = getattr(origin, "slot_id", None)
    if not isinstance(slot_id, int) or not (0 <= slot_id < len(block.slots)):
        return True
    return block.slots[slot_id].kind in _STRICT_BOUNDARY_SLOT_KINDS


def _insert_boundary_violation(
    block: TwinBlock,
    left: object | None,
    right: object | None,
    repl_plain: str,
    fmt: TwinFormat,
) -> str | None:
    """Return a failure reason if inserting ``repl_plain`` between ``left``/``right`` is unsafe."""
    if fmt == "md" and "*" in repl_plain:
        return "Markdown emphasis change requires Tier-3 reconstruction"
    if (
        left is not None
        and right is not None
        and getattr(left, "kind", None) == "slot"
        and getattr(right, "kind", None) == "slot"
        and getattr(left, "slot_id", None) is not None
        and getattr(left, "slot_id", None) == getattr(right, "slot_id", None)
    ):
        return "insertion splits an atomic LaTeX slot"
    if _is_strict_boundary_slot(block, left) and repl_plain and _is_slot_word_char(repl_plain[0]):
        return "insertion extends a protected slot token"
    if _is_strict_boundary_slot(block, right) and repl_plain and _is_slot_word_char(repl_plain[-1]):
        return "insertion prepends onto a protected slot token"
    if "\n\n" in repl_plain and any(
        getattr(side, "fmt_group", None) is not None for side in (left, right) if side is not None
    ):
        return "paragraph break inside formatting wrapper"
    if fmt == "md" and any(
        getattr(side, "kind", None) == "fmt_delim" for side in (left, right) if side is not None
    ):
        return "insertion touches Markdown formatting delimiter"
    return None


def _tier2_insert_edit(
    block: TwinBlock,
    proj: ProjectedBlock,
    o_s: int,
    repl_plain: str,
    escaped: str,
    fmt: TwinFormat,
) -> tuple[TextEdit | None, str]:
    """Compute a safe Tier-2 insertion ``TextEdit`` at twin offset ``o_s``, or fail."""
    if not proj.origins:
        if fmt == "md" and "*" in repl_plain:
            return None, "Markdown emphasis change requires Tier-3 reconstruction"
        return TextEdit(block.inner_start_offset, block.inner_start_offset, escaped), ""

    left = proj.origins[o_s - 1] if o_s > 0 else None
    right = proj.origins[o_s] if o_s < len(proj.origins) else None
    violation = _insert_boundary_violation(block, left, right, repl_plain, fmt)
    if violation is not None:
        return None, violation

    base = block.inner_start_offset
    if left is not None and left.kind == "slot_tie":
        if not repl_plain.endswith(" "):
            return None, "insertion splits tied slot"
        return TextEdit(base + left.tex_start, base + left.tex_start, " " + escaped.rstrip(" ")), ""

    tex_pos = (
        proj.origins[0].tex_start
        if left is None
        else (proj.origins[-1].tex_end if right is None else left.tex_end)
    )
    if _needs_ctrl_space(block.raw_tex, tex_pos, escaped):
        escaped = " " + escaped
    return TextEdit(base + tex_pos, base + tex_pos, escaped), ""


def _tier2_replace_edit(
    block: TwinBlock,
    proj: ProjectedBlock,
    o_s: int,
    o_e: int,
    repl_plain: str,
    escaped: str,
    fmt: TwinFormat,
) -> tuple[TextEdit | None, str]:
    """Compute a safe Tier-2 replacement ``TextEdit`` for ``proj.origins[o_s:o_e]``."""
    if fmt == "md" and "*" in repl_plain:
        return None, "Markdown emphasis change requires Tier-3 reconstruction"
    touched = proj.origins[o_s:o_e]
    if any(o.kind in {"slot", "slot_tie", "fmt_delim"} for o in touched):
        return None, "edit overlaps atomic LaTeX slot"
    if len({o.fmt_group for o in touched}) > 1:
        return None, "edit crosses formatting wrapper boundary"
    if "\n\n" in repl_plain and touched[0].fmt_group is not None:
        return None, "paragraph break inside formatting wrapper"
    tex_s = touched[0].tex_start
    tex_e = touched[-1].tex_end
    if _overlaps_comment(block, tex_s, tex_e):
        return None, "edit overlaps inline % comment"
    if _overlaps_anchor_or_slot(block, tex_s, tex_e):
        return None, "edit overlaps protected anchor or slot"
    raw_slice = block.raw_tex[tex_s:tex_e]
    if _has_unescaped_brace(raw_slice):
        return None, "edit spans raw LaTeX grouping brace"
    if "\n" in raw_slice and not repl_plain.strip():
        return None, "edit collapses line break"
    if _needs_ctrl_space(block.raw_tex, tex_s, escaped):
        escaped = " " + escaped
    base = block.inner_start_offset
    return TextEdit(base + tex_s, base + tex_e, escaped), ""


def _try_tier2(
    block: TwinBlock,
    proj: ProjectedBlock,
    edited_body: str,
    fmt: TwinFormat,
    newline_style: str,
) -> tuple[list[TextEdit] | None, str]:
    """Attempt surgical Tier-2 reconciliation, returning ``(edits, fail_reason)``."""
    ops = _refine_word_opcodes(proj.twin_text, edited_body)
    edits: list[TextEdit] = []
    for _, o_s, o_e, e_s, e_e in ops:
        repl_plain = edited_body[e_s:e_e]
        escaped = _apply_newline_style(escape_for_latex(repl_plain), newline_style)
        if o_s == o_e:
            edit, reason = _tier2_insert_edit(block, proj, o_s, repl_plain, escaped, fmt)
        else:
            edit, reason = _tier2_replace_edit(block, proj, o_s, o_e, repl_plain, escaped, fmt)
        if edit is None:
            return None, reason
        edits.append(edit)
    return edits, ""


def _unchanged_unit(block: TwinBlock, label: str = "unchanged") -> ReconcileUnit:
    """Build a Tier-1 no-op unit for ``block``."""
    return ReconcileUnit(
        TwinBlockSyncOutcome(block.id, 1, block.file, block.start_line, block.end_line, label),
        block.file,
    )


def _reconcile_single_block(
    block: TwinBlock,
    edited_body: str,
    fmt: TwinFormat,
    macros: Mapping[str, str],
    comment_policy: CommentPolicy,
    footnote_overrides: Mapping[int, str],
    newline_style: str = "\n",
) -> ReconcileUnit:
    """Reconcile one aligned ``block`` across Tiers 1, 2, 3 and 4."""
    if not block.syncable:
        return _unchanged_unit(block, "synthetic")
    if edited_body == block.twin_orig:
        return _unchanged_unit(block)
    proj = reproject_block_for_sync(block, fmt, macros)
    if edited_body == proj.twin_text:
        return _unchanged_unit(block)

    tier2_edits, _ = _try_tier2(block, proj, edited_body, fmt, newline_style)
    if tier2_edits is not None:
        outcome = TwinBlockSyncOutcome(
            block_id=block.id,
            tier=2,
            file=block.file,
            start_line=block.start_line,
            end_line=block.end_line,
            note=f"Tier-2 surgical ({len(tier2_edits)} edit(s), LaTeX and line wraps preserved)",
        )
        return ReconcileUnit(outcome=outcome, file=block.file, edits=tuple(tier2_edits))

    unit = reconcile_tier3(block, edited_body, fmt, comment_policy, footnote_overrides)
    if newline_style == "\r\n" and unit.edits:
        adjusted = tuple(
            TextEdit(e.start, e.end, _apply_newline_style(e.replacement, newline_style))
            for e in unit.edits
        )
        return replace(unit, edits=adjusted)
    return unit


def _reconcile_split(
    block: TwinBlock,
    chunks: Sequence[EditedChunk],
    fmt: TwinFormat,
    macros: Mapping[str, str],
    comment_policy: CommentPolicy,
    footnote_overrides: Mapping[int, str],
    newline_style: str,
) -> ReconcileUnit:
    """Handle a ``1 -> k`` paragraph split (or conflict for non-paragraph blocks)."""
    joined = "\n\n".join(chunk_text_for_block(block, chunk) for chunk in chunks)
    if block.kind != "paragraph":
        return conflict_unit(
            block,
            "structural_split",
            f"blocks of kind {block.kind!r} cannot be split across blank lines",
            joined,
        )
    return _reconcile_single_block(
        block, joined, fmt, macros, comment_policy, footnote_overrides, newline_style
    )


def _rebase_merged_blocks(
    merged_blocks: Sequence[TwinBlock], combined_raw: str, combined_orig: str
) -> TwinBlock:
    """Build a synthetic combined ``TwinBlock`` with properly rebased child offsets."""
    first, last = merged_blocks[0], merged_blocks[-1]
    base_tex = first.inner_start_offset
    twin_offset = 0
    slots: list[TwinSlot] = []
    fmt_spans: list[TwinFormatSpan] = []
    comments: list[TwinCommentAnchor] = []
    anchors: list[TwinAnchor] = []
    next_fmt_group = 1
    for idx, blk in enumerate(merged_blocks):
        if idx > 0:
            twin_offset += 1  # single space joining merged twin_orig paragraphs
        tex_delta = blk.inner_start_offset - base_tex
        for slot in blk.slots:
            slots.append(
                replace(
                    slot,
                    slot_id=len(slots),
                    twin_start=slot.twin_start + twin_offset,
                    twin_end=slot.twin_end + twin_offset,
                    tex_start=slot.tex_start + tex_delta,
                    tex_end=slot.tex_end + tex_delta,
                )
            )
        for span in blk.fmt_spans:
            fmt_spans.append(
                TwinFormatSpan(
                    fmt_group=next_fmt_group,
                    command=span.command,
                    twin_start=span.twin_start + twin_offset,
                    twin_end=span.twin_end + twin_offset,
                    tex_start=span.tex_start + tex_delta,
                    tex_end=span.tex_end + tex_delta,
                )
            )
            next_fmt_group += 1
        comments.extend(
            TwinCommentAnchor(
                tex_start=comment.tex_start + tex_delta,
                tex_end=comment.tex_end + tex_delta,
                raw_comment=comment.raw_comment,
                is_directive=comment.is_directive,
                twin_pos=comment.twin_pos + twin_offset,
            )
            for comment in blk.comments
        )
        anchors.extend(
            TwinAnchor(
                kind=anchor.kind,
                raw_tex=anchor.raw_tex,
                tex_start=anchor.tex_start + tex_delta,
                tex_end=anchor.tex_end + tex_delta,
                twin_pos=anchor.twin_pos + twin_offset,
            )
            for anchor in blk.anchors
        )
        twin_offset += len(blk.twin_orig)

    return TwinBlock(
        id="+".join(b.id for b in merged_blocks),
        kind="paragraph",
        syncable=True,
        non_syncable_reason=None,
        file=first.file,
        start_offset=first.start_offset,
        end_offset=last.end_offset,
        inner_start_offset=first.inner_start_offset,
        inner_end_offset=last.inner_end_offset,
        start_line=first.start_line,
        end_line=last.end_line,
        heading_level=None,
        list_kind=None,
        list_depth=0,
        render_prefix="",
        render_suffix="",
        sentence_per_line=first.sentence_per_line,
        twin_orig=combined_orig,
        twin_norm_hash=sha256_text(normalize_for_match(combined_orig)),
        raw_tex=combined_raw,
        raw_tex_sha256=sha256_text(combined_raw),
        slots=tuple(slots),
        fmt_spans=tuple(fmt_spans),
        comments=tuple(comments),
        anchors=tuple(anchors),
    )


def _reconcile_merge(
    merged_blocks: Sequence[TwinBlock],
    chunk: EditedChunk,
    source_texts: Mapping[str, str],
    fmt: TwinFormat,
    comment_policy: CommentPolicy,
    footnote_overrides: Mapping[int, str],
    newline_style: str,
) -> ReconcileUnit:
    """Handle a ``k -> 1`` paragraph merge when only blank-line whitespace separates them."""
    first = merged_blocks[0]
    edited_text = chunk_text_for_block(first, chunk)
    if any(b.kind != "paragraph" or b.file != first.file for b in merged_blocks):
        return conflict_unit(
            first,
            "structural_merge",
            "only adjacent paragraphs in the same file can be merged",
            edited_text,
        )
    source = source_texts[first.file]
    for prev_b, next_b in itertools.pairwise(merged_blocks):
        if source[prev_b.inner_end_offset : next_b.inner_start_offset].strip():
            return conflict_unit(
                first,
                "structural_merge",
                "cannot merge paragraphs separated by comments, figures or LaTeX commands",
                edited_text,
            )
    combined_raw = source[first.inner_start_offset : merged_blocks[-1].inner_end_offset]
    combined_orig = " ".join(b.twin_orig for b in merged_blocks)
    merged_block = _rebase_merged_blocks(merged_blocks, combined_raw, combined_orig)
    unit = reconcile_tier3(merged_block, edited_text, fmt, comment_policy, footnote_overrides)
    if newline_style == "\r\n" and unit.edits:
        adjusted = tuple(
            TextEdit(e.start, e.end, _apply_newline_style(e.replacement, newline_style))
            for e in unit.edits
        )
        return replace(unit, edits=adjusted)
    return unit


def _reconcile_delete(block: TwinBlock, source_texts: Mapping[str, str]) -> ReconcileUnit:
    """Allow deleting a plain prose paragraph; refuse deleting any LaTeX-bearing block."""
    if not block.syncable:
        return _unchanged_unit(block, "synthetic")
    if (
        block.kind != "paragraph"
        or block.slots
        or block.comments
        or block.anchors
        or block.fmt_spans
    ):
        return conflict_unit(
            block,
            "structural_deletion",
            "cannot delete block containing citations, refs, formatting, labels or comments",
            "",
        )
    src = source_texts[block.file]
    del_start = block.inner_start_offset
    del_end = block.inner_end_offset
    while del_end < len(src) and src[del_end] in " \t":
        del_end += 1
    for sep in ("\r\n\r\n", "\n\n", "\r\n", "\n"):
        if src.startswith(sep, del_end):
            del_end += len(sep)
            break
    return ReconcileUnit(
        TwinBlockSyncOutcome(
            block.id, 2, block.file, block.start_line, block.end_line, "deleted plain paragraph"
        ),
        block.file,
        (TextEdit(del_start, del_end, ""),),
    )


def _insert_conflict(
    block_id: str, file_path: str, line: int, reason: str, edited: str
) -> ReconcileUnit:
    """Build a Tier-4 conflict unit for an unsupported structural insertion."""
    return ReconcileUnit(
        TwinBlockSyncOutcome(
            block_id,
            4,
            file_path,
            line,
            line,
            f"Conflict (structural_insert): {reason}",
            conflict_code="structural_insert",
            twin_orig="",
            twin_edited=edited,
        ),
        file_path,
    )


def _reconcile_insert(
    chunk: EditedChunk,
    prev_block: TwinBlock | None,
    next_block: TwinBlock | None,
    insert_index: int,
    newline_style: str,
) -> ReconcileUnit:
    """Insert a new plain paragraph or list item between safe prose boundaries."""
    target = prev_block or next_block
    ref_file = target.file if target is not None else ""
    ref_line = target.end_line if target is not None else 1
    block_id = f"INS{insert_index:03d}"
    display_text = chunk.raw_text or chunk.body_text

    if prev_block is None or (next_block is not None and prev_block.file != next_block.file):
        return _insert_conflict(
            block_id,
            ref_file,
            ref_line,
            "insertion sits on an ambiguous or cross-file boundary",
            display_text,
        )
    if chunk.kind_hint in {"heading", "caption", "footnote"}:
        return _insert_conflict(
            block_id,
            prev_block.file,
            prev_block.end_line,
            f"inserting new {chunk.kind_hint} blocks is unsupported",
            display_text,
        )
    if chunk.kind_hint == "list_item":
        if prev_block.kind != "list_item":
            return _insert_conflict(
                block_id,
                prev_block.file,
                prev_block.end_line,
                "list item insertion requires an adjacent list item",
                display_text,
            )
        escaped = escape_for_latex(chunk.body_text)
        inserted = _apply_newline_style(f"\n  \\item {escaped}", newline_style)
        edit = TextEdit(prev_block.end_offset, prev_block.end_offset, inserted)
        note = "inserted list item"
    else:
        if prev_block.kind not in {"paragraph", "heading"} or prev_block.list_depth > 0:
            return _insert_conflict(
                block_id,
                prev_block.file,
                prev_block.end_line,
                f"cannot insert plain paragraph directly after {prev_block.kind!r}",
                display_text,
            )
        escaped = escape_for_latex(display_text)
        inserted = _apply_newline_style(f"\n\n{escaped}", newline_style)
        edit = TextEdit(prev_block.end_offset, prev_block.end_offset, inserted)
        note = "inserted plain paragraph"
    outcome = TwinBlockSyncOutcome(
        block_id, 2, prev_block.file, prev_block.end_line, prev_block.end_line, note
    )
    return ReconcileUnit(outcome, prev_block.file, (edit,), insertion_after=prev_block.id)


def _build_footnote_overrides(
    blocks: Sequence[TwinBlock],
    units: Sequence[ReconcileUnit],
    source_texts: Mapping[str, str],
) -> tuple[dict[str, dict[int, str]], dict[str, int]]:
    r"""Compute updated raw ``\footnote{...}`` strings when both host and footnote changed."""
    by_id = {block.id: block for block in blocks}
    overrides: dict[str, dict[int, str]] = {}
    fn_offset_by_id: dict[str, int] = {}
    for unit in units:
        blk = by_id.get(unit.outcome.block_id)
        if blk is None or blk.kind != "footnote" or not unit.edits:
            continue
        src = source_texts[blk.file]
        rel_edits = [
            TextEdit(e.start - blk.start_offset, e.end - blk.start_offset, e.replacement)
            for e in unit.edits
        ]
        updated_outer = apply_text_edits(src[blk.start_offset : blk.end_offset], rel_edits)
        overrides.setdefault(blk.file, {})[blk.start_offset] = updated_outer
        fn_offset_by_id[blk.id] = blk.start_offset
    return overrides, fn_offset_by_id


def _partition_duplicate_spans(
    units: Sequence[ReconcileUnit], active_indices: Sequence[int]
) -> tuple[set[int], set[int]]:
    """Compare complete edit sequences from distinct occurrences of a shared source span.

    An insertion after a block can share an offset with both its final word edit and
    subsequent insertions. Keep the word edit separate and preserve the order of the
    entire insertion run, even if some paragraphs are identical.
    """
    span_owners: dict[tuple[str, int, int, bool], dict[str, list[int]]] = {}
    for idx in active_indices:
        unit = units[idx]
        first_s = min(e.start for e in unit.edits)
        last_e = max(e.end for e in unit.edits)
        key = unit.file, first_s, last_e, unit.insertion_after is not None
        owner = unit.insertion_after or unit.outcome.block_id
        span_owners.setdefault(key, {}).setdefault(owner, []).append(idx)

    conflict_indices: set[int] = set()
    skip_duplicate_indices: set[int] = set()
    for owners in span_owners.values():
        if len(owners) <= 1:
            continue
        runs = list(owners.values())
        if len({tuple(units[idx].edits for idx in run) for run in runs}) == 1:
            skip_duplicate_indices.update(itertools.chain.from_iterable(runs[1:]))
        else:
            conflict_indices.update(itertools.chain.from_iterable(runs))
    return conflict_indices, skip_duplicate_indices


def _deduplicate_and_resolve_overlaps(
    units: list[ReconcileUnit],
    blocks: Sequence[TwinBlock],
    fn_offset_by_id: Mapping[str, int],
) -> tuple[list[ReconcileUnit], dict[str, list[TextEdit]]]:
    """Coalesce identical repeated-include edits and convert conflicting overlaps to Tier-4."""
    absorbed_by_file: dict[str, set[int]] = {}
    for unit in units:
        if unit.outcome.tier != 4 and unit.absorbed_footnote_offsets:
            absorbed_by_file.setdefault(unit.file, set()).update(unit.absorbed_footnote_offsets)

    active_indices = [
        idx
        for idx, unit in enumerate(units)
        if unit.outcome.tier != 4
        and unit.edits
        and fn_offset_by_id.get(unit.outcome.block_id) not in absorbed_by_file.get(unit.file, set())
    ]
    conflict_indices, skip_duplicate_indices = _partition_duplicate_spans(units, active_indices)

    by_id = {block.id: block for block in blocks}
    resolved_units = list(units)
    for conf_idx in conflict_indices:
        outcome = units[conf_idx].outcome
        block = by_id.get(outcome.block_id)
        conflict = replace(
            outcome,
            tier=4,
            note=(
                "Conflict (duplicate_include_conflict): "
                "repeated source inclusion received conflicting edits"
            ),
            conflict_code="duplicate_include_conflict",
            twin_orig=block.twin_orig if block else "",
            twin_edited="",
            remediation="Make the same edit in each occurrence or edit the shared .tex file.",
        )
        resolved_units[conf_idx] = ReconcileUnit(conflict, outcome.file)

    per_file: dict[str, list[TextEdit]] = {}
    for idx in active_indices:
        if idx not in conflict_indices and idx not in skip_duplicate_indices:
            per_file.setdefault(resolved_units[idx].file, []).extend(resolved_units[idx].edits)
    return resolved_units, per_file


def _collect_edits_by_file(
    units: list[ReconcileUnit],
    blocks: Sequence[TwinBlock],
    *,
    skip_conflicts: bool,
    fn_offset_by_id: Mapping[str, int],
) -> tuple[list[ReconcileUnit], dict[str, list[TextEdit]], bool]:
    """Gather non-overlapping per-file ``TextEdit`` lists from reconciled units."""
    resolved_units, per_file = _deduplicate_and_resolve_overlaps(units, blocks, fn_offset_by_id)
    has_conflicts = any(unit.outcome.tier == 4 for unit in resolved_units)
    if has_conflicts and not skip_conflicts:
        return resolved_units, {}, has_conflicts
    return resolved_units, per_file, has_conflicts


def _neighbor_block(
    ops: Sequence[AlignmentOp], op_idx: int, blocks: Sequence[TwinBlock], *, step: int
) -> TwinBlock | None:
    """Find the immediate non-deleted syncable neighbor block before or after ``op_idx``."""
    cursor = op_idx + step
    while 0 <= cursor < len(ops):
        op = ops[cursor]
        if op.kind == "insert":
            cursor += step
            continue
        if op.kind == "delete" or not op.block_indices:
            return None
        idx = op.block_indices[-1 if step < 0 else 0]
        return blocks[idx] if blocks[idx].syncable else None
    return None


def _host_footnote_map(
    fn_overrides_by_file: Mapping[str, Mapping[int, str]],
    file_path: str,
    inner_start: int,
    inner_end: int,
) -> dict[int, str]:
    """Build relative ``tex_start -> footnote`` overrides inside ``[inner_start, inner_end)``."""
    return {
        fn_off - inner_start: text
        for fn_off, text in fn_overrides_by_file.get(file_path, {}).items()
        if inner_start <= fn_off < inner_end
    }


def _reconcile_ops(
    ops: Sequence[AlignmentOp],
    blocks: Sequence[TwinBlock],
    chunks: Sequence[EditedChunk],
    source_texts: Mapping[str, str],
    manifest: TwinManifest,
    comment_policy: CommentPolicy,
) -> tuple[list[ReconcileUnit], dict[str, int], bool]:
    """Reconcile all alignment operations, resolving detached footnotes first."""
    macros = dict(manifest.options.macros)
    fn_units: dict[int, ReconcileUnit] = {}
    for op_idx, op in enumerate(ops):
        if op.kind == "match" and blocks[op.block_indices[0]].kind == "footnote":
            blk = blocks[op.block_indices[0]]
            body = chunk_text_for_block(blk, chunks[op.chunk_indices[0]])
            nl = manifest.source_files[blk.file].newline_style
            fn_units[op_idx] = _reconcile_single_block(
                blk, body, manifest.format, macros, comment_policy, {}, nl
            )
    fn_overrides_by_file, fn_offset_by_id = _build_footnote_overrides(
        blocks, list(fn_units.values()), source_texts
    )

    units: list[ReconcileUnit] = []
    insert_counter = 0
    item_inserted = False
    for op_idx, op in enumerate(ops):
        if op_idx in fn_units:
            units.append(fn_units[op_idx])
            continue
        if op.kind == "match":
            blk = blocks[op.block_indices[0]]
            host_fn_map = _host_footnote_map(
                fn_overrides_by_file, blk.file, blk.inner_start_offset, blk.inner_end_offset
            )
            body = chunk_text_for_block(blk, chunks[op.chunk_indices[0]])
            nl = manifest.source_files[blk.file].newline_style
            units.append(
                _reconcile_single_block(
                    blk, body, manifest.format, macros, comment_policy, host_fn_map, nl
                )
            )
        elif op.kind == "split":
            blk = blocks[op.block_indices[0]]
            host_fn_map = _host_footnote_map(
                fn_overrides_by_file, blk.file, blk.inner_start_offset, blk.inner_end_offset
            )
            split_chunks = [chunks[i] for i in op.chunk_indices]
            nl = manifest.source_files[blk.file].newline_style
            units.append(
                _reconcile_split(
                    blk, split_chunks, manifest.format, macros, comment_policy, host_fn_map, nl
                )
            )
        elif op.kind == "merge":
            merged_blocks = [blocks[i] for i in op.block_indices]
            merged_chunk = chunks[op.chunk_indices[0]]
            host_fn_map = _host_footnote_map(
                fn_overrides_by_file,
                merged_blocks[0].file,
                merged_blocks[0].inner_start_offset,
                merged_blocks[-1].inner_end_offset,
            )
            nl = manifest.source_files[merged_blocks[0].file].newline_style
            units.append(
                _reconcile_merge(
                    merged_blocks,
                    merged_chunk,
                    source_texts,
                    manifest.format,
                    comment_policy,
                    host_fn_map,
                    nl,
                )
            )
        elif op.kind == "delete":
            units.append(_reconcile_delete(blocks[op.block_indices[0]], source_texts))
        else:
            insert_counter += 1
            prev_b = _neighbor_block(ops, op_idx, blocks, step=-1)
            next_b = _neighbor_block(ops, op_idx, blocks, step=1)
            chunk = chunks[op.chunk_indices[0]]
            if chunk.kind_hint == "list_item":
                item_inserted = True
            nl = manifest.source_files[prev_b.file].newline_style if prev_b is not None else "\n"
            units.append(_reconcile_insert(chunk, prev_b, next_b, insert_counter, nl))
    return units, fn_offset_by_id, item_inserted


def plan_twin_sync(
    root: Path,
    manifest: TwinManifest,
    edited_twin_text: str,
    *,
    comment_policy: CommentPolicy = "conflict",
    skip_conflicts: bool = False,
) -> SyncPlan:
    """Plan and verify LaTeX patches from ``edited_twin_text`` against ``manifest``."""
    stale_files, source_texts = check_source_freshness(root, manifest)
    if stale_files:
        return SyncPlan(
            stale_files=tuple(stale_files),
            block_outcomes=(),
            file_patches=(),
            patched_texts={},
            verified_parse=False,
            verified_commands=False,
            verification_error=None,
            advisories=(),
        )
    _validate_blocks_against_sources(manifest, source_texts)

    chunks, parse_advisories = parse_edited_twin(edited_twin_text, manifest.format)
    ops = align_blocks(manifest.blocks, chunks)
    units, fn_offset_by_id, item_inserted = _reconcile_ops(
        ops, manifest.blocks, chunks, source_texts, manifest, comment_policy
    )
    units, edits_by_file, _ = _collect_edits_by_file(
        units, manifest.blocks, skip_conflicts=skip_conflicts, fn_offset_by_id=fn_offset_by_id
    )
    advisories = [*parse_advisories, *(u.advisory for u in units if u.advisory)]

    patched_texts: dict[str, str] = {}
    file_patches: list[TwinFilePatch] = []
    for rel, edits in sorted(edits_by_file.items()):
        original = source_texts[rel]
        try:
            updated = apply_text_edits(original, edits)
        except ValueError as error:
            raise PreparationError(f"Overlapping twin edits in {rel}: {error}") from error
        if updated != original:
            patched_texts[rel] = updated
            file_patches.append(
                TwinFilePatch(
                    file=rel,
                    edit_count=len(edits),
                    diff=unified_diff_text(rel, original, updated),
                )
            )

    has_tier3 = any(unit.outcome.tier == 3 for unit in units)
    if patched_texts:
        v_parse, v_cmds, v_err = verify_patched_sources(
            root,
            manifest.main_file,
            patched_texts,
            fmt=manifest.format,
            allow_item_delta=item_inserted,
            allow_inline_reorder=has_tier3,
            allow_comment_reorder=has_tier3 or comment_policy == "hoist",
        )
    else:
        v_parse, v_cmds, v_err = True, True, None

    return SyncPlan(
        stale_files=(),
        block_outcomes=tuple(unit.outcome for unit in units),
        file_patches=tuple(file_patches),
        patched_texts=patched_texts,
        verified_parse=v_parse,
        verified_commands=v_cmds,
        verification_error=v_err,
        advisories=tuple(advisories),
    )
