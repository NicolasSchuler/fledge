"""Project selected checks onto their activation options before dispatch.

Selection can remove an optional policy, but cannot supply its missing arguments,
grant network permission, cancel a requested edit, or weaken preparation guards.
Operational results (which have no code), explicit inventories and the findings of
mandatory rules (``Rule.mandatory``) always remain visible. Suggestions
(``Rule.suggestion``) are the opposite: they are off unless a selector other than ``ALL``
selects them.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import is_dataclass, replace

from ..core.check_selection import CheckSelection, suggestion_selected
from ..core.findings import DetailKey, Finding
from ..core.rules.rules import BY_NAME, MANDATORY_CODES, RULES
from ..core.setting_choices import OPTIONAL_TOOLS, MissingOptionalTools

# Settings group (None for top-level settings) and the disabled value of each field that
# activates an opt-in check. Names are the TOML setting names; a group is a field of
# ``Settings``, which ``config.toml_table`` maps to the table a settings file uses.
ActivationSection = tuple[str | None, dict[str, object]]
OptInActivation = dict[str, list[ActivationSection]]

# The policies read the settings as ``Settings.top_level_values`` returns them:
# top-level setting names mapped to their values, table names to option objects.
SettingValues = Mapping[str, object]


def opt_in_activation() -> OptInActivation:
    """Map every opt-in check code to the settings fields that activate it.

    A check is configured when any listed field differs from its disabled value.
    A code may be activated from more than one table (figure and PDF artwork).
    Source and PDF identity checks (PRV001/PRV002) share submission identity terms.
    Derived dynamically from ``Rule.triggers`` across ``RULES``.

    Returns:
        Each opt-in check code with its activating fields, as ``OptInActivation``
        describes them.
    """
    activation: OptInActivation = {}
    for rule in RULES:
        sections = [
            (trigger.group, dict(trigger.fields))
            for trigger in rule.triggers
            if not trigger.catalogue_only
        ]
        if sections:
            activation[rule.code] = sections
    return activation


def _current(values: SettingValues, group: str | None, name: str) -> object:
    """Read the current value of one setting.

    Args:
        values: The settings values.
        group: The settings group of the setting, or ``None`` for a top-level setting.
        name: The name of the setting.

    Returns:
        The current value of the setting.
    """
    return values[name] if group is None else getattr(values[group], name)


def configured_opt_in_codes(values: SettingValues) -> frozenset[str]:
    """Find the opt-in checks with an activating field that differs from its disabled value.

    Args:
        values: The settings values.

    Returns:
        The codes of the configured opt-in checks.
    """
    return frozenset(
        code
        for code, sections in opt_in_activation().items()
        if any(
            _current(values, group, name) != disabled
            for group, fields in sections
            for name, disabled in fields.items()
        )
    )


def _disabled_group_fields(
    selection: CheckSelection,
) -> tuple[dict[str, object], dict[str, dict[str, object]]]:
    """Collect disabled values for every activating field whose rules are all unselected.

    A field shared by multiple checks (such as ``submission_checks.identity_terms`` for
    ``PRV001`` and ``PRV002``) is reset only when none of those checks is enabled.

    Args:
        selection: The check selection.

    Returns:
        A pair ``(root_disabled, group_disabled)`` mapping top-level setting names and
        option-group names to the fields that should be reset to their disabled values.
    """
    grouped: dict[str | None, dict[str, tuple[object, list[str]]]] = {}
    for rule in RULES:
        for trigger in rule.triggers:
            if trigger.catalogue_only:
                continue
            group_fields = grouped.setdefault(trigger.group, {})
            for name, disabled in trigger.fields:
                if name in group_fields:
                    group_fields[name][1].append(rule.code)
                else:
                    group_fields[name] = (disabled, [rule.code])

    root_disabled: dict[str, object] = {}
    group_disabled: dict[str, dict[str, object]] = {}
    for group, fields in grouped.items():
        disabled_map = {
            name: disabled
            for name, (disabled, codes) in fields.items()
            if not any(selection.enabled(code) for code in codes)
        }
        if group is None:
            root_disabled = disabled_map
        else:
            group_disabled[group] = disabled_map
    return root_disabled, group_disabled


def unselected_policy_updates(
    values: SettingValues, selection: CheckSelection
) -> dict[str, object]:
    """Compute the replacement values that disable unselected configured policies.

    A table is replaced by a modified copy of its option object. Context shared with a
    selected check is retained. PRV001/PRV002 share identity terms: their individual
    source/PDF dispatchers must also clear terms for their own unselected producer.
    Source heuristics, bibliography parse diagnostics and ordinary build-log findings
    arise during required work and are filtered only after their dependent checks have
    consumed that evidence.

    Args:
        values: The current settings values.
        selection: The check selection.

    Returns:
        The replacement values, keyed like ``values``. Only changed entries are
        returned, so the default ALL policy yields none.
    """
    root_disabled, group_disabled = _disabled_group_fields(selection)
    updates = {name: value for name, value in root_disabled.items() if values[name] != value}
    for group_name, disabled in group_disabled.items():
        current = values[group_name]
        if group_name in {"rendered_pdf_artwork", "included_figure_artwork"} and not any(
            selection.enabled(code) for code in ("PDF302", "PDF303")
        ):
            disabled["figure_regions"] = ()
        changed = {
            name: value for name, value in disabled.items() if getattr(current, name) != value
        }
        if changed:
            if not is_dataclass(current) or isinstance(current, type):
                raise TypeError(f"Settings group {group_name!r} must be a dataclass instance")
            updates[group_name] = replace(current, **changed)
    return updates


def _is_suggestion(finding: Finding) -> bool:
    """Return whether ``finding`` is a suggestion, by its severity or by its rule."""
    rule = BY_NAME.get(finding.rule)
    return finding.is_suggestion or (rule is not None and rule.suggestion)


def _selected_suggestion(finding: Finding, selection: CheckSelection) -> Finding | None:
    """Return a suggestion, with the suggestion severity, when its code is selected explicitly.

    Args:
        finding: A finding that :func:`_is_suggestion` accepts.
        selection: The check selection.

    Returns:
        The finding, or ``None`` when it has no code or is not selected.
    """
    if finding.code is None or not suggestion_selected(selection, finding.code):
        return None
    # A suggestion never changes the outcome, whatever severity its producer gave it.
    return finding if finding.is_suggestion else replace(finding, severity="suggestion")


def _weighted(finding: Finding, selection: CheckSelection) -> Finding:
    """Return a blocking finding of a check listed in ``checks.advisory`` as a warning.

    A mandatory check keeps its weight: what it guards cannot be waived by selection.
    """
    if (
        finding.severity == "error"
        and finding.code is not None
        and finding.code not in MANDATORY_CODES
        and selection.is_advisory(finding.code)
    ):
        return replace(finding, severity="warning")
    return finding


# Rules for which an otherwise-required build tool (such as ``biber``) is purely optional.
_OPTIONAL_TOOL_RULES: dict[str, frozenset[str]] = {
    "bibliography.biber_datamodel": frozenset({"biber"}),
}


def _is_optional_tool_unavailable(finding: Finding) -> bool:
    """Return whether ``finding`` is inconclusive solely because optional tools are missing."""
    if finding.status != "inconclusive":
        return False
    missing = finding.details.get(DetailKey.MISSING_TOOLS)
    if not isinstance(missing, (list, tuple)) or not missing:
        return False
    allowed = OPTIONAL_TOOLS | _OPTIONAL_TOOL_RULES.get(finding.rule, frozenset())
    return all(isinstance(tool, str) and tool in allowed for tool in missing)


def apply_optional_tool_policy(
    findings: Iterable[Finding], policy: MissingOptionalTools
) -> list[Finding]:
    """Adjust inconclusive findings caused by missing optional tools according to ``policy``.

    Under ``"fail"``, findings stay unchanged (blocking checks end the run with exit code 4).
    Under ``"warn"``, blocking missing-optional-tool findings become warnings so the check
    stays visible without blocking. Under ``"skip"``, they become informational skipped
    notes.

    Args:
        findings: The findings to transform.
        policy: The configured ``missing_optional_tools`` policy.

    Returns:
        The adjusted findings, in their original order.
    """
    if policy == "fail":
        return list(findings)
    adjusted: list[Finding] = []
    for finding in findings:
        if not _is_optional_tool_unavailable(finding):
            adjusted.append(finding)
        elif policy == "skip":
            adjusted.append(replace(finding, severity="info", status="skipped"))
        elif finding.severity == "error":
            adjusted.append(replace(finding, severity="warning"))
        else:
            adjusted.append(finding)
    return adjusted


def selected_findings(
    findings: Iterable[Finding],
    selection: CheckSelection,
    *,
    missing_optional_tools: MissingOptionalTools = "fail",
) -> list[Finding]:
    """Keep selected public checks and every mandatory or uncoded diagnostic.

    Consult the selection for any registered code rather than an optional-check
    allowlist, so new rule families cannot silently disappear from reports. A suggestion
    is kept only when a selector other than ``ALL`` selects it (see
    :func:`~latexprep.core.check_selection.suggestion_selected`), and always with the
    ``suggestion`` severity. A check listed in ``checks.advisory`` is kept as a warning,
    so that it never blocks: the outcome of a run, its exit code and whether ``prepare``
    writes the submission are decided on findings that passed through this function.

    Args:
        findings: The findings to filter.
        selection: The check selection.
        missing_optional_tools: How to report missing optional tools (``"fail"``,
            ``"warn"`` or ``"skip"``).

    Returns:
        The findings without a code, those of mandatory rules, those of enabled checks
        and the explicitly selected suggestions, in their original order.
    """
    kept = []
    for finding in findings:
        if _is_suggestion(finding):
            if (suggestion := _selected_suggestion(finding, selection)) is not None:
                kept.append(suggestion)
        elif (
            finding.code is None
            or finding.code in MANDATORY_CODES
            or selection.enabled(finding.code)
        ):
            kept.append(_weighted(finding, selection))
    return apply_optional_tool_policy(kept, missing_optional_tools)
