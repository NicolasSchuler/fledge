"""Explicit ``InstalledInputs`` threading, source-cache isolation and zero ``ContextVar``.

Installation lookup answers and PDF job sessions are passed explicitly rather than via
ambient ``ContextVar`` state. These tests verify zero ``ContextVar`` usage in
``source_resolution`` and ``job_sessions``, confirm that ``AnalysedSource.covers`` and
``AnalysedSourceCache`` isolate distinct ``InstalledInputs`` values while reusing equal
ones, and verify that standalone ``check_bibliography`` threads ``installed_inputs``
explicitly through source resolution and BibTeX style macro discovery.
"""

from __future__ import annotations

import ast
import asyncio
import unittest
from pathlib import Path

from latexprep.core.report import Outcome, Report
from latexprep.core.resource_budget import ResourceBudget
from latexprep.core.settings import Settings
from latexprep.runtime.runner import ToolRunner
from latexprep.tex.analysed_source import AnalysedSourceCache, reuse_or_analyse
from latexprep.tex.source_resolution import InstalledInputs
from latexprep.workflow.job_context import JobCommand, JobContext, JobRequest
from latexprep.workflow.standalone_checks import check_bibliography
from tests import REPO_ROOT
from tests.support import AsyncProjectTestCase, ProjectTestCase

_NO_CONTEXTVAR_MODULES = (
    REPO_ROOT / "src" / "latexprep" / "tex" / "source_resolution.py",
    REPO_ROOT / "src" / "latexprep" / "checks" / "pdf" / "job_sessions.py",
)


def _node_contextvar_references(module_name: str, node: ast.AST) -> list[str]:
    """Return any ``contextvars`` or ``ContextVar`` references on a single AST node.

    Args:
        module_name: File name included in diagnostic messages.
        node: AST node to inspect.

    Returns:
        Diagnostic messages for ``node``, or an empty list when clean.
    """
    if isinstance(node, ast.Import):
        return [
            f"{module_name}:{node.lineno} imports {alias.name}"
            for alias in node.names
            if alias.name == "contextvars" or alias.name.startswith("contextvars.")
        ]
    if isinstance(node, ast.ImportFrom):
        module = node.module or ""
        found = (
            [f"{module_name}:{node.lineno} imports from {module}"]
            if module == "contextvars" or module.startswith("contextvars.")
            else []
        )
        found.extend(
            f"{module_name}:{node.lineno} imports ContextVar"
            for alias in node.names
            if alias.name == "ContextVar"
        )
        return found
    if isinstance(node, ast.Name) and node.id in {"ContextVar", "contextvars"}:
        return [f"{module_name}:{node.lineno} references {node.id}"]
    if isinstance(node, ast.Attribute) and node.attr == "ContextVar":
        return [f"{module_name}:{node.lineno} accesses .ContextVar"]
    return []


def _contextvar_references(path: Path) -> list[str]:
    """Return every AST reference to ``contextvars`` or ``ContextVar`` in ``path``.

    Args:
        path: Python source file to inspect.

    Returns:
        Human-readable descriptions of any ``contextvars`` import or ``ContextVar`` usage.
    """
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    return [
        entry for node in ast.walk(tree) for entry in _node_contextvar_references(path.name, node)
    ]


class NoContextVarTests(unittest.TestCase):
    """Source resolution and PDF job sessions never rely on hidden ``ContextVar`` state."""

    def test_source_resolution_and_pdf_job_sessions_have_zero_contextvar_usage(self) -> None:
        for path in _NO_CONTEXTVAR_MODULES:
            with self.subTest(module=path.name):
                self.assertTrue(path.is_file(), f"missing module: {path}")
                self.assertEqual(_contextvar_references(path), [])


class AnalysedSourceCacheIsolationTests(ProjectTestCase):
    """``AnalysedSource.covers`` and ``AnalysedSourceCache`` isolate ``InstalledInputs``."""

    def setUp(self) -> None:
        """Write a minimal project referencing an external package and an installation input."""
        super().setUp()
        self.project = self.write_project(
            {
                "main.tex": (
                    "\\documentclass{article}\n"
                    "\\usepackage{externalpkg}\n"
                    "\\begin{document}\n"
                    "\\input{external_macros}\n"
                    "Hello.\n"
                    "\\end{document}\n"
                ),
                "externalpkg.sty": (
                    "\\ProvidesPackage{externalpkg}\n\\input{pkg_only_internal_dep}\n"
                ),
            }
        )

    def test_covers_and_cache_isolate_distinct_installed_inputs(self) -> None:
        installed_a = InstalledInputs(
            asked=frozenset({"external_macros.tex"}),
            found={"external_macros.tex": "/texlive/texmf-dist/tex/external_macros.tex"},
            identical=frozenset({"externalpkg.sty"}),
        )
        installed_a_equal = InstalledInputs(
            asked=frozenset({"external_macros.tex"}),
            found={"external_macros.tex": "/texlive/texmf-dist/tex/external_macros.tex"},
            identical=frozenset({"externalpkg.sty"}),
        )
        installed_b = InstalledInputs(
            asked=frozenset({"external_macros.tex", "other_helper.tex"}),
            found={"other_helper.tex": "/texlive/texmf-dist/tex/other_helper.tex"},
            identical=frozenset(),
        )
        cache = AnalysedSourceCache()

        entry_none = cache.get(self.project, "main.tex", installed=None)
        entry_a = cache.get(self.project, "main.tex", installed=installed_a)
        entry_b = cache.get(self.project, "main.tex", installed=installed_b)

        # Distinct InstalledInputs values never collide in the cache.
        self.assertIsNot(entry_none, entry_a)
        self.assertIsNot(entry_none, entry_b)
        self.assertIsNot(entry_a, entry_b)

        # Equal InstalledInputs values hit the existing cached analysis.
        self.assertIs(cache.get(self.project, "main.tex", installed=None), entry_none)
        self.assertIs(cache.get(self.project, "main.tex", installed=installed_a), entry_a)
        self.assertIs(cache.get(self.project, "main.tex", installed=installed_a_equal), entry_a)
        self.assertIs(cache.get(self.project, "main.tex", installed=installed_b), entry_b)

        # covers() matches only the exact InstalledInputs of the analysis.
        self.assertTrue(entry_none.covers(self.project, "main.tex", installed=None))
        self.assertFalse(entry_none.covers(self.project, "main.tex", installed=installed_a))
        self.assertFalse(entry_none.covers(self.project, "main.tex", installed=installed_b))
        self.assertTrue(entry_a.covers(self.project, "main.tex", installed=installed_a))
        self.assertTrue(entry_a.covers(self.project, "main.tex", installed=installed_a_equal))
        self.assertFalse(entry_a.covers(self.project, "main.tex", installed=None))
        self.assertFalse(entry_a.covers(self.project, "main.tex", installed=installed_b))
        self.assertTrue(entry_b.covers(self.project, "main.tex", installed=installed_b))
        self.assertFalse(entry_b.covers(self.project, "main.tex", installed=None))
        self.assertFalse(entry_b.covers(self.project, "main.tex", installed=installed_a))

        # reuse_or_analyse accepts equal InstalledInputs and refuses mismatches.
        self.assertIs(
            reuse_or_analyse(self.project, "main.tex", entry_a, installed=installed_a_equal),
            entry_a,
        )
        with self.assertRaisesRegex(ValueError, "Shared source analysis"):
            reuse_or_analyse(self.project, "main.tex", entry_a, installed=installed_b)

        # Each cached entry produces accurate resolution for its own InstalledInputs.
        missing_none = {
            str(item.details["reference"]): item
            for item in entry_none.graph.findings
            if item.rule == "source.missing_dependency"
        }
        self.assertNotIn("externalpkg.sty", entry_none.graph.installed_package_copies)
        self.assertEqual(set(missing_none), {"external_macros", "pkg_only_internal_dep"})
        self.assertNotIn("from the TeX installation", missing_none["external_macros"].message)

        missing_a = [
            item for item in entry_a.graph.findings if item.rule == "source.missing_dependency"
        ]
        self.assertEqual(entry_a.graph.installed_package_copies, {"externalpkg.sty"})
        self.assertEqual(missing_a, [])
        self.assertEqual(
            [
                (ref.basename, ref.installed)
                for ref in entry_a.graph.system_references
                if ref.basename == "external_macros.tex"
            ],
            [("external_macros.tex", "/texlive/texmf-dist/tex/external_macros.tex")],
        )

        missing_b = {
            str(item.details["reference"]): item
            for item in entry_b.graph.findings
            if item.rule == "source.missing_dependency"
        }
        self.assertNotIn("externalpkg.sty", entry_b.graph.installed_package_copies)
        self.assertEqual(set(missing_b), {"external_macros", "pkg_only_internal_dep"})
        self.assertIn("from the TeX installation", missing_b["external_macros"].message)

    def test_installed_inputs_snapshots_caller_dict_and_metadata_vocab_matches(self) -> None:
        from latexprep.core.options.manuscript_check_options import METADATA_FIELD_NAMES
        from latexprep.tex import literal_metadata, manuscript_vocabulary

        self.assertIs(manuscript_vocabulary.METADATA_COMMANDS, literal_metadata.METADATA_COMMANDS)
        self.assertIs(manuscript_vocabulary.ORCID_COMMANDS, literal_metadata.ORCID_COMMANDS)
        self.assertEqual(frozenset(literal_metadata.METADATA_COMMANDS), METADATA_FIELD_NAMES)

        found = {"external_macros.tex": "/texlive/texmf-dist/tex/external_macros.tex"}
        installed = InstalledInputs(asked=frozenset({"external_macros.tex"}), found=found)
        cache = AnalysedSourceCache()
        first = cache.get(self.project, "main.tex", installed=installed)
        found.clear()
        empty = InstalledInputs(asked=frozenset({"external_macros.tex"}), found={})
        self.assertEqual(
            installed.found, {"external_macros.tex": "/texlive/texmf-dist/tex/external_macros.tex"}
        )
        self.assertFalse(first.covers(self.project, "main.tex", installed=empty))


class StandaloneBibliographyInstalledInputsTests(AsyncProjectTestCase):
    """Standalone ``check_bibliography`` threads ``installed_inputs`` without ``ContextVar``."""

    def make_context(
        self, project: Path, work_name: str, installed_inputs: InstalledInputs | None
    ) -> JobContext:
        """Build a ``JobContext`` for a standalone bibliography check on ``project``.

        Args:
            project: The project directory to inspect.
            work_name: Subdirectory name under ``self.root`` for the job's working state.
            installed_inputs: Explicit installation answers to pass to the workflow.

        Returns:
            A configured ``JobContext``.
        """
        settings = Settings()
        work = self.root / work_name
        work.mkdir(parents=True, exist_ok=True)
        return JobContext(
            request=JobRequest(JobCommand.BIBLIOGRAPHY, project, settings),
            settings=settings,
            work=work,
            runner=ToolRunner(),
            budget=ResourceBudget(2, 512),
            emit=lambda _message: None,
            installed_inputs=installed_inputs,
        )

    async def test_check_bibliography_threads_installed_inputs_for_style_macros_tex_and_bib(
        self,
    ) -> None:
        project = self.write_project(
            {
                "main.tex": (
                    "\\documentclass{article}\n"
                    "\\begin{document}\n"
                    "\\input{installed_preamble}\n"
                    "See \\cite{lovelace1843}.\n"
                    "\\bibliographystyle{venue_installed}\n"
                    "\\bibliography{venue_abrv,refs}\n"
                    "\\end{document}\n"
                ),
                "refs.bib": (
                    "@article{lovelace1843,\n"
                    "  author = {Lovelace, Ada},\n"
                    "  title = {Notes on the Analytical Engine},\n"
                    "  journal = venuejournal,\n"
                    "  publisher = venuepub,\n"
                    "  year = {1843},\n"
                    "}\n"
                ),
            }
        )
        installed_tex = self.write("texmf/installed_preamble.tex", "% installed TeX preamble\n")
        installed_bst = self.write(
            "texmf/venue_installed.bst",
            'MACRO {venuejournal} {"Journal of Analytical Engines"}\n',
        )
        installed_bib = self.write(
            "texmf/venue_abrv.bib",
            '@string{venuepub = "Taylor Scientific"}\n',
        )
        installed = InstalledInputs(
            asked=frozenset({"installed_preamble.tex", "venue_installed.bst", "venue_abrv.bib"}),
            found={
                "installed_preamble.tex": str(installed_tex),
                "venue_installed.bst": str(installed_bst),
                "venue_abrv.bib": str(installed_bib),
            },
        )

        context_with = self.make_context(project, "work-with-installed", installed)
        context_without = self.make_context(project, "work-without-installed", None)
        report_with = Report(JobCommand.BIBLIOGRAPHY)
        report_without = Report(JobCommand.BIBLIOGRAPHY)

        # Run both concurrently to prove explicit parameter threading with zero ambient state.
        await asyncio.gather(
            check_bibliography(context_with, report_with),
            check_bibliography(context_without, report_without),
        )

        self.assertEqual(report_with.main, "main.tex")
        self.assertEqual(
            [item for item in report_with.findings if item.rule == "bibliography.undefined_macro"],
            [],
        )
        self.assertEqual(
            [item for item in report_with.findings if item.rule == "source.missing_dependency"],
            [],
        )
        coverage_with = [
            item for item in report_with.findings if item.rule == "bibliography.citation_coverage"
        ]
        self.assertEqual([item.status for item in coverage_with], ["passed"])
        self.assertEqual(report_with.outcome, Outcome.PASSED)

        self.assertEqual(report_without.main, "main.tex")
        undefined_messages = [
            item.message
            for item in report_without.findings
            if item.rule == "bibliography.undefined_macro"
        ]
        self.assertTrue(any("venuejournal" in message for message in undefined_messages))
        self.assertTrue(any("venuepub" in message for message in undefined_messages))
        coverage_without = [
            item
            for item in report_without.findings
            if item.rule == "bibliography.citation_coverage"
        ]
        self.assertEqual([item.status for item in coverage_without], ["inconclusive"])
        raw_uncertainties = coverage_without[0].details.get("uncertainty")
        self.assertIsInstance(raw_uncertainties, list)
        assert isinstance(raw_uncertainties, list)
        uncertainties = [str(entry) for entry in raw_uncertainties]
        self.assertTrue(any("installed_preamble" in entry for entry in uncertainties))
        self.assertTrue(any("venue_abrv" in entry for entry in uncertainties))
        self.assertNotEqual(report_without.outcome, Outcome.PASSED)


if __name__ == "__main__":
    unittest.main()
