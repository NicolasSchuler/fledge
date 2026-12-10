"""Unit tests for all local prose linters (``STY402``) and GNU ``style`` (``STY403``)."""

from __future__ import annotations

import asyncio
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from latexprep.checks.style._prose_adapters import (
    ProseHit,
    _byte_offset_to_char_col,
    _extract_error_hint,
    _resolve_hunspell_col,
    check_result_ok,
    parse_harper_output,
    parse_hunspell_output,
    parse_typos_json,
    parse_vale_json,
    prepare_hunspell_stdin,
    safe_int,
)
from latexprep.checks.style._prose_extra_adapters import (
    _effective_languagetool_memory_mb,
    _group_gnu_records,
    build_languagetool_cli_args,
    normalize_ascii_for_gnu,
    parse_diction_output,
    parse_proselint_json,
    parse_style_metrics,
    run_languagetool_cli,
)
from latexprep.checks.style._prose_postprocess import (
    filter_placeholder_hits,
    filter_proselint_disabled_hits,
    select_bounded_hits,
    unsupported_language_reason,
)
from latexprep.checks.style.prose_lint import (
    _format_concise_readability,
    _hits_to_findings,
    _warning_notes,
    check_prose_readability,
    effective_local_prose_linters,
    lint_prose_with_tools,
    style_supported_for_language,
)
from latexprep.core.errors import PreparationError, SettingsError, ToolUnavailableError
from latexprep.core.findings import DetailKey
from latexprep.core.options.prose_check_options import ProseCheckOptions
from latexprep.core.resource_budget import ResourceBudget
from latexprep.core.settings import COORDINATOR_MEMORY_MB, Settings
from latexprep.runtime.command_runner import CommandResult
from latexprep.runtime.jvm_launcher import (
    JvmToolSpec,
    _cellar_java_from_receipt,
    _resolve_jar_for_wrapper,
    _resolve_java_for_wrapper,
)
from latexprep.runtime.sandbox import BubblewrapSandbox
from latexprep.runtime.toolchain import Toolchain
from latexprep.workflow.optional_tool_tasks import _admissible_task_memory_mb
from tests.fakes import FakeCommandRunner, Reply, ToolCall


def _sample_project(root: Path) -> None:
    (root / "main.tex").write_text(
        "\\documentclass{article}\n"
        "\\begin{document}\n"
        "\\section{Intro}\n"
        "We show teh result in order to evaluate ablation and caf\u00e9.\n"
        "\\end{document}\n",
        encoding="utf-8",
    )
    (root / "words.txt").write_text("# comment line\nablation\n", encoding="utf-8")


def _all_local_linter_replies():
    typos_out = (
        json.dumps(
            {
                "type": "typo",
                "line_num": 4,
                "byte_offset": 8,
                "typo": "teh",
                "corrections": ["the"],
            }
        )
        + "\n"
    )
    vale_out = json.dumps(
        {
            "prose.txt": [
                {
                    "Line": 4,
                    "Span": [9, 12],
                    "Check": "Vale.Spelling",
                    "Severity": "error",
                    "Message": "Did you really mean 'teh'?",
                    "Action": {"Name": "suggest", "Params": ["the"]},
                }
            ]
        }
    )
    harper_out = json.dumps(
        [
            {
                "file": "prose.txt",
                "lints": [
                    {
                        "rule": "SpellCheck",
                        "line": 4,
                        "column": 9,
                        "message": "Did you mean 'the'?",
                        "suggestions": ["the"],
                    }
                ],
            }
        ]
    )
    hunspell_out = (
        "@(#) International Ispell Version 3.2.06 (but really Hunspell 1.7.6)\n"
        "\n\n\n"
        "& teh 2 9: the, tea\n"
        "\n"
    )
    proselint_modern = json.dumps(
        {
            "result": {
                "prose.txt": {
                    "diagnostics": [
                        {
                            "check_path": "redundancy.ras_syndrome",
                            "message": "Avoid wordiness.",
                            "pos": [4, 20],
                            "replacements": ["to"],
                        }
                    ]
                }
            }
        }
    )
    diction_114 = "prose.txt:4.20-4.31: We show teh result [in order to -> to] evaluate.\n"
    lt_cli_out = json.dumps(
        {
            "matches": [
                {
                    "offset": 59,
                    "length": 3,
                    "message": "Spelling mistake",
                    "shortMessage": "Spelling",
                    "replacements": [{"value": "the"}],
                    "rule": {
                        "id": "MORFOLOGIK_RULE_EN_US",
                        "issueType": "misspelling",
                        "category": {"id": "TYPOS"},
                    },
                }
            ]
        }
    )

    def handler(call: ToolCall) -> Reply:
        tool = Path(call.argv[0]).name
        if tool == "typos":
            return Reply(stdout=typos_out, returncode=2)
        if tool == "vale":
            return Reply(stdout=vale_out, returncode=1)
        if tool == "harper-cli":
            return Reply(
                stdout=harper_out,
                stderr="Warning: Cannot enable unknown rule 'TypoRule'\n",
                returncode=1,
            )
        if tool == "hunspell":
            return Reply(stdout=hunspell_out, returncode=0)
        if tool == "proselint":
            if "--version" in call.argv:
                return Reply(stdout="proselint 0.16.0\n", returncode=0)
            return Reply(stdout=proselint_modern, returncode=1)
        if tool == "diction":
            return Reply(stdout=diction_114, returncode=0)
        return Reply(stdout=lt_cli_out, returncode=0)

    return handler


class ProseLinterTests(unittest.TestCase):
    """Exercise all 7 local linters (``STY402``) and GNU ``style`` readability (``STY403``)."""

    def _assert_staged_configs_and_options(self, work: Path, runner: FakeCommandRunner) -> None:
        self.assertIn("ablation", (work / "typos" / "typos.toml").read_text(encoding="utf-8"))
        vocab_dir = work / "vale" / "vale-styles" / "config" / "vocabularies" / "Fledge"
        self.assertIn("[Aa]blation", (vocab_dir / "accept.txt").read_text(encoding="utf-8"))
        self.assertIn("utilize", (vocab_dir / "reject.txt").read_text(encoding="utf-8"))
        personal = (work / "hunspell" / "personal.dic").read_text(encoding="utf-8")
        self.assertIn("ablation", personal)
        self.assertIn("*utilize", personal)

        harper_idx, _ = next(
            (i, c) for i, c in enumerate(runner.calls) if Path(c.argv[0]).name == "harper-cli"
        )
        harper_opts = runner.call_options[harper_idx]
        assert harper_opts is not None
        self.assertTrue(harper_opts.provide_isolated_home)

        hunspell_idx, hunspell_call = next(
            (i, c) for i, c in enumerate(runner.calls) if Path(c.argv[0]).name == "hunspell"
        )
        self.assertIn("-i", hunspell_call.argv)
        self.assertIn("UTF-8", hunspell_call.argv)
        hunspell_opts = runner.call_options[hunspell_idx]
        assert hunspell_opts is not None
        assert hunspell_opts.stdin_text is not None
        self.assertTrue(hunspell_opts.stdin_text.startswith("!\n^"))

        proselint_idx, _ = next(
            (i, c)
            for i, c in enumerate(runner.calls)
            if Path(c.argv[0]).name == "proselint" and "check" in c.argv
        )
        proselint_opts = runner.call_options[proselint_idx]
        assert proselint_opts is not None
        self.assertTrue(proselint_opts.provide_isolated_home)
        self.assertIn(("PYTHONUTF8", "1"), proselint_opts.extra_env)

        lt_idx, lt_call = next(
            (i, c) for i, c in enumerate(runner.calls) if "languagetool" in " ".join(c.argv)
        )
        self.assertIn("--level", lt_call.argv)
        self.assertIn("PICKY", lt_call.argv)
        self.assertIn("-c", lt_call.argv)
        self.assertIn("utf-8", lt_call.argv)
        lt_opts = runner.call_options[lt_idx]
        assert lt_opts is not None
        # When languagetool is not resolved to a verified JVM spec, jvm_mode stays False.
        self.assertFalse(lt_opts.jvm_mode)
        self.assertEqual(lt_opts.open_files, 512)

    def test_all_local_prose_linters_and_wordlists(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "proj"
            root.mkdir()
            _sample_project(root)

            replies = _all_local_linter_replies()
            runner = FakeCommandRunner(default=replies)
            options = ProseCheckOptions(
                linters=(
                    "typos",
                    "vale",
                    "harper-cli",
                    "hunspell",
                    "proselint",
                    "diction",
                    "languagetool",
                ),
                language="en-US",
                accept_words=("Fledge",),
                accept_wordlists=("words.txt",),
                reject_words=("utilize",),
                languagetool_level="picky",
            )
            work = Path(tmp) / "work"
            findings = asyncio.run(
                lint_prose_with_tools(root, "main.tex", work, runner, prose_options=options)
            )

            failed_by_tool = {
                f.details["tool"]: f
                for f in findings
                if f.status == "failed" and "tool" in f.details
            }
            self.assertEqual(
                set(failed_by_tool),
                {"typos", "vale", "harper-cli", "hunspell", "proselint", "diction", "languagetool"},
            )
            for tool, finding in failed_by_tool.items():
                self.assertEqual(finding.rule, "style.prose_typos", msg=tool)
                self.assertEqual(finding.path, "main.tex", msg=tool)
                self.assertEqual(finding.line, 4, msg=tool)
            self._assert_staged_configs_and_options(work, runner)

    def test_gnu_style_readability_metrics_and_sentence_alerts(self) -> None:
        summary_stdout = (
            "readability grades:\n"
            "        Kincaid: 11.4\n"
            "        ARI: 12.1\n"
            "        Coleman-Liau: 13.0\n"
            "        Flesch Index: 48.5/100\n"
            "        Fog Index: 14.2\n"
            "        Lix: 51.3 = school year 10\n"
            "        SMOG-Grading: 13.8\n"
            "sentence info:\n"
            "        120 characters\n"
            "        24 words, average length 5.00 characters = 1.60 syllables\n"
            "        2 sentences, average length 12.0 words\n"
            "        passive sentences 50% (1)\n"
            "        3 nominalizations\n"
        )
        long_stdout = (
            "prose.txt:4: We show teh result in order to evaluate ablation and cafe.\n\n"
            + summary_stdout
        )
        passive_stdout = "prose.txt:4.1-4.50: The result was evaluated by us.\n\n" + summary_stdout

        def handler(call: ToolCall) -> Reply:
            if "-l" in call.argv:
                return Reply(stdout=long_stdout, returncode=0)
            if "-p" in call.argv:
                return Reply(stdout=passive_stdout, returncode=0)
            return Reply(stdout=summary_stdout, returncode=0)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "proj"
            root.mkdir()
            _sample_project(root)
            runner = FakeCommandRunner(default=handler)
            options = ProseCheckOptions(
                check_readability=True,
                style_max_sentence_words=20,
                style_report_passive=True,
                style_report_metrics=True,
            )
            findings = asyncio.run(
                check_prose_readability(
                    root, "main.tex", Path(tmp) / "w", runner, prose_options=options
                )
            )

        self.assertTrue(all(f.rule == "style.prose_readability" for f in findings))
        metrics_findings = [f for f in findings if f.status == "passed" and "metrics" in f.details]
        self.assertEqual(len(metrics_findings), 1)
        metrics = metrics_findings[0].details["metrics"]
        assert isinstance(metrics, dict)
        self.assertEqual(metrics["kincaid"], 11.4)
        self.assertEqual(metrics["passive_pct"], 50)
        alerts = [f for f in findings if f.status == "failed"]
        self.assertEqual(len(alerts), 2)
        self.assertEqual(
            {a.details["readability_alert"] for a in alerts},
            {"long_sentence", "passive_voice"},
        )
        self.assertTrue(all(a.path == "main.tex" and a.line == 4 for a in alerts))

    def test_parsers_edge_cases_and_14_arg_guard(self) -> None:
        # 1. Proselint legacy v0.13/v0.14 JSON schema.
        legacy = json.dumps(
            {
                "status": "success",
                "data": {
                    "errors": [
                        {
                            "check": "cliches.hell",
                            "message": "Avoid cliche.",
                            "line": 2,
                            "column": 5,
                            "replacements": None,
                        }
                    ]
                },
            }
        )
        legacy_hits = parse_proselint_json(legacy, "Line one.\nLine two here.\n")
        self.assertEqual(len(legacy_hits), 1)
        self.assertEqual(legacy_hits[0].rule_id, "cliches.hell")

        # 2. Hunspell UTF-8 byte-offset fallback (older Hunspell versions) + '#' guard.
        prose_utf8 = "caf\u00e9 wrngword\n"
        _, segs = prepare_hunspell_stdin(prose_utf8)
        # In UTF-8, "^café " is 7 bytes (1 + 5 + 1), while char offset is 6.
        out_byte_offset = "@(#) Hunspell\n& wrngword 1 7: wrong\n\n"
        h_hits = parse_hunspell_output(out_byte_offset, prose_utf8, segs)
        self.assertEqual(len(h_hits), 1)
        self.assertEqual(h_hits[0].offset, prose_utf8.index("wrngword"))

        # 3. GNU ASCII folding and leading '#' line-directive guard.
        gnu_text = normalize_ascii_for_gnu("#1 heading\nCaf\u00e9 \u2014 \u201cquoted\u201d\n")
        self.assertEqual(len(gnu_text.split("\n")), 3)
        self.assertTrue(gnu_text.startswith(" #1 heading"))
        self.assertIn('Cafe - "quoted"', gnu_text)

        # 4. GNU diction 1.11 format with wrapped continuation lines.
        d111 = "prose.txt:2: This sentence uses\n[in order to -> to] smoothly.\n\n1 phrases.\n"
        d_hits = parse_diction_output(d111, "Line 1.\nThis sentence uses in order to smoothly.\n")
        self.assertEqual(len(d_hits), 1)
        self.assertIn("in order to", d_hits[0].message)

        # 5. GNU style metrics parser.
        self.assertEqual(parse_style_metrics("Kincaid: 9.5\nARI: 10.2\n10 words\n")["ari"], 10.2)

        # 6. LanguageTool CLI hard 14-argument guard.
        too_many = ProseCheckOptions(
            languagetool_mother_tongue="de-DE",
            languagetool_level="picky",
            languagetool_disabled_rules=("R1",),
            languagetool_enabled_rules=("R2",),
            languagetool_disabled_categories=("C1",),
            languagetool_enabled_categories=("C2",),
        )
        with self.assertRaises(PreparationError):
            build_languagetool_cli_args(Path("prose.txt"), too_many)

    def test_missing_optional_tools_report_missing_tools_detail(self) -> None:
        def missing_handler(call: ToolCall) -> Reply:
            name = Path(call.argv[0]).name
            raise ToolUnavailableError(f"missing {name}", name)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "proj"
            root.mkdir()
            _sample_project(root)
            runner = FakeCommandRunner(default=missing_handler)
            findings = asyncio.run(
                lint_prose_with_tools(
                    root,
                    "main.tex",
                    Path(tmp) / "w1",
                    runner,
                    prose_options=ProseCheckOptions(linters=("hunspell", "diction")),
                )
            )
            self.assertEqual(len(findings), 2)
            self.assertEqual(findings[0].details[DetailKey.MISSING_TOOLS], ["hunspell"])
            self.assertEqual(findings[1].details[DetailKey.MISSING_TOOLS], ["diction"])

            style_findings = asyncio.run(
                check_prose_readability(
                    root,
                    "main.tex",
                    Path(tmp) / "w2",
                    runner,
                    prose_options=ProseCheckOptions(check_readability=True),
                )
            )
            self.assertEqual(style_findings[0].status, "inconclusive")
            self.assertEqual(style_findings[0].details[DetailKey.MISSING_TOOLS], ["style"])

    def test_review_regressions_jvm_memory_malformed_hunspell_diction_style_proselint(self) -> None:
        # 1. JVM launcher rejects relative CWD paths and null runtime_dependencies.
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            cwd_dir = base / "untrusted_cwd"
            (cwd_dir / "reljava" / "bin").mkdir(parents=True)
            (cwd_dir / "reljava" / "bin" / "java").write_text("fake", encoding="utf-8")
            (cwd_dir / "evil.jar").write_text("fake", encoding="utf-8")
            wrapper = base / "install" / "bin" / "languagetool"
            wrapper.parent.mkdir(parents=True)
            wrapper.write_text('#!/bin/sh\nJAVA_HOME="reljava" exec java -jar "evil.jar"\n')
            old_cwd = Path.cwd()
            try:
                os.chdir(cwd_dir)
                self.assertIsNone(
                    _resolve_jar_for_wrapper(
                        wrapper, wrapper.read_text(), "languagetool-commandline.jar"
                    )
                )
                resolved_java = _resolve_java_for_wrapper(wrapper, wrapper.read_text())
                if resolved_java is not None:
                    self.assertFalse(resolved_java.is_relative_to(cwd_dir))
            finally:
                os.chdir(old_cwd)

            cellar_pkg = base / "Cellar" / "languagetool" / "6.6"
            (cellar_pkg / "bin").mkdir(parents=True)
            (cellar_pkg / "INSTALL_RECEIPT.json").write_text(
                json.dumps({"runtime_dependencies": None}), encoding="utf-8"
            )
            self.assertIsNone(_cellar_java_from_receipt(cellar_pkg / "bin" / "languagetool"))

        # 2. Verified JVM spec sets jvm_mode=True and Settings rejects CLI memory > build_memory_mb.
        with self.assertRaises(SettingsError):
            Settings(
                build_memory_mb=256,
                memory_mb=512,
                prose_checks=ProseCheckOptions(
                    linters=("languagetool",), languagetool_cli_memory_mb=512
                ),
            )
        admissible = _admissible_task_memory_mb(1024, build_memory_mb=896, total_memory_mb=1024)
        self.assertEqual(admissible, 896)
        budget = ResourceBudget(2, 1024, coordinator_memory_mb=COORDINATOR_MEMORY_MB)
        self.assertLessEqual(admissible, budget.memory_mb)

        with tempfile.TemporaryDirectory() as tmp:
            spec = JvmToolSpec(
                tool="languagetool",
                java_executable=Path("/opt/java/bin/java"),
                jar_path=Path("/opt/lt/languagetool-commandline.jar"),
            )
            lt_reply = json.dumps(
                {
                    "matches": [],
                    "warnings": {"incompleteResults": True, "incompleteReason": "time limit"},
                }
            )
            runner = FakeCommandRunner(default=Reply(stdout=lt_reply))
            with patch(
                "latexprep.checks.style._prose_extra_adapters.resolve_jvm_jar_tool",
                return_value=spec,
            ):
                res = asyncio.run(
                    run_languagetool_cli(
                        Path(tmp) / "w", runner, "Hello world.\n", ProseCheckOptions(), ()
                    )
                )
            self.assertTrue(res.incomplete)
            assert runner.call_options[0] is not None
            self.assertTrue(runner.call_options[0].jvm_mode)

        # 3. Malformed linter / broken project config does not abort healthy sibling linters.
        self._assert_adapter_parser_regressions()

    def _assert_adapter_parser_regressions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "proj"
            root.mkdir()
            _sample_project(root)
            (root / "pyproject.toml").write_bytes(b"bad = '\xe9'\n")

            def sibling_handler(call: ToolCall) -> Reply:
                if Path(call.argv[0]).name == "harper-cli":
                    return Reply(
                        stdout=json.dumps(
                            [
                                {
                                    "lints": [
                                        {"line": 4, "column": 9, "rule": "Spell", "message": "Typo"}
                                    ]
                                }
                            ]
                        )
                    )
                return Reply(stdout="")

            runner = FakeCommandRunner(default=sibling_handler)
            findings = asyncio.run(
                lint_prose_with_tools(
                    root,
                    "main.tex",
                    Path(tmp) / "w",
                    runner,
                    prose_options=ProseCheckOptions(linters=("typos", "harper-cli")),
                )
            )
            by_tool = {f.details.get("tool"): f for f in findings}
            self.assertEqual(by_tool["typos"].status, "inconclusive")
            self.assertEqual(by_tool["harper-cli"].status, "failed")

        # 4. Vale pretty-printed JSON error extracts the Text field cleanly.
        vale_err = CommandResult(
            resolved_command=["vale"],
            returncode=2,
            stdout="",
            stderr='{\n  "Code": "E100",\n  "Text": "invalid nested repetition operator"\n}\n',
        )
        with self.assertRaises(PreparationError) as ctx:
            check_result_ok("vale", vale_err, frozenset({0, 1}))
        self.assertIn("invalid nested repetition operator", str(ctx.exception))

        # 5. Proselint v0.16 per-file error raises PreparationError (not silent pass).
        with self.assertRaises(PreparationError):
            parse_proselint_json(
                json.dumps(
                    {"result": {"prose.txt": {"diagnostics": [], "error": "config failed"}}}
                ),
                "Hello.\n",
            )

        # 6. Hunspell splits on \n only (ignoring \f) and wraps multibyte lines by UTF-8 bytes.
        cyril_line = ("привет " * 350).strip()  # > 4,500 UTF-8 bytes, < 2,500 chars!
        prose_multi = f"Alpha\fBeta\n{cyril_line} wrngword\n"
        stdin_text, segs = prepare_hunspell_stdin(prose_multi)
        for sent_line in stdin_text.split("\n"):
            self.assertLessEqual(len(sent_line.encode("utf-8")), 3800)
        self.assertEqual(segs[0].line_num, 1)
        self.assertEqual(segs[-1].line_num, 2)

        # 7. GNU diction locates phrases on line 2 of a multi-line sentence accurately.
        multi_prose = "First sentence line one\nuses in order to finish.\n"
        d_out = "prose.txt:1: First sentence line one uses [in order to -> to] finish.\n"
        d_hits = parse_diction_output(d_out, multi_prose)
        self.assertEqual(len(d_hits), 1)
        self.assertEqual(d_hits[0].offset, multi_prose.index("in order to"))

        # 8. Real GNU style 1.11 output format parses passive_pct and nominalizations.
        gnu_111 = (
            "readability grades:\n"
            "        Kincaid: 11.4\n"
            "        ARI: 12.1\n"
            "sentence info:\n"
            "        120 words, average length 5.10 characters = 1.65 syllables\n"
            "        5 sentences, average length 24.0 words\n"
            "        40% (2) passive sentences\n"
            "word usage:\n"
            "        nominalizations 5% (6)\n"
        )
        parsed_metrics = parse_style_metrics(gnu_111)
        self.assertEqual(parsed_metrics["passive_pct"], 40)
        self.assertEqual(parsed_metrics["nominalizations"], 6)

    def test_vale_harper_gnu_style_and_languagetool_jvm_adapter_fixes(self) -> None:
        # 1. GNU style 1.11 without '%' on nominalizations ("nominalizations 8(2)") + floats.
        gnu_111_real = (
            "readability grades:\n"
            "        Kincaid: 12.4\n"
            "sentence info:\n"
            "        2 paragraphs\n"
            "        142 sentences, average length 21.5 words\n"
            "        14% (20) passive sentences\n"
            "word usage:\n"
            "        nominalizations 8(2)\n"
        )
        real_metrics = parse_style_metrics(gnu_111_real)
        self.assertEqual(real_metrics["nominalizations"], 2)
        self.assertEqual(real_metrics["nominalizations_pct"], 8.0)
        self.assertEqual(real_metrics["avg_sentence_words"], 21.5)
        self.assertEqual(real_metrics["paragraphs"], 2)

        # 8c. Vale Action.Params="spellings" never leaks into suggestion; Suggestions/replace do.
        vale_payload = json.dumps(
            {
                "prose.txt": [
                    {
                        "Line": 1,
                        "Span": [1, 3],
                        "Check": "Vale.Spelling",
                        "Severity": "error",
                        "Message": "Did you really mean 'teh'?",
                        "Match": "teh",
                        "Suggestions": [],
                        "Action": {"Name": "suggest", "Params": ["spellings"]},
                    },
                    {
                        "Line": 1,
                        "Span": [5, 15],
                        "Check": "FledgeAcademic.Wordiness",
                        "Severity": "suggestion",
                        "Message": "Use 'to' instead of 'in order to'.",
                        "Match": "in order to",
                        "Action": {"Name": "replace", "Params": ["to"]},
                    },
                    {
                        "Line": 1,
                        "Span": [17, 19],
                        "Check": "Vale.Spelling",
                        "Severity": "error",
                        "Message": "Did you really mean 'foo'?",
                        "Match": "foo",
                        "Suggestions": ["for", "food"],
                        "Action": {"Name": "suggest", "Params": ["spellings"]},
                    },
                ]
            }
        )
        vale_hits = parse_vale_json(vale_payload, "teh in order to foo\n")
        self.assertIsNone(vale_hits[0].suggestion)
        self.assertEqual(vale_hits[0].matched_text, "teh")
        self.assertEqual(vale_hits[0].length, 3)
        self.assertEqual(vale_hits[1].suggestion, "Suggested replacement: to")
        self.assertEqual(vale_hits[2].suggestion, "Suggested replacement: for, food")

        # 8d. Harper JSON captures kind, span length and matched_text without filler suggestion.
        harper_payload = json.dumps(
            [
                {
                    "lints": [
                        {
                            "rule": "The",
                            "kind": "Typo",
                            "span": {"char_start": 0, "char_end": 3},
                            "line": 1,
                            "column": 1,
                            "message": "Typo",
                            "matched_text": "teh",
                            "suggestions": [],
                        }
                    ]
                }
            ]
        )
        harper_hits = parse_harper_output(harper_payload, "teh word\n")
        self.assertIsNone(harper_hits[0].suggestion)
        self.assertEqual(harper_hits[0].matched_text, "teh")
        self.assertEqual(harper_hits[0].length, 3)
        assert harper_hits[0].details is not None
        self.assertEqual(harper_hits[0].details["harper_kind"], "Typo")

        # 8e. Direct JVM LanguageTool launch omits -c utf-8 so 15-arg enabled_only combo fits.
        combo = ProseCheckOptions(
            languagetool_mother_tongue="de-DE",
            languagetool_level="picky",
            languagetool_enabled_rules=("R1",),
            languagetool_enabled_categories=("C1",),
            languagetool_enabled_only=True,
        )
        jvm_args = build_languagetool_cli_args(Path("prose.txt"), combo, include_encoding=False)
        self.assertNotIn("-c", jvm_args)
        self.assertLessEqual(len(jvm_args), 14)

    def test_language_gating_placeholder_filter_proselint_prefix_and_fair_cap(self) -> None:
        # 1. Non-English language gating skips English-only tools and unsupported GNU languages.
        self.assertIsNotNone(unsupported_language_reason("typos", "de-DE"))
        self.assertIsNotNone(unsupported_language_reason("harper-cli", "de-DE"))
        self.assertIsNotNone(unsupported_language_reason("proselint", "de-DE"))
        self.assertIsNotNone(unsupported_language_reason("vale", "de-DE", vale_styles=("Vale",)))
        self.assertIsNone(
            unsupported_language_reason("vale", "de-DE", vale_styles=("CustomGerman",))
        )
        self.assertIsNone(unsupported_language_reason("diction", "de-DE"))
        self.assertIsNone(unsupported_language_reason("style", "de-DE"))
        self.assertIsNotNone(unsupported_language_reason("style", "fr-FR"))
        self.assertIsNotNone(unsupported_language_reason("diction", "fr-FR"))

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "proj"
            root.mkdir()
            _sample_project(root)
            runner = FakeCommandRunner(default=Reply(stdout=""))
            de_findings = asyncio.run(
                lint_prose_with_tools(
                    root,
                    "main.tex",
                    Path(tmp) / "w",
                    runner,
                    prose_options=ProseCheckOptions(
                        linters=("typos", "harper-cli", "vale"), language="de-DE"
                    ),
                )
            )
            self.assertEqual(len(de_findings), 3)
            self.assertTrue(all(f.status == "skipped" for f in de_findings))
            self.assertEqual(runner.calls, [])

            fr_style = asyncio.run(
                check_prose_readability(
                    root,
                    "main.tex",
                    Path(tmp) / "w2",
                    runner,
                    prose_options=ProseCheckOptions(check_readability=True, language="fr-FR"),
                )
            )
            self.assertEqual(len(fr_style), 1)
            self.assertEqual(fr_style[0].status, "skipped")
            self.assertEqual(runner.calls, [])

        # 2. Placeholder filter drops synthetic hits while keeping real prose and line-only hits.
        hits = [
            ProseHit(offset=10, message="synthetic", length=4, matched_text="term"),
            ProseHit(offset=10, message="line-only", length=0),
            ProseHit(offset=25, message="real", length=3, matched_text="teh"),
        ]
        kept = filter_placeholder_hits(hits, ((8, 16),))
        self.assertEqual([h.message for h in kept], ["line-only", "real"])

        # 3. Proselint prefix post-filter honors disabled prefixes and child enables.
        pl_hits = [
            ProseHit(offset=0, message="a", rule_id="typography.symbols.ellipsis"),
            ProseHit(offset=5, message="b", rule_id="typography.symbols.curly_quotes"),
            ProseHit(offset=10, message="c", rule_id="redundancy.ras_syndrome"),
        ]
        filtered = filter_proselint_disabled_hits(
            pl_hits,
            ("typography",),
            enabled_checks=("typography.symbols.curly_quotes",),
        )
        self.assertEqual(
            [h.rule_id for h in filtered],
            ["typography.symbols.curly_quotes", "redundancy.ras_syndrome"],
        )

        # 4. Fair bounded selection prevents 50 identical jargon hits from hiding a late typo.
        many_jargon = [
            ProseHit(
                offset=i * 10,
                message="Unknown 'ResNet'",
                rule_id="hunspell.spelling",
                matched_text="ResNet",
            )
            for i in range(55)
        ]
        late_typo = ProseHit(
            offset=900,
            message="Possible typo 'teh'",
            rule_id="typo",
            matched_text="teh",
        )
        selected, hidden = select_bounded_hits([*many_jargon, late_typo], 10)
        self.assertEqual(len(selected), 10)
        self.assertEqual(hidden, 46)
        self.assertIn(late_typo, selected)

    def test_bounded_selection_keeps_half_the_listing_for_non_spelling_hits(self) -> None:
        def spelling(count: int, start: int) -> list[ProseHit]:
            return [
                ProseHit(
                    start + i,
                    f"Unknown 'word{i}'",
                    rule_id="Vale.Spelling",
                    matched_text=f"word{i}",
                )
                for i in range(count)
            ]

        def style(count: int, start: int) -> list[ProseHit]:
            return [
                ProseHit(
                    start + i,
                    f"Style {i}",
                    rule_id=f"FledgeAcademic.Rule{i}",
                    matched_text=f"phrase{i}",
                )
                for i in range(count)
            ]

        def split(selected: list[ProseHit]) -> tuple[int, int]:
            spelled = sum(hit.rule_id == "Vale.Spelling" for hit in selected)
            return spelled, len(selected) - spelled

        # Sixty distinct unknown words listed first no longer hide every style hit.
        selected, hidden = select_bounded_hits([*spelling(60, 0), *style(30, 1000)], 50)
        self.assertEqual(split(selected), (25, 25))
        self.assertEqual(hidden, 40)
        self.assertEqual([hit.offset for hit in selected], sorted(hit.offset for hit in selected))
        # A share one side does not use goes to the other side.
        selected, _ = select_bounded_hits([*spelling(60, 0), *style(5, 1000)], 50)
        self.assertEqual(split(selected), (45, 5))
        selected, _ = select_bounded_hits([*spelling(5, 0), *style(60, 1000)], 50)
        self.assertEqual(split(selected), (5, 45))
        # Within the non-spelling share, grammar hits still take precedence over style hits.
        grammar = [
            ProseHit(
                2000 + i,
                f"Grammar {i}",
                rule_id=f"GrammarRule{i}",
                matched_text=f"gram{i}",
                details={"harper_kind": "Grammar"},
            )
            for i in range(10)
        ]
        selected, _ = select_bounded_hits([*spelling(40, 0), *style(20, 1000), *grammar], 20)
        self.assertEqual(split(selected), (10, 10))
        self.assertEqual(
            {hit.rule_id for hit in selected if hit.rule_id != "Vale.Spelling"},
            {f"GrammarRule{i}" for i in range(10)},
        )
        # Non-positive caps drop all hits cleanly.
        self.assertEqual(select_bounded_hits(spelling(3, 0), 0), ([], 3))

    def test_tier2_adapter_knobs_harper_enable_hunspell_r_typos_diction_n_style_thresholds(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "proj"
            root.mkdir()
            _sample_project(root)
            (root / "phrases.txt").write_text("very unique\tunique\n", encoding="utf-8")

            def handler(call: ToolCall) -> Reply:
                tool = Path(call.argv[0]).name
                if tool == "harper-cli":
                    if "--only" in call.argv:
                        return Reply(
                            stdout=json.dumps(
                                [
                                    {
                                        "lints": [
                                            {
                                                "rule": "AvoidContractions",
                                                "kind": "Style",
                                                "line": 4,
                                                "column": 1,
                                                "message": "Avoid contraction.",
                                                "suggestions": [],
                                            }
                                        ]
                                    }
                                ]
                            ),
                            returncode=1,
                        )
                    return Reply(stdout="[]", returncode=0)
                if tool == "hunspell":
                    return Reply(stdout="@(#) Hunspell\n\n\n\n\n", returncode=0)
                if tool == "proselint":
                    if "--version" in call.argv:
                        return Reply(stdout="proselint 0.16.0\n", returncode=0)
                    return Reply(stdout='{"result": {}}', returncode=0)
                if tool == "style":
                    return Reply(
                        stdout=(
                            "readability grades:\n        Kincaid: 12.0\n"
                            "sentence info:\n"
                            "        10 sentences, average length 30.0 words\n"
                            "        40% (4) passive sentences\n"
                        ),
                        returncode=0,
                    )
                return Reply(stdout="", returncode=0)

            runner = FakeCommandRunner(default=handler)
            opts = ProseCheckOptions(
                linters=("typos", "harper-cli", "hunspell", "proselint", "diction"),
                harper_enable_rules=("AvoidContractions",),
                hunspell_warn_rare_words=True,
                typos_corrections=(("hte", "the"),),
                proselint_disabled_checks=("typography",),
                proselint_enabled_checks=("typography.symbols.curly_quotes",),
                diction_phrase_file="phrases.txt",
                diction_no_default_file=True,
                style_max_passive_pct=25.0,
                style_max_avg_sentence_words=24.0,
                style_report_metrics=False,
            )
            work = Path(tmp) / "work"
            findings = asyncio.run(
                lint_prose_with_tools(root, "main.tex", work, runner, prose_options=opts)
            )
            self.assertIn('"hte" = "the"', (work / "typos" / "typos.toml").read_text("utf-8"))
            pl_cfg = json.loads((work / "proselint" / "proselint-config.json").read_text("utf-8"))
            self.assertFalse(pl_cfg["checks"]["typography"])
            self.assertTrue(pl_cfg["checks"]["typography.symbols.curly_quotes"])
            harper_calls = [c for c in runner.calls if Path(c.argv[0]).name == "harper-cli"]
            self.assertEqual(len(harper_calls), 2)
            self.assertIn("AvoidContractions", harper_calls[1].argv)
            self.assertTrue(
                any(f.details.get("linter_rule") == "AvoidContractions" for f in findings)
            )
            hunspell_call = next(c for c in runner.calls if Path(c.argv[0]).name == "hunspell")
            self.assertIn("-r", hunspell_call.argv)
            diction_call = next(c for c in runner.calls if Path(c.argv[0]).name == "diction")
            self.assertIn("-n", diction_call.argv)

            style_findings = asyncio.run(
                check_prose_readability(
                    root, "main.tex", Path(tmp) / "w2", runner, prose_options=opts
                )
            )
            alerts = {
                f.details.get("readability_alert") for f in style_findings if f.status == "failed"
            }
            self.assertEqual(alerts, {"max_passive_pct", "max_avg_sentence_words"})

        # 9. Toolchain.discover grants system shebang interpreters and refuses private-home ones.
        with tempfile.TemporaryDirectory() as tmp:
            script = Path(tmp) / "proselint"
            script.write_text("#!/bin/sh\necho ok\n", encoding="utf-8")
            script.chmod(0o755)
            backend = BubblewrapSandbox()
            with (
                patch(
                    "latexprep.runtime.toolchain.shutil.which",
                    side_effect=lambda n: str(script) if n == "proselint" else None,
                ),
                patch.object(
                    backend,
                    "declares_tool",
                    side_effect=lambda p, r: p == script or p == Path("/bin/sh"),
                ),
            ):
                tc = Toolchain.discover(backend)
                self.assertIn(Path("/bin/sh"), tc._executables)

    def test_adapter_parsers_and_error_edge_paths(self) -> None:
        with self.assertRaises(PreparationError):
            safe_int(True, 0, field_name="x", tool="typos")
        self.assertEqual(_byte_offset_to_char_col([], 1, 5), 1)
        self.assertEqual(_extract_error_hint("   "), "")
        self.assertEqual(_extract_error_hint("{bad json"), "{bad json")
        self.assertEqual(_extract_error_hint('{"message": "boom\\nmore"}'), "boom")
        with self.assertRaises(PreparationError):
            check_result_ok(
                "typos",
                CommandResult(0, "", "", resolved_command=["typos"], timed_out=True),
                frozenset({0}),
            )
        self.assertEqual(parse_typos_json("\n" + json.dumps({"type": "other"}) + "\n", "hi"), [])
        with self.assertRaises(PreparationError):
            parse_typos_json("{broken", "hi")
        self.assertEqual(parse_harper_output("  ", "hi"), [])
        compact = parse_harper_output("prose.txt:1:4: Warning message", "We teh")
        self.assertEqual(len(compact), 1)
        with self.assertRaises(PreparationError):
            parse_harper_output("not a diagnostic", "hi")
        for bad_harper in ("[{broken", "[123]"):
            if bad_harper == "[123]":
                self.assertEqual(
                    parse_harper_output('[123, {"lints": "no"}, {"lints": [1]}]', "hi"), []
                )
            else:
                with self.assertRaises(PreparationError):
                    parse_harper_output(bad_harper, "hi")
        span_hit = parse_harper_output(
            json.dumps(
                [
                    {
                        "lints": [
                            {
                                "line": 1,
                                "column": 4,
                                "rule": "SpellCheck",
                                "message": "typo",
                                "span": {"char_start": 3, "char_end": 6},
                            }
                        ]
                    }
                ]
            ),
            "We teh.",
        )
        self.assertEqual(span_hit[0].matched_text, "teh")
        vale_hits = parse_vale_json(
            json.dumps(
                {
                    "prose.txt": [
                        {
                            "Line": 1,
                            "Span": [1, 3],
                            "Match": "teh",
                            "Message": "Bad",
                            "Check": "Vale.Spelling",
                            "Link": "https://example.org",
                            "Action": {"Name": "replace", "Params": ["the"]},
                        }
                    ],
                    "bad": "ignored",
                }
            ),
            "teh",
        )
        self.assertEqual(vale_hits[0].details, {"link": "https://example.org"})
        for bad_vale in ("", "{broken", "[]"):
            with self.assertRaises(PreparationError):
                parse_vale_json(bad_vale, "hi")
        _, segs = prepare_hunspell_stdin("foo bar\n")
        self.assertEqual(_resolve_hunspell_col("foo bar", 7, "bar"), 4)
        self.assertEqual(_resolve_hunspell_col("foo bar", 99, "bar"), 98)
        hun_hits = parse_hunspell_output(
            "@(#) Hunspell\n# bar 5\n# foo 1\n& foo 1 1: for\n\n\n# ignored 1\n",
            "foo bar\n",
            segs,
            accept_words=frozenset({"foo"}),
        )
        self.assertEqual([h.matched_text for h in hun_hits], ["bar"])

    def test_extra_adapters_and_postprocess_edge_paths(self) -> None:
        self.assertEqual(parse_proselint_json("  ", "hi"), [])
        for bad_pl in ("{bad", "[]", '{"other": 1}'):
            with self.assertRaises(PreparationError):
                parse_proselint_json(bad_pl, "hi")
        modern = parse_proselint_json(
            json.dumps(
                {
                    "result": {
                        "ignored": "bad",
                        "prose.txt": {
                            "diagnostics": [
                                {
                                    "check_path": "a.b",
                                    "message": "M1",
                                    "span": [0, 3],
                                    "replacements": "fix",
                                },
                                {
                                    "check_path": "a.c",
                                    "message": "M2",
                                    "pos": [1, 1],
                                    "span": [0, 99],
                                },
                            ]
                        },
                    }
                }
            ),
            "abc",
        )
        self.assertEqual(modern[0].matched_text, "abc")
        self.assertIsNone(modern[1].matched_text)
        self.assertEqual(len(_group_gnu_records("p.txt:1: a\np.txt:2: b")), 2)
        dict_hits = parse_diction_output(
            "p.txt:1: plain sentence\np.txt:1: [missing phrase]\np.txt:1: [   ]\n",
            "unrelated text",
        )
        self.assertEqual(len(dict_hits), 2)
        self.assertIn("Flagged phrase", dict_hits[0].message)
        self.assertEqual(
            filter_proselint_disabled_hits([ProseHit(0, "m", None, rule_id=None)], ("a",))[
                0
            ].message,
            "m",
        )
        tiered = [
            ProseHit(0, "style", None, rule_id="StyleRule"),
            ProseHit(5, "gram", None, rule_id="Gram", details={"harper_kind": "Grammar"}),
            ProseHit(10, "typo", None, rule_id="typo", matched_text="teh"),
        ]
        chosen, hidden = select_bounded_hits(tiered, 2)
        self.assertEqual(hidden, 1)
        self.assertEqual({h.rule_id for h in chosen}, {"typo", "Gram"})

    def test_prose_lint_readability_and_runner_edge_paths(self) -> None:
        self.assertEqual(effective_local_prose_linters(None, None), ())
        self.assertTrue(style_supported_for_language("de-DE"))
        self.assertFalse(style_supported_for_language("fr-FR"))
        self.assertIn("12 words", _format_concise_readability({"words": 12, "ari": 9.1}))
        self.assertIn("no readability", _format_concise_readability({}))
        inc = _warning_notes("style.prose_typos", "vale", ("warn",), "main.tex", incomplete=True)
        self.assertEqual(inc[0].status, "inconclusive")

        class _LowMemRunner:
            class _Limits:
                max_memory_mb = 64

            class _Budget:
                class _Lease:
                    memory_mb = 32

                current_lease = _Lease()

            limits = _Limits()
            budget = _Budget()

        with self.assertRaises(PreparationError):
            _effective_languagetool_memory_mb(_LowMemRunner(), 512)  # type: ignore[arg-type]

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "proj"
            root.mkdir()
            _sample_project(root)

            def _proselint_script(call: ToolCall) -> Reply:
                if "--version" in call.argv:
                    return Reply(returncode=2, stderr="unknown")
                if "version" in call.argv:
                    return Reply(stdout="0.14.0")
                return Reply(stdout=json.dumps({"data": {"errors": []}}))

            def _harper_script(call: ToolCall) -> Reply:
                if "--only" in call.argv:
                    return Reply(stdout="[]", stderr="Warning: Cannot enable unknown rule FakeRule")
                return Reply(stdout="[]")

            def _style_script(call: ToolCall) -> Reply:
                if "-r" in call.argv or "-N" in call.argv:
                    return Reply(stdout="Kincaid: 10.0\nprose.txt:4: Long.\n")
                return Reply(stdout="")

            runner = FakeCommandRunner(
                {
                    "proselint": _proselint_script,
                    "harper-cli": _harper_script,
                    "hunspell": Reply(returncode=1, stderr="Can't open affix or dictionary"),
                    "diction": Reply(stdout=""),
                    "style": _style_script,
                }
            )
            self.assertEqual(
                asyncio.run(lint_prose_with_tools(root, "main.tex", Path(tmp) / "w0", runner)),
                [],
            )
            from types import SimpleNamespace

            with patch(
                "latexprep.checks.style.prose_lint.reuse_or_analyse",
                return_value=SimpleNamespace(expanded=None),
            ):
                self.assertEqual(
                    asyncio.run(
                        lint_prose_with_tools(
                            root,
                            "main.tex",
                            Path(tmp) / "w1",
                            runner,
                            prose_options=ProseCheckOptions(linters=("typos",)),
                        )
                    ),
                    [],
                )
                self.assertEqual(
                    asyncio.run(
                        check_prose_readability(
                            root,
                            "main.tex",
                            Path(tmp) / "w4",
                            runner,
                            prose_options=ProseCheckOptions(check_readability=True),
                        )
                    ),
                    [],
                )
            opts = ProseCheckOptions(
                linters=("proselint", "harper-cli", "hunspell", "diction"),
                harper_enable_rules=("FakeRule",),
                diction_beginner=True,
                style_max_ari=12.0,
                style_report_nominalizations=True,
                style_report_metrics=True,
            )
            findings = asyncio.run(
                lint_prose_with_tools(
                    root, "main.tex", Path(tmp) / "w2", runner, prose_options=opts
                )
            )
            self.assertTrue(any("Hunspell dictionary not found" in f.message for f in findings))
            self.assertTrue(any("unknown rule FakeRule" in f.message for f in findings))
            self.assertEqual(
                asyncio.run(check_prose_readability(root, "main.tex", Path(tmp) / "w3", runner)),
                [],
            )
            r_findings = asyncio.run(
                check_prose_readability(
                    root, "main.tex", Path(tmp) / "w5", runner, prose_options=opts
                )
            )
            self.assertTrue(
                any(f.details.get("readability_alert") == "high_ari" for f in r_findings)
            )

    def test_readability_clean_error_lt_cli_and_hit_cap_overflow(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "proj"
            root.mkdir()
            _sample_project(root)
            clean_style = FakeCommandRunner({"style": Reply(stdout="")})
            no_metric_opts = ProseCheckOptions(check_readability=True, style_report_metrics=False)
            clean_res = asyncio.run(
                check_prose_readability(
                    root, "main.tex", Path(tmp) / "w6", clean_style, prose_options=no_metric_opts
                )
            )
            self.assertEqual(clean_res[0].status, "passed")
            bad_style = FakeCommandRunner({"style": Reply(returncode=2, stderr="boom")})
            err_res = asyncio.run(
                check_prose_readability(
                    root, "main.tex", Path(tmp) / "w7", bad_style, prose_options=no_metric_opts
                )
            )
            self.assertEqual(err_res[0].status, "inconclusive")

            lt_runner = FakeCommandRunner(
                {
                    "languagetool": Reply(
                        stdout=json.dumps(
                            {
                                "matches": [
                                    {
                                        "offset": 0,
                                        "length": 8,
                                        "message": "Spelling mistake",
                                        "rule": {
                                            "id": "MORFOLOGIK_RULE_EN_US",
                                            "issueType": "misspelling",
                                        },
                                    },
                                    {
                                        "offset": 9,
                                        "length": 3,
                                        "message": "Detailed message",
                                        "shortMessage": "Short",
                                        "rule": {"id": "STYLE_1"},
                                    },
                                    {
                                        "offset": 13,
                                        "length": 3,
                                        "message": "Plain note",
                                        "rule": {"id": "STYLE_2"},
                                    },
                                ]
                            }
                        )
                    )
                }
            )
            with patch(
                "latexprep.checks.style._prose_extra_adapters.resolve_jvm_jar_tool",
                side_effect=ToolUnavailableError("languagetool", "not found"),
            ):
                lt_res = asyncio.run(
                    run_languagetool_cli(
                        Path(tmp) / "lt",
                        lt_runner,
                        "ablation foo bar",
                        ProseCheckOptions(),
                        ("ablation",),
                    )
                )
            self.assertEqual([h.rule_id for h in lt_res.hits], ["STYLE_1", "STYLE_2"])
            self.assertEqual(lt_res.hits[0].suggestion, "Detailed message")
            self.assertIsNone(lt_res.hits[1].suggestion)

            from latexprep.tex.analysed_source import reuse_or_analyse

            doc = reuse_or_analyse(root, "main.tex", None).expanded
            assert doc is not None
            many = [ProseHit(0, f"m{i}", None, rule_id=f"r{i}") for i in range(60)]
            capped = _hits_to_findings(
                doc, "style.prose_typos", "vale", many, clean_message="clean"
            )
            self.assertTrue(any("not_listed" in f.details for f in capped))

    def test_review_regressions_parsers_gating_and_placeholders(self) -> None:
        from latexprep.checks.style._prose_adapters import (
            parse_hunspell_output,
            parse_typos_json,
            prepare_hunspell_stdin,
        )
        from latexprep.checks.style._prose_extra_adapters import (
            parse_diction_output,
            parse_proselint_json,
        )
        from latexprep.checks.style._prose_postprocess import (
            filter_placeholder_hits,
            select_bounded_hits,
            unsupported_language_reason,
        )

        # 1. Preset Vale styles skip on non-English; custom styles run.
        self.assertIsNotNone(
            unsupported_language_reason("vale", "de-DE", vale_styles=("Vale", "FledgeAcademic"))
        )
        self.assertIsNone(
            unsupported_language_reason(
                "vale", "de-DE", vale_styles=("Vale", "FledgeAcademic", "GermanStyle")
            )
        )

        # 2. Adjacent-placeholder hits ("X X") are dropped while real-prose hits survive.
        adj_prose = "See  X   X  real"
        adj_hits = [
            ProseHit(5, "Repeated X", None, length=5),
            ProseHit(12, "Real word", None, length=4),
        ]
        filtered = filter_placeholder_hits(adj_hits, ((4, 7), (8, 11)), prose=adj_prose)
        self.assertEqual([h.message for h in filtered], ["Real word"])

        # 3. Harper kind="Typo" ranks in tier 0 ahead of grammar hits.
        grammar = [
            ProseHit(i, f"g{i}", None, rule_id=f"G{i}", details={"harper_kind": "Grammar"})
            for i in range(5)
        ]
        typo_hit = ProseHit(99, "teh", None, rule_id="The", details={"harper_kind": "Typo"})
        selected, _ = select_bounded_hits([*grammar, typo_hit], 1)
        self.assertEqual(selected[0].rule_id, "The")

        # 4. U+2028 line separator consistency for typos and modern proselint.
        u_prose = "One\u2028two teh.\n"
        typos_out = json.dumps(
            {
                "type": "typo",
                "line_num": 1,
                "byte_offset": 10,
                "typo": "teh",
                "corrections": ["the"],
            }
        )
        t_hits = parse_typos_json(typos_out, u_prose)
        self.assertEqual(t_hits[0].offset, u_prose.index("teh"))
        p_prose = "One\u2028two Wait... maybe.\n"
        proselint_out = json.dumps(
            {
                "result": {
                    "prose.txt": {
                        "diagnostics": [
                            {
                                "check_path": "typography.symbols.ellipsis",
                                "message": "ellipsis",
                                "pos": [2, 9],
                                "span": [13, 16],
                            }
                        ]
                    }
                }
            }
        )
        p_hits = parse_proselint_json(proselint_out, p_prose)
        self.assertEqual(p_hits[0].offset, p_prose.index("..."))
        self.assertEqual(p_hits[0].matched_text, "...")

        # 5. Hunspell exact reject_words beats title-case accept_words.
        h_prose = "Superlative word.\n"
        _, segs = prepare_hunspell_stdin(h_prose)
        h_out = "@(#) International Ispell\n& Superlative 1 0: Super\n# Superlative 0\n\n"
        h_hits = parse_hunspell_output(
            h_out,
            h_prose,
            segs,
            accept_words=frozenset({"superlative"}),
            reject_words=frozenset({"Superlative"}),
        )
        self.assertEqual(len(h_hits), 2)

        # 6. GNU diction maps physical source offsets across ligatures and leading '#'.
        d_prose = "The o\ufb03ce exists in order to test.\n# in order to check.\n"
        d_out = (
            "prose.txt:1: The office exists [in order to -> to] test.\n\n"
            "prose.txt:2: # [in order to -> to] check.\n"
        )
        d_hits = parse_diction_output(d_out, d_prose)
        self.assertEqual(
            d_prose[d_hits[0].offset : d_hits[0].offset + d_hits[0].length], "in order to"
        )
        self.assertEqual(
            d_prose[d_hits[1].offset : d_hits[1].offset + d_hits[1].length], "in order to"
        )

    def test_review_regressions_proselint_child_harper_partial_readability_and_vale_de(
        self,
    ) -> None:
        from latexprep.checks.style._prose_adapters import run_harper
        from latexprep.checks.style._prose_extra_adapters import run_proselint

        p_prose = "Wait... maybe.\n"
        proselint_out = json.dumps(
            {
                "result": {
                    "prose.txt": {
                        "diagnostics": [
                            {
                                "check_path": "typography.symbols.ellipsis",
                                "message": "ellipsis",
                                "pos": [1, 5],
                                "span": [5, 8],
                            }
                        ]
                    }
                }
            }
        )
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "proj"
            root.mkdir()
            _sample_project(root)
            (root / ".proselintrc.json").write_text(
                json.dumps({"checks": {"typography.symbols.ellipsis": True}}), encoding="utf-8"
            )
            pl_runner = FakeCommandRunner(
                {
                    "proselint": lambda c: (
                        Reply(stdout="0.16.0")
                        if "--version" in c.argv
                        else Reply(stdout=proselint_out)
                    )
                }
            )
            pl_res = asyncio.run(
                run_proselint(
                    root,
                    Path(tmp) / "pl",
                    pl_runner,
                    p_prose,
                    ProseCheckOptions(proselint_disabled_checks=("typography",)),
                )
            )
            self.assertEqual(len(pl_res.hits), 1)

            no_sent_runner = FakeCommandRunner({"style": Reply(stdout="No sentences found.\n")})
            no_sent_res = asyncio.run(
                check_prose_readability(
                    root,
                    "main.tex",
                    Path(tmp) / "style_empty",
                    no_sent_runner,
                    prose_options=ProseCheckOptions(
                        style_max_avg_sentence_words=10.0,
                        style_report_metrics=False,
                    ),
                )
            )
            self.assertEqual(no_sent_res[0].status, "inconclusive")
            self.assertTrue(no_sent_res[0].incomplete)

            primary_json = json.dumps(
                [
                    {
                        "lints": [
                            {
                                "line": 1,
                                "column": 1,
                                "rule": "The",
                                "kind": "Typo",
                                "message": "Typo",
                                "matched_text": "teh",
                            }
                        ]
                    }
                ]
            )
            harper_runner = FakeCommandRunner(
                {
                    "harper-cli": lambda c: (
                        Reply(returncode=2, stderr="second pass boom")
                        if "--only" in c.argv
                        else Reply(stdout=primary_json)
                    )
                }
            )
            h_res = asyncio.run(
                run_harper(
                    Path(tmp) / "harper_partial",
                    harper_runner,
                    "teh word.\n",
                    ProseCheckOptions(harper_enable_rules=("AvoidContractions",)),
                    (),
                )
            )
            self.assertEqual(len(h_res.hits), 1)
            self.assertTrue(h_res.incomplete)
            self.assertTrue(any("Opt-in Harper" in w for w in h_res.warnings))

            # Project .vale.ini custom German style runs even when options.vale_styles is default.
            (root / "styles" / "German").mkdir(parents=True)
            (root / "styles" / "German" / "Rule.yml").write_text(
                "extends: existence\nmessage: m\ntokens:\n  - test\n", encoding="utf-8"
            )
            (root / ".vale.ini").write_text(
                "StylesPath = styles\n[*.txt]\nBasedOnStyles = German\n", encoding="utf-8"
            )
            vale_runner = FakeCommandRunner({"vale": Reply(stdout="{}")})
            de_findings = asyncio.run(
                lint_prose_with_tools(
                    root,
                    "main.tex",
                    Path(tmp) / "vale_de",
                    vale_runner,
                    prose_options=ProseCheckOptions(linters=("vale",), language="de-DE"),
                )
            )
            self.assertEqual(de_findings[0].status, "passed")


class JvmLauncherTests(unittest.TestCase):
    """Unit tests for safe Homebrew/system JVM launcher resolution."""

    def test_wrapper_parsing_cellar_receipt_and_jar_resolution(self) -> None:
        from latexprep.runtime.jvm_launcher import (
            _clean_absolute_wrapper_path,
            _read_wrapper_text,
            resolve_jvm_jar_tool,
        )

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            self.assertEqual(_read_wrapper_text(base / "missing"), "")
            nul_file = base / "nul.sh"
            nul_file.write_bytes(b"\x00abc")
            self.assertEqual(_read_wrapper_text(nul_file), "")
            self.assertIsNone(_clean_absolute_wrapper_path("relative/path"))
            self.assertIsNone(_clean_absolute_wrapper_path("/tmp/$(evil)"))
            self.assertEqual(_clean_absolute_wrapper_path("/opt/jdk"), Path("/opt/jdk"))

            # Homebrew Cellar layout with receipt -> openjdk bin/java and wrapper -jar.
            pkg = base / "Cellar" / "languagetool" / "6.6"
            wrapper = pkg / "bin" / "languagetool"
            jar = pkg / "libexec" / "languagetool-commandline.jar"
            java = base / "opt" / "openjdk@21" / "bin" / "java"
            for p in (wrapper, jar, java):
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text("x", encoding="utf-8")
            (pkg / "INSTALL_RECEIPT.json").write_text(
                json.dumps({"runtime_dependencies": ["bad", {"full_name": "homebrew/openjdk@21"}]}),
                encoding="utf-8",
            )
            wrapper.write_text(f'#!/bin/sh\nexec java -jar "{jar}" "$@"\n', encoding="utf-8")
            self.assertEqual(_cellar_java_from_receipt(wrapper), java.resolve())
            self.assertEqual(
                _resolve_jar_for_wrapper(wrapper, _read_wrapper_text(wrapper), jar.name),
                jar.resolve(),
            )
            self.assertEqual(
                _resolve_jar_for_wrapper(wrapper, "#!/bin/sh\n", jar.name), jar.resolve()
            )
            java_home = base / "custom_jdk"
            java_home_bin = java_home / "bin" / "java"
            java_home_bin.parent.mkdir(parents=True)
            java_home_bin.write_text("x", encoding="utf-8")
            self.assertEqual(
                _resolve_java_for_wrapper(wrapper, f'JAVA_HOME="{java_home}"\n'),
                java_home_bin.resolve(),
            )
            with patch("latexprep.runtime.jvm_launcher.tool_path", return_value=wrapper):
                spec = resolve_jvm_jar_tool("languagetool", jar.name)
            assert spec is not None
            self.assertEqual(spec.java_executable, java.resolve())
            self.assertEqual(spec.jar_path, jar.resolve())
            plain = pkg / "bin" / "plain"
            plain.write_text("#!/bin/sh\n", encoding="utf-8")
            with patch("latexprep.runtime.jvm_launcher.tool_path", return_value=plain):
                self.assertIsNone(resolve_jvm_jar_tool("languagetool", "other.jar"))

    def test_verapdf_jvm_classpath_and_main_class_resolution(self) -> None:
        from latexprep.runtime.jvm_launcher import resolve_verapdf_jvm

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            pkg = base / "Cellar" / "verapdf" / "1.26"
            wrapper = pkg / "bin" / "verapdf"
            libexec = pkg / "libexec"
            inner = libexec / "verapdf"
            jar = libexec / "bin" / "greenfield-apps.jar"
            etc = libexec / "etc"
            java = base / "opt" / "openjdk" / "bin" / "java"
            for p in (wrapper, inner, jar, java):
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text("x", encoding="utf-8")
            etc.mkdir(parents=True, exist_ok=True)
            (pkg / "INSTALL_RECEIPT.json").write_text(
                json.dumps({"runtime_dependencies": [{"full_name": "openjdk"}]}),
                encoding="utf-8",
            )
            wrapper.write_text(f'#!/bin/sh\nexec "{inner}" "$@"\n', encoding="utf-8")
            inner.write_text("org.verapdf.apps.GreenfieldCliWrapper\n", encoding="utf-8")
            with patch("latexprep.runtime.jvm_launcher.tool_path", return_value=wrapper):
                spec = resolve_verapdf_jvm()
            assert spec is not None
            self.assertEqual(spec.main_class, "org.verapdf.apps.GreenfieldCliWrapper")
            self.assertIn(etc.resolve(), spec.classpath_entries)
            self.assertIn(jar.resolve(), spec.classpath_entries)
            etc.rmdir()
            with patch("latexprep.runtime.jvm_launcher.tool_path", return_value=wrapper):
                spec_no_etc = resolve_verapdf_jvm()
            assert spec_no_etc is not None
            self.assertEqual(spec_no_etc.classpath_entries, (jar.resolve(),))
