"""The VS Code and Cursor extension agrees with the server, the command line and the docs.

The extension in ``editors/vscode`` is plain JavaScript without a build step, and CI has
no Node.js job that could run it. These tests read its files instead: what it starts, the
options it sends and the settings it offers must be what the language server and the
documentation say.
"""

from __future__ import annotations

import dataclasses
import json
import re
import tomllib
import unittest

from latexprep.cli import cli
from latexprep.cli.lsp_command import lsp_command
from latexprep.cli.lsp_project import ServerOptions
from latexprep.workspace.config_discovery import CONFIG_FILENAMES
from tests import REPO_ROOT

EXTENSION = REPO_ROOT / "editors" / "vscode"
SHIPPED_FILES = (
    ".vscodeignore",
    "LICENSE",
    "README.md",
    "extension.js",
    "package-lock.json",
    "package.json",
)
SERVER_SETTINGS = ("fledge.server.command", "fledge.server.args")


def _names(script: str, constant: str) -> list[str]:
    """Return the strings of the array that ``script`` assigns to ``constant``."""
    found = re.search(rf"^const {constant} = \[(.*?)\];", script, re.MULTILINE)
    assert found is not None, f"{constant} is not defined in the script"
    return re.findall(r'"([^"]+)"', found.group(1))


@unittest.skipUnless(EXTENSION.is_dir(), "the editor extension is not part of this source tree")
class EditorExtensionTests(unittest.TestCase):
    """The manifest and the script of the extension."""

    def setUp(self) -> None:
        """Read the manifest, its settings and the script."""
        self.manifest = json.loads((EXTENSION / "package.json").read_text(encoding="utf-8"))
        self.settings = self.manifest["contributes"]["configuration"]["properties"]
        self.script = (EXTENSION / self.manifest["main"]).read_text(encoding="utf-8")

    def test_the_default_command_line_starts_the_language_server(self) -> None:
        command = self.settings["fledge.server.command"]["default"]
        pyproject = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
        self.assertIn(command, pyproject["project"]["scripts"])
        [name] = self.settings["fledge.server.args"]["default"]
        self.assertIs(cli.commands[name], lsp_command)

    def test_only_user_settings_choose_the_program_that_runs(self) -> None:
        # A workspace setting could otherwise make a downloaded folder start a program.
        for name in SERVER_SETTINGS:
            with self.subTest(setting=name):
                self.assertEqual(self.settings[name]["scope"], "machine")
        self.assertIs(self.manifest["capabilities"]["untrustedWorkspaces"]["supported"], False)

    def test_the_extension_offers_and_sends_exactly_the_options_of_the_server(self) -> None:
        accepted = {field.name: field.default for field in dataclasses.fields(ServerOptions)}
        offered = {
            name.removeprefix("fledge."): setting["default"]
            for name, setting in self.settings.items()
            if name not in SERVER_SETTINGS
        }
        self.assertEqual(set(offered), set(accepted))
        for name, default in offered.items():
            with self.subTest(option=name):
                # The server's defaults are tuples where the manifest has lists.
                expected = accepted[name]
                self.assertEqual(
                    default, list(expected) if isinstance(expected, tuple) else expected
                )
        sent = re.search(r"initializationOptions: \{(.*?)\}", self.script, re.DOTALL)
        assert sent is not None
        self.assertEqual(
            set(re.findall(r"^\s*(\w+): settings\.get\(\"\1\"\)", sent.group(1), re.MULTILINE)),
            set(accepted),
        )

    def test_the_extension_starts_for_the_languages_whose_files_it_sends(self) -> None:
        languages = _names(self.script, "LANGUAGES")
        self.assertEqual(languages, ["latex", "tex", "bibtex"])
        self.assertEqual(
            self.manifest["activationEvents"], [f"onLanguage:{name}" for name in languages]
        )

    def test_the_settings_files_it_sends_are_names_that_discovery_reads(self) -> None:
        watched = _names(self.script, "SETTINGS_FILES")
        self.assertIn("fledge.toml", watched)
        self.assertLessEqual(set(watched), set(CONFIG_FILENAMES))

    def test_the_documentation_lists_every_setting_with_its_default(self) -> None:
        pages = {
            "docs/editor-integration.md": REPO_ROOT / "docs" / "editor-integration.md",
            "editors/vscode/README.md": EXTENSION / "README.md",
        }
        for name, setting in self.settings.items():
            default = setting["default"]
            shown = default if isinstance(default, str) else json.dumps(default)
            for page, path in pages.items():
                with self.subTest(setting=name, page=page):
                    self.assertIn(f"| `{name}` | `{shown}` |", path.read_text(encoding="utf-8"))

    def test_the_extension_carries_the_license_of_the_project(self) -> None:
        self.assertEqual(
            (EXTENSION / "LICENSE").read_text(encoding="utf-8"),
            (REPO_ROOT / "LICENSE").read_text(encoding="utf-8"),
        )

    def test_the_source_archive_ships_the_files_of_the_extension_and_nothing_built(self) -> None:
        manifest = (REPO_ROOT / "MANIFEST.in").read_text(encoding="utf-8")
        [line] = [line for line in manifest.splitlines() if "editors/" in line]
        self.assertEqual(
            line.split(), ["include", *(f"editors/vscode/{name}" for name in SHIPPED_FILES)]
        )
        for name in SHIPPED_FILES:
            with self.subTest(file=name):
                self.assertTrue((EXTENSION / name).is_file())
