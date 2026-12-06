"""Classify registered checks and name their enabling settings for the CLI and docs.

Owns turning each catalogued ``Rule`` and its ``SettingTrigger`` declarations into a
``RuleActivation`` classification (``always``, ``default``, ``opt-in``, or
``suggestion``) relative to default ``Settings``, and formatting its enabling option
alternatives in plain text or Markdown for ``fledge rules``, ``fledge rule``, and
generated documentation.

Does not own: rule data models or registration (``rule_definition``, ``rules``),
runtime check-selection projection (``check_policy``), or terminal rendering
(``rule_catalogue_view``).
"""

from __future__ import annotations

from typing import NamedTuple

from ..core.rules.rule_definition import Rule
from ..core.settings import Settings, toml_table
from .check_policy import ActivationSection

ALWAYS = "always"
DEFAULT = "default"
OPT_IN = "opt-in"
SUGGESTION = "suggestion"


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
