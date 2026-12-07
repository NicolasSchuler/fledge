"""Visual previews of the pages a PDF comparison found different.

The preview descriptors serialize only the fields that are set. Pages are captured after every
page was measured and within the page and byte limits of the store; a failed preview leaves the
comparison findings in place, and a cancelled one releases its scratch files and resource lease.
"""

from __future__ import annotations

import asyncio
import json
import shutil
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from typing import Any

from latexprep.checks.pdf.comparison import compare_pdfs
from latexprep.checks.pdf.geometry import COMPARISON_DPI, measurement_raster_size
from latexprep.core.errors import PreparationError
from latexprep.core.options.workflow_options import ComparisonOptions
from latexprep.core.pdf_previews import PdfPreviewStore, PreviewPage, PreviewSide, PreviewStatus
from latexprep.core.png_support import encode_gray_png
from latexprep.core.resource_budget import ResourceBudget
from latexprep.runtime.command_runner import CommandResult
from tests.fakes import ToolCall
from tests.pdf_fakes import COMPARISON_PAGE_SIZE_PT, FakePdfRunner, geometry
from tests.support import PNG


def _comparisons(store: PdfPreviewStore) -> list[dict[str, Any]]:
    """Return the comparison list from ``store.summary()`` after checking its type."""
    comparisons = store.summary()["comparisons"]
    assert isinstance(comparisons, list)
    return comparisons


def page_png(size: tuple[int, int]) -> bytes:
    """Return a white PNG of the given width and height in pixels."""
    width, height = size
    return encode_gray_png(width, height, b"\xff" * (width * height))


PAGE_PIXELS = measurement_raster_size(COMPARISON_PAGE_SIZE_PT, COMPARISON_DPI)
PAGE_PNG = page_png(PAGE_PIXELS)


class PreviewRunner(FakePdfRunner):
    """Poppler output for two PDFs that also renders PNG previews with ``pdftoppm -png``.

    The PDF that contains "right" has ``pages_right`` pages and the other ``pages_left``.
    A PNG render writes a page-sized PNG (or ``png`` when supplied) and awaits ``png_hook``.

    Args:
        **kwargs: The keyword arguments of :class:`FakePdfRunner`.

    Attributes:
        pages_left: The page count of the PDF that does not contain "right".
        png: The PNG bytes to override the page-sized render, or ``None``.
        png_error: Whether a PNG render raises :class:`PreparationError` after writing.
        resize: Whether the CropBox of the PDF that contains "right" is two points shorter.
        png_hook: An async function without arguments that each PNG render awaits, or
            ``None``.
    """

    def __init__(self, *, pages_left=1, png=None, png_error=False, resize=False, **kwargs):
        super().__init__(**kwargs)
        self.pages_left = pages_left
        self.png = png
        self.png_error = png_error
        self.resize = resize
        self.png_hook = None

    def page_size(self, *, right: bool) -> tuple[float, float]:
        """Return the CropBox dimensions, with a shorter right page when resized."""
        width, height = super().page_size(right=right)
        return (width, height - 2) if right and self.resize else (width, height)

    async def run(
        self, argv, cwd, workspace, *, readonly_inputs=(), memory_mb=None, options=None
    ) -> CommandResult:
        """Render a PNG preview, or answer the command with this runner's pages and text.

        The arguments are those of :meth:`CommandRunner.run`; a preview is written into
        ``workspace``. A PNG render returns an empty successful result, and any other command
        the output of :class:`FakePdfRunner` with the page count, page sizes and text of this
        runner.

        Raises:
            PreparationError: A PNG render with ``png_error`` set, or with ``pdftoppm`` missing.
        """
        if argv[0] == "pdftoppm" and "-png" in argv:
            self.require_frozen(readonly_inputs)
            self.calls.append(ToolCall(list(argv), workspace, readonly_inputs))
            (workspace / "page.png").write_bytes(self.png_bytes(argv, readonly_inputs))
            if self.png_hook:
                await self.png_hook()
            if self.png_error or self.missing == "pdftoppm":
                raise PreparationError(f"Preview failure at {workspace}")
            return CommandResult(0, "", "", resolved_command=argv)
        result = await super().run(
            argv,
            cwd,
            workspace,
            readonly_inputs=readonly_inputs,
            memory_mb=memory_mb,
        )
        if argv[-1] == "-v":
            return result
        right = any(b"right" in path.read_bytes() for path in readonly_inputs)
        pages = self.pages_right if right else self.pages_left
        if argv[0] == "pdfinfo":
            output = f"Pages: {pages}\n"
            if "-box" in argv:
                output += geometry(pages=pages, size=self.page_size(right=right))
            result = replace(result, stdout=output)
        elif argv[0] == "pdftotext":
            text = "Changed" if right and self.text_changed else "Text"
            result = replace(result, stdout=f"{text}\n\f" * pages)
        return result

    def png_bytes(self, argv: list[str], readonly_inputs: tuple[Path, ...]) -> bytes:
        """Return the override PNG or a page-sized PNG at the requested resolution."""
        if self.png is not None:
            return self.png
        right = any(b"right" in path.read_bytes() for path in readonly_inputs)
        dpi = int(argv[argv.index("-r") + 1])
        return page_png(measurement_raster_size(self.page_size(right=right), dpi))


class PreviewDescriptorTests(unittest.TestCase):
    """The report form of the preview side and page descriptors."""

    def test_descriptors_serialize_optional_fields_only_when_they_are_set(self) -> None:
        captured = PreviewSide(
            True, (612, 792), PreviewStatus.CAPTURED, image_id="pdf-preview-0001-left"
        )
        captured.pixels = (3, 4)
        self.assertEqual(
            captured.to_report(),
            {
                "present": True,
                "dimensions_pt": [612, 792],
                "image_id": "pdf-preview-0001-left",
                "status": "captured",
                "pixels": [3, 4],
            },
        )
        absent = PreviewSide(False, None, PreviewStatus.MISSING)
        self.assertEqual(
            absent.to_report(),
            {"present": False, "dimensions_pt": None, "image_id": None, "status": "missing"},
        )
        page = PreviewPage(
            4,
            text_changed=None,
            rendering_changed=True,
            text_only=False,
            page_dimensions_changed=None,
            page_count_changed=True,
            within_render_tolerance=None,
            left=absent,
            right=captured,
        )
        self.assertEqual(
            list(page.to_report()),
            [
                "page",
                "text_changed",
                "rendering_changed",
                "text_only",
                "page_dimensions_changed",
                "page_count_changed",
                "within_render_tolerance",
                "status",
                "left",
                "right",
            ],
        )
        page.status = PreviewStatus.OMITTED
        page.omission_reason = "The shared preview page or byte limit was reached."
        self.assertEqual(page.to_report()["omission_reason"], page.omission_reason)
        self.assertEqual([name for name, _ in page.sides()], ["left", "right"])


class PdfPreviewTests(unittest.IsolatedAsyncioTestCase):
    """Preview capture during PDF comparisons, its limits and its failures."""

    async def asyncSetUp(self) -> None:
        """Create ``left.pdf`` and ``right.pdf`` in a temporary directory."""
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.left, self.right = self.root / "left.pdf", self.root / "right.pdf"
        self.left.write_bytes(b"%PDF-left")
        self.right.write_bytes(b"%PDF-right")

    async def asyncTearDown(self) -> None:
        """Remove the temporary directory."""
        self.temporary.cleanup()

    async def compare(self, runner, store=None, name="compare", budget=None):
        """Compare ``left.pdf`` with ``right.pdf``.

        Args:
            runner: The runner that answers the tool commands.
            store: The preview store that collects the previews of a comparison of
                ``main.tex`` at the ``prepared`` stage, or ``None`` for no previews.
            name: The name of the work directory below the temporary root.
            budget: The resource budget of the comparison, or ``None``.

        Returns:
            The result of :func:`compare_pdfs`.
        """
        return await compare_pdfs(
            self.left,
            self.right,
            self.root / name,
            runner,
            previews=store.for_comparison("prepared", "main.tex") if store is not None else None,
            budget=budget,
        )

    async def test_visual_difference_captured_after_all_page_measurements(self) -> None:
        store = PdfPreviewStore()
        runner = PreviewRunner(raster_changed=True, pages_left=3, pages_right=3)
        findings = await self.compare(runner, store, budget=ResourceBudget(4, 1024, render_jobs=2))
        self.assertEqual(
            next(f.status for f in findings if f.rule == "compare.rendering"), "failed"
        )
        pages = _comparisons(store)[0]["pages"]
        self.assertEqual([page["page"] for page in pages], [1, 2, 3])
        self.assertTrue(all(page["rendering_changed"] for page in pages))
        self.assertTrue(all(not page["text_only"] for page in pages))
        render_commands = [
            argv for argv in runner.commands if argv[0] == "pdftoppm" and argv[-1] != "-v"
        ]
        self.assertEqual(sum("-png" not in argv for argv in render_commands), 6)
        self.assertEqual(sum("-png" in argv for argv in render_commands), 6)
        first_png = next(i for i, argv in enumerate(render_commands) if "-png" in argv)
        self.assertEqual(first_png, 6)
        for page in pages:
            for side in ("left", "right"):
                self.assertEqual(store.images[page[side]["image_id"]], PAGE_PNG)
                self.assertEqual(page[side]["pixels"], list(PAGE_PIXELS))
        self.assertFalse(list((self.root / "compare").glob("preview-*")))
        self.assertFalse(list((self.root / "compare").rglob("*.ppm")))
        shutil.rmtree(self.root / "compare")
        summary = json.dumps(store.summary())
        self.assertNotIn(str(self.root), summary)
        self.assertEqual(len(store.images), 6)

    async def test_text_only_difference_uses_matching_visuals_and_keeps_failed_verdict(self):
        store = PdfPreviewStore()
        findings = await self.compare(PreviewRunner(text_changed=True), store)
        by_rule = {finding.rule: finding for finding in findings}
        self.assertEqual(by_rule["compare.text"].status, "failed")
        self.assertEqual(by_rule["compare.rendering"].status, "passed")
        page = _comparisons(store)[0]["pages"][0]
        self.assertTrue(page["text_only"])
        self.assertFalse(page["rendering_changed"])
        self.assertEqual(store.images[page["left"]["image_id"]], PAGE_PNG)
        self.assertEqual(store.images[page["right"]["image_id"]], PAGE_PNG)

    async def test_page_count_difference_marks_absent_side_and_captures_present_page(self):
        store = PdfPreviewStore()
        findings = await self.compare(PreviewRunner(pages_right=2), store)
        self.assertEqual(
            next(f.status for f in findings if f.rule == "compare.page_count"), "failed"
        )
        page = _comparisons(store)[0]["pages"][0]
        self.assertEqual(page["page"], 2)
        self.assertTrue(page["page_count_changed"])
        self.assertEqual(page["left"]["status"], "missing")
        self.assertFalse(page["left"]["present"])
        self.assertIsNone(page["left"]["dimensions_pt"])
        self.assertEqual(page["right"]["status"], "captured")
        self.assertEqual(len(store.images), 1)

    async def test_page_dimensions_are_preserved(self):
        store = PdfPreviewStore()
        await self.compare(PreviewRunner(resize=True), store)
        page = _comparisons(store)[0]["pages"][0]
        self.assertTrue(page["page_dimensions_changed"])
        width, height = COMPARISON_PAGE_SIZE_PT
        self.assertEqual(page["left"]["dimensions_pt"], [width, height])
        self.assertEqual(page["right"]["dimensions_pt"], [width, height - 2])
        self.assertEqual(page["right"]["pixels"], [PAGE_PIXELS[0], PAGE_PIXELS[1] - 4])

    async def test_default_path_and_unchanged_comparison_do_not_capture(self):
        for index, store in enumerate((None, PdfPreviewStore())):
            runner = PreviewRunner()
            findings = await self.compare(runner, store, name=f"compare-{index}")
            self.assertTrue(all(finding.status == "passed" for finding in findings))
            self.assertFalse(any("-png" in argv for argv in runner.commands))
            if store is not None:
                self.assertEqual(_comparisons(store)[0]["status"], "unchanged")
                self.assertFalse(store.images)

    async def test_preview_page_limit_does_not_truncate_comparison_verification(self):
        runner = PreviewRunner(pages_left=10, pages_right=10, raster_changed=True)
        store = PdfPreviewStore()
        findings = await self.compare(runner, store)
        rendered = next(f for f in findings if f.rule == "compare.rendering")
        self.assertEqual(rendered.details["changed_pages"], list(range(1, 11)))
        self.assertEqual(sum("-png" in argv for argv in runner.commands), 16)
        summary = store.summary()
        self.assertEqual(summary["captured_page_pairs"], 8)
        self.assertEqual(summary["omitted_page_pairs"], 2)
        self.assertEqual(len(store.images), 16)

    async def test_global_budget_allocates_in_coordinator_order(self):
        store = PdfPreviewStore(max_page_pairs=1)
        await self.compare(PreviewRunner(text_changed=True), store, name="first")
        await self.compare(PreviewRunner(text_changed=True), store, name="second")
        comparisons = _comparisons(store)
        self.assertEqual([item["status"] for item in comparisons], ["captured", "omitted"])
        self.assertEqual(list(store.images), ["pdf-preview-0001-left", "pdf-preview-0001-right"])

    async def test_missing_renderer_and_preview_only_failure_preserve_findings(self):
        store = PdfPreviewStore()
        failed = await self.compare(PreviewRunner(text_changed=True, missing="pdftoppm"), store)
        self.assertEqual(next(f.status for f in failed if f.rule == "compare.text"), "failed")
        self.assertEqual(store.summary()["unavailable_page_pairs"], 1)
        baseline = await self.compare(PreviewRunner(text_changed=True), name="baseline")
        second_store = PdfPreviewStore()
        with_previews = await self.compare(
            PreviewRunner(text_changed=True, png_error=True), second_store, name="png-error"
        )
        self.assertEqual(baseline, with_previews)
        self.assertEqual(second_store.summary()["unavailable_page_pairs"], 1)
        self.assertNotIn(str(self.root), json.dumps(second_store.summary()))

    async def test_mis_sized_pngs_are_unavailable_without_changing_findings(self) -> None:
        baseline = await self.compare(PreviewRunner(text_changed=True), name="baseline")
        width, height = PAGE_PIXELS
        for name, image in (("undersized", PNG), ("swapped", page_png((height, width)))):
            with self.subTest(name=name):
                store = PdfPreviewStore()
                findings = await self.compare(
                    PreviewRunner(text_changed=True, png=image), store, name
                )
                self.assertEqual(findings, baseline)
                page = _comparisons(store)[0]["pages"][0]
                self.assertEqual(page["status"], "unavailable")
                self.assertEqual(page["left"]["status"], "unavailable")
                self.assertEqual(page["right"]["status"], "unavailable")
                self.assertFalse(store.images)

    async def test_unavailable_preview_does_not_replace_a_passing_tolerant_verdict(self):
        store = PdfPreviewStore()
        runner = PreviewRunner(raster_changed=True, png_error=True)
        findings = await compare_pdfs(
            self.left,
            self.right,
            self.root / "tolerant",
            runner,
            options=ComparisonOptions(max_changed_pixel_ratio=1),
            previews=store.for_comparison("prepared"),
        )
        self.assertTrue(all(finding.status == "passed" for finding in findings))
        page = _comparisons(store)[0]["pages"][0]
        self.assertTrue(page["within_render_tolerance"])
        self.assertEqual(page["status"], "unavailable")
        self.assertFalse(store.images)

    async def test_byte_limit_retains_one_side_and_omits_remaining_pages(self):
        store = PdfPreviewStore(max_total_bytes=len(PAGE_PNG))
        runner = PreviewRunner(text_changed=True, pages_left=2, pages_right=2)
        findings = await self.compare(runner, store)
        self.assertEqual(next(f.status for f in findings if f.rule == "compare.text"), "failed")
        summary = store.summary()
        self.assertEqual(summary["image_bytes"], len(PAGE_PNG))
        self.assertEqual(summary["partial_page_pairs"], 1)
        self.assertEqual(summary["omitted_page_pairs"], 1)
        self.assertEqual(len(store.images), 1)

    async def test_file_byte_limit_and_invalid_png_are_separate_preview_failures(self):
        store = PdfPreviewStore()
        runner = PreviewRunner(text_changed=True)
        runner.limits = replace(runner.limits, max_file_bytes=32)
        findings = await self.compare(runner, store)
        self.assertEqual(next(f.status for f in findings if f.rule == "compare.text"), "failed")
        self.assertEqual(store.summary()["omitted_page_pairs"], 1)
        invalid_store = PdfPreviewStore()
        await self.compare(
            PreviewRunner(text_changed=True, png=b"not a PNG"), invalid_store, name="invalid"
        )
        self.assertEqual(invalid_store.summary()["unavailable_page_pairs"], 1)
        self.assertFalse(invalid_store.images)

    async def test_cancelled_preview_renderer_releases_scratch_and_resource_lease(self):
        started = asyncio.Event()
        runner = PreviewRunner(text_changed=True)

        async def wait():
            started.set()
            await asyncio.Event().wait()

        runner.png_hook = wait
        budget = ResourceBudget(2, 1024, render_jobs=1)
        store = PdfPreviewStore()
        execution = asyncio.create_task(self.compare(runner, store, budget=budget))
        await asyncio.wait_for(started.wait(), 2)
        execution.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await execution
        self.assertFalse(list((self.root / "compare").glob("preview-*")))
        self.assertEqual(budget.statistics()["active_cpu"], 0)
        self.assertEqual(budget.statistics()["active_memory_mb"], 0)
        self.assertEqual(_comparisons(store)[0]["status"], "incomplete")

    async def test_preflight_failure_records_unavailable_previews(self):
        store = PdfPreviewStore()
        await self.compare(PreviewRunner(missing="pdfinfo"), store)
        self.assertEqual(_comparisons(store)[0]["status"], "unavailable")
        self.assertFalse(store.images)
