"""Unit tests for shared prose projection (``tex.prose_projection``)."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from latexprep.checks.style.support import StyleContext
from latexprep.tex.analysed_source import reuse_or_analyse
from latexprep.tex.prose_projection import extract_prose_projection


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
