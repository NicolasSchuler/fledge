"""Tests for copy-only figure optimization, SVG conversion and TikZ externalization (PKG203)."""

from __future__ import annotations

import asyncio
import struct
import zlib
from pathlib import Path
from typing import cast
from unittest.mock import patch

from latexprep.core.errors import PreparationError, ToolUnavailableError
from latexprep.core.options.source_transform_options import SourceTransformOptions
from latexprep.runtime.command_runner import CommandResult, CommandRunner, RuntimeLimits
from latexprep.tex.source_graph import SourceGraph
from latexprep.transforms.figure_optimization import (
    FigureOptimizationOutcome,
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


class _FailedConverter(_FakeRunner):
    """Model incomplete and rejected converter results without running external commands."""

    def __init__(self, mode: str) -> None:
        super().__init__()
        self.mode = mode

    async def run(self, argv: list[str], cwd: Path, workspace: Path, **kwargs) -> CommandResult:
        self.calls.append(argv)
        if self.mode == "io":
            raise OSError("conversion unavailable")
        if self.mode == "rejected":
            return CommandResult(2, "", "unrecognized --remove-info", resolved_command=argv)
        if self.mode == "invalid":
            if argv[0] == "inkscape":
                output = next(arg.split("=", 1)[1] for arg in argv if "--export-filename=" in arg)
            else:
                output = argv[-1].split(":", 1)[-1]
            Path(output).write_bytes(b"not an image")
        return CommandResult(0, "", "", resolved_command=argv, timed_out=self.mode == "timeout")


class FigureOptimizationTests(ProjectTestCase):
    """Verify copy-only PDF/raster optimization, SVG->PDF export and TikZ externalization."""

    def _convert(
        self, project: Path, main: str, runner: _FakeRunner | None = None
    ) -> FigureOptimizationOutcome:
        """Exercise format changes with controlled converters and a separate workspace."""
        options = SourceTransformOptions(
            optimize_raster_figures=True,
            convert_opaque_png_to_jpeg=True,
            convert_svg_to_pdf=True,
        )
        return self._optimize(project, options, runner or _FakeRunner(), main)

    def _optimize(
        self,
        project: Path,
        options: SourceTransformOptions,
        runner: _FakeRunner,
        main: str = "main.tex",
        *,
        installed=None,
    ) -> FigureOptimizationOutcome:
        return asyncio.run(
            optimize_staged_figures(
                project,
                self.root / (project.name + "-work"),
                main,
                options,
                cast(CommandRunner, runner),
                installed=installed,
            )
        )

    def test_graphics_search_paths_and_nested_mains_resolve_after_conversion(self) -> None:
        """Rewrite only arguments that actually read the converted figure and report the diff."""
        main = "paper/main.tex"
        body = (
            "\ufeff% \\includegraphics{photo.png}\r\n"
            "\\includegraphics[width=2cm]{ photo.png }\r\n"
            "\\includegraphics{photo}\r\n"
            "\\includegraphics{alternate/photo.png}\r\n"
        )
        project = self.write_project(
            {
                main: (
                    "\\documentclass{article}\n\\graphicspath{{figures/}}\n"
                    "\\begin{document}\n\\input{parts/body}\n\\end{document}\n"
                ),
                "paper/parts/body.tex": body,
                "paper/figures/photo.png": _make_png(),
                "paper/alternate/photo.png": _make_png(color_type=6),
            }
        )
        before = SourceGraph.build(project, main)
        self.assertIn("paper/figures/photo.png", before.dependencies)
        outcome = self._convert(project, main)
        self.assertTrue(all(f.status == "passed" for f in outcome.findings))
        after = SourceGraph.build(project, main)
        self.assertTrue(after.is_complete, after.findings)
        self.assertEqual(
            [ref.target for ref in after.references.values() if ref.command == "includegraphics"],
            ["paper/figures/photo.jpg", "paper/figures/photo.jpg", "paper/alternate/photo.png"],
        )
        expected = body.replace("{ photo.png }", "{ figures/photo.jpg }").replace(
            "{photo}", "{figures/photo.jpg}"
        )
        self.assertEqual((project / "paper/parts/body.tex").read_bytes(), expected.encode())
        self.assertFalse((project / "paper/figures/photo.png").exists())
        changes = {c.path: c for c in outcome.changes}
        self.assertIn("figures/photo.jpg", changes["paper/parts/body.tex"].diff or "")
        self.assertIn("paper/figures/photo.png", changes)
        self.assertIn("paper/figures/photo.jpg", changes)

    def test_unresolved_or_uneditable_references_preserve_the_original_png(self) -> None:
        """Decline conversion when a literal rewrite cannot account for every use."""
        for index, body in enumerate(
            (
                "\\includegraphics{\\figureName}",
                "\\includegraphics{photo.png}\\includegraphics{\\figureName}",
                "\\newcommand{\\photo}{\\includegraphics{photo.png}}",
                "\\includegraphics{photo.png}\\verbatiminput{photo.png}",
                "\\includegraphics{photo.png}\n\\endinput\\includegraphics{photo.png}",
            )
        ):
            with self.subTest(body=body):
                tex = (
                    f"\\documentclass{{article}}\n\\begin{{document}}\n{body}\n\\end{{document}}\n"
                )
                project = self.write_project(
                    {"main.tex": tex, "photo.png": _make_png()}, name=f"uncertain-{index}"
                )
                outcome = self._convert(project, "main.tex")
                self.assertTrue(any(f.status == "inconclusive" for f in outcome.findings))
                self.assertEqual(outcome.changes, [])
                self.assertEqual((project / "main.tex").read_text(), tex)
                self.assertEqual((project / "photo.png").read_bytes(), _make_png())
                self.assertFalse((project / "photo.jpg").exists())

    def test_invalid_conversion_output_is_not_published_or_referenced(self) -> None:
        """Keep the original image and TeX when a successful process writes invalid data."""
        tex = (
            "\\documentclass{article}\n\\begin{document}\\includegraphics{photo.png}\\end{document}"
        )
        project = self.write_project({"main.tex": tex, "photo.png": _make_png()})
        outcome = self._convert(project, "main.tex", _FailedConverter("invalid"))
        self.assertEqual(outcome.findings[0].status, "inconclusive")
        self.assertEqual(outcome.changes, [])
        self.assertEqual((project / "main.tex").read_text(), tex)
        self.assertEqual((project / "photo.png").read_bytes(), _make_png())
        self.assertFalse((project / "photo.jpg").exists())

    def test_source_write_failure_keeps_original_png(self) -> None:
        """Only remove a replaced image once its new reference has been written."""
        tex = (
            "\\documentclass{article}\n\\begin{document}\\includegraphics{photo.png}\\end{document}"
        )
        project = self.write_project({"main.tex": tex, "photo.png": _make_png()})
        replace = Path.replace

        def fail_tex_write(path: Path, target: Path) -> Path:
            if target == project / "main.tex":
                raise OSError("failed TeX write")
            return replace(path, target)

        with (
            patch.object(Path, "replace", fail_tex_write),
            self.assertRaisesRegex(OSError, "failed TeX write"),
        ):
            self._convert(project, "main.tex")
        self.assertEqual((project / "main.tex").read_text(), tex)
        self.assertEqual((project / "photo.png").read_bytes(), _make_png())

    def test_svg_conversion_must_not_shadow_unrelated_graphics(self) -> None:
        """Decline a new PDF that would redirect an existing suffixless figure reference."""
        tex = (
            "\\documentclass{article}\n\\begin{document}\n"
            "\\includegraphics{plot}\n\\includesvg{plot.svg}\n\\end{document}\n"
        )
        project = self.write_project(
            {"main.tex": tex, "plot.svg": "<svg/>", "plot.png": _make_png(color_type=6)}
        )
        outcome = self._convert(project, "main.tex")
        self.assertTrue(any(f.status == "inconclusive" for f in outcome.findings))
        self.assertFalse((project / "plot.pdf").exists())
        self.assertEqual((project / "main.tex").read_text(), tex)

    def test_uppercase_svg_reference_uses_the_nested_main_directory(self) -> None:
        """Resolve the actual uppercase SVG input and leave URL text untouched."""
        tex = (
            "\\documentclass{article}\n\\begin{document}\n"
            "\\url{plot.SVG}\n\\includesvg{plot.SVG}\n\\end{document}\n"
        )
        project = self.write_project({"paper/main.tex": tex, "paper/plot.SVG": "<svg/>"})
        outcome = self._convert(project, "paper/main.tex")
        self.assertEqual(outcome.findings[-1].status, "passed")
        updated = (project / "paper/main.tex").read_text()
        self.assertEqual(
            updated, tex.replace(r"\includesvg{plot.SVG}", r"\includegraphics{plot.pdf}")
        )
        self.assertTrue((project / "paper/plot.pdf").is_file())
        self.assertTrue((project / "paper/plot.SVG").is_file())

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
        outcome = asyncio.run(
            optimize_staged_figures(self.root, work, "main.tex", opts, cast(CommandRunner, runner))
        )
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
                cast(CommandRunner, missing_runner),
            )
        )
        self.assertTrue(missing_out.findings[0].prevents_checking)
        self.assertEqual(missing_out.findings[0].details["missing_tools"], ["qpdf"])

    def test_sandbox_grants_collision_protection_url_safety_and_png_budget(self) -> None:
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
        outcome = asyncio.run(
            optimize_staged_figures(self.root, work, "main.tex", opts, cast(CommandRunner, runner))
        )
        self.assertTrue(seen_grants)
        for _ws, ro in seen_grants:
            self.assertTrue(ro)
        # Existing fig.pdf was NOT overwritten; other.svg converted; \url{other.svg} stayed intact.
        self.assertEqual((self.root / "fig.pdf").read_bytes(), b"%PDF-1.4\n%keep-existing\n")
        tex = (self.root / "main.tex").read_text(encoding="utf-8")
        self.assertIn("\\url{other.svg}", tex)
        self.assertIn("\\includegraphics{other.pdf}", tex)
        self.assertEqual(outcome.findings[0].status, "passed")

    def test_converter_failures_do_not_replace_staged_assets(self) -> None:
        """A missing, invalid or rejected output must not replace any input format."""
        files = {
            "main.tex": r"\documentclass{article}\begin{document}\includesvg{plot}\end{document}",
            "plot.svg": "<svg/>",
            "table.pdf": b"%PDF-1.4\n" + b"x" * 100,
            "photo.png": _make_png(),
        }
        options = SourceTransformOptions(
            optimize_pdf_figures=True,
            pdf_figure_strip_metadata=True,
            optimize_raster_figures=True,
            raster_max_dimension_px=128,
            convert_svg_to_pdf=True,
        )
        for mode in ("io", "rejected", "timeout", "missing-output", "invalid"):
            with self.subTest(mode=mode):
                project = self.write_project(files, name=mode)
                runner = _FailedConverter(mode)
                result = self._optimize(project, options, runner)
                self.assertEqual(result.changes, [])
                self.assertEqual([f.status for f in result.findings], ["inconclusive"] * 3)
                self.assertEqual([f.details["failed"] for f in result.findings], [1, 1, 1])
                self.assertEqual("--remove-info" in result.findings[0].message, mode == "rejected")
                self.assertIn("128x128>", runner.calls[1])
                self.assertFalse((project / "plot.pdf").exists())
                for name, data in files.items():
                    expected = data.encode() if isinstance(data, str) else data
                    self.assertEqual((project / name).read_bytes(), expected)

    def test_missing_image_tools_leave_original_sources(self) -> None:
        tex = r"\documentclass{article}\includegraphics{photo.png}\includesvg{plot}"
        project = self.write_project(
            {"main.tex": tex, "photo.png": _make_png(), "plot.svg": "<svg/>"}
        )
        outcome = self._convert(project, "main.tex", _FakeRunner(missing={"magick", "inkscape"}))
        self.assertEqual(
            [f.details["missing_tools"] for f in outcome.findings], [["magick"], ["inkscape"]]
        )
        self.assertEqual(outcome.changes, [])
        self.assertEqual((project / "main.tex").read_text(), tex)
        self.assertEqual((project / "photo.png").read_bytes(), _make_png())

    def test_safe_svg_converts_alongside_rejected_inputs(self) -> None:
        """Only inline images, fragment references and local styles should reach Inkscape."""
        unsafe = [
            b"<svg>\0</svg>",
            b"<svg>\xff</svg>",
            b"<svg>",
            b"<!DOCTYPE svg><svg/>",
            b'<svg xmlns:xi="http://www.w3.org/2001/XInclude"><xi:include/></svg>',
            b'<svg xml:base="elsewhere/"/>',
            b'<svg><image href="photo.png"/></svg>',
            b'<svg><style>@import "palette.css";</style></svg>',
            b'<svg><rect style="fill:url(palette.svg#ink)"/></svg>',
        ]
        rejected = {f"unsafe-{i}.svg": data for i, data in enumerate(unsafe)}
        safe = (
            '<svg xmlns="http://www.w3.org/2000/svg"><style>.label{fill:url("#ink")}</style>'
            '<use href="#label"/><image href="data:image/png;base64,QQ=="/></svg>'
        )
        tex = r"\documentclass{article}\begin{document}\includesvg{safe}\end{document}"
        project = self.write_project({**rejected, "main.tex": tex, "safe.svg": safe})
        runner = _FakeRunner()
        outcome = self._convert(project, "main.tex", runner)
        self.assertEqual(len(runner.calls), 1)
        (finding,) = outcome.findings
        self.assertEqual(finding.status, "inconclusive")
        self.assertEqual(finding.details["rejected_unsafe_svgs"], sorted(rejected))
        self.assertEqual(finding.details["converted"], 1)
        self.assertIn(r"\includegraphics{safe.pdf}", (project / "main.tex").read_text())

    def test_svg_references_outside_the_literal_subset_keep_the_source(self) -> None:
        for index, body in enumerate(
            (
                r"\newcommand{\plot}{\includesvg{plot}}",
                r"\includesvg{\name}",
                r"\includesvg{missing}",
                r"\includesvg{plot}\input{missing}",
                r"\ifdefined\showplot\includesvg{plot}\fi",
                r"\end{document}\includesvg{plot}",
            )
        ):
            with self.subTest(body=body):
                tex = r"\documentclass{article}\begin{document}" + body + r"\end{document}"
                project = self.write_project(
                    {"main.tex": tex, "plot.svg": "<svg/>"}, name=f"svg-{index}"
                )
                outcome = self._convert(project, "main.tex")
                self.assertEqual(outcome.findings[0].status, "inconclusive")
                self.assertEqual(outcome.changes, [])
                self.assertFalse((project / "plot.pdf").exists())
                self.assertEqual((project / "main.tex").read_text(), tex)

    def test_lossless_recompression_skips_optimized_and_unlisted_rasters(self) -> None:
        png = _make_png()
        self.assertFalse(png_is_opaque(b"other"))
        with self.assertRaises(PreparationError):
            recompress_png_lossless(b"other")
        small = recompress_png_lossless(png)
        files = {
            "large.png": png,
            "unchanged.png": small,
            "unlisted.png": png,
            "invalid.png": b"bad",
        }
        project = self.write_project(files)
        runner = _FakeRunner()
        options = SourceTransformOptions(
            optimize_raster_figures=True,
            raster_allowlist=("large.png", "unchanged.png", "invalid.png"),
        )
        result = self._optimize(project, options, runner)
        self.assertEqual(runner.calls, [])
        self.assertEqual(result.findings[0].details, {"checked": 3, "failed": 1})
        self.assertEqual([change.path for change in result.changes], ["large.png"])
        for name, data in files.items():
            self.assertEqual((project / name).read_bytes(), small if name == "large.png" else data)

    def test_larger_converted_jpeg_never_replaces_png_when_fallback_fails(self) -> None:
        class LargeJpeg(_FakeRunner):
            async def run(
                self, argv: list[str], cwd: Path, workspace: Path, **kwargs
            ) -> CommandResult:
                self.calls.append(argv)
                if argv[-1].startswith("jpeg:"):
                    Path(argv[-1].split(":", 1)[1]).write_bytes(
                        b"\xff\xd8\xff" + b"x" * 2048 + b"\xff\xd9"
                    )
                    return CommandResult(0, "", "", resolved_command=argv)
                return CommandResult(1, "", "retry failed", resolved_command=argv)

        for strip in (False, True):
            with self.subTest(strip=strip):
                project = self.write_project({"photo.png": _make_png()}, name=f"fallback-{strip}")
                runner = LargeJpeg()
                options = SourceTransformOptions(
                    optimize_raster_figures=True,
                    convert_opaque_png_to_jpeg=True,
                    raster_strip_metadata=strip,
                )
                result = self._optimize(project, options, runner)
                self.assertEqual(len(runner.calls), 2 if strip else 1)
                self.assertEqual(result.findings[0].status, "inconclusive" if strip else "passed")
                self.assertFalse((project / "photo.jpg").exists())
                self.assertEqual((project / "photo.png").read_bytes(), _make_png())

    def test_metadata_removal_can_grow_a_pdf_but_optimization_alone_cannot(self) -> None:
        project = self.write_project({"small.pdf": b"%PDF-1.4\n"})
        runner = _FakeRunner()
        for strip in (False, True, True):
            options = SourceTransformOptions(
                optimize_pdf_figures=True, pdf_figure_strip_metadata=strip
            )
            before = (project / "small.pdf").read_bytes()
            result = self._optimize(project, options, runner)
            after = (project / "small.pdf").read_bytes()
            if strip:
                self.assertEqual(after, b"%PDF-1.4\n%small\n")
            else:
                self.assertEqual(after, before)
            self.assertEqual(bool(result.changes), before != after)

    def test_tikz_externalization_skips_inactive_or_configured_sources(self) -> None:
        picture = r"\begin{tikzpicture}\end{tikzpicture}"
        for index, (main, body, status) in enumerate(
            (
                (b"\\usepackage{tikz}", "% " + picture, None),
                (b"\\usepackage{tikz}\\tikzexternalize", picture, "passed"),
                (b"\\usepackage{tikz}\xff", picture, "inconclusive"),
                (b"\\documentclass{article}", picture, None),
            )
        ):
            with self.subTest(main=main):
                project = self.write_project(
                    {"main.tex": main, "z.tex": body}, name=f"tikz-{index}"
                )
                opts = SourceTransformOptions(externalize_tikz=True, optimize_pdf_figures=True)
                outcome = self._optimize(project, opts, _FakeRunner())
                self.assertEqual([f.status for f in outcome.findings], [status] if status else [])
                self.assertEqual(outcome.changes, [])
                self.assertEqual((project / "main.tex").read_bytes(), main)

    def test_shipped_bbl_installed_class_svg_guards_case_collision_and_corrupt_large_jpeg(
        self,
    ) -> None:
        from latexprep.tex.source_resolution import InstalledInputs

        # 1. Shipped .bbl without .bib keeps candidate verification passing for PNG -> JPEG.
        bbl_project = self.write_project(
            {
                "main.tex": (
                    "\\documentclass{article}\\usepackage{graphicx}\\begin{document}"
                    "\\includegraphics{photo}\\bibliography{refs}\\end{document}\n"
                ),
                "main.bbl": "\\begin{thebibliography}{1}\\bibitem{a} Ref.\\end{thebibliography}\n",
                "photo.png": _make_png(),
            },
            name="shipped-bbl",
        )
        opts_jpeg = SourceTransformOptions(
            optimize_raster_figures=True, convert_opaque_png_to_jpeg=True
        )
        res_bbl = self._optimize(bbl_project, opts_jpeg, _FakeRunner())
        self.assertEqual(res_bbl.findings[0].status, "passed", res_bbl.findings[0].message)
        self.assertTrue((bbl_project / "photo.jpg").exists())
        self.assertFalse((bbl_project / "photo.png").exists())

        # 2. Bundled identical installed class works when InstalledInputs is supplied.
        cls_bytes = "\\ProvidesClass{venue}\n\\csname dynamic\\endcsname\n"
        inst_cls = self.write("installed/venue.cls", cls_bytes)
        inst_project = self.write_project(
            {
                "main.tex": (
                    "\\documentclass{venue}\\usepackage{graphicx}\\begin{document}"
                    "\\includegraphics{photo}\\end{document}\n"
                ),
                "venue.cls": cls_bytes,
                "photo.png": _make_png(),
            },
            name="installed-cls",
        )
        installed = InstalledInputs(
            frozenset({"venue.cls"}), {"venue.cls": str(inst_cls)}, frozenset({"venue.cls"})
        )
        res_inst = self._optimize(inst_project, opts_jpeg, _FakeRunner(), installed=installed)
        self.assertEqual(res_inst.findings[0].status, "passed", res_inst.findings[0].message)
        self.assertTrue((inst_project / "photo.jpg").exists())

        # 3. \svgpath and svg-only options decline \includesvg rewriting cleanly.
        for label, tex in (
            (
                "svgpath",
                "\\documentclass{article}\\usepackage{svg}\\svgpath{{figs/}}"
                "\\begin{document}\\includesvg{plot}\\end{document}\n",
            ),
            (
                "svg-opt",
                "\\documentclass{article}\\usepackage{svg}"
                "\\begin{document}\\includesvg[inkscapelatex=false]{plot}\\end{document}\n",
            ),
        ):
            with self.subTest(case=label):
                svg_proj = self.write_project(
                    {"main.tex": tex, "plot.svg": "<svg/>"}, name=f"svg-{label}"
                )
                res_svg = self._optimize(
                    svg_proj, SourceTransformOptions(convert_svg_to_pdf=True), _FakeRunner()
                )
                self.assertEqual(res_svg.findings[0].status, "inconclusive")
                self.assertFalse((svg_proj / "plot.pdf").exists())

        # 4. Case-only destination collision (Photo.JPG next to photo.png) skips JPEG conversion.
        case_proj = self.write_project(
            {
                "main.tex": (
                    "\\documentclass{article}\\usepackage{graphicx}\\begin{document}"
                    "\\includegraphics{photo.png}\\end{document}\n"
                ),
                "photo.png": _make_png(),
                "Photo.JPG": b"\xff\xd8\xff\xd9",
            },
            name="case-collision",
        )
        res_case = self._optimize(case_proj, opts_jpeg, _FakeRunner())
        self.assertEqual(res_case.findings[0].status, "passed")
        self.assertTrue((case_proj / "photo.png").exists())

        # 5. Oversized corrupt JPEG output from magick fails validation instead of passing.
        class CorruptLargeJpeg(_FakeRunner):
            async def run(
                self, argv: list[str], cwd: Path, workspace: Path, **kwargs
            ) -> CommandResult:
                self.calls.append(argv)
                Path(argv[-1].split(":", 1)[1]).write_bytes(b"NOT-A-JPEG" * 512)
                return CommandResult(0, "", "", resolved_command=argv)

        corrupt_proj = self.write_project({"photo.png": _make_png()}, name="corrupt-large")
        res_corrupt = self._optimize(corrupt_proj, opts_jpeg, CorruptLargeJpeg())
        self.assertEqual(res_corrupt.findings[0].status, "inconclusive")
        self.assertEqual(res_corrupt.findings[0].details["failed"], 1)
