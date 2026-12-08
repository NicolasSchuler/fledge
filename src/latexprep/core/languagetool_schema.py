"""Shared LanguageTool JSON response schema, UTF-16 offset mapping and chunking.

Both the online LanguageTool Plus / server API (``checks.online``) and the optional
offline LanguageTool CLI (``checks.style``) produce the same LanguageTool v2 JSON format
with UTF-16 code-unit offsets. Placing this pure domain logic in ``core`` keeps those two
check slices completely isolated with zero duplicated parsing or offset math.
"""

from __future__ import annotations

import bisect
import json
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal, Protocol

from .errors import PreparationError

# LanguageTool Plus allows up to 60,000 UTF-16 code units per request; keep a safe margin.
DEFAULT_MAX_CHUNK_UTF16 = 48_000
_MAX_REPLACEMENTS = 5


class AnnotatedPart(Protocol):
    """Structural protocol satisfied by ``tex.prose_projection.ProseSegment``."""

    @property
    def kind(self) -> Literal["text", "markup"]:
        """Return ``"text"`` or ``"markup"``."""
        ...

    @property
    def raw(self) -> str:
        """Return the exact slice of the source text."""
        ...

    @property
    def interpret_as(self) -> str:
        """Return the plain-text interpretation for ``"markup"`` segments."""
        ...


@dataclass(frozen=True, slots=True)
class LanguageToolMatch:
    """One match reported by LanguageTool JSON output.

    Attributes:
        offset_utf16: 0-based UTF-16 code-unit offset in the submitted text.
        length_utf16: Match length in UTF-16 code units.
        message: Human-readable explanation of the issue.
        short_message: Shorter summary when LanguageTool provides one.
        rule_id: LanguageTool rule identifier (for example ``"MORFOLOGIK_RULE_EN_US"``).
        category_id: LanguageTool rule category identifier (for example ``"TYPOS"``).
        issue_type: ITS issue type (for example ``"misspelling"``, ``"grammar"``, ``"style"``).
        replacements: Top suggested replacement strings.
        is_premium: Whether LanguageTool marked the rule as a Plus/Premium rule.
    """

    offset_utf16: int
    length_utf16: int
    message: str
    short_message: str
    rule_id: str
    category_id: str
    issue_type: str
    replacements: tuple[str, ...]
    is_premium: bool = False


@dataclass(frozen=True, slots=True)
class LanguageToolResponse:
    """Parsed LanguageTool v2 JSON payload.

    Attributes:
        matches: Matches returned by LanguageTool in response order.
        incomplete_results: Whether LanguageTool set ``warnings.incompleteResults``.
        incomplete_reason: Optional detail explaining incomplete results.
        detected_language: Detected language code when present.
        detected_language_confidence: Confidence score (``0..1``) of ``detected_language``,
            when reported by the server.
        software_version: LanguageTool version string when present.
        premium: Whether the server reported Premium/Plus capability.
    """

    matches: tuple[LanguageToolMatch, ...]
    incomplete_results: bool = False
    incomplete_reason: str | None = None
    detected_language: str | None = None
    detected_language_confidence: float | None = None
    software_version: str | None = None
    premium: bool = False


def _merge_sorted_spans(spans: Sequence[tuple[int, int]]) -> tuple[tuple[int, int], ...]:
    """Merge overlapping or adjacent ``(start, end)`` intervals."""
    merged: list[tuple[int, int]] = []
    for start, end in sorted(spans):
        if end <= start:
            continue
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return tuple(merged)


@dataclass(frozen=True, slots=True)
class PlainProseChunk:
    """One bounded slice of plain prose with its starting offset in the full document.

    Attributes:
        base_offset: Starting 0-based Python character offset in ``ExpandedDocument.text``.
        text: Exact slice submitted as LanguageTool's ``text`` parameter.
        placeholder_spans: Sorted disjoint ``(start, end)`` synthetic placeholder ranges
            relative to ``text``.
    """

    base_offset: int
    text: str
    placeholder_spans: tuple[tuple[int, int], ...] = ()

    def is_wholly_placeholder(self, start: int, end: int) -> bool:
        """Return whether ``text[start:end]`` covers only synthetic placeholder characters."""
        if end <= start or not self.placeholder_spans:
            return False
        starts = [span[0] for span in self.placeholder_spans]
        cursor = max(0, start)
        limit = min(end, len(self.text))
        touched = False
        while cursor < limit:
            while cursor < limit and self.text[cursor].isspace():
                cursor += 1
            if cursor >= limit:
                break
            idx = bisect.bisect_right(starts, cursor) - 1
            if idx < 0 or self.placeholder_spans[idx][1] <= cursor:
                return False
            touched = True
            cursor = self.placeholder_spans[idx][1]
        return touched

    def visible_slice(self, start: int, end: int) -> str | None:
        """Return ``text[start:end]`` only when non-empty and free of placeholder overlap."""
        if end <= start or start < 0 or end > len(self.text):
            return None
        for span_start, span_end in self.placeholder_spans:
            if span_start >= end:
                break
            if span_end > start:
                return None
        snippet = self.text[start:end]
        return snippet if snippet.strip() else None

    def visible_non_space_chars(self) -> int:
        """Return count of non-whitespace characters outside synthetic placeholders."""
        if not self.placeholder_spans:
            return sum(1 for ch in self.text if not ch.isspace())
        total = 0
        cursor = 0
        for span_start, span_end in self.placeholder_spans:
            if span_start > cursor:
                total += sum(1 for ch in self.text[cursor:span_start] if not ch.isspace())
            cursor = max(cursor, span_end)
        if cursor < len(self.text):
            total += sum(1 for ch in self.text[cursor:] if not ch.isspace())
        return total


@dataclass(frozen=True, slots=True)
class AnnotatedChunk:
    """One bounded slice of LanguageTool ``data`` annotated text.

    Attributes:
        base_offset: Starting 0-based Python character offset in ``ExpandedDocument.text``.
        raw_text: Exact concatenation of the original ``text`` and ``markup`` slices covered
            by this chunk; LanguageTool reports UTF-16 offsets against this string because
            every scrubbed ``markup`` entry keeps the exact UTF-16 code-unit length of its
            original slice.
        annotation: Tuple of ``{"text": ...}`` / ``{"markup": ..., "interpretAs": ...}``
            objects ready for ``json.dumps({"annotation": list(annotation)})``, where
            ``markup`` entries contain only spaces and newlines (never raw LaTeX syntax).
        text_spans: Sorted, non-overlapping ``(start, end)`` Python-character slices within
            ``raw_text`` that originate from visible ``"text"`` segments.
    """

    base_offset: int
    raw_text: str
    annotation: tuple[dict[str, str], ...]
    text_spans: tuple[tuple[int, int], ...] = ()

    def visible_slice(self, start: int, end: int) -> str | None:
        """Return ``raw_text[start:end]`` only when it falls wholly inside visible text."""
        if end <= start or start < 0 or end > len(self.raw_text):
            return None
        if not self.text_spans:
            return None
        for span_start, span_end in self.text_spans:
            if span_start <= start and end <= span_end:
                return self.raw_text[start:end]
            if span_start > start:
                break
        return None

    def has_visible_overlap(self, start: int, end: int) -> bool:
        """Return whether ``[start, end)`` touches visible prose rather than only markup."""
        if start < 0 or end < start or end > len(self.raw_text) or not self.text_spans:
            return False
        if start == end:
            return any(span_start <= start <= span_end for span_start, span_end in self.text_spans)
        for span_start, span_end in self.text_spans:
            if span_start >= end:
                break
            if span_end > start:
                overlap = self.raw_text[max(start, span_start) : min(end, span_end)]
                if overlap.strip():
                    return True
        return False


def is_accepted_spelling_match(
    match: LanguageToolMatch,
    token: str,
    accept_words: frozenset[str],
) -> bool:
    """Return whether a LanguageTool spelling match targets an explicitly accepted term.

    Matches ``token`` verbatim in ``accept_words`` and, matching Vale's vocabulary rule,
    accepts sentence-initial capitalization (``Token`` when ``token`` is accepted) without
    broadening mixed-case identifiers or single characters.
    """
    if not accept_words or not token:
        return False
    if match.issue_type != "misspelling" and match.category_id != "TYPOS":
        return False
    if token in accept_words:
        return True
    return (
        len(token) >= 2
        and token[0].isupper()
        and token[1:].islower()
        and token.lower() in accept_words
    )


def _scrub_markup_preserving_utf16(raw: str) -> str:
    """Replace non-newline markup characters with spaces preserving UTF-16 length.

    Supplementary Unicode characters (code points above ``U+FFFF``) take two UTF-16 code
    units, so each becomes two ASCII spaces. This prevents raw LaTeX commands, citation
    keys, labels, formulas, or file paths from leaving the machine while keeping returned
    UTF-16 offsets aligned 1:1 with the local ``raw_text``.
    """
    return "".join("\n" if ch == "\n" else ("  " if ord(ch) > 0xFFFF else " ") for ch in raw)


def utf16_len(text: str) -> int:
    """Return the length of ``text`` in UTF-16 code units."""
    return len(text.encode("utf-16-le")) // 2


class Utf16IndexMap:
    """Fast mapping from 0-based UTF-16 code-unit offsets to Python string indices.

    Java and LanguageTool count supplementary Unicode characters (code points above
    ``U+FFFF``, such as mathematical italic letters) as two UTF-16 code units. When
    ``text`` contains only BMP characters, conversion is O(1) with zero extra memory.
    """

    __slots__ = ("_length", "_low_surrogate_positions")

    def __init__(self, text: str) -> None:
        self._length = len(text)
        if utf16_len(text) == self._length:
            self._low_surrogate_positions: tuple[int, ...] = ()
            return
        positions: list[int] = []
        extra = 0
        for index, ch in enumerate(text):
            if ord(ch) > 0xFFFF:
                extra += 1
                positions.append(index + extra)
        self._low_surrogate_positions = tuple(positions)

    @property
    def utf16_length(self) -> int:
        """Return the total length of the indexed text in UTF-16 code units."""
        return self._length + len(self._low_surrogate_positions)

    def to_py_index(self, utf16_offset: int, *, strict: bool = False) -> int:
        """Convert a UTF-16 code-unit offset into a 0-based Python index.

        When ``strict`` is ``True``, out-of-range offsets raise :class:`PreparationError`
        instead of clamping to the ends of the text.
        """
        if strict and (utf16_offset < 0 or utf16_offset > self.utf16_length):
            raise PreparationError(
                f"LanguageTool reported out-of-range UTF-16 offset {utf16_offset} "
                f"(text length {self.utf16_length})"
            )
        if utf16_offset <= 0:
            return 0
        if not self._low_surrogate_positions:
            return min(utf16_offset, self._length)
        adjust = bisect.bisect_right(self._low_surrogate_positions, utf16_offset)
        return max(0, min(utf16_offset - adjust, self._length))


def utf16_to_py_index(text: str, utf16_offset: int) -> int:
    """Convert one UTF-16 code-unit offset in ``text`` to a Python character index."""
    return Utf16IndexMap(text).to_py_index(utf16_offset)


def _parse_match(item: object, index: int) -> LanguageToolMatch:
    """Extract and validate one :class:`LanguageToolMatch` from a JSON match object."""
    if not isinstance(item, dict):
        raise PreparationError(f"LanguageTool match #{index} is not a JSON object")
    offset = item.get("offset")
    length = item.get("length")
    if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
        raise PreparationError(f"LanguageTool match #{index} has an invalid offset")
    if length is None:
        length = 0
    elif isinstance(length, bool) or not isinstance(length, int) or length < 0:
        raise PreparationError(f"LanguageTool match #{index} has an invalid length")
    rule = item.get("rule") if isinstance(item.get("rule"), dict) else {}
    category = rule.get("category") if isinstance(rule.get("category"), dict) else {}
    raw_replacements = item.get("replacements")
    replacements: list[str] = (
        [
            entry["value"]
            for entry in raw_replacements[:_MAX_REPLACEMENTS]
            if isinstance(entry, dict) and isinstance(entry.get("value"), str)
        ]
        if isinstance(raw_replacements, list)
        else []
    )
    return LanguageToolMatch(
        offset_utf16=offset,
        length_utf16=length,
        message=str(item.get("message") or "LanguageTool issue"),
        short_message=str(item.get("shortMessage") or ""),
        rule_id=str(rule.get("id") or "LANGUAGETOOL"),
        category_id=str(category.get("id") or ""),
        issue_type=str(rule.get("issueType") or ""),
        replacements=tuple(replacements),
        is_premium=bool(rule.get("isPremium", False)),
    )


def parse_languagetool_json(payload: str | bytes) -> LanguageToolResponse:
    """Parse a LanguageTool v2 JSON response from either the HTTP API or the CLI.

    Args:
        payload: UTF-8 JSON string or bytes returned by LanguageTool.

    Returns:
        Structured :class:`LanguageToolResponse`.

    Raises:
        PreparationError: ``payload`` is not valid JSON or lacks a ``matches`` list.
    """
    text = payload.decode("utf-8", errors="replace") if isinstance(payload, bytes) else payload
    stripped = text.strip()
    if not stripped:
        raise PreparationError("LanguageTool produced empty JSON output")
    try:
        data = json.loads(stripped)
    except (json.JSONDecodeError, RecursionError) as error:
        raise PreparationError(f"Could not parse LanguageTool JSON output: {error}") from error
    if not isinstance(data, dict):
        raise PreparationError("LanguageTool JSON output is not an object")
    raw_matches = data.get("matches")
    if not isinstance(raw_matches, list):
        raise PreparationError("LanguageTool JSON output is missing a matches list")
    matches = tuple(_parse_match(item, index) for index, item in enumerate(raw_matches))
    warnings = data.get("warnings") if isinstance(data.get("warnings"), dict) else {}
    software = data.get("software") if isinstance(data.get("software"), dict) else {}
    language = data.get("language") if isinstance(data.get("language"), dict) else {}
    detected = (
        language.get("detectedLanguage")
        if isinstance(language.get("detectedLanguage"), dict)
        else {}
    )
    incomplete = bool(warnings.get("incompleteResults", False))
    raw_reason = warnings.get("incompleteReason")
    reason = raw_reason if isinstance(raw_reason, str) and raw_reason.strip() else None
    raw_lang = detected.get("code")
    detected_code = raw_lang if isinstance(raw_lang, str) and raw_lang.strip() else None
    raw_conf = detected.get("confidence")
    detected_conf = (
        float(raw_conf)
        if isinstance(raw_conf, (int, float)) and not isinstance(raw_conf, bool)
        else None
    )
    raw_ver = software.get("version")
    version = raw_ver if isinstance(raw_ver, str) and raw_ver.strip() else None
    return LanguageToolResponse(
        matches=matches,
        incomplete_results=incomplete,
        incomplete_reason=reason,
        detected_language=detected_code,
        detected_language_confidence=detected_conf,
        software_version=version,
        premium=bool(software.get("premium", False)),
    )


def _split_text_piece(text: str, max_utf16_units: int) -> list[str]:
    """Split ``text`` into slices each at most ``max_utf16_units`` UTF-16 code units."""
    if not text or utf16_len(text) <= max_utf16_units:
        return [text] if text else []
    pieces: list[str] = []
    start = 0
    total = len(text)
    while start < total:
        # Take a conservative Python-character window first (each char is at most 2 UTF-16 units).
        end = min(total, start + max_utf16_units)
        while end > start + 1 and utf16_len(text[start:end]) > max_utf16_units:
            excess = utf16_len(text[start:end]) - max_utf16_units
            end -= max(1, (excess + 1) // 2)
        if end < total:
            cut = _preferred_cut(text, start, end)
            if cut > start:
                end = cut
        pieces.append(text[start:end])
        start = end
    return pieces


def _preferred_cut(text: str, start: int, end: int) -> int:
    """Choose the cleanest paragraph, line or space break inside ``text[start:end]``."""
    floor = start + (end - start) // 3
    for separator in ("\n\n", "\n", " "):
        pos = text.rfind(separator, floor, end)
        if pos != -1:
            return pos + len(separator)
    return end


def _clip_placeholder_spans(
    spans: Sequence[tuple[int, int]], start: int, end: int
) -> tuple[tuple[int, int], ...]:
    """Clip full-document placeholder spans to ``[start, end)`` as chunk-relative intervals."""
    clipped: list[tuple[int, int]] = []
    for span_start, span_end in spans:
        if span_start >= end:
            break
        if span_end > start:
            clipped.append((max(span_start, start) - start, min(span_end, end) - start))
    return tuple(clipped)


def chunk_plain_prose(
    prose: str,
    *,
    base_offset: int = 0,
    max_utf16_units: int = DEFAULT_MAX_CHUNK_UTF16,
    placeholder_spans: Sequence[tuple[int, int]] = (),
) -> list[PlainProseChunk]:
    """Split plain prose on paragraph boundaries under ``max_utf16_units`` UTF-16 units.

    Blank-only chunks are omitted while exact ``base_offset`` values are preserved.
    """
    if max_utf16_units < 2:
        raise ValueError("max_utf16_units must be at least 2")
    merged = _merge_sorted_spans(placeholder_spans) if placeholder_spans else ()
    chunks: list[PlainProseChunk] = []
    cursor = base_offset
    for piece in _split_text_piece(prose, max_utf16_units):
        piece_end = cursor + len(piece)
        if piece.strip():
            rel_spans = _clip_placeholder_spans(merged, cursor, piece_end) if merged else ()
            chunks.append(
                PlainProseChunk(base_offset=cursor, text=piece, placeholder_spans=rel_spans)
            )
        cursor = piece_end
    return chunks


def _segment_dict(kind: Literal["text", "markup"], raw: str, interpret_as: str) -> dict[str, str]:
    """Serialize one segment into LanguageTool's ``annotation`` JSON entry format."""
    if kind == "text":
        return {"text": raw}
    entry: dict[str, str] = {"markup": _scrub_markup_preserving_utf16(raw)}
    if interpret_as:
        entry["interpretAs"] = interpret_as
    return entry


def _atomize_segments(
    segments: Sequence[AnnotatedPart],
    max_utf16_units: int,
) -> list[tuple[Literal["text", "markup"], str, str]]:
    r"""Break segments at ``\n\n`` boundaries and cap every atom at ``max_utf16_units``."""
    atoms: list[tuple[Literal["text", "markup"], str, str]] = []
    for seg in segments:
        if not seg.raw:
            continue
        if seg.kind == "text":
            atoms.extend(
                ("text", piece, "")
                for part in _split_paragraphs_preserving_delimiters(seg.raw)
                for piece in _split_text_piece(part, max_utf16_units)
            )
        elif utf16_len(seg.raw) <= max_utf16_units:
            atoms.append(("markup", seg.raw, seg.interpret_as))
        else:
            # Oversized markup block (for example a huge equation): keep hint on first piece.
            atoms.extend(
                ("markup", piece, seg.interpret_as if idx == 0 else "")
                for idx, piece in enumerate(_split_text_piece(seg.raw, max_utf16_units))
            )
    return atoms


def _split_paragraphs_preserving_delimiters(text: str) -> list[str]:
    r"""Split ``text`` right after every ``\n\n`` so concatenation equals ``text``."""
    parts: list[str] = []
    start = 0
    while True:
        idx = text.find("\n\n", start)
        if idx == -1:
            if start < len(text):
                parts.append(text[start:])
            break
        end = idx + 2
        parts.append(text[start:end])
        start = end
    return parts


def chunk_annotated_segments(
    segments: Sequence[AnnotatedPart],
    *,
    base_offset: int = 0,
    max_utf16_units: int = DEFAULT_MAX_CHUNK_UTF16,
) -> list[AnnotatedChunk]:
    """Group annotated prose/markup segments into LanguageTool ``data`` chunks.

    Each returned :class:`AnnotatedChunk` keeps both its ``raw_text`` and its interpreted
    text within ``max_utf16_units`` UTF-16 code units, splits cleanly on paragraph breaks,
    and omits chunks that contain no prose text.
    """
    if max_utf16_units < 2:
        raise ValueError("max_utf16_units must be at least 2")
    atoms = _atomize_segments(segments, max_utf16_units)
    chunks: list[AnnotatedChunk] = []
    buf_entries: list[dict[str, str]] = []
    buf_raw: list[str] = []
    buf_text_spans: list[tuple[int, int]] = []
    buf_start = base_offset
    buf_raw_py = 0
    buf_raw_u16 = 0
    buf_interp_u16 = 0
    buf_has_prose = False
    cursor = base_offset

    def _flush() -> None:
        nonlocal buf_entries, buf_raw, buf_text_spans, buf_raw_py
        nonlocal buf_raw_u16, buf_interp_u16, buf_has_prose
        if buf_entries and buf_has_prose:
            chunks.append(
                AnnotatedChunk(
                    base_offset=buf_start,
                    raw_text="".join(buf_raw),
                    annotation=tuple(buf_entries),
                    text_spans=tuple(buf_text_spans),
                )
            )
        buf_entries = []
        buf_raw = []
        buf_text_spans = []
        buf_raw_py = 0
        buf_raw_u16 = 0
        buf_interp_u16 = 0
        buf_has_prose = False

    for kind, raw, interpret_as in atoms:
        raw_u16 = utf16_len(raw)
        interp_u16 = raw_u16 if kind == "text" else utf16_len(interpret_as)
        if buf_entries and (
            buf_raw_u16 + raw_u16 > max_utf16_units or buf_interp_u16 + interp_u16 > max_utf16_units
        ):
            _flush()
        if not buf_entries:
            buf_start = cursor
        buf_entries.append(_segment_dict(kind, raw, interpret_as))
        buf_raw.append(raw)
        raw_py = len(raw)
        if kind == "text":
            if buf_text_spans and buf_text_spans[-1][1] == buf_raw_py:
                buf_text_spans[-1] = (buf_text_spans[-1][0], buf_raw_py + raw_py)
            else:
                buf_text_spans.append((buf_raw_py, buf_raw_py + raw_py))
            if raw.strip():
                buf_has_prose = True
        buf_raw_py += raw_py
        buf_raw_u16 += raw_u16
        buf_interp_u16 += interp_u16
        cursor += raw_py
    _flush()
    return chunks
