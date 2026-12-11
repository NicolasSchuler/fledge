"""Review decisions in the preparation workflow: what may be accepted, and what may not."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from latexprep.core.findings import Finding
from latexprep.core.settings import Settings
from latexprep.workflow.job_context import JobCommand, JobRequest
from latexprep.workflow.job_runner import run_job
from latexprep.workflow.review_policy import (
    BASELINE_VERSUS_PREPARED_STAGE,
    ReportingOptions,
    ReviewRule,
)
from tests.support import controlled_backends, minimal_project, passed_comparison, passed_inspection


class WorkflowReviewTests(unittest.IsolatedAsyncioTestCase):
    """Accepted exceptions in ``prepare`` jobs with controlled PDF backends.

    An accepted failure stays visible and marks the outcome, a baseline difference is accepted
    at the stage the workflow records, and an archive mismatch cannot be waived.
    """

    async def asyncSetUp(self):
        """Write a minimal project to ``input`` in a temporary directory removed after the test.

        ``self.base`` is the temporary directory and ``self.source`` the project in it.
        """
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.base = Path(self.temporary.name)
        self.source = self.base / "input"
        minimal_project(self.source)

    async def test_reviewed_page_policy_keeps_failure_visible_and_marks_output(self):
        settings = Settings(
            reporting=ReportingOptions(
                accepted_exceptions=(ReviewRule("PDF001", "Approved extra page"),)
            )
        )
        failure = Finding("pdf.page_limit", "Too many pages", severity="error")
        backends = controlled_backends(inspect_pdf=[*passed_inspection(), failure])
        result = await run_job(
            JobRequest(JobCommand.PREPARE, self.source, settings, self.base / "out"),
            backends=backends,
        )
        self.assertEqual(result.outcome, "accepted_exceptions", result.to_dict())
        findings = [item for item in result.findings if item.code == "PDF001"]
        self.assertTrue(findings)
        self.assertTrue(
            all(item.status == "failed" and item.details.get("review") for item in findings)
        )
        saved = json.loads((self.base / "out/report.json").read_text())
        self.assertEqual(saved["outcome"], "accepted_exceptions")

    async def test_baseline_difference_is_accepted_at_the_stage_the_workflow_records(self):
        # The flat layout rebuilds the prepared sources; with unchanged sources and the
        # preserved layout the baseline PDF stands in and is not compared with itself.
        settings = Settings(
            layout="flat",
            reporting=ReportingOptions(
                accepted_exceptions=(
                    ReviewRule(
                        "CMP003", "Intended new appearance", stage=BASELINE_VERSUS_PREPARED_STAGE
                    ),
                )
            ),
        )
        changed = Finding("compare.rendering", "Pixels differ", severity="error")

        async def compare(_left, _right, work, *_args, **_options):
            return [
                changed if work.name == "compare-prepared" and item.rule == changed.rule else item
                for item in passed_comparison()
            ]

        backends = controlled_backends(compare_pdfs=compare)
        result = await run_job(
            JobRequest(JobCommand.PREPARE, self.source, settings, self.base / "out"),
            backends=backends,
        )
        stages = {
            item.details.get("stage")
            for item in result.findings
            if item.code == "CMP003" and item.status == "failed"
        }
        self.assertEqual(stages, {BASELINE_VERSUS_PREPARED_STAGE})
        self.assertEqual(result.outcome, "accepted_exceptions", result.to_dict())

    async def test_archive_mismatch_cannot_be_waived(self):
        settings = Settings(
            reporting=ReportingOptions(
                accepted_exceptions=(
                    ReviewRule(
                        "CMP003", "Intended new appearance", stage=BASELINE_VERSUS_PREPARED_STAGE
                    ),
                )
            )
        )
        changed = Finding("compare.rendering", "Pixels differ", severity="error")
        backends = controlled_backends(compare_pdfs=[changed])
        result = await run_job(
            JobRequest(JobCommand.PREPARE, self.source, settings, self.base / "out"),
            backends=backends,
        )
        self.assertEqual(result.outcome, "blocked")
        self.assertFalse((self.base / "out").exists())
        self.assertTrue(
            any(
                item.details.get("stage") == "prepared versus archive rebuild"
                and item.status == "failed"
                for item in result.findings
            )
        )


if __name__ == "__main__":
    unittest.main()
