"""Cross-document label resolution and arXiv submission manifest diagnostics."""

import json
from unittest.mock import patch

from latexprep.checks.submission import cross_doc_and_arxiv as checks
from latexprep.tex.expanded_document import expand_document
from tests.support import ProjectTestCase


class ExternalDocumentTests(ProjectTestCase):
    """Follow contained auxiliary inputs and report only unresolved external labels."""

    def test_retention_and_diagnostics_use_the_same_literal_declarations(self) -> None:
        main = "paper/main.tex"
        self.write(
            main,
            "\\documentclass{article}\n\\input{declarations}\n\\begin{document}Text\\end{document}",
        )
        self.write(
            "paper/declarations.tex",
            "% \\externaldocument{example}\n"
            "\\verb|\\externaldocument{example}|\n"
            "\\newcommand{\\unused}{\\externaldocument{example}}\n"
            "\\externaldocument [P-] % line break\n {supp}\n",
        )
        for path in ("example.aux", "supp.aux", "paper/supp.aux"):
            self.write(path, r"\newlabel{key}{{1}{1}}")
        document = expand_document(self.root, main)
        expected = checks.external_document_aux_files(self.root, document)
        self.assertEqual(expected, {"paper/supp.aux"})
        self.assertEqual(
            checks.external_document_aux_files_in_sources(
                self.root, [main, "paper/declarations.tex"], main=main
            ),
            expected,
        )

    def test_nested_cyclic_inputs_match_the_files_kept_for_submission(self) -> None:
        main = "paper/main.tex"
        self.write(
            main,
            "\\documentclass{article}\n\\externaldocument[S-]{supp.aux}\n"
            "\\begin{document}\n\\label{S-local}\\ref{S-local}\\ref{S-found}\n"
            "\\ref{S-absent}\n\\end{document}",
        )
        self.write("paper/supp.aux", r"\@input{chap.aux}\@input{absent.aux}")
        self.write("paper/chap.aux", r"\@input{supp.aux}\newlabel{found@cref}{{1}{1}}")
        self.write("unrelated.aux", r"\newlabel{absent}{{2}{2}}")
        document = expand_document(self.root, main)
        expected = {"paper/supp.aux", "paper/chap.aux"}
        self.assertEqual(checks.external_document_aux_files(self.root, document), expected)
        self.assertEqual(
            checks.external_document_aux_files_in_sources(
                self.root, [main, "ignored.pdf", "missing.tex"], main=main
            ),
            expected,
        )
        (issue,) = checks.external_document_findings(self.root, document)
        self.assertEqual(
            (issue.code, issue.status, issue.path, issue.line), ("TEX021", "failed", main, 5)
        )
        self.assertEqual(issue.details["key"], "S-absent")

    def test_missing_and_oversized_targets_do_not_supply_labels(self) -> None:
        self.write(
            "main.tex",
            "\\documentclass{article}\n\\externaldocument{missing}\n"
            "\\externaldocument{large}\n\\externaldocument{\\dynamic}\n"
            "\\newcommand{\\hidden}{\\externaldocument{unused}}\n"
            "\\begin{document}Text\\end{document}",
        )
        self.write("large.aux", r"\newlabel{key}{{1}{1}}")
        document = expand_document(self.root, "main.tex")
        with patch.object(checks, "MAX_SOURCE_BYTES", 8):
            self.assertEqual(checks.external_document_aux_files(self.root, document), set())
            issues = checks.external_document_findings(self.root, document)
        self.assertEqual(
            [(i.details["kind"], i.details["aux_path"]) for i in issues],
            [("missing_aux", "missing.aux"), ("missing_aux", "large.aux")],
        )

    def test_unprefixed_reference_is_not_attributed_to_a_specific_target(self) -> None:
        self.write("main.tex", "\\externaldocument{supp}\n\\begin{document}\\ref{x}\\end{document}")
        self.write("supp.aux", "")
        self.assertEqual(
            checks.external_document_findings(self.root, expand_document(self.root, "main.tex")), []
        )

    def test_xr_hyper_url_dead_branch_and_nested_parent_aux_resolution(self) -> None:
        self.write(
            "paper/main.tex",
            "\\documentclass{article}\n"
            "\\externaldocument{../supp/supp}[https://example.com/supp.pdf]\n"
            "\\iffalse\\externaldocument{dead}\\fi\n"
            "\\begin{document}\\ref{thm:one}\\end{document}\n",
        )
        self.write("supp/supp.aux", "\\newlabel{thm:one}{{1}{1}}\n")
        document = expand_document(self.root, "paper/main.tex")
        targets = checks.external_document_targets(document)
        self.assertEqual([(t.prefix, t.aux_path) for t in targets], [("", "../supp/supp.aux")])
        self.assertEqual(checks.external_document_aux_files(self.root, document), {"supp/supp.aux"})
        self.assertEqual(checks.external_document_findings(self.root, document), [])
        self.assertEqual(
            checks.external_document_aux_files_in_sources(
                self.root, ("paper/main.tex",), main="paper/main.tex"
            ),
            {"supp/supp.aux"},
        )


class ArxivManifestTests(ProjectTestCase):
    """Report the affected manifest and field for malformed and stale submissions."""

    def test_invalid_json_and_wrong_field_types(self) -> None:
        for content, message in (
            ("{", "invalid JSON"),
            ("[]", "JSON object"),
            ('{"sources":"main.tex"}', "array"),
            ('{"sources":[1]}', "sources[0]"),
            ('{"process":[]}', "process"),
            ('{"process":{"compiler":" "}}', "non-empty string"),
        ):
            with self.subTest(content=content):
                self.write("00README.json", content)
                (issue,) = checks.arxiv_readme_findings(self.root, "main.tex")
                self.assertEqual(
                    (issue.code, issue.status, issue.path), ("PKG009", "failed", "00README.json")
                )
                self.assertIn(message, issue.message)

    def test_legacy_and_json_manifests_are_checked_independently(self) -> None:
        self.write("main.tex")
        self.write(
            "00README.XXX", "\n# ignored.tex toplevelfile\nold.tex topLevelFile\nnotes.tex ignore\n"
        )
        self.write(
            "00README.json",
            json.dumps({"sources": [{"filename": "main.tex", "usage": "toplevel"}], "process": {}}),
        )
        missing, different = checks.arxiv_readme_findings(self.root, "main.tex")
        self.assertEqual(
            (missing.path, missing.details["missing_file"]), ("00README.XXX", "old.tex")
        )
        self.assertEqual(different.details, {"toplevels": ["old.tex"], "main": "main.tex"})
        self.write("00README.XXX", "main.tex toplevelfile")
        self.assertEqual(checks.arxiv_readme_findings(self.root, "main.tex"), [])
