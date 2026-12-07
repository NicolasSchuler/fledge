r"""Copy-only figure optimization, SVG export and TikZ externalization in staging copies.

All operations act strictly on copied files inside ``prepared`` during ``prepare`` (never
altering originals) and are verified afterwards by ``PDF103`` minimum-DPI checks and
``CMP001``-``CMP003`` visual comparison against the baseline PDF.
"""

from __future__ import annotations

import struct
import zlib
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from ..core.errors import PreparationError, ToolUnavailableError
from ..core.file_safety import read_regular_file
from ..core.file_scan import inventory_files
from ..core.findings import EvidenceKind, Finding
from ..core.limits import MIB
from ..core.measurement_findings import unavailable_finding
from ..core.options.source_transform_options import SourceTransformOptions
from ..core.png_support import PNG_SIGNATURE, iter_png_chunks
from ..core.report import Change, ChangeKind
from ..core.text_edits import TextEdit, apply_text_edits
from ..runtime.command_runner import CommandRunner
from ..tex.tex_commands import ROOT_SUFFIXES
from ..tex.tex_lexer import scan_source_commands
from ..tex.tex_spans import definition_spans, in_half_open_span

_RULE = "source_transform.optimize_figures"
_MAX_FIGURE_BYTES = 32 * MIB
_MAX_PNG_DECODED_BYTES = 64 * MIB
_JPEG_QUALITY = 88
_ZLIB_CHUNK_SIZE = 64 * 1024
_GRAPHICS_EXTS = frozenset({".pdf", ".png", ".jpg", ".jpeg", ".eps", ".svg"})


@dataclass(slots=True)
class FigureOptimizationOutcome:
    """Changes and findings produced by copy-only figure optimization on ``prepared``."""

    changes: list[Change] = field(default_factory=list)
    findings: list[Finding] = field(default_factory=list)


def has_figure_optimizations(options: SourceTransformOptions) -> bool:
    """Return whether ``options`` enables any copy-only figure or TikZ transformation."""
    return any(
        (
            options.optimize_pdf_figures,
            options.optimize_raster_figures,
            options.convert_svg_to_pdf,
            options.externalize_tikz,
        )
    )


def png_is_opaque(data: bytes) -> bool:
    """Return whether PNG bytes have no alpha channel and no ``tRNS`` transparency chunk."""
    if not data.startswith(PNG_SIGNATURE):
        return False
    color_type: int | None = None
    for chunk_type, chunk_data in iter_png_chunks(data, max_chunks=4096):
        if chunk_type == b"IHDR" and len(chunk_data) >= 10:
            color_type = chunk_data[9]
        elif chunk_type == b"tRNS":
            return False
    # Color types 4 (gray+alpha) and 6 (RGBA) carry an explicit alpha channel.
    return color_type in {0, 2, 3}


def _recompress_idat_stream(idat_parts: list[bytes], max_decoded_bytes: int) -> bytes:
    """Inflate ``idat_parts`` within ``max_decoded_bytes`` and recompress at zlib level 9."""
    decompressor = zlib.decompressobj()
    compressor = zlib.compressobj(level=9)
    recompressed = bytearray()
    decoded_total = 0
    for part in idat_parts:
        pending = part
        while pending:
            remaining = max_decoded_bytes - decoded_total
            if remaining <= 0:
                raise PreparationError("PNG IDAT stream exceeds decoded-byte budget")
            piece = decompressor.decompress(pending, min(_ZLIB_CHUNK_SIZE, remaining + 1))
            decoded_total += len(piece)
            if decoded_total > max_decoded_bytes:
                raise PreparationError("PNG IDAT stream exceeds decoded-byte budget")
            if piece:
                recompressed.extend(compressor.compress(piece))
            pending = decompressor.unconsumed_tail
    tail = decompressor.flush()
    if decoded_total + len(tail) > max_decoded_bytes:
        raise PreparationError("PNG IDAT stream exceeds decoded-byte budget")
    if tail:
        recompressed.extend(compressor.compress(tail))
    recompressed.extend(compressor.flush())
    return bytes(recompressed)


def _append_png_chunk(out: bytearray, chunk_type: bytes, chunk_data: bytes) -> None:
    """Append one length-prefixed, CRC-checked PNG chunk to ``out``."""
    out.extend(struct.pack(">I", len(chunk_data)))
    out.extend(chunk_type)
    out.extend(chunk_data)
    out.extend(struct.pack(">I", zlib.crc32(chunk_type + chunk_data) & 0xFFFFFFFF))


def recompress_png_lossless(
    data: bytes, *, max_decoded_bytes: int = _MAX_PNG_DECODED_BYTES
) -> bytes:
    """Losslessly recompress concatenated PNG ``IDAT`` zlib streams at level 9 with a byte cap."""
    if not data.startswith(PNG_SIGNATURE):
        raise PreparationError("Invalid PNG header")
    out = bytearray(PNG_SIGNATURE)
    idat_parts: list[bytes] = []
    flushed = False
    for chunk_type, chunk_data in iter_png_chunks(data, max_chunks=4096):
        if chunk_type == b"IDAT":
            idat_parts.append(chunk_data)
            continue
        if idat_parts and not flushed:
            flushed = True
            _append_png_chunk(out, b"IDAT", _recompress_idat_stream(idat_parts, max_decoded_bytes))
        _append_png_chunk(out, chunk_type, chunk_data)
    return bytes(out)


def _has_same_stem_sibling(files: dict[str, Path], old_rel: str, new_rel: str) -> bool:
    """Return whether another pre-existing graphics file shares ``old_rel``'s stem."""
    old_stem = old_rel.rsplit(".", 1)[0]
    for name in files:
        if name in {old_rel, new_rel}:
            continue
        suffix = PurePosixPath(name).suffix.lower()
        if suffix in _GRAPHICS_EXTS and name.rsplit(".", 1)[0] == old_stem:
            return True
    return False


def _rewrite_tex_figure_ref(
    files: dict[str, Path], old_rel: str, new_rel: str, *, allow_stem: bool = True
) -> None:
    r"""Update active ``\includegraphics`` / ``\includesvg`` spans in staged TeX copies."""
    old_stem = old_rel.rsplit(".", 1)[0]
    is_svg_to_pdf = old_rel.endswith(".svg") and new_rel.endswith(".pdf")
    match_stem = allow_stem and not _has_same_stem_sibling(files, old_rel, new_rel)
    for name, path in sorted(files.items()):
        if PurePosixPath(name).suffix.lower() not in ROOT_SUFFIXES or not path.is_file():
            continue
        try:
            text = read_regular_file(path, _MAX_FIGURE_BYTES).decode("utf-8")
        except (OSError, UnicodeError):
            continue
        commands = scan_source_commands(text)
        definitions = definition_spans(text, commands)
        edits: list[TextEdit] = []
        for cmd in commands:
            if (
                cmd.name not in {"includegraphics", "includesvg"}
                or not cmd.arguments
                or in_half_open_span(definitions, cmd.start)
            ):
                continue
            arg = cmd.arguments[0]
            target = arg.value.strip()
            normalized = target.removeprefix("./")
            matches_exact = normalized == old_rel
            matches_stem = match_stem and normalized == old_stem
            if not (matches_exact or matches_stem):
                continue
            if cmd.name == "includesvg" and is_svg_to_pdf:
                opts = (
                    text[cmd.options[0].start - 1 : cmd.options[-1].end + 1]
                    if cmd.options
                    else ""
                )
                edits.append(
                    TextEdit(cmd.start, arg.end + 1, f"\\includegraphics{opts}{{{new_rel}}}")
                )
            else:
                edits.append(TextEdit(arg.start, arg.end, new_rel))
        if edits:
            path.write_text(apply_text_edits(text, edits), encoding="utf-8")


async def _optimize_pdf_figures(
    work: Path,
    files: dict[str, Path],
    runner: CommandRunner,
    outcome: FigureOptimizationOutcome,
) -> None:
    """Recompress copied PDF figures using sandboxed ``qpdf`` when strictly smaller."""
    pdf_files = [
        (name, path)
        for name, path in sorted(files.items())
        if PurePosixPath(name).suffix.lower() == ".pdf"
    ]
    if not pdf_files:
        return
    scratch = work / "opt-pdf"
    scratch.mkdir(parents=True, exist_ok=True)
    recompressed = 0
    failed = 0
    for index, (name, path) in enumerate(pdf_files):
        out_path = scratch / f"fig-{index}.pdf"
        argv = [
            "qpdf",
            "--object-streams=generate",
            "--recompress-flate",
            "--compression-level=9",
            str(path),
            str(out_path),
        ]
        try:
            result = await runner.run(argv, scratch, work, readonly_inputs=(path,))
        except ToolUnavailableError as error:
            outcome.findings.append(unavailable_finding(_RULE, error))
            return
        if result.returncode not in {0, 3}:
            failed += 1
            continue
        try:
            new_bytes = read_regular_file(out_path, _MAX_FIGURE_BYTES, root=scratch)
            before = len(read_regular_file(path, _MAX_FIGURE_BYTES))
        except OSError:
            failed += 1
            continue
        if 0 < len(new_bytes) < before:
            path.write_bytes(new_bytes)
            recompressed += 1
            outcome.changes.append(
                Change(
                    name,
                    kind=ChangeKind.REWRITE,
                    reason=f"Recompressed PDF figure ({before} -> {len(new_bytes)} bytes).",
                )
            )
    if failed:
        outcome.findings.append(
            Finding(
                _RULE,
                f"PDF figure optimization failed on {failed} of {len(pdf_files)} file(s); "
                f"recompressed {recompressed}.",
                severity="warning",
                status="inconclusive",
                incomplete=True,
                evidence_kind=EvidenceKind.DERIVED,
                details={"checked": len(pdf_files), "recompressed": recompressed, "failed": failed},
            )
        )
        return
    outcome.findings.append(
        Finding(
            _RULE,
            f"PDF figure optimization checked {len(pdf_files)} file(s); "
            f"recompressed {recompressed}.",
            severity="info",
            status="passed",
            evidence_kind=EvidenceKind.DERIVED,
            details={"checked": len(pdf_files), "recompressed": recompressed},
        )
    )


@dataclass(frozen=True, slots=True)
class _RasterContext:
    """Shared context for raster optimization over staged copies."""

    prepared: Path
    work: Path
    scratch: Path
    files: dict[str, Path]
    options: SourceTransformOptions
    runner: CommandRunner
    outcome: FigureOptimizationOutcome


def _magick_raster_argv(
    path: Path, out_path: Path, suffix: str, options: SourceTransformOptions, *, to_jpeg: bool
) -> list[str]:
    """Build the sandboxed ``magick`` argv for resizing or opaque-PNG-to-JPEG conversion."""
    argv = ["magick", str(path)]
    if options.raster_max_dimension_px is not None:
        dim = options.raster_max_dimension_px
        argv.extend(["-resize", f"{dim}x{dim}>"])
    if to_jpeg or (suffix in {".jpg", ".jpeg"} and options.raster_max_dimension_px is not None):
        argv.extend(["-quality", str(_JPEG_QUALITY)])
    argv.append(str(out_path))
    return argv


def _commit_optimized_raster(
    name: str, path: Path, new_bytes: bytes, before: int, ctx: _RasterContext, *, to_jpeg: bool
) -> None:
    """Write an optimized raster into staging and update TeX references when converted."""
    if to_jpeg:
        new_rel = name.rsplit(".", 1)[0] + ".jpg"
        (ctx.prepared / new_rel).write_bytes(new_bytes)
        ctx.files[new_rel] = ctx.prepared / new_rel
        path.unlink()
        ctx.files.pop(name, None)
        _rewrite_tex_figure_ref(ctx.files, name, new_rel)
        ctx.outcome.changes.append(
            Change(
                new_rel,
                kind=ChangeKind.REWRITE,
                reason=f"Converted opaque PNG {name} to JPEG ({before} -> {len(new_bytes)} bytes).",
            )
        )
    else:
        path.write_bytes(new_bytes)
        ctx.outcome.changes.append(
            Change(
                name,
                kind=ChangeKind.REWRITE,
                reason=f"Optimized raster figure ({before} -> {len(new_bytes)} bytes).",
            )
        )


async def _optimize_one_raster_with_magick(
    index: int, name: str, path: Path, ctx: _RasterContext
) -> str:
    """Optimize one raster via ``magick``; return ``'ok'``, ``'failed'``, or ``'missing'``."""
    suffix = PurePosixPath(name).suffix.lower()
    raw = read_regular_file(path, _MAX_FIGURE_BYTES)
    to_jpeg = suffix == ".png" and ctx.options.convert_opaque_png_to_jpeg and png_is_opaque(raw)
    if not to_jpeg and ctx.options.raster_max_dimension_px is None:
        return "ok"
    if to_jpeg:
        new_rel = name.rsplit(".", 1)[0] + ".jpg"
        if new_rel in ctx.files or (ctx.prepared / new_rel).exists():
            return "ok"
    out_path = ctx.scratch / f"opt-{index}{'.jpg' if to_jpeg else suffix}"
    argv = _magick_raster_argv(path, out_path, suffix, ctx.options, to_jpeg=to_jpeg)
    try:
        result = await ctx.runner.run(argv, ctx.scratch, ctx.work, readonly_inputs=(path,))
    except ToolUnavailableError as error:
        ctx.outcome.findings.append(unavailable_finding(_RULE, error))
        return "missing"
    if result.returncode != 0:
        return "failed"
    try:
        new_bytes = read_regular_file(out_path, _MAX_FIGURE_BYTES, root=ctx.scratch)
    except OSError:
        return "failed"
    if 0 < len(new_bytes) < len(raw):
        _commit_optimized_raster(name, path, new_bytes, len(raw), ctx, to_jpeg=to_jpeg)
    return "ok"


async def _optimize_raster_figures(
    prepared: Path,
    work: Path,
    files: dict[str, Path],
    options: SourceTransformOptions,
    runner: CommandRunner,
    outcome: FigureOptimizationOutcome,
) -> None:
    """Optimize copied raster figures losslessly (pure Python PNG) and/or via ``magick``."""
    allow = frozenset(options.raster_allowlist)
    rasters = [
        (name, path)
        for name, path in sorted(files.items())
        if PurePosixPath(name).suffix.lower() in {".png", ".jpg", ".jpeg"}
        and (not allow or name in allow)
    ]
    if not rasters:
        return
    needs_magick = options.raster_max_dimension_px is not None or options.convert_opaque_png_to_jpeg
    scratch = work / "opt-raster"
    scratch.mkdir(parents=True, exist_ok=True)
    ctx = _RasterContext(prepared, work, scratch, files, options, runner, outcome)
    failed = 0
    for index, (name, path) in enumerate(rasters):
        if needs_magick:
            status = await _optimize_one_raster_with_magick(index, name, path, ctx)
            if status == "missing":
                return
            if status == "failed":
                failed += 1
        elif PurePosixPath(name).suffix.lower() == ".png":
            raw = read_regular_file(path, _MAX_FIGURE_BYTES)
            try:
                repacked = recompress_png_lossless(raw)
            except (PreparationError, zlib.error):
                continue
            if 0 < len(repacked) < len(raw):
                path.write_bytes(repacked)
                outcome.changes.append(
                    Change(
                        name,
                        kind=ChangeKind.REWRITE,
                        reason=f"Recompressed PNG ({len(raw)} -> {len(repacked)} bytes).",
                    )
                )
    if failed:
        outcome.findings.append(
            Finding(
                _RULE,
                f"Raster figure optimization failed on {failed} of {len(rasters)} file(s).",
                severity="warning",
                status="inconclusive",
                incomplete=True,
                evidence_kind=EvidenceKind.DERIVED,
                details={"checked": len(rasters), "failed": failed},
            )
        )
        return
    outcome.findings.append(
        Finding(
            _RULE,
            f"Raster figure optimization checked {len(rasters)} file(s).",
            severity="info",
            status="passed",
            evidence_kind=EvidenceKind.DERIVED,
            details={"checked": len(rasters)},
        )
    )


async def _convert_svg_figures(
    prepared: Path,
    work: Path,
    files: dict[str, Path],
    runner: CommandRunner,
    outcome: FigureOptimizationOutcome,
) -> None:
    """Convert copied SVG figures to PDF via sandboxed ``inkscape`` and rewrite TeX references."""
    svgs = [
        (name, path)
        for name, path in sorted(files.items())
        if PurePosixPath(name).suffix.lower() == ".svg"
    ]
    if not svgs:
        return
    scratch = work / "opt-svg"
    scratch.mkdir(parents=True, exist_ok=True)
    converted = 0
    failed = 0
    for index, (name, path) in enumerate(svgs):
        pdf_rel = name.rsplit(".", 1)[0] + ".pdf"
        out_pdf = prepared / pdf_rel
        if pdf_rel in files or out_pdf.exists():
            continue
        staged_pdf = scratch / f"svg-{index}.pdf"
        argv = ["inkscape", f"--export-filename={staged_pdf}", "--export-type=pdf", str(path)]
        try:
            result = await runner.run(argv, scratch, work, readonly_inputs=(path,))
        except ToolUnavailableError as error:
            outcome.findings.append(unavailable_finding(_RULE, error))
            return
        if result.returncode != 0:
            failed += 1
            continue
        try:
            pdf_bytes = read_regular_file(staged_pdf, _MAX_FIGURE_BYTES, root=scratch)
        except OSError:
            failed += 1
            continue
        if not pdf_bytes.startswith(b"%PDF-"):
            failed += 1
            continue
        out_pdf.write_bytes(pdf_bytes)
        files[pdf_rel] = out_pdf
        converted += 1
        _rewrite_tex_figure_ref(files, name, pdf_rel)
        outcome.changes.append(
            Change(
                pdf_rel,
                kind=ChangeKind.REWRITE,
                reason=f"Converted SVG {name} to PDF via Inkscape.",
            )
        )
    if failed:
        outcome.findings.append(
            Finding(
                _RULE,
                f"SVG-to-PDF conversion failed on {failed} of {len(svgs)} file(s); "
                f"converted {converted}.",
                severity="warning",
                status="inconclusive",
                incomplete=True,
                evidence_kind=EvidenceKind.DERIVED,
                details={"checked": len(svgs), "converted": converted, "failed": failed},
            )
        )
        return
    outcome.findings.append(
        Finding(
            _RULE,
            f"SVG-to-PDF conversion processed {len(svgs)} file(s); converted {converted}.",
            severity="info",
            status="passed",
            evidence_kind=EvidenceKind.DERIVED,
            details={"checked": len(svgs), "converted": converted},
        )
    )


def _externalize_tikz_sources(
    prepared: Path, main: str, files: dict[str, Path], outcome: FigureOptimizationOutcome
) -> None:
    """Configure TikZ externalization in staged copies when active ``tikzpicture`` blocks exist."""
    has_tikz = False
    for name, path in sorted(files.items()):
        if PurePosixPath(name).suffix.lower() not in ROOT_SUFFIXES or not path.is_file():
            continue
        try:
            src_text = read_regular_file(path, _MAX_FIGURE_BYTES).decode("utf-8")
        except (OSError, UnicodeError):
            continue
        cmds = scan_source_commands(src_text)
        defs = definition_spans(src_text, cmds)
        if any(
            c.name == "begin"
            and c.arguments
            and c.arguments[0].value.strip() == "tikzpicture"
            and not in_half_open_span(defs, c.start)
            for c in cmds
        ):
            has_tikz = True
            break
    main_path = prepared / main
    if not has_tikz or not main_path.is_file():
        return
    try:
        text = read_regular_file(main_path, _MAX_FIGURE_BYTES).decode("utf-8")
    except (OSError, UnicodeError):
        outcome.findings.append(
            Finding(
                _RULE,
                f"Skipped TikZ externalization because {main} is not valid UTF-8.",
                severity="warning",
                status="inconclusive",
                incomplete=True,
                path=main,
            )
        )
        return
    main_cmds = scan_source_commands(text)
    main_defs = definition_spans(text, main_cmds)
    if any(
        c.name == "tikzexternalize" and not in_half_open_span(main_defs, c.start) for c in main_cmds
    ):
        outcome.findings.append(
            Finding(
                _RULE,
                "TikZ externalization is already configured in the main file.",
                severity="info",
                status="passed",
                path=main,
            )
        )
        return
    tikz_cmd = next(
        (
            c
            for c in main_cmds
            if c.name in {"usepackage", "RequirePackage"}
            and c.arguments
            and not in_half_open_span(main_defs, c.start)
            and any(pkg.strip() == "tikz" for pkg in c.arguments[0].value.split(","))
        ),
        None,
    )
    if tikz_cmd is None:
        return
    (prepared / "tikz-cache").mkdir(exist_ok=True)
    injection = "\n\\usetikzlibrary{external}\n\\tikzexternalize[prefix=tikz-cache/]"
    insert_at = tikz_cmd.arguments[0].end + 1
    updated = text[:insert_at] + injection + text[insert_at:]
    main_path.write_text(updated, encoding="utf-8")
    outcome.changes.append(
        Change(
            main,
            kind=ChangeKind.REWRITE,
            reason="Configured TikZ externalization (tikz-cache/) in staged main source.",
        )
    )
    outcome.findings.append(
        Finding(
            _RULE,
            "Configured TikZ externalization (tikz-cache/) in staged copy "
            "(pre-render cached PDFs before compiling with -no-shell-escape).",
            severity="info",
            status="passed",
            path=main,
        )
    )


async def optimize_staged_figures(
    prepared: Path,
    work: Path,
    main: str,
    options: SourceTransformOptions,
    runner: CommandRunner,
) -> FigureOptimizationOutcome:
    """Run all selected copy-only figure optimizations on ``prepared``."""
    outcome = FigureOptimizationOutcome()
    if not has_figure_optimizations(options):
        return outcome
    files, _ = inventory_files(prepared)
    if options.optimize_pdf_figures:
        await _optimize_pdf_figures(work, files, runner, outcome)
    if options.optimize_raster_figures:
        await _optimize_raster_figures(prepared, work, files, options, runner, outcome)
    if options.convert_svg_to_pdf:
        await _convert_svg_figures(prepared, work, files, runner, outcome)
    if options.externalize_tikz:
        _externalize_tikz_sources(prepared, main, files, outcome)
    return outcome
