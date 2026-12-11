"""Tests of the language server: when projects are checked and what an editor receives."""

from __future__ import annotations

import asyncio
import importlib.util
import unittest
from pathlib import Path
from unittest.mock import patch

from latexprep.cli.lsp_project import ProjectCheck
from latexprep.core.report import Report, redact_report
from tests.support import AsyncProjectTestCase

if importlib.util.find_spec("pygls") is None:
    raise unittest.SkipTest("the language server needs pygls, from the 'lsp' extra")

from lsprotocol import types
from pygls.workspace import Workspace

from latexprep.cli.lsp_server import DIAGNOSTIC_SOURCE, FledgeLanguageServer, ProjectRuns

ARTICLE = "\\documentclass{article}\n\\begin{document}\nText.\n\\end{document}\n"
MARKED = ARTICLE.replace("Text.", "TODO: write this.")
WITH_SECTION = ARTICLE.replace("Text.", "\\input{sections/method}")
MARKED_SECTION = "\\section{Method}\nTODO: describe the method.\n"
SECTION = "\\section{Method}\nText.\n"


async def settled() -> None:
    """Wait until every task but the test's own has finished and its callbacks have run."""
    while others := asyncio.all_tasks() - {asyncio.current_task()}:
        await asyncio.wait(others)
        await asyncio.sleep(0)


class ControlledChecks:
    """Checks that record their calls and finish only when the test opens the gate.

    Attributes:
        calls: The project, document and remembered main file of each check started.
        gate: Set to let the checks finish; set from the start unless a test clears it.
        most_at_once: The largest number of checks that ran at the same time.
        mains: The main file each check reports for its project.
        failure: An error every check raises instead of finishing.
    """

    def __init__(self) -> None:
        self.calls: list[tuple[Path, Path, str | None]] = []
        self.gate = asyncio.Event()
        self.gate.set()
        self.most_at_once = 0
        self.mains: dict[Path, str] = {}
        self.failure: Exception | None = None
        self._running = 0

    async def __call__(self, root: Path, document: Path, remembered: str | None) -> ProjectCheck:
        self.calls.append((root, document, remembered))
        self._running += 1
        self.most_at_once = max(self.most_at_once, self._running)
        try:
            await self.gate.wait()
        finally:
            self._running -= 1
        if self.failure is not None:
            raise self.failure
        return ProjectCheck(redact_report(Report("inspect")), self.mains.get(root))

    async def started(self, count: int) -> None:
        """Wait until ``count`` checks have started."""
        while len(self.calls) < count:
            await asyncio.sleep(0)


class ProjectRunsTests(unittest.IsolatedAsyncioTestCase):
    """When a project is checked, and which checks publish."""

    def setUp(self) -> None:
        """Create checks under the test's control and the runs that start them."""
        self.checks = ControlledChecks()
        self.published: list[tuple[Path, Path]] = []
        self.defects: list[BaseException] = []
        self.runs = ProjectRuns(
            self.checks,
            lambda root, document, _check: self.published.append((root, document)),
            self.defects.append,
            delay=0,
        )
        self.paper = Path("/work/paper")
        self.thesis = Path("/work/thesis")

    async def test_a_request_checks_the_project_and_publishes_the_result(self):
        self.runs.request(self.paper, self.paper / "main.tex")
        await settled()
        self.assertEqual(self.checks.calls, [(self.paper, self.paper / "main.tex", None)])
        self.assertEqual(self.published, [(self.paper, self.paper / "main.tex")])
        self.assertEqual(self.defects, [])

    async def test_requests_in_quick_succession_start_one_check_for_the_last_document(self):
        for name in ("main.tex", "method.tex", "refs.bib"):
            self.runs.request(self.paper, self.paper / name)
        await settled()
        self.assertEqual(self.checks.calls, [(self.paper, self.paper / "refs.bib", None)])
        self.assertEqual(self.published, [(self.paper, self.paper / "refs.bib")])

    async def test_a_new_request_replaces_the_running_check_which_publishes_nothing(self):
        self.checks.gate.clear()
        self.runs.request(self.paper, self.paper / "main.tex")
        await self.checks.started(1)
        self.runs.request(self.paper, self.paper / "method.tex")
        await self.checks.started(2)
        self.checks.gate.set()
        await settled()
        self.assertEqual(self.published, [(self.paper, self.paper / "method.tex")])
        self.assertEqual(self.checks.most_at_once, 1)
        self.assertEqual(self.defects, [])

    async def test_checks_of_different_projects_run_one_after_the_other(self):
        self.checks.gate.clear()
        self.runs.request(self.paper, self.paper / "main.tex")
        self.runs.request(self.thesis, self.thesis / "main.tex")
        await self.checks.started(1)
        for _ in range(5):
            await asyncio.sleep(0)
        self.assertEqual(len(self.checks.calls), 1)
        self.checks.gate.set()
        await settled()
        self.assertEqual(self.checks.most_at_once, 1)
        self.assertCountEqual(
            self.published,
            [(self.paper, self.paper / "main.tex"), (self.thesis, self.thesis / "main.tex")],
        )

    async def test_the_main_file_a_check_reports_is_remembered_for_its_project(self):
        self.checks.mains[self.paper] = "paper.tex"
        self.runs.request(self.paper, self.paper / "paper.tex")
        await settled()
        del self.checks.mains[self.paper]
        for _ in range(2):
            self.runs.request(self.paper, self.paper / "method.tex")
            self.runs.request(self.thesis, self.thesis / "method.tex")
            await settled()
        remembered = {(root, main) for root, _document, main in self.checks.calls[1:]}
        self.assertEqual(remembered, {(self.paper, "paper.tex"), (self.thesis, None)})

    async def test_a_check_that_fails_unexpectedly_is_reported_and_the_next_one_runs(self):
        self.checks.failure = RuntimeError("injected defect")
        self.runs.request(self.paper, self.paper / "main.tex")
        await settled()
        self.assertEqual(self.defects, [self.checks.failure])
        self.assertEqual(self.published, [])
        self.checks.failure = None
        self.runs.request(self.paper, self.paper / "main.tex")
        await settled()
        self.assertEqual(self.published, [(self.paper, self.paper / "main.tex")])

    async def test_cancelling_all_stops_the_waiting_and_the_running_checks(self):
        self.checks.gate.clear()
        self.runs.request(self.paper, self.paper / "main.tex")
        self.runs.request(self.thesis, self.thesis / "main.tex")
        await self.checks.started(1)
        self.runs.cancel_all()
        self.checks.gate.set()
        await settled()
        self.assertEqual(len(self.checks.calls), 1)
        self.assertEqual(self.published, [])
        self.assertEqual(self.defects, [])

    async def test_live_tasks_keep_strong_references_while_a_replaced_check_unwinds(self):
        self.checks.gate.clear()
        self.runs.request(self.paper, self.paper / "main.tex")
        await self.checks.started(1)
        first_task = self.runs._tasks[self.paper]
        self.runs.request(self.paper, self.paper / "method.tex")
        self.assertIn(first_task, self.runs._live_tasks)
        self.checks.gate.set()
        await settled()
        self.assertEqual(self.runs._live_tasks, set())


class RecordingServer(FledgeLanguageServer):
    """A server without an editor: it records what it would send.

    Args:
        folders: The folders open in the editor.

    Attributes:
        sent: The diagnostics published, in order.
        logged: The messages written to the editor's log.
    """

    def __init__(self, folders: list[Path], *, root_uri: str | None = None) -> None:
        super().__init__()
        self.sent: list[types.PublishDiagnosticsParams] = []
        self.logged: list[types.LogMessageParams] = []
        self._folders = Workspace(
            root_uri,
            workspace_folders=[
                types.WorkspaceFolder(uri=folder.as_uri(), name=folder.name) for folder in folders
            ],
        )

    @property
    def workspace(self) -> Workspace:
        return self._folders

    def text_document_publish_diagnostics(self, params: types.PublishDiagnosticsParams) -> None:
        self.sent.append(params)

    def window_log_message(self, params: types.LogMessageParams) -> None:
        self.logged.append(params)

    def diagnostics(self) -> dict[str, list[types.Diagnostic]]:
        """Return the diagnostics an editor would show now, by address."""
        return {params.uri: list(params.diagnostics) for params in self.sent}


class ServerTests(AsyncProjectTestCase):
    """What the server publishes when a document is opened or saved."""

    async def changed(self, server: RecordingServer, document: Path) -> None:
        """Tell the server that a document was opened or saved, and wait for its check."""
        server.document_changed(document.as_uri())
        await settled()

    async def test_a_finding_is_published_as_a_diagnostic_of_its_line(self):
        project = self.write_project({"main.tex": MARKED})
        server = RecordingServer([project])
        await self.changed(server, project / "main.tex")
        [published] = server.sent
        self.assertEqual(published.uri, (project / "main.tex").as_uri())
        self.assertIsNone(published.version)
        [diagnostic] = published.diagnostics
        self.assertEqual(diagnostic.code, "TEX001")
        self.assertEqual(diagnostic.source, DIAGNOSTIC_SOURCE)
        self.assertEqual(diagnostic.severity, types.DiagnosticSeverity.Warning)
        self.assertEqual(
            diagnostic.range,
            types.Range(
                start=types.Position(line=2, character=0),
                end=types.Position(line=2, character=len("TODO: write this.")),
            ),
        )
        self.assertIn("TODO", diagnostic.message)
        assert diagnostic.code_description is not None
        self.assertTrue(diagnostic.code_description.href.startswith("https://"))
        self.assertEqual(server.logged, [])

    async def test_a_corrected_document_is_published_without_diagnostics(self):
        project = self.write_project({"main.tex": MARKED})
        server = RecordingServer([project])
        await self.changed(server, project / "main.tex")
        self.write("project/main.tex", ARTICLE)
        await self.changed(server, project / "main.tex")
        self.assertEqual([len(published.diagnostics) for published in server.sent], [1, 0])

    async def test_a_clean_document_is_published_so_the_editor_knows_the_check_ran(self):
        project = self.write_project({"main.tex": ARTICLE})
        server = RecordingServer([project])
        await self.changed(server, project / "main.tex")
        self.assertEqual(server.diagnostics(), {(project / "main.tex").as_uri(): []})

    async def test_other_files_of_the_project_get_their_diagnostics_and_lose_them_again(self):
        project = self.write_project(
            {"main.tex": WITH_SECTION, "sections/method.tex": MARKED_SECTION}
        )
        main, section = project / "main.tex", project / "sections" / "method.tex"
        server = RecordingServer([project])
        await self.changed(server, main)
        shown = server.diagnostics()
        self.assertEqual(shown[main.as_uri()], [])
        self.assertEqual([found.code for found in shown[section.as_uri()]], ["TEX001"])
        self.write("project/sections/method.tex", SECTION)
        await self.changed(server, main)
        self.assertEqual(server.diagnostics(), {main.as_uri(): [], section.as_uri(): []})
        # A file that is already clear is not published again.
        await self.changed(server, main)
        self.assertEqual([published.uri for published in server.sent[4:]], [main.as_uri()])

    async def test_saving_the_settings_file_checks_its_project(self):
        project = self.write_project({"fledge.toml": "", "main.tex": MARKED})
        settings, main = (project / "fledge.toml").as_uri(), (project / "main.tex").as_uri()
        server = RecordingServer([])
        await self.changed(server, project / "fledge.toml")
        shown = server.diagnostics()
        self.assertEqual(shown[settings], [])
        self.assertEqual([found.code for found in shown[main]], ["TEX001"])
        # A settings file that cannot be used is a mark on that file, and the marks of
        # the check before it go.
        self.write("project/fledge.toml", "max_pages = 'ten'\n")
        await self.changed(server, project / "fledge.toml")
        shown = server.diagnostics()
        [rejected] = shown[settings]
        self.assertIn("max_pages", rejected.message)
        self.assertEqual(rejected.range.start.line, 0)
        self.assertEqual(shown[main], [])

    async def test_a_document_keeps_the_address_the_editor_gave_it(self):
        project = self.write_project({"main.tex": MARKED}, name="a+b")
        address = f"file://{project}/main.tex"
        self.assertNotEqual(address, (project / "main.tex").as_uri())
        server = RecordingServer([])
        server.document_changed(address)
        await settled()
        self.assertEqual([published.uri for published in server.sent], [address])

    async def test_documents_that_are_no_files_or_belong_to_no_project_are_ignored(self):
        fragment = self.write("loose/method.tex", SECTION)
        server = RecordingServer([])
        for address in ("untitled:Untitled-1", "git:/work/main.tex", fragment.as_uri()):
            server.document_changed(address)
        await settled()
        self.assertEqual(server.sent, [])

    async def test_the_options_of_the_editor_reach_the_check(self):
        project = self.write_project({"main.tex": ARTICLE})
        server = RecordingServer([project])
        server.options = {"online": True}
        await self.changed(server, project / "main.tex")
        [published] = server.sent
        [diagnostic] = published.diagnostics
        self.assertIn("Unknown server option(s): online", diagnostic.message)
        self.assertEqual(diagnostic.range.start.line, 0)

    async def test_an_unexpected_error_goes_to_the_log_and_the_server_keeps_checking(self):
        project = self.write_project({"main.tex": MARKED})
        server = RecordingServer([project])
        defect = RuntimeError("injected defect")
        with patch("latexprep.cli.lsp_server.check_project", side_effect=defect):
            await self.changed(server, project / "main.tex")
        [logged] = server.logged
        self.assertEqual(logged.type, types.MessageType.Error)
        self.assertIn("RuntimeError: injected defect", logged.message)
        self.assertEqual(server.sent, [])
        await self.changed(server, project / "main.tex")
        self.assertEqual([len(published.diagnostics) for published in server.sent], [1])

    async def test_after_the_shutdown_request_nothing_is_checked_or_published(self):
        project = self.write_project({"main.tex": MARKED})
        server = RecordingServer([project])
        server.document_changed((project / "main.tex").as_uri())
        server.shutdown_requested()
        server.document_changed((project / "main.tex").as_uri())
        await settled()
        self.assertTrue(server.shut_down)
        self.assertEqual(server.sent, [])
        self.assertEqual(server.logged, [])

    async def test_adding_and_removing_settings_file_clears_diagnostics_from_previous_root(self):
        repo = self.write_project(
            {"paper/main.tex": WITH_SECTION, "paper/sections/method.tex": MARKED_SECTION},
            name="repo",
        )
        main = repo / "paper" / "main.tex"
        section = repo / "paper" / "sections" / "method.tex"
        settings = repo / "paper" / "fledge.toml"
        server = RecordingServer([repo])
        # First check runs under ``repo`` (no settings file yet) and marks sections/method.tex.
        await self.changed(server, main)
        self.assertEqual([f.code for f in server.diagnostics()[section.as_uri()]], ["TEX001"])
        # Adding paper/fledge.toml narrows root to ``repo/paper``; fixing method.tex clears it.
        settings.write_text('main = "main.tex"\n', encoding="utf-8")
        section.write_text(SECTION, encoding="utf-8")
        await self.changed(server, main)
        self.assertEqual(server.diagnostics()[section.as_uri()], [])
        # Breaking fledge.toml puts a diagnostic on fledge.toml under ``repo/paper``.
        settings.write_text("max_pages = 'ten'\n", encoding="utf-8")
        await self.changed(server, settings)
        self.assertEqual(len(server.diagnostics()[settings.as_uri()]), 1)
        # Removing fledge.toml widens root back to ``repo`` and clears the old fledge.toml mark.
        settings.unlink()
        await self.changed(server, main)
        self.assertEqual(server.diagnostics()[settings.as_uri()], [])

    async def test_removing_workspace_folder_does_not_resurrect_legacy_root_path(self):
        project = self.write_project({"main.tex": MARKED})
        folder = types.WorkspaceFolder(uri=project.as_uri(), name="project")
        server = RecordingServer([project], root_uri=project.as_uri())
        server.initialize_client(
            types.InitializeParams(
                capabilities=types.ClientCapabilities(),
                root_uri=project.as_uri(),
                workspace_folders=[folder],
            )
        )
        await self.changed(server, project / "main.tex")
        self.assertEqual(len(server.diagnostics()[(project / "main.tex").as_uri()]), 1)
        server.workspace.remove_folder(project.as_uri())
        server.workspace_folders_changed(
            types.DidChangeWorkspaceFoldersParams(
                event=types.WorkspaceFoldersChangeEvent(added=[], removed=[folder])
            )
        )
        self.assertEqual(server._open_folders(), [])
        self.assertEqual(server.diagnostics()[(project / "main.tex").as_uri()], [])

    async def test_closing_a_standalone_document_clears_its_diagnostics_and_prunes_state(self):
        project = self.write_project({"main.tex": MARKED})
        main = project / "main.tex"
        server = RecordingServer([])
        server.document_opened(main.as_uri())
        await settled()
        self.assertEqual(len(server.diagnostics()[main.as_uri()]), 1)
        server.document_closed(main.as_uri())
        self.assertEqual(server.diagnostics()[main.as_uri()], [])
        self.assertEqual(server._marked, {})
        self.assertEqual(server._addresses, {})

    async def test_saving_a_valid_settings_file_anchors_project_wide_findings_on_main(self):
        project = self.write_project(
            {
                "fledge.toml": 'main = "main.tex"\nexpected_document_class = "report"\n',
                "main.tex": ARTICLE,
            }
        )
        settings = project / "fledge.toml"
        main = project / "main.tex"
        server = RecordingServer([])
        await self.changed(server, settings)
        shown = server.diagnostics()
        self.assertEqual(shown[settings.as_uri()], [])
        self.assertTrue(shown[main.as_uri()])

    async def test_rapid_document_changes_preserve_arrival_order_off_loop(self):
        project = self.write_project(
            {"main.tex": ARTICLE, "a.tex": SECTION, "b.tex": SECTION, "c.tex": SECTION}
        )
        server = RecordingServer([project])
        seen: list[Path] = []
        original_request = server.runs.request

        def record_request(root: Path, document: Path) -> None:
            seen.append(document)
            original_request(root, document)

        server.runs.request = record_request  # type: ignore[method-assign]
        for name in ("a.tex", "b.tex", "c.tex"):
            server.document_changed((project / name).as_uri())
        await settled()
        self.assertEqual([path.name for path in seen], ["a.tex", "b.tex", "c.tex"])

    async def test_closing_a_standalone_document_during_root_resolution_schedules_nothing(self):
        project = self.write_project({"main.tex": MARKED})
        main = project / "main.tex"
        server = RecordingServer([])
        entered = asyncio.Event()
        release = asyncio.Event()
        loop = asyncio.get_running_loop()

        def slow_root(document: Path, folders: tuple[Path, ...]) -> Path | None:
            loop.call_soon_threadsafe(entered.set)
            asyncio.run_coroutine_threadsafe(release.wait(), loop).result(timeout=5)
            return project

        with patch("latexprep.cli.lsp_server.project_root", side_effect=slow_root):
            server.document_opened(main.as_uri())
            await entered.wait()
            server.document_closed(main.as_uri())
            release.set()
            await settled()
        self.assertEqual(server.sent, [])
        self.assertEqual(server._marked, {})
        self.assertEqual(server._document_roots, {})
        self.assertEqual(server._closed_at, {})

    async def test_removing_workspace_folder_cancels_in_flight_check_before_first_publish(self):
        project = self.write_project({"main.tex": MARKED})
        main = project / "main.tex"
        folder = types.WorkspaceFolder(uri=project.as_uri(), name="project")
        server = RecordingServer([project])
        server.initialize_client(
            types.InitializeParams(
                capabilities=types.ClientCapabilities(),
                workspace_folders=[folder],
            )
        )
        started = asyncio.Event()
        gate = asyncio.Event()

        async def blocked_check(root: Path, document: Path, remembered: str | None) -> ProjectCheck:
            started.set()
            await gate.wait()
            return ProjectCheck(redact_report(Report("inspect")))

        server.runs = ProjectRuns(blocked_check, server._publish, server._report_defect, delay=0)
        server.document_opened(main.as_uri())
        await started.wait()
        server.document_closed(main.as_uri())
        server.workspace.remove_folder(project.as_uri())
        server.workspace_folders_changed(
            types.DidChangeWorkspaceFoldersParams(
                event=types.WorkspaceFoldersChangeEvent(added=[], removed=[folder])
            )
        )
        gate.set()
        await settled()
        self.assertEqual(server.sent, [])
        self.assertEqual(server.runs.active_roots(), set())

    async def test_removing_workspace_folder_during_root_resolution_retries_with_new_folders(self):
        project = self.write_project({"sections/method.tex": MARKED_SECTION})
        section = project / "sections" / "method.tex"
        folder = types.WorkspaceFolder(uri=project.as_uri(), name="project")
        server = RecordingServer([project])
        server.initialize_client(
            types.InitializeParams(
                capabilities=types.ClientCapabilities(),
                workspace_folders=[folder],
            )
        )
        entered = asyncio.Event()
        release = asyncio.Event()
        loop = asyncio.get_running_loop()
        calls: list[tuple[Path, ...]] = []

        def tracked_root(document: Path, folders: tuple[Path, ...]) -> Path | None:
            calls.append(folders)
            if len(calls) == 1:
                loop.call_soon_threadsafe(entered.set)
                asyncio.run_coroutine_threadsafe(release.wait(), loop).result(timeout=5)
                return project
            return None

        with patch("latexprep.cli.lsp_server.project_root", side_effect=tracked_root):
            server.document_changed(section.as_uri())
            await entered.wait()
            server.workspace.remove_folder(project.as_uri())
            server.workspace_folders_changed(
                types.DidChangeWorkspaceFoldersParams(
                    event=types.WorkspaceFoldersChangeEvent(added=[], removed=[folder])
                )
            )
            release.set()
            await settled()
        self.assertEqual(calls, [(project,), ()])
        self.assertEqual(server.sent, [])

    async def test_symlinked_workspace_folder_survives_close_and_clears_on_removal(self):
        project = self.write_project(
            {"main.tex": WITH_SECTION, "sections/method.tex": MARKED_SECTION}
        )
        link = self.root / "workspace-link"
        link.symlink_to(project, target_is_directory=True)
        section = project / "sections" / "method.tex"
        folder = types.WorkspaceFolder(uri=link.as_uri(), name="project")
        server = RecordingServer([link])
        server.initialize_client(
            types.InitializeParams(
                capabilities=types.ClientCapabilities(),
                workspace_folders=[folder],
            )
        )
        server.document_opened(section.as_uri())
        await settled()
        self.assertEqual([f.code for f in server.diagnostics()[section.as_uri()]], ["TEX001"])
        # Closing the file keeps diagnostics while its symlinked workspace folder stays open.
        server.document_closed(section.as_uri())
        self.assertEqual([f.code for f in server.diagnostics()[section.as_uri()]], ["TEX001"])
        # Removing the symlinked folder clears diagnostics recorded under the resolved root.
        server.workspace.remove_folder(link.as_uri())
        server.workspace_folders_changed(
            types.DidChangeWorkspaceFoldersParams(
                event=types.WorkspaceFoldersChangeEvent(added=[], removed=[folder])
            )
        )
        self.assertEqual(server.diagnostics()[section.as_uri()], [])

    async def test_closing_document_before_new_root_publishes_clears_previous_root_marks(self):
        repo = self.write_project(
            {"fledge.toml": "", "paper/main.tex": MARKED},
            name="repo",
        )
        main = repo / "paper" / "main.tex"
        inner_settings = repo / "paper" / "fledge.toml"
        server = RecordingServer([])
        server.document_opened(main.as_uri())
        await settled()
        self.assertEqual(len(server.diagnostics()[main.as_uri()]), 1)
        # Adding paper/fledge.toml moves main.tex to ``repo/paper``; close before it publishes.
        inner_settings.write_text('main = "main.tex"\n', encoding="utf-8")
        started = asyncio.Event()
        gate = asyncio.Event()

        async def blocked_check(root: Path, document: Path, remembered: str | None) -> ProjectCheck:
            started.set()
            await gate.wait()
            return ProjectCheck(redact_report(Report("inspect")))

        server.runs = ProjectRuns(blocked_check, server._publish, server._report_defect, delay=0)
        server.document_changed(main.as_uri())
        await started.wait()
        server.document_closed(main.as_uri())
        gate.set()
        await settled()
        self.assertEqual(server.diagnostics()[main.as_uri()], [])
        self.assertEqual(server._marked, {})
        self.assertEqual(server._stale_roots, {})

    async def test_anchor_rejects_a_symlinked_main_file(self):
        project = self.write_project({"fledge.toml": 'main = "main.tex"\n'})
        outside = self.write("outside.tex", ARTICLE)
        (project / "main.tex").symlink_to(outside)
        server = RecordingServer([])
        report = Report("inspect")
        report.main = "main.tex"
        check = ProjectCheck(redact_report(report))
        self.assertEqual(
            server._anchor(project, project / "fledge.toml", check), project / "fledge.toml"
        )

    async def test_narrowing_root_with_another_open_doc_reclaims_only_child_marks(self):
        repo = self.write_project(
            {
                "paper/main.tex": ARTICLE.replace("Text.", "TODO: fix.\n\\input{../other/note}"),
                "other/main.tex": ARTICLE,
                "other/note.tex": MARKED_SECTION,
            },
            name="repo",
        )
        paper_main = repo / "paper" / "main.tex"
        other_main = repo / "other" / "main.tex"
        other_note = repo / "other" / "note.tex"
        server = RecordingServer([repo])
        server.document_opened(other_main.as_uri())
        await settled()
        server.document_opened(paper_main.as_uri())
        await settled()
        shown = server.diagnostics()
        self.assertEqual(len(shown[paper_main.as_uri()]), 1)
        self.assertEqual(len(shown[other_note.as_uri()]), 1)
        # Adding paper/fledge.toml narrows paper/main.tex while other/main.tex stays on repo.
        (repo / "paper" / "fledge.toml").write_text('main = "main.tex"\n', encoding="utf-8")
        paper_main.write_text(ARTICLE, encoding="utf-8")
        await self.changed(server, paper_main)
        shown = server.diagnostics()
        self.assertEqual(shown[paper_main.as_uri()], [])
        self.assertEqual(len(shown[other_note.as_uri()]), 1)
        self.assertEqual(server._marked, {repo: {other_note.as_uri()}})
        # When repo only had marks inside paper/, reclaiming deletes the empty repo entry.
        server._marked[repo] = {paper_main.as_uri()}
        server._marked_paths[paper_main.as_uri()] = paper_main
        server._stale_roots[repo / "paper"] = {repo}
        await self.changed(server, paper_main)
        self.assertNotIn(repo, server._marked)

    async def test_resolver_defect_is_logged_and_remaining_queued_changes_still_run(self):
        project = self.write_project({"main.tex": MARKED, "other.tex": SECTION})
        server = RecordingServer([project])
        calls = 0

        def flaky_root(document: Path, folders: tuple[Path, ...]) -> Path | None:
            nonlocal calls
            calls += 1
            if calls == 1:
                raise RuntimeError("root failure")
            return project

        with patch("latexprep.cli.lsp_server.project_root", side_effect=flaky_root):
            server.document_changed((project / "other.tex").as_uri())
            server.document_changed((project / "main.tex").as_uri())
            await settled()
        self.assertEqual(len(server.logged), 1)
        self.assertIn("RuntimeError: root failure", server.logged[0].message)
        self.assertEqual(len(server.diagnostics()[(project / "main.tex").as_uri()]), 1)
