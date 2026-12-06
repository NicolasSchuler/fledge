"""Validated option schema for explicit scoped review decisions (``[reporting]``).

Owns ``ReviewRule`` and ``ReportingOptions``. Evaluating decisions against findings and
reports lives in ``review_policy``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import ClassVar

from ..errors import SettingsError
from ..path_safety import is_relative_posix_path
from ..rules.rules import BY_CODE
from ..text_safety import is_unsafe_character
from .option_config import POSITIVE_INTEGER, Bounds, require_records, require_text, validate_scalars

# Characters of a decision's reason, and decisions in one list.
_MAX_REASON_CHARACTERS = 4096
_MAX_REVIEW_DECISIONS = 1024


@dataclass(frozen=True, slots=True)
class ReviewRule:
    """An exact diagnostic code and optional conjunctive location constraints.

    Paths are literal project-relative paths, never globs. Endpoints are inclusive;
    a start without an end selects one line/page. Missing evidence never matches a
    constrained location, and a sampled aggregate cannot establish complete scope.
    Construction raises ``SettingsError`` when a field does not match its type or bounds,
    the code is not registered, the reason is empty or too long, a path or document is not
    a literal safe relative path, the stage is empty or holds control characters, an end
    lacks a start or precedes it, or ``line_start`` comes without ``path``.

    Attributes:
        FIELD_BOUNDS: The bounds :func:`validate_scalars` applies to the line and page
            fields.
        code: The exact registered check code a finding must carry.
        reason: The nonempty explanation of the decision.
        path: The literal project-relative path a finding must name.
        line_start: The first selected line; requires ``path``.
        line_end: The last selected line.
        page_start: The first selected page.
        page_end: The last selected page.
        stage: The stage a finding must come from.
        document: The document a finding must belong to.
    """

    FIELD_BOUNDS: ClassVar[dict[str, Bounds]] = {
        "line_start": POSITIVE_INTEGER,
        "line_end": POSITIVE_INTEGER,
        "page_start": POSITIVE_INTEGER,
        "page_end": POSITIVE_INTEGER,
    }

    code: str
    reason: str
    path: str | None = None
    line_start: int | None = None
    line_end: int | None = None
    page_start: int | None = None
    page_end: int | None = None
    stage: str | None = None
    document: str | None = None

    def __post_init__(self) -> None:
        validate_scalars(self)
        if not isinstance(self.code, str) or self.code not in BY_CODE:
            raise SettingsError("code must be an exact registered check code", ("code",))
        require_text(
            "reason",
            self.reason,
            expected="a nonempty explanation",
            max_length=_MAX_REASON_CHARACTERS,
        )
        for name in ("path", "document"):
            value = getattr(self, name)
            if value is not None and (
                not isinstance(value, str)
                or not is_relative_posix_path(value, characters="literal")
            ):
                raise SettingsError(f"{name} must be a literal safe relative path", (name,))
        require_text("stage", self.stage, expected="nonempty text", allow_none=True)
        if self.stage is not None and any(map(is_unsafe_character, self.stage)):
            raise SettingsError("stage must not contain control characters", ("stage",))
        for kind in ("line", "page"):
            start, end = getattr(self, f"{kind}_start"), getattr(self, f"{kind}_end")
            if end is not None and (start is None or end < start):
                raise SettingsError(
                    f"{kind}_end needs a {kind}_start that is not after it",
                    (f"{kind}_start", f"{kind}_end"),
                )
        if self.line_start is not None and self.path is None:
            raise SettingsError("line_start requires an exact path", ("line_start", "path"))


@dataclass(frozen=True, slots=True)
class ReportingOptions:
    """The explicit review decisions in the settings.

    Construction raises ``SettingsError`` when a list is not a tuple of distinct
    decisions or holds more than ``_MAX_REVIEW_DECISIONS`` of them.

    Attributes:
        suppressions: Decisions that suppress an advisory.
        accepted_exceptions: Decisions that accept a failure as a reviewed exception.
    """

    suppressions: tuple[ReviewRule, ...] = ()
    accepted_exceptions: tuple[ReviewRule, ...] = ()

    def __post_init__(self) -> None:
        for name in ("suppressions", "accepted_exceptions"):
            require_records(
                name,
                getattr(self, name),
                ReviewRule,
                max_items=_MAX_REVIEW_DECISIONS,
                distinct_by=lambda rule: rule,
                distinct_description="decision",
            )
