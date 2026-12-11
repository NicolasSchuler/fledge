"""Terminal views of the check catalogue: the list of checks and the explanation of one.

Shows what a researcher needs to choose or understand a check, including whether it runs
by default, only once configured, always, or only when selected as a suggestion. The
tests that demonstrate a check are developer documentation and appear only in the JSON
form.
"""

from __future__ import annotations

from collections.abc import Sequence

from rich.console import Console
from rich.table import Table
from rich.text import Text

from ..core.documentation_links import check_url
from ..core.rules.rule_definition import Rule
from ..core.settings import Settings, setting_key
from ..workflow import (
    ALWAYS,
    DEFAULT,
    SUGGESTION,
    RuleActivation,
    activation_options,
    guard_activation_options,
    rule_activation,
    rule_commands,
)

_ACTIVATION_HELP = (
    "default: runs without settings; opt-in: runs once configured or requested "
    "(fledge rule CODE says how); suggestion: style advice that runs only when selected and "
    "never changes the outcome; always: a guard that ignoring its code does not switch off."
)


def rule_payload(rule: Rule, defaults: Settings) -> dict[str, object]:
    """Return one check as plain data for the JSON forms of ``fledge rules`` and ``fledge rule``.

    Args:
        rule: The check.
        defaults: The settings without any configuration, which decide its activation.

    Returns:
        The fields of the rule with its ``activation``, the settings that enable it and
        the address of its entry in the check catalogue.
    """
    activation = rule_activation(rule, defaults)
    return {
        **rule.to_dict(),
        "activation": activation.kind,
        "enabled_by": list(activation_options(activation)),
        "commands": list(rule_commands(rule)),
        "optional_tools": list(rule.optional_tools),
        "documentation_url": check_url(rule.code),
    }


def print_rule_table(rules: Sequence[Rule], console: Console, *, defaults: Settings) -> None:
    """List the given checks with their code, how they are switched on and their title.

    Args:
        rules: The checks to list, in the order given.
        console: The console that prints the table.
        defaults: The settings without any configuration, which decide the activation.
    """
    noun = "check" if len(rules) == 1 else "checks"
    table = Table(title=f"{len(rules)} registered {noun}", box=None, padding=(0, 2, 0, 0))
    table.add_column("Code", style="bold", no_wrap=True)
    table.add_column("Runs", no_wrap=True)
    table.add_column("Check")
    for rule in rules:
        table.add_row(Text(rule.code), Text(rule_activation(rule, defaults).kind), Text(rule.title))
    console.print(table)
    console.print(Text(_ACTIVATION_HELP, style="dim"))
    console.print(Text("Explain a check: fledge rule CODE", style="dim"))


def _activation_line(activation: RuleActivation) -> str:
    """Say in one line when a check runs."""
    if activation.kind == ALWAYS:
        return "Runs: always, whenever its stage runs; ignoring its code does not switch it off."
    if activation.kind == DEFAULT:
        return "Runs: by default; [checks] ignore or --ignore turns it off."
    options = activation_options(activation)
    if activation.kind == SUGGESTION:
        return (
            "Runs: only when selected by its code, family or prefix; to add it to the other "
            f"checks, use {options[0]}. A suggestion never changes the outcome."
        )
    line = (
        f"Runs: only with {activation.command}."
        if activation.command
        else f"Runs: only once configured; set {' or set '.join(options)}."
    )
    return f"{line} {activation.note.replace('`', '')}" if activation.note else line


_TUNING_GROUPS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("Vale", ("vale_",)),
    ("Harper", ("harper_",)),
    ("Hunspell", ("hunspell_",)),
    ("Proselint", ("proselint_",)),
    ("GNU diction", ("diction_",)),
    ("GNU style", ("style_",)),
    ("LanguageTool", ("languagetool_",)),
    ("Typos", ("typos_",)),
)


def _print_tuning_settings(rule: Rule, console: Console) -> None:
    """Print tuning settings as a settings file spells them, grouped by tool when many."""
    if not rule.tuning_settings:
        return
    if len(rule.tuning_settings) <= 6:
        rendered = ", ".join(setting_key(group, field) for group, field in rule.tuning_settings)
        console.print(Text(f"Tuning: {rendered}"))
        return
    grouped: dict[str, list[str]] = {}
    for group, field in rule.tuning_settings:
        label = next(
            (name for name, prefixes in _TUNING_GROUPS if field.startswith(prefixes)),
            "Shared",
        )
        grouped.setdefault(label, []).append(setting_key(group, field))
    console.print(Text("Tuning:"))
    for label, fields in grouped.items():
        console.print(Text(f"  {label}: {', '.join(fields)}"))


def print_rule_explanation(rule: Rule, console: Console, *, defaults: Settings) -> None:
    """Explain one check: what it examines, when it runs, the fix, its page and its name.

    Args:
        rule: The check to explain.
        console: The console that prints the explanation.
        defaults: The settings without any configuration, which decide when it runs.
    """
    console.print(Text(f"{rule.code}: {rule.title}", style="bold"))
    console.print(Text(rule.description))
    console.print(Text(_activation_line(rule_activation(rule, defaults))))
    if guard_options := guard_activation_options(rule):
        console.print(Text(f"Triggered by: {' or '.join(guard_options)}"))
    console.print(Text(f"Applies to: {', '.join(rule_commands(rule))}"))
    review_line = (
        "yes (eligible for accepted_exceptions / suppressions)" if rule.reviewable else "no"
    )
    console.print(Text(f"Reviewable: {review_line}"))
    if rule.optional_tools:
        console.print(Text(f"Optional tools: {', '.join(rule.optional_tools)}"))
    _print_tuning_settings(rule, console)
    console.print(Text(f"Next: {rule.fix}"))
    if rule.reference_url:
        console.print(Text(f"Reference: {rule.reference_url}"))
    # Printed unwrapped, so that a narrow terminal does not split the address.
    console.print(Text(f"Docs: {check_url(rule.code)}"), soft_wrap=True)
    console.print(Text(f"Diagnostic name: {rule.name}"))
