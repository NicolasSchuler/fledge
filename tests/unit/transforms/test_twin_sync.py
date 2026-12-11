r"""Unit tests for four-tier twin reconciliation, alignment, Tier-3 safety and verification."""

from __future__ import annotations

import unittest
from collections.abc import Mapping
from dataclasses import replace
from pathlib import Path

from latexprep.core.errors import PreparationError
from latexprep.core.twin_model import TwinExportOptions, TwinFormat
from latexprep.transforms.twin_export import ExportedTwin, build_twin_export
from latexprep.transforms.twin_sync import (
    check_source_freshness,
    plan_twin_sync,
    read_twin_file,
    verify_patched_sources,
)
from tests.support import ProjectTestCase


class TwinSyncTests(ProjectTestCase):
    r"""Exercise Tiers 1-4, structural alignment, footnotes, comments and verification."""

    def _export(
        self,
        files: Mapping[str, str | bytes],
        *,
        fmt: TwinFormat = "txt",
        use_aux: bool = True,
    ) -> tuple[Path, ExportedTwin]:
        project = self.write_project(files)
        exported = build_twin_export(
            project,
            "main.tex",
            f"main.twin.{fmt}",
            TwinExportOptions(format=fmt),
            use_aux=use_aux,
        )
        return project, exported

    def test_tier1_identity_and_invisible_unicode_stripping(self) -> None:
        project, exported = self._export(
            {
                "main.tex": (
                    "\\documentclass{article}\n\\begin{document}\n"
                    "Hello \\emph{world} from \\cite{k1}.\n"
                    "\\end{document}\n"
                )
            }
        )
        noisy = "\ufeff" + exported.twin_text.replace("Hello", "Hel\u200blo")
        plan = plan_twin_sync(project, exported.manifest, noisy)
        self.assertEqual(plan.stale_files, ())
        self.assertEqual(plan.patched_texts, {})
        self.assertTrue(all(o.tier == 1 for o in plan.block_outcomes))

    def test_tier2_surgical_edits_escape_specials_and_protect_control_words(self) -> None:
        project, exported = self._export(
            {
                "main.tex": (
                    "\\documentclass{article}\n"
                    "\\newcommand{\\tool}{NEMI}\n"
                    "\\begin{document}\n"
                    "The \\tool system runs \\emph{fast} and saves time~\\cite{a1}. % note\n"
                    "\\end{document}\n"
                )
            }
        )
        edited = exported.twin_text.replace("system runs fast", "engine runs 10% faster")
        edited = edited.replace("NEMI engine", "NEMIengine")
        plan = plan_twin_sync(project, exported.manifest, edited)
        self.assertEqual(plan.block_outcomes[0].tier, 2)
        patched = plan.patched_texts["main.tex"]
        self.assertIn(r"\tool engine", patched)
        self.assertIn(r"\emph{10\% faster}", patched)
        self.assertIn(r"time~\cite{a1}. % note", patched)
        ok_p, ok_c, err = verify_patched_sources(project, "main.tex", plan.patched_texts, fmt="txt")
        self.assertTrue(ok_p, err)
        self.assertTrue(ok_c, err)

    def test_tier3_clause_reorder_bare_ref_disambiguation_and_repeated_slots(self) -> None:
        project, exported = self._export(
            {
                "main.tex": (
                    "\\documentclass{article}\n\\begin{document}\n"
                    "In our benchmark, 100\\% of 10 runs passed with 12 nodes. "
                    "Use \\texttt{v1} before \\texttt{v1}, then \\texttt{v1} again, "
                    "as shown in Table~\\ref{tab:res} and Fig.~\\ref{fig:arch}.\n"
                    "\\end{document}\n"
                ),
                "main.aux": (
                    r"\newlabel{tab:res}{{1}{2}{Res}{table.1}{}}" + "\n"
                    r"\newlabel{fig:arch}{{3}{3}{Arch}{figure.3}{}}" + "\n"
                ),
            }
        )
        # Reorder clauses so Table 1 and Figure 3 (synonym of Fig. 3) move before v1 tokens
        # while plain numbers 100%, 10, 12 stay untouched.
        edited = (
            "As shown in Table 1 and Figure 3, 100% of 10 runs passed with 12 nodes; "
            "apply v1 before v1 and finish with v1.\n"
        )
        plan = plan_twin_sync(project, exported.manifest, edited)
        self.assertEqual(plan.block_outcomes[0].tier, 3)
        patched = plan.patched_texts["main.tex"]
        self.assertIn(r"Table~\ref{tab:res}", patched)
        self.assertIn(r"Figure~\ref{fig:arch}", patched)
        self.assertEqual(patched.count(r"\texttt{v1}"), 3)
        self.assertIn(r"100\% of 10 runs passed with 12 nodes", patched)
        ok_p, ok_c, err = verify_patched_sources(
            project,
            "main.tex",
            plan.patched_texts,
            fmt="txt",
            allow_inline_reorder=True,
        )
        self.assertTrue(ok_p, err)
        self.assertTrue(ok_c, err)

        # Dropping one repeated \texttt{v1} must trigger a Tier-4 conflict
        dropped = (
            "As shown in Table 1 and Figure 3, 100% of 10 runs passed with 12 nodes; "
            "apply v1 before v1 only.\n"
        )
        bad_plan = plan_twin_sync(project, exported.manifest, dropped)
        self.assertEqual(bad_plan.block_outcomes[0].tier, 4)

    def test_tier3_markdown_formatting_and_comment_policies(self) -> None:
        project, exported = self._export(
            {
                "main.tex": (
                    "\\documentclass{article}\n\\begin{document}\n"
                    "First \\emph{italic} and \\textbf{bold} claim~\\cite{c1}. % keep me\n"
                    "Second claim~\\cite{c2}. % fledge: ignore STY301\n"
                    "\\end{document}\n"
                )
            },
            fmt="md",
        )
        lines = exported.twin_text.strip().splitlines()
        # Rewrite the single paragraph (reordering citation)
        edited = (
            "Claim [1] starts with **bold** and *italic* phrasing. Then [2] concludes the point.\n"
        )
        self.assertGreaterEqual(len(lines), 1)
        # Default comment policy is conflict
        plan_conflict = plan_twin_sync(
            project, exported.manifest, edited, comment_policy="conflict"
        )
        self.assertEqual(plan_conflict.block_outcomes[0].tier, 4)
        self.assertEqual(plan_conflict.block_outcomes[0].conflict_code, "inline_comment")

        # Directive comments always conflict even under hoist
        plan_dir = plan_twin_sync(project, exported.manifest, edited, comment_policy="hoist")
        self.assertEqual(plan_dir.block_outcomes[0].tier, 4)
        self.assertEqual(plan_dir.block_outcomes[0].conflict_code, "inline_comment")
        self.assertIn("directive", plan_dir.block_outcomes[0].note)

        # Non-directive comment hoists cleanly under --comment-policy hoist
        project2, exported2 = self._export(
            {
                "main.tex": (
                    "\\documentclass{article}\n\\begin{document}\n"
                    "First \\emph{italic} and \\textbf{bold} claim~\\cite{c1}. % author note\n"
                    "\\end{document}\n"
                )
            },
            fmt="md",
        )
        edited2 = "Reordered [1] claim with **bold** and *italic* words.\n"
        plan_hoist = plan_twin_sync(project2, exported2.manifest, edited2, comment_policy="hoist")
        self.assertEqual(plan_hoist.block_outcomes[0].tier, 3)
        patched = plan_hoist.patched_texts["main.tex"]
        self.assertIn("% author note\n", patched)
        self.assertIn(r"\textbf{bold}", patched)
        self.assertIn(r"\emph{italic}", patched)
        self.assertIn(r"~\cite{c1}", patched)

    def test_tier4_conflicts_for_txt_format_boundary_and_mid_paragraph_label(self) -> None:
        project, exported = self._export(
            {
                "main.tex": (
                    "\\documentclass{article}\n\\begin{document}\n"
                    "This \\emph{emphasized phrase} has a \\label{mid:lbl} label inside.\n"
                    "\\end{document}\n"
                )
            },
            fmt="txt",
        )
        # Complete rewrite in .txt with formatting span triggers Tier-4 conflict
        edited = "Completely rewritten sentence with different order and wording.\n"
        plan = plan_twin_sync(project, exported.manifest, edited)
        self.assertEqual(plan.block_outcomes[0].tier, 4)

    def test_footnote_and_host_compose_for_tier2_and_tier3(self) -> None:
        project, exported = self._export(
            {
                "main.tex": (
                    "\\documentclass{article}\n\\begin{document}\n"
                    "Alpha result\\footnote{Original footnote text.} supports \\cite{r1}.\n"
                    "\\end{document}\n"
                )
            }
        )
        # Simultaneous Tier-3 host reorder + Tier-2 footnote edit
        edited = (
            "Citation [1] is supported by alpha result\u00b9.\n\n"
            "Footnote 1: Revised footnote wording.\n"
        )
        plan = plan_twin_sync(project, exported.manifest, edited)
        patched = plan.patched_texts["main.tex"]
        self.assertIn(r"\footnote{Revised footnote wording.}", patched)
        self.assertIn(r"\cite{r1}", patched)
        ok_p, ok_c, err = verify_patched_sources(
            project,
            "main.tex",
            plan.patched_texts,
            fmt="txt",
            allow_inline_reorder=True,
        )
        self.assertTrue(ok_p, err)
        self.assertTrue(ok_c, err)

    def test_structural_split_merge_insert_delete_and_list_item(self) -> None:
        project, exported = self._export(
            {
                "main.tex": (
                    "\\documentclass{article}\n\\begin{document}\n"
                    "First sentence here. Second sentence follows.\n\n"
                    "Alpha paragraph one.\n\n"
                    "Beta paragraph two.\n\n"
                    "Removable plain paragraph.\n\n"
                    "\\begin{itemize}\n"
                    "  \\item Item one.\n"
                    "\\end{itemize}\n"
                    "\\end{document}\n"
                )
            }
        )
        # Split paragraph 1 into two, merge Alpha+Beta, delete Removable, and append a new
        # list item at the end of the list.
        edited = (
            "First sentence here.\n\n"
            "Second sentence follows.\n\n"
            "Alpha paragraph one. Beta paragraph two.\n\n"
            "- Item one.\n\n"
            "- Item two.\n"
        )
        plan = plan_twin_sync(project, exported.manifest, edited)
        patched = plan.patched_texts["main.tex"]
        self.assertIn("First sentence here.\n\nSecond sentence follows.", patched)
        self.assertIn("Alpha paragraph one. Beta paragraph two.", patched)
        self.assertNotIn("Removable plain paragraph.", patched)
        self.assertIn(r"\item Item two.", patched)
        ok_p, ok_c, err = verify_patched_sources(
            project,
            "main.tex",
            plan.patched_texts,
            fmt="txt",
            allow_item_delta=True,
        )
        self.assertTrue(ok_p, err)
        self.assertTrue(ok_c, err)

    def test_consecutive_insertions_round_trip_in_order_with_multiplicity(self) -> None:
        """Keep every paragraph inserted at one position, including identical copies."""
        source = (
            "\\documentclass{article}\r\n\\begin{document}\r\n"
            "First paragraph.\r\n\r\nLast paragraph.\r\n\\end{document}\r\n"
        )
        for second in ("Second addition.", "First addition."):
            with self.subTest(second=second):
                project, exported = self._export({"main.tex": source})
                edited = exported.twin_text.replace(
                    "Last paragraph.", f"First addition.\n\n{second}\n\nLast paragraph."
                )
                plan = plan_twin_sync(project, exported.manifest, edited)
                self.assertEqual([o.tier for o in plan.block_outcomes], [1, 2, 2, 1])
                self.assertTrue(plan.verified_parse and plan.verified_commands)
                expected = source.replace(
                    "Last paragraph.", f"First addition.\r\n\r\n{second}\r\n\r\nLast paragraph."
                )
                self.assertEqual(plan.patched_texts, {"main.tex": expected})
                _, refreshed = self._export(plan.patched_texts)
                self.assertEqual(refreshed.twin_text, edited)

    def test_consecutive_list_items_follow_an_edit_at_the_same_offset(self) -> None:
        """Preserve both the original item's new suffix and the ordered new items."""
        source = (
            "\\documentclass{article}\n\\begin{document}\n\\begin{itemize}\n"
            "  \\item First listed item.\n  \\item Last listed item.\n"
            "\\end{itemize}\n\\end{document}\n"
        )
        project, exported = self._export({"main.tex": source})
        edited = exported.twin_text.replace(
            "First listed item.", "First listed item. More.\n\n- Extra.\n\n- Another."
        )
        plan = plan_twin_sync(project, exported.manifest, edited)
        expected = source.replace(
            "First listed item.", "First listed item. More.\n  \\item Extra.\n  \\item Another."
        )
        self.assertEqual(plan.patched_texts, {"main.tex": expected})
        self.assertTrue(plan.verified_parse and plan.verified_commands)

    def test_insertions_in_repeated_inputs_compare_whole_sequences(self) -> None:
        """Apply matching insertion runs once and report each conflicting insertion."""
        project, exported = self._export(
            {
                "main.tex": (
                    "\\documentclass{article}\n\\begin{document}\n"
                    "\\input{shared}\n\\input{shared}\n\\end{document}\n"
                ),
                "shared.tex": "First paragraph.\n\nLast paragraph.\n",
            }
        )
        addition = "One.\n\nTwo.\n\n"
        edited = exported.twin_text.replace("Last paragraph.", addition + "Last paragraph.")
        plan = plan_twin_sync(project, exported.manifest, edited)
        self.assertEqual(
            plan.patched_texts, {"shared.tex": f"First paragraph.\n\n{addition}Last paragraph.\n"}
        )
        for alternative in ("Two.\n\nOne.\n\n", "One.\n\n"):
            with self.subTest(alternative=alternative):
                changed = edited.replace(addition, alternative, 1)
                conflict = plan_twin_sync(project, exported.manifest, changed, skip_conflicts=True)
                inserted = [o for o in conflict.block_outcomes if o.block_id.startswith("INS")]
                self.assertTrue(inserted)
                self.assertTrue(
                    all(o.conflict_code == "duplicate_include_conflict" for o in inserted)
                )
                self.assertEqual(conflict.patched_texts, {})

    def test_adjacent_literal_environments_are_excluded_from_the_twin(self) -> None:
        """Keep protected material out of editable blocks while editing either side."""
        for name in ("comment", "verbatim", "Verbatim", "lstlisting", "minted"):
            with self.subTest(name=name):
                hidden = f"\\begin{{{name}}}\r\nsensitive code\r\n\\end{{{name}}}"
                body = f"Before this example. % private note\r\n{hidden}\r\nAfter this example.\r\n"
                project, exported = self._export(
                    {
                        "main.tex": (
                            "\\documentclass{article}\n\\begin{document}\n"
                            "Introduction.\n\\input{body}\nConclusion.\n\\end{document}\n"
                        ),
                        "body.tex": body,
                    }
                )
                self.assertEqual(
                    exported.twin_text,
                    "Introduction.\n\nBefore this example.\n\nAfter this example.\n\nConclusion.\n",
                )
                self.assertFalse(
                    any("sensitive" in block.raw_tex for block in exported.manifest.blocks)
                )
                edited = exported.twin_text.replace("Before", "Start").replace("After", "Finish")
                plan = plan_twin_sync(project, exported.manifest, edited)
                self.assertTrue(plan.verified_parse and plan.verified_commands)
                expected = body.replace("Before", "Start").replace("After", "Finish")
                self.assertEqual(plan.patched_texts, {"body.tex": expected})

    def test_blank_lines_inside_a_literal_never_start_an_editable_paragraph(self) -> None:
        """Keep a protected argument spanning a paragraph boundary out of the editing file."""
        source = (
            "\\documentclass{article}\n\\begin{document}\n"
            "Before \\lstinline{code\n\nhidden} after.\n\\end{document}\n"
        )
        _, exported = self._export({"main.tex": source})
        self.assertEqual(exported.twin_text, "Before\n\nafter.\n")

    def test_verification_rejects_changes_to_masked_text(self) -> None:
        """Reject a changed literal or comment even when all visible commands match."""
        for protected in (
            "% hidden",
            "\\verb|hidden|",
            "\\begin{comment}\nhidden\n\\end{comment}",
            "\\begin{lstlisting}\nhidden\n\\end{lstlisting}",
        ):
            with self.subTest(protected=protected):
                source = (
                    "\\documentclass{article}\n\\begin{document}\n"
                    f"Before.\n{protected}\nAfter.\n\\end{{document}}\n"
                )
                project = self.write_project({"main.tex": source})
                parsed, preserved, error = verify_patched_sources(
                    project,
                    "main.tex",
                    {"main.tex": source.replace("hidden", "changed")},
                    fmt="txt",
                )
                self.assertTrue(parsed)
                self.assertFalse(preserved)
                self.assertNotIn("hidden", str(error))
                self.assertIn("main.tex", str(error))

    def test_allowed_inline_reordering_still_requires_exact_literal_contents(self) -> None:
        """Check multiplicity and comment order even during whole-block rewrites."""
        source = (
            "\\documentclass{article}\n\\begin{document}\n"
            "First \\verb|a| then \\verb|b|.\n"
            "% first note\n% second note\n\\end{document}\n"
        )
        project = self.write_project({"main.tex": source})
        reordered = source.replace(r"\verb|a| then \verb|b|", r"\verb|b| then \verb|a|")
        for proposed, expected in (
            (reordered, True),
            (reordered.replace(r"\verb|a|", r"\verb|b|"), False),
            (
                reordered.replace("% first note\n% second note", "% second note\n% first note"),
                False,
            ),
        ):
            with self.subTest(proposed=proposed):
                parsed, preserved, error = verify_patched_sources(
                    project,
                    "main.tex",
                    {"main.tex": proposed},
                    fmt="txt",
                    allow_inline_reorder=True,
                )
                self.assertTrue(parsed, error)
                self.assertEqual(preserved, expected, error)

    def test_protected_block_deletion_and_merge_across_comment_conflict(self) -> None:
        project, exported = self._export(
            {
                "main.tex": (
                    "\\documentclass{article}\n\\begin{document}\n"
                    "Keep this citation~\\cite{mustkeep}.\n\n"
                    "Before comment.\n\n"
                    "% separator comment\n\n"
                    "After comment.\n"
                    "\\end{document}\n"
                )
            }
        )
        # Delete the cited paragraph and merge the two paragraphs separated by a comment
        edited = "Before comment. After comment.\n"
        plan = plan_twin_sync(project, exported.manifest, edited)
        conflicts = [o for o in plan.block_outcomes if o.tier == 4]
        self.assertGreaterEqual(len(conflicts), 2)

    def test_check_source_freshness_and_verify_patched_sources_rejects_corruption(self) -> None:
        project, exported = self._export(
            {
                "main.tex": (
                    "\\documentclass{article}\n\\begin{document}\n"
                    "Body text with \\cite{a1}.\n"
                    "\\end{document}\n"
                )
            }
        )
        stale, texts = check_source_freshness(project, exported.manifest)
        self.assertEqual(stale, [])
        self.assertIn("main.tex", texts)

        # Modify source file after export
        (project / "main.tex").write_text(
            "\\documentclass{article}\n\\begin{document}\nChanged.\n\\end{document}\n",
            encoding="utf-8",
        )
        stale2, _ = check_source_freshness(project, exported.manifest)
        self.assertEqual(stale2, ["main.tex"])

        # Reset original so verify compares against cited original
        (project / "main.tex").write_text(
            "\\documentclass{article}\n\\begin{document}\n"
            "Body text with \\cite{a1}.\n\\end{document}\n",
            encoding="utf-8",
        )
        no_cite_tex = "\\documentclass{article}\n\\begin{document}\nNo cite.\n\\end{document}\n"
        ok_p, ok_c, err = verify_patched_sources(
            project,
            "main.tex",
            {"main.tex": no_cite_tex},
            fmt="txt",
        )
        self.assertTrue(ok_p)
        self.assertFalse(ok_c)
        self.assertIsNotNone(err)

        # Verification rejects unbalanced braces
        ok_p2, _, err2 = verify_patched_sources(
            project,
            "main.tex",
            {
                "main.tex": (
                    "\\documentclass{article}\n\\begin{document}\n"
                    "Broken \\emph{brace \\cite{a1}.\n\\end{document}\n"
                )
            },
            fmt="txt",
        )
        self.assertFalse(ok_p2)
        self.assertIsNotNone(err2)

        # Missing source file shows up as stale
        (project / "main.tex").unlink()
        stale_missing, _ = check_source_freshness(project, exported.manifest)
        self.assertEqual(stale_missing, ["main.tex"])

    def test_tier3_edge_conflicts_and_markdown_italic_guards(self) -> None:
        # 1. Mixed \emph and \textit in .md Tier-3 rewrite -> fmt_boundary conflict
        project, exported = self._export(
            {
                "main.tex": (
                    "\\documentclass{article}\n\\begin{document}\n"
                    "Both \\emph{alpha} and \\textit{beta} cite~\\cite{c1}.\n"
                    "\\end{document}\n"
                )
            },
            fmt="md",
        )
        plan_mixed = plan_twin_sync(
            project, exported.manifest, "Citation [1] mentions *beta* and *alpha*.\n"
        )
        self.assertEqual(plan_mixed.block_outcomes[0].tier, 4)

        # 2. Unbalanced Markdown asterisk in .md Tier-3 rewrite -> conflict
        project2, exported2 = self._export(
            {
                "main.tex": (
                    "\\documentclass{article}\n\\begin{document}\n"
                    "Simple \\emph{alpha} claim~\\cite{c1}.\n"
                    "\\end{document}\n"
                )
            },
            fmt="md",
        )
        plan_unbal = plan_twin_sync(
            project2, exported2.manifest, "Citation [1] has *unclosed alpha claim.\n"
        )
        self.assertEqual(plan_unbal.block_outcomes[0].tier, 4)

        # 3. Ambiguous duplicate token / plain prose token collision in Tier-3
        project3, exported3 = self._export(
            {
                "main.tex": (
                    "\\documentclass{article}\n\\begin{document}\n"
                    "Plain v1 meets \\texttt{v1} and citation~\\cite{c1}.\n"
                    "\\end{document}\n"
                )
            }
        )
        plan_plain_col = plan_twin_sync(
            project3, exported3.manifest, "Citation [1] meets v1 and plain v1.\n"
        )
        self.assertEqual(plan_plain_col.block_outcomes[0].tier, 4)

        # 4. Two distinct \ref targets sharing the same number under the same noun -> conflict
        project4, exported4 = self._export(
            {
                "main.tex": (
                    "\\documentclass{article}\n\\begin{document}\n"
                    "See Table~\\ref{tab:a} and Table~\\ref{tab:b} with \\cite{c1}.\n"
                    "\\end{document}\n"
                ),
                "main.aux": (
                    r"\newlabel{tab:a}{{1}{1}{A}{table.1}{}}" + "\n"
                    r"\newlabel{tab:b}{{1}{2}{B}{table.1}{}}" + "\n"
                ),
            }
        )
        plan_dup_ref = plan_twin_sync(
            project4, exported4.manifest, "With [1], check Table 1 and Table 1.\n"
        )
        self.assertEqual(plan_dup_ref.block_outcomes[0].tier, 4)

        # 5. Mid-paragraph \label anchor conflicts on Tier-3 rewrite
        project5, exported5 = self._export(
            {
                "main.tex": (
                    "\\documentclass{article}\n\\begin{document}\n"
                    "Start text \\label{mid:x} and end~\\cite{c1}.\n"
                    "\\end{document}\n"
                )
            }
        )
        plan_mid = plan_twin_sync(
            project5, exported5.manifest, "End [1] comes before start text now.\n"
        )
        self.assertEqual(plan_mid.block_outcomes[0].tier, 4)

    def test_plain_insertion_between_paragraphs_and_unsupported_heading_insert(self) -> None:
        project, exported = self._export(
            {
                "main.tex": (
                    "\\documentclass{article}\n\\begin{document}\n"
                    "Opening paragraph stays.\n\n"
                    "Closing paragraph stays.\n"
                    "\\end{document}\n"
                )
            },
            fmt="md",
        )
        edited = (
            "Opening paragraph stays.\n\n"
            "Middle plain paragraph inserted cleanly.\n\n"
            "## Unsupported New Heading\n\n"
            "Closing paragraph stays.\n"
        )
        plan = plan_twin_sync(project, exported.manifest, edited, skip_conflicts=True)
        inserted = [o for o in plan.block_outcomes if o.block_id.startswith("INS")]
        self.assertEqual(len(inserted), 2)
        self.assertEqual(inserted[0].tier, 2)
        self.assertEqual(inserted[1].tier, 4)
        self.assertIn("Middle plain paragraph inserted cleanly.", plan.patched_texts["main.tex"])

    def test_tier2_boundary_insertions_fallbacks_structural_guards_and_read_errors(self) -> None:
        # Pure insertions at start, after macro (ctrl-word space guard), and at end of block
        project, exported = self._export(
            {
                "main.tex": (
                    "\\documentclass{article}\n"
                    "\\newcommand{\\tool}{NEMI}\n"
                    "\\begin{document}\n"
                    "\\section{Header Title}\n\n"
                    "Hello \\tool world.\n\n"
                    "Alpha % inline comment\n"
                    "beta gamma.\n\n"
                    "One \\emph{two} three.\n"
                    "\\end{document}\n"
                )
            }
        )
        # 1. Start, middle (after \tool), and end pure insertions on block B0002
        edited1 = exported.twin_text.replace(
            "Hello NEMI world.",
            "Prefix Hello NEMIextra world. Suffix",
        )
        plan1 = plan_twin_sync(project, exported.manifest, edited1)
        patched1 = plan1.patched_texts["main.tex"]
        self.assertIn("Prefix Hello \\tool extra world. Suffix", patched1)

        # 2. Edit spanning inline comment & newline collapses Tier 2 -> Tier 4 conflict
        edited2 = exported.twin_text.replace("Alpha beta gamma.", "Collapsed gamma.")
        plan2 = plan_twin_sync(project, exported.manifest, edited2)
        self.assertTrue(any(o.tier == 4 for o in plan2.block_outcomes))

        # 3. Edit crossing \emph boundary in .txt -> Tier 4 fmt_boundary conflict
        edited3 = exported.twin_text.replace("One two three.", "One combined.")
        plan3 = plan_twin_sync(project, exported.manifest, edited3)
        self.assertTrue(any(o.tier == 4 for o in plan3.block_outcomes))

        # 4. Splitting a heading triggers structural_split conflict
        edited4 = exported.twin_text.replace("Header Title", "Header\n\nTitle")
        plan4 = plan_twin_sync(project, exported.manifest, edited4)
        self.assertTrue(any(o.tier == 4 for o in plan4.block_outcomes))

        # 5. read_twin_file errors on missing or non-UTF-8 file
        with self.assertRaisesRegex(PreparationError, "Could not read twin file"):
            read_twin_file(self.root / "missing.txt")
        bad_utf8 = self.write("bad.txt", b"\xff\xfe invalid utf8")
        with self.assertRaisesRegex(PreparationError, "not valid UTF-8"):
            read_twin_file(bad_utf8)

    def test_multifile_readonly_verification_never_mutates_nested_source(self) -> None:
        intro_bytes = (
            "\ufeff\\section{Intro}\\label{sec:i}\r\n\r\n"
            "Nested paragraph evaluates our system~\\cite{a1}.\r\n"
        ).encode()
        project, exported = self._export(
            {
                "main.tex": (
                    "\\documentclass{article}\n\\begin{document}\n"
                    "\\input{sections/intro}\n"
                    "\\end{document}\n"
                ),
                "sections/intro.tex": intro_bytes,
            }
        )
        edited = exported.twin_text.replace("evaluates", "assesses")
        plan = plan_twin_sync(project, exported.manifest, edited)
        self.assertTrue(plan.verified_parse, plan.verification_error)
        self.assertTrue(plan.verified_commands, plan.verification_error)
        self.assertIn("assesses", plan.patched_texts["sections/intro.tex"])
        # Disk copy of sections/intro.tex must remain byte-for-byte untouched!
        self.assertEqual((project / "sections/intro.tex").read_bytes(), intro_bytes)

    def test_tier2_guards_braces_slot_boundary_ties_md_stars_emph_split_and_labels(self) -> None:
        # 1. Bare grouping braces cannot be torn apart into unbalanced TeX
        proj1, exp1 = self._export(
            {
                "main.tex": (
                    "\\documentclass{article}\n\\begin{document}\n"
                    "An old{word} remains.\n\\end{document}\n"
                )
            }
        )
        p1 = plan_twin_sync(proj1, exp1.manifest, "An new remains.\n")
        self.assertEqual(p1.block_outcomes[0].tier, 4)
        self.assertEqual(p1.patched_texts, {})

        # 2. Direct verify_patched_sources catches stray closing brace
        v_parse, v_cmds, v_err = verify_patched_sources(
            proj1,
            "main.tex",
            {
                "main.tex": (
                    "\\documentclass{article}\n\\begin{document}\n"
                    "An new} remains.\n\\end{document}\n"
                )
            },
            fmt="txt",
        )
        self.assertFalse(v_parse)
        self.assertFalse(v_cmds)
        self.assertIn("brace", v_err or "")

        # 3. Extending Fig. 1 -> Fig. 10 is rejected rather than emitting Fig.~\ref{fig:x}0
        proj2, exp2 = self._export(
            {
                "main.tex": (
                    "\\documentclass{article}\n\\begin{document}\n"
                    "See Fig.~\\ref{fig:x} and shown in~\\cite{a1}.\n"
                    "\\begin{figure}\\caption{Cap.}\\label{fig:x}\\end{figure}\n"
                    "\\end{document}\n"
                )
            }
        )
        p2 = plan_twin_sync(proj2, exp2.manifest, exp2.twin_text.replace("Fig. 1", "Fig. 10"))
        self.assertTrue(any(o.tier == 4 for o in p2.block_outcomes))
        self.assertEqual(p2.patched_texts, {})

        # 4. Inserting before tied citation keeps ~ glued to \cite{a1}
        p2b = plan_twin_sync(
            proj2, exp2.manifest, exp2.twin_text.replace("shown in [1]", "shown in prior work [1]")
        )
        self.assertTrue(p2b.verified_parse and p2b.verified_commands)
        self.assertIn(r"shown in prior work~\cite{a1}.", p2b.patched_texts["main.tex"])

        # 5. Splitting inside \emph{...} does not emit \emph{a\n\nb}
        proj3, exp3 = self._export(
            {
                "main.tex": (
                    "\\documentclass{article}\n\\begin{document}\n"
                    "\\emph{Emphasized first half and emphasized second half}.\n"
                    "\\end{document}\n"
                )
            }
        )
        p3 = plan_twin_sync(
            proj3,
            exp3.manifest,
            "Emphasized first half\n\nand emphasized second half.\n",
        )
        self.assertTrue(any(o.tier == 4 for o in p3.block_outcomes))
        self.assertEqual(p3.patched_texts, {})

        # 6. Markdown emphasis edits (*old* -> **old**) never leak literal * into LaTeX
        proj4, exp4 = self._export(
            {
                "main.tex": (
                    "\\documentclass{article}\n\\begin{document}\n"
                    "Our \\emph{old} system works today.\n\\end{document}\n"
                )
            },
            fmt="md",
        )
        p4 = plan_twin_sync(proj4, exp4.manifest, "Our **old** system works **today**.\n")
        self.assertTrue(p4.verified_parse and p4.verified_commands)
        self.assertIn(r"\textbf{old}", p4.patched_texts["main.tex"])
        self.assertIn(r"\textbf{today}", p4.patched_texts["main.tex"])
        self.assertNotIn("*", p4.patched_texts["main.tex"])

        # 7. Mid-paragraph \label is rejected at Tier 2 (not silently deleted), while trailing
        # inner \label inside \caption{...\label{...}} is preserved on Tier 3 rewrite
        proj5, exp5 = self._export(
            {
                "main.tex": (
                    "\\documentclass{article}\n\\begin{document}\n"
                    "Start text\\label{mid:x} and end.\n\n"
                    "\\begin{figure}\\caption{Overview of \\texttt{foo}."
                    "\\label{fig:sys}}\\end{figure}\n"
                    "\\end{document}\n"
                )
            }
        )
        p5_mid = plan_twin_sync(
            proj5, exp5.manifest, exp5.twin_text.replace("Start text and end.", "Start middle end.")
        )
        self.assertEqual(p5_mid.block_outcomes[0].tier, 4)
        self.assertEqual(p5_mid.patched_texts, {})

        p5_cap = plan_twin_sync(
            proj5,
            exp5.manifest,
            exp5.twin_text.replace("Overview of foo.", "Summary for foo system."),
        )
        self.assertTrue(
            p5_cap.verified_parse and p5_cap.verified_commands, p5_cap.verification_error
        )
        self.assertIn(r"\label{fig:sys}", p5_cap.patched_texts["main.tex"])

    def test_tier3_empty_slot_md_transparent_wrapper_ref_boundaries_and_merge_split_fixes(
        self,
    ) -> None:
        # 1. Empty \texttt{} in Tier 3 returns clean conflict (no IndexError)
        proj_empty, exp_empty = self._export(
            {
                "main.tex": (
                    "\\documentclass{article}\n\\begin{document}\n"
                    "Before \\texttt{} after.\n\\end{document}\n"
                )
            }
        )
        p_empty = plan_twin_sync(proj_empty, exp_empty.manifest, "Completely rewritten text.\n")
        self.assertEqual(p_empty.block_outcomes[0].tier, 4)

        # 2. Markdown Tier 3 refuses dropping \textsc wrapper
        proj_sc, exp_sc = self._export(
            {
                "main.tex": (
                    "\\documentclass{article}\n\\begin{document}\n"
                    "Using \\textsc{SmallCaps} with \\cite{a1}.\n\\end{document}\n"
                )
            },
            fmt="md",
        )
        p_sc = plan_twin_sync(proj_sc, exp_sc.manifest, "Reordered [1] with SmallCaps.\n")
        self.assertEqual(p_sc.block_outcomes[0].tier, 4)
        self.assertEqual(p_sc.block_outcomes[0].conflict_code, "fmt_boundary")

        # 3. Terminal period on moved ref ("Fig. 1."), lowercase noun, dotted Section 1.2 vs 1.2.3
        proj_ref, exp_ref = self._export(
            {
                "main.tex": (
                    "\\documentclass{article}\n\\begin{document}\n"
                    "See Section~\\ref{sec:sub} and Fig.~\\ref{fig:f} in section 1.2.3.\n"
                    "\\end{document}\n"
                ),
                "main.aux": (
                    r"\newlabel{sec:sub}{{1.2}{1}{Sub}{subsection.1.2}{}}" + "\n"
                    r"\newlabel{fig:f}{{1}{1}{Fig}{figure.1}{}}" + "\n"
                ),
            }
        )
        p_ref = plan_twin_sync(
            proj_ref,
            exp_ref.manifest,
            "In section 1.2.3, consult section 1.2 and figure 1.\n",
        )
        self.assertTrue(p_ref.verified_parse and p_ref.verified_commands, p_ref.verification_error)
        self.assertIn(r"\ref{sec:sub}", p_ref.patched_texts["main.tex"])
        self.assertIn(r"\ref{fig:f}", p_ref.patched_texts["main.tex"])

        # 4. Paragraph merge where paragraph 2 owns a citation slot (and 3-paragraph merge)
        proj_m, exp_m = self._export(
            {
                "main.tex": (
                    "\\documentclass{article}\n\\begin{document}\n"
                    "First short intro sentence.\n\n"
                    "Second sentence cites~\\cite{a1}.\n\n"
                    "Third closing remark.\n"
                    "\\end{document}\n"
                )
            }
        )
        merged_3 = "First short intro sentence. Second sentence cites [1]. Third closing remark.\n"
        p_m = plan_twin_sync(proj_m, exp_m.manifest, merged_3)
        self.assertTrue(p_m.verified_parse and p_m.verified_commands, p_m.verification_error)
        self.assertIn(r"\cite{a1}", p_m.patched_texts["main.tex"])

        # 5. Simultaneous split (leading insert!) + edited detached footnote incorporates footnote!
        proj_sf, exp_sf = self._export(
            {
                "main.tex": (
                    "\\documentclass{article}\n\\begin{document}\n"
                    "Lead clause~\\cite{a1}. Second much longer clause with "
                    "details\\footnote{Old note.} and extra explanation here.\n"
                    "\\end{document}\n"
                )
            }
        )
        edited_sf = (
            "Lead clause [1].\n\n"
            "Second much longer clause with details¹ and extra explanation here.\n\n"
            "Footnote 1: Updated note.\n"
        )
        p_sf = plan_twin_sync(proj_sf, exp_sf.manifest, edited_sf)
        self.assertTrue(p_sf.verified_parse and p_sf.verified_commands, p_sf.verification_error)
        self.assertIn(r"\footnote{Updated note.}", p_sf.patched_texts["main.tex"])

    def test_alignment_prefixes_unicode_skip_conflicts_inserts_duplicates_and_no_trailing_nl(
        self,
    ) -> None:
        from latexprep.transforms._twin_alignment import align_blocks, parse_edited_twin

        # 1. Plain paragraph starting with "2026. " / "Footnote 1: " and ZWNJ/ZWJ stays unchanged
        proj_p, exp_p = self._export(
            {
                "main.tex": (
                    "\\documentclass{article}\n\\begin{document}\n"
                    "2026. The year we began with می\u200cخواهم and 👩\u200d🔬.\n\n"
                    "Footnote 1: literal prose prefix.\n"
                    "\\end{document}\n"
                )
            }
        )
        p_unchanged = plan_twin_sync(proj_p, exp_p.manifest, exp_p.twin_text)
        self.assertEqual(p_unchanged.patched_texts, {})
        self.assertTrue(all(o.tier == 1 for o in p_unchanged.block_outcomes))

        # 2. Replacing short paragraph Alpha. -> Omega. with --skip-conflicts never deletes Alpha.
        proj_r, exp_r = self._export(
            {
                "main.tex": (
                    "\\documentclass{article}\n\\begin{document}\n"
                    "Alpha~\\cite{a1}.\n\n"
                    "Second paragraph stays unchanged.\n"
                    "\\end{document}\n"
                )
            }
        )
        p_r = plan_twin_sync(
            proj_r,
            exp_r.manifest,
            "Omega.\n\nSecond paragraph stays unchanged.\n",
            skip_conflicts=True,
        )
        self.assertEqual(p_r.patched_texts, {})
        self.assertTrue(any(o.tier == 4 for o in p_r.block_outcomes))

        # 3. Non-Latin (Japanese) paragraphs align distinctly without false 1.0 ties
        proj_jp, exp_jp = self._export(
            {
                "main.tex": (
                    "\\documentclass{article}\n\\begin{document}\n"
                    "最初の日本語段落です。\n\n"
                    "二番目の全く異なる文章です。\n"
                    "\\end{document}\n"
                )
            }
        )
        p_jp = plan_twin_sync(
            proj_jp,
            exp_jp.manifest,
            "最初の日本語段落です。\n\n二番目の全く異なる文章を修正しました。\n",
        )
        self.assertEqual(p_jp.block_outcomes[0].tier, 1)
        self.assertEqual(p_jp.block_outcomes[1].tier, 2)

        # 4. DP budget refuses oversized divergent alignment cleanly
        chunks, _ = parse_edited_twin("A.\n\nB.\n\nC.\n", "txt")
        with self.assertRaisesRegex(PreparationError, "diverged too widely"):
            align_blocks(exp_jp.manifest.blocks, chunks, max_dp_cells=1)

        # 5. Unsafe insertions after title/caption/footnote/list_item conflict instead of corrupting
        proj_ins, exp_ins = self._export(
            {
                "main.tex": (
                    "\\documentclass{article}\n"
                    "\\title{Paper Title}\n"
                    "\\begin{document}\n"
                    "Body\\footnote{Note.} text.\n\n"
                    "\\begin{itemize}\\item One item.\\end{itemize}\n"
                    "\\end{document}\n"
                )
            }
        )
        bad_ins = (
            "Paper Title\n\n"
            "Preamble injection attempt.\n\n"
            "Body¹ text.\n\n"
            "Footnote 1: Note.\n\n"
            "Mid-sentence injection attempt.\n\n"
            "- One item.\n\n"
            "Inside list injection attempt.\n"
        )
        p_ins = plan_twin_sync(proj_ins, exp_ins.manifest, bad_ins)
        ins_outcomes = [o for o in p_ins.block_outcomes if o.block_id.startswith("INS")]
        self.assertEqual(len(ins_outcomes), 3)
        self.assertTrue(all(o.tier == 4 for o in ins_outcomes))

        # 6. Repeated \input{shared}: identical edits coalesce; conflicting edits -> Tier-4 conflict
        proj_dup, exp_dup = self._export(
            {
                "main.tex": (
                    "\\documentclass{article}\n\\begin{document}\n"
                    "\\input{shared}\n\n\\input{shared}\n"
                    "\\end{document}\n"
                ),
                "shared.tex": "Shared paragraph text.\n",
            }
        )
        p_dup_same = plan_twin_sync(
            proj_dup,
            exp_dup.manifest,
            "Updated shared paragraph text.\n\nUpdated shared paragraph text.\n",
        )
        self.assertTrue(p_dup_same.verified_parse and p_dup_same.verified_commands)
        self.assertIn("Updated shared", p_dup_same.patched_texts["shared.tex"])

        p_dup_diff = plan_twin_sync(
            proj_dup,
            exp_dup.manifest,
            "Variant one text.\n\nVariant two text.\n",
        )
        self.assertTrue(
            any(o.conflict_code == "duplicate_include_conflict" for o in p_dup_diff.block_outcomes)
        )

        # 7. Unified diff without trailing newline emits standard EOF marker
        proj_nl, exp_nl = self._export(
            {
                "main.tex": (
                    "\\documentclass{article}\n\\begin{document}\nNo newline.\n\\end{document}"
                )
            }
        )
        p_nl = plan_twin_sync(proj_nl, exp_nl.manifest, "Changed line.\n")
        self.assertIn("Changed line.", p_nl.patched_texts["main.tex"])
        self.assertTrue(p_nl.file_patches[0].diff.endswith("\n"))

        # 8. Tampered manifest block raw_tex offset rejected before planning
        bad_manifest = replace(
            exp_nl.manifest,
            blocks=(
                replace(
                    exp_nl.manifest.blocks[0],
                    start_offset=0,
                    inner_start_offset=0,
                    inner_end_offset=len(exp_nl.manifest.blocks[0].raw_tex),
                    end_offset=len(exp_nl.manifest.blocks[0].raw_tex),
                ),
            ),
        )
        with self.assertRaisesRegex(PreparationError, "raw_tex does not match"):
            plan_twin_sync(proj_nl, bad_manifest, "Changed line.\n")

    def test_verify_tier2_tier3_merge_and_alignment_edge_cases(self) -> None:
        from latexprep.transforms._twin_alignment import parse_edited_twin

        # 1. verify_patched_sources catches unclosed '{', missing main, and structural reorder
        proj, _exp = self._export(
            {
                "main.tex": (
                    "\\documentclass{article}\n\\begin{document}\n"
                    "\\section{One}\n\nAlpha~\\cite{a1} beta.\n\n"
                    "\\section{Two}\n\nGamma delta.\n"
                    "\\end{document}\n"
                )
            }
        )
        v_p1, v_c1, v_e1 = verify_patched_sources(
            proj,
            "main.tex",
            {
                "main.tex": (
                    "\\documentclass{article}\n\\begin{document}\n"
                    "\\section{One}\n\nAlpha {unclosed.\n\n"
                    "\\section{Two}\n\nGamma delta.\n\\end{document}\n"
                )
            },
            fmt="txt",
        )
        self.assertFalse(v_p1)
        self.assertFalse(v_c1)
        self.assertIn("unclosed", v_e1 or "")

        v_p2, v_c2, v_e2 = verify_patched_sources(
            proj,
            "main.tex",
            {
                "main.tex": (
                    "\\documentclass{article}\n\\begin{document}\n"
                    "\\subsection{Two}\n\n\\section{One}\n\nAlpha~\\cite{a1} beta.\n\n"
                    "Gamma delta.\n\\end{document}\n"
                )
            },
            fmt="txt",
        )
        self.assertTrue(v_p2)
        self.assertFalse(v_c2)
        self.assertIn("Structural", v_e2 or "")

        # 2. Tier-2 strict slot prepend (" 1." -> " 21.") and deleting a heading
        proj_ref2, exp_ref2 = self._export(
            {
                "main.tex": (
                    "\\documentclass{article}\n\\begin{document}\n"
                    "\\section{One}\\label{s1}\n\nAlpha \\ref{s1}.\n\n"
                    "\\section{Two}\n\nGamma delta.\n"
                    "\\end{document}\n"
                )
            }
        )
        p_prepend = plan_twin_sync(
            proj_ref2, exp_ref2.manifest, exp_ref2.twin_text.replace("Alpha 1.", "Alpha 21.")
        )
        self.assertTrue(any(o.tier == 4 for o in p_prepend.block_outcomes))
        p_del_head = plan_twin_sync(
            proj_ref2,
            exp_ref2.manifest,
            exp_ref2.twin_text.replace("Two\n\nGamma delta.", "Gamma delta."),
        )
        self.assertTrue(any(o.tier == 4 for o in p_del_head.block_outcomes))

        # 3. Merging blocks across a figure barrier conflicts instead of deleting the figure
        proj_bar, exp_bar = self._export(
            {
                "main.tex": (
                    "\\documentclass{article}\n\\begin{document}\n"
                    "First body paragraph.\n\n"
                    "\\begin{figure}\\includegraphics{x}\\end{figure}\n\n"
                    "Second body paragraph.\n\\end{document}\n"
                )
            }
        )
        p_bar = plan_twin_sync(
            proj_bar, exp_bar.manifest, "First body paragraph. Second body paragraph.\n"
        )
        self.assertTrue(any(o.tier == 4 for o in p_bar.block_outcomes))
        self.assertEqual(p_bar.patched_texts, {})

        # 4. Inserting a list item after a plain paragraph conflicts (no list environment)
        p_bad_li = plan_twin_sync(
            proj_bar,
            exp_bar.manifest,
            "First body paragraph.\n\n- Orphan list item.\n\nSecond body paragraph.\n",
        )
        self.assertTrue(any(o.tier == 4 for o in p_bad_li.block_outcomes))

        # 5. Tier-3 leading \label preservation
        proj_t3, exp_t3 = self._export(
            {
                "main.tex": (
                    "\\documentclass{article}\n"
                    "\\newcommand{\\tool}{Fledge}\n"
                    "\\begin{document}\n"
                    "\\label{p:start}The \\tool tool inspects ~\\cite{a1} papers.\n"
                    "\\end{document}\n"
                )
            }
        )
        p_t3 = plan_twin_sync(
            proj_t3, exp_t3.manifest, "Papers [1] are inspected by Fledge today.\n"
        )
        self.assertTrue(p_t3.verified_parse and p_t3.verified_commands, p_t3.verification_error)
        self.assertIn(r"\label{p:start}", p_t3.patched_texts["main.tex"])
        self.assertIn(r"\tool today.", p_t3.patched_texts["main.tex"])

        # 6. Markdown parser edge cases (empty doc, blockquotes, headings, numbered lists)
        chunks_empty, _ = parse_edited_twin("   \n\n  ", "md")
        self.assertEqual(chunks_empty, [])
        chunks_md, _ = parse_edited_twin(
            "# Title\n\n> **Figure 1 caption:** Cap.\n\n1. First item.\n2. Second item.\n", "md"
        )
        self.assertEqual(
            [c.kind_hint for c in chunks_md], ["heading", "caption", "list_item", "list_item"]
        )

    def test_comments_inside_protected_slots_survive_tier3_reorder_and_hoist(self) -> None:
        proj_reorder, exp_reorder = self._export(
            {
                "main.tex": (
                    "\\documentclass{article}\n\\begin{document}\n"
                    "First \\cite{a % note 1\n} then \\cite{b % note 2\n}.\n"
                    "\\end{document}\n"
                )
            }
        )
        plan_reorder = plan_twin_sync(
            proj_reorder,
            exp_reorder.manifest,
            "Second [2] before [1].\n",
        )
        self.assertTrue(
            plan_reorder.verified_parse and plan_reorder.verified_commands,
            plan_reorder.verification_error,
        )
        self.assertIn("% note 1", plan_reorder.patched_texts["main.tex"])
        self.assertIn("% note 2", plan_reorder.patched_texts["main.tex"])

        proj_hoist, exp_hoist = self._export(
            {
                "main.tex": (
                    "\\documentclass{article}\n\\begin{document}\n"
                    "First \\cite{a % cite note\n} then % prose note\ntext here.\n"
                    "\\end{document}\n"
                )
            }
        )
        plan_hoist = plan_twin_sync(
            proj_hoist,
            exp_hoist.manifest,
            "Rewritten prose around [1] completely.\n",
            comment_policy="hoist",
        )
        self.assertTrue(
            plan_hoist.verified_parse and plan_hoist.verified_commands,
            plan_hoist.verification_error,
        )
        self.assertIn("% cite note", plan_hoist.patched_texts["main.tex"])
        self.assertIn("% prose note", plan_hoist.patched_texts["main.tex"])


if __name__ == "__main__":
    unittest.main()
