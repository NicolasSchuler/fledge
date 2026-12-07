r"""Unit tests for Milestone B external-tool hardening and declarative configurations.

Covers:
- Biber ``--noconf``, synthesized DOCTYPE-free datamodel XML, ignored project ``biber.conf``
- TeXcount ``%TC:template`` / ``%TC:fileinclude`` / pipe-``\input`` / glob refusal,
  nonce ``-template=`` breakdown, ``-merge``, ``-sum=``, ``-incbib``, ``-opt=``
- ``tex-fmt.toml`` strict allowlist validator, refusal of mode keys / bad ``wrap-chars``,
  and clean re-serialization
- ``latexmk`` / ``lualatex`` ``--nosocket``, ``max_build_passes``, ``bibtex_min_crossrefs``,
  and project ``luaotfload.conf`` warning + workspace stripping
- ChkTeX declarative CLI overrides (``-n``, ``-w``, ``-H1``, ``-L``, ``-S QuoteStyle``)
- veraPDF JVM launcher, ``wt1r``, frozen custom XML profile with DTD/ENTITY block,
  exit-code 3/8 diagnostics, and memory budget cross-field check
- Ghostscript hardened ``ink_cov`` flags and frozen custom ICC profile
- ``qpdf`` / ``magick`` / ``inkscape`` frozen inputs, strict ImageMagick ``policy.xml`` +
  coder pinning, Inkscape SVG XML/external-URI guard + ``INKSCAPE_PROFILE_DIR``,
  macOS Homebrew Cask ``.app`` bundle resolution, auto-discovered config path safety,
  and ``fledge doctor`` selected optional tools
"""

from __future__ import annotations

import asyncio
import json
import shutil
import struct
import subprocess
import tempfile
import unittest
import xml.etree.ElementTree as ET
import zlib
from pathlib import Path
from unittest.mock import patch

from click.testing import CliRunner

from latexprep.build._texfmt_configuration import (
    build_effective_texfmt_config,
    judge_texfmt_config,
    read_project_texfmt_config,
    serialize_texfmt_toml,
)
from latexprep.build.build_workspace import BuildLayout
from latexprep.build.engine_selection import (
    find_luaotfload_configurations,
    luaotfload_configuration_finding,
)
from latexprep.build.formatting import format_project
from latexprep.build.latexmk_build import _strip_luaotfload_configs
from latexprep.build.latexmk_command import BiberPlan, controlled_rules
from latexprep.checks.bibliography.biber_datamodel import (
    build_biber_datamodel_xml,
    check_biber_datamodel,
)
from latexprep.checks.chktex.lint import lint_with_chktex
from latexprep.checks.manuscript.word_count import (
    check_manuscript_word_count,
    parse_texcount_template,
)
from latexprep.checks.pdf._print_and_conformance import gs_ink_cov_argv, verapdf_argv
from latexprep.checks.pdf.measurements import measure_pdf_policies
from latexprep.cli.app import cli
from latexprep.core.errors import PreparationError, SettingsError
from latexprep.core.options.bibliography_options import BibliographyOptions
from latexprep.core.options.build_check_options import BuildCheckOptions
from latexprep.core.options.formatting_options import FormattingOptions
from latexprep.core.options.manuscript_check_options import ManuscriptCheckOptions
from latexprep.core.options.pdf_check_options import PdfCheckOptions
from latexprep.core.options.source_transform_options import SourceTransformOptions
from latexprep.core.resource_budget import ResourceBudget
from latexprep.core.rules.pdf_rule_names import PdfRule
from latexprep.core.settings import Settings
from latexprep.runtime.command_runner import CommandResult, RunOptions, RuntimeLimits
from latexprep.runtime.jvm_launcher import JvmClasspathToolSpec, build_verapdf_jvm_argv
from latexprep.runtime.sandbox import _LINUX_SYSTEM_RESOURCES, _ProfileKey, _seatbelt_profile
from latexprep.runtime.tool_launch import ALLOWED_EXTRA_ENV
from latexprep.runtime.toolchain import (
    ToolContext,
    _app_bundle_root,
    _cask_app_executable,
    distribution_roots,
    is_app_bundle_executable,
)
from latexprep.transforms.figure_optimization import optimize_staged_figures
from latexprep.workflow.doctor import selected_tools
from tests.fakes import FakeCommandRunner, Reply, ToolCall
from tests.pdf_fakes import DetailRunner


def _minimal_png(*, color_type: int = 2) -> bytes:
    ihdr = struct.pack(">IIBBBBB", 8, 8, 8, color_type, 0, 0, 0)
    bpp = 4 if color_type == 6 else 3
    raw = b"".join(b"\x00" + (b"\x11" * (8 * bpp)) for _ in range(8))
    idat = zlib.compress(raw, level=0)

    def chunk(kind: bytes, payload: bytes) -> bytes:
        return (
            struct.pack(">I", len(payload))
            + kind
            + payload
            + struct.pack(">I", zlib.crc32(kind + payload) & 0xFFFFFFFF)
        )

    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", idat) + chunk(b"IEND", b"")


class BiberAndTexcountHardeningTests(unittest.TestCase):
    """Tests for hardened Biber datamodel validation and TeXcount word counting."""

    def test_biber_passes_noconf_synthesizes_datamodel_and_notes_project_biber_conf(self) -> None:
        xml_text = build_biber_datamodel_xml(("software",), ("customcode",))
        self.assertNotIn("<!DOCTYPE", xml_text)
        parsed = ET.fromstring(xml_text)
        self.assertEqual(parsed.tag, "config")
        self.assertIn("<entrytype>software</entrytype>", xml_text)
        self.assertIn('datatype="literal">customcode</field>', xml_text)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            proj = root / "proj"
            proj.mkdir()
            (proj / "main.tex").write_text(
                "\\documentclass{article}\\begin{document}\\cite{a}"
                "\\bibliography{refs}\\end{document}\n",
                encoding="utf-8",
            )
            (proj / "refs.bib").write_text(
                "@software{a, author={Ada}, title={Tool}, year={2026}, customcode={ok}}\n",
                encoding="utf-8",
            )
            (proj / "biber.conf").write_text(
                "<config><collate_options/></config>\n", encoding="utf-8"
            )
            seen_argv: list[list[str]] = []

            def _reply(call: ToolCall) -> Reply:
                seen_argv.append(list(call.argv))
                return Reply(stdout="INFO - Datamodel validation complete\n")

            runner = FakeCommandRunner(replies={"biber": _reply})
            opts = BibliographyOptions(
                validate_biber_datamodel=True,
                biber_no_std_macros=True,
                biber_no_xname=True,
                biber_extra_entry_types=("software",),
                biber_extra_fields=("customcode",),
            )
            findings = asyncio.run(
                check_biber_datamodel(proj, "main.tex", root / "work", runner, options=opts)
            )
            self.assertEqual(findings[0].status, "passed")
            self.assertTrue(
                any(item.details.get("ignored_project_config") == "biber.conf" for item in findings)
            )
            argv = seen_argv[0]
            self.assertIn("--noconf", argv)
            self.assertIn("--nostdmacros", argv)
            self.assertIn("--noxname", argv)
            cfg_arg = next(tok for tok in argv if tok.startswith("--configfile="))
            cfg_path = Path(cfg_arg.split("=", 1)[1])
            self.assertTrue(cfg_path.is_file())
            self.assertIn("<entrytype>software</entrytype>", cfg_path.read_text(encoding="utf-8"))

    def test_texcount_blocks_template_spoofing_pipe_includes_and_glob_main(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            opts = ManuscriptCheckOptions(manuscript_max_words=100)
            runner = FakeCommandRunner(replies={"texcount": Reply(stdout="")})

            hazards = [
                ("template", "%TC:newtemplate\n%TC:template 5\nHello.\n"),
                ("fileinclude", "%TC:fileinclude \\myinc file\nHello.\n"),
                ("pipe_input", "\\input{/bin/sh -c id|}\n"),
                ("abs_input", "\\input{/etc/passwd}\n"),
                ("traversal_input", "\\include{../secret}\n"),
            ]
            for label, body in hazards:
                proj = root / f"proj-{label}"
                proj.mkdir()
                (proj / "main.tex").write_text(
                    f"\\documentclass{{article}}\\begin{{document}}\n{body}\\end{{document}}\n",
                    encoding="utf-8",
                )
                findings = asyncio.run(
                    check_manuscript_word_count(proj, "main.tex", root / f"w-{label}", runner, opts)
                )
                self.assertEqual(findings[0].status, "inconclusive", label)
                self.assertEqual(runner.calls, [], label)

            # Glob metacharacters in main filename are rejected before invoking texcount.
            glob_proj = root / "proj-glob"
            glob_proj.mkdir()
            (glob_proj / "a[1].tex").write_text(
                "\\documentclass{article}\\begin{document}Hi\\end{document}\n", encoding="utf-8"
            )
            glob_findings = asyncio.run(
                check_manuscript_word_count(glob_proj, "a[1].tex", root / "w-glob", runner, opts)
            )
            self.assertEqual(glob_findings[0].status, "inconclusive")
            self.assertEqual(runner.calls, [])

    def test_texcount_options_nonce_template_and_breakdown(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            proj = root / "proj"
            proj.mkdir()
            (proj / "main.tex").write_text(
                "\\documentclass{article}\\begin{document}Hello.\\end{document}\n", encoding="utf-8"
            )
            seen: list[list[str]] = []

            def _reply(call: ToolCall) -> Reply:
                seen.append(list(call.argv))
                tmpl = next(arg for arg in call.argv if arg.startswith("-template="))
                token = tmpl.split("=", 1)[1].split("|", 1)[0]
                return Reply(stdout=f"{token}|42|30|7|5|2|1|3|1|0\n")

            runner = FakeCommandRunner(replies={"texcount": _reply})
            opts = ManuscriptCheckOptions(
                manuscript_min_words=10,
                manuscript_max_words=100,
                word_count_include_mode="merge",
                word_count_weights=(1, 1, 1, 0, 0, 0, 0),
                word_count_include_bibliography=True,
                word_count_macro_rules=(("todo", "ignore"), ("\\note", "[option:ignore, text]")),
                word_count_env_rules=(("algorithm", "ignore"),),
            )
            findings = asyncio.run(
                check_manuscript_word_count(proj, "main.tex", root / "work", runner, opts)
            )
            self.assertEqual(findings[0].status, "passed")
            self.assertEqual(findings[0].details["words"], 42)
            self.assertEqual(findings[0].details["include_mode"], "merge")
            breakdown = findings[0].details["breakdown"]
            assert isinstance(breakdown, dict)
            self.assertEqual(breakdown["text_words"], 30)
            argv = seen[0]
            self.assertIn("-merge", argv)
            self.assertIn("-sum=1,1,1,0,0,0,0", argv)
            self.assertIn("-incbib", argv)
            self.assertIn("-utf8", argv)
            self.assertIn("-nc", argv)
            opt_arg = next(tok for tok in argv if tok.startswith("-opt="))
            opt_text = Path(opt_arg.split("=", 1)[1]).read_text(encoding="utf-8")
            self.assertIn("%macro \\todo [ignore]", opt_text)
            self.assertIn("%macro \\note [option:ignore,text]", opt_text)
            self.assertIn("%envir algorithm [] ignore", opt_text)

        # Missing nonce or nonzero errors in template parser raises PreparationError.
        with self.assertRaises(PreparationError):
            parse_texcount_template("WRONG|10|10|0|0|0|0|0|0|0\n", "RIGHT")
        with self.assertRaises(PreparationError):
            parse_texcount_template("TOK|10|10|0|0|0|0|0|0|2\n", "TOK")

        # Invalid option values raise SettingsError.
        with self.assertRaises(SettingsError):
            ManuscriptCheckOptions(word_count_weights=(1, 1, 1))
        with self.assertRaises(SettingsError):
            ManuscriptCheckOptions(word_count_weights=(0, 0, 0, 0, 0, 0, 0))
        with self.assertRaises(SettingsError):
            ManuscriptCheckOptions(word_count_macro_rules=(("todo", "badstate"),))
        with self.assertRaises(SettingsError):
            ManuscriptCheckOptions(word_count_env_rules=(("mybox", "shell"),))


class TexfmtConfigAndBuildHardeningTests(unittest.TestCase):
    """Tests for tex-fmt.toml validator, latexmk/lualatex hardening and ChkTeX overrides."""

    def test_texfmt_validator_allows_style_keys_and_refuses_unsafe_ones(self) -> None:
        good = judge_texfmt_config(
            b'wrap = true\nwraplen = 100\nwrapmin = 75\ntabsize = 4\ntabchar = "space"\n'
            b'format-tables = true\nlists = ["compactitem"]\nverbatims = ["mycode"]\n'
            b'no-indent-envs = ["abstract"]\nwrap-chars = ["\xe3\x80\x82"]\n'
        )
        self.assertIsNone(good.refusal)
        assert good.config is not None
        effective = build_effective_texfmt_config(
            FormattingOptions(lists=("inparaenum",)), good.config
        )
        assert effective is not None
        rendered = serialize_texfmt_toml(effective)
        self.assertIn("wraplen = 100", rendered)
        self.assertIn('lists = ["compactitem", "inparaenum"]', rendered)
        self.assertIn("check = false", rendered)
        self.assertIn("print = true", rendered)
        self.assertIn("stdin = false", rendered)
        self.assertIn('verbosity = "warn"', rendered)

        for bad in (
            b"stdin = true\n",
            b"check = true\n",
            b"print = false\n",
            b'verbosity = "trace"\n',
            b"unknown_key = 1\n",
            b"wraplen = 10\n",
            b"wraplen = 80\nwrapmin = 90\n",
            b"tabsize = 32\n",
            b'tabchar = "weird"\n',
            b'wrap-chars = ["ab"]\n',
            b'wrap-chars = [""]\n',
        ):
            self.assertIsNotNone(judge_texfmt_config(bad).refusal, bad)

        with self.assertRaises(SettingsError):
            FormattingOptions(wrap_chars=("ab",))
        with self.assertRaises(SettingsError):
            FormattingOptions(wrap_length=80, wrap_min=90)

    def test_format_project_uses_config_file_and_refuses_unsafe_project_texfmt_toml(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            proj = root / "proj"
            proj.mkdir()
            (proj / "main.tex").write_text("\\documentclass{article}\n", encoding="utf-8")
            (proj / "tex-fmt.toml").write_text("stdin = true\n", encoding="utf-8")
            runner = FakeCommandRunner(
                replies={"tex-fmt": Reply(stdout="\\documentclass{article}\n")}
            )
            with patch("latexprep.build.formatting.shutil.which", return_value="/fake/tex-fmt"):
                refused = asyncio.run(
                    format_project(proj, root / "w1", runner, FormattingOptions())
                )
            self.assertEqual(refused.findings[0].status, "inconclusive")
            self.assertEqual(refused.findings[0].path, "tex-fmt.toml")
            self.assertEqual(runner.calls, [])

            # Symlink tex-fmt.toml is refused before reading.
            outside = root / "outside.toml"
            outside.write_text("wraplen = 80\n", encoding="utf-8")
            (proj / "tex-fmt.toml").unlink()
            (proj / "tex-fmt.toml").symlink_to(outside)
            self.assertIsNotNone(read_project_texfmt_config(proj).refusal)

            # Valid project tex-fmt.toml synthesizes workspace config passed via --config.
            (proj / "tex-fmt.toml").unlink()
            (proj / "tex-fmt.toml").write_text("format-tables = true\n", encoding="utf-8")
            seen_cmds: list[list[str]] = []

            def _fmt_reply(call: ToolCall) -> Reply:
                seen_cmds.append(list(call.argv))
                if "--version" in call.argv:
                    return Reply(stdout="tex-fmt 0.5.7\n")
                return Reply(stdout="\\documentclass{article}\n")

            ok_runner = FakeCommandRunner(replies={"/fake/tex-fmt": _fmt_reply})
            with patch("latexprep.build.formatting.shutil.which", return_value="/fake/tex-fmt"):
                ok = asyncio.run(format_project(proj, root / "w2", ok_runner, FormattingOptions()))
            self.assertTrue(any(f.status == "passed" for f in ok.findings))
            fmt_cmds = [cmd for cmd in seen_cmds if "--version" not in cmd]
            self.assertIn("--config", fmt_cmds[0])
            self.assertIn("./tex-fmt.toml", fmt_cmds[0])

    def test_latexmk_nosocket_passes_crossrefs_and_luaotfload_isolation(self) -> None:
        rules = controlled_rules(
            "auto",
            BiberPlan(deferred=False, note=None),
            "biber",
            max_passes=8,
            bibtex_min_crossrefs=1000,
        )
        self.assertIn("$max_repeat=8;", rules)
        self.assertIn("$lualatex='lualatex --nosocket %O %S';", rules)
        self.assertIn("$bibtex='bibtex -min-crossrefs=1000 %O %B';", rules)
        perl = shutil.which("perl")
        if perl is not None:
            checked = subprocess.run(
                [perl, "-c", "-e", f"sub add_cus_dep {{}} {rules}"],
                capture_output=True,
                text=True,
                check=False,
                timeout=30,
            )
            self.assertEqual(checked.returncode, 0, checked.stderr)

        with self.assertRaises(SettingsError):
            BuildCheckOptions(max_build_passes=99)
        with self.assertRaises(SettingsError):
            BuildCheckOptions(bibtex_min_crossrefs=0)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / "src"
            src.mkdir()
            (src / "luaotfload.conf").write_text("[paths]\ncache-dir = /tmp\n", encoding="utf-8")
            (src / "main.tex").write_text("\\documentclass{article}\n", encoding="utf-8")
            found = find_luaotfload_configurations(src, "main.tex")
            self.assertEqual(found, ["luaotfload.conf"])
            finding = luaotfload_configuration_finding("luaotfload.conf")
            self.assertEqual(finding.code, "BLD107")
            self.assertEqual(finding.severity, "warning")

            layout = BuildLayout(src, root / "work", src, root / "out", src)
            _strip_luaotfload_configs(layout)
            self.assertFalse((src / "luaotfload.conf").exists())

    def test_chktex_declarative_cli_overrides_and_validation(self) -> None:
        with self.assertRaises(SettingsError):
            ManuscriptCheckOptions(chktex_disable_warnings=(1,), chktex_enable_warnings=(1,))
        with self.assertRaises(SettingsError):
            ManuscriptCheckOptions(chktex_disable_warnings=(1, 1))

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            proj = root / "proj"
            proj.mkdir()
            (proj / "main.tex").write_text(
                "\\documentclass{article}\\begin{document}Hello.\\end{document}\n", encoding="utf-8"
            )
            seen: list[list[str]] = []

            def _chk_reply(call: ToolCall) -> Reply:
                seen.append(list(call.argv))
                if "--version" in call.argv:
                    return Reply(stdout="ChkTeX v1.7.9\n")
                return Reply(stdout="")

            runner = FakeCommandRunner(replies={"chktex": _chk_reply})
            opts = ManuscriptCheckOptions(
                chktex_disable_warnings=(1, 24),
                chktex_enable_warnings=(22,),
                chktex_check_preamble=True,
                chktex_ignore_inline_suppressions=True,
                chktex_quote_style="logical",
            )
            findings = asyncio.run(
                lint_with_chktex(proj, "main.tex", root / "chk-work", runner, options=opts)
            )
            self.assertEqual(findings[0].status, "passed")
            run_cmd = next(cmd for cmd in seen if "--version" not in cmd)
            self.assertIn("-n1", run_cmd)
            self.assertIn("-n24", run_cmd)
            self.assertIn("-w22", run_cmd)
            self.assertIn("-H1", run_cmd)
            self.assertIn("-L", run_cmd)
            self.assertIn("-S", run_cmd)
            self.assertIn("QuoteStyle = Logical", run_cmd)
            # -f output format remains after all declarative flags.
            self.assertLess(run_cmd.index("QuoteStyle = Logical"), run_cmd.index("-f"))


class PdfAndFigureHardeningTests(unittest.TestCase):
    """Tests for veraPDF JVM, Ghostscript hardening, figure_optimization and sandbox paths."""

    def test_verapdf_jvm_argv_wt1r_custom_profile_and_exit_codes(self) -> None:
        self.assertEqual(PdfCheckOptions(verapdf_profile="wt1r").verapdf_profile, "wt1r")
        with self.assertRaises(SettingsError):
            PdfCheckOptions(verapdf_profile="ua2", verapdf_profile_file="custom.xml")
        with self.assertRaises(SettingsError):
            PdfCheckOptions(verapdf_profile_file="custom.txt")
        with self.assertRaises(SettingsError):
            Settings(
                build_memory_mb=256,
                memory_mb=512,
                pdf_checks=PdfCheckOptions(verapdf_profile="ua2", verapdf_memory_mb=512),
            )

        spec = JvmClasspathToolSpec(
            tool="verapdf",
            java_executable=Path("/opt/homebrew/opt/openjdk/bin/java"),
            base_dir=Path("/opt/homebrew/Cellar/verapdf/1.30.4/libexec"),
            classpath_entries=(
                Path("/opt/homebrew/Cellar/verapdf/1.30.4/libexec/etc"),
                Path("/opt/homebrew/Cellar/verapdf/1.30.4/libexec/bin/cli-1.30.0.jar"),
            ),
            main_class="org.verapdf.apps.GreenfieldCliWrapper",
        )
        jvm_argv = build_verapdf_jvm_argv(
            spec,
            ["--flavour", "ua2", "--format", "json", "/tmp/doc.pdf"],
            tmp_dir=Path("/tmp/jvm-tmp"),
            home_dir=Path("/tmp/jvm-home"),
            memory_mb=512,
        )
        self.assertEqual(jvm_argv[0], "/opt/homebrew/opt/openjdk/bin/java")
        self.assertIn("-Xmx307m", jvm_argv)
        self.assertIn("-XX:+UseSerialGC", jvm_argv)
        self.assertIn("-Djava.io.tmpdir=/tmp/jvm-tmp", jvm_argv)
        self.assertIn("-Duser.home=/tmp/jvm-home", jvm_argv)
        self.assertIn("org.verapdf.apps.GreenfieldCliWrapper", jvm_argv)

        vp_argv = verapdf_argv("wt1r", max_failures_displayed=5)
        self.assertIn("--maxfailuresdisplayed", vp_argv)
        self.assertIn("5", vp_argv)
        self.assertIn("--loglevel", vp_argv)

        # Exit code 3 (OOM) and 8 (encrypted) produce specific actionable messages.
        class _VpRunner(DetailRunner):
            def __init__(self, reply: Reply) -> None:
                super().__init__()
                self._reply = reply

            def respond(self, call: ToolCall) -> Reply:
                if call.tool == "verapdf":
                    return self._reply
                return super().respond(call)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pdf = root / "doc.pdf"
            pdf.write_bytes(b"%PDF-1.7\n%%EOF\n")
            budget = ResourceBudget(2, 1024)

            oom_findings = asyncio.run(
                measure_pdf_policies(
                    pdf,
                    root / "w-oom",
                    _VpRunner(Reply(returncode=3)),
                    options=PdfCheckOptions(verapdf_profile="ua2"),
                    budget=budget,
                )
            )
            self.assertIn("out of memory", oom_findings[0].message.lower())

            enc_findings = asyncio.run(
                measure_pdf_policies(
                    pdf,
                    root / "w-enc",
                    _VpRunner(Reply(returncode=8)),
                    options=PdfCheckOptions(verapdf_profile="ua2"),
                    budget=budget,
                )
            )
            self.assertIn("encrypted", enc_findings[0].message.lower())

            # DTD / ENTITY custom XML profile is blocked before invoking veraPDF.
            evil_xml = root / "evil.xml"
            evil_xml.write_text("<!DOCTYPE foo [<!ENTITY x '1'>]><profile/>", encoding="utf-8")
            runner = _VpRunner(Reply(stdout="{}"))
            bad_xml_findings = asyncio.run(
                measure_pdf_policies(
                    pdf,
                    root / "w-dtd",
                    runner,
                    options=PdfCheckOptions(verapdf_profile_file=str(evil_xml)),
                    budget=budget,
                )
            )
            self.assertEqual(bad_xml_findings[0].status, "inconclusive")
            self.assertIn("DOCTYPE", bad_xml_findings[0].message)

    def test_ghostscript_hardened_flags_and_frozen_icc_profile(self) -> None:
        argv = gs_ink_cov_argv(dpi=150, box="trim", icc_profile="/frozen/cmyk.icc")
        self.assertIn("-P-", argv)
        self.assertIn("-dSAFER", argv)
        self.assertIn("-dNOPROMPT", argv)
        self.assertIn("-dNumRenderingThreads=1", argv)
        self.assertIn("-r150", argv)
        self.assertIn("-dUseTrimBox", argv)
        self.assertIn("--permit-file-read=/frozen/cmyk.icc", argv)
        self.assertIn("-sOutputICCProfile=/frozen/cmyk.icc", argv)
        self.assertEqual(argv[-2], "-f")

        with self.assertRaises(SettingsError):
            PdfCheckOptions(ink_coverage_icc_profile="not-an-icc.png")

        seen_gs: list[tuple[list[str], tuple[Path, ...]]] = []

        class _GsRunner(DetailRunner):
            def respond(self, call: ToolCall) -> Reply:
                if call.tool == "gs":
                    seen_gs.append((list(call.argv), call.readonly_inputs))
                    return Reply(stdout=" 0.00000 0.00000 0.00000 10.00000 CMYK OK\n")
                return super().respond(call)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pdf = root / "doc.pdf"
            pdf.write_bytes(b"%PDF-1.7\n%%EOF\n")
            icc = root / "press.icc"
            icc.write_bytes(b"FAKEICC")
            findings = asyncio.run(
                measure_pdf_policies(
                    pdf,
                    root / "w-gs",
                    _GsRunner(),
                    options=PdfCheckOptions(
                        max_ink_coverage_pct=300.0,
                        ink_coverage_dpi=150,
                        ink_coverage_box="crop",
                        ink_coverage_icc_profile=str(icc),
                    ),
                    budget=ResourceBudget(2, 1024),
                )
            )
            self.assertEqual(findings[0].rule, PdfRule.INK_COVERAGE)
            self.assertEqual(findings[0].status, "passed")
            cmd, ro = seen_gs[0]
            self.assertEqual(len(ro), 2)
            self.assertTrue(any(tok.startswith("-sOutputICCProfile=") for tok in cmd))

    def test_autodiscovered_project_config_refuses_external_pdf_profile_paths(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            proj = root / "paper"
            proj.mkdir()
            (proj / "main.tex").write_text(
                "\\documentclass{article}\\begin{document}Hi\\end{document}\n", encoding="utf-8"
            )
            (proj / "fledge.toml").write_text(
                '[pdf_checks]\nverapdf_profile_file = "local.xml"\n', encoding="utf-8"
            )
            (proj / "local.xml").write_text("<profile/>", encoding="utf-8")
            res = CliRunner().invoke(cli, ["inspect", str(proj), "--json"])
            self.assertNotEqual(res.exit_code, 0)
            payload = json.loads(res.output)
            self.assertIn("executable rule expressions", payload["findings"][0]["message"])

            (proj / "fledge.toml").write_text(
                '[pdf_checks]\nink_coverage_icc_profile = "../outside.icc"\n', encoding="utf-8"
            )
            res_icc = CliRunner().invoke(cli, ["inspect", str(proj), "--json"])
            self.assertNotEqual(res_icc.exit_code, 0)
            payload_icc = json.loads(res_icc.output)
            self.assertIn("outside the project directory", payload_icc["findings"][0]["message"])

    def test_figure_optimization_hardening_qpdf_magick_and_inkscape(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            prepared = root / "prepared"
            prepared.mkdir()
            (prepared / "fig.pdf").write_bytes(b"%PDF-1.4\n" + (b"0" * 500))
            (prepared / "photo.png").write_bytes(_minimal_png(color_type=2))
            (prepared / "safe.svg").write_text(
                "<svg xmlns='http://www.w3.org/2000/svg'><rect width='10' height='10'/></svg>",
                encoding="utf-8",
            )
            (prepared / "evil.svg").write_text(
                "<!DOCTYPE svg [<!ENTITY xxe SYSTEM 'file:///etc/passwd'>]><svg/>",
                encoding="utf-8",
            )
            (prepared / "xinc.svg").write_text(
                "<svg><xi:include href='file:///etc/passwd'/></svg>",
                encoding="utf-8",
            )
            (prepared / "ext.svg").write_text(
                "<svg><image href='https://evil.example/leak.png'/></svg>",
                encoding="utf-8",
            )
            (prepared / "main.tex").write_text(
                "\\documentclass{article}\\begin{document}\\includesvg{safe}\\end{document}\n",
                encoding="utf-8",
            )
            recorded: list[tuple[list[str], Path, tuple[Path, ...], RunOptions | None]] = []

            class _HardeningRunner:
                def __init__(self) -> None:
                    self.limits = RuntimeLimits()
                    self.budget = None
                    self._frozen: list[Path] = []

                def freeze_input(self, source: Path, directory: Path) -> Path:
                    directory.mkdir(parents=True, exist_ok=True)
                    dest = (directory / f"f{len(self._frozen)}-{source.name}").resolve()
                    dest.write_bytes(source.read_bytes())
                    self._frozen.append(dest)
                    return dest

                async def run(
                    self,
                    argv: list[str],
                    cwd: Path,
                    workspace: Path,
                    *,
                    readonly_inputs: tuple[Path, ...] = (),
                    options: RunOptions | None = None,
                    **_kwargs: object,
                ) -> CommandResult:
                    recorded.append((list(argv), workspace, readonly_inputs, options))
                    # Verify every readonly input is frozen and outside writable workspace!
                    for ro in readonly_inputs:
                        assert ro in self._frozen
                        assert not ro.is_relative_to(workspace)
                    if argv[0] == "qpdf":
                        Path(argv[-1]).write_bytes(b"%PDF-1.4\n%ok\n")
                    elif argv[0] == "magick":
                        out_path = Path(argv[-1].split(":", 1)[1])
                        out_path.write_bytes(b"\x89PNG\r\n\x1a\nsmall")
                    elif argv[0] == "inkscape":
                        out_arg = next(a for a in argv if a.startswith("--export-filename="))
                        Path(out_arg.split("=", 1)[1]).write_bytes(b"%PDF-1.4\n%svg\n")
                    return CommandResult(0, "", "", resolved_command=list(argv))

            opts = SourceTransformOptions(
                optimize_pdf_figures=True,
                pdf_figure_object_streams="disable",
                pdf_figure_remove_unreferenced_resources=True,
                pdf_figure_strip_metadata=True,
                optimize_raster_figures=True,
                raster_jpeg_quality=82,
                raster_strip_metadata=True,
                raster_colorspace="Gray",
                convert_svg_to_pdf=True,
                svg_export_pdf_version="1.4",
                svg_export_text_to_path=True,
                svg_export_area="drawing",
                svg_export_dpi=300,
            )
            outcome = asyncio.run(
                optimize_staged_figures(
                    prepared,
                    root / "work",
                    "main.tex",
                    opts,
                    _HardeningRunner(),  # type: ignore[arg-type]
                )
            )
            qpdf_cmd = next(r[0] for r in recorded if r[0][0] == "qpdf")
            self.assertIn("--deterministic-id", qpdf_cmd)
            self.assertIn("--object-streams=disable", qpdf_cmd)
            self.assertIn("--remove-unreferenced-resources=yes", qpdf_cmd)
            self.assertIn("--remove-info", qpdf_cmd)
            self.assertIn("--remove-metadata", qpdf_cmd)

            magick_entry = next(r for r in recorded if r[0][0] == "magick")
            magick_cmd, _, _, magick_opts = magick_entry
            self.assertTrue(magick_cmd[1].startswith("png:"))
            self.assertTrue(magick_cmd[-1].startswith("png:"))
            self.assertIn("-auto-orient", magick_cmd)
            self.assertIn("!icc,*", magick_cmd)
            self.assertIn("Gray", magick_cmd)
            self.assertIn("png:exclude-chunk=date,time", magick_cmd)
            assert magick_opts is not None
            env_map = dict(magick_opts.extra_env)
            policy_file = Path(env_map["MAGICK_CONFIGURE_PATH"]) / "policy.xml"
            self.assertTrue(policy_file.is_file())
            self.assertIn(
                'domain="delegate" rights="none"', policy_file.read_text(encoding="utf-8")
            )

            ink_entries = [r for r in recorded if r[0][0] == "inkscape"]
            # Only safe.svg ran; evil.svg, xinc.svg and ext.svg were all blocked pre-launch!
            self.assertEqual(len(ink_entries), 1)
            ink_cmd, _, _, ink_opts = ink_entries[0]
            self.assertIn("--export-pdf-version=1.4", ink_cmd)
            self.assertIn("--export-text-to-path", ink_cmd)
            self.assertIn("--export-area-drawing", ink_cmd)
            self.assertIn("--export-dpi=300", ink_cmd)
            assert ink_opts is not None
            ink_env = dict(ink_opts.extra_env)
            self.assertIn("INKSCAPE_PROFILE_DIR", ink_env)
            self.assertEqual(ink_env["GTK_USE_PORTAL"], "0")
            svg_finding = outcome.findings[-1]
            self.assertEqual(
                svg_finding.details["rejected_unsafe_svgs"], ["evil.svg", "ext.svg", "xinc.svg"]
            )

    def test_runtime_sandbox_env_cask_and_doctor_tool_selection(self) -> None:
        self.assertIn("APPDATA", ALLOWED_EXTRA_ENV)
        self.assertIn("INKSCAPE_PROFILE_DIR", ALLOWED_EXTRA_ENV)
        self.assertIn("MAGICK_CONFIGURE_PATH", ALLOWED_EXTRA_ENV)
        self.assertNotIn("JAVA_OPTS", ALLOWED_EXTRA_ENV)
        self.assertNotIn("GS_OPTIONS", ALLOWED_EXTRA_ENV)
        self.assertIn("/usr/share/inkscape", _LINUX_SYSTEM_RESOURCES)
        self.assertIn("/etc/ImageMagick-7", _LINUX_SYSTEM_RESOURCES)

        # Synthetic .app bundle & Homebrew Cask wrapper resolution.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            app = root / "Inkscape.app"
            exe = app / "Contents" / "MacOS" / "inkscape"
            exe.parent.mkdir(parents=True)
            exe.write_text("#!/bin/sh\n", encoding="utf-8")
            wrapper = root / "bin" / "inkscape"
            wrapper.parent.mkdir(parents=True)
            wrapper.write_text(f"#!/bin/sh\nexec '{exe}' \"$@\"\n", encoding="utf-8")
            with (
                patch("latexprep.runtime.toolchain._TRUSTED_APP_BUNDLE_PARENTS", (root,)),
                patch("latexprep.runtime.toolchain._TRUSTED_WRAPPER_PREFIXES", (root,)),
            ):
                self.assertEqual(_app_bundle_root(exe), app)
                self.assertTrue(is_app_bundle_executable(exe))
                self.assertEqual(_cask_app_executable(wrapper), exe)
                self.assertIn(app, distribution_roots(exe))
                app_ctx = ToolContext(exe, frozenset({exe}), frozenset({app}), ("/usr/bin",))
                app_profile = _seatbelt_profile(
                    _ProfileKey(root / "ws", app_ctx, (), (), (), jvm_mode=False)
                )
                self.assertIn("com.apple.coreservices.launchservicesd", app_profile)
                self.assertNotIn("opendirectoryd.libinfo", app_profile)
                plain_exe = root / "bin" / "qpdf"
                plain_ctx = ToolContext(
                    plain_exe, frozenset({plain_exe}), frozenset({plain_exe}), ("/usr/bin",)
                )
                plain_profile = _seatbelt_profile(
                    _ProfileKey(root / "ws", plain_ctx, (), (), (), jvm_mode=False)
                )
                self.assertNotIn("mach-lookup", plain_profile)

        # Doctor selected_tools picks up configured optional Milestone B tools.
        settings = Settings(
            bibliography_checks=BibliographyOptions(validate_biber_datamodel=True),
            manuscript_checks=ManuscriptCheckOptions(manuscript_max_words=5000),
            source_transforms=SourceTransformOptions(
                optimize_pdf_figures=True,
                optimize_raster_figures=True,
                raster_strip_metadata=True,
                convert_svg_to_pdf=True,
            ),
        )
        sel = selected_tools(settings)
        self.assertLessEqual({"biber", "texcount", "qpdf", "magick", "inkscape"}, sel.optional)
