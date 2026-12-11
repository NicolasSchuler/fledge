"""Tests of choosing a document's project in an editor and of one check of that project."""

from __future__ import annotations

import asyncio
import tempfile
from dataclasses import replace
from unittest.mock import patch

from latexprep.cli.ci_annotations import render_ci_annotations
from latexprep.cli.finding_view import RenderOptions
from latexprep.cli.lsp_diagnostics import report_diagnostics
from latexprep.cli.lsp_project import (
    ProjectCheck,
    ServerOptions,
    check_project,
    guessed_main,
    parse_server_options,
    project_root,
)
from latexprep.core.errors import RequestError
from latexprep.core.execution_records import read_execution_records
from latexprep.core.findings import Finding
from latexprep.core.options.workflow_options import DocumentOptions
from latexprep.core.redaction import scrub_local_paths
from latexprep.core.settings import Settings
from latexprep.tex.source_resolution import InstalledInputs
from latexprep.workflow import InstallationCache
from tests.support import AsyncProjectTestCase, ProjectTestCase

ARTICLE = "\\documentclass{article}\n\\begin{document}\nText.\n\\end{document}\n"
MARKED = ARTICLE.replace("Text.", "TODO: write this.")
SECTION = "\\section{Method}\nText.\n"


def open_findings(check: ProjectCheck, rule: str) -> list[Finding]:
    """Return the findings of ``rule`` that did not pass."""
    return [
        item
        for item in check.report.findings
        if item.rule == rule and item.status in {"failed", "inconclusive"}
    ]


class ProjectRootTests(ProjectTestCase):
    """Which folder is the project of a document."""

    def test_the_folder_of_the_settings_file_is_the_project(self):
        project = self.write_project(
            {"fledge.toml": "", "main.tex": ARTICLE, "sections/method.tex": SECTION}
        )
        workspace = [self.root]
        self.assertEqual(project_root(project / "sections" / "method.tex", workspace), project)

    def test_the_project_keeps_the_spelling_of_the_document_path(self):
        project = self.write_project({"fledge.toml": "", "sections/method.tex": SECTION})
        spelled = self.root / "link"
        spelled.symlink_to(project, target_is_directory=True)
        self.assertEqual(project_root(spelled / "sections" / "method.tex", []), spelled)

    def test_without_a_settings_file_the_innermost_open_folder_is_the_project(self):
        project = self.write_project({"paper/sections/method.tex": SECTION})
        folders = [self.root, project / "paper", project]
        document = project / "paper" / "sections" / "method.tex"
        self.assertEqual(project_root(document, folders), project / "paper")

    def test_a_document_of_its_own_outside_every_open_folder_is_its_own_project(self):
        project = self.write_project({"main.tex": ARTICLE, "other/main.tex": ARTICLE})
        self.assertEqual(project_root(project / "main.tex", [project / "other"]), project)

    def test_a_fragment_outside_every_open_folder_has_no_project(self):
        project = self.write_project({"method.tex": SECTION, "refs.bib": "", "notes.txt": ARTICLE})
        for name in ("method.tex", "refs.bib", "notes.txt", "missing.tex"):
            with self.subTest(document=name):
                self.assertIsNone(project_root(project / name, []))

    def test_an_invalid_pyproject_keeps_its_own_folder(self):
        project = self.write_project({"pyproject.toml": "[tool.fledge", "main.tex": ARTICLE})
        self.assertEqual(project_root(project / "main.tex", [project]), project)

    def test_ltx_and_latex_documents_are_recognized_outside_open_folders(self):
        project = self.write_project({"paper.ltx": ARTICLE, "draft.latex": ARTICLE})
        for name in ("paper.ltx", "draft.latex"):
            with self.subTest(document=name):
                self.assertEqual(project_root(project / name, []), project)

    def test_body_only_and_subfiles_fragments_are_not_standalone_projects(self):
        subfile = "\\documentclass[../main.tex]{subfiles}\n\\begin{document}\nHi\n\\end{document}\n"
        project = self.write_project(
            {"body.tex": "\\begin{document}\nText.\n\\end{document}\n", "ch1.tex": subfile}
        )
        for name in ("body.tex", "ch1.tex"):
            with self.subTest(document=name):
                self.assertIsNone(project_root(project / name, []))

    def test_symlinked_open_folder_matches_resolved_document_and_keeps_spelling(self):
        project = self.write_project({"sections/method.tex": SECTION})
        link = self.root / "workspace-link"
        link.symlink_to(project, target_is_directory=True)
        # Open folder via symlink, document via resolved path -> keeps document's spelling.
        self.assertEqual(project_root(project / "sections" / "method.tex", [link]), project)
        # Open folder resolved, document via symlink -> keeps document's spelling.
        self.assertEqual(project_root(link / "sections" / "method.tex", [project]), link)


class ServerOptionsTests(ProjectTestCase):
    """The options an editor may send."""

    def test_no_options_are_the_defaults(self):
        self.assertEqual(parse_server_options(None), ServerOptions())
        self.assertEqual(parse_server_options({}), ServerOptions())

    def test_presets_and_suggest_are_read(self):
        self.assertEqual(
            parse_server_options({"presets": ["arxiv", "academic-prose"], "suggest": True}),
            ServerOptions(presets=("arxiv", "academic-prose"), suggest=True),
        )

    def test_anything_else_is_rejected_with_the_options_that_exist(self):
        for name, raw in (
            ("not a table", ["suggest"]),
            ("unknown option", {"online": True}),
            ("presets not a list", {"presets": "arxiv"}),
            ("preset not a name", {"presets": [1]}),
            ("suggest not a flag", {"suggest": "yes"}),
        ):
            with self.subTest(options=name), self.assertRaises(RequestError) as raised:
                parse_server_options(raw)
            self.assertIn("presets", raised.exception.suggestion)


class GuessedMainTests(ProjectTestCase):
    """Which main file a run uses when the settings name none."""

    def setUp(self) -> None:
        """Write a project with two documents and a fragment."""
        super().setUp()
        self.project = self.write_project(
            {"paper.tex": ARTICLE, "supplement.tex": ARTICLE, "sections/method.tex": SECTION}
        )

    def guess(self, settings: Settings, document: str, remembered: str | None = None) -> str | None:
        """Guess the main file for ``document`` of the project."""
        return guessed_main(settings, self.project, self.project / document, remembered)

    def test_a_document_of_its_own_is_the_main_file(self):
        self.assertEqual(self.guess(Settings(), "supplement.tex", "paper.tex"), "supplement.tex")

    def test_a_fragment_keeps_the_remembered_main_file(self):
        self.assertEqual(self.guess(Settings(), "sections/method.tex", "paper.tex"), "paper.tex")

    def test_a_remembered_main_file_that_is_gone_is_forgotten(self):
        self.assertIsNone(self.guess(Settings(), "sections/method.tex", "removed.tex"))

    def test_a_fragment_without_a_remembered_main_file_leaves_the_choice_to_the_job(self):
        self.assertIsNone(self.guess(Settings(), "sections/method.tex"))

    def test_settings_that_name_a_main_file_or_documents_always_win(self):
        defaults = Settings()
        documents = (DocumentOptions(name="paper", main="paper.tex"),)
        for name, settings in (
            ("main", replace(defaults, main="paper.tex")),
            (
                "documents",
                replace(defaults, workflow=replace(defaults.workflow, documents=documents)),
            ),
        ):
            with self.subTest(settings=name):
                self.assertIsNone(self.guess(settings, "supplement.tex", "supplement.tex"))

    def test_ltx_and_latex_documents_can_be_guessed_as_main(self):
        self.write("project/paper.ltx", ARTICLE)
        self.write("project/draft.latex", ARTICLE)
        self.assertEqual(self.guess(Settings(), "paper.ltx", "paper.tex"), "paper.ltx")
        self.assertEqual(self.guess(Settings(), "draft.latex", "paper.tex"), "draft.latex")

    def test_body_header_and_subfiles_fragments_do_not_hijack_guessed_main(self):
        self.write("project/body.tex", "\\begin{document}\nText.\n\\end{document}\n")
        self.write("project/header.tex", "\\documentclass{article}\n\\usepackage{amsmath}\n")
        self.write(
            "project/sections/ch1.tex",
            "\\documentclass[../paper.tex]{subfiles}\n\\begin{document}\nCh1\n\\end{document}\n",
        )
        for name in ("body.tex", "header.tex", "sections/ch1.tex"):
            with self.subTest(document=name):
                self.assertEqual(self.guess(Settings(), name, "paper.tex"), "paper.tex")

    def test_symlinked_document_path_resolves_relative_to_root(self):
        link = self.root / "project-link"
        link.symlink_to(self.project, target_is_directory=True)
        self.assertEqual(
            guessed_main(Settings(), self.project, link / "supplement.tex", "paper.tex"),
            "supplement.tex",
        )


class CheckProjectTests(AsyncProjectTestCase):
    """One run on a project, whose failures are findings."""

    async def test_a_marker_is_found_and_gone_after_the_file_is_corrected(self):
        project = self.write_project({"main.tex": MARKED})
        first = await check_project(project, project / "main.tex", None)
        [found] = open_findings(first, "source.edit_marker")
        self.assertEqual((found.path, found.line), ("main.tex", 3))
        self.write("project/main.tex", ARTICLE)
        second = await check_project(project, project / "main.tex", None)
        self.assertEqual(open_findings(second, "source.edit_marker"), [])

    async def test_an_invalid_settings_file_is_a_finding(self):
        project = self.write_project({"fledge.toml": "max_pages = 'ten'\n", "main.tex": ARTICLE})
        check = await check_project(project, project / "main.tex", None)
        [rejected] = open_findings(check, "execution.request")
        self.assertIn("max_pages", rejected.message)
        self.assertTrue(rejected.prevents_checking)

    async def test_nested_broken_settings_do_not_fall_back_to_an_ancestor_project(self):
        project = self.write_project({"fledge.toml": "", "paper/sections/intro.tex": SECTION})
        document = project / "paper/sections/intro.tex"
        for filename in ("pyproject.toml", "fledge.toml"):
            for content in (b"[tool.fledge", b"# invalid UTF-8 \xff"):
                with self.subTest(filename=filename, content=content):
                    path = project / "paper" / filename
                    path.write_bytes(content)
                    root = project_root(document, [project])
                    self.assertEqual(root, path.parent)
                    assert root is not None
                    with patch("latexprep.cli.lsp_project.run_job") as job:
                        check = await check_project(root, document, None)
                    job.assert_not_called()
                    [rejected] = open_findings(check, "execution.request")
                    self.assertIn("Cannot read settings", rejected.message)
                    self.assertEqual(
                        read_execution_records(check.report.execution).config_path,
                        scrub_local_paths(str(path)),
                    )
                    path.unlink()

    async def test_a_project_that_cannot_be_imported_is_a_finding(self):
        project = self.write_project({"main.tex": ARTICLE, "figure.pdf": b"%PDF-1.4\n"})
        (project / "link.pdf").symlink_to(project / "figure.pdf")
        check = await check_project(project, project / "main.tex", None)
        [rejected] = open_findings(check, "execution.request")
        self.assertIn("link", rejected.message.lower())
        # The folder may be more than the paper: the next step says how to narrow it.
        assert rejected.suggestion is not None
        self.assertIn("whole folder 'project' was checked", rejected.suggestion)
        self.assertIn("put a fledge.toml beside the paper", rejected.suggestion)

    async def test_with_a_settings_file_the_next_step_does_not_ask_for_one(self):
        project = self.write_project(
            {"fledge.toml": "", "main.tex": ARTICLE, "figure.pdf": b"%PDF-1.4\n"}
        )
        (project / "link.pdf").symlink_to(project / "figure.pdf")
        check = await check_project(project, project / "main.tex", None)
        [rejected] = open_findings(check, "execution.request")
        self.assertEqual(
            rejected.suggestion,
            "Correct the project or its settings file, then save the file again.",
        )

    async def test_rejected_options_are_a_finding(self):
        project = self.write_project({"main.tex": ARTICLE})
        check = await check_project(project, project / "main.tex", {"online": True})
        [rejected] = open_findings(check, "execution.request")
        self.assertIn("Unknown server option(s): online", rejected.message)

    async def test_online_checks_stay_off_whatever_the_settings_file_says(self):
        settings = "[online_checks]\nonline = true\nonline_doi_resolution = true\n"
        project = self.write_project({"fledge.toml": settings, "main.tex": ARTICLE})
        check = await check_project(project, project / "main.tex", None)
        self.assertEqual(open_findings(check, "execution.request"), [])
        online = check.report.settings["online_checks"]
        assert isinstance(online, dict)
        self.assertIs(online["online"], False)

    async def test_the_editor_options_add_suggestions_and_presets(self):
        quoted = ARTICLE.replace("Text.", 'A "quoted" word.')
        project = self.write_project({"main.tex": quoted})
        plain = await check_project(project, project / "main.tex", None)
        self.assertEqual(open_findings(plain, "style.straight_quotes"), [])
        options = {"suggest": True, "presets": ["arxiv"]}
        chosen = await check_project(project, project / "main.tex", options)
        self.assertEqual(len(open_findings(chosen, "style.straight_quotes")), 1)
        self.assertEqual(read_execution_records(chosen.report.execution).preset, "arxiv")

    async def test_the_opened_document_is_the_main_file_and_is_remembered_for_a_fragment(self):
        project = self.write_project(
            {"paper.tex": ARTICLE, "supplement.tex": MARKED, "sections/method.tex": SECTION}
        )
        fragment = project / "sections" / "method.tex"
        undecided = await check_project(project, fragment, None)
        self.assertIsNone(undecided.main)
        self.assertEqual(len(open_findings(undecided, "project.main_selection")), 1)
        opened = await check_project(project, project / "supplement.tex", None)
        self.assertEqual((opened.main, opened.report.main), ("supplement.tex", "supplement.tex"))
        remembered = await check_project(project, fragment, None, opened.main)
        self.assertEqual((remembered.main, remembered.report.main), ("supplement.tex",) * 2)
        self.assertEqual(open_findings(remembered, "project.main_selection"), [])

    async def test_the_main_file_of_the_settings_is_not_replaced_by_the_opened_document(self):
        project = self.write_project(
            {"fledge.toml": 'main = "paper.tex"\n', "paper.tex": ARTICLE, "supplement.tex": MARKED}
        )
        check = await check_project(project, project / "supplement.tex", None)
        self.assertIsNone(check.main)
        self.assertEqual(check.report.main, "paper.tex")

    async def test_configured_documents_are_returned_with_their_source_directories(self):
        settings = (
            '[[workflow.documents]]\nname = "paper"\nmain = "main.tex"\n'
            'source_directory = "paper"\n\n'
            '[[workflow.documents]]\nname = "supplement"\nmain = "main.tex"\n'
            'source_directory = "supplement"\n'
        )
        project = self.write_project(
            {"fledge.toml": settings, "paper/main.tex": ARTICLE, "supplement/main.tex": MARKED}
        )
        check = await check_project(project, project / "supplement" / "main.tex", None)
        self.assertEqual(check.documents, {"paper": "paper", "supplement": "supplement"})
        [found] = open_findings(check, "source.edit_marker")
        self.assertEqual((found.document, found.path, found.line), ("supplement", "main.tex", 3))

    async def test_ci_and_editor_locate_identical_filenames_in_distinct_directories(self):
        project = self.write_project(
            {
                "fledge.toml": (
                    '[[workflow.documents]]\nname = "paper"\nmain = "main.tex"\n'
                    'source_directory = "./one/"\n'
                    '[[workflow.documents]]\nname = "supplement"\nmain = "main.tex"\n'
                    'source_directory = "two"\n'
                ),
                "one/main.tex": MARKED,
                "two/main.tex": MARKED,
            }
        )
        anchor = project / "one/main.tex"
        check = await check_project(project, anchor, None)
        marks = report_diagnostics(
            check.report, root=project, anchor=anchor, documents=check.documents, count_units=len
        )
        locations = {
            (path.relative_to(self.root).as_posix(), mark.line + 1)
            for path, diagnostics in marks.items()
            for mark in diagnostics
            if mark.code == "TEX001"
        }
        self.assertEqual(locations, {("project/one/main.tex", 3), ("project/two/main.tex", 3)})
        annotations = render_ci_annotations(
            check.report, options=RenderOptions(annotation_prefix=project.name)
        )
        for path, line in locations:
            self.assertIn(f"file={path},line={line}", annotations)

    async def test_autodiscovered_reference_pdf_and_template_reference_escapes_are_blocked(self):
        for label, config_toml in (
            (
                "reference_pdf",
                '[[workflow.documents]]\nname = "paper"\nmain = "main.tex"\n'
                'reference_pdf = "../outside.pdf"\n',
            ),
            (
                "template_references",
                '[submission_checks]\ntemplate_references = [["main.tex", "../outside.tex"]]\n',
            ),
        ):
            with self.subTest(setting=label):
                project = self.write_project(
                    {"fledge.toml": config_toml, "main.tex": ARTICLE}, name=f"escape-{label}"
                )
                check = await check_project(project, project / "main.tex", None)
                self.assertEqual(check.report.outcome, "error")
                self.assertIn("Auto-discovered settings file", check.report.findings[0].message)

    async def test_a_defect_is_a_finding_and_not_an_exception(self):
        project = self.write_project({"main.tex": ARTICLE})
        with patch("latexprep.cli.lsp_project.run_job", side_effect=RuntimeError("broken")):
            check = await check_project(project, project / "main.tex", None)
        [defect] = open_findings(check, "execution.internal")
        self.assertIn("RuntimeError", defect.message)

    async def test_a_successful_check_does_not_redact_the_report_twice(self):
        project = self.write_project({"main.tex": ARTICLE})
        with patch("latexprep.cli.lsp_project.redact_report") as redundant_redact:
            check = await check_project(project, project / "main.tex", None)
        self.assertEqual(check.report.outcome, "passed")
        redundant_redact.assert_not_called()

    async def test_installation_cache_reuses_lookup_answers_across_checks(self):
        source = (
            "\\documentclass{article}\n\\begin{document}\n"
            "\\input{glyphtounicode}\nText.\n\\end{document}\n"
        )
        project = self.write_project({"main.tex": source})
        calls: list[list[str]] = []

        async def fake_lookup(names, _work, _runner):
            asked = list(names)
            calls.append(asked)
            return InstalledInputs(
                frozenset(asked),
                {"glyphtounicode.tex": "/texlive/tex/generic/pdftex/glyphtounicode.tex"},
            )

        cache = InstallationCache(lookup=fake_lookup)
        first = await check_project(project, project / "main.tex", None, installation_cache=cache)
        second = await check_project(project, project / "main.tex", None, installation_cache=cache)
        self.assertEqual(open_findings(first, "source.missing_dependency"), [])
        self.assertEqual(open_findings(second, "source.missing_dependency"), [])
        self.assertEqual(calls, [["glyphtounicode.tex"]])

    async def test_unshipped_settings_file_is_excluded_from_identity_term_scan(self):
        project = self.write_project(
            {
                "fledge.toml": '[submission_checks]\nidentity_terms = ["Ada Lovelace"]\n',
                "main.tex": ARTICLE,
            }
        )
        with patch("latexprep.cli.command_settings.record_settings_source"):
            check = await check_project(project, project / "fledge.toml", None)
        self.assertEqual(check.report.outcome, "passed")
        [finding] = [item for item in check.report.findings if item.code == "PRV001"]
        self.assertEqual(finding.status, "passed")
        self.assertIn(
            "not searched for in the settings file that lists them (fledge.toml)",
            str(finding.details.get("scope", "")),
        )

    async def test_shipped_settings_file_is_scanned_for_identity_terms(self):
        project = self.write_project(
            {
                "fledge.toml": (
                    '[package]\ninclude = ["fledge.toml"]\n\n'
                    '[submission_checks]\nidentity_terms = ["Ada Lovelace"]\n'
                ),
                "main.tex": ARTICLE,
            }
        )
        check = await check_project(project, project / "fledge.toml", None)
        [found] = open_findings(check, "submission.identity_terms")
        matches = found.details.get("matches")
        self.assertIsInstance(matches, list)
        self.assertEqual({item["path"] for item in matches}, {"fledge.toml"})


class CancellationTests(AsyncProjectTestCase):
    """A run that is cancelled, as a newer save cancels the run before it."""

    async def test_a_cancelled_run_raises_and_leaves_no_temporary_folder(self):
        project = self.write_project({"main.tex": MARKED})
        workspaces = self.root / "workspaces"
        workspaces.mkdir()
        with patch.object(tempfile, "tempdir", str(workspaces)):
            run = asyncio.create_task(check_project(project, project / "main.tex", None))
            while not any(workspaces.iterdir()):
                self.assertFalse(run.done(), "the run finished before it created a workspace")
                await asyncio.sleep(0)
            run.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await run
        self.assertEqual(list(workspaces.iterdir()), [])
