"""Tests of ``fledge lsp`` where the packages of the language server are not installed.

They run with and without pygls: the packages are hidden from the import system, as they
are absent after an installation without the ``lsp`` extra.
"""

from __future__ import annotations

import io
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch

from latexprep.cli import main
from latexprep.cli.exit_codes import INTERNAL_ERROR_EXIT_CODE, exit_code_for
from latexprep.cli.lsp_command import MISSING_SERVER_PACKAGES, SERVER_PACKAGES
from latexprep.core.documentation_links import EDITOR_GUIDE
from latexprep.core.report import Outcome

SERVER_MODULE = "latexprep.cli.lsp_server"


def run_without(*missing: str, arguments: tuple[str, ...] = ("lsp",)) -> tuple[int, str, str]:
    """Run ``fledge`` while the import system cannot find the ``missing`` modules.

    Args:
        *missing: The names of the modules to hide.
        arguments: The command-line arguments.

    Returns:
        The exit code, standard output and standard error.
    """
    out, err = io.StringIO(), io.StringIO()
    with patch.dict(sys.modules, dict.fromkeys(missing)):
        if SERVER_MODULE not in missing:
            # A server module that an earlier test imported would hide that its packages
            # are missing; the patch puts it back afterwards.
            sys.modules.pop(SERVER_MODULE, None)
        with redirect_stdout(out), redirect_stderr(err):
            code = main(list(arguments))
    return code, out.getvalue(), err.getvalue()


class MissingPackagesTests(unittest.TestCase):
    """The command without pygls: one error that says what to install."""

    def test_without_the_packages_the_command_says_what_to_install(self):
        for missing in (tuple(sorted(SERVER_PACKAGES)), ("pygls",)):
            with self.subTest(missing=missing):
                code, out, err = run_without(*missing)
                self.assertEqual(code, exit_code_for(Outcome.ERROR))
                # Standard output belongs to the protocol; an editor would read it as such.
                self.assertEqual(out, "")
                self.assertEqual(err, f"Error: {MISSING_SERVER_PACKAGES}\n")

    def test_the_message_names_the_package_the_extra_and_the_page_that_explains_it(self):
        for expected in ("pygls", "'lsp' extra", EDITOR_GUIDE):
            self.assertIn(expected, MISSING_SERVER_PACKAGES)

    def test_the_help_of_the_command_needs_no_package(self):
        code, out, err = run_without(*SERVER_PACKAGES, arguments=("lsp", "--help"))
        self.assertEqual((code, err), (0, ""))
        self.assertIn("Usage: fledge lsp", out)

    def test_another_missing_module_is_a_defect_and_not_an_install_instruction(self):
        code, _out, err = run_without(SERVER_MODULE)
        self.assertEqual(code, INTERNAL_ERROR_EXIT_CODE)
        self.assertIn("ModuleNotFoundError", err)
        self.assertNotIn(MISSING_SERVER_PACKAGES, err)
