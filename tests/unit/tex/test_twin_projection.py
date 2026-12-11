r"""Unit tests for lossless LaTeX-to-twin inline projection and escaping."""

from __future__ import annotations

import unittest

from latexprep.core.twin_model import TwinExportOptions, TwinFormat
from latexprep.tex.analysed_source import reuse_or_analyse
from latexprep.tex.twin_projection import (
    ProjectionContext,
    escape_for_latex,
    project_segmentation,
    project_tex_block,
    render_twin_document,
    reproject_block_for_sync,
)
from latexprep.tex.twin_segments import segment_document
from tests.support import ProjectTestCase


class TwinProjectionTests(ProjectTestCase):
    r"""Verify .txt and .md inline projections, CharOrigin maps and LaTeX escaping."""

    def _project_fixture(self, fmt: TwinFormat):
        project = self.write_project(
            {
                "main.tex": (
                    "\\documentclass{article}\n"
                    "\\newcommand{\\tool}{NEMI}\n"
                    "\\begin{document}\n"
                    "\\section{Overview}\\label{sec:ov}\n\n"
                    "In \\tool, \\citet{smith2024} show \\emph{fast} and \\textbf{bold} "
                    "gains~\\cite{smith2024,jones2025} in Section~\\ref{sec:ov}, "
                    "\\cref{fig:one} and \\eqref{eq:one}. "
                    "Run \\texttt{my\\_cmd --pct 50\\%\\allowbreak{} ok}, see "
                    "\\url{https://example.org} and \\href{https://a.test}{the portal}, "
                    "with $n = 10$ and \\(x + y\\). "
                    "Accents: caf\\'e, na\\\"ive, fa\\c{c}ade, ``quoted'' --- and -- end"
                    "\\footnote{A footnote.}. % trailing comment\n\n"
                    "\\begin{figure}\\caption{A diagram.}\\label{fig:one}\\end{figure}\n"
                    "\\begin{equation}\\label{eq:one}x=1\\end{equation}\n"
                    "\\bibliography{refs}\n"
                    "\\end{document}\n"
                ),
                "main.aux": (
                    r"\newlabel{sec:ov}{{II}{1}{Overview}{section.2}{}}" + "\n"
                    r"\newlabel{fig:one}{{3}{2}{Diagram}{figure.3}{}}" + "\n"
                    r"\newlabel{eq:one}{{4}{2}{}{equation.4}{}}" + "\n"
                    r"\bibcite{smith2024}{1}" + "\n"
                    r"\bibcite{jones2025}{2}" + "\n"
                ),
                "refs.bib": (
                    "@article{smith2024, author={Jane Smith}, title={A}, year={2024}}\n"
                    "@article{jones2025, author={Bob Jones}, title={B}, year={2025}}\n"
                ),
            }
        )
        analysis = reuse_or_analyse(project, "main.tex", None)
        opts = TwinExportOptions(format=fmt)
        seg = segment_document(analysis, opts)
        blocks = project_segmentation(seg, fmt)
        return seg, blocks

    def test_txt_projection_produces_natural_prose_without_stray_backslashes(self) -> None:
        seg, blocks = self._project_fixture("txt")
        para = next(b for b in blocks if b.kind == "paragraph")
        self.assertIn("NEMI", para.twin_orig)
        self.assertIn("Smith [1]", para.twin_orig)
        self.assertIn("fast and bold gains [1, 2]", para.twin_orig)
        self.assertIn("Section II", para.twin_orig)
        self.assertIn("Figure 3", para.twin_orig)
        self.assertIn("(4)", para.twin_orig)
        self.assertIn("my_cmd --pct 50% ok", para.twin_orig)
        self.assertIn("https://example.org", para.twin_orig)
        self.assertIn("the portal", para.twin_orig)
        self.assertIn("X1", para.twin_orig)
        self.assertIn("X2", para.twin_orig)
        self.assertIn("caf\u00e9", para.twin_orig)
        self.assertIn("na\u00efve", para.twin_orig)
        self.assertIn("fa\u00e7ade", para.twin_orig)
        self.assertIn("\u00b9", para.twin_orig)
        self.assertNotIn("\\", para.twin_orig)
        self.assertEqual(len(para.comments), 1)

        reproj = reproject_block_for_sync(para, "txt", seg.macros)
        self.assertEqual(reproj.twin_text, para.twin_orig)
        self.assertEqual(len(reproj.origins), len(reproj.twin_text))

        rendered = render_twin_document(blocks)
        self.assertIn("Overview", rendered)
        self.assertIn("Footnote 1: A footnote.", rendered)

    def test_md_projection_emits_markdown_markers_and_footnotes(self) -> None:
        seg, blocks = self._project_fixture("md")
        para = next(b for b in blocks if b.kind == "paragraph")
        self.assertIn("*fast*", para.twin_orig)
        self.assertIn("**bold**", para.twin_orig)
        self.assertIn("`my_cmd --pct 50% ok`", para.twin_orig)
        self.assertIn("[^1]", para.twin_orig)

        reproj = reproject_block_for_sync(para, "md", seg.macros)
        self.assertEqual(reproj.twin_text, para.twin_orig)

        rendered = render_twin_document(blocks)
        self.assertIn("## Overview", rendered)
        self.assertIn("> **Footnote 1:** A footnote.", rendered)

    def test_escape_for_latex_handles_specials_and_typography(self) -> None:
        self.assertEqual(escape_for_latex("50% & $10 #1 _a {b}"), r"50\% \& \$10 \#1 \_a \{b\}")
        self.assertEqual(
            escape_for_latex("a~b^c\\d"),
            r"a\textasciitilde{}b\textasciicircum{}c\textbackslash{}d",
        )
        self.assertEqual(escape_for_latex("a \u2014 b \u2013 c"), "a --- b -- c")
        self.assertEqual(escape_for_latex("\u201chi\u201d \u2018ok\u2019"), "``hi'' `ok'")
        self.assertEqual(escape_for_latex("wait\u2026\u00a0go"), r"wait\ldots{} go")

    def test_accents_cleverrefs_citations_wrappers_math_and_opaque_commands(self) -> None:
        project = self.write_project(
            {
                "main.tex": (
                    "\\documentclass{article}\n"
                    "\\begin{document}\n"
                    "\\section{Methods}\\label{sec:m}\n\n"
                    "Line one ends here.\n"
                    "Line two has \\textit{ital}, \\textsc{Caps}, \\mbox{box}, "
                    "\\cref{fig:a,fig:b}, \\crefrange{fig:a}{fig:b}, \\autoref{sec:m}, "
                    "\\cite[p.~5]{k1}, \\citeauthor{k1}, \\citep{k2}, "
                    "$x$ and $a + b$, \\unknownmacro{arg}, "
                    "\\`a \\^e \\~n \\=o \\.z \\v{s} \\u{a} \\H{o} \\r{a} \\ss{} \\ae{} \\oe{} "
                    "\\o{} \\l{} \\aa{} \\ldots{} \\, \\; \\- \\% \\& \\$ \\# \\_ \\{ \\} "
                    "and `single'.\n\n"
                    "\\begin{figure}\\caption{A}\\label{fig:a}\\end{figure}\n"
                    "\\begin{figure}\\caption{B}\\label{fig:b}\\end{figure}\n"
                    "\\bibliography{refs}\n"
                    "\\end{document}\n"
                ),
                "refs.bib": (
                    "@article{k1, author={Ada Lovelace}, title={T1}, year={2021}}\n"
                    "@article{k2, author={Alan Turing}, title={T2}, year={2022}}\n"
                ),
            }
        )
        analysis = reuse_or_analyse(project, "main.tex", None)
        seg = segment_document(analysis, TwinExportOptions(format="txt"))
        blocks = project_segmentation(seg, "txt")
        para = next(b for b in blocks if b.kind == "paragraph")
        self.assertTrue(para.sentence_per_line)
        self.assertIn("ital", para.twin_orig)
        self.assertIn("Caps", para.twin_orig)
        self.assertIn("Figures 1 and 2", para.twin_orig)
        self.assertIn("Figures 1 to 2", para.twin_orig)
        self.assertIn("Section 1", para.twin_orig)
        self.assertIn("Lovelace", para.twin_orig)
        self.assertIn("x", para.twin_orig)
        self.assertIn("\u00e0", para.twin_orig)
        self.assertIn("\u00ea", para.twin_orig)
        self.assertIn("\u00f1", para.twin_orig)
        self.assertIn("\u00df", para.twin_orig)
        self.assertIn("% & $ # _ { }", para.twin_orig)

        reproj = reproject_block_for_sync(para, "txt", seg.macros)
        self.assertEqual(reproj.twin_text, para.twin_orig)

    def test_crlf_verb_commented_brace_multicite_pageref_escapes_and_opaque_args(self) -> None:
        raw_tex = (
            b"\\documentclass{article}\r\n"
            b"\\begin{document}\r\n"
            b"\\section{Intro}\\label{sec:i}\r\n\r\n"
            b"Line one has \\verb|50%| and \\cites{a}{b} on page~\\pageref{sec:i}.\r\n"
            b"Escapes \\textasciitilde{} \\textasciicircum{} \\textbackslash{} and "
            b"\\emph{word % }\r\nstill inside} plus \\custom{low}{high} and line\\\\break.\r\n"
            b"Bare {group} here.\r\n"
            b"\\end{document}\r\n"
        )
        project = self.write_project(
            {
                "main.tex": raw_tex,
                "main.aux": (
                    r"\newlabel{sec:i}{{1}{21}{Intro}{section.1}{}}" + "\n"
                    r"\bibcite{a}{1}" + "\n"
                    r"\bibcite{b}{2}" + "\n"
                ),
            }
        )
        analysis = reuse_or_analyse(project, "main.tex", None)
        seg = segment_document(analysis, TwinExportOptions(format="txt"))
        blocks = project_segmentation(seg, "txt")
        para = next(b for b in blocks if b.kind == "paragraph")
        # No bare \r leaked into twin_orig
        self.assertNotIn("\r", para.twin_orig)
        # \verb|50%| does not swallow rest of paragraph
        self.assertIn("50%", para.twin_orig)
        # \cites{a}{b} captured both keys in one slot
        self.assertIn("[1, 2]", para.twin_orig)
        # \pageref uses page number (21), not section counter (1)
        self.assertIn("page 21.", para.twin_orig)
        # Escapes project back to plain ~ ^ \
        self.assertIn("Escapes ~ ^ \\", para.twin_orig)
        # Commented closing brace inside \emph did not close early
        self.assertIn("word still inside", para.twin_orig)
        # \custom{low}{high} captured its arguments inside the opaque slot
        self.assertNotIn("low", para.twin_orig)
        self.assertNotIn("high", para.twin_orig)
        self.assertTrue(any(s.raw_tex == r"\custom{low}{high}" for s in para.slots))
        # \\ line break is protected as an opaque slot
        self.assertTrue(any(s.raw_tex == r"\\" for s in para.slots))
        # Bare grouping braces recorded as brace anchors
        self.assertTrue(any(a.kind == "brace" for a in para.anchors))

    def test_inline_literals_and_comments_inside_slots_stay_opaque(self) -> None:
        """Contain masked text inside one slot, including within structural arguments."""
        for protected in (
            "\\begin{comment}\nprivate words\n\\end{comment}",
            r"\lstinline[language=TeX]|private words|",
            r"\mintinline{tex}|private words|",
            "\\texttt{code % private words\nstill inside}",
            "\\href{https://example.org}{text % private words\nurl}",
            r"\verb|private words",
        ):
            with self.subTest(protected=protected):
                projected = project_tex_block(
                    f"Before {protected}\nafter.", ProjectionContext(format="txt")
                )
                self.assertEqual(projected.twin_text, "Before [K1] after.")
                self.assertEqual([slot.raw_tex for slot in projected.slots], [protected])

    def test_masked_delimiters_do_not_end_groups_or_math(self) -> None:
        """Ignore punctuation inside comments and literals when finding slot boundaries."""
        for raw in (
            "Before $x % $ private\n+ y$ after.",
            "Before \\(x % \\) private\n+ y\\) after.",
            r"Before \emph{sample \lstinline|}private|} after.",
        ):
            with self.subTest(raw=raw):
                projected = project_tex_block(raw, ProjectionContext(format="txt"))
                self.assertNotIn("private", projected.twin_text)
                self.assertTrue(projected.twin_text.endswith(" after."))

    def test_lex_and_projection_edge_cases_simple_math_backticks_and_malformed_constructs(
        self,
    ) -> None:
        from latexprep.tex._twin_lex import (
            format_inline_code,
            read_braced,
            read_command_name,
            read_optional,
            simple_math_token,
        )

        # _twin_lex direct edge cases: unclosed braces/brackets, comments in [opt], simple math
        self.assertIsNone(read_braced("{unclosed", 0))
        self.assertIsNone(read_optional("[unclosed", 0))
        opt = read_optional("[a \\] {nested} % comment\n b]", 0)
        self.assertIsNotNone(opt)
        assert opt is not None
        self.assertIn("b", opt[0])
        self.assertEqual(format_inline_code("a`b", "md"), "`` a`b ``")
        self.assertEqual(simple_math_token(r"\leq"), "≤")
        self.assertEqual(simple_math_token(r"2 \times 3"), "2×3")
        self.assertEqual(read_command_name("\\", 0), ("", 1, False))

        # Projection edge cases: simple math, multicite global prenote, citeauthor, pageref
        # fallback, malformed \verb/\href/\cite/\ref/\emph/\footnote, unclosed $, accent fallback
        raw = (
            r"Math $\leq$ and $2 \times 3$ and \cites(See)[p. 1]{k1}[p. 2]{k2} by \citeauthor{k1}. "
            r"Fallback page \pageref{missing} and \texttt{a`b}. "
            r"Malformed \verb|unclosed "
        )
        ctx = ProjectionContext(format="md", citation_authors={"k1": "Lovelace"})
        proj = project_tex_block(raw, ctx)
        self.assertIn("≤", proj.twin_text)
        self.assertIn("2×3", proj.twin_text)
        self.assertIn("[1, 2]", proj.twin_text)
        self.assertIn("Lovelace", proj.twin_text)
        self.assertIn("`` a`b ``", proj.twin_text)

        raw_bad = (
            r"Unclosed $x and \cite bad \ref bad \emph bad \href{only} \href bad "
            r"\footnote bad \'{1} and \verb" + "\nnext line and \\"
        )
        proj_bad = project_tex_block(raw_bad, ProjectionContext(format="txt"))
        self.assertIn("Unclosed $x", proj_bad.twin_text)
        self.assertGreaterEqual(len(proj_bad.slots), 5)


if __name__ == "__main__":
    unittest.main()
