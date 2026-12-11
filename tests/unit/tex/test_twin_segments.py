r"""Unit tests for multi-file prose twin segmentation and metadata extraction."""

from __future__ import annotations

import unittest

from latexprep.core.errors import PreparationError
from latexprep.core.twin_model import TwinExportOptions
from latexprep.tex._twin_metadata import (
    extract_citation_authors,
    extract_zero_arg_macros,
    read_aux_metadata,
)
from latexprep.tex.analysed_source import reuse_or_analyse
from latexprep.tex.twin_segments import segment_document
from tests.support import ProjectTestCase


class TwinMetadataTests(ProjectTestCase):
    r"""Aux file parsing, zero-arg macro discovery and BibTeX author labels."""

    def test_read_aux_metadata_parses_labels_bibcites_and_nested_inputs(self) -> None:
        project = self.write_project(
            {
                "main.tex": "\\documentclass{article}\n\\begin{document}Hi\\end{document}\n",
                "main.aux": (
                    r"\relax" + "\n"
                    r"\newlabel{sec:intro}{{\mbox {II-A}}{2}{Intro}{section.2.1}{}}" + "\n"
                    r"\newlabel{tab:results}{{I}{4}{Results}{table.1}{}}" + "\n"
                    r"\newlabel{fig:arch}{{3}{5}{}{figure.3}{}}" + "\n"
                    r"\bibcite{smith2024}{7}" + "\n"
                    r"\@input{sections/sub.aux}" + "\n"
                    r"\@input{../outside.aux}" + "\n"
                ),
                "sections/sub.aux": r"\newlabel{eq:loss}{{4}{6}{}{equation.4}{}}" + "\n",
            }
        )
        meta = read_aux_metadata(project, "main.tex")
        self.assertEqual(meta.aux_used, "main.aux")
        self.assertIsNotNone(meta.aux_sha256)
        self.assertEqual(meta.labels["sec:intro"], "II-A")
        self.assertEqual(meta.label_families["sec:intro"], "Section")
        self.assertEqual(meta.labels["tab:results"], "I")
        self.assertEqual(meta.label_families["tab:results"], "Table")
        self.assertEqual(meta.labels["fig:arch"], "3")
        self.assertEqual(meta.label_families["fig:arch"], "Figure")
        self.assertEqual(meta.labels["eq:loss"], "4")
        self.assertEqual(meta.label_families["eq:loss"], "Equation")
        self.assertEqual(meta.bibcites["smith2024"], "7")

        empty = read_aux_metadata(project, "main.tex", use_aux=False)
        self.assertIsNone(empty.aux_used)
        self.assertEqual(empty.labels, {})

        with self.assertRaisesRegex(PreparationError, "missing.aux"):
            read_aux_metadata(project, "main.tex", aux_path=project / "missing.aux")

    def test_zero_arg_macros_ignore_class_package_and_internal_definitions(self) -> None:
        project = self.write_project(
            {
                "custom.sty": (
                    "\\ProvidesPackage{custom}\n"
                    "\\newcommand{\\pkgmacro}{FromPackage}\n"
                    "\\newcommand{\\@internal}{Hidden}\n"
                ),
                "main.tex": (
                    "\\documentclass{article}\n"
                    "\\usepackage{custom}\n"
                    "\\newcommand{\\tool}{NEMI}\n"
                    "\\newcommand{\\witharg}[1]{#1}\n"
                    "\\newcommand{\\nonlit}{\\textbf{X}}\n"
                    "\\begin{document}\n"
                    "We build \\tool.\n"
                    "\\end{document}\n"
                ),
            }
        )
        analysis = reuse_or_analyse(project, "main.tex", None)
        macros = extract_zero_arg_macros(analysis, configured=(("extra", "Custom"),))
        self.assertEqual(macros.get("tool"), "NEMI")
        self.assertEqual(macros.get("extra"), "Custom")
        self.assertNotIn("pkgmacro", macros)
        self.assertNotIn("@internal", macros)
        self.assertNotIn("witharg", macros)
        self.assertNotIn("nonlit", macros)

    def test_citation_authors_formats_single_pair_and_et_al(self) -> None:
        project = self.write_project(
            {
                "main.tex": (
                    "\\documentclass{article}\n\\begin{document}\n"
                    "\\cite{one,two,three}\n"
                    "\\bibliography{refs}\n\\end{document}\n"
                ),
                "refs.bib": (
                    "@article{one, author={Ada Lovelace}, title={A}, year={2020}}\n"
                    "@article{two, author={Ada Lovelace and Alan Turing}, title={B}, year={2021}}\n"
                    "@article{three, author={Ada Lovelace and Alan Turing and Grace Hopper}, "
                    "title={C}, year={2022}}\n"
                ),
            }
        )
        analysis = reuse_or_analyse(project, "main.tex", None)
        authors = extract_citation_authors(analysis)
        self.assertEqual(authors["one"], "Lovelace")
        self.assertEqual(authors["two"], "Lovelace and Turing")
        self.assertEqual(authors["three"], "Lovelace et al.")


class TwinSegmentationTests(ProjectTestCase):
    r"""Multi-file segmentation, exclusions, captions, footnotes, lists and safety."""

    def test_multi_file_segmentation_extracts_all_block_kinds_and_preserves_unmasked_raw(
        self,
    ) -> None:
        project = self.write_project(
            {
                "main.tex": (
                    "\\documentclass{article}\n"
                    "\\title{A Clean Study}\n"
                    "\\begin{document}\n"
                    "\\maketitle\n"
                    "\\begin{abstract}\n"
                    "We study systems at \\url{https://example.org/a}. % inline note\n"
                    "\\end{abstract}\n"
                    "\\begin{IEEEkeywords}\n"
                    "software, testing\n"
                    "\\end{IEEEkeywords}\n"
                    "\\input{sections/body}\n"
                    "\\end{document}\n"
                ),
                "sections/body.tex": (
                    "\\section{Introduction}\\label{sec:intro}\n\n"
                    "First paragraph\\footnote{Detached note text.} continues here.\n\n"
                    "\\iffalse\nDead draft paragraph.\n\\else\nLive else branch.\n\\fi\n\n"
                    "\\begin{itemize}\n"
                    "  \\item First bullet item.\n"
                    "  \\item Second bullet item.\n"
                    "\\end{itemize}\n\n"
                    "\\begin{figure}[t]\n"
                    "  \\begin{tikzpicture}\\draw (0,0) -- (1,1);\\end{tikzpicture}\n"
                    "  \\caption{System overview.}\\label{fig:sys}\n"
                    "\\end{figure}\n\n"
                    "\\begin{equation}\\label{eq:e}\n"
                    "  E = mc^2\n"
                    "\\end{equation}\n\n"
                    "\\begin{table}[t]\n"
                    "  \\caption{Benchmark numbers.}\\label{tab:bench}\n"
                    "  \\begin{tabular}{ll}A & B \\\\\\end{tabular}\n"
                    "\\end{table}\n"
                ),
            }
        )
        analysis = reuse_or_analyse(project, "main.tex", None)
        seg = segment_document(analysis, TwinExportOptions())
        kinds = [b.kind for b in seg.blocks]
        self.assertIn("title", kinds)
        self.assertIn("abstract_header", kinds)
        self.assertIn("heading", kinds)
        self.assertIn("paragraph", kinds)
        self.assertIn("footnote", kinds)
        self.assertIn("list_item", kinds)
        self.assertIn("caption", kinds)

        abstract_blocks = [b for b in seg.blocks if "https://example.org/a" in b.raw_tex]
        self.assertEqual(len(abstract_blocks), 1)
        self.assertIn("% inline note", abstract_blocks[0].raw_tex)

        joined = "\n".join(b.raw_tex for b in seg.blocks)
        self.assertNotIn("software, testing", joined)
        self.assertNotIn("tikzpicture", joined)
        self.assertNotIn("A & B", joined)
        self.assertNotIn("Dead draft paragraph", joined)

        fn_blocks = [b for b in seg.blocks if b.kind == "footnote"]
        self.assertEqual(len(fn_blocks), 1)
        self.assertEqual(fn_blocks[0].footnote_number, 1)
        self.assertEqual(fn_blocks[0].file, "sections/body.tex")

        self.assertEqual(seg.fallback_labels["sec:intro"], "1")
        self.assertEqual(seg.fallback_labels["fig:sys"], "1")
        self.assertEqual(seg.fallback_labels["tab:bench"], "1")
        self.assertEqual(seg.fallback_labels["eq:e"], "1")
        self.assertGreaterEqual(seg.skipped.dead_regions, 1)

    def test_options_toggle_captions_footnotes_headings_and_lists(self) -> None:
        project = self.write_project(
            {
                "main.tex": (
                    "\\documentclass{article}\n\\begin{document}\n"
                    "\\section{One}\n"
                    "Plain text\\footnote{Note}.\n\n"
                    "\\begin{itemize}\\item Bullet\\end{itemize}\n\n"
                    "\\begin{figure}\\caption{Cap}\\end{figure}\n"
                    "\\end{document}\n"
                )
            }
        )
        analysis = reuse_or_analyse(project, "main.tex", None)
        opts = TwinExportOptions(
            include_captions=False,
            include_footnotes=False,
            include_headings=False,
            include_lists=False,
        )
        seg = segment_document(analysis, opts)
        self.assertEqual([b.kind for b in seg.blocks], ["paragraph"])

    def test_segmentation_refuses_non_utf8_source_file(self) -> None:
        project = self.write_project(
            {
                "main.tex": (
                    b"\\documentclass{article}\n\\begin{document}\nCaf\xe9.\n\\end{document}\n"
                ),
            }
        )
        analysis = reuse_or_analyse(project, "main.tex", None)
        with self.assertRaisesRegex(PreparationError, "not valid UTF-8"):
            segment_document(analysis, TwinExportOptions())

    def test_aux_edge_cases_external_aux_nested_footnotes_and_display_math(self) -> None:
        external_aux = self.write(
            "external.aux",
            (
                r"\newlabel{fig:prefixonly}{{2}{3}}" + "\n"
                r"\newlabel{unknownkey}{{9}{3}}" + "\n"
                r"\newlabel{bad}notbraced" + "\n"
                r"\newlabel{unclosed}{{1" + "\n"
                r"\newlabel{empty}{}" + "\n"
                r"\bibcite{bad}notbraced" + "\n"
                r"\@input{missing_sub.aux}" + "\n"
            ),
        )
        project = self.write_project(
            {
                "main.tex": (
                    "\\documentclass{article}\n\\begin{document}\n"
                    "\\paragraph{Run-in Heading}\n"
                    "Text with nested\\footnote{Outer \\footnote{Inner} note.} here.\n\n"
                    "\\[ a = b \\]\n\n"
                    "$$ c = d $$\n\n"
                    "\\begin{enumerate}\n"
                    "  \\item[A] First enumerated item.\n"
                    "\\end{enumerate}\n\n"
                    "\\captionof{table}{Captionof title.}\\label{tab:co}\n"
                    "\\subcaption{Subcaption title.}\n"
                    "\\cite{edonly,noauth}\n"
                    "\\bibliography{refs}\n"
                    "\\end{document}\n"
                ),
                "refs.bib": (
                    "@book{edonly, editor={Grace Hopper}, title={Book}, year={2020}}\n"
                    "@misc{noauth, title={Anonymous}, year={2021}}\n"
                ),
            }
        )
        meta = read_aux_metadata(project, "main.tex", aux_path=external_aux)
        self.assertEqual(meta.aux_used, "external.aux")
        self.assertEqual(meta.labels["fig:prefixonly"], "2")
        self.assertEqual(meta.label_families["fig:prefixonly"], "Figure")
        self.assertNotIn("bad", meta.labels)
        self.assertNotIn("unclosed", meta.labels)
        self.assertNotIn("empty", meta.labels)

        analysis = reuse_or_analyse(project, "main.tex", None)
        authors = extract_citation_authors(analysis)
        self.assertEqual(authors["edonly"], "Hopper")
        self.assertNotIn("noauth", authors)

        seg = segment_document(analysis, TwinExportOptions(), aux_path=external_aux)
        self.assertGreaterEqual(seg.skipped.non_syncable_blocks, 1)
        joined = "\n".join(b.raw_tex for b in seg.blocks)
        self.assertNotIn("a = b", joined)
        self.assertNotIn("c = d", joined)
        self.assertIn("Captionof title.", joined)
        self.assertIn("Subcaption title.", joined)
        self.assertIn("First enumerated item.", joined)

    def test_aux_natbib_ams_pages_limits_symlink_and_redefined_macros_and_declared_bib(
        self,
    ) -> None:
        from unittest.mock import patch

        from latexprep.tex import _twin_metadata

        # 1. Natbib bibcite, AMS.1 anchor, page numbers, per-file aux limit and symlink refusal
        project = self.write_project(
            {
                "main.tex": (
                    "\\documentclass{article}\n"
                    "\\newcommand{\\ambig}{First}\n"
                    "\\renewcommand{\\ambig}{Second}\n"
                    "\\newcommand{\\clean}{Stable}\n"
                    "\\begin{document}\n"
                    "\\iffalse\n\\title{Dead Draft Title}\n\\fi\n"
                    "\\title{Live Paper Title}\n"
                    "\\section{Intro}\n{\\itshape Epigraph text.}\n\n"
                    "\\noindent{\\textbf{Lead.}} Body prose.\n\n"
                    "\\iffalse\n\\begin{figure}\\caption{Dead caption.}\\end{figure}\n\\fi\n"
                    "\\begin{figure}\\caption{Live caption.\\footnote{Cap note.}}\\end{figure}\n"
                    "Paragraph with long\\footnote{First part.\n\nSecond part.} footnote "
                    "and \\cite{k1}.\n"
                    "\\bibliography{active}\n"
                    "\\end{document}\n"
                ),
                "active.bib": "@article{k1, author={Ada Lovelace}, title={T}, year={2025}}\n",
                "archived.bib": "@article{k1, author={Wrong Author}, title={T}, year={2020}}\n",
                "main.aux": (
                    r"\newlabel{eq:a}{{5}{21}{Eq}{AMS.1}{}}" + "\n"
                    r"\bibcite{k1}{{7}{2025}{{Lovelace}}{{}}}" + "\n"
                    r"\bibcite{k2}{{{}{2024}{{Turing}}{{}}}}"
                    + "\n"
                    + "".join(rf"\@input{{sub{i}.aux}}" + "\n" for i in range(6))
                ),
                **{
                    f"sub{i}.aux": rf"\newlabel{{l{i}}}{{{{{i}}}{{{i}}}{{S}}{{section.{i}}}{{}}}}"
                    + "\n"
                    for i in range(6)
                },
            }
        )
        with patch.object(_twin_metadata, "_MAX_AUX_FILES", 3):
            meta = read_aux_metadata(project, "main.tex")
        self.assertEqual(meta.label_families["eq:a"], "Equation")
        self.assertEqual(meta.label_pages["eq:a"], "21")
        self.assertEqual(meta.bibcites["k1"], "7")
        self.assertEqual(meta.bibcites["k2"], "Turing 2024")
        # Capped at 3 files total (main.aux + 2 children)
        self.assertLessEqual(sum(1 for k in meta.labels if k.startswith("l")), 2)

        # Symlinked external .aux must be refused
        real_aux = self.write("real.aux", r"\bibcite{a}{1}" + "\n")
        sym_aux = self.root / "link.aux"
        sym_aux.symlink_to(real_aux)
        with self.assertRaisesRegex(PreparationError, "symlinked .aux"):
            read_aux_metadata(project, "main.tex", aux_path=sym_aux)

        # Undeclared archived.bib does not overwrite active.bib author; redefined macro stays opaque
        analysis = reuse_or_analyse(project, "main.tex", None)
        authors = extract_citation_authors(analysis)
        self.assertEqual(authors["k1"], "Lovelace")
        macros = extract_zero_arg_macros(analysis)
        self.assertEqual(macros.get("clean"), "Stable")
        self.assertNotIn("ambig", macros)

        # Segmentation: live title (not dead draft), no dead caption, heading uses arg 0,
        # \noindent doesn't swallow {\textbf{Lead.}}, footnote numbers stay synchronized
        seg = segment_document(analysis, TwinExportOptions())
        titles = [b for b in seg.blocks if b.kind == "title"]
        self.assertEqual(len(titles), 1)
        self.assertEqual(titles[0].raw_tex, "Live Paper Title")
        captions = [b for b in seg.blocks if b.kind == "caption"]
        self.assertEqual(len(captions), 1)
        self.assertIn("Live caption.", captions[0].raw_tex)
        headings = [b for b in seg.blocks if b.kind == "heading"]
        self.assertEqual(headings[0].raw_tex, "Intro")
        all_raw = "\n".join(b.raw_tex for b in seg.blocks)
        self.assertIn(r"\textbf{Lead.}", all_raw)
        footnotes = [b for b in seg.blocks if b.kind == "footnote"]
        self.assertEqual([f.footnote_number for f in footnotes], [1, 2])
        self.assertIn("Second part.", footnotes[1].raw_tex)


if __name__ == "__main__":
    unittest.main()
