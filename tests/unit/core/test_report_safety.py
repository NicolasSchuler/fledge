"""Credentials must not escape through another report section or output format."""

from __future__ import annotations

import io
import json
import tempfile
import unittest
import zipfile
from copy import deepcopy
from dataclasses import FrozenInstanceError, asdict
from pathlib import Path
from unittest.mock import AsyncMock, patch

from click.testing import CliRunner

from latexprep.checks.online.checks import OnlineOptions
from latexprep.cli import CommandOptions, cli
from latexprep.cli.ci_annotations import render_ci_annotations
from latexprep.cli.compact_report import render_compact
from latexprep.cli.diagnostic_bundle import export_diagnostic_bundle
from latexprep.cli.finding_view import RenderOptions
from latexprep.cli.html_report import render_html
from latexprep.cli.terminal_report import render_terminal
from latexprep.core.findings import Finding
from latexprep.core.options.pdf_artwork_options import PdfArtworkOptions
from latexprep.core.redaction import redact_data
from latexprep.core.report import Change, ChangeKind, Outcome, RedactedReport, Report
from latexprep.core.resource_budget import Lease, ResourceClass
from latexprep.core.settings import Settings
from latexprep.transforms.source_transform import SourceTransformOptions
from latexprep.workflow.job_context import JobCommand, JobRequest
from latexprep.workflow.job_runner import run_job
from tests.support import (
    ProjectTestCase,
    build_with_loaded_class,
    controlled_backends,
    single_file_project,
)


class ReportSafetyTests(unittest.TestCase):
    """A credential stays redacted across the sections and output formats of a report."""

    def report(self):
        """Return a synthetic credential and a report that carries it in several sections.

        The credential appears in a configured URL, in finding details, a message and a
        suggestion, in the diff of a change and in the tool records.

        Returns:
            The credential and the report.
        """
        credential = "SyntheticCredentialValue_1234"
        return credential, Report(
            "check",
            outcome=Outcome.PASSED_WITH_ADVISORIES,
            scope="fixture",
            settings={
                "online_checks": {
                    "online_replication_urls": (
                        "https://example.org/artifact?access_token=" + credential,
                    )
                }
            },
            findings=[
                Finding(
                    "pdf.metadata",
                    "Metadata inventory",
                    severity="info",
                    status="passed",
                    details={"Title": credential},
                ),
                Finding(
                    "source.edit_marker",
                    "Review " + credential,
                    path="main.tex",
                    suggestion="Remove " + credential,
                ),
            ],
            changes=[
                Change("main.tex", kind=ChangeKind.FORMAT, reason="Layout", diff="-" + credential)
            ],
            tools={"diagnostic": credential},
        )

    def test_json_rich_and_compact_redact_repeated_credential_values(self):
        credential, report = self.report()
        for rendered in (
            json.dumps(report.to_dict()),
            render_terminal(report, options=RenderOptions(show_diff=True, show_passed=True)),
            render_compact(report, options=RenderOptions(show_passed=True)),
        ):
            self.assertNotIn(credential, rendered)
            self.assertIn("REDACTED", rendered)
            self.assertIn("TEX001", rendered)
        self.assertEqual(report.findings[0].details["Title"], credential)
        self.assertNotIn(credential, str(report.redacted_copy()))

    def test_cli_stdout_and_saved_report_use_the_same_sanitized_evidence(self):
        credential, report = self.report()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "input"
            source.mkdir()
            for output_format in ("terminal", "compact", "json"):
                destination = root / (output_format + ".json")
                with patch(
                    "latexprep.cli.app.run_job", new=AsyncMock(return_value=report.redacted_copy())
                ):
                    response = CliRunner().invoke(
                        cli,
                        [
                            "inspect",
                            str(source),
                            "--output-format",
                            output_format,
                            "--quiet",
                            "--report",
                            str(destination),
                            "--show-passed",
                        ],
                    )
                self.assertEqual(response.exit_code, 1, response.output)
                self.assertNotIn(credential, response.output)
                self.assertNotIn(credential, destination.read_text())
                self.assertEqual(
                    json.loads(destination.read_text())["outcome"], "passed_with_advisories"
                )

    def test_redaction_limits_do_not_fall_back_to_raw_report_details(self):
        _, report = self.report()
        with patch("latexprep.core.report.redact_data", return_value="redaction budget reached"):
            result = report.to_dict()
        self.assertEqual(result["outcome"], "error")
        self.assertEqual(result["settings"], {})
        self.assertEqual(result["tools"], {})
        findings = result["findings"]
        assert isinstance(findings, list)
        self.assertEqual(findings[0]["rule"], "report.redaction_limit")

    def test_common_credential_text_never_corrupts_operational_status_or_check_codes(self):
        report = Report(
            "check",
            outcome=Outcome.PASSED_WITH_ADVISORIES,
            scope="fixture",
            settings={"password": "passed"},
            findings=[
                Finding("pdf.metadata_agreement", "passed", severity="info", status="passed")
            ],
        )
        result = report.to_dict()
        findings = result["findings"]
        settings = result["settings"]
        assert isinstance(findings, list) and isinstance(settings, dict)
        self.assertEqual(result["outcome"], "passed_with_advisories")
        self.assertEqual(findings[0]["code"], "PDF207")
        self.assertEqual(findings[0]["status"], "passed")
        self.assertEqual(settings["password"], "[REDACTED]")
        self.assertEqual(findings[0]["message"], "[REDACTED]")
        # If a credential collides with schema keys, return a safe error report.
        with patch("latexprep.core.report.redact_data", return_value={"[REDACTED]": []}):
            fallback = report.to_dict()
        self.assertEqual(fallback["outcome"], "error")

    def test_nested_stage_key_collision_returns_a_safe_error_report(self):
        report = Report(
            "prepare",
            outcome=Outcome.PASSED,
            scope="fixture",
            settings={"password": "name"},
            stages=[{"name": "baseline", "status": "succeeded"}],
        )
        public = report.to_dict()
        findings = public["findings"]
        assert isinstance(findings, list)
        self.assertEqual(public["outcome"], "error")
        self.assertEqual(public["stages"], [])
        self.assertIn("raw details were withheld", findings[0]["message"])
        self.assertIn("report.redaction_limit", render_compact(report))

    def test_artifact_names_and_stage_controls_survive_credentials_in_a_diff(self):
        diff = "-% password=archive\n-% token=succeeded\n-% secret=baseline\n-% pwd=pdf\n"
        report = Report(
            "prepare",
            outcome=Outcome.PASSED,
            changes=[Change("main.tex", kind=ChangeKind.REWRITE, reason="Layout", diff=diff)],
            stages=[{"name": "baseline", "status": "succeeded", "command": ["succeeded"]}],
            artifacts={"archive": "out/submission.zip", "pdf": "out/manuscript.pdf"},
        )
        public = report.redacted_copy()
        self.assertEqual(public.outcome, Outcome.PASSED)
        self.assertTrue(public.submission_written)
        self.assertEqual(
            public.artifacts, {"archive": "out/submission.zip", "pdf": "out/manuscript.[REDACTED]"}
        )
        self.assertEqual(public.stages[0]["status"], "succeeded")
        self.assertEqual(public.stages[0]["name"], "baseline")
        self.assertEqual(public.stages[0]["command"], ["[REDACTED]"])
        self.assertEqual(str(public.changes[0].diff).count("[REDACTED]"), 4)

    def test_document_names_in_artifact_keys_and_free_form_stage_names_stay_redacted(self):
        report = Report(
            "prepare",
            outcome=Outcome.PASSED,
            settings={"password": "unpublishedName", "token": "archive"},
            stages=[{"name": "unpublishedName", "status": "succeeded"}],
            artifacts={"unpublishedName.archive": "out/unpublishedName/submission.zip"},
        )
        public = report.redacted_copy()
        self.assertTrue(public.submission_written)
        self.assertEqual(public.artifacts, {"[REDACTED].archive": "out/[REDACTED]/submission.zip"})
        self.assertNotIn("unpublishedName", public.to_json())

    def test_artifact_kind_never_reconstructs_a_secret_spanning_the_document_and_kind(self):
        report = Report(
            "prepare",
            outcome=Outcome.PASSED,
            settings={"password": "unpublishedName.archive"},
            artifacts={"unpublishedName.archive": "out/submission.zip"},
        )
        public = report.redacted_copy()
        self.assertEqual(public.artifacts, {"[REDACTED].archive": "out/submission.zip"})
        self.assertNotIn("unpublishedName.archive", public.to_json())

    def test_sanitized_artifact_name_collision_withholds_the_report(self):
        report = Report(
            "prepare",
            outcome=Outcome.PASSED,
            settings={"password": "firstDocument", "token": "secondDocument"},
            artifacts={"firstDocument.archive": "one.zip", "secondDocument.archive": "two.zip"},
        )
        public = report.redacted_copy()
        self.assertEqual(public.outcome, Outcome.ERROR)
        self.assertEqual(public.artifacts, {})
        self.assertNotIn("Document.archive", public.to_json())


class OrdinaryWordTests(ProjectTestCase):
    """Words of the manuscript that a check lists under a detail key are not secrets."""

    def test_title_words_of_the_capitalization_check_stay_visible_under_camera_ready(self):
        # BIB107 lists the words of a title under the detail key ``tokens``, whose name
        # ends like a credential's; "PDF" was then replaced everywhere in the report.
        project = self.write_project(
            {
                "main.tex": "\\documentclass{article}\n\\begin{document}\nText \\cite{k1}.\n"
                "\\bibliographystyle{plain}\n\\bibliography{refs}\n\\end{document}\n",
                "refs.bib": "@article{k1,\n  author = {A. Author},\n"
                "  title = {Fast PDF parsing},\n  journal = {J},\n  year = {2020}\n}\n",
            }
        )
        outputs = {}
        for output_format in ("terminal", "json"):
            response = CliRunner().invoke(
                cli,
                [
                    "inspect",
                    str(project),
                    "--preset",
                    "camera-ready",
                    "--quiet",
                    "--output-format",
                    output_format,
                ],
            )
            self.assertNotIn("REDACTED", response.output, output_format)
            outputs[output_format] = response.output
        self.assertIn("PDF checks not run", " ".join(outputs["terminal"].split()))
        [finding] = [
            item for item in json.loads(outputs["json"])["findings"] if item["code"] == "BIB107"
        ]
        self.assertEqual(finding["details"]["tokens"], ["PDF"])


class WithheldReportTests(unittest.TestCase):
    """A withheld report says whether it was too large or sanitizing failed, never why in detail."""

    def report(self) -> Report:
        """Return a passed ``check`` report without findings."""
        return Report("check", outcome=Outcome.PASSED, scope="fixture")

    def test_oversized_report_records_the_redaction_limit(self):
        with patch("latexprep.core.report.redact_data", return_value="redaction budget reached"):
            result = self.report().to_dict()
        findings = result["findings"]
        assert isinstance(findings, list)
        [finding] = findings
        self.assertEqual(finding["details"], {"cause": "redaction_limit"})
        self.assertIn("within redaction limits", finding["message"])

    def test_structural_failure_records_only_the_error_type(self):
        with patch("latexprep.core.report.redact_data", return_value={"[REDACTED]": []}):
            result = self.report().to_dict()
        findings = result["findings"]
        assert isinstance(findings, list)
        [finding] = findings
        self.assertEqual(finding["details"], {"cause": "KeyError"})
        self.assertIn("cause: KeyError", finding["message"])
        self.assertNotIn("within redaction limits", finding["message"])

    def test_withheld_report_keeps_the_command_so_it_matches_the_schema(self):
        with patch("latexprep.core.report.redact_data", return_value="redaction budget reached"):
            self.assertEqual(self.report().to_dict()["command"], "check")


class LocalPathTests(unittest.TestCase):
    """Shared reports do not reveal the user name or the directory layout of a machine."""

    def setUp(self):
        """Build a report that names paths below the home and the temporary directories."""
        self.home = str(Path.home().resolve())
        self.temporary = str(Path(tempfile.gettempdir()).resolve())
        self.report = Report(
            "check",
            outcome=Outcome.PASSED_WITH_ADVISORIES,
            scope="fixture",
            settings={"reference_pdf": f"{self.home}/paper/reference.pdf"},
            tools={"latexmk": {"executable": f"{self.home}/.local/bin/latexmk"}},
            findings=[
                Finding(
                    "source.edit_marker",
                    f"Cannot read {self.home}/paper/extra.tex and {self.temporary}/scratch/a.log",
                    path="main.tex",
                    suggestion=f"Copy {self.home}/paper/fledge.toml",
                )
            ],
            artifacts={"report": f"{self.home}/out/report.json"},
            execution={"config_path": f"{self.home}/paper/fledge.toml"},
        )

    def test_json_shows_home_and_temporary_directories_generically(self):
        result = self.report.to_dict()
        execution = result["execution"]
        settings = result["settings"]
        tools = result["tools"]
        findings = result["findings"]
        assert (
            isinstance(execution, dict)
            and isinstance(settings, dict)
            and isinstance(tools, dict)
            and isinstance(findings, list)
        )
        self.assertEqual(execution["config_path"], "~/paper/fledge.toml")
        self.assertEqual(settings["reference_pdf"], "~/paper/reference.pdf")
        self.assertEqual(tools["latexmk"]["executable"], "~/.local/bin/latexmk")
        [finding] = findings
        self.assertEqual(
            finding["message"], "Cannot read ~/paper/extra.tex and <tmp>/scratch/a.log"
        )
        self.assertEqual(finding["next_step"], "Copy ~/paper/fledge.toml")
        self.assertEqual(finding["path"], "main.tex")

    def test_published_artifact_paths_keep_their_location(self):
        self.assertEqual(
            self.report.to_dict()["artifacts"], {"report": f"{self.home}/out/report.json"}
        )
        self.assertEqual(
            self.report.redacted_copy().artifacts, {"report": f"{self.home}/out/report.json"}
        )

    def test_every_other_output_format_is_scrubbed(self):
        outputs = {
            "terminal": render_terminal(self.report, options=RenderOptions(show_passed=True)),
            "compact": render_compact(self.report),
            "html": render_html(self.report),
            "ci": render_ci_annotations(self.report),
        }
        for name, text in outputs.items():
            with self.subTest(format=name):
                self.assertNotIn(f"{self.home}/paper", text)
                self.assertNotIn(f"{self.home}/.local", text)
                self.assertNotIn(self.temporary, text)
                self.assertIn("~/paper", text)

    def test_diagnostic_bundle_is_scrubbed(self):
        with tempfile.TemporaryDirectory() as directory:
            destination = Path(directory) / "bundle.zip"
            export_diagnostic_bundle(self.report, destination)
            with zipfile.ZipFile(io.BytesIO(destination.read_bytes())) as archive:
                for name in ("report.json", "report.html"):
                    with self.subTest(entry=name):
                        text = archive.read(name).decode("utf-8")
                        self.assertNotIn(f"{self.home}/paper", text)
                        self.assertNotIn(f"{self.home}/.local", text)
                        self.assertIn("~/paper/fledge.toml", text)


class ReportPublicationSafetyTests(unittest.IsolatedAsyncioTestCase):
    """How a job sanitizes its report, and what it publishes when sanitizing refuses."""

    async def test_artifact_path_redaction_failure_blocks_before_creating_output(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            source = root / "input"
            single_file_project(source)
            output = root / "out?token=findings&"
            backends = controlled_backends(build=build_with_loaded_class)
            report = await run_job(
                JobRequest(JobCommand.PREPARE, source, Settings(), output), backends=backends
            )
            self.assertEqual(report.outcome, "error")
            self.assertFalse(output.exists())
            self.assertEqual(report.artifacts, {})
            self.assertTrue((source / "main.tex").exists())
            self.assertIn("report.redaction_limit", {item.rule for item in report.findings})

    async def test_redaction_refusal_leaves_no_references_to_unpublished_previews(self):
        async def measured(_pdf, _root, _main, work, *_args, **_options):
            work.mkdir(parents=True)
            preview = work / "gray.png"
            preview.write_bytes(b"PNG fixture")
            return [
                Finding(
                    "pdf.grayscale_preview",
                    "Generated",
                    severity="info",
                    status="passed",
                    details={"artifacts": [str(preview)]},
                )
            ]

        settings = Settings(rendered_pdf_artwork=PdfArtworkOptions(grayscale_preview=True))
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            source = root / "input"
            single_file_project(source)
            output = root / "out?token=findings&"
            backends = controlled_backends(build=build_with_loaded_class)
            with patch("latexprep.workflow.pdf_tasks.run_project_pdf_checks", side_effect=measured):
                report = await run_job(
                    JobRequest(
                        JobCommand.PREPARE,
                        source,
                        settings,
                        output,
                        preview_output=root / "previews",
                    ),
                    backends=backends,
                )
            self.assertFalse(output.exists())
            self.assertFalse((root / "previews").exists())
        self.assertEqual(report.outcome, "error")
        self.assertEqual(report.artifacts, {})
        previews = [item for item in report.findings if item.rule == "pdf.grayscale_preview"]
        self.assertTrue(previews)
        for item in previews:
            self.assertEqual(item.details["artifacts"], [])
            self.assertEqual(item.details["previews_exported"], 0)

    async def test_preview_only_publication_refuses_a_report_it_cannot_represent(self):
        async def measured(_pdf, _root, _main, work, *_args, **_options):
            work.mkdir(parents=True)
            preview = work / "gray.png"
            preview.write_bytes(b"PNG fixture")
            return [
                Finding(
                    "pdf.grayscale_preview",
                    "Generated",
                    severity="info",
                    status="passed",
                    details={"artifacts": [str(preview)]},
                )
            ]

        settings = Settings(rendered_pdf_artwork=PdfArtworkOptions(grayscale_preview=True))
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            source = root / "input"
            single_file_project(source)
            previews = root / "previews?token=findings&"
            backends = controlled_backends(build=build_with_loaded_class)
            with patch("latexprep.workflow.pdf_tasks.run_project_pdf_checks", side_effect=measured):
                report = await run_job(
                    JobRequest(JobCommand.CHECK, source, settings, preview_output=previews),
                    backends=backends,
                )
            self.assertFalse(previews.exists())
        self.assertEqual(report.outcome, "error")
        self.assertEqual(report.artifacts, {})
        self.assertIn("report.redaction_limit", {item.rule for item in report.findings})

    async def test_a_run_that_ended_in_a_defect_is_not_refused_as_unrepresentable(self):
        async def measured(_pdf, _root, _main, work, *_args, **_options):
            work.mkdir(parents=True)
            preview = work / "gray.png"
            preview.write_bytes(b"PNG fixture")
            return [
                Finding(
                    "pdf.grayscale_preview",
                    "Generated",
                    severity="info",
                    status="passed",
                    details={"artifacts": [str(preview)]},
                )
            ]

        def crash(_root, _main=None, **_options):
            raise KeyError("unexpected")

        settings = Settings(rendered_pdf_artwork=PdfArtworkOptions(grayscale_preview=True))
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            source = root / "input"
            single_file_project(source)
            previews = root / "previews"
            backends = controlled_backends(build=build_with_loaded_class)
            with (
                patch("latexprep.workflow.pdf_tasks.run_project_pdf_checks", side_effect=measured),
                patch(
                    "latexprep.workflow.source_tasks.check_bibliography_integrity",
                    side_effect=crash,
                ),
            ):
                report = await run_job(
                    JobRequest(JobCommand.CHECK, source, settings, preview_output=previews),
                    backends=backends,
                )
            published = json.loads((previews / "report.json").read_text(encoding="utf-8"))
            self.assertTrue((previews / "page-0001.png").is_file())
        # The internal-error outcome is the defect's; the report was represented safely.
        self.assertEqual(report.outcome, "internal_error")
        self.assertEqual(published["outcome"], "internal_error")
        self.assertNotIn("report.redaction_limit", {item.rule for item in report.findings})

    async def test_a_job_without_publication_sanitizes_its_report_once(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "input"
            single_file_project(source)
            backends = controlled_backends(build=build_with_loaded_class)
            with patch.object(Report, "redacted_copy", autospec=True) as sanitize:
                sanitize.side_effect = lambda report: report
                await run_job(JobRequest(JobCommand.INSPECT, source, Settings()), backends=backends)
        self.assertEqual(sanitize.call_count, 1)

    async def test_api_and_published_report_redact_configured_urls(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            source = root / "input"
            single_file_project(source)
            credential = "SyntheticCredentialValue_1234"
            settings = Settings(
                online_checks=OnlineOptions(
                    online_replication_urls=("https://example.org/?token=" + credential,),
                )
            )
            backends = controlled_backends(build=build_with_loaded_class)
            report = await run_job(
                JobRequest(JobCommand.PREPARE, source, settings, root / "out"), backends=backends
            )
            self.assertEqual(report.outcome, "passed", report.to_dict())
            self.assertNotIn(credential, str(report.settings))
            self.assertNotIn(credential, (root / "out/report.json").read_text())
            self.assertTrue((root / "out/submission.zip").is_file())

    async def test_secrets_in_project_sources_stay_hidden_in_every_format(self):
        # Removing comments puts the source lines into the diff of a change.
        secrets = ("QzR7vK2mX9pL4wT8", "Hk5Jd8Lq2Vn7Rx3c", "Pw9Xc4Lm7Qa2Zt6v", "MIIEvQIBADANBgkq")
        body = (
            "Text.\n"
            f"% token={secrets[0]}\n"
            f"% password: {secrets[1]}\n"
            f"% see https://reader:{secrets[2]}@example.org/data\n"
            "% -----BEGIN PRIVATE KEY-----\n"
            f"% {secrets[3]}hkiG9w0BAQEFAAS\n"
            "% -----END PRIVATE KEY-----\n"
        )
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            source = root / "input"
            single_file_project(source, body=body)
            settings = Settings(source_transforms=SourceTransformOptions(comment_policy="all"))
            backends = controlled_backends(build=build_with_loaded_class)
            report = await run_job(
                JobRequest(JobCommand.PREPARE, source, settings, root / "out"), backends=backends
            )
            saved = (root / "out/report.json").read_text()
        self.assertEqual(report.outcome, "passed", report.to_dict())
        options = RenderOptions(show_diff=True, show_passed=True)
        outputs = {
            "saved json": saved,
            "json": report.to_json(),
            "terminal": render_terminal(report, options=options),
            "compact": render_compact(report, options=options),
            "html": render_html(report),
            "ci": render_ci_annotations(report),
        }
        for name, text in outputs.items():
            with self.subTest(format=name):
                for secret in secrets:
                    self.assertNotIn(secret, text)
        [change] = report.changes
        assert change.diff is not None
        self.assertIn("REDACTED", change.diff)
        # The comment markers left in place are no part of the private key.
        self.assertIn("\n+%\n", change.diff)
        self.assertIn("\n Text.\n", change.diff)


class CoreImmutabilityTests(unittest.TestCase):
    """Frozen snapshots and defensive copies protect core records against accidental mutation."""

    def test_redacted_report_is_frozen_and_idempotent(self):
        report = Report("check", outcome=Outcome.PASSED, scope="fixture")
        public = report.redacted_copy()
        self.assertIsInstance(public, RedactedReport)
        self.assertIs(public.redacted_copy(), public)
        self.assertIsInstance(public.findings, tuple)
        self.assertIsInstance(public.changes, tuple)
        self.assertIsInstance(public.stages, tuple)
        self.assertIsInstance(public.package_contents, tuple)
        with self.assertRaises(FrozenInstanceError):
            public.outcome = Outcome.BLOCKED  # type: ignore[misc]

    def test_finding_details_copies_caller_mapping_into_plain_dict(self):
        caller_details = {"reason": "original"}
        finding = Finding("source.edit_marker", "Check", details=caller_details)
        caller_details["reason"] = "mutated"
        self.assertEqual(finding.details["reason"], "original")
        self.assertIs(type(finding.details), dict)

    def test_lease_and_command_options_are_frozen(self):
        lease = Lease("build", 1, 128, ResourceClass.BUILD, None, 0.0)
        with self.assertRaises(FrozenInstanceError):
            lease.cpu = 2  # type: ignore[misc]
        options = CommandOptions(command=JobCommand.INSPECT, source=Path())
        with self.assertRaises(FrozenInstanceError):
            options.quiet = True  # type: ignore[misc]

    def test_mutating_redacted_to_dict_never_mutates_snapshot_or_later_json(self):
        report = Report(
            "check",
            outcome=Outcome.PASSED,
            scope="fixture",
            tools={"pdflatex": {"version": "3.14"}},
            stages=[{"name": "baseline", "status": "succeeded"}],
            findings=[Finding("source.edit_marker", "Check", details={"marker": "TODO"})],
        )
        public = report.redacted_copy()
        payload = public.to_dict()
        stages = payload["stages"]
        assert isinstance(stages, list)
        stages[0]["name"] = "SECRET_TOKEN=leaked"
        tools = payload["tools"]
        assert isinstance(tools, dict)
        pdflatex = tools["pdflatex"]
        assert isinstance(pdflatex, dict)
        pdflatex["version"] = "SECRET_TOKEN=leaked"
        self.assertNotIn("SECRET_TOKEN=leaked", public.to_json())
        self.assertEqual(public.stages[0]["name"], "baseline")

    def test_nested_report_fields_cannot_inject_secrets_after_redaction(self):
        report = Report(
            "prepare",
            outcome=Outcome.PASSED,
            settings={"options": {"labels": ["published"]}},
            tools={"compiler": {"version": "1"}},
            execution={"notes": ["checked"]},
            artifacts={"archive": "submission.zip"},
            stages=[{"name": "baseline", "status": "succeeded", "command": ["latexmk"]}],
            findings=[
                Finding("source.edit_marker", "Check", details={"notes": [{"label": "public"}]})
            ],
        )
        public = report.redacted_copy()
        expected = public.to_json()
        secret = "password=InjectedCredential1234"
        with self.assertRaises(TypeError):
            public.execution["debug"] = secret
        with self.assertRaises(TypeError):
            public.artifacts.clear()
        with self.assertRaises(TypeError):
            public.stages[0]["name"] = secret
        with self.assertRaises(TypeError):
            public.stages[0]["command"].append(secret)
        compiler = public.tools["compiler"]
        options = public.settings["options"]
        notes = public.findings[0].details["notes"]
        assert isinstance(compiler, dict) and isinstance(options, dict) and isinstance(notes, list)
        with self.assertRaises(TypeError):
            compiler.update(version=secret)
        with self.assertRaises(TypeError):
            options["labels"][:] = [secret]
        with self.assertRaises(TypeError):
            notes[0]["label"] = secret
        with self.assertRaises(TypeError):
            notes += [secret]
        self.assertEqual(public.to_json(), expected)
        self.assertNotIn(secret, render_compact(public))
        payload = public.to_dict()
        findings = payload["findings"]
        assert isinstance(findings, list)
        findings[0]["details"]["notes"].append(secret)
        self.assertEqual(public.to_json(), expected)

    def test_snapshot_detaches_input_containers_and_remains_copyable(self):
        labels = ["visible"]
        details = {"labels": labels}
        finding = Finding("source.edit_marker", "Check", details=details)
        public = RedactedReport("check", settings={"nested": details}, findings=(finding,))
        labels.append("password=InjectedCredential1234")
        self.assertEqual(finding.details["labels"], labels)
        self.assertEqual(public.findings[0].details["labels"], ["visible"])
        self.assertEqual(public.settings, {"nested": {"labels": ["visible"]}})
        cloned = deepcopy(public)
        self.assertEqual(cloned.to_dict(), public.to_dict())
        with self.assertRaises(TypeError):
            cloned.settings.clear()
        self.assertEqual(redact_data(asdict(public))["settings"], public.settings)

    def test_legacy_dict_package_contents_and_fail_closed_redaction_guards(self):
        legacy = {
            "document": "main.tex",
            "status": "verified",
            "files": [
                {
                    "source": "main.tex",
                    "path": "main.tex",
                    "status": "included",
                    "reasons": ["main document"],
                    "size_bytes": 10,
                    "compressed_bytes": 8,
                }
            ],
            "archive_bytes": 100,
            "overhead_bytes": 92,
        }
        report = Report("prepare", outcome=Outcome.PASSED, package_contents=[legacy])  # type: ignore[list-item]
        public = report.redacted_copy()
        self.assertEqual(public.outcome, Outcome.PASSED)
        self.assertEqual(len(public.package_contents), 1)

        malformed = Report(
            "prepare",
            outcome=Outcome.PASSED,
            package_contents=[{"document": "main.tex"}],  # type: ignore[list-item]
        )
        withheld_malformed = malformed.redacted_copy()
        self.assertEqual(withheld_malformed.outcome, Outcome.ERROR)

        cyclic: dict[str, object] = {}
        cyclic["self"] = cyclic
        withheld_cyclic = Report("check", outcome=Outcome.PASSED, execution=cyclic).redacted_copy()
        self.assertEqual(withheld_cyclic.outcome, Outcome.ERROR)

        bad_stage = Report(
            "check",
            outcome=Outcome.PASSED,
            stages=[{"name": "baseline", "status": 123}],  # type: ignore[list-item]
        ).redacted_copy()
        self.assertEqual(bad_stage.outcome, Outcome.ERROR)

        # Non-ASCII decimal digits in preview.<digit> must not bypass redaction.
        secret_digit = "\u0661\u0662\u0663\u0664\u0665\u0666\u0667\u0668"
        non_ascii_preview = Report(
            "prepare",
            outcome=Outcome.PASSED,
            artifacts={f"preview.{secret_digit}": "out.png"},
            findings=[
                Finding("source.edit_marker", f"password=preview.{secret_digit}"),
            ],
        ).redacted_copy()
        self.assertNotIn(f"preview.{secret_digit}", non_ascii_preview.artifacts)

        # Direct RedactedReport construction coerces list changes/package_contents to tuples.
        direct = RedactedReport(
            "prepare",
            changes=[],  # type: ignore[arg-type]
            package_contents=[],  # type: ignore[arg-type]
        )
        self.assertIsInstance(direct.changes, tuple)
        self.assertIsInstance(direct.package_contents, tuple)
