"""Concurrent PDF inspection and comparison under a shared resource budget.

Serial, parallel and standalone runs must agree; operations overlap only where the budget
and the page preflight allow it; a failure or a cancellation drains sibling work and keeps the
evidence already measured before rasters and leases are released.
"""

from __future__ import annotations

import asyncio
import tempfile
import unittest
from collections import Counter
from collections.abc import Awaitable, Callable
from dataclasses import asdict, replace
from pathlib import Path
from unittest.mock import AsyncMock, patch

from latexprep.checks.pdf.comparison import compare_pdfs, pair_memory_mb
from latexprep.checks.pdf.geometry import measurement_raster_size
from latexprep.checks.pdf.inventory import PdfInspectionOptions, inspect_pdf_inventory
from latexprep.core.errors import PreparationError, ToolUnavailableError
from latexprep.core.findings import has_blockers
from latexprep.core.options.pdf_artwork_options import PdfArtworkOptions
from latexprep.core.options.pdf_check_options import PdfCheckOptions
from latexprep.core.options.submission_options import SubmissionOptions
from latexprep.core.raster_pixels import read_pnm_raster
from latexprep.core.resource_budget import ResourceBudget
from latexprep.core.settings import Settings
from latexprep.runtime.command_runner import CommandResult, RunOptions
from latexprep.runtime.runner import ToolRunner
from latexprep.workflow.job_context import pdf_check_settings
from latexprep.workflow.pdf_pipeline import run_standalone_pdf_checks
from tests.pdf_fakes import COMPARISON_PAGE_SIZE_PT, FakePdfRunner, comparison_ppm, geometry


class RecordingPdfRunner(FakePdfRunner):
    """Fake tool output with the runtime's actual freeze and version-cache contracts.

    Every command is recorded and counted while it runs. ``pdfinfo`` reports ``pages`` pages,
    ``pdftotext`` one line of text per page, and ``pdftoppm`` writes a white ``page.ppm`` with a
    black pixel for a page of ``changed_pages`` when an input contains "right".

    Attributes:
        pages: The page count that ``pdfinfo`` reports.
        changed_pages: The pages that render differently in the PDF that contains "right".
        hook: An async function awaited with the command line, the workspace and the
            read-only inputs of each command that is not a ``-v`` probe, before it runs.
        records: The command line, workspace and read-only inputs of every command.
        active: The number of commands running now.
        peak: The largest number of commands that ran at once.
        active_renders: The number of ``pdftoppm`` renders running now.
        peak_renders: The largest number of ``pdftoppm`` renders that ran at once.
        render_completions: The pages of the PDF that contains "right", in the order their
            renders finished.
        render_memory_limits: The memory cap, or ``None``, passed to each render.
    """

    def __init__(self, *, pages: int = 3, changed_pages: tuple[int, ...] = ()) -> None:
        super().__init__()
        self.pages = pages
        self.changed_pages = changed_pages
        self.hook: Callable[[list[str], Path, tuple[Path, ...]], Awaitable[None]] | None = None
        self.records: list[tuple[list[str], Path, tuple[Path, ...]]] = []
        self.active = self.peak = self.active_renders = self.peak_renders = 0
        self.render_completions: list[int] = []
        self.render_memory_limits: list[int | None] = []

    async def run(
        self,
        argv: list[str],
        cwd: Path,
        workspace: Path,
        *,
        readonly_inputs: tuple[Path, ...] = (),
        memory_mb: int | None = None,
        options: RunOptions | None = None,
    ) -> CommandResult:
        """Record and count the command, await the hook, then answer it as described above.

        The arguments are those of :meth:`CommandRunner.run`. The result is the output of
        :class:`FakePdfRunner`, with the page count, text or rendered page of this runner where
        those apply.
        """
        self.records.append((argv, workspace, readonly_inputs))
        self.active += 1
        self.peak = max(self.peak, self.active)
        rendering = argv[0] == "pdftoppm" and argv[-1] != "-v"
        if rendering:
            self.render_memory_limits.append(memory_mb)
            self.active_renders += 1
            self.peak_renders = max(self.peak_renders, self.active_renders)
        try:
            if self.hook is not None and argv[-1] != "-v":
                await self.hook(argv, workspace, readonly_inputs)
            # A scheduling point also exercises concurrent version-cache misses.
            await asyncio.sleep(0)
            result = await super().run(
                argv, cwd, workspace, readonly_inputs=readonly_inputs, memory_mb=memory_mb
            )
            if argv[-1] == "-v":
                return result
            if argv[0] == "pdfinfo":
                output = f"Pages: {self.pages}\nEncrypted: no\nForm: none\nJavaScript: no\n"
                if "-box" in argv:
                    output += geometry(pages=self.pages, size=self.page_size_pt)
                return replace(result, stdout=output)
            if argv[0] == "pdftotext":
                return replace(result, stdout="Text\n\f" * self.pages)
            if rendering:
                page = int(argv[argv.index("-f") + 1])
                right = any(b"right" in source.read_bytes() for source in readonly_inputs)
                dpi = int(argv[argv.index("-r") + 1])
                size = measurement_raster_size(self.page_size_pt, dpi)
                data = comparison_ppm(size, changed=right and page in self.changed_pages)
                (workspace / "page.ppm").write_bytes(data)
                if right:
                    self.render_completions.append(page)
            return result
        finally:
            self.active -= 1
            if rendering:
                self.active_renders -= 1


class FailingTextRunner(FakePdfRunner):
    """Fails text extraction with a controlled tool error.

    Attributes:
        error: The error that every ``pdftotext`` command other than the version probe raises.
    """

    def __init__(self, error: PreparationError) -> None:
        super().__init__()
        self.error = error

    async def run(
        self,
        argv: list[str],
        cwd: Path,
        workspace: Path,
        *,
        readonly_inputs: tuple[Path, ...] = (),
        memory_mb: int | None = None,
        options: RunOptions | None = None,
    ) -> CommandResult:
        """Raise ``error`` for text extraction and answer every other command as the base does.

        The arguments are those of :meth:`CommandRunner.run`.

        Raises:
            PreparationError: ``error``, for a ``pdftotext`` command other than the probe.
        """
        if argv[0] == "pdftotext" and argv[-1] != "-v":
            raise self.error
        return await super().run(
            argv, cwd, workspace, readonly_inputs=readonly_inputs, memory_mb=memory_mb
        )


class ImageOnlyRunner(FakePdfRunner):
    """Extraction succeeds but finds no text on the page."""

    async def run(
        self,
        argv: list[str],
        cwd: Path,
        workspace: Path,
        *,
        readonly_inputs: tuple[Path, ...] = (),
        memory_mb: int | None = None,
        options: RunOptions | None = None,
    ) -> CommandResult:
        r"""Answer as the base does, except that text extraction prints only a form feed.

        The arguments are those of :meth:`CommandRunner.run`; ``pdftotext`` prints ``"\f"``.
        """
        result = await super().run(
            argv, cwd, workspace, readonly_inputs=readonly_inputs, memory_mb=memory_mb
        )
        if argv[0] == "pdftotext" and argv[-1] != "-v":
            return replace(result, stdout="\f")
        return result


class ParallelPdfTests(unittest.IsolatedAsyncioTestCase):
    """Overlap, ordering, failure and cancellation of PDF tool work on two PDFs."""

    async def asyncSetUp(self) -> None:
        """Create a left and a right ``document.pdf`` in separate directories."""
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        (self.root / "left").mkdir()
        (self.root / "right").mkdir()
        # Identical basenames must be safe in the shared frozen-input store.
        self.left = self.root / "left/document.pdf"
        self.right = self.root / "right/document.pdf"
        self.left.write_bytes(b"%PDF-left")
        self.right.write_bytes(b"%PDF-right")

    async def asyncTearDown(self) -> None:
        """Remove the temporary directory."""
        self.temporary.cleanup()

    async def test_serial_parallel_and_standalone_findings_are_identical(self) -> None:
        results = []
        options = PdfInspectionOptions(
            expected_page_width_pt=COMPARISON_PAGE_SIZE_PT[0],
            expected_page_height_pt=COMPARISON_PAGE_SIZE_PT[1],
            require_embedded_fonts=True,
            forbid_attachments=True,
            min_image_dpi=300,
        )
        for index, budget in enumerate(
            (None, ResourceBudget(1, 1024), ResourceBudget(4, 1024, render_jobs=2))
        ):
            runner = RecordingPdfRunner(changed_pages=(1, 3))
            inspected = await inspect_pdf_inventory(
                self.left, self.root / f"inspect-{index}", runner, 2, options=options, budget=budget
            )
            compared = await compare_pdfs(
                self.left, self.right, self.root / f"compare-{index}", runner, budget=budget
            )
            results.append(
                ([asdict(item) for item in inspected], [asdict(item) for item in compared])
            )
            if budget is None or budget.cpu_slots == 1:
                self.assertEqual(runner.peak, 1)
        self.assertEqual(results[0], results[1])
        self.assertEqual(results[1], results[2])

    async def test_inventory_operations_overlap_only_after_page_preflight(self) -> None:
        runner = RecordingPdfRunner()
        ready, release = asyncio.Event(), asyncio.Event()
        started: set[str] = set()
        properties_seen = False

        async def hook(argv, _workspace, _inputs):
            nonlocal properties_seen
            if argv[0] == "pdfinfo" and "-box" not in argv:
                properties_seen = True
                return
            self.assertTrue(properties_seen)
            started.add(argv[0])
            if len(started) == 4:
                ready.set()
            await release.wait()

        runner.hook = hook
        execution = asyncio.create_task(
            inspect_pdf_inventory(
                self.left, self.root / "inspect", runner, budget=ResourceBudget(4, 1024)
            )
        )
        try:
            await asyncio.wait_for(ready.wait(), 2)
            self.assertEqual(started, {"pdfinfo", "pdffonts", "pdftotext", "pdfdetach"})
            self.assertEqual(runner.active, 4)
        finally:
            release.set()
        findings = await execution
        self.assertEqual(
            next(item for item in findings if item.rule == "pdf.images").status, "passed"
        )
        self.assertEqual(runner.active, 0)

    async def test_comparison_side_preflights_overlap(self) -> None:
        runner = RecordingPdfRunner()
        ready, release = asyncio.Event(), asyncio.Event()
        sides: set[bytes] = set()

        async def hook(argv, _workspace, inputs):
            if argv[0] == "pdfinfo" and "-box" not in argv:
                sides.add(inputs[0].read_bytes())
                if len(sides) == 2:
                    ready.set()
                await release.wait()

        runner.hook = hook
        execution = asyncio.create_task(
            compare_pdfs(
                self.left, self.right, self.root / "compare", runner, budget=ResourceBudget(4, 1024)
            )
        )
        try:
            await asyncio.wait_for(ready.wait(), 2)
            self.assertEqual(sides, {b"%PDF-left", b"%PDF-right"})
        finally:
            release.set()
        self.assertTrue(all(item.status == "passed" for item in await execution))

    async def test_render_cap_overlap_ordering_and_prompt_raster_release(self) -> None:
        runner = RecordingPdfRunner(changed_pages=(1, 2, 3))
        budget = ResourceBudget(4, 1024, render_jobs=2)
        first_two, third_started = asyncio.Event(), asyncio.Event()
        release_first, release_second = asyncio.Event(), asyncio.Event()
        started: set[int] = set()

        async def hook(argv, _workspace, inputs):
            if argv[0] != "pdftoppm" or b"right" in inputs[0].read_bytes():
                return
            page = int(argv[argv.index("-f") + 1])
            started.add(page)
            if {1, 2} <= started:
                first_two.set()
            if page == 1:
                await release_first.wait()
            elif page == 2:
                await release_second.wait()
            elif page == 3:
                third_started.set()

        runner.hook = hook
        work = self.root / "compare"
        execution = asyncio.create_task(
            compare_pdfs(self.left, self.right, work, runner, budget=budget)
        )
        try:
            await asyncio.wait_for(first_two.wait(), 2)
            self.assertEqual(runner.active_renders, 2)
            self.assertFalse(third_started.is_set())
            release_second.set()
            await asyncio.wait_for(third_started.wait(), 2)
            self.assertFalse((work / "page-0002").exists())
        finally:
            release_first.set()
            release_second.set()
        findings = await execution
        rendered = next(item for item in findings if item.rule == "compare.rendering")
        self.assertEqual(rendered.details["changed_pages"], [1, 2, 3])
        measurements = rendered.details["measurements"]
        assert isinstance(measurements, list)
        self.assertEqual([item["page"] for item in measurements], [1, 2, 3])
        self.assertEqual(runner.render_completions[0], 2)
        self.assertEqual(runner.peak_renders, 2)
        self.assertEqual(runner.render_memory_limits, [128] * 6)
        self.assertEqual(budget.statistics()["peak_renders"], 2)
        self.assertFalse(list(work.glob("page-*")))
        self.assertFalse(list(work.rglob("*.ppm")))

    async def test_concurrent_comparisons_reuse_frozen_inputs_versions_and_isolate_outputs(
        self,
    ) -> None:
        runner = RecordingPdfRunner()
        budget = ResourceBudget(4, 1024, render_jobs=2)
        first, second, inspection = await asyncio.gather(
            compare_pdfs(self.left, self.right, self.root / "first", runner, budget=budget),
            compare_pdfs(self.left, self.right, self.root / "second", runner, budget=budget),
            inspect_pdf_inventory(self.left, self.root / "inspection", runner, budget=budget),
        )
        self.assertEqual(first, second)
        frozen = {source for _argv, _work, sources in runner.records for source in sources}
        self.assertEqual(len(frozen), 2)
        self.assertEqual({source.read_bytes() for source in frozen}, {b"%PDF-left", b"%PDF-right"})
        self.assertTrue(all(source not in (self.left, self.right) for source in frozen))
        workspaces = [work for _argv, work, _sources in runner.records]
        self.assertEqual(len(workspaces), len(set(workspaces)))
        for _argv, work, sources in runner.records:
            self.assertTrue(all(work not in source.parents for source in sources))
        probes = Counter(argv[0] for argv, _work, _sources in runner.records if argv[-1] == "-v")
        self.assertEqual(
            probes,
            Counter(
                dict.fromkeys(
                    ("pdfinfo", "pdftotext", "pdftoppm", "pdffonts", "pdfdetach", "pdfimages"), 1
                )
            ),
        )
        tools = next(item.details["tools"] for item in first if item.rule == "compare.tools")
        assert isinstance(tools, dict)
        self.assertEqual(set(tools), {"pdfinfo", "pdftotext", "pdftoppm"})
        inspection_tools = next(
            item.details["tools"] for item in inspection if item.rule == "pdf.tools"
        )
        assert isinstance(inspection_tools, dict)
        self.assertNotIn("pdftoppm", inspection_tools)
        tools["pdfinfo"]["version"].append("edited report")
        self.assertNotIn("edited report", runner.tool_versions["pdfinfo"].version)
        other_tools = next(item.details["tools"] for item in second if item.rule == "compare.tools")
        assert isinstance(other_tools, dict)
        self.assertNotIn("edited report", other_tools["pdfinfo"]["version"])

    async def test_failed_inventory_waits_for_siblings_and_preserves_their_findings(self) -> None:
        runner = RecordingPdfRunner()
        text_started, font_failed, release = asyncio.Event(), asyncio.Event(), asyncio.Event()

        async def hook(argv, _workspace, _inputs):
            if argv[0] == "pdftotext":
                text_started.set()
                await release.wait()
            elif argv[0] == "pdffonts":
                font_failed.set()
                raise PreparationError("Font inventory unavailable")

        runner.hook = hook
        execution = asyncio.create_task(
            inspect_pdf_inventory(
                self.left,
                self.root / "inspect",
                runner,
                options=PdfInspectionOptions(require_embedded_fonts=True),
                budget=ResourceBudget(4, 1024),
            )
        )
        try:
            await asyncio.wait_for(asyncio.gather(text_started.wait(), font_failed.wait()), 2)
            self.assertFalse(execution.done())
        finally:
            release.set()
        by_rule = {item.rule: item for item in await execution}
        self.assertEqual(by_rule["pdf.font_embedding"].status, "inconclusive")
        self.assertEqual(by_rule["pdf.text"].status, "passed")
        self.assertEqual(by_rule["pdf.images"].status, "passed")
        self.assertEqual(runner.active, 0)

    async def test_failed_page_preserves_completed_evidence_and_drains_other_pages(self) -> None:
        runner = RecordingPdfRunner(changed_pages=(2,))
        failed, sibling_started, release = asyncio.Event(), asyncio.Event(), asyncio.Event()

        async def hook(argv, workspace, _inputs):
            if argv[0] != "pdftoppm":
                return
            page = int(argv[argv.index("-f") + 1])
            if page == 1:
                (workspace / "page.ppm").write_bytes(b"partial")
                failed.set()
                raise PreparationError("Page renderer failed")
            if page == 2:
                sibling_started.set()
                await release.wait()

        runner.hook = hook
        work = self.root / "compare"
        execution = asyncio.create_task(
            compare_pdfs(
                self.left, self.right, work, runner, budget=ResourceBudget(4, 1024, render_jobs=2)
            )
        )
        try:
            await asyncio.wait_for(asyncio.gather(failed.wait(), sibling_started.wait()), 2)
            self.assertFalse(execution.done())
        finally:
            release.set()
        by_rule = {item.rule: item for item in await execution}
        self.assertEqual(by_rule["compare.page_count"].status, "passed")
        self.assertEqual(by_rule["compare.text"].status, "passed")
        self.assertNotIn("compare.rendering", by_rule)
        unavailable = by_rule["compare.unavailable"]
        self.assertEqual(unavailable.status, "inconclusive")
        self.assertEqual(unavailable.severity, "error")
        self.assertEqual(unavailable.details["completed_pages"], [2, 3])
        self.assertEqual(unavailable.details["unavailable_pages"], [1])
        self.assertEqual(unavailable.details["known_changed_pages"], [2])
        self.assertEqual(runner.active, 0)
        self.assertFalse(list(work.rglob("*.ppm")))

    async def test_text_and_geometry_failures_preserve_independent_measurements(self) -> None:
        for index, failed_tool in enumerate(("pdftotext", "geometry")):
            runner = RecordingPdfRunner()

            async def hook(argv, _workspace, inputs, failed_tool=failed_tool):
                if b"right" not in inputs[0].read_bytes():
                    return
                if argv[0] == failed_tool or (failed_tool == "geometry" and "-box" in argv):
                    raise PreparationError("Required measurement unavailable")

            runner.hook = hook
            findings = await compare_pdfs(
                self.left,
                self.right,
                self.root / str(index),
                runner,
                budget=ResourceBudget(4, 1024, render_jobs=2),
            )
            by_rule = {item.rule: item for item in findings}
            self.assertEqual(by_rule["compare.page_count"].status, "passed")
            self.assertEqual(by_rule["compare.unavailable"].status, "inconclusive")
            if failed_tool == "pdftotext":
                self.assertNotIn("compare.text", by_rule)
                self.assertEqual(by_rule["compare.rendering"].status, "passed")
            else:
                self.assertNotIn("compare.rendering", by_rule)
                self.assertEqual(by_rule["compare.text"].status, "passed")
                self.assertFalse(any(argv[0] == "pdftoppm" for argv in runner.commands))

    async def test_repeated_cancellation_reaps_workers_before_releasing_rasters_and_leases(
        self,
    ) -> None:
        runner = RecordingPdfRunner()
        budget = ResourceBudget(4, 1024, render_jobs=2)
        both_started, both_cleaning, cleanup_release = (
            asyncio.Event(),
            asyncio.Event(),
            asyncio.Event(),
        )
        started: set[int] = set()
        cleaning: set[int] = set()

        async def hook(argv, workspace, _inputs):
            if argv[0] != "pdftoppm":
                return
            page = int(argv[argv.index("-f") + 1])
            (workspace / "page.ppm").write_bytes(b"partial")
            started.add(page)
            if len(started) == 2:
                both_started.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                cleaning.add(page)
                if len(cleaning) == 2:
                    both_cleaning.set()
                cleanup = asyncio.create_task(cleanup_release.wait())
                while not cleanup.done():
                    try:
                        await asyncio.shield(cleanup)
                    except asyncio.CancelledError:
                        continue
                raise

        runner.hook = hook
        work = self.root / "compare"
        execution = asyncio.create_task(
            compare_pdfs(self.left, self.right, work, runner, budget=budget)
        )
        try:
            await asyncio.wait_for(both_started.wait(), 2)
            execution.cancel()
            await asyncio.wait_for(both_cleaning.wait(), 2)
            execution.cancel()
            self.assertFalse(execution.done())
            self.assertEqual(len(list(work.rglob("*.ppm"))), 2)
        finally:
            cleanup_release.set()
        with self.assertRaises(asyncio.CancelledError):
            await asyncio.wait_for(execution, 2)
        self.assertEqual(started, {1, 2})
        self.assertEqual(runner.active, 0)
        self.assertFalse(list(work.rglob("*.ppm")))
        self.assertEqual(budget.statistics()["active_cpu"], 0)
        self.assertEqual(budget.statistics()["active_memory_mb"], 0)
        self.assertEqual(budget.statistics()["queued"], 0)

    async def test_geometry_memory_request_rejects_rendering_before_launch(self) -> None:
        runner = RecordingPdfRunner(pages=1)
        runner.page_size_pt = (612, 792)
        required = pair_memory_mb(runner.page_size_pt, runner.page_size_pt)
        self.assertGreater(required, 128)
        budget = ResourceBudget(4, required - 1, render_jobs=4)
        findings = await compare_pdfs(
            self.left, self.right, self.root / "compare", runner, budget=budget
        )
        by_rule = {item.rule: item for item in findings}
        self.assertEqual(by_rule["compare.text"].status, "passed")
        self.assertNotIn("compare.rendering", by_rule)
        self.assertIn(f"{required} MiB", by_rule["compare.unavailable"].message)
        self.assertFalse(any(argv[0] == "pdftoppm" for argv in runner.commands))

    async def test_standalone_pdf_reports_source_only_settings_as_not_run(self) -> None:
        settings = Settings(
            match_source_pdf_metadata=("title",),
            pdf_checks=PdfCheckOptions(require_embedded_figure_fonts=True),
            included_figure_artwork=PdfArtworkOptions(classify_artwork=True),
        )
        empty = AsyncMock(return_value=[])
        with (
            patch("latexprep.workflow.pdf_pipeline.inspect_pdf_inventory", new=empty),
            patch("latexprep.workflow.pdf_pipeline.measure_pdf_policies", new=empty),
            patch("latexprep.workflow.pdf_pipeline.inspect_pdf_artwork", new=empty),
            patch("latexprep.workflow.pdf_pipeline.inspect_pdf_structure", new=empty),
        ):
            findings = await run_standalone_pdf_checks(
                self.left,
                self.root / "standalone",
                ToolRunner(),
                pdf_check_settings(settings),
                ResourceBudget(2, 1024),
            )
        self.assertEqual(
            [item.rule for item in findings],
            ["pdf.metadata_agreement", "pdf.included_figure_fonts", "pdf.artwork_input_scope"],
        )
        for item in findings:
            self.assertEqual((item.severity, item.status), ("info", "skipped"))
            self.assertIn("requires a source project; not run for a standalone PDF", item.message)
        self.assertFalse(has_blockers(findings))

    async def test_pdf_privacy_scan_names_a_safe_cause_for_missing_extraction(self) -> None:
        settings = pdf_check_settings(
            Settings(submission_checks=SubmissionOptions(identity_terms=("Ada Lovelace",)))
        )
        empty = AsyncMock(return_value=[])
        cases = (
            (
                ToolUnavailableError("Required tool is unavailable: pdftotext.", "pdftotext"),
                "pdftotext is not installed",
            ),
            (
                PreparationError("pdftotext failed (1): Syntax Error: private manuscript sentence"),
                "the raw tool message is withheld",
            ),
            # Only the structured error names a missing tool; wording alone never does.
            (
                PreparationError("Required tool is unavailable: pdftotext. Install it explicitly."),
                "the raw tool message is withheld",
            ),
        )
        for index, (error, expected) in enumerate(cases):
            runner = FailingTextRunner(error)
            with (
                self.subTest(message=str(error)),
                patch("latexprep.workflow.pdf_pipeline.inspect_pdf_inventory", new=empty),
                patch("latexprep.workflow.pdf_pipeline.measure_pdf_policies", new=empty),
                patch("latexprep.workflow.pdf_pipeline.inspect_pdf_artwork", new=empty),
                patch("latexprep.workflow.pdf_pipeline.inspect_pdf_structure", new=empty),
            ):
                findings = await run_standalone_pdf_checks(
                    self.left,
                    self.root / f"privacy-{index}",
                    runner,
                    settings,
                    ResourceBudget(2, 1024),
                )
            [finding] = [item for item in findings if item.rule == "submission.pdf_identity_terms"]
            self.assertEqual(finding.status, "inconclusive")
            self.assertIn(expected, finding.message)
            extraction_failure = finding.details["extraction_failure"]
            assert isinstance(extraction_failure, str)
            self.assertIn(expected, extraction_failure)
            self.assertNotIn("private manuscript sentence", str(finding))
        # An image-only PDF has nothing to extract but no tool failed: no cause is claimed.
        with (
            patch("latexprep.workflow.pdf_pipeline.inspect_pdf_inventory", new=empty),
            patch("latexprep.workflow.pdf_pipeline.measure_pdf_policies", new=empty),
            patch("latexprep.workflow.pdf_pipeline.inspect_pdf_artwork", new=empty),
            patch("latexprep.workflow.pdf_pipeline.inspect_pdf_structure", new=empty),
        ):
            findings = await run_standalone_pdf_checks(
                self.left,
                self.root / "privacy-empty",
                ImageOnlyRunner(),
                settings,
                ResourceBudget(2, 1024),
            )
        [finding] = [item for item in findings if item.rule == "submission.pdf_identity_terms"]
        self.assertNotIn("extraction_failure", finding.details)
        self.assertIn("unavailable or empty", finding.message)

    def test_raster_pixels_cannot_exceed_geometry_reservation(self) -> None:
        raster = self.root / "oversized.ppm"
        raster.write_bytes(b"P6\n2 2\n255\n" + b"\0" * 12)
        with self.assertRaisesRegex(PreparationError, "oversized raster dimensions"):
            read_pnm_raster(raster, channels=3, max_pixels=1)


if __name__ == "__main__":
    unittest.main()
