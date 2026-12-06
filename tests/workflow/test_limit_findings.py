"""Findings that name a limit or an unsupported input: formatter encoding and size, archive size."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from latexprep.build.build_result import BuildResult, BuildTools
from latexprep.build.formatting import MAX_SOURCE_BYTES
from latexprep.core.findings import Finding
from latexprep.core.rules.rules import MANDATORY_CODES, get_rule
from latexprep.core.settings import Settings
from latexprep.workflow.job_context import JobCommand, JobRequest
from latexprep.workflow.job_runner import run_job
from tests.fakes import fake_formatter
from tests.support import controlled_backends, format_with, sectioned_project


class FormatterLimitTests(unittest.IsolatedAsyncioTestCase):
    """The formatter reports a source that is not UTF-8 or too large as unformattable."""

    async def unformattable(
        self, content: bytes, rule: str, limit: int = MAX_SOURCE_BYTES
    ) -> Finding:
        """Return the finding of ``rule`` for a ``main.tex`` that the formatter cannot take.

        The formatter is a fake with no scripted results. The source must stay unchanged,
        and exactly one finding may have ``rule``.

        Args:
            content: The bytes of ``main.tex``.
            rule: The rule of the expected finding.
            limit: The largest source size, patched over ``MAX_SOURCE_BYTES``.

        Returns:
            The one finding of ``rule``.
        """
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            (base / "source").mkdir()
            (base / "source" / "main.tex").write_bytes(content)
            with (
                patch("latexprep.build.formatting.shutil.which", return_value="/fake/tex-fmt"),
                patch("latexprep.build.formatting.MAX_SOURCE_BYTES", limit),
            ):
                result = await format_with(
                    base / "source", base / "work", fake_formatter([]), Settings()
                )
            self.assertEqual((base / "source" / "main.tex").read_bytes(), content)
        (finding,) = [item for item in result.findings if item.rule == rule]
        return finding

    async def test_a_source_that_is_not_utf8_is_reported_unformattable(self) -> None:
        finding = await self.unformattable(b"caf\xe9\n", "source.format_encoding")
        self.assertEqual((finding.path, finding.severity), ("main.tex", "error"))
        self.assertEqual(finding.code, "FMT003")
        self.assertIn(finding.code, MANDATORY_CODES)

    async def test_a_source_over_the_size_limit_is_reported_unformattable(self) -> None:
        finding = await self.unformattable(
            b"Longer than the limit.\n", "source.format_size", limit=4
        )
        self.assertEqual((finding.path, finding.severity), ("main.tex", "error"))
        self.assertEqual(finding.code, "FMT004")
        self.assertIn(finding.code, MANDATORY_CODES)


class ArchiveLimitTests(unittest.IsolatedAsyncioTestCase):
    """An archive over its byte limit blocks verification."""

    async def test_an_archive_over_max_bytes_blocks_verification(self) -> None:
        async def build(tree, main, work, engine, runner, **_options):
            work.mkdir()
            pdf = work / "built.pdf"
            pdf.write_bytes(b"controlled fake PDF")
            return BuildResult(
                success=True,
                pdf=pdf,
                findings=[],
                recorder_project_inputs={main},
                submission_inputs={main},
                tools=BuildTools(),
                command=["test-build"],
                generated_reads=frozenset(),
                log="",
            )

        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            sectioned_project(base / "input")
            backends = controlled_backends(build=build)
            result = await run_job(
                JobRequest(
                    JobCommand.PREPARE,
                    base / "input",
                    Settings(layout="flat", max_bytes=300),
                    base / "output",
                ),
                backends=backends,
            )
            self.assertFalse((base / "output").exists())
        (finding,) = [item for item in result.findings if item.rule == "package.archive_limit"]
        self.assertEqual(
            (finding.code, finding.severity, finding.status), ("PKG303", "error", "failed")
        )
        self.assertIn("max_import_bytes", finding.message)
        self.assertIn("is 300", finding.message)
        # The catalogue names the same setting as the finding does.
        self.assertIn("max_import_bytes", get_rule("PKG303").fix)
        self.assertIn("max_import_bytes", get_rule("PKG303").description)
        assert finding.next_step is not None
        self.assertIn("max_import_bytes", finding.next_step)
        self.assertEqual(result.outcome, "blocked")


if __name__ == "__main__":
    unittest.main()
