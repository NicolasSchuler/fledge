"""Immutability and plain-container serialization contracts for core domain models.

Verifies that core frozen dataclasses use ``frozen=True, slots=True``, that
``Finding.details`` defensively copies caller mappings into plain ``dict`` objects
compatible with ``dataclasses.asdict`` and ``redact_data``, that ``Report.redacted_copy()``
produces schema-valid ``RedactedReport`` snapshots, and that no forbidden container types
(``MappingProxyType``, ``frozenset``, ``NamedTuple``) appear inside serialized structures.
"""

from __future__ import annotations

import json
import unittest
from dataclasses import FrozenInstanceError, asdict, fields, is_dataclass
from pathlib import Path
from types import MappingProxyType

from latexprep.build.build_result import BuildResult, BuildTools
from latexprep.cli.app import CommandOptions
from latexprep.core.findings import EvidenceKind, Finding
from latexprep.core.package_inventory import InventoryRow, PackageInventory, PackageStatus
from latexprep.core.redaction import redact_data
from latexprep.core.report import (
    Change,
    ChangeKind,
    Outcome,
    RedactedReport,
    Report,
    redacted_dict,
)
from latexprep.core.resource_budget import Lease, ResourceBudget
from latexprep.core.settings import Settings
from latexprep.tex.source_analysis import SourceAnalysis
from latexprep.workflow.job_context import JobCommand
from latexprep.workflow.scheduler import Scheduler, TaskResult, TaskStatus
from tests import REPO_ROOT
from tests.support import schema_violations

SCHEMA_PATH = REPO_ROOT / "docs" / "_static" / "report.schema.json"
UNSUPPORTED_MARKER = "[REDACTED: unsupported value]"


def _is_namedtuple_instance(value: object) -> bool:
    """Return whether ``value`` is an instance of a ``NamedTuple`` subclass."""
    return isinstance(value, tuple) and hasattr(type(value), "_fields")


def _find_forbidden_containers(value: object, path: str = "$") -> list[str]:
    """Recursively report any ``MappingProxyType``, ``frozenset`` or ``NamedTuple`` values.

    Args:
        value: Root object to inspect.
        path: Dotted path prefix for reporting violations.

    Returns:
        Descriptions of every forbidden container encountered.
    """
    if isinstance(value, MappingProxyType):
        return [f"{path}: MappingProxyType"]
    if isinstance(value, frozenset):
        return [f"{path}: frozenset"]
    if _is_namedtuple_instance(value):
        return [f"{path}: NamedTuple ({type(value).__name__})"]
    problems: list[str] = []
    if is_dataclass(value) and not isinstance(value, type):
        for item in fields(value):
            problems.extend(
                _find_forbidden_containers(getattr(value, item.name), f"{path}.{item.name}")
            )
    elif isinstance(value, dict):
        for key, item in value.items():
            problems.extend(_find_forbidden_containers(key, f"{path}[key={key!r}]"))
            problems.extend(_find_forbidden_containers(item, f"{path}[{key!r}]"))
    elif isinstance(value, (list, tuple, set)):
        for index, item in enumerate(value):
            problems.extend(_find_forbidden_containers(item, f"{path}[{index}]"))
    return problems


def _sample_report() -> tuple[Report, PackageInventory, Finding, Settings]:
    """Build a populated ``Report`` covering findings, changes, stages and inventories."""
    settings = Settings()
    inventory = PackageInventory(
        document="main.tex",
        status=PackageStatus.VERIFIED,
        files=(
            InventoryRow(
                source="main.tex",
                path="main.tex",
                status="included",
                reasons=("main document",),
                size_bytes=128,
                compressed_bytes=96,
            ),
        ),
        archive_bytes=256,
        overhead_bytes=160,
    )
    finding = Finding(
        "bibliography.citation_coverage",
        "Citation key 'knuth1984' has no bibliography entry.",
        severity="error",
        path="main.tex",
        line=12,
        evidence_kind=EvidenceKind.DIRECT,
        details={"keys": ["knuth1984"], "page": 1},
    )
    report = Report(
        "check",
        outcome=Outcome.BLOCKED,
        main="main.tex",
        findings=[finding],
        changes=[Change("main.tex", kind=ChangeKind.REWRITE, reason="Removed draft comments")],
        settings=settings.to_dict(),
        tools={"pdflatex": {"version": "3.141592653"}},
        stages=[{"name": "baseline", "status": "succeeded", "elapsed_seconds": 0.25}],
        artifacts={"archive": "submission/paper.zip"},
        execution={"elapsed_seconds": 0.5},
        package_contents=[inventory],
    )
    return report, inventory, finding, settings


def _set_attribute(target: object, name: str, value: object) -> None:
    """Attempt attribute assignment on ``target`` to test frozen/slotted enforcement."""
    setattr(target, name, value)


class FrozenSlottedDataclassTests(unittest.TestCase):
    """All core domain records are ``@dataclass(frozen=True, slots=True)``."""

    def test_domain_models_are_frozen_slotted_and_reject_mutation(self) -> None:
        budget = ResourceBudget(cpu_slots=1, memory_mb=256)
        samples: tuple[tuple[str, object, str, object], ...] = (
            ("RedactedReport", RedactedReport("inspect"), "scope", "mutated"),
            ("BuildResult", BuildResult(True), "success", False),
            ("BuildTools", BuildTools(), "execution", None),
            ("SourceAnalysis", SourceAnalysis(["main.tex"], "main.tex"), "complete", True),
            ("TaskResult", TaskResult("task", TaskStatus.SUCCEEDED), "name", "other"),
            ("Scheduler", Scheduler(budget=budget), "budget", budget),
            ("Lease", Lease("op", 1, 64, None, None, 0.0), "cpu", 2),
            (
                "CommandOptions",
                CommandOptions(command=JobCommand.INSPECT, source=Path("paper")),
                "isolated",
                True,
            ),
            (
                "PackageInventory",
                PackageInventory(document=None, status=PackageStatus.PROPOSED, files=()),
                "document",
                "main.tex",
            ),
            (
                "InventoryRow",
                InventoryRow("main.tex", "main.tex", "included"),
                "path",
                "other.tex",
            ),
            ("Finding", Finding("source.edit_marker", "TODO"), "message", "changed"),
        )
        for label, instance, field_name, new_value in samples:
            cls = type(instance)
            with self.subTest(model=label):
                self.assertTrue(is_dataclass(cls))
                params = getattr(cls, "__dataclass_params__", None)
                self.assertIsNotNone(params)
                self.assertTrue(getattr(params, "frozen", False))
                self.assertIn("__slots__", cls.__dict__)
                self.assertFalse(hasattr(instance, "__dict__"))
                target_field = field_name if hasattr(instance, field_name) else fields(cls)[0].name
                dynamic_attr = "_arbitrary_dynamic_attribute"
                with self.assertRaises(FrozenInstanceError):
                    _set_attribute(instance, target_field, new_value)
                # Python 3.11 raises TypeError for non-field attrs on frozen+slotted dataclasses;
                # Python 3.12+ raises AttributeError/FrozenInstanceError.
                with self.assertRaises((AttributeError, TypeError)):
                    _set_attribute(instance, dynamic_attr, 1)
                with self.assertRaises(AttributeError):
                    object.__setattr__(instance, dynamic_attr, 1)


class FindingDetailsContractTests(unittest.TestCase):
    """``Finding.details`` is immutable on the attribute, defensively copied, and plain ``dict``."""

    def test_details_reassignment_raises_frozen_instance_error(self) -> None:
        finding = Finding("source.edit_marker", "TODO", details={"marker": "TODO"})
        with self.assertRaises(FrozenInstanceError):
            _set_attribute(finding, "details", {})

    def test_details_defensively_copies_caller_mapping(self) -> None:
        raw: dict[str, object] = {"marker": "TODO", "count": 1}
        finding = Finding("source.edit_marker", "TODO", details=raw)
        raw["marker"] = "MUTATED"
        raw["extra"] = True
        self.assertEqual(finding.details, {"marker": "TODO", "count": 1})

    def test_details_remains_plain_dict_for_asdict_and_redaction(self) -> None:
        proxy = MappingProxyType({"label": "sec:intro", "line": 4})
        finding = Finding("source.duplicate_label", "Duplicate label", details=proxy)
        self.assertIs(type(finding.details), dict)
        self.assertEqual(finding.details, {"label": "sec:intro", "line": 4})

        serialized = asdict(finding)
        self.assertIs(type(serialized["details"]), dict)
        redacted = redact_data(serialized)
        self.assertIsInstance(redacted, dict)
        self.assertEqual(redacted["details"], {"label": "sec:intro", "line": 4})
        self.assertNotIn(UNSUPPORTED_MARKER, json.dumps(redacted))


class RedactedReportSchemaAndContainerTests(unittest.TestCase):
    """``Report.redacted_copy()`` validates against the schema with zero forbidden containers."""

    def test_redacted_report_validates_against_published_schema(self) -> None:
        schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
        report, _, _, _ = _sample_report()
        redacted = report.redacted_copy()

        self.assertIsInstance(redacted, RedactedReport)
        with self.assertRaises(FrozenInstanceError):
            _set_attribute(redacted, "outcome", Outcome.PASSED)

        from_redacted_dict = redacted_dict(redacted)
        from_report_to_dict = report.to_dict()
        from_redacted_to_dict = redacted.to_dict()
        self.assertEqual(from_redacted_dict, from_report_to_dict)
        self.assertEqual(from_redacted_dict, from_redacted_to_dict)

        for label, payload in (
            ("redacted_dict", from_redacted_dict),
            ("report.to_dict", from_report_to_dict),
            ("redacted.to_dict", from_redacted_to_dict),
        ):
            with self.subTest(representation=label):
                self.assertEqual(schema_violations(payload, schema), [])

    def test_no_forbidden_containers_exist_in_report_settings_or_serialized_payload(self) -> None:
        report, inventory, finding, settings = _sample_report()
        redacted = report.redacted_copy()
        payload = redacted_dict(redacted)

        for label, target in (
            ("Report", report),
            ("RedactedReport", redacted),
            ("PackageInventory", inventory),
            ("Finding.details", finding.details),
            ("Settings()", settings),
            ("redacted_dict", payload),
        ):
            with self.subTest(target=label):
                self.assertEqual(_find_forbidden_containers(target), [])


if __name__ == "__main__":
    unittest.main()
