r"""Copy-only figure optimization, SVG export and TikZ externalization in staging copies.

All operations act strictly on copied files inside ``prepared`` during ``prepare`` (never
altering originals) and are verified afterwards by ``PDF103`` minimum-DPI checks and
``CMP001``-``CMP003`` visual comparison against the baseline PDF.
"""

from __future__ import annotations

import os
import re
import struct
import tempfile
import xml.etree.ElementTree as ET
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
from ..runtime.command_runner import CommandRunner, RunOptions
from ..tex.tex_commands import ROOT_SUFFIXES
from ..tex.tex_lexer import scan_source_commands
from ..tex.tex_spans import definition_spans, in_half_open_span

_RULE = "source_transform.optimize_figures"
_MAX_FIGURE_BYTES = 32 * MIB
_MAX_PNG_DECODED_BYTES = 64 * MIB
_ZLIB_CHUNK_SIZE = 64 * 1024
_GRAPHICS_EXTS = frozenset({".pdf", ".png", ".jpg", ".jpeg", ".eps", ".svg"})
_PNG_METADATA_CHUNKS = frozenset({b"tEXt", b"zTXt", b"iTXt", b"tIME", b"eXIf"})
_SVG_UNSAFE_XML_RE = re.compile(
    r"<!\s*(?:DOCTYPE|ENTITY|ELEMENT|ATTLIST|NOTATION)\b", re.IGNORECASE
)
_SVG_CSS_URL_RE = re.compile(r"url\(\s*(?:(['\"])(.*?)\1|([^)'\"\s]+))\s*\)", re.IGNORECASE)
_SVG_IMPORT_RE = re.compile(r"@import\b", re.IGNORECASE)
_XINCLUDE_NS = frozenset({"http://www.w3.org/2001/XInclude", "http://www.w3.org/2003/XInclude"})
_SVG_REF_ATTRS = frozenset({"href", "{http://www.w3.org/1999/xlink}href", "src"})
_SVG_FORBIDDEN_ATTR_LOCALS = frozenset({"base", "absref"})
# Defense-in-depth ImageMagick policy blocking delegates, filters, indirect reads, pipes,
# and non-PNG/JPEG coders alongside explicit coder pinning and the OS sandbox.
_MAGICK_STRICT_POLICY_XML = """<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE policymap [
  <!ELEMENT policymap (policy)*>
  <!ATTLIST policymap xmlns CDATA #FIXED ''>
  <!ELEMENT policy EMPTY>
  <!ATTLIST policy domain (delegate|coder|filter|path|resource|system|cache) #IMPLIED>
  <!ATTLIST policy name CDATA #IMPLIED>
  <!ATTLIST policy rights CDATA #IMPLIED>
  <!ATTLIST policy pattern CDATA #IMPLIED>
  <!ATTLIST policy value CDATA #IMPLIED>
]>
<policymap>
  <policy domain="delegate" rights="none" pattern="*"/>
  <policy domain="filter" rights="none" pattern="*"/>
  <policy domain="path" rights="none" pattern="@*"/>
  <policy domain="path" rights="none" pattern="|*"/>
  <policy domain="path" rights="none" pattern="-"/>
  <policy domain="coder" rights="none" pattern="*"/>
  <policy domain="coder" rights="read|write" pattern="{PNG,JPEG,JPG}"/>
  <policy domain="system" name="filename:literal" value="true"/>
  <policy domain="cache" name="synchronize" value="true"/>
  <policy domain="resource" name="thread" value="1"/>
</policymap>
"""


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
    is_svg_to_pdf = old_rel.lower().endswith(".svg") and new_rel.lower().endswith(".pdf")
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
                    text[cmd.options[0].start - 1 : cmd.options[-1].end + 1] if cmd.options else ""
                )
                edits.append(
                    TextEdit(cmd.start, arg.end + 1, f"\\includegraphics{opts}{{{new_rel}}}")
                )
            else:
                edits.append(TextEdit(arg.start, arg.end, new_rel))
        if edits:
            path.write_text(apply_text_edits(text, edits), encoding="utf-8")


def _atomic_write_bytes(target: Path, data: bytes) -> None:
    """Write ``data`` to a sibling temp file and atomically replace ``target``."""
    fd, tmp_name = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=target.parent)
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        tmp_path.replace(target)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise


def _strip_png_metadata_chunks(data: bytes) -> bytes:
    """Remove PNG textual/timestamp/EXIF chunks while preserving ``iCCP`` and rendering data."""
    if not data.startswith(PNG_SIGNATURE):
        return data
    out = bytearray(PNG_SIGNATURE)
    for chunk_type, payload in iter_png_chunks(data, max_chunks=4096):
        if chunk_type not in _PNG_METADATA_CHUNKS:
            _append_png_chunk(out, chunk_type, payload)
    return bytes(out)


def _qpdf_optimize_argv(frozen: Path, out_path: Path, options: SourceTransformOptions) -> list[str]:
    """Build the hardened ``qpdf`` figure-optimization argv for one frozen PDF."""
    argv = [
        "qpdf",
        "--deterministic-id",
        f"--object-streams={options.pdf_figure_object_streams}",
        "--recompress-flate",
        "--compression-level=9",
    ]
    if options.pdf_figure_remove_unreferenced_resources:
        argv.append("--remove-unreferenced-resources=yes")
    if options.pdf_figure_strip_metadata:
        argv.extend(["--remove-info", "--remove-metadata"])
    argv.extend([str(frozen), str(out_path)])
    return argv


def _pdf_rewrite_verb(before: int, after: int, options: SourceTransformOptions) -> str:
    """Choose a clear change verb describing why a PDF figure was rewritten."""
    if after < before:
        return "Recompressed"
    if options.pdf_figure_strip_metadata:
        return "Stripped metadata in"
    return "Rewrote"


async def _optimize_pdf_figures(
    work: Path,
    files: dict[str, Path],
    options: SourceTransformOptions,
    runner: CommandRunner,
    outcome: FigureOptimizationOutcome,
) -> None:
    """Optimize copied PDF figures via sandboxed ``qpdf``."""
    pdf_files = [
        (name, path)
        for name, path in sorted(files.items())
        if PurePosixPath(name).suffix.lower() == ".pdf"
    ]
    if not pdf_files:
        return
    step_dir = (work / "opt-pdf").resolve()
    step_dir.mkdir(parents=True, exist_ok=True)
    inputs_dir = step_dir / "inputs"
    structural_required = (
        options.pdf_figure_strip_metadata
        or options.pdf_figure_object_streams == "disable"
        or options.pdf_figure_remove_unreferenced_resources
    )
    recompressed = 0
    failed = 0
    unsupported_strip_flag = False
    for index, (name, path) in enumerate(pdf_files):
        cmd_work = step_dir / f"run-{index}"
        cmd_work.mkdir(parents=True, exist_ok=True)
        out_path = (cmd_work / f"fig-{index}.pdf").resolve()
        try:
            before_bytes = read_regular_file(path, _MAX_FIGURE_BYTES)
            frozen = runner.freeze_input(path, inputs_dir)
            argv = _qpdf_optimize_argv(frozen, out_path, options)
            result = await runner.run(argv, cmd_work, cmd_work, readonly_inputs=(frozen,))
        except ToolUnavailableError as error:
            outcome.findings.append(unavailable_finding(_RULE, error))
            return
        except (PreparationError, OSError):
            failed += 1
            continue
        if (
            result.timed_out
            or result.output_limited
            or result.resource_exceeded is not None
            or result.returncode not in {0, 3}
        ):
            if (
                options.pdf_figure_strip_metadata
                and result.returncode == 2
                and any(
                    marker in result.stderr.lower()
                    for marker in ("--remove-info", "--remove-metadata", "unrecognized")
                )
            ):
                unsupported_strip_flag = True
            failed += 1
            continue
        try:
            new_bytes = read_regular_file(out_path, _MAX_FIGURE_BYTES, root=cmd_work)
        except OSError:
            failed += 1
            continue
        before = len(before_bytes)
        must_rewrite = structural_required and new_bytes != before_bytes
        if len(new_bytes) > 0 and (len(new_bytes) < before or must_rewrite):
            _atomic_write_bytes(path, new_bytes)
            recompressed += 1
            verb = _pdf_rewrite_verb(before, len(new_bytes), options)
            outcome.changes.append(
                Change(
                    name,
                    kind=ChangeKind.REWRITE,
                    reason=f"{verb} PDF figure ({before} -> {len(new_bytes)} bytes).",
                )
            )
    if failed:
        hint = (
            " (pdf_figure_strip_metadata requires qpdf >= 11.7 supporting "
            "--remove-info and --remove-metadata)"
            if unsupported_strip_flag
            else ""
        )
        outcome.findings.append(
            Finding(
                _RULE,
                f"PDF figure optimization failed on {failed} of {len(pdf_files)} file(s); "
                f"recompressed {recompressed}{hint}.",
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
    step_dir: Path
    inputs_dir: Path
    files: dict[str, Path]
    options: SourceTransformOptions
    runner: CommandRunner
    outcome: FigureOptimizationOutcome


def _magick_coder(suffix: str) -> str:
    """Return the explicit ImageMagick coder prefix for a supported raster suffix."""
    return "png" if suffix == ".png" else "jpeg"


def _magick_raster_argv(
    frozen: Path,
    out_path: Path,
    suffix: str,
    options: SourceTransformOptions,
    *,
    to_jpeg: bool,
) -> list[str]:
    """Build the hardened ``magick`` argv with explicit coder pinning and safe options."""
    in_coder = _magick_coder(suffix)
    out_coder = "jpeg" if to_jpeg else in_coder
    argv = ["magick", f"{in_coder}:{frozen}"]
    if options.raster_strip_metadata:
        argv.extend(["-auto-orient", "+profile", "!icc,*", "+set", "comment"])
    if options.raster_max_dimension_px is not None:
        dim = options.raster_max_dimension_px
        argv.extend(["-resize", f"{dim}x{dim}>"])
    if options.raster_colorspace is not None:
        argv.extend(["-colorspace", options.raster_colorspace])
    if out_coder == "png":
        argv.extend(["-define", "png:exclude-chunk=date,time"])
    if out_coder == "jpeg":
        argv.extend(["-quality", str(options.raster_jpeg_quality)])
    argv.append(f"{out_coder}:{out_path}")
    return argv


def _magick_run_options(cmd_work: Path, runner: CommandRunner) -> RunOptions:
    """Stage Fledge's strict ImageMagick ``policy.xml`` and return allowlisted env options."""
    config_dir = (cmd_work / "magick-config").resolve()
    tmp_dir = (cmd_work / "magick-tmp").resolve()
    config_dir.mkdir(parents=True, exist_ok=True)
    tmp_dir.mkdir(parents=True, exist_ok=True)
    (config_dir / "policy.xml").write_text(_MAGICK_STRICT_POLICY_XML, encoding="utf-8")
    mem_mb = max(64, min(runner.limits.max_memory_mb, 512))
    disk_mb = max(64, min(runner.limits.max_file_bytes // MIB, 512))
    return RunOptions(
        extra_env=(
            ("MAGICK_CONFIGURE_PATH", str(config_dir)),
            ("MAGICK_TEMPORARY_PATH", str(tmp_dir)),
            ("MAGICK_THREAD_LIMIT", "1"),
            ("MAGICK_OCL_DEVICE", "off"),
            ("MAGICK_SYNCHRONIZE", "true"),
            ("MAGICK_MEMORY_LIMIT", f"{mem_mb}MiB"),
            ("MAGICK_MAP_LIMIT", f"{mem_mb}MiB"),
            ("MAGICK_DISK_LIMIT", f"{disk_mb}MiB"),
            ("MAGICK_TIME_LIMIT", str(runner.limits.timeout_seconds)),
        )
    )


def _commit_optimized_raster(
    name: str, path: Path, new_bytes: bytes, before: int, ctx: _RasterContext, *, to_jpeg: bool
) -> None:
    """Write an optimized raster atomically into staging and update TeX references."""
    if to_jpeg:
        new_rel = name.rsplit(".", 1)[0] + ".jpg"
        target = ctx.prepared / new_rel
        _atomic_write_bytes(target, new_bytes)
        ctx.files[new_rel] = target
        _rewrite_tex_figure_ref(ctx.files, name, new_rel)
        path.unlink()
        ctx.files.pop(name, None)
        ctx.outcome.changes.append(
            Change(
                new_rel,
                kind=ChangeKind.REWRITE,
                reason=f"Converted opaque PNG {name} to JPEG ({before} -> {len(new_bytes)} bytes).",
            )
        )
    else:
        _atomic_write_bytes(path, new_bytes)
        ctx.outcome.changes.append(
            Change(
                name,
                kind=ChangeKind.REWRITE,
                reason=f"Optimized raster figure ({before} -> {len(new_bytes)} bytes).",
            )
        )


def _needs_magick_for_raster(options: SourceTransformOptions, *, to_jpeg: bool) -> bool:
    """Return whether ``magick`` should process a raster under ``options``."""
    return (
        to_jpeg
        or options.raster_max_dimension_px is not None
        or options.raster_strip_metadata
        or options.raster_colorspace is not None
    )


async def _run_magick_raster(
    run_tag: str, path: Path, suffix: str, ctx: _RasterContext, *, to_jpeg: bool
) -> tuple[str, bytes]:
    """Invoke ``magick`` once for ``path`` and return ``(status, output_bytes)``."""
    cmd_work = (ctx.step_dir / run_tag).resolve()
    cmd_work.mkdir(parents=True, exist_ok=True)
    out_path = (cmd_work / f"opt-{run_tag}{'.jpg' if to_jpeg else suffix}").resolve()
    try:
        frozen = ctx.runner.freeze_input(path, ctx.inputs_dir)
        argv = _magick_raster_argv(frozen, out_path, suffix, ctx.options, to_jpeg=to_jpeg)
        run_opts = _magick_run_options(cmd_work, ctx.runner)
        result = await ctx.runner.run(
            argv, cmd_work, cmd_work, readonly_inputs=(frozen,), options=run_opts
        )
    except ToolUnavailableError as error:
        ctx.outcome.findings.append(unavailable_finding(_RULE, error))
        return ("missing", b"")
    except (PreparationError, OSError):
        return ("failed", b"")
    if (
        result.timed_out
        or result.output_limited
        or result.resource_exceeded is not None
        or result.returncode != 0
    ):
        return ("failed", b"")
    try:
        new_bytes = read_regular_file(out_path, _MAX_FIGURE_BYTES, root=cmd_work)
    except OSError:
        return ("failed", b"")
    if not to_jpeg and suffix == ".png" and ctx.options.raster_strip_metadata:
        try:
            new_bytes = _strip_png_metadata_chunks(new_bytes)
        except PreparationError:
            return ("failed", b"")
    return ("ok", new_bytes)


async def _optimize_one_raster_with_magick(
    index: int, name: str, path: Path, ctx: _RasterContext
) -> str:
    """Optimize one raster via ``magick``; return ``'ok'``, ``'failed'``, or ``'missing'``."""
    suffix = PurePosixPath(name).suffix.lower()
    try:
        raw = read_regular_file(path, _MAX_FIGURE_BYTES)
        to_jpeg = suffix == ".png" and ctx.options.convert_opaque_png_to_jpeg and png_is_opaque(raw)
    except (OSError, PreparationError):
        return "failed"
    if to_jpeg:
        new_rel = name.rsplit(".", 1)[0] + ".jpg"
        if new_rel in ctx.files or (ctx.prepared / new_rel).exists():
            to_jpeg = False
    if not _needs_magick_for_raster(ctx.options, to_jpeg=to_jpeg):
        return "ok"
    status, new_bytes = await _run_magick_raster(f"run-{index}", path, suffix, ctx, to_jpeg=to_jpeg)
    if status != "ok":
        return status
    if to_jpeg and len(new_bytes) >= len(raw):
        if not _needs_magick_for_raster(ctx.options, to_jpeg=False):
            return "ok"
        to_jpeg = False
        status, new_bytes = await _run_magick_raster(
            f"run-{index}-png", path, suffix, ctx, to_jpeg=False
        )
        if status != "ok":
            return status
    transform_requested = (
        not to_jpeg
        and (ctx.options.raster_strip_metadata or ctx.options.raster_colorspace is not None)
        and new_bytes != raw
    )
    if len(new_bytes) > 0 and (len(new_bytes) < len(raw) or transform_requested):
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
    needs_magick = (
        options.raster_max_dimension_px is not None
        or options.convert_opaque_png_to_jpeg
        or options.raster_strip_metadata
        or options.raster_colorspace is not None
    )
    step_dir = (work / "opt-raster").resolve()
    step_dir.mkdir(parents=True, exist_ok=True)
    ctx = _RasterContext(
        prepared, work, step_dir, step_dir / "inputs", files, options, runner, outcome
    )
    failed = 0
    for index, (name, path) in enumerate(rasters):
        if needs_magick:
            status = await _optimize_one_raster_with_magick(index, name, path, ctx)
            if status == "missing":
                return
            if status == "failed":
                failed += 1
        elif PurePosixPath(name).suffix.lower() == ".png":
            try:
                raw = read_regular_file(path, _MAX_FIGURE_BYTES)
                repacked = recompress_png_lossless(raw)
            except (OSError, PreparationError, zlib.error):
                failed += 1
                continue
            if 0 < len(repacked) < len(raw):
                _atomic_write_bytes(path, repacked)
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


def _is_safe_svg_ref(value: str) -> bool:
    """Allow only empty, in-document ``#fragment``, and inline ``data:`` SVG references."""
    cleaned = value.strip()
    return not cleaned or cleaned.startswith("#") or cleaned.lower().startswith("data:")


def _css_has_external_ref(css: str) -> bool:
    """Return whether CSS text contains ``@import`` or a non-fragment/non-data ``url()``."""
    if _SVG_IMPORT_RE.search(css):
        return True
    for match in _SVG_CSS_URL_RE.finditer(css):
        ref = match.group(2) if match.group(2) is not None else (match.group(3) or "")
        if not _is_safe_svg_ref(ref):
            return True
    return False


def _svg_element_is_unsafe(elem: ET.Element) -> bool:
    """Return whether one parsed SVG XML element has XInclude, external URIs, or linked files."""
    tag = elem.tag
    if isinstance(tag, str):
        if tag.startswith("{"):
            ns, _, local = tag[1:].partition("}")
            if ns in _XINCLUDE_NS and local.lower() == "include":
                return True
        elif tag.lower().endswith(":include"):
            return True
    for attr, value in elem.attrib.items():
        local_attr = attr.rsplit("}", 1)[-1].lower()
        if local_attr in _SVG_FORBIDDEN_ATTR_LOCALS:
            return True
        if attr in _SVG_REF_ATTRS and not _is_safe_svg_ref(value):
            return True
        if local_attr == "style" and _css_has_external_ref(value):
            return True
    return bool(
        isinstance(tag, str)
        and tag.rsplit("}", 1)[-1].lower() == "style"
        and elem.text
        and _css_has_external_ref(elem.text)
    )


def _svg_has_unsafe_constructs(data: bytes) -> bool:
    """Reject DTD/ENTITY/XInclude, external URIs, and unbundled relative refs in SVG bytes."""
    if b"\0" in data or data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return True
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return True
    if _SVG_UNSAFE_XML_RE.search(text):
        return True
    try:
        root = ET.fromstring(text)
    except ET.ParseError:
        return True
    return any(_svg_element_is_unsafe(elem) for elem in root.iter())


def _inkscape_export_argv(
    frozen: Path, staged_pdf: Path, options: SourceTransformOptions
) -> list[str]:
    """Build the hardened Inkscape SVG-to-PDF export argv."""
    area_flag = (
        "--export-area-drawing" if options.svg_export_area == "drawing" else "--export-area-page"
    )
    argv = [
        "inkscape",
        f"--export-filename={staged_pdf}",
        "--export-type=pdf",
        f"--export-pdf-version={options.svg_export_pdf_version}",
        area_flag,
        f"--export-dpi={options.svg_export_dpi}",
    ]
    if options.svg_export_text_to_path:
        argv.append("--export-text-to-path")
    argv.append(str(frozen))
    return argv


@dataclass(frozen=True, slots=True)
class _SvgContext:
    """Shared context for SVG-to-PDF conversion over staged copies."""

    prepared: Path
    step_dir: Path
    inputs_dir: Path
    files: dict[str, Path]
    options: SourceTransformOptions
    runner: CommandRunner
    outcome: FigureOptimizationOutcome


async def _convert_one_svg_with_inkscape(
    index: int, name: str, path: Path, ctx: _SvgContext
) -> str:
    """Export one SVG via Inkscape and return its status tag."""
    pdf_rel = name.rsplit(".", 1)[0] + ".pdf"
    out_pdf = ctx.prepared / pdf_rel
    if pdf_rel in ctx.files or out_pdf.exists():
        return "skipped"
    try:
        svg_bytes = read_regular_file(path, _MAX_FIGURE_BYTES)
    except OSError:
        return "failed"
    if _svg_has_unsafe_constructs(svg_bytes):
        return "unsafe"
    cmd_work = (ctx.step_dir / f"run-{index}").resolve()
    profile_dir = (cmd_work / "inkscape-profile").resolve()
    profile_dir.mkdir(parents=True, exist_ok=True)
    staged_pdf = (cmd_work / f"svg-{index}.pdf").resolve()
    try:
        frozen = ctx.runner.freeze_input(path, ctx.inputs_dir)
        argv = _inkscape_export_argv(frozen, staged_pdf, ctx.options)
        run_opts = RunOptions(
            extra_env=(
                ("INKSCAPE_PROFILE_DIR", str(profile_dir)),
                ("GTK_USE_PORTAL", "0"),
            )
        )
        result = await ctx.runner.run(
            argv, cmd_work, cmd_work, readonly_inputs=(frozen,), options=run_opts
        )
    except ToolUnavailableError as error:
        ctx.outcome.findings.append(unavailable_finding(_RULE, error))
        return "missing"
    except (PreparationError, OSError):
        return "failed"
    if (
        result.timed_out
        or result.output_limited
        or result.resource_exceeded is not None
        or result.returncode != 0
    ):
        return "failed"
    try:
        pdf_bytes = read_regular_file(staged_pdf, _MAX_FIGURE_BYTES, root=cmd_work)
    except OSError:
        return "failed"
    if not pdf_bytes.startswith(b"%PDF-"):
        return "failed"
    _atomic_write_bytes(out_pdf, pdf_bytes)
    ctx.files[pdf_rel] = out_pdf
    _rewrite_tex_figure_ref(ctx.files, name, pdf_rel)
    ctx.outcome.changes.append(
        Change(
            pdf_rel,
            kind=ChangeKind.REWRITE,
            reason=f"Converted SVG {name} to PDF via Inkscape.",
        )
    )
    return "converted"


async def _convert_svg_figures(
    prepared: Path,
    work: Path,
    files: dict[str, Path],
    options: SourceTransformOptions,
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
    step_dir = (work / "opt-svg").resolve()
    step_dir.mkdir(parents=True, exist_ok=True)
    ctx = _SvgContext(prepared, step_dir, step_dir / "inputs", files, options, runner, outcome)
    converted = 0
    failed = 0
    rejected_svgs: list[str] = []
    for index, (name, path) in enumerate(svgs):
        status = await _convert_one_svg_with_inkscape(index, name, path, ctx)
        if status == "missing":
            return
        if status == "converted":
            converted += 1
        elif status == "unsafe":
            rejected_svgs.append(name)
            failed += 1
        elif status == "failed":
            failed += 1
    if failed:
        details: dict[str, object] = {
            "checked": len(svgs),
            "converted": converted,
            "failed": failed,
        }
        if rejected_svgs:
            details["rejected_unsafe_svgs"] = rejected_svgs
        outcome.findings.append(
            Finding(
                _RULE,
                f"SVG-to-PDF conversion failed on {failed} of {len(svgs)} file(s); "
                f"converted {converted}.",
                severity="warning",
                status="inconclusive",
                incomplete=True,
                evidence_kind=EvidenceKind.DERIVED,
                details=details,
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
    work.mkdir(parents=True, exist_ok=True)
    work_resolved = work.resolve()
    files, _ = inventory_files(prepared)
    if options.optimize_pdf_figures:
        await _optimize_pdf_figures(work_resolved, files, options, runner, outcome)
    if options.optimize_raster_figures:
        await _optimize_raster_figures(prepared, work_resolved, files, options, runner, outcome)
    if options.convert_svg_to_pdf:
        await _convert_svg_figures(prepared, work_resolved, files, options, runner, outcome)
    if options.externalize_tikz:
        _externalize_tikz_sources(prepared, main, files, outcome)
    return outcome
