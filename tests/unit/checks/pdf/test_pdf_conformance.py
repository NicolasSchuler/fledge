"""Unit tests for optional external tool adapters and PDF print/conformance rules."""

from __future__ import annotations

import asyncio
import json
import tempfile
import unittest
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, NoReturn, cast
from unittest.mock import patch

from latexprep.checks.bibliography.biber_datamodel import (
    check_biber_datamodel,
    parse_biber_datamodel_output,
)
from latexprep.checks.manuscript.word_count import (
    check_manuscript_word_count,
    parse_texcount_brief,
)
from latexprep.checks.pdf._print_and_conformance import measure_verapdf_conformance
from latexprep.checks.pdf.measurements import measure_pdf_policies
from latexprep.checks.pdf.tools import PdfToolSession
from latexprep.checks.style.prose_lint import lint_prose_with_tool
from latexprep.core.errors import ToolUnavailableError
from latexprep.core.options.bibliography_options import BibliographyOptions
from latexprep.core.options.manuscript_check_options import ManuscriptCheckOptions
from latexprep.core.options.pdf_check_options import PdfCheckOptions
from latexprep.core.resource_budget import ResourceBudget
from latexprep.core.rules.pdf_rule_names import PdfRule
from latexprep.core.settings import Settings
from latexprep.runtime.command_runner import CommandResult, CommandRunner
from latexprep.runtime.jvm_launcher import JVM_OPEN_FILES, JvmClasspathToolSpec
from latexprep.runtime.runner import ToolRunner
from latexprep.runtime.sandbox import SeatbeltSandbox
from latexprep.runtime.toolchain import Toolchain
from latexprep.workflow.job_context import DocumentBackends, JobCommand, JobContext, JobRequest
from latexprep.workflow.optional_tool_tasks import optional_tool_tasks
from latexprep.workflow.scheduler import Scheduler
from tests.fakes import FakeCommandRunner, Reply, ToolCall
from tests.pdf_fakes import DetailRunner, object_json, trace_xml
from tests.support import AsyncProjectTestCase


@dataclass(slots=True)
class _WrappedRunner:
    """Forward the runner interface without taking ownership of its prepared tools."""

    inner: CommandRunner

    def __getattr__(self, name: str) -> Any:
        return getattr(self.inner, name)


class WrappedLaunchTests(AsyncProjectTestCase):
    """Launch policy belongs to the underlying runner, including through a decorator."""

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.enterContext(
            patch("latexprep.runtime.toolchain.shutil.which", side_effect=AssertionError)
        )
        self.source = self.root / "source"
        self.write("source/main.tex", "\\documentclass{article}\\bibliography{refs}")
        self.write("source/refs.bib", "@misc{demo,title={A}}")
        self.write("paper.pdf", b"%PDF-1.7\n%%EOF\n")
        self.installed = self.root / "installed-biber"
        self.installed.write_bytes(b"fixture executable")
        self.runner = ToolRunner(
            sandbox=SeatbeltSandbox(),
            toolchain=Toolchain(frozenset(), frozenset(), {"biber": self.installed}),
        )
        self.wrapped = cast(CommandRunner, _WrappedRunner(self.runner))

    async def test_wrapped_and_direct_biber_use_one_sealed_copy(self) -> None:
        scripted = FakeCommandRunner()
        with patch.object(self.runner, "run", scripted.run):
            first = await check_biber_datamodel(
                self.source, "main.tex", self.root / "one", self.wrapped
            )
            self.assertEqual(first[0].status, "passed")
            self.assertEqual(scripted.probes, ["biber"])
            sealed = self.runner.toolchain.resolve("biber")
            self.assertNotEqual(sealed, self.installed)
            self.assertFalse(sealed.stat().st_mode & 0o222)
            second = await check_biber_datamodel(
                self.source, "main.tex", self.root / "two", self.runner
            )
        self.assertEqual(second[0].status, "passed")
        self.assertEqual(scripted.probes, ["biber"])
        self.assertEqual([argv[0] for argv in scripted.commands], [str(sealed), str(sealed)])
        (grant,) = self.runner._matching_sealed_executables(scripted.commands[0])
        self.assertEqual(grant.executable, sealed)
        self.assertFalse(grant.allow_workspace_payload)

    async def test_wrapped_biber_cannot_fall_back_after_a_preparation_failure(self) -> None:
        self.installed.write_bytes(b"bad")
        scripted = FakeCommandRunner()
        with patch.object(self.runner, "run", scripted.run):
            findings = await check_biber_datamodel(
                self.source, "main.tex", self.root / "work", self.wrapped
            )
        self.assertEqual(findings[0].status, "inconclusive")
        self.assertEqual(scripted.calls, [])

    async def test_wrapped_and_direct_verapdf_keep_the_same_jvm_limits_and_grants(self) -> None:
        spec = JvmClasspathToolSpec(
            "verapdf",
            Path("/fixture/java"),
            Path("/fixture"),
            (Path("/fixture/cli.jar"),),
            "org.verapdf.apps.GreenfieldCliWrapper",
        )
        session = await PdfToolSession.open(
            self.root / "session", {"document": self.root / "paper.pdf"}, self.wrapped, None
        )
        options = PdfCheckOptions(verapdf_profile="ua2")
        rules = {PdfRule.VERAPDF_CONFORMANCE}
        output = '{"report":{"jobs":[{"validationResult":[{"compliant":true}]}]}}'
        result = CommandResult(0, output, "", resolved_command=[str(spec.java_executable)])
        with (
            patch("latexprep.runtime.jvm_launcher.resolve_verapdf_jvm", return_value=spec),
            patch.object(self.runner, "run", return_value=result) as run,
        ):
            wrapped = await measure_verapdf_conformance(session, 1, options, rules)
            self.assertEqual(wrapped[0].status, "passed")
            self.assertEqual(run.await_args_list[0].args[0][0], str(spec.java_executable))
            direct = await measure_verapdf_conformance(
                replace(session, runner=self.runner), 1, options, rules
            )
        self.assertEqual(wrapped, direct)
        first, second = run.await_args_list
        self.assertEqual(first, second)
        self.assertTrue(first.kwargs["options"].jvm_mode)
        self.assertEqual(first.kwargs["options"].open_files, JVM_OPEN_FILES)
        self.assertEqual(first.kwargs["readonly_inputs"], (session.inputs["document"],))

    async def test_scripted_commands_need_no_host_discovery(self) -> None:
        output = '{"report":{"jobs":[{"validationResult":[{"compliant":true}]}]}}'
        scripted = FakeCommandRunner(replies={"verapdf": output})
        wrapped = cast(CommandRunner, _WrappedRunner(scripted))
        await check_biber_datamodel(self.source, "main.tex", self.root / "work", wrapped)
        session = await PdfToolSession.open(
            self.root / "session", {"document": self.root / "paper.pdf"}, wrapped, None
        )
        await measure_verapdf_conformance(
            session, 1, PdfCheckOptions(verapdf_profile="ua2"), {PdfRule.VERAPDF_CONFORMANCE}
        )
        self.assertEqual([call.tool for call in scripted.calls], ["biber", "verapdf"])


def _raise_missing(tool: str) -> NoReturn:
    raise ToolUnavailableError(f"{tool} not installed", tool=tool)


def _texcount_reply(words: int):
    def _reply(call: ToolCall) -> Reply:
        tmpl = next(arg for arg in call.argv if arg.startswith("-template="))
        token = tmpl.split("=", 1)[1].split("|", 1)[0]
        return Reply(stdout=f"{token}|{words}|{words}|0|0|1|0|0|0|0\n")

    return _reply


class _ConformanceDetailRunner(DetailRunner):
    """DetailRunner that also answers ``verapdf`` and ``gs`` commands."""

    def __init__(
        self,
        *,
        verapdf: Reply | None = None,
        verapdf_missing: bool = False,
        gs: Reply | None = None,
        gs_missing: bool = False,
        objects: str | None = None,
        trace: str | None = None,
    ) -> None:
        super().__init__(
            objects=objects if objects is not None else object_json(),
            trace=trace if trace is not None else trace_xml(),
        )
        self._verapdf = verapdf
        self._verapdf_missing = verapdf_missing
        self._gs = gs
        self._gs_missing = gs_missing

    def respond(self, call: ToolCall) -> Reply:
        if call.tool == "verapdf":
            if self._verapdf_missing:
                _raise_missing("verapdf")
            return self._verapdf or Reply()
        if call.tool == "gs":
            if self._gs_missing:
                _raise_missing("gs")
            return self._gs or Reply()
        return super().respond(call)


def _pdf_runner(
    *,
    verapdf: Reply | None = None,
    verapdf_missing: bool = False,
    gs: Reply | None = None,
    gs_missing: bool = False,
    objects: str | None = None,
    trace: str | None = None,
) -> DetailRunner:
    return _ConformanceDetailRunner(
        verapdf=verapdf,
        verapdf_missing=verapdf_missing,
        gs=gs,
        gs_missing=gs_missing,
        objects=objects,
        trace=trace,
    )


class PdfConformanceAndToolAdapterTests(unittest.TestCase):
    """Tests for PDF406, PDF227-PDF230, BIB119, MAN023, and STY402."""

    def test_verapdf_ghostscript_rich_black_and_overprint(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pdf = root / "paper.pdf"
            pdf.write_bytes(b"%PDF-1.7\n%%EOF\n")
            budget = ResourceBudget(2, 1024)

            # 1. Clean pass for all 5 PDF rules (PDF406, PDF227, PDF228, PDF229, PDF230).
            verapdf_ok = json.dumps(
                {
                    "report": {
                        "jobs": [
                            {
                                "validationResult": [
                                    {
                                        "compliant": True,
                                        "statement": "PDF file is compliant",
                                        "details": {"ruleSummaries": []},
                                    }
                                ]
                            }
                        ]
                    }
                }
            )
            gs_ok = " 0.00000  0.00000  0.00000 12.50000 CMYK OK\n"
            clean_trace = (
                '<?xml version="1.0"?><document><page number="1">'
                '<fill_text colorspace="DeviceCMYK" color="0 0 0 1" transform="1 0 0 1 0 0"/>'
                "</page></document>"
            )
            options = PdfCheckOptions(
                verapdf_profile="ua2",
                max_ink_coverage_pct=300.0,
                report_color_pages=True,
                forbid_rich_black_text=True,
                forbid_white_overprint=True,
            )
            runner = _pdf_runner(
                verapdf=Reply(stdout=verapdf_ok),
                gs=Reply(stdout=gs_ok),
                objects=object_json(),
                trace=clean_trace,
            )
            findings = asyncio.run(
                measure_pdf_policies(pdf, root / "w1", runner, options=options, budget=budget)
            )
            by_rule = {item.rule: item for item in findings}
            for rule in (
                PdfRule.VERAPDF_CONFORMANCE,
                PdfRule.INK_COVERAGE,
                PdfRule.COLOR_PAGES,
                PdfRule.RICH_BLACK_TEXT,
                PdfRule.WHITE_OVERPRINT,
            ):
                self.assertEqual(by_rule[rule].status, "passed", f"{rule}: {by_rule[rule]}")
            self.assertEqual(by_rule[PdfRule.COLOR_PAGES].details["color_pages"], [])
            self.assertEqual(by_rule[PdfRule.COLOR_PAGES].details["grayscale_pages"], [1])

            # 2. Failure cases for veraPDF, Ghostscript, rich black, and overprint.
            verapdf_fail = json.dumps(
                {
                    "report": {
                        "jobs": [
                            {
                                "validationResult": [
                                    {
                                        "compliant": False,
                                        "statement": "Non-compliant",
                                        "details": {
                                            "ruleSummaries": [
                                                {
                                                    "ruleStatus": "FAILED",
                                                    "clause": "8.2.5.26",
                                                    "testNumber": 1,
                                                    "failedChecks": 2,
                                                    "description": "Figure missing Alt text",
                                                }
                                            ]
                                        },
                                    }
                                ]
                            }
                        ]
                    }
                }
            )
            gs_over = " 90.00000 85.00000 85.00000 80.00000 CMYK OK\n"
            rich_black_trace = (
                '<?xml version="1.0"?><document><page number="1">'
                '<fill_text colorspace="DeviceCMYK" color="0.6 0.5 0.5 0.9" '
                'transform="1 0 0 1 0 0"/>'
                "</page></document>"
            )
            overprint_qpdf = json.dumps(
                {
                    "version": 2,
                    "pages": [{"object": "3 0 R", "pageposfrom1": 1}],
                    "qpdf": [
                        {"jsonversion": 2},
                        {
                            "trailer": {"value": {"/Root": "1 0 R"}},
                            "obj:1 0 R": {"value": {"/Type": "/Catalog", "/Pages": "2 0 R"}},
                            "obj:2 0 R": {"value": {"/Type": "/Pages", "/Kids": ["3 0 R"]}},
                            "obj:3 0 R": {
                                "value": {
                                    "/Type": "/Page",
                                    "/Resources": {"/ExtGState": {"/GS1": "4 0 R"}},
                                }
                            },
                            "obj:4 0 R": {
                                "value": {
                                    "/Type": "/ExtGState",
                                    "/OP": True,
                                    "/op": True,
                                    "/OPM": 1,
                                }
                            },
                        },
                    ],
                }
            )
            fail_runner = _pdf_runner(
                verapdf=Reply(stdout=verapdf_fail, returncode=1),
                gs=Reply(stdout=gs_over),
                objects=overprint_qpdf,
                trace=rich_black_trace,
            )
            fail_findings = asyncio.run(
                measure_pdf_policies(pdf, root / "w2", fail_runner, options=options, budget=budget)
            )
            fail_by_rule = {item.rule: item for item in fail_findings}
            self.assertEqual(fail_by_rule[PdfRule.VERAPDF_CONFORMANCE].status, "failed")
            self.assertEqual(fail_by_rule[PdfRule.INK_COVERAGE].status, "failed")
            self.assertEqual(fail_by_rule[PdfRule.COLOR_PAGES].details["color_pages"], [1])
            self.assertEqual(fail_by_rule[PdfRule.RICH_BLACK_TEXT].status, "failed")
            self.assertEqual(fail_by_rule[PdfRule.WHITE_OVERPRINT].status, "failed")

            # 3. Missing optional tools (verapdf & gs) report inconclusive with missing_tools.
            missing_runner = _pdf_runner(verapdf_missing=True, gs_missing=True)
            missing_findings = asyncio.run(
                measure_pdf_policies(
                    pdf,
                    root / "w3",
                    missing_runner,
                    options=PdfCheckOptions(verapdf_profile="ua2", max_ink_coverage_pct=300.0),
                    budget=budget,
                )
            )
            missing_by_rule = {item.rule: item for item in missing_findings}
            self.assertEqual(missing_by_rule[PdfRule.VERAPDF_CONFORMANCE].status, "inconclusive")
            self.assertEqual(
                missing_by_rule[PdfRule.VERAPDF_CONFORMANCE].details["missing_tools"], ["verapdf"]
            )
            self.assertEqual(missing_by_rule[PdfRule.INK_COVERAGE].status, "inconclusive")
            self.assertEqual(missing_by_rule[PdfRule.INK_COVERAGE].details["missing_tools"], ["gs"])

            # 4. Malformed veraPDF JSON and mismatched gs page count become inconclusive.
            bad_runner = _pdf_runner(
                verapdf=Reply(stdout="{not-json"), gs=Reply(stdout="nothing here\n")
            )
            bad_findings = asyncio.run(
                measure_pdf_policies(
                    pdf,
                    root / "w4",
                    bad_runner,
                    options=PdfCheckOptions(verapdf_profile="2b", max_ink_coverage_pct=300.0),
                    budget=budget,
                )
            )
            bad_by_rule = {item.rule: item for item in bad_findings}
            self.assertEqual(bad_by_rule[PdfRule.VERAPDF_CONFORMANCE].status, "inconclusive")
            self.assertEqual(bad_by_rule[PdfRule.INK_COVERAGE].status, "inconclusive")

    def _assert_prose_linters(self, proj: Path, root: Path, miss_runner: FakeCommandRunner) -> None:
        typos_ndjson = (
            json.dumps(
                {
                    "type": "typo",
                    "path": "prose.txt",
                    "line_num": 3,
                    "byte_offset": 27,
                    "typo": "teh",
                    "corrections": ["the"],
                }
            )
            + "\n"
        )
        typos_runner = FakeCommandRunner(
            replies={"typos": Reply(stdout=typos_ndjson, returncode=2)}
        )
        prose_hits = asyncio.run(
            lint_prose_with_tool(proj, "main.tex", root / "p1", typos_runner, tool="typos")
        )
        self.assertEqual(prose_hits[0].rule, "style.prose_typos")
        self.assertEqual(prose_hits[0].severity, "warning")
        self.assertEqual(prose_hits[0].status, "failed")
        self.assertEqual(prose_hits[0].path, "main.tex")
        self.assertEqual(prose_hits[0].line, 3)

        typos_clean = FakeCommandRunner(replies={"typos": Reply(stdout="")})
        prose_ok = asyncio.run(
            lint_prose_with_tool(proj, "main.tex", root / "p2", typos_clean, tool="typos")
        )
        self.assertEqual(prose_ok[0].status, "passed")

        vale_json = json.dumps(
            {
                "prose.txt": [
                    {"Line": 3, "Span": [28, 31], "Check": "Spelling", "Message": "Typo 'teh'"}
                ]
            }
        )
        vale_runner = FakeCommandRunner(replies={"vale": Reply(stdout=vale_json, returncode=1)})
        vale_hits = asyncio.run(
            lint_prose_with_tool(proj, "main.tex", root / "p3", vale_runner, tool="vale")
        )
        self.assertEqual(vale_hits[0].line, 3)
        self.assertEqual(vale_hits[0].details["tool"], "vale")

        harper_json = json.dumps(
            [
                {
                    "file": "prose.txt",
                    "lint_count": 1,
                    "lints": [
                        {
                            "rule": "Spelling",
                            "line": 3,
                            "column": 28,
                            "message": "Did you mean 'the'?",
                            "suggestions": ["Replace with: the"],
                        }
                    ],
                }
            ]
        )
        harper_runner = FakeCommandRunner(
            replies={"harper-cli": Reply(stdout=harper_json, returncode=1)}
        )
        harper_hits = asyncio.run(
            lint_prose_with_tool(proj, "main.tex", root / "p4", harper_runner, tool="harper-cli")
        )
        self.assertEqual(harper_hits[0].line, 3)
        self.assertEqual(harper_hits[0].details["tool"], "harper-cli")

        prose_miss = asyncio.run(
            lint_prose_with_tool(proj, "main.tex", root / "p5", miss_runner, tool="typos")
        )
        self.assertEqual(prose_miss[0].status, "inconclusive")
        self.assertEqual(prose_miss[0].details["missing_tools"], ["typos"])

    def test_biber_texcount_and_prose_linter_adapters(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            proj = root / "proj"
            proj.mkdir()
            (proj / "main.tex").write_text(
                "\\documentclass{article}\n"
                "\\begin{document}\n"
                "This manuscript contains a teh typo.\n"
                "\\cite{a}\n"
                "\\bibliography{refs}\n"
                "\\end{document}\n",
                encoding="utf-8",
            )
            (proj / "refs.bib").write_text(
                "@article{a, author={Ada}, title={Work}, year={2025}}\n",
                encoding="utf-8",
            )

            ok_runner = FakeCommandRunner(replies={"biber": Reply(stdout="INFO - Done\n")})
            bib_ok = asyncio.run(check_biber_datamodel(proj, "main.tex", root / "b1", ok_runner))
            self.assertEqual(bib_ok[0].status, "passed")

            warn_msg = "WARN - Datamodel: Entry 'a': Missing mandatory field 'journaltitle'\n"
            warn_runner = FakeCommandRunner(replies={"biber": Reply(stderr=warn_msg)})
            bib_fail = asyncio.run(
                check_biber_datamodel(proj, "main.tex", root / "b2", warn_runner)
            )
            self.assertEqual(bib_fail[0].status, "failed")
            self.assertEqual(bib_fail[0].rule, "bibliography.biber_datamodel")
            self.assertEqual(len(parse_biber_datamodel_output("ERROR - Bad date\n")), 1)

            def _missing_tool(call: ToolCall) -> NoReturn:
                _raise_missing(Path(call.tool).name)

            miss_runner = FakeCommandRunner(default=_missing_tool)
            bib_miss = asyncio.run(
                check_biber_datamodel(proj, "main.tex", root / "b3", miss_runner)
            )
            self.assertEqual(bib_miss[0].status, "inconclusive")
            self.assertEqual(bib_miss[0].details["missing_tools"], ["biber"])

            self.assertEqual(parse_texcount_brief("120+10+5 (1/0/0/0) File: main.tex\n"), 120)
            tc_ok_runner = FakeCommandRunner(replies={"texcount": _texcount_reply(500)})
            wc_ok = asyncio.run(
                check_manuscript_word_count(
                    proj,
                    "main.tex",
                    root / "tc1",
                    tc_ok_runner,
                    ManuscriptCheckOptions(manuscript_min_words=100, manuscript_max_words=1000),
                )
            )
            self.assertEqual(wc_ok[0].status, "passed")
            self.assertEqual(wc_ok[0].details["words"], 500)

            wc_fail = asyncio.run(
                check_manuscript_word_count(
                    proj,
                    "main.tex",
                    root / "tc2",
                    tc_ok_runner,
                    ManuscriptCheckOptions(manuscript_max_words=200),
                )
            )
            self.assertEqual(wc_fail[0].status, "failed")
            self.assertEqual(wc_fail[0].rule, "manuscript.word_count")

            wc_miss = asyncio.run(
                check_manuscript_word_count(
                    proj,
                    "main.tex",
                    root / "tc3",
                    miss_runner,
                    ManuscriptCheckOptions(manuscript_max_words=200),
                )
            )
            self.assertEqual(wc_miss[0].status, "inconclusive")
            self.assertEqual(wc_miss[0].details["missing_tools"], ["texcount"])
            # TeXcount errors:N must raise PreparationError instead of returning a partial count.
            from latexprep.core.errors import PreparationError

            with self.assertRaises(PreparationError):
                parse_texcount_brief("\n1: File: main.tex\n(errors:1)\n")
            # Nonzero Biber exit without WARN/ERROR diagnostics must become inconclusive.
            biber_crash = FakeCommandRunner(replies={"biber": Reply(stderr="fatal", returncode=2)})
            crashed = asyncio.run(
                check_biber_datamodel(proj, "main.tex", root / "bcrash", biber_crash)
            )
            self.assertEqual(crashed[0].status, "inconclusive")
            # Invalid Vale JSON and exit 2 must become inconclusive (never clean pass).
            vale_bad = FakeCommandRunner(replies={"vale": Reply(stdout="{bad", returncode=1)})
            vb = asyncio.run(
                lint_prose_with_tool(proj, "main.tex", root / "vb", vale_bad, tool="vale")
            )
            self.assertEqual(vb[0].status, "inconclusive")
            vale_err = FakeCommandRunner(
                replies={"vale": Reply(stderr="no .vale.ini", returncode=2)}
            )
            ve = asyncio.run(
                lint_prose_with_tool(proj, "main.tex", root / "ve", vale_err, tool="vale")
            )
            self.assertEqual(ve[0].status, "inconclusive")
            # Non-ASCII UTF-8 byte_offset from typos maps cleanly to exact character column.
            (proj / "utf8.tex").write_text(
                "\\documentclass{article}\n\\begin{document}\néééééééé teh\n\\end{document}\n",
                encoding="utf-8",
            )
            utf8_typos = json.dumps(
                {
                    "type": "typo",
                    "line_num": 3,
                    "byte_offset": 17,
                    "typo": "teh",
                    "corrections": ["the"],
                }
            )
            utf8_runner = FakeCommandRunner(
                replies={"typos": Reply(stdout=utf8_typos, returncode=2)}
            )
            utf8_hits = asyncio.run(
                lint_prose_with_tool(proj, "utf8.tex", root / "u8", utf8_runner, tool="typos")
            )
            self.assertEqual((utf8_hits[0].status, utf8_hits[0].line), ("failed", 3))
            self._assert_prose_linters(proj, root, miss_runner)

    def test_optional_tool_tasks_schedule_and_run_cleanly(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            proj = root / "proj"
            proj.mkdir()
            (proj / "main.tex").write_text(
                "\\documentclass{article}\n\\begin{document}\nHello world.\n"
                "\\cite{a}\n\\bibliography{refs}\n\\end{document}\n",
                encoding="utf-8",
            )
            (proj / "refs.bib").write_text(
                "@article{a, author={Ada}, title={Work}, year={2025}}\n",
                encoding="utf-8",
            )

            runner = FakeCommandRunner(
                replies={
                    "biber": Reply(stdout="INFO - Done\n"),
                    "texcount": _texcount_reply(10),
                    "typos": Reply(stdout=""),
                }
            )
            settings = Settings(
                bibliography_checks=BibliographyOptions(validate_biber_datamodel=True),
                manuscript_checks=ManuscriptCheckOptions(
                    manuscript_max_words=100,
                    check_prose_typos=True,
                ),
            )
            budget = ResourceBudget(2, 1024)
            work = root / "work"
            work.mkdir()
            context = JobContext(
                JobRequest(JobCommand.INSPECT, proj, settings),
                settings,
                work,
                cast("ToolRunner", runner),
                budget,
                backends=DocumentBackends(),
            )
            tasks = optional_tool_tasks(context, lambda: proj, "main.tex")
            collected: dict[str, str] = {}
            errors: list[str] = []

            def _on_result(res: object) -> None:
                from latexprep.workflow.scheduler import TaskResult

                assert isinstance(res, TaskResult)
                if not res.succeeded:
                    errors.append(f"{res.name}: {res.error}")
                for item in res.value or []:
                    collected[item.rule] = item.status

            scheduler = Scheduler(budget, lambda _msg: None, _on_result)
            asyncio.run(scheduler.execute(tasks))
            self.assertEqual(errors, [])
            self.assertEqual(collected["bibliography.biber_datamodel"], "passed")
            self.assertEqual(collected["manuscript.word_count"], "passed")
            self.assertEqual(collected["style.prose_typos"], "passed")
