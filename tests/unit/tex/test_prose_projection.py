"""Unit tests for shared prose projection (``tex.prose_projection``)."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from latexprep.checks.style.support import StyleContext
from latexprep.tex.analysed_source import reuse_or_analyse
from latexprep.tex.prose_projection import (
    _combine_hints,
    _display_math_trailing_punct,
    _SegmentAccumulator,
    _write_placeholder,
    extract_prose_projection,
)


def _expand(tex_body: str):
    """Analyse a temporary single-file LaTeX project and return its ExpandedDocument."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "main.tex").write_text(tex_body, encoding="utf-8")
        analysed = reuse_or_analyse(root, "main.tex", None)
        assert analysed.expanded is not None
        return analysed.expanded


class ProseProjectionTests(unittest.TestCase):
    """Verify prose, clean_prose and annotated segments invariants."""

    def test_prose_clean_prose_and_segments_alignment(self) -> None:
        source = (
            "\\documentclass{article}\n"
            "\\title{Hidden Preamble}\n"
            "\\begin{document}\n"
            "\\section{Introduction}\n"
            "We show \\emph{teh} value $x + y$ in Figure~\\ref{fig:1} \\cite{a2024}.\n"
            "\\begin{equation}\n"
            "E = mc^2\n"
            "\\end{equation}\n"
            "Display $$a + b$$ and \\href{https://example.org}{link text}.\n"
            "\\end{document}\n"
        )
        doc = _expand(source)
        proj = extract_prose_projection(doc)
        ctx = StyleContext(doc)

        # 1. Exact parity with StyleContext.prose and display_dollars.
        self.assertEqual(proj.prose, ctx.prose)
        self.assertEqual(proj.display_dollars, ctx.display_dollars)
        self.assertEqual(len(proj.display_dollars), 1)

        # 2. clean_prose preserves exact character length, newlines, and prose offsets.
        self.assertEqual(len(proj.clean_prose), len(doc.text))
        self.assertEqual(
            [i for i, c in enumerate(proj.clean_prose) if c == "\n"],
            [i for i, c in enumerate(doc.text) if c == "\n"],
        )
        self.assertNotIn("\\section", proj.clean_prose)
        self.assertNotIn("\\emph", proj.clean_prose)
        self.assertNotIn("\\cite", proj.clean_prose)
        self.assertNotIn("{", proj.clean_prose)
        self.assertNotIn("~", proj.clean_prose)
        self.assertIn("Introduction", proj.clean_prose)
        self.assertIn("teh", proj.clean_prose)
        self.assertIn("link text", proj.clean_prose)
        self.assertNotIn("example.org", proj.clean_prose)
        self.assertNotIn("Hidden Preamble", proj.clean_prose)
        # Offset of "teh" in clean_prose matches document.text verbatim.
        self.assertEqual(proj.clean_prose.index("teh"), doc.text.index("teh"))
        self.assertEqual(proj.clean_prose.index("link text"), doc.text.index("link text"))

        # 3. Annotated segments partition document.text[body_start:] verbatim.
        rebuilt = "".join(seg.raw for seg in proj.segments)
        self.assertEqual(rebuilt, doc.text[proj.body_start :])
        interpreted = "".join(
            seg.raw if seg.kind == "text" else seg.interpret_as for seg in proj.segments
        )
        self.assertIn("Introduction", interpreted)
        self.assertIn("We show teh value X in Figure 1 [1].", interpreted)
        self.assertIn("link text", interpreted)
        self.assertNotIn("E = mc^2", interpreted)
        self.assertNotIn("a + b", interpreted)

    def test_backslash_parity_spacing_accents_and_lazy_projection(self) -> None:
        source = (
            "\\documentclass{article}\n"
            "\\begin{document}\n"
            "First line\\\\$x$ following prose.\n"
            "Price is \\$5 and \\\\(not math) stays visible.\n"
            "See et al.\\ show 10\\,km by Erd\\H{o}s.\n"
            "\\end{document}\n"
        )
        doc = _expand(source)
        proj = extract_prose_projection(doc)
        self.assertIn("following prose.", proj.prose)
        self.assertIn("following prose.", proj.clean_prose)
        self.assertIn("stays visible.", proj.clean_prose)
        interpreted = "".join(
            seg.raw if seg.kind == "text" else seg.interpret_as for seg in proj.segments
        )
        self.assertIn("X following prose.", interpreted)
        self.assertIn("et al. show 10 km by Erdos.", interpreted)

        # Lazy mode skips clean_prose and segments while matching prose/display_dollars.
        lazy = extract_prose_projection(doc, include_clean=False, include_segments=False)
        self.assertEqual(lazy.prose, proj.prose)
        self.assertEqual(lazy.display_dollars, proj.display_dollars)
        self.assertEqual(lazy.clean_prose, "")
        self.assertEqual(lazy.segments, ())

        # Adjacent ties coalesce in linear time without losing raw partition fidelity.
        ties_doc = _expand(
            "\\documentclass{article}\n\\begin{document}\n" + "~" * 5000 + "ok.\n\\end{document}\n"
        )
        ties_proj = extract_prose_projection(ties_doc)
        self.assertEqual(
            "".join(s.raw for s in ties_proj.segments), ties_doc.text[ties_proj.body_start :]
        )

    def test_dead_regions_masked_across_all_views_and_else_preserved(self) -> None:
        source = (
            "\\documentclass{article}\n"
            "\\begin{document}\n"
            "Visible intro.\n"
            "\\iffalse\n"
            "SECRET_DRAFT_ONLY teh\n"
            "\\else\n"
            "Live alternative branch.\n"
            "\\fi\n"
            "\\iffalse ANOTHER_SECRET \\fi\n"
            "\\begin{comment}\n"
            "COMMENT_ENV_SECRET\n"
            "\\end{comment}\n"
            "\\end{document}\n"
        )
        doc = _expand(source)
        proj = extract_prose_projection(doc)
        for view in (proj.prose, proj.clean_prose):
            self.assertNotIn("SECRET_DRAFT_ONLY", view)
            self.assertNotIn("ANOTHER_SECRET", view)
            self.assertNotIn("COMMENT_ENV_SECRET", view)
            self.assertIn("Visible intro.", view)
            self.assertIn("Live alternative branch.", view)
        interpreted = "".join(
            seg.raw if seg.kind == "text" else seg.interpret_as for seg in proj.segments
        )
        self.assertNotIn("SECRET_DRAFT_ONLY", interpreted)
        self.assertNotIn("ANOTHER_SECRET", interpreted)
        self.assertNotIn("COMMENT_ENV_SECRET", interpreted)
        self.assertIn("Live alternative branch.", interpreted)
        # Raw concatenation of segments still matches document.text[body_start:] verbatim.
        self.assertEqual("".join(s.raw for s in proj.segments), doc.text[proj.body_start :])

    def test_inplace_placeholders_inline_composition_and_non_prose_env_skipping(self) -> None:
        source = (
            "\\documentclass{article}\n"
            "\\begin{document}\n"
            "Let $x \\in \\mathbb{R}^n$ be a vector.\n"
            "In \\cref{sec:method}, \\citet{smith2024} use \\ac{CNN} and \\acp{GPU}.\n"
            "It takes \\SI{5}{\\second} with \\texttt{run_all} and \\nocite{hidden}.\n"
            'Good\\footnote{See details.} and hyphen\\-ation in R\\&D by Schr\\"odinger.\n'
            "Look at \\enquote{quoted teh} and \\textcolor{red}{red prose}.\n"
            "\\begin{longtable}{ll}\n"
            "\\caption{Longtable caption prose.}\n"
            "ResNet50 & 92.3 \\\\\n"
            "\\end{longtable}\n"
            "\\begin{tikzpicture}\n"
            "\\draw (0,0) -- (1,1) node {TIKZ_NODE_TOKEN};\n"
            "\\end{tikzpicture}\n"
            "We define\n"
            "\\begin{equation}\n"
            "  E = mc^2.\n"
            "\\end{equation}\n"
            "Next sentence.\n"
            "\\end{document}\n"
        )
        doc = _expand(source)
        proj = extract_prose_projection(doc)
        self.assertEqual(len(proj.clean_prose), len(doc.text))
        self.assertEqual(
            [i for i, c in enumerate(proj.clean_prose) if c == "\n"],
            [i for i, c in enumerate(doc.text) if c == "\n"],
        )
        self.assertIn("X be a vector.", proj.clean_prose)
        self.assertIn("Section 1,", proj.clean_prose)
        self.assertIn("Author use", proj.clean_prose)
        self.assertIn("term and", proj.clean_prose)
        self.assertIn("terms.", proj.clean_prose)
        self.assertIn("5 with", proj.clean_prose)
        self.assertIn("code and", proj.clean_prose)
        self.assertNotIn("run_all", proj.clean_prose)
        self.assertNotIn("hidden", proj.clean_prose)
        self.assertIn("(See details.)", proj.clean_prose)
        self.assertIn("hyphenation", proj.clean_prose)
        self.assertIn("R&D", proj.clean_prose)
        self.assertIn("Schrödinger.", proj.clean_prose)
        self.assertIn("quoted teh", proj.clean_prose)
        self.assertIn("red prose", proj.clean_prose)
        self.assertIn("Longtable caption prose.", proj.clean_prose)
        self.assertNotIn("ResNet50", proj.clean_prose)
        self.assertNotIn("TIKZ_NODE_TOKEN", proj.clean_prose)
        self.assertTrue(proj.placeholder_spans)

        # Annotated segments match the same improvements and preserve pre-break hints.
        interpreted = "".join(
            seg.raw if seg.kind == "text" else seg.interpret_as for seg in proj.segments
        )
        self.assertIn("Good (See details.)", interpreted)
        self.assertIn("Section 1, Author use term and terms.", interpreted)
        self.assertIn("5 with code and .", interpreted)
        self.assertIn("Longtable caption prose.", interpreted)
        self.assertNotIn("ResNet50", interpreted)
        self.assertNotIn("TIKZ_NODE_TOKEN", interpreted)
        self.assertIn("X.\n\n", interpreted)

    def test_physical_column_and_analysed_source_projection_cache(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "child.tex").write_text("Child teh line.\n", encoding="utf-8")
            (root / "main.tex").write_text(
                "\\documentclass{article}\n"
                "\\begin{document}\n"
                "Prefix \\input{child} suffix.\n"
                "\\end{document}\n",
                encoding="utf-8",
            )
            analysed = reuse_or_analyse(root, "main.tex", None)
            first = analysed.prose_projection
            second = analysed.prose_projection
            self.assertIs(first, second)
            doc = analysed.expanded
            teh_offset = doc.text.index("teh")
            # "Child teh" has "teh" at physical column 7 of child.tex (1-based), not main.tex.
            self.assertEqual(doc.location(teh_offset), ("child.tex", 1))
            self.assertEqual(doc.physical_column(teh_offset), 7)

    def test_projection_inline_letters_accents_math_and_segment_helpers(self) -> None:
        source = (
            "\\documentclass{article}\n"
            "\\begin{document}\n"
            'Adjacent $a$$b$ and \\oe{} with {\\aa} plus {\\"o} and co\\-op\\-erate.\n'
            'Invalid accent \\"1 and \\"{ab} remain safe.\n'
            "\\begin{equation*}\nx = 1,\n\\end{equation*}\n"
            "\\end{document}\n"
        )
        doc = _expand(source)
        proj = extract_prose_projection(doc)
        self.assertEqual(len(proj.clean_prose), len(doc.text))
        self.assertIn("œ", proj.clean_prose)
        self.assertIn("å", proj.clean_prose)
        self.assertIn("ö", proj.clean_prose)
        self.assertIn("cooperate", proj.clean_prose)
        self.assertEqual(_display_math_trailing_punct("\\begin{equation*}x\\end{equation*}"), "")
        self.assertEqual(_display_math_trailing_punct("malformed"), "")

        # _write_placeholder edge cases: empty, multiline, and too-narrow candidates.
        spans: list[tuple[int, int]] = []
        buf: list[str] = list("a\n   ")
        _write_placeholder(buf, 2, 2, ("1",), spans)
        _write_placeholder(buf, 1, 2, ("1",), spans)
        _write_placeholder(buf, 0, 5, ("toolong", "ok"), spans)
        self.assertEqual("".join(buf), "a\n ok")
        self.assertEqual(spans, [(0, 5)])

        # _combine_hints and _SegmentAccumulator paragraph-break preservation.
        self.assertEqual(_combine_hints("", "x"), "x")
        self.assertEqual(_combine_hints("x", ""), "x")
        self.assertEqual(_combine_hints(".\n\na", "b\n\nc"), ".\n\nc")
        acc = _SegmentAccumulator()
        acc.add("markup", "", "ignored")
        acc.add("markup", "m1", ".\n\npre")
        acc.add("markup", "m2", "post")
        segs = acc.finish()
        self.assertEqual(len(segs), 1)
        self.assertEqual(segs[0].interpret_as, ".\n\nprepost")

    def test_dead_regions_nested_iffalse_trailing_and_removal_spans(self) -> None:
        from latexprep.tex.dead_regions import dead_region_removal_spans, find_dead_regions

        tex = (
            "\\documentclass{article}\n"
            "\\begin{document}\n"
            "\\iffalse\n"
            "\\iftrue nested \\fi\n"
            "\\else\n"
            "Live text.\n"
            "\\fi\n"
            "Inline \\iffalse dead \\fi end.\r\n"
            "\\iffalse crlf\r\n\\fi\r\n"
            "\\endinput same-line tail\n"
        )
        regions = find_dead_regions(tex)
        kinds = [r.kind for r in regions]
        self.assertIn("iffalse", kinds)
        self.assertIn("trailing", kinds)
        spans = dead_region_removal_spans(tex, regions)
        self.assertTrue(spans)
        # Empty if_exceptions skips \iffalse when exempted; comment inside verbatim skipped.
        self.assertEqual(find_dead_regions("\\iffalse a \\fi", if_exceptions=("iffalse",)), [])
        self.assertEqual(
            find_dead_regions(
                "\\begin{verbatim}\n\\begin{comment}x\\end{comment}\n\\end{verbatim}"
            ),
            [],
        )

    def test_nested_dead_branch_in_else_and_math_iff_are_masked(self) -> None:
        source = (
            "\\documentclass{article}\n"
            "\\begin{document}\n"
            "\\iffalse OLD_SECRET \\else Public text \\iffalse NESTED_SECRET\\fi. \\fi\n"
            "\\iffalse HIDDEN_IFF $a \\iff b$ STILL_HIDDEN \\fi\n"
            "Visible tail.\n"
            "\\end{document}\n"
        )
        doc = _expand(source)
        proj = extract_prose_projection(doc)
        for view in (proj.prose, proj.clean_prose):
            self.assertNotIn("OLD_SECRET", view)
            self.assertNotIn("NESTED_SECRET", view)
            self.assertNotIn("HIDDEN_IFF", view)
            self.assertNotIn("STILL_HIDDEN", view)
            self.assertIn("Public text", view)
            self.assertIn("Visible tail.", view)
        interpreted = "".join(
            seg.raw if seg.kind == "text" else seg.interpret_as for seg in proj.segments
        )
        self.assertNotIn("NESTED_SECRET", interpreted)
        self.assertNotIn("STILL_HIDDEN", interpreted)
        self.assertIn("Public text", interpreted)

    def test_inline_composition_respects_macro_and_opaque_boundaries(self) -> None:
        source = (
            "\\documentclass{article}\n"
            "\\begin{document}\n"
            "hy\\-phen\\cite{Smith} word\n"
            "caf\\'e\\footnote{See more.}\n"
            'G\\"odel\\cite{g31}\n'
            '\\emph{\\"a}\n'
            "\\href{https://example.com/foo\\_bar}{the repo}\n"
            "\\texttt{foo\\_bar}-style and \\texttt{a\\ref{b}}.\n"
            "$95\\%$-quantile and $\\H{o} + \\ss{}$.\n"
            "\\begin{equation}\n50\\% \\v{x} \\texttt{y}\n\\end{equation}\n"
            'Schr\\"{o}dinger.\n'
            "\\end{document}\n"
        )
        doc = _expand(source)
        proj = extract_prose_projection(doc)
        self.assertEqual(len(proj.clean_prose), len(doc.text))
        self.assertNotIn("\\c", proj.clean_prose)
        self.assertNotIn("\\f", proj.clean_prose)
        self.assertIn("hyphen", proj.clean_prose)
        self.assertIn("(See more.)", proj.clean_prose)
        self.assertIn("Gödel", proj.clean_prose)
        self.assertIn("ä", proj.clean_prose)
        self.assertIn("the repo", proj.clean_prose)
        self.assertIn("code-style", proj.clean_prose)
        self.assertNotIn("co1e", proj.clean_prose)
        self.assertNotIn("%", proj.clean_prose)
        self.assertNotIn("ő", proj.clean_prose)
        self.assertNotIn("ß", proj.clean_prose)
        self.assertNotIn("x\u030c", proj.clean_prose)
        # Left-padded composed word maps back to physical column 1 via to_source_offset.
        clean_pos = proj.clean_prose.index("Schrödinger")
        mapped = proj.to_source_offset(clean_pos)
        self.assertEqual(doc.physical_column(mapped), 1)
