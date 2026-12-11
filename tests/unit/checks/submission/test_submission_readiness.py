"""Default submission-readiness advisories and their opt-in policies on real source trees."""

from __future__ import annotations

import asyncio
import json
import struct
import tempfile
import unittest
import zlib
from dataclasses import replace
from pathlib import Path
from typing import TypedDict, Unpack

from click.testing import CliRunner

from latexprep.build.build_dependencies import SubmissionDependencies
from latexprep.checks.manuscript.structure_checks import check_manuscript_structure
from latexprep.checks.submission.bbl_checks import BblOptions, validate_bbl_format_version
from latexprep.checks.submission.bundle_checks import check_bundle_policies
from latexprep.checks.submission.cross_doc_and_arxiv import build_arxiv_readme_json
from latexprep.checks.submission.figure_color_space import (
    JpegColor,
    jpeg_color_family,
    png_color_family,
)
from latexprep.checks.submission.generated_file_checks import never_created_findings
from latexprep.checks.submission.image_metadata import check_image_metadata
from latexprep.checks.submission.readiness_checks import check_submission_readiness
from latexprep.cli.submission_text_command import submission_text_command
from latexprep.core.errors import PreparationError
from latexprep.core.findings import Finding
from latexprep.core.options.manuscript_check_options import ManuscriptCheckOptions
from latexprep.core.options.metadata_privacy import MetadataPrivacyOptions
from latexprep.core.options.source_transform_options import SourceTransformOptions
from latexprep.core.options.submission_options import SubmissionOptions
from latexprep.core.setting_choices import Engine
from latexprep.core.settings import Settings
from latexprep.tex.source_analysis import analyze_selected_sources
from latexprep.transforms.metadata_source_edits import plan_metadata_sanitization
from latexprep.transforms.source_transform import plan_source_transforms
from latexprep.workflow.config_loader import load_settings
from latexprep.workflow.job_context import JobCommand, JobRequest
from latexprep.workflow.job_runner import run_job
from latexprep.workflow.source_tasks import source_readiness_findings
from latexprep.workflow.staging import StagingBuildContext, transform_sources
from tests.support import ProjectTestCase, clean_case, controlled_backends, fake_build

PREAMBLE = "\\documentclass{article}\n"


class BblOptionKwargs(TypedDict, total=False):
    """Keyword arguments accepted by :class:`BblOptions`."""

    check_bbl_coverage: bool
    require_bbl: bool
    biblatex_bbl_format_version: str | None
    venue_runs_bibliography_tools: bool
    venue_runs_index_tools: bool
    venue_engines: tuple[Engine, ...]


def png(color_type: int) -> bytes:
    """Return the signature and ``IHDR`` chunk of a 4 by 4, 8-bit PNG of ``color_type``.

    The image ends after its header chunk.
    """
    header = struct.pack(">IIBBBBB", 4, 4, 8, color_type, 0, 0, 0)
    chunk = b"IHDR" + header
    return (
        b"\x89PNG\r\n\x1a\n"
        + struct.pack(">I", len(header))
        + chunk
        + struct.pack(">I", zlib.crc32(chunk))
    )


def jpeg(components: int, *, adobe_transform: int | None = None) -> bytes:
    """Return a 4 by 4, 8-bit baseline JPEG with ``components`` colour components.

    An Exif application segment precedes the frame header, so a reader must skip it; there is no
    image data between the frame header and the end marker.

    Args:
        components: The number of components in the frame header.
        adobe_transform: The transform flag of an Adobe segment placed first, or ``None`` for no
            Adobe segment.

    Returns:
        The JPEG bytes.
    """
    data = b"\xff\xd8"
    if adobe_transform is not None:
        payload = b"Adobe" + b"\x00\x64" + b"\x00\x00" + b"\x00\x00" + bytes([adobe_transform])
        data += b"\xff\xee" + struct.pack(">H", len(payload) + 2) + payload
    # An unrelated application segment before the frame header must be skipped.
    comment = b"Exif\x00\x00" + b"\x00" * 20
    data += b"\xff\xe1" + struct.pack(">H", len(comment) + 2) + comment
    frame = bytes([8]) + struct.pack(">HH", 4, 4) + bytes([components])
    frame += b"".join(bytes([index + 1, 0x11, 0]) for index in range(components))
    return data + b"\xff\xc0" + struct.pack(">H", len(frame) + 2) + frame + b"\xff\xd9"


class ReadinessCase(ProjectTestCase):
    """Base of the readiness tests, which writes documents and runs the readiness checks."""

    def document(self, preamble: str = "", body: str = "Text.") -> None:
        """Write ``main.tex`` as an article with ``preamble`` and a document body of ``body``.

        Args:
            preamble: Text placed after the document class line.
            body: The text of the document environment.
        """
        self.write(
            "main.tex", PREAMBLE + preamble + "\\begin{document}\n" + body + "\n\\end{document}\n"
        )

    def findings(
        self,
        rule: str,
        main: str | None = "main.tex",
        required_color_space: str | None = None,
        engine: Engine | None = None,
        **options: Unpack[BblOptionKwargs],
    ) -> list[Finding]:
        """Run the submission-readiness checks and return the findings of ``rule``.

        Args:
            rule: The rule whose findings to return.
            main: The main file, or ``None`` to select the single document root.
            required_color_space: The colour space raster figures must use, or ``None`` for no
                policy.
            engine: The engine the document builds with, or ``None`` when not known.
            **options: The fields of the :class:`BblOptions` to use.

        Returns:
            The findings of ``rule``, in the order the checks report them.
        """
        readiness = check_submission_readiness(
            self.root,
            main,
            BblOptions(**options),
            required_color_space=required_color_space,
            engine=engine,
        )
        return [item for item in readiness if item.rule == rule]

    def one(
        self,
        rule: str,
        main: str | None = "main.tex",
        required_color_space: str | None = None,
        engine: Engine | None = None,
        **options: Unpack[BblOptionKwargs],
    ) -> Finding:
        """Return the only finding of ``rule``; the test fails unless there is exactly one.

        Args:
            rule: The rule whose finding to return.
            main: The main file, or ``None`` to select the single document root.
            required_color_space: The colour space raster figures must use, or ``None`` for no
                policy.
            engine: The engine the document builds with, or ``None`` when not known.
            **options: Passed on to :meth:`findings`.

        Returns:
            The finding.
        """
        findings = self.findings(
            rule,
            main=main,
            required_color_space=required_color_space,
            engine=engine,
            **options,
        )
        self.assertEqual(len(findings), 1, findings)
        return findings[0]


class BibliographyBblTests(ReadinessCase):
    """The ``.bbl`` advisories: a missing ``.bbl``, its coverage of the citations and its format.

    The ``require_bbl`` and format version options are read from the project settings, validated
    where the ``.bbl`` options live, and share the submission checks table.
    """

    def test_bib_without_bbl_is_a_note_and_bbl_passes(self) -> None:
        self.write("refs.bib", "@book{knuth, title={The TeXbook}, year={1984}}")
        self.document(body="Text \\cite{knuth}.\n\\bibliographystyle{plain}\n\\bibliography{refs}")
        missing = self.one("source.bibliography_bbl")
        # Most services run BibTeX themselves: a scope note listed only on request.
        self.assertEqual(
            (missing.code, missing.severity, missing.status), ("TEX009", "info", "not_applicable")
        )
        self.assertTrue(missing.is_scope_disclaimer)
        self.assertEqual((missing.path, missing.line), ("main.tex", 5))
        self.assertIn("main.bbl is not in the package", missing.message)
        self.assertIn("submission_checks.venue_runs_bibliography_tools = false", missing.message)
        self.assertIn("arXiv runs them when no .bbl is uploaded", missing.message)
        self.assertEqual(missing.details["backend"], "bibtex")
        self.assertFalse(missing.details["require_bbl"])
        self.write("old/paper.bbl", "\\begin{thebibliography}{1}\\end{thebibliography}")
        self.assertIn("old/paper.bbl", self.one("source.bibliography_bbl").message)
        self.write("main.bbl", "\\begin{thebibliography}{1}\\end{thebibliography}")
        shipped = self.one("source.bibliography_bbl")
        self.assertEqual((shipped.severity, shipped.status), ("info", "passed"))
        (self.root / "main.bbl").unlink()
        self.document("\\usepackage{biblatex}\n\\addbibresource{refs.bib}\n", "\\printbibliography")
        self.assertEqual(self.one("source.bibliography_bbl").details["backend"], "biblatex")

    def test_require_bbl_makes_a_missing_bbl_a_warning(self) -> None:
        self.write("refs.bib", "@book{knuth, title={The TeXbook}, year={1984}}")
        self.document(body="Text \\cite{knuth}.\n\\bibliography{refs}")
        required = self.one("source.bibliography_bbl", require_bbl=True)
        self.assertEqual(
            (required.code, required.severity, required.status), ("TEX009", "warning", "failed")
        )
        self.assertIn("renders empty citations", required.message)
        self.assertTrue(required.details["require_bbl"])
        # A venue that runs neither BibTeX nor Biber needs the .bbl just as much.
        venue = self.one("source.bibliography_bbl", venue_runs_bibliography_tools=False)
        self.assertEqual((venue.severity, venue.status), ("warning", "failed"))
        self.assertFalse(venue.details["venue_runs_bibliography_tools"])
        self.write("main.bbl", "\\begin{thebibliography}{1}\\end{thebibliography}")
        shipped = self.one("source.bibliography_bbl", require_bbl=True)
        self.assertEqual((shipped.severity, shipped.status), ("info", "passed"))
        with self.assertRaisesRegex(PreparationError, "require_bbl must be a boolean"):
            BblOptions(require_bbl="yes")  # pyrefly: ignore[bad-argument-type]

    def test_require_bbl_is_read_from_project_settings_and_reaches_the_check(self) -> None:
        self.write("refs.bib", "@book{knuth, title={The TeXbook}, year={1984}}")
        self.document(body="Text \\cite{knuth}.\n\\bibliography{refs}")
        config = self.root / "fledge.toml"
        config.write_text("[submission_checks]\nrequire_bbl = true\n")
        for settings, severity in (
            (load_settings(None, {}), "info"),
            (load_settings(config, {}), "warning"),
        ):
            with self.subTest(severity=severity):
                findings = [
                    item
                    for item in source_readiness_findings(self.root, "main.tex", settings)
                    if item.rule == "source.bibliography_bbl"
                ]
                self.assertEqual([item.severity for item in findings], [severity])
        config.write_text("[submission_checks]\nrequire_bbl = 'yes'\n")
        with self.assertRaisesRegex(PreparationError, "require_bbl must be a boolean"):
            load_settings(config, {})

    def test_no_bib_resource_or_no_main_reports_nothing(self) -> None:
        self.document(body="\\begin{thebibliography}{1}\\bibitem{a} A.\\end{thebibliography}")
        self.assertEqual(self.findings("source.bibliography_bbl"), [])
        self.write("refs.bib", "@book{knuth, title={T}}")
        self.write("other.tex", PREAMBLE + "\\begin{document}\\bibliography{refs}\\end{document}")
        # Two document roots and no selected main: no graph, so no bibliography claim.
        self.assertEqual(self.findings("source.bibliography_bbl", main=None), [])
        self.assertEqual(
            self.one("bibliography.bbl_coverage", check_bbl_coverage=True).status,
            "not_applicable",
        )
        unchecked = self.one("bibliography.bbl_format_version", biblatex_bbl_format_version="3.3")
        self.assertEqual((unchecked.code, unchecked.status), ("BIB110", "not_applicable"))
        self.assertIn("no literal .bib resource", unchecked.message)

    def test_bbl_coverage_reports_missing_keys_and_parses_both_formats(self) -> None:
        self.write("refs.bib", "@book{knuth, title={T}}\n@book{lamport, title={L}}")
        self.document(body="\\cite{knuth} and \\citep{lamport}.\n\\bibliography{refs}")
        unshipped = self.one("bibliography.bbl_coverage", check_bbl_coverage=True)
        # The missing file is TEX009's finding; coverage only defers to it, without blocking.
        self.assertEqual(
            (unshipped.code, unshipped.severity, unshipped.status),
            ("BIB109", "warning", "inconclusive"),
        )
        self.assertEqual(unshipped.details["blocked_by"], "TEX009")
        self.assertIn("main.bbl", unshipped.suggestion or "")
        self.write(
            "main.bbl",
            "\\begin{thebibliography}{1}\n\\bibitem[{Knuth [1]}(1984)]{knuth}\nD. Knuth.\n"
            "\\end{thebibliography}\n",
        )
        failed = self.one("bibliography.bbl_coverage", check_bbl_coverage=True)
        self.assertEqual((failed.severity, failed.status), ("error", "failed"))
        missing_items = failed.details["missing"]
        assert isinstance(missing_items, list)
        self.assertEqual([item["key"] for item in missing_items], ["lamport"])
        self.assertIn("lamport", failed.message)
        self.assertIn("main.tex:3", failed.message)
        self.write(
            "main.bbl",
            "\\datalist[entry]{nty/global//global/global}\n"
            "\\entry{knuth}{book}{}\n\\endentry\n\\keyalias{lamport}{lamport94}\n",
        )
        passed = self.one("bibliography.bbl_coverage", check_bbl_coverage=True)
        self.assertEqual((passed.status, passed.details["bbl_format"]), ("passed", "biblatex"))
        self.assertEqual(self.findings("bibliography.bbl_coverage"), [])

    def test_bbl_format_version_matches_the_configured_target(self) -> None:
        rule = "bibliography.bbl_format_version"
        self.write("refs.bib", "@book{knuth, title={T}}")
        self.document("\\usepackage{biblatex}\n\\addbibresource{refs.bib}\n", "\\cite{knuth}")
        self.assertEqual(self.findings(rule), [])
        unshipped = self.one(rule, biblatex_bbl_format_version="3.3")
        # The missing file is TEX009's finding; the format check only defers to it.
        self.assertEqual(
            (unshipped.code, unshipped.severity, unshipped.status),
            ("BIB110", "warning", "inconclusive"),
        )
        self.assertEqual(unshipped.details["blocked_by"], "TEX009")
        header = "% $ biblatex auxiliary file $\n% $ biblatex bbl format version {} $\n"
        self.write("main.bbl", header.format("3.3") + "% Do not modify the above lines!\n")
        passed = self.one(rule, biblatex_bbl_format_version="3.3")
        self.assertEqual((passed.severity, passed.status, passed.line), ("info", "passed", 2))
        mismatch = self.one(rule, biblatex_bbl_format_version="3.2")
        self.assertEqual((mismatch.severity, mismatch.status), ("error", "failed"))
        self.assertEqual(mismatch.details["found_version"], "3.3")
        self.assertIn("format 3.3, but the target service expects 3.2", mismatch.message)
        self.write("main.bbl", "% $ biblatex auxiliary file $\n% edited by hand\n")
        unreadable = self.one(rule, biblatex_bbl_format_version="3.3")
        self.assertEqual((unreadable.severity, unreadable.status), ("warning", "inconclusive"))
        self.write("main.bbl", "\\begin{thebibliography}{1}\\end{thebibliography}\n")
        bibtex_file = self.one(rule, biblatex_bbl_format_version="3.3")
        self.assertEqual((bibtex_file.severity, bibtex_file.status), ("info", "not_applicable"))
        (self.root / "main.bbl").unlink()
        self.document(body="\\cite{knuth}\n\\bibliography{refs}")
        bibtex_document = self.one(rule, biblatex_bbl_format_version="3.3")
        self.assertEqual(bibtex_document.status, "not_applicable")
        self.assertIn("uses BibTeX", bibtex_document.message)

    def test_bbl_format_version_setting_is_validated_and_reaches_the_check(self) -> None:
        self.write("refs.bib", "@book{knuth, title={T}}")
        self.document("\\usepackage{biblatex}\n\\addbibresource{refs.bib}\n", "\\cite{knuth}")
        self.write(
            "main.bbl",
            "% $ biblatex auxiliary file $\n% $ biblatex bbl format version 3.1 $\n",
        )
        config = self.root / "fledge.toml"
        config.write_text('[submission_checks]\nbiblatex_bbl_format_version = "3.3"\n')
        findings = [
            item
            for item in source_readiness_findings(self.root, "main.tex", load_settings(config, {}))
            if item.rule == "bibliography.bbl_format_version"
        ]
        self.assertEqual([(item.code, item.status) for item in findings], [("BIB110", "failed")])
        for value in ("3.3 beta", "", "3.3$"):
            with self.subTest(value=value):
                config.write_text(f'[submission_checks]\nbiblatex_bbl_format_version = "{value}"\n')
                with self.assertRaisesRegex(PreparationError, "biblatex_bbl_format_version"):
                    load_settings(config, {})
        with self.assertRaisesRegex(PreparationError, "biblatex_bbl_format_version"):
            BblOptions(biblatex_bbl_format_version=3.3)  # pyrefly: ignore[bad-argument-type]

    def test_the_format_version_is_validated_where_the_bbl_options_live(self) -> None:
        for version in (None, "3", "3.3", "3.3.1.2"):
            with self.subTest(version=version):
                validate_bbl_format_version(version)
        for version in ("", " ", "3.3 ", "v3.3", "3.3.1.2.5", "33333.1", 3.3):
            with (
                self.subTest(version=version),
                self.assertRaisesRegex(
                    PreparationError, 'biblatex_bbl_format_version must be a version such as "3.3"'
                ),
            ):
                validate_bbl_format_version(version)

    def test_the_bbl_options_share_the_submission_checks_table_without_changing_its_keys(
        self,
    ) -> None:
        config = self.root / "fledge.toml"
        config.write_text(
            "[submission_checks]\n"
            "scan_secrets = true\n"
            "check_bbl_coverage = true\n"
            "require_bbl = true\n"
            'biblatex_bbl_format_version = "3.3"\n'
        )
        settings = load_settings(config, {})
        self.assertTrue(settings.submission_checks.scan_secrets)
        self.assertEqual(
            settings.bbl_checks,
            BblOptions(
                check_bbl_coverage=True, require_bbl=True, biblatex_bbl_format_version="3.3"
            ),
        )
        recorded = settings.to_dict()["submission_checks"]
        assert isinstance(recorded, dict)
        self.assertTrue(recorded["scan_secrets"])
        self.assertEqual(recorded["biblatex_bbl_format_version"], "3.3")
        self.assertNotIn("bbl_checks", settings.to_dict())
        config.write_text("[submission_checks]\ncheck_bbl_coverage_typo = true\n")
        with self.assertRaisesRegex(
            PreparationError,
            r"Unknown submission_checks setting\(s\): check_bbl_coverage_typo "
            r"\(did you mean check_bbl_coverage\?\)",
        ):
            load_settings(config, {})

    def test_arxiv_preset_needs_no_bbl_because_arxiv_runs_bibtex(self) -> None:
        """Record a missing .bbl only as a note: arXiv runs BibTeX when no .bbl is uploaded."""
        self.write("refs.bib", "@book{knuth, title={The TeXbook}, year={1984}}")
        self.document(body="Text \\cite{knuth}.\n\\bibliography{refs}")
        settings = load_settings(None, {}, preset="arxiv")
        backends = controlled_backends(build=fake_build)
        report = asyncio.run(
            run_job(JobRequest(JobCommand.CHECK, self.root, settings), backends=backends)
        )
        bbl = {item.code: item for item in report.findings if item.code in {"TEX009", "BIB109"}}
        self.assertEqual((bbl["TEX009"].severity, bbl["TEX009"].status), ("info", "not_applicable"))
        self.assertNotIn("BIB109", bbl)
        self.assertNotIn(report.outcome, {"blocked", "error"}, report.findings)

    def test_bbl_coverage_is_inconclusive_for_dynamic_citations(self) -> None:
        self.write("refs.bib", "@book{knuth, title={T}}")
        self.write("main.bbl", "\\bibitem{knuth} D. Knuth.")
        self.document(
            "\\newcommand{\\mykey}{knuth}\n", "\\cite{knuth} \\cite{\\mykey}\n\\bibliography{refs}"
        )
        finding = self.one("bibliography.bbl_coverage", check_bbl_coverage=True)
        self.assertEqual((finding.severity, finding.status), ("error", "inconclusive"))
        self.assertTrue(finding.details["uncertainty"])


class HyperrefOrderTests(ReadinessCase):
    """The advisory about packages loaded before hyperref."""

    def test_packages_before_hyperref_are_reported(self) -> None:
        self.write("preamble.tex", "\\usepackage{amsmath,cleveref}\n")
        self.document("\\input{preamble}\n\\usepackage{bookmark}\n\\usepackage{hyperref}\n")
        findings = self.findings("source.hyperref_load_order")
        self.assertEqual(
            [(item.code, item.status, item.severity) for item in findings],
            [("TEX010", "failed", "warning")] * 2,
        )
        self.assertEqual(
            [(item.details["package"], item.path, item.line) for item in findings],
            [("cleveref", "preamble.tex", 1), ("bookmark", "main.tex", 3)],
        )
        self.assertIn("before hyperref (main.tex:4)", findings[0].message)

    def test_correct_order_conditionals_and_missing_hyperref_are_not_reported(self) -> None:
        self.document("\\usepackage{hyperref}\n\\usepackage[capitalise]{cleveref}\n")
        self.assertEqual(self.one("source.hyperref_load_order").status, "passed")
        for preamble in (
            "\\usepackage{cleveref}\n",
            "% \\usepackage{cleveref}\n\\usepackage{hyperref}\n",
            "\\ifdefined\\final\\usepackage{cleveref}\\fi\n\\usepackage{hyperref}\n",
            "\\newcommand{\\later}{\\usepackage{cleveref}}\n\\usepackage{hyperref}\n",
            "\\usepackage{nameref}\n\\usepackage{hyperref}\n",
        ):
            with self.subTest(preamble=preamble):
                self.document(preamble)
                self.assertEqual(self.findings("source.hyperref_load_order"), [])

    def test_order_inside_a_single_package_list_is_respected(self) -> None:
        for names, status in (("cleveref,hyperref", "failed"), ("hyperref,cleveref", "passed")):
            with self.subTest(names=names):
                self.document(f"\\usepackage{{{names}}}\n")
                self.assertEqual(self.one("source.hyperref_load_order").status, status)


class FigureTests(ReadinessCase):
    """EPS figures, and the raster colour space policy read from PNG and JPEG headers."""

    def test_eps_figures_block_unless_their_converted_pdf_is_shipped(self) -> None:
        """Block an EPS figure the isolated build cannot convert, for every engine.

        TeX Live 2023 prints the file name instead of the figure without an error, so the
        source check must block. A shipped epstopdf output only warns, and a PDF that the
        extension search finds first replaces the EPS figure altogether.
        """
        self.write("figs/plot.eps", "%!PS-Adobe-3.0 EPSF-3.0\n")
        self.write("photo.pdf", b"%PDF-1.5\n")
        self.document(
            "\\usepackage{graphicx}\n", "\\includegraphics{figs/plot}\n\\includegraphics{photo.pdf}"
        )
        finding = self.one("source.eps_figures")
        self.assertEqual(
            (finding.code, finding.severity, finding.status), ("TEX011", "error", "failed")
        )
        self.assertEqual(
            (finding.path, finding.details["unconverted"]), ("figs/plot.eps", ["figs/plot.eps"])
        )
        self.assertIn("shell escape", finding.message)
        self.assertIn("Ghostscript", finding.message)
        self.assertIn("TeX Live 2023", finding.message)
        assert finding.suggestion is not None
        self.assertIn("\\includegraphics{figs/plot} finds figs/plot.pdf", finding.suggestion)
        # The epstopdf output beside the figure: TeX Live 2024 and later use it.
        self.write("figs/plot-eps-converted-to.pdf", b"%PDF-1.5\n")
        converted = self.one("source.eps_figures")
        self.assertEqual((converted.severity, converted.status), ("warning", "failed"))
        self.assertEqual(converted.details["converted"], ["figs/plot-eps-converted-to.pdf"])
        # A PDF named like the figure is found first, so no EPS figure is included.
        self.write("figs/plot.pdf", b"%PDF-1.5\n")
        self.assertEqual(self.findings("source.eps_figures"), [])
        self.document("\\usepackage{graphicx}\n", "\\includegraphics{photo.pdf}")
        self.assertEqual(self.findings("source.eps_figures"), [])

    def test_jpeg_walker_reads_the_frame_and_stops_quietly_at_damage(self) -> None:
        self.assertEqual(jpeg_color_family(jpeg(3)), JpegColor("rgb", None))
        self.assertEqual(jpeg_color_family(jpeg(4, adobe_transform=2)), JpegColor("cmyk", 2))
        self.assertEqual(jpeg_color_family(jpeg(1)), JpegColor("gray", None))
        # Restart markers and fill bytes before the frame header carry no length.
        padded = b"\xff\xd8\xff\xd0\xff\xff" + jpeg(3)[2:]
        self.assertEqual(jpeg_color_family(padded), JpegColor("rgb", None))
        # Not a JPEG, a truncated segment, or a stream that ends before any frame header.
        for damaged in (b"", b"GIF89a", jpeg(3)[:12], b"\xff\xd8\xff\xd9"):
            with self.subTest(damaged=damaged):
                self.assertEqual(jpeg_color_family(damaged).family, None)
        self.assertEqual(png_color_family(png(6)), "rgb")
        self.assertEqual(png_color_family(png(4)), "gray")
        self.assertIsNone(png_color_family(png(1)))
        self.assertIsNone(png_color_family(b"\x89PNG"))

    def test_vector_figures_are_not_applicable_to_the_raster_color_space_policy(self) -> None:
        self.write("plot.eps", "%!PS\n")
        self.write("chart.pdf", b"%PDF-1.5\n")
        self.write("photo.png", png(2))
        self.document(
            "\\usepackage{graphicx}\n",
            "\\includegraphics{plot.eps}\\includegraphics{chart.pdf}",
        )
        only_vector = self.one("figure.color_space", required_color_space="rgb")
        self.assertEqual((only_vector.severity, only_vector.status), ("info", "passed"))
        self.assertEqual(
            only_vector.details["not_applicable_vector_figures"], ["chart.pdf", "plot.eps"]
        )
        self.assertNotIn("raster figure(s)", only_vector.message)
        self.document(
            "\\usepackage{graphicx}\n",
            "\\includegraphics{plot.eps}\\includegraphics{photo.png}",
        )
        mixed = self.one("figure.color_space", required_color_space="cmyk")
        self.assertEqual((mixed.severity, mixed.status), ("error", "failed"))
        self.assertEqual(
            mixed.message, "Raster figures that are not CMYK or grayscale (1): photo.png."
        )

    def test_raster_color_space_policy_parses_png_and_jpeg_headers(self) -> None:
        self.write("rgb.png", png(2))
        self.write("gray.jpg", jpeg(1))
        self.write("cmyk.jpg", jpeg(4, adobe_transform=2))
        self.write("vector.pdf", b"%PDF-1.5\n")
        self.document(
            "\\usepackage{graphicx}\n",
            "\\includegraphics{rgb.png}\\includegraphics{gray.jpg}"
            "\\includegraphics{cmyk.jpg}\\includegraphics{vector.pdf}",
        )
        self.assertEqual(self.findings("figure.color_space"), [])
        rgb = self.one("figure.color_space", required_color_space="rgb")
        self.assertEqual((rgb.code, rgb.severity, rgb.status), ("PDF313", "error", "failed"))
        self.assertEqual(
            rgb.details["violations"],
            [{"path": "cmyk.jpg", "color_space": "cmyk", "adobe_transform": 2}],
        )
        cmyk = self.one("figure.color_space", required_color_space="cmyk")
        cmyk_violations = cmyk.details["violations"]
        assert isinstance(cmyk_violations, list)
        self.assertEqual([item["path"] for item in cmyk_violations], ["rgb.png"])
        self.document("\\usepackage{graphicx}\n", "\\includegraphics{gray.jpg}")
        self.assertEqual(
            self.one("figure.color_space", required_color_space="cmyk").status, "passed"
        )
        # A truncated header or an unparsed raster format is never a pass.
        self.write("broken.jpg", jpeg(3)[:12])
        self.write("scan.tif", b"II*\x00")
        for name in ("broken.jpg", "scan.tif"):
            with self.subTest(name=name):
                self.document("\\usepackage{graphicx}\n", f"\\includegraphics{{{name}}}")
                result = self.one("figure.color_space", required_color_space="rgb")
                self.assertEqual((result.severity, result.status), ("error", "inconclusive"))
        self.assertIn("scan.tif", result.message)
        self.assertIn("cannot be read here", result.message)
        with self.assertRaises(PreparationError):
            check_submission_readiness(self.root, "main.tex", required_color_space="srgb")


class GeneratedListTests(ReadinessCase):
    """The generated index, glossary and nomenclature files a document prints (TEX012)."""

    LISTS = (
        "\\usepackage{makeidx}\n\\usepackage{glossaries}\n\\usepackage{nomencl}\n"
        "\\makeindex\n\\makeglossaries\n\\makenomenclature\n"
    )
    BODY = (
        "Text\\index{text}.\n\\printglossaries\n\\printglossary[type=acronym]\n"
        "\\printnomenclature\n\\printindex\n\\printindex[authors]"
    )

    def test_missing_index_and_glossary_files_are_notes_by_default(self) -> None:
        self.document(self.LISTS, self.BODY)
        missing = self.one("source.generated_lists")
        self.assertEqual(
            (missing.code, missing.severity, missing.status), ("TEX012", "info", "not_applicable")
        )
        self.assertTrue(missing.is_scope_disclaimer)
        self.assertEqual(
            missing.details["expected"],
            ["authors.ind", "main.acr", "main.gls", "main.ind", "main.nls"],
        )
        self.assertEqual(missing.details["missing"], missing.details["expected"])
        self.assertEqual((missing.path, missing.line), ("main.tex", 10))
        self.assertIn("arXiv runs neither", missing.message)
        self.assertIn("prepare ships the files its verified build generated", missing.message)

    def test_a_venue_without_index_tools_makes_a_missing_file_a_warning(self) -> None:
        self.document(self.LISTS, self.BODY)
        for name in ("main.gls", "main.acr", "main.nls", "authors.ind"):
            self.write(name, "generated\n")
        warning = self.one("source.generated_lists", venue_runs_index_tools=False)
        self.assertEqual((warning.severity, warning.status), ("warning", "failed"))
        self.assertEqual(warning.details["missing"], ["main.ind"])
        self.assertIn("main.ind is not in the package", warning.message)
        self.assertIn("would be empty there", warning.message)

    def test_shipped_lists_pass_and_documents_without_lists_report_nothing(self) -> None:
        self.write(
            "paper/main.tex", PREAMBLE + "\\begin{document}\n\\printindex\n\\end{document}\n"
        )
        self.write("paper/main.ind", "\\begin{theindex}\\end{theindex}\n")
        shipped = self.one("source.generated_lists", main="paper/main.tex")
        self.assertEqual((shipped.severity, shipped.status), ("info", "passed"))
        self.assertEqual(shipped.path, "paper/main.ind")
        # A glossary type of its own definition, or a list without a print command, is
        # not checked; noidx glossaries are sorted by TeX and need no generated file.
        self.document(
            "\\usepackage{glossaries}\n",
            "\\printglossary[type=symbols]\n\\printnoidxglossaries\n\\makeindex",
        )
        self.assertEqual(self.findings("source.generated_lists"), [])


class NeverCreatedListTests(ReadinessCase):
    """A list the build looked for that no tool wrote is reported with its tool (TEX012)."""

    def test_a_list_the_build_never_got_is_reported_with_its_tool(self) -> None:
        (finding,) = never_created_findings(("main.nls", "notes.txt"), "main.tex")
        self.assertEqual(
            (finding.code, finding.severity, finding.status), ("TEX012", "warning", "failed")
        )
        self.assertIn("so the PDF has no nomenclature", finding.message)
        self.assertIn("makeindex with nomencl's style", finding.message)
        self.assertIn("main.nlo", finding.message)
        assert finding.suggestion is not None
        self.assertIn("ship main.nls beside the main file", finding.suggestion)
        self.assertEqual(never_created_findings((), "main.tex"), [])

    def test_the_baseline_build_reports_the_lists_it_never_got(self) -> None:
        self.document()

        async def build(tree, main, work, engine, runner, **options):
            """Build like ``fake_build`` and report a nomenclature that no tool wrote."""
            result = await fake_build(tree, main, work, engine, runner, **options)
            return replace(
                result,
                tools=replace(
                    result.tools,
                    submission_dependencies=SubmissionDependencies(
                        {"main.tex"}, never_created=("main.nls",)
                    ),
                ),
            )

        backends = controlled_backends(build=build)
        report = asyncio.run(
            run_job(JobRequest(JobCommand.CHECK, self.root, Settings()), backends=backends)
        )
        lists = [item for item in report.findings if item.code == "TEX012"]
        self.assertEqual([(item.status, item.stage) for item in lists], [("failed", "baseline")])

    def test_a_glossary_written_for_xindy_says_that_xindy_is_not_available(self) -> None:
        self.document()

        async def build(tree, main, work, engine, runner, **options):
            """Build like ``fake_build`` and report a glossary left empty for xindy."""
            result = await fake_build(tree, main, work, engine, runner, **options)
            return replace(
                result,
                tools=replace(
                    result.tools,
                    submission_dependencies=SubmissionDependencies(
                        {"main.tex"}, never_created=("main.gls",), xindy_lists=("main.gls",)
                    ),
                ),
            )

        backends = controlled_backends(build=build)
        report = asyncio.run(
            run_job(JobRequest(JobCommand.CHECK, self.root, Settings()), backends=backends)
        )
        (finding,) = [item for item in report.findings if item.code == "TEX012"]
        self.assertEqual((finding.severity, finding.status), ("warning", "failed"))
        self.assertIn("The glossary in main.gls was not built", finding.message)
        self.assertIn("xindy, which is not available in the isolated build", finding.message)
        assert finding.suggestion is not None
        self.assertIn("Run makeglossaries with xindy locally and ship main.gls", finding.suggestion)


class VenueEngineTests(ReadinessCase):
    """The engines the receiving service offers (TEX013)."""

    def test_an_engine_the_venue_does_not_offer_warns(self) -> None:
        self.document()
        arxiv = ("pdflatex", "xelatex")
        warning = self.one("source.venue_engine", engine="lualatex", venue_engines=arxiv)
        self.assertEqual(
            (warning.code, warning.severity, warning.status), ("TEX013", "warning", "failed")
        )
        self.assertIn("LuaLaTeX", warning.message)
        self.assertIn("pdfLaTeX, XeLaTeX", warning.message)
        offered = self.one("source.venue_engine", engine="xelatex", venue_engines=arxiv)
        self.assertEqual((offered.severity, offered.status), ("info", "passed"))
        # Nothing is reported while the venue's engines are not configured.
        self.assertEqual(self.findings("source.venue_engine", engine="lualatex"), [])
        with self.assertRaisesRegex(PreparationError, "venue_engines"):
            BblOptions(venue_engines=("context",))  # pyrefly: ignore[bad-argument-type]

    def test_the_automatic_engine_follows_the_main_files_engine_comment(self) -> None:
        config = self.root / "fledge.toml"
        config.write_text('[submission_checks]\nvenue_engines = ["pdflatex", "xelatex"]\n')
        settings = load_settings(config, {})
        self.assertEqual(settings.engine, "auto")
        for comment, expected in (
            ("% !TEX program = lualatex\n", ("warning", "failed")),
            ("", ("info", "passed")),
        ):
            with self.subTest(comment=comment or "none"):
                self.write(
                    "main.tex", comment + PREAMBLE + "\\begin{document}\nT.\n\\end{document}\n"
                )
                findings = [
                    item
                    for item in source_readiness_findings(self.root, "main.tex", settings)
                    if item.rule == "source.venue_engine"
                ]
                self.assertEqual([(item.severity, item.status) for item in findings], [expected])


class EnginePackageTests(ReadinessCase):
    """Packages that the engine the document builds with cannot run (TEX014)."""

    def test_a_package_the_engine_cannot_run_warns_with_its_line(self) -> None:
        self.document("\\usepackage{graphicx}\n\\usepackage{fontspec}\n")
        warning = self.one("source.engine_packages", engine="pdflatex")
        self.assertEqual(
            (warning.code, warning.severity, warning.status), ("TEX014", "warning", "failed")
        )
        self.assertEqual((warning.path, warning.line), ("main.tex", 3))
        self.assertIn("fontspec needs XeLaTeX or LuaLaTeX", warning.message)
        self.assertIn("% !TEX program = xelatex", warning.suggestion or "")
        # Without a known engine, or without such a package, nothing is reported.
        self.assertEqual(self.findings("source.engine_packages"), [])
        self.document("\\usepackage{graphicx}\n")
        self.assertEqual(self.findings("source.engine_packages", engine="pdflatex"), [])

    def test_a_chosen_engine_that_runs_the_packages_passes(self) -> None:
        self.document("\\usepackage{fontspec}\n\\usepackage{luacode}\n")
        passed = self.one("source.engine_packages", engine="lualatex")
        self.assertEqual((passed.severity, passed.status), ("info", "passed"))
        warning = self.one("source.engine_packages", engine="xelatex")
        self.assertEqual(warning.details["package"], "luacode")
        self.assertIn("--engine lualatex", warning.suggestion or "")
        # A conditional declaration is not interpreted.
        self.document("\\ifdefined\\directlua\\usepackage{fontspec}\\fi\n")
        self.assertEqual(self.findings("source.engine_packages", engine="pdflatex"), [])

    def test_packages_that_need_different_engines_say_so(self) -> None:
        self.document("\\usepackage{xeCJK}\n\\usepackage{luatexja}\n")
        findings = self.findings("source.engine_packages", engine="pdflatex")
        self.assertEqual([item.details["package"] for item in findings], ["luatexja", "xeCJK"])
        self.assertTrue(
            all(
                "No engine runs all of luatexja, xeCJK" in (item.suggestion or "")
                for item in findings
            )
        )


class PrivateMarkerTests(ReadinessCase):
    """The advisory about private markers in comments, such as notes and author initials."""

    def test_private_markers_report_locations_and_categories_only(self) -> None:
        self.document(
            "\\author{Nina Schmidt}",
            body="% NS: rephrase before the deadline\n"
            "% Do not submit: Secret Project Falcon\n"
            "% Added because Reviewer #2 asked\n"
            "% note to self: check with Bob\n"
            "\\begin{verbatim}\n% do not distribute\n\\end{verbatim}\n"
            "Ordinary text.",
        )
        self.write("style.sty", "% Do not distribute modified copies of this file.\n")
        finding = self.one("submission.private_comment_markers")
        self.assertEqual(
            (finding.code, finding.severity, finding.status, finding.evidence_kind),
            ("PRV007", "warning", "failed", "heuristic"),
        )
        matches = finding.details["matches"]
        assert isinstance(matches, list)
        self.assertEqual(
            [(item["line"], item["reason"]) for item in matches],
            [
                (3, "author-initials note"),
                (4, "distribution restriction"),
                (5, "review correspondence"),
                (6, "private note"),
            ],
        )
        report = finding.message + repr(finding.details)
        for private in ("Falcon", "Bob", "rephrase"):
            self.assertNotIn(private, report)

    def test_ordinary_template_and_technical_comments_are_not_reported(self) -> None:
        self.document(
            body="% Do not change the following lines.\n"
            "% Confidential computing protects data in use.\n"
            "% SQL: SELECT * FROM papers\n"
            "% TODO: polish (reported by TEX001, not here)\n"
            "% Section 2: method overview\n"
            "Reviewer 2 asked for this experiment, as reported in the text."
        )
        finding = self.one("submission.private_comment_markers")
        self.assertEqual((finding.severity, finding.status), ("info", "passed"))
        self.write("legacy.tex", b"% caf\xe9 is Latin-1\n")
        incomplete = self.one("submission.private_comment_markers")
        self.assertEqual((incomplete.severity, incomplete.status), ("info", "inconclusive"))

    def test_acronyms_are_not_author_initials(self) -> None:
        notes = "% MLP: first layer\n% KL: divergence term\n% RNN: recurrent cell\n"
        self.document("\\author{Nina Schmidt}", body=notes + "% NS: ask Bob\n")
        finding = self.one("submission.private_comment_markers")
        matches = finding.details["matches"]
        assert isinstance(matches, list)
        self.assertEqual(
            [(item["line"], item["reason"]) for item in matches],
            [(6, "author-initials note")],
        )

    def test_initials_need_a_literal_author_name_to_match(self) -> None:
        self.document(body="% NS: rephrase\n% MLP: first layer\n")
        self.assertEqual(self.one("submission.private_comment_markers").status, "passed")
        self.document("\\author{\\authorname}", body="% NS: rephrase\n")
        self.assertEqual(self.one("submission.private_comment_markers").status, "passed")
        for author, note, flagged in (
            ("\\author{Ada Lovelace \\and Grace Hopper}", "GH", True),
            ("\\author[1]{Ada Byron King}", "AK", True),
            ("\\author{Lovelace, Ada}", "AL", True),
            ("\\author{\\'Eva Nagy}", "EN", True),
            ("\\author{Ada Lovelace}", "GH", False),
        ):
            with self.subTest(author=author, note=note):
                self.document(author, body=f"% {note}: check this\n")
                status = self.one("submission.private_comment_markers").status
                self.assertEqual(status, "failed" if flagged else "passed")


class LineNumberTests(ReadinessCase):
    """The manuscript policies that require or forbid line numbers."""

    def check(
        self,
        *,
        require_line_numbers: bool = False,
        forbid_line_numbers: bool = False,
    ) -> Finding:
        """Run the manuscript policies with line-number flags and return the only finding.

        The test fails unless there is exactly one.

        Args:
            require_line_numbers: Whether line numbers are required.
            forbid_line_numbers: Whether line numbers are forbidden.

        Returns:
            The line-number finding.
        """
        findings = [
            item
            for item in check_manuscript_structure(
                self.root,
                "main.tex",
                ManuscriptCheckOptions(
                    require_line_numbers=require_line_numbers,
                    forbid_line_numbers=forbid_line_numbers,
                ),
            )
            if item.rule == "manuscript.line_numbers"
        ]
        self.assertEqual(len(findings), 1, findings)
        return findings[0]

    def test_required_line_numbers(self) -> None:
        self.document("\\usepackage{lineno}\n")
        loaded_only = self.check(require_line_numbers=True)
        self.assertEqual(
            (loaded_only.code, loaded_only.severity, loaded_only.status),
            ("MAN017", "error", "failed"),
        )
        lineno_loaded = loaded_only.details["lineno_loaded"]
        assert isinstance(lineno_loaded, list)
        self.assertEqual(lineno_loaded[0]["line"], 2)
        for preamble in (
            "\\usepackage{lineno}\n\\linenumbers\n",
            "\\usepackage[switch,linenumbers]{lineno}\n",
            "\\usepackage{lineno}\n\\begin{document}\\begin{runninglinenumbers}x"
            "\\end{runninglinenumbers}\\end{document}\n",
        ):
            with self.subTest(preamble=preamble):
                if preamble.endswith("\\end{document}\n"):
                    self.write("main.tex", PREAMBLE + preamble)
                else:
                    self.document(preamble)
                self.assertEqual(self.check(require_line_numbers=True).status, "passed")
        self.write("main.tex", "\\documentclass[lineno]{article}\\begin{document}x\\end{document}")
        self.assertEqual(self.check(require_line_numbers=True).status, "passed")
        self.document("\\usepackage{lineno}\n\\ifdefined\\review\\linenumbers\\fi\n")
        self.assertEqual(self.check(require_line_numbers=True).status, "inconclusive")
        self.assertEqual(check_manuscript_structure(self.root, "main.tex"), [])

    def test_forbidden_line_numbers(self) -> None:
        self.document("\\usepackage{lineno}\n", "Text.\n\\linenumbers")
        forbidden = self.check(forbid_line_numbers=True)
        self.assertEqual((forbidden.severity, forbidden.status), ("error", "failed"))
        self.assertEqual((forbidden.path, forbidden.line), ("main.tex", 5))
        self.document("\\usepackage{lineno}\n")
        self.assertEqual(self.check(forbid_line_numbers=True).status, "passed")
        self.document("\\usepackage{lineno}\n\\iffalse\\linenumbers\\fi\n")
        self.assertEqual(self.check(forbid_line_numbers=True).status, "inconclusive")
        with self.assertRaises(PreparationError):
            ManuscriptCheckOptions(require_line_numbers=True, forbid_line_numbers=True)
        # MAN013 also checks label-before-caption in algorithm and algorithm2e floats.
        self.document(
            "",
            "\\begin{algorithm}\n\\label{alg:bad}\n\\caption{My Algo}\n\\end{algorithm}\n"
            "\\begin{algorithm2e}\n\\label{alg:bad2}\n\\caption{My Algo 2}\n\\end{algorithm2e}\n",
        )
        order = [
            item
            for item in check_manuscript_structure(
                self.root, "main.tex", ManuscriptCheckOptions(check_float_label_order=True)
            )
            if item.code == "MAN013"
        ]
        self.assertEqual(order[0].status, "failed")
        self.assertIn("2 float labels placed before the caption", order[0].message)


class SourceHygieneTests(ReadinessCase):
    """Wave 0 source hygiene: broadened TEX002, TEX010, TEX015-TEX019."""

    def test_broadened_edit_commands_and_extra_editing_commands(self) -> None:
        self.document(
            "\\usepackage[demo]{graphicx}\n\\usepackage{todonotes}\n\\usepackage{mwe}\n",
            "\\DIFadd{new} \\fxnote{fix} \\sout{old} \\lipsum[1] \\includeonly{a}\n"
            "\\includegraphics{example-image-a}\n\\mycustomnote{draft}\n",
        )
        analysis = analyze_selected_sources(self.root, "main.tex")
        edit_msgs = [item.message for item in analysis.findings if item.code == "TEX002"]
        for expected in (
            "\\DIFadd",
            "\\fxnote",
            "\\sout",
            "\\lipsum",
            "\\includeonly",
            "example-image-a",
            "mwe",
            "demo",
            "todonotes",
        ):
            self.assertTrue(any(expected in msg for msg in edit_msgs), (expected, edit_msgs))
        # Disabled review package does not trigger TEX002.
        self.document("\\usepackage[disable]{todonotes}\n", "Clean text.\n")
        clean_analysis = analyze_selected_sources(self.root, "main.tex")
        self.assertEqual([item for item in clean_analysis.findings if item.code == "TEX002"], [])
        # Extra user-configured editing commands are flagged under TEX002.
        self.document("", "\\mycustomnote{draft}\n")
        extra = [
            item
            for item in check_submission_readiness(
                self.root, "main.tex", BblOptions(extra_editing_commands=("mycustomnote",))
            )
            if item.code == "TEX002"
        ]
        self.assertEqual(len(extra), 1)
        self.assertIn("\\mycustomnote", extra[0].message)

    @clean_case("TEX015")
    def test_expanded_hyperref_order_and_package_conflicts(self) -> None:
        self.document(
            "\\usepackage{algorithm}\n\\usepackage{hyperref}\n"
            "\\usepackage{float}\n\\usepackage{amsmath}\n"
            "\\usepackage{natbib}\n\\usepackage{biblatex}\n"
            "\\usepackage{inputenc}\n"
            "\\usepackage[a]{xcolor}\n\\usepackage[b]{xcolor}\n"
        )
        findings = check_submission_readiness(self.root, "main.tex", engine="xelatex")
        order = [item for item in findings if item.code == "TEX010"]
        self.assertEqual(
            {item.details["package"] for item in order}, {"algorithm", "float", "amsmath"}
        )
        conflicts = [item for item in findings if item.code == "TEX015"]
        self.assertEqual(
            {item.details["kind"] for item in conflicts},
            {"mutual_conflict", "unicode_engine_legacy_encoding", "option_clash"},
        )
        # Clean preamble produces zero TEX015 findings.
        self.document("\\usepackage{amsmath}\n\\usepackage{hyperref}\n\\usepackage{algorithm}\n")
        clean = check_submission_readiness(self.root, "main.tex", engine="pdflatex")
        self.assertEqual([item for item in clean if item.code == "TEX015"], [])
        self.assertEqual([item.status for item in clean if item.code == "TEX010"], ["passed"])

    @clean_case("TEX016", "TEX017", "TEX018", "TEX019")
    def test_distorted_includegraphics_unnumbered_labels_tabular_footnotes_and_unicode(
        self,
    ) -> None:
        self.write("refs.bib", "@article{a\u00a0b, title={Zero\u200bWidth}}\n")
        self.write("fig.png", "fake")
        self.document(
            "\\usepackage{graphicx}\n",
            "\\includegraphics[width=3cm,height=2cm]{fig.png}\n"
            "\\includegraphics[width=3cm,height=2cm,keepaspectratio]{fig.png}\n"
            "\\section*{Intro}\\label{sec:star}\n"
            "\\begin{equation*}x=1\\label{eq:star}\\end{equation*}\n"
            "\\begin{align}a=1\\nonumber\\label{eq:nonum}\\\\b=2\\label{eq:ok}\\end{align}\n"
            "\\begin{tabular}{l}Cell\\footnote{lost}\\end{tabular}\n"
            "\\begin{tabular}{l}\\begin{minipage}{2cm}Ok\\footnote{kept}\\end{minipage}\\end{tabular}\n"
            "Text with\u200bZWSP and \u202ebidi and \\ref{eq:\u00a0ok}.\n"
            "\\bibliography{refs}\n",
        )
        findings = check_submission_readiness(self.root, "main.tex")
        by_code: dict[str, list[Finding]] = {}
        for item in findings:
            if item.code:
                by_code.setdefault(item.code, []).append(item)
        self.assertEqual(len(by_code["TEX016"]), 1)
        self.assertEqual(len(by_code["TEX017"]), 3)
        self.assertEqual(len(by_code["TEX018"]), 1)
        self.assertGreaterEqual(len(by_code["TEX019"]), 4)

        # Clean document emits none of TEX016-TEX019 (footnotehyper and enclosing minipage
        # both allow \footnote in tabular; tablefootnote does not patch \footnote).
        self.write("clean_refs.bib", "@article{k, title={Clean}}\n")
        self.document(
            "\\usepackage{graphicx}\n\\usepackage{footnotehyper}\n",
            "\\includegraphics[width=3cm,height=2cm,keepaspectratio]{fig.png}\n"
            "\\section{Intro}\\label{sec:ok}\n"
            "\\begin{tabular}{l}Cell\\footnote{ok}\\end{tabular}\n"
            "\\bibliography{clean_refs}\n",
        )
        clean = check_submission_readiness(self.root, "main.tex")
        self.assertFalse({"TEX016", "TEX017", "TEX018", "TEX019"} & {item.code for item in clean})

        # Enclosing minipage wrapping tabular also suppresses TEX018, whereas tablefootnote alone
        # does not suppress ordinary \footnote.
        self.document(
            "\\usepackage{graphicx}\n",
            "\\begin{minipage}{\\linewidth}"
            "\\begin{tabular}{l}Cell\\footnote{ok}\\end{tabular}\\end{minipage}\n",
        )
        mp_codes = {item.code for item in check_submission_readiness(self.root, "main.tex")}
        self.assertNotIn("TEX018", mp_codes)
        self.document(
            "\\usepackage{tablefootnote}\n",
            "\\begin{tabular}{l}Cell\\footnote{dropped}\\end{tabular}\n",
        )
        tf_codes = {item.code for item in check_submission_readiness(self.root, "main.tex")}
        self.assertIn("TEX018", tf_codes)

    @clean_case("TEX020")
    def test_url_hygiene_flags_local_draft_and_nested_special_urls(self) -> None:
        self.document(
            "\\usepackage{hyperref}\n",
            "\\url{www.example.org/paper}\n"
            "\\url{file:///Users/alice/data.csv}\n"
            "\\href{http://localhost:8000/demo}{demo}\n"
            "\\href{https://www.overleaf.com/project/abcdef123456}{draft}\n"
            "\\footnote{\\url{https://example.org/a#b%20c}}\n",
        )
        findings = [
            item
            for item in check_submission_readiness(self.root, "main.tex")
            if item.code == "TEX020"
        ]
        self.assertEqual(
            {item.details["reason"] for item in findings},
            {
                "omits the https:// scheme (starts with www.)",
                "uses a local file:// URI",
                "points to a localhost/loopback address",
                "points to a private Overleaf project URL",
                "contains unescaped % or # inside a nested argument",
            },
        )
        # Clean public HTTPS URL produces zero TEX020 findings.
        self.document(
            "\\usepackage{hyperref}\n",
            "\\url{https://example.org/paper}\n\\footnote{\\url{https://example.org/a\\#b\\%20c}}\n",
        )
        clean = [
            item
            for item in check_submission_readiness(self.root, "main.tex")
            if item.code == "TEX020"
        ]
        self.assertEqual(clean, [])

    def test_dead_regions_scan_and_stripping(self) -> None:
        self.document(
            "\\usepackage{comment}\n",
            "Active text.\n"
            "\\begin{comment}\n% TODO: secret note from Alice\n\\end{comment}\n"
            "\\iffalse\nReviewer 2 complained about Alice.\n\\fi\n"
            "\\ifdraft\nKeep custom conditional.\n\\fi\n",
        )
        # Append trailing notes after \end{document}.
        tex_path = self.root / "main.tex"
        tex_path.write_text(tex_path.read_text() + "\nTrailing draft scratchpad.\n")
        bundle_findings = check_bundle_policies(
            self.root,
            "main.tex",
            SubmissionOptions(scan_dead_regions=True, identity_terms=("Alice",)),
        )
        prv008 = [item for item in bundle_findings if item.code == "PRV008"]
        self.assertEqual(len(prv008), 1)
        self.assertEqual(prv008[0].status, "failed")
        matches = prv008[0].details["matches"]
        assert isinstance(matches, list)
        self.assertEqual({item["kind"] for item in matches}, {"comment_env", "iffalse", "trailing"})
        # Matched private content is never echoed in the report.
        self.assertNotIn("Alice", prv008[0].message + repr(prv008[0].details))

        # Copy-only source transform strips dead regions while keeping active text & \ifdraft.
        plan = plan_source_transforms(
            self.root,
            "main.tex",
            SourceTransformOptions(strip_dead_regions=True),
        )
        rewritten = plan.contents["main.tex"].decode("utf-8")
        self.assertIn("Active text.", rewritten)
        self.assertIn("Keep custom conditional.", rewritten)
        self.assertNotIn("secret note", rewritten)
        self.assertNotIn("Reviewer 2", rewritten)
        self.assertNotIn("Trailing draft scratchpad", rewritten)

        # Clean document passes PRV008.
        self.document("", "Clean active text.\n")
        clean = [
            item
            for item in check_bundle_policies(
                self.root, "main.tex", SubmissionOptions(scan_dead_regions=True)
            )
            if item.code == "PRV008"
        ]
        self.assertEqual([(item.code, item.status) for item in clean], [("PRV008", "passed")])

    def test_camera_ready_boilerplate_revision_colors_and_required_commands(self) -> None:
        self.document(
            "\\usepackage{xcolor}\n\\author{Author Name}\n",
            "Based on Woodstock '18 at University of XYZ (https://anonymous.4open.science/r/abc).\n"
            "\\textcolor{red}{Updated for camera-ready.} \\textcolor{black}{Neutral ok.}\n",
        )
        opts = ManuscriptCheckOptions(
            check_template_boilerplate=True,
            check_revision_colors=True,
            required_commands=("keywords", "ccsdesc"),
        )
        findings = {
            item.code: item for item in check_manuscript_structure(self.root, "main.tex", opts)
        }
        self.assertEqual(findings["MAN020"].status, "failed")
        self.assertEqual(findings["MAN021"].status, "failed")
        self.assertEqual(findings["MAN022"].status, "failed")
        self.assertEqual(findings["MAN022"].details["missing"], ["keywords", "ccsdesc"])

        # Clean camera-ready manuscript passes MAN020, MAN021, MAN022.
        self.document(
            "\\usepackage{xcolor}\n\\author{Ada Lovelace}\n\\keywords{LaTeX}\n\\ccsdesc{Docs}\n",
            "Final text with \\textcolor{black}{neutral emphasis}.\n",
        )
        clean = {
            item.code: item for item in check_manuscript_structure(self.root, "main.tex", opts)
        }
        for code in ("MAN020", "MAN021", "MAN022"):
            self.assertEqual(clean[code].status, "passed", code)

    def test_extra_figure_metadata_decoders_and_lossless_stripping(self) -> None:
        # Build minimal SVG, EPS, TIFF (with Artist + GPS IFD + IFD1 thumbnail), and WebP (XMP).
        svg_bytes = (
            b'<?xml version="1.0"?>'
            b'<svg xmlns="http://www.w3.org/2000/svg" '
            b'xmlns:sodipodi="http://sodipodi.sourceforge.net/DTD/sodipodi-0.dtd" '
            b'sodipodi:docname="/Users/alice/fig.svg">'
            b"<!-- authored by Alice Lab --><title>Plot</title></svg>"
        )
        eps_bytes = b"%!PS-Adobe-3.0 EPSF-3.0\n%%Creator: Alice Lab\n%%Title: /home/alice/g.eps\n"
        # Minimal little-endian TIFF with 2 IFD0 entries (Artist + GPS IFD ptr) and non-zero IFD1.
        artist_val = b"Alice Lab\x00"
        ifd0_offset = 8
        # Header(8) + count(2) + 2*12(24) + next_ifd(4) = 38; artist at 38 -> IFD1 at 48.
        artist_offset = 38
        ifd1_offset = 48
        tiff_bytes = (
            b"II"
            + struct.pack("<HI", 42, ifd0_offset)
            + struct.pack("<H", 2)
            + struct.pack("<HHII", 0x013B, 2, len(artist_val), artist_offset)
            + struct.pack("<HHII", 0x8825, 4, 1, ifd1_offset)
            + struct.pack("<I", ifd1_offset)
            + artist_val
            + struct.pack("<HI", 0, 0)
        )
        xmp_payload = b"<x:xmpmeta>Alice Lab /Users/alice/plot.webp</x:xmpmeta>"
        xmp_chunk = b"XMP " + struct.pack("<I", len(xmp_payload)) + xmp_payload
        if len(xmp_payload) % 2:
            xmp_chunk += b"\x00"
        # EXIF chunk carrying IFD0 + IFD1 thumbnail (per EXIF spec, unlike multi-page TIFF).
        exif_payload = b"Exif\x00\x00" + tiff_bytes
        exif_chunk = b"EXIF" + struct.pack("<I", len(exif_payload)) + exif_payload
        if len(exif_payload) % 2:
            exif_chunk += b"\x00"
        webp_payload = xmp_chunk + exif_chunk
        webp_bytes = b"RIFF" + struct.pack("<I", 4 + len(webp_payload)) + b"WEBP" + webp_payload

        # Minimal PNG with a tEXt metadata chunk and minimal JPEG with a COM segment.
        text_payload = b"Author\x00Alice Lab /Users/alice/shot.png"
        text_chunk = (
            struct.pack(">I", len(text_payload))
            + b"tEXt"
            + text_payload
            + struct.pack(">I", zlib.crc32(b"tEXt" + text_payload) & 0xFFFFFFFF)
        )
        iend_chunk = (
            struct.pack(">I", 0) + b"IEND" + struct.pack(">I", zlib.crc32(b"IEND") & 0xFFFFFFFF)
        )
        png_bytes = png(2) + text_chunk + iend_chunk
        com_body = b"Author: Alice Lab"
        jpeg_bytes = (
            b"\xff\xd8"
            + b"\xff\xfe"
            + struct.pack(">H", len(com_body) + 2)
            + com_body
            + b"\xff\xda\x00\x08\x01\x01\x00\x00?\x00\xff\xd9"
        )

        self.write("a.svg", svg_bytes)
        self.write("b.eps", eps_bytes)
        self.write("c.tif", tiff_bytes)
        self.write("d.webp", webp_bytes)
        self.write("e.png", png_bytes)
        self.write("f.jpg", jpeg_bytes)
        self.document(
            "\\usepackage{graphicx}\n",
            "\\includegraphics{a.svg}\\includegraphics{b.eps}"
            "\\includegraphics{c.tif}\\includegraphics{d.webp}"
            "\\includegraphics{e.png}\\includegraphics{f.jpg}\n",
        )
        findings = {
            item.code: item
            for item in check_image_metadata(
                self.root,
                MetadataPrivacyOptions(image_identity_terms=("Alice Lab",)),
                main="main.tex",
                report_home_paths=True,
            )
        }
        self.assertEqual(findings["PRV103"].status, "failed")
        term_paths = {item["path"] for item in findings["PRV103"].details["matches"]}  # type: ignore[index]
        self.assertEqual(term_paths, {"a.svg", "b.eps", "c.tif", "d.webp", "e.png", "f.jpg"})
        self.assertEqual(findings["PRV104"].status, "failed")
        home_kinds = {item["kind"] for item in findings["PRV104"].details["matches"]}  # type: ignore[index]
        self.assertTrue({"exif_gps", "exif_thumbnail"} <= home_kinds)
        # Multi-page TIFF must NOT be misclassified as an EXIF thumbnail.
        tiff_kinds = {
            item["kind"]
            for item in findings["PRV104"].details["matches"]  # type: ignore[index]
            if item["path"] == "c.tif"
        }
        self.assertEqual(tiff_kinds, {"exif_gps"})

        # PRV106 losslessly strips PNG tEXt and JPEG COM on copies without altering originals.
        plan = plan_metadata_sanitization(
            self.root, MetadataPrivacyOptions(strip_image_metadata=True)
        )
        self.assertEqual([(f.code, f.status) for f in plan.findings], [("PRV106", "passed")])
        self.assertEqual(set(plan.contents), {"e.png", "f.jpg"})
        self.assertNotIn(b"Alice Lab", plan.contents["e.png"])
        self.assertNotIn(b"Alice Lab", plan.contents["f.jpg"])
        # Original files on disk remain completely untouched.
        self.assertIn(b"Alice Lab", (self.root / "e.png").read_bytes())
        self.assertIn(b"Alice Lab", (self.root / "f.jpg").read_bytes())

    def test_metadata_stripping_preserves_apng_chunks_and_jpeg_orientation_across_scans(
        self,
    ) -> None:
        from latexprep.transforms.image_metadata_edits import (
            strip_jpeg_metadata,
            strip_png_metadata,
        )

        text_payload = b"Author\x00Alice Lab /Users/alice/shot.png"
        text_chunk = (
            struct.pack(">I", len(text_payload))
            + b"tEXt"
            + text_payload
            + struct.pack(">I", zlib.crc32(b"tEXt" + text_payload) & 0xFFFFFFFF)
        )
        iend_chunk = (
            struct.pack(">I", 0) + b"IEND" + struct.pack(">I", zlib.crc32(b"IEND") & 0xFFFFFFFF)
        )
        actl_data = struct.pack(">II", 2, 0)
        actl_chunk = (
            struct.pack(">I", len(actl_data))
            + b"acTL"
            + actl_data
            + struct.pack(">I", zlib.crc32(b"acTL" + actl_data) & 0xFFFFFFFF)
        )
        apng = png(2) + actl_chunk + text_chunk + iend_chunk
        stripped_apng, removed_png = strip_png_metadata(apng)
        self.assertEqual(removed_png, 1)
        self.assertIn(b"acTL", stripped_apng)
        self.assertNotIn(b"Alice Lab", stripped_apng)

        com_body = b"Author: Alice Lab"
        orient_exif = (
            b"Exif\x00\x00"
            + struct.pack("<2sHIHHHIHHI", b"II", 42, 8, 1, 0x0112, 3, 1, 6, 0, 0)
            + b"PrivateCamera"
        )
        prog_jpeg = (
            b"\xff\xd8"
            + b"\xff\xe1"
            + struct.pack(">H", len(orient_exif) + 2)
            + orient_exif
            + b"\xff\xda\x00\x04\x00\x00\x12\x34"
            + b"\xff\xfe"
            + struct.pack(">H", len(com_body) + 2)
            + com_body
            + b"\xff\xd9"
        )
        stripped_jpg, removed_jpg = strip_jpeg_metadata(prog_jpeg)
        self.assertEqual(removed_jpg, 2)
        self.assertNotIn(b"PrivateCamera", stripped_jpg)
        self.assertNotIn(b"Alice Lab", stripped_jpg)
        self.assertIn(b"Exif\x00\x00", stripped_jpg)

    @clean_case("TEX021", "PKG009")
    def test_xr_external_documents_and_arxiv_readme_checks(self) -> None:
        self.document(
            "\\usepackage{xr-hyper}\n\\externaldocument[S-]{supp}\n",
            "See \\ref{S-sec:ok} and \\ref{S-sec:missing}.\n",
        )
        # Missing supp.aux triggers TEX021.
        missing = [
            item
            for item in check_submission_readiness(self.root, "main.tex")
            if item.code == "TEX021"
        ]
        self.assertEqual(len(missing), 1)
        self.assertEqual(missing[0].details["kind"], "missing_aux")

        # Present supp.aux with only sec:ok flags S-sec:missing.
        self.write("supp.aux", "\\relax\n\\newlabel{sec:ok}{{S1}{1}}\n")
        mismatch = [
            item
            for item in check_submission_readiness(self.root, "main.tex")
            if item.code == "TEX021"
        ]
        self.assertEqual(len(mismatch), 1)
        self.assertEqual(mismatch[0].details["key"], "S-sec:missing")

        # Mismatched 00README.json triggers PKG009.
        self.write(
            "00README.json",
            json.dumps(
                {
                    "process": {"compiler": "xelatex"},
                    "sources": [{"filename": "other.tex", "usage": "toplevel"}],
                }
            ),
        )
        pkg = [
            item
            for item in check_submission_readiness(self.root, "main.tex", engine="pdflatex")
            if item.code == "PKG009"
        ]
        self.assertEqual(len(pkg), 3)  # toplevel mismatch, missing other.tex, compiler conflict

        # Emitting deterministic 00README.json produces PKG202 passed + valid manifest.
        with tempfile.TemporaryDirectory() as tmp:
            outcome = transform_sources(
                self.root,
                Path(tmp),
                "main.tex",
                Settings(source_transforms=SourceTransformOptions(emit_arxiv_readme=True)),
                {"main.tex"},
                {"00README.json"},
                build_context=StagingBuildContext(resolved_engine="pdflatex"),
            )
            self.assertTrue(
                any(f.code == "PKG202" and f.status == "passed" for f in outcome.findings)
            )
            self.assertEqual(
                (outcome.prepared / "00README.json").read_bytes(),
                build_arxiv_readme_json("main.tex", "pdflatex"),
            )

        # Clean project passes TEX021 and PKG009 with zero findings.
        self.write("supp.aux", "\\relax\n\\newlabel{sec:ok}{{S1}{1}}\n")
        self.write("00README.json", build_arxiv_readme_json("main.tex", "pdflatex"))
        self.document(
            "\\usepackage{xr-hyper}\n\\externaldocument[S-]{supp}\n",
            "See \\ref{S-sec:ok}.\n",
        )
        clean = check_submission_readiness(self.root, "main.tex", engine="pdflatex")
        self.assertFalse({"TEX021", "PKG009"} & {item.code for item in clean})

    def test_submission_text_compare_metadata_cli(self) -> None:
        self.write(
            "main.tex",
            "\\documentclass{article}\n"
            "\\title{A Clean Paper}\n"
            "\\author{Ada Lovelace \\and Grace Hopper}\n"
            "\\begin{document}\n"
            "\\begin{abstract}Great results.\\end{abstract}\n"
            "\\end{document}\n",
        )
        portal = self.root / "portal.json"
        portal.write_text(
            json.dumps(
                {
                    "title": "A Clean Paper",
                    "abstract": "Great results.",
                    "authors": ["Ada Lovelace", "Grace Hopper"],
                }
            ),
            encoding="utf-8",
        )
        runner = CliRunner()
        ok = runner.invoke(
            submission_text_command,
            [str(self.root), "--isolated", "--json", "--compare-metadata", str(portal)],
        )
        self.assertEqual(ok.exit_code, 0, ok.output)
        payload = json.loads(ok.output)
        self.assertTrue(payload["metadata_comparison"]["matched"])

        portal.write_text(
            json.dumps(
                {
                    "title": "Wrong Title",
                    "authors": ["Ada Lovelace"],
                }
            ),
            encoding="utf-8",
        )
        bad = runner.invoke(
            submission_text_command,
            [str(self.root), "--isolated", "--json", "--compare-metadata", str(portal)],
        )
        self.assertEqual(bad.exit_code, 3, bad.output)
        bad_payload = json.loads(bad.output)
        self.assertFalse(bad_payload["metadata_comparison"]["matched"])
        self.assertEqual(
            {item["field"] for item in bad_payload["metadata_comparison"]["mismatches"]},
            {"title", "authors"},
        )

        # Empty or unrecognized portal metadata JSON must NOT report matched=True.
        portal.write_text(json.dumps({"titel": "Misspelled Key"}), encoding="utf-8")
        empty_res = runner.invoke(
            submission_text_command,
            [str(self.root), "--isolated", "--json", "--compare-metadata", str(portal)],
        )
        self.assertEqual(empty_res.exit_code, 3, empty_res.output)
        self.assertFalse(json.loads(empty_res.output)["metadata_comparison"]["matched"])

    def test_dead_regions_preserve_else_branch_ignore_macro_endinput_and_compose_with_merge(
        self,
    ) -> None:
        from latexprep.checks.submission.cross_doc_and_arxiv import build_arxiv_readme_json
        from latexprep.core.errors import PreparationError
        from latexprep.core.options.source_transform_options import SourceTransformOptions
        from latexprep.transforms.source_transform import plan_source_transforms

        self.write("sec.tex", "Section body.\n")
        self.document(
            "",
            "\\iffalse\nDEAD SECRET\n\\else\nLIVE CONTENT\n\\fi\n\\input{sec}\n",
        )
        plan = plan_source_transforms(
            self.root,
            "main.tex",
            SourceTransformOptions(strip_dead_regions=True, merge_inputs=True),
        )
        self.assertIn("main.tex", plan.contents)
        updated = plan.contents["main.tex"].decode("utf-8")
        self.assertNotIn("DEAD SECRET", updated)
        self.assertIn("LIVE CONTENT", updated)
        self.assertIn("Section body.", updated)

        # \endinput inside a macro definition does not truncate the file.
        self.document(
            "\\newcommand{\\stopnow}{\\endinput}\n",
            "Body stays intact.\n",
        )
        plan_macro = plan_source_transforms(
            self.root, "main.tex", SourceTransformOptions(strip_dead_regions=True)
        )
        self.assertEqual(plan_macro.contents, {})

        # Unsupported arXiv engine (lualatex) is rejected by build_arxiv_readme_json.
        with self.assertRaises(PreparationError):
            build_arxiv_readme_json("main.tex", "lualatex")

    def test_nested_xr_aux_input_chain_and_arxiv_readme_schema_and_flat_sync(self) -> None:
        from latexprep.checks.submission.cross_doc_and_arxiv import (
            arxiv_readme_findings,
            build_arxiv_readme_json,
        )
        from latexprep.core.options.source_transform_options import SourceTransformOptions
        from latexprep.core.settings import Settings
        from latexprep.workflow.staging import (
            StagingBuildContext,
            flatten_sources,
            transform_sources,
        )

        # Nested main + companion supp.aux pulling labels from \@input{ch1.aux}.
        self.write("paper/ch1.aux", "\\newlabel{sec:child}{{1}{1}}\n")
        self.write("paper/supp.aux", "\\@input{ch1.aux}\n")
        self.write(
            "paper/main.tex",
            "\\documentclass{article}\n\\usepackage{xr-hyper}\n"
            "\\externaldocument[S-]{supp}\n\\begin{document}\n"
            "See \\ref{S-sec:child}.\n\\end{document}\n",
        )
        xr_findings = [
            f for f in check_submission_readiness(self.root, "paper/main.tex") if f.code == "TEX021"
        ]
        self.assertEqual(xr_findings, [])

        # Invalid 00README.json schema and unsupported compiler emit PKG009 warnings.
        self.write(
            "00README.json",
            json.dumps({"sources": "not-a-list", "process": {"compiler": "lualatex"}}),
        )
        readme_issues = arxiv_readme_findings(self.root, "paper/main.tex", engine="pdflatex")
        self.assertEqual(len(readme_issues), 2)
        self.assertTrue(all(f.severity == "warning" for f in readme_issues))

        # Flattening regenerates emitted 00README.json so toplevel matches flat main.tex.
        import tempfile

        with tempfile.TemporaryDirectory() as tmp_work:
            tmp_root = Path(tmp_work)
            nested_src = tmp_root / "src"
            (nested_src / "paper").mkdir(parents=True)
            (nested_src / "paper" / "main.tex").write_text(
                "\\documentclass{article}\n\\begin{document}\nHello.\n\\end{document}\n",
                encoding="utf-8",
            )
            work = tmp_root / "work"
            work.mkdir()
            settings = Settings(
                layout="flat",
                source_transforms=SourceTransformOptions(emit_arxiv_readme=True),
            )
            staged = transform_sources(
                nested_src,
                work,
                "paper/main.tex",
                settings,
                {"paper/main.tex"},
                set(),
                build_context=StagingBuildContext(resolved_engine="pdflatex"),
            )
            flat = flatten_sources(staged.prepared, work, "paper/main.tex", settings)
            self.assertEqual(flat.main, "main.tex")
            self.assertEqual(
                (flat.root / "00README.json").read_bytes(),
                build_arxiv_readme_json("main.tex", "pdflatex"),
            )


if __name__ == "__main__":
    unittest.main()
