r"""Low-level inline LaTeX scanning and escaping helpers for prose-twin projection.

Private helper for ``tex.twin_projection``: reads comment-aware braced and optional command
arguments, scans control sequence names, formats inline code and simple math tokens, and
implements ``escape_for_latex`` and ``to_superscript``.
"""

from __future__ import annotations

import re

from ..core.twin_model import TwinFormat

_SUPERSCRIPT_DIGITS = str.maketrans("0123456789", "⁰¹²³⁴⁵⁶⁷⁸⁹")
_SIMPLE_MATH_SYMBOLS: dict[str, str] = {
    r"\times": "×",
    r"\to": "→",
    r"\rightarrow": "→",
    r"\leftarrow": "←",
    r"\uparrow": "↑",
    r"\downarrow": "↓",
    r"\le": "≤",
    r"\leq": "≤",
    r"\ge": "≥",
    r"\geq": "≥",
    r"\approx": "≈",
    r"\pm": "±",
    r"\neq": "≠",
    r"\ne": "≠",
}
_ARITH_TIMES_RE = re.compile(r"^[0-9]+(?:\s*\\times\s*[0-9]+)+$")
ESCAPED_CHARS = {"%": "%", "$": "$", "&": "&", "#": "#", "_": "_", "{": "{", "}": "}"}


def to_superscript(number: int) -> str:
    """Format a positive integer using Unicode superscript digits."""
    return str(number).translate(_SUPERSCRIPT_DIGITS)


def escape_for_latex(text: str) -> str:
    """Escape plain prose characters that are active in LaTeX."""
    mapping = {
        "\\": r"\textbackslash{}",
        "{": r"\{",
        "}": r"\}",
        "%": r"\%",
        "&": r"\&",
        "#": r"\#",
        "$": r"\$",
        "_": r"\_",
        "^": r"\textasciicircum{}",
        "~": r"\textasciitilde{}",
        "–": "--",
        "—": "---",
        "“": "``",
        "”": "''",
        "‘": "`",
        "’": "'",
        "…": r"\ldots{}",
        "\u00a0": " ",
    }
    return "".join(mapping.get(ch, ch) for ch in text)


def skip_comment_line(text: str, idx: int) -> int:
    """Advance past a ``%`` comment to the start of the next line (or EOF)."""
    nl = text.find("\n", idx)
    return len(text) if nl == -1 else nl + 1


def read_braced(text: str, pos: int) -> tuple[str, int, int, int] | None:
    """Read ``{...}`` at ``pos`` (ignoring ``%`` comments) -> ``(inner, s, e, after_end)``."""
    size = len(text)
    if pos >= size or text[pos] != "{":
        return None
    depth = 0
    idx = pos
    while idx < size:
        ch = text[idx]
        if ch == "\\" and idx + 1 < size:
            idx += 2
            continue
        if ch == "%":
            idx = skip_comment_line(text, idx)
            continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return text[pos + 1 : idx], pos + 1, idx, idx + 1
        idx += 1
    return None


def read_optional(text: str, pos: int) -> tuple[str, int] | None:
    """Read an optional ``[...]`` argument starting at ``pos`` (ignoring ``%`` comments)."""
    size = len(text)
    if pos >= size or text[pos] != "[":
        return None
    depth = 0
    brace_depth = 0
    idx = pos
    while idx < size:
        ch = text[idx]
        if ch == "\\" and idx + 1 < size:
            idx += 2
            continue
        if ch == "%":
            idx = skip_comment_line(text, idx)
            continue
        if ch in "{}":
            brace_depth = brace_depth + 1 if ch == "{" else max(0, brace_depth - 1)
        elif brace_depth == 0 and ch in "[]":
            depth += 1 if ch == "[" else -1
            if depth == 0:
                return text[pos + 1 : idx], idx + 1
        idx += 1
    return None


def skip_optional_args(text: str, pos: int) -> int:
    """Advance ``pos`` past zero or more ``[...]`` optional arguments."""
    cursor = pos
    while cursor < len(text):
        probe = cursor
        while probe < len(text) and text[probe] in " \t":
            probe += 1
        opt = read_optional(text, probe)
        if opt is None:
            break
        cursor = opt[1]
    return cursor


def unescape_texttt(inner: str) -> str:
    r"""Convert LaTeX escapes inside ``\texttt{...}`` to plain readable characters."""
    cleaned = inner.replace(r"\allowbreak{}", "").replace(r"\allowbreak", "").replace(r"\-", "")
    for esc, repl in ESCAPED_CHARS.items():
        cleaned = cleaned.replace("\\" + esc, repl)
    return cleaned


def format_inline_code(inner: str, fmt: TwinFormat) -> str:
    """Render unescaped inline code for ``txt`` or ``md``."""
    if fmt == "txt":
        return inner
    if "`" in inner:
        return f"`` {inner} ``"
    return f"`{inner}`"


def simple_math_token(inner: str) -> str | None:
    """Convert trivial single-symbol or digit-multiplication math to readable Unicode."""
    stripped = inner.strip()
    if stripped in _SIMPLE_MATH_SYMBOLS:
        return _SIMPLE_MATH_SYMBOLS[stripped]
    if _ARITH_TIMES_RE.fullmatch(stripped):
        return re.sub(r"\s*\\times\s*", "×", stripped)
    return None


def read_command_name(text: str, pos: int) -> tuple[str, int, bool]:
    r"""Read control sequence at ``pos`` (which points at ``\``) -> ``(name, end, starred)``."""
    size = len(text)
    if pos + 1 >= size:
        return "", size, False
    nxt = text[pos + 1]
    if nxt.isalpha() or nxt == "@":
        end = pos + 2
        while end < size and (text[end].isalpha() or text[end] == "@"):
            end += 1
        starred = end < size and text[end] == "*"
        return text[pos + 1 : end], end + (1 if starred else 0), starred
    return nxt, pos + 2, False
