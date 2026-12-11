"""Opt-in live checks of hostile and structured source projects.

Hostile constructs (a shell-escape command, an absolute input, an absolute write) must
neither run nor reach outside the project. Projects that use ``import`` and ``subimport``,
``subfiles``, and local classes, styles and bibliography styles in subdirectories are
built and flattened with real TeX, where the controlled flattening tests check only the
plan. An EPS figure shows how a build that needs shell escape fails.
"""

from __future__ import annotations

import re
import shutil
import unittest
import zipfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any, NamedTuple

from latexprep.checks.submission.bbl_checks import BblOptions
from latexprep.core.findings import Finding
from latexprep.core.options.submission_options import SubmissionOptions
from latexprep.core.report import Outcome, RedactedReport, Report
from latexprep.workflow.job_context import JobCommand, JobRequest
from latexprep.workflow.job_runner import run_job
from tests.live_support import AsyncLiveProjectTestCase, live_settings, pdf_text, png_bytes
from tests.support import live_test, write_project

SHELL_ESCAPE_PREFLIGHT = SubmissionOptions(check_shell_escape=True)
# How to install a package that BasicTeX and Ubuntu's base TeX Live packages lack.
LATEX_EXTRA = "install the TeX Live package {0} (tlmgr install {0}; texlive-latex-extra on Ubuntu)"
# Typesets the shell-escape state that pdfTeX itself reports (0 means disabled).
SHELL_ESCAPE_PROBE = "\\ifnum\\pdfshellescape=0 ShellEscapeOff\\else ShellEscapeOn\\fi"
# In the log of an EPS build: TeX refusing the epstopdf conversion command while shell escape
# is disabled (TeX Live names the restricted repstopdf), and pdftex.def's error for the
# converted PDF that was therefore never written.
EPSTOPDF_REFUSED = re.compile(r"runsystem\(r?epstopdf [^\n]*\)\.\.\.disabled")
CONVERTED_EPS_MISSING = re.compile(r"File `[^'\n]*-eps-converted-to\.pdf' not found")
# A paper with an index, and a stale index from an earlier local build beside it.
INDEXED_MAIN = r"""\documentclass{article}
\usepackage{makeidx}
\makeindex
\begin{document}
Gradient descent\index{gradient descent} minimises a loss\index{loss function}.
\printindex
\end{document}
"""
STALE_INDEX = r"""\begin{theindex}
  \item stale entry, 9
\end{theindex}
"""


def _document(body: str, preamble: str = "") -> str:
    r"""Return the source of an ``article`` document that typesets ``body``.

    Args:
        body: The text between ``\begin{document}`` and ``\end{document}``.
        preamble: The text after ``\documentclass{article}``, before the document begins.

    Returns:
        The document source, ending with a newline.
    """
    return (
        "\\documentclass{article}\n"
        + preamble
        + "\\begin{document}\n"
        + body
        + "\n\\end{document}\n"
    )


# A hand-written EPS figure: a filled 20 x 20 pt square.
EPS_FIGURE = (
    "%!PS-Adobe-3.0 EPSF-3.0\n"
    "%%BoundingBox: 0 0 20 20\n"
    "%%EndComments\n"
    "0 0 1 setrgbcolor\n"
    "newpath 0 0 moveto 20 0 lineto 20 20 lineto 0 20 lineto closepath fill\n"
    "%%EOF\n"
)

IMPORT_PROJECT = {
    "main.tex": _document("\\import{sections/}{intro}", "\\usepackage{import}\n"),
    "sections/intro.tex": "Introduction.\n\\subimport{sub/}{detail}\n",
    "sections/sub/detail.tex": "Detail text.\n",
}

SUBFILES_MAIN = _document("\\subfile{sections/intro}", "\\usepackage{subfiles}\n")
SUBFILE = (
    "\\documentclass[../main.tex]{subfiles}\n"
    "\\begin{document}\nIntroduction text.\n\\end{document}\n"
)

STYLED_MAIN = r"""\documentclass{styles/journal}
\usepackage{styles/macros}
\graphicspath{{figures/}}
\begin{document}
Published in \journalname.
\includegraphics[width=1cm]{plot}
\include{chapters/one}
See \cite{knuth1984}.
\bibliographystyle{styles/custom}
\bibliography{refs}
\end{document}
"""
JOURNAL_CLASS = (
    "\\NeedsTeXFormat{LaTeX2e}\n\\ProvidesClass{journal}\n"
    "\\LoadClass{article}\n\\RequirePackage{graphicx}\n"
)
MACROS_PACKAGE = (
    "\\NeedsTeXFormat{LaTeX2e}\n\\ProvidesPackage{macros}\n"
    "\\newcommand{\\journalname}{the Journal of Examples}\n"
)
BIBLIOGRAPHY = """@book{knuth1984,
  author = {Donald E. Knuth},
  title = {The {TeXbook}},
  year = {1984},
  publisher = {Addison-Wesley}
}
"""
# The flat names of the styled project's files, and the commands that must name them.
STYLED_FLAT_NAMES = [
    "custom.bst",
    "journal.cls",
    "macros.sty",
    "main.tex",
    "one.tex",
    "plot.png",
    "refs.bib",
]
STYLED_FLAT_COMMANDS = (
    "\\documentclass{journal}",
    "\\usepackage{macros}",
    "\\includegraphics[width=1cm]{plot",
    "\\include{one}",
    "\\bibliographystyle{custom}",
    "\\bibliography{refs}",
)


class Prepared(NamedTuple):
    """One preparation: its report, the input and output folders and the input's bytes.

    Attributes:
        report: The report of the ``prepare`` job.
        source: The project folder the job read.
        output: The folder the job prepared the project into.
        originals: The project's files before the job, as :func:`_snapshot` records them.
    """

    report: RedactedReport
    source: Path
    output: Path
    originals: dict[str, bytes]


def _snapshot(root: Path) -> dict[str, bytes]:
    """Read every file under ``root``.

    Returns:
        The bytes of each file, keyed by its POSIX path relative to ``root``.
    """
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in root.rglob("*")
        if path.is_file()
    }


def _archive(output: Path) -> dict[str, bytes]:
    """Read every entry of the published ZIP.

    Args:
        output: The folder that holds ``submission.zip``.

    Returns:
        The content of each entry by name; a directory entry has empty content.
    """
    with zipfile.ZipFile(output / "submission.zip") as archive:
        return {name: archive.read(name) for name in archive.namelist()}


def _with_code(report: Report | RedactedReport, code: str) -> list[Finding]:
    """Select the findings of ``report`` whose code is ``code``.

    Args:
        report: The report to search.
        code: The code the findings must have.

    Returns:
        The matching findings, in report order.
    """
    return [item for item in report.findings if item.code == code]


def _with_rule(report: Report | RedactedReport, rule: str) -> list[Finding]:
    """Select the findings of ``report`` whose rule is ``rule``.

    Args:
        report: The report to search.
        rule: The rule the findings must have.

    Returns:
        The matching findings, in report order.
    """
    return [item for item in report.findings if item.rule == rule]


def _results(findings: list[Finding]) -> set[tuple[str, str, str | None]]:
    """Collect the distinct (severity, status, path) of ``findings``.

    Returns:
        The distinct (severity, status, path) tuples; empty when there are no findings.
    """
    return {(item.severity, item.status, item.path) for item in findings}


@live_test("Set FLEDGE_RUN_INTEGRATION=1 for live TeX checks of hostile and structured sources")
class LiveSourceProjectTests(AsyncLiveProjectTestCase):
    """Live TeX preparations of hostile constructs, structured sources and an EPS figure."""

    async def prepare_files(
        self, name: str, files: Mapping[str, str | bytes], **options: Any
    ) -> Prepared:
        """Write ``files`` as the project ``name`` and prepare it into a new folder.

        Args:
            name: The project's folder under the base folder; the output folder is
                ``<name>-prepared`` beside it.
            files: The project's files by relative path, as text or bytes.
            **options: Further settings for :func:`live_settings`.

        Returns:
            The report, both folders and the project's files before the job.
        """
        source = write_project(self.base / name, files)
        originals = _snapshot(source)
        output = self.base / f"{name}-prepared"
        report = await self.prepare(
            source, live_settings(**options), f"{name}-prepared", expect=None
        )
        return Prepared(report, source, output, originals)

    def assert_unchanged(self, prepared: Prepared) -> None:
        """Assert that the project is byte for byte what it was before the job."""
        self.assertEqual(_snapshot(prepared.source), prepared.originals)

    def assert_published(self, prepared: Prepared) -> dict[str, bytes]:
        """Assert a passing outcome and read the published ZIP.

        A failure message lists the blocking findings.

        Returns:
            The content of each entry of the published ZIP by name.
        """
        self.assert_outcome(prepared.report)
        return _archive(prepared.output)

    def assert_blocked(self, prepared: Prepared) -> None:
        """Assert the blocked outcome, which publishes nothing.

        See docs/workflow.md, step "Write the output": the report has no artifacts and the output
        folder does not exist.
        """
        self.assert_outcome(prepared.report, Outcome.BLOCKED)
        self.assertEqual(prepared.report.artifacts, {})
        self.assertFalse(prepared.output.exists())

    def assert_rendering_unchanged(self, report: Report | RedactedReport) -> None:
        """Assert that there is a CMP003 comparison of rendered pages and every one passed."""
        self.assertEqual({item.status for item in _with_code(report, "CMP003")}, {"passed"})

    async def test_shell_escape_command_is_flagged_and_never_runs(self) -> None:
        """Check that PRV006 flags a literal write18, shell escape is off and nothing is written.

        Documented claims: PRV006 is an optional advisory preflight for literal write18
        (docs/checks.md), and the build runs in a sandbox with shell escape disabled
        (docs/workflow.md, step "Baseline build"). The document typesets pdfTeX's own
        shell-escape state into the published PDF, which shows that shell escape was off;
        the absent marker is the sandbox check: nothing wrote outside the workspace.
        Observed outcome: passed_with_advisories. TeX skips the disabled command, so the
        build succeeds, and PRV006 is a warning.
        """
        if shutil.which("pdftotext") is None:
            self.skipTest("pdftotext (Poppler) is not on PATH to read the typeset shell escape")
        marker = self.base / "shell-escape-marker"
        body = f"\\immediate\\write18{{touch {marker}}}\n{SHELL_ESCAPE_PROBE}"
        prepared = await self.prepare_files(
            "shell-escape",
            {"main.tex": _document(body)},
            submission_checks=SHELL_ESCAPE_PREFLIGHT,
        )
        self.assertFalse(marker.exists())
        self.assert_unchanged(prepared)
        report = prepared.report
        self.assert_outcome(report, Outcome.PASSED_WITH_ADVISORIES)
        text = pdf_text(prepared.output / "manuscript.pdf", normalization="NFKC")
        self.assertIn("ShellEscapeOff", text)
        self.assertNotIn("ShellEscapeOn", text)
        preflight = _with_code(report, "PRV006")
        self.assertEqual(
            {(item.severity, item.status) for item in preflight}, {("warning", "failed")}
        )
        named: set[str] = set()
        for item in preflight:
            matches = item.details["matches"]
            assert isinstance(matches, list)
            named.update(match["path"] for match in matches)
        self.assertEqual(named, {"main.tex"})

    async def test_an_input_of_the_tex_installation_is_not_a_missing_dependency(self) -> None:
        r"""Check that ``\input{glyphtounicode}`` from TeX Live is no TEX005 error.

        Documented claim: a bare ``\input`` name that the project lacks is looked up in the
        TeX installation before it is reported missing (docs/checks.md, TEX005). A name the
        installation lacks too is still an error.
        """
        self.require_tools("kpsewhich")
        prepared = await self.prepare_files(
            "installation-input",
            {"main.tex": _document("Text.", "\\input{glyphtounicode}\n\\pdfgentounicode=1\n")},
        )
        self.assertEqual(_with_code(prepared.report, "TEX005"), [])
        self.assert_published(prepared)
        missing = await self.prepare_files(
            "installation-missing",
            {"main.tex": _document("Text.", "\\input{fledge-no-such-input}\n")},
        )
        self.assert_blocked(missing)
        [error] = _with_code(missing.report, "TEX005")
        self.assertIn("and from the TeX installation", error.message)

    async def test_a_bibliography_of_the_tex_installation_is_not_a_missing_dependency(
        self,
    ) -> None:
        r"""Check that ``\bibliography{IEEEabrv,refs}`` with IEEE's TeX Live file prepares.

        Documented claim: a bare ``\bibliography`` name that the project lacks is looked up
        in the TeX installation before it is reported missing (docs/checks.md, TEX005); its
        ``@string`` abbreviations count as defined and the file is not shipped.
        """
        self.require_tools("kpsewhich", "bibtex")
        body = "Text~\\cite{key}.\n\\bibliographystyle{IEEEtran}\n\\bibliography{IEEEabrv,refs}"
        bib = "@article{key, author = {A. Author}, title = {T}, journal = IEEE_J_SE, year = 2020}\n"
        prepared = await self.prepare_files(
            "installation-bibliography", {"main.tex": _document(body), "refs.bib": bib}
        )
        for code in ("TEX005", "BIB003", "BIB008"):
            with self.subTest(code=code):
                self.assertEqual(_with_code(prepared.report, code), [])
        self.assert_published(prepared)
        self.assertFalse((prepared.output / "sources" / "IEEEabrv.bib").exists())

    async def test_a_figure_of_the_tex_installation_is_not_a_missing_dependency(self) -> None:
        r"""Check that elsarticle's ``\includegraphics{example-image-a}`` prepares.

        Documented claim: a bare figure name that the project lacks is looked up in the TeX
        installation, as mwe's sample figures are found by TeX (docs/checks.md, TEX005).
        """
        self.require_tools("kpsewhich")
        prepared = await self.prepare_files(
            "installation-figure",
            {
                "main.tex": _document(
                    "\\includegraphics{example-image-a}", "\\usepackage{graphicx}\n"
                )
            },
        )
        self.assertEqual(_with_code(prepared.report, "TEX005"), [])
        self.assert_published(prepared)

    async def test_a_shipped_bbl_stands_in_for_a_missing_bibliography_database(self) -> None:
        r"""Check that an upload with ``main.bbl`` and no ``refs.bib`` prepares and ships the bbl.

        Documented claim: a ``.bbl`` that the build reads without regenerating it, because
        no ``.bib`` file exists, is an ordinary input and always ships
        (docs/packaging.md, "Should you ship the .bbl?"), so the missing database is not a
        missing dependency (docs/checks.md, TEX005). Without the ``.bbl`` it still is.
        """
        self.require_tools("bibtex")
        body = "Text~\\cite{k1}.\n\\bibliographystyle{plain}\n\\bibliography{refs}"
        built = (
            "\\begin{thebibliography}{1}\n\\bibitem{k1} A.~Author. \\newblock Shipped title.\n"
            "\\end{thebibliography}\n"
        )
        prepared = await self.prepare_files(
            "shipped-bbl", {"main.tex": _document(body), "main.bbl": built}
        )
        self.assertEqual(
            {item.status for item in _with_code(prepared.report, "TEX005")}, {"passed"}
        )
        archive = self.assert_published(prepared)
        self.assertIn("main.bbl", archive)
        self.assertIn("Shipped title", pdf_text(prepared.output / "manuscript.pdf"))
        missing = await self.prepare_files("no-bbl", {"main.tex": _document(body)})
        self.assert_blocked(missing)
        self.assertEqual(
            _results(_with_code(missing.report, "TEX005")), {("error", "failed", "main.tex")}
        )

    async def test_a_figure_in_unused_code_of_a_bundled_class_does_not_block(self) -> None:
        r"""Check that a missing figure in a macro of a bundled class blocks only when it runs.

        Documented claim: a missing file named in a macro definition, option code or
        conditional of a project class is an inconclusive warning, because that code may
        never run; one the class always runs is a missing dependency (docs/checks.md,
        TEX005). The build agrees: the unused macro's figure is never read.
        """
        venue = (
            "\\NeedsTeXFormat{LaTeX2e}\\ProvidesClass{venue}\n\\LoadClass{article}\n"
            "\\RequirePackage{graphicx}\n"
            "\\def\\venue@logobox{\\setbox0=\\hbox{\\includegraphics{venue-logo}}}\n"
        )
        prepared = await self.prepare_files(
            "class-macro-figure",
            {"main.tex": _document("Text.").replace("{article}", "{venue}"), "venue.cls": venue},
        )
        self.assertEqual(
            _results(_with_code(prepared.report, "TEX005")),
            {("warning", "inconclusive", "venue.cls")},
        )
        self.assert_published(prepared)
        always = venue + "\\AtBeginDocument{\\includegraphics{venue-logo}}\n"
        running = await self.prepare_files(
            "class-running-figure",
            {"main.tex": _document("Text.").replace("{article}", "{venue}"), "venue.cls": always},
        )
        self.assert_blocked(running)
        self.assertIn(
            ("error", "failed", "venue.cls"), _results(_with_code(running.report, "TEX005"))
        )

    async def test_absolute_input_outside_the_project_blocks(self) -> None:
        """Check that TEX006 blocks the job for a literal absolute input outside the project.

        Documented claims: TEX006 rejects absolute and escaping literal references and is
        mandatory (docs/checks.md, docs/check-backlog.md); a blocked run publishes nothing
        (docs/workflow.md, step "Write the output").
        """
        prepared = await self.prepare_files(
            "absolute-input",
            {"main.tex": _document("\\input{/etc/hosts}\nText.")},
            submission_checks=SHELL_ESCAPE_PREFLIGHT,
        )
        self.assert_unchanged(prepared)
        self.assert_blocked(prepared)
        external = _with_code(prepared.report, "TEX006")
        self.assertEqual(_results(external), {("error", "failed", "main.tex")})

    async def test_absolute_write_outside_the_workspace_is_refused(self) -> None:
        """Check that a TeX write to an absolute path outside the build workspace never happens.

        Documented claim: the build runs in a sandbox, with no unsandboxed fallback
        (docs/workflow.md, docs/limitations.md). Fledge's tool environment also sets TeX's
        openout_any=p, which refuses absolute output paths. Observed: TeX refuses the file
        ("I can't write on file" in the log tail of build.failed) and stops, so the
        baseline build fails with BLD009 and build.failed, and the job is blocked.
        """
        target = self.base / "absolute-write.txt"
        body = (
            "\\newwrite\\out\n"
            f"\\immediate\\openout\\out={target}\n"
            "\\immediate\\write\\out{x}\n"
            "\\immediate\\closeout\\out\nText."
        )
        prepared = await self.prepare_files(
            "absolute-write",
            {"main.tex": _document(body)},
            submission_checks=SHELL_ESCAPE_PREFLIGHT,
        )
        self.assertFalse(target.exists())
        self.assert_unchanged(prepared)
        self.assert_blocked(prepared)
        report = prepared.report
        self.assertIn("failed", {item.status for item in _with_code(report, "BLD009")})
        logs = [
            str(item.details.get("log_tail", "")) for item in _with_rule(report, "build.failed")
        ]
        refusal = re.compile(rf"I can't write on file `[^'\n]*{re.escape(target.name)}'")
        self.assertTrue(any(refusal.search(log) for log in logs), logs)

    async def test_import_and_subimport_flatten_to_top_level_names(self) -> None:
        """Check that flat layout rewrites literal import and subimport paths and renders the same.

        Documented claims: flattening supports literal import/subimport
        (docs/limitations.md, "LaTeX that Fledge reads"), and the prepared PDF must
        match the baseline's rendered pages (CMP003, docs/checks.md).
        """
        self.installed_tex_file("import.sty", LATEX_EXTRA.format("import"))
        prepared = await self.prepare_files("import", IMPORT_PROJECT, layout="flat")
        archive = self.assert_published(prepared)
        self.assertEqual(sorted(archive), ["detail.tex", "intro.tex", "main.tex"])
        main, intro = archive["main.tex"].decode(), archive["intro.tex"].decode()
        self.assertIn("\\import{", main)
        self.assertNotIn("sections/", main)
        self.assertIn("\\subimport{", intro)
        self.assertNotIn("sub/", intro)
        self.assert_rendering_unchanged(prepared.report)
        self.assert_unchanged(prepared)

    async def test_subfiles_flatten_with_the_parent_option_rewritten_to_main(self) -> None:
        """Check that flat layout supports a constrained subfile and inspect resolves the subfile.

        Documented claims: flattening supports constrained subfile bodies
        (docs/limitations.md, "LaTeX that Fledge reads"), and TEX005 reports a
        missing literal dependency (docs/checks.md). Observed outcome:
        passed_with_advisories, from the inconclusive bibliography checks of subfile
        content that docs/check-backlog.md lists as unsupported.
        """
        self.installed_tex_file("subfiles.cls", LATEX_EXTRA.format("subfiles"))
        self.installed_tex_file("subfiles.sty", LATEX_EXTRA.format("subfiles"))
        files = {"main.tex": SUBFILES_MAIN, "sections/intro.tex": SUBFILE}
        prepared = await self.prepare_files("subfiles", files, layout="flat")
        archive = self.assert_published(prepared)
        self.assertEqual(sorted(archive), ["intro.tex", "main.tex"])
        self.assertIn("\\documentclass[main.tex]{subfiles}", archive["intro.tex"].decode())
        self.assertNotIn("sections/", archive["main.tex"].decode())
        self.assert_rendering_unchanged(prepared.report)
        self.assert_unchanged(prepared)
        original = await run_job(JobRequest(JobCommand.INSPECT, prepared.source, live_settings()))
        unresolved = [item for item in _with_code(original, "TEX005") if item.status != "passed"]
        self.assertEqual(unresolved, [])
        # Without the subfile the same check fails, so its silence above is not vacuous.
        missing = write_project(self.base / "subfile-missing", {"main.tex": SUBFILES_MAIN})
        control = await run_job(JobRequest(JobCommand.INSPECT, missing, live_settings()))
        self.assertEqual(_results(_with_code(control, "TEX005")), {("error", "failed", "main.tex")})

    async def test_local_class_style_and_bibliography_style_in_subdirectories(self) -> None:
        """Build local files in subdirectories in both layouts; flat moves them to the top.

        Documented claims: flattening rewrites literal include, includegraphics,
        graphicspath, bibliography and bibliographystyle references, and local class and
        style identities constrain renaming (docs/limitations.md, "LaTeX that Fledge reads",
        and docs/preparation-options.md, "Flatten the folders"); the preserve layout keeps
        the project's folders.
        """
        bst = self.installed_tex_file("plain.bst", "it ships with BibTeX (TeX Live package bibtex)")
        files = {
            "main.tex": STYLED_MAIN,
            "styles/journal.cls": JOURNAL_CLASS,
            "styles/macros.sty": MACROS_PACKAGE,
            "styles/custom.bst": bst.read_bytes(),
            "figures/plot.png": png_bytes(),
            "chapters/one.tex": "\\section{One}\nChapter text.\n",
            "refs.bib": BIBLIOGRAPHY,
        }
        for layout in ("preserve", "flat"):
            with self.subTest(layout=layout):
                prepared = await self.prepare_files(f"styled-{layout}", files, layout=layout)
                archive = self.assert_published(prepared)
                if layout == "flat":
                    self.assert_flat_styled_project(archive)
                else:
                    self.assert_preserved_styled_project(archive, files)
                self.assert_rendering_unchanged(prepared.report)
                self.assert_unchanged(prepared)

    def assert_preserved_styled_project(
        self, archive: dict[str, bytes], files: Mapping[str, str | bytes]
    ) -> None:
        """Assert that every file keeps its folder and that main.tex is shipped unchanged.

        Args:
            archive: The entries of the published ZIP by name.
            files: The project's files by relative path.
        """
        self.assertEqual({name for name in archive if not name.endswith("/")}, set(files))
        self.assertEqual(archive["main.tex"].decode(), STYLED_MAIN)

    def assert_flat_styled_project(self, archive: dict[str, bytes]) -> None:
        """Assert that every file is at the top level and that main.tex names the flat files."""
        self.assertEqual(sorted(archive), STYLED_FLAT_NAMES)
        main = archive["main.tex"].decode()
        for command in STYLED_FLAT_COMMANDS:
            self.assertIn(command, main)
        for folder in ("styles/", "figures/", "chapters/"):
            self.assertNotIn(folder, main)

    async def test_eps_figure_fails_the_build_instead_of_hanging(self) -> None:
        """Check that an EPS figure blocks preparation on every TeX Live release, without hanging.

        An EPS figure needs epstopdf, which needs shell escape. Documented claim: no engine
        converts EPS in the isolated build, and TEX011 blocks such a figure
        (docs/checks.md). TeX Live 2024 and later also fail the build: the log tail of
        build.failed shows TeX refusing the epstopdf command
        ("runsystem(repstopdf ...)...disabled") and pdftex.def's error for the converted
        "-eps-converted-to.pdf" file that was never written. TeX Live 2023, the release of
        Ubuntu 24.04, prints the file name instead of the figure and builds, which only
        TEX011 catches. There is no timeout or job deadline.
        """
        figure = _document("\\includegraphics{figures/plot.eps}", "\\usepackage{graphicx}\n")
        prepared = await self.prepare_files(
            "eps-figure", {"main.tex": figure, "figures/plot.eps": EPS_FIGURE}
        )
        self.assert_blocked(prepared)
        report = prepared.report
        self.assertEqual(_with_rule(report, "execution.deadline"), [])
        self.assertEqual(_with_rule(report, "build.timeout"), [])
        self.assertEqual(
            _results(_with_code(report, "TEX011")), {("error", "failed", "figures/plot.eps")}
        )
        logs = [
            str(item.details.get("log_tail", "")) for item in _with_rule(report, "build.failed")
        ]
        if logs:
            refused = [
                log
                for log in logs
                if EPSTOPDF_REFUSED.search(log) and CONVERTED_EPS_MISSING.search(log)
            ]
            self.assertTrue(refused, logs)
        self.assert_unchanged(prepared)

    async def test_index_ships_the_file_the_verified_build_generated(self) -> None:
        """Ship the index the verified build generated, and prove it suffices without makeindex.

        arXiv runs no makeindex, so prepare ships main.ind beside main.tex: the one its
        build generated, not the stale supplied one, which the build workspace seeds into
        the aux folder and makeindex rewrites. The archive rebuild runs with makeindex
        replaced, so it reads the shipped index, and must still match the prepared PDF; the
        readiness check of the final extraction finds the index shipped (TEX012).
        """
        self.require_tools("makeindex")
        prepared = await self.prepare_files(
            "indexed",
            {"main.tex": INDEXED_MAIN, "main.ind": STALE_INDEX},
            bbl_checks=BblOptions(venue_runs_index_tools=False),
        )
        archive = self.assert_published(prepared)
        self.assertEqual(sorted(archive), ["main.ind", "main.tex"])
        self.assertIn(b"gradient descent", archive["main.ind"])
        self.assertNotIn(b"stale entry", archive["main.ind"])
        report = prepared.report
        self.assertEqual(_results(_with_code(report, "TEX012")), {("info", "passed", "main.ind")})
        archive_stage = next(item for item in report.stages if item["name"] == "archive")
        self.assertIn("fledge_generated_file_kept", " ".join(archive_stage["command"]))
        self.assertIn("gradient descent", pdf_text(prepared.output / "manuscript.pdf"))
        self.assert_unchanged(prepared)


if __name__ == "__main__":
    unittest.main()
