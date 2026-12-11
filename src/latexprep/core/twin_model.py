"""Versioned domain models, manifest JSON serialization and sync report records for prose twins.

Owns the pure data structures shared across TeX segmentation/projection, twin export/sync
transformations, workflow orchestration and CLI reporting. Keeps serialization bounded and
validates every project-relative file path before a manifest is trusted.
"""

from __future__ import annotations

import hashlib
import json
import unicodedata
from dataclasses import dataclass
from typing import Literal

from ._twin_reports import (
    TWIN_REPORT_SCHEMA_VERSION as TWIN_REPORT_SCHEMA_VERSION,
)
from ._twin_reports import (
    TwinBlockSyncOutcome as TwinBlockSyncOutcome,
)
from ._twin_reports import (
    TwinExportReport as TwinExportReport,
)
from ._twin_reports import (
    TwinFilePatch as TwinFilePatch,
)
from ._twin_reports import (
    TwinFormat as TwinFormat,
)
from ._twin_reports import (
    TwinSkippedSummary as TwinSkippedSummary,
)
from ._twin_reports import (
    TwinStatusReport as TwinStatusReport,
)
from ._twin_reports import (
    TwinSyncReport as TwinSyncReport,
)
from .errors import PreparationError
from .limits import MIB
from .path_safety import is_relative_posix_path

TWIN_MANIFEST_SCHEMA_VERSION = 1
TWIN_SIDECAR_DIR = ".fledge-twin"
TWIN_ACTIVE_POINTER = "active.json"
TWIN_BACKUP_DIR = "backups"
MAX_TWIN_MANIFEST_BYTES = 64 * MIB

CommentPolicy = Literal["conflict", "hoist"]
TwinBlockKind = Literal[
    "title",
    "abstract_header",
    "heading",
    "paragraph",
    "list_item",
    "caption",
    "footnote",
]
TwinSlotKind = Literal[
    "cite",
    "ref",
    "cref",
    "code",
    "url",
    "href",
    "math",
    "macro",
    "accent",
    "footnote_anchor",
    "opaque",
]
CharOriginKind = Literal[
    "plain",
    "ws",
    "esc",
    "fmt_inner",
    "fmt_delim",
    "slot",
    "slot_tie",
]


def sha256_bytes(data: bytes) -> str:
    """Return the lowercase hexadecimal SHA-256 digest of ``data``."""
    return hashlib.sha256(data).hexdigest()


def sha256_text(text: str) -> str:
    """Return the lowercase hexadecimal SHA-256 digest of UTF-8 encoded ``text``."""
    return sha256_bytes(text.encode("utf-8"))


def normalize_for_match(text: str) -> str:
    """Normalize ``text`` for resilient paragraph anchoring (NFC, collapsed whitespace)."""
    nfc = unicodedata.normalize("NFC", text)
    return " ".join(nfc.split())


def _require_mapping(value: object, context: str) -> dict[str, object]:
    """Return ``value`` as a string-keyed dict or raise :class:`PreparationError`."""
    if not isinstance(value, dict):
        raise PreparationError(f"Twin manifest {context} must be a JSON object.")
    return {str(key): item for key, item in value.items()}


def _require_list(value: object, context: str) -> list[object]:
    """Return ``value`` as a list or raise :class:`PreparationError`."""
    if not isinstance(value, list):
        raise PreparationError(f"Twin manifest {context} must be a JSON list.")
    return value


def _require_str(data: dict[str, object], key: str, context: str) -> str:
    """Read a required string field from ``data``."""
    value = data.get(key)
    if not isinstance(value, str):
        raise PreparationError(f"Twin manifest {context}.{key} must be a string.")
    return value


def _opt_str(data: dict[str, object], key: str, context: str) -> str | None:
    """Read an optional string field from ``data``."""
    value = data.get(key)
    if value is None:
        return None
    if not isinstance(value, str):
        raise PreparationError(f"Twin manifest {context}.{key} must be a string or null.")
    return value


def _require_int(data: dict[str, object], key: str, context: str) -> int:
    """Read a required non-boolean integer field from ``data``."""
    value = data.get(key)
    if isinstance(value, bool) or not isinstance(value, int):
        raise PreparationError(f"Twin manifest {context}.{key} must be an integer.")
    return value


def _opt_int(data: dict[str, object], key: str, context: str) -> int | None:
    """Read an optional non-boolean integer field from ``data``."""
    value = data.get(key)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise PreparationError(f"Twin manifest {context}.{key} must be an integer or null.")
    return value


def _require_bool(data: dict[str, object], key: str, context: str) -> bool:
    """Read a required boolean field from ``data``."""
    value = data.get(key)
    if not isinstance(value, bool):
        raise PreparationError(f"Twin manifest {context}.{key} must be a boolean.")
    return value


_VALID_BLOCK_KINDS = frozenset(
    {"title", "abstract_header", "heading", "paragraph", "list_item", "caption", "footnote"}
)
_VALID_SLOT_KINDS = frozenset(
    {
        "cite",
        "ref",
        "cref",
        "code",
        "url",
        "href",
        "math",
        "macro",
        "accent",
        "footnote_anchor",
        "opaque",
    }
)
_VALID_NEWLINE_STYLES = frozenset({"\n", "\r\n"})


def _require_rel_path(value: str, context: str) -> str:
    """Ensure ``value`` is a normalized, relative POSIX path inside the project."""
    if not is_relative_posix_path(value, normalized=True, characters="no_controls"):
        raise PreparationError(f"Twin manifest {context} contains an unsafe path: {value!r}")
    return value


def _require_no_controls(value: str, context: str) -> str:
    """Ensure ``value`` contains no ASCII control characters (including NUL or newlines)."""
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
        raise PreparationError(f"Twin manifest {context} contains control characters.")
    return value


def _require_non_negative(value: int, key: str, context: str) -> int:
    """Ensure integer field ``key`` is non-negative."""
    if value < 0:
        raise PreparationError(f"Twin manifest {context}.{key} must be non-negative.")
    return value


def _require_span(
    start: int, end: int, label: str, context: str, *, upper: int | None = None
) -> None:
    """Ensure ``0 <= start <= end`` (and ``end <= upper`` when bounded)."""
    if start < 0 or end < start or (upper is not None and end > upper):
        raise PreparationError(
            f"Twin manifest {context} has invalid {label} span [{start}, {end}]."
        )


@dataclass(frozen=True, slots=True)
class CharOrigin:
    """Provenance of one character in projected twin text back to its raw LaTeX slice."""

    kind: CharOriginKind
    tex_start: int
    tex_end: int
    slot_id: int | None = None
    fmt_group: int | None = None


@dataclass(frozen=True, slots=True)
class TwinSlot:
    """One atomic non-prose LaTeX token projected into a block's twin text."""

    slot_id: int
    kind: TwinSlotKind
    raw_tex: str
    token: str
    lead_tie: bool
    context_before: str
    context_after: str
    twin_start: int
    twin_end: int
    tex_start: int
    tex_end: int
    href_url: str | None = None

    def to_dict(self) -> dict[str, object]:
        """Return a JSON-serializable dictionary for this slot."""
        data: dict[str, object] = {
            "slot_id": self.slot_id,
            "kind": self.kind,
            "raw_tex": self.raw_tex,
            "token": self.token,
            "lead_tie": self.lead_tie,
            "context_before": self.context_before,
            "context_after": self.context_after,
            "twin_start": self.twin_start,
            "twin_end": self.twin_end,
            "tex_start": self.tex_start,
            "tex_end": self.tex_end,
        }
        if self.href_url is not None:
            data["href_url"] = self.href_url
        return data

    @classmethod
    def from_dict(cls, raw: object, context: str) -> TwinSlot:
        """Deserialize and validate one slot from a manifest mapping."""
        data = _require_mapping(raw, context)
        kind = _require_str(data, "kind", context)
        if kind not in _VALID_SLOT_KINDS:
            raise PreparationError(f"Twin manifest {context}.kind is unsupported: {kind!r}")
        slot_id = _require_non_negative(_require_int(data, "slot_id", context), "slot_id", context)
        twin_start = _require_int(data, "twin_start", context)
        twin_end = _require_int(data, "twin_end", context)
        tex_start = _require_int(data, "tex_start", context)
        tex_end = _require_int(data, "tex_end", context)
        _require_span(twin_start, twin_end, "twin", context)
        _require_span(tex_start, tex_end, "tex", context)
        return cls(
            slot_id=slot_id,
            kind=kind,  # type: ignore[arg-type]
            raw_tex=_require_str(data, "raw_tex", context),
            token=_require_str(data, "token", context),
            lead_tie=_require_bool(data, "lead_tie", context),
            context_before=_require_str(data, "context_before", context),
            context_after=_require_str(data, "context_after", context),
            twin_start=twin_start,
            twin_end=twin_end,
            tex_start=tex_start,
            tex_end=tex_end,
            href_url=_opt_str(data, "href_url", context),
        )


@dataclass(frozen=True, slots=True)
class TwinFormatSpan:
    r"""One inline formatting wrapper (such as ``\emph`` or ``\textbf``) inside a block."""

    fmt_group: int
    command: str
    twin_start: int
    twin_end: int
    tex_start: int
    tex_end: int

    def to_dict(self) -> dict[str, object]:
        """Return a JSON-serializable dictionary for this formatting span."""
        return {
            "fmt_group": self.fmt_group,
            "command": self.command,
            "twin_start": self.twin_start,
            "twin_end": self.twin_end,
            "tex_start": self.tex_start,
            "tex_end": self.tex_end,
        }

    @classmethod
    def from_dict(cls, raw: object, context: str) -> TwinFormatSpan:
        """Deserialize one formatting span from a manifest mapping."""
        data = _require_mapping(raw, context)
        fmt_group = _require_non_negative(
            _require_int(data, "fmt_group", context), "fmt_group", context
        )
        command = _require_str(data, "command", context)
        if not command:
            raise PreparationError(f"Twin manifest {context}.command must not be empty.")
        twin_start = _require_int(data, "twin_start", context)
        twin_end = _require_int(data, "twin_end", context)
        tex_start = _require_int(data, "tex_start", context)
        tex_end = _require_int(data, "tex_end", context)
        _require_span(twin_start, twin_end, "twin", context)
        _require_span(tex_start, tex_end, "tex", context)
        return cls(
            fmt_group=fmt_group,
            command=command,
            twin_start=twin_start,
            twin_end=twin_end,
            tex_start=tex_start,
            tex_end=tex_end,
        )


@dataclass(frozen=True, slots=True)
class TwinCommentAnchor:
    """One inline TeX comment omitted from twin text and anchored to ``raw_tex``."""

    tex_start: int
    tex_end: int
    raw_comment: str
    is_directive: bool
    twin_pos: int

    def to_dict(self) -> dict[str, object]:
        """Return a JSON-serializable dictionary for this comment anchor."""
        return {
            "tex_start": self.tex_start,
            "tex_end": self.tex_end,
            "raw_comment": self.raw_comment,
            "is_directive": self.is_directive,
            "twin_pos": self.twin_pos,
        }

    @classmethod
    def from_dict(cls, raw: object, context: str) -> TwinCommentAnchor:
        """Deserialize one comment anchor from a manifest mapping."""
        data = _require_mapping(raw, context)
        tex_start = _require_int(data, "tex_start", context)
        tex_end = _require_int(data, "tex_end", context)
        _require_span(tex_start, tex_end, "tex", context)
        twin_pos = _require_non_negative(
            _require_int(data, "twin_pos", context), "twin_pos", context
        )
        return cls(
            tex_start=tex_start,
            tex_end=tex_end,
            raw_comment=_require_str(data, "raw_comment", context),
            is_directive=_require_bool(data, "is_directive", context),
            twin_pos=twin_pos,
        )


@dataclass(frozen=True, slots=True)
class TwinAnchor:
    r"""One zero-width LaTeX anchor (such as ``\label{...}``) stripped from twin text."""

    kind: str
    raw_tex: str
    tex_start: int
    tex_end: int
    twin_pos: int

    def to_dict(self) -> dict[str, object]:
        """Return a JSON-serializable dictionary for this anchor."""
        return {
            "kind": self.kind,
            "raw_tex": self.raw_tex,
            "tex_start": self.tex_start,
            "tex_end": self.tex_end,
            "twin_pos": self.twin_pos,
        }

    @classmethod
    def from_dict(cls, raw: object, context: str) -> TwinAnchor:
        """Deserialize one anchor from a manifest mapping."""
        data = _require_mapping(raw, context)
        kind = _require_str(data, "kind", context)
        if not kind:
            raise PreparationError(f"Twin manifest {context}.kind must not be empty.")
        tex_start = _require_int(data, "tex_start", context)
        tex_end = _require_int(data, "tex_end", context)
        _require_span(tex_start, tex_end, "tex", context)
        twin_pos = _require_non_negative(
            _require_int(data, "twin_pos", context), "twin_pos", context
        )
        return cls(
            kind=kind,
            raw_tex=_require_str(data, "raw_tex", context),
            tex_start=tex_start,
            tex_end=tex_end,
            twin_pos=twin_pos,
        )


@dataclass(frozen=True, slots=True)
class TwinBlock:
    """One editable or structural unit of a projected LaTeX manuscript."""

    id: str
    kind: TwinBlockKind
    syncable: bool
    non_syncable_reason: str | None
    file: str
    start_offset: int
    end_offset: int
    inner_start_offset: int
    inner_end_offset: int
    start_line: int
    end_line: int
    heading_level: int | None
    list_kind: str | None
    list_depth: int
    render_prefix: str
    render_suffix: str
    sentence_per_line: bool
    twin_orig: str
    twin_norm_hash: str
    raw_tex: str
    raw_tex_sha256: str
    slots: tuple[TwinSlot, ...] = ()
    fmt_spans: tuple[TwinFormatSpan, ...] = ()
    comments: tuple[TwinCommentAnchor, ...] = ()
    anchors: tuple[TwinAnchor, ...] = ()

    def to_dict(self) -> dict[str, object]:
        """Return a JSON-serializable dictionary for this block."""
        return {
            "id": self.id,
            "kind": self.kind,
            "syncable": self.syncable,
            "non_syncable_reason": self.non_syncable_reason,
            "file": self.file,
            "start_offset": self.start_offset,
            "end_offset": self.end_offset,
            "inner_start_offset": self.inner_start_offset,
            "inner_end_offset": self.inner_end_offset,
            "start_line": self.start_line,
            "end_line": self.end_line,
            "heading_level": self.heading_level,
            "list_kind": self.list_kind,
            "list_depth": self.list_depth,
            "render_prefix": self.render_prefix,
            "render_suffix": self.render_suffix,
            "sentence_per_line": self.sentence_per_line,
            "twin_orig": self.twin_orig,
            "twin_norm_hash": self.twin_norm_hash,
            "raw_tex": self.raw_tex,
            "raw_tex_sha256": self.raw_tex_sha256,
            "slots": [slot.to_dict() for slot in self.slots],
            "fmt_spans": [span.to_dict() for span in self.fmt_spans],
            "comments": [comment.to_dict() for comment in self.comments],
            "anchors": [anchor.to_dict() for anchor in self.anchors],
        }

    @classmethod
    def from_dict(cls, raw: object, context: str) -> TwinBlock:
        """Deserialize and validate one block from a manifest mapping."""
        data = _require_mapping(raw, context)
        block_id = _require_no_controls(_require_str(data, "id", context), f"{context}.id")
        if not block_id:
            raise PreparationError(f"Twin manifest {context}.id must not be empty.")
        kind = _require_str(data, "kind", context)
        if kind not in _VALID_BLOCK_KINDS:
            raise PreparationError(f"Twin manifest {context}.kind is unsupported: {kind!r}")
        file_path = _require_rel_path(_require_str(data, "file", context), f"{context}.file")
        slots = tuple(
            TwinSlot.from_dict(item, f"{context}.slots[{idx}]")
            for idx, item in enumerate(_require_list(data.get("slots", []), f"{context}.slots"))
        )
        fmt_spans = tuple(
            TwinFormatSpan.from_dict(item, f"{context}.fmt_spans[{idx}]")
            for idx, item in enumerate(
                _require_list(data.get("fmt_spans", []), f"{context}.fmt_spans")
            )
        )
        comments = tuple(
            TwinCommentAnchor.from_dict(item, f"{context}.comments[{idx}]")
            for idx, item in enumerate(
                _require_list(data.get("comments", []), f"{context}.comments")
            )
        )
        anchors = tuple(
            TwinAnchor.from_dict(item, f"{context}.anchors[{idx}]")
            for idx, item in enumerate(_require_list(data.get("anchors", []), f"{context}.anchors"))
        )
        block = cls(
            id=block_id,
            kind=kind,  # type: ignore[arg-type]
            syncable=_require_bool(data, "syncable", context),
            non_syncable_reason=_opt_str(data, "non_syncable_reason", context),
            file=file_path,
            start_offset=_require_int(data, "start_offset", context),
            end_offset=_require_int(data, "end_offset", context),
            inner_start_offset=_require_int(data, "inner_start_offset", context),
            inner_end_offset=_require_int(data, "inner_end_offset", context),
            start_line=_require_int(data, "start_line", context),
            end_line=_require_int(data, "end_line", context),
            heading_level=_opt_int(data, "heading_level", context),
            list_kind=_opt_str(data, "list_kind", context),
            list_depth=_require_non_negative(
                _require_int(data, "list_depth", context), "list_depth", context
            ),
            render_prefix=_require_str(data, "render_prefix", context),
            render_suffix=_require_str(data, "render_suffix", context),
            sentence_per_line=_require_bool(data, "sentence_per_line", context),
            twin_orig=_require_str(data, "twin_orig", context),
            twin_norm_hash=_require_str(data, "twin_norm_hash", context),
            raw_tex=_require_str(data, "raw_tex", context),
            raw_tex_sha256=_require_str(data, "raw_tex_sha256", context),
            slots=slots,
            fmt_spans=fmt_spans,
            comments=comments,
            anchors=anchors,
        )
        _validate_block_invariants(block, context)
        return block


def _validate_block_children(block: TwinBlock, context: str) -> None:
    """Validate slot, formatting, comment and anchor spans within ``block``."""
    twin_len = len(block.twin_orig)
    raw_len = len(block.raw_tex)
    outer_rel_end = block.end_offset - block.inner_start_offset
    for idx, slot in enumerate(block.slots):
        _require_span(
            slot.twin_start, slot.twin_end, "twin", f"{context}.slots[{idx}]", upper=twin_len
        )
        _require_span(slot.tex_start, slot.tex_end, "tex", f"{context}.slots[{idx}]", upper=raw_len)
        if block.raw_tex[slot.tex_start : slot.tex_end] != slot.raw_tex:
            raise PreparationError(
                f"Twin manifest {context}.slots[{idx}] raw_tex mismatches block."
            )
    for idx, span in enumerate(block.fmt_spans):
        _require_span(
            span.twin_start, span.twin_end, "twin", f"{context}.fmt_spans[{idx}]", upper=twin_len
        )
        _require_span(
            span.tex_start, span.tex_end, "tex", f"{context}.fmt_spans[{idx}]", upper=raw_len
        )
    for idx, comment in enumerate(block.comments):
        _require_span(
            comment.tex_start, comment.tex_end, "tex", f"{context}.comments[{idx}]", upper=raw_len
        )
        if comment.twin_pos > twin_len:
            raise PreparationError(
                f"Twin manifest {context}.comments[{idx}] twin_pos out of bounds."
            )
    for idx, anchor in enumerate(block.anchors):
        if anchor.twin_pos > twin_len:
            raise PreparationError(
                f"Twin manifest {context}.anchors[{idx}] twin_pos out of bounds."
            )
        _require_span(
            anchor.tex_start,
            anchor.tex_end,
            "tex",
            f"{context}.anchors[{idx}]",
            upper=outer_rel_end,
        )


def _validate_block_invariants(block: TwinBlock, context: str) -> None:
    """Validate offset ordering, line numbers and raw-text integrity on ``block``."""
    if block.start_line < 1 or block.end_line < block.start_line:
        raise PreparationError(f"Twin manifest {context} has invalid line range.")
    if not (
        0
        <= block.start_offset
        <= block.inner_start_offset
        <= block.inner_end_offset
        <= block.end_offset
    ):
        raise PreparationError(f"Twin manifest {context} has invalid offset ordering.")
    if not block.syncable:
        return
    if len(block.raw_tex) != block.inner_end_offset - block.inner_start_offset:
        raise PreparationError(f"Twin manifest {context}.raw_tex length mismatches inner offsets.")
    if sha256_text(block.raw_tex) != block.raw_tex_sha256:
        raise PreparationError(f"Twin manifest {context}.raw_tex_sha256 does not match raw_tex.")
    _validate_block_children(block, context)


@dataclass(frozen=True, slots=True)
class TwinSourceFile:
    """Recorded digest and encoding metadata for one LaTeX source file at export time."""

    sha256: str
    size_bytes: int
    bom: bool
    newline_style: str

    def to_dict(self) -> dict[str, object]:
        """Return a JSON-serializable dictionary for this source file record."""
        return {
            "sha256": self.sha256,
            "size_bytes": self.size_bytes,
            "bom": self.bom,
            "newline_style": self.newline_style,
        }

    @classmethod
    def from_dict(cls, raw: object, context: str) -> TwinSourceFile:
        """Deserialize one source file record from a manifest mapping."""
        data = _require_mapping(raw, context)
        newline_style = _require_str(data, "newline_style", context)
        if newline_style not in _VALID_NEWLINE_STYLES:
            raise PreparationError(
                f"Twin manifest {context}.newline_style is unsupported: {newline_style!r}"
            )
        return cls(
            sha256=_require_str(data, "sha256", context),
            size_bytes=_require_non_negative(
                _require_int(data, "size_bytes", context), "size_bytes", context
            ),
            bom=_require_bool(data, "bom", context),
            newline_style=newline_style,
        )


@dataclass(frozen=True, slots=True)
class TwinExportOptions:
    """User-selected export options stored in the manifest for deterministic re-projection."""

    format: TwinFormat = "txt"
    aux_used: str | None = None
    aux_sha256: str | None = None
    include_captions: bool = True
    include_footnotes: bool = True
    include_headings: bool = True
    include_lists: bool = True
    macros: tuple[tuple[str, str], ...] = ()
    aux_labels: tuple[tuple[str, str], ...] = ()
    aux_label_families: tuple[tuple[str, str], ...] = ()
    aux_label_pages: tuple[tuple[str, str], ...] = ()
    aux_bibcites: tuple[tuple[str, str], ...] = ()

    def to_dict(self) -> dict[str, object]:
        """Return a JSON-serializable dictionary of export options."""
        data: dict[str, object] = {
            "format": self.format,
            "aux_used": self.aux_used,
            "aux_sha256": self.aux_sha256,
            "include_captions": self.include_captions,
            "include_footnotes": self.include_footnotes,
            "include_headings": self.include_headings,
            "include_lists": self.include_lists,
            "macros": dict(self.macros),
        }
        if self.aux_labels:
            data["aux_labels"] = dict(self.aux_labels)
        if self.aux_label_families:
            data["aux_label_families"] = dict(self.aux_label_families)
        if self.aux_label_pages:
            data["aux_label_pages"] = dict(self.aux_label_pages)
        if self.aux_bibcites:
            data["aux_bibcites"] = dict(self.aux_bibcites)
        return data

    @classmethod
    def from_dict(cls, raw: object, context: str) -> TwinExportOptions:
        """Deserialize export options from a manifest mapping."""
        data = _require_mapping(raw, context)
        fmt = _require_str(data, "format", context)
        if fmt not in {"txt", "md"}:
            raise PreparationError(f"Unsupported twin format in manifest: {fmt!r}")
        macros = _read_str_pairs(data.get("macros", {}), f"{context}.macros")
        aux_used = _opt_str(data, "aux_used", context)
        if aux_used is not None:
            _require_no_controls(aux_used, f"{context}.aux_used")
        return cls(
            format=fmt,  # type: ignore[arg-type]
            aux_used=aux_used,
            aux_sha256=_opt_str(data, "aux_sha256", context),
            include_captions=_require_bool(data, "include_captions", context),
            include_footnotes=_require_bool(data, "include_footnotes", context),
            include_headings=_require_bool(data, "include_headings", context),
            include_lists=_require_bool(data, "include_lists", context),
            macros=macros,
            aux_labels=_read_str_pairs(data.get("aux_labels", {}), f"{context}.aux_labels"),
            aux_label_families=_read_str_pairs(
                data.get("aux_label_families", {}), f"{context}.aux_label_families"
            ),
            aux_label_pages=_read_str_pairs(
                data.get("aux_label_pages", {}), f"{context}.aux_label_pages"
            ),
            aux_bibcites=_read_str_pairs(data.get("aux_bibcites", {}), f"{context}.aux_bibcites"),
        )


def _read_str_pairs(raw: object, context: str) -> tuple[tuple[str, str], ...]:
    """Read a JSON object mapping string keys to string values as sorted pairs."""
    mapping = _require_mapping(raw, context)
    return tuple((key, val) for key, val in sorted(mapping.items()) if isinstance(val, str))


@dataclass(frozen=True, slots=True)
class TwinManifest:
    """Sidecar manifest binding an exported prose twin to its exact LaTeX source spans."""

    schema_version: int
    tool_version: str
    created_at: str
    source_root: str
    main_file: str
    twin_path: str
    twin_sha256: str
    format: TwinFormat
    options: TwinExportOptions
    source_files: dict[str, TwinSourceFile]
    skipped_summary: TwinSkippedSummary
    blocks: tuple[TwinBlock, ...]

    def to_dict(self) -> dict[str, object]:
        """Return a JSON-serializable dictionary of the full manifest."""
        return {
            "schema_version": self.schema_version,
            "tool_version": self.tool_version,
            "created_at": self.created_at,
            "source_root": self.source_root,
            "main_file": self.main_file,
            "twin_path": self.twin_path,
            "twin_sha256": self.twin_sha256,
            "format": self.format,
            "options": self.options.to_dict(),
            "source_files": {
                path: record.to_dict() for path, record in sorted(self.source_files.items())
            },
            "skipped_summary": self.skipped_summary.to_dict(),
            "blocks": [block.to_dict() for block in self.blocks],
        }

    @classmethod
    def from_dict(cls, raw: object) -> TwinManifest:
        """Deserialize and validate a sidecar manifest dictionary."""
        data = _require_mapping(raw, "root")
        version = _require_int(data, "schema_version", "root")
        if version != TWIN_MANIFEST_SCHEMA_VERSION:
            raise PreparationError(
                f"Unsupported twin manifest schema_version {version}; "
                f"expected {TWIN_MANIFEST_SCHEMA_VERSION}."
            )
        fmt = _require_str(data, "format", "root")
        if fmt not in {"txt", "md"}:
            raise PreparationError(f"Unsupported twin format: {fmt!r}")
        main_file = _require_rel_path(_require_str(data, "main_file", "root"), "root.main_file")
        raw_files = _require_mapping(data.get("source_files"), "root.source_files")
        source_files = {
            _require_rel_path(path, f"root.source_files[{path!r}]"): TwinSourceFile.from_dict(
                record, f"root.source_files[{path!r}]"
            )
            for path, record in raw_files.items()
        }
        blocks = tuple(
            TwinBlock.from_dict(item, f"root.blocks[{idx}]")
            for idx, item in enumerate(_require_list(data.get("blocks"), "root.blocks"))
        )
        options = TwinExportOptions.from_dict(data.get("options"), "root.options")
        if options.format != fmt:
            raise PreparationError(
                f"Twin manifest format {fmt!r} disagrees with options.format {options.format!r}."
            )
        if main_file not in source_files:
            raise PreparationError(
                f"Twin manifest main_file {main_file!r} missing from source_files."
            )
        seen_ids: set[str] = set()
        for idx, block in enumerate(blocks):
            if block.id in seen_ids:
                raise PreparationError(f"Twin manifest has duplicate block id {block.id!r}.")
            seen_ids.add(block.id)
            record = source_files.get(block.file)
            if record is None:
                raise PreparationError(
                    f"Twin manifest root.blocks[{idx}] references unknown file {block.file!r}."
                )
            if block.end_offset > record.size_bytes:
                raise PreparationError(
                    f"Twin manifest root.blocks[{idx}] end_offset exceeds file size."
                )
        return cls(
            schema_version=version,
            tool_version=_require_str(data, "tool_version", "root"),
            created_at=_require_str(data, "created_at", "root"),
            source_root=_require_str(data, "source_root", "root"),
            main_file=main_file,
            twin_path=_require_no_controls(
                _require_str(data, "twin_path", "root"), "root.twin_path"
            ),
            twin_sha256=_require_str(data, "twin_sha256", "root"),
            format=fmt,  # type: ignore[arg-type]
            options=options,
            source_files=source_files,
            skipped_summary=TwinSkippedSummary.from_dict(
                data.get("skipped_summary"), "root.skipped_summary"
            ),
            blocks=blocks,
        )


def manifest_to_json(manifest: TwinManifest) -> str:
    """Serialize ``manifest`` as formatted UTF-8 JSON with a trailing newline."""
    return json.dumps(manifest.to_dict(), indent=2, ensure_ascii=False) + "\n"


def encode_manifest_json(
    manifest: TwinManifest, *, max_bytes: int = MAX_TWIN_MANIFEST_BYTES
) -> bytes:
    """Encode ``manifest`` as UTF-8 JSON and enforce ``max_bytes`` before publication."""
    encoded = manifest_to_json(manifest).encode("utf-8")
    if len(encoded) > max_bytes:
        raise PreparationError(
            f"Twin manifest exceeds the {max_bytes // MIB} MiB bounded manifest size limit."
        )
    return encoded


def manifest_from_json(text: str) -> TwinManifest:
    """Parse and validate a twin manifest from JSON ``text``."""
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError as error:
        raise PreparationError(f"Twin manifest is not valid JSON: {error}") from error
    return TwinManifest.from_dict(parsed)
