r"""Cross-document ``xr``/``xr-hyper`` checks and arXiv ``00README`` validation/emission.

Owns:
- Parsing literal ``\externaldocument[prefix]{target}`` commands and verifying that each
  ``<target>.aux`` file exists (relative to the compilation directory), parses cleanly
  including bounded ``\@input`` child ``.aux`` files, and defines every prefixed reference.
- Validating existing ``00README.json`` / ``00README.XXX`` arXiv manifests against the
  selected main file and supported arXiv TeX compilers.
- Generating deterministic ``00README.json`` bytes for ``source_transforms.emit_arxiv_readme``.
"""

from __future__ import annotations

import json
import posixpath
import re
from collections.abc import Iterable, Iterator, Sequence
from pathlib import Path, PurePosixPath
from typing import NamedTuple

from ...core.errors import PreparationError
from ...core.file_safety import read_regular_file
from ...core.findings import EvidenceKind, Finding
from ...core.path_safety import is_contained, is_relative_posix_path
from ...core.setting_choices import Engine
from ...tex.dead_regions import dead_spans_for_expanded
from ...tex.expanded_document import ExpandedDocument, commands_before_end
from ...tex.literal_text import LABEL_COMMANDS, REFERENCE_COMMANDS, reference_labels
from ...tex.source_loading import scan_decoded_source
from ...tex.tex_lexer import MAX_SOURCE_BYTES, Command, ParseLimitExceeded
from ...tex.tex_spans import definition_spans, in_half_open_span

_NEWLABEL_RE = re.compile(r"\\newlabel\{([^{}]+)\}")
_AUX_INPUT_RE = re.compile(r"\\@input\{([^{}\\]+)\}")
_MAX_AUX_DEPTH = 8
_MAX_AUX_FILES = 64
# Compilers documented by arXiv's 00README.json specification (info.arxiv.org/help/00README.html).
_ARXIV_SUPPORTED_COMPILERS: frozenset[str] = frozenset(
    {
        "pdflatex",
        "xelatex",
        "latex",
        "latex+dvips_ps2pdf",
        "tex",
        "tex+dvips_ps2pdf",
        "pdftex",
        "pdfetex",
    }
)
_ENGINE_TO_ARXIV_COMPILER: dict[str, str] = {
    "pdflatex": "pdflatex",
    "xelatex": "xelatex",
    "latex": "latex",
}


class ExternalDocumentRef(NamedTuple):
    r"""One literal ``\externaldocument[prefix]{target}`` declaration."""

    prefix: str
    aux_path: str
    path: str | None
    line: int | None


def _resolve_aux_rel(root: Path, aux_rel: str, main_dir: PurePosixPath) -> str | None:
    """Resolve ``aux_rel`` against ``main_dir`` first, then ``root``, within ``root``."""
    candidates: list[str] = []
    if main_dir != PurePosixPath("."):
        joined = posixpath.normpath((main_dir / aux_rel).as_posix())
        if is_relative_posix_path(joined, normalized=True):
            candidates.append(joined)
    if is_relative_posix_path(aux_rel):
        normalized = posixpath.normpath(aux_rel)
        if normalized not in candidates:
            candidates.append(normalized)
    for rel in candidates:
        if is_contained(root, root / rel, regular_file=True):
            return rel
    return None


_ROOT_DIR = PurePosixPath(".")


def _read_one_aux(root: Path, rel: str, budget_left: int) -> str | None:
    """Read one contained regular ``.aux`` file within ``budget_left`` bytes."""
    candidate = root / rel
    if budget_left <= 0 or not is_contained(root, candidate, regular_file=True):
        return None
    try:
        raw = read_regular_file(candidate, budget_left, root=root)
        return raw.decode("utf-8", errors="replace")
    except OSError:
        return None


def _collect_aux_tree(root: Path, start_rel: str) -> tuple[set[str], set[str]] | None:
    r"""Collect ``(aux_paths, labels)`` starting from ``start_rel``, following ``\@input``."""
    if not is_relative_posix_path(start_rel) or not is_contained(
        root, root / start_rel, regular_file=True
    ):
        return None
    visited: set[str] = set()
    labels: set[str] = set()
    total_bytes = 0
    stack: list[tuple[str, int]] = [(PurePosixPath(start_rel).as_posix(), 0)]
    while stack:
        rel, depth = stack.pop()
        if rel in visited or depth > _MAX_AUX_DEPTH or len(visited) >= _MAX_AUX_FILES:
            continue
        text = _read_one_aux(root, rel, MAX_SOURCE_BYTES - total_bytes)
        if text is None:
            if not visited:
                return None
            continue
        visited.add(rel)
        total_bytes += len(text.encode("utf-8"))
        labels.update(match.group(1).removesuffix("@cref") for match in _NEWLABEL_RE.finditer(text))
        base_dir = PurePosixPath(rel).parent
        for match in _AUX_INPUT_RE.finditer(text):
            resolved = _resolve_aux_rel(root, match.group(1).strip(), base_dir)
            if resolved is not None and resolved not in visited:
                stack.append((resolved, depth + 1))
    return visited, labels


def _aux_targets(text: str, commands: Sequence[Command]) -> Iterator[tuple[Command, str]]:
    """Yield the literal auxiliary targets used by both diagnostics and retention."""
    definitions = definition_spans(text, commands)
    dead = dead_spans_for_expanded(text, commands)
    for command in commands:
        if (
            command.name != "externaldocument"
            or command.named
            or not command.arguments
            or in_half_open_span(definitions, command.start)
            or in_half_open_span(dead, command.start)
        ):
            continue
        raw_target = command.arguments[0].value.strip()
        if not raw_target or "\\" in raw_target:
            continue
        aux_rel = raw_target if raw_target.endswith(".aux") else f"{raw_target}.aux"
        yield command, aux_rel


def external_document_targets(document: ExpandedDocument) -> list[ExternalDocumentRef]:
    r"""Extract literal ``\externaldocument[prefix]{target}`` declarations from ``document``."""
    targets: list[ExternalDocumentRef] = []
    for command, aux_rel in _aux_targets(document.text, document.commands):
        target_start = command.arguments[0].start
        prefix_opts = [opt for opt in command.options if opt.start < target_start]
        prefix = prefix_opts[0].value.strip() if prefix_opts else ""
        loc = document.location(command.start)
        targets.append(ExternalDocumentRef(prefix, aux_rel, loc.path, loc.line))
    return targets


def external_document_aux_files(root: Path, document: ExpandedDocument) -> set[str]:
    r"""Return existing project-relative ``.aux`` paths referenced by ``\externaldocument``."""
    main_dir = (
        PurePosixPath(document.graph.main).parent if document.graph.main else PurePosixPath(".")
    )
    found: set[str] = set()
    for target in external_document_targets(document):
        resolved = _resolve_aux_rel(root, target.aux_path, main_dir)
        if resolved is None:
            continue
        collected = _collect_aux_tree(root, resolved)
        if collected is not None:
            found.update(collected[0])
    return found


def external_document_aux_files_in_sources(
    root: Path, rel_paths: Iterable[str], *, main: str | None = None
) -> set[str]:
    r"""Find existing ``.aux`` files referenced by ``\externaldocument`` in ``rel_paths``."""
    main_dir = PurePosixPath(main).parent if main else PurePosixPath(".")
    found: set[str] = set()
    for rel in rel_paths:
        if PurePosixPath(rel).suffix.lower() not in {".tex", ".ltx", ".latex"}:
            continue
        candidate = root / rel
        if not is_contained(root, candidate, regular_file=True):
            continue
        try:
            text = read_regular_file(candidate, MAX_SOURCE_BYTES).decode("utf-8", errors="replace")
            if r"\externaldocument" not in text:
                continue
            source = scan_decoded_source(text)
        except (OSError, ParseLimitExceeded):
            continue
        rel_dir = PurePosixPath(rel).parent
        for _, aux_rel in _aux_targets(source.masked, commands_before_end(source)):
            resolved = _resolve_aux_rel(root, aux_rel, main_dir) or _resolve_aux_rel(
                root, aux_rel, rel_dir
            )
            if resolved is not None:
                collected = _collect_aux_tree(root, resolved)
                if collected is not None:
                    found.update(collected[0])
    return found


def _read_aux_labels(
    root: Path, aux_rel: str, *, main_dir: PurePosixPath = _ROOT_DIR
) -> set[str] | None:
    r"""Read ``\newlabel`` keys from ``aux_rel`` (and ``\@input`` children) inside ``root``."""
    resolved = _resolve_aux_rel(root, aux_rel, main_dir)
    if resolved is None:
        return None
    collected = _collect_aux_tree(root, resolved)
    return collected[1] if collected is not None else None


def _document_labels_and_refs(
    document: ExpandedDocument,
) -> tuple[set[str], list[tuple[str, str | None, int | None]]]:
    r"""Collect local ``\label`` keys and literal cross-reference keys with source locations."""
    definitions = definition_spans(document.text, document.commands)
    local_labels: set[str] = set()
    refs: list[tuple[str, str | None, int | None]] = []
    for command in document.commands:
        if in_half_open_span(definitions, command.start):
            continue
        if command.name in LABEL_COMMANDS and command.arguments:
            local_labels.add(command.arguments[0].value.strip())
        elif command.name in REFERENCE_COMMANDS:
            loc = document.location(command.start)
            refs.extend(
                (arg.value.strip(), loc.path, loc.line) for arg in reference_labels(command)
            )
    return local_labels, refs


def external_document_findings(root: Path, document: ExpandedDocument) -> list[Finding]:
    r"""Verify ``\externaldocument`` ``.aux`` files and prefixed cross-references (``TEX021``)."""
    targets = external_document_targets(document)
    if not targets:
        return []
    main_dir = (
        PurePosixPath(document.graph.main).parent if document.graph.main else PurePosixPath(".")
    )
    findings: list[Finding] = []
    loaded: list[tuple[ExternalDocumentRef, set[str]]] = []
    for target in targets:
        labels = _read_aux_labels(root, target.aux_path, main_dir=main_dir)
        if labels is None:
            findings.append(
                Finding(
                    "source.external_documents",
                    f"\\externaldocument target {target.aux_path!r} is missing from the project; "
                    "cross-document references will compile as ??.",
                    severity="warning",
                    status="failed",
                    path=target.path,
                    line=target.line,
                    evidence_kind=EvidenceKind.DERIVED,
                    suggestion=(
                        f"Compile the external document and ship {target.aux_path} beside the "
                        "manuscript so xr/xr-hyper can resolve labels."
                    ),
                    details={
                        "aux_path": target.aux_path,
                        "prefix": target.prefix,
                        "kind": "missing_aux",
                    },
                )
            )
            continue
        loaded.append((target, labels))
    local_labels, refs = _document_labels_and_refs(document)
    for target, ext_labels in loaded:
        if not target.prefix:
            continue
        for key, ref_path, ref_line in refs:
            if not key.startswith(target.prefix) or key in local_labels:
                continue
            stripped = key.removeprefix(target.prefix)
            if stripped not in ext_labels:
                findings.append(
                    Finding(
                        "source.external_documents",
                        f"External cross-reference {key!r} (prefix {target.prefix!r}) is not "
                        f"defined in {target.aux_path}.",
                        severity="warning",
                        status="failed",
                        path=ref_path,
                        line=ref_line,
                        evidence_kind=EvidenceKind.DERIVED,
                        suggestion=(
                            f"Rebuild {target.aux_path} from the latest supplement/companion "
                            "document or correct the label key."
                        ),
                        details={
                            "aux_path": target.aux_path,
                            "prefix": target.prefix,
                            "key": key,
                            "kind": "missing_label",
                        },
                    )
                )
    return findings


def _readme_finding(
    message: str,
    *,
    path: str = "00README.json",
    suggestion: str | None = None,
    details: dict[str, object] | None = None,
) -> Finding:
    """Create a consistent advisory ``PKG009`` finding."""
    return Finding(
        "package.arxiv_readme",
        message,
        severity="warning",
        status="failed",
        path=path,
        evidence_kind=EvidenceKind.DERIVED,
        suggestion=suggestion,
        details=details or {},
    )


def _validate_readme_sources(root: Path, main: str, sources: object) -> list[Finding]:
    """Validate ``sources`` entries in ``00README.json`` for schema, toplevel and files."""
    if sources is None:
        return []
    if not isinstance(sources, list):
        return [
            _readme_finding(
                "00README.json 'sources' field must be a JSON array of source objects.",
                suggestion="Replace 'sources' with an array of {filename, usage} entries.",
            )
        ]
    findings: list[Finding] = []
    toplevels: list[str] = []
    for index, entry in enumerate(sources):
        if not isinstance(entry, dict) or not isinstance(entry.get("filename"), str):
            findings.append(
                _readme_finding(
                    f"00README.json sources[{index}] must be an object with a string 'filename'.",
                    details={"index": index},
                )
            )
            continue
        fname = entry["filename"]
        if entry.get("usage") == "toplevel" and fname:
            toplevels.append(fname)
        if not is_relative_posix_path(fname) or not is_contained(
            root, root / fname, regular_file=True
        ):
            findings.append(
                _readme_finding(
                    f"00README.json references missing project file {fname!r}.",
                    details={"missing_file": fname},
                )
            )
    if toplevels and main not in toplevels:
        findings.append(
            _readme_finding(
                f"00README.json declares toplevel(s) {toplevels}, which do not include "
                f"selected main file {main!r}.",
                suggestion=f"Update 00README.json to list {main!r} as toplevel.",
                details={"toplevels": toplevels, "main": main},
            )
        )
    return findings


def _validate_readme_process(process: object, engine: Engine | None) -> list[Finding]:
    """Validate ``process.compiler`` in ``00README.json`` against arXiv's supported set."""
    if process is None:
        return []
    if not isinstance(process, dict):
        return [_readme_finding("00README.json 'process' field must be a JSON object.")]
    compiler = process.get("compiler")
    if compiler is None:
        return []
    if not isinstance(compiler, str) or not compiler.strip():
        return [_readme_finding("00README.json 'process.compiler' must be a non-empty string.")]
    declared = compiler.strip().lower()
    findings: list[Finding] = []
    if declared not in _ARXIV_SUPPORTED_COMPILERS:
        findings.append(
            _readme_finding(
                f"00README.json declares unsupported arXiv compiler {declared!r}.",
                suggestion=(
                    "Use a compiler supported by arXiv's 00README.json specification "
                    "(pdflatex, xelatex, latex, tex, or pdftex)."
                ),
                details={"declared_compiler": declared},
            )
        )
    elif engine not in (None, "auto"):
        expected = _ENGINE_TO_ARXIV_COMPILER.get(str(engine))
        if expected is not None and declared != expected:
            findings.append(
                _readme_finding(
                    f"00README.json declares compiler {declared!r}, conflicting with selected "
                    f"engine {expected!r}.",
                    suggestion=f"Set process.compiler to {expected!r} or match --engine.",
                    details={"declared_compiler": declared, "engine": expected},
                )
            )
    return findings


def _validate_readme_json(root: Path, main: str, engine: Engine | None) -> list[Finding]:
    """Validate an existing ``00README.json`` against ``main`` and ``engine``."""
    readme_path = root / "00README.json"
    if not is_contained(root, readme_path, regular_file=True):
        return []
    try:
        raw = read_regular_file(readme_path, MAX_SOURCE_BYTES).decode("utf-8")
        data = json.loads(raw)
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        return [
            _readme_finding(
                f"00README.json is unreadable or invalid JSON: {error}.",
                suggestion="Fix the JSON syntax in 00README.json or regenerate it.",
            )
        ]
    if not isinstance(data, dict):
        return [_readme_finding("00README.json must contain a JSON object.")]
    return [
        *_validate_readme_sources(root, main, data.get("sources")),
        *_validate_readme_process(data.get("process"), engine),
    ]


def _validate_readme_xxx(root: Path, main: str) -> list[Finding]:
    """Validate a legacy ``00README.XXX`` file against ``main``."""
    readme_path = root / "00README.XXX"
    if not is_contained(root, readme_path, regular_file=True):
        return []
    try:
        lines = (
            read_regular_file(readme_path, MAX_SOURCE_BYTES)
            .decode("utf-8", errors="replace")
            .splitlines()
        )
    except OSError:
        return []
    findings: list[Finding] = []
    toplevels: list[str] = []
    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        parts = stripped.split()
        if len(parts) >= 2 and parts[1].lower() == "toplevelfile":
            toplevels.append(parts[0])
            if not is_relative_posix_path(parts[0]) or not is_contained(
                root, root / parts[0], regular_file=True
            ):
                findings.append(
                    _readme_finding(
                        f"00README.XXX declares missing toplevelfile {parts[0]!r}.",
                        path="00README.XXX",
                        details={"missing_file": parts[0]},
                    )
                )
    if toplevels and main not in toplevels:
        findings.append(
            _readme_finding(
                f"00README.XXX declares toplevelfile {toplevels}, which does not match "
                f"selected main file {main!r}.",
                path="00README.XXX",
                details={"toplevels": toplevels, "main": main},
            )
        )
    return findings


def arxiv_readme_findings(root: Path, main: str, engine: Engine | None = None) -> list[Finding]:
    """Validate any existing ``00README.json`` or ``00README.XXX`` manifest (``PKG009``)."""
    return [*_validate_readme_json(root, main, engine), *_validate_readme_xxx(root, main)]


def build_arxiv_readme_json(main: str, engine: str = "pdflatex") -> bytes:
    """Build deterministic ``00README.json`` bytes for an arXiv submission package.

    Raises:
        PreparationError: ``engine`` is not supported by arXiv's ``00README.json`` schema.
    """
    compiler = _ENGINE_TO_ARXIV_COMPILER.get(engine)
    if compiler is None:
        raise PreparationError(
            f"arXiv 00README.json does not support engine {engine!r}; "
            "use pdflatex, xelatex, or latex."
        )
    payload = {
        "process": {"compiler": compiler},
        "sources": [{"filename": main, "usage": "toplevel"}],
    }
    return (json.dumps(payload, indent=2, sort_keys=True) + "\n").encode("utf-8")
