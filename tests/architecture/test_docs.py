"""Generated documentation and shipped examples stay consistent with the code."""

from __future__ import annotations

import ast
import dataclasses
import importlib.util
import re
import shlex
import tomllib
import unittest
from collections.abc import Iterable
from typing import Any

import click

from latexprep import __version__
from latexprep.cli import cli
from latexprep.core.documentation_links import check_url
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

# The published documentation site, and what test_published_documentation_urls_resolve reads.
PUBLISHED_SITE = "https://nicolasschuler.github.io/fledge/"
PUBLISHED_URL = re.compile(re.escape(PUBLISHED_SITE) + r"([\w./-]*)(?:#([\w-]+))?")
README_IMAGE = re.compile(
    r"https://raw\.githubusercontent\.com/NicolasSchuler/fledge/[^/\s\"'<>()]+/([^\s\"'<>()?#]+)"
)
EXPLICIT_LABEL = re.compile(r"^\(([^()\s]+)\)=$", re.MULTILINE)
# A MyST inline attribute on a code span, such as `TEX005`{#tex005}: the anchor of a check.
INLINE_ID = re.compile(r"`\{#([\w-]+)\}")
# A row of the check catalogue: the code, with its anchor, and the rest of the row.
CATALOGUE_ROW = re.compile(r"^\| `([A-Z]{3}\d{3})`\{#([\w-]+)\} \|(.*)$", re.MULTILINE)
PUBLISHED_TEXT_FILES = (
    "README.md",
    "editors/vscode/README.md",
    "editors/vscode/package.json",
    "skills/fledge/SKILL.md",
    "docs/_static/report.schema.json",
    "install.sh",
    "requirements.md",
    "architecture.md",
    "CONTRIBUTING.md",
)
FROZEN_PUBLISHED_PATHS = (
    "",
    "installation.html",
    "quickstart.html",
    "configuration.html",
    "troubleshooting.html#build-failed",
    "editor-integration.html",
    "checks.html",
    "_static/report.schema.json",
)
FROZEN_README_IMAGES = (
    "docs/_static/logo.png",
    "docs/_static/logo-256.png",
    "docs/_static/hero-inspect.svg",
)
# Where the tagline, the description in pyproject.toml, appears word for word.
TAGLINE_FILES = ("README.md", "docs/index.md", "tests/golden/help/fledge.txt")
# An install line that names a release tag, a raw README image URL pinned to a tag,
# a release tag in backticks, an install line that pins a version of the package on PyPI,
# or the version placeholder in the bug report issue template.
RELEASE_PIN = re.compile(
    r"(?:fledge\.git@|--branch\s+|raw\.githubusercontent\.com/NicolasSchuler/fledge/)"
    r"(v\d+\.\d+\.\d+)\b"
    r"|`(v\d+\.\d+\.\d+)`"
    r"|(?:fledge-latex(?:\[[\w,]+\])?==|fledge,\s+version\s+)(\d+\.\d+\.\d+)\b"
)
# Mentions of an older release that are meant to stay, as (file, tag): none at present.
# Add one only for a sentence about that release itself, never for an install line.
HISTORICAL_TAG_MENTIONS: frozenset[tuple[str, str]] = frozenset()
# The commands page shows each golden help file, which test_golden_outputs.py keeps equal to
# the real --help output, in the section under the label of its command.
COMMANDS_PAGE = ROOT / "docs" / "commands.md"
GOLDEN_HELP_DIRECTORY = ROOT / "tests" / "golden" / "help"
COMMAND_LABEL = re.compile(r"^\(command-([\w-]+)\)=$", re.MULTILINE)
HELP_INCLUDE = re.compile(
    r"^```\{literalinclude\} \.\./tests/golden/help/([\w-]+\.txt)\n:language: text\n```$",
    re.MULTILINE,
)
# Stands for an f-string part that is known only at run time; it ends any address.
RUN_TIME_PART = "\x00"
# A fenced code block that readers paste into a shell, with its body.
SHELL_CODE_BLOCK = re.compile(
    r"^[ \t]*(?P<fence>`{3,}|~{3,})[ \t]*(?:sh|bash|shell|console|zsh)[ \t]*\n"
    r"(?P<body>.*?)^[ \t]*(?P=fence)[ \t]*$",
    re.MULTILINE | re.DOTALL,
)
# The characters after which a shell word starts, so that a "#" there starts a comment.
SHELL_WORD_START = frozenset(" \t;&|()")
# A here-document operator with its delimiter, such as <<'TEX' or <<-EOF.
HERE_DOCUMENT = re.compile(r"<<(-?)[ \t]*(['\"]?)([^\s'\"<>;&|()]+)\2")
# A MyST note fenced with backticks, also indented in a list item or a glossary entry.
MYST_NOTE = re.compile(r"^( *)```\{note\}\n(.*?)^\1```$", re.MULTILINE | re.DOTALL)
# What marks a section that only the development version documents, with any version.
MAIN_ONLY_MARK = re.compile(r"new after fledge \d", re.IGNORECASE)
# The words that docs/writing-docs.md bans from the user pages, as whole words in any case.
# "bundle" and "bundles" name the output, which is the submission ZIP; "bundled" is fine.
BANNED_TERMS = re.compile(
    r"\b(?:receiving\s+services?|fixtures?|publication\s+commits?|bundles?)\b", re.IGNORECASE
)
# The pages for contributors, which list or use those words, and the changelog, which keeps
# the words of each release. Every other docs/*.md page is a user page.
PAGES_WITHOUT_TERM_RULES = frozenset(
    {
        "changelog.md",
        "check-backlog.md",
        "development.md",
        "modules.md",
        "parallelization-benchmark.md",
        "parallelization-plan.md",
        "writing-docs.md",
    }
)
# The opening or closing line of a fenced block, with backticks, tildes or colons.
FENCE = re.compile(r"^[ \t]*(?P<fence>`{3,}|~{3,}|:{3,})[ \t]*(?P<info>.*?)[ \t]*$")
# The MyST directives whose body is code, file names or image options rather than prose.
NON_PROSE_DIRECTIVES = frozenset(
    {"code", "code-block", "sourcecode", "literalinclude", "include", "toctree", "image"}
)
# An option line, such as ":hidden:" or ":language: text", at the start of a directive.
DIRECTIVE_OPTION = re.compile(r"^[ \t]*:[\w-]+:(?:[ \t]|$)")
# An inline code span, also a role's target such as {term}`venue`; it never spans a blank line.
CODE_SPAN = re.compile(r"(?<!`)(`+)(?!`)(?:(?!\n[ \t]*\n).)+?(?<!`)\1(?!`)", re.DOTALL)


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


def _myst_settings() -> dict[str, object]:
    """Return the docutils settings that parse a page with the MyST syntax the docs build uses.

    Returns:
        Settings that silence parser messages and enable the MyST extensions that
        ``myst_enable_extensions`` in docs/conf.py names.
    """
    extensions: list[str] = []
    for node in ast.parse((ROOT / "docs" / "conf.py").read_text(encoding="utf-8")).body:
        if isinstance(node, ast.Assign) and any(
            isinstance(target, ast.Name) and target.id == "myst_enable_extensions"
            for target in node.targets
        ):
            extensions = list(ast.literal_eval(node.value))
    return {"report_level": 5, "myst_enable_extensions": extensions}


def _catalogue_row(catalogue: str, code: str) -> str:
    """Return the line of the check catalogue's table that describes one check.

    Args:
        catalogue: The text of docs/checks.md.
        code: The check code.

    Returns:
        The table row, from the code cell to the end of the line.
    """
    [row] = [match.group(0) for match in CATALOGUE_ROW.finditer(catalogue) if match[1] == code]
    return row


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
    """Links, tagline, release pins, check catalogue, agent skill, quoted test names, examples."""

    def test_documentation_links_match_the_documentation_url_of_the_project(self) -> None:
        from latexprep.core.documentation_links import (
            CHECK_CATALOGUE,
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
        self.assertEqual(CHECK_CATALOGUE, declared + "checks.html")
        self.assertEqual(check_url("TEX005"), declared + "checks.html#tex005")
        self.assertTrue((ROOT / "docs" / "editor-integration.md").is_file())

    def test_published_documentation_urls_resolve(self) -> None:
        """Check that every documentation address that leaves the repository still resolves.

        The site always shows main, while released versions print these addresses, saved
        reports keep them, and the README of each tag and the PyPI page link them. They are
        collected from the string literals and f-strings in src/, with the module constants
        that hold an address filled in (DOCUMENTATION_URL, INSTALLATION_GUIDE, CHECK_CATALOGUE and
        the like), and from README.md, the editor extension's README.md and package.json,
        skills/fledge/SKILL.md, the report schema, install.sh, requirements.md, architecture.md,
        CONTRIBUTING.md and the docs pages. The address of every registered check, from
        ``check_url``, is checked too, because a finding's code links to it. A page
        ``<name>.html`` must exist as docs/<name>.md, any other path must exist under docs/, and
        an anchor must be an explicit MyST label ``(anchor)=`` in its page, so that rewording
        the heading cannot move it, or an inline attribute on a code span, as `TEX005`{#tex005}
        is in the check catalogue.

        These addresses are frozen and checked even when nothing links them any more: the root,
        installation.html, quickstart.html, configuration.html,
        troubleshooting.html#build-failed, editor-integration.html, checks.html and
        _static/report.schema.json. Every raw.githubusercontent.com image in README.md must
        exist at its path in the repository. These images must never move, because the README
        of each tag and the PyPI page keep loading them from the same path:
        docs/_static/logo.png, docs/_static/logo-256.png and docs/_static/hero-inspect.svg.
        """
        collected = _published_documentation_urls()
        self.assertIn(
            f"{PUBLISHED_SITE}troubleshooting.html#build-failed",
            {url for source, url in collected if source.startswith("src/")},
            "the published URL test no longer fills in the f-strings in src/",
        )
        frozen = {
            ("the frozen addresses", PUBLISHED_SITE + path) for path in FROZEN_PUBLISHED_PATHS
        }
        checks = {("check_url", check_url(rule.code)) for rule in RULES}
        for source, url in sorted(collected | frozen | checks):
            with self.subTest(source=source, url=url):
                self.assertIsNone(_published_url_problem(url), f"{source} publishes {url}")
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        for path in sorted({*README_IMAGE.findall(readme), *FROZEN_README_IMAGES}):
            with self.subTest(image=path):
                self.assertTrue((ROOT / path).is_file(), f"the README image {path} is missing")

    def test_the_tagline_is_the_project_description(self) -> None:
        """Check that the README, the landing page and ``fledge --help`` share one tagline."""
        with (ROOT / "pyproject.toml").open("rb") as stream:
            tagline = tomllib.load(stream)["project"]["description"]
        for name in TAGLINE_FILES:
            with self.subTest(file=name):
                self.assertIn(tagline, (ROOT / name).read_text(encoding="utf-8"))

    def test_install_lines_and_tag_mentions_name_the_current_release(self) -> None:
        """Check that every pinned release in the README, the docs and the skill is current.

        A pin is ``fledge.git@vX.Y.Z``, ``--branch vX.Y.Z``, ``vX.Y.Z`` in backticks or
        ``fledge-latex==X.Y.Z``, and it must name ``__version__``. That is the one version
        definition, which the release commit raises together with these pins
        (docs/development.md, "Each release"), so between releases it names the newest tag.
        The newest git tag itself is not used: the source archive, which runs this test too,
        has no git history.
        """
        names = [
            "README.md",
            "skills/fledge/SKILL.md",
            *(f"docs/{path.name}" for path in sorted((ROOT / "docs").glob("*.md"))),
        ]
        if (ROOT / ".github" / "ISSUE_TEMPLATE" / "bug_report.yml").is_file():
            names.append(".github/ISSUE_TEMPLATE/bug_report.yml")
        pins = [
            (name, match.group(1) or match.group(2) or f"v{match.group(3)}")
            for name in names
            for match in RELEASE_PIN.finditer((ROOT / name).read_text(encoding="utf-8"))
        ]
        self.assertTrue(pins, "no pinned release found; the pattern no longer matches")
        for name, tag in pins:
            if (name, tag) in HISTORICAL_TAG_MENTIONS:
                continue
            with self.subTest(file=name, tag=tag):
                self.assertEqual(tag, f"v{__version__}", f"{name} names the release {tag}")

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
        rows = [(match[1], match[2]) for match in CATALOGUE_ROW.finditer(catalogue)]
        self.assertCountEqual(rows, [(rule.code, rule.code.lower()) for rule in RULES])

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
            settings_overrides=_myst_settings(),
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

    @unittest.skipUnless(
        importlib.util.find_spec("myst_parser"), "needs MyST-Parser from the docs extra"
    )
    def test_check_catalogue_gives_every_check_an_html_id_of_its_own(self) -> None:
        """Check that the HTML of the catalogue has ``id="<code>"`` for every registered code.

        ``check_url`` sends the language server, the HTML report and ``fledge rule CODE`` to
        checks.html#tex005; the page renders with the MyST extensions of docs/conf.py.
        """
        from docutils.core import publish_string
        from myst_parser.parsers.docutils_ import Parser

        html = publish_string(
            (ROOT / "docs" / "checks.md").read_text(encoding="utf-8"),
            parser=Parser(),
            writer="html5",
            settings_overrides=_myst_settings(),
        ).decode("utf-8")
        ids = re.findall(r'<(?:code|span) class="[^"]*\bliteral\b[^"]*" id="([^"]+)"', html)
        self.assertCountEqual(ids, [rule.code.lower() for rule in RULES])
        self.assertIn('id="tex005"', html)

    def test_check_catalogue_names_both_pdf207_settings_in_their_own_scope(self) -> None:
        catalogue = (ROOT / "docs" / "checks.md").read_text(encoding="utf-8")
        row = _catalogue_row(catalogue, "PDF207")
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
                self.assertIn(expected, _catalogue_row(catalogue, code))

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
                reference, parser=Parser(), settings_overrides=_myst_settings()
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
            ROOT / "README.md",
        ]
        checked = 0
        for path in doc_paths:
            for invocation in _doc_cli_invocations(path.read_text(encoding="utf-8")):
                checked += 1
                with self.subTest(document=path.name, invocation=invocation):
                    _assert_valid_cli_invocation(self, invocation)
        self.assertGreater(checked, 60, "expected published docs to contain CLI invocations")

    def test_copyable_shell_blocks_hold_no_comments(self) -> None:
        """Check that no shell code block of the docs pages or the README holds a comment.

        Readers paste these blocks into a terminal. The default shell of macOS, zsh, does not
        treat ``#`` at its prompt as the start of a comment, so a pasted
        ``fledge init paper  # writes paper/fledge.toml`` passes the comment to the command,
        which fails with "Got unexpected extra arguments". Explanations go into the prose
        around the block.
        """
        found = []
        checked = 0
        for path in [*sorted((ROOT / "docs").glob("*.md")), ROOT / "README.md"]:
            text = path.read_text(encoding="utf-8")
            for block in SHELL_CODE_BLOCK.finditer(text):
                checked += 1
                first_line = text.count("\n", 0, block.start("body")) + 1
                lines = block.group("body").splitlines()
                found.extend(
                    f"{path.relative_to(ROOT)}:{first_line + index}: {lines[index].strip()}"
                    for index in _shell_comment_lines(lines)
                )
        self.assertGreater(checked, 40, "no shell code blocks found; is the pattern stale?")
        self.assertEqual(found, [], "move these comments into the prose around the block")

    def test_shell_comments_start_only_at_a_word_outside_quotes_and_data(self) -> None:
        """Check where ``_shell_comment_lines`` finds a comment.

        A ``#`` starts a comment at the start of a line or after a blank or an operator. Inside
        a word (an address with an anchor, ``$#``), inside quotes, also across lines, after a
        backslash and in the body of a here-document it starts none.
        """
        script = [
            "fledge init paper --preset arxiv  # writes paper/fledge.toml",
            "# a line of its own",
            "  # indented",
            "fledge check paper;# after an operator",
            "open https://nicolasschuler.github.io/fledge/quickstart.html#anchor",
            "echo \"# double\" '# single' \\# $# ${#name}",
            'echo "a string that goes on',
            '# on the next line"',
            "cat > main.tex <<'TEX'",
            r"\newcommand{\pair}[2]{ #1 and #2}",
            "It's data, apostrophe included.",
            "TEX",
            "cat <<-EOF",
            "\t# indented data",
            "\tEOF",
            "fledge rule TEX005  # after the here-documents",
            "grep -c x <<< '# a here-string'",
        ]
        self.assertEqual(_shell_comment_lines(script), [0, 1, 2, 3, 15])

    def test_the_user_pages_avoid_the_words_that_the_writing_guide_bans(self) -> None:
        """Check the hand-written prose of the user pages for the words of ``BANNED_TERMS``.

        docs/writing-docs.md names the plain word to use instead: the venue or the submission
        system for "receiving service", a test document or sample paper for "fixture", writing
        the output folder for "publication commit", and the submission ZIP for "bundle". Quoted
        output, code and generated blocks keep their words, and so do the contributor pages
        and the changelog in ``PAGES_WITHOUT_TERM_RULES``.
        """
        pages = sorted((ROOT / "docs").glob("*.md"))
        self.assertLessEqual(
            PAGES_WITHOUT_TERM_RULES, {path.name for path in pages}, "an excluded page is gone"
        )
        user_pages = [path for path in pages if path.name not in PAGES_WITHOUT_TERM_RULES]
        self.assertGreater(len(user_pages), 25, "too few user pages; is the exclusion stale?")
        found = [
            f"docs/{path.name}:{line}: {words}"
            for path in user_pages
            for line, words in _banned_terms(path.read_text(encoding="utf-8"))
        ]
        self.assertEqual(found, [], "use the plain words that docs/writing-docs.md names")

    def test_banned_words_count_only_in_prose(self) -> None:
        """Check where ``_banned_terms`` finds a banned word, and that "bundled" is none."""
        page = "\n".join(
            [
                "---",
                "orphan: true",
                "---",
                "The receiving service runs BibTeX, and a test fixture",
                "shows the publication commits and the bundles.",
                "Fledge bundled the fonts; `bundle`, ``a `fixture` here`` and {term}`bundle`.",
                "% A MyST comment about the bundle.",
                "% Begin generated sample: doctor-passed",
                "doctor.fixture_passed  Setup fixture passed",
                "% End generated sample",
                "```text",
                "the bundle of a sample",
                "```",
                "```{literalinclude} ../tests/golden/bundle.txt",
                ":language: text",
                "```",
                "````{note}",
                ":class: bundle",
                "A note is prose, so its bundle counts.",
                "```sh",
                "fledge prepare paper -o bundle",
                "```",
                "````",
                ":::{dropdown} The title of a bundle",
                ":::",
                "A word wrapped by the receiving",
                "Service counts on the line where it starts.",
            ]
        )
        self.assertEqual(
            _banned_terms(page),
            [
                (4, "receiving service"),
                (4, "fixture"),
                (5, "publication commits"),
                (5, "bundles"),
                (19, "bundle"),
                (24, "bundle"),
                (26, "receiving Service"),
            ],
        )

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

    def test_the_commands_page_shows_the_help_of_every_command_once(self) -> None:
        """Check that docs/commands.md includes every golden help file exactly once.

        Each file tests/golden/help/NAME.txt is included as ```{literalinclude}
        ../tests/golden/help/NAME.txt``` with ``:language: text``, in the section under the
        label ``(command-NAME)=``, so the page never quotes help text that no test compares
        with the real output, and a new command cannot be left off the page.
        """
        page = COMMANDS_PAGE.read_text(encoding="utf-8")
        golden = sorted(path.stem for path in GOLDEN_HELP_DIRECTORY.glob("*.txt"))
        self.assertTrue(golden, f"no golden help files in {GOLDEN_HELP_DIRECTORY}")
        preamble, *labelled = COMMAND_LABEL.split(page)
        sections = list(zip(labelled[::2], labelled[1::2], strict=True))
        self.assertEqual(HELP_INCLUDE.findall(preamble), [], "help included above every label")
        self.assertEqual(
            sorted(name for name, _ in sections),
            golden,
            "docs/commands.md needs one (command-NAME)= section per tests/golden/help/NAME.txt",
        )
        for name, section in sections:
            with self.subTest(command=name):
                self.assertEqual(
                    HELP_INCLUDE.findall(section),
                    [f"{name}.txt"],
                    f"the section (command-{name})= must include ../tests/golden/help/{name}.txt "
                    "once, with :language: text, and no other help file",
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

    def test_every_optional_tool_is_documented_in_the_technical_reference(self) -> None:
        """Check that the optional-tools table of docs/workflow-reference.md lists every tool.

        docs/installation.md links that table under the label ``(optional-tools)=``.
        """
        reference = (ROOT / "docs" / "workflow-reference.md").read_text(encoding="utf-8")
        self.assertIn("(optional-tools)=\n## Optional tools\n", reference)
        for tool in sorted(OPTIONAL_TOOLS | {"biber"}):
            with self.subTest(tool=tool):
                self.assertIn(f"| `{tool}` |", reference)

    def test_sections_newer_than_the_release_carry_one_note_naming_it(self) -> None:
        """Check the notes that mark what only the development version has.

        Each is a MyST note that starts "New after Fledge <__version__>:" and links the
        section of installation.md that installs main. docs/conf.py shows the site's banner
        only while a page has a note naming the current version, so a note that the release
        commit leaves behind when it changes __version__ would stay without the banner that
        explains it; it fails here instead.
        """
        from latexprep import __version__

        for path in sorted((ROOT / "docs").glob("*.md")):
            text = path.read_text(encoding="utf-8")
            notes = [
                " ".join(match.group(2).split())
                for match in MYST_NOTE.finditer(text)
                if MAIN_ONLY_MARK.search(match.group(2))
            ]
            link = "(#install-development-version)"
            if path.name != "installation.md":
                link = "(installation.md#install-development-version)"
            with self.subTest(page=path.name):
                self.assertEqual(len(notes), len(MAIN_ONLY_MARK.findall(text)))
                for note in notes:
                    self.assertTrue(note.startswith(f"New after Fledge {__version__}: "), note)
                    self.assertIn(link, note)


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


def _published_documentation_urls() -> set[tuple[str, str]]:
    """Collect every address on the published site that the repository hands out.

    Returns:
        Pairs of the file that holds the address, relative to the repository, and the address,
        without the punctuation of the sentence around it.
    """
    texts = _python_strings_with_documentation_urls()
    names = [*PUBLISHED_TEXT_FILES, *(f"docs/{path.name}" for path in (ROOT / "docs").glob("*.md"))]
    texts.extend((name, (ROOT / name).read_text(encoding="utf-8")) for name in names)
    collected = set()
    for source, text in texts:
        for match in PUBLISHED_URL.finditer(text):
            path, anchor = match.group(1).rstrip("."), match.group(2)
            collected.add((source, PUBLISHED_SITE + path + (f"#{anchor}" if anchor else "")))
    return collected


def _python_strings_with_documentation_urls() -> list[tuple[str, str]]:
    """Return every string literal and f-string in ``src/``, with documentation addresses.

    An f-string part that names a module constant holding a documentation address, such as
    ``{DOCUMENTATION_URL}``, becomes that address; any other part becomes ``RUN_TIME_PART``.

    Returns:
        Pairs of the file, relative to the repository, and the text of each string.
    """
    trees = {
        path.relative_to(ROOT).as_posix(): ast.parse(path.read_text(encoding="utf-8"))
        for path in sorted((ROOT / "src").rglob("*.py"))
    }
    addresses: dict[str, str] = {}
    while True:  # a constant can be built on another one, as INSTALLATION_GUIDE is
        found = _documentation_url_constants(trees.values(), addresses)
        if found == addresses:
            break
        addresses = found
    return [
        (name, text)
        for name, tree in trees.items()
        for node in ast.walk(tree)
        if (text := _string_text(node, addresses, RUN_TIME_PART)) is not None
    ]


def _documentation_url_constants(
    trees: Iterable[ast.Module], known: dict[str, str]
) -> dict[str, str]:
    """Map each module constant whose value is a documentation address to that address.

    Args:
        trees: The parsed modules.
        known: The constants found so far, which f-strings may name.

    Returns:
        Each constant, by name, that holds an address of ``PUBLISHED_SITE``.
    """
    found: dict[str, str] = {}
    for tree in trees:
        for node in tree.body:
            if not isinstance(node, ast.Assign | ast.AnnAssign) or node.value is None:
                continue
            text = _string_text(node.value, known, None)
            if text is None or not text.startswith(PUBLISHED_SITE):
                continue
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for target in targets:
                if isinstance(target, ast.Name):
                    same = found.setdefault(target.id, text) == text
                    assert same, f"{target.id} holds two documentation addresses in src/"
    return found


def _string_text(node: ast.AST, constants: dict[str, str], run_time: str | None) -> str | None:
    """Return the text of a string literal or f-string, filling in the named constants.

    Args:
        node: Any syntax node.
        constants: Text for the names an f-string part may hold.
        run_time: What stands for any other f-string part; None gives up on such a string.

    Returns:
        The text, or None if ``node`` is no string or a part is unknown and ``run_time`` None.
    """
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if not isinstance(node, ast.JoinedStr):
        return None
    parts = []
    for part in node.values:
        if isinstance(part, ast.Constant):
            parts.append(str(part.value))
        elif (
            isinstance(part, ast.FormattedValue)
            and isinstance(part.value, ast.Name)
            and part.value.id in constants
            and part.conversion == -1
            and part.format_spec is None
        ):
            parts.append(constants[part.value.id])
        elif run_time is None:
            return None
        else:
            parts.append(run_time)
    return "".join(parts)


def _published_url_problem(url: str) -> str | None:
    """Say what the docs lack for an address of the published site to resolve.

    Args:
        url: An address under ``PUBLISHED_SITE``, with or without an ``#anchor``.

    Returns:
        What is missing, or None when the page or file and the anchor exist.
    """
    path, _, anchor = url.removeprefix(PUBLISHED_SITE).partition("#")
    if path and not path.endswith((".html", "/")):
        if anchor:
            return f"an anchor needs an HTML page, not {path}"
        return None if (ROOT / "docs" / path).is_file() else f"docs/{path} is missing"
    page = (
        f"docs/{path.removesuffix('.html')}.md"
        if path.endswith(".html")
        else f"docs/{path}index.md"
    )
    if not (ROOT / page).is_file():
        return f"{page} is missing"
    text = (ROOT / page).read_text(encoding="utf-8")
    if anchor and anchor not in {*EXPLICIT_LABEL.findall(text), *INLINE_ID.findall(text)}:
        return f"{page} lacks a label ({anchor})= or a code span with the attribute {{#{anchor}}}"
    return None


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


def _shell_comment_lines(lines: list[str]) -> list[int]:
    """Return the index of each line of a shell script on which a comment starts.

    A ``#`` starts a comment where it starts a word: at the start of a line or after a blank
    or an operator, outside quotes and not after a backslash. Quotes may span lines. The
    bodies of here-documents are data and are skipped.

    Args:
        lines: The lines of a shell code block.

    Returns:
        The zero-based indexes of the lines that hold a comment, in order.
    """
    commented: list[int] = []
    quote = ""
    here_documents: list[re.Match[str]] = []
    for index, line in enumerate(lines):
        if here_documents:
            delimiter = here_documents[0].group(3)
            if (line.lstrip("\t") if here_documents[0].group(1) == "-" else line) == delimiter:
                here_documents.pop(0)
            continue
        has_comment, quote, here_documents = _scan_shell_line(line, quote)
        if has_comment:
            commented.append(index)
    return commented


def _scan_shell_line(line: str, quote: str) -> tuple[bool, str, list[re.Match[str]]]:
    """Read one line of a shell script as far as a comment.

    Args:
        line: The line.
        quote: The quote that is open at the start of the line, or an empty string.

    Returns:
        Whether a comment starts on the line, the quote that is still open at its end, and
        the here-documents that the line opens, whose bodies follow it in order.
    """
    here_documents: list[re.Match[str]] = []
    previous = " "
    column = 0
    while column < len(line):
        character = line[column]
        if quote == "'":
            quote = "" if character == "'" else quote
        elif character == "\\":
            column += 1  # the next character is taken literally
        elif quote:
            quote = "" if character == '"' else quote
        elif character in "'\"":
            quote = character
        elif character == "#" and previous in SHELL_WORD_START:
            return True, quote, here_documents
        elif line.startswith("<<<", column):
            column += 2  # a here-string, which reads no lines
        elif here_document := HERE_DOCUMENT.match(line, column):
            here_documents.append(here_document)
            column = here_document.end() - 1
        previous = line[column] if column < len(line) else " "
        column += 1
    return False, quote, here_documents


def _banned_terms(text: str) -> list[tuple[int, str]]:
    """Find the words of ``BANNED_TERMS`` in the hand-written prose of a page.

    Args:
        text: The Markdown of a page.

    Returns:
        The line number and the words of each match in order, with a line break between two
        words written as a blank.
    """
    prose = CODE_SPAN.sub(
        lambda span: "\n" * span.group(0).count("\n"), "\n".join(_prose_lines(text))
    )
    return [
        (prose.count("\n", 0, match.start()) + 1, " ".join(match.group(0).split()))
        for match in BANNED_TERMS.finditer(prose)
    ]


def _prose_lines(text: str) -> list[str]:
    """Return the lines of a page with everything but its hand-written prose left out.

    Left out are the front matter, MyST comments, the blocks between a ``% Begin generated``
    and a ``% End generated`` line of either generator, fenced code blocks, the bodies of the
    directives in ``NON_PROSE_DIRECTIVES``, and the option lines of the other directives, such
    as a note or a dropdown, whose bodies are prose and stay.

    Args:
        text: The Markdown of a page.

    Returns:
        One string per line of the page: the line itself, or an empty string for a line that
        was left out, so that lines keep their numbers.
    """
    lines = text.split("\n")
    prose = [""] * len(lines)
    start = lines.index("---", 1) + 1 if lines[0] == "---" else 0
    open_fences: list[tuple[str, bool]] = []  # each open fence, and whether its body is prose
    generated = options = False
    for index in range(start, len(lines)):
        line = lines[index]
        fence = FENCE.match(line)
        closes = fence is not None and _closes_the_innermost_fence(fence, open_fences)
        if open_fences and not open_fences[-1][1]:
            if closes:
                open_fences.pop()
            continue
        if generated or line.startswith("% Begin generated"):
            generated = not line.startswith("% End generated")
        elif closes:
            open_fences.pop()
            options = False
        elif fence is not None:
            title = _prose_directive_title(fence["info"])
            options = title is not None
            open_fences.append((fence["fence"], options))
            prose[index] = title or ""
        elif not (options and DIRECTIVE_OPTION.match(line)):
            options = False
            prose[index] = "" if line.lstrip().startswith("%") else line
    return prose


def _closes_the_innermost_fence(fence: re.Match[str], open_fences: list[tuple[str, bool]]) -> bool:
    """Say whether a fence line closes the innermost open fence.

    Args:
        fence: A match of ``FENCE``.
        open_fences: Each open fence, innermost last, with whether its body is prose.

    Returns:
        Whether the line has no info string and at least as many of the same characters.
    """
    if not open_fences or fence["info"]:
        return False
    opened = open_fences[-1][0]
    return fence["fence"][0] == opened[0] and len(fence["fence"]) >= len(opened)


def _prose_directive_title(info: str) -> str | None:
    """Return the title of a directive whose body is prose, such as a dropdown's.

    Args:
        info: The info string after an opening fence, such as ``{note}`` or ``sh``.

    Returns:
        The text after the directive's name, empty for none, or None for a code block or a
        directive in ``NON_PROSE_DIRECTIVES``.
    """
    directive = re.match(r"\{([\w-]+)\}[ \t]*", info)
    if directive is None or directive[1] in NON_PROSE_DIRECTIVES:
        return None
    return info[directive.end() :]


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
