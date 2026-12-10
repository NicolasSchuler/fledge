"""The Fledge language server: source findings as editor diagnostics, over stdio.

Owns the protocol side of ``fledge lsp``: the pygls server, the notifications that start
a check (a document was opened or saved), the scheduling of checks (``ProjectRuns``: one
at a time, the newest request for a project replacing the one before it) and publishing
their findings as diagnostics. Which project a document belongs to and how it is checked
are in ``lsp_project``; which findings become marks, and where, in ``lsp_diagnostics``.

This is the only module that imports ``pygls``, which is installed with the optional
``lsp`` extra. Only ``lsp_command`` imports it, inside the command, so every other
command runs without pygls.
"""

from __future__ import annotations

import asyncio
import sys
from collections.abc import Awaitable, Callable
from pathlib import Path

from lsprotocol import types
from pygls import uris
from pygls.lsp.server import LanguageServer

from .. import __version__
from ..core.defects import summarize_traceback
from .lsp_diagnostics import DiagnosticSeverity, FileDiagnostic, report_diagnostics
from .lsp_project import ProjectCheck, check_project, project_root

# How long a request waits before its check starts, so that saving several files at once
# starts one check and not one per file.
DEBOUNCE_SECONDS = 0.2
# The name editors show beside a diagnostic.
DIAGNOSTIC_SOURCE = "fledge"

Check = Callable[[Path, Path, str | None], Awaitable[ProjectCheck]]
Publish = Callable[[Path, Path, ProjectCheck], None]

_SEVERITIES: dict[DiagnosticSeverity, types.DiagnosticSeverity] = {
    "error": types.DiagnosticSeverity.Error,
    "warning": types.DiagnosticSeverity.Warning,
    "information": types.DiagnosticSeverity.Information,
    "hint": types.DiagnosticSeverity.Hint,
}


class ProjectRuns:
    """The checks of the projects open in one editor: one at a time, the newest wins.

    A request for a project cancels the check of that project that is waiting or
    running, waits a moment for further requests, and then checks the project once no
    other check is running. Checks never overlap, because each takes the processors and
    the memory limit of a whole job. A check that was cancelled publishes nothing.

    Args:
        check: Checks a project for a document, given the main file remembered for the
            project.
        publish: Publishes the result of a check that finished.
        report_defect: Receives an unexpected error of a check or of publishing.
        delay: How long a request waits for further requests, in seconds.
    """

    def __init__(
        self,
        check: Check,
        publish: Publish,
        report_defect: Callable[[BaseException], None],
        *,
        delay: float = DEBOUNCE_SECONDS,
    ) -> None:
        self._check = check
        self._publish = publish
        self._report_defect = report_defect
        self._delay = delay
        self._lock = asyncio.Lock()
        # The event loop keeps only weak references to tasks; these keep each one alive.
        self._tasks: dict[Path, asyncio.Task[None]] = {}
        self._mains: dict[Path, str] = {}

    def request(self, root: Path, document: Path) -> None:
        """Ask for a check of a project because one of its documents was opened or saved.

        Must be called from the running event loop.

        Args:
            root: The project folder.
            document: The document that was opened or saved.
        """
        previous = self._tasks.get(root)
        if previous is not None:
            previous.cancel()
        # A fresh task per check: a job refuses to run in a task that was once cancelled.
        task = asyncio.get_running_loop().create_task(self._run(root, document))
        self._tasks[root] = task
        task.add_done_callback(lambda finished: self._finished(root, finished))

    def cancel_all(self) -> None:
        """Cancel every check that is waiting or running."""
        for task in self._tasks.values():
            task.cancel()

    async def _run(self, root: Path, document: Path) -> None:
        """Wait for further requests, then check the project and publish the result."""
        await asyncio.sleep(self._delay)
        async with self._lock:
            result = await self._check(root, document, self._mains.get(root))
            if result.main is not None:
                self._mains[root] = result.main
            self._publish(root, document, result)

    def _finished(self, root: Path, task: asyncio.Task[None]) -> None:
        """Forget a finished check and report the error of one that failed."""
        if self._tasks.get(root) is task:
            del self._tasks[root]
        if not task.cancelled() and (error := task.exception()) is not None:
            self._report_defect(error)


def _protocol_diagnostic(mark: FileDiagnostic) -> types.Diagnostic:
    """Convert a mark to the diagnostic the protocol carries."""
    return types.Diagnostic(
        range=types.Range(
            start=types.Position(line=mark.line, character=mark.start),
            end=types.Position(line=mark.line, character=mark.end),
        ),
        message=mark.message,
        severity=_SEVERITIES[mark.severity],
        code=mark.code,
        code_description=types.CodeDescription(href=mark.href) if mark.href else None,
        source=DIAGNOSTIC_SOURCE,
    )


class FledgeLanguageServer(LanguageServer):
    """A language server that checks the project of each document opened or saved.

    The editor sends no document text: a check reads the saved files, so a document is
    checked when it is opened and whenever it is saved.

    Attributes:
        options: The options the editor sent when it started the server, unparsed; a
            check reports options it cannot use.
        shut_down: Whether the editor asked the server to shut down.
        runs: The checks of the open projects.
    """

    def __init__(self) -> None:
        super().__init__(
            "fledge", __version__, text_document_sync_kind=types.TextDocumentSyncKind.None_
        )
        self.options: object = None
        self.shut_down = False
        self.runs = ProjectRuns(self._check, self._publish, self._report_defect)
        # The address of each document as the editor wrote it, by path.
        self._addresses: dict[Path, str] = {}
        # The addresses that hold diagnostics of each project's last check.
        self._marked: dict[Path, set[str]] = {}

    def document_changed(self, uri: str) -> None:
        """Ask for a check of the project of a document that was opened or saved.

        A document that is not a file, and one that belongs to no project, is ignored.

        Args:
            uri: The address of the document, as the editor wrote it.
        """
        path = uris.to_fs_path(uri)
        if self.shut_down or path is None:
            return
        document = Path(path)
        root = project_root(document, self._open_folders())
        if root is not None:
            self._addresses[document] = uri
            self.runs.request(root, document)

    def shutdown_requested(self) -> None:
        """Stop checking: the editor asked the server to shut down."""
        self.shut_down = True
        self.runs.cancel_all()

    def _open_folders(self) -> list[Path]:
        """Return the folders open in the editor."""
        folders = [uris.to_fs_path(folder.uri) for folder in self.workspace.folders.values()]
        return [Path(folder) for folder in (*folders, self.workspace.root_path) if folder]

    async def _check(self, root: Path, document: Path, remembered: str | None) -> ProjectCheck:
        """Check a project with the options the editor sent."""
        return await check_project(root, document, self.options, remembered)

    def _address(self, path: Path) -> str | None:
        """Return the address of a file: the editor's own spelling when it opened the file."""
        return self._addresses.get(path) or uris.from_fs_path(str(path))

    def _publish(self, root: Path, document: Path, check: ProjectCheck) -> None:
        """Publish the diagnostics of a check, and clear those of the check before it.

        The document that started the check always receives its diagnostics, even when it
        has none, so the editor learns that the check finished.
        """
        marks = report_diagnostics(
            check.report,
            root=root,
            anchor=document,
            documents=check.documents,
            count_units=self.workspace.position_codec.client_num_units,
        )
        current: dict[str, list[types.Diagnostic]] = {}
        for path in (document, *marks):
            address = self._address(path)
            if address is not None:
                current[address] = [_protocol_diagnostic(mark) for mark in marks.get(path, ())]
        for address in self._marked.get(root, set()) - set(current):
            current[address] = []
        for address, diagnostics in current.items():
            self.text_document_publish_diagnostics(
                types.PublishDiagnosticsParams(uri=address, diagnostics=diagnostics)
            )
        self._marked[root] = {address for address, found in current.items() if found}

    def _report_defect(self, error: BaseException) -> None:
        """Tell the editor's log that a check failed unexpectedly; the server keeps running."""
        frames = "; ".join(summarize_traceback(error))
        self.window_log_message(
            types.LogMessageParams(
                type=types.MessageType.Error,
                message=f"Fledge could not check the project ({type(error).__name__}: {error})"
                f" [{frames}]",
            )
        )


def _initialize(ls: FledgeLanguageServer, params: types.InitializeParams) -> None:
    """Keep the options the editor sent."""
    ls.options = params.initialization_options


def _did_open(ls: FledgeLanguageServer, params: types.DidOpenTextDocumentParams) -> None:
    """Check the project of a document that was opened."""
    ls.document_changed(params.text_document.uri)


def _did_save(ls: FledgeLanguageServer, params: types.DidSaveTextDocumentParams) -> None:
    """Check the project of a document that was saved."""
    ls.document_changed(params.text_document.uri)


def _configuration_changed(
    ls: FledgeLanguageServer, params: types.DidChangeConfigurationParams
) -> None:
    """Take note of nothing: the options of the server are those it started with.

    Some editors, Helix among them, send their configuration again after the start.
    Without a handler every such notification would be a warning on standard error.
    """
    del ls, params


def _shutdown(ls: FledgeLanguageServer, *_arguments: object) -> None:
    """Stop checking when the editor asks the server to shut down."""
    ls.shutdown_requested()


def create_server() -> FledgeLanguageServer:
    """Create the server with its handlers registered.

    The handlers only take note of a notification and return, so the server stays
    responsive while a check runs. Registering the handler of saved documents is what
    makes the server ask the editor for save notifications.

    Returns:
        The server, not yet started.
    """
    server = FledgeLanguageServer()
    server.feature(types.INITIALIZE)(_initialize)
    server.feature(types.TEXT_DOCUMENT_DID_OPEN)(_did_open)
    server.feature(types.TEXT_DOCUMENT_DID_SAVE)(_did_save)
    server.feature(types.WORKSPACE_DID_CHANGE_CONFIGURATION)(_configuration_changed)
    server.feature(types.SHUTDOWN)(_shutdown)
    return server


def serve() -> int:
    """Serve one editor over standard input and output until it disconnects.

    Returns:
        0 when the editor asked for the shutdown before it disconnected, as the protocol
        requires, and 1 otherwise.
    """
    server = create_server()
    protocol_output = sys.stdout.buffer
    printed_output = sys.stdout
    # Only protocol messages may reach the editor's pipe: anything printed goes to stderr.
    sys.stdout = sys.stderr
    try:
        server.start_io(stdout=protocol_output)
    finally:
        # The server closes the pipe when the editor tells it to exit; what is printed
        # after that still goes to stderr, never to a closed file.
        if not protocol_output.closed:
            sys.stdout = printed_output
    return 0 if server.shut_down else 1
