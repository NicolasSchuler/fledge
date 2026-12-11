"""Behavior fixtures for scoped offline citation and bibliography metadata checks."""

from __future__ import annotations

import unittest
from dataclasses import replace
from typing import Any
from unittest.mock import patch

from latexprep.build.bibliography_controls import read_bibliography_evidence
from latexprep.checks.bibliography.checks import check_bibliography_coverage_and_fields
from latexprep.core.cancellation import AnalysisCancelled
from latexprep.core.errors import PreparationError
from latexprep.core.findings import Finding, has_blockers
from latexprep.core.options.bibliography_options import BibliographyOptions
from latexprep.core.options.bibliography_transform_options import BibliographyTransformOptions
from latexprep.transforms.bibliography_transform import plan_bibliography
from tests.support import ProjectTestCase


def listed(finding: Finding, key: str) -> list:
    """Read one list-valued detail of a finding without narrowing every element.

    Args:
        finding: The finding whose details are read.
        key: The name of the detail; a missing detail reads as an empty list.

    Returns:
        The list the detail holds.
    """
    value = finding.details.get(key, [])
    assert isinstance(value, list), value
    return value


class BibliographyCheckTests(ProjectTestCase):
    """Tests of the offline citation coverage and bibliography field checks.

    They cover citation coverage, uncited entries, required fields, DOIs, page ranges, URL
    syntax, capitalization, fuzzy duplicates, scope and input limits, option validation and
    cancellation of ``check_bibliography_coverage_and_fields``.
    """

    def setUp(self) -> None:
        """Start each test with the default ``BibliographyOptions``."""
        super().setUp()
        self.options = BibliographyOptions()

    def manuscript(self, body: str = "", *, resources: str = "references") -> None:
        r"""Write ``main.tex``, an article with ``body`` followed by ``\bibliography``.

        Args:
            body: The text of the document before the bibliography.
            resources: The argument of ``\bibliography``.
        """
        self.write(
            "main.tex",
            "\\documentclass{article}\n\\begin{document}\n"
            + body
            + "\n\\bibliography{"
            + resources
            + "}\n\\end{document}\n",
        )

    def check(self, **options: Any) -> list[Finding]:
        """Run ``check_bibliography_coverage_and_fields`` on ``main.tex``.

        Args:
            **options: Fields that replace those of ``self.options``.

        Returns:
            The findings of the check.
        """
        return check_bibliography_coverage_and_fields(
            self.root, "main.tex", replace(self.options, **options)
        )

    def rows(self, suffix: str, **options: Any) -> list[Finding]:
        """Run :meth:`check` and keep the findings of one rule.

        Args:
            suffix: The rule name after ``bibliography.``.
            **options: Fields that replace those of ``self.options``.

        Returns:
            The findings whose rule is ``bibliography.<suffix>``.
        """
        return [item for item in self.check(**options) if item.rule == f"bibliography.{suffix}"]

    def test_citation_coverage_uses_selected_resources_and_inline_entries(self) -> None:
        self.manuscript(
            "\\input{chapter}\n\\citep[see][p.~2]{used,missing}\n"
            "\\begin{thebibliography}{9}\\bibitem{inline}Text\\end{thebibliography}\n"
            "\\cite{inline}\n% \\cite{comment}\n\\verb|\\cite{example}|"
        )
        self.write("chapter.tex", "A citation \\parencite{used}.")
        self.write("references.bib", "@article{used,title={A work}}")
        self.write("unselected.bib", "@misc{missing,title={Must not satisfy the citation}}")
        rows = self.rows("citation_coverage")
        self.assertEqual(
            [(row.details.get("key"), row.status) for row in rows], [("missing", "failed")]
        )
        self.assertEqual(rows[0].severity, "error")
        self.assertEqual(rows[0].code, "BIB101")
        self.assertEqual(rows[0].path, "main.tex")
        self.assertEqual(rows[0].message, "Citation key 'missing' has no entry in references.bib.")
        self.assertEqual(
            rows[0].next_step,
            "Correct the citation key, or add an entry with this key to the bibliography file.",
        )
        self.write("references.bib", "@article{used,title={A work}}\n@misc{missing}")
        self.assertEqual([row.status for row in self.rows("citation_coverage")], ["passed"])

    def test_a_missing_citation_names_every_bibliography_file_the_document_reads(self) -> None:
        self.manuscript("\\cite{missing}", resources="first,second")
        self.write("first.bib", "@misc{one}")
        self.write("second.bib", "@misc{two}")
        (row,) = self.rows("citation_coverage")
        self.assertEqual(
            row.message, "Citation key 'missing' has no entry in first.bib or second.bib."
        )
        self.write("third.bib", "@misc{three}")
        self.manuscript("\\cite{missing}", resources="first,second,third")
        (row,) = self.rows("citation_coverage")
        self.assertEqual(
            row.message,
            "Citation key 'missing' has no entry in first.bib, second.bib or third.bib.",
        )

    def test_dynamic_and_incomplete_coverage_is_inconclusive(self) -> None:
        cases = (
            ("\\ifdefined\\flag\\cite{missing}\\fi", "@misc{known}"),
            ("\\newcommand{\\mycite}[1]{\\cite{#1}}\\mycite{missing}", "@misc{known}"),
            ("\\cite{\\selectedkey}", "@misc{known}"),
            ("\\input{absent}\\cite{missing}", "@misc{known}"),
            ("\\cite{missing}", "@misc{known}\n@article{broken,title={"),
            ("\\autocites{known}{missing}{known}{known}{known}{known}{extra}", "@misc{known}"),
        )
        for source, bib in cases:
            with self.subTest(source=source):
                self.manuscript(source)
                self.write("references.bib", bib)
                rows = self.rows("citation_coverage")
                self.assertTrue(rows)
                self.assertTrue(all(row.status == "inconclusive" for row in rows))
                self.assertFalse(any(row.severity == "error" for row in rows))
                missing = [row for row in rows if row.details.get("key") == "missing"]
                self.assertTrue(
                    all(
                        row.message.endswith(
                            "This is not certain: Fledge could not read every "
                            "citation or bibliography entry."
                        )
                        for row in missing
                    )
                )

    def test_citations_from_a_local_package_wrapper_make_coverage_inconclusive(self) -> None:
        self.write(
            "main.tex",
            "\\documentclass{article}\n\\usepackage{localrefs}\n"
            "\\begin{document}\\cite{used}\\workref{other}\\bibliography{references}"
            "\\end{document}",
        )
        self.write("localrefs.sty", r"\newcommand{\workref}[1]{\cite{#1}}")
        self.write("references.bib", "@misc{used}@misc{other}")
        rows = [
            item
            for item in self.check()
            if item.rule in {"bibliography.citation_coverage", "bibliography.uncited_entries"}
        ]
        self.assertEqual({item.code for item in rows}, {"BIB101", "BIB102"})
        self.assertEqual({item.status for item in rows}, {"inconclusive"})
        self.assertTrue(any(r"\workref" in item.message for item in rows))

    def test_all_roots_keeps_citation_resolution_per_document(self) -> None:
        self.manuscript("\\cite{only_other}")
        self.write("references.bib", "@misc{only_main}")
        self.write("other.tex", "\\documentclass{article}\\cite{only_other}\\bibliography{other}")
        self.write("other.bib", "@misc{only_other}")
        rows = self.rows("citation_coverage", all_roots=True)
        failed = [row for row in rows if row.status == "failed"]
        self.assertEqual(len(failed), 1)
        self.assertEqual(failed[0].details["document"], "main.tex")
        self.assertEqual(failed[0].details["key"], "only_other")
        self.assertTrue(
            any(row.status == "passed" and row.details["document"] == "other.tex" for row in rows)
        )

    def test_uncited_entries_respect_nocite_aliases_and_relationships(self) -> None:
        original = (
            "@inproceedings{child,crossref={parent},related={related},xdata={data}}\n"
            "@proceedings{parent,title={Proceedings}}\n@misc{related}\n@xdata{data}\n"
            "@set{set,entryset={member}}\n@misc{member}\n"
            "@misc{primary,ids={alias}}\n@misc{unused}\n"
        )
        self.manuscript("\\cite{child,alias}\\nocite{set}")
        path = self.write("references.bib", original)
        rows = self.rows("uncited_entries")
        self.assertEqual([row.status for row in rows], ["failed"])
        self.assertEqual([item["entry"] for item in listed(rows[0], "entries")], ["unused"])
        self.assertEqual(
            rows[0].message, "1 of 8 bibliography entries is not cited in the paper: unused."
        )
        self.assertEqual((rows[0].path, rows[0].line), ("references.bib", 8))
        self.assertEqual(rows[0].code, "BIB102")
        self.assertEqual(rows[0].severity, "warning")
        self.assertEqual(path.read_text(), original)
        self.manuscript("\\nocite{*}")
        self.assertEqual([row.status for row in self.rows("uncited_entries")], ["passed"])
        self.write("references.bib", "@set{collection,entryset={one,two}}\n@misc{one}\n@misc{two}")
        self.manuscript("\\cite{one}")
        self.assertEqual([row.status for row in self.rows("uncited_entries")], ["passed"])

    def test_uncited_candidates_are_inconclusive_for_filters_and_dynamic_relationships(
        self,
    ) -> None:
        cases = (
            ("\\cite{used}\\printbibliography[type=article]", "@misc{used}\n@misc{unused}"),
            ("\\cite{used}", "@misc{used,xdata=parents}\n@misc{unused}"),
            ("\\cite{used}", "@misc{used,crossref={missing}}\n@misc{unused}"),
            ("\\begin{refsection}\\cite{used}\\end{refsection}", "@misc{used}\n@misc{unused}"),
        )
        for source, bib in cases:
            with self.subTest(source=source, bib=bib):
                self.manuscript(source)
                self.write("references.bib", bib)
                rows = self.rows("uncited_entries")
                self.assertTrue(
                    any(
                        item["entry"] == "unused" for row in rows for item in listed(row, "entries")
                    )
                )
                self.assertTrue(all(row.status == "inconclusive" for row in rows))

    def test_observed_keys_resolve_only_citation_expansion_for_unused_entries(self) -> None:
        """Retain uncertain resources, scope and filters without changing literal coverage."""
        self.write("references.bib", "@misc{used}\n@misc{unused}")
        citation = "\\newcommand{\\mycite}[1]{\\cite{#1}}\\mycite{used}\n"
        for extra in (
            "",
            "\\bibliography{missing}",
            "\\printbibliography[type=article]",
            "\\defbibfilter{filtered}{type=book}",
            "\\DeclareSourcemap{rules}",
        ):
            with self.subTest(extra=extra):
                self.manuscript(citation + extra)
                findings = check_bibliography_coverage_and_fields(
                    self.root,
                    "main.tex",
                    replace(self.options, max_references=2),
                    observed_citations=("used",),
                )
                coverage = [row for row in findings if row.code == "BIB101"]
                self.assertEqual({row.status for row in coverage}, {"inconclusive"})
                unused = [row for row in findings if row.code == "BIB102"]
                self.assertEqual(
                    [entry["entry"] for row in unused for entry in listed(row, "entries")],
                    ["unused"],
                )
                self.assertEqual(
                    {row.status for row in unused}, {"inconclusive" if extra else "failed"}
                )
                limit = [row for row in findings if row.code == "BIB120"]
                self.assertEqual(
                    {row.status for row in limit}, {"inconclusive" if extra else "passed"}
                )

    def test_observed_nocite_all_does_not_clear_a_print_filter(self) -> None:
        """A build can cite all entries while the backend still filters the printed list."""
        self.write("references.bib", "@misc{used}\n@misc{unused}")
        self.manuscript("\\cite{used}\\printbibliography[type=article]")
        findings = check_bibliography_coverage_and_fields(
            self.root, "main.tex", observed_nocite_all=True
        )
        self.assertEqual([row.status for row in findings if row.code == "BIB101"], ["passed"])
        self.assertEqual([row.status for row in findings if row.code == "BIB102"], ["inconclusive"])

    def test_ordinary_macro_and_conditional_definitions_keep_coverage_conclusive(self) -> None:
        self.write("references.bib", "@article{used,title={A work}}")
        self.manuscript(
            "\\newcommand{\\R}{\\mathbb{R}}\n\\def\\shorthand{text}\n\\let\\old\\relax\n"
            "\\renewcommand{\\arraystretch}{1.2}\n\\ifdefined\\flag\\relax\\fi\n\\cite{used}"
        )
        self.assertEqual([row.status for row in self.rows("citation_coverage")], ["passed"])
        self.assertEqual([row.status for row in self.rows("uncited_entries")], ["passed"])
        for body, reason in (
            ("\\ifdefined\\flag\\cite{used}\\fi", "conditional citation or bibliography"),
            ("\\newcommand{\\mycite}[1]{\\cite{#1}}\\mycite{used}", "macro definition of citation"),
            ("\\csname cite\\endcsname{used}", "category-code execution"),
        ):
            with self.subTest(body=body):
                self.manuscript(body)
                rows = self.rows("citation_coverage")
                self.assertTrue(rows)
                self.assertTrue(all(row.status == "inconclusive" for row in rows))
                self.assertTrue(
                    any(reason in str(item) for row in rows for item in listed(row, "uncertainty"))
                )

    def test_resolved_source_dependencies_do_not_make_every_check_inconclusive(self) -> None:
        # TeX's lookup order selects fig.pdf; the reported alternative is evidence,
        # not missing evidence, so it must not spread uncertainty to every rule.
        self.manuscript("\\includegraphics{fig}\n\\cite{used}")
        self.write("fig.pdf", b"%PDF-1.4")
        self.write("fig.png", b"\x89PNG\r\n\x1a\n")
        self.write("references.bib", "@article{used,pages={1--2},url={https://example.org/}}")
        rows = self.check()
        self.assertEqual(
            {row.rule: row.status for row in rows},
            {
                "bibliography.citation_coverage": "passed",
                "bibliography.uncited_entries": "passed",
                "bibliography.page_ranges": "passed",
                "bibliography.url_syntax": "passed",
            },
        )

    def test_many_uncited_entries_collapse_into_one_listed_finding(self) -> None:
        self.manuscript("\\cite{used}")
        self.write(
            "references.bib",
            "@misc{used}\n" + "".join(f"@misc{{spare{index}}}\n" for index in range(1, 6)),
        )
        rows = self.rows("uncited_entries")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].status, "failed")
        self.assertEqual(
            rows[0].message,
            "5 of 6 bibliography entries are not cited in the paper: spare1, spare2, spare3 "
            "(+2 more).",
        )
        self.assertEqual(
            [(item["entry"], item["path"], item["line"]) for item in listed(rows[0], "entries")],
            [(f"spare{index}", "references.bib", index + 1) for index in range(1, 6)],
        )

    def test_checks_without_supported_items_are_not_applicable_rather_than_passed(self) -> None:
        self.manuscript("\\cite{used}")
        self.write("references.bib", "@misc{used}")
        reported = {
            "bibliography.required_fields",
            "bibliography.missing_doi",
            "bibliography.page_ranges",
            "bibliography.url_syntax",
        }
        rows = [
            row
            for row in self.check(
                doi_entry_types=("article",), required_fields=(("article", ("author",)),)
            )
            if row.rule in reported
        ]
        self.assertEqual({row.rule for row in rows}, reported)
        self.assertTrue(all(row.status == "not_applicable" for row in rows))
        self.assertTrue(all(row.severity == "info" for row in rows))
        self.assertTrue(all(row.message == "No supported items to check." for row in rows))
        self.assertTrue(all(row.details["checked"] == 0 for row in rows))
        self.assertFalse(has_blockers(rows))

    def test_all_roots_unions_usage_without_importing_other_resources(self) -> None:
        self.manuscript("\\cite{first}")
        self.write("references.bib", "@misc{first}\n@misc{second}")
        self.write("other.tex", "\\documentclass{article}\\cite{second}\\bibliography{references}")
        self.write("unused-resource.bib", "@misc{unselected}")
        rows = self.rows("uncited_entries")
        self.assertEqual([item["entry"] for item in listed(rows[0], "entries")], ["second"])
        self.assertEqual(
            [row.status for row in self.rows("uncited_entries", all_roots=True)], ["passed"]
        )

    def test_required_fields_are_entry_type_specific_and_accept_alternatives(self) -> None:
        self.manuscript()
        self.write(
            "references.bib",
            "@article{missing,title={Known},year={2026}}\n"
            "@book{edited,title={Book},editor={A. Editor},date={2026-01}}\n"
            "@software{tool,title={{Tool}},version={1.0}}",
        )
        requirements = (
            ("*", ("title",)),
            ("article", ("author", "year|date")),
            ("book", ("author|editor", "year|date")),
        )
        rows = self.rows("required_fields", required_fields=requirements)
        self.assertEqual(
            [(row.details["entry"], row.details["requirement"]) for row in rows],
            [("missing", "author")],
        )
        self.assertEqual(rows[0].code, "BIB103")
        self.assertEqual(rows[0].severity, "error")
        self.assertTrue(has_blockers(rows))
        self.write(
            "references.bib",
            "@article{complete,title={A {GPU} title},author={A. Author},year=2026}",
        )
        self.assertEqual(
            [row.status for row in self.rows("required_fields", required_fields=requirements)],
            ["passed"],
        )
        self.assertFalse(self.rows("required_fields"))

    def test_required_fields_do_not_guess_macro_values_or_inheritance(self) -> None:
        self.manuscript()
        self.write(
            "references.bib",
            "@string{person={A. Author}}\n"
            "@article{macro,author=person}\n@article{child,crossref={parent}}\n"
            "@proceedings{parent,author={A. Author}}",
        )
        rows = self.rows("required_fields", required_fields=(("article", ("author",)),))
        self.assertEqual({row.details["entry"] for row in rows}, {"macro", "child"})
        self.assertTrue(all(row.status == "inconclusive" for row in rows))
        self.assertTrue(all(row.severity == "error" for row in rows))
        self.assertTrue(has_blockers(rows))
        self.write("references.bib", "@article{empty,author={{ }}}")
        self.assertEqual(
            [
                row.status
                for row in self.rows("required_fields", required_fields=(("article", ("author",)),))
            ],
            ["failed"],
        )

    def test_missing_doi_is_opt_in_advisory_and_type_specific(self) -> None:
        self.manuscript()
        self.write(
            "references.bib", "@article{missing,title={Article}}\n@software{tool,title={Tool}}"
        )
        self.assertFalse(self.rows("missing_doi"))
        rows = self.rows("missing_doi", doi_entry_types=("article",))
        self.assertEqual([row.details["entry"] for row in rows], ["missing"])
        self.assertEqual(rows[0].code, "BIB104")
        self.assertEqual(rows[0].severity, "warning")
        self.assertFalse(has_blockers(rows))
        self.write("references.bib", "@article{present,doi={10.1234/Work}}")
        self.assertEqual(
            [row.status for row in self.rows("missing_doi", doi_entry_types=("article",))],
            ["passed"],
        )

    def test_macro_and_inherited_doi_presence_is_inconclusive(self) -> None:
        self.manuscript()
        self.write(
            "references.bib",
            "@article{macro,doi=identifier}\n"
            "@article{child,xdata={parent}}\n@xdata{parent,doi={10.1234/Work}}",
        )
        rows = self.rows("missing_doi", doi_entry_types=("article",))
        self.assertEqual({row.details["entry"] for row in rows}, {"macro", "child"})
        self.assertTrue(all(row.status == "inconclusive" for row in rows))
        self.assertFalse(has_blockers(rows))

    def test_required_doi_uncertainty_blocks_while_doi_advisories_do_not(self) -> None:
        self.manuscript()
        self.write(
            "references.bib",
            "@article{macro,doi=identifier}\n"
            "@article{child,xdata={parent}}\n@xdata{parent,doi={10.1234/Work}}",
        )
        requirements = (("article", ("doi",)),)
        required = self.rows("required_fields", required_fields=requirements)
        advisory = self.rows("missing_doi", doi_entry_types=("article",))
        self.assertEqual({row.details["entry"] for row in required}, {"macro", "child"})
        self.assertTrue(all(row.status == "inconclusive" for row in required))
        self.assertTrue(all(row.severity == "error" for row in required))
        self.assertTrue(has_blockers(required))
        self.assertFalse(has_blockers(advisory))
        self.write("references.bib", "@article{missing}")
        required = self.rows("required_fields", required_fields=requirements)
        self.assertEqual([row.status for row in required], ["failed"])
        self.assertTrue(has_blockers(required))
        self.write("references.bib", "@article{present,doi={10.1234/Work}}")
        required = self.rows("required_fields", required_fields=requirements)
        self.assertEqual([row.status for row in required], ["passed"])
        self.assertFalse(has_blockers(required))

    def test_required_field_coverage_uncertainty_blocks_without_claiming_missing_metadata(
        self,
    ) -> None:
        for field in ("author", "doi"):
            requirements = (("article", (field,)),)
            for body, resource, bibliography in (
                ("", "missing", "@article{known}"),
                ("", "references", b"@article{known,title={Unreadable\xff}}"),
                ("", "references", "@article{broken,title={"),
                ("", "\\selectedresource", "@article{known}"),
                (
                    "\\ifdefined\\flag\\cite{known}\\fi",
                    "references",
                    "@article{known,author={A. Author},doi={10.1234/Work}}",
                ),
            ):
                with self.subTest(field=field, resource=resource, bibliography=bibliography):
                    self.manuscript(body, resources=resource)
                    self.write("references.bib", bibliography)
                    rows = self.rows("required_fields", required_fields=requirements)
                    self.assertTrue(rows)
                    self.assertTrue(all(row.status == "inconclusive" for row in rows))
                    self.assertTrue(all(row.severity == "error" for row in rows))
                    self.assertTrue(has_blockers(rows))

    def test_page_ranges_accept_single_prefixed_and_multiple_ranges(self) -> None:
        self.manuscript()
        self.write(
            "references.bib",
            "@misc{single,pages=12}\n@misc{prefixed,pages={S2--S10}}\n"
            "@misc{multiple,pages={1, 3--5, 9-12}}",
        )
        self.assertEqual([row.status for row in self.rows("page_ranges")], ["passed"])
        self.write("references.bib", "@misc{reversed,pages={20--10}}\n@misc{bad,pages={10---12}}")
        rows = self.rows("page_ranges")
        self.assertEqual({row.details["entry"] for row in rows}, {"reversed", "bad"})
        self.assertEqual({row.code for row in rows}, {"BIB105"})
        self.assertTrue(all(row.status == "failed" for row in rows))

    def test_article_number_pages_are_checked_like_page_ranges(self) -> None:
        self.manuscript()
        self.write(
            "references.bib",
            "@article{acm,pages={263:1--263:52}}\n@article{one,pages={51:1}}\n"
            "@article{hyphen,pages={32:699-32:721}}",
        )
        self.assertEqual([row.status for row in self.rows("page_ranges")], ["passed"])
        self.write(
            "references.bib",
            "@article{reversed,pages={263:52--263:1}}\n@article{across,pages={6:1--7:3}}",
        )
        rows = {row.details["entry"]: row.status for row in self.rows("page_ranges")}
        self.assertEqual(rows, {"reversed": "failed", "across": "inconclusive"})

    def test_a_typed_dash_is_one_page_for_bibtex_styles_and_a_range_for_biblatex(self) -> None:
        # The ACM Digital Library exports en dashes; IEEEtran.bst then prints "p." for a page range.
        bibliography = "@article{dsm,pages={337–356}}\n@article{em,pages={32:699—32:721}}\n"
        self.manuscript()
        self.write("references.bib", bibliography)
        rows = self.rows("page_ranges")
        self.assertEqual(
            {row.details["entry"]: row.status for row in rows}, {"dsm": "failed", "em": "failed"}
        )
        self.assertIn("write -- instead", rows[0].message)
        self.write(
            "main.tex",
            "\\documentclass{article}\n\\usepackage{biblatex}\n\\addbibresource{references.bib}\n"
            "\\begin{document}\n\\printbibliography\n\\end{document}\n",
        )
        self.assertEqual([row.status for row in self.rows("page_ranges")], ["passed"])
        # Without a main file, as in a bibliography-only folder, the backend is unknown.
        (self.root / "main.tex").unlink()
        rows = [
            item
            for item in check_bibliography_coverage_and_fields(self.root, None, self.options)
            if item.rule == "bibliography.page_ranges"
        ]
        self.assertEqual({row.status for row in rows}, {"inconclusive"})

    def test_all_root_page_ranges_use_each_resources_declaring_backends(self) -> None:
        self.manuscript(resources="references,shared")
        self.write(
            "other.tex",
            "\\documentclass{article}\n\\usepackage{biblatex}\n"
            "\\addbibresource{other.bib}\\addbibresource{shared.bib}\n"
            "\\begin{document}\\printbibliography\\end{document}",
        )
        for name in ("references", "other", "shared"):
            self.write(f"{name}.bib", f"@article{{{name},pages={{10–20}}}}")
        options = replace(self.options, all_roots=True)
        for main in ("main.tex", "other.tex", None):
            with self.subTest(main=main):
                rows = [
                    item
                    for item in check_bibliography_coverage_and_fields(self.root, main, options)
                    if item.rule == "bibliography.page_ranges"
                ]
                self.assertEqual(
                    {(item.path, item.status) for item in rows},
                    {("references.bib", "failed"), ("shared.bib", "failed")},
                )

    def test_page_range_unknown_notation_and_macros_are_inconclusive(self) -> None:
        self.manuscript()
        self.write(
            "references.bib",
            "@misc{roman,pages={iv--x}}\n@misc{macro,pages=pageRange}\n"
            "@misc{prefixes,pages={A1--B2}}",
        )
        rows = self.rows("page_ranges")
        self.assertEqual(len(rows), 3)
        self.assertTrue(all(row.status == "inconclusive" for row in rows))

    def test_url_syntax_distinguishes_valid_and_malformed_literals(self) -> None:
        self.manuscript()
        self.write(
            "references.bib",
            "@misc{url,url={https://example.org/a%20b?q=1#part}}\n"
            "@misc{ip,url={http://[2001:db8::1]:8080/a}}",
        )
        self.assertEqual([row.status for row in self.rows("url_syntax")], ["passed"])
        self.write(
            "references.bib",
            "@misc{host,url={https:///missing}}\n"
            "@misc{port,url={https://example.org:wrong/a}}\n"
            "@misc{escape,url={https://example.org/a%zz}}\n"
            "@misc{space,url={https://example.org/a b}}",
        )
        rows = self.rows("url_syntax")
        self.assertEqual(
            {row.details["entry"] for row in rows}, {"host", "port", "escape", "space"}
        )
        self.assertEqual({row.code for row in rows}, {"BIB106"})
        self.assertTrue(all(row.status == "failed" for row in rows))

    def test_url_macros_markup_and_other_schemes_are_inconclusive(self) -> None:
        self.manuscript()
        self.write(
            "references.bib",
            "@misc{macro,url=webaddress}\n"
            "@misc{markup,url={\\url{https://example.org}}}\n"
            "@misc{urn,url={urn:isbn:12345}}",
        )
        rows = self.rows("url_syntax")
        self.assertEqual(len(rows), 3)
        self.assertTrue(all(row.status == "inconclusive" for row in rows))

    def test_a_dblp_escaped_underscore_in_a_url_is_named(self) -> None:
        self.manuscript()
        self.write(
            "references.bib",
            "@misc{dblp,url={http://papers.nips.cc/paper\\_files/paper/2023/hash/a.html}}\n"
            "@misc{mixed,url={http://example.org/a\\_b\\%20}}",
        )
        rows = {row.details["entry"]: row for row in self.rows("url_syntax")}
        self.assertEqual({row.status for row in rows.values()}, {"inconclusive"})
        self.assertIn("TeX escape \\_", rows["dblp"].message)
        self.assertIn("write a plain _", rows["dblp"].message)
        self.assertIn("markup", rows["mixed"].message)

    def test_capitalization_is_opt_in_and_respects_nested_braces(self) -> None:
        self.manuscript()
        self.write(
            "references.bib",
            "@misc{risk,title={A GPU and iPhone study}}\n"
            "@misc{protected,title={A {GPU} and {{iPhone}} study}}\n"
            "@misc{ordinary,title={An ordinary study}}",
        )
        self.assertFalse(self.rows("capitalization"))
        rows = self.rows("capitalization", check_capitalization=True)
        self.assertEqual([row.details["entry"] for row in rows], ["risk"])
        self.assertEqual(rows[0].details["tokens"], ["GPU", "iPhone"])
        self.assertEqual(rows[0].code, "BIB107")
        self.assertEqual(rows[0].evidence_kind, "heuristic")
        self.write("references.bib", "@misc{protected,title={A {GPU} study}}")
        self.assertEqual(
            [row.status for row in self.rows("capitalization", check_capitalization=True)],
            ["passed"],
        )

    def test_capitalization_macros_are_inconclusive(self) -> None:
        self.manuscript()
        self.write(
            "references.bib", "@misc{macro,title=titleText}\n@misc{command,title={A \\GPU{} study}}"
        )
        rows = self.rows("capitalization", check_capitalization=True)
        self.assertEqual(len(rows), 2)
        self.assertTrue(all(row.status == "inconclusive" for row in rows))

    def test_fuzzy_duplicates_are_advisory_distinct_from_exact_dois(self) -> None:
        self.manuscript()
        original = (
            "@article{first,title={A bounded bibliography checker},"
            "author={A. Author},year=2026,doi={10.1234/A}}\n"
            "@article{candidate,title={A bounded bibliographic checker},"
            "author={A. Author},year=2026,doi={10.1234/B}}\n"
            "@article{other_author,title={A bounded bibliography checker},"
            "author={B. Author},year=2026}\n"
            "@article{other_year,title={A bounded bibliography checker},"
            "author={A. Author},year=2025}\n"
        )
        path = self.write("references.bib", original)
        self.assertFalse(self.rows("fuzzy_duplicates"))
        rows = self.rows(
            "fuzzy_duplicates", check_fuzzy_duplicates=True, fuzzy_duplicate_threshold=0.85
        )
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].details["entry"], "candidate")
        self.assertEqual(rows[0].details["first_entry"], "first")
        self.assertEqual(rows[0].code, "BIB108")
        self.assertEqual((rows[0].severity, rows[0].evidence_kind), ("warning", "heuristic"))
        self.assertEqual(path.read_text(), original)
        self.assertEqual(
            [
                row.status
                for row in self.rows(
                    "fuzzy_duplicates", check_fuzzy_duplicates=True, fuzzy_duplicate_threshold=1.0
                )
            ],
            ["passed"],
        )
        self.write("references.bib", original.replace("10.1234/B", "10.1234/A"))
        self.assertEqual(
            [
                row.status
                for row in self.rows(
                    "fuzzy_duplicates", check_fuzzy_duplicates=True, fuzzy_duplicate_threshold=0.85
                )
            ],
            ["passed"],
        )

    def test_fuzzy_duplicates_report_missing_metadata_and_budget_uncertainty(self) -> None:
        self.manuscript()
        self.write("references.bib", "@misc{unknown,title=titleText,author={A. Author},year=2026}")
        rows = self.rows("fuzzy_duplicates", check_fuzzy_duplicates=True)
        self.assertEqual([row.status for row in rows], ["inconclusive"])
        self.write(
            "references.bib",
            "@misc{a,title={First},author={A. Author},year=2026}\n"
            "@misc{b,title={Second},author={A. Author},year=2026}",
        )
        with patch("latexprep.checks.bibliography._duplicates._MAX_FUZZY_PAIRS", 0):
            rows = self.rows("fuzzy_duplicates", check_fuzzy_duplicates=True)
        self.assertEqual([row.status for row in rows], ["inconclusive"])
        self.assertIn("comparison count", rows[0].message)

    def test_unselected_malformed_resources_and_content_after_end_are_ignored(self) -> None:
        self.manuscript("\\cite{used}")
        self.write("references.bib", "@misc{used,url={https://example.org}}")
        self.write("unused.bib", "@misc{broken,title={")
        with (self.root / "main.tex").open("a") as stream:
            stream.write("\\cite{ghost}\\bibliography{unused}")
        self.assertEqual([row.status for row in self.rows("citation_coverage")], ["passed"])
        self.assertEqual([row.status for row in self.rows("url_syntax")], ["passed"])

    def test_bibliography_only_scope_and_input_limits_report_uncertainty(self) -> None:
        self.write("references.bib", "@misc{known,url={https:///missing}}")
        rows = check_bibliography_coverage_and_fields(self.root)
        self.assertTrue(
            any(row.rule == "bibliography.url_syntax" and row.status == "failed" for row in rows)
        )
        self.assertTrue(
            all(
                row.status == "inconclusive"
                for row in rows
                if row.rule in {"bibliography.citation_coverage", "bibliography.uncited_entries"}
            )
        )
        self.manuscript("\\cite{known}")
        with patch("latexprep.checks.bibliography.checks.MAX_RESOURCES_TOTAL_BYTES", 4):
            rows = self.check(required_fields=(("*", ("title",)),))
        self.assertTrue(rows)
        self.assertTrue(all(row.status == "inconclusive" for row in rows))
        self.assertTrue(any("byte budget" in row.message for row in rows))

    def test_all_root_discovery_and_conditional_metadata_do_not_claim_completeness(self) -> None:
        self.manuscript("\\nocite{*}")
        self.write("references.bib", "@misc{known}")
        # A NUL byte: not text in any encoding that is read, unlike a Latin-1 file.
        self.write("unreadable.tex", b"\\documentclass{article}\x00\xff")
        rows = self.check(all_roots=True)
        self.assertTrue(all(row.status == "inconclusive" for row in rows))
        self.assertTrue(any("All-root discovery" in row.message for row in rows))
        self.manuscript("\\ifdefined\\flag\\nocite{known}\\fi")
        rows = self.rows("required_fields", required_fields=(("*", ("title",)),))
        self.assertTrue(all(row.status == "inconclusive" for row in rows))
        self.assertTrue(all(row.severity == "error" for row in rows))
        self.assertTrue(has_blockers(rows))

    def test_extreme_page_numbers_and_single_letter_titles_remain_bounded(self) -> None:
        self.manuscript()
        digits = "9" * 5_000
        self.write("references.bib", "@misc{large,title={t},pages={1--" + digits + "}}")
        rows = self.check(required_fields=(("*", ("title",)),))
        self.assertEqual(
            [
                row.status
                for row in rows
                if row.rule in {"bibliography.required_fields", "bibliography.page_ranges"}
            ],
            ["passed", "passed"],
        )

    def test_option_validation_and_cooperative_cancellation(self) -> None:
        invalid: tuple[dict[str, Any], ...] = (
            {"check_urls": 1},
            {"fuzzy_duplicate_threshold": True},
            {"fuzzy_duplicate_threshold": 0},
            {"fuzzy_duplicate_threshold": float("nan")},
            {"doi_entry_types": ("Article",)},
            {"required_fields": (("article", ("author||editor",)),)},
            {"required_fields": (("article", ("title",)), ("article", ("year",)))},
        )
        for options in invalid:
            with self.subTest(options=options), self.assertRaises(PreparationError):
                replace(self.options, **options)
        self.manuscript()
        self.write("references.bib", "@misc{known}")
        with patch(
            "latexprep.checks.bibliography.checks.cancellation_point",
            side_effect=AnalysisCancelled("Analysis cancelled"),
        ):
            with self.assertRaisesRegex(AnalysisCancelled, "Analysis cancelled"):
                self.check()

    def test_bibliography_hygiene_checks(self) -> None:
        self.manuscript("\\cite{bad,child}")
        self.write(
            "references.bib",
            "@proceedings{parent,title={Proc.},year={2024}}\n"
            "@article{bad,\n"
            "  title={{All Braced & 100% Bad_Title for Bayesian Methods}},\n"
            "  author={Alice Smith, Bob Jones, Carol Lee; World Health Organization et al. and},\n"
            "  journal=late_macro,\n"
            "  year={to appear},\n"
            "  month={jan},\n"
            "  pages={10-20},\n"
            "  volume={},\n"
            "  isbn={0-306-40615-3},\n"
            "  issn={0317-8472},\n"
            "  file={/Users/alice/paper.pdf},\n"
            "  bdsk-file-1={abc},\n"
            "  note={Caf\u00e9}\n"
            "}\n"
            "@inproceedings{child,title={A Gaussian study},author={Ada Lovelace},"
            "year={2024},crossref={parent}}\n"
            "@string{late_macro={Journal of Testing}}\n",
        )
        opts = BibliographyOptions(
            check_capitalization=True,
            check_tex_escapes=True,
            check_author_syntax=True,
            check_identifiers=True,
            check_field_hygiene=True,
            check_bibtex_ordering=True,
        )
        findings = check_bibliography_coverage_and_fields(self.root, "main.tex", opts)
        by_code: dict[str, list[Finding]] = {}
        for item in findings:
            if item.code:
                by_code.setdefault(item.code, []).append(item)
        # Mid-title eponym (Gaussian) flagged by BIB107.
        self.assertTrue(
            any("Gaussian" in listed(item, "tokens") for item in by_code.get("BIB107", []))
        )
        for code in ("BIB114", "BIB115", "BIB116", "BIB117", "BIB118"):
            self.assertTrue(
                any(item.status == "failed" for item in by_code.get(code, [])),
                (code, by_code.get(code)),
            )

        # Clean .bib passes BIB114-BIB118 (including valid ISBN-10, ISBN-13, ISSN).
        self.write(
            "references.bib",
            "@string{early_macro={Journal of Testing}}\n"
            "@inproceedings{child,title={A {Gaussian} study},"
            "author={Ada Lovelace and {World Health Organization}},"
            "year={2024},month=jan,pages={10--20},isbn={978-0-306-40615-7},issn={0317-8471},"
            "journal=early_macro,crossref={parent}}\n"
            "@proceedings{parent,title={Proc.},year={2024},isbn={0-306-40615-2}}\n",
        )
        self.manuscript("\\cite{child}")
        clean = check_bibliography_coverage_and_fields(self.root, "main.tex", opts)
        for code in ("BIB114", "BIB115", "BIB116", "BIB117", "BIB118"):
            statuses = [item.status for item in clean if item.code == code]
            self.assertEqual(statuses, ["passed"], (code, statuses))

        # Regression: superscript digits in ISBN do not crash; mixed valid+invalid escapes
        # catch the unescaped &; \url{a_b} is not flagged; multi-ISBN parses cleanly.
        self.write(
            "references.bib",
            "@article{edge,title={A \\& B & C},note={See \\url{https://example.org/a_b}},"
            "author={Ada Lovelace},year={2024},isbn={978\u00b2000000000}}\n"
            "@article{multi,title={Clean},author={Ada Lovelace},year={2024},"
            "isbn={978-0-306-40615-7, 0-306-40615-2}}\n",
        )
        self.manuscript("\\cite{edge,multi}")
        edge_findings = check_bibliography_coverage_and_fields(self.root, "main.tex", opts)
        self.assertTrue(any(f.code == "BIB116" and f.status == "failed" for f in edge_findings))
        self.assertTrue(
            any(
                f.code == "BIB114"
                and f.status == "failed"
                and any(i["field"] == "title" for i in f.details.get("issues", []))  # type: ignore[union-attr]
                for f in edge_findings
            )
        )
        self.assertFalse(
            any(
                f.code == "BIB114"
                and f.status == "failed"
                and any(i["field"] == "note" for i in f.details.get("issues", []))  # type: ignore[union-attr]
                for f in edge_findings
            )
        )

    def test_post_build_aux_bcf_citations_and_strip_manager_fields(self) -> None:
        out_dir = self.root / "out"
        out_dir.mkdir()
        (out_dir / "main.aux").write_text(
            "\\bibdata{references}\n\\citation{macrokey}\n", encoding="utf-8"
        )
        ev_aux = read_bibliography_evidence(out_dir, 1_000_000)
        self.assertEqual(ev_aux.observed_citations, ("macrokey",))
        self.assertFalse(ev_aux.observed_nocite_all)

        (out_dir / "main.bcf").write_text(
            "<bcf:controlfile xmlns:bcf='https://sourceforge.net/projects/biblatex'>"
            "<bcf:section number='0'><bcf:citekey>biberkey</bcf:citekey></bcf:section>"
            "</bcf:controlfile>",
            encoding="utf-8",
        )
        ev_bcf = read_bibliography_evidence(out_dir, 1_000_000)
        self.assertEqual(ev_bcf.observed_citations, ("biberkey",))

        # Dynamic citation macro (\mycite) blocks literal pruning, works with observed_citations.
        self.write(
            "main.tex",
            "\\documentclass{article}\n"
            "\\newcommand{\\mycite}[1]{\\cite{#1}}\n"
            "\\begin{document}\n\\mycite{used}\n\\bibliography{references}\n\\end{document}\n",
        )
        self.write(
            "references.bib",
            "@misc{used,title={Used},file={/tmp/a.pdf},bdsk-file-1={xyz}}\n"
            "@misc{unused,title={Unused}}\n",
        )
        cov = check_bibliography_coverage_and_fields(
            self.root, "main.tex", observed_citations=("used",)
        )
        uncited = [item for item in cov if item.code == "BIB102"]
        self.assertEqual([item.status for item in uncited], ["failed"])
        self.assertEqual([row["entry"] for row in listed(uncited[0], "entries")], ["unused"])

        proposal = plan_bibliography(
            self.root,
            "main.tex",
            BibliographyTransformOptions(cited_only=True, strip_manager_fields=True),
            observed_citations=("used",),
        )
        rewritten = proposal.files["references.bib"].decode("utf-8")
        self.assertIn("@misc{used", rewritten)
        self.assertNotIn("@misc{unused", rewritten)
        self.assertNotIn("bdsk-file-1", rewritten)
        self.assertNotIn("file=", rewritten)

    def test_package_bibitem_wrapper_and_multi_root_observed_citations_stay_sound(self) -> None:
        # 1. A .sty macro wrapping \bibitem cannot be cleared by observed citation keys alone.
        self.write("custom.sty", "\\newcommand{\\addentry}[1]{\\bibitem{#1} #1.}\n")
        self.write(
            "main.tex",
            "\\documentclass{article}\n\\usepackage{custom}\n"
            "\\begin{document}\n\\cite{inline}\n"
            "\\begin{thebibliography}{9}\n\\addentry{inline}\n\\end{thebibliography}\n"
            "\\end{document}\n",
        )
        self.write("refs.bib", "@misc{other,title={Other}}\n")
        sty_findings = {
            f.code: f
            for f in check_bibliography_coverage_and_fields(
                self.root, "main.tex", observed_citations=("inline",)
            )
        }
        self.assertEqual(sty_findings["BIB101"].status, "inconclusive")

        # 2. Under all_roots=True, observed_citations applies only to the observed main root.
        multi = self.root / "multi"
        multi.mkdir()
        (multi / "main.tex").write_text(
            "\\documentclass{article}\\begin{document}\\cite{a}\\bibliography{m}\\end{document}\n",
            encoding="utf-8",
        )
        (multi / "other.tex").write_text(
            "\\documentclass{article}\\newcommand{\\mc}[1]{\\cite{#1}}"
            "\\begin{document}\\mc{b}\\bibliography{o}\\end{document}\n",
            encoding="utf-8",
        )
        (multi / "m.bib").write_text("@misc{a,title={A}}\n", encoding="utf-8")
        (multi / "o.bib").write_text("@misc{b,title={B}}\n", encoding="utf-8")
        opts = BibliographyOptions(
            all_roots=True, check_citation_coverage=True, check_uncited_entries=True
        )
        multi_findings = check_bibliography_coverage_and_fields(
            multi, "main.tex", opts, observed_citations=("a",)
        )
        bib101 = [f for f in multi_findings if f.code == "BIB101"]
        bib102 = [f for f in multi_findings if f.code == "BIB102"]
        # Key 'a' from main must never be injected as a missing citation in other.tex.
        self.assertFalse(
            any(
                row.get("key") == "a"
                for f in bib101
                for row in listed(f, "missing")
                if f.details.get("document") == "other.tex"
            )
        )
        self.assertTrue(bib102)
        self.assertTrue(all(f.status == "inconclusive" for f in bib102))


if __name__ == "__main__":
    unittest.main()
