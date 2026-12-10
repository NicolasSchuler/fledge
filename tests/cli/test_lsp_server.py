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


class RecordingServer(FledgeLanguageServer):
    """A server without an editor: it records what it would send.

    Args:
        folders: The folders open in the editor.

    Attributes:
        sent: The diagnostics published, in order.
        logged: The messages written to the editor's log.
    """

    def __init__(self, folders: list[Path]) -> None:
        super().__init__()
        self.sent: list[types.PublishDiagnosticsParams] = []
        self.logged: list[types.LogMessageParams] = []
        self._folders = Workspace(
            None,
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
