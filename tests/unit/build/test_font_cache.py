"""The sealed luaotfload font cache, kept TeX caches and remembered Seatbelt profiles.

A job warms one font names database, seals it and gives every LuaLaTeX build a copy in its
kept writable cache; a backend without the capability or a failed warm-up leaves builds as
before. The Seatbelt backend generates each distinct profile once and grants read-only trees
as readable subpaths.
"""

from __future__ import annotations

import json
import shutil
import stat
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from latexprep.build.font_cache import (
    attach_font_cache,
    copy_names_database,
    has_names_database,
    prepare_font_cache,
    prepared_font_cache,
    seal_font_cache,
)
from latexprep.core.errors import PreparationError, SandboxRefusedError
from latexprep.runtime.command_runner import CommandResult
from latexprep.runtime.runner import ToolRunner
from latexprep.runtime.sandbox import SeatbeltSandbox
from latexprep.runtime.tool_launch import create_tool_environment, kept_tex_cache_directory
from latexprep.runtime.toolchain import ToolContext
from tests.fakes import FixtureToolchain, UnconfinedSandbox

_NAMES = Path("luatex-cache/generic/names")
_CONTEXT = ToolContext(
    Path("/usr/bin/perl"), frozenset({Path("/usr/bin/perl")}), frozenset(), ("/usr/bin",)
)


def _write_names_database(texmf_var: Path) -> None:
    """Write a stand-in luaotfload names database below ``texmf_var``."""
    names = texmf_var / _NAMES
    names.mkdir(parents=True)
    (names / "luaotfload-names.luc.gz").write_bytes(b"names")
    (names / "luaotfload-lookup-cache.luc").write_bytes(b"lookups")


class FontCacheFileTests(unittest.TestCase):
    """Sealing a warmed cache and copying its names database into a build's cache."""

    def setUp(self) -> None:
        """Create a temporary directory."""
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()

    def test_sealing_requires_a_database_and_leaves_nothing_writable(self) -> None:
        empty = self.root / "empty"
        empty.mkdir()
        with self.assertRaisesRegex(PreparationError, "no luaotfload names database"):
            seal_font_cache(empty)
        warmed = self.root / "warmed"
        _write_names_database(warmed)
        self.assertEqual(seal_font_cache(warmed), warmed)
        for path in [warmed, *warmed.rglob("*")]:
            self.assertFalse(path.stat().st_mode & (stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH))

    def test_a_path_that_texmfcache_cannot_carry_is_refused(self) -> None:
        warmed = self.root / "a:b"
        _write_names_database(warmed)
        with self.assertRaisesRegex(PreparationError, "TEXMFCACHE"):
            seal_font_cache(warmed)

    def test_each_build_gets_its_own_writable_copy_once(self) -> None:
        sealed = self.root / "sealed"
        _write_names_database(sealed)
        build = self.root / "build-var"
        copy_names_database(sealed, build)
        self.assertTrue(has_names_database(build))
        copied = build / _NAMES / "luaotfload-names.luc.gz"
        self.assertTrue(copied.stat().st_mode & stat.S_IWUSR)
        copied.write_bytes(b"updated by the build")
        copy_names_database(sealed, build)
        self.assertEqual(copied.read_bytes(), b"updated by the build")


class ToolEnvironmentCacheTests(unittest.TestCase):
    """The environment of a command whose workspace keeps its TeX cache."""

    def test_kept_cache_and_sealed_cache_variables(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory).resolve()
            kept = kept_tex_cache_directory(workspace)
            sealed = workspace.parent / "sealed"
            tool = create_tool_environment(
                workspace,
                _CONTEXT,
                source_date_epoch="0",
                texmf_var=kept,
                readonly_tex_cache=sealed,
            )
            variables = tool.variables
            self.assertTrue(kept.is_dir())
            self.assertEqual(variables["TEXMFVAR"], str(kept))
            self.assertEqual(variables["TEXMFCACHE"], f"{sealed}:{kept}")
            self.assertTrue(tool.state_directory.is_relative_to(workspace / ".tool-state"))
            plain = create_tool_environment(workspace, _CONTEXT, source_date_epoch="0")
            self.assertNotIn("TEXMFCACHE", plain.variables)
            self.assertEqual(plain.variables["TEXMFVAR"], str(plain.state_directory / "texmf-var"))

    def test_a_tool_state_folder_that_a_tool_replaced_is_refused(self) -> None:
        # Fledge creates these folders outside the sandbox, so it must not follow a link
        # that a sandboxed tool of the workspace left in their place.
        for replaced in ("state folder by a link", "state folder by a file", "cache by a link"):
            with self.subTest(replaced=replaced), tempfile.TemporaryDirectory() as directory:
                root = Path(directory).resolve()
                workspace, outside = root / "work", root / "outside"
                workspace.mkdir()
                outside.mkdir()
                state = workspace / ".tool-state"
                kept = kept_tex_cache_directory(workspace)
                if replaced == "state folder by a link":
                    state.symlink_to(outside)
                elif replaced == "state folder by a file":
                    state.write_text("not a folder")
                else:
                    state.mkdir()
                    kept.symlink_to(outside)
                with self.assertRaises(SandboxRefusedError):
                    create_tool_environment(
                        workspace, _CONTEXT, source_date_epoch="0", texmf_var=kept
                    )
                self.assertEqual(list(outside.iterdir()), [])


class _CapableSandbox(UnconfinedSandbox):
    """An unconfined backend that supports read-only runtime-owned trees.

    Attributes:
        supports_readonly_trees: ``True``: the runner may prepare a shared read-only cache.
    """

    supports_readonly_trees = True


class _WarmingRunner(ToolRunner):
    """A runner whose warm-up writes a names database instead of running LuaLaTeX.

    Attributes:
        warm_ups: How often the warm-up ran.
        writes_database: Whether the warm-up writes the database.
    """

    def __init__(self, *, writes_database: bool = True) -> None:
        super().__init__(sandbox=_CapableSandbox(), toolchain=FixtureToolchain(Path("/tools")))
        self.warm_ups = 0
        self.writes_database = writes_database

    async def run(
        self, argv: list[str], cwd: Path, workspace: Path, **options: object
    ) -> CommandResult:
        """Write the warm-up's names database into the workspace's kept cache.

        The arguments are those of :meth:`ToolRunner.run`; nothing is executed.
        """
        self.warm_ups += 1
        if self.writes_database:
            _write_names_database(kept_tex_cache_directory(workspace.resolve()))
        return CommandResult(0, "", "", resolved_command=argv)


class FontCachePreparationTests(unittest.IsolatedAsyncioTestCase):
    """Preparing the cache once per runner, and what a build's command then receives."""

    async def asyncSetUp(self) -> None:
        """Create a temporary job directory."""
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()

    async def test_cache_is_warmed_once_and_copied_into_kept_build_caches(self) -> None:
        runner = _WarmingRunner()
        sealed = await prepare_font_cache(runner, self.root)
        self.assertIsNotNone(sealed)
        self.assertEqual(await prepare_font_cache(runner, self.root), sealed)
        self.assertEqual(runner.warm_ups, 1)
        self.assertEqual(prepared_font_cache(runner), sealed)
        build = self.root / "build"
        build.mkdir()
        kept = attach_font_cache(runner, build)
        environment = runner._tool_environment(build, _CONTEXT)
        self.assertEqual(environment.variables["TEXMFCACHE"], f"{sealed}:{kept}")
        self.assertTrue(has_names_database(kept))
        other = self.root / "other"
        other.mkdir()
        self.assertNotIn("TEXMFCACHE", runner._tool_environment(other, _CONTEXT).variables)
        runner.sandbox = SeatbeltSandbox()
        with patch("latexprep.runtime.sandbox.shutil.which", return_value="/usr/bin/sandbox-exec"):
            with_cache = runner._sandbox_command(["/usr/bin/perl"], build)[2]
            without_cache = runner._sandbox_command(["/usr/bin/perl"], other)[2]
        self.assertIn(f"(subpath {json.dumps(str(sealed))})", with_cache)
        self.assertNotIn(str(sealed), without_cache)

    async def test_the_names_database_is_copied_only_before_a_tool_used_the_cache(self) -> None:
        runner = _WarmingRunner()
        await prepare_font_cache(runner, self.root)
        build = self.root / "build"
        build.mkdir()
        kept = attach_font_cache(runner, build)
        runner._tool_environment(build, _CONTEXT)
        self.assertTrue(has_names_database(kept))
        # The build's tools replaced a folder of the cache with a link that leads out of the
        # workspace; the copy, which runs outside the sandbox, must not follow it.
        outside = self.root / "outside"
        outside.mkdir()
        shutil.rmtree(kept / "luatex-cache")
        (kept / "luatex-cache").symlink_to(outside)
        runner._tool_environment(build, _CONTEXT)
        self.assertEqual(list(outside.iterdir()), [])

    async def test_failed_warm_up_or_unsupported_backend_builds_without_cache(self) -> None:
        failing = _WarmingRunner(writes_database=False)
        self.assertIsNone(await prepare_font_cache(failing, self.root))
        self.assertIsNone(await prepare_font_cache(failing, self.root))
        self.assertEqual(failing.warm_ups, 1)
        plain = ToolRunner(sandbox=UnconfinedSandbox(), toolchain=FixtureToolchain(Path("/t")))
        self.assertIsNone(await prepare_font_cache(plain, self.root))

    async def test_seal_font_cache_rejects_directory_symlink_without_chmodding_target(self) -> None:
        outside = self.root / "outside-dir"
        outside.mkdir()
        outside.chmod(0o755)
        texmf_var = self.root / "texmf-var"
        names = texmf_var / "luatex-cache" / "generic" / "names"
        names.mkdir(parents=True)
        (names / "luaotfload-names.luc").write_bytes(b"db")
        (texmf_var / "linked-dir").symlink_to(outside)
        with self.assertRaisesRegex(PreparationError, "link"):
            seal_font_cache(texmf_var)
        self.assertEqual(outside.stat().st_mode & 0o777, 0o755)

    async def test_mixed_engine_declared_roots_only_include_font_cache_for_lualatex(self) -> None:
        from latexprep.build.latexmk_build import _declared_roots

        runner = _WarmingRunner()
        sealed = await prepare_font_cache(runner, self.root)
        self.assertIsNotNone(sealed)
        empty_result = CommandResult(0, "", "", resolved_command=["latexmk"])
        lua_roots = _declared_roots(empty_result, runner, include_font_cache=True)
        pdf_roots = _declared_roots(empty_result, runner, include_font_cache=False)
        self.assertIn(sealed, lua_roots)
        self.assertNotIn(sealed, pdf_roots)


class SeatbeltProfileTests(unittest.TestCase):
    """Remembered profiles and read-only trees in the generated Seatbelt profile."""

    def test_profiles_are_remembered_per_grant_and_trees_are_readable(self) -> None:
        sandbox = SeatbeltSandbox()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            workspace, tree = root / "work", root / "toolchain" / "font-cache"
            workspace.mkdir()
            tree.mkdir(parents=True)
            with patch(
                "latexprep.runtime.sandbox.shutil.which", return_value="/usr/bin/sandbox-exec"
            ):
                first = sandbox.wrap(
                    ["/usr/bin/perl"],
                    workspace,
                    context=_CONTEXT,
                    readonly_inputs=(),
                    readonly_trees=(tree,),
                )
                again = sandbox.wrap(
                    ["/usr/bin/perl", "-v"],
                    workspace,
                    context=_CONTEXT,
                    readonly_inputs=(),
                    readonly_trees=(tree,),
                )
                without = sandbox.wrap(
                    ["/usr/bin/perl"], workspace, context=_CONTEXT, readonly_inputs=()
                )
        self.assertIs(first[2], again[2])
        self.assertIn(f"(subpath {json.dumps(str(tree))})", first[2])
        self.assertIn(f"(literal {json.dumps(str(tree.parent))})", first[2])
        self.assertNotIn(str(tree), without[2])
        self.assertNotIn(f"(allow file-write* (subpath {json.dumps(str(tree))}))", first[2])
