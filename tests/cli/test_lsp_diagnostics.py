"""Tests of the mapping from a report to the diagnostics an editor shows."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from unittest.mock import patch

from latexprep.cli.lsp_diagnostics import (
    MAX_PLACES_PER_FINDING,
    FileDiagnostic,
    report_diagnostics,
)
from latexprep.core.findings import Finding, Severity, Status
from latexprep.core.languagetool_schema import utf16_len
from latexprep.core.report import Report, redact_report
from tests.support import ProjectTestCase

MARKER_LINE = "  TODO fix  "
MAIN = "\\documentclass{article}\n" + MARKER_LINE + "\n"


def marker(
    path: str | None = "main.tex",
    line: int | None = 2,
    *,
    severity: Severity = "error",
    status: Status = "failed",
    suggestion: str | None = None,
    details: Mapping[str, object] | None = None,
) -> Finding:
    """Build an unfinished-text-marker finding, the plainest finding with a place."""
    return Finding(
        "source.edit_marker",
        "Unfinished text marker TODO.",
        severity=severity,
        status=status,
        path=path,
        line=line,
        suggestion=suggestion,
        details=details or {},
    )


class DiagnosticsTestCase(ProjectTestCase):
    """A project on disk and the diagnostics of a report about it."""

    def marks(
        self,
        findings: Sequence[Finding],
        files: Mapping[str, str | bytes] | None = None,
        *,
        documents: Mapping[str, str] | None = None,
        count_units: Callable[[str], int] = len,
    ) -> tuple[Path, dict[Path, list[FileDiagnostic]]]:
        """Write the project and map a report holding ``findings``.

        Args:
            findings: The findings of the report.
            files: The files of the project; a main file with a marker by default.
            documents: The source directory of each configured document.
            count_units: The length of a text in the editor's units.

        Returns:
            The project folder and the diagnostics of each file.
        """
        project = self.write_project({"main.tex": MAIN} if files is None else files)
        report = Report("inspect")
        report.findings.extend(findings)
        marks = report_diagnostics(
            redact_report(report),
            root=project,
            anchor=project / "main.tex",
            documents=documents or {},
            count_units=count_units,
        )
        return project, marks

    def only_mark(
        self,
        findings: Sequence[Finding],
        *,
        files: Mapping[str, str | bytes] | None = None,
        count_units: Callable[[str], int] = len,
    ) -> FileDiagnostic:
        """Return the single diagnostic of the main file, which must be the only one."""
        project, marks = self.marks(findings, files, count_units=count_units)
        self.assertEqual(list(marks), [project / "main.tex"])
        [mark] = marks[project / "main.tex"]
        return mark


class PlacementTests(DiagnosticsTestCase):
    """Where a finding's mark goes and which part of the line it covers."""

    def test_a_finding_marks_the_written_part_of_its_line(self):
        mark = self.only_mark([marker()])
        self.assertEqual((mark.line, mark.start, mark.end), (1, 2, 10))
        self.assertEqual(
            (mark.severity, mark.code, mark.href),
            ("error", "TEX001", "https://nicolasschuler.github.io/fledge/checks.html#tex001"),
        )
        self.assertTrue(mark.message.startswith("Unfinished text marker TODO.\nNext: "))

    def test_a_carriage_return_is_not_part_of_the_line(self):
        mark = self.only_mark([marker()], files={"main.tex": "first\r\n  word\r\n"})
        self.assertEqual((mark.line, mark.start, mark.end), (1, 2, 6))

    def test_a_byte_order_mark_is_not_part_of_the_first_line(self):
        mark = self.only_mark([marker(line=1)], files={"main.tex": b"\xef\xbb\xbfTODO\n"})
        self.assertEqual((mark.line, mark.start, mark.end), (0, 0, 4))

    def test_only_a_line_feed_ends_a_line(self):
        text = "first\u2028still first\x0cand still\nsecond TODO\n"
        mark = self.only_mark([marker()], files={"main.tex": text})
        self.assertEqual((mark.line, mark.start, mark.end), (1, 0, 11))

    def test_a_blank_line_is_marked_whole(self):
        mark = self.only_mark([marker()], files={"main.tex": "first\n   \n"})
        self.assertEqual((mark.line, mark.start, mark.end), (1, 0, 3))

    def test_a_line_the_saved_file_does_not_have_gets_an_empty_mark(self):
        mark = self.only_mark([marker(line=40)])
        self.assertEqual((mark.line, mark.start, mark.end), (39, 0, 0))

    def test_positions_are_counted_in_the_units_of_the_editor(self):
        files = {"main.tex": "\U0001d4b3 TODO\n"}
        for name, count_units, end in (
            ("code points", len, 6),
            ("UTF-16", utf16_len, 7),
            ("UTF-8", lambda text: len(text.encode()), 9),
        ):
            with self.subTest(units=name):
                mark = self.only_mark([marker(line=1)], files=files, count_units=count_units)
                self.assertEqual((mark.start, mark.end), (0, end))

    def test_marks_of_a_file_are_in_line_order(self):
        files = {"main.tex": "one\ntwo\nthree\n"}
        project, marks = self.marks([marker(line=3), marker(line=1), marker(line=2)], files)
        self.assertEqual([mark.line for mark in marks[project / "main.tex"]], [0, 1, 2])


class MatchedWordsTests(DiagnosticsTestCase):
    """The exact words a prose check recorded, when the saved line still holds them."""

    def typo(self, column: int) -> Finding:
        """Build a prose finding that matched ``teh`` at ``column`` of the first line."""
        return Finding(
            "style.prose_typos",
            "typos: teh should be the.",
            path="main.tex",
            line=1,
            details={"column": column, "matched_text": "teh"},
        )

    def test_the_matched_words_are_marked(self):
        mark = self.only_mark([self.typo(3)], files={"main.tex": "a teh b\n"})
        self.assertEqual((mark.start, mark.end), (2, 5))

    def test_the_line_is_marked_when_it_does_not_hold_the_words_there(self):
        mark = self.only_mark([self.typo(1)], files={"main.tex": "  a teh b\n"})
        self.assertEqual((mark.start, mark.end), (2, 9))

    def test_characters_before_the_words_count_in_the_units_of_the_editor(self):
        mark = self.only_mark(
            [self.typo(3)], files={"main.tex": "\U0001d4b3 teh\n"}, count_units=utf16_len
        )
        self.assertEqual((mark.start, mark.end), (3, 6))

    def test_windows_1252_matched_words_are_marked(self):
        finding = Finding(
            "style.prose_typos",
            "typos: caf\u00e9.",
            path="main.tex",
            line=1,
            details={"column": 3, "matched_text": "caf\u00e9"},
        )
        mark = self.only_mark([finding], files={"main.tex": b"a caf\xe9 b\n"})
        self.assertEqual((mark.start, mark.end), (2, 6))


class SeverityTests(DiagnosticsTestCase):
    """How prominently each kind of finding is shown, and which are not shown."""

    def test_severity_follows_the_weight_and_kind_of_the_finding(self):
        reviewed = marker(
            severity="warning",
            details={"review": [{"action": "accepted_exception", "reason": "venue allows it"}]},
        )
        cases = (
            ("error in the paper", marker(), "error"),
            ("warning", marker(severity="warning"), "warning"),
            ("note", marker(severity="info"), "information"),
            ("suggestion", marker(severity="suggestion"), "information"),
            ("reviewed", reviewed, "hint"),
            (
                "could not check",
                Finding(
                    "project.main_selection",
                    "Several main files.",
                    severity="error",
                    status="inconclusive",
                ),
                "warning",
            ),
            (
                "prose remark",
                Finding("style.prose_typos", "typos: teh.", path="main.tex", line=2),
                "information",
            ),
            (
                "internal defect in Fledge",
                Finding(
                    "execution.internal",
                    "Internal error (RuntimeError).",
                    severity="error",
                    status="inconclusive",
                ),
                "warning",
            ),
        )
        for name, finding, severity in cases:
            with self.subTest(kind=name):
                self.assertEqual(self.only_mark([finding]).severity, severity)

    def test_a_review_decision_is_named_in_the_message(self):
        reviewed = marker(
            severity="warning",
            details={"review": [{"action": "accepted_exception", "reason": "venue allows it"}]},
        )
        self.assertIn(
            "Accepted exception: venue allows it; original result retained",
            self.only_mark([reviewed]).message,
        )

    def test_a_result_that_follows_from_another_is_information_and_names_its_cause(self):
        cause = marker()
        follow_on = Finding(
            "bibliography.unused_entries",
            "Citation use is incomplete.",
            severity="error",
            status="inconclusive",
            path="main.tex",
            line=1,
            details={"uncertainty": [f"main.tex: {cause.message}"]},
        )
        project, marks = self.marks([cause, follow_on])
        first, second = marks[project / "main.tex"]
        self.assertEqual((first.severity, second.severity), ("information", "error"))
        self.assertIn("Follows from TEX001 main.tex:2.", first.message)

    def test_passed_results_and_scope_notes_are_not_shown(self):
        hidden = [
            marker(status="passed", severity="info"),
            marker(status="not_applicable", severity="info"),
            marker(status="passed", severity="suggestion"),
        ]
        self.assertEqual(self.marks(hidden)[1], {})


class LocationTests(DiagnosticsTestCase):
    """Which file a finding's mark belongs to."""

    def test_a_finding_without_a_usable_place_is_put_on_the_first_line_of_the_anchor(self):
        files = {"main.tex": MAIN, "linked.tex": "x\n"}
        project = self.write_project(files)
        (project / "link.tex").symlink_to(project / "linked.tex")
        for name, path in (
            ("no path", None),
            ("missing file", "missing.tex"),
            ("parent folder", "../outside.tex"),
            ("absolute", str(project / "main.tex")),
            ("link", "link.tex"),
            ("folder", "."),
        ):
            with self.subTest(path=name):
                report = Report("inspect")
                report.findings.append(marker(path=path, line=7))
                marks = report_diagnostics(
                    redact_report(report),
                    root=project,
                    anchor=project / "main.tex",
                    documents={},
                    count_units=len,
                )
                self.assertEqual(list(marks), [project / "main.tex"])
                [mark] = marks[project / "main.tex"]
                self.assertEqual((mark.line, mark.start, mark.end), (0, 0, 23))

    def test_a_finding_that_lists_several_places_marks_each_of_them(self):
        files = {"main.tex": MAIN, "a.tex": "one\ntwo\n", "sections/b.tex": "three\n"}
        listed = marker(
            path=None,
            line=None,
            details={
                "matches": [
                    {"path": "a.tex", "line": 2},
                    {"path": "sections/b.tex"},
                    {"path": "../outside.tex", "line": 1},
                    "not a place",
                ]
            },
        )
        project, marks = self.marks([listed], files)
        self.assertEqual(set(marks), {project / "a.tex", project / "sections" / "b.tex"})
        self.assertEqual(marks[project / "a.tex"][0].line, 1)
        self.assertEqual(marks[project / "sections" / "b.tex"][0].line, 0)

    def test_listed_places_without_a_usable_one_fall_back_to_the_anchor(self):
        listed = marker(path=None, line=None, details={"matches": [{"path": "gone.tex"}]})
        self.assertEqual(self.only_mark([listed]).line, 0)

    def test_the_marks_of_one_finding_are_bounded(self):
        lines = MAX_PLACES_PER_FINDING + 10
        files = {"main.tex": "x\n" * lines}
        matches = [{"path": "main.tex", "line": line} for line in range(1, lines + 1)]
        listed = marker(path=None, line=None, details={"matches": matches})
        project, marks = self.marks([listed], files)
        self.assertEqual(len(marks[project / "main.tex"]), MAX_PLACES_PER_FINDING)

    def test_a_finding_with_a_place_of_its_own_is_not_repeated_for_its_listed_places(self):
        listed = marker(details={"matches": [{"path": "main.tex", "line": 1}]})
        self.assertEqual(self.only_mark([listed]).line, 1)

    def test_a_finding_of_a_configured_document_is_placed_in_its_source_directory(self):
        files = {"main.tex": MAIN, "supplement/extra.tex": "one\n TODO\n"}
        finding = marker(path="extra.tex", details={"document": "supplement"})
        project, marks = self.marks([finding], files, documents={"supplement": "supplement"})
        self.assertEqual(list(marks), [project / "supplement" / "extra.tex"])
        [mark] = marks[project / "supplement" / "extra.tex"]
        self.assertEqual((mark.line, mark.start, mark.end), (1, 1, 5))

    def test_listed_violations_and_file_key_places_are_marked(self):
        files = {"main.tex": MAIN, "a.tex": "one\na teh b\n"}
        violation = {"file": "a.tex", "line": 2, "column": 3, "matched_text": "teh"}
        listed = marker(path=None, line=None, details={"violations": [violation]})
        project, marks = self.marks([listed], files)
        self.assertEqual(list(marks), [project / "a.tex"])
        [mark] = marks[project / "a.tex"]
        self.assertEqual((mark.line, mark.start, mark.end), (1, 2, 5))

    def test_oserror_while_resolving_a_finding_path_falls_back_to_the_anchor(self):
        files = {"main.tex": MAIN, "sections/a.tex": "one\nTODO\n"}
        project = self.write_project(files)
        report = Report("inspect")
        report.findings.append(marker(path="sections/a.tex", line=2))
        original_resolve = Path.resolve

        def failing_resolve(self_path: Path, *args: object, **kwargs: object) -> Path:
            if self_path.name == "a.tex":
                raise OSError("symlink loop")
            return original_resolve(self_path, *args, **kwargs)  # type: ignore[arg-type]

        with patch.object(Path, "resolve", failing_resolve):
            marks = report_diagnostics(
                redact_report(report),
                root=project,
                anchor=project / "main.tex",
                documents={},
                count_units=len,
            )
        self.assertEqual(list(marks), [project / "main.tex"])
        self.assertEqual(marks[project / "main.tex"][0].line, 0)

    def test_duplicate_listed_places_are_deduplicated_and_base_resolve_error_falls_back(self):
        files = {"main.tex": MAIN, "a.tex": "one\ntwo\n"}
        listed = marker(
            path=None,
            line=None,
            details={"matches": [{"path": "a.tex", "line": 2}, {"path": "a.tex", "line": 2}]},
        )
        project, marks = self.marks([listed], files)
        self.assertEqual(len(marks[project / "a.tex"]), 1)
        report = Report("inspect")
        report.findings.append(marker(path="a.tex", line=2))
        with patch.object(Path, "resolve", side_effect=OSError("unreadable root")):
            fallback = report_diagnostics(
                redact_report(report),
                root=project,
                anchor=project / "main.tex",
                documents={},
                count_units=len,
            )
        self.assertEqual(list(fallback), [project / "main.tex"])
        self.assertEqual(fallback[project / "main.tex"][0].line, 0)


class TextTests(DiagnosticsTestCase):
    """The message, code and link of a mark."""

    def test_control_characters_of_untrusted_text_are_removed(self):
        finding = marker(suggestion="Remove \x1b[31mit\x1b[0m.\x07")
        mark = self.only_mark([finding])
        self.assertEqual(mark.message, "Unfinished text marker TODO.\nNext: Remove it.")

    def test_a_check_with_a_reference_page_links_to_it(self):
        finding = Finding(
            "bibliography.preprint",
            "A published version exists.",
            severity="suggestion",
            path="main.tex",
            line=1,
        )
        mark = self.only_mark([finding])
        self.assertEqual(
            (mark.code, mark.href), ("BIB111", "https://info.arxiv.org/help/jref.html")
        )

    def test_a_check_without_a_reference_page_links_to_its_entry_in_the_catalogue(self):
        missing = Finding(
            "source.missing_dependency",
            "Literal dependency 'sections/missing' is missing.",
            path="main.tex",
            line=2,
        )
        for finding, anchor in ((marker(), "tex001"), (missing, "tex005")):
            with self.subTest(rule=finding.rule):
                self.assertEqual(
                    self.only_mark([finding]).href,
                    f"https://nicolasschuler.github.io/fledge/checks.html#{anchor}",
                )

    def test_a_result_without_a_check_code_carries_its_rule_name_and_no_link(self):
        finding = Finding(
            "execution.request",
            "The settings file is invalid.",
            severity="error",
            status="inconclusive",
        )
        mark = self.only_mark([finding])
        self.assertEqual(
            (mark.code, mark.href, mark.severity), ("execution.request", None, "warning")
        )

    def test_evidence_excerpt_is_included_in_the_diagnostic_message(self):
        violations = [{"path": "main.tex", "line": 4}, {"path": "main.tex", "line": 8}]
        finding = Finding(
            "manuscript.author_records",
            "Author records are incomplete.",
            severity="error",
            status="failed",
            path="main.tex",
            line=1,
            details={"violations": violations},
        )
        mark = self.only_mark([finding])
        self.assertIn("Evidence: main.tex:4, main.tex:8", mark.message)
