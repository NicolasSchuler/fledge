"""Online request accounting across document jobs, with no network access."""

from __future__ import annotations

from unittest.mock import patch

from latexprep.checks.online.http_wire import Response
from latexprep.core.options.workflow_options import DocumentOptions, WorkflowOptions
from latexprep.core.settings import Settings
from latexprep.workflow import JobCommand, JobRequest, run_job
from tests.online_support import FakeTransport, options, public_resolver
from tests.support import AsyncProjectTestCase, controlled_backends


class OnlineWorkflowTests(AsyncProjectTestCase):
    """Multiple checked documents share the job's request allowance."""

    async def test_one_allowance_across_documents_and_a_fresh_one_on_rerun(self) -> None:
        documents = tuple(DocumentOptions(name, "main.tex", name) for name in ("one", "two"))
        for document in documents:
            self.write_project(
                {
                    "main.tex": (
                        "\\documentclass{article}\n\\begin{document}\n"
                        "\\cite{test}\\bibliography{refs}\n\\end{document}\n"
                    ),
                    "refs.bib": f"@misc{{test,url={{https://example.org/{document.name}}}}}",
                },
                document.name,
            )
        settings = Settings(
            jobs=2,
            workflow=WorkflowOptions(documents=documents),
            online_checks=options(online_reference_links=True, online_max_requests=1),
        )
        request = JobRequest(JobCommand.INSPECT, self.root, settings)
        for run in range(2):
            transport = FakeTransport(Response(200))
            with (
                self.subTest(run=run),
                patch(
                    "latexprep.checks.online.http_session.JobResolver", return_value=public_resolver
                ),
                patch("latexprep.checks.online.http_session.exchange", new=transport),
            ):
                report = await run_job(request, backends=controlled_backends())
                self.assertEqual(len(transport.requests), 1)
                links = [item for item in report.findings if item.rule == "online.reference_link"]
                self.assertEqual({item.document for item in links}, {"one", "two"})
                outcomes = {item.details["outcome"]: item for item in links}
                self.assertEqual(outcomes["available"].status, "passed")
                self.assertEqual(outcomes["request_limit"].status, "inconclusive")
                requests = {
                    item.document: item.details["requests"]
                    for item in report.findings
                    if item.rule == "online.requests"
                }
                self.assertEqual(requests[outcomes["available"].document], 1)
                self.assertEqual(requests[outcomes["request_limit"].document], 0)
