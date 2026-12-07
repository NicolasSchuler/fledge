"""Planning source transformations: comment removal, input merging and bibliography inlining."""

from __future__ import annotations

import unittest
from typing import Any
from unittest.mock import patch

from latexprep.core.errors import PreparationError
from latexprep.core.findings import has_blockers
from latexprep.tex.tex_lexer import ParseLimitExceeded, scan_source_commands
from latexprep.tex.tex_spans import conditional_spans
from latexprep.transforms.source_transform import (
    SUPPRESS_INCLUDED_PDF_INFORMATION,
    SourceTransformOptions,
    plan_source_transforms,
)
from latexprep.workflow.config_loader import load_settings
from tests.support import ProjectTestCase


class SourceTransformTests(ProjectTestCase):
    """Plans of comment removal, input merging and bibliography inlining.

    A plan proposes no edit when the sources exceed the lexical bounds, cannot be parsed or form an
    incomplete graph; a combined proposal is atomic, and invalid options are rejected.
    """

    def plan(self, **options):
        """Plan the transformations of ``main.tex`` in the test project.

        Args:
            **options: The fields of the :class:`SourceTransformOptions` to use.

        Returns:
            The transformation plan.
        """
        return plan_source_transforms(self.root, "main.tex", SourceTransformOptions(**options))

    def test_exceeding_the_lexical_bounds_blocks_every_transformation(self) -> None:
        self.write("main.tex", "\\documentclass{article}\n\\input{body}\n")
        self.write("body.tex", "Body.\n")
        exceeded = ParseLimitExceeded("command_count", 0)
        with patch(
            "latexprep.transforms.source_transform.scan_source_commands", side_effect=exceeded
        ):
            plan = self.plan(merge_inputs=True)
        self.assertTrue(has_blockers(plan.findings))
        self.assertEqual((plan.contents, plan.removals, plan.changes), ({}, set(), []))
        self.assertIn("bounded literal parsing limits", plan.findings[-1].message)

    def test_comment_removal_names_the_files_that_could_not_be_parsed(self) -> None:
        self.write("main.tex", "\\documentclass{article}\n% note\n")
        self.write("broken.tex", b"caf\xe9")
        plan = self.plan(comment_policy="all")
        problem = next(f for f in plan.findings if f.code == "TEX201" and f.path is None)
        self.assertIn("broken.tex", problem.message)
        self.assertEqual(problem.details["files"], ["broken.tex"])
        self.assertTrue(problem.suggestion)
        self.assertEqual((plan.contents, plan.changes), ({}, []))

    def test_an_incomplete_graph_blocks_merging_and_inlining_in_the_same_way(self) -> None:
        self.write("main.tex", "\\documentclass{article}\n\\input{missing}\n\\bibliography{refs}\n")
        self.write("main.bbl", "\\begin{thebibliography}{1}\\end{thebibliography}\n")
        for code, options in (
            ("TEX202", {"merge_inputs": True}),
            ("TEX203", {"inline_bibliography": "main.bbl"}),
        ):
            with self.subTest(code=code):
                plan = self.plan(**options)
                problem = next(f for f in plan.findings if f.code == code)
                self.assertEqual(problem.status, "failed")
                self.assertIn("complete unambiguous literal dependency graph", problem.message)
                self.assertEqual((plan.contents, plan.removals), ({}, set()))

    def test_a_graph_with_only_unfollowed_constructs_is_inconclusive_not_failed(self) -> None:
        self.write("main.tex", "\\documentclass{article}\n\\include{body}\n")
        self.write("body.tex", "Body.\n")
        problem = next(f for f in self.plan(merge_inputs=True).findings if f.code == "TEX202")
        self.assertEqual(problem.status, "inconclusive")

    def test_a_comment_line_between_input_and_its_file_is_merged(self) -> None:
        self.write("main.tex", "\\documentclass{article}\n\\input\n% the body\n{body}\n")
        self.write("body.tex", "Body.\n")
        plan = self.plan(merge_inputs=True)
        self.assertFalse(has_blockers(plan.findings), plan.findings)
        self.assertEqual(plan.removals, {"body.tex"})
        self.assertIn(b"Body.", plan.contents["main.tex"])

    def test_comment_removal(self) -> None:
        original = (
            b"\xef\xbb\xbf% Copyright Example\r\n% Permission to redistribute.\r\n"
            b"\\documentclass{article}\r\n%!TeX program = pdflatex\r\n"
            b"one% TODO private draft\r\ntwo \\% still text\r\n"
            b"% ordinary public note\r\n\\verb|% private literal|\r\n"
            b"\\begin{verbatim}\r\n% TODO literal\r\n\\end{verbatim}\r\n"
        )
        self.write("main.tex", original)
        plan = self.plan(comment_policy="private")
        self.assertFalse(has_blockers(plan.findings), plan.findings)
        updated = plan.contents["main.tex"]
        self.assertIn(b"one%\r\ntwo \\% still text", updated)
        self.assertIn(b"% ordinary public note", updated)
        self.assertIn(b"% Permission to redistribute.", updated)
        self.assertIn(b"%!TeX program", updated)
        self.assertIn(b"% TODO literal", updated)
        self.assertIn(b"% private literal", updated)
        self.assertEqual(updated.count(b"\r\n"), original.count(b"\r\n"))
        self.assertTrue(updated.startswith(b"\xef\xbb\xbf"))
        self.assertEqual(plan.originals["main.tex"], original)
        self.assertEqual((self.root / "main.tex").read_bytes(), original)
        self.assertEqual(next(f for f in plan.findings if f.code == "TEX201").status, "passed")
        all_comments = self.plan(comment_policy="all")
        self.assertNotIn(b"ordinary public note", all_comments.contents["main.tex"])
        self.write("main.tex", "\\documentclass{article}\nText.\n")
        clean = self.plan(comment_policy="all")
        self.assertEqual(clean.contents, {})
        self.assertEqual(clean.findings[0].details["removed_comments"], 0)
        self.write("main.tex", "\\documentclass{article}\n\\begin{verbatim}\n% TODO note\n")
        blocked = self.plan(comment_policy="all")
        self.assertTrue(has_blockers(blocked.findings))
        self.assertEqual(blocked.contents, {})
        self.assertEqual(
            next(f for f in blocked.findings if f.code == "TEX201").status, "inconclusive"
        )

    def test_comment_significant_percent_and_formatter_protection(self) -> None:
        self.write(
            "main.tex",
            "\\documentclass{article}\nA% remove me\nB\n"
            "% ordinary standalone comment\nC\n% tex-fmt: off\n"
            "% TODO retained in protected block\n% tex-fmt: on\n",
        )
        result = self.plan(comment_policy="all")
        self.assertFalse(has_blockers(result.findings), result.findings)
        self.assertIn(b"A%\nB\n%\nC\n", result.contents["main.tex"])
        self.assertIn(b"% TODO retained in protected block", result.contents["main.tex"])
        self.write("main.tex", "\\documentclass{article}\n\\catcode`\\%=12\n% private\n")
        self.assertTrue(has_blockers(self.plan(comment_policy="private").findings))

    def test_comment_removal_only_edits_document_sources(self) -> None:
        self.write("main.tex", "\\documentclass{local/template}\n% TODO note\nText.\n")
        self.write(
            "local/template.cls",
            "\\ProvidesClass{template}\n% TODO internal note\n\\LoadClass{article}\n",
        )
        plan = self.plan(comment_policy="all")
        self.assertFalse(has_blockers(plan.findings), plan.findings)
        self.assertEqual(set(plan.contents), {"main.tex"})
        self.assertNotIn(b"TODO note", plan.contents["main.tex"])
        self.assertEqual({finding.path for finding in plan.findings}, {"main.tex"})

    def test_merge_inputs(self) -> None:
        original = (
            "\\documentclass{article}\n\\begin{document}\n\\input{parts/body}\n\\end{document}\n"
        )
        self.write("main.tex", original)
        self.write("parts/body.tex", "Body.\n\\input{details}\n")
        self.write("details.tex", "Details.\n")
        plan = self.plan(merge_inputs=True)
        self.assertFalse(has_blockers(plan.findings), plan.findings)
        self.assertIn(b"Body.\nDetails.\n", plan.contents["main.tex"])
        self.assertNotIn(b"\\input", plan.contents["main.tex"])
        self.assertEqual(plan.removals, {"parts/body.tex", "details.tex"})
        self.assertEqual(plan.removal_originals["details.tex"], b"Details.\n")
        self.assertEqual(next(f for f in plan.findings if f.code == "TEX202").status, "passed")
        self.assertEqual((self.root / "main.tex").read_text(), original)
        self.assertTrue((self.root / "parts/body.tex").exists())
        self.write("main.tex", "\\documentclass{article}\n\\include{details}\n")
        blocked = self.plan(merge_inputs=True)
        self.assertTrue(has_blockers(blocked.findings))
        self.assertEqual(blocked.contents, {})
        self.assertEqual(blocked.removals, set())
        self.assertEqual(
            next(f for f in blocked.findings if f.code == "TEX202").status, "inconclusive"
        )
        self.write("main.tex", "\\documentclass{article}\n\\input{missing}\n")
        missing = self.plan(merge_inputs=True)
        self.assertTrue(has_blockers(missing.findings))
        self.assertEqual(next(f for f in missing.findings if f.code == "TEX202").status, "failed")

    def test_merge_cannot_remove_an_input_still_read_by_a_package(self) -> None:
        self.write(
            "main.tex",
            "\\documentclass{article}\n\\usepackage{local}\n\\input{shared}\n",
        )
        self.write("local.sty", "\\ProvidesPackage{local}\n\\input{shared}\n")
        self.write("shared.tex", "Shared text.\n")

        plan = self.plan(merge_inputs=True)

        self.assertTrue(has_blockers(plan.findings), plan.findings)
        self.assertEqual((plan.contents, plan.removals), ({}, set()))
        problem = next(f for f in plan.findings if f.code == "TEX202")
        self.assertEqual(problem.path, "local.sty")
        self.assertIn("shared.tex", problem.message)
        self.assertIn(r"unrewritten \input", problem.message)

    def test_merge_rejects_inline_execution_and_retains_comments(self) -> None:
        self.write("main.tex", "\\documentclass{article}\nText \\input{body} after.\n")
        self.write("body.tex", "Body.\n")
        self.assertTrue(has_blockers(self.plan(merge_inputs=True).findings))
        self.write("main.tex", "\\documentclass{article}\n\\input{body}% retained note\n")
        plan = self.plan(merge_inputs=True)
        self.assertFalse(has_blockers(plan.findings))
        self.assertIn(b"Body.\n% retained note\n", plan.contents["main.tex"])
        self.write("main.tex", "\\documentclass{article}\n\\input% Copyright retained\n{ body }\n")
        wrapped = self.plan(merge_inputs=True)
        self.assertFalse(has_blockers(wrapped.findings), wrapped.findings)
        self.assertIn(b"% Copyright retained\nBody.\n", wrapped.contents["main.tex"])
        self.write("body.tex", "Body without newline")
        self.assertTrue(has_blockers(self.plan(merge_inputs=True).findings))

    def test_inline_bibliography(self) -> None:
        main = (
            "\\documentclass{article}\n\\begin{document}\n"
            "\\bibliography{references}\n\\end{document}\n"
        )
        bbl = "\\begin{thebibliography}{1}\n\\bibitem{key} Reference.\n\\end{thebibliography}\n"
        self.write("main.tex", main)
        self.write("references.bib", "@article{key,title={Reference}}")
        self.write("main.bbl", bbl)
        plan = self.plan(inline_bibliography="main.bbl")
        self.assertFalse(has_blockers(plan.findings), plan.findings)
        self.assertIn(bbl.encode(), plan.contents["main.tex"])
        self.assertNotIn(b"\\bibliography", plan.contents["main.tex"])
        self.assertEqual(next(f for f in plan.findings if f.code == "TEX203").status, "passed")
        self.assertEqual((self.root / "main.tex").read_text(), main)
        missing = self.plan(inline_bibliography="missing.bbl")
        self.assertEqual(next(f for f in missing.findings if f.code == "TEX203").status, "failed")
        self.assertEqual(missing.contents, {})
        self.write("main.bbl", "\\refsection{0}\n\\entry{key}{article}{}\n")
        unsupported = self.plan(inline_bibliography="main.bbl")
        self.assertEqual(
            next(f for f in unsupported.findings if f.code == "TEX203").status, "inconclusive"
        )
        self.assertEqual(unsupported.contents, {})

    def test_same_line_literal_content_prevents_standalone_line_transforms(self) -> None:
        self.write("body.tex", "Body.\n")
        self.write("references.bib", "@misc{key,title={Reference}}")
        self.write(
            "main.bbl",
            "\\begin{thebibliography}{1}\n\\bibitem{key} Reference.\n\\end{thebibliography}\n",
        )
        for command, options in (
            (r"\input{body}", {"merge_inputs": True}),
            (r"\bibliography{references}", {"inline_bibliography": "main.bbl"}),
        ):
            with self.subTest(command=command):
                self.write(
                    "main.tex",
                    "\\documentclass{article}\n\\begin{document}\n"
                    + command
                    + "\\verb|literal % text|\n\\end{document}\n",
                )
                plan = self.plan(**options)
                self.assertTrue(has_blockers(plan.findings))
                self.assertEqual(plan.contents, {})

    def test_combined_proposal_is_atomic_when_any_transform_is_unresolved(self) -> None:
        self.write("main.tex", "\\documentclass{article}\n% TODO remove\n\\include{body}\n")
        self.write("body.tex", "Body.\n")
        plan = self.plan(comment_policy="all", merge_inputs=True)
        self.assertTrue(has_blockers(plan.findings))
        self.assertEqual(
            (plan.contents, plan.originals, plan.removals, plan.changes), ({}, {}, set(), [])
        )
        self.assertIn(b"TODO", (self.root / "main.tex").read_bytes())

    def test_invalid_options_are_rejected(self) -> None:
        invalid_options: tuple[dict[str, Any], ...] = (
            {"comment_policy": "delete-lines"},
            {"merge_inputs": "yes"},
            {"inline_bibliography": "../private.bbl"},
            {"filename_overrides": (("main.tex", "a.tex"), ("main.tex", "b.tex"))},
        )
        for options in invalid_options:
            with self.subTest(options=options), self.assertRaises(PreparationError):
                SourceTransformOptions(**options)


class SuppressionTests(ProjectTestCase):
    """The line that keeps included PDFs' information out of the built PDF (TEX204)."""

    def plan(self, **options):
        """Plan the suppression, with further transformations from ``options``, for ``main.tex``."""
        return plan_source_transforms(
            self.root,
            "main.tex",
            SourceTransformOptions(suppress_included_pdf_information=True, **options),
        )

    def test_line_follows_leading_comments_and_shows_in_the_changes(self) -> None:
        source = (
            "%!TEX program = lualatex\r\n% private note\r\n\r\n"
            "\\documentclass{article}\r\n\\begin{document}Text.\\end{document}\r\n"
        )
        original = self.write("main.tex", source).read_bytes()
        plan = self.plan(comment_policy="all")
        expected = (
            "%!TEX program = lualatex\r\n%\r\n\r\n"
            + SUPPRESS_INCLUDED_PDF_INFORMATION
            + "\\documentclass{article}\r\n\\begin{document}Text.\\end{document}\r\n"
        )
        # In front of \documentclass, so that findings about the prepared copy keep the
        # original's line numbers.
        self.assertEqual(expected.count("\n"), source.count("\n"))
        self.assertEqual(plan.contents["main.tex"].decode(), expected)
        self.assertEqual(plan.originals["main.tex"], original)
        self.assertEqual((self.root / "main.tex").read_bytes(), original)
        (change,) = plan.changes
        self.assertIn("+" + SUPPRESS_INCLUDED_PDF_INFORMATION, change.diff or "")
        (finding,) = [item for item in plan.findings if item.code == "TEX204"]
        self.assertEqual((finding.status, finding.path, finding.line), ("passed", "main.tex", 4))
        self.assertTrue(finding.details["inserted"])
        # Both engines' primitives are guarded, so XeLaTeX and older engines ignore the line,
        # and without an \\if...\\fi conditional the prepared sources stay free of
        # conditional control flow, which would leave the manuscript checks inconclusive.
        self.assertIn("\\@ifundefined{pdfvariable}", SUPPRESS_INCLUDED_PDF_INFORMATION)
        self.assertIn("\\@ifundefined{pdfsuppressptexinfo}", SUPPRESS_INCLUDED_PDF_INFORMATION)
        commands = scan_source_commands(SUPPRESS_INCLUDED_PDF_INFORMATION)
        self.assertEqual(conditional_spans(commands), [])

    def test_existing_settings_and_unreadable_main_are_respected(self) -> None:
        self.write("main.tex", "\\pdfsuppressptexinfo=-1\n\\documentclass{article}\n")
        plan = self.plan()
        self.assertEqual((plan.contents, plan.changes), ({}, []))
        (finding,) = plan.findings
        self.assertEqual((finding.code, finding.status), ("TEX204", "passed"))
        self.assertFalse(finding.details["inserted"])
        # A setting inside a comment does not count.
        self.write("main.tex", "% \\pdfsuppressptexinfo=-1\n\\documentclass{article}\n")
        self.assertIn(SUPPRESS_INCLUDED_PDF_INFORMATION.encode(), self.plan().contents["main.tex"])
        self.write("main.tex", b"\\documentclass{article}caf\xe9")
        unreadable = self.plan()
        self.assertTrue(has_blockers(unreadable.findings))
        self.assertEqual((unreadable.contents, unreadable.changes), ({}, []))

    def test_line_follows_document_metadata_declaration_without_shifting_lines(self) -> None:
        source = (
            "% leading comment\n"
            "\\DocumentMetadata{\n"
            "  lang=en,\n"
            "  tagging=on,\n"
            "}\n"
            "\\documentclass{article}\n"
            "\\begin{document}Text.\\end{document}\n"
        )
        self.write("main.tex", source)
        plan = self.plan()
        result = plan.contents["main.tex"].decode()
        self.assertTrue(result.startswith("% leading comment\n\\DocumentMetadata{\n"))
        self.assertIn(SUPPRESS_INCLUDED_PDF_INFORMATION + "\\documentclass{article}\n", result)
        self.assertEqual(result.count("\n"), source.count("\n"))
        (finding,) = [item for item in plan.findings if item.code == "TEX204"]
        self.assertEqual((finding.status, finding.line), ("passed", 6))

    def test_anonymous_review_preset_suppresses_included_pdf_information(self) -> None:
        review = load_settings(None, {}, preset="anonymous-review")
        self.assertTrue(review.source_transforms.suppress_included_pdf_information)
        self.assertFalse(
            load_settings(None, {}).source_transforms.suppress_included_pdf_information
        )


if __name__ == "__main__":
    unittest.main()
