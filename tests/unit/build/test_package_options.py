"""Explicit package contents are packaging choices, independent of check selection."""

from __future__ import annotations

import tempfile
import unittest
import zipfile
from pathlib import Path

from latexprep.core.check_selection import CheckSelection
from latexprep.core.errors import PreparationError
from latexprep.core.options.workflow_options import PackageOptions
from latexprep.core.settings import Settings
from latexprep.workflow.config_loader import load_settings
from latexprep.workflow.job_context import JobCommand, JobRequest
from latexprep.workflow.job_runner import run_job
from tests.support import MINIMAL_DOCUMENT, controlled_backends, fake_build, write_project


class PackageOptionTests(unittest.IsolatedAsyncioTestCase):
    """Included files ship whatever checks are selected, follow flat names, and are exact paths."""

    async def asyncSetUp(self) -> None:
        """Create a project with ``main.tex``, a data file and an unrelated note."""
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name)
        self.source = write_project(
            self.base / "input",
            {
                "main.tex": MINIMAL_DOCUMENT,
                "data/results.csv": "a,b\n1,2\n",
                "notes/unrelated.txt": "draft\n",
            },
        )

    async def prepare(self, settings: Settings) -> zipfile.ZipFile:
        """Prepare the project with a fake build and open the published ZIP.

        The outcome must publish, and the archive is closed when the test ends.

        Args:
            settings: The settings of the job.

        Returns:
            The published ``submission.zip``.
        """
        backends = controlled_backends(build=fake_build)
        report = await run_job(
            JobRequest(JobCommand.PREPARE, self.source, settings, self.base / "out"),
            backends=backends,
        )
        self.assertIn(report.outcome, {"passed", "passed_with_advisories"}, report.to_dict())
        archive = zipfile.ZipFile(self.base / "out" / "submission.zip")
        self.addCleanup(archive.close)
        return archive

    async def test_included_file_ships_even_when_deliverable_checks_are_ignored(self) -> None:
        settings = Settings(
            package=PackageOptions(include=("data/results.csv",)),
            checks=CheckSelection(ignore=("PKG104",)),
        )
        archive = await self.prepare(settings)
        self.assertEqual(sorted(archive.namelist()), ["data/", "data/results.csv", "main.tex"])

    async def test_included_file_follows_the_flat_filename_map(self) -> None:
        archive = await self.prepare(
            Settings(layout="flat", package=PackageOptions(include=("data/results.csv",)))
        )
        self.assertEqual(sorted(archive.namelist()), ["main.tex", "results.csv"])

    def test_include_paths_are_exact_relative_paths(self) -> None:
        for paths in (("../escape.txt",), ("/abs.txt",), ("data/*.csv",), ("a", "a")):
            with self.subTest(paths=paths), self.assertRaises(PreparationError):
                PackageOptions(include=paths)
        path = self.base / "settings.toml"
        path.write_text('[package]\ninclude = ["data/results.csv"]\n')
        self.assertEqual(load_settings(path, {}).package.include, ("data/results.csv",))


if __name__ == "__main__":
    unittest.main()
