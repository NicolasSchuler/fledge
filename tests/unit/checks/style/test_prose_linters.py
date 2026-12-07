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
    check_result_ok,
    parse_hunspell_output,
    prepare_hunspell_stdin,
)
from latexprep.checks.style._prose_extra_adapters import (
    build_languagetool_cli_args,
    normalize_ascii_for_gnu,
    parse_diction_output,
    parse_proselint_json,
    parse_style_metrics,
    run_languagetool_cli,
)
from latexprep.checks.style.prose_lint import (
    check_prose_readability,
    lint_prose_with_tools,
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
