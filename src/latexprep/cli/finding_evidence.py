"""The place of a finding and the evidence excerpt that reports show for it.

Checkers keep their evidence in detail lists behind a generic message. Reports show the
first few items of such a list as an ``Evidence:`` line, unless the line would only
repeat what the message or the place already says. The text is not escaped; each
renderer sanitizes it for its medium.
"""

from __future__ import annotations

import re
from collections.abc import Mapping

from ..core.findings import DetailKey, Finding

# Checkers keep their evidence in these detail lists behind a generic message.
_EVIDENCE_KEYS = (
    "matches",
    DetailKey.VIOLATIONS,
    "missing",
    "entries",
    DetailKey.CHANGED_PAGES,
    DetailKey.DIFFERING_PAGES,
    "nonembedded",
    "below_minimum",
    "candidates",
    "issues",
)
_EVIDENCE_PAGE_KEYS = frozenset({DetailKey.CHANGED_PAGES, DetailKey.DIFFERING_PAGES})
_EVIDENCE_ITEMS = 3
_EVIDENCE_LABEL_CHARS = 120
_EVIDENCE_NAME_KEYS = ("name", "key", "reference", "label", "doi", DetailKey.REASON)
# A name continues across these characters: an excerpt that the message holds only inside
# a longer name, such as "a.tex" inside "data.tex" or "sub/a.tex", says something new.
_NAME_BEFORE = r"(?<![\w./\\-])"
_NAME_AFTER = r"(?![\w/\\-]|\.\w)"


def finding_place(finding: Finding) -> str:
    """Name the file and line of a finding, or ``project`` when it has no file."""
    place = finding.path or "project"
    return f"{place}:{finding.line}" if finding.line is not None else place


def _clipped(text: str, limit: int) -> str:
    """Shorten ``text`` to ``limit`` characters, ending in an ellipsis when it was cut."""
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _evidence_label(item: object, *, pages: bool) -> str | None:
    """Name one evidence item in a few words.

    A mapping is named by its file and line and its page, by its reason and page when it
    has no file, or else by the first of ``_EVIDENCE_NAME_KEYS`` it holds.

    Args:
        item: The evidence item: a number, a text or a mapping.
        pages: Whether a number is a page number.

    Returns:
        The label, clipped to ``_EVIDENCE_LABEL_CHARS`` characters, or ``None`` when the item
        names nothing.
    """
    label: object = None
    if isinstance(item, bool):
        return None
    if isinstance(item, int):
        label = f"page {item}" if pages else str(item)
    elif isinstance(item, str):
        label = item
    elif isinstance(item, Mapping):
        location = next(
            (item[key] for key in (DetailKey.PATH, "file") if isinstance(item.get(key), str)), ""
        )
        if location and type(item.get(DetailKey.LINE)) is int:
            location = f"{location}:{item[DetailKey.LINE]}"
        if type(item.get(DetailKey.PAGE)) is int:
            page = f"page {item[DetailKey.PAGE]}"
            reason = item.get(DetailKey.REASON)
            if location:
                location = f"{location} ({page})"
            elif isinstance(reason, str) and reason:
                # Without a file, the reason is the only thing that says what the page shows.
                suffix = f" ({page})"
                location = _clipped(reason, _EVIDENCE_LABEL_CHARS - len(suffix)) + suffix
            else:
                location = page
        label = location or next(
            (item[key] for key in _EVIDENCE_NAME_KEYS if isinstance(item.get(key), str)), ""
        )
    if not isinstance(label, str) or not label:
        return None
    return _clipped(label, _EVIDENCE_LABEL_CHARS)


def _names(message: str, listed: str) -> bool:
    """Return whether ``message`` holds ``listed`` as whole names, not inside longer ones."""
    return re.search(_NAME_BEFORE + re.escape(listed) + _NAME_AFTER, message) is not None


def evidence_excerpt(finding: Finding) -> str:
    """Excerpt the recorded evidence of an unresolved finding, for display only.

    Only the first few items of the first populated list among a fixed set of
    detail keys are summarized; the caller must sanitize the text for its medium. An
    excerpt that only repeats what the finding already says is left out: the files a
    missing-file message says it looked for, or the one place the finding is at.

    Returns:
        The distinct item labels joined by commas, with a count of the items left out,
        or an empty string for a passed finding, one without such evidence or one whose
        message or place holds the same labels.
    """
    if finding.status == "passed":
        return ""
    for key in _EVIDENCE_KEYS:
        items = finding.details.get(key)
        if not isinstance(items, (list, tuple)) or not items:
            continue
        hidden = 0
        count = finding.details.get(DetailKey.VIOLATION_COUNT)
        if key == DetailKey.VIOLATIONS and type(count) is int and count > len(items):
            hidden = count - len(items)
        labels = [_evidence_label(item, pages=key in _EVIDENCE_PAGE_KEYS) for item in items]
        shown = list(dict.fromkeys(label for label in labels if label is not None))[
            :_EVIDENCE_ITEMS
        ]
        if shown:
            listed = ", ".join(shown)
            hidden += sum(label not in shown for label in labels)
            if _names(finding.message, listed) or (not hidden and listed == finding_place(finding)):
                return ""
            return listed + (f" (+{hidden} more)" if hidden else "")
    return ""
