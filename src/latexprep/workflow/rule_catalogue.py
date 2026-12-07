"""Classify registered checks, their command scope and enabling settings for CLI and docs.

Owns turning each catalogued ``Rule`` and its ``SettingTrigger`` declarations into a
``RuleActivation`` classification (``always``, ``default``, ``opt-in``, or
``suggestion``) relative to default ``Settings``, determining which CLI commands can run
each rule, and formatting enabling option alternatives in plain text or Markdown for
``fledge rules``, ``fledge rule``, and generated documentation.

Does not own: rule data models or registration (``rule_definition``, ``rules``),
runtime check-selection projection (``check_policy``), or terminal rendering
(``rule_catalogue_view``).
"""

from __future__ import annotations

from typing import NamedTuple

from ..core.rules.rule_definition import Rule
from ..core.rules.rules import BIBLIOGRAPHY_TRANSFORM_RULES, BY_NAME, SOURCE_TRANSFORM_RULES
from ..core.settings import Settings, toml_table
from ..tex.source_graph import INCOMPLETE_GRAPH_RULES
from .check_policy import ActivationSection
from .job_context import JobCommand

ALWAYS = "always"
DEFAULT = "default"
OPT_IN = "opt-in"
SUGGESTION = "suggestion"

# Commands in canonical display order for rule documentation and CLI explanations.
_COMMAND_LABELS: tuple[tuple[JobCommand, str], ...] = (
    (JobCommand.INSPECT, "inspect"),
    (JobCommand.CHECK, "check"),
    (JobCommand.PREPARE, "prepare"),
    (JobCommand.BIBLIOGRAPHY, "bib check"),
    (JobCommand.PDF, "pdf check"),
    (JobCommand.FORMAT, "fmt"),
)
# The families a command does not run, with exceptions for checks shared across scopes.
_FAMILIES_NOT_RUN: dict[JobCommand, frozenset[str]] = {
    JobCommand.INSPECT: frozenset({"BLD", "CMP", "FMT", "PDF"}),
    JobCommand.CHECK: frozenset({"FMT"}),
    JobCommand.BIBLIOGRAPHY: frozenset(
        {"BLD", "CHK", "CMP", "FMT", "MAN", "PDF", "PKG", "PRV", "STY", "TEX"}
    ),
    JobCommand.PDF: frozenset(
        {"BIB", "BLD", "CHK", "FMT", "MAN", "NET", "PKG", "PRV", "STY", "TEX"}
    ),
    JobCommand.FORMAT: frozenset(
        {"BIB", "BLD", "CHK", "CMP", "MAN", "NET", "PDF", "PKG", "PRV", "STY", "TEX"}
    ),
}
# Figure color space also has a source check. The bibliography command restates relevant
# source-graph errors and includes import diagnostics. PDF privacy can run without TeX.
_RUN_DESPITE_FAMILY: dict[JobCommand, frozenset[str]] = {
    JobCommand.INSPECT: frozenset({"PDF313"}),
    JobCommand.BIBLIOGRAPHY: frozenset(
        {"PKG005", *(BY_NAME[name].code for name in INCOMPLETE_GRAPH_RULES)}
    ),
    JobCommand.PDF: frozenset({"PRV002", "PRV004", "PRV105"}),
    JobCommand.FORMAT: frozenset({"PKG005"}),
}
# A dry run stops before flattening, checking the prepared bundle and verifying the archive.
_RELEASE_CHECKS = frozenset(
    {
        "PKG001",
        "PKG002",
        "PKG003",
        "PKG004",
        "PKG006",
        "PKG007",
        "PKG008",
        "PKG101",
        "PKG102",
        "PKG103",
        "PKG104",
        "PKG105",
        "PKG201",
        "PKG301",
        "PKG303",
        "PRV102",
    }
)
_PREPARATION_CHECKS = frozenset(
    {
        *(rule.code for rule in SOURCE_TRANSFORM_RULES),
        *(rule.code for rule in BIBLIOGRAPHY_TRANSFORM_RULES),
        *(_RELEASE_CHECKS - {"PKG101", "PKG102", "PKG103", "PKG104"}),
        "PKG302",
        "PRV101",
        "PRV106",
    }
)
# PRV002 and PRV105 read only the built PDF, which inspect does not build. PRV004 also scans
# the sources, so inspect runs it.
_CODES_NOT_RUN: dict[JobCommand, frozenset[str]] = {
    JobCommand.INSPECT: _PREPARATION_CHECKS | {"PRV002", "PRV105"},
    JobCommand.CHECK: _PREPARATION_CHECKS,
    JobCommand.PREPARE: frozenset({"FMT001"}),
    JobCommand.BIBLIOGRAPHY: frozenset(
        {"BIB109", "BIB110", "NET010", *(rule.code for rule in BIBLIOGRAPHY_TRANSFORM_RULES)}
    ),
    JobCommand.PDF: frozenset({"CMP101", "PDF212"}),
}


class RuleActivation(NamedTuple):
    """Describe how a check is switched on.

    Attributes:
        kind: ``ALWAYS``, ``DEFAULT``, ``OPT_IN`` or ``SUGGESTION``.
        settings: Ordered alternatives for enabling an opt-in check. An alternative
            lists the fields needed together in one option group (``None`` for top level).
        selection: The command-line flags that add a suggestion to the usual checks.
        command: The operation that reports an opt-in diagnostic without a setting.
        note: An operational qualifier, with Markdown inline code where appropriate.
    """

    kind: str
    settings: tuple[tuple[str | None, tuple[str, ...]], ...] = ()
    selection: str | None = None
    command: str | None = None
    note: str = ""


def _setting_alternatives(rule: Rule) -> list[ActivationSection]:
    """Return each sufficient set of configuration fields with their disabled values."""
    if rule.default_observation:
        # Setting a policy threshold adds a check to an existing default observation.
        return []
    alternatives: list[ActivationSection] = []
    for trigger in rule.triggers:
        fields = dict(trigger.fields)
        if trigger.required:
            alternatives.append((trigger.group, {name: fields[name] for name in trigger.required}))
        elif trigger.online_gate:
            alternatives.append((trigger.group, {**fields, "online": False}))
        else:
            alternatives.extend(
                (trigger.group, {name: disabled}) for name, disabled in trigger.fields
            )
    return alternatives


def rule_activation(rule: Rule, defaults: Settings) -> RuleActivation:
    """Classify a check and retain its ordered alternatives for CLI and docs.

    Args:
        rule: The check.
        defaults: The settings against which to decide which checks are on by default.

    Returns:
        The activation kind and the alternatives for enabling the check, if needed.
    """
    if rule.mandatory:
        return RuleActivation(ALWAYS)
    if rule.suggestion:
        return RuleActivation(SUGGESTION, selection=f"--select ALL --select {rule.code}")
    if rule.enabled_by_command:
        return RuleActivation(OPT_IN, command=rule.enabled_by_command, note=rule.activation_note)
    alternatives = _setting_alternatives(rule)
    values = defaults.top_level_values()
    if not alternatives or any(
        all(
            (values[name] if group is None else getattr(values[group], name)) != disabled
            for name, disabled in fields.items()
        )
        for group, fields in alternatives
    ):
        return RuleActivation(DEFAULT)
    settings = tuple((group, tuple(fields)) for group, fields in alternatives)
    return RuleActivation(OPT_IN, settings, note=rule.activation_note)


def _setting_choice(group: str | None, names: tuple[str, ...], *, markdown: bool) -> str:
    """Name the required fields together in the table the settings file uses."""
    fields = " and ".join(f"`{name}`" if markdown else name for name in names)
    if group is None:
        return fields
    table = toml_table(group)
    return f"{fields} in `{table}`" if markdown else f"{fields} in [{table}]"


def activation_options(activation: RuleActivation, *, markdown: bool = False) -> tuple[str, ...]:
    """Name the alternatives that switch a check on.

    Args:
        activation: The check's activation metadata.
        markdown: Whether to mark up setting names and flags as inline code.

    Returns:
        The setting alternatives or suggestion flags, or an empty tuple for other checks.
    """
    if invocation := activation.selection or activation.command:
        return (f"`{invocation}`" if markdown else invocation,)
    return tuple(
        _setting_choice(group, names, markdown=markdown) for group, names in activation.settings
    )


def guard_activation_options(rule: Rule, *, markdown: bool = False) -> tuple[str, ...]:
    """Name the settings that engage a mandatory transform or workflow guard.

    Args:
        rule: The rule to inspect.
        markdown: Whether to mark up setting names as inline code.

    Returns:
        Formatted setting alternatives for a mandatory rule with catalogue-only triggers,
        or an empty tuple otherwise.
    """
    if not rule.mandatory or not rule.triggers:
        return ()
    return tuple(
        _setting_choice(group, tuple(fields), markdown=markdown)
        for group, fields in _setting_alternatives(rule)
    )


def is_preparation_check(code: str) -> bool:
    """Return whether ``code`` runs only during ``fledge prepare`` (and ``fmt`` for ``FMT*``)."""
    return code in _PREPARATION_CHECKS


def command_runs_rule(command: JobCommand, code: str, *, dry_run: bool = False) -> bool:
    """Return whether ``command`` can execute the check ``code``.

    Args:
        command: The workflow command to test.
        code: The registered rule code.
        dry_run: Whether ``prepare`` stops before flattening and archive verification.

    Returns:
        ``True`` if ``command`` can emit findings for ``code``, else ``False``.
    """
    family = code.rstrip("0123456789")
    available_family = family not in _FAMILIES_NOT_RUN.get(command, ()) or code in (
        _RUN_DESPITE_FAMILY.get(command, ())
    )
    return (
        available_family
        and code not in _CODES_NOT_RUN.get(command, ())
        and not (dry_run and code in _RELEASE_CHECKS)
    )


def rule_commands(rule: Rule) -> tuple[str, ...]:
    """Return the CLI command labels that can emit ``rule``, in canonical workflow order.

    Args:
        rule: The rule to classify.

    Returns:
        Non-empty tuple of command labels such as ``("inspect", "check", "prepare")``.
    """
    return tuple(
        label for command, label in _COMMAND_LABELS if command_runs_rule(command, rule.code)
    )
