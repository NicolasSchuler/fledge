"""Behavioral contracts for dependency overlap and the final publication barrier."""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from latexprep.build.build_result import BuildResult, BuildTools
from latexprep.cli.exit_codes import exit_code_for
from latexprep.core.check_selection import CheckSelection
from latexprep.core.defects import REPORT_DEFECT_SUGGESTION
from latexprep.core.errors import PreparationError
from latexprep.core.findings import Finding
from latexprep.core.redaction import scrub_local_paths
from latexprep.core.report import Outcome, Report
from latexprep.core.settings import Settings
from latexprep.runtime.process_table import ProcessSample
from latexprep.runtime.resource_monitor import ResourceMonitor
from latexprep.workflow.job_context import JobCommand, JobRequest
from latexprep.workflow.job_execution import JobDeadlineExceeded
from latexprep.workflow.job_runner import run_job
from latexprep.workflow.publication import VerifiedPackage
from latexprep.workflow.staging import apply_contents
from latexprep.workspace import publication_folders
from tests.support import controlled_backends, passed_comparison, passed_inspection


def project(root: Path) -> None:
    """Create the directory ``root`` holding a minimal article ``main.tex``."""
    root.mkdir()
    (root / "main.tex").write_text(
        "\\documentclass{article}\n\\begin{document}\nHello.\\end{document}\n"
    )


async def build(tree, main, work, engine, runner, **_options):
    """Write a fixture PDF and report a successful build, as a controlled build backend.

    Args:
        tree: The project tree to build; ignored.
        main: The main file, recorded as the only project and submission input.
        work: The work directory, which must not exist yet; the PDF is written into it.
        engine: The TeX engine; ignored.
        runner: The tool runner; ignored.
        **_options: Further build options; ignored.

    Returns:
        A namespace with the fields of a successful build result: the PDF ``work/built.pdf``,
        ``main`` as the only recorded and submission input, no findings, default tools and an
        empty command.
    """
    work.mkdir()
    pdf = work / "built.pdf"
    pdf.write_bytes(b"%PDF-1.4\ncontrolled orchestration fixture\n")
    return BuildResult(
        success=True,
        pdf=pdf,
        findings=[],
        recorder_project_inputs={main},
        submission_inputs={main},
        tools=BuildTools(),
        command=[],
        generated_reads=frozenset(),
    )


class ParallelWorkflowTests(unittest.IsolatedAsyncioTestCase):
    """Concurrent tasks of whole jobs and the barrier before publication.

    The cases cover branches that overlap and all finish before publication, cancellation and
    job deadlines that drain every task and publish nothing, failed and crashed tasks and how
    the report records them, rollbacks that fail, and resource limits that block publication.
    """

    async def test_cancellation_during_publication_removes_only_new_output(self):
        report = Report("prepare")
        copytree = shutil.copytree
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            source, output = base / "input", base / "output"
            project(source)

            async def ready(context, _report):
                prepared = context.work / "prepared"
                project(prepared)
                archive, pdf = context.work / "submission.zip", context.work / "built.pdf"
                archive.write_bytes(b"archive fixture")
                pdf.write_bytes(b"PDF fixture")
                report.outcome = Outcome.PASSED
                return VerifiedPackage(prepared, archive, pdf)

            def cancel_copy(src, dst, *args, **kwargs):
                result = copytree(src, dst, *args, **kwargs)
                if (
                    dst.name == "sources"
                    and dst.parent.parent.parent == output.parent.resolve()
                    and dst.parent.parent.name.startswith(publication_folders.STAGING_PREFIX)
                ):
                    current = asyncio.current_task()
                    assert current is not None
                    current.cancel()
                return result

            with (
                patch("latexprep.workflow.job_runner.run_document", side_effect=ready),
                patch("latexprep.workflow.publication.shutil.copytree", side_effect=cancel_copy),
            ):
                task = asyncio.create_task(
                    run_job(
                        JobRequest(JobCommand.PREPARE, source, Settings(), output), report=report
                    )
                )
                with self.assertRaises(asyncio.CancelledError):
                    await task
            self.assertFalse(output.exists())
            self.assertTrue((source / "main.tex").is_file())
        self.assertEqual(report.outcome, "cancelled")
        self.assertEqual(report.artifacts, {})

    async def test_a_failed_rollback_leaves_a_finding_and_a_progress_line(self):
        report = Report("prepare")
        messages: list[str] = []
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            source, output = base / "input", base / "output"
            project(source)

            async def ready(context, _report):
                prepared = context.work / "prepared"
                project(prepared)
                archive, pdf = context.work / "submission.zip", context.work / "built.pdf"
                archive.write_bytes(b"archive fixture")
                pdf.write_bytes(b"PDF fixture")
                report.outcome = Outcome.PASSED
                return VerifiedPackage(prepared, archive, pdf)

            def refuse(path):
                raise PermissionError(13, "Permission denied", str(path))

            with (
                patch("latexprep.workflow.job_runner.run_document", side_effect=ready),
                patch(
                    "latexprep.workflow.publication.shutil.copyfile",
                    side_effect=RuntimeError("full"),
                ),
                patch("latexprep.workflow.publication.remove_tree", side_effect=refuse),
                self.assertRaises(RuntimeError),
            ):
                await run_job(
                    JobRequest(JobCommand.PREPARE, source, Settings(), output),
                    messages.append,
                    report,
                )
            self.assertFalse(output.exists())
            [leftover] = set(base.iterdir()) - {source}
        [rollback] = [item for item in report.findings if item.rule == "execution.rollback"]
        self.assertIn(scrub_local_paths(str(leftover.resolve())), rollback.message)
        assert rollback.next_step is not None
        self.assertIn("manually", rollback.next_step)
        self.assertTrue(any("remove it manually" in message for message in messages))

    async def test_baseline_pdf_starts_before_independent_analysis_finishes(self):
        started, release = threading.Event(), threading.Event()
        inspected = asyncio.Event()

        def bibliography(_root, _main=None, **_options):
            started.set()
            if not release.wait(5):
                raise AssertionError("PDF branch did not release the independent analysis")
            return [
                Finding(
                    "bib.test_evidence",
                    "Completed independent analysis",
                    severity="info",
                    status="passed",
                )
            ]

        async def baseline(*args, **options):
            self.assertTrue(await asyncio.to_thread(started.wait, 5))
            return await build(*args, **options)

        async def inspect(*_args, **_kwargs):
            self.assertFalse(release.is_set())
            inspected.set()
            release.set()
            return []

        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "input"
            project(source)
            try:
                backends = controlled_backends(build=baseline, inspect_pdf=inspect)
                with patch(
                    "latexprep.workflow.source_tasks.check_bibliography_integrity",
                    side_effect=bibliography,
                ):
                    report = await asyncio.wait_for(
                        run_job(
                            JobRequest(JobCommand.CHECK, source, Settings(jobs=3)),
                            backends=backends,
                        ),
                        8,
                    )
            finally:
                release.set()
        self.assertTrue(inspected.is_set())
        self.assertEqual(report.outcome, "passed")
        self.assertTrue(any(f.rule == "bib.test_evidence" for f in report.findings))
        resources = report.execution["resources"]
        assert isinstance(resources, dict)
        self.assertEqual(resources["active_cpu"], 0)

    async def test_final_branches_overlap_and_all_finish_before_publication(self):
        final_inspect, archive_compare, reference_compare = (asyncio.Event() for _ in range(3))
        release = asyncio.Event()
        reference_paths = []
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            source, output = base / "input", base / "output"
            project(source)
            reference = base / "reference.pdf"
            reference.write_bytes(b"original reference")

            async def inspect(_pdf, work, *_args, **_kwargs):
                if work.name == "inspect-final":
                    final_inspect.set()
                    await release.wait()
                return passed_inspection()

            async def compare(left, _right, work, *_args, **_kwargs):
                if work.name.startswith("reference-"):
                    reference_paths.append(left)
                    self.assertNotEqual(left, reference)
                    self.assertEqual(left.read_bytes(), b"original reference")
                    reference.write_bytes(b"changed by user during job")
                if work.name == "compare-archive":
                    archive_compare.set()
                    await release.wait()
                elif work.name == "reference-final":
                    reference_compare.set()
                    await release.wait()
                return passed_comparison()

            backends = controlled_backends(build=build, inspect_pdf=inspect, compare_pdfs=compare)
            task = asyncio.create_task(
                run_job(
                    JobRequest(
                        JobCommand.PREPARE,
                        source,
                        Settings(jobs=4),
                        output,
                        reference_pdf=reference,
                    ),
                    backends=backends,
                )
            )
            try:
                await asyncio.wait_for(
                    asyncio.gather(
                        final_inspect.wait(), archive_compare.wait(), reference_compare.wait()
                    ),
                    5,
                )
                self.assertFalse(output.exists())
                self.assertFalse(task.done())
                release.set()
                report = await task
            finally:
                release.set()
                if not task.done():
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
            self.assertEqual(report.outcome, "passed")
            self.assertTrue((output / "submission.zip").is_file())
            self.assertEqual(len(reference_paths), 2)
            self.assertEqual(reference_paths[0], reference_paths[1])
            self.assertEqual(reference.read_bytes(), b"changed by user during job")

    async def test_failed_artifact_blocks_pdf_consumers_and_retains_build_evidence(self):
        failed = BuildResult(
            success=False,
            pdf=None,
            findings=[Finding("build.test", "Build diagnostic", severity="warning")],
            recorder_project_inputs=set(),
            tools=BuildTools(),
            command=[],
            generated_reads=frozenset(),
            log="",
        )
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "input"
            project(source)
            inspect = AsyncMock()
            backends = controlled_backends(build=failed, inspect_pdf=inspect)
            report = await run_job(
                JobRequest(JobCommand.CHECK, source, Settings()), backends=backends
            )
        inspect.assert_not_called()
        self.assertEqual(report.outcome, "blocked")
        self.assertTrue(any(f.rule == "build.test" for f in report.findings))
        stages = {stage["name"]: stage["status"] for stage in report.stages}
        self.assertEqual(stages["baseline PDF inspection"], "blocked")
        self.assertEqual(stages["bibliography checks"], "succeeded")
        # Task statuses are recorded and serialized as plain strings, not enum members.
        self.assertTrue(all(type(stage["status"]) is str for stage in report.stages))
        serialized = {
            stage["name"]: stage["status"] for stage in json.loads(report.to_json())["stages"]
        }
        self.assertEqual(serialized["baseline PDF inspection"], "blocked")

    async def test_deadline_drains_tasks_preserves_evidence_and_never_publishes(self):
        stopped = asyncio.Event()

        async def hang(*_args, **_options):
            try:
                await asyncio.Event().wait()
            finally:
                stopped.set()

        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            source, output = base / "input", base / "output"
            project(source)
            (source / "main.tex").write_text(
                (source / "main.tex").read_text().replace("Hello.", "TODO finish.")
            )
            backends = controlled_backends(build=hang)
            report = await run_job(
                JobRequest(JobCommand.PREPARE, source, Settings(job_timeout_seconds=1), output),
                backends=backends,
            )
            self.assertFalse(output.exists())
        self.assertTrue(stopped.is_set())
        # The TODO marker is only an advisory, so the deadline decides: Fledge could not check.
        self.assertEqual(report.outcome, "error")
        self.assertTrue(any(f.rule == "execution.deadline" for f in report.findings))
        stages = {stage["name"]: stage["status"] for stage in report.stages}
        self.assertEqual(stages["source checks"], "cancelled")
        resources = report.execution["resources"]
        assert isinstance(resources, dict)
        self.assertEqual(resources["active_cpu"], 0)
        self.assertEqual(resources["queued"], 0)

    async def test_deadline_report_still_follows_check_selection(self):
        async def hang(*_args, **_options):
            await asyncio.Event().wait()

        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "input"
            project(source)
            (source / "main.tex").write_text(
                "\\documentclass{article}\n\\begin{document}\nTODO finish.\n\\end{document}\n"
            )
            settings = Settings(
                jobs=3, job_timeout_seconds=1, checks=CheckSelection(ignore=("TEX001",))
            )
            backends = controlled_backends(build=hang)
            report = await run_job(
                JobRequest(JobCommand.CHECK, source, settings), backends=backends
            )
        self.assertTrue(any(f.rule == "execution.deadline" for f in report.findings))
        stages = {stage["name"]: stage["status"] for stage in report.stages}
        self.assertEqual(stages["source checks"], "succeeded")
        self.assertNotIn("source.edit_marker", {f.rule for f in report.findings})

    async def test_a_socket_timeout_is_not_reported_as_the_job_deadline(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "input"
            project(source)
            with (
                patch(
                    "latexprep.workflow.job_context.import_project",
                    side_effect=TimeoutError("timed out"),
                ),
                self.assertRaises(TimeoutError) as raised,
            ):
                await run_job(JobRequest(JobCommand.CHECK, source, Settings()))
        self.assertNotIsInstance(raised.exception, JobDeadlineExceeded)

    async def test_a_crashed_check_is_reported_as_a_defect_without_paths(self):
        def crash(_root, _main=None, **_options):
            raise KeyError("unexpected")

        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "input"
            project(source)
            with patch(
                "latexprep.workflow.source_tasks.check_bibliography_integrity", side_effect=crash
            ):
                report = await run_job(JobRequest(JobCommand.INSPECT, source, Settings()))
        [finding] = [
            f
            for f in report.findings
            if f.rule == "execution.task" and f.details.get("task") == "bibliography checks"
        ]
        self.assertIn("KeyError", finding.message)
        self.assertEqual(finding.suggestion, REPORT_DEFECT_SUGGESTION)
        frames = finding.details["traceback"]
        assert isinstance(frames, list)
        self.assertTrue(frames)
        self.assertTrue(all("/" not in frame for frame in frames), frames)
        # A defect is an internal error (exit code 70), not a problem with the input.
        self.assertEqual(report.outcome, Outcome.INTERNAL_ERROR)
        self.assertEqual(exit_code_for(report.outcome), 70)
        # The other checks still ran and their results stay in the report.
        stages = {stage["name"]: stage["status"] for stage in report.stages}
        self.assertEqual(stages["source checks"], "succeeded")
        self.assertEqual(stages["bibliography checks"], "failed")

    async def test_an_expected_failure_in_a_check_could_not_be_checked(self):
        def refuse(_root, _main=None, **_options):
            raise PreparationError("the bibliography cannot be read")

        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "input"
            project(source)
            with patch(
                "latexprep.workflow.source_tasks.check_bibliography_integrity", side_effect=refuse
            ):
                report = await run_job(JobRequest(JobCommand.INSPECT, source, Settings()))
        [finding] = [
            f
            for f in report.findings
            if f.rule == "execution.task" and f.details.get("task") == "bibliography checks"
        ]
        self.assertNotIn("traceback", finding.details)
        # An input or machine problem: Fledge could not check (4), not a defect (70).
        self.assertEqual(report.outcome, Outcome.ERROR)

    async def test_repeated_cancellation_keeps_workspace_until_children_stop(self):
        started, cleaning, release, cleaned = (asyncio.Event() for _ in range(4))
        observed_work = []
        report = Report("prepare")

        async def delayed_build(_tree, _main, work, *_args, **_options):
            observed_work.append(work.parent)
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                cleaning.set()
                await release.wait()
                self.assertTrue(work.parent.is_dir())
                cleaned.set()

        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            source, output = base / "input", base / "output"
            project(source)
            backends = controlled_backends(build=delayed_build)
            task = asyncio.create_task(
                run_job(
                    JobRequest(JobCommand.PREPARE, source, Settings(), output),
                    report=report,
                    backends=backends,
                )
            )
            await asyncio.wait_for(started.wait(), 5)
            task.cancel()
            await asyncio.wait_for(cleaning.wait(), 5)
            task.cancel()
            self.assertTrue(observed_work[0].is_dir())
            release.set()
            with self.assertRaises(asyncio.CancelledError):
                await task
            self.assertFalse(output.exists())
        self.assertTrue(cleaned.is_set())
        self.assertFalse(observed_work[0].exists())
        self.assertEqual(report.outcome, "cancelled")
        resources = report.execution["resources"]
        assert isinstance(resources, dict)
        self.assertEqual(resources["active_cpu"], 0)

    async def test_job_storage_failure_stops_and_drains_an_active_writer(self):
        started, cleaning, release = (asyncio.Event() for _ in range(3))
        written: list[Path] = []

        async def sample(_monitor):
            """Measure resources only after the controlled build writes its overflow file."""
            await started.wait()
            return [ProcessSample(os.getpid(), -1, 1024)]

        async def writing_build(_tree, _main, work, *_args, **_options):
            """Write too much and wait to be stopped, keeping the workspace during cleanup."""
            work.mkdir()
            overflow = work / "large.bin"
            overflow.write_bytes(bytes(2048))
            written.append(overflow)
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                cleaning.set()
                await release.wait()
                self.assertTrue(overflow.is_file())

        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            source, output = base / "input", base / "output"
            project(source)
            settings = Settings(max_temporary_bytes=1024, job_timeout_seconds=60)
            backends = controlled_backends(build=writing_build)
            with patch.object(ResourceMonitor, "sample_processes", sample):
                task = asyncio.create_task(
                    run_job(
                        JobRequest(JobCommand.PREPARE, source, settings, output), backends=backends
                    )
                )
                try:
                    await asyncio.wait_for(cleaning.wait(), 5)
                    self.assertFalse(task.done())
                    self.assertTrue(written[0].is_file())
                    release.set()
                    report = await asyncio.wait_for(task, 5)
                finally:
                    started.set()
                    release.set()
                    if not task.done():
                        task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
            self.assertFalse(output.exists())
        self.assertFalse(written[0].exists())
        self.assertEqual(report.outcome, Outcome.ERROR)
        self.assertNotIn("execution.deadline", {finding.rule for finding in report.findings})
        [failure] = [item for item in report.findings if item.rule == "execution.resources"]
        self.assertEqual(failure.message, "Job temporary storage exceeded 1024 bytes")
        observed, resources = report.execution["observed"], report.execution["resources"]
        assert isinstance(observed, dict) and isinstance(resources, dict)
        self.assertEqual(observed["resource_exceeded"], failure.message)
        self.assertEqual((resources["active_cpu"], resources["queued"]), (0, 0))

    async def test_final_job_disk_sample_blocks_publication_without_real_tool_commands(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            source, output = base / "input", base / "output"
            project(source)
            backends = controlled_backends(build=build)
            with patch.object(ResourceMonitor, "_monitor_job", AsyncMock()):
                report = await run_job(
                    JobRequest(JobCommand.PREPARE, source, Settings(max_temporary_bytes=1), output),
                    backends=backends,
                )
            self.assertFalse(output.exists())
        self.assertEqual(report.outcome, "error")
        self.assertTrue(any(f.rule == "execution.resources" for f in report.findings))


class FormattingApplicationTests(unittest.TestCase):
    """:func:`apply_contents` checks every precondition before it writes the first source file."""

    def test_all_preconditions_checked_before_first_source_write(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "a.tex").write_bytes(b"original a")
            (root / "b.tex").write_bytes(b"changed b")
            with self.assertRaisesRegex(PreparationError, "Source changed"):
                apply_contents(
                    root,
                    {"a.tex": b"formatted a", "b.tex": b"formatted b"},
                    originals={"a.tex": b"original a", "b.tex": b"original b"},
                )
            self.assertEqual((root / "a.tex").read_bytes(), b"original a")
            self.assertEqual((root / "b.tex").read_bytes(), b"changed b")

    def test_missing_originals_or_invalid_targets_never_apply_partial_proposals(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "a.tex").write_bytes(b"original")
            with self.assertRaises(PreparationError):
                apply_contents(root, {"a.tex": b"new"}, originals={})
            with self.assertRaises(PreparationError):
                apply_contents(root, {"a.tex": b"new", "missing.tex": b"new"})
            self.assertEqual((root / "a.tex").read_bytes(), b"original")
