"""Readable reports: one root cause stays visible instead of its restated consequences."""

from __future__ import annotations

import asyncio
import tempfile
import unittest
from pathlib import Path

from latexprep.build.build_result import BuildResult
from latexprep.checks.bibliography.checks import check_bibliography_coverage_and_fields
from latexprep.checks.build.build_checks import qualify_citation_findings
from latexprep.cli.compact_report import render_compact
from latexprep.cli.finding_view import RenderOptions, finding_views
from latexprep.cli.html_report import render_html
from latexprep.cli.terminal_report import render_terminal
from latexprep.core.errors import RequestError
from latexprep.core.execution_records import record_not_checked, record_settings_source
from latexprep.core.findings import (
    Finding,
    Severity,
    Status,
    cancelled_finding,
    request_error_finding,
)
from latexprep.core.options.submission_options import SubmissionOptions
from latexprep.core.report import REQUEST_SCOPE, Outcome, RedactedReport, Report, redact_report
from latexprep.core.settings import Settings
from latexprep.workflow.check_policy import configured_opt_in_codes
from latexprep.workflow.coverage_hints import not_checked_areas, not_checked_summary
from latexprep.workflow.job_context import JobCommand, JobRequest
from latexprep.workflow.job_runner import run_job
from latexprep.workflow.scheduler import CANCELLED_RUNNING, TaskResult, TaskStatus
from latexprep.workflow.task_findings import failed_task_finding
from tests.support import controlled_backends, write_project

BIB = "@book{knuth, author={Donald Knuth}, title={The TeXbook}, year={1984}, publisher={AW}}\n"
CITING = (
    "\\documentclass{article}\n\\begin{document}\nA \\cite{knuth}.\n"
    "\\bibliographystyle{plain}\n\\bibliography{refs}\n\\end{document}\n"
)


def blocked(task: str, document: str | None = None) -> Finding:
    """Return the skipped-task finding of a task that the failed baseline build blocked.

    Args:
        task: The name of the task that was not run.
        document: The document the task belongs to, recorded in the details when given.

    Returns:
        An informational ``execution.task`` finding with the status ``skipped``.
    """
    details: dict[str, object] = {"task": task, "blocked_by": ["baseline build"]}
    if document:
        details["document"] = document
    return Finding(
        "execution.task",
        f"{task} was not run: Prerequisite failed: baseline build",
        severity="info",
        status="skipped",
        details=details,
    )


def tex_error_build(work: Path) -> BuildResult:
    """Return a build that stopped on a TeX error before the bibliography backend ran.

    The build reports the TeX error and the undefined citation of ``knuth`` on input line 3
    of ``main.tex``. ``work`` is created if it does not exist.
    """
    work.mkdir(parents=True, exist_ok=True)
    return BuildResult(
        success=False,
        findings=[
            Finding(
                "build.tex_error", "./main.tex:4: Undefined control sequence.", severity="error"
            ),
            Finding(
                "build.undefined_citation",
                "LaTeX Warning: Citation `knuth' on page 1 undefined on input line 3.",
                severity="error",
                details={"document": "main.tex", "input_line": 3},
            ),
        ],
        command=["controlled-build"],
    )


class BlockedTaskSummaryTests(unittest.TestCase):
    """Tasks blocked by one failed prerequisite are summarized on one line per document."""

    def test_tasks_blocked_by_one_failure_render_as_one_line(self):
        names = ("baseline PDF inspection", "baseline configured PDF checks", "pdf fonts")
        report = Report("check", findings=[blocked(name) for name in names])
        expected = (
            "3 checks did not run because baseline build failed: "
            "baseline PDF inspection, baseline configured PDF checks, pdf fonts"
        )
        for show_passed in (False, True):
            terminal = render_terminal(report, options=RenderOptions(show_passed=show_passed))
            self.assertEqual(terminal.count(expected), 1, terminal)
            self.assertNotIn("was not run", terminal)
            self.assertNotIn("execution.task", terminal)
        compact = render_compact(report)
        self.assertIn(f"not run: {expected}", compact)
        self.assertNotIn("was not run", compact)
        # Automation keeps one entry per task.
        findings_data = report.to_dict()["findings"]
        assert isinstance(findings_data, list)
        rows = [row for row in findings_data if row["rule"] == "execution.task"]
        self.assertEqual(len(rows), 3)
        self.assertTrue(all(row["details"]["blocked_by"] == ["baseline build"] for row in rows))

    def test_documents_are_summarized_separately(self):
        report = Report(
            "check", findings=[blocked("pdf a", "one.tex"), blocked("pdf b", "two.tex")]
        )
        terminal = render_terminal(report)
        self.assertIn("one.tex: 1 check did not run because baseline build failed: pdf a", terminal)
        self.assertIn("two.tex: 1 check did not run because baseline build failed: pdf b", terminal)

    def test_a_failed_task_without_prerequisite_remains_a_finding(self):
        failure = Finding(
            "execution.task", "pdf fonts: OSError: gone", severity="error", status="inconclusive"
        )
        terminal = render_terminal(Report("check", findings=[failure]))
        self.assertIn("pdf fonts: OSError: gone", terminal)
        self.assertNotIn("did not run because", terminal)

    def test_job_records_failed_prerequisites_for_blocked_tasks(self):
        async def failing_build(tree, main, work, engine, runner, **_options):
            return tex_error_build(work)

        with tempfile.TemporaryDirectory() as directory:
            source = write_project(Path(directory) / "paper", {"main.tex": CITING, "refs.bib": BIB})
            backends = controlled_backends(build=failing_build)
            report = asyncio.run(
                run_job(JobRequest(JobCommand.CHECK, source, Settings()), backends=backends)
            )
        tasks = [item for item in report.findings if item.rule == "execution.task"]
        self.assertTrue(tasks)
        self.assertTrue(all(item.details["blocked_by"] == ["baseline build"] for item in tasks))
        terminal = render_terminal(report)
        self.assertEqual(terminal.count("did not run because baseline build failed"), 1, terminal)
        # The citation is defined; a TeX error stopped the build before BibTeX ran.
        citation = [item for item in report.findings if item.code == "BLD001"]
        self.assertEqual(len(citation), 1)
        self.assertEqual((citation[0].severity, citation[0].status), ("warning", "inconclusive"))
        self.assertEqual(report.outcome, "blocked")


class DuplicateFindingTests(unittest.TestCase):
    """A finding repeated at a later stage is shown once unless its result or place differs."""

    def test_identical_recheck_at_a_later_stage_is_shown_once(self):
        marker = Finding(
            "source.edit_marker",
            "Possible unfinished editing or placeholder text: 'TODO'.",
            path="main.tex",
            line=4,
        )
        recheck = Finding(
            marker.rule,
            marker.message,
            path="main.tex",
            line=4,
            details={"stage": "final source checks"},
        )
        report = Report("prepare", findings=[marker, recheck])
        terminal = render_terminal(report)
        # Headings carry two spaces after the code; the closing hint names the code once more.
        self.assertEqual(terminal.count("TEX001  "), 1, terminal)
        self.assertNotIn("final source checks", terminal)
        self.assertIn("0 errors, 1 warning,", terminal)
        self.assertEqual(render_compact(report).count("TEX001"), 1)
        findings_data = report.to_dict()["findings"]
        assert isinstance(findings_data, list)
        self.assertEqual(len(findings_data), 2)

    def test_a_changed_final_result_is_still_shown(self):
        initial = Finding("source.edit_marker", "Marker 'TODO'.", path="main.tex", line=4)
        changed = Finding(
            initial.rule,
            "Marker 'FIXME'.",
            path="main.tex",
            line=4,
            details={"stage": "final source checks"},
        )
        terminal = render_terminal(Report("prepare", findings=[initial, changed]))
        self.assertEqual(terminal.count("TEX001  "), 2, terminal)
        self.assertIn("[final source checks]", terminal)

    def test_build_log_findings_list_every_stage_once(self):
        findings = [
            Finding(
                "build.duplicate_label",
                "LaTeX Warning: Label `sec:a' multiply defined.",
                details={"document": "main.tex", "stage": stage},
            )
            for stage in ("baseline", "transformed", "archive")
        ]
        terminal = render_terminal(Report("prepare", findings=findings))
        self.assertEqual(terminal.count("BLD003  "), 1, terminal)
        self.assertIn("[baseline, transformed, archive]", terminal)

    def test_distinct_locations_stay_separate(self):
        findings = [
            Finding(
                "source.duplicate_label",
                "Label 'sec:a' is defined twice.",
                path="main.tex",
                line=line,
            )
            for line in (3, 5)
        ]
        terminal = render_terminal(Report("inspect", findings=findings))
        self.assertIn("main.tex:3", terminal)
        self.assertIn("main.tex:5", terminal)


class CitationAfterTexErrorTests(unittest.TestCase):
    """Undefined citations and references after a TeX error are inconclusive, not failures."""

    def test_citations_after_a_tex_error_are_inconclusive(self):
        with tempfile.TemporaryDirectory() as directory:
            build = tex_error_build(Path(directory))
        extra = Finding(
            "build.undefined_citation",
            "LaTeX Warning: Citation `lamport' on page 1 undefined on input line 5.",
            severity="error",
        )
        findings = qualify_citation_findings([*build.findings, extra], build_succeeded=False)
        citations = [item for item in findings if item.rule == "build.undefined_citation"]
        self.assertEqual(len(citations), 1)
        self.assertEqual((citations[0].severity, citations[0].status), ("warning", "inconclusive"))
        self.assertIn("'knuth', 'lamport'", citations[0].message)
        self.assertIn("BLD009", citations[0].message)
        self.assertEqual(citations[0].details["blocked_by"], "BLD009")
        self.assertEqual(citations[0].details["citation_keys"], ["knuth", "lamport"])
        self.assertTrue(any(item.rule == "build.tex_error" for item in findings))

    def test_undefined_references_after_a_tex_error_are_inconclusive(self):
        references = [
            Finding(
                "build.undefined_reference",
                f"LaTeX Warning: Reference `{key}' on page 1 undefined on input line {line}.",
                severity="error",
                details={"document": "main.tex", "input_line": line},
            )
            for key, line in (("sec:intro", 6), ("fig:plot", 7))
        ]
        summary = Finding(
            "build.undefined_reference",
            "LaTeX Warning: There were undefined references.",
            severity="error",
        )
        with tempfile.TemporaryDirectory() as directory:
            build = tex_error_build(Path(directory))
        findings = qualify_citation_findings(
            [*build.findings, *references, summary], build_succeeded=False
        )
        qualified = [item for item in findings if item.rule == "build.undefined_reference"]
        self.assertEqual(len(qualified), 1)
        self.assertEqual((qualified[0].severity, qualified[0].status), ("warning", "inconclusive"))
        self.assertIn("'sec:intro', 'fig:plot'", qualified[0].message)
        self.assertIn("BLD009", qualified[0].message)
        self.assertEqual(qualified[0].details["blocked_by"], "BLD009")
        self.assertEqual(qualified[0].details["reference_keys"], ["sec:intro", "fig:plot"])
        log_messages = qualified[0].details["log_messages"]
        assert isinstance(log_messages, list)
        self.assertEqual(len(log_messages), 3)
        # Citations are qualified separately, and the TeX error stays visible.
        citations = [item for item in findings if item.rule == "build.undefined_citation"]
        self.assertEqual([item.status for item in citations], ["inconclusive"])
        self.assertTrue(any(item.rule == "build.tex_error" for item in findings))
        # Without a stopping TeX error, undefined references remain errors.
        self.assertEqual(
            qualify_citation_findings([*references, summary], build_succeeded=False),
            [*references, summary],
        )

    def test_undefined_citations_without_a_tex_error_still_fail(self):
        citation = Finding(
            "build.undefined_citation",
            "LaTeX Warning: Citation `missing' on page 1 undefined on input line 3.",
            severity="error",
        )
        for findings, succeeded in (([citation], False), ([citation], True)):
            self.assertEqual(
                qualify_citation_findings(findings, build_succeeded=succeeded), [citation]
            )
        error = Finding(
            "build.tex_error", "./main.tex:4: Undefined control sequence.", severity="error"
        )
        # A completed build's log is complete evidence even if it recorded an error.
        self.assertEqual(
            qualify_citation_findings([error, citation], build_succeeded=True), [error, citation]
        )


class BibliographyCascadeTests(unittest.TestCase):
    """A source problem makes the bibliography checks report one note instead of four."""

    def setUp(self):
        """Create a temporary root and take the default bibliography check settings."""
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.options = Settings().bibliography_checks

    def assert_one_note(self, findings: list[Finding], cause: str) -> None:
        """Assert that one inconclusive source note replaces the four bibliography checks.

        No check among BIB101, BIB102, BIB105 and BIB106 may be inconclusive on its own; the one
        ``bibliography.source_error`` note names ``cause`` and lists those four checks.

        Args:
            findings: The findings of the bibliography checks.
            cause: Text that the message of the note must contain.
        """
        incomplete = [
            item
            for item in findings
            if item.code in {"BIB101", "BIB102", "BIB105", "BIB106"}
            and item.status == "inconclusive"
        ]
        self.assertEqual(incomplete, [])
        notes = [item for item in findings if item.rule == "bibliography.source_error"]
        self.assertEqual(len(notes), 1, findings)
        self.assertEqual(notes[0].status, "inconclusive")
        self.assertIn(cause, notes[0].message)
        self.assertEqual(
            notes[0].details["inconclusive_checks"], ["BIB101", "BIB102", "BIB105", "BIB106"]
        )

    def test_missing_input_file_yields_one_bibliography_note(self):
        main = CITING.replace("\\begin{document}\n", "\\begin{document}\n\\input{gone}\n")
        project = write_project(self.root / "paper", {"main.tex": main, "refs.bib": BIB})
        findings = check_bibliography_coverage_and_fields(project, "main.tex", self.options)
        self.assert_one_note(findings, "\\input names 'gone', but the project has no such file")

    def test_missing_figure_leaves_the_bibliography_checks_complete(self):
        """Check that a missing figure, which cannot hide a citation, leaves the checks complete.

        The citation coverage still decides, so a misspelled key fails instead of becoming
        inconclusive behind the figure.
        """
        main = CITING.replace("\\begin{document}\n", "\\begin{document}\n\\includegraphics{gone}\n")
        project = write_project(self.root / "paper", {"main.tex": main, "refs.bib": BIB})
        findings = check_bibliography_coverage_and_fields(project, "main.tex", self.options)
        self.assertFalse(any(item.rule == "bibliography.source_error" for item in findings))
        self.assertTrue(any(item.code == "BIB101" and item.status == "passed" for item in findings))
        misspelled = main.replace("\\cite{knuth}", "\\cite{knuht}")
        project = write_project(self.root / "typo", {"main.tex": misspelled, "refs.bib": BIB})
        findings = check_bibliography_coverage_and_fields(project, "main.tex", self.options)
        self.assertTrue(any(item.code == "BIB101" and item.status == "failed" for item in findings))

    def test_ambiguous_main_yields_one_bibliography_note(self):
        project = write_project(
            self.root / "paper", {"a.tex": CITING, "b.tex": CITING, "refs.bib": BIB}
        )
        findings = check_bibliography_coverage_and_fields(project, None, self.options)
        self.assert_one_note(findings, "A unique readable main source could not be selected")

    def test_other_uncertainty_keeps_individual_summaries(self):
        main = CITING.replace("\\cite{knuth}", "\\def\\mycite{\\cite}\\cite{knuth}").replace(
            "\\begin{document}\n", "\\begin{document}\n\\includegraphics{gone}\n"
        )
        project = write_project(self.root / "paper", {"main.tex": main, "refs.bib": BIB})
        findings = check_bibliography_coverage_and_fields(project, "main.tex", self.options)
        self.assertFalse(any(item.rule == "bibliography.source_error" for item in findings))
        self.assertTrue(
            any(item.code == "BIB101" and item.status == "inconclusive" for item in findings)
        )

    def test_complete_project_is_unchanged(self):
        project = write_project(self.root / "paper", {"main.tex": CITING, "refs.bib": BIB})
        findings = check_bibliography_coverage_and_fields(project, "main.tex", self.options)
        self.assertFalse(any(item.rule == "bibliography.source_error" for item in findings))
        self.assertTrue(any(item.code == "BIB101" and item.status == "passed" for item in findings))


class MainSelectionTests(unittest.TestCase):
    """An ambiguous main source is reported once."""

    def test_ambiguous_roots_are_reported_once(self):
        with tempfile.TemporaryDirectory() as directory:
            source = write_project(
                Path(directory) / "paper", {"a.tex": CITING, "b.tex": CITING, "refs.bib": BIB}
            )
            report = asyncio.run(run_job(JobRequest(JobCommand.INSPECT, source, Settings())))
        roots = [
            item
            for item in report.findings
            if item.rule
            in {"project.main_selection", "source.root_ambiguous", "source.root_missing"}
        ]
        self.assertEqual([item.rule for item in roots], ["project.main_selection"])
        self.assertIn("a.tex, b.tex", roots[0].message)
        # An input that does not say which document to check is not a paper problem.
        self.assertEqual(report.outcome, "error")


class NotCheckedFooterTests(unittest.TestCase):
    """The footer that names the opt-in areas a run did not check."""

    def test_default_settings_name_major_opt_in_areas(self):
        entries = not_checked_areas(configured_opt_in_codes(Settings().top_level_values()))
        areas = [entry.area for entry in entries]
        self.assertEqual(
            areas,
            [
                "anonymity",
                "page_limit",
                "archive_size",
                "forbidden_packages",
                "font_embedding",
                "image_resolution",
                "other_opt_in_checks",
            ],
        )
        self.assertEqual(entries[0].settings, ("submission_checks.identity_terms",))
        self.assertEqual(entries[1].settings, ("max_pages",))
        others = entries[-1].codes
        self.assertIn("TEX101", others)
        self.assertNotIn("PDF001", others)

    def test_settings_are_named_by_the_table_a_settings_file_writes_them_in(self):
        others = not_checked_areas(configured_opt_in_codes(Settings().top_level_values()))[-1]
        for setting in (
            "structure_checks.required_author_fields",
            "submission_checks.check_bbl_coverage",
            "submission_checks.biblatex_bbl_format_version",
        ):
            self.assertIn(setting, others.settings)
        self.assertNotIn("author_records.required_author_fields", others.settings)
        self.assertNotIn("bbl_checks.check_bbl_coverage", others.settings)

    def test_configured_areas_are_omitted(self):
        settings = Settings(
            max_pages=8, submission_checks=SubmissionOptions(identity_terms=("Ada Lovelace",))
        )
        areas = [
            entry.area
            for entry in not_checked_areas(configured_opt_in_codes(settings.top_level_values()))
        ]
        self.assertNotIn("page_limit", areas)
        self.assertNotIn("anonymity", areas)
        self.assertIn("image_resolution", areas)

    def test_deselected_check_is_listed_as_not_checked(self):
        from latexprep.core.check_selection import CheckSelection
        from latexprep.workflow.config_loader import effective_settings

        settings = effective_settings(
            Settings(max_pages=8, checks=CheckSelection(ignore=("PDF001",)))
        )
        self.assertIn(
            "page_limit",
            [
                entry.area
                for entry in not_checked_areas(configured_opt_in_codes(settings.top_level_values()))
            ],
        )

    def test_terminal_footer_is_one_line_and_compact_omits_it(self):
        report = Report("check", outcome=Outcome.PASSED)
        areas = not_checked_areas(configured_opt_in_codes(Settings().top_level_values()))
        record_not_checked(report.execution, areas)
        summary = not_checked_summary(areas)
        assert summary is not None
        self.assertEqual(
            summary,
            "Not checked (needs your settings): anonymity, page limit, ZIP size limit, "
            "forbidden packages, strict font embedding, image resolution and other opt-in "
            "checks. Set the ones you need in fledge.toml (choose a preset with fledge init "
            "--list, then start from it with fledge init --preset NAME); see "
            "https://nicolasschuler.github.io/fledge/configuration.html",
        )
        terminal = render_terminal(report)
        self.assertIn(summary, terminal.splitlines())
        self.assertNotIn("Not checked", render_compact(report))

    def test_footer_points_at_the_loaded_settings_file_instead_of_init(self):
        report = Report("check", outcome=Outcome.PASSED)
        areas = not_checked_areas(configured_opt_in_codes(Settings().top_level_values()))
        record_not_checked(report.execution, areas)
        record_settings_source(report.execution, config_path="/work/paper/fledge.toml", preset=None)
        summary = not_checked_summary(areas, "/work/paper/fledge.toml", "arxiv")
        assert summary is not None
        self.assertIn("Set the ones you need in /work/paper/fledge.toml; see ", summary)
        self.assertNotIn("fledge init", summary)
        self.assertIn(
            not_checked_summary(areas, "/work/paper/fledge.toml"),
            render_terminal(report).splitlines(),
        )
        for missing in (None, ""):
            with self.subTest(config_path=missing):
                fallback = not_checked_summary(areas, missing)
                assert fallback is not None
                self.assertIn("fledge init --preset NAME", fallback)

    def test_footer_starts_from_the_presets_the_run_applied(self):
        areas = not_checked_areas(configured_opt_in_codes(Settings().top_level_values()))
        report = Report("inspect", outcome=Outcome.PASSED)
        record_not_checked(report.execution, areas)
        record_settings_source(report.execution, config_path=None, preset="arxiv")
        single = not_checked_summary(areas, None, "arxiv")
        assert single is not None
        self.assertIn(
            "in fledge.toml (start from the arxiv preset with fledge init --preset arxiv); ",
            single,
        )
        self.assertNotIn("camera-ready", single)
        self.assertIn(single, render_terminal(report).splitlines())
        several = not_checked_summary(areas, None, "arxiv,academic-prose")
        assert several is not None
        self.assertIn(
            "(start from one of the presets arxiv, academic-prose with fledge init --preset NAME)",
            several,
        )

    def test_footer_lists_one_area_alone_and_never_counts_the_others(self):
        areas = not_checked_areas(configured_opt_in_codes(Settings().top_level_values()))
        others = [area for area in areas if area.area == "other_opt_in_checks"]
        summary = not_checked_summary(others)
        assert summary is not None
        self.assertTrue(
            summary.startswith("Not checked (needs your settings): other opt-in checks. Set ")
        )
        self.assertNotRegex(not_checked_summary(areas) or "", r"\d+ other")

    def test_job_reports_not_checked_areas(self):
        with tempfile.TemporaryDirectory() as directory:
            source = write_project(Path(directory) / "paper", {"main.tex": CITING, "refs.bib": BIB})
            report = asyncio.run(
                run_job(JobRequest(JobCommand.INSPECT, source, Settings(max_pages=4)))
            )
        execution = report.to_dict()["execution"]
        assert isinstance(execution, dict)
        entries = execution["not_checked"]
        assert isinstance(entries, list)
        areas = [entry["area"] for entry in entries]
        self.assertIn("anonymity", areas)
        self.assertNotIn("page_limit", areas)
        self.assertIn("Not checked (needs your settings)", render_terminal(report))

    def test_reports_without_the_field_have_no_footer(self):
        self.assertNotIn("Not checked", render_terminal(Report("pdf", outcome=Outcome.PASSED)))
        self.assertIsNone(not_checked_summary(()))


def baseline(
    rule: str,
    message: str,
    *,
    severity: Severity = "error",
    status: Status = "failed",
    path: str | None = None,
    line: int | None = None,
) -> Finding:
    """Return a finding of the baseline build of ``main.tex``, an error unless said otherwise."""
    return Finding(
        rule,
        message,
        severity=severity,
        status=status,
        path=path,
        line=line,
        details={"document": "main.tex", "stage": "baseline"},
    )


def missing_figure_run() -> list[Finding]:
    """Return the findings of a check whose missing figure stopped the build.

    The paper also cites a misspelled key and holds a TODO marker, two problems of their
    own.
    """
    return [
        Finding(
            "source.missing_dependency",
            "\\includegraphics names 'figures/plot', but the project has no such file.",
            severity="error",
            path="sections/figs.tex",
            line=2,
            details={"command": "includegraphics"},
        ),
        baseline(
            "build.tex_error",
            "./sections/figs.tex:2: LaTeX Error: File `figures/plot' not found.",
            path="sections/figs.tex",
            line=2,
        ),
        baseline(
            "build.tex_error",
            "./sections/figs.tex:2:  ==> Fatal error occurred, no output PDF file produced!",
            path="sections/figs.tex",
            line=2,
        ),
        baseline("build.failed", "Build tool exited with status 12.", path="main.tex"),
        baseline("build.missing_pdf", "No complete new PDF was produced.", path="main.tex"),
        baseline(
            "build.baseline",
            "Required baseline build did not succeed",
            status="inconclusive",
        ),
        baseline(
            "build.submission_dependencies",
            "Build dependency evidence is incomplete.",
            severity="warning",
            status="inconclusive",
            path="main.tex",
        ),
        baseline(
            "build.undefined_citation",
            "Citation resolution was not checked: the build stopped on a TeX error.",
            severity="warning",
            status="inconclusive",
        ),
        Finding(
            "bibliography.citation_coverage",
            "Citation key 'knuth1948' has no entry.",
            severity="error",
            path="sections/results.tex",
            line=5,
        ),
        Finding("source.edit_marker", "TODO", path="sections/figs.tex", line=3),
    ]


class FollowOnTests(unittest.TestCase):
    """A blocked report starts with its causes, each followed by the results it explains."""

    def report(self) -> Report:
        """Return the blocked preparation report of :func:`missing_figure_run`."""
        return Report("prepare", outcome=Outcome.BLOCKED, findings=missing_figure_run())

    def test_follow_ons_come_after_their_cause_and_name_it(self):
        views = finding_views(redact_report(self.report()), show_hidden=False)
        self.assertEqual(
            [(view.code, view.cause) for view in views],
            [
                ("TEX005", ""),
                ("BLD009", "TEX005 sections/figs.tex:2"),
                ("build.failed", "TEX005 sections/figs.tex:2"),
                ("build.missing_pdf", "TEX005 sections/figs.tex:2"),
                ("BLD009", "TEX005 sections/figs.tex:2"),
                ("build.baseline", "TEX005 sections/figs.tex:2"),
                ("BLD001", "TEX005 sections/figs.tex:2"),
                ("build.submission_dependencies", "TEX005 sections/figs.tex:2"),
                ("BIB101", ""),
                ("TEX001", ""),
            ],
        )
        # The TeX error that names the missing file comes first, before TeX's closing line.
        self.assertIn("File `figures/plot' not found", views[1].message)

    def test_the_failed_summary_of_several_documents_follows_their_problem(self):
        problem = baseline(
            "build.tex_error",
            "./extra.tex:3: Undefined control sequence.",
            path="extra.tex",
            line=3,
        )
        summary = Finding(
            "package.independent_documents",
            "At least one selected document package failed verification.",
            severity="error",
        )
        report = Report("prepare", outcome=Outcome.BLOCKED, findings=[summary, problem])
        views = finding_views(redact_report(report), show_hidden=False)
        self.assertEqual(
            [(view.code, view.cause) for view in views],
            [("BLD009", ""), ("PKG301", "BLD009 extra.tex:3")],
        )
        self.assertIn("Blocked: 1 problem to fix. Start with BLD009", render_terminal(report))

    def test_the_terminal_report_groups_follow_ons_and_ends_with_the_verdict(self):
        text = render_terminal(self.report())
        self.assertIn(
            "6 errors, 1 warning, 3 inconclusive, 0 not applicable, 0 passed results", text
        )
        self.assertLess(text.index("TEX005  "), text.index("Follow-on results"))
        self.assertLess(text.index("Follow-on results"), text.index("BIB101  "))
        self.assertTrue(
            text.endswith(
                "Blocked: 2 problems to fix. Start with TEX005 (Missing source dependencies) "
                "at sections/figs.tex:2. Nothing was published."
            ),
            text,
        )

    def test_compact_and_html_mark_follow_ons_and_carry_the_verdict(self):
        compact = render_compact(self.report()).splitlines()
        self.assertEqual(
            sum("| caused by: TEX005 sections/figs.tex:2 |" in row for row in compact), 7
        )
        self.assertTrue(compact[-1].startswith("verdict: Blocked: 2 problems to fix."))
        html = render_html(self.report())
        self.assertEqual(html.count('class="follow-on"'), 7)
        self.assertIn('<p class="counts">6 errors, 1 warning, 3 inconclusive', html)
        self.assertIn('<p class="verdict">Blocked: 2 problems to fix.', html)

    def test_the_verdict_starts_with_the_equally_urgent_problem_that_names_a_file(self):
        # A misspelled citation key: the build log's undefined citation only names the
        # project, while BIB101 names the file and line to fix. Like in a real run, BIB101
        # belongs to a later stage, so it is listed after the baseline build's results.
        findings = [
            baseline(
                "build.undefined_citation",
                "LaTeX Warning: Citation `knuth1948' on page 1 undefined on input line 5.",
            ),
            baseline(
                "build.undefined_reference", "LaTeX Warning: There were undefined references."
            ),
            Finding(
                "bibliography.citation_coverage",
                "Citation key 'knuth1948' has no entry in references/library.bib.",
                severity="error",
                path="sections/results.tex",
                line=5,
                details={"document": "main.tex", "stage": "bibliography coverage and fields"},
            ),
            baseline(
                "build.baseline", "Required baseline build did not succeed", status="inconclusive"
            ),
        ]
        report = Report("prepare", outcome=Outcome.BLOCKED, findings=findings)
        text = render_terminal(report)
        self.assertIn("\nExplain a check: fledge rule BIB101\n", text)
        self.assertTrue(
            text.endswith(
                "Blocked: 4 problems to fix. Start with BIB101 (Source citation coverage) at "
                "sections/results.tex:5. Nothing was published."
            ),
            text,
        )
        self.assertTrue(
            render_compact(report).endswith(
                "Start with BIB101 (Source citation "
                "coverage) at sections/results.tex:5. "
                "Nothing was published."
            )
        )

    def test_a_more_urgent_problem_without_a_file_still_comes_first(self):
        # A confirmed failure at the project outranks a file whose check could not decide.
        findings = [
            Finding(
                "bibliography.citation_coverage",
                "Citation key 'knuth1948' has no entry in references/library.bib.",
                severity="error",
                status="inconclusive",
                path="sections/results.tex",
                line=5,
                details={"document": "main.tex", "stage": "bibliography coverage and fields"},
            ),
            baseline(
                "build.undefined_reference", "LaTeX Warning: There were undefined references."
            ),
        ]
        text = render_terminal(Report("check", outcome=Outcome.BLOCKED, findings=findings))
        self.assertTrue(
            text.endswith(
                "Blocked: 2 problems to fix. Start with BLD002 (Undefined references in build log) "
                "at project."
            ),
            text,
        )

    def test_a_stopped_build_follows_its_cause_and_could_not_be_checked(self):
        findings = [
            baseline("build.timeout", "The build was stopped after 1 s.", path="main.tex"),
            baseline("build.missing_pdf", "No complete new PDF was produced.", path="main.tex"),
            baseline("build.undefined_citation", "Citation `knuth' undefined."),
            baseline("build.rerun_required", "Rerun to get cross-references right."),
        ]
        report = Report("check", outcome=Outcome.ERROR, findings=findings)
        views = finding_views(redact_report(report), show_hidden=False)
        self.assertEqual(views[0].code, "build.timeout")
        self.assertTrue(all(view.cause == "build.timeout main.tex" for view in views[1:]))
        self.assertTrue(render_terminal(report).endswith("Could not check: Build timed out."))

    def test_a_stopped_build_only_explains_its_own_stage(self):
        timeout = baseline("build.timeout", "Stopped after 1 s.", path="main.tex")
        log_error = Finding(
            "build.tex_error",
            "Undefined control sequence.",
            severity="error",
            path="main.tex",
            details={"document": "main.tex", "stage": "archive"},
        )
        missing_pdf = baseline("build.missing_pdf", "No PDF.")
        views = finding_views(
            redact_report(Report("prepare", findings=[timeout, log_error, missing_pdf])),
            show_hidden=False,
        )
        by_rule = {view.finding.rule: view for view in views}
        self.assertEqual(by_rule["build.missing_pdf"].cause, "build.timeout main.tex")
        self.assertEqual(by_rule["build.tex_error"].cause, "")

    def test_source_restatements_only_follow_causes_in_their_document(self):
        source = Finding(
            "source.missing_dependency",
            "Missing source.",
            severity="error",
            path="chapter.tex",
            details={"document": "paper"},
        )
        details = {"uncertainty": ["chapter.tex: Missing source."]}
        restatements = [
            Finding(
                "bibliography.citation_coverage",
                "Citation coverage is incomplete.",
                severity="error",
                status="inconclusive",
                details={**details, "document": document},
            )
            for document in ("paper", "supplement")
        ]
        views = finding_views(
            redact_report(Report("check", findings=[source, *restatements])), show_hidden=False
        )
        by_document = {view.finding.document: view.cause for view in views if view.code == "BIB101"}
        self.assertEqual(by_document, {"paper": "TEX005 chapter.tex", "supplement": ""})


class BriefStatusTests(unittest.TestCase):
    """A rejected request and a cancelled run print a short status instead of a report."""

    def test_a_rejected_request_is_one_error_and_one_hint(self):
        error = RequestError("Input does not exist: paper", "Pass the project folder or ZIP.")
        report = Report(
            "check",
            outcome=Outcome.ERROR,
            scope=REQUEST_SCOPE,
            findings=[request_error_finding(error, "unused")],
            execution={"not_checked": [{"area": "page_limit", "label": "page limit"}]},
        )
        self.assertEqual(
            render_terminal(report),
            "Error: Input does not exist: paper\nHint: Pass the project folder or ZIP.",
        )

    def test_a_cancelled_run_is_one_line_naming_the_running_task(self):
        report = Report(
            "check",
            outcome=Outcome.CANCELLED,
            findings=[
                cancelled_finding("Cancelled; no verified output was published"),
                failed_task_finding(
                    TaskResult("baseline build", TaskStatus.CANCELLED, error=CANCELLED_RUNNING)
                ),
                failed_task_finding(
                    TaskResult(
                        "source checks",
                        TaskStatus.CANCELLED,
                        error="Cancelled before prerequisites completed",
                    )
                ),
            ],
        )
        self.assertEqual(
            render_terminal(report), "Cancelled during baseline build; nothing was published."
        )
        compact = render_compact(report).splitlines()
        self.assertIn(
            "not run: 2 checks did not finish because the run was cancelled: baseline build, "
            "source checks",
            compact,
        )
        self.assertFalse(any(row.startswith("execution.task") for row in compact))
        self.assertEqual(
            compact[-1], "verdict: Cancelled during baseline build; nothing was published."
        )

    def test_cancelled_report_distinguishes_a_committed_archive_from_preview_paths(self):
        for artifacts, expected in (
            ({"paper.archive": "paper/submission.zip"}, "the verified output was published"),
            ({"preview.1": "previews/p1.png"}, "no submission archive was published"),
        ):
            with self.subTest(artifacts=artifacts):
                report = Report("prepare", outcome=Outcome.CANCELLED, artifacts=artifacts)
                for render in (render_terminal, render_compact, render_html):
                    text = " ".join(render(report).split())
                    self.assertIn(expected, text)
                    self.assertNotIn("nothing was published", text)


class BibliographyCommandTests(unittest.TestCase):
    """``bib check`` blocks an undefined citation, also beside an unrelated problem."""

    def bib_check(self, main: str) -> RedactedReport:
        """Run ``bib check`` on a project of ``main`` and the reference list ``BIB``."""
        with tempfile.TemporaryDirectory() as directory:
            source = write_project(Path(directory) / "paper", {"main.tex": main, "refs.bib": BIB})
            return asyncio.run(run_job(JobRequest(JobCommand.BIBLIOGRAPHY, source, Settings())))

    def test_a_missing_figure_does_not_hide_a_misspelled_citation(self):
        main = CITING.replace("\\cite{knuth}", "\\cite{knuht}").replace(
            "\\begin{document}\n", "\\begin{document}\n\\includegraphics{gone}\n"
        )
        report = self.bib_check(main)
        self.assertEqual(report.outcome, "blocked")
        codes = {(item.code, item.status) for item in report.findings}
        self.assertIn(("BIB101", "failed"), codes)
        self.assertNotIn("BIB009", {item.code for item in report.findings})

    def test_the_source_error_behind_incomplete_checks_is_shown_and_blocks(self):
        main = CITING.replace("\\cite{knuth}", "\\cite{knuht}").replace(
            "\\begin{document}\n", "\\begin{document}\n\\input{gone}\n"
        )
        report = self.bib_check(main)
        self.assertEqual(report.outcome, "blocked")
        codes = {item.code for item in report.findings}
        self.assertIn("BIB009", codes)
        self.assertIn("TEX005", codes)
        views = finding_views(redact_report(report), show_hidden=False)
        self.assertEqual(views[0].code, "TEX005")
        self.assertTrue(
            any(view.code == "BIB009" and view.cause.startswith("TEX005") for view in views)
        )


if __name__ == "__main__":
    unittest.main()
