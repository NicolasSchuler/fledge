"""Regression tests for every confirmed finding from the Milestone B dual-model review."""

from __future__ import annotations

import asyncio
import struct
import tempfile
import unittest
import zlib
from pathlib import Path
from unittest.mock import patch

from click.testing import CliRunner

from latexprep.build._texfmt_configuration import (
    build_effective_texfmt_config,
    judge_texfmt_config,
    serialize_texfmt_toml,
)
from latexprep.build.engine_selection import (
    LUAOTFLOAD_CONFIGURATION_NAMES,
    find_luaotfload_configurations,
)
from latexprep.checks.chktex.lint import _command as chktex_command
from latexprep.checks.manuscript.word_count import check_manuscript_word_count
from latexprep.checks.pdf.measurements import measure_pdf_policies
from latexprep.cli.app import cli
from latexprep.core.errors import SettingsError
from latexprep.core.options.formatting_options import FormattingOptions
from latexprep.core.options.manuscript_check_options import ManuscriptCheckOptions
from latexprep.core.options.pdf_check_options import PdfCheckOptions
from latexprep.core.options.source_transform_options import SourceTransformOptions
from latexprep.core.png_support import PNG_SIGNATURE
from latexprep.core.resource_budget import ResourceBudget
from latexprep.runtime.command_runner import CommandResult, ToolVersion
from latexprep.runtime.jvm_launcher import _jvm_heap_mb, resolve_verapdf_jvm
from latexprep.runtime.sandbox import BubblewrapSandbox
from latexprep.transforms.figure_optimization import (
    _strip_png_metadata_chunks,
    _svg_has_unsafe_constructs,
    optimize_staged_figures,
)
from latexprep.workflow.config_loader import load_settings
from tests.fakes import FakeCommandRunner, Reply, ToolCall
from tests.pdf_fakes import DetailRunner


def _png_chunk(chunk_type: bytes, data: bytes) -> bytes:
    crc = zlib.crc32(chunk_type + data) & 0xFFFFFFFF
    return struct.pack(">I", len(data)) + chunk_type + data + struct.pack(">I", crc)


def _png_with_metadata_and_icc() -> bytes:
    ihdr = struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)
    idat = zlib.compress(b"\x00\xff\x00\x00")
    return (
        PNG_SIGNATURE
        + _png_chunk(b"IHDR", ihdr)
        + _png_chunk(b"iCCP", b"TestProfile\x00\x00" + zlib.compress(b"ICC"))
        + _png_chunk(b"tEXt", b"Author\x00SecretAuthor")
        + _png_chunk(b"zTXt", b"Comment\x00\x00" + zlib.compress(b"SecretComment"))
        + _png_chunk(b"iTXt", b"Description\x00\x00\x00\x00\x00SecretUTF8")
        + _png_chunk(b"tIME", b"\x07\xea\x01\x01\x00\x00\x00")
        + _png_chunk(b"eXIf", b"MM\x00*")
        + _png_chunk(b"IDAT", idat)
        + _png_chunk(b"IEND", b"")
    )


class TexcountAndChktexRegressionTests(unittest.TestCase):
    """Covers TeXcount hazard bypasses, nested mains, option grammar, and ChkTeX flags."""

    def test_texcount_blocks_bypass_vectors_and_non_tex_includes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            opts = ManuscriptCheckOptions(manuscript_max_words=100)
            runner = FakeCommandRunner(replies={"texcount": Reply(stdout="")})
            cases = [
                ("multiline_input", "main.tex", "\\input\n{/bin/sh payload.sh |}\n"),
                ("tc_insert", "main.tex", "%TC:insert \\input{/bin/sh x|}\n"),
                ("tc_subst", "main.tex", "%TC:subst \\x \\input{/bin/sh x|}\n"),
                ("form_feed", "main.tex", "%TC:\x0cnewtemplate\n"),
                ("import_pipe", "main.tex", "\\import{}{/bin/sh x|}\n"),
                ("subimport_escape", "main.tex", "\\subimport{../}{sec}\n"),
                ("non_tex_suffix", "part.txt", "%TC:newtemplate\n"),
            ]
            for label, fname, body in cases:
                proj = root / f"p-{label}"
                proj.mkdir()
                (proj / "main.tex").write_text(
                    "\\documentclass{article}\\begin{document}Hi\\end{document}\n",
                    encoding="utf-8",
                )
                if fname == "main.tex":
                    (proj / "main.tex").write_text(
                        f"\\documentclass{{article}}\\begin{{document}}\n{body}\\end{{document}}\n",
                        encoding="utf-8",
                    )
                else:
                    (proj / fname).write_text(body, encoding="utf-8")
                findings = asyncio.run(
                    check_manuscript_word_count(proj, "main.tex", root / f"w-{label}", runner, opts)
                )
                self.assertEqual(findings[0].status, "inconclusive", label)
                self.assertEqual(runner.calls, [], label)

            for bad_main in ("|sh.tex", ">out.tex", "@-x.tex", 'a"b.tex'):
                proj = root / f"pm-{abs(hash(bad_main))}"
                proj.mkdir()
                findings = asyncio.run(
                    check_manuscript_word_count(
                        proj, bad_main, root / f"wm-{abs(hash(bad_main))}", runner, opts
                    )
                )
                self.assertEqual(findings[0].status, "inconclusive", bad_main)
                self.assertEqual(runner.calls, [], bad_main)

    def test_texcount_nested_main_cwd_and_unknown_state_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            proj = root / "proj"
            (proj / "paper").mkdir(parents=True)
            (proj / "paper" / "main.tex").write_text(
                "\\documentclass{article}\\begin{document}\\input{sec}\\end{document}\n",
                encoding="utf-8",
            )
            (proj / "paper" / "sec.tex").write_text("Hello world.\n", encoding="utf-8")
            seen_calls: list[tuple[list[str], Path]] = []

            class _CwdRecordingRunner(FakeCommandRunner):
                async def run(
                    self,
                    argv: list[str],
                    cwd: Path,
                    workspace: Path,
                    readonly_inputs: tuple[Path, ...] = (),
                    memory_mb: int | None = None,
                    options: object = None,
                ) -> CommandResult:
                    seen_calls.append((list(argv), cwd))
                    return await super().run(
                        argv, cwd, workspace, readonly_inputs=readonly_inputs, memory_mb=memory_mb
                    )

            def _ok(call: ToolCall) -> Reply:
                tok = next(a for a in call.argv if a.startswith("-template=")).split("=", 1)[1]
                tok = tok.split("|", 1)[0]
                return Reply(stdout=f"{tok}|2|2|0|0|0|0|0|0|0\n")

            opts = ManuscriptCheckOptions(manuscript_max_words=100)
            findings = asyncio.run(
                check_manuscript_word_count(
                    proj,
                    "paper/main.tex",
                    root / "w1",
                    _CwdRecordingRunner({"texcount": _ok}),
                    opts,
                )
            )
            self.assertEqual(findings[0].status, "passed")
            self.assertEqual(seen_calls[0][1].name, "paper")
            self.assertEqual(seen_calls[0][0][-1], "./main.tex")

            def _bad_state(call: ToolCall) -> Reply:
                tok = next(a for a in call.argv if a.startswith("-template=")).split("=", 1)[1]
                tok = tok.split("|", 1)[0]
                return Reply(
                    stdout=f"Unknown state key bad replaced by IGNORE.\n{tok}|2|2|0|0|0|0|0|0|0\n"
                )

            bad = asyncio.run(
                check_manuscript_word_count(
                    proj,
                    "paper/main.tex",
                    root / "w2",
                    FakeCommandRunner({"texcount": _bad_state}),
                    opts,
                )
            )
            self.assertEqual(bad[0].status, "inconclusive")

        # Invalid states/names rejected by schema validation.
        for kwargs in (
            {"word_count_macro_rules": (("note", "[option,ignore]"),)},
            {"word_count_macro_rules": (("note*", "ignore"),)},
            {"word_count_env_rules": (("align*", "ignore"),)},
            {"word_count_env_rules": (("eq", "math"),)},
        ):
            with self.assertRaises(SettingsError):
                ManuscriptCheckOptions(**kwargs)  # type: ignore[arg-type]

    def test_chktex_preamble_tri_state_and_warning_upper_bound(self) -> None:
        copy = Path("/tmp/doc.tex")
        default_argv = chktex_command("TOK", copy, ManuscriptCheckOptions())
        self.assertNotIn("-H0", default_argv)
        self.assertNotIn("-H1", default_argv)
        self.assertIn(
            "-H1", chktex_command("TOK", copy, ManuscriptCheckOptions(chktex_check_preamble=True))
        )
        self.assertIn(
            "-H0", chktex_command("TOK", copy, ManuscriptCheckOptions(chktex_check_preamble=False))
        )
        with self.assertRaises(SettingsError):
            ManuscriptCheckOptions(chktex_disable_warnings=(50,))


class TexfmtAndLuaotfloadRegressionTests(unittest.TestCase):
    """Covers tex-fmt validation crashes, precedence, wrap-chars space, and .luaotfloadrc."""

    def test_texfmt_validator_handles_unhashable_and_oversized_values(self) -> None:
        bad_tabchar = judge_texfmt_config(b"tabchar = []\n")
        self.assertIsNotNone(bad_tabchar.refusal)
        huge_int = judge_texfmt_config(f"wraplen = {'9' * 4500}\n".encode())
        self.assertIsNotNone(huge_int.refusal)
        too_wide = judge_texfmt_config(b"wraplen = 999999999999\n")
        self.assertIsNotNone(too_wide.refusal)
        with self.assertRaises(SettingsError):
            FormattingOptions(wrap_length=5000)

    def test_texfmt_explicit_defaults_override_project_and_preserve_space_wrap(self) -> None:
        proj = judge_texfmt_config(
            b'wrap = false\nwraplen = 120\ntabsize = 4\ntabchar = "tab"\nformat-tables = true\n'
        ).config
        assert proj is not None
        # Omitted fledge.toml settings inherit project tex-fmt.toml.
        inherited = build_effective_texfmt_config(FormattingOptions(), proj)
        assert inherited is not None
        self.assertFalse(inherited.wrap)
        self.assertEqual(inherited.wraplen, 120)
        self.assertEqual(inherited.tabsize, 4)
        self.assertEqual(inherited.tabchar, "tab")
        self.assertTrue(inherited.format_tables)

        # Explicit fledge.toml defaults override conflicting project tex-fmt.toml.
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "fledge.toml"
            cfg.write_text(
                "wrap_length = 80\ntab_size = 2\n"
                "[formatting_options]\nwrap = true\nuse_tabs = false\n"
                'format_tables = false\nwrap_chars = ["。"]\n',
                encoding="utf-8",
            )
            loaded = load_settings(cfg, {})
        overridden = build_effective_texfmt_config(loaded.formatting_options, proj)
        assert overridden is not None
        self.assertTrue(overridden.wrap)
        self.assertEqual(overridden.wraplen, 80)
        self.assertEqual(overridden.tabsize, 2)
        self.assertEqual(overridden.tabchar, "space")
        self.assertFalse(overridden.format_tables)
        self.assertEqual(overridden.wrap_chars, (" ", "。"))
        self.assertIn('wrap-chars = [" ", "。"]', serialize_texfmt_toml(overridden))

    def test_dot_luaotfloadrc_is_detected(self) -> None:
        self.assertIn(".luaotfloadrc", LUAOTFLOAD_CONFIGURATION_NAMES)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "sub").mkdir()
            (root / "sub" / ".luaotfloadrc").write_text("[paths]\n", encoding="utf-8")
            self.assertEqual(
                find_luaotfload_configurations(root, "sub/main.tex"), ["sub/.luaotfloadrc"]
            )


class PdfJvmAndFigureRegressionTests(unittest.TestCase):
    """Covers veraPDF JVM/Bubblewrap/auth, Ghostscript ICC parity, and figure hardening."""

    def test_verapdf_classpath_containment_bubblewrap_and_heap_headroom(self) -> None:
        self.assertLessEqual(_jvm_heap_mb(160), 64)
        self.assertLess(_jvm_heap_mb(256), 256)
        with self.assertRaises(SettingsError):
            PdfCheckOptions(verapdf_memory_mb=128)
        roots = BubblewrapSandbox().system_roots()
        self.assertIn(Path("/usr/share/verapdf"), roots)
        self.assertIn(Path("/opt/verapdf"), roots)

        # Escaping JAR symlink inside bin/ is refused by resolve_verapdf_jvm.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            outside_jar = root / "evil.jar"
            outside_jar.write_bytes(b"PK")
            pkg = root / "pkg"
            (pkg / "bin").mkdir(parents=True)
            wrapper = pkg / "bin" / "verapdf"
            wrapper.write_text("#!/bin/sh\n", encoding="utf-8")
            (pkg / "bin" / "evil.jar").symlink_to(outside_jar)
            with patch("latexprep.runtime.jvm_launcher.tool_path", return_value=wrapper):
                self.assertIsNone(resolve_verapdf_jvm())

    def test_verapdf_exit_one_non_json_and_gs_icc_error_parity_and_colon_name(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pdf = root / "doc.pdf"
            pdf.write_bytes(b"%PDF-1.7\n%%EOF\n")
            icc = root / "press:coated.icc"
            icc.write_bytes(b"FAKEICC")

            class _NonJsonVp(DetailRunner):
                def respond(self, call: ToolCall) -> Reply:
                    if call.tool == "verapdf":
                        return Reply(
                            returncode=1, stdout="", stderr="Error: Could not find main class\n"
                        )
                    return super().respond(call)

            vp_findings = asyncio.run(
                measure_pdf_policies(
                    pdf,
                    root / "w-vp",
                    _NonJsonVp(),
                    options=PdfCheckOptions(verapdf_profile="2b"),
                    budget=ResourceBudget(2, 1024),
                )
            )
            self.assertEqual(vp_findings[0].status, "inconclusive")
            self.assertIn("Could not find main class", vp_findings[0].message)

            seen_gs_argv: list[list[str]] = []

            class _ErrGs(DetailRunner):
                def respond(self, call: ToolCall) -> Reply:
                    if call.tool == "gs":
                        seen_gs_argv.append(list(call.argv))
                        return Reply(
                            returncode=0,
                            stdout=" 0.00000 0.00000 0.00000 10.00000 CMYK OK\n",
                            stderr="Error: /syntaxerror in damaged stream\n",
                        )
                    return super().respond(call)

            gs_findings = asyncio.run(
                measure_pdf_policies(
                    pdf,
                    root / "w-gs",
                    _ErrGs(),
                    options=PdfCheckOptions(
                        max_ink_coverage_pct=300.0,
                        ink_coverage_icc_profile=str(icc),
                    ),
                    budget=ResourceBudget(2, 1024),
                )
            )
            self.assertEqual(gs_findings[0].status, "inconclusive")
            # Fixed literal basename eliminates colon in Ghostscript --permit-file-read.
            permit_arg = next(a for a in seen_gs_argv[0] if a.startswith("--permit-file-read="))
            self.assertTrue(permit_arg.endswith("output-profile.icc"))
            self.assertNotIn("press:coated.icc", permit_arg)

    def test_explicit_config_allows_verapdf_profile_file_while_autodiscovery_refuses(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            proj = root / "paper"
            proj.mkdir()
            (proj / "main.tex").write_text(
                "\\documentclass{article}\\begin{document}Hi\\end{document}\n", encoding="utf-8"
            )
            (proj / "custom.xml").write_text("<profile/>", encoding="utf-8")
            cfg = proj / "fledge.toml"
            cfg.write_text('[pdf_checks]\nverapdf_profile_file = "custom.xml"\n', encoding="utf-8")
            auto = CliRunner().invoke(cli, ["inspect", str(proj), "--select", "TEX001", "--json"])
            self.assertNotEqual(auto.exit_code, 0)
            explicit = CliRunner().invoke(
                cli, ["inspect", str(proj), "--config", str(cfg), "--select", "TEX001", "--json"]
            )
            self.assertEqual(explicit.exit_code, 0, explicit.output)

    def test_png_chunk_stripping_jpeg_fallback_qpdf_disable_and_svg_xml_prescan(self) -> None:
        # Pure-Python PNG chunk filter removes all textual/EXIF/time chunks while keeping iCCP.
        dirty_png = _png_with_metadata_and_icc()
        cleaned_png = _strip_png_metadata_chunks(dirty_png)
        self.assertIn(b"iCCP", cleaned_png)
        for chunk in (b"tEXt", b"zTXt", b"iTXt", b"tIME", b"eXIf", b"Secret"):
            self.assertNotIn(chunk, cleaned_png)

        # SVG XML pre-scan blocks entity-encoded URIs, CSS url(), xml:base, absref & sibling files.
        for bad_svg in (
            b"<svg><image href='&#x66;ile:///etc/passwd'/></svg>",
            b"<svg xml:base='file:///etc/'><rect/></svg>",
            (
                b"<svg xmlns:s='http://sodipodi.sourceforge.net/DTD/sodipodi-0.dtd'>"
                b"<image s:absref='/etc/passwd'/></svg>"
            ),
            b"<svg><style>.a { fill: url(http://evil.example/a); }</style></svg>",
            b"<svg><image href='sibling.png'/></svg>",
        ):
            self.assertTrue(_svg_has_unsafe_constructs(bad_svg), bad_svg)
        safe_svg = (
            b"<svg xmlns='http://www.w3.org/2000/svg'>"
            b"<defs><linearGradient id='g'/></defs>"
            b"<rect style='fill:url(#g)'/>"
            b"<image href='data:image/png;base64,AA=='/>"
            b"</svg>"
        )
        self.assertFalse(_svg_has_unsafe_constructs(safe_svg))

        # Verify JPEG-larger fallback still sanitizes PNG & qpdf disable keeps larger PDF.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            prepared = root / "prepared"
            prepared.mkdir()
            (prepared / "fig.pdf").write_bytes(b"%PDF-1.4\nsmall\n")
            (prepared / "photo.png").write_bytes(dirty_png)
            (prepared / "main.tex").write_text(
                "\\documentclass{article}\\begin{document}\\includegraphics{photo}\\end{document}\n",
                encoding="utf-8",
            )
            seen_magick: list[list[str]] = []

            class _OptRunner:
                limits = type(
                    "_L",
                    (),
                    {
                        "max_memory_mb": 512,
                        "max_file_bytes": 64 * 1024 * 1024,
                        "timeout_seconds": 30,
                    },
                )()

                def freeze_input(self, source: Path, storage: Path) -> Path:
                    storage.mkdir(parents=True, exist_ok=True)
                    dest = storage / f"f-{abs(hash(str(source)))}{source.suffix}"
                    dest.write_bytes(source.read_bytes())
                    return dest

                async def run(
                    self, argv: list[str], cwd: Path, workspace: Path, **_kw: object
                ) -> CommandResult:
                    if argv[0] == "qpdf":
                        Path(argv[-1]).write_bytes(b"%PDF-1.4\n" + (b"X" * 100))
                    elif argv[0] == "magick":
                        seen_magick.append(list(argv))
                        out = Path(argv[-1].split(":", 1)[1])
                        if out.suffix == ".jpg":
                            # Larger than original PNG so JPEG conversion is declined!
                            out.write_bytes(b"\xff\xd8" + (b"J" * (len(dirty_png) + 200)))
                        else:
                            out.write_bytes(dirty_png)
                    return CommandResult(0, "", "", resolved_command=list(argv))

                async def tool_version(self, argv: list[str], _ws: Path) -> ToolVersion:
                    return ToolVersion(("1.0",), argv[0], tuple(argv[1:]))

            opts = SourceTransformOptions(
                optimize_pdf_figures=True,
                pdf_figure_object_streams="disable",
                optimize_raster_figures=True,
                convert_opaque_png_to_jpeg=True,
                raster_strip_metadata=True,
            )
            outcome = asyncio.run(
                optimize_staged_figures(prepared, root / "work", "main.tex", opts, _OptRunner())  # type: ignore[arg-type]
            )
            self.assertEqual(len(seen_magick), 2)
            self.assertTrue(seen_magick[0][-1].startswith("jpeg:"))
            self.assertTrue(seen_magick[1][-1].startswith("png:"))
            self.assertIn("+set", seen_magick[1])
            # PNG remained PNG, had metadata chunks stripped, and kept iCCP.
            final_png = (prepared / "photo.png").read_bytes()
            self.assertIn(b"iCCP", final_png)
            self.assertNotIn(b"tEXt", final_png)
            # qpdf disable output was kept despite growing larger.
            self.assertGreater(len((prepared / "fig.pdf").read_bytes()), len(b"%PDF-1.4\nsmall\n"))
            self.assertTrue(all(f.status == "passed" for f in outcome.findings))

    def test_oversized_raster_does_not_abort_sibling_and_jpeg_collision_still_strips(self) -> None:
        dirty_png = _png_with_metadata_and_icc()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            prepared = root / "prepared"
            prepared.mkdir()
            (prepared / "huge.png").write_bytes(dirty_png)
            (prepared / "photo.png").write_bytes(dirty_png)
            (prepared / "photo.jpg").write_bytes(b"\xff\xd8\xff\xd9")
            (prepared / "main.tex").write_text(
                "\\documentclass{article}\\begin{document}Hi\\end{document}\n", encoding="utf-8"
            )

            class _StripRunner:
                limits = type(
                    "_L",
                    (),
                    {
                        "max_memory_mb": 512,
                        "max_file_bytes": 64 * 1024 * 1024,
                        "timeout_seconds": 30,
                    },
                )()

                def freeze_input(self, source: Path, storage: Path) -> Path:
                    storage.mkdir(parents=True, exist_ok=True)
                    dest = storage / f"f-{abs(hash(str(source)))}{source.suffix}"
                    dest.write_bytes(source.read_bytes())
                    return dest

                async def run(
                    self, argv: list[str], cwd: Path, workspace: Path, **_kw: object
                ) -> CommandResult:
                    out = Path(argv[-1].split(":", 1)[1])
                    out.write_bytes(dirty_png if out.suffix == ".png" else b"\xff\xd8\xff\xd9")
                    return CommandResult(0, "", "", resolved_command=list(argv))

                async def tool_version(self, argv: list[str], _ws: Path) -> ToolVersion:
                    return ToolVersion(("1.0",), argv[0], tuple(argv[1:]))

            real_read = Path.read_bytes

            def _fake_read_regular(path: Path, max_bytes: int, **_kw: object) -> bytes:
                if path.name == "huge.png":
                    raise OSError("oversized simulated")
                return real_read(path)

            opts = SourceTransformOptions(
                optimize_raster_figures=True,
                convert_opaque_png_to_jpeg=True,
                raster_strip_metadata=True,
            )
            with patch(
                "latexprep.transforms.figure_optimization.read_regular_file",
                side_effect=_fake_read_regular,
            ):
                outcome = asyncio.run(
                    optimize_staged_figures(
                        prepared,
                        root / "work",
                        "main.tex",
                        opts,
                        _StripRunner(),  # type: ignore[arg-type]
                    )
                )
            # huge.png counted as 1 failure without aborting; photo.png was still stripped in PNG!
            self.assertEqual(outcome.findings[0].status, "inconclusive")
            self.assertEqual(outcome.findings[0].details["failed"], 1)
            final_png = (prepared / "photo.png").read_bytes()
            self.assertIn(b"iCCP", final_png)
            self.assertNotIn(b"tEXt", final_png)

    def test_standalone_and_final_biber_forward_bibliography_options(self) -> None:
        import inspect

        from latexprep.workflow import document_tasks, standalone_checks

        self.assertIn(
            "options=settings.bibliography_checks",
            inspect.getsource(standalone_checks.check_bibliography),
        )
        self.assertIn(
            "options=settings.bibliography_checks",
            inspect.getsource(document_tasks._final_source_tasks),
        )

    def test_python_framework_trampoline_proselint_empty_exit_one_and_preset_with_project_toml(
        self,
    ) -> None:
        from latexprep.checks.style._prose_extra_adapters import run_proselint
        from latexprep.core.errors import PreparationError
        from latexprep.core.options.prose_check_options import ProseCheckOptions
        from latexprep.runtime.toolchain import _python_framework_executable

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            ver_dir = root / "Python.framework" / "Versions" / "3.15"
            interp = ver_dir / "bin" / "python3.15"
            fw_exe = ver_dir / "Resources" / "Python.app" / "Contents" / "MacOS" / "Python"
            interp.parent.mkdir(parents=True)
            fw_exe.parent.mkdir(parents=True)
            interp.write_bytes(b"stub")
            fw_exe.write_bytes(b"real")
            self.assertEqual(_python_framework_executable(interp), fw_exe)

            # proselint exiting 1 with empty stdout must fail, never silently pass.
            proj = root / "paper"
            proj.mkdir()
            (proj / "main.tex").write_text(
                "\\documentclass{article}\\begin{document}Hi\\end{document}\n", encoding="utf-8"
            )
            bad_runner = FakeCommandRunner(
                replies={"proselint": Reply(returncode=1, stdout="", stderr="posix_spawn denied\n")}
            )
            with self.assertRaises(PreparationError):
                asyncio.run(
                    run_proselint(proj, root / "w-pl", bad_runner, "Hello.", ProseCheckOptions())
                )

            # Harmless auto-discovered fledge.toml + explicit --preset camera-ready works.
            (proj / "fledge.toml").write_text('main = "main.tex"\n', encoding="utf-8")
            res = CliRunner().invoke(
                cli,
                ["inspect", str(proj), "--preset", "camera-ready", "--select", "TEX001", "--json"],
            )
            self.assertEqual(res.exit_code, 0, res.output)

    def test_audit_regressions_init_wrap_min_and_texcount(self) -> None:
        from latexprep.workflow.config_loader import load_settings, parse_settings_text

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            # 1. HIGH-1: `fledge init --preset camera-ready` works offline, refuses auto --online.
            proj = root / "cam"
            proj.mkdir()
            (proj / "main.tex").write_text(
                "\\documentclass{article}\\begin{document}Hello.\\end{document}\n", encoding="utf-8"
            )
            init_res = CliRunner().invoke(cli, ["init", str(proj), "--preset", "camera-ready"])
            self.assertEqual(init_res.exit_code, 0, init_res.output)
            offline_res = CliRunner().invoke(
                cli, ["inspect", str(proj), "--select", "TEX001", "--json"]
            )
            self.assertEqual(offline_res.exit_code, 0, offline_res.output)
            auto_online = CliRunner().invoke(
                cli, ["inspect", str(proj), "--online", "--select", "TEX001", "--json"]
            )
            self.assertEqual(auto_online.exit_code, 4, auto_online.output)
            explicit_online = CliRunner().invoke(
                cli,
                [
                    "inspect",
                    str(proj),
                    "--config",
                    str(proj / "fledge.toml"),
                    "--online",
                    "--select",
                    "TEX001",
                    "--json",
                ],
            )
            self.assertEqual(explicit_online.exit_code, 0, explicit_online.output)

            # 2. HIGH-2: top-level wrap_length = 120 + [formatting_options] wrap_min = 90 loads.
            loaded = parse_settings_text(
                "wrap_length = 120\n[formatting_options]\nwrap_min = 90\n",
                root / "wrap.toml",
            )
            self.assertEqual(loaded.formatting_options.wrap_length, 120)
            self.assertEqual(loaded.formatting_options.wrap_min, 90)
            self.assertIn("wrap_length", loaded.formatting_options.explicit_line_fields)
            self.assertEqual(
                load_settings(None, {"wrap_length": 120}).formatting_options.wrap_length, 120
            )
            with self.assertRaises(SettingsError):
                parse_settings_text(
                    "wrap_length = 60\n[formatting_options]\nwrap_min = 70\n",
                    root / "bad-wrap.toml",
                )

            # 3. HIGH-3: MAN023 skips .cls/.sty template internals and large binary figures.
            wc_proj = root / "wc"
            wc_proj.mkdir()
            (wc_proj / "main.tex").write_text(
                "\\documentclass{venue}\n\\begin{document}One two three.\\end{document}\n",
                encoding="utf-8",
            )
            (wc_proj / "venue.cls").write_text(
                "\\InputIfFileExists{\\jobname.aux}{}{}\n\\input\\@file\n", encoding="utf-8"
            )
            # 9 MiB binary PDF exceeds ByteBudget per-file cap if read.
            (wc_proj / "bigfig.pdf").write_bytes(b"%PDF-1.7\n" + b"\x00" * (9 * 1024 * 1024))

            class _CountRunner(FakeCommandRunner):
                def respond(self, call: ToolCall) -> Reply:
                    token = next(
                        a.split("=", 1)[1].split("|")[0] for a in call.argv if "-template=" in a
                    )
                    return Reply(returncode=0, stdout=f"{token}|3|3|0|0|0|0|0|0|0\n", stderr="")

            wc_findings = asyncio.run(
                check_manuscript_word_count(
                    wc_proj,
                    "main.tex",
                    root / "w-wc",
                    _CountRunner(),
                    ManuscriptCheckOptions(manuscript_max_words=10),
                )
            )
            self.assertEqual(wc_findings[0].status, "passed")

    def test_audit_regressions_autodiscovery_and_runtime(self) -> None:
        from latexprep.core.report import Outcome
        from latexprep.runtime import jvm_launcher
        from latexprep.runtime import sandbox as sandbox_mod
        from latexprep.runtime.toolchain import _app_bundle_root
        from latexprep.transforms.figure_optimization import _rewrite_tex_figure_ref

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            # 4. HIGH-4: auto-discovered config + CLI override works; prose path escapes fail.
            ov_proj = root / "override"
            ov_proj.mkdir()
            (ov_proj / "main.tex").write_text(
                "\\documentclass{article}\\begin{document}Hi\\end{document}\n", encoding="utf-8"
            )
            (ov_proj / "fledge.toml").write_text(
                '[source_transforms]\nfilename_overrides = [["a.png", "b.png"]]\n',
                encoding="utf-8",
            )

            async def _noop_run_job(_req, _progress=None, report=None):
                assert report is not None
                report.outcome = Outcome.PASSED
                return report

            with patch("latexprep.cli.app.run_job", new=_noop_run_job):
                ov_res = CliRunner().invoke(
                    cli,
                    [
                        "prepare",
                        str(ov_proj),
                        "--dry-run",
                        "--layout",
                        "flat",
                        "--select",
                        "TEX001",
                        "--json",
                    ],
                )
            self.assertEqual(ov_res.exit_code, 0, ov_res.output)
            for bad_prose_cfg in (
                '[prose_checks]\nvale_styles_path = "../outside"\n',
                '[prose_checks]\nhunspell_dictionary_paths = ["../outside"]\n',
            ):
                (ov_proj / "fledge.toml").write_text(bad_prose_cfg, encoding="utf-8")
                bad_res = CliRunner().invoke(
                    cli, ["inspect", str(ov_proj), "--select", "TEX001", "--json"]
                )
                self.assertEqual(bad_res.exit_code, 4, bad_res.output)

            # 5. MEDIUM-5: _system_java_executable follows symlinked Homebrew opt/openjdk dirs.
            cellar_java = root / "Cellar" / "openjdk" / "25" / "bin" / "java"
            cellar_java.parent.mkdir(parents=True)
            cellar_java.write_bytes(b"#!/bin/sh\n")
            opt_dir = root / "opt"
            opt_dir.mkdir()
            (opt_dir / "openjdk").symlink_to(cellar_java.parent.parent)
            with (
                patch("latexprep.runtime.jvm_launcher.shutil.which", return_value=None),
                patch.object(jvm_launcher, "_SYSTEM_JAVA_SEARCH_ROOTS", (opt_dir,)),
            ):
                self.assertEqual(jvm_launcher._system_java_executable(), cellar_java.resolve())

            # 6. MEDIUM-7: BubblewrapSandbox allows symlinked _LINUX_SYSTEM_RESOURCES target.
            real_vp = root / "verapdf-1.30"
            real_vp.mkdir()
            link_vp = root / "verapdf"
            link_vp.symlink_to(real_vp)
            bwrap_bin = root / "usr_bin" / "bwrap"
            bwrap_bin.parent.mkdir()
            bwrap_bin.write_bytes(b"")
            with (
                patch.object(sandbox_mod, "_LINUX_SYSTEM_RESOURCES", (str(link_vp),)),
                patch.object(sandbox_mod.shutil, "which", return_value=str(bwrap_bin)),
                patch.object(
                    sandbox_mod,
                    "_linux_tool_path",
                    side_effect=lambda p: p == bwrap_bin.resolve(),
                ),
            ):
                wrapped = BubblewrapSandbox().wrap(
                    ["/usr/bin/true"],
                    root / "ws",
                    context=sandbox_mod.ToolContext(
                        executable=bwrap_bin,
                        executables=frozenset(),
                        resource_roots=frozenset({link_vp}),
                        search_paths=(),
                    ),
                    readonly_inputs=(),
                )
                self.assertEqual(wrapped[0], str(bwrap_bin))

            # 7. LOW-8: _app_bundle_root requires binary name after Contents/MacOS.
            self.assertIsNone(_app_bundle_root(Path("/Applications/Inkscape.app/Contents/MacOS")))
            self.assertEqual(
                _app_bundle_root(Path("/Applications/Inkscape.app/Contents/MacOS/inkscape")),
                Path("/Applications/Inkscape.app"),
            )

            # 8. LOW-9: _rewrite_tex_figure_ref matches uppercase .SVG -> .PDF.
            svg_tex = root / "svg.tex"
            svg_tex.write_text("\\includesvg{plot.SVG}\n", encoding="utf-8")
            _rewrite_tex_figure_ref({"svg.tex": svg_tex}, "plot.SVG", "plot.PDF")
            self.assertIn("\\includegraphics{plot.PDF}", svg_tex.read_text(encoding="utf-8"))
