"""Workflow orchestration facade: jobs, settings loading, diagnostics and rule metadata.

This package coordinates staging, builds, checks, verification and publication.
Command-line modules import workflow entry points only from this facade rather than
reaching into internal workflow submodules. Submodules are loaded lazily through PEP 562
``__getattr__`` so resolving one top-level export does not import the full workflow graph.
"""

from __future__ import annotations

import importlib
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .config_loader import (
        ResolvedSettings,
        check_autodiscovered_config_safety,
        load_project_settings,
        load_settings,
        parse_settings_text,
    )
    from .coverage_hints import not_checked_summary
    from .doctor import run_doctor
    from .job_context import DocumentBackends, InstallationCache, JobCommand, JobRequest
    from .job_runner import run_job
    from .main_selection import candidate_mains
    from .progress import JobProgress, ProgressEvent
    from .publication import validate_destination
    from .review_policy import review_marker
    from .rule_catalogue import (
        ALWAYS,
        DEFAULT,
        OPT_IN,
        SUGGESTION,
        RuleActivation,
        activation_options,
        command_runs_rule,
        guard_activation_options,
        is_preparation_check,
        rule_activation,
        rule_commands,
    )
    from .task_findings import TASK_DETAIL, blocked_prerequisites, cancelled_task
    from .twin import (
        TwinExportRequest,
        TwinStatusRequest,
        TwinSyncRequest,
        export_twin,
        sync_twin,
        twin_status,
    )

__all__ = [
    "ALWAYS",
    "DEFAULT",
    "OPT_IN",
    "SUGGESTION",
    "TASK_DETAIL",
    "DocumentBackends",
    "InstallationCache",
    "JobCommand",
    "JobProgress",
    "JobRequest",
    "ProgressEvent",
    "ResolvedSettings",
    "RuleActivation",
    "TwinExportRequest",
    "TwinStatusRequest",
    "TwinSyncRequest",
    "activation_options",
    "blocked_prerequisites",
    "cancelled_task",
    "candidate_mains",
    "check_autodiscovered_config_safety",
    "command_runs_rule",
    "export_twin",
    "guard_activation_options",
    "is_preparation_check",
    "load_project_settings",
    "load_settings",
    "not_checked_summary",
    "parse_settings_text",
    "review_marker",
    "rule_activation",
    "rule_commands",
    "run_doctor",
    "run_job",
    "sync_twin",
    "twin_status",
    "validate_destination",
]

_PUBLIC_EXPORTS: dict[str, tuple[str, str]] = {
    "ALWAYS": ("latexprep.workflow.rule_catalogue", "ALWAYS"),
    "DEFAULT": ("latexprep.workflow.rule_catalogue", "DEFAULT"),
    "OPT_IN": ("latexprep.workflow.rule_catalogue", "OPT_IN"),
    "SUGGESTION": ("latexprep.workflow.rule_catalogue", "SUGGESTION"),
    "TASK_DETAIL": ("latexprep.workflow.task_findings", "TASK_DETAIL"),
    "DocumentBackends": ("latexprep.workflow.job_context", "DocumentBackends"),
    "InstallationCache": ("latexprep.workflow.job_context", "InstallationCache"),
    "JobCommand": ("latexprep.workflow.job_context", "JobCommand"),
    "JobProgress": ("latexprep.workflow.progress", "JobProgress"),
    "JobRequest": ("latexprep.workflow.job_context", "JobRequest"),
    "ProgressEvent": ("latexprep.workflow.progress", "ProgressEvent"),
    "ResolvedSettings": ("latexprep.workflow.config_loader", "ResolvedSettings"),
    "RuleActivation": ("latexprep.workflow.rule_catalogue", "RuleActivation"),
    "TwinExportRequest": ("latexprep.workflow.twin", "TwinExportRequest"),
    "TwinStatusRequest": ("latexprep.workflow.twin", "TwinStatusRequest"),
    "TwinSyncRequest": ("latexprep.workflow.twin", "TwinSyncRequest"),
    "activation_options": ("latexprep.workflow.rule_catalogue", "activation_options"),
    "blocked_prerequisites": ("latexprep.workflow.task_findings", "blocked_prerequisites"),
    "cancelled_task": ("latexprep.workflow.task_findings", "cancelled_task"),
    "candidate_mains": ("latexprep.workflow.main_selection", "candidate_mains"),
    "check_autodiscovered_config_safety": (
        "latexprep.workflow.config_loader",
        "check_autodiscovered_config_safety",
    ),
    "command_runs_rule": ("latexprep.workflow.rule_catalogue", "command_runs_rule"),
    "export_twin": ("latexprep.workflow.twin", "export_twin"),
    "guard_activation_options": ("latexprep.workflow.rule_catalogue", "guard_activation_options"),
    "is_preparation_check": ("latexprep.workflow.rule_catalogue", "is_preparation_check"),
    "load_project_settings": ("latexprep.workflow.config_loader", "load_project_settings"),
    "load_settings": ("latexprep.workflow.config_loader", "load_settings"),
    "not_checked_summary": ("latexprep.workflow.coverage_hints", "not_checked_summary"),
    "parse_settings_text": ("latexprep.workflow.config_loader", "parse_settings_text"),
    "review_marker": ("latexprep.workflow.review_policy", "review_marker"),
    "rule_activation": ("latexprep.workflow.rule_catalogue", "rule_activation"),
    "rule_commands": ("latexprep.workflow.rule_catalogue", "rule_commands"),
    "run_doctor": ("latexprep.workflow.doctor", "run_doctor"),
    "run_job": ("latexprep.workflow.job_runner", "run_job"),
    "sync_twin": ("latexprep.workflow.twin", "sync_twin"),
    "twin_status": ("latexprep.workflow.twin", "twin_status"),
    "validate_destination": ("latexprep.workflow.publication", "validate_destination"),
}


def __getattr__(name: str) -> object:
    """Resolve curated workflow facade exports lazily on first attribute access.

    Args:
        name: The attribute requested from :mod:`latexprep.workflow`.

    Returns:
        The exported symbol.

    Raises:
        AttributeError: ``name`` is not part of the workflow facade.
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
