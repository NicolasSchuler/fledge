"""Module boundaries: two-dimensional subpackage layers, slice isolation and acyclicity.

A name with a leading underscore is private to its module, and a module whose leaf name
starts with a single underscore is private to its parent subpackage. Code shared across
subpackages belongs in a public module under a public name, so these tests inspect every
import statement in the package (including function-level and ``TYPE_CHECKING`` imports,
except the lazy PEP 562 type-only re-exports in the package root ``__init__``).

The package follows the two-dimensional map in ``module_layers`` and ``docs/modules.md``:
every module belongs to exactly one vertical layer, imports point strictly downward,
``workspace``/``tex``/``runtime`` are mutually isolated peers, the eight ``checks/*``
slices are horizontally isolated, only ``cli`` imports ``click`` or ``rich``, and
``cli`` calls ``workflow`` solely through its public package facade.
"""

from __future__ import annotations

import ast
import re
import subprocess
import tempfile
import unittest
from collections.abc import Iterator
from functools import cache
from importlib.util import resolve_name
from pathlib import Path

from tests import REPO_ROOT, TESTS_ROOT
from tests.module_layers import (
    CHECK_SLICES,
    LAYER_OF,
    LAYER_ORDER,
    LAYER_TITLES,
    MODULES_BY_LAYER,
    PEER_ISOLATED_LAYERS,
)

ROOT = REPO_ROOT
PACKAGE = ROOT / "src" / "latexprep"
MODULE_MAP = ROOT / "docs" / "modules.md"

# Imports that point up the layers, each with the reason it is allowed. A module and the
# module it imports are named; the test fails when an exception is no longer needed, so
# the list can only shrink. There are none today.
UPWARD_IMPORT_EXCEPTIONS: dict[tuple[str, str], str] = {}

# Third-party packages that only the CLI layer may import.
PRESENTATION_ONLY_PACKAGES = frozenset({"click", "rich"})
# The packages of the optional ``lsp`` extra, and the one module that may import them.
LANGUAGE_SERVER_PACKAGES = frozenset({"pygls", "lsprotocol"})
LANGUAGE_SERVER_MODULE = "cli.lsp_server"
TESTS = TESTS_ROOT


def _module_paths(package: Path) -> dict[str, Path]:
    """Map dotted names, including nested package initializers, to source files."""
    return {
        ".".join(path.relative_to(package).with_suffix("").parts): path
        for path in sorted(package.rglob("*.py"))
    }


def _is_type_checking_guard(test: ast.expr) -> bool:
    """Return whether an ``if`` condition guards ``TYPE_CHECKING``-only code."""
    return (isinstance(test, ast.Name) and test.id == "TYPE_CHECKING") or (
        isinstance(test, ast.Attribute) and test.attr == "TYPE_CHECKING"
    )


def _iter_import_nodes(
    node: ast.AST, *, include_type_checking: bool = True
) -> Iterator[ast.Import | ast.ImportFrom]:
    """Yield import AST nodes under ``node``, optionally skipping ``if TYPE_CHECKING:`` blocks.

    Args:
        node: Root AST node to inspect.
        include_type_checking: Whether to descend into ``if TYPE_CHECKING:`` bodies.

    Yields:
        Every ``import`` and ``from ... import ...`` node reachable under ``node``.
    """
    if isinstance(node, (ast.Import, ast.ImportFrom)):
        yield node
        return
    if (
        not include_type_checking
        and isinstance(node, ast.If)
        and _is_type_checking_guard(node.test)
    ):
        for stmt in node.orelse:
            yield from _iter_import_nodes(stmt, include_type_checking=False)
        return
    for child in ast.iter_child_nodes(node):
        yield from _iter_import_nodes(child, include_type_checking=include_type_checking)


def _internal_targets(
    node: ast.Import | ast.ImportFrom, context: str, modules: dict[str, str]
) -> list[tuple[str, tuple[str, ...]]]:
    """Resolve an import clause against the actual modules, without importing the package.

    For ``from . import name``, ``name`` can be a child module or an attribute of
    the package initializer. Keep only attribute names for the private-name check;
    child module imports carry an empty attribute tuple because private modules are
    enforced separately by the subpackage-confinement rule.
    """
    if isinstance(node, ast.Import):
        return [(modules[item.name], ()) for item in node.names if item.name in modules]
    base = resolve_name("." * node.level + (node.module or ""), context)
    targets: list[tuple[str, tuple[str, ...]]] = []
    for item in node.names:
        child = f"{base}.{item.name}"
        if child in modules:
            targets.append((modules[child], ()))
        elif base in modules:
            targets.append((modules[base], (item.name,)))
    return targets


@cache
def _relative_imports(
    package: Path = PACKAGE, *, include_root_type_checking: bool = False
) -> dict[str, list[tuple[str, int, tuple[str, ...]]]]:
    """Collect resolved internal imports as ``(target, source line, imported names)``.

    Every module except the lazy PEP 562 package root (``__init__``) is scanned
    including ``if TYPE_CHECKING:`` blocks and function-level imports. For
    ``__init__``, ``if TYPE_CHECKING:`` blocks are excluded by default so its
    type-only public facade re-exports do not create artificial cycles or upward
    layer edges; pass ``include_root_type_checking=True`` to inspect those too.
    """
    paths = _module_paths(package)
    modules = {f"{package.name}.{name}".removesuffix(".__init__"): name for name in paths}
    imports: dict[str, list[tuple[str, int, tuple[str, ...]]]] = {}
    for name, path in paths.items():
        context = f"{package.name}.{name}".rpartition(".")[0]
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        include_tc = include_root_type_checking or name != "__init__"
        imports[name] = [
            (target, node.lineno, names)
            for node in _iter_import_nodes(tree, include_type_checking=include_tc)
            for target, names in _internal_targets(node, context, modules)
        ]
    return imports


@cache
def _third_party_imports(package: Path = PACKAGE) -> dict[str, set[str]]:
    """Collect the top-level names of each module's absolute imports.

    Every import statement is inspected, including ``if TYPE_CHECKING:`` blocks and
    function-level imports. The names include standard library modules; a caller
    compares them with the third-party packages it cares about.

    Args:
        package: Package root directory to scan.

    Returns:
        The top-level package names each module imports, by module name.
    """
    found: dict[str, set[str]] = {}
    for name, path in _module_paths(package).items():
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        names: set[str] = set()
        for node in _iter_import_nodes(tree, include_type_checking=True):
            if isinstance(node, ast.Import):
                names.update(alias.name.split(".")[0] for alias in node.names)
            elif node.level == 0 and node.module:
                names.add(node.module.split(".")[0])
        found[name] = names
    return found


def _is_private_module(module: str) -> bool:
    """Return whether ``module`` has a private leaf name (excluding dunder modules)."""
    leaf = module.rpartition(".")[2]
    return leaf.startswith("_") and leaf not in {"__init__", "__main__"}


def _check_slice(module: str) -> str | None:
    """Return the ``checks/*`` slice name of ``module``, or ``None`` outside check slices."""
    parts = module.split(".")
    if len(parts) >= 2 and parts[0] == "checks" and parts[1] in CHECK_SLICES:
        return parts[1]
    return None


def _documented_layers() -> dict[str, list[tuple[str, str]]]:
    """Read the layer tables of ``docs/modules.md``.

    Returns:
        Each layer's (module, responsibility) rows, by layer, for every heading that names
        a layer.
    """
    title_to_layer = {title: layer for layer, title in LAYER_TITLES.items()}
    tables: dict[str, list[tuple[str, str]]] = {}
    current: str | None = None
    for line in MODULE_MAP.read_text(encoding="utf-8").splitlines():
        if line.startswith("## "):
            current = title_to_layer.get(line[3:].strip())
            if current is not None:
                tables[current] = []
        elif current is not None and (row := re.fullmatch(r"\| `([\w.]+)` \| (.+) \|", line)):
            tables[current].append((row.group(1), row.group(2).strip()))
    return tables


def _dynamic_or_wildcard_bypass_violations(
    package: Path = PACKAGE,
    *,
    allowed_importlib_modules: frozenset[str] = frozenset({"__init__", "workflow.__init__"}),
) -> list[str]:
    """Detect root-facade, wildcard, and ``importlib.import_module`` layer-bypass patterns.

    Args:
        package: Package root directory to scan.
        allowed_importlib_modules: Modules permitted to resolve lazy exports via
            ``importlib.import_module``.

    Returns:
        Human-readable descriptions of any detected bypass imports.
    """
    violations: list[str] = []
    for module, entries in _relative_imports(package, include_root_type_checking=True).items():
        for target, line, names in entries:
            if target == "__init__" and module != "__init__":
                disallowed = [name for name in names if name not in {"__version__", "*"}]
                if disallowed:
                    violations.append(
                        f"{module}.py:{line} imports {', '.join(disallowed)} through root __init__"
                    )
    for module, path in _module_paths(package).items():
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.ImportFrom)
                and any(alias.name == "*" for alias in node.names)
                and (node.level > 0 or (node.module or "").split(".")[0] == package.name)
            ):
                violations.append(f"{module}.py:{node.lineno} uses an internal wildcard import")
            if (
                module not in allowed_importlib_modules
                and isinstance(node, ast.Call)
                and (
                    (isinstance(node.func, ast.Name) and node.func.id == "import_module")
                    or (isinstance(node.func, ast.Attribute) and node.func.attr == "import_module")
                )
            ):
                violations.append(f"{module}.py:{node.lineno} calls import_module outside a facade")
    return violations


class ModuleBoundaryTests(unittest.TestCase):
    """Package-internal imports: lazy root, private confinement, and no import cycles."""

    def test_internal_imports_resolve_modules_and_attributes_of_nested_packages(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            package = Path(directory) / "sample"
            nested = package / "sub"
            nested.mkdir(parents=True)
            for path in (nested / "__init__.py", nested / "feature.py", nested / "_helper.py"):
                path.touch()
            (package / "__init__.py").write_text(
                "from typing import TYPE_CHECKING\n"
                "if TYPE_CHECKING:\n"
                "    from .sub import feature\n",
                encoding="utf-8",
            )
            (nested / "consumer.py").write_text(
                "from . import feature\n"
                "from . import _helper\n"
                "from .. import __version__\n"
                "import sample.sub.feature as other\n"
                "from sample.sub.feature import _private\n"
                "from sample import sub\n"
                "from typing import TYPE_CHECKING\n"
                "if TYPE_CHECKING:\n"
                "    from . import _helper as typed_helper\n",
                encoding="utf-8",
            )
            self.assertEqual(_relative_imports(package)["__init__"], [])
            self.assertEqual(
                _relative_imports(package, include_root_type_checking=True)["__init__"],
                [("sub.feature", 3, ())],
            )
            self.assertEqual(
                _relative_imports(package)["sub.consumer"],
                [
                    ("sub.feature", 1, ()),
                    ("sub._helper", 2, ()),
                    ("__init__", 3, ("__version__",)),
                    ("sub.feature", 4, ()),
                    ("sub.feature", 5, ("_private",)),
                    ("sub.__init__", 6, ()),
                    ("sub._helper", 9, ()),
                ],
            )

    def test_root_init_has_no_eager_internal_or_presentation_imports(self) -> None:
        eager_internal = [
            f"__init__.py:{line} eagerly imports {target}"
            for target, line, _ in _relative_imports()["__init__"]
        ]
        self.assertEqual(eager_internal, [])
        presentation = sorted(_third_party_imports()["__init__"] & PRESENTATION_ONLY_PACKAGES)
        self.assertEqual(presentation, [])
        cli_type_imports = [
            f"__init__.py:{line} imports {target} (cli)"
            for target, line, _ in _relative_imports(include_root_type_checking=True)["__init__"]
            if LAYER_OF[target] == "cli"
        ]
        self.assertEqual(cli_type_imports, [])

    def test_private_modules_are_confined_to_their_own_subpackage(self) -> None:
        violations = [
            f"{module}.py:{line} imports private module {target}"
            for module, entries in _relative_imports(include_root_type_checking=True).items()
            for target, line, _ in entries
            if target != module
            and _is_private_module(target)
            and module.rpartition(".")[0] != target.rpartition(".")[0]
        ]
        self.assertEqual(violations, [])

    def test_no_module_imports_another_modules_private_names(self) -> None:
        violations = [
            f"{module}.py:{line} imports {name} from {target}"
            for module, entries in _relative_imports(include_root_type_checking=True).items()
            for target, line, names in entries
            if target != module
            for name in names
            if name.startswith("_") and not name.startswith("__")
        ]
        self.assertEqual(violations, [])

    def test_package_has_no_import_cycles(self) -> None:
        graph = {
            module: {target for target, _, _ in entries if target != module}
            for module, entries in _relative_imports().items()
        }
        cycles: list[list[str]] = []
        state: dict[str, str] = {}
        stack: list[str] = []

        def visit(module: str) -> None:
            state[module] = "active"
            stack.append(module)
            for target in sorted(graph.get(module, ())):
                if target not in graph:
                    continue
                if state.get(target) == "active":
                    cycles.append([*stack[stack.index(target) :], target])
                elif target not in state:
                    visit(target)
            stack.pop()
            state[module] = "done"

        for module in sorted(graph):
            if module not in state:
                visit(module)
        self.assertEqual([" -> ".join(cycle) for cycle in cycles], [])

    def test_no_module_bypasses_layers_via_root_facade_wildcards_or_importlib(self) -> None:
        self.assertEqual(_dynamic_or_wildcard_bypass_violations(), [])
        with tempfile.TemporaryDirectory() as directory:
            package = Path(directory) / "sample"
            nested = package / "sub"
            nested.mkdir(parents=True)
            (package / "__init__.py").write_text('__version__ = "1.0"\n', encoding="utf-8")
            (nested / "__init__.py").touch()
            (nested / "bad.py").write_text(
                "import importlib\n"
                "from sample import run_job\n"
                "from sample import *\n"
                'importlib.import_module("sample.sub")\n',
                encoding="utf-8",
            )
            found = _dynamic_or_wildcard_bypass_violations(package)
            self.assertEqual(len(found), 3, found)

    def test_no_source_or_test_file_is_gitignored(self) -> None:
        if not (ROOT / ".git").exists():
            self.skipTest("git metadata is absent in source archives")
        files = sorted(
            path.relative_to(ROOT).as_posix()
            for root in (PACKAGE, TESTS)
            for path in root.rglob("*.py")
        )
        completed = subprocess.run(
            ["git", "check-ignore", "--no-index", "--stdin"],
            cwd=ROOT,
            input="\n".join(files) + "\n",
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(
            completed.stdout.splitlines(),
            [],
            f"Git ignores source or test files: {completed.stdout.splitlines()}",
        )


class LayerTests(unittest.TestCase):
    """Two-dimensional subpackage layers, slice isolation and ``docs/modules.md`` parity."""

    def test_every_module_belongs_to_exactly_one_layer(self) -> None:
        listed = [module for modules in MODULES_BY_LAYER.values() for module in modules]
        duplicated = sorted({module for module in listed if listed.count(module) > 1})
        existing = set(_module_paths(PACKAGE))
        self.assertEqual(duplicated, [], "listed in more than one layer")
        self.assertEqual(sorted(existing - set(listed)), [], "modules with no layer")
        self.assertEqual(sorted(set(listed) - existing), [], "layer entries without a module")
        self.assertEqual(set(MODULES_BY_LAYER), set(LAYER_ORDER))

    def test_no_module_imports_from_a_layer_above_its_own(self) -> None:
        rank = {layer: index for index, layer in enumerate(LAYER_ORDER)}
        upward = {
            (module, target): f"{module}.py:{line}"
            for module, entries in _relative_imports().items()
            for target, line, _ in entries
            if target != module and rank[LAYER_OF[target]] > rank[LAYER_OF[module]]
        }
        unexplained = [
            f"{where}: {module} ({LAYER_OF[module]}) imports {target} ({LAYER_OF[target]})"
            for (module, target), where in sorted(upward.items())
            if (module, target) not in UPWARD_IMPORT_EXCEPTIONS
        ]
        self.assertEqual(unexplained, [])
        stale = sorted(set(UPWARD_IMPORT_EXCEPTIONS) - set(upward))
        self.assertEqual(stale, [], "exceptions that no import needs any more")

    def test_peer_layers_do_not_import_each_other(self) -> None:
        violations = [
            f"{module}.py:{line} ({LAYER_OF[module]}) imports {target} ({LAYER_OF[target]})"
            for module, entries in _relative_imports().items()
            if LAYER_OF[module] in PEER_ISOLATED_LAYERS
            for target, line, _ in entries
            if LAYER_OF[target] in PEER_ISOLATED_LAYERS and LAYER_OF[target] != LAYER_OF[module]
        ]
        self.assertEqual(violations, [])

    def test_check_slices_are_horizontally_isolated(self) -> None:
        discovered_slices = {
            parts[1]
            for module in MODULES_BY_LAYER["checks"]
            if len(parts := module.split(".")) >= 3 and parts[0] == "checks"
        }
        self.assertEqual(discovered_slices, set(CHECK_SLICES))
        violations = [
            f"{module}.py:{line} (checks.{source_slice}) imports {target} (checks.{target_slice})"
            for module, entries in _relative_imports().items()
            if (source_slice := _check_slice(module)) is not None
            for target, line, _ in entries
            if (target_slice := _check_slice(target)) is not None and target_slice != source_slice
        ]
        self.assertEqual(violations, [])

    def test_only_the_cli_layer_imports_click_or_rich(self) -> None:
        violations = [
            f"{module}.py ({LAYER_OF[module]}) imports {package}"
            for module, packages in _third_party_imports().items()
            for package in sorted(packages & PRESENTATION_ONLY_PACKAGES)
            if LAYER_OF[module] != "cli"
        ]
        self.assertEqual(violations, [])

    def test_only_the_language_server_module_imports_the_packages_of_the_lsp_extra(self) -> None:
        # An installation without the extra has no pygls: a second module that imported
        # it could break commands that have nothing to do with editors.
        importers = sorted(
            module
            for module, packages in _third_party_imports().items()
            if packages & LANGUAGE_SERVER_PACKAGES
        )
        self.assertEqual(importers, [LANGUAGE_SERVER_MODULE])

    def test_the_language_server_module_is_imported_only_where_its_command_runs(self) -> None:
        imports = {
            module: line
            for module, entries in _relative_imports().items()
            for target, line, _ in entries
            if target == LANGUAGE_SERVER_MODULE and module != LANGUAGE_SERVER_MODULE
        }
        self.assertEqual(list(imports), ["cli.lsp_command"])
        # An import at the top of the module would load pygls with every command.
        command = PACKAGE / "cli" / "lsp_command.py"
        tree = ast.parse(command.read_text(encoding="utf-8"), filename=str(command))
        inside_functions = {
            node.lineno
            for statement in tree.body
            if isinstance(statement, ast.FunctionDef | ast.AsyncFunctionDef)
            for node in _iter_import_nodes(statement)
        }
        self.assertIn(imports["cli.lsp_command"], inside_functions)

    def test_cli_calls_workflow_only_through_public_package_exports(self) -> None:
        violations = [
            f"{module}.py:{line} imports {target} instead of workflow.__init__"
            for module, entries in _relative_imports().items()
            if LAYER_OF[module] == "cli"
            for target, line, _ in entries
            if LAYER_OF[target] == "workflow" and target != "workflow.__init__"
        ]
        self.assertEqual(violations, [])

    def test_lower_layers_never_import_workflow_or_cli(self) -> None:
        # The ordering test implies this; it names the boundaries that matter most.
        lower_layers = {"core", "workspace", "tex", "runtime", "build", "checks", "transforms"}
        forbidden = {"workflow", "cli"}
        violations = [
            f"{module}.py:{line} imports {target}"
            for module, entries in _relative_imports().items()
            if LAYER_OF[module] in lower_layers
            for target, line, _ in entries
            if LAYER_OF[target] in forbidden
        ]
        self.assertEqual(violations, [])

    def test_module_map_lists_the_same_layers_as_the_mapping(self) -> None:
        documented = _documented_layers()
        self.assertEqual(set(documented), set(LAYER_ORDER), "layer headings in docs/modules.md")
        for layer in LAYER_ORDER:
            with self.subTest(layer=layer):
                self.assertEqual(
                    sorted(module for module, _ in documented[layer]),
                    sorted(MODULES_BY_LAYER[layer]),
                )

    def test_module_map_gives_every_module_a_responsibility(self) -> None:
        for layer, rows in _documented_layers().items():
            for module, responsibility in rows:
                with self.subTest(layer=layer, module=module):
                    self.assertGreater(len(responsibility.strip(" .")), 12)
                    self.assertFalse(responsibility.endswith("."), "end the sentence without a dot")


def _imported_test_modules(source: str) -> list[tuple[int, str]]:
    """List the test modules that the module with ``source`` imports.

    Every import form counts: ``import tests.test_x``, ``from tests.test_x import y``,
    ``from .test_x import y`` and nested ``from tests.checks.test_x import y`` name the
    test module in the module path, while ``from tests import test_x``, ``from . import
    test_x`` and ``from .. import test_x`` name it among the imported names.

    Args:
        source: The Python source of a module.

    Returns:
        The line and the name of each imported test module.
    """
    found: list[tuple[int, str]] = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            modules = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            if module.rsplit(".", 1)[-1].startswith("test_"):
                modules = [module]
            elif node.level >= 1 or module == "tests" or module.startswith("tests."):
                modules = [alias.name for alias in node.names]
            else:
                modules = []
        else:
            continue
        found.extend(
            (node.lineno, name)
            for name in (module.rsplit(".", 1)[-1] for module in modules)
            if name.startswith("test_")
        )
    return found


class TestSuiteBoundaryTests(unittest.TestCase):
    """Fixtures shared between test modules live in support modules, never in test modules."""

    def test_no_test_module_imports_another_test_module(self) -> None:
        violations = [
            f"{path.relative_to(TESTS).as_posix()}:{line} imports {name}"
            for path in sorted(TESTS.rglob("test_*.py"))
            for line, name in _imported_test_modules(path.read_text(encoding="utf-8"))
        ]
        self.assertEqual(
            violations,
            [],
            "Move the shared fixture into tests/support.py, tests/fakes.py, tests/pdf_fakes.py "
            "or, for live tests, tests/live_support.py.",
        )

    def test_every_form_of_importing_a_test_module_is_caught(self) -> None:
        for source in (
            "import tests.test_pdf",
            "import tests.test_pdf as pdf_tests",
            "from tests.test_pdf import ConfigurablePdfRunner",
            "from tests.checks.test_pdf import ConfigurablePdfRunner",
            "from .test_pdf import ConfigurablePdfRunner",
            "from tests import test_pdf as pdf_tests",
            "from . import test_pdf",
            "from .. import test_pdf",
            "from ..cli import test_pdf",
            "from tests.unit.checks.pdf import test_pdf",
        ):
            with self.subTest(source=source):
                self.assertEqual(_imported_test_modules(source), [(1, "test_pdf")])
        for source in (
            "from tests import SOURCE_ROOT",
            "from . import support",
            "from .support import live_test",
            "from . import live_support",
            "from .live_support import LiveProjectTestCase",
            "from tests.live_support import live_settings",
            "import tests.live_support",
        ):
            with self.subTest(source=source):
                self.assertEqual(_imported_test_modules(source), [])


if __name__ == "__main__":
    unittest.main()
