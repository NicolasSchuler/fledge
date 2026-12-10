"""The shape of one catalogued check; data-only ``*_rules.py`` modules build these.

Owns the immutable ``Rule`` and ``SettingTrigger`` data models and
``RULE_SCHEMA_VERSION`` shared across the central check catalogue, check-selection
projection, coverage hints, documentation generation, and ``fledge rules``/``fledge rule``
JSON serialization.

Does not own: populating the catalogue (``rules`` and ``*_rules.py``), validating
selectors (``check_selection``), or applying triggers to ``Settings`` (``check_policy``).
"""

from __future__ import annotations

from dataclasses import dataclass

# Increases only when a field of the JSON output of ``fledge rules`` or ``fledge rule`` is
# removed, renamed or changes meaning; new fields may appear within a version.
RULE_SCHEMA_VERSION = 1


@dataclass(frozen=True, slots=True)
class SettingTrigger:
    """One settings group and its activating fields for a configurable check.

    Attributes:
        group: The attribute name of the option group on ``Settings``, or ``None`` for
            top-level settings.
        fields: Pairs of ``(field_name, disabled_value)`` that activate the check and are
            reset together when check selection disables it.
        required: Field names from ``fields`` that must be configured together as one
            alternative in the rule catalogue; when empty, each field in ``fields`` is
            advertised as its own alternative.
        catalogue_only: Whether the trigger is advertised in the rule catalogue without
            participating in check-selection resets or ``opt_in_activation()``.
        online_gate: Whether the catalogue also requires ``online`` in the same group
            alongside ``fields`` to activate the check.
    """

    group: str | None = None
    fields: tuple[tuple[str, object], ...] = ()
    required: tuple[str, ...] = ()
    catalogue_only: bool = False
    online_gate: bool = False


@dataclass(frozen=True, slots=True, kw_only=True)
class Rule:
    """One catalogued check.

    ``mandatory``, ``reviewable``, ``not_checked_area``, ``suggestion``, ``triggers``,
    ``enabled_by_command``, ``default_observation``, ``activation_note``, ``optional_tools``
    and ``tuning_settings`` are facts about how the rule is treated, so no module keeps a list
    of codes of its own.

    Attributes:
        code: The stable public identifier (``TEX001``), never reused.
        name: The descriptive dotted name reports carry.
        title: The short title shown in the list of checks and in an explanation.
        description: What the check examines and what it cannot establish.
        tests: The dotted ids (``tests.test_module.Class.test_name``) of the tests that
            demonstrate the behaviour; a test verifies that each one exists. They document
            the check for developers and are shown only in the JSON form of
            ``fledge rule``.
        fix: The generic next step for a failure of this check; a finding may carry a more
            specific suggestion, which takes precedence.
        aliases: Former names that still resolve.
        mandatory: Marks a guard whose finding check selection never removes: ignoring its
            code does not switch it off.
        reviewable: Marks a check whose failure an explicit review decision may suppress
            or accept.
        not_checked_area: The opt-in area (``coverage_hints``) that a run reports as not
            checked while none of the area's checks is configured.
        suggestion: Marks optional advice. Its findings have the ``suggestion`` severity,
            never change the outcome or the exit code, are reported in a section of their
            own, and appear only when a selector other than ``ALL`` selects the rule.
        reference_url: A page that explains the advice or the convention behind the
            check, shown by ``fledge rule CODE``.
        triggers: Configuration triggers that activate the check and reset it when
            unselected.
        enabled_by_command: Dedicated command that reports an opt-in diagnostic without a
            setting (for example ``"fledge fmt"``).
        default_observation: Whether the check already runs by default as an observation
            and its trigger only adds a policy threshold (for example ``BLD105``).
        activation_note: Operational qualifier shown in the rule catalogue and docs, with
            Markdown inline code where appropriate.
        optional_tools: Optional external executables (beyond core TeX and Poppler) that
            the check runs when enabled, such as ``("qpdf",)`` or ``("mutool",)``.
        tuning_settings: Companion ``(group, field_name)`` settings (``group`` is ``None``
            for top-level settings) that adjust how the check runs without activating it on
            their own. The group is an option group of ``Settings``, which is not always
            the TOML table; ``settings.setting_key`` spells the name a settings file uses.
    """

    code: str
    name: str
    title: str
    description: str
    tests: tuple[str, ...]
    fix: str
    aliases: tuple[str, ...] = ()
    mandatory: bool = False
    reviewable: bool = False
    not_checked_area: str | None = None
    suggestion: bool = False
    reference_url: str | None = None
    triggers: tuple[SettingTrigger, ...] = ()
    enabled_by_command: str | None = None
    default_observation: bool = False
    activation_note: str = ""
    optional_tools: tuple[str, ...] = ()
    tuning_settings: tuple[tuple[str | None, str], ...] = ()

    def to_dict(self) -> dict[str, object]:
        """Return the rule as plain data for ``fledge rules --json`` and ``fledge rule --json``."""
        return {
            "code": self.code,
            "name": self.name,
            "title": self.title,
            "description": self.description,
            "tests": self.tests,
            "fix": self.fix,
            "aliases": self.aliases,
            "mandatory": self.mandatory,
            "reviewable": self.reviewable,
            "not_checked_area": self.not_checked_area,
            "suggestion": self.suggestion,
            "reference_url": self.reference_url,
        }
