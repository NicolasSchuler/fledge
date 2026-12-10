"""Declarative ``Rule.triggers`` contracts: settings parity, JSON secrecy and catalogue sync.

Verifies that every ``SettingTrigger`` declared on ``RULES`` references valid settings
fields and valid disabled values, that internal trigger metadata never leaks into public
JSON rule payloads, and that ``check_policy.opt_in_activation()`` and
``rule_catalogue.rule_activation()`` stay consistent with ``Rule.triggers`` across all
registered rules.
"""

from __future__ import annotations

import unittest
from collections.abc import Iterable
from dataclasses import is_dataclass, replace

from latexprep.checks.pdf.structure_checks import _object_rules
from latexprep.cli.command_settings import suggest_selectors
from latexprep.cli.rule_catalogue_view import rule_payload
from latexprep.core.options.pdf_artwork_options import DRAWING_TRACE_RULES, ArtworkRule
from latexprep.core.options.pdf_check_options import (
    INK_COVERAGE_RULES,
    OBJECT_STRUCTURE_RULES,
    PAINT_TRACE_RULES,
    TEXT_GEOMETRY_RULES,
)
from latexprep.core.options.structure_options import StructureOptions
from latexprep.core.rules.chktex_rules import CHKTEX_WARNING
from latexprep.core.rules.pdf_rule_names import PdfRule
from latexprep.core.rules.rule_definition import Rule, SettingTrigger
from latexprep.core.rules.rules import BY_CODE, BY_NAME, RULES
from latexprep.core.setting_choices import OPTIONAL_TOOLS
from latexprep.core.settings import TOP_LEVEL_FIELDS, Settings
from latexprep.workflow.check_policy import opt_in_activation
from latexprep.workflow.job_context import JobCommand
from latexprep.workflow.rule_catalogue import (
    ALWAYS,
    DEFAULT,
    OPT_IN,
    SUGGESTION,
    command_runs_rule,
    rule_activation,
)

# Fields whose defaults are enabled out of the box rather than equal to their disabled value.
EXPECTED_DEFAULT_ENABLED_TRIGGERS: frozenset[tuple[str, str | None, str]] = frozenset(
    {
        ("BIB101", "bibliography_checks", "check_citation_coverage"),
        ("BIB102", "bibliography_checks", "check_uncited_entries"),
        ("BIB105", "bibliography_checks", "check_page_ranges"),
        ("BIB106", "bibliography_checks", "check_urls"),
    }
)

INTERNAL_TRIGGER_FIELDS: frozenset[str] = frozenset(
    {
        "triggers",
        "enabled_by_command",
        "default_observation",
        "activation_note",
        "tuning_settings",
    }
)


def _expected_alternatives(rule: Rule) -> tuple[tuple[str | None, tuple[str, ...]], ...]:
    """Derive the expected ``RuleActivation.settings`` alternatives from ``rule.triggers``.

    Args:
        rule: The rule definition to inspect.

    Returns:
        Ordered ``(group, field_names)`` pairs matching ``rule_catalogue.rule_activation``.
    """
    if rule.default_observation:
        return ()
    alternatives: list[tuple[str | None, tuple[str, ...]]] = []
    for trigger in rule.triggers:
        if trigger.required:
            alternatives.append((trigger.group, trigger.required))
        elif trigger.online_gate:
            field_names = tuple(name for name, _ in trigger.fields)
            if "online" not in field_names:
                field_names = (*field_names, "online")
            alternatives.append((trigger.group, field_names))
        else:
            alternatives.extend((trigger.group, (name,)) for name, _ in trigger.fields)
    return tuple(alternatives)


def _is_enabled_by_default(rule: Rule, defaults: Settings, top_level: dict[str, object]) -> bool:
    """Return whether any trigger alternative of ``rule`` is already active in ``defaults``."""
    for trigger in rule.triggers:
        fields_map = dict(trigger.fields)
        if trigger.required:
            groups = [(name, fields_map[name]) for name in trigger.required]
            if _all_differ_from_disabled(trigger.group, groups, defaults, top_level):
                return True
        elif trigger.online_gate:
            groups = [*trigger.fields, ("online", False)]
            if _all_differ_from_disabled(trigger.group, groups, defaults, top_level):
                return True
        else:
            for field_name, disabled in trigger.fields:
                if _all_differ_from_disabled(
                    trigger.group, [(field_name, disabled)], defaults, top_level
                ):
                    return True
    return False


def _all_differ_from_disabled(
    group: str | None,
    pairs: list[tuple[str, object]],
    defaults: Settings,
    top_level: dict[str, object],
) -> bool:
    """Return whether every ``(field_name, disabled_value)`` differs from its default."""
    for field_name, disabled in pairs:
        current = (
            top_level[field_name]
            if group is None
            else getattr(getattr(defaults, group), field_name)
        )
        if current == disabled:
            return False
    return True


def _validate_top_level_trigger(
    test: unittest.TestCase,
    rule: Rule,
    trigger: SettingTrigger,
    defaults: Settings,
    top_level: dict[str, object],
    default_enabled: set[tuple[str, str | None, str]],
) -> None:
    """Validate a top-level ``SettingTrigger`` against ``defaults``."""
    for field_name, disabled_value in trigger.fields:
        test.assertIn(
            field_name,
            top_level,
            f"{rule.code}: top-level trigger field {field_name!r} missing from Settings",
        )
        if not hasattr(defaults, field_name):
            group_name = TOP_LEVEL_FIELDS[field_name]
            test.assertTrue(
                hasattr(getattr(defaults, group_name), field_name),
                f"{rule.code}: flattened field {field_name!r} missing from {group_name}",
            )
        if top_level[field_name] != disabled_value:
            default_enabled.add((rule.code, None, field_name))
        updated = defaults.with_top_level_values({field_name: disabled_value})
        test.assertIsInstance(updated, Settings)


def _validate_group_trigger(
    test: unittest.TestCase,
    rule: Rule,
    trigger: SettingTrigger,
    defaults: Settings,
    default_enabled: set[tuple[str, str | None, str]],
) -> None:
    """Validate a grouped ``SettingTrigger`` against its option dataclass on ``defaults``."""
    assert trigger.group is not None
    test.assertTrue(
        hasattr(defaults, trigger.group),
        f"{rule.code}: group {trigger.group!r} missing from Settings",
    )
    group_options = getattr(defaults, trigger.group)
    test.assertTrue(
        is_dataclass(group_options) and not isinstance(group_options, type),
        f"{rule.code}: Settings.{trigger.group} must be an option dataclass instance",
    )
    for field_name, disabled_value in trigger.fields:
        test.assertTrue(
            hasattr(group_options, field_name),
            f"{rule.code}: field {field_name!r} missing from {trigger.group}",
        )
        if getattr(group_options, field_name) != disabled_value:
            default_enabled.add((rule.code, trigger.group, field_name))
        replaced_group = replace(group_options, **{field_name: disabled_value})
        updated_settings = replace(defaults, **{trigger.group: replaced_group})
        test.assertIsInstance(updated_settings, Settings)


class RuleTriggerIntegrityTests(unittest.TestCase):
    """Every ``SettingTrigger`` on ``RULES`` is well formed and matches ``Settings``."""

    def test_triggers_reference_valid_settings_and_disabled_values(self) -> None:
        defaults = Settings()
        top_level = defaults.top_level_values()
        default_enabled: set[tuple[str, str | None, str]] = set()
        seen_disabled: dict[tuple[str | None, str], object] = {}

        for rule in RULES:
            for trigger in rule.triggers:
                with self.subTest(code=rule.code, group=trigger.group):
                    self._check_trigger_shape(rule, trigger, defaults)
                    if trigger.group is None:
                        _validate_top_level_trigger(
                            self, rule, trigger, defaults, top_level, default_enabled
                        )
                    else:
                        _validate_group_trigger(self, rule, trigger, defaults, default_enabled)
                    if not trigger.catalogue_only:
                        for field_name, disabled_value in trigger.fields:
                            key = (trigger.group, field_name)
                            if key in seen_disabled:
                                self.assertEqual(seen_disabled[key], disabled_value)
                            seen_disabled[key] = disabled_value

        self.assertEqual(default_enabled, EXPECTED_DEFAULT_ENABLED_TRIGGERS)

    def _check_trigger_shape(self, rule: Rule, trigger: SettingTrigger, defaults: Settings) -> None:
        """Check field uniqueness, ``required`` subsetting and ``online_gate`` invariants."""
        self.assertTrue(trigger.fields, f"{rule.code}: SettingTrigger has no fields")
        field_names = [name for name, _ in trigger.fields]
        self.assertTrue(all(isinstance(name, str) and name for name in field_names))
        self.assertEqual(len(field_names), len(set(field_names)))

        if trigger.required:
            self.assertEqual(len(trigger.required), len(set(trigger.required)))
            self.assertTrue(set(trigger.required).issubset(field_names))

        if trigger.online_gate:
            self.assertIsNotNone(trigger.group)
            assert trigger.group is not None
            group_options = getattr(defaults, trigger.group)
            self.assertTrue(hasattr(group_options, "online"))
            self.assertIsInstance(group_options.online, bool)


class RuleTriggerSerializationAndSyncTests(unittest.TestCase):
    """JSON serialization secrecy and agreement with policy and catalogue classifiers."""

    def test_rule_json_outputs_do_not_leak_internal_trigger_fields(self) -> None:
        defaults = Settings()
        for rule in RULES:
            with self.subTest(code=rule.code):
                raw_dict = rule.to_dict()
                cli_payload = rule_payload(rule, defaults)
                self.assertEqual(set(raw_dict) & INTERNAL_TRIGGER_FIELDS, set())
                self.assertEqual(set(cli_payload) & INTERNAL_TRIGGER_FIELDS, set())
                self.assertNotIn("optional_tools", raw_dict)
                self.assertIn("commands", cli_payload)
                self.assertIn("optional_tools", cli_payload)

    def test_opt_in_activation_matches_non_catalogue_only_triggers(self) -> None:
        expected = {
            rule.code: [
                (trigger.group, dict(trigger.fields))
                for trigger in rule.triggers
                if not trigger.catalogue_only
            ]
            for rule in RULES
            if any(not trigger.catalogue_only for trigger in rule.triggers)
        }
        self.assertEqual(opt_in_activation(), expected)

    def test_rule_activation_agrees_with_rule_triggers_across_all_rules(self) -> None:
        defaults = Settings()
        top_level = defaults.top_level_values()
        self.assertEqual(len(RULES), 313)

        for rule in RULES:
            with self.subTest(code=rule.code):
                activation = rule_activation(rule, defaults)
                if rule.mandatory:
                    self.assertEqual(activation.kind, ALWAYS)
                    self.assertEqual(activation.settings, ())
                elif rule.suggestion:
                    self.assertEqual(activation.kind, SUGGESTION)
                    self.assertEqual(activation.selection, f"--select ALL --select {rule.code}")
                elif rule.enabled_by_command:
                    self.assertEqual(activation.kind, OPT_IN)
                    self.assertEqual(activation.command, rule.enabled_by_command)
                    self.assertEqual(activation.note, rule.activation_note)
                elif (
                    rule.default_observation
                    or not rule.triggers
                    or _is_enabled_by_default(rule, defaults, top_level)
                ):
                    self.assertEqual(activation.kind, DEFAULT)
                    self.assertEqual(activation.settings, ())
                else:
                    self.assertEqual(activation.kind, OPT_IN)
                    self.assertEqual(activation.settings, _expected_alternatives(rule))
                    self.assertEqual(activation.note, rule.activation_note)

    def test_optional_tools_and_tuning_settings_are_valid_and_agree_with_adapters(self) -> None:
        defaults = Settings()
        top_level = defaults.top_level_values()
        known_tools = OPTIONAL_TOOLS | {"biber"}
        for rule in RULES:
            with self.subTest(code=rule.code):
                self.assertEqual(len(rule.optional_tools), len(set(rule.optional_tools)))
                self.assertTrue(set(rule.optional_tools) <= known_tools)
                self.assertEqual(len(rule.tuning_settings), len(set(rule.tuning_settings)))
                trigger_keys = {
                    (trigger.group, name) for trigger in rule.triggers for name, _ in trigger.fields
                }
                for group, field_name in rule.tuning_settings:
                    self.assertNotIn((group, field_name), trigger_keys)
                    if group is None:
                        self.assertIn(field_name, top_level)
                    else:
                        self.assertTrue(hasattr(getattr(defaults, group), field_name))

        structure_qpdf = set(
            _object_rules(
                StructureOptions(
                    require_structure_tree=True,
                    check_table_structure=True,
                    check_link_structure=True,
                    require_figure_alt=True,
                    check_structure_references=True,
                )
            )
        )
        expected_adapter_tools: tuple[tuple[str, Iterable[str]], ...] = (
            ("pdftohtml", TEXT_GEOMETRY_RULES),
            (
                "qpdf",
                (
                    *OBJECT_STRUCTURE_RULES,
                    PdfRule.STRUCTURAL_INTEGRITY,
                    ArtworkRule.TYPE3_GLYPH_PROGRAMS,
                    *structure_qpdf,
                ),
            ),
            ("mutool", (*PAINT_TRACE_RULES, *DRAWING_TRACE_RULES, ArtworkRule.COLOR_SPACE)),
            ("gs", INK_COVERAGE_RULES),
            ("verapdf", (PdfRule.VERAPDF_CONFORMANCE,)),
            ("chktex", (CHKTEX_WARNING.name,)),
        )
        for tool, rule_names in expected_adapter_tools:
            for rule_name in sorted(rule_names):
                rule = BY_NAME[rule_name]
                with self.subTest(tool=tool, code=rule.code):
                    self.assertIn(tool, rule.optional_tools)

    def test_suggest_flag_matches_all_non_chktex_suggestions(self) -> None:
        for command in (
            JobCommand.INSPECT,
            JobCommand.CHECK,
            JobCommand.PREPARE,
            JobCommand.BIBLIOGRAPHY,
        ):
            with self.subTest(command=command):
                expected = tuple(
                    sorted(
                        rule.code
                        for rule in RULES
                        if rule.suggestion
                        and rule.code != "CHK001"
                        and command_runs_rule(command, rule.code)
                    )
                )
                actual = suggest_selectors(command)
                self.assertEqual(actual, expected)
                self.assertTrue(all(BY_CODE[code].suggestion for code in actual))


if __name__ == "__main__":
    unittest.main()
