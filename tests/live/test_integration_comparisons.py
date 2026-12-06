"""Opt-in live checks of PDF comparisons, accepted exceptions, previews and repeated baselines.

Each test builds real documents with TeX in the sandbox and measures them with Poppler, and
verifies one documented claim about how Fledge compares PDFs or keeps visual evidence: a
supplied reference PDF, an accepted comparison exception with HTML previews, grayscale page
previews, and repeated baseline builds.
"""

from __future__ import annotations

import base64
import json
import re
import tempfile
import unittest
import zipfile
from dataclasses import asdict
from pathlib import Path
from typing import Any, NamedTuple

from click.testing import CliRunner

from latexprep.checks.pdf.comparison import compare_pdfs
from latexprep.checks.pdf.geometry import COMPARISON_DPI
from latexprep.checks.pdf.tools import (
    DOCUMENT,
    PdfToolSession,
    raster_filename,
    render_page_argv,
    render_pages_argv,
    rendered_page_files,
)
from latexprep.cli import cli
from latexprep.core.options.pdf_artwork_options import PdfArtworkOptions
from latexprep.core.options.workflow_options import WorkflowOptions
from latexprep.core.png_support import iter_png_chunks, read_png_header
from latexprep.core.report import Outcome, RedactedReport, Report
from latexprep.core.settings import Settings
from latexprep.workflow.job_context import JobCommand, JobRequest
from latexprep.workflow.job_execution import JobExecution
from tests.live_support import (
    LIVE_BUILD_EPOCH,
    LIVE_JOB_TIMEOUT_SECONDS,
    AsyncLiveProjectTestCase,
    LiveProjectTestCase,
    blocking_summary,
    finding_statuses,
    live_settings,
    run_job_sync,
)
from tests.page_render_fakes import multi_page_pdf
from tests.support import live_test, write_file, write_project

# The stages that comparison findings record, as reports and review decisions name them.
# Written out rather than imported, so that renaming a stage fails these tests.
REFERENCE_VERSUS_BASELINE = "supplied PDF versus baseline"
BASELINE_VERSUS_PREPARED = "baseline versus prepared"
PREPARED_VERSUS_ARCHIVE = "prepared versus archive rebuild"
FIRST_BASELINE_REPEAT = "baseline repeat 2"
# Comparison rules that record the comparison itself rather than a result of it.
_COMPARISON_RECORDS = frozenset({"compare.tools", "compare.baseline_stability"})
# The results of comparing two PDFs, by rule: page count (CMP001), extracted text (CMP002)
# and exact renders (CMP003).
ALL_MATCH = {
    "compare.page_count": ["passed"],
    "compare.text": ["passed"],
    "compare.rendering": ["passed"],
}
WORDING_CHANGED = {
    "compare.page_count": ["passed"],
    "compare.text": ["failed"],
    "compare.rendering": ["failed"],
}
_EMBEDDED_PNG = re.compile(r"data:image/png;base64,([A-Za-z0-9+/=]+)")
# The PNG file signature, written out rather than imported from the code under test.
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
# More chunks than a page image of a renderer holds: pdftoppm splits its pixel data
# into many IDAT chunks.
_MAX_PNG_CHUNKS = 4096

# Settings for `fledge prepare`: a guarded edit of the cited entry's title, which changes the
# rendered reference list, so the baseline and prepared PDFs differ in text and pixels.
TITLE_EDIT = f"""\
source_date_epoch = {LIVE_BUILD_EPOCH}
job_timeout_seconds = {LIVE_JOB_TIMEOUT_SECONDS}

[[bibliography_transform.field_edits]]
key = "knuth1984"
field = "title"
expected = "The {{TeXbook}}"
replacement = "The {{TeXbook}}, revised"
"""
REVISED_TITLE = "The {TeXbook}, revised"
# Two eligible decisions for that difference, and one for the archive rebuild comparison.
# That comparison passes, so its decision can change nothing and is reported as ineligible.
REVIEW_DECISIONS = """
[[reporting.accepted_exceptions]]
code = "CMP002"
stage = "baseline versus prepared"
reason = "Reviewed: the reference title was edited on purpose."

[[reporting.accepted_exceptions]]
code = "CMP003"
stage = "baseline versus prepared"
reason = "Reviewed: the reference title was edited on purpose."

[[reporting.accepted_exceptions]]
code = "CMP003"
stage = "prepared versus archive rebuild"
reason = "Targets the archive rebuild comparison, which passes."
"""

TWO_PAGES = (
    "\\documentclass{article}\n\\begin{document}\nFirst page.\n\\newpage\nSecond page.\n"
    "\\end{document}\n"
)


def _marker_document(marker: str) -> str:
    """Return a one-page document that prints ``marker``."""
    return (
        "\\documentclass{article}\n\\begin{document}\n"
        f"Run marker {marker}.\n\\end{{document}}\n"
    )


# pdfTeX seeds its random numbers from the clock, not from SOURCE_DATE_EPOCH, so every build
# of this document prints another number; the control prints a fixed one.
UNSTABLE_DOCUMENT = _marker_document("\\pdfuniformdeviate 1000000")
STABLE_DOCUMENT = _marker_document("123456")


def _comparison_results(report: Report | RedactedReport, stage: str | None) -> dict[str, list[str]]:
    """Collect the status of each comparison result recorded at ``stage``, by rule.

    A comparison that could not run appears as ``compare.unavailable``. The rules that record
    the comparison itself rather than a result (``_COMPARISON_RECORDS``) are left out.

    Args:
        report: The report of the run.
        stage: The stage to select; ``None`` selects results without a stage, as the
            standalone PDF check records them.

    Returns:
        The statuses of each rule in report order.
    """
    results: dict[str, list[str]] = {}
    for item in report.findings:
        if (
            item.rule.startswith("compare.")
            and item.rule not in _COMPARISON_RECORDS
            and item.stage == stage
        ):
            results.setdefault(item.rule, []).append(item.status)
    return results


def _as_reported(path: Path) -> str:
    """Return how a shareable report shows ``path``, which lies in the temporary directory."""
    return "<tmp>/" + path.relative_to(Path(tempfile.gettempdir()).resolve()).as_posix()


def _png_chunk_kinds(data: bytes) -> list[bytes]:
    """List the chunk types of a complete PNG, read after its signature and checksums verified."""
    return [chunk.kind for chunk in iter_png_chunks(data, max_chunks=_MAX_PNG_CHUNKS)]


class _CommandRun(NamedTuple):
    """What one in-process ``fledge prepare`` left behind.

    Attributes:
        exit_code: The exit code of the command.
        output: The output directory given to the command.
        report: The saved JSON report.
        html: The text of the saved HTML report.
        console: The output the command printed.
    """

    exit_code: int
    output: Path
    report: dict[str, Any]
    html: str
    console: str


@live_test("Set FLEDGE_RUN_INTEGRATION=1 for live PDF comparison, review and preview checks")
class LiveComparisonTests(LiveProjectTestCase):
    """Reference PDFs, accepted comparison exceptions, grayscale previews and repeated baselines."""

    def replace_once(self, path: Path, old: str, new: str) -> None:
        """Replace ``old`` with ``new`` in the file at ``path``, asserting that it occurs once.

        Args:
            path: The text file to edit.
            old: The text to replace.
            new: The replacement.
        """
        text = path.read_text(encoding="utf-8")
        self.assertEqual(text.count(old), 1, f"{path.name} must contain {old!r} once")
        path.write_text(text.replace(old, new), encoding="utf-8")

    def prepare_published(
        self, source: Path, name: str, settings: Settings | None = None
    ) -> RedactedReport:
        """Prepare ``source`` into the new directory ``name``; the run must pass.

        Asserts that the run publishes a ``submission.zip``.

        Args:
            source: The project to prepare.
            name: The name of the output directory in the base directory.
            settings: The settings of the job, or ``None`` for the pinned defaults.

        Returns:
            The report of the job.
        """
        report = self.prepare(source, settings, name)
        self.assertTrue((self.base / name / "submission.zip").is_file())
        return report

    def check(self, source: Path, reference: Path) -> RedactedReport:
        """Check ``source`` against the reference PDF ``reference`` and return the report."""
        return run_job_sync(
            JobRequest(JobCommand.CHECK, source, live_settings(), reference_pdf=reference)
        )

    def prepare_with_cli(self, source: Path, name: str, settings_text: str) -> _CommandRun:
        """Run ``fledge prepare`` in-process with HTML and JSON reports.

        Asserts that the JSON report was saved.

        Args:
            source: The project to prepare.
            name: The stem of the settings file, the reports and the output directory
                (``NAME-output``) in the base directory.
            settings_text: The text of the settings file.

        Returns:
            What the command left behind.
        """
        config = write_file(self.base, f"{name}.toml", settings_text)
        output = self.base / f"{name}-output"
        html, saved = self.base / f"{name}.html", self.base / f"{name}.json"
        result = CliRunner().invoke(
            cli,
            [
                *("prepare", str(source), "--main", "main.tex", "--config", str(config)),
                *("--output", str(output), "--html-report", str(html)),
                *("--json-report", str(saved), "--quiet"),
            ],
        )
        self.assertTrue(saved.is_file(), (result.output, result.exception))
        return _CommandRun(
            result.exit_code,
            output,
            json.loads(saved.read_text(encoding="utf-8")),
            html.read_text(encoding="utf-8"),
            result.output,
        )

    def assert_grayscale_pngs(self, paths: list[Path]) -> None:
        """Assert that each file is a complete 8-bit grayscale PNG whose first chunk is IHDR.

        Args:
            paths: The files, of which there must be at least one.
        """
        self.assertTrue(paths)
        for path in paths:
            with self.subTest(preview=path.name):
                data = path.read_bytes()
                self.assertEqual(data[: len(PNG_SIGNATURE)], PNG_SIGNATURE)
                kinds = _png_chunk_kinds(data)
                self.assertEqual([kinds[0], kinds[-1]], [b"IHDR", b"IEND"])
                header = read_png_header(data)
                assert header is not None
                self.assertEqual((header.bit_depth, header.color_type), (8, 0))
                self.assertGreater(min(header.width, header.height), 0)

    def assert_previews_name(self, report: Report | RedactedReport, exported: list[Path]) -> None:
        """Assert that every PDF311 finding passed and they name exactly the exported files.

        Args:
            report: The report of the run.
            exported: The preview files that the run saved.
        """
        previews = [item for item in report.findings if item.code == "PDF311"]
        self.assertEqual({item.status for item in previews}, {"passed"}, previews)
        named: list[str] = []
        for item in previews:
            artifacts = item.details["artifacts"]
            assert isinstance(artifacts, list)
            named.extend(artifacts)
        self.assertEqual(sorted(named), sorted(_as_reported(path) for path in exported))

    def assert_accepted_failures(self, report: dict[str, Any]) -> None:
        """Assert that the accepted comparison failures stay failed and carry their decision.

        The CMP002 and CMP003 findings of the baseline-versus-prepared comparison must each
        carry one ``accepted_exception`` review entry.
        """
        reviewed = [
            finding
            for finding in report["findings"]
            if finding["code"] in {"CMP002", "CMP003"}
            and finding["details"].get("stage") == BASELINE_VERSUS_PREPARED
        ]
        self.assertEqual(
            sorted((finding["code"], finding["status"]) for finding in reviewed),
            [("CMP002", "failed"), ("CMP003", "failed")],
        )
        for finding in reviewed:
            with self.subTest(code=finding["code"]):
                actions = [entry["action"] for entry in finding["details"]["review"]]
                self.assertEqual(actions, ["accepted_exception"])

    def assert_archive_decision_ineligible(self, report: dict[str, Any]) -> None:
        """Assert that the decision for the passed archive comparison is reported as ineligible."""
        archive = [
            finding
            for finding in report["findings"]
            if finding["code"] == "CMP003"
            and finding["details"].get("stage") == PREPARED_VERSUS_ARCHIVE
        ]
        self.assertEqual([finding["status"] for finding in archive], ["passed"])
        self.assertNotIn("review", archive[0]["details"])
        diagnostics = [
            (
                finding["rule"],
                finding["details"]["requested_review"]["code"],
                finding["details"]["requested_review"]["stage"],
            )
            for finding in report["findings"]
            if finding["rule"].startswith("report.review_")
        ]
        # The other two decisions matched eligible failures, so they add no diagnostic.
        self.assertEqual(
            diagnostics, [("report.review_ineligible", "CMP003", PREPARED_VERSUS_ARCHIVE)]
        )

    def assert_previews_embedded(self, run: _CommandRun) -> None:
        """Assert that the HTML embeds before and after pages and the JSON describes them.

        The JSON describes the captured pages without their bytes.
        """
        images = [base64.b64decode(data) for data in _EMBEDDED_PNG.findall(run.html)]
        self.assertGreaterEqual(len(images), 2)
        for image in images:
            self.assertEqual(image[: len(PNG_SIGNATURE)], PNG_SIGNATURE)
            kinds = _png_chunk_kinds(image)
            self.assertEqual([kinds[0], kinds[-1]], [b"IHDR", b"IEND"])
        summary = run.report["execution"]["pdf_previews"]
        self.assertGreaterEqual(summary["captured_page_pairs"], 1, summary)
        compared = [
            item for item in summary["comparisons"] if item["stage"] == BASELINE_VERSUS_PREPARED
        ]
        self.assertEqual(len(compared), 1, summary)
        pages = compared[0]["pages"]
        self.assertTrue(pages, compared)
        self.assertEqual({page["status"] for page in pages}, {"captured"}, pages)
        self.assertTrue(any(page["text_changed"] for page in pages), pages)

    def test_a_supplied_reference_pdf_must_match_the_build_exactly(self) -> None:
        """Check that the build must match a supplied reference PDF exactly.

        A supplied reference PDF is compared page by page, exactly, in check and pdf check.

        Documented in docs/preparation-options.md ("Reports and standalone PDF inspection")
        and docs/workflow-reference.md ("Supported source syntax"): ``--reference-pdf``
        compares page counts, extracted text and exact 144-DPI renders (CMP001 to CMP003);
        supplied reference PDFs are compared exactly, and a difference blocks the run.
        """
        # Each phase needs the PDFs prepared before it, so only the comparisons are subtests.
        source = self.copy_nested_paper()
        original = Path(self.prepare_published(source, "original").artifacts["pdf"])
        with self.subTest(phase="check against the PDF of the same sources"):
            report = self.check(source, original)
            self.assertEqual(
                _comparison_results(report, REFERENCE_VERSUS_BASELINE),
                ALL_MATCH,
                blocking_summary(report),
            )
            self.assert_outcome(report)

        self.replace_once(source / "main.tex", "A small submission", "A short submission")
        with self.subTest(phase="check after changing one word"):
            report = self.check(source, original)
            self.assertEqual(
                _comparison_results(report, REFERENCE_VERSUS_BASELINE), WORDING_CHANGED
            )
            self.assert_outcome(report, Outcome.BLOCKED)

        revised = Path(self.prepare_published(source, "revised").artifacts["pdf"])
        with self.subTest(phase="pdf check of two different PDFs"):
            report = run_job_sync(
                JobRequest(JobCommand.PDF, revised, live_settings(), reference_pdf=original)
            )
            self.assertEqual(
                _comparison_results(report, None), WORDING_CHANGED, blocking_summary(report)
            )
            self.assert_outcome(report, Outcome.BLOCKED)
        with self.subTest(phase="pdf check of one PDF against itself"):
            report = run_job_sync(
                JobRequest(JobCommand.PDF, original, live_settings(), reference_pdf=original)
            )
            self.assertEqual(_comparison_results(report, None), ALL_MATCH, blocking_summary(report))
            self.assert_outcome(report)

    def test_an_accepted_comparison_exception_releases_the_reviewed_edit(self) -> None:
        """Check that accepted exceptions release an intended change and keep its evidence visible.

        Documented in docs/preparation-options.md ("Preservation and explicit exceptions")
        and docs/reports.md ("Exit codes", "Visual PDF differences"): accepted exceptions
        keep the original failed result, a release with them reports
        ``accepted_exceptions`` (exit 2), and ineligible decisions are reported: here one
        decision targets the archive rebuild comparison, which passed, and is reported as
        ineligible. ``--html-report`` embeds before/after pages and JSON describes them in
        ``execution.pdf_previews``. Without the decisions the same edit blocks (exit 3) and
        nothing is written.
        """
        source = self.copy_nested_paper()
        with self.subTest(phase="with review decisions"):
            accepted = self.prepare_with_cli(source, "accepted", TITLE_EDIT + REVIEW_DECISIONS)
            self.assertEqual(accepted.exit_code, 2, accepted.console)
            self.assert_outcome(accepted.report, Outcome.ACCEPTED_EXCEPTIONS)
            with zipfile.ZipFile(accepted.output / "submission.zip") as archive:
                bibliography = archive.read("references/library.bib").decode("utf-8")
            self.assertIn(REVISED_TITLE, bibliography)
            self.assert_accepted_failures(accepted.report)
            self.assert_archive_decision_ineligible(accepted.report)
            self.assert_previews_embedded(accepted)

        with self.subTest(phase="without review decisions"):
            refused = self.prepare_with_cli(source, "refused", TITLE_EDIT)
            self.assertEqual(refused.exit_code, 3, refused.console)
            self.assert_outcome(refused.report, Outcome.BLOCKED)
            self.assertFalse(refused.output.exists())
            blocking = {
                (finding["code"], finding["status"])
                for finding in refused.report["findings"]
                if finding["details"].get("stage") == BASELINE_VERSUS_PREPARED
            }
            self.assertIn(("CMP002", "failed"), blocking)

    def test_grayscale_previews_are_saved_outside_the_submission_archive(self) -> None:
        """Check that grayscale previews are saved outside the submission archive.

        Grayscale previews are one PNG per page, saved beside the bundle, never inside it.

        Documented in docs/preparation-options.md ("Reports and standalone PDF inspection"):
        grayscale previews are PNG pages kept outside the source ZIP, in a new
        ``--preview-output`` directory for ``check`` and under ``previews/`` in a
        preparation output; PDF311 records each retained preview.
        """
        source = write_project(self.base / "two-pages", {"main.tex": TWO_PAGES})
        settings = live_settings(rendered_pdf_artwork=PdfArtworkOptions(grayscale_preview=True))
        directory = self.base / "gray-pages"
        report = run_job_sync(
            JobRequest(JobCommand.CHECK, source, settings, preview_output=directory)
        )
        self.assert_outcome(report)
        exported = sorted(directory.glob("*.png"))
        self.assertEqual(len(exported), 2, exported)
        self.assert_grayscale_pngs(exported)
        pages: list[int] = []
        for item in report.findings:
            if item.code == "PDF311":
                page = item.details["page"]
                assert isinstance(page, int)
                pages.append(page)
        self.assertEqual(sorted(pages), [1, 2])
        self.assert_previews_name(report, exported)

        report = self.prepare_published(source, "prepared", settings)
        bundled = sorted((self.base / "prepared" / "previews").glob("*.png"))
        self.assert_grayscale_pngs(bundled)
        self.assert_previews_name(report, bundled)
        with zipfile.ZipFile(self.base / "prepared" / "submission.zip") as archive:
            names = archive.namelist()
        self.assertEqual([name for name in names if name.lower().endswith(".png")], [], names)

    def test_repeated_baselines_block_a_document_that_builds_differently(self) -> None:
        """Check that repeated baseline builds match exactly, or preparation stops.

        Documented in docs/preparation-options.md ("Preservation and explicit exceptions"),
        docs/workflow-reference.md ("Supported source syntax") and the CMP101 catalogue
        entry: ``workflow.baseline_runs`` builds the unmodified sources again and requires
        identical page counts, text and exact renders before any transformation; a
        mismatch blocks the run (exit 3), so no bundle is written.
        """
        settings = live_settings(workflow=WorkflowOptions(baseline_runs=2))
        unstable = write_project(self.base / "unstable", {"main.tex": UNSTABLE_DOCUMENT})
        output = self.base / "unstable-output"
        report = run_job_sync(JobRequest(JobCommand.PREPARE, unstable, settings, output))
        self.assertEqual(finding_statuses(report, "CMP101"), ["failed"], blocking_summary(report))
        self.assertEqual(
            _comparison_results(report, FIRST_BASELINE_REPEAT)["compare.text"], ["failed"]
        )
        self.assert_outcome(report, Outcome.BLOCKED)
        self.assertFalse(output.exists())
        self.assertEqual(report.artifacts, {})

        stable = write_project(self.base / "stable", {"main.tex": STABLE_DOCUMENT})
        report = self.prepare_published(stable, "stable-output", settings)
        self.assertEqual(finding_statuses(report, "CMP101"), ["passed"], blocking_summary(report))
        self.assertEqual(_comparison_results(report, FIRST_BASELINE_REPEAT), ALL_MATCH)


PAGE_RANGE_PAGES = 12


@live_test("Opt-in live Poppler rendering (FLEDGE_RUN_INTEGRATION=1)")
class LivePageRangeTests(AsyncLiveProjectTestCase):
    """Real renders of a twelve-page PDF, in ranges, page by page and from remembered digests.

    A range of pages renders byte for byte like the same pages one process each, a comparison
    that renders in ranges reports what a page-by-page comparison reports, and a job that
    compares a PDF again reuses the digests of its earlier renders without changing a finding.
    """

    async def asyncSetUp(self) -> None:
        """Write ``first``, a copy of it and ``other``, which differs from it on every page."""
        self.require_tools("pdfinfo", "pdftotext", "pdftoppm")
        self.first = self.base / "first.pdf"
        self.same = self.base / "same.pdf"
        self.other = self.base / "other.pdf"
        self.first.write_bytes(multi_page_pdf(PAGE_RANGE_PAGES))
        self.same.write_bytes(multi_page_pdf(PAGE_RANGE_PAGES))
        self.other.write_bytes(multi_page_pdf(PAGE_RANGE_PAGES, variant=1))

    async def test_a_range_renders_byte_for_byte_like_single_pages(self) -> None:
        execution = JobExecution(live_settings())
        with execution.workspace("fledge-range-bytes-") as work:
            async with execution.bounded(work):
                session = await PdfToolSession.open(
                    work / "render", {"document": self.first}, execution.runner, execution.budget
                )
                ranged = await session.run_without_lease(
                    "range", render_pages_argv(1, PAGE_RANGE_PAGES, COMPARISON_DPI, "rgb", DOCUMENT)
                )
                self.assertEqual(ranged.stderr.strip(), "")
                files = rendered_page_files(
                    session.work / "range/command", "rgb", first=1, last=PAGE_RANGE_PAGES
                )
                self.assertEqual(sorted(files), list(range(1, PAGE_RANGE_PAGES + 1)))
                for page in range(1, PAGE_RANGE_PAGES + 1):
                    await session.run_without_lease(
                        f"single-{page}", render_page_argv(page, COMPARISON_DPI, "rgb", DOCUMENT)
                    )
                    single = session.work / f"single-{page}/command" / raster_filename("rgb")
                    with self.subTest(page=page):
                        self.assertEqual(files[page].read_bytes(), single.read_bytes())

    async def compare(
        self, settings_options: dict[str, int], left: Path, right: Path, *, again: bool = False
    ) -> list[list[dict[str, Any]]]:
        """Compare ``left`` with ``right`` in one job, and with ``right`` first when ``again``.

        Returns:
            The findings of each comparison, as plain data.
        """
        execution = JobExecution(live_settings(**settings_options))
        results = []
        with execution.workspace("fledge-range-compare-") as work:
            async with execution.bounded(work):
                pairs = [(left, right), *([(right, left)] if again else [])]
                for index, (one, two) in enumerate(pairs):
                    findings = await compare_pdfs(
                        one,
                        two,
                        work / f"compare-{index}",
                        execution.runner,
                        budget=execution.budget,
                    )
                    results.append([asdict(finding) for finding in findings])
        return results

    async def test_ranges_and_single_pages_give_the_same_findings(self) -> None:
        # One renderer cuts the twelve pages into ranges; eight renderers take a page each.
        ranged = await self.compare({"jobs": 1, "render_jobs": 1}, self.first, self.other)
        paged = await self.compare({"jobs": 8, "render_jobs": 8}, self.first, self.other)
        self.assertEqual(ranged, paged)
        rendering = next(item for item in ranged[0] if item["rule"] == "compare.rendering")
        self.assertEqual(rendering["status"], "failed")
        self.assertEqual(
            rendering["details"]["changed_pages"], list(range(1, PAGE_RANGE_PAGES + 1))
        )

    async def test_identical_pdfs_pass_with_ranges(self) -> None:
        (findings,) = await self.compare({"jobs": 2, "render_jobs": 2}, self.first, self.same)
        statuses = {item["rule"]: item["status"] for item in findings}
        self.assertEqual(statuses["compare.rendering"], "passed")
        self.assertEqual(statuses["compare.text"], "passed")
        self.assertEqual(statuses["compare.page_count"], "passed")

    async def test_a_second_comparison_that_reuses_digests_reports_the_same_findings(self) -> None:
        options = {"jobs": 4, "render_jobs": 2}
        together = await self.compare(options, self.first, self.other, again=True)
        (fresh,) = await self.compare(options, self.other, self.first)
        # The second comparison needed no render at all, and still says what a fresh job says.
        self.assertEqual(together[1], fresh)
        rendering = next(item for item in fresh if item["rule"] == "compare.rendering")
        self.assertEqual(
            rendering["details"]["changed_pages"], list(range(1, PAGE_RANGE_PAGES + 1))
        )


if __name__ == "__main__":
    unittest.main()
