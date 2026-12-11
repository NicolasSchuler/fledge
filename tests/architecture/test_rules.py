"""Catalogue integrity complements, but does not replace, linked behavior tests."""

from __future__ import annotations

import ast
import unittest
from collections import defaultdict

from latexprep.core.check_selection import selected_codes
from latexprep.core.execution_records import OTHER_OPT_IN_AREA
from latexprep.core.findings import Finding
from latexprep.core.report import Report
from latexprep.core.rules.rules import (
    BIBLIOGRAPHY_TRANSFORM_RULES,
    BY_CODE,
    BY_NAME,
    MANDATORY_CODES,
    REVIEWABLE_CODES,
    RULES,
    SOURCE_TRANSFORM_RULES,
    get_rule,
)
from latexprep.workflow.check_policy import opt_in_activation
from latexprep.workflow.config_loader import load_settings
from latexprep.workflow.coverage_hints import not_checked_areas
from latexprep.workflow.rule_catalogue import rule_commands
from latexprep.workspace.presets import preset_names
from tests import TESTS_ROOT
from tests.rule_evidence import LINKED_TESTS, CatalogueTestCase, evidence_problems
from tests.support import recorded_findings

TESTS = TESTS_ROOT


class RuleRegistryTests(unittest.TestCase):
    """The rule catalogue: linked tests, serialized codes, derived sets and report order."""

    def test_every_unique_code_links_to_existing_behavioral_unit_tests(self):
        loader = unittest.TestLoader()
        self.assertEqual(len(RULES), len(BY_CODE))
        self.assertEqual(sum(1 + len(rule.aliases) for rule in RULES), len(BY_NAME))
        for rule in RULES:
            with self.subTest(code=rule.code):
                self.assertRegex(rule.code, r"^[A-Z]{3}[0-9]{3}$")
                self.assertTrue(rule.title and rule.description and rule.fix)
                self.assertTrue(rule.tests, "Each code must identify its behavior tests")
                for identifier in rule.tests:
                    self.assertTrue(identifier.split(".")[-1].startswith("test_"))
                    suite = loader.loadTestsFromName(identifier)
                    self.assertEqual(suite.countTestCases(), 1)
                self.assertEqual(loader.errors, [])

    def test_codes_and_fix_guidance_are_serialized_without_replacing_rule_names(self):
        finding = Finding(
            "bibliography.relationship_unresolved", "Target uses a macro.", status="inconclusive"
        )
        report = Report("bib", findings=[finding, Finding("execution.task", "Tool unavailable.")])
        findings_data = report.to_dict()["findings"]
        assert isinstance(findings_data, list)
        rows = {row["rule"]: row for row in findings_data}
        self.assertEqual(rows[finding.rule]["code"], "BIB005")
        self.assertEqual(rows[finding.rule]["rule"], "bibliography.relationship_unresolved")
        self.assertIn("missing or ambiguous", rows[finding.rule]["next_step"])
        self.assertIsNone(rows["execution.task"]["code"])
        self.assertEqual(get_rule("tex001").code, "TEX001")
        with self.assertRaisesRegex(ValueError, "Unknown check code"):
            get_rule("TEX999")

    def test_rule_facts_are_fields_and_the_code_sets_are_derived_from_them(self):
        self.assertEqual(MANDATORY_CODES, {rule.code for rule in RULES if rule.mandatory})
        self.assertEqual(REVIEWABLE_CODES, {rule.code for rule in RULES if rule.reviewable})
        self.assertTrue(get_rule("TEX005").to_dict()["mandatory"])
        self.assertFalse(get_rule("TEX005").to_dict()["reviewable"])
        self.assertTrue(get_rule("PDF001").to_dict()["reviewable"])
        self.assertEqual(get_rule("PDF001").to_dict()["not_checked_area"], "page_limit")
        self.assertFalse(get_rule("BIB101").to_dict()["mandatory"])
        # An opt-in check is switched on by a setting; a guard that selection cannot remove
        # is not one.
        self.assertFalse(MANDATORY_CODES & set(opt_in_activation()))
        # Rule.to_dict() keeps only the public JSON fields (not declarative trigger metadata).
        expected_keys = {
            "code",
            "name",
            "title",
            "description",
            "tests",
            "fix",
            "aliases",
            "mandatory",
            "reviewable",
            "not_checked_area",
            "suggestion",
            "reference_url",
        }
        self.assertEqual(set(get_rule("PDF207").to_dict()), expected_keys)
        self.assertEqual(set(get_rule("FMT001").to_dict()), expected_keys)

    def test_every_not_checked_area_of_a_rule_is_one_a_run_reports(self):
        reported = {
            entry.area: entry.codes
            for entry in not_checked_areas(frozenset())
            if entry.area != OTHER_OPT_IN_AREA
        }
        named = {rule.not_checked_area for rule in RULES if rule.not_checked_area}
        self.assertEqual(set(reported), named)
        for area, codes in reported.items():
            self.assertTrue(set(codes) <= set(opt_in_activation()), area)

    def test_report_order_is_stable_across_completion_orders_and_numeric_pages(self):
        findings = [
            Finding("pdf.test", "Same message", details={"stage": stage, "page": page})
            for stage in ("final", "baseline")
            for page in (10, 2, 1)
        ]
        first = Report("check", findings=findings)
        second = Report("check", findings=list(reversed(findings)))
        self.assertEqual(first.to_dict(), second.to_dict())
        self.assertEqual(
            [(item.details["stage"], item.details["page"]) for item in first.sorted_findings()],
            [(stage, page) for stage in ("baseline", "final") for page in (1, 2, 10)],
        )

    def test_non_reviewable_rules_do_not_advise_suppression_and_preset_advisories_are_reviewable(
        self,
    ) -> None:
        for rule in RULES:
            if rule.reviewable or rule.suggestion:
                continue
            with self.subTest(code=rule.code):
                lowered = rule.fix.lower()
                self.assertNotIn("suppress this finding", lowered)
                self.assertNotIn("accepted_exceptions", lowered)
        for name in preset_names():
            settings = load_settings(None, {}, preset=name)
            for selector in settings.checks.advisory:
                for code in selected_codes(selector):
                    with self.subTest(preset=name, code=code):
                        self.assertIn(code, REVIEWABLE_CODES)
                        self.assertNotIn(code, MANDATORY_CODES)

    def test_every_rule_has_valid_command_applicability_and_transform_rules_are_prepare_only(
        self,
    ) -> None:
        valid_labels = {"inspect", "check", "prepare", "bib check", "pdf check", "fmt"}
        for rule in RULES:
            with self.subTest(code=rule.code):
                commands = rule_commands(rule)
                self.assertTrue(commands)
                self.assertTrue(set(commands) <= valid_labels)
        prepare_only = {
            *(rule.code for rule in BIBLIOGRAPHY_TRANSFORM_RULES),
            *(rule.code for rule in SOURCE_TRANSFORM_RULES if not rule.code.startswith("FMT")),
            "PRV101",
            "PRV102",
            "PRV106",
            "PKG105",
            "PKG301",
            "PKG302",
            "PKG303",
        }
        for code in sorted(prepare_only):
            with self.subTest(prepare_only=code):
                self.assertEqual(rule_commands(BY_CODE[code]), ("prepare",))
        self.assertEqual(rule_commands(BY_CODE["FMT001"]), ("fmt",))
        for rule in RULES:
            if rule.code.startswith("FMT") and rule.code != "FMT001":
                with self.subTest(fmt_code=rule.code):
                    self.assertEqual(rule_commands(rule), ("prepare", "fmt"))


def clean_cases_by_code() -> dict[str, list[str]]:
    """Find the tests marked ``@clean_case("CODE")``, by the check codes they are the case of.

    The decorators are read from the source of ``tests/**/test_*.py`` without importing it.

    Returns:
        The dotted ids of the marked tests, for each check code that has any.
    """
    found: dict[str, list[str]] = defaultdict(list)
    for path in sorted(TESTS.rglob("test_*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in tree.body:
            if not isinstance(node, ast.ClassDef):
                continue
            for method in node.body:
                if not isinstance(method, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    continue
                for decorator in method.decorator_list:
                    if (
                        isinstance(decorator, ast.Call)
                        and isinstance(decorator.func, ast.Name)
                        and decorator.func.id == "clean_case"
                    ):
                        module = ".".join(path.relative_to(TESTS).with_suffix("").parts)
                        identifier = f"tests.{module}.{node.name}.{method.name}"
                        for argument in decorator.args:
                            assert isinstance(argument, ast.Constant)
                            found[str(argument.value)].append(identifier)
    return found


def run_recording_findings(
    loader: unittest.TestLoader, identifier: str
) -> tuple[list[tuple[str, str]], list[str], bool]:
    """Run one test by its dotted id and record the findings that code built meanwhile.

    Args:
        loader: The loader that finds the test.
        identifier: The dotted id of the test.

    Returns:
        The (rule name, status) of each finding built, the descriptions of every failure or
        error, and whether the test was skipped.
    """
    result = unittest.TestResult()
    with recorded_findings() as seen:
        loader.loadTestsFromName(identifier).run(result)
    problems = [f"{identifier}: {text[-400:]}" for _, text in (*result.failures, *result.errors)]
    return seen, problems, bool(result.skipped)


class RegisteredTestEvidenceTests(CatalogueTestCase):
    """What the tests linked to a check show: that it fires, and that it can pass."""

    def test_each_linked_test_builds_a_finding_of_its_check_and_each_check_has_a_clean_case(self):
        clean_cases = clean_cases_by_code()
        self.assertEqual(sorted(set(clean_cases) - set(BY_CODE)), [], "unknown check codes")
        if self.suite_clean_cases is not None:
            self.suite_clean_cases.extend(sorted(clean_cases))
            return
        loader = unittest.TestLoader()
        emitted: dict[str, list[tuple[str, str]]] = {}
        skipped: set[str] = set()
        problems: list[str] = []
        for identifier in sorted(LINKED_TESTS):
            seen, failures, was_skipped = run_recording_findings(loader, identifier)
            emitted[identifier] = seen
            problems.extend(failures)
            if was_skipped:
                skipped.add(identifier)
        self.assertEqual(problems, [], "a linked test fails when the catalogue check runs it")
        self.assertEqual(evidence_problems(emitted, skipped, clean_cases), [])


class EvidenceCollectionTests(unittest.TestCase):
    """All linked tests must be accounted for, even when run by different workers."""

    def test_missing_skipped_and_empty_results_are_distinct(self):
        rule = RULES[0]
        skipped = set(rule.tests)
        self.assertEqual(evidence_problems({}, skipped, [], [rule]), [])
        self.assertIn("lacks test results", evidence_problems({}, set(), [], [rule])[0])
        empty = dict.fromkeys(rule.tests, ())
        self.assertIn("No linked test", evidence_problems(empty, set(), [rule.code], [rule])[0])

    def test_clean_cases_and_findings_can_come_from_different_workers(self):
        rule = next(rule for rule in RULES if len(rule.tests) >= 2 and rule.code != "RPT103")
        observed = {test: [(rule.name, "failed")] for test in rule.tests}
        self.assertIn("needs a passed result", evidence_problems(observed, set(), [], [rule])[0])
        self.assertEqual(evidence_problems(observed, set(), [rule.code], [rule]), [])
        observed[rule.tests[-1]] = [(rule.name, "passed")]
        self.assertEqual(evidence_problems(observed, set(), [], [rule]), [])


if __name__ == "__main__":
    unittest.main()
