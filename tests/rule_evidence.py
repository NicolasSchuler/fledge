"""Compare the rule catalogue with findings observed in its linked tests."""

import unittest
from collections.abc import Collection, Mapping

from latexprep.core.rules.rule_definition import Rule
from latexprep.core.rules.rules import RULES, code_for

LINKED_TESTS = frozenset(test for rule in RULES for test in rule.tests)

# Every diagnostic export is unverified, so RPT103 has no clean input.
_CHECKS_WITHOUT_CLEAN_CASE = frozenset({"RPT103"})


class CatalogueTestCase(unittest.TestCase):
    """Share clean cases with pytest only when it will run every linked test."""

    suite_clean_cases: list[str] | None = None


def evidence_problems(
    emitted: Mapping[str, Collection[tuple[str, str]]],
    skipped: set[str],
    clean_cases: Collection[str],
    rules: Collection[Rule] = RULES,
) -> list[str]:
    """Check the same evidence whether collected by workers or replayed by unittest.

    A test that ran without producing findings has an empty entry. An absent
    entry is an error unless that test explicitly skipped on this host.
    """
    problems = []
    for rule in rules:
        runnable = set(rule.tests) - skipped
        if not runnable:
            continue
        missing = runnable.difference(emitted)
        if missing:
            problems.append(f"{rule.code} lacks test results for {', '.join(sorted(missing))}")
            continue
        statuses = {
            status
            for test in runnable
            for name, status in emitted[test]
            if code_for(name) == rule.code
        }
        if not statuses:
            problems.append(
                f"No linked test builds {rule.code} ({rule.name}). Linked tests include "
                + ", ".join(rule.tests)
            )
        clean = "passed" in statuses or rule.code in clean_cases
        if not clean and rule.code not in _CHECKS_WITHOUT_CLEAN_CASE:
            problems.append(f"{rule.code} needs a passed result or a test marked @clean_case")
        elif clean and rule.code in _CHECKS_WITHOUT_CLEAN_CASE:
            problems.append(f"{rule.code} now has a clean case. Remove its exception.")
    return problems
