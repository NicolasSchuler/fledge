"""Build sidecar manifests with source SHA-256 digests and render .txt or .md prose twins.

Transforms an analysed LaTeX project into a self-contained editable prose twin and its
matching ``TwinManifest``. Never writes to the filesystem itself; ``workflow.twin`` owns
atomic publication and active-pointer updates.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path

from .. import __version__
from ..core.errors import PreparationError
from ..core.twin_model import (
    TWIN_MANIFEST_SCHEMA_VERSION,
    TwinExportOptions,
    TwinManifest,
    TwinSourceFile,
    sha256_bytes,
    sha256_text,
)
from ..tex.analysed_source import AnalysedSource, reuse_or_analyse
from ..tex.expanded_document import package_code_sources
from ..tex.twin_projection import project_segmentation, render_twin_document
from ..tex.twin_segments import AuxMetadata, segment_document


@dataclass(frozen=True, slots=True)
class ExportedTwin:
    """In-memory twin document text, sidecar manifest and non-fatal export advisories."""

    twin_text: str
    manifest: TwinManifest
    advisories: tuple[str, ...] = ()


def _detect_newline_style(raw_bytes: bytes) -> str:
    r"""Return ``\r\n`` when CRLF dominates the file, otherwise ``\n``."""
    crlf = raw_bytes.count(b"\r\n")
    lf = raw_bytes.count(b"\n") - crlf
    return "\r\n" if crlf > lf else "\n"


def _source_file_records(
    analysis: AnalysedSource, rel_paths: set[str]
) -> dict[str, TwinSourceFile]:
    """Hash and record encoding metadata from the analysed snapshot bytes (no re-read TOCTOU)."""
    records: dict[str, TwinSourceFile] = {}
    for rel in sorted(rel_paths):
        parsed = analysis.graph.sources.get(rel)
        if parsed is None:
            raise PreparationError(f"Could not find analysed source snapshot for {rel!r}.")
        raw_bytes = parsed.encode()
        records[rel] = TwinSourceFile(
            sha256=sha256_bytes(raw_bytes),
            size_bytes=len(raw_bytes),
            bom=parsed.bom,
            newline_style=_detect_newline_style(raw_bytes),
        )
    return records


def build_twin_export(
    root: Path,
    main_file: str | None,
    twin_path_label: str,
    options: TwinExportOptions,
    *,
    aux_path: Path | None = None,
    use_aux: bool = True,
    analysis: AnalysedSource | None = None,
    aux_override: AuxMetadata | None = None,
) -> ExportedTwin:
    """Build a prose twin and sidecar manifest for ``root`` without writing files.

    Args:
        root: Project root directory.
        main_file: Relative path to the main ``.tex`` file, or ``None`` for auto-discovery.
        twin_path_label: Relative or display path stored as ``manifest.twin_path``.
        options: Export options controlling format, block kinds and custom macros.
        aux_path: Optional explicit ``.aux`` file path for rendered numbering.
        use_aux: Whether to inspect a sibling or explicit ``.aux`` file.
        analysis: Optional reusable :class:`AnalysedSource`.
        aux_override: Optional pre-captured :class:`AuxMetadata` reused across manifest refresh.

    Returns:
        The rendered twin document text, validated manifest and any export advisories.
    """
    analysed = reuse_or_analyse(root, main_file, analysis)
    segmentation = segment_document(
        analysed, options, aux_path=aux_path, use_aux=use_aux, aux_override=aux_override
    )
    blocks = project_segmentation(segmentation, options.format)
    twin_text = render_twin_document(blocks)

    selected_sources: set[str] = set()
    if analysed.expanded is not None:
        pkg_files = package_code_sources(analysed.graph, analysed.expanded.selected)
        selected_sources = {
            path
            for path in analysed.expanded.selected - pkg_files
            if path in analysed.graph.sources and not analysed.graph.sources[path].foreign
        }
    referenced_files = {
        segmentation.main_file,
        *(block.file for block in blocks),
        *selected_sources,
    }
    source_files = _source_file_records(analysed, referenced_files)

    recorded_options = replace(
        options,
        aux_used=segmentation.aux.aux_used,
        aux_sha256=segmentation.aux.aux_sha256,
        macros=tuple(sorted(segmentation.macros.items())),
        aux_labels=tuple(sorted(segmentation.aux.labels.items())),
        aux_label_families=tuple(sorted(segmentation.aux.label_families.items())),
        aux_label_pages=tuple(sorted(segmentation.aux.label_pages.items())),
        aux_bibcites=tuple(sorted(segmentation.aux.bibcites.items())),
    )
    manifest = TwinManifest(
        schema_version=TWIN_MANIFEST_SCHEMA_VERSION,
        tool_version=__version__,
        created_at=datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        source_root=str(root.resolve()),
        main_file=segmentation.main_file,
        twin_path=twin_path_label,
        twin_sha256=sha256_text(twin_text),
        format=options.format,
        options=recorded_options,
        source_files=source_files,
        skipped_summary=segmentation.skipped,
        blocks=blocks,
    )

    advisories: list[str] = []
    if segmentation.skipped.conditional_blocks:
        advisories.append(
            f"Skipped {segmentation.skipped.conditional_blocks} conditional block(s) "
            "whose branch cannot be flattened safely."
        )
    if segmentation.skipped.non_syncable_blocks:
        advisories.append(
            f"Skipped {segmentation.skipped.non_syncable_blocks} nested footnote(s) "
            "that are outside the syncable subset."
        )
    if analysed.expanded is not None and analysed.expanded.graph_uncertainty:
        advisories.append(
            "Source graph has unresolved inputs: "
            + "; ".join(analysed.expanded.graph_uncertainty[:3])
        )
    return ExportedTwin(twin_text=twin_text, manifest=manifest, advisories=tuple(advisories))
