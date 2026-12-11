"""Multiple-package release barriers and preservation controls exercise actual workflow."""

from __future__ import annotations

import asyncio
import tempfile
import unittest
import zipfile
from collections.abc import Awaitable, Callable
from dataclasses import replace
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from latexprep.build.build_result import BuildResult
from latexprep.checks.pdf.comparison import compare_pdfs
from latexprep.cli.compact_report import render_compact
from latexprep.cli.exit_codes import exit_code_for
from latexprep.core.check_selection import CheckSelection
from latexprep.core.defects import REPORT_DEFECT_SUGGESTION
from latexprep.core.errors import PreparationError, RequestError
from latexprep.core.findings import Finding
from latexprep.core.options.workflow_options import (
    ComparisonOptions,
    DocumentOptions,
    WorkflowOptions,
)
from latexprep.core.report import Outcome, RedactedReport, Report
from latexprep.core.settings import Settings
from latexprep.runtime.resource_monitor import ResourceMonitor
from latexprep.workflow.config_loader import load_settings
from latexprep.workflow.job_context import JobCommand, JobContext, JobRequest
from latexprep.workflow.job_runner import run_job
from latexprep.workflow.main_selection import main_selection_error
from latexprep.workflow.publication import VerifiedPackage
from latexprep.workflow.review_policy import ReportingOptions, ReviewRule
from latexprep.workflow.staging import stage_document
from tests.pdf_fakes import FakePdfRunner
from tests.support import (
    controlled_backends,
    fake_build,
    fake_build_result,
    minimal_project,
    passed_comparison,
    passed_inspection,
)


def supplement_failing_with(problem: Finding) -> Callable[..., Awaitable[BuildResult]]:
    """Return a build backend whose builds of ``extra.tex`` fail with ``problem``.

    Every other build succeeds as :func:`~tests.support.fake_build` does.
    """

    async def build(tree, main, work, engine, runner, **_options) -> BuildResult:
        """Fail the build of ``extra.tex`` with ``problem``; build anything else."""
        if main == "extra.tex":
            return fake_build_result(
                work, main, success=False, findings=[replace(problem, path=main)]
            )
        return await fake_build(tree, main, work, engine, runner)

    return build


class MultiDocumentTests(unittest.IsolatedAsyncioTestCase):
    """Multi-document jobs: own builds and archives, one release for all, and configuration."""

    async def asyncSetUp(self):
        """Create a project with two documents and the settings that configure both.

        ``paper`` builds ``main.tex`` and ``supplement`` builds ``extra.tex``, each from its
        own folder.
        """
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.base = Path(self.temporary.name)
        self.source = self.base / "input"
        minimal_project(self.source / "paper")
        minimal_project(self.source / "supplement", "extra.tex")
        self.settings = Settings(
            workflow=WorkflowOptions(
                documents=(
                    DocumentOptions("paper", "main.tex", "paper"),
                    DocumentOptions("supplement", "extra.tex", "supplement"),
                )
            )
        )

    async def test_progress_distinguishes_documents_and_preserves_string_callbacks(self):
        from latexprep.workflow import JobProgress

        events = []
        request = JobRequest(JobCommand.CHECK, self.source, self.settings)
        await run_job(request, JobProgress(events.append), backends=controlled_backends())
        builds = [event for event in events if event.build]
        self.assertEqual({event.document for event in builds}, {"paper", "supplement"})
        for document in ("paper", "supplement"):
            stages = [event for event in builds if event.document == document]
            self.assertEqual([event.kind for event in stages], ["started", "finished"])
            self.assertEqual(stages[0].stage, stages[1].stage)
            self.assertEqual(stages[1].status, "succeeded")
            self.assertGreaterEqual(stages[1].elapsed_seconds, 0)
        messages = []
        await run_job(request, messages.append, backends=controlled_backends())
        self.assertIn("paper: Starting baseline build", messages)
        self.assertTrue(
            any(s.startswith("supplement: baseline build: succeeded (") for s in messages)
        )

    async def test_every_document_rebuilds_own_archive_and_releases_together(self):
        visits = []

        async def observed(tree, main, work, engine, runner, **_options):
            visits.append((main, work.name, sorted(path.name for path in tree.iterdir())))
            return await fake_build(tree, main, work, engine, runner)

        backends = controlled_backends(build=observed)
        report = await run_job(
            JobRequest(JobCommand.PREPARE, self.source, self.settings, self.base / "out"),
            backends=backends,
        )
        self.assertEqual(report.outcome, "passed", report.to_dict())
        self.assertIn("archive rebuilds for 2 of 2", report.scope)
        # Each document builds its baseline and its archive; staging changed nothing, so the
        # transformed rebuild is skipped.
        self.assertEqual(len(visits), 4)
        for name, main in (("paper", "main.tex"), ("supplement", "extra.tex")):
            with zipfile.ZipFile(self.base / "out" / name / "submission.zip") as archive:
                self.assertEqual(archive.namelist(), [main])
            self.assertEqual(
                sum(visit[0] == main and visit[1] == "archive-build" for visit in visits), 1
            )
        self.assertTrue(
            any(item.code == "PKG301" and item.status == "passed" for item in report.findings)
        )
        self.assertTrue((self.base / "out/report.json").is_file())

    async def test_scope_reports_only_the_stages_that_completed(self):
        for command, dry_run in (
            (JobCommand.INSPECT, False),
            (JobCommand.CHECK, False),
            (JobCommand.PREPARE, True),
        ):
            with self.subTest(command=command):
                report = await run_job(
                    JobRequest(command, self.source, self.settings, dry_run=dry_run),
                    backends=controlled_backends(),
                )
                self.assertIn("source checks for 2 of 2", report.scope)
                self.assertIn("bibliography checks for 2 of 2", report.scope)
                self.assertNotIn("archive", report.scope)
                if command is JobCommand.INSPECT:
                    self.assertNotIn("build", report.scope)
                    self.assertNotIn("PDF", report.scope)
                else:
                    self.assertIn("baseline builds for 2 of 2", report.scope)
                    self.assertIn("PDF inspections for 2 of 2", report.scope)
                if dry_run:
                    self.assertIn("preparation plan", report.scope)

    async def test_interruption_retains_completed_and_partial_documents_in_configured_order(self):
        for stop in ("cancel", "deadline", "resource"):
            with self.subTest(stop=stop):
                report = await self._interrupt_documents(stop)
                self.assertFalse((self.base / stop).exists())
                self.assertEqual(report.artifacts, {})
                expected = Outcome.CANCELLED if stop == "cancel" else Outcome.ERROR
                self.assertEqual(report.outcome, expected)
                self.assertEqual(
                    [f.document for f in report.findings if f.rule == "build.test_evidence"],
                    ["supplement", "paper", "third"],
                )
                self.assertEqual(
                    [f.document for f in report.findings if f.rule == "build.test_cleanup"],
                    ["supplement", "third"],
                )
                rules = {item.rule for item in report.findings}
                self.assertEqual("execution.deadline" in rules, stop == "deadline")
                self.assertEqual("execution.resources" in rules, stop == "resource")
                self.assertNotIn("package.independent_documents", rules)

    async def _interrupt_documents(self, stop: str) -> Report | RedactedReport:
        """Return the report after stopping a job whose second document verified first."""
        settings = replace(
            self.settings,
            jobs=2,
            job_timeout_seconds=60,
            workflow=WorkflowOptions(
                documents=(
                    *reversed(self.settings.workflow.documents),
                    DocumentOptions("third", "main.tex", "paper"),
                    DocumentOptions("queued", "main.tex", "paper"),
                )
            ),
        )
        third_started, finish_third, storage_failure = (asyncio.Event() for _ in range(3))
        output = self.base / stop
        report = Report("prepare")
        timeout = asyncio.timeout
        deadline = timeout(None)
        admitted: list[str] = []
        thread_operation = JobContext.thread_operation

        async def record_admission(context, name, *args, **kwargs):
            """Record the attempt to start staging, even if the thread has not run yet."""
            admitted.append(name)
            return await thread_operation(context, name, *args, **kwargs)

        async def sample(monitor, scope):
            """On cue, make a worker ready to advance just as a resource failure is confirmed."""
            if stop == "resource" and asyncio.current_task() is scope.monitor:
                await storage_failure.wait()
                finish_third.set()
                monitor.fail_job("Job temporary storage exceeded 1024 bytes")

        run_document = partial(self._controlled_document, third_started, finish_third)
        with (
            patch("latexprep.workflow.multi_document.run_document", side_effect=run_document),
            patch.object(JobContext, "thread_operation", record_admission),
            patch.object(ResourceMonitor, "sample_job", sample),
            patch(
                "latexprep.workflow.job_execution.asyncio.timeout",
                side_effect=lambda delay: (
                    deadline if delay == settings.job_timeout_seconds else timeout(delay)
                ),
            ),
        ):
            task = asyncio.create_task(
                run_job(
                    JobRequest(JobCommand.PREPARE, self.source, settings, output), report=report
                )
            )
            try:
                await asyncio.wait_for(third_started.wait(), 5)
                if stop == "cancel":
                    task.cancel()
                    with self.assertRaises(asyncio.CancelledError):
                        await asyncio.wait_for(task, 5)
                else:
                    if stop == "deadline":
                        deadline.reschedule(asyncio.get_running_loop().time())
                    else:
                        storage_failure.set()
                    report = await asyncio.wait_for(task, 5)
            finally:
                if not task.done():
                    task.cancel()
                await asyncio.gather(task, return_exceptions=True)
        self.assertNotIn("select queued files", admitted)
        return report

    async def _controlled_document(
        self,
        third_started: asyncio.Event,
        finish_third: asyncio.Event,
        context: JobContext,
        child: Report,
    ) -> VerifiedPackage:
        """Verify paper at once; keep the other documents running for the test to stop."""
        name = context.request.document_name
        child.findings.append(Finding("build.test_evidence", "Started", severity="info"))
        if name != "paper":
            try:
                if name == "third":
                    third_started.set()
                    await finish_third.wait()
                else:
                    await asyncio.Event().wait()
            finally:
                self.assertTrue(context.work.is_dir())
                child.findings.append(Finding("build.test_cleanup", "Drained", severity="info"))
        child.outcome = Outcome.PASSED
        return VerifiedPackage(context.work, context.work / "archive", context.work / "pdf")

    async def test_global_and_document_review_rules_can_have_the_same_reason(self):
        settings = replace(
            self.settings,
            reporting=ReportingOptions(
                accepted_exceptions=(
                    ReviewRule("PDF001", "Approved extra page"),
                    ReviewRule("PDF001", "Approved extra page", document="paper"),
                )
            ),
        )
        page_policy = Finding("pdf.page_limit", "Too many pages", severity="error")
        report = await run_job(
            JobRequest(JobCommand.PREPARE, self.source, settings, self.base / "out"),
            backends=controlled_backends(inspect_pdf=[*passed_inspection(), page_policy]),
        )
        self.assertEqual(report.outcome, "accepted_exceptions", report.to_dict())
        self.assertTrue(report.submission_written)
        self.assertTrue((self.base / "out/paper/submission.zip").is_file())

    async def test_independent_build_problems_keep_their_own_outcomes_and_causes(self):
        async def fail(tree, main, work, engine, runner, **options):
            if main == "main.tex":
                rule, message = "build.timeout", "Stopped after 7 s."
            else:
                rule, message = "build.tex_error", "Undefined control sequence."
            return fake_build_result(
                work,
                main,
                success=False,
                findings=[Finding(rule, message, severity="error", path=main)],
            )

        report = await run_job(
            JobRequest(JobCommand.CHECK, self.source, self.settings),
            backends=controlled_backends(build=fail),
        )
        self.assertEqual(report.outcome, "blocked", report.to_dict())
        lines = render_compact(report).splitlines()
        paper = next(line for line in lines if "build.baseline error/inconclusive paper:" in line)
        supplement = next(
            line for line in lines if "build.baseline error/inconclusive supplement:" in line
        )
        self.assertIn("caused by: build.timeout main.tex", paper)
        self.assertIn("caused by: BLD009 extra.tex", supplement)

    async def test_combined_report_retains_each_document_suppression(self):
        text = (
            "\\documentclass{article}\n\\begin{document}\n"
            "Fast... % fledge: ignore STY305\n\\end{document}\n"
        )
        (self.source / "paper/main.tex").write_text(text)
        (self.source / "supplement/extra.tex").write_text(text)
        settings = replace(self.settings, checks=CheckSelection(select=("ALL", "STY305")))
        report = await run_job(JobRequest(JobCommand.INSPECT, self.source, settings))
        self.assertFalse(any(item.code == "STY305" for item in report.findings))
        self.assertEqual(
            report.execution["silenced_suggestions"],
            [
                {"code": "STY305", "path": "main.tex", "line": 3, "document": "paper"},
                {"code": "STY305", "path": "extra.tex", "line": 3, "document": "supplement"},
            ],
        )

    async def test_one_failed_document_prevents_all_publication(self):
        async def failure(tree, main, work, engine, runner, **_options):
            result = await fake_build(tree, main, work, engine, runner)
            if main == "extra.tex" and work.name == "archive-build":
                result = replace(result, success=False, pdf=None)
            return result

        backends = controlled_backends(build=failure)
        report = await run_job(
            JobRequest(JobCommand.PREPARE, self.source, self.settings, self.base / "out"),
            backends=backends,
        )
        self.assertEqual(report.outcome, "blocked")
        self.assertIn("archive rebuilds for 1 of 2", report.scope)
        self.assertFalse((self.base / "out").exists())
        self.assertTrue(
            any(item.code == "PKG301" and item.status == "failed" for item in report.findings)
        )

    async def test_the_failed_summary_leaves_the_outcome_to_the_document_that_failed(self):
        """End with exit code 4 when Fledge could not build a document, 3 when one needs a fix.

        The failed PKG301 summary only restates why the document failed.
        """
        cases = (
            ("timeout", Finding("build.timeout", "Stopped after 7 s.", severity="error"), 4),
            (
                "paper",
                Finding("build.tex_error", "Undefined control sequence.", severity="error"),
                3,
            ),
        )
        for name, problem, exit_code in cases:
            with self.subTest(name):
                output = self.base / name
                backends = controlled_backends(build=supplement_failing_with(problem))
                report = await run_job(
                    JobRequest(JobCommand.PREPARE, self.source, self.settings, output),
                    backends=backends,
                )
                self.assertEqual(exit_code_for(report.outcome), exit_code, report.outcome)
                self.assertIn(
                    ("PKG301", "failed"), {(item.code, item.status) for item in report.findings}
                )
                self.assertFalse(output.exists())

    async def test_single_purpose_commands_ignore_configured_documents(self):
        pdf = self.base / "paper.pdf"
        pdf.write_bytes(b"%PDF-fixture")
        formatted = SimpleNamespace(findings=[], tools={}, changes=[])
        with (
            patch(
                "latexprep.workflow.standalone_checks.run_standalone_pdf_checks",
                new=AsyncMock(return_value=[]),
            ),
            patch(
                "latexprep.workflow.standalone_checks.format_project",
                new=AsyncMock(return_value=formatted),
            ),
        ):
            for command, source in (
                (JobCommand.BIBLIOGRAPHY, self.source),
                (JobCommand.FORMAT, self.source),
                (JobCommand.PDF, pdf),
            ):
                with self.subTest(command=command):
                    report = await run_job(JobRequest(command, source, self.settings))
                    self.assertEqual(report.command, command)
                    self.assertNotIn(report.outcome, {"error", "blocked"})
                    self.assertFalse(
                        any(
                            item.rule == "package.independent_documents" for item in report.findings
                        )
                    )

    async def test_reference_pdf_with_documents_is_rejected_before_the_workspace_exists(self):
        reference = self.base / "reference.pdf"
        reference.write_bytes(b"%PDF-fixture")
        request = JobRequest(JobCommand.CHECK, self.source, self.settings, reference_pdf=reference)
        with (
            patch("latexprep.workflow.job_runner.JobExecution") as execution,
            self.assertRaises(RequestError) as raised,
        ):
            await run_job(request)
        execution.assert_not_called()
        self.assertIn("workflow.documents", raised.exception.suggestion)
        self.assertIn("reference_pdf", raised.exception.suggestion)

    async def test_failed_document_names_its_own_settings_not_the_command_line(self):
        failure = main_selection_error("main.tex", ["a.tex"])
        self.assertIn("--main", failure.suggestion)
        with patch("latexprep.workflow.multi_document.run_document", side_effect=failure):
            report = await run_job(JobRequest(JobCommand.CHECK, self.source, self.settings))
        failed = [item for item in report.findings if item.rule == "package.document"]
        self.assertEqual({item.document for item in failed}, {"paper", "supplement"})
        for item in failed:
            assert item.suggestion is not None
            self.assertIn("workflow.documents", item.suggestion)
            self.assertNotIn("--main", item.suggestion)
        # A document the settings do not select correctly could not be checked.
        self.assertEqual(report.outcome, "error")

    async def test_a_defect_in_one_document_is_reported_as_a_defect(self):
        with patch(
            "latexprep.workflow.multi_document.run_document",
            side_effect=ValueError("unexpected value"),
        ):
            report = await run_job(JobRequest(JobCommand.CHECK, self.source, self.settings))
        [item, *_] = [item for item in report.findings if item.rule == "package.document"]
        self.assertIn("ValueError: unexpected value", item.message)
        self.assertEqual(item.suggestion, REPORT_DEFECT_SUGGESTION)
        traceback = item.details["traceback"]
        assert isinstance(traceback, list)
        self.assertTrue(traceback)
        self.assertTrue(all("/" not in frame for frame in traceback))
        self.assertEqual(report.outcome, "internal_error")

    async def test_unrepresentable_multi_document_report_is_refused_without_output(self):
        output = self.base / "out?token=findings&"
        backends = controlled_backends()
        report = await run_job(
            JobRequest(JobCommand.PREPARE, self.source, self.settings, output), backends=backends
        )
        self.assertEqual(report.outcome, "error")
        self.assertFalse(output.exists())
        self.assertEqual(report.artifacts, {})
        self.assertIn("report.redaction_limit", {item.rule for item in report.findings})

    async def test_a_blocked_preparation_says_why_nothing_was_published(self):
        async def failure(tree, main, work, engine, runner, **_options):
            result = await fake_build(tree, main, work, engine, runner)
            if main == "extra.tex" and work.name == "archive-build":
                result = replace(result, success=False, pdf=None)
            return result

        messages: list[str] = []
        backends = controlled_backends(build=failure)
        await run_job(
            JobRequest(JobCommand.PREPARE, self.source, self.settings, self.base / "out"),
            messages.append,
            backends=backends,
        )
        self.assertIn(
            "No output was published: the job did not produce a verified package", messages
        )

    async def test_explicit_selection_must_include_root_and_match_all_patterns(self):
        for patterns in (("*.bib",), ("main.tex", "absent.*")):
            with self.subTest(patterns=patterns), self.assertRaises(PreparationError):
                stage_document(
                    self.source,
                    self.base / "selected",
                    DocumentOptions("paper", "main.tex", "paper", patterns),
                )
        self.assertFalse((self.base / "selected").exists())
        staged = stage_document(
            self.source,
            self.base / "selected",
            DocumentOptions("paper", "main.tex", "paper", ("main.tex",)),
        )
        self.assertEqual([path.name for path in staged.iterdir()], ["main.tex"])

    async def test_configuration_rejects_ambiguous_names_or_root_selection(self):
        with self.assertRaises(PreparationError):
            WorkflowOptions(
                documents=(
                    DocumentOptions("paper", "main.tex"),
                    DocumentOptions("PAPER", "other.tex"),
                )
            )
        with self.assertRaises(PreparationError):
            load_settings(None, {"main": "main.tex", "workflow": self.settings.workflow})
        for path in ("../escape", "/etc", "dir\\nested"):
            with self.subTest(path=path), self.assertRaises(PreparationError):
                DocumentOptions("paper", "main.tex", path)


class BaselineStabilityTests(unittest.IsolatedAsyncioTestCase):
    """Repeated baseline builds: differences, comparison tolerances and recorded stages."""

    async def asyncSetUp(self):
        """Create a one-document project and settings with two baseline runs.

        The comparison tolerates a channel difference of 1 and changes in 1% of the pixels.
        """
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.base = Path(self.temporary.name)
        self.source = self.base / "input"
        minimal_project(self.source)
        # The flat layout rebuilds the prepared sources, so the tolerant comparison with the
        # baseline runs; with unchanged sources and the preserved layout it would be skipped.
        self.settings = Settings(
            layout="flat",
            workflow=WorkflowOptions(baseline_runs=2, comparison=ComparisonOptions(1, 0.01)),
        )

    async def test_repeat_build_difference_blocks_publication(self):
        backends = controlled_backends(
            compare_pdfs=[Finding("compare.text", "Changed", severity="error")]
        )
        report = await run_job(
            JobRequest(JobCommand.PREPARE, self.source, self.settings, self.base / "out"),
            backends=backends,
        )
        self.assertEqual(report.outcome, "blocked")
        self.assertFalse((self.base / "out").exists())
        self.assertTrue(
            any(item.code == "CMP101" and item.status == "failed" for item in report.findings)
        )

    async def test_identical_repeats_pass_and_do_not_relax_archive_comparison(self):
        compare = AsyncMock(return_value=passed_comparison())
        backends = controlled_backends(compare_pdfs=compare)
        report = await run_job(
            JobRequest(JobCommand.PREPARE, self.source, self.settings, self.base / "out"),
            backends=backends,
        )
        self.assertEqual(report.outcome, "passed", report.to_dict())
        self.assertEqual(compare.await_count, 3)
        self.assertIsNone(compare.call_args_list[0].kwargs.get("options"))
        self.assertEqual(
            compare.call_args_list[1].kwargs["options"], self.settings.workflow.comparison
        )
        self.assertIsNone(compare.call_args_list[2].kwargs.get("options"))
        self.assertTrue(
            any(item.code == "CMP101" and item.status == "passed" for item in report.findings)
        )

    async def test_every_build_stage_records_its_time(self):
        backends = controlled_backends()
        report = await run_job(
            JobRequest(JobCommand.PREPARE, self.source, self.settings, self.base / "out"),
            backends=backends,
        )
        stages = {stage["name"]: stage for stage in report.stages}
        for name in ("baseline", "baseline repeat 2", "transformed", "archive"):
            with self.subTest(stage=name):
                self.assertGreaterEqual(stages[name]["elapsed_seconds"], 0)
                self.assertGreaterEqual(stages[name]["queue_seconds"], 0)

    async def test_a_crashed_baseline_build_keeps_the_baseline_stage_name(self):
        async def crash(*_args, **_options):
            raise RuntimeError("tool crashed")

        backends = controlled_backends(build=crash)
        report = await run_job(
            JobRequest(JobCommand.CHECK, self.source, self.settings), backends=backends
        )
        stages = {stage["name"]: stage["status"] for stage in report.stages}
        self.assertEqual(stages["baseline"], "failed")
        self.assertNotIn("baseline build", stages)

    async def test_pixel_tolerance_boundary_preserves_text_check(self):
        left, right = self.base / "a.pdf", self.base / "b.pdf"
        left.write_bytes(b"%PDF-left")
        right.write_bytes(b"%PDF-right")
        for index, (options, status) in enumerate(
            (
                (ComparisonOptions(254, 0), "failed"),
                (ComparisonOptions(255, 0), "passed"),
                (ComparisonOptions(0, 1), "passed"),
            )
        ):
            findings = await compare_pdfs(
                left,
                right,
                self.base / f"comparison-{index}",
                FakePdfRunner(raster_changed=True, text_changed=True),
                options=options,
            )
            by_rule = {item.rule: item for item in findings}
            self.assertEqual(by_rule["compare.rendering"].status, status)
            self.assertEqual(by_rule["compare.text"].status, "failed")
            self.assertEqual(
                by_rule["compare.rendering"].details["channel_tolerance"], options.channel_tolerance
            )


if __name__ == "__main__":
    unittest.main()
