"""Public library facade: curated top-level exports, CLI isolation and standalone runs.

Verifies that :mod:`latexprep` exposes the stable UI-independent library API through
``__all__`` and PEP 562 lazy attribute resolution, never pulls in ``click`` or ``rich``
when imported or resolved, and runs a standalone ``inspect`` job using only top-level
imports.
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import latexprep
from tests import SOURCE_ROOT

EXPECTED_EXPORTS: frozenset[str] = frozenset(
    {
        "RULES",
        "DocumentBackends",
        "EvidenceKind",
        "Finding",
        "JobCommand",
        "JobRequest",
        "Outcome",
        "PreparationError",
        "RedactedReport",
        "Report",
        "RequestError",
        "Rule",
        "SandboxRefusedError",
        "Settings",
        "SettingsError",
        "ToolUnavailableError",
        "__version__",
        "get_rule",
        "load_settings",
        "run_job",
    }
)

MINIMAL_ARTICLE = "\\documentclass{article}\n\\begin{document}\nHello.\n\\end{document}\n"

# Script executed in a clean child Python process to verify that importing ``latexprep``
# and resolving every public export never imports presentation dependencies.
_ISOLATION_PROBE = """
import json
import sys
import latexprep

presentation = ("click", "rich")

def loaded_presentation() -> list[str]:
    return sorted(
        name
        for name in sys.modules
        if name in presentation or name.startswith(("click.", "rich."))
    )

before_access = loaded_presentation()
resolved = [name for name in latexprep.__all__ if getattr(latexprep, name) is not None]
after_access = loaded_presentation()
print(json.dumps({
    "before_access": before_access,
    "after_access": after_access,
    "resolved_count": len(resolved),
}))
"""


def _child_env() -> dict[str, str]:
    """Return an environment pointing ``PYTHONPATH`` at this checkout's ``src`` directory."""
    return {**os.environ, "PYTHONPATH": str(SOURCE_ROOT)}


class PublicApiSurfaceTests(unittest.TestCase):
    """Top-level ``latexprep`` exports, ``dir()`` parity and lazy attribute errors."""

    def test_all_exposes_every_required_public_symbol(self) -> None:
        exported = list(latexprep.__all__)
        self.assertEqual(len(exported), len(set(exported)), "duplicate names in latexprep.__all__")
        self.assertEqual(set(exported), EXPECTED_EXPORTS)
        for name in sorted(EXPECTED_EXPORTS):
            with self.subTest(symbol=name):
                self.assertIsNotNone(getattr(latexprep, name))

    def test_dir_includes_all_exports_and_unknown_attribute_raises(self) -> None:
        public_dir = set(dir(latexprep))
        self.assertTrue(
            set(latexprep.__all__).issubset(public_dir),
            f"missing from dir(latexprep): {sorted(set(latexprep.__all__) - public_dir)}",
        )
        unknown = "nonexistent_public_export"
        with self.assertRaises(AttributeError):
            _ = getattr(latexprep, unknown)


class PublicApiIsolationTests(unittest.TestCase):
    """Importing ``latexprep`` and resolving all exports stays free of Click and Rich."""

    def test_importing_and_resolving_all_exports_never_imports_click_or_rich(self) -> None:
        completed = subprocess.run(
            [sys.executable, "-c", _ISOLATION_PROBE],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            env=_child_env(),
            timeout=60,
            check=False,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        payload = json.loads(completed.stdout)
        self.assertEqual(payload["before_access"], [])
        self.assertEqual(payload["after_access"], [])
        self.assertEqual(payload["resolved_count"], len(EXPECTED_EXPORTS))


class StandaloneLibraryRunTests(unittest.TestCase):
    """Running ``run_job`` with only top-level ``latexprep`` imports."""

    def test_run_job_inspects_minimal_project_using_only_top_level_exports(self) -> None:
        with tempfile.TemporaryDirectory(prefix="fledge-public-api-") as directory:
            project_dir = Path(directory).resolve() / "paper"
            project_dir.mkdir(parents=True)
            (project_dir / "main.tex").write_text(MINIMAL_ARTICLE, encoding="utf-8")

            request = latexprep.JobRequest(
                latexprep.JobCommand.INSPECT,
                project_dir,
                latexprep.Settings(main="main.tex"),
            )
            report = asyncio.run(latexprep.run_job(request))

        self.assertIsInstance(report, latexprep.RedactedReport)
        self.assertEqual(report.outcome, latexprep.Outcome.PASSED)
        self.assertEqual(report.to_dict()["outcome"], "passed")

    def test_resolving_lightweight_workflow_export_does_not_eagerly_import_job_runner(self) -> None:
        probe = (
            "import json, sys, latexprep\n"
            "_ = latexprep.JobCommand\n"
            "print(json.dumps('latexprep.workflow.job_runner' in sys.modules))\n"
        )
        completed = subprocess.run(
            [sys.executable, "-c", probe],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            env=_child_env(),
            timeout=60,
            check=False,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertFalse(json.loads(completed.stdout))


if __name__ == "__main__":
    unittest.main()
