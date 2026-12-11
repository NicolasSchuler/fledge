"""Export reviewable ``[[bibliography_transform.field_edits]]`` TOML drafts from online findings.

Never modifies any ``.bib`` file; emits human-reviewable TOML blocks suitable for
``fledge prepare --config draft.toml`` so researchers can inspect and approve each change.
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from pathlib import Path

from ..core.file_safety import write_new_file
from ..core.findings import Finding
from ..core.text_safety import escape_single_line_text
from ..tex.bibtex_syntax import DOI_PATTERN

_PROHIBITED_TOML_CONTROLS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_VALID_VENUE_FIELDS = frozenset({"journal", "journaltitle", "booktitle"})


def _toml_str(value: str) -> str:
    """Encode ``value`` as a valid single-line TOML basic string."""
    # Reject or replace lone UTF-16 surrogates that cannot be encoded as valid UTF-8.
    clean = value.encode("utf-8", errors="replace").decode("utf-8")
    encoded = json.dumps(clean, ensure_ascii=False)
    # TOML basic strings forbid raw U+007F (DEL) and other unescaped control chars.
    return _PROHIBITED_TOML_CONTROLS.sub(lambda m: f"\\u{ord(m.group(0)):04x}", encoded)


def _edits_from_metadata_mismatch(finding: Finding) -> list[tuple[str, str, str, str, str]]:
    """Extract reviewable ``(key, field, expected, replacement, note)`` edits from ``NET002``."""
    entry = finding.details.get("citation_key") or finding.details.get("entry")
    comparisons = finding.details.get("comparisons")
    raw_provider = finding.details.get("provider")
    provider = (
        raw_provider if isinstance(raw_provider, str) and raw_provider.strip() else "Crossref"
    )
    raw_venue_field = finding.details.get("venue_field")
    venue_field = (
        raw_venue_field
        if isinstance(raw_venue_field, str) and raw_venue_field in _VALID_VENUE_FIELDS
        else None
    )
    if not isinstance(entry, str) or not isinstance(comparisons, dict):
        return []
    edits: list[tuple[str, str, str, str, str]] = []
    for field_name in ("title", "year", "venue"):
        row = comparisons.get(field_name)
        if not isinstance(row, dict) or row.get("matches") is not False:
            continue
        local_vals = row.get("local")
        remote_vals = row.get("remote")
        if (
            isinstance(local_vals, list)
            and len(local_vals) == 1
            and isinstance(remote_vals, list)
            and len(remote_vals) == 1
            and isinstance(local_vals[0], str)
            and isinstance(remote_vals[0], str)
        ):
            if field_name == "venue":
                if venue_field is None:
                    continue
                bib_field = venue_field
            else:
                bib_field = field_name
            edits.append(
                (
                    entry,
                    bib_field,
                    local_vals[0],
                    remote_vals[0],
                    f"{finding.code} ({provider} metadata mismatch)",
                )
            )
    return edits


def _edit_from_candidate(finding: Finding) -> tuple[str, str, str | None, str, str] | None:
    """Extract only a proposed missing DOI supported by a completed candidate search."""
    if (
        finding.incomplete
        or finding.details.get("outcome") != "candidate"
        or finding.details.get("doi_edit_eligible") is not True
    ):
        return None
    entry = finding.details.get("citation_key") or finding.details.get("entry")
    candidates = finding.details.get("candidates")
    if not isinstance(entry, str) or not isinstance(candidates, list) or len(candidates) != 1:
        return None
    top = candidates[0]
    if not isinstance(top, dict):
        return None
    doi = top.get("doi")
    if not isinstance(doi, str) or not DOI_PATTERN.fullmatch(doi.strip()):
        return None
    sim = top.get("title_similarity")
    if not isinstance(sim, int | float) or isinstance(sim, bool) or not 0 <= sim <= 1:
        return None
    note = f"{finding.code} candidate (title similarity {sim})"
    return (entry, "doi", None, doi.strip(), note)


def _collect_bib_edits(
    findings: Sequence[Finding],
) -> list[tuple[str, str, str | None, str, str]]:
    """Collect deduplicated ``(key, field, expected, replacement, note)`` rows from findings."""
    rows: dict[tuple[str, str], tuple[str, str, str | None, str, str] | None] = {}
    for finding in findings:
        if finding.status != "failed":
            continue
        candidates: list[tuple[str, str, str | None, str, str]] = []
        if finding.rule == "online.metadata":
            candidates.extend(_edits_from_metadata_mismatch(finding))
        elif finding.rule == "online.missing_doi":
            cand = _edit_from_candidate(finding)
            if cand is not None:
                candidates.append(cand)
        for item in candidates:
            key = (item[0], item[1])
            previous = rows.setdefault(key, item)
            # A draft names only the citation key and field. Conflicting documents
            # cannot be disambiguated by that interface.
            if previous is not None and previous[2:4] != item[2:4]:
                rows[key] = None
    return [row for row in rows.values() if row is not None]


def render_bib_edits_toml(findings: Sequence[Finding]) -> str:
    """Render reviewable ``[[bibliography_transform.field_edits]]`` TOML blocks from findings."""
    rows = _collect_bib_edits(findings)
    lines = [
        "# Reviewable bibliography edit proposals generated by Fledge.",
        "# Inspect every entry carefully before passing this file to `fledge prepare --config`.",
        "",
    ]
    if not rows:
        lines.append("# No actionable bibliography field edit candidates were found.")
        return "\n".join(lines) + "\n"
    for key, field_name, expected, replacement, note in rows:
        lines.append(f"# {escape_single_line_text(note)}")
        lines.append("[[bibliography_transform.field_edits]]")
        lines.append(f"key = {_toml_str(key)}")
        lines.append(f"field = {_toml_str(field_name)}")
        if expected is not None:
            lines.append(f"expected = {_toml_str(expected)}")
        else:
            lines.append("expected_absent = true")
        lines.append(f"replacement = {_toml_str(replacement)}")
        lines.append("")
    return "\n".join(lines)


def write_bib_edits_draft(path: Path, findings: Sequence[Finding]) -> None:
    """Write a reviewable ``[[bibliography_transform.field_edits]]`` TOML draft to a new file."""
    write_new_file(path, render_bib_edits_toml(findings).encode("utf-8"))
