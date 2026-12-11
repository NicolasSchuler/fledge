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
from collections import deque
from collections.abc import Awaitable, Callable
from pathlib import Path, PurePosixPath

from lsprotocol import types
from pygls import uris
from pygls.lsp.server import LanguageServer

from .. import __version__
from ..core.defects import summarize_traceback
from ..core.path_safety import is_contained, is_relative_posix_path
from ..workflow import InstallationCache
from ..workspace.config_discovery import CONFIG_FILENAMES
from .lsp_diagnostics import DiagnosticSeverity, FileDiagnostic, report_diagnostics
from .lsp_project import ProjectCheck, check_project, project_root

# How long a request waits before its check starts, so that saving several files at once
# starts one check and not one per file.
DEBOUNCE_SECONDS = 0.2
# The name editors show beside a diagnostic.
DIAGNOSTIC_SOURCE = "fledge"
# Settings file names whose save should anchor project-wide findings on the selected main file.
_SETTINGS_ANCHOR_NAMES = frozenset({*CONFIG_FILENAMES, "pyproject.toml"})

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
        # The event loop keeps only weak references to tasks; ``_live_tasks`` keeps every
        # active or cancelling task alive until it finishes, while ``_tasks`` holds the
        # latest scheduled task per project.
        self._tasks: dict[Path, asyncio.Task[None]] = {}
        self._live_tasks: set[asyncio.Task[None]] = set()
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
        self._live_tasks.add(task)
        task.add_done_callback(lambda finished: self._finished(root, finished))

    def cancel(self, root: Path) -> None:
        """Cancel the latest waiting or running check for ``root``, if any."""
        task = self._tasks.pop(root, None)
        if task is not None:
            task.cancel()

    def forget(self, root: Path) -> None:
        """Cancel any pending check for ``root`` and discard its remembered main file."""
        self.cancel(root)
        self._mains.pop(root, None)

    def active_roots(self) -> set[Path]:
        """Return every project root with a pending check or remembered main file."""
        return set(self._tasks) | set(self._mains)

    def cancel_all(self) -> None:
        """Cancel every check that is waiting, running or unwinding."""
        for task in list(self._live_tasks):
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
        self._live_tasks.discard(task)
        if self._tasks.get(root) is task:
            del self._tasks[root]
        if not task.cancelled() and (error := task.exception()) is not None:
            self._report_defect(error)


def _path_within(path: Path, parent: Path) -> bool:
    """Return whether ``path`` lies inside ``parent``, resolving links on fallback."""
    if path.is_relative_to(parent):
        return True
    try:
        return path.resolve().is_relative_to(parent.resolve())
    except OSError:
        return False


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
        self._installation_cache = InstallationCache()
        # True once the client declares workspaceFolders (even empty) or sends folder changes,
        # so a removed folder is not resurrected through the legacy rootUri/rootPath field.
        self._uses_workspace_folders = False
        # The address of each document as the editor wrote it, by path.
        self._addresses: dict[Path, str] = {}
        # The addresses that hold diagnostics of each project's last check.
        self._marked: dict[Path, set[str]] = {}
        # Reverse index from published URI to its filesystem path for cross-root cleanup.
        self._marked_paths: dict[str, Path] = {}
        # Open documents tracked via didOpen/didClose, and each document's resolved root.
        self._open_documents: set[Path] = set()
        self._document_roots: dict[Path, Path] = {}
        # Previous roots whose diagnostics must be cleared when a document moves to a new root.
        self._stale_roots: dict[Path, set[Path]] = {}
        # Diagnostics computed off the event loop in ``_check``, consumed by ``_publish``.
        self._prepared: tuple[ProjectCheck, dict[Path, list[FileDiagnostic]]] | None = None
        # FIFO queue of pending document notifications whose project root is resolved off-loop.
        self._pending_changes: deque[tuple[Path, str, int]] = deque()
        self._resolver: asyncio.Task[None] | None = None
        # Monotonic notification counter and per-document close watermarks for race safety.
        self._event_seq = 0
        self._closed_at: dict[Path, int] = {}
        self._folders_version = 0

    def _next_seq(self) -> int:
        """Return the next monotonic notification sequence number."""
        self._event_seq += 1
        return self._event_seq

    def _ensure_resolver(self) -> None:
        """Start the off-loop root-resolution worker when it is not already running."""
        if self._resolver is None or self._resolver.done():
            self._resolver = asyncio.get_running_loop().create_task(self._drain_changes())
            self._resolver.add_done_callback(self._resolver_finished)

    def initialize_client(self, params: types.InitializeParams) -> None:
        """Record the editor's initialization options and workspace-folder mode."""
        self.options = params.initialization_options
        self._uses_workspace_folders = params.workspace_folders is not None

    def document_opened(self, uri: str) -> None:
        """Record an opened document and schedule a check of its project."""
        path = uris.to_fs_path(uri)
        if self.shut_down or path is None:
            return
        self._open_documents.add(Path(path))
        self.document_changed(uri)

    def document_changed(self, uri: str) -> None:
        """Ask for a check of the project of a document that was opened or saved.

        A document that is not a file, and one that belongs to no project, is ignored.
        Root discovery runs off the event loop in arrival order so notifications never
        block JSON-RPC handling or race with each other.

        Args:
            uri: The address of the document, as the editor wrote it.
        """
        path = uris.to_fs_path(uri)
        if self.shut_down or path is None:
            return
        document = Path(path)
        self._pending_changes.append((document, uri, self._next_seq()))
        self._ensure_resolver()

    def document_closed(self, uri: str) -> None:
        """Release state for a closed document and clear standalone-project diagnostics."""
        path = uris.to_fs_path(uri)
        if path is None:
            return
        document = Path(path)
        seq = self._next_seq()
        if self._resolver is not None and not self._resolver.done():
            self._closed_at[document] = seq
        if self._pending_changes:
            self._pending_changes = deque(
                item for item in self._pending_changes if item[0] != document
            )
        self._open_documents.discard(document)
        root = self._document_roots.pop(document, None)
        if (
            root is not None
            and not self._has_open_documents(root)
            and not self._in_open_folders(root)
        ):
            self._clear_root(root)
        self._prune_unmarked_address(document)

    def workspace_folders_changed(self, params: types.DidChangeWorkspaceFoldersParams) -> None:
        """Clear diagnostics and state for removed workspace folders without open documents."""
        self._uses_workspace_folders = True
        self._folders_version += 1
        removed = params.event.removed or []
        for folder in removed:
            path = uris.to_fs_path(folder.uri)
            if path is None:
                continue
            removed_root = Path(path)
            known_roots = set(self._marked) | self.runs.active_roots()
            candidates = [
                root
                for root in known_roots
                if _path_within(root, removed_root)
                and not self._has_open_documents(root)
                and not self._in_open_folders(root)
            ]
            for root in candidates:
                self._clear_root(root)

    def shutdown_requested(self) -> None:
        """Stop checking: the editor asked the server to shut down."""
        self.shut_down = True
        self._pending_changes.clear()
        self._closed_at.clear()
        if self._resolver is not None and not self._resolver.done():
            self._resolver.cancel()
        self._prepared = None
        self._installation_cache.clear()
        self.runs.cancel_all()

    async def _resolve_document_root(self, document: Path, seq: int) -> Path | None:
        """Resolve ``document``'s project root off-loop, retrying if workspace folders change."""
        while not self.shut_down:
            folders_version = self._folders_version
            folders = tuple(self._open_folders())
            root = await asyncio.to_thread(project_root, document, folders)
            if self.shut_down or self._closed_at.get(document, 0) > seq:
                return None
            if self._folders_version == folders_version:
                return root
        return None

    def _apply_resolved_change(self, document: Path, uri: str, root: Path | None) -> None:
        """Update document-root state and schedule or clear checks after root resolution."""
        if root is None:
            previous_root = self._document_roots.pop(document, None)
            if (
                previous_root is not None
                and not self._has_open_documents(previous_root)
                and not self._in_open_folders(previous_root)
            ):
                self._clear_root(previous_root)
            self._prune_unmarked_address(document)
            return
        self._addresses[document] = uri
        previous_root = self._document_roots.get(document)
        self._document_roots[document] = root
        if previous_root is not None and previous_root != root:
            self._stale_roots.setdefault(root, set()).add(previous_root)
            if not self._has_open_documents(previous_root) or _path_within(previous_root, root):
                self.runs.cancel(previous_root)
        self.runs.request(root, document)

    async def _drain_changes(self) -> None:
        """Resolve project roots for queued notifications off the event loop in FIFO order."""
        try:
            while self._pending_changes and not self.shut_down:
                document, uri, seq = self._pending_changes.popleft()
                if self._closed_at.get(document, 0) > seq:
                    continue
                root = await self._resolve_document_root(document, seq)
                if self.shut_down or self._closed_at.get(document, 0) > seq:
                    continue
                self._apply_resolved_change(document, uri, root)
        finally:
            if not self._pending_changes or self.shut_down:
                self._closed_at.clear()

    def _resolver_finished(self, task: asyncio.Task[None]) -> None:
        """Report an unexpected defect in root resolution and restart if more items arrived."""
        if not task.cancelled() and (error := task.exception()) is not None:
            self._report_defect(error)
        if self._pending_changes and not self.shut_down:
            self._ensure_resolver()

    def _open_folders(self) -> list[Path]:
        """Return the folders currently open in the editor."""
        folders = [
            Path(path)
            for folder in self.workspace.folders.values()
            if (path := uris.to_fs_path(folder.uri))
        ]
        if folders or self._uses_workspace_folders:
            return folders
        if self.workspace.root_path:
            return [Path(self.workspace.root_path)]
        return []

    def _has_open_documents(self, root: Path) -> bool:
        """Return whether any currently open document resolves to ``root``."""
        return any(self._document_roots.get(doc) == root for doc in self._open_documents)

    def _in_open_folders(self, root: Path) -> bool:
        """Return whether ``root`` lies inside any currently open workspace folder."""
        return any(_path_within(root, folder) for folder in self._open_folders())

    def _still_marked_addresses(self, *, exclude: Path | None = None) -> set[str]:
        """Return every URI currently holding diagnostics, optionally excluding one root."""
        groups = [uris for root, uris in self._marked.items() if root != exclude]
        return set().union(*groups) if groups else set()

    def _clear_root(self, root: Path) -> None:
        """Clear all diagnostics recorded for ``root`` and drop its per-project state."""
        self.runs.forget(root)
        pending_stale = self._stale_roots.pop(root, set())
        stale = self._marked.pop(root, set())
        if stale and not self.shut_down:
            still_marked = self._still_marked_addresses()
            for address in stale - still_marked:
                self.text_document_publish_diagnostics(
                    types.PublishDiagnosticsParams(uri=address, diagnostics=[])
                )
                path = self._marked_paths.pop(address, None)
                if path is not None:
                    self._prune_unmarked_address(path)
        for old_root in pending_stale:
            if (
                old_root != root
                and not self._has_open_documents(old_root)
                and not self._in_open_folders(old_root)
            ):
                self._clear_root(old_root)

    def _prune_unmarked_address(self, path: Path) -> None:
        """Drop ``path`` from ``_addresses`` when it is neither open nor holding diagnostics."""
        if path in self._open_documents:
            return
        address = self._addresses.get(path)
        if address is not None and address not in self._marked_paths:
            self._addresses.pop(path, None)

    def _anchor(self, root: Path, document: Path, check: ProjectCheck) -> Path:
        """Choose the anchor file for project-wide findings without a file of their own.

        When a valid settings file triggered the check and a main source file was
        selected, project-wide findings stay on the main source file instead of jumping
        onto the settings file; an invalid settings file has no selected main file and
        receives its own error directly.
        """
        if document.name in _SETTINGS_ANCHOR_NAMES and check.report.main:
            main = check.report.main
            if is_relative_posix_path(main):
                candidate = root.joinpath(*PurePosixPath(main).parts)
                try:
                    if is_contained(root, candidate, regular_file=True):
                        return candidate
                except OSError:
                    pass
        return document

    async def _check(self, root: Path, document: Path, remembered: str | None) -> ProjectCheck:
        """Check a project with the editor's options and compute its diagnostics off-loop."""
        self._prepared = None
        check = await check_project(
            root,
            document,
            self.options,
            remembered,
            installation_cache=self._installation_cache,
        )
        anchor = await asyncio.to_thread(self._anchor, root, document, check)
        marks = await asyncio.to_thread(
            report_diagnostics,
            check.report,
            root=root,
            anchor=anchor,
            documents=check.documents,
            count_units=self.workspace.position_codec.client_num_units,
        )
        self._prepared = (check, marks)
        return check

    def _address(self, path: Path) -> str | None:
        """Return the address of a file: the editor's own spelling when it opened the file."""
        return self._addresses.get(path) or uris.from_fs_path(str(path))

    def _reclaim_inside(self, other_root: Path, root: Path) -> set[str]:
        """Remove and return marked URIs of ``other_root`` whose paths now lie inside ``root``."""
        reclaimed = {
            address
            for address in self._marked[other_root]
            if (marked_path := self._marked_paths.get(address)) is not None
            and _path_within(marked_path, root)
        }
        if reclaimed:
            self._marked[other_root] -= reclaimed
            if not self._marked[other_root]:
                del self._marked[other_root]
        return reclaimed

    def _collect_stale_addresses(self, root: Path, document: Path) -> set[str]:
        """Collect previously marked URIs for ``root`` and any superseded parent/child roots."""
        stale = set(self._marked.get(root, set()))
        for old_root in self._stale_roots.pop(root, set()):
            if old_root == root or old_root not in self._marked:
                continue
            if not self._has_open_documents(old_root):
                stale.update(self._marked.pop(old_root, set()))
                self.runs.forget(old_root)
            else:
                stale.update(self._reclaim_inside(old_root, root))
        for other_root in list(self._marked):
            if other_root == root:
                continue
            if _path_within(root, other_root):
                stale.update(self._reclaim_inside(other_root, root))
            elif _path_within(other_root, root) and _path_within(document, other_root):
                stale.update(self._marked.pop(other_root, set()))
                self.runs.forget(other_root)
        return stale

    def _record_marked(
        self,
        root: Path,
        current: dict[str, list[types.Diagnostic]],
        paths_by_address: dict[str, Path],
        stale: set[str],
    ) -> None:
        """Update the marked-URI index for ``root`` and prune addresses that are now clear."""
        active = {address for address, found in current.items() if found}
        if active:
            self._marked[root] = active
        else:
            self._marked.pop(root, None)
        for address in active:
            if address in paths_by_address:
                self._marked_paths[address] = paths_by_address[address]
        still_marked = self._still_marked_addresses()
        for address in (stale | set(current)) - still_marked:
            old_path = self._marked_paths.pop(address, None)
            if old_path is not None:
                self._prune_unmarked_address(old_path)

    def _publish(self, root: Path, document: Path, check: ProjectCheck) -> None:
        """Publish the diagnostics of a check, and clear those of the check before it.

        The document that started the check always receives its diagnostics, even when it
        has none, so the editor learns that the check finished.
        """
        prepared, self._prepared = self._prepared, None
        if self.shut_down:
            return
        marks = prepared[1] if prepared is not None and prepared[0] is check else None
        if marks is None:
            anchor = self._anchor(root, document, check)
            marks = report_diagnostics(
                check.report,
                root=root,
                anchor=anchor,
                documents=check.documents,
                count_units=self.workspace.position_codec.client_num_units,
            )
        current: dict[str, list[types.Diagnostic]] = {}
        paths_by_address: dict[str, Path] = {}
        for path in (document, *marks):
            address = self._address(path)
            if address is not None:
                current[address] = [_protocol_diagnostic(mark) for mark in marks.get(path, ())]
                paths_by_address[address] = path
        stale = self._collect_stale_addresses(root, document)
        other_marked = self._still_marked_addresses(exclude=root)
        for address in stale - set(current) - other_marked:
            current[address] = []
        for address, diagnostics in current.items():
            self.text_document_publish_diagnostics(
                types.PublishDiagnosticsParams(uri=address, diagnostics=diagnostics)
            )
        self._record_marked(root, current, paths_by_address, stale)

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
    """Keep the options the editor sent and record whether it manages workspace folders."""
    ls.initialize_client(params)


def _did_open(ls: FledgeLanguageServer, params: types.DidOpenTextDocumentParams) -> None:
    """Check the project of a document that was opened."""
    ls.document_opened(params.text_document.uri)


def _did_save(ls: FledgeLanguageServer, params: types.DidSaveTextDocumentParams) -> None:
    """Check the project of a document that was saved."""
    ls.document_changed(params.text_document.uri)


def _did_close(ls: FledgeLanguageServer, params: types.DidCloseTextDocumentParams) -> None:
    """Release state when a document is closed."""
    ls.document_closed(params.text_document.uri)


def _workspace_folders_changed(
    ls: FledgeLanguageServer, params: types.DidChangeWorkspaceFoldersParams
) -> None:
    """Clear state for workspace folders removed by the editor."""
    ls.workspace_folders_changed(params)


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
    server.feature(types.TEXT_DOCUMENT_DID_CLOSE)(_did_close)
    server.feature(types.WORKSPACE_DID_CHANGE_WORKSPACE_FOLDERS)(_workspace_folders_changed)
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
