"""Tests for copy-only figure optimization, SVG conversion and TikZ externalization (PKG203)."""

from __future__ import annotations

import asyncio
import struct
import zlib
from pathlib import Path

from latexprep.core.errors import ToolUnavailableError
from latexprep.core.options.source_transform_options import SourceTransformOptions
from latexprep.runtime.command_runner import CommandResult, RuntimeLimits
from latexprep.transforms.figure_optimization import (
    optimize_staged_figures,
    png_is_opaque,
    recompress_png_lossless,
)
from tests.support import ProjectTestCase


def _make_png(*, color_type: int = 2, compress_level: int = 0) -> bytes:
    """Create a valid minimal PNG with controllable color type and zlib compression level."""
    ihdr = struct.pack(">IIBBBBB", 16, 16, 8, color_type, 0, 0, 0)
    bpp = 4 if color_type == 6 else 3
    raw = b"".join(b"\x00" + (b"\x42" * (16 * bpp)) for _ in range(16))
    idat = zlib.compress(raw, level=compress_level)

    def chunk(kind: bytes, payload: bytes) -> bytes:
        return (
            struct.pack(">I", len(payload))
            + kind
            + payload
            + struct.pack(">I", zlib.crc32(kind + payload) & 0xFFFFFFFF)
        )

    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", idat) + chunk(b"IEND", b"")


class _FakeRunner:
    """Minimal CommandRunner stub simulating qpdf, magick and inkscape outputs."""

    def __init__(self, *, missing: set[str] | None = None) -> None:
        self.limits = RuntimeLimits()
        self.budget = None
        self.missing = missing or set()
        self.calls: list[list[str]] = []
        self.frozen_paths: set[Path] = set()

    def freeze_input(self, source: Path, directory: Path) -> Path:
        directory.mkdir(parents=True, exist_ok=True)
        dest = (directory / f"frozen-{len(self.frozen_paths)}-{source.name}").resolve()
        dest.write_bytes(source.read_bytes())
        self.frozen_paths.add(dest)
        return dest

    async def run(self, argv: list[str], cwd: Path, workspace: Path, **kwargs) -> CommandResult:
        self.calls.append(list(argv))
        tool = argv[0]
        if tool in self.missing:
            raise ToolUnavailableError(f"{tool} is not installed", tool=tool)
        if tool == "qpdf":
            Path(argv[-1]).write_bytes(b"%PDF-1.4\n%small\n")
        elif tool == "magick":
            out_token = argv[-1]
            assert out_token.startswith(("png:", "jpeg:")), out_token
            Path(out_token.split(":", 1)[1]).write_bytes(b"\xff\xd8\xff\xe0smalljpg\xff\xd9")
        elif tool == "inkscape":
            out_arg = next(a for a in argv if a.startswith("--export-filename="))
            Path(out_arg.split("=", 1)[1]).write_bytes(b"%PDF-1.4\n%from-svg\n")
        return CommandResult(0, "", "", resolved_command=list(argv))


class FigureOptimizationTests(ProjectTestCase):
    """Verify copy-only PDF/raster optimization, SVG->PDF export and TikZ externalization."""

    def test_copy_only_pdf_raster_svg_and_tikz_transforms(self) -> None:
        opaque_png = _make_png(color_type=2, compress_level=0)
        alpha_png = _make_png(color_type=6, compress_level=0)
        self.assertTrue(png_is_opaque(opaque_png))
        self.assertFalse(png_is_opaque(alpha_png))
        self.assertLess(len(recompress_png_lossless(opaque_png)), len(opaque_png))

        self.write("fig.pdf", b"%PDF-1.4\n" + (b"0" * 400))
        self.write("photo.png", opaque_png)
        self.write("icon.png", alpha_png)
        self.write("plot.svg", b"<svg xmlns='http://www.w3.org/2000/svg'/>")
        self.write(
            "main.tex",
            "\\documentclass{article}\n\\usepackage{graphicx}\n\\usepackage{tikz}\n"
            "\\begin{document}\n"
            "\\includegraphics{photo.png}\n"
            "\\includegraphics{icon.png}\n"
            "\\includesvg[width=0.5\\linewidth]{plot}\n"
            "\\begin{tikzpicture}\\draw (0,0)--(1,1);\\end{tikzpicture}\n"
            "\\end{document}\n",
        )
        work = self.root.parent / "_fig_opt_work"
        work.mkdir(exist_ok=True)
        runner = _FakeRunner()
        opts = SourceTransformOptions(
            optimize_pdf_figures=True,
            optimize_raster_figures=True,
            convert_opaque_png_to_jpeg=True,
            convert_svg_to_pdf=True,
            externalize_tikz=True,
        )
        outcome = asyncio.run(optimize_staged_figures(self.root, work, "main.tex", opts, runner))  # type: ignore[arg-type]
        self.assertTrue(all(f.code == "PKG203" and f.status == "passed" for f in outcome.findings))
        # PDF recompressed smaller.
        self.assertEqual((self.root / "fig.pdf").read_bytes(), b"%PDF-1.4\n%small\n")
        # Opaque PNG converted to JPEG while alpha PNG remained PNG!
        self.assertTrue((self.root / "photo.jpg").is_file())
        self.assertFalse((self.root / "photo.png").exists())
        self.assertTrue((self.root / "icon.png").is_file())
        # SVG exported to PDF and TeX references rewritten.
        self.assertTrue((self.root / "plot.pdf").is_file())
        tex = (self.root / "main.tex").read_text(encoding="utf-8")
        self.assertIn("\\includegraphics{photo.jpg}", tex)
        self.assertIn("\\includegraphics[width=0.5\\linewidth]{plot.pdf}", tex)
        self.assertIn("\\tikzexternalize[prefix=tikz-cache/]", tex)

        # Missing optional tool marks finding prevents_checking=True with missing_tools metadata.
        missing_runner = _FakeRunner(missing={"qpdf"})
        missing_out = asyncio.run(
            optimize_staged_figures(
                self.root,
                work,
                "main.tex",
                SourceTransformOptions(optimize_pdf_figures=True),
                missing_runner,  # type: ignore[arg-type]
            )
        )
        self.assertTrue(missing_out.findings[0].prevents_checking)
        self.assertEqual(missing_out.findings[0].details["missing_tools"], ["qpdf"])

    def test_sandbox_grants_collision_protection_url_safety_and_png_budget(self) -> None:
        from latexprep.core.errors import PreparationError

        # Bounded PNG decompression rejects oversized inflation.
        opaque_png = _make_png(color_type=2, compress_level=0)
        with self.assertRaises(PreparationError):
            recompress_png_lossless(opaque_png, max_decoded_bytes=16)

        # Sibling fig.pdf protects existing asset from SVG conversion overwrite; \url is untouched.
        self.write("fig.pdf", b"%PDF-1.4\n%keep-existing\n")
        self.write("fig.svg", b"<svg/>")
        self.write("other.svg", b"<svg/>")
        self.write(
            "main.tex",
            "\\documentclass{article}\n\\begin{document}\n"
            "\\url{other.svg}\n\\includesvg{other}\n"
            "\\end{document}\n",
        )
        work = self.root.parent / "_fig_opt_strict"
        work.mkdir(exist_ok=True)
        seen_grants: list[tuple[Path, tuple[Path, ...]]] = []

        class _GrantCheckingRunner(_FakeRunner):
            async def run(
                self, argv: list[str], cwd: Path, workspace: Path, **kwargs
            ) -> CommandResult:
                ro = tuple(kwargs.get("readonly_inputs", ()))
                seen_grants.append((workspace, ro))
                # Every output path must reside inside workspace, and input must be granted.
                if argv[0] == "inkscape":
                    out_arg = next(a for a in argv if a.startswith("--export-filename="))
                    out_path = Path(out_arg.split("=", 1)[1])
                    if not out_path.is_relative_to(workspace):
                        raise AssertionError(f"output {out_path} outside workspace {workspace}")
                return await super().run(argv, cwd, workspace, **kwargs)

        runner = _GrantCheckingRunner()
        opts = SourceTransformOptions(convert_svg_to_pdf=True)
        outcome = asyncio.run(optimize_staged_figures(self.root, work, "main.tex", opts, runner))  # type: ignore[arg-type]
        self.assertTrue(seen_grants)
        for _ws, ro in seen_grants:
            self.assertTrue(ro)
        # Existing fig.pdf was NOT overwritten; other.svg converted; \url{other.svg} stayed intact.
        self.assertEqual((self.root / "fig.pdf").read_bytes(), b"%PDF-1.4\n%keep-existing\n")
        tex = (self.root / "main.tex").read_text(encoding="utf-8")
        self.assertIn("\\url{other.svg}", tex)
        self.assertIn("\\includegraphics{other.pdf}", tex)
        self.assertEqual(outcome.findings[0].status, "passed")
