"""Fledge: LaTeX submission preparation with an interface-independent core.

Exposes the curated, UI-independent library API for embedding Fledge in Python tools
without importing Click or Rich. Submodules are loaded lazily through PEP 562
``__getattr__`` so importing :mod:`latexprep` or any low-level subpackage stays fast and
acyclic.
"""

from __future__ import annotations

import importlib
import logging
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .core.errors import (
        PreparationError,
        RequestError,
        SandboxRefusedError,
        SettingsError,
        ToolUnavailableError,
    )
    from .core.findings import EvidenceKind, Finding
    from .core.report import Outcome, RedactedReport, Report
    from .core.rules.rule_definition import Rule
    from .core.rules.rules import RULES, get_rule
    from .core.settings import Settings
    from .workflow.config_loader import load_settings
    from .workflow.job_context import DocumentBackends, JobCommand, JobRequest
    from .workflow.job_runner import run_job

__version__ = "0.4.0"

__all__ = [
    "RULES",
    "DocumentBackends",
    "EvidenceKind",
    "Finding",
    "JobCommand",
    "JobRequest",
    "Outcome",
    "PreparationError",
    "RedactedReport",
    "Report",
    "RequestError",
    "Rule",
    "SandboxRefusedError",
    "Settings",
    "SettingsError",
    "ToolUnavailableError",
    "__version__",
    "get_rule",
    "load_settings",
    "run_job",
]

_PUBLIC_EXPORTS: dict[str, tuple[str, str]] = {
    "RULES": ("latexprep.core.rules.rules", "RULES"),
    "DocumentBackends": ("latexprep.workflow.job_context", "DocumentBackends"),
    "EvidenceKind": ("latexprep.core.findings", "EvidenceKind"),
    "Finding": ("latexprep.core.findings", "Finding"),
    "JobCommand": ("latexprep.workflow.job_context", "JobCommand"),
    "JobRequest": ("latexprep.workflow.job_context", "JobRequest"),
    "Outcome": ("latexprep.core.report", "Outcome"),
    "PreparationError": ("latexprep.core.errors", "PreparationError"),
    "RedactedReport": ("latexprep.core.report", "RedactedReport"),
    "Report": ("latexprep.core.report", "Report"),
    "RequestError": ("latexprep.core.errors", "RequestError"),
    "Rule": ("latexprep.core.rules.rule_definition", "Rule"),
    "SandboxRefusedError": ("latexprep.core.errors", "SandboxRefusedError"),
    "Settings": ("latexprep.core.settings", "Settings"),
    "SettingsError": ("latexprep.core.errors", "SettingsError"),
    "ToolUnavailableError": ("latexprep.core.errors", "ToolUnavailableError"),
    "get_rule": ("latexprep.core.rules.rules", "get_rule"),
    "load_settings": ("latexprep.workflow.config_loader", "load_settings"),
    "run_job": ("latexprep.workflow.job_runner", "run_job"),
}

# A library emits log records but does not decide where they go: without a handler of the
# program's own, nothing is printed. The command line opts in with ``--debug``.
logging.getLogger(__name__).addHandler(logging.NullHandler())


def __getattr__(name: str) -> object:
    """Resolve curated public library exports lazily on first attribute access.

    Args:
        name: The attribute requested from :mod:`latexprep`.

    Returns:
        The exported symbol.

    Raises:
        AttributeError: ``name`` is not part of the public facade.
    """
    target = _PUBLIC_EXPORTS.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module_name, attribute = target
    value = getattr(importlib.import_module(module_name), attribute)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    """Return the sorted public module attributes, including lazy exports."""
    return sorted({*globals(), *__all__})
