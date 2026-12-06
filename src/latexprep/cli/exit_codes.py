"""Process exit codes for CLI commands and job outcomes.

Every outcome maps to a fixed exit code so scripts and CI jobs can distinguish a passing
run, advisories, accepted exceptions, a paper that needs a fix, an error that prevented
checking, a defect in Fledge, and user cancellation. Invalid command-line syntax uses
``USAGE_EXIT_CODE`` (64), distinct from every outcome.
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType

from ..core.report import Outcome

# Invalid command-line syntax (BSD sysexits EX_USAGE); distinct from every outcome.
USAGE_EXIT_CODE = 64
# A defect in Fledge (BSD sysexits EX_SOFTWARE); distinct from every input problem.
INTERNAL_ERROR_EXIT_CODE = 70

EXIT_CODES: Mapping[Outcome, int] = MappingProxyType(
    {
        Outcome.PASSED: 0,
        Outcome.PLANNED: 0,
        Outcome.PASSED_WITH_ADVISORIES: 1,
        Outcome.ACCEPTED_EXCEPTIONS: 2,
        Outcome.BLOCKED: 3,
        Outcome.ERROR: 4,
        Outcome.INTERNAL_ERROR: INTERNAL_ERROR_EXIT_CODE,
        Outcome.CANCELLED: 130,
    }
)


def exit_code_for(outcome: Outcome) -> int:
    """Return the process exit code of ``outcome``.

    0 passed or planned, 1 advisories, 2 exceptions, 3 blocked, 4 error, 70 internal
    error, 130 cancelled.

    Args:
        outcome: The outcome to map to a process exit code.

    Returns:
        The documented process exit code for ``outcome``.
    """
    return EXIT_CODES[outcome]
