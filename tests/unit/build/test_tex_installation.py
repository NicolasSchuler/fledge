r"""Files of the TeX installation: the lookup, and bare ``\input`` names the project lacks.

``\input{glyphtounicode}`` reads a file of TeX Live, not of the project. The job asks the
installation about such names once; the source graph then treats a found name as a
toolchain reference and reports one the installation lacks as missing from both.
"""

from __future__ import annotations

import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from latexprep.build.tex_installation import (
    MAX_INSTALLATION_NAMES,
    InstallationCache,
    ask_installation,
    identical_copies,
    installed_files,
)
from latexprep.checks.bibliography.integrity import check_bibliography_integrity
from latexprep.core.errors import PreparationError, ToolUnavailableError
from latexprep.core.findings import Finding, has_blockers
from latexprep.core.report import RedactedReport
from latexprep.core.resource_budget import ResourceBudget
from latexprep.core.settings import Settings
from latexprep.runtime.command_runner import (
    CommandResult,
    LaunchCapabilities,
    RunOptions,
    RuntimeLimits,
    ToolVersion,
)
from latexprep.tex.analysed_source import AnalysedSource
from latexprep.tex.citation_graph import resource_declarations, selected_bibliography
from latexprep.tex.expanded_document import reachable_sources
from latexprep.tex.source_graph import SourceGraph
from latexprep.tex.source_resolution import (
    InstalledInputs,
    installation_candidates,
    installation_file_names,
    package_code_candidates,
)
from latexprep.transforms.flat_layout import plan_flatten
from latexprep.workflow.job_context import JobCommand, JobRequest
from latexprep.workflow.job_runner import run_job
from tests.support import AsyncProjectTestCase, ProjectTestCase

MAIN = (
    "\\documentclass{article}\n\\input{glyphtounicode}\n\\pdfgentounicode=1\n"
    "\\input{sections/intro}\n\\begin{document}\n\\include{chapter}\nHello.\n\\end{document}\n"
)


class KpsewhichRunner:
    """A runner that answers one kpsewhich lookup with a fixed status and output.

    kpsewhich exits with the number of names it finds no file for (kpathsea 6.4).

    Attributes:
        status: The exit status of the lookup.
        output: The standard output of the lookup.
        calls: The command line of every lookup.
    """

    def __init__(self, status: int, output: str) -> None:
        self.status, self.output = status, output
        self.calls: list[list[str]] = []
        self.limits = RuntimeLimits()
        self.budget: ResourceBudget | None = None
        self.launch_capabilities = LaunchCapabilities()

    def freeze_input(self, source: Path, storage: Path) -> Path:
        """Return ``source`` unchanged; kpsewhich fixtures do not freeze inputs."""
        return source

    async def tool_version(self, argv: list[str], workspace: Path) -> ToolVersion:
        """Return a fixed kpsewhich version."""
        return ToolVersion(("Kpathsea fixture",), "/tools/kpsewhich", tuple(argv[1:]))

    async def run(
        self,
        argv: list[str],
        cwd: Path,
        workspace: Path,
        *,
        readonly_inputs: tuple[Path, ...] = (),
        memory_mb: int | None = None,
        options: RunOptions | None = None,
    ) -> CommandResult:
        """Record the lookup, check that it runs in an empty folder, and answer it."""
        self.calls.append(argv)
        assert cwd == workspace and not list(workspace.iterdir())
        return CommandResult(self.status, self.output, "", resolved_command=argv)


class InstalledFilesTests(unittest.IsolatedAsyncioTestCase):
    """One kpsewhich call for many names, and what its output proves."""

    async def lookup(self, names: list[str], status: int, output: str) -> dict[str, str]:
        """Return what ``installed_files`` finds when kpsewhich answers ``status``/``output``."""
        with tempfile.TemporaryDirectory() as directory:
            runner = KpsewhichRunner(status, output)
            found = await installed_files(names, Path(directory) / "lookup", runner)
            self.assertEqual(runner.calls, [["kpsewhich", *names]])
            return found

    async def test_found_names_are_mapped_by_file_name(self) -> None:
        found = await self.lookup(
            ["glyphtounicode.tex", "missing.tex", "absent.tex"],
            2,
            "/texlive/tex/generic/pdftex/glyphtounicode.tex\n",
        )
        self.assertEqual(
            found, {"glyphtounicode.tex": "/texlive/tex/generic/pdftex/glyphtounicode.tex"}
        )

    async def test_contradictory_or_relative_output_is_ambiguous(self) -> None:
        cases = (
            # Status 0 says that both names were found, but the output names one.
            (["a.tex", "b.tex"], 0, "/texlive/a.tex\n"),
            # Status 2 says that both names are missing, but the output names one.
            (["a.tex", "b.tex"], 2, "/texlive/a.tex\n"),
            (["a.tex"], 0, "relative/a.tex\n"),
            (["a.tex"], 0, "/texlive/one/a.tex\n/texlive/two/a.tex\n"),
        )
        for names, status, output in cases:
            with self.subTest(output=output), self.assertRaises(PreparationError):
                await self.lookup(names, status, output)

    async def test_a_failed_lookup_is_an_unanswered_question(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            runner = KpsewhichRunner(2, "")
            answer = await ask_installation(["a.tex"], Path(directory) / "lookup", runner)
            self.assertEqual(answer, InstalledInputs(frozenset(), {}, answered=False))
            self.assertIsNone(await ask_installation([], Path(directory) / "none", runner))

    async def test_a_missing_kpsewhich_is_an_unanswered_question(self) -> None:
        class MissingKpsewhich(KpsewhichRunner):
            """A runner on a machine without TeX."""

            async def tool_version(self, argv: list[str], workspace: Path) -> ToolVersion:
                """Fail as the runner does for a tool that is not on the search path."""
                raise ToolUnavailableError("Required tool is unavailable: kpsewhich.", "kpsewhich")

        with tempfile.TemporaryDirectory() as directory:
            runner = MissingKpsewhich(0, "")
            answer = await ask_installation(["a.tex"], Path(directory) / "lookup", runner)
        assert answer is not None
        self.assertFalse(answer.answered)
        self.assertEqual(runner.calls, [])

    async def test_at_most_the_bound_is_asked(self) -> None:
        names = [f"n{index}.tex" for index in range(MAX_INSTALLATION_NAMES + 5)]
        with tempfile.TemporaryDirectory() as directory:
            runner = KpsewhichRunner(MAX_INSTALLATION_NAMES, "")
            answer = await ask_installation(names, Path(directory) / "lookup", runner)
        assert answer is not None
        self.assertEqual(len(answer.asked), MAX_INSTALLATION_NAMES)
        self.assertEqual(answer.found, {})


class InstallationNameTests(unittest.TestCase):
    """Only plain bare names are asked about."""

    def test_bibliography_names_get_the_bib_suffix_as_bibtex_reads_them(self) -> None:
        self.assertEqual(installation_file_names("IEEEabrv", "bibliography"), ("IEEEabrv.bib",))
        self.assertEqual(installation_file_names("IEEEabrv.bib", "bibliography"), ("IEEEabrv.bib",))
        # BibTeX appends .bib to any other name, even one with a dot.
        self.assertEqual(installation_file_names("refs.v2", "bibliography"), ("refs.v2.bib",))
        self.assertEqual(installation_file_names("bib/IEEEabrv", "bibliography"), ())

    def test_figure_names_are_asked_with_each_graphics_suffix(self) -> None:
        self.assertEqual(
            installation_file_names("example-image-a", "includegraphics"),
            (
                "example-image-a.pdf",
                "example-image-a.png",
                "example-image-a.jpg",
                "example-image-a.eps",
            ),
        )
        self.assertEqual(
            installation_file_names("example-image.PNG", "includegraphics"), ("example-image.PNG",)
        )

    def test_plain_names_get_the_tex_suffix_and_others_are_refused(self) -> None:
        self.assertEqual(installation_file_names("glyphtounicode"), ("glyphtounicode.tex",))
        self.assertEqual(installation_file_names(" pdfglyphlist.def "), ("pdfglyphlist.def",))
        for refused in ("sections/intro", "../x", "-rf", "a b", "x.", "\\macro", ""):
            with self.subTest(refused=refused):
                self.assertEqual(installation_file_names(refused), ())


class InstallationResolutionTests(ProjectTestCase):
    """How the source graph uses the installation's answer."""

    def setUp(self) -> None:
        super().setUp()
        self.write("main.tex", MAIN)

    def missing(self, installed: InstalledInputs | None = None) -> dict[str, str]:
        """Return the message of each missing-dependency finding, by its reference."""
        graph = SourceGraph.build(self.root, "main.tex", installed=installed)
        return {
            str(item.details["reference"]): item.message
            for item in graph.findings
            if item.rule == "source.missing_dependency"
        }

    def test_only_bare_input_names_that_no_project_file_has_are_candidates(self) -> None:
        self.write("macros.tex", "\\input{shared}\n\\input{glyphtounicode}\n")
        self.write("styles/shared.tex", "% found by the graph's own lookup\n")
        self.assertEqual(installation_candidates(self.root), ["glyphtounicode.tex"])

    def test_without_an_answer_every_missing_input_is_reported(self) -> None:
        missing = self.missing()
        self.assertEqual(set(missing), {"glyphtounicode", "sections/intro", "chapter"})
        self.assertNotIn("TeX installation", missing["glyphtounicode"])

    def test_a_name_the_installation_holds_is_a_toolchain_reference(self) -> None:
        answer = InstalledInputs(
            frozenset({"glyphtounicode.tex"}), {"glyphtounicode.tex": "/texlive/glyphtounicode.tex"}
        )
        self.assertEqual(set(self.missing(answer)), {"sections/intro", "chapter"})
        graph = SourceGraph.build(self.root, "main.tex", installed=answer)
        self.assertIn("glyphtounicode.tex", [item.basename for item in graph.system_references])
        # Without the answer passed explicitly, the input is reported missing again.
        self.assertIn("glyphtounicode", self.missing())

    def test_a_name_the_installation_lacks_is_missing_from_both(self) -> None:
        message = self.missing(InstalledInputs(frozenset({"glyphtounicode.tex"}), {}))[
            "glyphtounicode"
        ]
        self.assertIn("neither the project nor the TeX installation has such a file", message)


class UnansweredInstallationTests(ProjectTestCase):
    r"""Without TeX on the search path, the installation cannot say which files it holds.

    A bare name that the installation may hold is then not a confirmed missing file, while a
    name with a directory and a chapter of ``\include``, which only the project can hold, are.
    """

    def setUp(self) -> None:
        super().setUp()
        figures = "\\includegraphics{example-image-a}\n\\includegraphics{figs/plot}"
        self.write("main.tex", MAIN.replace("Hello.", figures))

    def findings(self) -> dict[str, Finding]:
        """Return the missing-dependency finding of each reference, without an answer."""
        graph = SourceGraph.build(
            self.root, "main.tex", installed=InstalledInputs(frozenset(), {}, answered=False)
        )
        return {
            str(item.details["reference"]): item
            for item in graph.findings
            if item.rule == "source.missing_dependency"
        }

    def test_a_bare_name_the_installation_may_hold_is_not_confirmed_missing(self) -> None:
        found = self.findings()
        for name in ("glyphtounicode", "example-image-a"):
            with self.subTest(name=name):
                item = found[name]
                self.assertEqual((item.status, item.severity), ("inconclusive", "warning"))
                self.assertIn("Fledge could not ask the TeX installation", item.message)

    def test_a_name_with_a_directory_or_only_the_project_could_hold_is_still_missing(
        self,
    ) -> None:
        found = self.findings()
        for name in ("sections/intro", "chapter", "figs/plot"):
            with self.subTest(name=name):
                self.assertEqual((found[name].status, found[name].severity), ("failed", "error"))
                self.assertNotIn("TeX installation", found[name].message)


class InspectWithoutTexTests(AsyncProjectTestCase):
    """``inspect`` on a machine without TeX, whose ``kpsewhich`` cannot be found."""

    async def inspect(self, body: str) -> RedactedReport:
        """Return the report of ``inspect`` on a document with ``body``, without kpsewhich."""
        self.write(
            "main.tex",
            "\\documentclass{article}\n\\usepackage{graphicx}\n\\begin{document}\n"
            + body
            + "\n\\end{document}\n",
        )
        real_which = shutil.which

        def without_kpsewhich(
            name: str, mode: int = os.F_OK | os.X_OK, path: str | None = None
        ) -> str | None:
            return None if name == "kpsewhich" else real_which(name, mode=mode, path=path)

        with patch("latexprep.runtime.toolchain.shutil.which", side_effect=without_kpsewhich):
            return await run_job(
                JobRequest(JobCommand.INSPECT, self.root, Settings(main="main.tex"))
            )

    async def test_a_figure_the_installation_may_hold_is_an_advisory(self) -> None:
        report = await self.inspect("\\includegraphics{example-image-a}")
        [item] = [item for item in report.findings if item.code == "TEX005"]
        self.assertEqual((item.status, item.severity), ("inconclusive", "warning"))
        self.assertEqual(report.outcome, "passed_with_advisories")

    async def test_a_figure_missing_from_the_project_folder_still_blocks(self) -> None:
        report = await self.inspect(
            "\\includegraphics{example-image-a}\n\\includegraphics{figures/plot}"
        )
        statuses = {item.status for item in report.findings if item.code == "TEX005"}
        self.assertIn("failed", statuses)
        self.assertEqual(report.outcome, "blocked")


IEEE_MAIN = (
    "\\documentclass{article}\n\\begin{document}\nText~\\cite{a}.\n"
    "\\bibliographystyle{IEEEtran}\n\\bibliography{IEEEabrv, references}\n\\end{document}\n"
)
# The installed IEEEabrv.bib is Latin-1: BibTeX reads bytes, so the file is read anyway.
IEEE_ABBREVIATIONS = (
    b"% Nicol\xe1s Barabino and others\n"
    b'@STRING{IEEE_J_SE = "{IEEE} Trans. Softw. Eng."}\n'
    b"@string ( IEEE_O_CSE = {Comput. Sci. Eng.} )\n"
)


class InstalledBibliographyTests(ProjectTestCase):
    r"""``\bibliography{IEEEabrv}`` reads IEEE's abbreviations from the TeX installation."""

    def setUp(self) -> None:
        super().setUp()
        self.write("main.tex", IEEE_MAIN)
        self.write(
            "references.bib",
            "@article{a, title = {T}, author = {A. B}, journal = IEEE_J_SE, year = 2020}\n"
            "@article{b, title = {U}, author = {C. D}, journal = IEEE_J_TSE_X, year = 2020}\n",
        )
        installation = tempfile.TemporaryDirectory()
        self.addCleanup(installation.cleanup)
        self.installed = Path(installation.name) / "IEEEabrv.bib"
        self.installed.write_bytes(IEEE_ABBREVIATIONS)
        self.answer = InstalledInputs(
            frozenset({"IEEEabrv.bib"}), {"IEEEabrv.bib": str(self.installed)}
        )

    def test_each_name_of_a_bibliography_list_is_a_candidate(self) -> None:
        self.assertEqual(installation_candidates(self.root), ["IEEEabrv.bib", "IEEEtran.bst"])

    def test_an_installed_bibliography_is_resolved_and_not_a_project_resource(self) -> None:
        analysed = AnalysedSource(self.root, "main.tex", installed=self.answer)
        graph = analysed.graph
        selection = selected_bibliography(self.root, "main.tex", analysed=analysed)
        self.assertNotIn("source.missing_dependency", [item.rule for item in graph.findings])
        resources, reasons = resource_declarations(graph, reachable_sources(graph))
        self.assertEqual((resources, reasons), ({"references.bib"}, []))
        self.assertEqual(selection.installed, (str(self.installed),))

    def test_its_string_macros_are_defined_and_others_still_reported(self) -> None:
        findings = check_bibliography_integrity(self.root, "main.tex", installed=self.answer)
        undefined = [
            item.message for item in findings if item.rule == "bibliography.undefined_macro"
        ]
        self.assertEqual(len(undefined), 1)
        self.assertIn("IEEE_J_TSE_X", undefined[0])
        self.assertNotIn("bibliography.unreadable", [item.rule for item in findings])

    def test_an_installed_file_with_entries_leaves_citation_coverage_open(self) -> None:
        # IEEEexample.bib in TeX Live holds entries, which are not inspected.
        self.installed.write_bytes(IEEE_ABBREVIATIONS + b"@article{article-minimal, title={T}}\n")
        graph = SourceGraph.build(self.root, "main.tex", installed=self.answer)
        _, reasons = resource_declarations(graph, reachable_sources(graph))
        self.assertEqual(len(reasons), 1)
        self.assertIn("IEEEabrv.bib from the TeX installation holds entries", reasons[0])

    def test_figure_names_are_asked_after_input_and_bibliography_names(self) -> None:
        figures = "".join(f"\\includegraphics{{fig{index}}}\n" for index in range(20))
        self.write("main.tex", figures + IEEE_MAIN)
        names = installation_candidates(self.root)
        self.assertEqual(names[0], "IEEEabrv.bib")
        self.assertEqual(names[-1], "IEEEtran.bst")
        self.assertEqual(len(names), 1 + 20 * 4 + 1)

    def test_an_unreadable_installed_file_leaves_its_macros_uncertain(self) -> None:
        self.installed.unlink()
        findings = check_bibliography_integrity(self.root, "main.tex", installed=self.answer)
        undefined = [item for item in findings if item.rule == "bibliography.undefined_macro"]
        self.assertEqual({item.status for item in undefined}, {"inconclusive"})
        self.assertIn(
            "the bibliography style 'IEEEtran' or file 'IEEEabrv.bib' may define it",
            undefined[0].message,
        )


VENUE_CLASS = (
    "\\NeedsTeXFormat{LaTeX2e}\\ProvidesClass{venue}\n\\LoadClass{article}\n"
    "\\IfFileExists{venue.cfg}{\\input{venue.cfg}}{}\n\\catcode`\\@=11\n"
)


class InstalledCopyTests(ProjectTestCase):
    """A bundled class identical to the installation's copy is analysed as the installed one."""

    def setUp(self) -> None:
        super().setUp()
        self.write(
            "main.tex", "\\documentclass{venue}\n\\begin{document}\nText.\n\\end{document}\n"
        )
        self.write("venue.cls", VENUE_CLASS)
        installation = tempfile.TemporaryDirectory()
        self.addCleanup(installation.cleanup)
        self.installed = Path(installation.name) / "venue.cls"

    def test_only_byte_identical_copies_count(self) -> None:
        packages = package_code_candidates(self.root)
        self.assertEqual(packages, {"venue.cls": ["venue.cls"]})
        self.installed.write_text(VENUE_CLASS)
        found = {"venue.cls": str(self.installed)}
        self.assertEqual(identical_copies(self.root, packages, found), frozenset({"venue.cls"}))
        self.installed.write_text(VENUE_CLASS + "% a local change\n")
        self.assertEqual(identical_copies(self.root, packages, found), frozenset())
        self.assertEqual(identical_copies(self.root, packages, {}), frozenset())

    def test_an_identical_copy_is_a_dependency_but_not_walked(self) -> None:
        walked = SourceGraph.build(self.root, "main.tex")
        self.assertIn("venue.cls", reachable_sources(walked))
        self.assertTrue(any(item.path == "venue.cls" for item in walked.findings))
        answer = InstalledInputs(
            frozenset({"venue.cls"}),
            {"venue.cls": "/texlive/venue.cls"},
            identical=frozenset({"venue.cls"}),
        )
        graph = SourceGraph.build(self.root, "main.tex", installed=answer)
        self.assertIn("venue.cls", graph.dependencies)
        self.assertNotIn("venue.cls", reachable_sources(graph))
        self.assertEqual([item for item in graph.findings if item.path == "venue.cls"], [])

    def test_flat_layout_keeps_a_resolved_identical_copy_at_its_original_path(self) -> None:
        self.installed.write_text(VENUE_CLASS)
        found = {"venue.cls": str(self.installed)}
        identical = identical_copies(self.root, package_code_candidates(self.root), found)
        plan = plan_flatten(
            self.root,
            "main.tex",
            installed=InstalledInputs(frozenset(found), found, identical=identical),
        )
        self.assertFalse(has_blockers(plan.findings), plan.findings)
        self.assertEqual(plan.mapping["venue.cls"], "venue.cls")
        self.assertNotIn("venue.cls", plan.contents)

    def test_flat_layout_checks_unresolved_or_relocated_vendor_copies(self) -> None:
        self.write("templates/venue.cls", VENUE_CLASS)
        self.write("main.tex", "\\documentclass{templates/venue}\n")
        found = {"venue.cls": str(self.installed)}
        self.installed.write_text(VENUE_CLASS)
        identical = identical_copies(self.root, package_code_candidates(self.root), found)
        plan = plan_flatten(
            self.root,
            "main.tex",
            installed=InstalledInputs(frozenset(found), found, identical=identical),
        )
        self.assertEqual(
            {item.path for item in plan.findings if item.code == "PKG008"},
            {"venue.cls", "templates/venue.cls"},
        )

    def test_select_package_inputs_uses_confirmed_installed_inputs(self) -> None:
        from latexprep.workflow.package_inputs import InputEvidence, select_package_inputs

        self.write(
            "main.tex",
            "\\documentclass{article}\n\\input{glyphtounicode}\n"
            "\\begin{document}\nText.\n\\end{document}\n",
        )
        installed = InstalledInputs(
            frozenset({"glyphtounicode.tex"}),
            {"glyphtounicode.tex": "/texlive/texmf-dist/tex/generic/glyphtounicode.tex"},
        )
        with tempfile.TemporaryDirectory() as out_dir:
            destination = Path(out_dir) / "selected-out"
            result = select_package_inputs(
                self.root,
                destination,
                "main.tex",
                InputEvidence(observed=frozenset({"main.tex"}), explicit=frozenset()),
                installed=installed,
            )
        inconclusive = [
            item
            for item in result.findings
            if item.rule == "package.dependencies" and item.status == "inconclusive"
        ]
        self.assertEqual(inconclusive, [])


class InstallationCacheTests(unittest.IsolatedAsyncioTestCase):
    """Session-level caching of positive and negative TeX installation lookups."""

    async def test_caches_positive_and_negative_answers_and_fetches_only_new_names(self) -> None:
        calls: list[list[str]] = []

        async def lookup(names, _work, _runner):
            asked = list(names)
            calls.append(asked)
            found = {name: f"/texlive/{name}" for name in asked if name in {"a.tex", "c.tex"}}
            return InstalledInputs(frozenset(asked), found)

        cache = InstallationCache(lookup=lookup)
        runner = KpsewhichRunner(0, "")
        with tempfile.TemporaryDirectory() as directory:
            work = Path(directory)
            first = await cache(["a.tex", "missing.tex"], work, runner)
            second = await cache(["a.tex", "missing.tex"], work, runner)
            third = await cache(["a.tex", "missing.tex", "c.tex"], work, runner)
        assert first is not None and second is not None and third is not None
        self.assertEqual(first.found, {"a.tex": "/texlive/a.tex"})
        self.assertEqual(second, first)
        self.assertEqual(third.found, {"a.tex": "/texlive/a.tex", "c.tex": "/texlive/c.tex"})
        self.assertEqual(calls, [["a.tex", "missing.tex"], ["c.tex"]])

    async def test_unanswered_lookups_are_not_cached_and_entries_expire_and_evict(self) -> None:
        now = [100.0]
        calls: list[list[str]] = []
        fail_next = [True]

        async def lookup(names, _work, _runner):
            asked = list(names)
            calls.append(asked)
            if fail_next[0]:
                return InstalledInputs(frozenset(), {}, answered=False)
            return InstalledInputs(frozenset(asked), {name: f"/texlive/{name}" for name in asked})

        cache = InstallationCache(
            max_entries=2, ttl_seconds=10.0, lookup=lookup, clock=lambda: now[0]
        )
        runner = KpsewhichRunner(0, "")
        with tempfile.TemporaryDirectory() as directory:
            work = Path(directory)
            failed = await cache(["a.tex"], work, runner)
            assert failed is not None
            self.assertFalse(failed.answered)
            fail_next[0] = False
            ok = await cache(["a.tex"], work, runner)
            assert ok is not None
            self.assertTrue(ok.answered)
            # Eviction: adding b.tex and c.tex pushes a.tex out (max_entries=2).
            await cache(["b.tex", "c.tex"], work, runner)
            await cache(["a.tex"], work, runner)
            # Expiry: advancing past ttl_seconds forces a refresh of a.tex.
            now[0] += 15.0
            await cache(["a.tex"], work, runner)
        self.assertEqual(calls, [["a.tex"], ["a.tex"], ["b.tex", "c.tex"], ["a.tex"], ["a.tex"]])

    async def test_cache_handles_empty_names_clear_none_lookup_partial_asked_and_cap(self) -> None:
        calls: list[list[str]] = []
        mode = ["normal"]

        async def lookup(names, _work, _runner):
            asked = list(names)
            calls.append(asked)
            if mode[0] == "none":
                return None
            if mode[0] == "partial":
                subset = frozenset(asked[:1])
                return InstalledInputs(subset, {name: f"/texlive/{name}" for name in subset})
            return InstalledInputs(
                frozenset(asked), {name: f"/texlive/{name}" for name in asked if name == "a.tex"}
            )

        cache = InstallationCache(lookup=lookup)
        runner = KpsewhichRunner(0, "")
        with tempfile.TemporaryDirectory() as directory:
            work = Path(directory)
            self.assertIsNone(await cache([], work, runner))
            first = await cache(["a.tex"], work, runner)
            assert first is not None
            # Underlying lookup returning None must not claim uncached names were asked.
            mode[0] = "none"
            only_cached = await cache(["a.tex", "b.tex"], work, runner)
            assert only_cached is not None
            self.assertEqual(only_cached.asked, frozenset({"a.tex"}))
            self.assertEqual(only_cached.found, {"a.tex": "/texlive/a.tex"})
            self.assertIsNone(await cache(["b.tex"], work, runner))
            # Partial fresh.asked must preserve exact asked names.
            mode[0] = "partial"
            partial = await cache(["a.tex", "b.tex", "c.tex"], work, runner)
            assert partial is not None
            self.assertEqual(partial.asked, frozenset({"a.tex", "b.tex"}))
            self.assertEqual(partial.found, {"a.tex": "/texlive/a.tex", "b.tex": "/texlive/b.tex"})
            # clear() discards cached entries so a.tex is queried again.
            mode[0] = "normal"
            cache.clear()
            refetched = await cache(["a.tex"], work, runner)
            assert refetched is not None
            self.assertEqual(refetched.found, {"a.tex": "/texlive/a.tex"})
            # Exceeding MAX_INSTALLATION_NAMES logs a warning and caps the lookup.
            many = [f"f{index}.tex" for index in range(MAX_INSTALLATION_NAMES + 3)]
            with self.assertLogs("latexprep.build.tex_installation", level="WARNING") as logged:
                capped = await cache(many, work, runner)
            assert capped is not None
            self.assertEqual(len(capped.asked), MAX_INSTALLATION_NAMES)
            self.assertIn("the rest are reported missing", logged.output[0])
        self.assertEqual(calls[0], ["a.tex"])
        self.assertEqual(calls[4], ["a.tex"])


if __name__ == "__main__":
    unittest.main()
