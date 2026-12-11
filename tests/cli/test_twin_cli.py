r"""CLI tests for ``fledge twin export``, ``sync`` and ``status``."""

from __future__ import annotations

import io
import json
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from click.testing import CliRunner

from latexprep.cli import cli
from latexprep.core.errors import RequestError
from tests.support import ProjectTestCase

_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"


def _write_docx(path: Path, paragraphs: list[str]) -> None:
    """Write a minimal valid .docx archive containing ``paragraphs``."""
    body = "".join(f"<w:p><w:r><w:t>{text}</w:t></w:r></w:p>" for text in paragraphs)
    xml = (
        f'<?xml version="1.0" encoding="UTF-8"?>'
        f'<w:document xmlns:w="{_NS}"><w:body>{body}</w:body></w:document>'
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("word/document.xml", xml.encode("utf-8"))
    path.write_bytes(buf.getvalue())


class TwinCliTests(ProjectTestCase):
    r"""Exercise CLI options, output formats, exit codes and usage validation for fledge twin."""

    def _paper(self) -> Path:
        return self.write_project(
            {
                "main.tex": (
                    "\\documentclass{article}\n\\begin{document}\n"
                    "\\section{Background}\\label{sec:bg}\n\n"
                    "Our method runs fast~\\cite{a1} in Section~\\ref{sec:bg}.\n"
                    "\\end{document}\n"
                ),
                "main.aux": (
                    r"\newlabel{sec:bg}{{1}{1}{Background}{section.1}{}}" + "\n"
                    r"\bibcite{a1}{1}" + "\n"
                ),
            },
            "paper",
        )

    def test_diff_redacts_credentials_but_explicit_patch_preserves_context(self) -> None:
        credential = "SyntheticCredentialValue1234"
        original = (
            "\\documentclass{article}\n\\begin{document}\n"
            f"% password={credential}\n"
            "The proposed method runs fast.\n\\end{document}\n"
        )
        paper = self.write_project({"main.tex": original})
        runner = CliRunner()
        exported = runner.invoke(cli, ["twin", "export", str(paper), "--isolated"])
        self.assertEqual(exported.exit_code, 0, exported.output)
        twin = paper / "main.twin.txt"
        twin.write_text(twin.read_text().replace("fast", "reliably"))
        for fmt in ("json", "terminal", "compact"):
            with self.subTest(format=fmt):
                patch_file = self.root / f"{fmt}.patch"
                response = runner.invoke(
                    cli,
                    [
                        "twin",
                        "sync",
                        str(paper),
                        "--isolated",
                        "--output-format",
                        fmt,
                        "--diff",
                        "--patch-out",
                        str(patch_file),
                    ],
                )
                self.assertEqual(response.exit_code, 0, response.output)
                self.assertNotIn(credential, response.output)
                self.assertIn("password=[REDACTED]", response.output)
                self.assertIn("+The proposed method runs reliably.", response.output)
                raw_patch = patch_file.read_text()
                self.assertIn(f" % password={credential}\n", raw_patch)
                self.assertIn("+The proposed method runs reliably.", raw_patch)
                self.assertEqual((paper / "main.tex").read_text(), original)

    def test_twin_error_and_suggestion_are_redacted_together(self) -> None:
        credential = "SyntheticCredentialValue1234"
        error = RequestError(f"Check {credential}", f"Remove password={credential}")
        paper = self._paper()
        with patch("latexprep.cli.twin_command.twin_status", side_effect=error):
            response = CliRunner().invoke(cli, ["twin", "status", str(paper), "--json"])
        self.assertEqual(response.exit_code, 4)
        self.assertNotIn(credential, response.output)
        self.assertEqual(json.loads(response.stdout)["error"], "Check [REDACTED]")
        self.assertIn("Next: Remove password=[REDACTED]", response.stderr)

    def test_twin_redaction_limit_reports_an_error_without_partial_output(self) -> None:
        paper = self._paper()
        runner = CliRunner()
        exported = runner.invoke(cli, ["twin", "export", str(paper)])
        self.assertEqual(exported.exit_code, 0, exported.output)
        with patch("latexprep.core.redaction.MAX_TEXT_CHARS", 8):
            for fmt in ("json", "compact", "terminal"):
                with self.subTest(format=fmt):
                    response = runner.invoke(
                        cli, ["twin", "status", str(paper), "--output-format", fmt]
                    )
                    self.assertEqual(response.exit_code, 4)
                    self.assertNotIn("main.twin", response.output)
                    self.assertIn("redaction limits", response.output)
                    if fmt == "json":
                        self.assertEqual(json.loads(response.stdout)["outcome"], "error")

    def test_export_status_sync_terminal_compact_json_and_diff(self) -> None:
        paper = self._paper()
        runner = CliRunner()

        # Export --json
        res_exp = runner.invoke(cli, ["twin", "export", str(paper), "--json"])
        self.assertEqual(res_exp.exit_code, 0, res_exp.output)
        exp_payload = json.loads(res_exp.output)
        self.assertEqual(exp_payload["command"], "twin export")
        self.assertEqual(exp_payload["format"], "txt")

        # Export terminal with --force
        res_exp_term = runner.invoke(cli, ["twin", "export", str(paper), "--force"])
        self.assertEqual(res_exp_term.exit_code, 0, res_exp_term.output)
        self.assertIn("Exported prose twin", res_exp_term.output)

        # Status in terminal, compact and json
        for args, expected in (
            (["twin", "status", str(paper)], "Twin status"),
            (["twin", "status", str(paper), "--output-format", "compact"], "passed |"),
            (["twin", "status", str(paper), "--json"], '"command": "twin status"'),
        ):
            res = runner.invoke(cli, args)
            self.assertEqual(res.exit_code, 0, res.output)
            self.assertIn(expected, res.output)

        # Edit twin in place
        twin_file = paper / "main.twin.txt"
        twin_file.write_text(
            twin_file.read_text(encoding="utf-8").replace("runs fast", "runs reliably"),
            encoding="utf-8",
        )

        # Sync --diff in terminal, compact and json
        res_diff = runner.invoke(cli, ["twin", "sync", str(paper), "--diff"])
        self.assertEqual(res_diff.exit_code, 0, res_diff.output)
        self.assertIn("-Our method runs fast", res_diff.output)
        self.assertIn("+Our method runs reliably", res_diff.output)

        res_compact = runner.invoke(
            cli, ["twin", "sync", str(paper), "--output-format", "compact", "--diff"]
        )
        self.assertEqual(res_compact.exit_code, 0, res_compact.output)
        self.assertIn("tier2=1", res_compact.output)

        res_json = runner.invoke(cli, ["twin", "sync", str(paper), "--json"])
        self.assertEqual(res_json.exit_code, 0, res_json.output)
        sync_payload = json.loads(res_json.output)
        self.assertEqual(sync_payload["tier_counts"]["2"], 1)
        self.assertFalse(sync_payload["applied"])

        # Sync --apply
        res_apply = runner.invoke(cli, ["twin", "sync", str(paper), "--apply"])
        self.assertEqual(res_apply.exit_code, 0, res_apply.output)
        self.assertIn("Applied", res_apply.output)
        self.assertIn("runs reliably", (paper / "main.tex").read_text(encoding="utf-8"))

    def test_sync_from_docx_and_conflict_exit_code(self) -> None:
        paper = self._paper()
        runner = CliRunner()
        res_exp = runner.invoke(cli, ["twin", "export", str(paper)])
        self.assertEqual(res_exp.exit_code, 0, res_exp.output)

        # Reconcile an edited Grammarly Web .docx download
        docx_path = self.root / "edited.docx"
        _write_docx(docx_path, ["Background", "Our method runs quickly [1] in Section 1."])
        res_docx = runner.invoke(
            cli, ["twin", "sync", str(paper), "--twin", str(docx_path), "--diff"]
        )
        self.assertEqual(res_docx.exit_code, 0, res_docx.output)
        self.assertIn("+Our method runs quickly", res_docx.output)

        # Conflict produces exit code 3 (BLOCKED)
        bad_docx = self.root / "conflict.docx"
        _write_docx(bad_docx, ["Background", "Our method deleted the citation completely."])
        res_conflict = runner.invoke(cli, ["twin", "sync", str(paper), "--twin", str(bad_docx)])
        self.assertEqual(res_conflict.exit_code, 3, res_conflict.output)
        self.assertIn("conflict", res_conflict.output.lower())

    def test_usage_and_expected_errors_return_documented_exit_codes(self) -> None:
        paper = self._paper()
        runner = CliRunner()

        # Mutually exclusive options -> EX_USAGE (exit code 64)
        for bad_args in (
            ["twin", "export", str(paper), "--aux", "a.aux", "--no-aux"],
            ["twin", "export", str(paper), "--config", "a.toml", "--isolated"],
            ["twin", "sync", str(paper), "--apply", "--output", str(self.root / "out")],
            ["twin", "sync", str(paper), "--json", "--output-format", "compact"],
            ["twin", "status", str(paper), "--json", "--output-format", "compact"],
        ):
            with self.subTest(args=bad_args):
                res = runner.invoke(cli, bad_args)
                self.assertEqual(res.exit_code, 64, res.output)

        # Missing active twin -> error (exit code 4), including valid JSON on stdout
        res_err = runner.invoke(cli, ["twin", "status", str(paper), "--json"])
        self.assertEqual(res_err.exit_code, 4, res_err.output)
        json_start = res_err.output.find("{")
        self.assertGreaterEqual(json_start, 0, res_err.output)
        payload = json.loads(res_err.output[json_start:])
        self.assertEqual(payload["outcome"], "error")

        # Export error (missing aux file) and sync error (missing twin) in terminal & JSON
        res_exp_err = runner.invoke(
            cli, ["twin", "export", str(paper), "--aux", str(self.root / "missing.aux")]
        )
        self.assertEqual(res_exp_err.exit_code, 4, res_exp_err.output)

        res_sync_err = runner.invoke(cli, ["twin", "sync", str(paper), "--json"])
        self.assertEqual(res_sync_err.exit_code, 4, res_sync_err.output)

    def test_cli_renders_patch_out_output_dir_stale_status_and_compact_conflicts(self) -> None:
        paper = self._paper()
        (paper / "main.tex").write_text(
            (paper / "main.tex")
            .read_text(encoding="utf-8")
            .replace("\\end{document}", "\\ifdraft\nConditional draft.\n\\fi\n\\end{document}"),
            encoding="utf-8",
        )
        runner = CliRunner()
        res_exp = runner.invoke(cli, ["twin", "export", str(paper)])
        self.assertEqual(res_exp.exit_code, 0, res_exp.output)
        self.assertIn("Note:", res_exp.output)

        twin_file = paper / "main.twin.txt"
        orig = twin_file.read_text(encoding="utf-8")
        twin_file.write_text(orig.replace("runs fast", "runs smoothly"), encoding="utf-8")

        patch_path = self.root / "cli.patch"
        out_dir = self.root / "cli_out"
        res_out = runner.invoke(
            cli,
            [
                "twin",
                "sync",
                str(paper),
                "--patch-out",
                str(patch_path),
                "--output",
                str(out_dir),
            ],
        )
        self.assertEqual(res_out.exit_code, 0, res_out.output)
        self.assertIn("Patch written to:", res_out.output)
        self.assertIn("Patched copy written to:", res_out.output)

        # Compact rendering of conflicts
        twin_file.write_text(orig.replace("[1]", ""), encoding="utf-8")
        res_conf = runner.invoke(cli, ["twin", "sync", str(paper), "--output-format", "compact"])
        self.assertEqual(res_conf.exit_code, 3, res_conf.output)
        self.assertIn("conflicts=1", res_conf.output)

        # Terminal & compact status when source is stale and twin is missing
        (paper / "main.tex").write_text(
            (paper / "main.tex").read_text(encoding="utf-8") + "% stale\n", encoding="utf-8"
        )
        twin_file.unlink()
        for fmt_args, needle in (
            (["twin", "status", str(paper)], "main.tex"),
            (["twin", "status", str(paper), "--output-format", "compact"], "stale=1"),
        ):
            res_st = runner.invoke(cli, fmt_args)
            self.assertEqual(res_st.exit_code, 3, res_st.output)
            self.assertIn(needle, res_st.output)

    def test_cli_blocks_unsafe_autodiscovered_config_and_sanitizes_terminal_output(self) -> None:
        paper = self._paper()
        # Project-local fledge.toml enabling external online prose service must be blocked
        (paper / "fledge.toml").write_text(
            "[online_checks]\nonline = true\nonline_languagetool = true\n",
            encoding="utf-8",
        )
        runner = CliRunner()
        res_blocked = runner.invoke(cli, ["twin", "export", str(paper)])
        self.assertEqual(res_blocked.exit_code, 4, res_blocked.output)
        self.assertIn("Auto-discovered settings file", res_blocked.output)
        (paper / "fledge.toml").unlink()

        # Sanitization: ANSI OSC and BiDi override in edited twin do not leak raw ESC/U+202E
        res_exp = runner.invoke(cli, ["twin", "export", str(paper)])
        self.assertEqual(res_exp.exit_code, 0, res_exp.output)
        twin_file = paper / "main.twin.txt"
        evil = twin_file.read_text(encoding="utf-8").replace(
            "runs fast", "runs \x1b]8;;http://evil\x07click\x1b]8;;\x07 \u202esafely"
        )
        twin_file.write_text(evil, encoding="utf-8")
        out_dir = self.root / "sanitized_out"
        res_compact = runner.invoke(
            cli,
            [
                "twin",
                "sync",
                str(paper),
                "--diff",
                "--output",
                str(out_dir),
                "--output-format",
                "compact",
            ],
        )
        self.assertEqual(res_compact.exit_code, 0, res_compact.output)
        self.assertIn("output:", res_compact.output)
        self.assertNotIn("\x1b", res_compact.output)
        self.assertNotIn("\u202e", res_compact.output)

        # Terminal & compact rendering of stale sync and verification error on status/sync
        from latexprep.core.report import Outcome
        from latexprep.core.twin_model import TwinStatusReport, TwinSyncReport

        err_status = TwinStatusReport(
            outcome=Outcome.ERROR,
            main_file="main.tex",
            twin_path="main.twin.txt",
            manifest_path=".fledge-twin/main.twin.txt.manifest.json",
            twin_exists=True,
            twin_modified=True,
            stale_files=(),
            unchanged_blocks=0,
            changed_blocks=1,
            conflict_blocks=0,
            advisories=("Check syntax",),
            error="Simulated verification error",
        )
        with patch("latexprep.cli.twin_command.twin_status", return_value=err_status):
            r_st_term = runner.invoke(cli, ["twin", "status", str(paper)])
            r_st_cmp = runner.invoke(
                cli, ["twin", "status", str(paper), "--output-format", "compact"]
            )
        self.assertEqual(r_st_term.exit_code, 4, r_st_term.output)
        self.assertIn("Simulated verification error", r_st_term.output)
        self.assertEqual(r_st_cmp.exit_code, 4, r_st_cmp.output)
        self.assertIn("error: Simulated verification error", r_st_cmp.output)

        err_sync = TwinSyncReport(
            outcome=Outcome.ERROR,
            main_file="main.tex",
            twin_path="main.twin.txt",
            manifest_path=".fledge-twin/main.twin.txt.manifest.json",
            applied=False,
            output_dir=None,
            backup_dir=None,
            patch_file=None,
            stale_files=("main.tex",),
            block_outcomes=(),
            file_patches=(),
            verified_parse=False,
            verified_commands=False,
            verified_build=None,
            advisories=("Advisory note",),
            error="Command stream changed",
        )
        with patch("latexprep.cli.twin_command.sync_twin", return_value=err_sync):
            r_sy_term = runner.invoke(cli, ["twin", "sync", str(paper)])
            r_sy_cmp = runner.invoke(
                cli, ["twin", "sync", str(paper), "--output-format", "compact"]
            )
        self.assertEqual(r_sy_term.exit_code, 4, r_sy_term.output)
        self.assertIn("Stale .tex files", r_sy_term.output)
        self.assertIn("Command stream changed", r_sy_term.output)
        self.assertIn("Advisory note", r_sy_term.output)
        self.assertEqual(r_sy_cmp.exit_code, 4, r_sy_cmp.output)
        self.assertIn("stale: main.tex", r_sy_cmp.output)
        self.assertIn("note: Advisory note", r_sy_cmp.output)

    def test_broken_pipe_propagates_out_of_twin_commands(self) -> None:
        paper = self._paper()
        runner = CliRunner()
        with patch("latexprep.cli.twin_command._render_export", side_effect=BrokenPipeError()):
            result = runner.invoke(cli, ["twin", "export", str(paper)])
        self.assertIsInstance(result.exception, BrokenPipeError)
        self.assertNotIn("Error:", result.output)


if __name__ == "__main__":
    unittest.main()
