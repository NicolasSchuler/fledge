"""Equivalence checks used by the local preparation benchmark."""

import unittest
from pathlib import Path

from latexprep.core.findings import Finding
from latexprep.core.report import Report
from scripts.benchmark_parallelism import _evidence


class BenchmarkEvidenceTests(unittest.TestCase):
    """Separate variable timing from meaningful differences between preparations."""

    def test_only_duration_is_ignored_in_execution_metadata(self) -> None:
        execution = {
            "duration_seconds": 0.556,
            "backend": "test backend",
            "limits": {"memory_mb": 256},
        }
        report = Report("prepare", tools={"execution": execution, "tex-fmt": {"version": ["1.0"]}})
        expected = _evidence(report, Path.cwd())
        self.assertEqual(execution["duration_seconds"], 0.556)
        execution["duration_seconds"] = 0.553
        self.assertEqual(_evidence(report, Path.cwd()), expected)
        for key, changed in (("backend", "other backend"), ("limits", {"memory_mb": 128})):
            with self.subTest(key=key):
                report.tools["execution"] = {**execution, key: changed}
                self.assertNotEqual(_evidence(report, Path.cwd()), expected)
        report.tools["execution"] = execution
        report.tools["tex-fmt"] = {"version": ["1.1"]}
        self.assertNotEqual(_evidence(report, Path.cwd()), expected)

    def test_findings_and_stage_outcomes_are_compared(self) -> None:
        report = Report("prepare")
        report.stages.append(
            {"name": "baseline", "status": "passed", "elapsed_seconds": 1.0, "queue_seconds": 0.2}
        )
        expected = _evidence(report, Path.cwd())
        report.stages[0]["elapsed_seconds"] = 2.0
        self.assertEqual(_evidence(report, Path.cwd()), expected)
        report.stages[0]["status"] = "failed"
        self.assertNotEqual(_evidence(report, Path.cwd()), expected)
        report.stages[0]["status"] = "passed"
        report.findings.append(Finding("source.link", "Unresolved link"))
        self.assertNotEqual(_evidence(report, Path.cwd()), expected)
