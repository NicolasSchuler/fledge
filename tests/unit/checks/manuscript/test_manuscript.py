"""Manuscript constraints: class and options, packages, abstract, keywords, sections, counts."""

from __future__ import annotations

import unittest
from typing import Any

from latexprep.checks.manuscript.constraints import (
    ManuscriptConstraintOptions,
    check_manuscript_constraints,
)
from latexprep.core.errors import PreparationError
from latexprep.core.findings import Finding
from tests.support import ProjectTestCase, clean_case


def _detail_list(finding: Finding, key: str) -> list[Any]:
    """Return the list stored at ``finding.details[key]`` after checking its type."""
    value = finding.details[key]
    assert isinstance(value, list)
    return value


def _detail_str(finding: Finding, key: str) -> str:
    """Return the string stored at ``finding.details[key]`` after checking its type."""
    value = finding.details[key]
    assert isinstance(value, str)
    return value


class ManuscriptTests(ProjectTestCase):
    """Constraints check on source fixtures: definite results, counts and uncertainty."""

    def finding(self, text: str, options: ManuscriptConstraintOptions, rule: str) -> Finding:
        """Write ``main.tex`` with ``text`` and return its finding of ``rule``.

        Args:
            text: The whole source of ``main.tex``.
            options: The constraints to check.
            rule: The rule of the finding to return.

        Returns:
            The first finding of ``rule``.
        """
        self.write("main.tex", text)
        findings = check_manuscript_constraints(self.root, "main.tex", options)
        return next(item for item in findings if item.rule == rule)

    def test_a_reference_that_resolves_differently_by_path_context_leaves_counts_inconclusive(
        self,
    ) -> None:
        self.write("a/result.pdf", "a")
        self.write("b/result.pdf", "b")
        self.write("body.tex", r"\includegraphics{result.pdf}")
        result = self.finding(
            "\\documentclass{article}\n\\begin{document}\n"
            "\\begin{abstract}Short text.\\end{abstract}\n"
            "\\graphicspath{{a/}}\\input{body}\n\\graphicspath{{b/}}\\input{body}\n"
            "\\end{document}\n",
            ManuscriptConstraintOptions(abstract_max_words=5),
            "manuscript.abstract_words",
        )
        self.assertEqual(result.status, "inconclusive")
        self.assertIn("different path contexts", result.message)

    def test_expected_document_class_matches_and_mismatch_blocks(self) -> None:
        options = ManuscriptConstraintOptions(expected_document_class="article")
        for name, status in (("article", "passed"), ("report", "failed")):
            with self.subTest(name=name):
                result = self.finding(
                    r"\documentclass{" + name + "}", options, "manuscript.document_class"
                )
                self.assertEqual(result.status, status)
                self.assertEqual(_detail_list(result, "declarations")[0]["names"], [name])
                self.assertEqual(result.severity, "info" if status == "passed" else "error")
                self.assertEqual(result.code, "TEX101")

    def test_class_options_report_missing_and_forbidden_values(self) -> None:
        options = ManuscriptConstraintOptions(
            required_class_options=("twocolumn",), forbidden_class_options=("draft",)
        )
        good = self.finding(
            r"\documentclass[twocolumn, 10pt]{article}", options, "manuscript.class_options"
        )
        self.assertEqual(good.status, "passed")
        bad = self.finding(r"\documentclass[draft]{article}", options, "manuscript.class_options")
        self.assertEqual(bad.status, "failed")
        self.assertEqual(bad.severity, "error")
        self.assertEqual(bad.details["missing"], ["twocolumn"])
        self.assertEqual(bad.details["present_forbidden"], ["draft"])
        self.assertEqual(bad.code, "TEX102")

    def test_forbidden_packages_check_direct_local_graph_declarations(self) -> None:
        self.write("helper.sty", r"\RequirePackage{todonotes}")
        options = ManuscriptConstraintOptions(forbidden_packages=("todonotes",))
        good = self.finding(
            r"\documentclass{article}\usepackage{graphicx}",
            options,
            "manuscript.forbidden_packages",
        )
        self.assertEqual(good.status, "passed")
        bad = self.finding(
            r"\documentclass{article}\usepackage{helper}", options, "manuscript.forbidden_packages"
        )
        self.assertEqual(bad.status, "failed")
        self.assertEqual(_detail_list(bad, "matches")[0]["path"], "helper.sty")
        self.assertIn("transitive", _detail_str(bad, "scope"))
        self.assertEqual(bad.code, "TEX103")

    def test_required_abstract_rejects_missing_and_empty_content(self) -> None:
        options = ManuscriptConstraintOptions(require_abstract=True)
        for body, status in (
            ("", "failed"),
            (r"\begin{abstract} \end{abstract}", "failed"),
            (r"\begin{abstract}Some findings.\end{abstract}", "passed"),
        ):
            with self.subTest(body=body):
                result = self.finding(
                    r"\documentclass{article}" + body, options, "manuscript.abstract_required"
                )
                self.assertEqual(result.status, status)
                self.assertEqual(result.code, "TEX104")

    def test_invisible_abstract_commands_do_not_establish_nonempty_content(self) -> None:
        for body in (
            r"\label{abs}",
            r"\nocite{key}",
            r"\emph{\label{abs}}\par\nocite{key}",
            r"\textbf{}",
        ):
            with self.subTest(body=body):
                result = self.finding(
                    r"\documentclass{article}\begin{abstract}" + body + r"\end{abstract}",
                    ManuscriptConstraintOptions(require_abstract=True),
                    "manuscript.abstract_required",
                )
                self.assertEqual(result.code, "TEX104")
                self.assertEqual(result.status, "failed")
                self.assertEqual(result.severity, "error")
                abstracts = _detail_list(result, "abstracts")
                self.assertFalse(abstracts[0]["nonempty_literal_text"])
                self.assertEqual(abstracts[0]["words"], 0)
                self.assertIsNone(result.suggestion)
                assert result.next_step is not None
                self.assertIn("Add a nonempty abstract", result.next_step)
        visible = self.finding(
            r"\documentclass{article}\abstract{\label{abs}Actual findings.\nocite{key}}",
            ManuscriptConstraintOptions(require_abstract=True),
            "manuscript.abstract_required",
        )
        self.assertEqual(visible.status, "passed")
        self.assertTrue(_detail_list(visible, "abstracts")[0]["nonempty_literal_text"])

    def test_math_only_abstract_presence_is_inconclusive_but_word_count_is_explicit(self) -> None:
        self.write("main.tex", r"\documentclass{article}\abstract{$x + y$}")
        findings = {
            item.rule: item
            for item in check_manuscript_constraints(
                self.root,
                "main.tex",
                ManuscriptConstraintOptions(
                    require_abstract=True, abstract_min_words=0, abstract_max_words=0
                ),
            )
        }
        presence = findings["manuscript.abstract_required"]
        self.assertEqual(presence.status, "inconclusive")
        self.assertEqual(presence.severity, "error")
        self.assertIn("mathematics", presence.message)
        self.assertIsNotNone(presence.suggestion)
        count = findings["manuscript.abstract_words"]
        self.assertEqual(count.status, "passed")
        self.assertEqual(_detail_list(count, "abstracts")[0]["words"], 0)

    def test_abstract_word_limits_use_documented_math_and_markup_counting(self) -> None:
        source = (
            r"\documentclass{article}\begin{abstract}We test \emph{well-known methods} "
            r"with $x + y$ and \LaTeX{} \cite{key}.\end{abstract}"
        )
        for minimum, maximum, status in ((7, 7, "passed"), (8, 12, "failed"), (0, 6, "failed")):
            with self.subTest(minimum=minimum, maximum=maximum):
                result = self.finding(
                    source,
                    ManuscriptConstraintOptions(
                        abstract_min_words=minimum, abstract_max_words=maximum
                    ),
                    "manuscript.abstract_words",
                )
                self.assertEqual(_detail_list(result, "abstracts")[0]["words"], 7)
                self.assertEqual(result.status, status)
                self.assertIn("math", _detail_str(result, "counting_method"))
                self.assertEqual(result.code, "TEX105")

    def test_abstract_word_limit_counts_text_in_a_literal_input(self) -> None:
        self.write("summary.tex", "word " * 150 + "last\n")
        result = self.finding(
            "\\documentclass{article}\n\\begin{document}\n\\begin{abstract}\n"
            "\\input{summary}\n\\end{abstract}\n\\end{document}\n",
            ManuscriptConstraintOptions(abstract_max_words=150),
            "manuscript.abstract_words",
        )
        self.assertEqual(result.code, "TEX105")
        self.assertEqual(result.status, "failed", result.details)
        self.assertEqual(result.details["word_count_range"], [151, 151])

    def test_abstract_inputs_in_ambiguous_execution_contexts_are_inconclusive(self) -> None:
        self.write("summary.tex", "word " * 151 + "\n")
        for abstract in (
            r"\abstract{\input{summary}}",
            r"\begin{abstract}\iftrue\input{summary}\fi\end{abstract}",
        ):
            with self.subTest(abstract=abstract):
                result = self.finding(
                    r"\documentclass{article}" + abstract,
                    ManuscriptConstraintOptions(abstract_max_words=150),
                    "manuscript.abstract_words",
                )
                self.assertEqual(result.status, "inconclusive", result.details)
                self.assertTrue(result.incomplete)
                self.assertIsNone(result.details["word_count_range"])
                self.assertIn(
                    "abstract input could not be expanded unambiguously",
                    _detail_list(result, "abstracts")[0]["uncertainty"],
                )

    def test_keyword_limits_count_phrases_and_common_environments(self) -> None:
        for body in (
            r"\keywords{machine learning, testing; verification}",
            r"\begin{keyword}machine learning\sep testing\sep verification\end{keyword}",
            r"\begin{IEEEkeywords}machine learning, testing, verification\end{IEEEkeywords}",
        ):
            with self.subTest(body=body):
                source = r"\documentclass{article}" + body
                good = self.finding(
                    source,
                    ManuscriptConstraintOptions(keywords_min_count=3, keywords_max_count=3),
                    "manuscript.keyword_count",
                )
                self.assertEqual(good.details["count"], 3)
                self.assertEqual(good.status, "passed")
                bad = self.finding(
                    source,
                    ManuscriptConstraintOptions(keywords_max_count=2),
                    "manuscript.keyword_count",
                )
                self.assertEqual(bad.status, "failed")
                self.assertEqual(bad.code, "TEX106")
        absent = self.finding(
            r"\documentclass{article}",
            ManuscriptConstraintOptions(keywords_min_count=1),
            "manuscript.keyword_count",
        )
        self.assertEqual(absent.status, "failed")
        self.assertEqual(absent.details["count"], 0)

    def test_required_sections_match_literal_headings_not_body_claims(self) -> None:
        options = ManuscriptConstraintOptions(required_sections=("Data availability", "Funding"))
        result = self.finding(
            (
                r"\documentclass{article}\section*{DATA \emph{availability}}"
                "Funding is discussed in the body."
            ),
            options,
            "manuscript.required_sections",
        )
        self.assertEqual(result.status, "failed")
        self.assertEqual(result.details["missing"], ["Funding"])
        self.assertIn("adequacy is not assessed", result.message)
        self.assertEqual(result.code, "TEX107")
        present = self.finding(
            r"\documentclass{article}\section{Data availability}\subsection[Short]{Funding}",
            options,
            "manuscript.required_sections",
        )
        self.assertEqual(present.status, "passed")

    def test_selected_dependency_graph_excludes_unrelated_document_roots(self) -> None:
        self.write(
            "other.tex",
            (
                r"\documentclass{report}\usepackage{todonotes}\begin{abstract}Other text."
                r"\end{abstract}\section{Funding}"
            ),
        )
        self.write("paper/main.tex", r"\documentclass{article}\input{sections/body}")
        self.write(
            "paper/sections/body.tex",
            r"\begin{abstract}Selected text.\end{abstract}\section{Results}",
        )
        self.write("paper/sections/other.tex", r"\section{Funding}")
        options = ManuscriptConstraintOptions(
            expected_document_class="article",
            forbidden_packages=("todonotes",),
            require_abstract=True,
            required_sections=("Funding",),
        )
        results = {
            item.rule: item
            for item in check_manuscript_constraints(self.root, "paper/main.tex", options)
        }
        self.assertEqual(results["manuscript.document_class"].status, "passed")
        self.assertEqual(results["manuscript.forbidden_packages"].status, "passed")
        self.assertEqual(results["manuscript.abstract_required"].status, "passed")
        self.assertEqual(results["manuscript.required_sections"].status, "failed")
        self.assertEqual(
            results["manuscript.inventory"].details["content_sources"],
            ["paper/main.tex", "paper/sections/body.tex"],
        )

    def test_comments_code_examples_and_text_after_document_end_do_not_count(self) -> None:
        source = r"""\documentclass{article}
% \usepackage{todonotes}
\begin{verbatim}
\begin{abstract}Example only.\end{abstract}
\section{Funding}
\usepackage{todonotes}
\end{verbatim}
\verb|\keywords{example}|
\end{document}
\section{Funding}
\begin{abstract}Unreachable.\end{abstract}
"""
        self.write("main.tex", source)
        options = ManuscriptConstraintOptions(
            require_abstract=True,
            forbidden_packages=("todonotes",),
            required_sections=("Funding",),
            keywords_min_count=1,
        )
        results = {
            item.rule: item for item in check_manuscript_constraints(self.root, "main.tex", options)
        }
        self.assertEqual(results["manuscript.abstract_required"].status, "failed")
        self.assertEqual(results["manuscript.forbidden_packages"].status, "passed")
        self.assertEqual(results["manuscript.required_sections"].status, "failed")
        self.assertEqual(results["manuscript.keyword_count"].status, "failed")
        self.assertEqual((self.root / "main.tex").read_text(), source)

    def test_conditional_and_macro_generated_declarations_are_inconclusive(self) -> None:
        cases = (
            (
                r"\ifdefined\foo\documentclass{article}\fi",
                ManuscriptConstraintOptions(expected_document_class="article"),
                "manuscript.document_class",
            ),
            (
                r"\documentclass[\opts]{article}",
                ManuscriptConstraintOptions(required_class_options=("twocolumn",)),
                "manuscript.class_options",
            ),
            (
                r"\documentclass{article}\newcommand{\loadit}{\usepackage{todonotes}}",
                ManuscriptConstraintOptions(forbidden_packages=("todonotes",)),
                "manuscript.forbidden_packages",
            ),
            (
                r"\documentclass{article}\newcommand{\ab}{\begin{abstract}Text.\end{abstract}}",
                ManuscriptConstraintOptions(require_abstract=True),
                "manuscript.abstract_required",
            ),
            (
                r"\documentclass{article}\begin{abstract}Known \unknown.\end{abstract}",
                ManuscriptConstraintOptions(abstract_max_words=1),
                "manuscript.abstract_words",
            ),
            (
                r"\documentclass{article}\keywords{\terms}",
                ManuscriptConstraintOptions(keywords_max_count=4),
                "manuscript.keyword_count",
            ),
            (
                r"\documentclass{article}\section{\statement}",
                ManuscriptConstraintOptions(required_sections=("Funding",)),
                "manuscript.required_sections",
            ),
        )
        for source, options, rule in cases:
            with self.subTest(rule=rule):
                result = self.finding(source, options, rule)
                self.assertEqual(result.status, "inconclusive")
                self.assertEqual(result.severity, "error")

    def test_multiple_or_unclosed_abstracts_are_inconclusive(self) -> None:
        for body in (
            r"\begin{abstract}One.\end{abstract}\abstract{Two.}",
            r"\begin{abstract}Never closed.",
            r"\begin{abstract}\emph{\end{abstract}}",
        ):
            result = self.finding(
                r"\documentclass{article}" + body,
                ManuscriptConstraintOptions(require_abstract=True),
                "manuscript.abstract_required",
            )
            self.assertEqual(result.status, "inconclusive")

    def test_missing_or_dynamic_source_inputs_prevent_false_pass(self) -> None:
        for target in ("missing", r"\generated"):
            result = self.finding(
                r"\documentclass{article}\input{" + target + "}",
                ManuscriptConstraintOptions(forbidden_packages=("todonotes",)),
                "manuscript.forbidden_packages",
            )
            self.assertEqual(result.status, "inconclusive")
            self.assertTrue(result.details["uncertainty"])

    def test_missing_figures_and_bibliographies_do_not_hide_a_definite_result(self) -> None:
        options = ManuscriptConstraintOptions(expected_document_class="article")
        for command in (
            r"\includegraphics{missing.png}",
            r"\includegraphics{a.png}\includegraphics{b.pdf}",
            r"\bibliography{refs}",
            r"\addbibresource{refs.bib}",
            r"\bibliographystyle{styles/custom}",
        ):
            with self.subTest(command=command):
                result = self.finding(
                    r"\documentclass{report}" + command, options, "manuscript.document_class"
                )
                self.assertEqual((result.status, result.severity), ("failed", "error"))
                self.assertEqual(result.details["uncertainty"], [])

    def test_missing_source_files_still_make_every_constraint_inconclusive(self) -> None:
        options = ManuscriptConstraintOptions(expected_document_class="article")
        for command in (
            r"\input{missing}",
            r"\input{missing}\includegraphics{missing}",
            r"\includegraphics{a.png}\input{chapter}",
            r"\usepackage{local/missing}",
        ):
            with self.subTest(command=command):
                result = self.finding(
                    r"\documentclass{article}" + command, options, "manuscript.document_class"
                )
                self.assertEqual(result.status, "inconclusive")
                self.assertTrue(result.details["uncertainty"])
                self.assertNotIn("..", result.message)
                self.assertIn("but the project has no such file", result.message)
                self.assertTrue(result.message.endswith("."), result.message)

    def test_messages_state_values_limits_and_counts_in_plain_words(self) -> None:
        self.write(
            "main.tex",
            r"\documentclass[draft]{report}\usepackage{todonotes,graphicx,geometry}"
            r"\begin{abstract}one two\end{abstract}",
        )
        options = ManuscriptConstraintOptions(
            expected_document_class="article",
            required_class_options=("twocolumn", "10pt"),
            forbidden_class_options=("draft",),
            forbidden_packages=("todonotes", "geometry", "hyperref", "amsmath"),
            require_abstract=True,
            abstract_min_words=3,
            keywords_max_count=2,
        )
        messages = {
            item.rule: item.message
            for item in check_manuscript_constraints(self.root, "main.tex", options)
        }
        self.assertEqual(
            messages["manuscript.document_class"],
            "Declared document class: report; expected: article.",
        )
        self.assertEqual(
            messages["manuscript.class_options"],
            "Missing required class options: 10pt, twocolumn; "
            "forbidden class options present: draft.",
        )
        self.assertEqual(
            messages["manuscript.forbidden_packages"],
            "Forbidden packages declared: todonotes, geometry (main.tex:1).",
        )
        self.assertEqual(
            messages["manuscript.abstract_required"],
            "Found 1 supported literal abstract declaration; one nonempty abstract is required.",
        )
        self.assertEqual(
            messages["manuscript.abstract_words"],
            "Abstract source word count: 2; allowed: at least 3 words.",
        )
        self.assertEqual(
            messages["manuscript.keyword_count"],
            "Literal keyword count: 0; allowed: at most 2 keywords.",
        )
        for message in messages.values():
            self.assertNotIn("[", message)
            self.assertNotIn("None", message)
        clean = self.finding(
            r"\documentclass{article}\usepackage{graphicx}",
            ManuscriptConstraintOptions(forbidden_packages=("todonotes", "geometry")),
            "manuscript.forbidden_packages",
        )
        self.assertEqual(
            clean.message,
            "No forbidden package is declared directly (forbidden: todonotes, geometry).",
        )

    def test_word_and_keyword_ranges_are_spelled_out(self) -> None:
        for minimum, maximum, words in (
            (None, 5, "at most 5 words"),
            (1, None, "at least 1 word"),
            (3, 5, "3 to 5 words"),
            (4, 4, "exactly 4 words"),
        ):
            with self.subTest(minimum=minimum, maximum=maximum):
                result = self.finding(
                    r"\documentclass{article}\begin{abstract}one two\end{abstract}",
                    ManuscriptConstraintOptions(
                        abstract_min_words=minimum, abstract_max_words=maximum
                    ),
                    "manuscript.abstract_words",
                )
                self.assertTrue(result.message.endswith(f"allowed: {words}."), result.message)

    def test_default_options_do_not_emit_compliance_passes_or_read_input(self) -> None:
        self.assertEqual(
            check_manuscript_constraints(
                self.root / "absent", "main.tex", ManuscriptConstraintOptions()
            ),
            [],
        )

    def test_empty_class_options_are_literal_and_definitions_are_not_content(self) -> None:
        self.write("custom.cls", r"\newcommand{\example}{\abstract{Only a definition.}}")
        result = self.finding(
            r"\documentclass[]{custom}",
            ManuscriptConstraintOptions(forbidden_class_options=("draft",)),
            "manuscript.class_options",
        )
        self.assertEqual(result.status, "passed")
        absent = self.finding(
            r"\documentclass{custom}",
            ManuscriptConstraintOptions(require_abstract=True),
            "manuscript.abstract_required",
        )
        self.assertEqual(absent.status, "failed")
        self.assertEqual(absent.details["abstracts"], [])

    def test_repeated_inputs_and_nested_abstracts_are_not_definitive_counts(self) -> None:
        self.write("body.tex", r"\abstract{Repeated abstract.}")
        repeated = self.finding(
            r"\documentclass{article}\input{body}\input{body}",
            ManuscriptConstraintOptions(abstract_min_words=1),
            "manuscript.abstract_words",
        )
        self.assertEqual(repeated.status, "inconclusive")
        self.assertIn("repeated source inclusion", repeated.message)
        nested = self.finding(
            r"\documentclass{article}\begin{abstract}\begin{abstract}Text."
            r"\end{abstract}\end{abstract}",
            ManuscriptConstraintOptions(abstract_min_words=1),
            "manuscript.abstract_words",
        )
        self.assertEqual(nested.status, "inconclusive")
        self.assertTrue(all(item["uncertainty"] for item in _detail_list(nested, "abstracts")))

    def test_commands_after_document_end_do_not_select_another_root(self) -> None:
        self.write("other.tex", r"\documentclass{report}\usepackage{todonotes}")
        result = self.finding(
            r"\documentclass{article}\end{document}\input{other}",
            ManuscriptConstraintOptions(expected_document_class="article"),
            "manuscript.document_class",
        )
        self.assertEqual(result.status, "passed")
        self.assertEqual(len(_detail_list(result, "declarations")), 1)

    def test_endinput_stops_heading_and_dependency_search_in_included_file(self) -> None:
        self.write("funding.tex", r"\section{Funding}")
        self.write("body.tex", "\\endinput\n\\section{Funding}\n\\input{funding}\n")
        self.write("main.tex", "\\documentclass{article}\n\\input{body}\n\\section{Results}\n")
        options = ManuscriptConstraintOptions(required_sections=("Funding", "Results"))
        findings = {
            item.rule: item for item in check_manuscript_constraints(self.root, "main.tex", options)
        }
        missing = findings["manuscript.required_sections"]
        self.assertEqual(missing.code, "TEX107")
        self.assertEqual(missing.status, "failed")
        self.assertEqual(missing.details["missing"], ["Funding"])
        self.assertEqual(
            [item["heading"] for item in _detail_list(missing, "headings")], ["Results"]
        )
        self.assertNotIn(
            "funding.tex", _detail_list(findings["manuscript.inventory"], "content_sources")
        )
        self.write("body.tex", "\\section{Funding}\n\\endinput\n")
        present = next(
            item
            for item in check_manuscript_constraints(self.root, "main.tex", options)
            if item.rule == "manuscript.required_sections"
        )
        self.assertEqual(present.status, "passed")

    def test_endinput_same_line_conditional_and_macro_contexts_are_inconclusive(self) -> None:
        for source in (
            "\\endinput\\section{Funding}\n",
            "\\iffalse\\endinput\n\\fi\\section{Funding}\n",
            r"\def\stop{\endinput}\stop\section{Funding}",
        ):
            with self.subTest(source=source):
                self.write("body.tex", source)
                result = self.finding(
                    "\\documentclass{article}\n\\input{body}\n",
                    ManuscriptConstraintOptions(required_sections=("Funding",)),
                    "manuscript.required_sections",
                )
                self.assertEqual(result.status, "inconclusive")
                self.assertEqual(result.severity, "error")
                self.assertIn("endinput", result.message)

    def test_defined_conditional_names_do_not_block_headings_or_abstracts(self) -> None:
        source = (
            r"\documentclass{article}\newif\ifanonymous\anonymousfalse"
            r"\begin{abstract}Short findings here.\end{abstract}"
            r"\section{Funding}None."
        )
        options = ManuscriptConstraintOptions(
            require_abstract=True, required_sections=("Funding",), abstract_max_words=10
        )
        self.write("main.tex", source)
        results = {
            item.rule: item for item in check_manuscript_constraints(self.root, "main.tex", options)
        }
        self.assertEqual(results["manuscript.required_sections"].status, "passed")
        self.assertEqual(results["manuscript.abstract_required"].status, "passed")
        self.assertEqual(results["manuscript.abstract_words"].status, "passed")

    def test_executed_conditional_still_blocks_the_declarations_it_encloses(self) -> None:
        result = self.finding(
            r"\documentclass{article}\iftrue\section{Funding}\fi",
            ManuscriptConstraintOptions(required_sections=("Funding",)),
            "manuscript.required_sections",
        )
        self.assertEqual(result.status, "inconclusive")
        self.assertEqual(result.details["unconfirmed"], ["Funding"])
        self.assertEqual(result.details["missing"], [])
        self.assertIn("Could not confirm", result.message)
        self.assertNotIn("Missing", result.message)

    def test_unresolved_abstract_macros_bound_the_word_count(self) -> None:
        source = (
            r"\documentclass{article}\begin{abstract}We evaluate \ours{} on three"
            r" datasets.\end{abstract}"
        )
        for minimum, maximum, status in (
            (1, 10, "passed"),
            (20, 30, "failed"),
            (0, 4, "failed"),
            (5, 5, "inconclusive"),
        ):
            with self.subTest(minimum=minimum, maximum=maximum):
                result = self.finding(
                    source,
                    ManuscriptConstraintOptions(
                        abstract_min_words=minimum, abstract_max_words=maximum
                    ),
                    "manuscript.abstract_words",
                )
                self.assertEqual(result.status, status, result.details)
        abstracts = _detail_list(result, "abstracts")
        self.assertEqual(abstracts[0]["word_count_range"], [5, 6])
        self.assertEqual(abstracts[0]["unresolved_macros"], 1)
        self.assertIn("\\ours", result.message)

    def test_resolved_ambiguous_graphics_lookup_is_not_graph_incompleteness(self) -> None:
        (self.root / "fig.pdf").write_bytes(b"%PDF-1.7\n")
        (self.root / "fig.png").write_bytes(b"\x89PNG\r\n\x1a\n")
        result = self.finding(
            r"\documentclass{article}\usepackage{graphicx}"
            r"\begin{abstract}Some findings.\end{abstract}\includegraphics{fig}",
            ManuscriptConstraintOptions(require_abstract=True),
            "manuscript.abstract_required",
        )
        self.assertEqual(result.status, "passed", result.details["uncertainty"])

    def test_definitions_and_bibliography_commands_leave_no_word_count_gap(self) -> None:
        result = self.finding(
            r"\documentclass{article}\newcommand{\R}{\mathbb{R}}"
            r"\begin{abstract}Three real words.\end{abstract}",
            ManuscriptConstraintOptions(
                abstract_min_words=3, abstract_max_words=3, require_abstract=True
            ),
            "manuscript.abstract_words",
        )
        self.assertEqual(result.status, "passed", result.details)
        self.assertEqual(_detail_list(result, "abstracts")[0]["word_count_range"], [3, 3])

    def test_invalid_count_ranges_and_conflicting_class_options_are_rejected(self) -> None:
        cases: tuple[tuple[dict[str, Any], str], ...] = (
            ({"abstract_min_words": -1}, "abstract_min_words must be a nonnegative integer"),
            (
                {"keywords_min_count": 3, "keywords_max_count": 2},
                "keywords_min_count must not exceed keywords_max_count",
            ),
            (
                {"required_class_options": ("draft",), "forbidden_class_options": ("draft",)},
                "Class option 'draft' is in both required_class_options and "
                "forbidden_class_options",
            ),
            ({"require_abstract": "yes"}, "require_abstract must be a boolean"),
            (
                {"required_sections": ("",)},
                "required_sections must be a list of nonempty strings",
            ),
            (
                {"forbidden_packages": ("amsmath", "todonotes", "amsmath")},
                "forbidden_packages lists 'amsmath' more than once",
            ),
            (
                {"forbidden_class_options": ("a,b",)},
                "forbidden_class_options entry 'a,b' must be a single literal name",
            ),
            (
                {"expected_document_class": "a,b"},
                "expected_document_class must be a single nonempty class name",
            ),
            ({"abstract_max_words": True}, "abstract_max_words must be a nonnegative integer"),
        )
        for values, named in cases:
            with self.subTest(values=values):
                with self.assertRaises(PreparationError) as raised:
                    ManuscriptConstraintOptions(**values)
                self.assertIn(named, str(raised.exception))


# The class-option and package constraints of the camera-ready preset.
CAMERA_READY = ManuscriptConstraintOptions(
    forbidden_class_options=("draft",), forbidden_packages=("showframe",)
)
CLASS_OPTIONS = "manuscript.class_options"
PACKAGES = "manuscript.forbidden_packages"


class PlacedGapTests(ProjectTestCase):
    r"""A construct the scan cannot read matters only where it can change a constraint.

    The class options are fixed by ``\documentclass`` and what runs before it, and packages
    can be loaded only before ``\begin{document}``. Each relaxation comes with a case where
    the same construct really can hide a violation and the constraint stays undecided.
    """

    def statuses(
        self, text: str, options: ManuscriptConstraintOptions = CAMERA_READY
    ) -> dict[str, str]:
        """Write ``main.tex`` with ``text`` and return the status of each finding by rule.

        Args:
            text: The whole source of ``main.tex``.
            options: The constraints to check.

        Returns:
            The status of each finding, by rule.
        """
        self.write("main.tex", text)
        return {
            item.rule: item.status
            for item in check_manuscript_constraints(self.root, "main.tex", options)
        }

    @clean_case("TEX102", "TEX103")
    def test_csname_in_a_definition_or_in_bibliography_boilerplate_decides_nothing(self) -> None:
        for preamble, body in (
            # Defined but never used: the \csname never runs.
            ("\\newcommand{\\mark}[1]{\\expandafter\\xdef\\csname m@#1\\endcsname{x}}\n", ""),
            # Used only in the body, where no package can be loaded.
            ("\\newcommand{\\mark}[1]{\\csname m@#1\\endcsname}\n", "\\mark{a}\n"),
            # A comparison builds a token and runs nothing.
            (
                "",
                "\\begin{thebibliography}{1}\n\\expandafter\\ifx\\csname url\\endcsname\\relax\n"
                "\\def\\url#1{\\texttt{#1}}\\fi\n\\bibitem{k} A.\n\\end{thebibliography}\n",
            ),
            # In the body, \catcode and \csname cannot reach the class or a package load.
            ("", "\\providecommand\\x{\\catcode`\\%12\\relax}\\csname bibitem\\endcsname{k}\n"),
        ):
            with self.subTest(preamble=preamble, body=body):
                results = self.statuses(
                    "\\documentclass{article}\n\\usepackage{graphicx}\n"
                    + preamble
                    + "\\begin{document}\nText.\n"
                    + body
                    + "\\end{document}\n"
                )
                self.assertEqual(results[CLASS_OPTIONS], "passed")
                self.assertEqual(results[PACKAGES], "passed")

    def test_csname_that_may_load_a_package_keeps_the_package_check_open(self) -> None:
        for preamble in (
            "\\csname usepackage\\endcsname{showframe}\n",
            "\\newcommand{\\load}{\\csname usepackage\\endcsname{showframe}}\n\\load\n",
            "\\newcommand{\\load}[1]{\\csname #1\\endcsname{showframe}}\n"
            "\\AtBeginDocument{}\\let\\loadit\\load\n",
            "\\catcode`\\|=0 |usepackage{showframe}\n",
        ):
            with self.subTest(preamble=preamble):
                results = self.statuses(
                    "\\documentclass{article}\n" + preamble + "\\begin{document}\n\\end{document}\n"
                )
                self.assertEqual(results[PACKAGES], "inconclusive")
                # After the class declaration nothing can change its options.
                self.assertEqual(results[CLASS_OPTIONS], "passed")

    def test_construct_before_the_class_keeps_the_class_options_open(self) -> None:
        for prologue in (
            "\\PassOptionsToClass{draft}{article}\n",
            "\\csname PassOptionsToClass\\endcsname{draft}{article}\n",
            "\\input{missing}\n",
        ):
            with self.subTest(prologue=prologue):
                results = self.statuses(
                    prologue + "\\documentclass{article}\n\\begin{document}\n\\end{document}\n"
                )
                self.assertEqual(results[CLASS_OPTIONS], "inconclusive")
                self.assertEqual(results[PACKAGES], "inconclusive")
        late = self.statuses(
            "\\documentclass{article}\n\\PassOptionsToClass{draft}{article}\n"
            "\\begin{document}\n\\end{document}\n"
        )
        self.assertEqual(late[CLASS_OPTIONS], "passed")

    def test_missing_input_is_a_gap_where_it_can_hold_what_a_constraint_reads(self) -> None:
        preamble = self.statuses(
            "\\documentclass{article}\n\\input{settings}\n\\begin{document}\n\\end{document}\n"
        )
        self.assertEqual(preamble[PACKAGES], "inconclusive")
        self.assertEqual(preamble[CLASS_OPTIONS], "passed")
        body = self.statuses(
            "\\documentclass{article}\n\\begin{document}\n\\input{chapter}\n\\end{document}\n",
            ManuscriptConstraintOptions(
                forbidden_packages=("showframe",), required_sections=("Funding",)
            ),
        )
        self.assertEqual(body[PACKAGES], "passed")
        self.assertEqual(body["manuscript.required_sections"], "inconclusive")

    def test_gap_after_the_end_of_the_document_never_runs(self) -> None:
        results = self.statuses(
            "\\documentclass{article}\n\\begin{document}\n\\end{document}\n"
            "\\csname usepackage\\endcsname{showframe}\n\\input{missing}\n",
            ManuscriptConstraintOptions(
                forbidden_packages=("showframe",), required_sections=("Funding",)
            ),
        )
        self.assertEqual(results[PACKAGES], "passed")
        self.assertEqual(results["manuscript.required_sections"], "failed")

    @clean_case("TEX102")
    def test_trailing_comma_and_comment_lines_in_class_options_are_literal(self) -> None:
        for declaration in (
            "\\documentclass[11pt,a4paper,]{article}",
            "\\documentclass[%\n 11pt,\n%twocolumn,\n a4paper,\n]{article}",
            "\\documentclass[11pt,%twocolumn\n a4paper]{article}",
        ):
            with self.subTest(declaration=declaration):
                results = self.statuses(declaration + "\n\\begin{document}\n\\end{document}\n")
                self.assertEqual(results[CLASS_OPTIONS], "passed")

    def test_trailing_comma_does_not_hide_a_forbidden_class_option(self) -> None:
        self.write("main.tex", "\\documentclass[11pt,draft,]{article}\n")
        result = next(
            item
            for item in check_manuscript_constraints(self.root, "main.tex", CAMERA_READY)
            if item.rule == CLASS_OPTIONS
        )
        self.assertEqual(result.status, "failed")
        self.assertEqual(result.details["present_forbidden"], ["draft"])

    def test_a_document_opener_that_may_not_run_does_not_end_the_preamble(self) -> None:
        # Review: \begin{document} inside \iffalse moved the start of the body, so that a
        # package loaded after it, before the real opener, counted as body text.
        loaded = "\\csname usepackage\\endcsname{showframe}\n"
        for skipped in ("\\iffalse\n\\begin{document}\n\\fi\n", "\\ifdraft\\begin{document}\\fi\n"):
            with self.subTest(skipped=skipped):
                statuses = self.statuses(
                    "\\documentclass{article}\n"
                    + skipped
                    + loaded
                    + "\\begin{document}\nText.\n\\end{document}\n"
                )
                self.assertEqual(statuses[PACKAGES], "inconclusive")
        # After the opener that runs, the same construct can load no package.
        statuses = self.statuses(
            "\\documentclass{article}\n\\begin{document}\n" + loaded + "Text.\n\\end{document}\n"
        )
        self.assertEqual(statuses[PACKAGES], "passed")

    def test_grouped_endinput_in_a_bundled_package_leaves_only_what_follows_unclear(self) -> None:
        guard = (
            "\\ProvidesPackage{natbib}\n\\@ifclassloaded{agu2001}{\\PackageError{natbib}"
            "{Already included}{Remove it}\n  \\endinput}{}\n"
        )
        main = (
            "\\documentclass{article}\n\\usepackage{natbib}\n\\begin{document}\n\\end{document}\n"
        )
        self.write("natbib.sty", guard + "\\newcommand{\\citet}{x}\n")
        results = self.statuses(main)
        self.assertEqual(results[CLASS_OPTIONS], "passed")
        self.assertEqual(results[PACKAGES], "passed")
        # A forbidden package after the \endinput may or may not load: not a pass.
        self.write("natbib.sty", guard + "\\RequirePackage{showframe}\n")
        self.assertEqual(self.statuses(main)[PACKAGES], "inconclusive")
        # A&A's line-number package stops behind a conditional of its own; what follows
        # may not run, which no class option and no permitted package depends on.
        switch = "\\newif\\ifnonumbers\n\\ifnonumbers\n  \\endinput\n\\fi\n"
        self.write("natbib.sty", switch + "\\RequirePackage[switch]{lineno}\n")
        results = self.statuses(main)
        self.assertEqual(results[CLASS_OPTIONS], "passed")
        self.assertEqual(results[PACKAGES], "passed")
        # Counter-test: a forbidden package after it may or may not load.
        self.write("natbib.sty", switch + "\\RequirePackage{showframe}\n")
        self.assertEqual(self.statuses(main)[PACKAGES], "inconclusive")
        # A hook may run the \endinput later, in another file.
        self.write("natbib.sty", "\\AtBeginDocument{\\endinput}\n\\newcommand{\\citet}{x}\n")
        self.assertEqual(
            self.statuses(main, ManuscriptConstraintOptions(required_sections=("Funding",)))[
                "manuscript.required_sections"
            ],
            "inconclusive",
        )

    def test_unreadable_package_in_the_preamble_cannot_change_the_class_options(self) -> None:
        main = (
            "\\documentclass{article}\n\\usepackage{algorithm}\n"
            "\\begin{document}\n\\end{document}\n"
        )
        # Not UTF-8 and with a NUL byte: the package cannot be read, and may load any
        # package itself.
        self.write("algorithm.sty", b"\\ProvidesPackage{algorithm}\x00\xff\n")
        results = self.statuses(main)
        self.assertEqual(results[CLASS_OPTIONS], "passed")
        self.assertEqual(results[PACKAGES], "inconclusive")
        # A Latin-1 byte in its copyright line, as in the algorithm.sty that venue kits
        # ship: the package is read, and it loads nothing that is forbidden.
        self.write("algorithm.sty", b"%% Copyright (C) Rog\xe9rio\n\\ProvidesPackage{algorithm}\n")
        results = self.statuses(main)
        self.assertEqual(results[CLASS_OPTIONS], "passed")
        self.assertEqual(results[PACKAGES], "passed")
        # Counter-test: what such a package loads is read too.
        self.write(
            "algorithm.sty",
            b"%% Copyright (C) Rog\xe9rio\n\\ProvidesPackage{algorithm}\n"
            b"\\RequirePackage{showframe}\n",
        )
        self.assertNotEqual(self.statuses(main)[PACKAGES], "passed")


if __name__ == "__main__":
    unittest.main()
