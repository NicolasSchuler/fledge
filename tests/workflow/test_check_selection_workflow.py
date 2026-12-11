"""Check selection changes execution and outcomes without weakening release guards."""

from __future__ import annotations

import json
import unittest
from unittest.mock import AsyncMock, patch

from latexprep.build.latexmk_build import build_project
from latexprep.checks.manuscript.constraints import ManuscriptConstraintOptions
from latexprep.checks.online.checks import OnlineOptions
from latexprep.cli.compact_report import render_compact
from latexprep.cli.terminal_report import render_terminal
from latexprep.core.check_selection import CheckSelection
from latexprep.core.findings import Finding
from latexprep.core.options.manuscript_check_options import ManuscriptCheckOptions
from latexprep.core.options.pdf_artwork_options import PdfArtworkOptions
from latexprep.core.options.submission_options import SubmissionOptions
from latexprep.core.report import Report
from latexprep.core.settings import Settings
from latexprep.workflow.job_context import JobCommand, JobRequest
from latexprep.workflow.job_runner import run_job
from tests.fakes import FakeBuildRunner
from tests.support import (
    AsyncProjectTestCase,
    controlled_backends,
    minimal_project,
    passed_inspection,
)


class CheckSelectionWorkflowTests(AsyncProjectTestCase):
    """Tests that check selection changes what runs and the outcome, never the release guards."""

    async def asyncSetUp(self):
        """Write a minimal project into ``self.source``."""
        self.source = self.root / "source"
        minimal_project(self.source)

    async def test_selected_source_check_and_required_dependency_guard_both_run(self):
        main = self.source / "main.tex"
        # A name with a folder is never a file of the TeX installation, so the missing
        # file is an error on a computer with TeX and on one without.
        main.write_text(
            "\\documentclass{article}\n\\begin{document}\n"
            "TODO finish.\\todo{edit}\\input{sections/missing}\n\\end{document}\n"
        )
        report = await run_job(
            JobRequest(
                JobCommand.INSPECT,
                self.source,
                Settings(
                    checks=CheckSelection(select=("TEX001",)),
                    manuscript=ManuscriptConstraintOptions(require_abstract=True),
                ),
            )
        )
        codes = {item.code for item in report.findings}
        self.assertIn("TEX001", codes)
        self.assertIn("TEX005", codes)
        self.assertNotIn("TEX002", codes)
        self.assertNotIn("TEX104", codes)
        self.assertEqual(report.outcome, "blocked")

    async def test_ignored_page_policy_does_not_run_or_block_verified_output(self):
        seen_limits = []

        async def inspection(_pdf, _work, _runner, max_pages, **_kwargs):
            seen_limits.append(max_pages)
            return passed_inspection()

        settings = Settings(max_pages=1, checks=CheckSelection(ignore=("PDF001",)))
        supplied = Report("prepare", execution={"config_path": "latex-prep.toml"})
        backends = controlled_backends(inspect_pdf=inspection)
        report = await run_job(
            JobRequest(JobCommand.PREPARE, self.source, settings, self.root / "output"),
            report=supplied,
            backends=backends,
        )
        self.assertEqual(seen_limits, [None, None])
        self.assertIn(report.outcome, {"passed", "passed_with_advisories"})
        saved = json.loads((self.root / "output/report.json").read_text())
        self.assertEqual(saved["settings"]["max_pages"], 1)
        self.assertEqual(saved["execution"]["config_path"], "latex-prep.toml")
        self.assertEqual(saved["execution"]["check_selection"]["ignore"], ["PDF001"])

    async def test_ignore_all_cannot_release_changed_archive(self):
        failure = Finding("compare.rendering", "Rendered pixels changed", severity="error")
        # Staging changes nothing and the layout is preserved, so the baseline PDF stands in for
        # the prepared one and only the archive comparison runs.
        comparison = AsyncMock(side_effect=[[failure]])
        backends = controlled_backends(compare_pdfs=comparison)
        report = await run_job(
            JobRequest(
                JobCommand.PREPARE,
                self.source,
                Settings(checks=CheckSelection(ignore=("ALL",))),
                self.root / "output",
            ),
            backends=backends,
        )
        self.assertEqual(report.outcome, "blocked")
        self.assertEqual(comparison.await_count, 1)
        self.assertTrue(any(item.code == "CMP003" for item in report.findings))
        self.assertFalse((self.root / "output").exists())

    async def test_online_selection_is_disabled_before_network_adapter(self):
        seen = []

        async def online(_root, _main, *, options, budget, analysed, prose_context, **_kwargs):
            seen.append(options)
            self.assertFalse(options.online_doi_resolution)
            self.assertFalse(options.online_metadata)
            return []

        with patch("latexprep.workflow.source_tasks.check_online_references", side_effect=online):
            report = await run_job(
                JobRequest(
                    JobCommand.INSPECT,
                    self.source,
                    Settings(
                        checks=CheckSelection(select=("TEX",)),
                        online_checks=OnlineOptions(
                            online=True, online_doi_resolution=True, online_metadata=True
                        ),
                    ),
                )
            )
        self.assertEqual(len(seen), 1)
        self.assertEqual(report.outcome, "passed")

    async def test_ignored_shared_parser_advisory_is_absent_before_outcome(self):
        main = self.source / "main.tex"
        main.write_text("\\documentclass{article}\n\\begin{document}TODO.\\end{document}\n")
        report = await run_job(
            JobRequest(
                JobCommand.INSPECT, self.source, Settings(checks=CheckSelection(ignore=("TEX001",)))
            )
        )
        self.assertFalse(any(item.code == "TEX001" for item in report.findings))
        self.assertEqual(report.outcome, "passed")
        for rendered in (render_compact(report), render_terminal(report)):
            self.assertIn("ignore TEX001", rendered)
            self.assertIn("required validation retained", rendered)

    async def test_an_advisory_check_is_reported_and_does_not_block_the_run(self):
        # A figure without a label, which nothing refers to.
        (self.source / "main.tex").write_text(
            "\\documentclass{article}\n\\begin{document}\nText.\n"
            "\\begin{figure}\\rule{1cm}{1cm}\\caption{A teaser.}\\end{figure}\n\\end{document}\n"
        )
        floats = ManuscriptCheckOptions(
            require_float_captions=True, require_float_labels=True, require_float_references=True
        )
        blocked = await run_job(
            JobRequest(JobCommand.INSPECT, self.source, Settings(manuscript_checks=floats))
        )
        self.assertEqual(blocked.outcome, "blocked")
        settings = Settings(
            manuscript_checks=floats, checks=CheckSelection(advisory=("MAN012", "MAN014"))
        )
        report = await run_job(JobRequest(JobCommand.INSPECT, self.source, settings))
        self.assertEqual(report.outcome, "passed_with_advisories")
        weights = {item.code: (item.status, item.severity) for item in report.findings}
        self.assertEqual(weights["MAN012"], ("failed", "warning"))
        self.assertEqual(weights["MAN014"], ("failed", "warning"))
        selection = report.execution["check_selection"]
        assert isinstance(selection, dict)
        self.assertEqual(selection["advisory"], ["MAN012", "MAN014"])
        for rendered in (render_compact(report), render_terminal(report)):
            self.assertIn("reported as warnings instead of errors: MAN012, MAN014", rendered)
            self.assertNotIn("required validation retained", rendered)

    async def test_source_and_pdf_identity_checks_have_independent_selection(self):
        (self.source / "main.tex").write_text(
            "\\documentclass{article}\n\\begin{document}Example Author.\\end{document}\n"
        )
        for selected in ("PRV001", "PRV002"):
            with self.subTest(selected=selected):
                extract = AsyncMock(return_value=("Example Author", {"Pages": "1"}))
                backends = controlled_backends()
                with patch("latexprep.workflow.pdf_pipeline.extract_pdf_evidence", new=extract):
                    report = await run_job(
                        JobRequest(
                            JobCommand.CHECK,
                            self.source,
                            Settings(
                                checks=CheckSelection(select=(selected,)),
                                submission_checks=SubmissionOptions(
                                    identity_terms=("Example Author",)
                                ),
                            ),
                        ),
                        backends=backends,
                    )
                privacy = {
                    item.code for item in report.findings if item.code in {"PRV001", "PRV002"}
                }
                self.assertEqual(privacy, {selected})
                self.assertEqual(extract.await_count, int(selected == "PRV002"))

    async def test_build_artifact_success_uses_selection_without_hiding_raw_evidence(self):
        for code, log in (
            ("BLD001", "LaTeX Warning: Citation `missing' undefined."),
            ("BLD002", "LaTeX Warning: Reference `missing' undefined."),
        ):
            for ignored in (False, True):
                with self.subTest(code=code, ignored=ignored):
                    builds = []

                    async def measured(
                        tree, main, work, engine, _runner, *, _log=log, _builds=builds, **kwargs
                    ):
                        result = await build_project(
                            tree, main, work, engine, FakeBuildRunner(log=_log), **kwargs
                        )
                        _builds.append(result)
                        return result

                    inspection = AsyncMock(return_value=[])
                    backends = controlled_backends(build=measured, inspect_pdf=inspection)
                    report = await run_job(
                        JobRequest(
                            JobCommand.CHECK,
                            self.source,
                            Settings(checks=CheckSelection(ignore=(code,) if ignored else ())),
                        ),
                        backends=backends,
                    )
                    self.assertEqual(report.outcome, "passed" if ignored else "blocked")
                    self.assertEqual(builds[0].success, ignored)
                    self.assertTrue(any(item.code == code for item in builds[0].findings))
                    self.assertEqual(inspection.await_count, int(ignored))

    async def test_ignore_all_retains_tex_rerun_and_execution_failures(self):
        for log, returncode in (
            ("LaTeX Warning: Rerun to get cross-references right.", 0),
            ("! Undefined control sequence.", 0),
            ("", 1),
        ):
            with self.subTest(log=log, returncode=returncode):

                async def measured(
                    tree, main, work, engine, _runner, *, _log=log, _returncode=returncode, **kwargs
                ):
                    return await build_project(
                        tree,
                        main,
                        work,
                        engine,
                        FakeBuildRunner(log=_log, returncode=_returncode),
                        **kwargs,
                    )

                backends = controlled_backends(build=measured)
                report = await run_job(
                    JobRequest(
                        JobCommand.CHECK,
                        self.source,
                        Settings(checks=CheckSelection(ignore=("ALL",))),
                    ),
                    backends=backends,
                )
                self.assertEqual(report.outcome, "blocked")

    async def test_ignored_artwork_with_nondefault_tuning_has_no_scope_requirement(self):
        pdf = self.root / "paper.pdf"
        pdf.write_bytes(b"%PDF-test")
        settings = Settings(
            checks=CheckSelection(ignore=("PDF306",)),
            included_figure_artwork=PdfArtworkOptions(classify_artwork=True, raster_dpi=36),
        )
        for command, source in ((JobCommand.PDF, pdf), (JobCommand.CHECK, self.source)):
            with self.subTest(command=command):
                backends = controlled_backends()
                with (
                    patch(
                        "latexprep.workflow.pdf_pipeline.inspect_pdf_inventory",
                        new=AsyncMock(return_value=[]),
                    ),
                    patch(
                        "latexprep.workflow.pdf_pipeline._figure_inputs",
                        side_effect=AssertionError("No active figure check"),
                    ),
                ):
                    report = await run_job(JobRequest(command, source, settings), backends=backends)
                self.assertEqual(report.outcome, "passed", report.to_dict())
                self.assertFalse(
                    any(item.rule == "pdf.artwork_input_scope" for item in report.findings)
                )


if __name__ == "__main__":
    unittest.main()
