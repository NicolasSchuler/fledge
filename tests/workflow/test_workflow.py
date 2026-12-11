"""Workflow contract tests; tool execution is replaced explicitly in these tests."""

from __future__ import annotations

import json
import shutil
import tempfile
import unittest
import zipfile
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import AsyncMock, patch

from latexprep.build.build_result import BuildResult, BuildTools
from latexprep.cli import main
from latexprep.core.errors import PreparationError, RequestError
from latexprep.core.findings import Finding
from latexprep.core.redaction import scrub_local_paths
from latexprep.core.report import Report
from latexprep.core.settings import Settings
from latexprep.workflow.job_context import JobCommand, JobRequest
from latexprep.workflow.job_runner import run_job
from latexprep.workflow.publication import (
    DocumentResult,
    OutputTransaction,
    plan_previews,
    publish_documents,
    validate_destination,
)
from tests.support import controlled_backends, sectioned_project


class WorkflowTests(unittest.IsolatedAsyncioTestCase):
    """Whole jobs through :func:`run_job`, with a controlled build backend where one builds.

    The cases cover identical bundles from serial and parallel runs, blocked runs that release
    no output, the diagnostics a failed baseline build keeps, the ``bib`` command, which skips
    root discovery and the reference PDF, and main-file selection before any tool runs.
    """

    async def test_flat_bundle_from_exact_extraction_and_serial_equivalence(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            source = base / "input"
            sectioned_project(source)
            (source / "data.txt").write_text("0" * 100_000)
            original = {p.relative_to(source): p.read_bytes() for p in source.rglob("*.tex")}
            build_inputs = []

            async def build(tree, main, work, engine, runner, **_options):
                build_inputs.append((tree, main, sorted(p.name for p in tree.rglob("*.tex"))))
                work.mkdir()
                pdf = work / "built.pdf"
                pdf.write_bytes(b"controlled fake PDF; these tests exercise orchestration only")
                return BuildResult(
                    success=True,
                    pdf=pdf,
                    findings=[],
                    recorder_project_inputs={main},
                    submission_inputs={main},
                    tools=BuildTools(),
                    command=["test-build"],
                    generated_reads=frozenset(),
                    log="",
                )

            passed = [
                Finding("pdf.comparison", "Controlled comparison", severity="info", status="passed")
            ]
            backends = controlled_backends(build=build, compare_pdfs=passed)
            first = await run_job(
                JobRequest(
                    JobCommand.PREPARE,
                    source,
                    Settings(main="./main.tex", layout="flat", jobs=1),
                    base / "serial",
                ),
                backends=backends,
            )
            second = await run_job(
                JobRequest(
                    JobCommand.PREPARE,
                    source,
                    Settings(layout="flat", jobs=3),
                    base / "parallel",
                ),
                backends=backends,
            )
            self.assertIn(first.outcome, {"passed", "passed_with_advisories"})
            self.assertEqual(first.outcome, second.outcome)
            self.assertEqual(
                (base / "serial/submission.zip").read_bytes(),
                (base / "parallel/submission.zip").read_bytes(),
            )
            self.assertEqual(
                original, {p.relative_to(source): p.read_bytes() for p in source.rglob("*.tex")}
            )
            # Baseline, prepared (flat) and archive builds for each job; staging changed
            # nothing, so the transformed rebuild is skipped.
            self.assertEqual(len(build_inputs), 6)
            self.assertNotEqual(build_inputs[0][0], build_inputs[1][0])
            self.assertNotEqual(build_inputs[1][0], build_inputs[2][0])
            self.assertEqual(build_inputs[1][2], build_inputs[2][2])
            with zipfile.ZipFile(base / "serial/submission.zip") as archive:
                self.assertTrue(all("/" not in name for name in archive.namelist()))
                self.assertEqual(len(archive.namelist()), 3)
                self.assertNotIn("data.txt", archive.namelist())
            self.assertTrue((base / "serial/report.json").is_file())

    async def test_failed_final_build_never_releases_output(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            source = base / "input"
            sectioned_project(source)
            count = 0

            async def build(tree, main, work, engine, runner, **_options):
                nonlocal count
                count += 1
                work.mkdir()
                pdf = work / "built.pdf"
                pdf.write_bytes(b"fake")
                return BuildResult(
                    success=count < 3,
                    pdf=pdf if count < 3 else None,
                    findings=[],
                    recorder_project_inputs={main},
                    submission_inputs={main},
                    tools=BuildTools(),
                    command=["test-build"],
                    generated_reads=frozenset(),
                    log="",
                )

            backends = controlled_backends(build=build)
            result = await run_job(
                JobRequest(JobCommand.PREPARE, source, Settings(layout="flat"), base / "output"),
                backends=backends,
            )
            self.assertEqual(count, 3)
            self.assertEqual(result.outcome, "blocked")
            self.assertFalse((base / "output").exists())
            self.assertEqual(result.artifacts, {})

    async def test_baseline_failure_keeps_source_diagnostics(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            sectioned_project(base / "input")
            (base / "input/sections/results.tex").write_text("TODO unfinished.\n")
            failure = BuildResult(
                success=False,
                pdf=None,
                findings=[],
                recorder_project_inputs=set(),
                tools=BuildTools(),
                command=[],
                generated_reads=frozenset(),
                log="failure",
            )
            backends = controlled_backends(build=failure)
            result = await run_job(
                JobRequest(JobCommand.CHECK, base / "input", Settings()), backends=backends
            )
            self.assertEqual(result.outcome, "blocked")
            self.assertTrue(any(item.rule == "source.edit_marker" for item in result.findings))

    async def test_failed_baseline_finding_carries_the_log_tail_when_no_other_finding_does(self):
        """Check that a failed build's finding carries the last lines of the TeX log.

        docs/reports.md promises this. When latexmk exits normally and error-level log findings
        fail the build, no finding of the build has the tail, so ``build.baseline`` carries it;
        when ``build.failed`` already does, ``build.baseline`` does not repeat it.
        """
        log = "log line\n! Emergency stop."
        latexmk_failed = Finding(
            "build.failed",
            "Build tool exited with status 12.",
            severity="error",
            details={"log_tail": "! Emergency stop."},
        )
        cases = (
            ("latexmk exited normally", [], {"build.baseline": log}),
            ("latexmk failed", [latexmk_failed], {"build.failed": "! Emergency stop."}),
        )
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            sectioned_project(base / "input")
            for case, findings, expected in cases:
                with self.subTest(case=case):
                    failure = BuildResult(success=False, findings=findings, log=log)
                    result = await run_job(
                        JobRequest(JobCommand.CHECK, base / "input", Settings()),
                        backends=controlled_backends(build=failure),
                    )
                    self.assertEqual(result.outcome, "blocked")
                    tails = {
                        item.rule: item.details["log_tail"]
                        for item in result.findings
                        if "log_tail" in item.details
                    }
                    self.assertEqual(tails, expected)

    async def test_bibliography_command_skips_root_discovery_and_the_reference_pdf(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            sectioned_project(base / "input")
            reference = base / "reference.pdf"
            reference.write_bytes(b"%PDF-fixture")
            with (
                patch(
                    "latexprep.workflow.main_selection.discover_roots",
                    side_effect=AssertionError("scan"),
                ),
                patch(
                    "latexprep.runtime.runner.ToolRunner.freeze_input",
                    side_effect=AssertionError("reference PDF snapshot"),
                ),
            ):
                result = await run_job(
                    JobRequest(
                        JobCommand.BIBLIOGRAPHY,
                        base / "input",
                        Settings(main="main.tex"),
                        reference_pdf=reference,
                    )
                )
        self.assertEqual(result.main, "main.tex")
        self.assertNotEqual(result.outcome, "error")

    async def test_input_without_a_document_says_no_main_file_was_found(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            (base / "input").mkdir()
            (base / "input/notes.txt").write_text("not a document\n")
            build = AsyncMock()
            backends = controlled_backends(build=build)
            result = await run_job(
                JobRequest(JobCommand.CHECK, base / "input", Settings()), backends=backends
            )
            build.assert_not_called()
        [finding] = [item for item in result.findings if item.rule == "project.main_selection"]
        self.assertIn("no file with \\documentclass was found", finding.message)
        self.assertNotIn("0 candidate roots", finding.message)

    async def test_inputs_and_foreign_bytes_do_not_hide_the_main_file(self):
        # Exit 4 ("could not check") was reported for a body.tex read by the main file and
        # for a main file with one Latin-1 byte; both are papers with a single main file.
        cases = {
            "body": {
                "main.tex": b"\\documentclass{article}\n\\input{body}\n",
                "body.tex": b"\\begin{document}\nText.\n\\end{document}\n",
            },
            "latin1": {
                "main.tex": b"\\documentclass{article}\n\\begin{document}\nPoincar\xe9\n"
                b"\\end{document}\n"
            },
        }
        for case, files in cases.items():
            with self.subTest(case=case), tempfile.TemporaryDirectory() as directory:
                project = Path(directory) / "input"
                project.mkdir()
                for name, content in files.items():
                    (project / name).write_bytes(content)
                result = await run_job(JobRequest(JobCommand.INSPECT, project, Settings()))
                rules = {item.rule for item in result.findings}
                self.assertNotIn("project.main_selection", rules)
                self.assertNotEqual(result.outcome, "error")
                # The foreign byte is a note of its own: the file is read and never changed.
                self.assertEqual("source.foreign_encoding" in rules, case == "latin1")
                self.assertNotIn("source.encoding", rules)

    async def test_ambiguous_root_blocks_without_running_tools(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            sectioned_project(base / "input")
            (base / "input/other.tex").write_bytes((base / "input/main.tex").read_bytes())
            build = AsyncMock()
            backends = controlled_backends(build=build)
            result = await run_job(
                JobRequest(JobCommand.CHECK, base / "input", Settings()), backends=backends
            )
            # Two documents and no main file: Fledge could not check, exit code 4.
            self.assertEqual(result.outcome, "error")
            build.assert_not_called()


class PublicationLimitTests(unittest.TestCase):
    """Preview plans from :func:`plan_previews`: numbering, the size limit and the workspace.

    Repeated images are numbered once in order; an image over the size limit or outside the
    job's workspace is refused.
    """

    def preview_report(self, *artifacts: Path) -> Report:
        """Build a ``check`` report whose only finding is a passed grayscale preview.

        Args:
            *artifacts: The preview images the finding lists, as strings, in its
                ``artifacts`` detail.

        Returns:
            The report.
        """
        return Report(
            "check",
            findings=[
                Finding(
                    "pdf.grayscale_preview",
                    "Generated",
                    severity="info",
                    status="passed",
                    details={"artifacts": [str(path) for path in artifacts]},
                )
            ],
        )

    def test_repeated_previews_are_numbered_once_in_order(self):
        with tempfile.TemporaryDirectory() as directory:
            work = Path(directory).resolve()
            first, second = work / "a.png", work / "b.png"
            first.write_bytes(b"one")
            second.write_bytes(b"two")
            plan = plan_previews(
                self.preview_report(first, second, first), work, work / "out" / "previews"
            )
        self.assertEqual(
            plan,
            (
                (first, work / "out/previews/page-0001.png"),
                (second, work / "out/previews/page-0002.png"),
            ),
        )

    def test_a_preview_over_the_size_limit_names_the_file_and_the_way_out(self):
        with tempfile.TemporaryDirectory() as directory:
            work = Path(directory).resolve()
            image = work / "large.png"
            image.write_bytes(b"x" * 8)
            with (
                patch("latexprep.workflow.publication._MAX_PREVIEW_IMAGE_BYTES", 4),
                self.assertRaisesRegex(
                    PreparationError, r"large\.png is larger than .* grayscale preview"
                ),
            ):
                plan_previews(self.preview_report(image), work, work / "previews")

    def test_a_preview_outside_the_workspace_is_refused_as_a_defect(self):
        with tempfile.TemporaryDirectory() as directory:
            work = Path(directory).resolve() / "work"
            work.mkdir()
            outside = Path(directory).resolve() / "elsewhere.png"
            outside.write_bytes(b"png")
            with self.assertRaisesRegex(
                PreparationError, "not a PNG image inside the job's workspace"
            ):
                plan_previews(self.preview_report(outside), work, work / "previews")


class OutputTransactionTests(unittest.TestCase):
    """Rollback and commit of :class:`OutputTransaction` around the publication of output.

    A rollback removes what it can, names what stays behind in the messages and the report, and
    announces itself only when something was created; :func:`publish_documents` refuses an
    unverified document before it creates a directory.
    """

    def test_rollback_removes_every_directory_even_when_one_cannot_be_removed(self):
        remove = shutil.rmtree
        with tempfile.TemporaryDirectory() as directory:
            first, second = Path(directory) / "first", Path(directory) / "second"

            def refuse_second(path, *args, **kwargs):
                if Path(path) == staging:
                    raise PermissionError(13, "Permission denied", str(path))
                remove(path, *args, **kwargs)

            with (
                patch("latexprep.workflow.publication.shutil.rmtree", side_effect=refuse_second),
                self.assertRaises(RuntimeError) as raised,
            ):
                with OutputTransaction() as transaction:
                    transaction.create(first)
                    staging = transaction.create(second)
                    raise RuntimeError("publication failed")
            # The cause stays primary; the directory that stayed behind is named.
            self.assertEqual(str(raised.exception), "publication failed")
            notes = "\n".join(raised.exception.__notes__)
            self.assertIn(str(staging), notes)
            self.assertIn("Permission denied", notes)
            self.assertIn("remove it manually", notes)
            self.assertEqual(set(Path(directory).iterdir()), {staging.parent})
            self.assertEqual(set(staging.parent.iterdir()), {staging})

    def test_a_directory_that_stays_behind_is_announced_and_recorded_in_the_report(self):
        messages: list[str] = []
        report = Report("prepare")
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "output"

            def refuse(path, *_args, **_kwargs):
                raise PermissionError(13, "Permission denied", str(path))

            with (
                patch("latexprep.workflow.publication.shutil.rmtree", side_effect=refuse),
                self.assertRaises(RuntimeError),
                OutputTransaction(messages.append, report) as transaction,
            ):
                leftover = transaction.create(output)
                raise RuntimeError("publication failed")
            [finding] = report.findings
            self.assertEqual(finding.rule, "execution.rollback")
            self.assertEqual(finding.severity, "error")
            # The path is generalized as in every report, and the advice says what to do.
            shown = scrub_local_paths(str(leftover))
            self.assertIn(shown, finding.message)
            assert finding.next_step is not None
            self.assertIn(f"Remove {shown} manually", finding.next_step)
            self.assertIn("remove it manually", messages[-1])
            self.assertIn(str(leftover), messages[-1])

    def test_rollback_announces_the_removal_only_when_something_was_created(self):
        messages: list[str] = []
        with tempfile.TemporaryDirectory() as directory:
            created = Path(directory) / "output"
            with self.assertRaises(RuntimeError), OutputTransaction(messages.append) as transaction:
                raise RuntimeError("before anything was created")
            self.assertEqual(messages, [])
            with self.assertRaises(RuntimeError), OutputTransaction(messages.append) as transaction:
                transaction.create(created)
                raise RuntimeError("publication failed")
            self.assertFalse(created.exists())
        self.assertEqual(messages, ["Publication failed; removing the partial output"])

    def test_successful_transaction_keeps_what_it_created(self):
        with tempfile.TemporaryDirectory() as directory:
            created = Path(directory) / "output"
            with OutputTransaction() as transaction:
                transaction.create(created)
            self.assertTrue(created.is_dir())

    def test_unverified_document_is_refused_before_any_directory_is_created(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "output"
            documents = [DocumentResult("paper", Report("prepare"), None)]
            with OutputTransaction() as transaction:
                with self.assertRaisesRegex(PreparationError, "paper did not verify"):
                    publish_documents(
                        transaction, output, documents, Report("prepare"), lambda: None
                    )
            self.assertFalse(output.exists())


class CliTests(unittest.TestCase):
    """The JSON output and error exit of the command line, and :func:`validate_destination`.

    JSON output carries no progress and leaves the input unchanged, an invalid configuration
    ends with a JSON error, and an existing or contained output path is rejected with advice.
    """

    def test_json_has_no_progress_and_original_input_is_unchanged(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            sectioned_project(base / "input")
            stdout, stderr = StringIO(), StringIO()
            with redirect_stdout(stdout), redirect_stderr(stderr):
                code = main(["inspect", str(base / "input"), "--json"])
            data = json.loads(stdout.getvalue())
            self.assertIn(code, {0, 1})
            self.assertEqual(data["command"], "inspect")
            self.assertIn("Copying your project", stderr.getvalue())
            self.assertEqual(sorted(p.name for p in base.iterdir()), ["input"])

    def test_invalid_config_returns_json_error(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            sectioned_project(base / "input")
            (base / "invalid.toml").write_text('publisher = "unsupported"\n')
            output = StringIO()
            with redirect_stdout(output):
                code = main(
                    [
                        "inspect",
                        str(base / "input"),
                        "--config",
                        str(base / "invalid.toml"),
                        "--json",
                    ]
                )
            self.assertEqual(code, 4)
            self.assertEqual(json.loads(output.getvalue())["outcome"], "error")

    def test_existing_and_contained_outputs_are_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            sectioned_project(base / "input")
            for output in (base / "input", base / "input/new"):
                with self.subTest(output=output), self.assertRaises(PreparationError):
                    validate_destination(base / "input", output, "--output")

    def test_advice_reads_correctly_for_an_option_that_starts_with_a_vowel(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            sectioned_project(base / "input")
            for output in (base / "input" / "new", base / "absent" / "new"):
                with self.subTest(output=output), self.assertRaises(RequestError) as raised:
                    validate_destination(base / "input", output, "output")
                self.assertNotRegex(raised.exception.suggestion, r"\ba [aeiou]")
                self.assertIn("different output path", raised.exception.suggestion)

    def test_custom_pdf_backends_without_sessions_kwarg_still_work(self):
        import asyncio

        from latexprep.build.build_result import BuildResult
        from latexprep.core.findings import Finding
        from latexprep.core.report import Outcome
        from latexprep.core.settings import Settings
        from latexprep.workflow.job_context import DocumentBackends, JobCommand, JobRequest
        from latexprep.workflow.job_runner import run_job

        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            project = base / "input"
            sectioned_project(project)
            reference = base / "ref.pdf"
            reference.write_bytes(b"%PDF-1.4\nref\n")
            seen: list[str] = []

            async def fake_build(source, main, work, engine, runner, **options):
                pdf = work / "out.pdf"
                pdf.parent.mkdir(parents=True, exist_ok=True)
                pdf.write_bytes(b"%PDF-1.4\nfake\n")
                return BuildResult(True, pdf=pdf)

            async def legacy_inspect(
                pdf, work, runner, max_pages=None, *, options=None, budget=None
            ):
                seen.append("inspect")
                return [Finding("pdf.checked", "ok", severity="info", status="passed")]

            async def legacy_compare(
                left, right, work, runner, *, budget=None, options=None, previews=None
            ):
                seen.append("compare")
                return [Finding("compare.checked", "ok", severity="info", status="passed")]

            request = JobRequest(
                JobCommand.CHECK,
                project,
                Settings(main="main.tex"),
                reference_pdf=reference,
            )
            backends = DocumentBackends(
                build=fake_build,
                inspect_pdf=legacy_inspect,  # type: ignore[arg-type]
                compare_pdfs=legacy_compare,  # type: ignore[arg-type]
            )
            report = asyncio.run(run_job(request, backends=backends))
            self.assertNotEqual(report.outcome, Outcome.ERROR, report.to_json())
            self.assertIn("inspect", seen)
            self.assertIn("compare", seen)


if __name__ == "__main__":
    unittest.main()
