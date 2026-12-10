"""Generated documentation and shipped examples stay consistent with the code."""

from __future__ import annotations

import ast
import dataclasses
import importlib.util
import re
import shlex
import unittest
from typing import Any

import click

from latexprep.cli import cli
from latexprep.core.options.submission_options import DELIVERABLE_KINDS, SubmissionOptions
from latexprep.core.options.workflow_options import (
    MAX_DOCUMENT_NAME_CHARACTERS,
    MAX_DOCUMENTS,
    DocumentOptions,
    WorkflowOptions,
)
from latexprep.core.rules.rules import BY_CODE, OPERATIONAL_RULE_NAMES, RULES
from latexprep.core.setting_choices import OPTIONAL_TOOLS
from latexprep.core.settings import (
    FORMATTING_KEYS,
    OPTION_GROUP_TABLES,
    OPTION_TYPES,
    SHARED_TABLES,
    Settings,
)
from latexprep.workflow.config_loader import load_settings
from tests import REPO_ROOT

ROOT = REPO_ROOT


def _generator():
    """Load ``scripts/generate_check_docs.py`` as a module.

    Returns:
        The executed ``generate_check_docs`` module.
    """
    spec = importlib.util.spec_from_file_location(
        "generate_check_docs", ROOT / "scripts" / "generate_check_docs.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _defined_tests() -> tuple[set[str], dict[str, set[str]]]:
    """Collect every test function name in ``tests/`` and the methods of each class.

    Returns:
        The names of all functions and methods that start with ``test``, and the names of
        the methods of each class by class name; classes of the same name are merged.
    """
    names: set[str] = set()
    methods: dict[str, set[str]] = {}
    for path in sorted((ROOT / "tests").rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.ClassDef):
                methods.setdefault(node.name, set()).update(
                    item.name
                    for item in node.body
                    if isinstance(item, ast.FunctionDef | ast.AsyncFunctionDef)
                )
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and node.name.startswith(
                "test"
            ):
                names.add(node.name)
    return names, methods


class DocumentationTests(unittest.TestCase):
    """Documentation links, the check catalogue, the agent skill, quoted test names and examples."""

    def test_documentation_links_match_the_documentation_url_of_the_project(self) -> None:
        import tomllib

        from latexprep.core.documentation_links import (
            CONFIGURATION_GUIDE,
            DOCUMENTATION_URL,
            EDITOR_GUIDE,
            INSTALLATION_GUIDE,
        )

        with (ROOT / "pyproject.toml").open("rb") as stream:
            declared = tomllib.load(stream)["project"]["urls"]["Documentation"]
        self.assertEqual(DOCUMENTATION_URL, declared)
        self.assertEqual(INSTALLATION_GUIDE, declared + "installation.html")
        self.assertEqual(CONFIGURATION_GUIDE, declared + "configuration.html")
        self.assertEqual(EDITOR_GUIDE, declared + "editor-integration.html")
        self.assertTrue((ROOT / "docs" / "editor-integration.md").is_file())

    def test_check_catalogue_table_matches_registered_rules(self) -> None:
        generator = _generator()
        current = generator.DOCUMENT.read_text(encoding="utf-8")
        self.assertEqual(
            current,
            generator.render(current),
            "docs/checks.md is out of date; run scripts/generate_check_docs.py",
        )

    def test_check_catalogue_lists_every_code_once(self) -> None:
        from latexprep.core.rules.rules import RULES

        catalogue = (ROOT / "docs" / "checks.md").read_text(encoding="utf-8")
        rows = re.findall(r"^\| `([A-Z]{3}\d{3})` \|", catalogue, flags=re.MULTILINE)
        self.assertCountEqual(rows, [rule.code for rule in RULES])

    @unittest.skipUnless(
        importlib.util.find_spec("myst_parser"), "needs MyST-Parser from the docs extra"
    )
    def test_check_catalogue_renders_rule_texts_exactly_as_written(self) -> None:
        """Check that MyST shows each rule's plain text literally in the catalogue.

        Rule texts hold LaTeX and paths, such as display-math brackets, ``<main>.bbl`` and
        TeX quotes, which unescaped Markdown would turn into escapes, HTML tags or code.
        """
        from docutils import nodes
        from docutils.core import publish_doctree
        from myst_parser.parsers.docutils_ import Parser

        from latexprep.core.rules.rules import RULES

        doctree = publish_doctree(
            (ROOT / "docs" / "checks.md").read_text(encoding="utf-8"),
            parser=Parser(),
            settings_overrides={"report_level": 5},
        )
        self.assertEqual(list(doctree.findall(nodes.raw)), [], "raw HTML in the catalogue")
        rows = {}
        for row in doctree.findall(nodes.row):
            cells = [entry.astext() for entry in row.findall(nodes.entry)]
            rows[cells[0]] = cells
        for rule in RULES:
            with self.subTest(code=rule.code):
                cells = rows[rule.code]
                plain = [" ".join(text.split()) for text in (rule.title, rule.description)]
                self.assertEqual(cells[1], f"{plain[0]}. {plain[1]}")
                self.assertEqual(cells[-1], " ".join(rule.fix.split()))
        self.assertIn(r"\[ ... \]", rows["STY102"][-1])
        self.assertIn("Write ``word'' or use", rows["STY304"][-1])
        self.assertIn(r"/Users/<name>/, /home/<name>/ or C:\Users\<name>\ ", rows["PRV104"][1])
        self.assertIn("ships the <main>.bbl", rows["TEX009"][-1])

    def test_check_catalogue_names_both_pdf207_settings_in_their_own_scope(self) -> None:
        catalogue = (ROOT / "docs" / "checks.md").read_text(encoding="utf-8")
        [row] = [line for line in catalogue.splitlines() if line.startswith("| `PDF207` |")]
        self.assertIn(
            " | `match_source_pdf_metadata` or `expected_metadata` in `pdf_checks`. ", row
        )

    def test_catalogue_distinguishes_tuning_fields_combinations_and_commands(self) -> None:
        catalogue = (ROOT / "docs" / "checks.md").read_text(encoding="utf-8")
        for code, expected in (
            ("PDF205", " | `min_page_ink_ratio` in `pdf_checks` | "),
            ("PDF215", " | `min_text_contrast` and `contrast_background_rgb` in `pdf_checks` | "),
            (
                "PDF310",
                "`raster_regions` and `min_raster_region_coverage` in `rendered_pdf_artwork` or "
                "`raster_regions` and `min_raster_region_coverage` in `included_figure_artwork`",
            ),
            ("FMT001", " | `fledge fmt`. No setting switches on this diagnostic."),
        ):
            with self.subTest(code=code):
                [row] = [
                    line for line in catalogue.splitlines() if line.startswith(f"| `{code}` |")
                ]
                self.assertIn(expected, row)

    def test_agent_skill_uses_existing_commands_and_options(self) -> None:
        import re

        import click

        from latexprep.cli import cli

        skill = (ROOT / "skills" / "fledge" / "SKILL.md").read_text(encoding="utf-8")
        self.assertTrue(skill.startswith("---\nname: fledge\ndescription: "))
        invocations = re.findall(r"`(fledge [^`]+)`", skill)
        self.assertGreater(len(invocations), 5)
        for invocation in invocations:
            with self.subTest(invocation=invocation):
                words = invocation.split()[1:]
                command: click.Command = cli
                while isinstance(command, click.Group) and words and words[0] in command.commands:
                    command = command.commands[words.pop(0)]
                options = {"--help", "-h"}
                for parameter in command.params:
                    options.update(getattr(parameter, "opts", ()))
                    options.update(getattr(parameter, "secondary_opts", ()))
                if command is cli:
                    options.add("--version")
                for word in words:
                    if word.startswith("-"):
                        self.assertIn(word, options, f"{invocation}: unknown option {word}")

    def test_test_names_quoted_in_the_published_docs_exist(self) -> None:
        """Check that every test name quoted in the published docs exists.

        The backlog and development notes name tests as evidence; a rename must update them.
        """
        names, methods = _defined_tests()
        quoted = re.compile(r"(?<![\w/.<])(?:([A-Z]\w+)\.)?(test_[a-z0-9_]+)(?!\w)")
        checked = 0
        for path in sorted((ROOT / "docs").glob("*.md")):
            text = path.read_text(encoding="utf-8")
            for match in quoted.finditer(text):
                if text.startswith(".py", match.end()):
                    continue  # a test file name such as test_source.py, not a test
                owner, name = match.groups()
                checked += 1
                with self.subTest(document=path.name, test=match.group(0)):
                    known = names if owner is None else methods.get(owner, set())
                    self.assertTrue(
                        name in known, f"{path.name} quotes {match.group(0)}, which does not exist"
                    )
        self.assertGreater(checked, 40, "the docs no longer quote tests; is the pattern stale?")

    def test_shipped_example_settings_load(self) -> None:
        for path in sorted((ROOT / "examples").glob("*.toml")):
            with self.subTest(path=path.name):
                load_settings(path, {})

    def test_all_generated_documentation_is_up_to_date(self) -> None:
        generator = _generator()
        for path, renderer in generator.TARGETS:
            with self.subTest(path=str(path.relative_to(ROOT))):
                current = path.read_text(encoding="utf-8")
                self.assertEqual(
                    current,
                    renderer(current),
                    f"{path.relative_to(ROOT)} is out of date; run scripts/generate_check_docs.py",
                )
        catalogue = (ROOT / "docs" / "checks.md").read_text(encoding="utf-8")
        op_rows = re.findall(
            r"^\| `([a-z][a-z0-9_]+\.[a-z0-9_]+)` \|", catalogue, flags=re.MULTILINE
        )
        self.assertCountEqual(op_rows, sorted(OPERATIONAL_RULE_NAMES))

    def test_every_settings_field_has_attribute_doc_and_appears_in_settings_reference(self) -> None:
        settings_gen = _generator()._SETTINGS_GEN
        for cls in settings_gen.all_documented_option_classes():
            with self.subTest(cls=cls.__name__):
                docs = settings_gen.parse_attribute_docs(cls)
                for field_obj in dataclasses.fields(cls):
                    if field_obj.name.startswith("_"):
                        continue
                    self.assertTrue(docs.get(field_obj.name), f"{cls.__name__}.{field_obj.name}")
        reference = (ROOT / "docs" / "settings-reference.md").read_text(encoding="utf-8")
        _assert_settings_reference_covers_all_fields(self, reference, settings_gen)
        if importlib.util.find_spec("myst_parser"):
            from docutils import nodes
            from docutils.core import publish_doctree
            from myst_parser.parsers.docutils_ import Parser

            doctree = publish_doctree(
                reference, parser=Parser(), settings_overrides={"report_level": 5}
            )
            self.assertEqual(list(doctree.findall(nodes.raw)), [], "raw HTML in settings reference")

    def test_settings_reference_uses_toml_words_rather_than_python_names(self) -> None:
        # TOML has no null and no tuples, and a reader cannot look up a Python name: the
        # Attributes docstrings say "unset" and state limits as numbers.
        reference = (ROOT / "docs" / "settings-reference.md").read_text(encoding="utf-8")
        python_names = [
            "`None`",
            "`Settings`",
            *sorted(cls.__name__ for cls in OPTION_TYPES.values()),
        ]
        for name in python_names:
            with self.subTest(name=name):
                self.assertNotIn(name, reference)
        constants = re.findall(r"`[A-Z][A-Z0-9]*_[A-Z0-9_]+`", reference)
        self.assertEqual(constants, [], "Python constants in the settings reference")
        self.assertIsNone(re.search(r"\btuples?\b", reference), "tuple in the settings reference")
        # A Python tuple such as ("Vale",) is a parse error when copied into fledge.toml.
        tuple_literals = re.findall(r"`\([^`]*,[^`]*\)`", reference)
        self.assertEqual(tuple_literals, [], "Python tuple literals in the settings reference")

    def test_settings_docstrings_state_the_current_limits_and_deliverable_kinds(self) -> None:
        # The settings reference shows numbers rather than constant names, so the
        # Attributes docstrings repeat these values by hand and must follow the constants.
        parse = _generator()._SETTINGS_GEN.parse_attribute_docs
        documents_doc = parse(WorkflowOptions)["documents"]
        self.assertRegex(documents_doc, rf"\b{MAX_DOCUMENTS}\b")
        name_doc = parse(DocumentOptions)["name"]
        self.assertRegex(name_doc, rf"\b{MAX_DOCUMENT_NAME_CHARACTERS}\b")
        deliverables_doc = parse(SubmissionOptions)["required_deliverables"]
        for kind in DELIVERABLE_KINDS:
            with self.subTest(kind=kind):
                self.assertIn(f"`{kind}`", deliverables_doc)

    def test_all_published_docs_use_existing_cli_commands_and_options(self) -> None:
        doc_paths = [
            *(p for p in sorted((ROOT / "docs").glob("*.md")) if p.name != "changelog.md"),
            ROOT / "skills" / "fledge" / "SKILL.md",
        ]
        checked = 0
        for path in doc_paths:
            for invocation in _doc_cli_invocations(path.read_text(encoding="utf-8")):
                checked += 1
                with self.subTest(document=path.name, invocation=invocation):
                    _assert_valid_cli_invocation(self, invocation)
        self.assertGreater(checked, 60, "expected published docs to contain CLI invocations")

    def test_every_public_cli_option_is_documented(self) -> None:
        docs_text = "\n".join(
            path.read_text(encoding="utf-8")
            for path in sorted((ROOT / "docs").glob("*.md"))
            if path.name != "changelog.md"
        )
        for command_name, option in _iter_public_cli_options(cli):
            with self.subTest(command=command_name, option=option):
                self.assertIn(
                    option, docs_text, f"{command_name} option {option} is not documented in docs/"
                )

    def test_every_rule_code_referenced_in_docs_presets_and_examples_exists(self) -> None:
        code_pattern = re.compile(
            r"\b(?:TEX|MAN|BIB|BLD|STY|CHK|PRV|PKG|PDF|NET|CMP|FMT|RPT)\d{3}\b"
        )
        targets = [
            *sorted((ROOT / "docs").glob("*.md")),
            ROOT / "skills" / "fledge" / "SKILL.md",
            *sorted((ROOT / "src" / "latexprep" / "presets").glob("*.toml")),
            *sorted((ROOT / "examples").glob("*.toml")),
        ]
        for path in targets:
            text = path.read_text(encoding="utf-8")
            for match in code_pattern.finditer(text):
                code = match.group(0)
                with self.subTest(path=str(path.relative_to(ROOT)), code=code):
                    self.assertIn(code, BY_CODE, f"{path.name} references unknown code {code}")

    def test_rule_texts_reference_only_existing_settings(self) -> None:
        table_fields = _valid_table_fields()
        ref_pattern = re.compile(
            r"\b(" + "|".join(sorted(table_fields)) + r")\.([a-z][a-z0-9_]*)\b"
        )
        for rule in RULES:
            for text in (rule.description, rule.fix):
                for match in ref_pattern.finditer(text):
                    table_name, field_name = match.groups()
                    with self.subTest(code=rule.code, ref=match.group(0)):
                        self.assertIn(
                            field_name,
                            table_fields[table_name],
                            f"{rule.code} references unknown setting {table_name}.{field_name}",
                        )

    def test_every_optional_tool_is_documented_in_installation_guide(self) -> None:
        guide = (ROOT / "docs" / "installation.md").read_text(encoding="utf-8")
        for tool in sorted(OPTIONAL_TOOLS | {"biber"}):
            with self.subTest(tool=tool):
                self.assertIn(f"| `{tool}` |", guide)


def _assert_settings_reference_covers_all_fields(
    test: unittest.TestCase, reference: str, settings_gen: Any
) -> None:
    """Assert every top-level setting, table key and nested record field is documented."""
    for name in Settings().top_level_values():
        if name not in OPTION_TYPES:
            test.assertIn(f"| `{name}` |", reference)
    for table_name, names in _valid_table_fields().items():
        test.assertIn(f"### `[{table_name}]`", reference)
        for name in names:
            test.assertIn(f"| `{name}` |", reference)
    for record_name, record_cls in settings_gen.nested_record_classes().items():
        test.assertIn(f"### {record_name}", reference)
        for field_obj in dataclasses.fields(record_cls):
            if field_obj.name.startswith("_"):
                continue
            test.assertIn(f"| `{field_obj.name}` |", reference)


def _valid_table_fields() -> dict[str, set[str]]:
    """Map each TOML table name to the valid setting keys accepted inside it."""
    table_fields: dict[str, set[str]] = {}
    for table_name, cls in OPTION_GROUP_TABLES.items():
        names = {item.name for item in dataclasses.fields(cls) if not item.name.startswith("_")}
        if table_name == "formatting_options":
            names -= set(FORMATTING_KEYS)
        table_fields[table_name] = names
    for group_name, table_name in SHARED_TABLES.items():
        table_fields[table_name] |= {
            item.name
            for item in dataclasses.fields(OPTION_TYPES[group_name])
            if not item.name.startswith("_")
        }
    return table_fields


def _doc_cli_invocations(text: str) -> list[str]:
    """Extract inline backtick and fenced ``sh`` ``fledge ...`` invocations from Markdown."""
    invocations = list(re.findall(r"`(fledge [^`]+)`", text))
    for block in re.findall(r"```sh\n(.*?)```", text, flags=re.DOTALL):
        for raw_line in block.replace("\\\n", " ").splitlines():
            line = raw_line.strip()
            if line.startswith("fledge "):
                invocations.append(re.split(r"\s(?:\|\||&&|\||;|#)", line, maxsplit=1)[0])
    return invocations


def _assert_valid_cli_invocation(test: unittest.TestCase, invocation: str) -> None:
    """Assert that a documented ``fledge ...`` command and all its flags exist in ``cli``."""
    words = shlex.split(invocation)[1:]
    if not words or words[0] in {"COMMAND", "..."}:
        return
    command: click.Command = cli
    index = 0
    while (
        isinstance(command, click.Group) and index < len(words) and words[index] in command.commands
    ):
        command = command.commands[words[index]]
        index += 1
    if command is cli and not words[0].startswith("-"):
        test.fail(f"{invocation}: unknown subcommand {words[0]!r}")
    options = {"--help", "-h"}
    for parameter in command.params:
        options.update(getattr(parameter, "opts", ()))
        options.update(getattr(parameter, "secondary_opts", ()))
    if command is cli:
        options.add("--version")
    for word in words[index:]:
        if word.startswith("-") and word != "--":
            flag = word.split("=", 1)[0]
            test.assertIn(flag, options, f"{invocation}: unknown option {flag}")


def _iter_public_cli_options(command: click.Command, prefix: str = "") -> list[tuple[str, str]]:
    """Collect ``(command_path, long_option)`` pairs across the Click command tree."""
    name = f"{prefix} {command.name}".strip()
    found: list[tuple[str, str]] = []
    for parameter in command.params:
        if isinstance(parameter, click.Option):
            found.extend(
                (name, opt)
                for opt in (*parameter.opts, *parameter.secondary_opts)
                if opt.startswith("--")
            )
    if isinstance(command, click.Group):
        for subcommand in command.commands.values():
            found.extend(_iter_public_cli_options(subcommand, name))
    return found


if __name__ == "__main__":
    unittest.main()
