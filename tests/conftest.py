"""Use the results of a complete pytest selection for the rule catalogue check."""

from __future__ import annotations

import unittest
from collections.abc import Generator

import pytest

from tests.rule_evidence import LINKED_TESTS, CatalogueTestCase, evidence_problems
from tests.support import recorded_findings


def pytest_configure(config: pytest.Config) -> None:
    """Give each worker and the coordinating process their own collection of findings."""
    config.pluginmanager.register(_CatalogueEvidence())


class _CatalogueEvidence:
    """Collect findings once per linked test and check their union at the end of the run."""

    def __init__(self) -> None:
        self.linked: dict[str, str] = {}
        self.emitted: dict[str, list[tuple[str, str]]] = {}
        self.skipped: set[str] = set()
        self.clean_cases: list[str] = []
        self.missing_workers: list[str] = []
        self.enforced = False

    def pytest_collection_finish(self, session: pytest.Session) -> None:
        """Leave the standalone replay in place for any partial selection of the links."""
        linked = {}
        catalogues: list[CatalogueTestCase] = []
        for item in session.items:
            if not isinstance(item, pytest.Function) or not isinstance(
                item.instance, unittest.TestCase
            ):
                continue
            case = item.instance
            if isinstance(case, CatalogueTestCase):
                catalogues.append(case)
            elif (identifier := case.id()) in LINKED_TESTS:
                linked[item.nodeid] = identifier
        if catalogues and set(linked.values()) == LINKED_TESTS:
            for catalogue in catalogues:
                catalogue.suite_clean_cases = self.clean_cases
            self.linked = linked
            self.enforced = True

    @pytest.hookimpl(wrapper=True)
    def pytest_runtest_call(self, item: pytest.Item) -> Generator[None]:
        """Record distinct findings, including those built in a test's own worker threads."""
        identifier = self.linked.get(item.nodeid)
        if identifier is None:
            yield
        else:
            with recorded_findings() as seen:
                yield
            # xdist's transport accepts plain strings, not the StrEnum rule names.
            self.emitted[identifier] = sorted({(f"{name}", f"{status}") for name, status in seen})

    def pytest_runtest_logreport(self, report: pytest.TestReport) -> None:
        """Distinguish a skipped test from a worker that lost a result."""
        if report.skipped and report.nodeid in self.linked:
            self.skipped.add(self.linked[report.nodeid])

    @pytest.hookimpl(optionalhook=True)
    def pytest_testnodedown(self, node) -> None:
        """Combine the workers' results on the xdist controller."""
        output = getattr(node, "workeroutput", {})
        if "catalogue" not in output:
            self.missing_workers.append(node.gateway.id)
        elif (evidence := output["catalogue"]) is not None:
            emitted, skipped, clean = evidence
            self.enforced = True
            self.emitted.update(emitted)
            self.skipped.update(skipped)
            self.clean_cases.extend(clean)

    def pytest_sessionfinish(self, session: pytest.Session, exitstatus: int) -> None:
        """Transfer each worker's results or enforce the catalogue in the main process."""
        if session.config.option.collectonly:
            return
        output = getattr(session.config, "workeroutput", None)
        if output is not None:
            output["catalogue"] = (
                (self.emitted, sorted(self.skipped), self.clean_cases) if self.enforced else None
            )
        elif exitstatus == 0 and self.missing_workers:
            pytest.exit(f"Missing catalogue results from {self.missing_workers}", returncode=1)
        elif exitstatus == 0 and self.enforced:
            problems = evidence_problems(self.emitted, self.skipped, self.clean_cases)
            if problems:
                pytest.exit("Catalogue evidence failed\n" + "\n".join(problems), returncode=1)
