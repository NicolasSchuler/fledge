r"""Metadata, ORCID identifiers and accessibility metadata (``MAN008``, ``MAN009``, ``MAN019``).

Title, author, affiliation, email, corresponding-author and ``\DocumentMetadata``
declarations are extracted by :mod:`latexprep.tex.literal_metadata` from the expanded
document. The policies here claim presence only, never per-author completeness or
identity; an ORCID checksum shows that an identifier is well formed, not that it belongs
to the author, and the ``\DocumentMetadata`` policy checks the source declaration rather
than the PDF's accessibility.
"""

from __future__ import annotations

import re

from ...core.finding_text import plural
from ...core.finding_weight import Weight
from ...core.findings import EvidenceKind, Finding
from ...core.options.manuscript_check_options import ManuscriptCheckOptions
from ...tex.expanded_document import ExpandedDocument
from ...tex.literal_metadata import (
    MetadataValue,
    accessibility_metadata,
    extract_metadata,
    is_orcid_command,
)
from ...tex.tex_lexer import Command
from ...tex.tex_spans import conditional_branches, in_conditional, opens_conditional
from ...tex.uncertainty_reasons import grouped_reason
from ._float_references import unread_text
from .policy_kernel import CheckOutcome, Policy, Reading, listing, policy_finding

_REQUIRED_METADATA = Policy(
    "manuscript.required_metadata", "Checked configured literal metadata presence."
)
_ORCID = Policy("manuscript.orcid", "Checked literal ORCID syntax and checksums.")
# Missing accessibility metadata warns; a declaration that could not be read only informs.
_DOCUMENT_METADATA = Policy(
    "manuscript.document_metadata",
    "The document asks for a tagged PDF with a document language.",
    Weight("warning", "info", EvidenceKind.DERIVED),
)
_ORCID_IDENTIFIER = re.compile(r"\d{4}-\d{4}-\d{4}-\d{3}[\dX]", re.ASCII)
_ORCID_URL_PREFIX = re.compile(r"^https://orcid\.org/")
# An ORCID has 15 digits followed by one check character (ISO 7064 MOD 11-2).
_ORCID_PAYLOAD_DIGITS = 15
_ORCID_MODULUS = 11
_ORCID_X_VALUE = 10  # the check value that is written as the letter X


def _branch_alternatives(document: ExpandedDocument, items: list[MetadataValue]) -> bool:
    r"""Return whether two declarations are the two branches of one ``\if…\else…\fi``.

    Then one of them runs whichever branch is taken, as with
    ``\ifdefined\cameraready\author{…}\else\author{Anonymous}\fi``. The conditional
    must not lie inside another one, and each declaration must give literal text.

    Args:
        document: The expanded document.
        items: The declarations of one field.

    Returns:
        Whether the declarations are such alternatives.
    """
    grouped = grouped_reason("metadata")
    if len(items) != 2 or any(not item.literal or grouped in item.uncertainty for item in items):
        return False
    first, second = items[0].start, items[1].start
    commands = document.commands
    for index, command in enumerate(commands):
        if command.start >= first:
            break
        if not opens_conditional(command) or in_conditional(document.conditionals, command.start):
            continue
        found = conditional_branches(commands, index)
        if found is None or len(found[0]) != 2:
            continue
        (then_start, then_end), (else_start, else_end) = found[0]
        if (
            then_start <= first < then_end
            and else_start <= second < else_end
            and not _nested_opener(commands, then_start, first)
            and not _nested_opener(commands, else_start, second)
        ):
            return True
    return False


def _nested_opener(commands: list[Command], start: int, offset: int) -> bool:
    """Return whether another conditional opens between a branch's start and a declaration."""
    return any(
        start <= command.start < offset and opens_conditional(command) for command in commands
    )


def _required_metadata_finding(
    document: ExpandedDocument,
    metadata: dict[str, list[MetadataValue]],
    graph_gaps: list[str],
    required: tuple[str, ...],
) -> Finding:
    """Check that each required metadata field has a literal, non-placeholder value.

    A field declared in both branches of one conditional is declared whichever branch
    runs; when one branch gives placeholder text, such as an anonymous review author,
    the result stays open and says so. A part of the project that was not read could
    declare a field that was not found, but cannot take away one that was, so the
    source-graph gaps matter only while a required field is unresolved.

    Args:
        document: The expanded document to read.
        metadata: The declarations of each field, as :func:`extract_metadata` reads them.
        graph_gaps: The source-graph gaps of the document.
        required: The metadata fields that must be present.

    Returns:
        The ``manuscript.required_metadata`` finding, whose details list every metadata
        field.
    """
    reasons: list[str] = []
    resolved: set[str] = set()
    for name in required:
        items = metadata[name]
        last = items[-1] if items else None
        if last is not None and last.present:
            # A clear last declaration proves the field declared whether declarations
            # add up, as acmart, amsart and REVTeX take one \author per author, or the
            # last one replaces the others, as \title does.
            resolved.add(name)
            continue
        if _branch_alternatives(document, items):
            resolved.add(name)
            reasons.extend(
                f"one branch of the conditional around {name} gives placeholder text "
                f"{item.value!r} at {item.path}:{item.line}"
                for item in items
                if item.placeholder or not item.value
            )
            continue
        # Without a clear last declaration, every unclear one may be the missing field.
        reasons.extend(reason for item in items for reason in item.uncertainty)
        if len(items) > 1 and any(item.value and not item.placeholder for item in items):
            reasons.append(f"multiple {name} declarations have unresolved combination semantics")
    if not resolved.issuperset(required):
        reasons.extend(graph_gaps)
    # Absent metadata could be declared by any construct the scan could not
    # read, so only a fully interpreted preamble confirms that it is missing.
    missing = (
        [
            {"field": name, "reason": "missing, empty or placeholder literal metadata"}
            for name in required
            if not any(item.value and not item.placeholder for item in metadata[name])
        ]
        if not reasons
        else []
    )
    count = plural(len(required), "required metadata field")
    # The details list every metadata field, so an unclear optional field is
    # reported evidence too and keeps the result from being waived.
    other_gaps = any(
        item.uncertainty
        for name, items in metadata.items()
        if name not in resolved
        for item in items
    )
    return policy_finding(
        _REQUIRED_METADATA,
        CheckOutcome(missing, reasons, other_gaps),
        failure=f"{len(missing)} of {count} missing or empty",
        named=listing("Missing", (item["field"] for item in missing)),
        details={
            "metadata": {
                name: [item.as_dict() for item in items] for name, items in metadata.items()
            },
            "required": list(required),
            "coverage": "Document-level presence; per-author completeness "
            "and identity are not established.",
        },
    )


def _orcid_checksum_valid(identifier: str) -> bool:
    """Check the ISO 7064 MOD 11-2 character of a syntactically valid ORCID identifier.

    Args:
        identifier: The identifier without URL prefix, in ``0000-0000-0000-000X`` form.

    Returns:
        ``True`` when the last character is the check character of the first 15 digits.
    """
    digits = identifier.replace("-", "")
    total = 0
    for digit in digits[:_ORCID_PAYLOAD_DIGITS]:
        total = (total + int(digit)) * 2
    check = (_ORCID_MODULUS + 1 - total % _ORCID_MODULUS) % _ORCID_MODULUS
    return digits[-1] == ("X" if check == _ORCID_X_VALUE else str(check))


def _orcid_finding(document: ExpandedDocument, *, authors_found: bool) -> Finding:
    r"""Check the syntax and checksum of each literal ORCID identifier.

    Every command that takes an ORCID iD is read, in either branch of a conditional: a
    checksum is wrong whichever branch runs. An argument that is not literal, such as a
    macro or the ``#1`` of a definition, is an interpretation gap. Other commands do not
    hide an identifier from this check: one that passes it on carries it as literal text
    in a command whose name holds "orcid". An ``https://orcid.org/`` prefix is accepted.
    Identifiers sit with the authors, so once an author declaration was read, a construct
    that the source checks only suspect of hiding something is no gap. Text that was not
    read at all, such as a file that could not be included, may still hold an identifier.

    Args:
        document: The expanded document.
        authors_found: Whether a literal author declaration runs where it stands.

    Returns:
        The ``manuscript.orcid`` finding, failed for every invalid identifier.
    """
    identifiers = []
    invalid = []
    reasons = unread_text(document, [])[0] if authors_found else list(document.graph_uncertainty)
    for command in document.commands:
        if command.named or not is_orcid_command(command) or not command.arguments:
            continue
        value = command.arguments[0].value.strip()
        if "\\" in value or "#" in value:
            reasons.append(f"ORCID in \\{command.name} is not a literal argument")
            continue
        identifier = _ORCID_URL_PREFIX.sub("", value)
        syntax = bool(_ORCID_IDENTIFIER.fullmatch(identifier))
        checksum = syntax and _orcid_checksum_valid(identifier)
        item = document.located(
            command.start, identifier=value, syntax_valid=syntax, checksum_valid=checksum
        )
        identifiers.append(item)
        if not syntax or not checksum:
            invalid.append(item)
    count = plural(len(identifiers), "literal ORCID identifier")
    return policy_finding(
        _ORCID,
        CheckOutcome(invalid, reasons),
        failure=f"{len(invalid)} of {count} invalid",
        details={
            "identifiers": identifiers,
            "identity": "Checksum validity does not establish ownership or identity.",
        },
    )


def metadata_checks(reading: Reading, options: ManuscriptCheckOptions) -> list[Finding]:
    """Run the required-metadata and ORCID policies that are switched on.

    Args:
        reading: The expanded document and its document-wide interpretation gaps.
        options: ``required_metadata`` names the required fields, and ``check_orcid``
            switches on the ORCID policy.

    Returns:
        The required-metadata finding and then the ORCID finding, each when switched on.
    """
    if not options.required_metadata and not options.check_orcid:
        return []
    document = reading.document
    metadata, graph_gaps = extract_metadata(document)
    results = []
    if options.required_metadata:
        results.append(
            _required_metadata_finding(document, metadata, graph_gaps, options.required_metadata)
        )
    if options.check_orcid:
        found = any(item.present for item in metadata["author"])
        results.append(_orcid_finding(document, authors_found=found))
    return results


def document_metadata_checks(reading: Reading, options: ManuscriptCheckOptions) -> list[Finding]:
    r"""Require a ``\DocumentMetadata`` declaration for a tagged PDF with a language.

    Args:
        reading: The expanded document.
        options: ``require_document_metadata`` switches the policy on.

    Returns:
        One ``manuscript.document_metadata`` finding, or an empty list when the policy is
        off.
    """
    if not options.require_document_metadata:
        return []
    metadata = accessibility_metadata(reading.document)
    violations = [{**metadata.location, "missing": metadata.missing}] if metadata.missing else []
    return [
        policy_finding(
            _DOCUMENT_METADATA,
            CheckOutcome(violations, metadata.uncertainty),
            failure="The document does not ask for a tagged PDF with a language",
            named=listing("Missing", metadata.missing),
            details={
                "scope": "The literal \\DocumentMetadata declaration before \\documentclass; "
                "the PDF's tagging and accessibility are not established.",
            },
        )
    ]
