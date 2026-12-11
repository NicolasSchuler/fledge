"""The command line as a separate process: exit codes, output streams and the example page.

Most command-line tests call ``latexprep.cli.app.main`` inside the test process. These start
``python -m latexprep`` as a child process, as a shell, a script or a CI job does, and
observe only what such a caller observes: the exit status, standard output and standard
error. No test here needs a network: every report run is offline. Only the live run of the
example page needs TeX and Poppler; the other report runs pass ``--isolated`` or ``--config``,
or run in a temporary folder without settings, which decide the settings that apply.
"""

from __future__ import annotations

import asyncio
import importlib.util
import io
import json
import os
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from collections.abc import Mapping, Sequence
from contextlib import redirect_stdout
from pathlib import Path
from typing import Any, NamedTuple
from unittest.mock import patch

from tests import SOURCE_ROOT
from tests.support import (
    AsyncProjectTestCase,
    ProjectTestCase,
    directory_contents,
    live_test,
)

REPOSITORY = SOURCE_ROOT.parent
EXAMPLE_PAGE = REPOSITORY / "docs" / "examples.md"
RELEASE_CHECKS = REPOSITORY / "scripts" / "release_checks.py"
FLEDGE = (sys.executable, "-m", "latexprep")
# Generous for a slow runner that starts Python; a command that hangs fails instead of waiting.
TIMEOUT_SECONDS = 120
# The report as JSON on stdout, no progress on stderr and no network access.
JSON_REPORT = ("--json", "--quiet", "--offline")
# Variables that change what the child writes to its streams: forced colour or terminal
# behaviour, NO_COLOR (which a test sets itself) and the diagnostic log on stderr.
STREAM_VARIABLES = frozenset(
    {"FORCE_COLOR", "TTY_COMPATIBLE", "TTY_INTERACTIVE", "NO_COLOR", "FLEDGE_DEBUG"}
)
CLEAN_ARTICLE = "\\documentclass{article}\n\\begin{document}\nHello.\n\\end{document}\n"
UNFINISHED_ARTICLE = (
    "\\documentclass{article}\n\\begin{document}\nTODO finish this.\n\\end{document}\n"
)
# An abstract that cites, which MAN003 forbids when ``forbid_abstract_citations`` is set.
CITING_ABSTRACT = (
    "\\documentclass{article}\n\\begin{document}\n\\begin{abstract}\nAs \\cite{knuth} "
    "shows.\n\\end{abstract}\nText.\n\\bibliographystyle{plain}\n\\bibliography{refs}\n"
    "\\end{document}\n"
)
REFERENCES = "@book{knuth, author={D. Knuth}, title={T}, year={1984}, publisher={AW}}\n"
ACCEPTED_ABSTRACT_CITATION = (
    "[manuscript_checks]\nforbid_abstract_citations = true\n\n"
    '[[reporting.accepted_exceptions]]\ncode = "MAN003"\n'
    'reason = "The venue allows a citation in the abstract."\n'
)
# Runs the command line with a defect injected into the job, as a child process does.
DEFECT_SCRIPT = (
    "import sys\nfrom unittest import mock\nfrom latexprep import cli\n"
    "with mock.patch('latexprep.cli.app.run_job', side_effect=RuntimeError('injected defect')):\n"
    "    sys.exit(cli.main(sys.argv[1:]))\n"
)
# A fenced ``sh`` or ``text`` block of a Markdown page, with the MyST comment line above it.
PAGE_BLOCK = re.compile(
    r"^(?:% (?P<comment>[^\n]*)\n)?```(?P<language>sh|text)\n(?P<body>.*?)^```$",
    re.DOTALL | re.MULTILINE,
)
# The MyST comment above a shell block of the example page that edits files: the test runs
# it with ``sh -e``. The comment ``% expect exit N`` gives the exit code of the fledge
# commands in the block below it, which is 0 without one.
RUN_COMMENT = "run"
EXPECTED_EXIT_COMMENT = re.compile(r"expect exit ([0-9]+)")
# The first line of the example page, which opens a new temporary folder; the test runs the
# page in a temporary folder of its own instead.
NEW_FOLDER_LINE = 'cd "$(mktemp -d)"\n'
# The commands that build the paper and so need TeX; only the live run of the page runs them.
TEX_COMMANDS = frozenset({"check", "prepare"})
# The commands of the example page that end with a report.
REPORT_COMMANDS = frozenset({"inspect", "check", "prepare"})
# The outcome of a report command that exits with each code (docs/reports.md, "Exit codes").
OUTCOME_OF_EXIT = {0: "passed", 1: "passed_with_advisories", 2: "accepted_exceptions", 3: "blocked"}
# The terminal width of the output that the example page quotes, that of the README image.
QUOTED_OUTPUT_COLUMNS = "88"
# A quoted line made of this alone stands for lines left out; inside a line, it stands for
# the folder the page runs in, which differs from run to run.
OMISSION = "…"
# The heading of a finding in the terminal report, such as "BIB101  Source citation coverage".
FINDING_HEADING = re.compile(r"^([A-Z]{3}[0-9]{3})  ", re.MULTILINE)
# A Select Graphic Rendition sequence, which sets colours and text attributes.
GRAPHIC_RENDITION = re.compile(rb"\x1b\[([0-9;]*)m")


def child_environment(**overrides: str) -> dict[str, str]:
    """Return the environment of a child that runs this checkout's ``latexprep``.

    The inherited environment loses the ``STREAM_VARIABLES`` and gains a ``PYTHONPATH`` that
    points at the source root.

    Args:
        **overrides: Variables that are added last and so replace any inherited value.

    Returns:
        The environment variables of the child.
    """
    inherited = {name: value for name, value in os.environ.items() if name not in STREAM_VARIABLES}
    return {**inherited, "PYTHONPATH": str(SOURCE_ROOT), **overrides}


def run_fledge(
    arguments: Sequence[str | Path],
    *,
    cwd: Path,
    environment: Mapping[str, str] | None = None,
) -> subprocess.CompletedProcess[bytes]:
    """Run ``python -m latexprep`` with ``arguments``: no input, both outputs kept as bytes.

    Args:
        arguments: The command-line arguments after ``python -m latexprep``.
        cwd: The working directory of the child.
        environment: The environment of the child, or ``None`` for :func:`child_environment`
            without overrides.

    Returns:
        The finished child process; a non-zero exit status does not raise.

    Raises:
        subprocess.TimeoutExpired: The child ran longer than ``TIMEOUT_SECONDS``.
    """
    return subprocess.run(
        [*FLEDGE, *map(str, arguments)],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        cwd=cwd,
        env=dict(child_environment() if environment is None else environment),
        timeout=TIMEOUT_SECONDS,
        check=False,
    )


def here_document(page: str, delimiter: str) -> str:
    """Return the body of the first quoted here-document ``<<'DELIMITER'`` in ``page``.

    The body is returned as ``cat`` writes it.

    Args:
        page: The Markdown text of a documentation page.
        delimiter: The word that opens and closes the here-document.

    Returns:
        The lines between the opening line and the closing delimiter.

    Raises:
        AssertionError: The page has no such here-document.
    """
    match = re.search(rf"<<'{delimiter}'\n(.*?)^{delimiter}$", page, flags=re.DOTALL | re.MULTILINE)
    if match is None:
        raise AssertionError(f"{EXAMPLE_PAGE.name} has no here-document <<'{delimiter}'")
    return match.group(1)


def command_lines(script: str) -> list[str]:
    """Return the lines of the shell script ``script``, each continuation joined to its line."""
    return script.replace("\\\n", "").splitlines()


def shown_output(stdout: bytes, folder: Path) -> str:
    """Return ``stdout`` as a page quotes it, to compare with :func:`quoted_output`.

    Lines lose their trailing blanks, the output loses its leading and trailing blank lines,
    and ``folder`` is written as ``OMISSION``.
    """
    text = stdout.decode("utf-8").replace(str(folder), OMISSION).strip("\n")
    return "".join(f"{line.rstrip()}\n" for line in text.splitlines())


def quoted_output(quoted: str) -> re.Pattern[str]:
    """Return the pattern of every output that the quoted output ``quoted`` may stand for.

    Each quoted line matches itself, and a line that is only ``OMISSION`` matches any number
    of lines. Match the whole output, so a quote that does not start or end with an omission
    shows the first or the last line.
    """
    return re.compile(
        "".join(
            r"(?:[^\n]*\n)*?" if line == OMISSION else f"{re.escape(line)}\n"
            for line in quoted.splitlines()
        )
    )


class CommandOutput(NamedTuple):
    """What one ``fledge`` command of a page printed, for the text block below it to quote."""

    line: str
    text: str
    """The terminal output as :func:`shown_output` returns it."""
    report: dict[str, Any] | None
    """The JSON report of a report command, otherwise ``None``."""


def colour_parameters(output: bytes) -> set[int]:
    """Return the graphic-rendition parameters in ``output`` that set a colour.

    A colour parameter sets a foreground or background colour. Bold (1) and dim (2) are
    attributes, not colours; 30-49 and 90-107 are colours, including 38 and 48, which
    introduce 256-colour and true-colour values.
    """
    values = {
        int(value)
        for match in GRAPHIC_RENDITION.finditer(output)
        for value in match.group(1).split(b";")
        if value
    }
    return {value for value in values if 30 <= value <= 49 or 90 <= value <= 107}


def release_checks() -> Any:
    """Load ``scripts/release_checks.py`` as a module; the script is not part of the package.

    Returns:
        The executed module.
    """
    spec = importlib.util.spec_from_file_location("release_checks", RELEASE_CHECKS)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class ExitCodeAndStreamTests(ProjectTestCase):
    """What a calling shell sees: the exit status, the report on stdout, progress on stderr."""

    def setUp(self) -> None:
        """Write the projects and settings files whose runs end in each documented outcome.

        A clean, an unfinished and a two-document project; one whose abstract cites, with a
        settings file that forbids that and accepts the exception; and a settings file that
        expects the ``report`` class.
        """
        super().setUp()
        self.clean = self.write_project({"main.tex": CLEAN_ARTICLE}, "clean")
        self.unfinished = self.write_project({"main.tex": UNFINISHED_ARTICLE}, "unfinished")
        self.two_documents = self.write_project(
            {"a.tex": CLEAN_ARTICLE, "b.tex": CLEAN_ARTICLE}, "two-documents"
        )
        self.citing = self.write_project(
            {"main.tex": CITING_ABSTRACT, "refs.bib": REFERENCES}, "citing"
        )
        self.accepted = self.write("accepted.toml", ACCEPTED_ABSTRACT_CITATION)
        self.settings = self.write("settings.toml", 'expected_document_class = "report"\n')

    def test_each_outcome_reaches_the_shell_as_its_documented_exit_code(self) -> None:
        """Check that each outcome reaches the shell as its documented exit code.

        docs/reports.md, "Exit codes": 0 passed, 1 passed with warnings, 2 passed because of
        accepted exceptions, 3 blocked (the paper needs a fix) and 4 error (Fledge could not
        check), with the JSON report still printed, and 64 for invalid syntax, with no report;
        ``rules --json`` and ``rule CODE --json`` print JSON and exit with 0.
        """
        cases: tuple[tuple[str, list[str | Path], int, dict[str, object] | None], ...] = (
            (
                "a clean article passes",
                ["inspect", self.clean, "--isolated", *JSON_REPORT],
                0,
                {"command": "inspect", "outcome": "passed"},
            ),
            (
                "an unfinished-text marker is an advisory",
                ["inspect", self.unfinished, "--isolated", *JSON_REPORT],
                1,
                {"outcome": "passed_with_advisories"},
            ),
            (
                "an accepted exception passes with its own code",
                ["inspect", self.citing, "--config", self.accepted, *JSON_REPORT],
                2,
                {"outcome": "accepted_exceptions"},
            ),
            (
                "a violated setting from --config blocks",
                ["inspect", self.clean, "--config", self.settings, *JSON_REPORT],
                3,
                {"outcome": "blocked"},
            ),
            (
                "a missing input is an error with a report",
                ["inspect", self.root / "absent", "--isolated", *JSON_REPORT],
                4,
                {"command": "inspect", "outcome": "error"},
            ),
            (
                "an input with two documents and no main file could not be checked",
                ["inspect", self.two_documents, "--isolated", *JSON_REPORT],
                4,
                {
                    "outcome": "error",
                    "scope": "source and bibliography checks; compilation and PDF checks not run",
                },
            ),
            ("an unknown option", ["inspect", self.clean, "--no-such-flag"], 64, None),
            ("inspect without its input", ["inspect"], 64, None),
            ("the catalogue as JSON", ["rules", "--json"], 0, {"schema_version": 1}),
            ("one check as JSON", ["rule", "TEX001", "--json"], 0, {"code": "TEX001"}),
        )
        for name, arguments, exit_code, expected in cases:
            with self.subTest(name):
                completed = run_fledge(arguments, cwd=self.root)
                self.assertEqual(completed.returncode, exit_code, completed.stderr)
                if expected is None:
                    self.assert_usage_error(completed)
                else:
                    self.assert_json_on_stdout_alone(completed, expected)

    def test_a_defect_in_fledge_reaches_the_shell_as_exit_code_70(self) -> None:
        """Check that a defect in Fledge ends with exit code 70 and a JSON report.

        docs/reports.md, "Exit codes": an internal error exits with 70, never with a code
        that a problem with the input or the paper uses, and the JSON report records it as
        ``internal_error`` with an ``execution.internal`` finding.
        """
        completed = subprocess.run(
            [
                sys.executable,
                "-c",
                DEFECT_SCRIPT,
                "inspect",
                str(self.clean),
                "--isolated",
                *JSON_REPORT,
            ],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            cwd=self.root,
            env=child_environment(),
            timeout=TIMEOUT_SECONDS,
            check=False,
        )
        self.assertEqual(completed.returncode, 70, completed.stderr)
        self.assert_json_on_stdout_alone(completed, {"outcome": "internal_error"})
        rules = {item["rule"] for item in json.loads(completed.stdout)["findings"]}
        self.assertIn("execution.internal", rules)

    def test_a_terminal_request_error_is_one_error_and_hint_on_stderr(self) -> None:
        """Check that a rejected request prints a short error on stderr and nothing on stdout.

        docs/reports.md, "Exit codes": a request that cannot run exits with 4; the terminal
        format names the problem and the next step on stderr instead of printing a report.
        """
        completed = run_fledge(
            ["inspect", self.root / "absent", "--isolated", "--offline"], cwd=self.root
        )
        self.assertEqual(completed.returncode, 4, completed.stderr)
        self.assertEqual(completed.stdout, b"")
        lines = completed.stderr.decode().splitlines()
        self.assertEqual(len(lines), 2, lines)
        self.assertTrue(lines[0].startswith("Error: Input does not exist: "), lines)
        self.assertTrue(lines[1].startswith("Hint: "), lines)

    def assert_usage_error(self, completed: subprocess.CompletedProcess[bytes]) -> None:
        """Assert that ``completed`` ended as invalid syntax does.

        Invalid syntax prints no report, only an explanation on stderr.
        """
        self.assertEqual(completed.stdout, b"")
        self.assertNotEqual(completed.stderr.strip(), b"")

    def assert_json_on_stdout_alone(
        self, completed: subprocess.CompletedProcess[bytes], expected: Mapping[str, object]
    ) -> None:
        """Assert that stdout is one JSON document holding the ``expected`` values.

        Stderr must stay empty.

        Args:
            completed: The finished child process.
            expected: The values the document must hold, by key.
        """
        self.assertEqual(completed.stderr, b"")
        document = json.loads(completed.stdout)
        self.assertEqual({key: document.get(key) for key in expected}, dict(expected))

    def test_progress_goes_to_stderr_and_a_piped_report_has_no_escape_sequences(self) -> None:
        """Check that progress goes to stderr and a piped report has no escape sequences.

        docs/workflow.md, "Progress": progress goes to stderr, as plain stage
        lines when redirected, and ``--quiet`` suppresses it. With stdout piped, the terminal
        report holds no escape byte, with or without ``NO_COLOR``, and it is the report that
        ``--quiet`` prints, so no progress line reaches stdout.
        """
        arguments = ["inspect", self.unfinished, "--isolated", "--offline"]
        quiet = run_fledge([*arguments, "--quiet"], cwd=self.root)
        self.assertEqual((quiet.returncode, quiet.stderr), (1, b""))
        self.assertNotEqual(quiet.stdout.strip(), b"")
        for name, environment in (
            ("NO_COLOR unset", child_environment()),
            ("NO_COLOR=1", child_environment(NO_COLOR="1")),
        ):
            with self.subTest(name):
                completed = run_fledge(arguments, cwd=self.root, environment=environment)
                self.assertEqual(completed.returncode, 1, completed.stderr)
                self.assertNotEqual(completed.stderr.strip(), b"", "no progress lines on stderr")
                self.assertNotIn(b"\x1b", completed.stderr)
                self.assertNotIn(b"\x1b", completed.stdout)
                self.assertEqual(completed.stdout, quiet.stdout)

    def test_no_color_removes_the_colours_of_a_report_on_a_terminal(self) -> None:
        """Check that ``NO_COLOR`` removes the colours of a report on a terminal.

        docs/reports.md, "Colors and progress": ``NO_COLOR`` disables color. A pipe has no
        colour either way, so ``FORCE_COLOR=1`` makes Rich treat it as a terminal: the report is
        coloured, and with ``NO_COLOR`` also set it has no colour, though attributes such as
        bold may remain.
        """
        arguments = ["inspect", self.unfinished, "--isolated", "--offline", "--quiet"]
        terminal = child_environment(FORCE_COLOR="1", TERM="xterm-256color")
        coloured = run_fledge(arguments, cwd=self.root, environment=terminal)
        plain = run_fledge(arguments, cwd=self.root, environment={**terminal, "NO_COLOR": "1"})
        self.assertEqual((coloured.returncode, plain.returncode), (1, 1), plain.stderr)
        self.assertNotEqual(colour_parameters(coloured.stdout), set(), "no colour to remove")
        self.assertEqual(colour_parameters(plain.stdout), set())


@unittest.skipIf(
    not hasattr(os, "geteuid") or os.geteuid() == 0,
    "permission bits do not stop this user from reading a file",
)
class UnreadableSourceTests(ProjectTestCase):
    """An included source file without read permission, inspected through the command line."""

    def setUp(self) -> None:
        """Write a project whose included section has no read permission, and record it."""
        super().setUp()
        self.project = self.write_project(
            {
                "main.tex": (
                    "\\documentclass{article}\n\\begin{document}\n"
                    "\\input{sections/intro}\n\\end{document}\n"
                ),
                "sections/intro.tex": "The introduction.\n",
            },
            "paper",
        )
        self.originals = directory_contents(self.project)
        self.unreadable = self.project / "sections" / "intro.tex"
        self.unreadable.chmod(0)
        # Runs before the temporary directory is removed: cleanups run last in, first out.
        self.addCleanup(self.unreadable.chmod, 0o644)

    def inspect(self) -> subprocess.CompletedProcess[bytes]:
        """Inspect the project through the command line, with the JSON report on stdout.

        Returns:
            The finished child process.
        """
        return run_fledge(
            ["inspect", self.project, "--main", "main.tex", "--isolated", *JSON_REPORT],
            cwd=self.root,
        )

    def test_the_run_ends_with_a_report_and_no_traceback_and_leaves_the_originals_alone(
        self,
    ) -> None:
        """Check that the run ends with a report, no traceback and unchanged originals.

        docs/reports.md, "Exit codes": an input that cannot be read exits with 4 (``error``);
        the JSON report is still printed and stderr holds no traceback. docs/quickstart.md:
        the original project is never changed.

        An unreadable input means that Fledge could not check: the import copies every file of
        the project before any check runs and cannot read this one, so the run stops with
        ``execution.request`` and the scope "run did not finish".
        """
        completed = self.inspect()
        self.assertEqual(completed.returncode, 4, completed.stderr)
        report = json.loads(completed.stdout)
        self.assertEqual(report["outcome"], "error")
        self.assertNotIn(b"Traceback", completed.stderr)
        self.assertEqual(stat.S_IMODE(self.unreadable.stat().st_mode), 0)
        self.unreadable.chmod(0o644)
        self.assertEqual(directory_contents(self.project), self.originals)

    def test_the_report_names_the_unreadable_file_and_holds_no_traceback(self) -> None:
        """Check that the report names the unreadable file and holds no traceback.

        docs/reports.md, "Exit codes": a problem with the input is reported for the person
        who must fix it, and a traceback is printed only with ``--debug``; the report names the
        unreadable file by its path in the project, and neither output holds a traceback.
        """
        completed = self.inspect()
        findings = json.loads(completed.stdout)["findings"]
        messages = [finding["message"] for finding in findings]
        self.assertTrue(any("sections/intro.tex" in message for message in messages), messages)
        self.assertNotIn(b"Traceback", completed.stdout)
        self.assertNotIn(b"Traceback", completed.stderr)


@unittest.skipUnless(importlib.util.find_spec("pygls"), "needs pygls from the lsp extra")
class LanguageServerTests(AsyncProjectTestCase):
    """``fledge lsp`` as an editor starts it: a child that speaks the protocol on its pipes.

    The editor is the client that pygls provides. It sends what an editor sends and the
    tests observe what an editor observes: the diagnostics published for a document and
    the exit status of the server.
    """

    async def asyncSetUp(self) -> None:
        """Start the server for a project with one unfinished sentence and greet it."""
        from lsprotocol import types
        from pygls.lsp.client import LanguageClient

        test = self
        self.types = types
        self.exit_status: int | None = None
        self.standard_error = b""
        self.published: asyncio.Queue[Any] = asyncio.Queue()

        class Editor(LanguageClient):
            async def server_exit(self, server: asyncio.subprocess.Process) -> None:
                test.exit_status = server.returncode
                if server.stderr is not None:
                    test.standard_error = await server.stderr.read()

        self.project = self.write_project({"main.tex": UNFINISHED_ARTICLE})
        self.document = (self.project / "main.tex").as_uri()
        self.editor = Editor("test-editor", "1")

        # pygls marks a handler with attributes, which a bound method cannot carry.
        def keep(published: Any) -> None:
            self.published.put_nowait(published)

        self.editor.feature(types.TEXT_DOCUMENT_PUBLISH_DIAGNOSTICS)(keep)
        await self.editor.start_io(*FLEDGE, "lsp", cwd=self.root, env=child_environment())
        self.addAsyncCleanup(self.stop_server)
        self.greeting = await asyncio.wait_for(
            self.editor.initialize_async(
                types.InitializeParams(
                    capabilities=types.ClientCapabilities(),
                    workspace_folders=[
                        types.WorkspaceFolder(uri=self.project.as_uri(), name="project")
                    ],
                )
            ),
            TIMEOUT_SECONDS,
        )
        self.editor.initialized(types.InitializedParams())

    async def stop_server(self) -> None:
        """End a server that a failed test left running, then wait for the editor's tasks."""
        if self.exit_status is None:
            self.editor.exit(None)
        await asyncio.wait_for(self.editor.stop(), TIMEOUT_SECONDS)

    async def diagnostics(self) -> list[Any]:
        """Return the diagnostics the server publishes next, which are those of the document."""
        published = await asyncio.wait_for(self.published.get(), TIMEOUT_SECONDS)
        self.assertEqual(published.uri, self.document)
        return list(published.diagnostics)

    async def test_a_finding_appears_on_open_and_is_gone_after_the_corrected_file_is_saved(
        self,
    ) -> None:
        types = self.types
        sync = self.greeting.capabilities.text_document_sync
        assert isinstance(sync, types.TextDocumentSyncOptions)
        # The server reads saved files: it asks for open and save notifications, not text.
        self.assertTrue(sync.open_close and sync.save)
        self.assertEqual(sync.change, types.TextDocumentSyncKind.None_)
        self.editor.text_document_did_open(
            types.DidOpenTextDocumentParams(
                text_document=types.TextDocumentItem(
                    uri=self.document, language_id="latex", version=1, text=UNFINISHED_ARTICLE
                )
            )
        )
        [found] = await self.diagnostics()
        self.assertEqual((found.code, found.source), ("TEX001", "fledge"))
        self.assertEqual(found.range.start, types.Position(line=2, character=0))
        (self.project / "main.tex").write_text(CLEAN_ARTICLE, encoding="utf-8")
        self.editor.text_document_did_save(
            types.DidSaveTextDocumentParams(
                text_document=types.TextDocumentIdentifier(uri=self.document)
            )
        )
        self.assertEqual(await self.diagnostics(), [])
        # Helix sends its configuration again after the start; the server takes no note.
        self.editor.workspace_did_change_configuration(
            types.DidChangeConfigurationParams(settings={"suggest": True})
        )
        await asyncio.wait_for(self.editor.shutdown_async(None), TIMEOUT_SECONDS)
        self.editor.exit(None)
        await asyncio.wait_for(self.editor.stop(), TIMEOUT_SECONDS)
        self.assertEqual(self.exit_status, 0, self.standard_error.decode(errors="replace"))
        self.assertNotIn(b"Traceback", self.standard_error)
        self.assertNotIn(b"unknown method", self.standard_error)

    async def test_an_exit_without_the_shutdown_request_ends_the_server_with_1(self) -> None:
        self.editor.exit(None)
        await asyncio.wait_for(self.editor.stop(), TIMEOUT_SECONDS)
        self.assertEqual(self.exit_status, 1, self.standard_error.decode(errors="replace"))
        self.assertNotIn(b"Traceback", self.standard_error)

    async def test_workspace_folder_removal_and_document_close_clear_diagnostics(self) -> None:
        types = self.types
        self.editor.text_document_did_open(
            types.DidOpenTextDocumentParams(
                text_document=types.TextDocumentItem(
                    uri=self.document, language_id="latex", version=1, text=UNFINISHED_ARTICLE
                )
            )
        )
        self.assertEqual(len(await self.diagnostics()), 1)
        self.editor.text_document_did_close(
            types.DidCloseTextDocumentParams(
                text_document=types.TextDocumentIdentifier(uri=self.document)
            )
        )
        self.editor.workspace_did_change_workspace_folders(
            types.DidChangeWorkspaceFoldersParams(
                event=types.WorkspaceFoldersChangeEvent(
                    added=[],
                    removed=[types.WorkspaceFolder(uri=self.project.as_uri(), name="project")],
                )
            )
        )
        self.assertEqual(await self.diagnostics(), [])
        await asyncio.wait_for(self.editor.shutdown_async(None), TIMEOUT_SECONDS)
        self.editor.exit(None)
        await asyncio.wait_for(self.editor.stop(), TIMEOUT_SECONDS)
        self.assertEqual(self.exit_status, 0, self.standard_error.decode(errors="replace"))
        self.assertNotIn(b"Traceback", self.standard_error)
        self.assertNotIn(b"unknown method", self.standard_error)


@unittest.skipUnless(importlib.util.find_spec("pygls"), "needs pygls from the lsp extra")
class LanguageServerWithoutEditorTests(ProjectTestCase):
    """``fledge lsp`` started by hand, with nothing to read."""

    def test_the_end_of_its_input_ends_the_server_with_1_and_no_output(self) -> None:
        completed = run_fledge(["lsp"], cwd=self.root)
        self.assertEqual(completed.returncode, 1, completed.stderr)
        # Standard output carries the protocol and nothing else.
        self.assertEqual(completed.stdout, b"")
        self.assertNotIn(b"Traceback", completed.stderr)


class OfflineExamplePageTests(unittest.TestCase):
    """docs/examples.md works as written: run from top to bottom, it prints what it quotes."""

    def test_the_tutorial_runs_as_the_page_says(self) -> None:
        """Check that the tutorial runs as the page says, leaving out its TeX commands.

        docs/examples.md, run block by block in one new folder: each shell block marked
        ``% run`` succeeds under ``sh -e``; each ``fledge`` command exits with 0, or with the
        code of the ``% expect exit N`` comment above its block, and a report command reports
        the outcome of that code. The text block below each command block quotes the output
        of its last command, and a quoted report shows every unresolved finding, so the broken
        sample is blocked by exactly the findings the page quotes. ``TEX_COMMANDS`` are left
        out, so this runs without TeX.
        """
        runs = self.run_page(tex=False)
        self.assertIn(("inspect", "blocked"), runs, "the tutorial shows no blocked inspection")

    @live_test("Set FLEDGE_RUN_INTEGRATION=1 to run the TeX commands of docs/examples.md")
    @unittest.skipUnless(shutil.which("latexmk"), "the TeX commands of docs/examples.md need TeX")
    def test_the_tutorial_with_its_tex_commands_runs_as_the_page_says(self) -> None:
        """Check that the tutorial runs as the page says with real TeX, ``prepare`` included."""
        runs = self.run_page(tex=True)
        self.assertIn(("prepare", "passed"), runs, "the tutorial prepares no submission")

    def run_page(self, *, tex: bool) -> list[tuple[str, str | None]]:
        """Run docs/examples.md block by block in a new temporary folder, as a reader does.

        Args:
            tex: Whether to run ``TEX_COMMANDS`` too.

        Returns:
            The subcommand of each ``fledge`` command that ran, with the outcome of its report,
            or ``None`` for a command that writes no report.
        """
        page = EXAMPLE_PAGE.read_text(encoding="utf-8")
        blocks = list(PAGE_BLOCK.finditer(page))
        scripts = [block["body"] for block in blocks if block["language"] == "sh"]
        self.assertTrue(scripts, "no shell blocks found; is the pattern stale?")
        self.assertTrue(scripts[0].startswith(NEW_FOLDER_LINE), "the page starts in no new folder")
        runs: list[tuple[str, str | None]] = []
        # What the last command block printed, until the text block below it quotes it.
        unquoted: CommandOutput | None = None
        with tempfile.TemporaryDirectory(prefix="fledge-examples-") as temporary:
            folder = Path(temporary).resolve()
            for block in blocks:
                if block["language"] == "text":
                    if unquoted is not None:
                        self.assert_quotes(block["body"], unquoted)
                    unquoted = None
                    continue
                self.assertIsNone(unquoted, "the page quotes no output below a command block")
                comment, script = block["comment"] or "", block["body"]
                if comment == RUN_COMMENT:
                    self.run_script(script, folder)
                else:
                    unquoted = self.run_commands(comment, script, folder, runs, tex=tex)
        self.assertIsNone(unquoted, "the page quotes no output below its last command block")
        return runs

    def run_script(self, script: str, folder: Path) -> None:
        """Run a shell block of the page that edits files with ``sh -e`` in ``folder``.

        The block must succeed. It runs no ``fledge`` command: those belong in a block of
        their own, which :meth:`run_commands` checks. The line that opens a new folder is left
        out, because the test has opened ``folder``.
        """
        self.assertNotIn("fledge ", script, "a `% run` block runs no fledge command")
        completed = subprocess.run(
            ["sh", "-e", "-c", script.removeprefix(NEW_FOLDER_LINE)],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            cwd=folder,
            timeout=TIMEOUT_SECONDS,
            check=False,
        )
        self.assertEqual(completed.returncode, 0, f"{script}\n{completed.stderr!r}")

    def run_commands(
        self,
        comment: str,
        script: str,
        folder: Path,
        runs: list[tuple[str, str | None]],
        *,
        tex: bool,
    ) -> CommandOutput | None:
        """Run a shell block of ``fledge`` commands in ``folder``, each as one command line.

        Args:
            comment: The MyST comment above the block, ``expect exit N`` or empty.
            script: The body of the block, which holds only ``fledge`` commands.
            folder: The folder the page runs in.
            runs: Gains the subcommand of each command that ran and its outcome.
            tex: Whether to run ``TEX_COMMANDS`` too.

        Returns:
            What the last command printed, or ``None`` when it needs TeX and ``tex`` is false.
        """
        expected = EXPECTED_EXIT_COMMENT.fullmatch(comment)
        self.assertTrue(expected or not comment, f"unknown comment % {comment}")
        lines = command_lines(script)
        self.assertTrue(
            all(line.startswith("fledge ") for line in lines),
            f"mark a block that edits files `% {RUN_COMMENT}`:\n{script}",
        )
        output = None
        for words in map(shlex.split, lines):
            output = None
            if words[1] not in TEX_COMMANDS or tex:
                exit_code = int(expected[1]) if expected else 0
                output = self.run_documented_command(words, folder, exit_code)
                runs.append((words[1], None if output.report is None else output.report["outcome"]))
        return output

    def run_documented_command(
        self, words: list[str], folder: Path, exit_code: int
    ) -> CommandOutput:
        """Run one ``fledge`` command of the page in ``folder``, in a terminal as wide as quoted.

        The command must exit with ``exit_code``. A report command also saves its JSON report
        next to the paper, which leaves its terminal output as it is, and must report the
        outcome of ``exit_code``.

        Args:
            words: The command line of the page, split into words.
            folder: The folder the page runs in.
            exit_code: The exit code the page expects.

        Returns:
            What the command printed, and the JSON report of a report command.
        """
        line = shlex.join(words)
        self.assertNotIn("$", line, "the page uses a shell variable this test does not set")
        arguments: list[str | Path] = list(words[1:])
        saved = None
        if words[1] in REPORT_COMMANDS:
            saved = Path(tempfile.mkdtemp(prefix="report-", dir=folder)) / "report.json"
            arguments += ["--report", saved]
        completed = run_fledge(
            arguments, cwd=folder, environment=child_environment(COLUMNS=QUOTED_OUTPUT_COLUMNS)
        )
        output = shown_output(completed.stdout, folder)
        self.assertEqual(completed.returncode, exit_code, f"{line} printed:\n{output}")
        report = None
        if saved is not None:
            report = json.loads(saved.read_text(encoding="utf-8"))
            self.assertEqual(report["outcome"], OUTCOME_OF_EXIT[exit_code], line)
        return CommandOutput(line, output, report)

    def assert_quotes(self, quoted: str, output: CommandOutput) -> None:
        """Assert that ``quoted``, a text block of the page, shows ``output``.

        The quote matches the terminal output line by line, with omissions where it has an
        ``OMISSION`` line, and a quoted report shows every finding that failed or could not
        decide, by code.
        """
        self.assertIsNotNone(
            quoted_output(quoted).fullmatch(output.text),
            f"The page quotes this output of {output.line}:\n{quoted}\n"
            f"but it printed:\n{output.text}",
        )
        if output.report is not None:
            unresolved = {
                finding["code"] or finding["rule"]
                for finding in output.report["findings"]
                if finding["status"] in {"failed", "inconclusive"}
            }
            self.assertEqual(set(FINDING_HEADING.findall(quoted)), unresolved, output.line)


class WheelCheckTests(unittest.TestCase):
    """The wheel check of scripts/release_checks.py inspects the documented offline example."""

    def test_the_wheel_check_carries_the_files_of_the_offline_example_page(self) -> None:
        """Check that the wheel check carries the files of the offline example page.

        scripts/release_checks.py: the installed wheel inspects the example of
        docs/examples.md, so the files embedded in the script are the files of that page.
        """
        page = EXAMPLE_PAGE.read_text(encoding="utf-8")
        checks = release_checks()
        self.assertEqual(checks.DEMO_MAIN_TEX, here_document(page, "TEX"))
        self.assertEqual(checks.DEMO_REFERENCES_BIB, here_document(page, "BIB"))

    def test_the_offline_inspection_fails_unless_it_exits_with_0_and_passes(self) -> None:
        """Check that the offline inspection fails unless it exits with 0 and passes.

        scripts/release_checks.py: the wheel check fails unless the inspection of the
        example exits with 0 and its JSON report says ``passed``.
        """
        checks = release_checks()
        cases = (
            ("passed", 0, '{"outcome": "passed"}', 0),
            ("exit code 1 although the report passed", 1, '{"outcome": "passed"}', 1),
            ("advisories", 1, '{"outcome": "passed_with_advisories"}', 1),
            ("blocked", 3, '{"outcome": "blocked"}', 1),
            ("no report", 0, "not a report", 1),
        )
        with tempfile.TemporaryDirectory(prefix="fledge-wheel-check-") as temporary:
            for name, exit_code, stdout, expected in cases:
                with self.subTest(name):
                    script = f"import sys; print({stdout!r}); sys.exit({exit_code})"
                    with redirect_stdout(io.StringIO()):
                        result = checks.inspect_offline_demo(
                            [sys.executable, "-c", script], Path(temporary).resolve() / name
                        )
                    self.assertEqual(result, expected)

    def test_a_failed_inspection_shows_what_the_child_printed_also_when_it_hangs(self) -> None:
        """Check that a failed inspection shows what the child printed, also when it hangs.

        scripts/release_checks.py: a failure shows the end of the child's stdout when it
        holds no report, and the end of stderr; a child that does not finish within the time
        limit is stopped and fails the check with what it printed so far.
        """
        checks = release_checks()
        # Long enough for the child to start and print on a busy runner, short for a test.
        checks.DEMO_TIMEOUT_SECONDS = 2
        no_report = "print('not a report', flush=True); print('child warning', file=sys.stderr)"
        cases = (
            ("no report", no_report),
            ("hangs", f"{no_report}; sys.stderr.flush(); time.sleep(60)"),
        )
        with tempfile.TemporaryDirectory(prefix="fledge-wheel-check-") as temporary:
            for name, body in cases:
                with self.subTest(name):
                    printed = io.StringIO()
                    with redirect_stdout(printed):
                        result = checks.inspect_offline_demo(
                            [sys.executable, "-c", f"import sys, time; {body}"],
                            Path(temporary).resolve() / name,
                        )
                    self.assertEqual(result, 1)
                    self.assertIn("stdout: not a report", printed.getvalue())
                    self.assertIn("stderr: child warning", printed.getvalue())

    def test_the_lsp_wheel_check_requires_exit_code_4_empty_stdout_and_pygls_message(self) -> None:
        checks = release_checks()
        cases = (
            (
                "missing pygls",
                "import sys; print('needs pygls', file=sys.stderr); sys.exit(4)",
                0,
            ),
            (
                "wrong exit code",
                "import sys; print('needs pygls', file=sys.stderr); sys.exit(1)",
                1,
            ),
            (
                "unexpected stdout",
                "import sys; print('junk'); print('pygls', file=sys.stderr); sys.exit(4)",
                1,
            ),
            (
                "missing message",
                "import sys; print('failed', file=sys.stderr); sys.exit(4)",
                1,
            ),
        )
        with tempfile.TemporaryDirectory(prefix="fledge-lsp-wheel-check-") as temporary:
            for name, script, expected in cases:
                with self.subTest(name):
                    with redirect_stdout(io.StringIO()):
                        result = checks.check_lsp_without_extra(
                            [sys.executable, "-c", script], Path(temporary).resolve()
                        )
                    self.assertEqual(result, expected)
            with self.subTest("timeout"):
                printed = io.StringIO()
                with (
                    patch.object(checks, "DEMO_TIMEOUT_SECONDS", 0.2),
                    redirect_stdout(printed),
                ):
                    result = checks.check_lsp_without_extra(
                        [sys.executable, "-c", "import time; time.sleep(5)"],
                        Path(temporary).resolve(),
                    )
                self.assertEqual(result, 1)
                self.assertIn(
                    "::error::fledge lsp without the lsp extra did not finish", printed.getvalue()
                )


if __name__ == "__main__":
    unittest.main()
