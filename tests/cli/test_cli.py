"""The command-line interface: commands, request errors, unexpected failures and redaction."""

from __future__ import annotations

import asyncio
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
import zipfile
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import AsyncMock, patch

from click.testing import CliRunner

from latexprep.build.build_result import BuildResult
from latexprep.cli import (
    USAGE_EXIT_CODE,
    cli,
    main,
    settings_suggestion,
)
from latexprep.cli.exit_codes import exit_code_for
from latexprep.cli.report_files import write_report_text
from latexprep.core.errors import RequestError
from latexprep.core.findings import Finding
from latexprep.core.redaction import redact_data, scrub_local_paths
from latexprep.core.report import Outcome, Report, redacted_dict
from latexprep.core.rules.rule_definition import RULE_SCHEMA_VERSION
from latexprep.core.rules.rules import RULES
from latexprep.core.settings import Settings
from latexprep.workflow.config_loader import load_settings
from latexprep.workflow.job_runner import run_job
from latexprep.workflow.publication import VerifiedPackage
from latexprep.workspace import publication_folders
from tests import SOURCE_ROOT
from tests.support import ProjectTestCase, controlled_backends, single_file_project


class BrokenPipeTests(ProjectTestCase):
    """Tests that a reader closing the output pipe early does not change the exit code."""

    def test_a_reader_that_stops_early_does_not_hide_the_exit_code(self):
        """Check that ``fledge inspect INPUT | head -c5`` still ends with the verdict of the run."""
        process = subprocess.Popen(
            [sys.executable, "-m", "latexprep", "inspect", str(self.root / "absent"), "--quiet"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env={**os.environ, "PYTHONPATH": str(SOURCE_ROOT)},
        )
        # The reader leaves long before the interpreter has started and printed the report.
        assert process.stdout is not None
        process.stdout.close()
        _, stderr = process.communicate(timeout=120)
        # A missing input is a request error (4); Rich alone would have ended with status 1.
        # The terminal format names it on stderr, which the reader did not close.
        self.assertEqual(process.returncode, 4, stderr)
        self.assertTrue(stderr.startswith(b"Error: Input does not exist: "), stderr)


class ContactAddressTests(ProjectTestCase):
    """Tests that the online contact address stays in the settings but out of every report.

    Attributes:
        ADDRESS: The contact address the tests configure.
    """

    ADDRESS = "ann@example.org"

    def test_the_contact_address_is_in_no_report_format_but_stays_in_the_settings(self):
        source = self.root / "project"
        source.mkdir()
        (source / "main.tex").write_text(
            "\\documentclass{article}\\begin{document}x\\end{document}\n"
        )
        config = self.root / "settings.toml"
        config.write_text(f'[online_checks]\nonline_contact_email = "{self.ADDRESS}"\n')
        saved, page, bundle = (self.root / name for name in ("r.json", "r.html", "r.zip"))
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = main(
                [
                    *("inspect", str(source), "--main", "main.tex", "--config", str(config)),
                    *("--json", "--quiet", "--json-report", str(saved)),
                    *("--html-report", str(page), "--diagnostics", str(bundle)),
                ]
            )
        self.assertEqual(code, 0, err.getvalue())
        with zipfile.ZipFile(bundle) as archive:
            documents = {name: archive.read(name).decode() for name in archive.namelist()}
        documents.update(
            {"stdout": out.getvalue(), "json": saved.read_text(), "html": page.read_text()}
        )
        for name, text in documents.items():
            with self.subTest(document=name):
                self.assertNotIn(self.ADDRESS, text)
        for text in (out.getvalue(), saved.read_text(), documents["report.json"]):
            online = json.loads(text)["settings"]["online_checks"]
            self.assertEqual(online["online_contact_email"], "<set>")
        self.assertIn("&lt;set&gt;", documents["html"])
        # The job itself still uses the real address.
        settings = load_settings(config, {})
        self.assertEqual(settings.online_checks.online_contact_email, self.ADDRESS)
        self.assertIn(self.ADDRESS, settings.online_checks.user_agent)

    def test_settings_without_an_address_record_none(self):
        recorded = Settings().to_dict()["online_checks"]
        assert isinstance(recorded, dict)
        self.assertIsNone(recorded["online_contact_email"])


class CommandTests(ProjectTestCase):
    """Tests of the commands through Click: output, settings, the rule catalogue and reports."""

    def setUp(self):
        """Write a project whose ``main.tex`` holds a TODO marker, and create a Click runner."""
        super().setUp()
        self.source = self.root / "project"
        self.source.mkdir()
        self.original = (
            "\\documentclass{article}\n\\begin{document}\nTODO finish this.\n\\end{document}"
        )
        (self.source / "main.tex").write_text(self.original)
        self.runner = CliRunner()

    def test_click_compact_output_identifies_problem_location_and_next_step(self):
        result = self.runner.invoke(
            cli, ["inspect", str(self.source), "--quiet", "--output-format", "compact"]
        )
        self.assertEqual(result.exit_code, 1, result.output)
        self.assertIn("TEX001 warning/failed main.tex:3", result.stdout)
        self.assertIn("TODO", result.stdout)
        self.assertIn("next:", result.stdout)
        self.assertNotIn("\x1b", result.stdout)
        self.assertNotIn("Importing", result.stdout)
        lines = result.stdout.splitlines()
        # Outcome, document, settings, the finding and the verdict.
        self.assertEqual(len(lines), 5, result.stdout)
        self.assertEqual(lines[2], "settings: defaults (no settings file)")
        self.assertEqual(lines[-1], "verdict: Passed with 1 warning to review.")
        self.assertEqual((self.source / "main.tex").read_text(), self.original)

    def test_configured_manuscript_violation_reaches_cli_exit_and_json(self):
        config = self.root / "settings.toml"
        config.write_text('expected_document_class = "report"\nrequire_abstract = true\n')
        result = self.runner.invoke(
            cli, ["inspect", str(self.source), "--config", str(config), "--output-format", "json"]
        )
        self.assertEqual(result.exit_code, 3, result.output)
        report = json.loads(result.stdout)
        codes = {finding["code"] for finding in report["findings"]}
        self.assertTrue({"TEX101", "TEX104", "TEX001"} <= codes)
        self.assertEqual(report["outcome"], "blocked")
        self.assertIn("manuscript checks", {stage["name"] for stage in report["stages"]})
        for finding in report["findings"]:
            if finding["status"] == "failed" and finding["code"]:
                self.assertTrue(finding["next_step"])

    def test_catalogue_and_explanation_are_available_without_a_project(self):
        result = self.runner.invoke(cli, ["rules", "--json"])
        self.assertEqual(result.exit_code, 0, result.output)
        catalogue = json.loads(result.stdout)
        self.assertEqual(catalogue["schema_version"], RULE_SCHEMA_VERSION)
        self.assertEqual({row["code"] for row in catalogue["rules"]}, {rule.code for rule in RULES})
        result = self.runner.invoke(cli, ["rule", "TEX001", "--json"])
        self.assertEqual(result.exit_code, 0)
        item = json.loads(result.stdout)
        self.assertEqual(item["schema_version"], RULE_SCHEMA_VERSION)
        self.assertEqual(item["name"], "source.edit_marker")
        self.assertTrue(item["tests"] and item["fix"])
        self.assertEqual(self.runner.invoke(cli, ["rule", "UNKNOWN"]).exit_code, USAGE_EXIT_CODE)
        # A former or dotted rule name explains the same check as its code.
        by_code = self.runner.invoke(cli, ["rule", "TEX001", "--json"]).output
        for name in ("source-edit-marker", "source.edit_marker"):
            self.assertEqual(self.runner.invoke(cli, ["rule", name, "--json"]).output, by_code)
        self.assertEqual(self.runner.invoke(cli, ["prepare", "--help"]).exit_code, 0)
        self.assertEqual(self.runner.invoke(cli, ["inspect"]).exit_code, USAGE_EXIT_CODE)

    def test_parallel_cli_settings_reach_core_and_json_without_changing_output_mode(self):
        result = self.runner.invoke(
            cli,
            [
                "inspect",
                str(self.source),
                "--jobs",
                "3",
                "--job-timeout-seconds",
                "45",
                "--json",
                "--quiet",
            ],
        )
        self.assertEqual(result.exit_code, 1, result.output)
        report = json.loads(result.stdout)
        self.assertEqual(report["settings"]["jobs"], 3)
        self.assertEqual(report["settings"]["job_timeout_seconds"], 45)
        self.assertEqual(report["execution"]["resources"]["active_cpu"], 0)
        self.assertEqual(report["execution"]["resources"]["queued"], 0)
        self.assertNotIn("Importing", result.stdout)

    def test_boolean_options_preserve_toml_defaults_and_explicit_false_overrides(self):
        config = self.root / "settings.toml"
        config.write_text("apply_formatting = true\nnormalize_doi = true\ncleanup = true\n")
        for flags, expected in (
            ([], True),
            (["--no-format", "--no-normalize-doi", "--no-cleanup"], False),
        ):
            with self.subTest(flags=flags):
                with patch(
                    "latexprep.cli.app.run_job",
                    new=AsyncMock(return_value=Report("prepare", outcome=Outcome.PLANNED)),
                ) as run:
                    result = self.runner.invoke(
                        cli,
                        [
                            "prepare",
                            str(self.source),
                            "--config",
                            str(config),
                            "--dry-run",
                            "--json",
                            *flags,
                        ],
                    )
                self.assertEqual(result.exit_code, 0, result.output)
                assert run.await_args is not None
                settings = run.await_args.args[0].settings
                self.assertEqual(settings.apply_formatting, expected)
                self.assertEqual(settings.normalize_doi, expected)
                self.assertEqual(settings.cleanup, expected)

    def test_unexpected_internal_error_still_produces_a_json_error_report(self):
        with patch("latexprep.cli.app.run_job", new=AsyncMock(side_effect=KeyError("defect"))):
            result = self.runner.invoke(cli, ["inspect", str(self.source), "--json", "--quiet"])
        self.assertEqual(result.exit_code, 70, result.output)
        report = json.loads(result.stdout)
        self.assertEqual(report["outcome"], "internal_error")
        self.assertEqual(report["findings"][0]["rule"], "execution.internal")
        self.assertIn("KeyError", report["findings"][0]["message"])

    def test_failed_html_report_is_reflected_in_saved_json(self):
        html = self.root / "missing-parent" / "report.html"
        saved = self.root / "report.json"
        with patch(
            "latexprep.cli.report_files.validate_destination",
            side_effect=lambda _source, path, _option, **_settings: path,
        ):
            result = self.runner.invoke(
                cli,
                [
                    "inspect",
                    str(self.source),
                    "--quiet",
                    "--html-report",
                    str(html),
                    "--report",
                    str(saved),
                ],
            )
        self.assertEqual(result.exit_code, 4, result.output)
        report = json.loads(saved.read_text())
        self.assertEqual(report["outcome"], "error")
        self.assertIn("report.write", {finding["rule"] for finding in report["findings"]})

    def test_conflicting_output_options_are_usage_errors(self):
        result = self.runner.invoke(
            cli, ["inspect", str(self.source), "--json", "--output-format", "compact"]
        )
        self.assertEqual(result.exit_code, USAGE_EXIT_CODE)
        self.assertIn("conflicts", result.output)


class RequestErrorTests(ProjectTestCase):
    """Rejected requests name the option or file at fault and a concrete next step."""

    def setUp(self):
        """Write a project with a plain ``main.tex``, and create a Click runner."""
        super().setUp()
        self.source = self.root / "project"
        self.source.mkdir()
        (self.source / "main.tex").write_text(
            "\\documentclass{article}\n\\begin{document}\nText.\n\\end{document}\n"
        )
        self.runner = CliRunner()

    def request_error(self, *arguments: str) -> dict:
        """Run a command with ``--json`` and return its one request error finding.

        It asserts that the command exits with 4 and reports a request validation error whose
        next step does not mention missing or ambiguous evidence.

        Args:
            *arguments: The command and its arguments.

        Returns:
            The ``execution.request`` finding of the JSON report.
        """
        result = self.runner.invoke(cli, [*arguments, "--json", "--quiet"])
        self.assertEqual(result.exit_code, 4, result.output)
        report = json.loads(result.stdout)
        self.assertEqual(report["outcome"], "error")
        self.assertEqual(report["scope"], "request validation")
        [finding] = [item for item in report["findings"] if item["rule"] == "execution.request"]
        self.assertNotIn("missing or ambiguous evidence", finding["next_step"])
        return finding

    def test_existing_output_directory_names_the_option_to_change(self):
        existing = self.root / "existing"
        existing.mkdir()
        (existing / "notes.txt").write_text("kept\n")
        finding = self.request_error("prepare", str(self.source), "--output", str(existing))
        self.assertIn("Output already exists", finding["message"])
        self.assertIn("Choose a new output path", finding["next_step"])
        # Reports show the home and temporary directories generically.
        self.assertIn(scrub_local_paths(str(existing)), finding["next_step"])

    def test_existing_report_file_names_the_report_option(self):
        existing = self.root / "report.json"
        existing.write_text("{}")
        result = self.runner.invoke(
            cli, ["inspect", str(self.source), "--report", str(existing), "--output-format", "json"]
        )
        self.assertEqual(result.exit_code, 4, result.output)
        [finding] = json.loads(result.stdout)["findings"]
        self.assertIn("Choose a new --json-report path", finding["next_step"])

    def test_missing_input_suggests_checking_the_path(self):
        finding = self.request_error("inspect", str(self.root / "missing"))
        self.assertIn("Input does not exist", finding["message"])
        self.assertIn("LaTeX source folder or ZIP", finding["next_step"])

    def test_prepare_without_output_names_output_and_dry_run(self):
        result = self.runner.invoke(cli, ["prepare", str(self.source), "--json", "--quiet"])
        self.assertEqual(result.exit_code, USAGE_EXIT_CODE, result.output)
        self.assertEqual(result.stdout, "")
        self.assertIn("--output DIR", result.stderr)
        self.assertIn("--dry-run", result.stderr)

    def test_unknown_main_lists_the_documents_found(self):
        finding = self.request_error("inspect", str(self.source), "--main", "nope.tex")
        self.assertIn("nope.tex", finding["message"])
        self.assertIn("--main", finding["next_step"])
        self.assertIn("documents found in the input: main.tex", finding["next_step"])

    def test_several_documents_suggest_choosing_one_with_main(self):
        (self.source / "other.tex").write_text((self.source / "main.tex").read_text())
        result = self.runner.invoke(cli, ["inspect", str(self.source), "--json", "--quiet"])
        report = json.loads(result.stdout)
        [finding] = [
            item for item in report["findings"] if item["rule"] == "project.main_selection"
        ]
        self.assertIn("Rerun with --main set to one of the candidate roots", finding["next_step"])

    def test_out_of_range_command_line_value_is_a_usage_error_naming_the_flag(self):
        for flag, value in (("--max-pages", "0"), ("--jobs", "65"), ("--timeout-seconds", "0")):
            with self.subTest(flag=flag):
                result = self.runner.invoke(cli, ["check", str(self.source), flag, value])
                self.assertEqual(result.exit_code, USAGE_EXIT_CODE, result.output)
                self.assertIn(f"Invalid value for '{flag}'", result.stderr)
                self.assertIn("is not in the range", result.stderr)

    def test_invalid_configured_value_names_the_settings_file(self):
        config = self.source / ".fledge.toml"
        config.write_text("jobs = 100\n")
        finding = self.request_error("inspect", str(self.source))
        self.assertIn(f"jobs in {scrub_local_paths(str(config))}", finding["next_step"])

    def test_a_table_value_names_the_table_in_the_settings_file(self):
        config = self.source / ".fledge.toml"
        config.write_text("[online_checks]\nonline_timeout_seconds = 0\n")
        finding = self.request_error("inspect", str(self.source))
        self.assertIn("online_timeout_seconds", finding["message"])
        self.assertIn(f"online_checks in {scrub_local_paths(str(config))}", finding["next_step"])

    def test_every_setting_at_fault_is_named_in_the_order_of_the_message(self):
        config = self.source / ".fledge.toml"
        config.write_text("memory_mb = 300\nbuild_memory_mb = 1024\n")
        finding = self.request_error("inspect", str(self.source))
        shown = scrub_local_paths(str(config))
        self.assertIn(
            f"Change memory_mb in {shown}; build_memory_mb in {shown}, then rerun",
            finding["next_step"],
        )

    def test_a_setting_name_in_a_file_path_is_not_taken_for_a_setting_at_fault(self):
        project = self.root / "jobs"
        project.mkdir()
        (project / "main.tex").write_text((self.source / "main.tex").read_text())
        config = project / ".fledge.toml"
        config.write_text("jobs = [")
        finding = self.request_error("inspect", str(project))
        self.assertIn("Cannot read settings", finding["message"])
        self.assertEqual(
            finding["next_step"],
            f"Correct the settings in {scrub_local_paths(str(config))}, then rerun the command.",
        )

    def test_unknown_setting_names_the_file_and_the_closest_valid_key(self):
        config = self.source / ".fledge.toml"
        config.write_text("max_page = 3\n")
        finding = self.request_error("inspect", str(self.source))
        shown = scrub_local_paths(str(config))
        self.assertIn(shown, finding["message"])
        self.assertIn("max_page (did you mean max_pages?)", finding["message"])
        self.assertIn(f"Rename or remove it in {shown}", finding["next_step"])

    def test_unknown_setting_without_a_close_match_lists_valid_keys(self):
        config = self.source / ".fledge.toml"
        config.write_text("zzzz = 3\n")
        finding = self.request_error("inspect", str(self.source))
        self.assertIn("Valid top-level settings:", finding["next_step"])
        self.assertIn("max_pages", finding["next_step"])

    def test_terminal_request_error_is_one_error_and_hint_on_stderr(self):
        command = ["inspect", str(self.root / "missing"), "--quiet"]
        result = self.runner.invoke(cli, command)
        self.assertEqual(result.exit_code, 4, result.output)
        self.assertEqual(result.stdout, "")
        lines = result.stderr.splitlines()
        self.assertEqual(len(lines), 2, result.stderr)
        self.assertTrue(lines[0].startswith("Error: "), lines)
        self.assertIn("missing", lines[0])
        self.assertTrue(lines[1].startswith("Hint: "), lines)
        self.assertNotIn("execution.request", result.stderr)
        # Scripts still get the whole report as JSON.
        result = self.runner.invoke(cli, [*command, "--json"])
        self.assertEqual(json.loads(result.stdout)["outcome"], "error")


class SettingsSuggestionTests(unittest.TestCase):
    """Tests of ``settings_suggestion``, which says where each setting at fault was supplied."""

    def test_each_named_setting_says_where_it_was_supplied(self):
        names = ("jobs", "apply_formatting", "engine", "layout")
        overrides: dict[str, object] = {"jobs": 0, "apply_formatting": True}
        config = Path("/project/fledge.toml")
        self.assertEqual(
            settings_suggestion(names, overrides, config, "journal"),
            "Change --jobs on the command line; --format on the command line; "
            "engine in /project/fledge.toml or the journal preset; "
            "layout in /project/fledge.toml or the journal preset, then rerun the command.",
        )
        self.assertEqual(
            settings_suggestion(("engine",), {}, config, None),
            "Change engine in /project/fledge.toml, then rerun the command.",
        )
        self.assertEqual(
            settings_suggestion(("engine",), {}, None, "journal"),
            "Change engine in the journal preset, then rerun the command.",
        )

    def test_no_named_setting_gives_the_general_advice(self):
        self.assertEqual(
            settings_suggestion((), {}, Path("/project/fledge.toml"), None),
            "Correct the settings in /project/fledge.toml, then rerun the command.",
        )
        self.assertEqual(
            settings_suggestion((), {}, None, None),
            "Correct the options named above, then rerun the command.",
        )


class MissingToolchainTests(unittest.TestCase):
    """Tests that a missing TeX toolchain is reported once, with installation steps."""

    def test_missing_tex_is_reported_once_with_installation_steps(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "project"
            source.mkdir()
            (source / "main.tex").write_text(
                "\\documentclass{article}\n\\begin{document}\nText.\n\\end{document}\n"
            )
            unavailable = BuildResult(
                False,
                findings=[
                    Finding(
                        "build.execution_unavailable",
                        "Required tool is unavailable: latexmk. Install it explicitly.",
                        severity="error",
                        status="inconclusive",
                        details={"tool": "latexmk"},
                    )
                ],
            )

            async def job_without_toolchain(request, progress=None, report=None):
                return await run_job(
                    request, progress, report, backends=controlled_backends(build=unavailable)
                )

            with (
                patch("latexprep.cli.app.run_job", new=job_without_toolchain),
                patch("latexprep.runtime.toolchain_help.shutil.which", return_value=None),
            ):
                result = CliRunner().invoke(cli, ["check", str(source), "--json", "--quiet"])
        # Fledge could not check the paper: exit code 4, not a paper that needs a fix.
        self.assertEqual(result.exit_code, 4, result.output)
        self.assertEqual(json.loads(result.stdout)["outcome"], "error")
        report = json.loads(result.stdout)
        rules = [finding["rule"] for finding in report["findings"]]
        self.assertNotIn("build.baseline", rules)
        # The missing toolchain already explains why no TeX version was recorded.
        self.assertNotIn("build.tex_distribution", rules)
        [finding] = [
            item for item in report["findings"] if item["rule"] == "build.execution_unavailable"
        ]
        self.assertIn("latexmk and pdflatex were not found", finding["message"])
        self.assertEqual(finding["details"]["missing_tools"], ["latexmk", "pdflatex"])
        self.assertIn("nicolasschuler.github.io/fledge/installation.html", finding["next_step"])
        self.assertIn("fledge inspect", finding["next_step"])
        self.assertIn("basictex" if sys.platform == "darwin" else "TeX Live", finding["next_step"])


class ReportDeliveryTests(ProjectTestCase):
    """Exercise the redaction and rendering boundary through the real CLI and job."""

    def setUp(self) -> None:
        """Write an inspectable project and an offline configuration with a synthetic secret."""
        super().setUp()
        self.source = self.root / "project"
        single_file_project(self.source, body="TODO review the results.")
        self.credential = "SyntheticCredentialValue_1234"
        self.config = self.write(
            "settings.toml",
            "[online_checks]\n"
            f'online_replication_urls = ["https://example.org/?token={self.credential}"]\n',
        )

    def inspect(self, *arguments: str):
        """Run a quiet inspection using the fixture config and the supplied report options."""
        return CliRunner().invoke(
            cli, ["inspect", str(self.source), "--config", str(self.config), "--quiet", *arguments]
        )

    def test_stdout_only_redacts_once_and_encodes_json_only_if_requested(self):
        for output_format in ("terminal", "compact", "html", "ci", "json"):
            with (
                self.subTest(output_format=output_format),
                patch("latexprep.core.report.redact_data", wraps=redact_data) as redaction,
                patch("latexprep.core.report.redacted_dict", wraps=redacted_dict) as encode,
            ):
                result = self.inspect("--output-format", output_format)
                self.assertEqual(result.exit_code, 1, result.output)
                self.assertIn("TEX001", result.stdout)
                self.assertNotIn(self.credential, result.output)
                self.assertEqual(redaction.call_count, 1)
                self.assertEqual(encode.call_count, int(output_format == "json"))

    def test_saved_and_printed_json_reuse_one_encoding_of_the_public_report(self):
        saved = self.root / "report.json"
        with (
            patch("latexprep.core.report.redact_data", wraps=redact_data) as redaction,
            patch("latexprep.core.report.redacted_dict", wraps=redacted_dict) as encode,
        ):
            result = self.inspect("--json", "--json-report", str(saved))
        self.assertEqual(result.exit_code, 1, result.output)
        self.assertEqual(saved.read_bytes(), result.stdout_bytes)
        self.assertNotIn(self.credential, result.output)
        self.assertIn("[REDACTED]", result.stdout)
        self.assertEqual(redaction.call_count, 1)
        self.assertEqual(encode.call_count, 1)

    def test_failed_sidecar_writes_redact_new_findings_with_the_original_context(self):
        for failed_format, output_format, encodings in (
            ("html", "json", 1),
            ("json", "json", 2),
            ("json", "html", 1),
        ):
            with self.subTest(failed_format=failed_format, output_format=output_format):
                stem = f"{failed_format}-{output_format}"
                html = self.root / f"{stem}.html"
                saved = self.root / f"{stem}.json"
                failed = html if failed_format == "html" else saved

                def write_or_fail(destination, text, *, fail_at=failed, **options):
                    """Fail just the selected write, echoing a bare credential and a local path."""
                    if destination == fail_at:
                        raise OSError(f"disk full: {self.credential} at {self.root}/private.log")
                    write_report_text(destination, text, **options)

                with (
                    patch(
                        "latexprep.cli.report_files.write_report_text", side_effect=write_or_fail
                    ),
                    patch("latexprep.core.report.redact_data", wraps=redact_data) as redaction,
                    patch("latexprep.core.report.redacted_dict", wraps=redacted_dict) as encode,
                ):
                    result = self.inspect(
                        "--output-format",
                        output_format,
                        "--html-report",
                        str(html),
                        "--json-report",
                        str(saved),
                    )
                self.assertEqual(result.exit_code, 4, result.output)
                self.assertIn("disk full: [REDACTED]", result.stdout)
                self.assertNotIn(self.credential, result.output)
                self.assertNotIn(f"{self.root}/private.log", result.output)
                self.assertFalse(failed.exists())
                if failed_format == "html":
                    self.assertEqual(saved.read_bytes(), result.stdout_bytes)
                else:
                    self.assertNotIn("disk full", html.read_text())
                self.assertEqual(redaction.call_count, 2)
                self.assertEqual(encode.call_count, encodings)

    def test_failed_and_cancelled_jobs_redact_partial_evidence_before_delivery(self):
        for failure, outcome in (
            (OSError("disk full"), "error"),
            (asyncio.CancelledError(), "cancelled"),
        ):
            with self.subTest(outcome=outcome):

                async def fail_with_partial_report(_context, report, error=failure):
                    """Collect a finding before the job fails or is cancelled."""
                    report.findings.append(
                        Finding("source.edit_marker", f"Review {self.credential}")
                    )
                    raise error

                with (
                    patch(
                        "latexprep.workflow.job_runner._run_command", new=fail_with_partial_report
                    ),
                    patch("latexprep.core.report.redact_data", wraps=redact_data) as redaction,
                ):
                    result = self.inspect("--json")
                self.assertEqual(result.exit_code, exit_code_for(Outcome(outcome)), result.output)
                self.assertEqual(json.loads(result.stdout)["outcome"], outcome)
                self.assertIn("Review [REDACTED]", result.stdout)
                self.assertNotIn(self.credential, result.output)
                self.assertEqual(redaction.call_count, 1)

    def test_redaction_failure_outputs_only_the_withheld_report(self):
        saved = self.root / "withheld.json"
        with patch("latexprep.core.report.redact_data", return_value="over budget") as redaction:
            result = self.inspect("--json", "--json-report", str(saved))
        self.assertEqual(result.exit_code, 4, result.output)
        self.assertEqual(saved.read_bytes(), result.stdout_bytes)
        report = json.loads(result.stdout)
        self.assertEqual(report["scope"], "report sanitization")
        self.assertEqual(report["settings"], {})
        self.assertEqual([item["rule"] for item in report["findings"]], ["report.redaction_limit"])
        self.assertNotIn(self.credential, result.output)
        self.assertEqual(redaction.call_count, 1)


class UnexpectedFailureTests(ProjectTestCase):
    """A defect ends with the error exit code, never with a pass or an advisory code."""

    def setUp(self):
        """Write a project whose ``main.tex`` holds a TODO marker."""
        super().setUp()
        self.source = self.root / "project"
        self.source.mkdir()
        (self.source / "main.tex").write_text(
            "\\documentclass{article}\n\\begin{document}\nTODO finish this.\n\\end{document}\n"
        )

    def run_main(self, *arguments: str) -> tuple[int, str, str]:
        """Run ``main`` with ``arguments`` and capture its output.

        Returns:
            The exit code, the standard output and the standard error.
        """
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = main(list(arguments))
        return code, out.getvalue(), err.getvalue()

    def inspect_json(self, *extra: str) -> tuple[int, dict, str]:
        """Run ``inspect --json --quiet`` on the project and parse its report.

        Args:
            *extra: Further command-line arguments.

        Returns:
            The exit code, the parsed JSON report and the standard error.
        """
        code, out, err = self.run_main("inspect", str(self.source), "--json", "--quiet", *extra)
        return code, json.loads(out), err

    def test_crash_in_the_job_exits_70_and_keeps_the_error_type_and_frames(self):
        with patch("latexprep.cli.app.run_job", new=AsyncMock(side_effect=RuntimeError("defect"))):
            code, report, err = self.inspect_json()
        self.assertEqual(code, 70)
        self.assertEqual(report["outcome"], "internal_error")
        self.assertEqual(err, "")
        [finding] = [item for item in report["findings"] if item["rule"] == "execution.internal"]
        self.assertEqual(finding["details"]["error_type"], "RuntimeError")
        frames = finding["details"]["frames"]
        self.assertTrue(frames)
        # file name, line and function; never a directory.
        for frame in frames:
            self.assertRegex(frame, r"^[\w.-]+\.py:\d+ in \S+$")
        self.assertIn("--debug", finding["next_step"])

    def test_internal_error_is_not_labelled_as_request_validation(self):
        with patch("latexprep.cli.app.run_job", new=AsyncMock(side_effect=KeyError("defect"))):
            _, report, _ = self.inspect_json()
        self.assertEqual(report["scope"], "run did not finish")
        self.assertNotIn("execution.request", {item["rule"] for item in report["findings"]})

    def test_value_error_from_the_job_is_a_defect_not_a_request_error(self):
        with patch("latexprep.cli.app.run_job", new=AsyncMock(side_effect=ValueError("bad value"))):
            code, report, _ = self.inspect_json()
        self.assertEqual(code, 70)
        rules = {item["rule"] for item in report["findings"]}
        self.assertIn("execution.internal", rules)
        self.assertNotIn("execution.request", rules)

    def test_an_input_output_error_before_the_job_starts_is_a_request_error(self):
        with patch(
            "latexprep.cli.command_settings.resolve_config_path",
            side_effect=OSError("unreadable"),
        ):
            code, report, _ = self.inspect_json()
        self.assertEqual(code, 4)
        self.assertEqual(report["scope"], "request validation")
        self.assertIn("execution.request", {item["rule"] for item in report["findings"]})

    def test_an_input_output_error_during_the_job_is_not_blamed_on_the_request(self):
        with patch("latexprep.cli.app.run_job", new=AsyncMock(side_effect=OSError("disk full"))):
            code, report, _ = self.inspect_json()
            _, terminal, _ = self.run_main("inspect", str(self.source), "--quiet")
        self.assertEqual(code, 4)
        self.assertEqual(report["outcome"], "error")
        self.assertEqual(report["scope"], "run did not finish")
        [finding] = [item for item in report["findings"] if item["rule"] == "execution.request"]
        self.assertIn("disk full", finding["message"])
        # The summary does not call it a rejected request.
        self.assertNotIn("Request error", terminal)

    def test_a_request_error_during_the_job_still_rejects_the_request(self):
        rejection = RequestError("The main file is not a document", "Name another file.")
        with patch("latexprep.cli.app.run_job", new=AsyncMock(side_effect=rejection)):
            _, report, _ = self.inspect_json()
        self.assertEqual(report["scope"], "request validation")

    def test_cancellation_is_consistent_for_interrupt_and_asyncio_cancellation(self):
        for failure in (KeyboardInterrupt(), asyncio.CancelledError()):
            with self.subTest(failure=type(failure).__name__):
                with patch("latexprep.cli.app.run_job", new=AsyncMock(side_effect=failure)):
                    code, report, _ = self.inspect_json()
                self.assertEqual(code, 130)
                self.assertEqual(report["outcome"], "cancelled")
                self.assertEqual(report["scope"], "run did not finish")

    def test_interrupt_after_installing_both_outputs_reports_the_committed_package(self):
        output, previews = self.root / "submission", self.root / "previews"
        for directory in (output, previews):
            self.write(f"{directory.name}/{publication_folders.OUTPUT_MARKER}", "Earlier output")
            self.write(f"{directory.name}/old.txt", directory.name)
        config = self.write("settings.toml", "[rendered_pdf_artwork]\ngrayscale_preview = true\n")

        async def verified(context, report):
            """Stand in for verification and supply a package and a workspace preview."""
            sources = context.work / "prepared"
            single_file_project(sources)
            archive = context.work / "submission.zip"
            with zipfile.ZipFile(archive, "w") as package:
                package.write(sources / "main.tex", "main.tex")
            pdf, preview = context.work / "built.pdf", context.work / "gray.png"
            pdf.write_bytes(b"PDF fixture")
            preview.write_bytes(b"new preview")
            report.findings.append(
                Finding(
                    "pdf.grayscale_preview",
                    "Generated",
                    severity="info",
                    status="passed",
                    details={"artifacts": [str(preview)]},
                )
            )
            report.outcome = Outcome.PASSED
            return VerifiedPackage(sources, archive, pdf)

        def interrupt_cleanup(staged):
            """Discard the first backup, then interrupt, as a user could during cleanup."""
            self.assertEqual(staged.destination, output)
            publication_folders.discard_previous(staged)
            raise KeyboardInterrupt("private interruption details")

        with (
            patch("latexprep.workflow.job_runner.run_document", new=verified),
            patch("latexprep.workflow.publication.discard_previous", new=interrupt_cleanup),
        ):
            code, out, err = self.run_main(
                "prepare",
                str(self.source),
                "--force",
                "--json",
                "--quiet",
                "--output",
                str(output),
                "--preview-output",
                str(previews),
                "--config",
                str(config),
            )
        self.assertEqual(code, 130, out + err)
        report = json.loads(out)
        self.assertEqual(report["outcome"], "cancelled")
        [cancelled] = [item for item in report["findings"] if item["rule"] == "execution.cancelled"]
        self.assertIn("the verified output was published", cancelled["message"])
        self.assertIn("Cleanup may be incomplete", cancelled["message"])
        self.assertNotIn("private interruption details", out + err)
        self.assertNotIn("execution.rollback", {item["rule"] for item in report["findings"]})
        self.assertEqual(report["artifacts"]["archive"], str(output / "submission.zip"))
        with zipfile.ZipFile(output / "submission.zip") as package:
            self.assertEqual(package.namelist(), ["main.tex"])
        self.assertEqual((previews / "page-0001.png").read_bytes(), b"new preview")
        self.assertFalse((output / "old.txt").exists())
        self.assertFalse((previews / "old.txt").exists())
        [backup_file] = self.root.glob(".fledge-staging-*/previous/old.txt")
        self.assertEqual(backup_file.read_text(), "previews")

    def test_interrupt_while_writing_the_report_says_whether_output_was_published(self):
        published = Report(
            "prepare",
            outcome=Outcome.PASSED,
            artifacts={"archive": str(self.root / "out/submission.zip")},
        )
        unpublished = Report("check", outcome=Outcome.PASSED)
        for report, expected, forbidden in (
            (published, "already published", "no verified output"),
            (unpublished, "no verified output was published", "already published"),
        ):
            with self.subTest(command=report.command):
                with (
                    patch("latexprep.cli.app.run_job", new=AsyncMock(return_value=report)),
                    patch("latexprep.cli.app.write_redacted_report", side_effect=KeyboardInterrupt),
                ):
                    code, out, err = self.run_main("inspect", str(self.source), "--quiet")
                self.assertEqual(code, 130)
                self.assertEqual(out, "")
                self.assertIn(expected, err)
                self.assertNotIn(forbidden, err)

    def test_crash_while_writing_the_report_exits_70_with_one_plain_line(self):
        with patch(
            "latexprep.cli.app.write_redacted_report", side_effect=RuntimeError("renderer defect")
        ):
            code, out, err = self.run_main("inspect", str(self.source), "--quiet")
        self.assertEqual(code, 70)
        self.assertEqual(out, "")
        self.assertEqual(len(err.strip().splitlines()), 1, err)
        self.assertIn("Internal error (RuntimeError) while writing the report", err)
        self.assertNotIn("Traceback", err)
        self.assertNotIn("renderer defect", err)

    def test_crash_while_saving_an_optional_report_file_is_recorded_in_the_report(self):
        html = self.root / "report.html"
        with patch(
            "latexprep.cli.report_formats.render_redacted_html",
            side_effect=RuntimeError("html defect"),
        ):
            code, report, _ = self.inspect_json("--html-report", str(html))
        self.assertEqual(code, 70)
        self.assertEqual(report["outcome"], "internal_error")
        self.assertIn("execution.internal", {item["rule"] for item in report["findings"]})

    def test_clashing_report_destinations_are_rejected_and_nothing_is_written(self):
        shared = self.root / "report.out"
        bundle = self.root / "bundle"
        for flags in (
            ["--json-report", str(shared), "--html-report", str(shared)],
            ["--json-report", str(shared), "--diagnostics", str(shared)],
            ["--html-report", str(shared), "--diagnostics", str(shared)],
            ["--json-report", str(bundle), "--html-report", str(bundle)],
        ):
            with self.subTest(flags=flags):
                code, report, _ = self.inspect_json(*flags)
                self.assertEqual(code, 4)
                self.assertEqual(report["outcome"], "error")
                self.assertIn("must be distinct", report["findings"][0]["message"])
                self.assertFalse(shared.exists())
                self.assertFalse(bundle.exists())

    def test_debug_flag_and_environment_variable_print_the_traceback_to_stderr(self):
        for environment, flags in (({"FLEDGE_DEBUG": "1"}, []), ({}, ["--debug"])):
            with self.subTest(environment=environment, flags=flags):
                with (
                    patch.dict(os.environ, environment),
                    patch(
                        "latexprep.cli.app.write_redacted_report",
                        side_effect=RuntimeError("renderer defect"),
                    ),
                ):
                    code, _, err = self.run_main("inspect", str(self.source), "--quiet", *flags)
                self.assertEqual(code, 70)
                self.assertIn("Traceback", err)
                self.assertIn("renderer defect", err)

    def test_debug_traceback_hides_home_paths_credentials_and_terminal_escapes(self):
        home = Path.home().resolve()
        message = f"cannot read {home}/papers/main.tex via https://x.example/a?token=SECRET\x1b[31m"
        with patch("latexprep.cli.app.write_redacted_report", side_effect=RuntimeError(message)):
            code, _, err = self.run_main("inspect", str(self.source), "--quiet", "--debug")
        self.assertEqual(code, 70)
        self.assertIn("Traceback", err)
        self.assertIn("RuntimeError: cannot read ~/papers/main.tex via", err)
        self.assertNotIn(str(home), err)
        self.assertNotIn("SECRET", err)
        self.assertNotIn("\x1b", err)

    def test_debug_traceback_keeps_stdout_a_clean_report(self):
        with patch("latexprep.cli.app.run_job", new=AsyncMock(side_effect=RuntimeError("defect"))):
            code, report, err = self.inspect_json("--debug")
        self.assertEqual(code, 70)
        self.assertEqual(report["outcome"], "internal_error")
        self.assertIn("Traceback", err)

    def test_a_defect_in_a_check_exits_70_and_debug_prints_its_traceback(self):
        crash = RuntimeError("check defect")
        with patch(
            "latexprep.workflow.document_tasks.check_bibliography_integrity", side_effect=crash
        ):
            quiet_code, quiet_report, quiet_err = self.inspect_json()
            code, report, err = self.inspect_json("--debug")
        for outcome_code, outcome_report in ((quiet_code, quiet_report), (code, report)):
            self.assertEqual(outcome_code, 70)
            self.assertEqual(outcome_report["outcome"], "internal_error")
            # The per-task finding and the other checks' results stay in the report.
            findings = outcome_report["findings"]
            tasks = [item for item in findings if item["rule"] == "execution.task"]
            self.assertEqual([item["details"]["task"] for item in tasks], ["bibliography checks"])
            self.assertIn("TEX001", {item["code"] for item in findings})
        self.assertEqual(quiet_err, "")
        self.assertIn("Traceback (most recent call last)", err)
        self.assertIn("RuntimeError: check defect", err)

    def test_an_expected_failure_in_a_check_could_not_check_and_prints_no_traceback(self):
        failure = OSError("the bibliography cannot be read")
        with patch(
            "latexprep.workflow.document_tasks.check_bibliography_integrity", side_effect=failure
        ):
            code, report, err = self.inspect_json("--debug")
        # An unreadable input means Fledge could not check, not that the paper needs a fix.
        self.assertEqual(code, 4)
        self.assertEqual(report["outcome"], "error")
        self.assertNotIn("Traceback", err)

    def test_commands_without_their_own_guard_exit_70_instead_of_status_1(self):
        (self.root / "empty").mkdir()
        cases = (
            ("rules", "latexprep.cli.app.print_rule_table", ["rules"]),
            (
                "init",
                "latexprep.cli.init_command.parse_settings_text",
                ["init", str(self.root / "empty")],
            ),
            (
                "submission-text",
                "latexprep.cli.submission_text_command.read_submission_text",
                ["submission-text", str(self.source)],
            ),
        )
        for name, target, arguments in cases:
            with self.subTest(command=name):
                with patch(target, side_effect=RuntimeError("defect")):
                    code, _, err = self.run_main(*arguments)
                self.assertEqual(code, 70)
                self.assertIn("Internal error (RuntimeError)", err)
                self.assertNotIn("Traceback", err)

    def test_a_defect_outside_every_command_exits_70(self):
        # The last boundary of main, beyond the guard of the command group.
        with patch.object(cli, "main", side_effect=RuntimeError("defect")):
            code, _, err = self.run_main("inspect")
        self.assertEqual(code, 70)
        self.assertIn("Internal error (RuntimeError)", err)

    def test_doctor_labels_an_input_output_error_by_whether_the_diagnostics_started(self):
        for target, scope in (
            ("latexprep.cli.doctor_command.load_settings", "request validation"),
            ("latexprep.cli.doctor_command.run_doctor", "run did not finish"),
        ):
            with self.subTest(target=target):
                with patch(target, side_effect=OSError("disk full")):
                    code, out, _ = self.run_main("doctor", "--json", "--quiet")
                self.assertEqual(code, 4)
                self.assertEqual(json.loads(out)["scope"], scope)

    def test_doctor_treats_value_error_as_a_defect_and_cancellation_like_other_commands(self):
        for failure, expected_code, expected_rule in (
            (ValueError("bad"), 70, "execution.internal"),
            (asyncio.CancelledError(), 130, "execution.cancelled"),
        ):
            with self.subTest(failure=type(failure).__name__):
                with patch("latexprep.cli.doctor_command.run_doctor", side_effect=failure):
                    code, out, _ = self.run_main("doctor", "--json", "--quiet")
                self.assertEqual(code, expected_code)
                report = json.loads(out)
                self.assertIn(expected_rule, {item["rule"] for item in report["findings"]})
                self.assertNotEqual(report["scope"], "request validation")

    def test_closed_output_pipe_keeps_the_verdict_and_prints_nothing(self):
        with patch("latexprep.cli.app.write_redacted_report", side_effect=BrokenPipeError):
            code, _, err = self.run_main("inspect", str(self.source), "--quiet")
        # The TODO marker is an advisory: exit code 1, not an error.
        self.assertEqual(code, 1)
        self.assertEqual(err, "")
        with patch("latexprep.cli.app.print_rule_table", side_effect=BrokenPipeError):
            code, _, err = self.run_main("rules")
        self.assertEqual((code, err), (0, ""))

    def test_missing_settings_file_says_it_does_not_exist_and_how_to_fix_it(self):
        missing = self.root / "missing.toml"
        code, report, _ = self.inspect_json("--config", str(missing))
        self.assertEqual(code, 4)
        [finding] = [item for item in report["findings"] if item["rule"] == "execution.request"]
        self.assertIn("does not exist", finding["message"])
        self.assertIn("missing.toml", finding["message"])
        self.assertNotIn("Errno", finding["message"])
        self.assertIn("--config", finding["next_step"])

    def test_report_write_failures_name_the_option_and_a_next_step(self):
        for option, directory in (("--html-report", "html"), ("--diagnostics", "bundle")):
            with self.subTest(option=option):
                destination = self.root / "no-such-folder" / directory
                with patch(
                    "latexprep.cli.report_files.validate_destination",
                    side_effect=lambda _source, path, _option, **_settings: path,
                ):
                    code, report, _ = self.inspect_json(option, str(destination))
                self.assertEqual(code, 4)
                [finding] = [item for item in report["findings"] if item["rule"] == "report.write"]
                self.assertIn(option, finding["message"])
                self.assertNotIn("Errno", finding["message"])
                self.assertIn(option, finding["next_step"])


if __name__ == "__main__":
    unittest.main()
