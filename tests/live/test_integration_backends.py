"""Opt-in real Biber and alternate-engine builds under the application sandbox."""

from __future__ import annotations

import unittest
import xml.etree.ElementTree as ET

from latexprep.build.latexmk_build import build_project
from latexprep.runtime.runner import ToolRunner
from tests.live_support import LIVE_BUILD_EPOCH, AsyncLiveProjectTestCase
from tests.support import live_test


class DiagnosticRunner(ToolRunner):
    """A tool runner that keeps bounded fixture diagnostics without changing actual confinement.

    It runs every command with the real runner and a fixed ``SOURCE_DATE_EPOCH``.

    Attributes:
        diagnostics: One entry per command that failed, timed out or exceeded a resource
            limit: its tool, exit code, the last 6000 characters of its standard error and
            output, and whether a resource limit was exceeded.
    """

    def __init__(self):
        super().__init__(source_date_epoch=LIVE_BUILD_EPOCH)
        self.diagnostics = []

    async def run(self, argv, cwd, workspace, **kwargs):
        """Run a command with the real runner and record a diagnostic when it did not succeed.

        Args:
            argv: The command line.
            cwd: The working directory.
            workspace: The workspace granted to the command.
            **kwargs: Further keyword arguments of :meth:`ToolRunner.run`.

        Returns:
            The result of the real runner.
        """
        result = await super().run(argv, cwd, workspace, **kwargs)
        if result.returncode or result.resource_exceeded or result.timed_out:
            self.diagnostics.append(
                {
                    "tool": argv[0],
                    "returncode": result.returncode,
                    "stderr": result.stderr[-6000:],
                    "stdout": result.stdout[-6000:],
                    "resource_exceeded": result.resource_exceeded,
                }
            )
        return result


@live_test("Enable FLEDGE_RUN_INTEGRATION for real restricted TeX/Biber tools")
class LiveBackendIntegrationTests(AsyncLiveProjectTestCase):
    """Real Biber, XeLaTeX and LuaLaTeX builds through ``build_project`` in the sandbox."""

    async def asyncSetUp(self):
        """Create an empty ``source`` folder in the scratch directory and a diagnostic runner."""
        self.root = self.base
        self.source = self.root / "source"
        self.source.mkdir()
        self.runner = DiagnosticRunner()

    async def test_biber_produces_real_bibliography_and_backend_evidence(self):
        self.require_tools("latexmk", "pdflatex", "biber")
        original = (
            "\\documentclass{article}\n"
            "\\usepackage[backend=biber,style=numeric]{biblatex}\n"
            "\\addbibresource{refs.bib}\n"
            "\\begin{document}A citation \\cite{used}.\\printbibliography\\end{document}\n"
        )
        (self.source / "main.tex").write_text(original)
        (self.source / "refs.bib").write_text(
            "@article{used,author={Example, Ada},title={Restricted backend fixture},"
            "journaltitle={Example Journal},year={2025}}\n"
        )
        build = self.root / "biber"
        result = await build_project(
            self.source,
            "main.tex",
            build,
            "pdflatex",
            self.runner,
            bibliography_backend="biber",
        )
        self.assertTrue(result.success, (result.findings, self.runner.diagnostics))
        assert result.pdf is not None
        self.assertTrue(result.pdf.read_bytes().startswith(b"%PDF-"))
        bcf = ET.parse(build / "output/main.bcf").getroot()
        self.assertEqual(bcf.tag.rsplit("}", 1)[-1], "controlfile")
        self.assertRegex((build / "output/main.bbl").read_text(), r"\\entry\{used\}\{article\}")
        self.assertIn("Biber", (build / "output/main.blg").read_text())
        bibliography = result.tools.bibliography
        assert bibliography is not None
        self.assertEqual(bibliography.evidence.observed_backends, ("biber",))
        self.assertTrue(result.tools.versions["biber"].version)
        self.assertEqual(
            result.tools.versions["biber"].version_arguments, ("--noconf", "--version")
        )
        for code in ("BLD201", "BLD202"):
            self.assertTrue(
                any(item.code == code and item.status == "passed" for item in result.findings),
                result.findings,
            )
        self.assertEqual((self.source / "main.tex").read_text(), original)

    async def engine_smoke(self, engine):
        """Build a two-sided article with ``engine`` and check its build and package inventory.

        Skips unless latexmk and the engine are installed. The source must be left unchanged
        and the inventory must record the class options of ``article.cls``.
        """
        self.require_tools("latexmk", engine)
        original = (
            "\\documentclass[11pt,twoside]{article}\n"
            "\\begin{document}Alternate engine fixture.\\end{document}\n"
        )
        (self.source / "main.tex").write_text(original)
        result = await build_project(
            self.source,
            "main.tex",
            self.root / engine,
            engine,
            self.runner,
            inventory_loaded_options=True,
        )
        self.assertTrue(result.success, (result.findings, self.runner.diagnostics))
        assert result.pdf is not None
        self.assertTrue(result.pdf.read_bytes().startswith(b"%PDF-"))
        self.assertTrue(result.tools.versions[engine].version)
        inventory = next(item for item in result.findings if item.code == "BLD301")
        self.assertEqual(inventory.status, "passed")
        self.assertEqual(inventory.details["engine"], engine)
        packages = inventory.details["packages"]
        assert isinstance(packages, list)
        article = next(item for item in packages if item["name"] == "article.cls")
        self.assertEqual(article["options"], "11pt,twoside")
        self.assertEqual((self.source / "main.tex").read_text(), original)

    async def test_xelatex_real_build_and_kernel_options(self):
        await self.engine_smoke("xelatex")

    async def test_lualatex_real_build_and_kernel_options(self):
        await self.engine_smoke("lualatex")


if __name__ == "__main__":
    unittest.main()
