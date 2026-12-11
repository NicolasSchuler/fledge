"""Readable, literal report text across terminal capabilities."""

from __future__ import annotations

import os
import unittest
from dataclasses import replace
from io import StringIO
from unittest.mock import patch

from rich.console import Console
from rich.padding import Padding
from rich.text import Text

from latexprep.cli.compact_report import render_compact
from latexprep.cli.finding_view import RenderOptions
from latexprep.cli.terminal_console import stderr_console, stdout_console
from latexprep.cli.terminal_report import print_report, render_terminal
from latexprep.core.findings import Finding
from latexprep.core.package_inventory import InventoryRow, PackageInventory, PackageStatus
from latexprep.core.report import Change, ChangeKind, Outcome, Report
from latexprep.core.text_safety import sanitize_terminal_text


class TerminalBuffer(StringIO):
    """A string buffer that claims to be a terminal."""

    def isatty(self) -> bool:
        """Return ``True``, as a terminal would."""
        return True


def render(
    report: Report,
    width: int,
    *,
    color: bool = False,
    show_files: bool = False,
    show_diff: bool = False,
) -> str:
    """Render ``report`` as the terminal report on a console ``width`` columns wide.

    Args:
        report: The report to render.
        width: The console width, in columns.
        color: Whether to render as a terminal with the standard colour system.
        show_files: Whether to show the full file inventory of the package.
        show_diff: Whether to show the diff of every change.

    Returns:
        The rendered text, with colour codes when ``color`` is set.
    """
    output = StringIO()
    console = Console(
        file=output,
        width=width,
        force_terminal=color,
        color_system="standard" if color else None,
        no_color=not color,
        markup=True,
    )
    options = RenderOptions(show_files=show_files, show_diff=show_diff)
    # Rich reads TERM and NO_COLOR when it draws, so a dumb or colourless host terminal
    # would otherwise change the coloured rendering.
    with patch.dict(os.environ):
        if color:
            os.environ["TERM"] = "xterm-256color"
            os.environ.pop("NO_COLOR", None)
        print_report(report, console, options=options)
    return output.getvalue()


def styled(report: Report, **options: bool) -> dict[str, set[str]]:
    """Return the styles of each piece of text in the coloured terminal report.

    Args:
        report: The report to render, 100 columns wide.
        **options: ``show_files`` and ``show_diff``, as for :func:`render`.

    Returns:
        The styles of every run of text that has one, by the text without its surrounding
        blanks; text printed in the terminal's own colour and weight is not listed.
    """
    text = Text.from_ansi(render(report, 100, color=True, **options))
    styles: dict[str, set[str]] = {}
    for span in text.spans:
        piece = text.plain[span.start : span.end].strip()
        if piece:
            style = str(span.style)
            for number, name in _ANSI_COLOURS.items():
                style = style.replace(f"color({number})", name)
            styles.setdefault(piece, set()).add(style)
    return styles


# The standard colours, as Rich names them when it reads escape sequences back.
_ANSI_COLOURS = {1: "red", 2: "green", 3: "yellow", 6: "cyan"}


def package(status: PackageStatus | str = PackageStatus.VERIFIED) -> PackageInventory:
    """Return a package inventory of one document with an included and an excluded file.

    The excluded file's name holds Rich markup, an escape sequence and a C1 control, and its
    reason holds Rich markup. Compressed and archive sizes are measured only for a ``verified``
    package.

    Args:
        status: The status of the package.

    Returns:
        The inventory, as a report's ``package_contents`` holds it.
    """
    resolved_status = PackageStatus(status)
    measured = resolved_status is PackageStatus.VERIFIED
    return PackageInventory(
        document="main.tex",
        status=resolved_status,
        files=(
            InventoryRow(
                source="sections/results.tex",
                path="sections__results.tex",
                status="included",
                reasons=("Literal input dependency",),
                size_bytes=100,
                compressed_bytes=10 if measured else None,
            ),
            InventoryRow(
                source="notes[bold].tex\x1b[31m\x85",
                path="notes[bold].tex\x1b[31m\x85",
                status="excluded",
                reasons=("Unused by the selected document [red]literal[/red]",),
                size_bytes=30,
                compressed_bytes=None,
            ),
        ),
        archive_bytes=58 if measured else None,
        overhead_bytes=48 if measured else None,
    )


class TerminalPresentationTests(unittest.TestCase):
    """The terminal report: wrapping, colours, literal text, the package summary and redaction."""

    def test_paths_actions_and_scope_wrap_without_losing_text(self):
        path = "sections/" + "long-results-directory/" * 8 + "[bold]results.tex"
        report = Report(
            "prepare",
            outcome=Outcome.BLOCKED,
            scope="selected source, build, preservation and fresh ZIP rebuild checks",
            main=path,
            findings=[
                Finding(
                    "source.missing_dependency",
                    "The dependency is missing [red]literal[/red].",
                    severity="error",
                    path=path,
                    suggestion="Review the full source path and repeat the check. ACTION END",
                )
            ],
            artifacts={"report": "/tmp/" + "nested-artifacts/" * 12 + "report.json"},
        )
        report.execution["not_checked"] = [
            {
                "area": "page_limit",
                "label": "page limit",
                "settings": ["max_pages"],
                "codes": ["PDF001"],
            }
        ]
        # The opt-in areas left unchecked are named only after a run that passed.
        passed = replace(report, outcome=Outcome.PASSED_WITH_ADVISORIES)
        for width, color in ((width, color) for width in (60, 80, 120) for color in (False, True)):
            with self.subTest(width=width, color=color):
                text = Text.from_ansi(render(report, width, color=color)).plain
                self.assertTrue(all(len(line) <= width for line in text.splitlines()), text)
                joined = "".join(text.split())
                self.assertIn(path, joined)
                self.assertIn("[red]literal[/red]", joined)
                self.assertIn("ACTIONEND", joined)
                self.assertIn(report.artifacts["report"], joined)
                self.assertNotIn("Notchecked", joined)
                self.assertNotIn("…", text)
                self.assertNotIn("\x1b", text)
                text = Text.from_ansi(render(passed, width, color=color)).plain
                self.assertTrue(all(len(line) <= width for line in text.splitlines()), text)
                self.assertIn("Notchecked(needsyoursettings):pagelimit", "".join(text.split()))

    def test_wrapped_detail_lines_keep_indentation_and_short_lines_keep_no_padding(self):
        report = Report(
            "check",
            findings=[
                Finding(
                    "manuscript.forbidden_packages",
                    "Forbidden.",
                    severity="error",
                    details={"matches": [{"path": "a.tex", "line": 3}]},
                )
            ],
        )
        text = render(report, 60)
        self.assertIn("  Evidence: a.tex:3\n  Next: ", text)
        next_lines = text[text.index("  Next:") :].split("\n\n", 1)[0].splitlines()
        self.assertGreater(len(next_lines), 1)
        self.assertTrue(all(line.startswith("  ") for line in next_lines), next_lines)

    def test_outcomes_have_semantic_colors(self):
        # A run with open warnings is titled with the word its counts and verdict use; the
        # JSON report keeps the identifier passed_with_advisories.
        for outcome, ansi, title in (
            (Outcome.PASSED, "32", "Passed"),
            (Outcome.PLANNED, "36", "Planned"),
            (Outcome.PASSED_WITH_ADVISORIES, "33", "Passed with warnings"),
            (Outcome.ACCEPTED_EXCEPTIONS, "33", "Accepted exceptions"),
            (Outcome.BLOCKED, "31", "Blocked"),
            (Outcome.ERROR, "31", "Error"),
        ):
            with self.subTest(outcome=outcome):
                text = render(Report("check", outcome=outcome), 80, color=True)
                self.assertRegex(text, rf"\x1b\[[0-9;]*{ansi}m")
                self.assertIn(title, text)

    def test_only_the_outcome_carries_its_colour_in_the_summary(self):
        # The scope and the counts are read as text: in the outcome's colour, and dimmed
        # on top of it, they were hard to read on dark and on light backgrounds alike.
        report = Report("check", outcome=Outcome.BLOCKED, scope="source checks only")
        styles = styled(report)
        self.assertEqual(styles["Blocked"], {"bold red"})
        counts = next(piece for piece in styles if piece.startswith("0 errors"))
        self.assertEqual(styles[counts], {"dim"})
        self.assertNotIn("— source checks only", styles)
        self.assertFalse([piece for piece in styles if "source checks only" in piece])

    def test_a_finding_reads_as_heading_labels_and_plain_text(self):
        report = Report(
            "check",
            outcome=Outcome.BLOCKED,
            findings=[
                Finding(
                    "manuscript.forbidden_packages",
                    "A forbidden package is loaded.",
                    severity="error",
                    path="main.tex",
                    line=3,
                    details={"stage": "manuscript details"},
                )
            ],
        )
        styles = styled(report)
        heading = next(piece for piece in styles if piece.startswith("TEX103"))
        self.assertEqual(styles[heading], {"bold red"})
        # The severity and status stand beside the heading in its colour, not in bold.
        self.assertEqual(styles["[ERROR / failed]"], {"red"})
        self.assertEqual(styles["Where:"], {"cyan"})
        # The place is what the reader acts on: plain text. Only the stage is dimmed.
        self.assertEqual(styles["[manuscript details]"], {"dim"})
        self.assertNotIn("main.tex:3", styles)
        self.assertFalse([piece for piece in styles if "A forbidden package" in piece])

    def test_follow_on_results_keep_their_message_readable(self):
        problem = Finding(
            "build.tex_error",
            "./extra.tex:3: Undefined control sequence.",
            severity="error",
            path="extra.tex",
            line=3,
            details={"document": "main.tex", "stage": "baseline"},
        )
        summary = Finding(
            "package.independent_documents",
            "At least one selected document package failed verification.",
            severity="error",
        )
        styles = styled(Report("prepare", outcome=Outcome.BLOCKED, findings=[summary, problem]))
        follow_on = next(piece for piece in styles if piece.startswith("PKG301"))
        self.assertEqual(styles[follow_on], {"red"})
        self.assertFalse([piece for piece in styles if "failed verification" in piece])

    def test_a_location_names_its_document_only_when_the_header_does_not(self):
        def problem(document: str, line: int) -> Finding:
            return Finding(
                "build.tex_error",
                "Undefined control sequence.",
                severity="error",
                path="shared.tex",
                line=line,
                details={"document": document, "stage": "baseline"},
            )

        report = Report(
            "check",
            outcome=Outcome.BLOCKED,
            main="main.tex",
            findings=[problem("main.tex", 3), problem("supplement.tex", 5)],
        )
        plain = render(report, 100)
        # The header names main.tex, so its own finding does not repeat it; a finding of
        # another document still says which one.
        self.assertIn("Document: main.tex", plain)
        self.assertIn("Where: shared.tex:3 [baseline]", plain)
        self.assertIn("Where: supplement.tex: shared.tex:5 [baseline]", plain)
        self.assertNotIn("main.tex: shared.tex", plain)

    def test_a_diff_marks_removed_and_added_lines_and_changes_are_labelled(self):
        diff = "--- main.tex\n+++ main.tex\n@@ -1,2 +1,2 @@\n \\title{A}\n-% note\n+%\n"
        report = Report(
            "prepare",
            outcome=Outcome.PASSED,
            changes=[
                Change("main.tex", kind=ChangeKind.REWRITE, reason="Comments removed.", diff=diff)
            ],
            artifacts={"archive": "/tmp/out/submission.zip"},
        )
        styles = styled(report, show_diff=True)
        self.assertEqual(styles["--- main.tex"], {"bold"})
        self.assertEqual(styles["+++ main.tex"], {"bold"})
        self.assertEqual(styles["@@ -1,2 +1,2 @@"], {"cyan"})
        self.assertEqual(styles["-% note"], {"red"})
        self.assertEqual(styles["+%"], {"green"})
        self.assertNotIn("\\title{A}", styles)
        self.assertEqual(styles["rewrite:"], {"cyan"})
        self.assertEqual(styles["archive:"], {"cyan"})
        plain = render(report, 100, show_diff=True)
        self.assertIn("\n  rewrite: main.tex — Comments removed.\n", plain)
        self.assertIn("\nArtifacts\n  archive: /tmp/out/submission.zip\n", plain)
        # Without colour the same text is printed, and no escape sequence.
        self.assertNotIn("\x1b", plain)

    def test_package_files_are_listed_under_their_headings(self):
        report = Report("prepare", outcome=Outcome.PASSED, package_contents=[package()])
        plain = render(report, 100, show_files=True)
        self.assertIn("\n  Largest compressed entries:\n    10 B: sections__results.tex\n", plain)
        self.assertIn("\n  Files:\n    [included] sections__results.tex", plain)
        self.assertIn("\n      Reason: Literal input dependency\n", plain)
        styles = styled(report, show_files=True)
        self.assertEqual(styles["Package contents"], {"bold cyan"})
        self.assertEqual(styles["[verified]"], {"green"})
        self.assertEqual(styles["[included]"], {"cyan"})
        # Names and sizes are text, not labels.
        self.assertFalse([piece for piece in styles if "uncompressed 100 B" in piece])

    def test_source_controls_and_rich_tags_are_literal_in_all_sections(self):
        malicious = "[bold]paper[/bold]\x1b]8;;https://example.invalid\x07\x1b[31m\x85.tex"
        report = Report(
            "check",
            outcome=Outcome.BLOCKED,
            main=malicious,
            findings=[
                Finding(
                    malicious, malicious, severity="error", path=malicious, suggestion=malicious
                )
            ],
            artifacts={malicious: malicious},
        )
        for text in (render(report, 80), render_compact(report)):
            self.assertIn("[bold]paper[/bold]", text)
            self.assertNotIn("example.invalid", text)
            self.assertNotRegex(text, r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")

    def test_package_summary_full_inventory_and_measurement_boundary(self):
        for status in ("proposed", "prepared", "verified", "incomplete"):
            with self.subTest(status=status):
                report = Report(
                    "prepare", outcome=Outcome.PLANNED, package_contents=[package(status)]
                )
                summary = render(report, 80)
                self.assertIn(f"[{status}]", summary)
                self.assertIn("1 included, 1 excluded", summary)
                self.assertIn("sections/results.tex -> sections__results.tex", summary)
                self.assertNotIn("notes[bold].tex", summary)
                full = render(report, 60, show_files=True)
                self.assertIn("notes[bold].tex", full)
                self.assertIn("Unused by the selected document", full)
                self.assertIn("[red]literal[/red]", full)
                self.assertNotIn("\x1b", full)
                self.assertNotIn("\x85", full)
                self.assertTrue(all(len(line) <= 60 for line in full.splitlines()), full)
                if status == "verified":
                    self.assertIn("ZIP: 58 B; ZIP overhead: 48 B", summary)
                    self.assertIn("Largest compressed entries:", summary)
                    self.assertNotIn("has not been verified", summary)
                else:
                    self.assertIn("has not been verified", summary)
                    self.assertIn("ZIP: not measured", summary)
                    self.assertNotIn("Largest compressed entries", summary)

    def test_package_contents_are_redacted_with_the_report(self):
        inventory = package()
        redacted_inventory = replace(
            inventory,
            files=(
                replace(inventory.files[0], path="SyntheticInventoryCredential.tex"),
                *inventory.files[1:],
            ),
        )
        report = Report(
            "prepare",
            outcome=Outcome.PASSED,
            settings={"password": "SyntheticInventoryCredential"},
            package_contents=[redacted_inventory],
        )
        text = render_terminal(report, options=RenderOptions(show_files=True))
        self.assertNotIn("SyntheticInventoryCredential", text)
        self.assertIn("REDACTED", text)

    def test_compact_records_keep_their_existing_scope(self):
        report = Report("prepare", outcome=Outcome.PLANNED, package_contents=[package("proposed")])
        # The outcome line and the verdict; the package inventory stays in the JSON report.
        self.assertEqual(
            render_compact(report).splitlines(),
            [
                "planned | 0 errors, 0 warnings, 0 inconclusive, 0 not applicable, "
                "0 passed results | scope: source analysis",
                "verdict: Planned: a dry run; nothing was verified or written.",
            ],
        )
        self.assertNotIn("Package contents", render_compact(report))


class InvisibleCharacterTests(unittest.TestCase):
    """Invisible format characters, escape sequences and controls in terminal text."""

    def test_format_characters_such_as_bidi_overrides_are_shown_not_applied(self):
        text = "gpj.\u202etxet\u2066x\u200d\U000e0001"
        self.assertEqual(sanitize_terminal_text(text), "gpj.\\u202etxet\\u2066x\\u200d\\U000e0001")

    def test_escape_sequences_and_controls_are_still_removed_and_text_is_kept(self):
        self.assertEqual(
            sanitize_terminal_text("a\x1b[31mb\x1b]0;title\x07c\x00d\u0085e\nf\tg"),
            "abcde\nf\tg",
        )

    def test_a_reordering_override_in_a_file_name_is_visible_in_every_terminal_report(self):
        report = Report(
            "inspect",
            outcome=Outcome.PASSED_WITH_ADVISORIES,
            findings=[Finding("source.edit_marker", "TODO", path="figure\u202egpj.tex", line=1)],
        )
        for text in (render_terminal(report), render_compact(report)):
            self.assertNotIn("\u202e", text)
            self.assertIn("\\u202e", text)


class OnlineDisclosureTests(unittest.TestCase):
    """The privacy disclosure of online checks, listed even when passed results are hidden."""

    def report(self) -> Report:
        """Return a passed report with the online sharing disclosure and one other finding."""
        return Report(
            "inspect",
            outcome=Outcome.PASSED,
            findings=[
                Finding(
                    "online.sharing",
                    "Explicit online checks share DOI identifiers and URL destinations.",
                    severity="info",
                    status="passed",
                ),
                Finding("pdf.metadata", "Metadata inventory", severity="info", status="passed"),
            ],
        )

    def test_the_privacy_disclosure_is_listed_without_show_passed(self):
        for text in (render_terminal(self.report()), render_compact(self.report())):
            self.assertIn("NET008", text)
            self.assertIn("share DOI identifiers", text)
            self.assertNotIn("Metadata inventory", text)

    def test_other_passed_results_stay_hidden_and_the_no_problems_line_remains(self):
        text = render_terminal(self.report())
        self.assertIn("No problems found.", text)
        shown = render_terminal(self.report(), options=RenderOptions(show_passed=True))
        self.assertIn("Metadata inventory", shown)
        self.assertNotIn("No problems found.", shown)


class ProsePresentationTests(unittest.TestCase):
    """Readable prose/readability presentation across terminal, compact, HTML, CI and rules."""

    def _mixed_prose_report(self) -> Report:
        return Report(
            "inspect",
            main="main.tex",
            outcome=Outcome.BLOCKED,
            findings=[
                Finding(
                    "source.missing_input",
                    "Missing included file 'appendix.tex'.",
                    severity="error",
                    status="failed",
                    path="main.tex",
                    line=3,
                ),
                Finding(
                    "style.prose_typos",
                    "typos: Possible typo 'teh' -> the",
                    severity="warning",
                    status="failed",
                    path="main.tex",
                    line=14,
                    suggestion="Replace 'teh' with the.",
                    details={
                        "tool": "typos",
                        "linter_rule": "typo",
                        "matched_text": "teh",
                        "corrections": ["the"],
                        "column": 9,
                    },
                ),
                Finding(
                    "style.prose_typos",
                    "hunspell: Unknown word 'ResNet' (no suggestions)",
                    severity="warning",
                    status="failed",
                    path="main.tex",
                    line=18,
                    details={
                        "tool": "hunspell",
                        "linter_rule": "hunspell.spelling",
                        "matched_text": "ResNet",
                        "suggestions": [],
                    },
                ),
                Finding(
                    "style.prose_typos",
                    "hunspell: Unknown word 'ResNet' (no suggestions)",
                    severity="warning",
                    status="failed",
                    path="main.tex",
                    line=42,
                    details={
                        "tool": "hunspell",
                        "linter_rule": "hunspell.spelling",
                        "matched_text": "ResNet",
                        "suggestions": [],
                    },
                ),
                Finding(
                    "style.prose_typos",
                    "vale: Tool unavailable",
                    severity="warning",
                    status="inconclusive",
                    details={"tool": "vale", "missing_tools": ["vale"]},
                ),
                Finding(
                    "style.prose_readability",
                    "Readability: 142 sentences, avg 21.5 words, 14% passive, Kincaid 12.4.",
                    severity="info",
                    status="passed",
                    path="main.tex",
                    details={
                        "tool": "style",
                        "readability_summary": True,
                        "metrics": {"sentences": 142, "avg_sentence_words": 21.5},
                    },
                ),
            ],
        )

    def test_prose_section_readability_line_and_unknown_word_digest(self) -> None:
        from latexprep.cli.ci_annotations import render_ci_annotations
        from latexprep.cli.html_report import render_html
        from latexprep.cli.rule_catalogue_view import print_rule_explanation
        from latexprep.core.rules.rules import BY_CODE
        from latexprep.core.settings import Settings

        report = self._mixed_prose_report()
        terminal = render_terminal(report)
        self.assertIn("Missing included file", terminal)
        self.assertIn("Tool unavailable", terminal)
        self.assertIn("Prose and readability (warnings that never block)", terminal)
        self.assertNotIn("exit 1", terminal)
        self.assertIn(
            "Readability: 142 sentences, avg 21.5 words, 14% passive, Kincaid 12.4.", terminal
        )
        self.assertIn("main.tex:14:9  STY402 [typos]  Possible typo 'teh' -> the", terminal)
        # Repeated unknown words collapse into a digest with copyable accept_words snippet.
        self.assertIn("Repeated unknown words:", terminal)
        self.assertIn("'ResNet' (2x: main.tex:18, main.tex:42)", terminal)
        self.assertIn('accept_words = ["ResNet"]', terminal)
        self.assertNotIn("No problems found.", terminal)

        # Prose-only warning report must NOT print "No problems found.".
        prose_only = Report(
            "inspect",
            main="main.tex",
            outcome=Outcome.PASSED_WITH_ADVISORIES,
            findings=[
                Finding(
                    "style.prose_typos",
                    "typos: Possible typo 'teh' -> the",
                    severity="warning",
                    status="failed",
                    path="main.tex",
                    line=14,
                    details={"tool": "typos", "linter_rule": "typo", "matched_text": "teh"},
                )
            ],
        )
        prose_only_term = render_terminal(prose_only)
        self.assertNotIn("No problems found.", prose_only_term)
        self.assertIn("Prose and readability (warnings that never block)", prose_only_term)

        # Clean readability-only report shows the Readability line without warning header.
        clean_readability = Report(
            "inspect",
            main="main.tex",
            outcome=Outcome.PASSED,
            findings=[
                Finding(
                    "style.prose_readability",
                    "Readability: 50 sentences, avg 18.0 words, 10% passive, Kincaid 11.2.",
                    severity="info",
                    status="passed",
                    path="main.tex",
                    details={"tool": "style", "readability_summary": True, "metrics": {}},
                )
            ],
        )
        clean_term = render_terminal(clean_readability)
        self.assertIn("No problems found.", clean_term)
        self.assertIn(
            "Readability: 50 sentences, avg 18.0 words, 10% passive, Kincaid 11.2.", clean_term
        )
        self.assertNotIn("warnings that never block", clean_term)
        clean_html = render_html(clean_readability)
        self.assertIn('class="readability-summary"', clean_html)
        self.assertNotIn("Prose warnings never block", clean_html)
        self.assertNotIn("exit 1", clean_html)

        # HTML renders a dedicated prose table + readability strip + accept_words snippet.
        html = render_html(report)
        self.assertIn('id="prose-readability"', html)
        self.assertIn('class="readability-summary"', html)
        self.assertIn("Repeated unknown words", html)
        self.assertIn("accept_words", html)

        # CI annotations emit prose advisories as ::notice with col= while blockers stay ::error.
        ci = render_ci_annotations(report)
        self.assertIn("::error title=", ci)
        self.assertIn("::notice title=STY402 Local prose checks,file=main.tex,line=14,col=9::", ci)

        # Grouped tuning settings in `fledge rule STY402`.
        buf = StringIO()
        print_rule_explanation(
            BY_CODE["STY402"],
            Console(file=buf, width=120, color_system=None, markup=False, highlight=False),
            defaults=Settings(),
        )
        rule_out = buf.getvalue()
        self.assertIn("Tuning:", rule_out)
        self.assertIn("Vale:", rule_out)
        self.assertIn("Harper:", rule_out)
        self.assertIn("LanguageTool:", rule_out)

    def test_prose_report_edge_cases_html_and_ci_cap(self) -> None:
        from latexprep.cli._prose_report import prose_tool_name

        self.assertEqual(
            prose_tool_name(Finding("online.languagetool", "m", severity="warning")),
            "languagetool",
        )
        self.assertEqual(
            prose_tool_name(Finding("style.prose_typos", "m", severity="warning")),
            "prose",
        )
        many_findings: list[Finding] = [
            Finding(
                "online.languagetool",
                "LanguageTool (R1): Replace word",
                severity="warning",
                status="failed",
                path="main.tex",
                line=5,
                suggestion="Consider rewriting this sentence.",
                details={"rule_id": "R1", "column": 4},
            ),
            Finding(
                "style.prose_typos",
                "vale: Same text",
                severity="warning",
                status="failed",
                path="main.tex",
                suggestion="Same text",
                details={"tool": "vale", "linter_rule": "Vale.Spelling", "matched_text": "a b"},
            ),
            Finding(
                "style.prose_typos",
                "hunspell: Unknown word",
                severity="warning",
                status="failed",
                suggestion=None,
                details={
                    "tool": "hunspell",
                    "linter_rule": "hunspell.spelling",
                    "matched_text": "FooBar",
                    "suggestions": ["Foo"],
                },
            ),
            Finding(
                "style.prose_typos",
                "hunspell: Unknown word",
                severity="warning",
                status="failed",
                path="a.tex",
                line=2,
                details={
                    "tool": "hunspell",
                    "linter_rule": "hunspell.spelling",
                    "matched_text": "FooBar",
                    "suggestions": ["Foo", "Bar"],
                },
            ),
            Finding(
                "style.prose_typos",
                "typos: 4 more prose suggestions are not listed.",
                severity="warning",
                status="failed",
                path="main.tex",
                details={"tool": "typos", "not_listed": 4},
            ),
        ]
        # Add 30 more prose warnings to exercise the CI annotation prose cap.
        many_findings.extend(
            Finding(
                "style.prose_typos",
                f"vale: Style note {idx}",
                severity="warning",
                status="failed",
                path="main.tex",
                line=10 + idx,
                details={"tool": "vale", "linter_rule": f"Style.R{idx}"},
            )
            for idx in range(30)
        )
        from latexprep.cli.ci_annotations import render_ci_annotations
        from latexprep.cli.html_report import render_html

        report = Report(
            "inspect",
            main="main.tex",
            outcome=Outcome.PASSED_WITH_ADVISORIES,
            findings=many_findings,
        )
        term = render_terminal(report)
        self.assertIn("Next: Consider rewriting this sentence.", term)
        self.assertIn("FooBar", term)
        self.assertIn("-> Foo, Bar", term)
        self.assertIn("typos: 4 more prose suggestions are not listed.", term)
        self.assertNotIn("(see --json for details)", term)
        html = render_html(report)
        self.assertIn("4 more prose suggestions are not listed.", html)
        self.assertIn("Consider rewriting this sentence.", html)
        self.assertIn("&rarr; Foo, Bar", html)
        self.assertNotIn("exit 1", html)
        ci = render_ci_annotations(report)
        self.assertIn("additional prose warnings omitted from CI annotations", ci)

        # Multi-document attribution & multi-tool same-location grouping.
        multi = Report(
            "inspect",
            outcome=Outcome.PASSED_WITH_ADVISORIES,
            findings=[
                Finding(
                    "style.prose_readability",
                    "Readability: 10 sentences, avg 12.0 words.",
                    severity="info",
                    status="passed",
                    path="paper.tex",
                    details={"tool": "style", "readability_summary": True, "document": "paper.tex"},
                ),
                Finding(
                    "style.prose_readability",
                    "Readability: 8 sentences, avg 15.0 words.",
                    severity="info",
                    status="passed",
                    path="supp.tex",
                    details={"tool": "style", "readability_summary": True, "document": "supp.tex"},
                ),
                Finding(
                    "style.prose_typos",
                    "hunspell: Unknown word 'ResNet'",
                    severity="warning",
                    status="failed",
                    path="shared.tex",
                    line=4,
                    details={
                        "tool": "hunspell",
                        "linter_rule": "hunspell.spelling",
                        "matched_text": "ResNet",
                        "document": "paper.tex",
                    },
                ),
                Finding(
                    "style.prose_typos",
                    "vale: Unknown word 'ResNet'",
                    severity="warning",
                    status="failed",
                    path="shared.tex",
                    line=4,
                    details={
                        "tool": "vale",
                        "linter_rule": "Vale.Spelling",
                        "matched_text": "ResNet",
                        "document": "paper.tex",
                    },
                ),
            ],
        )
        multi_term = render_terminal(multi)
        self.assertIn("paper.tex: Readability: 10 sentences", multi_term)
        self.assertIn("supp.tex: Readability: 8 sentences", multi_term)
        self.assertIn("paper.tex: shared.tex:4", multi_term)
        self.assertNotIn("(+1 more)", multi_term)
        multi_html = render_html(multi)
        self.assertIn("paper.tex: Readability: 10 sentences", multi_html)
        self.assertIn("supp.tex: Readability: 8 sentences", multi_html)


class ConsoleFactoryTests(unittest.TestCase):
    """The consoles of standard output and standard error: blanks, terminals and literal text."""

    def test_redirected_report_carries_no_trailing_blanks(self):
        sink = StringIO()
        with patch("sys.stdout", sink):
            console = stdout_console()
            console.print(Padding(Text("x" * 30 + " " + "y" * 30), (0, 0, 0, 2), expand=False))
            console.print(Text("done   "))
        lines = sink.getvalue().splitlines()
        self.assertGreaterEqual(len(lines), 2)
        for line in lines:
            self.assertEqual(line, line.rstrip(), repr(line))

    def test_blanks_split_across_writes_are_still_dropped_before_a_line_break(self):
        sink = StringIO()
        with patch("sys.stdout", sink):
            console = stdout_console()
            console.file.write("abc   ")
            console.file.write("\nnext  text")
            console.file.write("  \n")
        self.assertEqual(sink.getvalue(), "abc\nnext  text\n")

    def test_a_terminal_is_written_to_directly(self):
        terminal = TerminalBuffer()
        with patch("sys.stdout", terminal):
            self.assertIs(stdout_console().file, terminal)

    def test_consoles_print_text_literally_and_progress_goes_to_stderr(self):
        buffer = StringIO()
        with patch("sys.stdout", buffer):
            stdout_console().print("[bold]literal[/bold]")
        self.assertEqual(buffer.getvalue().strip(), "[bold]literal[/bold]")
        self.assertTrue(stderr_console().stderr)


if __name__ == "__main__":
    unittest.main()
