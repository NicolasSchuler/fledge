"""A job takes its build, PDF inspection and PDF comparison from injectable backends."""

from __future__ import annotations

import unittest
from dataclasses import FrozenInstanceError
from unittest.mock import AsyncMock

from latexprep.build.latexmk_build import build_project
from latexprep.checks.pdf.comparison import compare_pdfs
from latexprep.checks.pdf.inventory import inspect_pdf_inventory
from latexprep.core.findings import Finding
from latexprep.core.options.workflow_options import DocumentOptions, WorkflowOptions
from latexprep.core.settings import Settings
from latexprep.workflow.job_context import DocumentBackends, JobCommand, JobRequest
from latexprep.workflow.job_runner import run_job
from tests.fakes import FakeBuildRunner
from tests.support import (
    AsyncProjectTestCase,
    controlled_backends,
    fake_build,
    minimal_project,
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

    async def test_defaults_build_successfully_and_find_nothing(self) -> None:
        runner = FakeBuildRunner()
        backends = controlled_backends()
        result = await backends.build(
            self.root / "tree", "main.tex", self.root / "work", "pdflatex", runner
        )
        self.assertTrue(result.success)
        self.assertEqual(
            await backends.inspect_pdf(self.root / "a.pdf", self.root / "inspect", runner), []
        )
        self.assertEqual(
            await backends.compare_pdfs(
                self.root / "a.pdf", self.root / "b.pdf", self.root / "compare", runner
            ),
            [],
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
            return []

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
