"""A job takes its build, PDF inspection and PDF comparison from injectable backends."""

from __future__ import annotations

import asyncio
import unittest
from dataclasses import FrozenInstanceError
from pathlib import Path
from unittest.mock import AsyncMock

from latexprep.build.build_result import BuildResult
from latexprep.build.latexmk_build import build_project
from latexprep.checks.pdf.comparison import compare_pdfs
from latexprep.checks.pdf.inventory import inspect_pdf_inventory
from latexprep.core.findings import Finding
from latexprep.core.options.workflow_options import DocumentOptions, WorkflowOptions
from latexprep.core.report import Report
from latexprep.core.settings import Settings
from latexprep.tex.source_analysis import SourceAnalysis
from latexprep.workflow import JobProgress
from latexprep.workflow.document_tasks import CheckedSources
from latexprep.workflow.job_context import DocumentBackends, JobCommand, JobRequest
from latexprep.workflow.job_runner import run_job
from latexprep.workflow.scheduler import TaskResult, TaskStatus
from latexprep.workflow.task_reporting import TaskReporter
from tests.fakes import FakeBuildRunner
from tests.support import (
    AsyncProjectTestCase,
    controlled_backends,
    fake_build,
    fake_build_result,
    minimal_project,
    passed_comparison,
    passed_inspection,
    write_file,
)


class DocumentBackendsTests(unittest.TestCase):
    """The default :class:`DocumentBackends` drive the real tools and cannot be swapped."""

    def test_the_defaults_are_the_operations_that_drive_the_real_tools(self) -> None:
        backends = DocumentBackends()
        self.assertIs(backends.build, build_project)
        self.assertIs(backends.inspect_pdf, inspect_pdf_inventory)
        self.assertIs(backends.compare_pdfs, compare_pdfs)

    def test_backends_are_immutable_so_a_job_cannot_swap_them_midway(self) -> None:
        with self.assertRaises(FrozenInstanceError):
            DocumentBackends().build = fake_build  # pyrefly: ignore[read-only]


class ControlledBackendsTests(AsyncProjectTestCase):
    """Defaults of :func:`controlled_backends` and the values, exceptions and functions it takes."""

    async def test_defaults_build_and_supply_required_pdf_evidence(self) -> None:
        runner = FakeBuildRunner()
        backends = controlled_backends()
        result = await backends.build(
            self.root / "tree", "main.tex", self.root / "work", "pdflatex", runner
        )
        self.assertTrue(result.success)
        self.assertEqual(
            await backends.inspect_pdf(self.root / "a.pdf", self.root / "inspect", runner),
            passed_inspection(),
        )
        self.assertEqual(
            await backends.compare_pdfs(
                self.root / "a.pdf", self.root / "b.pdf", self.root / "compare", runner
            ),
            passed_comparison(),
        )

    async def test_values_exceptions_and_functions_are_each_accepted(self) -> None:
        runner = FakeBuildRunner()
        finding = Finding("pdf.example", "Example", severity="info", status="passed")
        calls: list[int] = []

        async def counting(*_arguments: object, **_options: object) -> list[Finding]:
            calls.append(1)
            return [finding]

        backends = controlled_backends(
            inspect_pdf=[finding], compare_pdfs=counting, build=RuntimeError("no build")
        )
        pdf = self.root / "a.pdf"
        other = self.root / "b.pdf"
        work = self.root / "work"
        self.assertEqual(await backends.inspect_pdf(pdf, work, runner), [finding])
        # A returned list is copied, so one job cannot change what the next one receives.
        first = await backends.inspect_pdf(pdf, work, runner)
        first.append(finding)
        self.assertEqual(await backends.inspect_pdf(pdf, work, runner), [finding])
        self.assertEqual(await backends.compare_pdfs(pdf, other, work, runner), [finding])
        self.assertEqual(calls, [1])
        with self.assertRaisesRegex(RuntimeError, "no build"):
            await backends.build(self.root / "tree", "main.tex", work, "pdflatex", runner)


class JobBackendsTests(AsyncProjectTestCase):
    """A job builds, inspects and compares PDFs through the backends it is given."""

    async def test_interrupted_rebuild_closes_its_progress_stage(self) -> None:
        source = self.root / "paper"
        minimal_project(source)
        for error in (OSError("interrupted"), asyncio.CancelledError()):
            with self.subTest(error=type(error).__name__):
                events = []

                async def interrupted(tree, main, work, engine, runner, *, failure=error, **kwargs):
                    if work.name == "archive-build":
                        raise failure
                    return await fake_build(tree, main, work, engine, runner, **kwargs)

                with self.assertRaises(type(error)):
                    await run_job(
                        JobRequest(JobCommand.PREPARE, source, Settings(), self.root / "out"),
                        JobProgress(events.append),
                        backends=controlled_backends(build=interrupted),
                    )
                builds = [event for event in events if event.stage == "archive build"]
                cancelled = isinstance(error, asyncio.CancelledError)
                self.assertEqual(
                    [event.kind for event in builds],
                    ["started", "cancelled" if cancelled else "finished"],
                )
                if not cancelled:
                    self.assertEqual(builds[-1].status, "failed")

    def test_reporting_recognizes_source_results_independently_of_display_names(self) -> None:
        report = Report("check")
        reporter = TaskReporter(
            report, Settings(), source_root=self.root, main="main.tex", document_name=None
        )
        finding = Finding("source.edit_marker", "A note", path="main.tex")
        analysis = SourceAnalysis(["main.tex"], "main.tex", [finding])
        reporter.collect(TaskResult("Read inputs", TaskStatus.SUCCEEDED, analysis))
        checked = CheckedSources(self.root, [finding])
        reporter.collect(TaskResult("Inspect extraction", TaskStatus.SUCCEEDED, checked))
        self.assertEqual(report.findings[0], finding)
        self.assertEqual(report.findings[1].stage, "Inspect extraction")

    async def test_unreliable_measurements_cannot_verify_a_package(self) -> None:
        source = self.root / "paper"
        minimal_project(source)
        for result in (
            Finding("compare.text", "Partial", status="passed", incomplete=True),
            Finding("compare.text", "No result", status="inconclusive"),
            Finding("compare.text", "Unenforced difference", status="failed"),
        ):
            with self.subTest(status=result.status):
                out = self.root / result.status
                comparison = [
                    result if item.rule == result.rule else item for item in passed_comparison()
                ]
                report = await run_job(
                    JobRequest(JobCommand.PREPARE, source, Settings(), out),
                    backends=controlled_backends(compare_pdfs=comparison),
                )
                self.assertFalse(out.exists())
                self.assertTrue(any(f.incomplete and f.is_blocking for f in report.findings))

    async def test_preparation_requires_evidence_for_every_comparison_dimension(self) -> None:
        source = self.root / "paper"
        minimal_project(source)

        async def different_build(
            _tree: Path, main: str, work: Path, *_args: object, **_kwargs: object
        ) -> BuildResult:
            """Produce distinct PDFs so absent evidence would conceal a real difference."""
            return fake_build_result(work, main, pdf_bytes=b"%PDF-" + work.name.encode())

        for missing in ("all", "compare.page_count", "compare.text", "compare.rendering"):
            with self.subTest(missing=missing):
                out = self.root / missing
                comparison = [
                    Finding(rule, "Compared", severity="info", status="passed")
                    for rule in ("compare.page_count", "compare.text", "compare.rendering")
                    if missing not in {rule, "all"}
                ]
                result = await run_job(
                    JobRequest(JobCommand.PREPARE, source, Settings(), out),
                    backends=controlled_backends(build=different_build, compare_pdfs=comparison),
                )
                self.assertFalse(out.exists())
                self.assertFalse(result.submission_written)
                self.assertFalse(any(row.status == "verified" for row in result.package_contents))
                (problem,) = [
                    item for item in result.findings if item.rule == "compare.unavailable"
                ]
                self.assertTrue(problem.incomplete)
                self.assertTrue(problem.is_blocking)
                if missing != "all":
                    self.assertIn(missing, problem.message)

    async def test_final_inspection_must_establish_the_page_count(self) -> None:
        source = self.root / "paper"
        minimal_project(source)
        for label, inspection in (
            ("empty", []),
            (
                "duplicate-conflicting",
                [
                    Finding("pdf.pages", "1 page", severity="info", status="passed"),
                    Finding("pdf.pages", "2 pages", severity="info", status="passed"),
                ],
            ),
        ):
            with self.subTest(label=label):
                out = self.root / f"out-{label}"
                result = await run_job(
                    JobRequest(JobCommand.PREPARE, source, Settings(), out),
                    backends=controlled_backends(inspect_pdf=inspection),
                )
                self.assertFalse(out.exists())
                self.assertTrue(any(f.incomplete and f.is_blocking for f in result.findings))

    async def test_a_check_builds_once_and_inspects_the_pdf_it_built(self) -> None:
        source = self.root / "input"
        minimal_project(source)
        build, inspect = AsyncMock(side_effect=fake_build), AsyncMock(return_value=[])
        compare = AsyncMock(return_value=[])
        report = await run_job(
            JobRequest(JobCommand.CHECK, source, Settings()),
            backends=DocumentBackends(build=build, inspect_pdf=inspect, compare_pdfs=compare),
        )
        self.assertEqual(report.outcome, "passed")
        build.assert_awaited_once()
        assert build.await_args is not None
        tree, main, work, engine, _runner = build.await_args.args
        # The build resolves the automatic engine from the main file's magic comment.
        self.assertEqual((main, engine), ("main.tex", "auto"))
        self.assertEqual(work.name, "baseline")
        self.assertNotEqual(tree, source, "the job builds its own snapshot, not the input")
        inspect.assert_awaited_once()
        assert inspect.await_args is not None
        self.assertEqual(inspect.await_args.args[0].name, "built.pdf")
        compare.assert_not_awaited()

    async def test_a_reference_pdf_is_compared_with_the_baseline_by_the_backend(self) -> None:
        source = self.root / "input"
        minimal_project(source)
        reference = write_file(self.root, "reference.pdf", b"%PDF-reference")
        compared: list[tuple[bytes, str]] = []

        async def compare(left, right, work, runner, **options):
            # The job compares copies it imported into its own workspace.
            compared.append((left.read_bytes(), right.name))
            return passed_comparison()

        await run_job(
            JobRequest(JobCommand.CHECK, source, Settings(), reference_pdf=reference),
            backends=controlled_backends(compare_pdfs=compare),
        )
        self.assertEqual(compared, [(b"%PDF-reference", "built.pdf")])

    async def test_every_document_of_a_multi_document_job_uses_the_same_backends(self) -> None:
        source = self.root / "input"
        minimal_project(source / "paper")
        minimal_project(source / "supplement", "extra.tex")
        settings = Settings(
            workflow=WorkflowOptions(
                documents=(
                    DocumentOptions("paper", "main.tex", "paper"),
                    DocumentOptions("supplement", "extra.tex", "supplement"),
                )
            )
        )
        mains: list[str] = []

        async def build(tree, main, work, engine, runner, **options):
            mains.append(main)
            return await fake_build(tree, main, work, engine, runner, **options)

        await run_job(
            JobRequest(JobCommand.CHECK, source, settings),
            backends=controlled_backends(build=build),
        )
        self.assertEqual(sorted(mains), ["extra.tex", "main.tex"])


if __name__ == "__main__":
    unittest.main()
