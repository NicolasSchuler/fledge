r"""Lossless LaTeX-to-twin inline projection and character-level provenance maps for .txt and .md.

Projects unmasked LaTeX prose blocks into Grammarly-friendly natural text or Markdown while
recording exact per-character provenance (``CharOrigin``), atomic non-prose slots, formatting
wrapper spans, inline ``%`` comment anchors and zero-width ``\label`` anchors.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

from ..core.twin_model import (
    CharOrigin,
    CharOriginKind,
    TwinAnchor,
    TwinBlock,
    TwinCommentAnchor,
    TwinFormat,
    TwinFormatSpan,
    TwinSlot,
    TwinSlotKind,
    normalize_for_match,
    sha256_text,
)
from ._twin_lex import (
    ESCAPED_CHARS as _ESCAPED_CHARS,
)
from ._twin_lex import (
    escape_for_latex as escape_for_latex,
)
from ._twin_lex import (
    format_inline_code as _format_inline_code,
)
from ._twin_lex import (
    read_braced as _read_braced,
)
from ._twin_lex import (
    read_command_name as _read_command_name,
)
from ._twin_lex import (
    read_optional as _read_optional,
)
from ._twin_lex import (
    simple_math_token as _simple_math_token,
)
from ._twin_lex import (
    skip_optional_args as _skip_optional_args,
)
from ._twin_lex import (
    to_superscript as to_superscript,
)
from ._twin_lex import (
    unescape_texttt as _unescape_texttt,
)
from .literal_text import (
    ACCENT_MARKS,
    LETTER_COMMANDS,
    LIST_REFERENCE_COMMANDS,
    RANGE_REFERENCE_COMMANDS,
    REFERENCE_COMMANDS,
)
from .tex_commands import MULTICITE_COMMANDS, PRINTED_CITATION_COMMANDS, with_capitalized_forms
from .tex_lexer import blank_regions, source_regions
from .twin_segments import DocumentSegmentation, RawTwinBlock

_DIRECTIVE_COMMENT_RE = re.compile(
    r"^%\s*(?:!|&|\*|</?|(?:tex|latex|bib|biber|arara|encoding|coding|spell|"
    r"fmt|tex-fmt|fledge|latex-prep|region|endregion)\b)",
    re.IGNORECASE,
)

_AUTHOR_CITES = with_capitalized_forms(
    {"citet", "textcite", "citeauthor", "citealt", "citealp", "textcites"}
)
_ALL_CITES = with_capitalized_forms(PRINTED_CITATION_COMMANDS | MULTICITE_COMMANDS)
_CLEVER_REFS = LIST_REFERENCE_COMMANDS | RANGE_REFERENCE_COMMANDS | frozenset({"autoref"})
_ITALIC_WRAPPERS = frozenset({"emph", "textit", "textsl"})
_BOLD_WRAPPERS = frozenset({"textbf"})
_TRANSPARENT_WRAPPERS = frozenset(
    {"textsc", "underline", "textrm", "textsf", "textup", "textnormal", "textmd", "mbox"}
)
_ALL_FMT_WRAPPERS = _ITALIC_WRAPPERS | _BOLD_WRAPPERS | _TRANSPARENT_WRAPPERS
_URL_COMMANDS = frozenset({"url", "nolinkurl", "path"})
_TEXT_ESCAPE_COMMANDS = {
    "textasciitilde": "~",
    "textasciicircum": "^",
    "textbackslash": "\\",
}
_SPACE_COMMANDS = frozenset(
    {",", ";", ":", " ", "quad", "qquad", "enspace", "thinspace", "medspace", "thickspace"}
)
_ZERO_WIDTH_COMMANDS = frozenset({"-", "/", "allowbreak", "ignorespaces", "noindent", "indent"})
_DOTS_COMMANDS = frozenset({"ldots", "dots", "textellipsis"})
_CONTEXT_WINDOW = 24


@dataclass(slots=True)
class ProjectionContext:
    """Shared numbering and macro lookup tables across one document export."""

    format: TwinFormat = "txt"
    aux_labels: Mapping[str, str] = field(default_factory=dict)
    aux_label_families: Mapping[str, str] = field(default_factory=dict)
    aux_label_pages: Mapping[str, str] = field(default_factory=dict)
    aux_bibcites: Mapping[str, str] = field(default_factory=dict)
    fallback_labels: Mapping[str, str] = field(default_factory=dict)
    fallback_label_families: Mapping[str, str] = field(default_factory=dict)
    macros: Mapping[str, str] = field(default_factory=dict)
    citation_authors: Mapping[str, str] = field(default_factory=dict)
    footnote_numbers: Mapping[tuple[str, int], int] = field(default_factory=dict)
    current_file: str = ""
    current_inner_start: int = 0
    cite_numbers: dict[str, int] = field(default_factory=dict)
    footnote_counter: int = 0

    def citation_number(self, key: str) -> str:
        """Return the ``.aux`` or first-appearance number for citation ``key``."""
        if key in self.aux_bibcites:
            return self.aux_bibcites[key]
        if key not in self.cite_numbers:
            self.cite_numbers[key] = len(self.cite_numbers) + 1
        return str(self.cite_numbers[key])

    def label_number(self, key: str) -> str:
        """Return the ``.aux`` or document-order fallback number for label ``key``."""
        if key in self.aux_labels:
            return self.aux_labels[key]
        if key in self.fallback_labels:
            return self.fallback_labels[key]
        return "1"

    def label_page(self, key: str) -> str:
        """Return the ``.aux`` page number for ``key``, falling back to ``label_number``."""
        if key in self.aux_label_pages:
            return self.aux_label_pages[key]
        return self.label_number(key)

    def label_family(self, key: str) -> str:
        """Return the counter family name (``Section``, ``Figure``, etc.) for label ``key``."""
        if key in self.aux_label_families:
            return self.aux_label_families[key]
        if key in self.fallback_label_families:
            return self.fallback_label_families[key]
        return "Section"

    def next_footnote_number(self) -> int:
        """Increment and return the next 1-based footnote number."""
        self.footnote_counter += 1
        return self.footnote_counter

    def footnote_number_at(self, cmd_pos: int) -> int:
        """Return the segmentation-assigned footnote number at ``cmd_pos`` if known."""
        key = (self.current_file, self.current_inner_start + cmd_pos)
        if key in self.footnote_numbers:
            return self.footnote_numbers[key]
        return self.next_footnote_number()


@dataclass(frozen=True, slots=True)
class ProjectedBlock:
    """Lossless inline projection of one raw LaTeX slice with per-character provenance."""

    twin_text: str
    origins: tuple[CharOrigin, ...]
    slots: tuple[TwinSlot, ...]
    fmt_spans: tuple[TwinFormatSpan, ...]
    comments: tuple[TwinCommentAnchor, ...]
    anchors: tuple[TwinAnchor, ...]


@dataclass(slots=True)
class _Projector:
    """Single-pass brace-aware inline LaTeX projector tracking exact character origins."""

    raw_tex: str
    ctx: ProjectionContext
    # Read group and math delimiters from the mask, slot contents from the original.
    masked: str
    literals: Mapping[int, tuple[int, bool]]
    saved_tokens: Mapping[int, str] | None = None
    chars: list[str] = field(default_factory=list)
    origins: list[CharOrigin] = field(default_factory=list)
    slots: list[TwinSlot] = field(default_factory=list)
    fmt_spans: list[TwinFormatSpan] = field(default_factory=list)
    comments: list[TwinCommentAnchor] = field(default_factory=list)
    anchors: list[TwinAnchor] = field(default_factory=list)
    fmt_counter: int = 0
    math_counter: int = 0
    opaque_counter: int = 0

    def emit_char(
        self,
        ch: str,
        kind: CharOriginKind,
        tex_s: int,
        tex_e: int,
        *,
        slot_id: int | None = None,
        fmt_group: int | None = None,
    ) -> None:
        """Append one projected character with its provenance origin."""
        self.chars.append(ch)
        self.origins.append(CharOrigin(kind, tex_s, tex_e, slot_id=slot_id, fmt_group=fmt_group))

    def emit_slot(
        self,
        kind: TwinSlotKind,
        token: str,
        tex_s: int,
        tex_e: int,
        *,
        lead_tie: bool = False,
        fmt_group: int | None = None,
        href_url: str | None = None,
    ) -> None:
        """Emit an atomic slot, preserving any saved token override for sync re-projection."""
        slot_id = len(self.slots)
        if self.saved_tokens is not None and slot_id in self.saved_tokens:
            token = self.saved_tokens[slot_id]
        context_before = "".join(self.chars[-_CONTEXT_WINDOW:])
        if lead_tie:
            self.emit_char(" ", "slot_tie", tex_s, tex_s + 1, fmt_group=fmt_group)
            tok_tex_s = tex_s + 1
        else:
            tok_tex_s = tex_s
        twin_s = len(self.chars)
        for ch in token:
            self.emit_char(ch, "slot", tok_tex_s, tex_e, slot_id=slot_id, fmt_group=fmt_group)
        twin_e = len(self.chars)
        self.slots.append(
            TwinSlot(
                slot_id=slot_id,
                kind=kind,
                raw_tex=self.raw_tex[tex_s:tex_e],
                token=token,
                lead_tie=lead_tie,
                context_before=context_before,
                context_after="",
                twin_start=twin_s,
                twin_end=twin_e,
                tex_start=tex_s,
                tex_end=tex_e,
                href_url=href_url,
            )
        )

    def _consume_comment(self, pos: int, end: int) -> int:
        """Consume an inline ``%`` comment and apply TeX's line-ending consumption rule."""
        nl = self.raw_tex.find("\n", pos, end)
        line_end = nl if nl != -1 else end
        comment_end = (
            line_end - 1 if line_end > pos and self.raw_tex[line_end - 1] == "\r" else line_end
        )
        raw_comment = self.raw_tex[pos:comment_end]
        next_pos = line_end + (1 if nl != -1 else 0)
        while next_pos < end and self.raw_tex[next_pos] in " \t":
            next_pos += 1
        is_dir = _DIRECTIVE_COMMENT_RE.match(raw_comment) is not None
        self.comments.append(
            TwinCommentAnchor(
                tex_start=pos,
                tex_end=comment_end,
                raw_comment=raw_comment,
                is_directive=is_dir,
                twin_pos=len(self.chars),
            )
        )
        # Preserve one separating space when % started a new line or followed whitespace
        # and more prose follows on the next line.
        preceded_by_ws = pos == 0 or self.raw_tex[pos - 1] in " \t\r\n"
        if preceded_by_ws and self.chars and self.chars[-1] != " " and next_pos < end:
            self.emit_char(" ", "ws", pos, next_pos)
        return next_pos

    def _handle_math(self, pos: int, end: int, *, fmt_group: int | None) -> int:
        r"""Project ``$...$`` or ``\(...\)`` inline mathematics."""
        is_paren = self.raw_tex.startswith(r"\(", pos)
        closer = r"\)" if is_paren else "$"
        opener_len = 2 if is_paren else 1
        idx = pos + opener_len
        while idx < end:
            if self.masked[idx] == "\\" and not is_paren and idx + 1 < end:
                idx += 2
                continue
            if self.masked.startswith(closer, idx):
                close_end = idx + len(closer)
                inner = self.raw_tex[pos + opener_len : idx]
                simple = _simple_math_token(inner)
                if simple is not None:
                    token = simple
                else:
                    self.math_counter += 1
                    token = (
                        f"X{self.math_counter}"
                        if self.ctx.format == "txt"
                        else f"`M{self.math_counter}`"
                    )
                self.emit_slot("math", token, pos, close_end, fmt_group=fmt_group)
                return close_end
            idx += 1
        # Unclosed math delimiter: emit literally.
        self.emit_char(self.raw_tex[pos], "plain", pos, pos + 1, fmt_group=fmt_group)
        return pos + 1

    def _handle_citation(
        self, name: str, start: int, after_name: int, *, lead_tie: bool, fmt_group: int | None
    ) -> int:
        r"""Project citation commands (``\cite``, ``\citet``, ``\cites``, etc.)."""
        is_multicite = name.lower() in MULTICITE_COMMANDS
        cursor = _skip_optional_args(self.masked, after_name)
        if is_multicite:
            # Skip optional global pre/postnote (...) for biblatex multicite commands.
            while cursor < len(self.raw_tex) and self.raw_tex[cursor] == "(":
                close_p = self.masked.find(")", cursor + 1)
                if close_p == -1:
                    break
                cursor = _skip_optional_args(self.masked, close_p + 1)
        grp = _read_braced(self.masked, cursor)
        if grp is None:
            return self._emit_opaque(start, after_name, fmt_group=fmt_group, consume_args=False)
        keys = [k.strip() for k in grp[0].split(",") if k.strip()]
        end_pos = grp[3]
        if is_multicite:
            while end_pos < len(self.raw_tex):
                probe = _skip_optional_args(self.masked, end_pos)
                nxt = _read_braced(self.masked, probe)
                if nxt is None:
                    break
                keys.extend(k.strip() for k in nxt[0].split(",") if k.strip())
                end_pos = nxt[3]
        nums = [self.ctx.citation_number(k) for k in keys]
        num_text = f"[{', '.join(nums)}]" if nums else "[1]"
        if name in _AUTHOR_CITES:
            first_author = self.ctx.citation_authors.get(keys[0], "Author") if keys else "Author"
            token = first_author if name.lower() == "citeauthor" else f"{first_author} {num_text}"
        else:
            token = num_text
        self.emit_slot("cite", token, start, end_pos, lead_tie=lead_tie, fmt_group=fmt_group)
        return end_pos

    def _handle_reference(
        self, name: str, start: int, after_name: int, *, lead_tie: bool, fmt_group: int | None
    ) -> int:
        r"""Project cross-reference commands (``\ref``, ``\eqref``, ``\cref``, etc.)."""
        grp = _read_braced(self.masked, after_name)
        if grp is None:
            return self._emit_opaque(start, after_name, fmt_group=fmt_group)
        end_pos = grp[3]
        keys = [k.strip() for k in grp[0].split(",") if k.strip()]
        if name in RANGE_REFERENCE_COMMANDS:
            grp2 = _read_braced(self.masked, end_pos)
            if grp2 is not None:
                keys.append(grp2[0].strip())
                end_pos = grp2[3]
        if name == "eqref":
            num = self.ctx.label_number(keys[0]) if keys else "1"
            self.emit_slot(
                "ref", f"({num})", start, end_pos, lead_tie=lead_tie, fmt_group=fmt_group
            )
            return end_pos
        if name in _CLEVER_REFS:
            family = self.ctx.label_family(keys[0]) if keys else "Section"
            nums = [self.ctx.label_number(k) for k in keys]
            if len(nums) > 1:
                plural = f"{family}s"
                joined = (
                    f"{nums[0]} to {nums[1]}"
                    if name in RANGE_REFERENCE_COMMANDS
                    else " and ".join(nums)
                )
                token = f"{plural} {joined}"
            else:
                token = f"{family} {nums[0] if nums else '1'}"
            self.emit_slot("cref", token, start, end_pos, lead_tie=lead_tie, fmt_group=fmt_group)
            return end_pos
        num = (
            self.ctx.label_page(keys[0])
            if name == "pageref" and keys
            else (self.ctx.label_number(keys[0]) if keys else "1")
        )
        self.emit_slot("ref", num, start, end_pos, lead_tie=lead_tie, fmt_group=fmt_group)
        return end_pos

    def _handle_fmt_wrapper(
        self, name: str, start: int, after_name: int, *, fmt_group: int | None
    ) -> int:
        r"""Recursively project ``\emph``, ``\textbf`` and other formatting wrappers."""
        grp = _read_braced(self.masked, after_name)
        if grp is None:
            return self._emit_opaque(start, after_name, fmt_group=fmt_group)
        inner, inner_s, inner_e, end_pos = grp
        del inner
        self.fmt_counter += 1
        fg = self.fmt_counter
        delim = ""
        if self.ctx.format == "md":
            if name in _ITALIC_WRAPPERS:
                delim = "*"
            elif name in _BOLD_WRAPPERS:
                delim = "**"
        for ch in delim:
            self.emit_char(ch, "fmt_delim", start, inner_s, fmt_group=fg)
        twin_s = len(self.chars)
        self.scan(inner_s, inner_e, fmt_group=fg)
        twin_e = len(self.chars)
        for ch in delim:
            self.emit_char(ch, "fmt_delim", inner_e, end_pos, fmt_group=fg)
        self.fmt_spans.append(
            TwinFormatSpan(
                fmt_group=fg,
                command=name,
                twin_start=twin_s,
                twin_end=twin_e,
                tex_start=start,
                tex_end=end_pos,
            )
        )
        return end_pos

    def _handle_accent(
        self, name: str, start: int, after_name: int, *, fmt_group: int | None
    ) -> int | None:
        r"""Project accent commands (``\"o``, ``\'{e}``) into atomic NFC slots."""
        mark = ACCENT_MARKS[name]
        grp = _read_braced(self.masked, after_name)
        if grp is not None:
            raw_base = grp[0].strip()
            base = raw_base[1:] if raw_base in {r"\i", r"\j"} else raw_base
            if len(base) == 1 and base.isalpha():
                composed = unicodedata.normalize("NFC", base + mark)
                self.emit_slot("accent", composed, start, grp[3], fmt_group=fmt_group)
                return grp[3]
            return None
        if after_name < len(self.raw_tex) and self.raw_tex[after_name].isalpha():
            composed = unicodedata.normalize("NFC", self.raw_tex[after_name] + mark)
            self.emit_slot("accent", composed, start, after_name + 1, fmt_group=fmt_group)
            return after_name + 1
        return None

    def _consume_attached_args(self, pos: int) -> int:
        """Advance past directly attached optional ``[...]`` and braced ``{...}`` arguments."""
        cursor = pos
        while cursor < len(self.raw_tex):
            opt = _read_optional(self.masked, cursor)
            if opt is not None:
                cursor = opt[1]
                continue
            grp = _read_braced(self.masked, cursor)
            if grp is not None:
                cursor = grp[3]
                continue
            break
        return cursor

    def _emit_opaque(
        self, start: int, end: int, *, fmt_group: int | None, consume_args: bool = True
    ) -> int:
        """Emit an unknown control sequence (and its attached arguments) as an opaque slot."""
        final_end = self._consume_attached_args(end) if consume_args else end
        self.opaque_counter += 1
        tok = (
            f"[K{self.opaque_counter}]" if self.ctx.format == "txt" else f"`K{self.opaque_counter}`"
        )
        self.emit_slot("opaque", tok, start, final_end, fmt_group=fmt_group)
        return final_end

    def _handle_command(self, pos: int, end: int, *, lead_tie: bool, fmt_group: int | None) -> int:
        """Dispatch one LaTeX control sequence starting at ``pos`` (or ``pos + 1`` after ``~``)."""
        cmd_pos = pos + 1 if lead_tie else pos
        name, after_name, _ = _read_command_name(self.raw_tex, cmd_pos)
        if name == "(":
            if lead_tie:
                self.emit_char(" ", "ws", pos, pos + 1, fmt_group=fmt_group)
            return self._handle_math(cmd_pos, end, fmt_group=fmt_group)
        if name in _ALL_CITES:
            return self._handle_citation(
                name, pos, after_name, lead_tie=lead_tie, fmt_group=fmt_group
            )
        if name in REFERENCE_COMMANDS:
            return self._handle_reference(
                name, pos, after_name, lead_tie=lead_tie, fmt_group=fmt_group
            )
        if lead_tie:
            self.emit_char(" ", "ws", pos, pos + 1, fmt_group=fmt_group)
        return self._dispatch_non_tie_command(name, cmd_pos, after_name, fmt_group=fmt_group)

    def _handle_literal(
        self, name: str, cmd_pos: int, after_name: int, *, fmt_group: int | None
    ) -> int:
        r"""Keep each lexer-delimited literal in one slot, rendering ``\verb`` and braced URLs."""
        end, closed = self.literals[cmd_pos]
        braced_url = name in _URL_COMMANDS and self.raw_tex.startswith("{", after_name)
        if not closed or not (name == "verb" or braced_url):
            return self._emit_opaque(cmd_pos, end, fmt_group=fmt_group, consume_args=False)
        inner = self.raw_tex[after_name + 1 : end - 1]
        kind: TwinSlotKind = "url" if braced_url else "code"
        tok = _format_inline_code(inner, self.ctx.format)
        self.emit_slot(kind, tok, cmd_pos, end, fmt_group=fmt_group)
        return end

    def _contains_region(self, start: int, end: int) -> bool:
        """Return whether an argument rendered as a single token hides a comment or literal."""
        return self.masked[start:end] != self.raw_tex[start:end]

    def _dispatch_non_tie_command(
        self, name: str, cmd_pos: int, after_name: int, *, fmt_group: int | None
    ) -> int:
        """Handle commands that do not absorb a preceding tie ``~``."""
        if cmd_pos in self.literals:
            return self._handle_literal(name, cmd_pos, after_name, fmt_group=fmt_group)
        if name in _ALL_FMT_WRAPPERS:
            return self._handle_fmt_wrapper(name, cmd_pos, after_name, fmt_group=fmt_group)
        if name == "texttt" and (grp := _read_braced(self.masked, after_name)) is not None:
            if self._contains_region(after_name, grp[3]):
                return self._emit_opaque(cmd_pos, grp[3], fmt_group=fmt_group, consume_args=False)
            tok = _format_inline_code(_unescape_texttt(grp[0]), self.ctx.format)
            self.emit_slot("code", tok, cmd_pos, grp[3], fmt_group=fmt_group)
            return grp[3]
        if name == "href":
            return self._handle_href(cmd_pos, after_name, fmt_group=fmt_group)
        if name in {"footnote", "footnotetext"}:
            return self._handle_footnote(cmd_pos, after_name, fmt_group=fmt_group)
        if name == "label" and (grp := _read_braced(self.masked, after_name)) is not None:
            self.anchors.append(
                TwinAnchor(
                    "label", self.raw_tex[cmd_pos : grp[3]], cmd_pos, grp[3], len(self.chars)
                )
            )
            return grp[3]
        return self._dispatch_simple_command(name, cmd_pos, after_name, fmt_group=fmt_group)

    def _handle_href(self, cmd_pos: int, after_name: int, *, fmt_group: int | None) -> int:
        r"""Project ``\href{url}{label}``."""
        url_grp = _read_braced(self.masked, after_name)
        if url_grp is None:
            return self._emit_opaque(cmd_pos, after_name, fmt_group=fmt_group)
        lbl_grp = _read_braced(self.masked, url_grp[3])
        if lbl_grp is None:
            return self._emit_opaque(cmd_pos, url_grp[3], fmt_group=fmt_group)
        if self._contains_region(after_name, lbl_grp[3]):
            return self._emit_opaque(cmd_pos, lbl_grp[3], fmt_group=fmt_group, consume_args=False)
        url = url_grp[0]
        label_text = lbl_grp[0]
        tok = f"[{label_text}]({url})" if self.ctx.format == "md" else label_text
        self.emit_slot("href", tok, cmd_pos, lbl_grp[3], fmt_group=fmt_group, href_url=url)
        return lbl_grp[3]

    def _handle_footnote(self, cmd_pos: int, after_name: int, *, fmt_group: int | None) -> int:
        r"""Project an inline ``\footnote{...}`` as a compact superscript/Markdown anchor."""
        cursor = _skip_optional_args(self.masked, after_name)
        grp = _read_braced(self.masked, cursor)
        if grp is None:
            return self._emit_opaque(cmd_pos, after_name, fmt_group=fmt_group)
        fn_num = self.ctx.footnote_number_at(cmd_pos)
        tok = to_superscript(fn_num) if self.ctx.format == "txt" else f"[^{fn_num}]"
        self.emit_slot("footnote_anchor", tok, cmd_pos, grp[3], fmt_group=fmt_group)
        return grp[3]

    def _after_optional_empty_group(self, pos: int) -> int:
        """Advance past a trailing ``{}`` group at ``pos`` if present."""
        return pos + 2 if self.raw_tex[pos : pos + 2] == "{}" else pos

    def _dispatch_text_or_space_command(
        self, name: str, cmd_pos: int, after_name: int, *, fmt_group: int | None
    ) -> int | None:
        """Handle single-char escapes, text escapes, line breaks, spaces and dots."""
        if name in _ESCAPED_CHARS:
            self.emit_char(_ESCAPED_CHARS[name], "esc", cmd_pos, after_name, fmt_group=fmt_group)
            return after_name
        if name in _TEXT_ESCAPE_COMMANDS:
            end_pos = self._after_optional_empty_group(after_name)
            self.emit_char(
                _TEXT_ESCAPE_COMMANDS[name], "esc", cmd_pos, end_pos, fmt_group=fmt_group
            )
            return end_pos
        if name == "\\":
            opt = _read_optional(self.masked, after_name)
            end_pos = opt[1] if opt is not None else after_name
            return self._emit_opaque(cmd_pos, end_pos, fmt_group=fmt_group, consume_args=False)
        if name in _SPACE_COMMANDS:
            self.emit_char(" ", "ws", cmd_pos, after_name, fmt_group=fmt_group)
            return after_name
        if name in _ZERO_WIDTH_COMMANDS:
            return self._after_optional_empty_group(after_name)
        if name in _DOTS_COMMANDS:
            end_pos = self._after_optional_empty_group(after_name)
            self.emit_char("…", "esc", cmd_pos, end_pos, fmt_group=fmt_group)
            return end_pos
        return None

    def _dispatch_simple_command(
        self, name: str, cmd_pos: int, after_name: int, *, fmt_group: int | None
    ) -> int:
        """Handle escapes, spacing, dots, accents, letter macros and zero-arg custom macros."""
        handled = self._dispatch_text_or_space_command(
            name, cmd_pos, after_name, fmt_group=fmt_group
        )
        if handled is not None:
            return handled
        if name in ACCENT_MARKS:
            res = self._handle_accent(name, cmd_pos, after_name, fmt_group=fmt_group)
            if res is not None:
                return res
        if name in LETTER_COMMANDS:
            end_pos = self._after_optional_empty_group(after_name)
            self.emit_slot("accent", LETTER_COMMANDS[name], cmd_pos, end_pos, fmt_group=fmt_group)
            return end_pos
        if name in self.ctx.macros:
            end_pos = self._after_optional_empty_group(after_name)
            self.emit_slot("macro", self.ctx.macros[name], cmd_pos, end_pos, fmt_group=fmt_group)
            return end_pos
        return self._emit_opaque(cmd_pos, after_name, fmt_group=fmt_group)

    def _handle_punctuation(self, pos: int, end: int, *, fmt_group: int | None) -> int | None:
        """Handle TeX typographic ligatures (``---``, ``--``, ```` `` ````, ``''``)."""
        two = self.raw_tex[pos : min(end, pos + 2)]
        three = self.raw_tex[pos : min(end, pos + 3)]
        if three == "---":
            self.emit_char("—", "esc", pos, pos + 3, fmt_group=fmt_group)
            return pos + 3
        if two == "--":
            self.emit_char("–", "esc", pos, pos + 2, fmt_group=fmt_group)
            return pos + 2
        if two == "``":
            self.emit_char("“", "esc", pos, pos + 2, fmt_group=fmt_group)
            return pos + 2
        if two == "''":
            self.emit_char("”", "esc", pos, pos + 2, fmt_group=fmt_group)
            return pos + 2
        return None

    def _consume_newline_ws(self, pos: int, end: int, *, fmt_group: int | None) -> int | None:
        """Collapse one single-line newline run (LF or CRLF) into a single space origin."""
        ws_match = re.match(r"[ \t]*\r?\n[ \t]*", self.raw_tex[pos:end])
        if ws_match is None:
            return None
        ws_end = pos + ws_match.end()
        if self.chars and self.chars[-1] != " " and ws_end < end:
            self.emit_char(" ", "ws", pos, ws_end, fmt_group=fmt_group)
        return ws_end

    def _scan_special(self, ch: str, pos: int, end: int, *, fmt_group: int | None) -> int | None:
        """Handle punctuation ligatures, newlines or grouping braces when matched."""
        if ch in {"-", "`", "'"}:
            return self._handle_punctuation(pos, end, fmt_group=fmt_group)
        if ch in "\r\n" or (
            ch in " \t"
            and (
                "\n" in self.raw_tex[pos : min(end, pos + 64)]
                or "\r" in self.raw_tex[pos : min(end, pos + 64)]
            )
        ):
            return self._consume_newline_ws(pos, end, fmt_group=fmt_group)
        if ch in "{}":
            self.anchors.append(TwinAnchor("brace", ch, pos, pos + 1, len(self.chars)))
            return pos + 1
        return None

    def _scan_one(self, pos: int, end: int, *, fmt_group: int | None) -> int:
        """Advance past one lexical unit starting at ``pos``."""
        raw = self.raw_tex
        ch = raw[pos]
        if ch == "%":
            return self._consume_comment(pos, end)
        if ch == "~":
            if pos + 1 < end and raw[pos + 1] == "\\":
                return self._handle_command(pos, end, lead_tie=True, fmt_group=fmt_group)
            self.emit_char(" ", "ws", pos, pos + 1, fmt_group=fmt_group)
            return pos + 1
        if ch == "\\":
            return self._handle_command(pos, end, lead_tie=False, fmt_group=fmt_group)
        if ch == "$":
            return self._handle_math(pos, end, fmt_group=fmt_group)
        special = self._scan_special(ch, pos, end, fmt_group=fmt_group)
        if special is not None:
            return special
        kind = "fmt_inner" if fmt_group is not None else "plain"
        self.emit_char(ch, kind, pos, pos + 1, fmt_group=fmt_group)
        return pos + 1

    def scan(self, start: int, end: int, *, fmt_group: int | None = None) -> None:
        """Project ``raw_tex[start:end]`` into ``self.chars`` and ``self.origins``."""
        pos = start
        while pos < end:
            pos = self._scan_one(pos, end, fmt_group=fmt_group)

    def finish(self) -> ProjectedBlock:
        """Finalize slot trailing context strings and return the immutable projection."""
        max_protected_end = max(
            [0, *(s.twin_end for s in self.slots), *(f.twin_end for f in self.fmt_spans)]
        )
        while (
            len(self.chars) > max_protected_end
            and self.chars[-1] == " "
            and self.origins[-1].kind in {"ws", "plain"}
        ):
            self.chars.pop()
            self.origins.pop()
        twin_text = "".join(self.chars)
        final_slots = tuple(
            TwinSlot(
                slot_id=s.slot_id,
                kind=s.kind,
                raw_tex=s.raw_tex,
                token=s.token,
                lead_tie=s.lead_tie,
                context_before=s.context_before,
                context_after=twin_text[s.twin_end : s.twin_end + _CONTEXT_WINDOW],
                twin_start=s.twin_start,
                twin_end=s.twin_end,
                tex_start=s.tex_start,
                tex_end=s.tex_end,
                href_url=s.href_url,
            )
            for s in self.slots
        )
        final_comments = tuple(
            TwinCommentAnchor(
                tex_start=c.tex_start,
                tex_end=c.tex_end,
                raw_comment=c.raw_comment,
                is_directive=c.is_directive,
                twin_pos=min(c.twin_pos, len(twin_text)),
            )
            for c in self.comments
        )
        final_anchors = tuple(
            TwinAnchor(
                kind=a.kind,
                raw_tex=a.raw_tex,
                tex_start=a.tex_start,
                tex_end=a.tex_end,
                twin_pos=min(a.twin_pos, len(twin_text)),
            )
            for a in self.anchors
        )
        return ProjectedBlock(
            twin_text=twin_text,
            origins=tuple(self.origins),
            slots=final_slots,
            fmt_spans=tuple(self.fmt_spans),
            comments=final_comments,
            anchors=final_anchors,
        )


def project_tex_block(
    raw_tex: str,
    ctx: ProjectionContext,
    *,
    saved_tokens: Mapping[int, str] | None = None,
) -> ProjectedBlock:
    """Project one raw LaTeX slice into twin text with exact character provenance."""
    regions, unclosed = source_regions(raw_tex)
    unclosed_starts = set(unclosed)
    projector = _Projector(
        raw_tex=raw_tex,
        ctx=ctx,
        masked=blank_regions(raw_tex, regions) if regions else raw_tex,
        literals={
            r.start: (r.end, r.start not in unclosed_starts) for r in regions if r.kind == "literal"
        },
        saved_tokens=saved_tokens,
    )
    projector.scan(0, len(raw_tex))
    return projector.finish()


def reproject_block_for_sync(
    block: TwinBlock,
    fmt: TwinFormat,
    macros: Mapping[str, str] | None = None,
) -> ProjectedBlock:
    """Recompute exact ``CharOrigin`` provenance for ``block`` matching ``block.twin_orig``."""
    saved_tokens = {slot.slot_id: slot.token for slot in block.slots}
    ctx = ProjectionContext(format=fmt, macros=dict(macros) if macros else {})
    return project_tex_block(block.raw_tex, ctx, saved_tokens=saved_tokens)


def _detect_sentence_per_line(raw_tex: str) -> bool:
    """Heuristically detect whether ``raw_tex`` uses one-sentence-per-line wrapping."""
    lines = [line.strip() for line in raw_tex.splitlines() if line.strip()]
    if len(lines) < 2:
        return False
    ended = sum(1 for line in lines[:-1] if line.endswith((".", "?", "!", ".)")))
    return ended >= max(1, len(lines) - 1)


def _block_render_affixes(raw: RawTwinBlock, fmt: TwinFormat) -> tuple[str, str]:
    """Build non-editable structural prefix/suffix strings for ``raw`` in ``fmt``."""
    if raw.kind == "title":
        return ("# ", "") if fmt == "md" else ("", "")
    if raw.kind == "abstract_header":
        return ("## ", "") if fmt == "md" else ("", "")
    if raw.kind == "heading":
        level = raw.heading_level or 2
        return (f"{'#' * level} ", "") if fmt == "md" else ("", "")
    if raw.kind == "caption":
        label = f"{raw.float_kind or 'Figure'} {raw.float_number or '1'} caption:"
        return (f"> **{label}** ", "") if fmt == "md" else (f"{label} ", "")
    if raw.kind == "footnote":
        label = f"Footnote {raw.footnote_number or 1}:"
        return (f"> **{label}** ", "") if fmt == "md" else (f"{label} ", "")
    if raw.kind == "list_item":
        indent = "  " * max(0, raw.list_depth - 1)
        marker = f"{raw.item_index}. " if raw.list_kind == "enumerate" else "- "
        return (indent + marker, "")
    return ("", "")


def project_segmentation(
    segmentation: DocumentSegmentation,
    fmt: TwinFormat,
) -> tuple[TwinBlock, ...]:
    """Project every segmented ``RawTwinBlock`` into finalized ``TwinBlock`` records."""
    ctx = ProjectionContext(
        format=fmt,
        aux_labels=segmentation.aux.labels,
        aux_label_families=segmentation.aux.label_families,
        aux_label_pages=segmentation.aux.label_pages,
        aux_bibcites=segmentation.aux.bibcites,
        fallback_labels=segmentation.fallback_labels,
        fallback_label_families=segmentation.fallback_label_families,
        macros=segmentation.macros,
        citation_authors=segmentation.citation_authors,
        footnote_numbers=segmentation.footnote_numbers,
    )
    blocks: list[TwinBlock] = []
    for index, raw in enumerate(segmentation.blocks, start=1):
        block_id = f"B{index:04d}"
        prefix, suffix = _block_render_affixes(raw, fmt)
        if not raw.syncable and raw.synthetic_text is not None:
            twin_orig = raw.synthetic_text
            blocks.append(
                TwinBlock(
                    id=block_id,
                    kind=raw.kind,
                    syncable=False,
                    non_syncable_reason=raw.non_syncable_reason,
                    file=raw.file,
                    start_offset=raw.start_offset,
                    end_offset=raw.end_offset,
                    inner_start_offset=raw.inner_start_offset,
                    inner_end_offset=raw.inner_end_offset,
                    start_line=raw.start_line,
                    end_line=raw.end_line,
                    heading_level=raw.heading_level,
                    list_kind=raw.list_kind,
                    list_depth=raw.list_depth,
                    render_prefix=prefix,
                    render_suffix=suffix,
                    sentence_per_line=False,
                    twin_orig=twin_orig,
                    twin_norm_hash=sha256_text(normalize_for_match(twin_orig)),
                    raw_tex="",
                    raw_tex_sha256=sha256_text(""),
                )
            )
            continue

        ctx.current_file = raw.file
        ctx.current_inner_start = raw.inner_start_offset
        projected = project_tex_block(raw.raw_tex, ctx)
        if not projected.twin_text.strip():
            continue
        trailing_anchors = tuple(
            TwinAnchor(
                kind="label",
                raw_tex=lbl_tex,
                tex_start=lbl_s - raw.inner_start_offset,
                tex_end=lbl_e - raw.inner_start_offset,
                twin_pos=len(projected.twin_text),
            )
            for lbl_tex, lbl_s, lbl_e in raw.trailing_labels
        )
        blocks.append(
            TwinBlock(
                id=block_id,
                kind=raw.kind,
                syncable=raw.syncable,
                non_syncable_reason=raw.non_syncable_reason,
                file=raw.file,
                start_offset=raw.start_offset,
                end_offset=raw.end_offset,
                inner_start_offset=raw.inner_start_offset,
                inner_end_offset=raw.inner_end_offset,
                start_line=raw.start_line,
                end_line=raw.end_line,
                heading_level=raw.heading_level,
                list_kind=raw.list_kind,
                list_depth=raw.list_depth,
                render_prefix=prefix,
                render_suffix=suffix,
                sentence_per_line=_detect_sentence_per_line(raw.raw_tex),
                twin_orig=projected.twin_text,
                twin_norm_hash=sha256_text(normalize_for_match(projected.twin_text)),
                raw_tex=raw.raw_tex,
                raw_tex_sha256=sha256_text(raw.raw_tex),
                slots=projected.slots,
                fmt_spans=projected.fmt_spans,
                comments=projected.comments,
                anchors=(*projected.anchors, *trailing_anchors),
            )
        )
    return tuple(blocks)


def render_twin_document(blocks: Sequence[TwinBlock]) -> str:
    """Render projected ``blocks`` into the final ``.txt`` or ``.md`` twin text."""
    lines: list[str] = []
    prev_kind: str | None = None
    for block in blocks:
        rendered = f"{block.render_prefix}{block.twin_orig}{block.render_suffix}"
        if not lines:
            lines.append(rendered)
        elif block.kind == "list_item" and prev_kind == "list_item":
            lines.append("\n" + rendered)
        else:
            lines.append("\n\n" + rendered)
        prev_kind = block.kind
    return "".join(lines) + ("\n" if lines else "")
