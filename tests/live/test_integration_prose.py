r"""Live prose-linter integration tests against real sandboxed external tools.

Exercises locally installed ``typos``, ``harper-cli``, ``vale``, ``hunspell``,
``proselint``, GNU ``diction`` and GNU ``style`` through Fledge's real sandboxed CLI
pipeline on STEM, seeded-error and non-English LaTeX fixtures.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

from click.testing import CliRunner

from latexprep.cli import cli
from latexprep.cli.exit_codes import exit_code_for
from latexprep.core.report import Outcome
from tests.live_support import LiveProjectTestCase, blocking_summary
from tests.support import live_test, write_project

_CLEAN_STEM_DOC = (
    "\\documentclass{article}\n"
    "\\title{Clean Mathematical Manuscript}\n"
    "\\author{Ada Lovelace}\n"
    "\\begin{document}\n"
    "\\section{Introduction}\\label{sec:method}\n"
    "Let $x \\in \\mathbb{R}^n$ be a positive vector.\n"
    "In \\cref{sec:method}, we evaluate the method carefully.\n"
    "Our experiments require \\SI{5}{\\second} on standard hardware.\n"
    "The work relies on \\texttt{run_all} and examines hyphen\\-ation.\n"
    "\\iffalse\n"
    "This hidden draft contains teh deliberate typo that must never be reported.\n"
    "\\fi\n"
    "\\end{document}\n"
)

_SEEDED_DOC = (
    "\\documentclass{article}\n"
    "\\title{Seeded Prose Checks}\n"
    "\\author{Ada Lovelace}\n"
    "\\begin{document}\n"
    "\\section{Results}\n"
    "We show teh main result in order to validate the model.\n"
    "The evaluation was performed carefully by the research team for every single benchmark.\n"
    "\\end{document}\n"
)


@live_test("Set FLEDGE_RUN_INTEGRATION=1 for live local prose-linter integration tests")
class LiveProseLinterTests(LiveProjectTestCase):
    """Drive real sandboxed local prose linters and GNU ``style`` on academic LaTeX."""

    def _run_inspect_json(self, project: Path, config_text: str) -> dict[str, Any]:
        """Run ``fledge inspect --config ... --json --quiet`` and return the parsed report."""
        cfg = project / "fledge.toml"
        cfg.write_text(config_text, encoding="utf-8")
        result = CliRunner().invoke(
            cli,
            [
                "inspect",
                str(project),
                "--config",
                str(cfg),
                "--json",
                "--quiet",
                "--job-timeout-seconds",
                "120",
            ],
        )
        try:
            report = json.loads(result.stdout)
        except json.JSONDecodeError:
            self.fail(f"No JSON report (exit code {result.exit_code}): {result.output}")
        self.assertEqual(
            result.exit_code, exit_code_for(Outcome(report["outcome"])), blocking_summary(report)
        )
        return report

    def test_clean_stem_document_avoids_placeholder_and_dead_region_false_positives(self) -> None:
        installed = [
            tool for tool in ("typos", "harper-cli", "vale", "proselint") if shutil.which(tool)
        ]
        if not installed:
            self.skipTest("No local prose linters installed on PATH")
        project = write_project(self.base / "clean-stem", {"main.tex": _CLEAN_STEM_DOC})
        config = (
            "[prose_checks]\n"
            f"linters = {json.dumps(installed)}\n"
            'language = "en-US"\n'
            'vale_styles = ["Vale"]\n'
            'harper_ignore_rules = ["LongSentences"]\n'
            'proselint_disabled_checks = ["typography", "lexical_illusions"]\n'
        )
        report = self._run_inspect_json(project, config)
        prose_findings = [f for f in report["findings"] if f["code"] == "STY402"]
        # Every installed configured linter must actually complete (passed or failed), not fail.
        for tool in installed:
            tool_statuses = {
                f["status"] for f in prose_findings if f["details"].get("tool") == tool
            }
            self.assertTrue(
                tool_statuses & {"passed", "failed"},
                f"Expected completed result from {tool}, got {tool_statuses!r}",
            )
        prose_failed = [f for f in prose_findings if f["status"] == "failed"]
        # Dead-region typo "teh", math placeholder ("Let $x$ be"), and \cref{...}, stay clean.
        for finding in prose_failed:
            self.assertNotIn("teh", finding["message"])
            self.assertNotEqual(finding["details"].get("linter_rule"), "LetsConfusion")
            self.assertNotEqual(finding["details"].get("linter_rule"), "CommaFixes")

    def test_seeded_typos_vale_suggestions_gnu_style_and_non_english_gating(self) -> None:
        installed = [
            tool
            for tool in ("typos", "harper-cli", "vale", "proselint", "diction")
            if shutil.which(tool)
        ]
        has_style = shutil.which("style") is not None
        if not installed and not has_style:
            self.skipTest("No local prose linters or GNU style installed on PATH")
        project = write_project(self.base / "seeded", {"main.tex": _SEEDED_DOC})
        config = (
            "[prose_checks]\n"
            f"linters = {json.dumps(installed)}\n"
            'language = "en-US"\n'
            'vale_styles = ["Vale"]\n'
            f"check_readability = {str(has_style).lower()}\n"
            "style_report_metrics = true\n"
        )
        report = self._run_inspect_json(project, config)
        failed = [
            f for f in report["findings"] if f["code"] == "STY402" and f["status"] == "failed"
        ]
        if "typos" in installed:
            self.assertTrue(
                any(f["details"].get("tool") == "typos" and f["line"] == 6 for f in failed)
            )
        if "vale" in installed:
            vale_hits = [f for f in failed if f["details"].get("tool") == "vale"]
            self.assertTrue(vale_hits)
            for hit in vale_hits:
                self.assertNotIn("Suggested replacement: spellings", hit.get("suggestion") or "")
        if has_style:
            summaries = [
                f
                for f in report["findings"]
                if f["code"] == "STY403" and f["details"].get("readability_summary") is True
            ]
            self.assertEqual(len(summaries), 1)
            metrics = summaries[0]["details"]["metrics"]
            self.assertIn("kincaid", metrics)
            self.assertIn("avg_sentence_words", metrics)

        # Non-English language skips English-only tools cleanly with status="skipped".
        if "typos" in installed:
            de_project = write_project(self.base / "german", {"main.tex": _CLEAN_STEM_DOC})
            de_report = self._run_inspect_json(
                de_project,
                '[prose_checks]\nlinters = ["typos"]\nlanguage = "de-DE"\n',
            )
            skipped = [
                f
                for f in de_report["findings"]
                if f["code"] == "STY402" and f["status"] == "skipped"
            ]
            self.assertEqual(len(skipped), 1)
            self.assertEqual(skipped[0]["details"].get("outcome"), "unsupported_language")

    def test_bundled_fledge_academic_vale_style_live(self) -> None:
        if shutil.which("vale") is None:
            self.skipTest("vale is not installed on PATH")
        tex = (
            "\\documentclass{article}\n"
            "\\begin{document}\n"
            "In order to find a more optimal result, we test a widely-used model.\n"
            "Needless to say, this clearly holds for family-owned, early-stage, "
            "multiply-accumulate and Italy-based studies.\n"
            "We propose a novel method that is extremely robust.\n"
            "The baseline is described in [citation needed] and the result is in the "
            "table below.\n"
            "As figure 12 and equation (10) show, the loss falls. "
            "The bound could potentially fail.\n"
            "The effect was significant in every run.\n"
            "The gain was significant\n"
            "(p < 0.05) across all folds.\n"
            "We round values to three significant digits and mask the least significant bit.\n"
            "We carried out the experiments and found a rule of thumb.\n"
            "The solver made a decision to conduct an analysis of the data.\n"
            "The delay is not unreasonable, and the model is able to generalize.\n"
            "The distribution is not univariate, not unimodal and not unifying.\n"
            "There are three reasons for the drop. The set is finite; there  is a minimum.\n"
            "We restart the server. This clears the cache.\n"
            "The gain is structural, not cosmetic.\n"
            "The cache serves as a buffer for requests.\n"
            "The method is not just fast but also accurate.\n"
            "We analyze not only the algorithm and its convergence.\n"
            "Accuracy rose, highlighting the value of the cache.\n"
            "The following figures and figs. below confirm it.\n"
            "We trained the model from scratch.\n"
            "\\end{document}\n"
        )
        project = write_project(self.base / "fledge-academic", {"main.tex": tex})
        report = self._run_inspect_json(
            project,
            '[prose_checks]\nlinters = ["vale"]\nvale_styles = ["Vale", "FledgeAcademic"]\n',
        )
        failed = [
            f for f in report["findings"] if f["code"] == "STY402" and f["status"] == "failed"
        ]
        rules = {f["details"].get("linter_rule") for f in failed}
        # Every rule of the bundled style fires on its example sentence above.
        expected = {
            f"FledgeAcademic.{name}"
            for name in (
                "Wordiness",
                "Redundancy",
                "LyHyphens",
                "Presumption",
                "Hype",
                "Intensifiers",
                "Placeholder",
                "Positional",
                "LabelCase",
                "DoubleHedge",
                "Significant",
                "PhrasalVerbs",
                "Idioms",
                "HiddenVerbs",
                "DoubleNegatives",
                "ThereIs",
                "BarePronoun",
                "EpigramContrast",
                "CopulaInflation",
                "NegatedParallel",
                "SuperficialAnalysis",
            )
        }
        self.assertLessEqual(expected, rules)
        # Proof-idiomatic "clearly", the technical term "from scratch", Latin uni- terms,
        # possessive "its" after "not only", multiline p-values, "significant digits" and
        # non-adverb compounds must NOT fire; multi-digit labels and plurals match in full.
        matched = {f["details"].get("matched_text") for f in failed}
        self.assertIn("figure 12", matched)
        self.assertIn("equation (10)", matched)
        self.assertIn("following figures", matched)
        self.assertIn("figs. below", matched)
        self.assertIn("there  is", matched)
        self.assertNotIn("clearly", matched)
        self.assertNotIn("from scratch", matched)
        self.assertNotIn("family-owned", matched)
        self.assertNotIn("early-stage", matched)
        self.assertNotIn("multiply-accumulate", matched)
        self.assertNotIn("Italy-based", matched)
        self.assertNotIn("not univariate", matched)
        self.assertNotIn("not unimodal", matched)
        self.assertNotIn("not unifying", matched)
        self.assertNotIn("not only the algorithm and its", matched)
        sig_lines = {
            f["line"]
            for f in failed
            if f["details"].get("linter_rule") == "FledgeAcademic.Significant"
        }
        self.assertEqual(sig_lines, {8})
        # Physical columns are populated for Vale span hits.
        self.assertTrue(all(isinstance(f["details"].get("column"), int) for f in failed))
