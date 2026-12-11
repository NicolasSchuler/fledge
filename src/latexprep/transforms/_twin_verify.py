r"""Post-patch verification of patched LaTeX sources in an independent snapshot.

Private helper for ``transforms.twin_sync``: stages an independent symlink-free snapshot of
the baseline manuscript plus patched texts, re-runs ``AnalysedSource`` parsing, verifies
masked brace balance, and checks that structural and protected command streams remain intact.
"""

from __future__ import annotations

import tempfile
from collections import Counter
from collections.abc import Mapping
from pathlib import Path

from ..core.file_safety import read_regular_file
from ..core.text_edits import with_bom
from ..core.twin_model import TwinFormat
from ..tex.analysed_source import AnalysedSource
from ..tex.literal_text import RANGE_REFERENCE_COMMANDS
from ..tex.source_loading import MAX_SOURCE_BYTES, ParsedSource
from ..tex.tex_commands import MULTICITE_COMMANDS, PRINTED_CITATION_COMMANDS, with_capitalized_forms

_FMT_COMMANDS = frozenset({"emph", "textbf", "textit", "textsl"})
_KEY_CHECKED_COMMANDS = (
    with_capitalized_forms(PRINTED_CITATION_COMMANDS | MULTICITE_COMMANDS)
    | RANGE_REFERENCE_COMMANDS
    | frozenset(
        {"ref", "eqref", "cref", "Cref", "autoref", "pageref", "label", "url", "href", "texttt"}
    )
)
_STRUCTURAL_COMMANDS = frozenset(
    "documentclass begin end part chapter section subsection subsubsection paragraph "
    "subparagraph title author maketitle caption captionof subcaption label input include "
    "import subfile bibliography bibliographystyle addbibresource printbibliography".split()
)
_PROSE_ESCAPE_COMMANDS = frozenset(
    {
        "%",
        "&",
        "$",
        "#",
        "_",
        "{",
        "}",
        ",",
        ";",
        ":",
        " ",
        "-",
        "/",
        "quad",
        "qquad",
        "enspace",
        "thinspace",
        "medspace",
        "thickspace",
        "allowbreak",
        "ignorespaces",
        "textbackslash",
        "textasciitilde",
        "textasciicircum",
        "ldots",
        "dots",
        "textellipsis",
    }
)


def _protected_command_signature(
    analysis: AnalysedSource, *, allow_fmt_changes: bool, allow_item_delta: bool
) -> tuple[list[tuple[str, tuple[str, ...]]], list[tuple[str, tuple[str, ...]]]]:
    """Extract ordered protected command signatures plus structural-only sequence."""
    assert analysis.expanded is not None
    full_sig: list[tuple[str, tuple[str, ...]]] = []
    struct_sig: list[tuple[str, tuple[str, ...]]] = []
    for cmd in analysis.expanded.commands:
        if cmd.name in _PROSE_ESCAPE_COMMANDS:
            continue
        if allow_fmt_changes and cmd.name in _FMT_COMMANDS:
            continue
        if allow_item_delta and cmd.name == "item":
            continue
        if cmd.name in _KEY_CHECKED_COMMANDS:
            args = tuple(arg.value.strip() for arg in cmd.arguments)
        elif cmd.name in {"begin", "end"}:
            args = tuple(arg.value.strip() for arg in cmd.arguments[:1])
        else:
            args = ()
        entry = (cmd.name, args)
        full_sig.append(entry)
        if cmd.name in _STRUCTURAL_COMMANDS:
            struct_sig.append(entry)
    return full_sig, struct_sig


def _masked_brace_imbalance(masked_text: str) -> str | None:
    """Return an error string if unescaped ``{``/``}`` braces in ``masked_text`` mismatch."""
    depth = 0
    idx = 0
    size = len(masked_text)
    while idx < size:
        ch = masked_text[idx]
        if ch == "\\" and idx + 1 < size:
            idx += 2
            continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth < 0:
                return "stray closing '}' brace"
        idx += 1
    if depth != 0:
        return f"unclosed '{{' brace(s) (depth={depth})"
    return None


def _stage_verification_snapshot(
    before: AnalysedSource,
    staged: Path,
    patched_texts: Mapping[str, str],
) -> None:
    """Populate ``staged`` as an independent, symlink-free snapshot with ``patched_texts``."""
    for rel, src_path in before.graph.files.items():
        target = staged / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        if rel in patched_texts:
            parsed = before.graph.sources.get(rel)
            bom = parsed.bom if parsed is not None else False
            target.write_bytes(with_bom(patched_texts[rel], bom=bom).encode("utf-8"))
        elif rel in before.graph.sources:
            parsed = before.graph.sources[rel]
            if not parsed.foreign:
                target.write_bytes(parsed.encode())
            elif not src_path.is_symlink() and src_path.is_file():
                target.write_bytes(
                    read_regular_file(src_path, MAX_SOURCE_BYTES, root=before.root.resolve())
                )
        elif not src_path.is_symlink() and src_path.is_file():
            target.write_bytes(b"")
    for rel, content in patched_texts.items():
        if rel not in before.graph.files:
            target = staged / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")


def _protected_regions(
    source: ParsedSource,
    *,
    allow_inline_reorder: bool,
    allow_comment_reorder: bool = False,
) -> tuple[list[str], Counter[str]]:
    """Keep comment and literal bytes in order, allowing only movable inline slots to reorder.

    Args:
        source: One UTF-8 source whose original line endings and lexical offsets are intact.
        allow_inline_reorder: Whether a block rewrite can move an inline literal with its prose.
        allow_comment_reorder: Whether comments may reorder (e.g. hoisted comments or comments
            inside reordered Tier-3 slots) while retaining exact text and multiplicity.

    Returns:
        The fixed regions in source order and the exact multiplicities of movable regions.
    """
    fixed: list[str] = []
    movable: Counter[str] = Counter()
    for region in source.regions:
        raw = source.text[region.start : region.end]
        if (
            allow_inline_reorder
            and region.kind == "literal"
            and not region.is_environment(source.text)
        ) or (allow_comment_reorder and region.kind == "comment"):
            movable[raw] += 1
        else:
            fixed.append(raw)
    return fixed, movable


def _check_protected_regions(
    before: AnalysedSource,
    after: AnalysedSource,
    patched_texts: Mapping[str, str],
    *,
    allow_inline_reorder: bool,
    allow_comment_reorder: bool = False,
) -> str | None:
    """Verify every patched source retained its masked comments and literals."""
    for rel in sorted(patched_texts):
        original = before.graph.sources.get(rel)
        updated = after.graph.sources.get(rel)
        if original is None or updated is None or original.foreign or updated.foreign:
            return f"Could not verify protected regions in {rel!r}."
        if _protected_regions(
            original,
            allow_inline_reorder=allow_inline_reorder,
            allow_comment_reorder=allow_comment_reorder,
        ) != _protected_regions(
            updated,
            allow_inline_reorder=allow_inline_reorder,
            allow_comment_reorder=allow_comment_reorder,
        ):
            return f"Protected comments or literal text changed in {rel!r}."
    return None


def _check_brace_balance(
    before: AnalysedSource, after: AnalysedSource, patched_texts: Mapping[str, str]
) -> str | None:
    """Verify no patched file introduced a new brace imbalance."""
    for rel in sorted(patched_texts):
        after_src = after.graph.sources.get(rel)
        before_src = before.graph.sources.get(rel)
        if after_src is None:
            continue
        after_err = _masked_brace_imbalance(after_src.masked)
        before_err = _masked_brace_imbalance(before_src.masked) if before_src is not None else None
        if after_err is not None and before_err is None:
            return f"Patched file {rel!r} introduced {after_err}."
    return None


def verify_patched_sources(
    root: Path,
    main_file: str,
    patched_texts: Mapping[str, str],
    *,
    fmt: TwinFormat,
    allow_item_delta: bool = False,
    allow_inline_reorder: bool = False,
    allow_comment_reorder: bool = False,
) -> tuple[bool, bool, str | None]:
    """Verify patched sources parse cleanly and keep protected commands and braces intact."""
    before = AnalysedSource(root, main_file)
    if before.expanded is None:
        return False, False, "Could not analyse baseline manuscript before verification."

    with tempfile.TemporaryDirectory(prefix="fledge-twin-verify-") as tmp:
        staged = Path(tmp)
        _stage_verification_snapshot(before, staged, patched_texts)

        after = AnalysedSource(staged, main_file)
        if after.expanded is None or after.expanded.parse_limit_exceeded:
            return False, False, "Patched manuscript failed TeX parsing or exceeded parse limit."
        if (brace_err := _check_brace_balance(before, after, patched_texts)) is not None:
            return False, False, brace_err
        new_uncertainties = set(after.expanded.graph_uncertainty) - set(
            before.expanded.graph_uncertainty
        )
        if new_uncertainties:
            return False, False, "Patched manuscript introduced source-graph uncertainty."
        region_error = _check_protected_regions(
            before,
            after,
            patched_texts,
            allow_inline_reorder=allow_inline_reorder,
            allow_comment_reorder=allow_comment_reorder,
        )
        if region_error is not None:
            return True, False, region_error

        allow_fmt = fmt == "md"
        before_full, before_struct = _protected_command_signature(
            before, allow_fmt_changes=allow_fmt, allow_item_delta=allow_item_delta
        )
        after_full, after_struct = _protected_command_signature(
            after, allow_fmt_changes=allow_fmt, allow_item_delta=allow_item_delta
        )
        if before_struct != after_struct:
            return (
                True,
                False,
                f"Structural LaTeX command order changed "
                f"({len(before_struct)} -> {len(after_struct)}).",
            )
        same_cmds = (
            Counter(before_full) == Counter(after_full)
            if allow_inline_reorder
            else before_full == after_full
        )
        if not same_cmds:
            return (
                True,
                False,
                f"Protected LaTeX command stream changed "
                f"({len(before_full)} -> {len(after_full)}).",
            )
    return True, True, None
