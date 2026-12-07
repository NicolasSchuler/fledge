"""Runtime isolation boundary, ``SealedExecutable``, sandbox grant parity and runner hooks.

The runtime layer must remain independent of ``latexprep.build`` so build-specific
toolchains (such as Biber sealing or font caches) plug in only through the generic
``SealedExecutable`` and ``ToolRunner`` hooks. These tests verify that boundary via AST
inspection, verify ``SealedExecutable``'s dataclass contract, check Seatbelt and Bubblewrap
grant parity, and exercise ``ToolRunner``'s generic hooks.
"""

from __future__ import annotations

import ast
import json
import unittest
from collections.abc import Sequence
from dataclasses import FrozenInstanceError, dataclass, is_dataclass
from importlib.util import resolve_name
from pathlib import Path
from typing import Any, Protocol, cast
from unittest.mock import patch

from latexprep.core.errors import PreparationError, SandboxRefusedError, ToolUnavailableError
from latexprep.runtime.command_runner import CommandResult
from latexprep.runtime.process_table import GroupProcessTable
from latexprep.runtime.runner import ToolRunner
from latexprep.runtime.sandbox import BubblewrapSandbox, SealedExecutable, SeatbeltSandbox
from latexprep.runtime.tool_launch import kept_tex_cache_directory
from latexprep.runtime.toolchain import Toolchain, ToolContext
from tests import REPO_ROOT
from tests.support import AsyncProjectTestCase, ProjectTestCase

_RUNTIME_PACKAGE = REPO_ROOT / "src" / "latexprep" / "runtime"
_FORBIDDEN_BUILD_PARTS = frozenset({"build", "biber_toolchain", "font_cache"})


def _is_forbidden_target(name: str) -> bool:
    """Return whether ``name`` references ``latexprep.build`` or a build helper module."""
    parts = [part for part in name.split(".") if part]
    return bool(set(parts) & _FORBIDDEN_BUILD_PARTS)


def _runtime_build_imports(runtime_dir: Path) -> list[str]:
    """Scan every Python module under ``runtime_dir`` for imports of build modules.

    Args:
        runtime_dir: Directory containing the ``latexprep.runtime`` package.

    Returns:
        Human-readable violation lines for any import targeting ``latexprep.build``,
        ``build/*``, ``biber_toolchain``, or ``font_cache``.
    """
    violations: list[str] = []
    for path in sorted(runtime_dir.rglob("*.py")):
        rel = path.relative_to(runtime_dir).as_posix()
        dotted = ".".join(path.relative_to(runtime_dir.parent).with_suffix("").parts)
        context = f"latexprep.{dotted}".rpartition(".")[0]
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                violations.extend(
                    f"{rel}:{node.lineno} imports {alias.name}"
                    for alias in node.names
                    if _is_forbidden_target(alias.name)
                )
            elif isinstance(node, ast.ImportFrom):
                base = (
                    resolve_name("." * node.level + (node.module or ""), context)
                    if node.level
                    else (node.module or "")
                )
                if _is_forbidden_target(base):
                    violations.append(f"{rel}:{node.lineno} imports from {base}")
                violations.extend(
                    f"{rel}:{node.lineno} imports {candidate}"
                    for alias in node.names
                    if _is_forbidden_target(
                        candidate := f"{base}.{alias.name}" if base else alias.name
                    )
                )
    return violations


class _InvocationLike(Protocol):
    """Structural view of the invocation object passed to ``ToolRunner._execute``."""

    @property
    def resolved_command(self) -> list[str]:
        """The command with its resolved executable."""
        ...

    @property
    def environment(self) -> dict[str, str]:
        """The environment variables prepared for the command."""
        ...


@dataclass(frozen=True, slots=True)
class _WrapCall:
    """Recorded arguments passed to ``_RecordingSandbox.wrap``.

    Attributes:
        command: The resolved command argv.
        workspace: The writable workspace directory.
        readonly_inputs: Validated read-only input files.
        sealed_executables: Sealed executables granted to the command.
        readonly_trees: Read-only trees granted to the command.
    """

    command: tuple[str, ...]
    workspace: Path
    readonly_inputs: tuple[Path, ...]
    sealed_executables: tuple[SealedExecutable, ...]
    readonly_trees: tuple[Path, ...]


class _RecordingSandbox(GroupProcessTable):
    """Minimal sandbox double that records every ``wrap`` invocation without launching tools.

    Attributes:
        description: Human-readable backend name.
        allows_workspace_exec: Always ``False`` for this test double.
        supports_readonly_trees: Always ``True`` so read-only cache trees are forwarded.
        calls: Every recorded ``wrap`` call, in invocation order.
    """

    description = "recording"
    allows_workspace_exec = False
    supports_readonly_trees = True

    def __init__(self) -> None:
        self.calls: list[_WrapCall] = []

    def system_roots(self) -> frozenset[Path]:
        """Return no fixed system resources."""
        return frozenset()

    def declares_tool(self, path: Path, resolved: Path) -> bool:
        """Return whether an installed tool may be declared; always ``True``."""
        return True

    def wrap(
        self,
        command: list[str],
        workspace: Path,
        *,
        context: ToolContext,
        readonly_inputs: tuple[Path, ...],
        sealed_executables: Sequence[SealedExecutable] = (),
        readonly_trees: Sequence[Path] = (),
        jvm_mode: bool = False,
    ) -> list[str]:
        """Record the grants passed to ``wrap`` and return ``command`` unchanged.

        Args:
            command: The tool command.
            workspace: The writable workspace directory.
            context: The toolchain context of the command.
            readonly_inputs: Additional read-only input files.
            sealed_executables: Sealed executables granted to the command.
            readonly_trees: Read-only directories granted to the command.
            jvm_mode: Whether JVM-specific sandbox permissions were requested.

        Returns:
            A copy of ``command``.
        """
        self.calls.append(
            _WrapCall(
                command=tuple(command),
                workspace=workspace,
                readonly_inputs=readonly_inputs,
                sealed_executables=tuple(sealed_executables),
                readonly_trees=tuple(readonly_trees),
            )
        )
        return list(command)


class RuntimeBoundaryTests(unittest.TestCase):
    """Runtime package isolation from ``latexprep.build`` and ``SealedExecutable`` contract."""

    def test_runtime_package_never_imports_build_modules(self) -> None:
        runtime_files = list(_RUNTIME_PACKAGE.rglob("*.py"))
        self.assertTrue(runtime_files, "expected Python modules under src/latexprep/runtime")
        self.assertEqual(_runtime_build_imports(_RUNTIME_PACKAGE), [])

    def test_sealed_executable_is_frozen_slotted_dataclass_with_ordered_grants(self) -> None:
        self.assertTrue(is_dataclass(SealedExecutable))
        self.assertTrue(hasattr(SealedExecutable, "__slots__"))
        executable = Path("/tmp/sealed/bin/tool")
        payload = Path("/tmp/sealed/payload")
        without_payload = SealedExecutable(executable)
        with_payload = SealedExecutable(executable, payload)
        self.assertFalse(hasattr(without_payload, "__dict__"))
        self.assertIsNone(without_payload.payload)
        self.assertEqual(without_payload.environment, ())
        self.assertIsNone(without_payload.validator)
        self.assertEqual(without_payload.granted_paths(), (executable,))
        self.assertEqual(with_payload.granted_paths(), (executable, payload))
        with self.assertRaises(FrozenInstanceError):
            cast(Any, without_payload).executable = Path("/tmp/other")


class SandboxGrantParityTests(ProjectTestCase):
    """Seatbelt and Bubblewrap capability flags and grant parity for sealed paths and trees."""

    def setUp(self) -> None:
        """Create a workspace, external sealed paths, a read-only tree and a tool context."""
        super().setUp()
        self.workspace = self.root / "workspace"
        self.workspace.mkdir()
        self.executable = self.root / "toolchain" / "sealed" / "tool"
        self.executable.parent.mkdir(parents=True)
        self.executable.write_bytes(b"sealed-binary")
        self.executable.chmod(0o500)
        self.payload = self.root / "toolchain" / "sealed" / "payload"
        self.payload.mkdir()
        (self.payload / "module.so").write_bytes(b"payload-data")
        self.tree = self.root / "shared-cache" / "texmf-var"
        self.tree.mkdir(parents=True)
        (self.tree / "cache.lua").write_text("return {}\n", encoding="utf-8")
        self.context = ToolContext(
            Path("/usr/bin/perl"),
            frozenset({Path("/usr/bin/perl"), Path("/bin/sh")}),
            frozenset({Path("/usr/lib")}),
            ("/usr/bin", "/bin"),
        )

    def test_backend_capability_flags_match_sandbox_contracts(self) -> None:
        self.assertIs(SeatbeltSandbox.allows_workspace_exec, False)
        self.assertIs(SeatbeltSandbox.supports_readonly_trees, True)
        self.assertIs(BubblewrapSandbox.allows_workspace_exec, True)
        self.assertIs(BubblewrapSandbox.supports_readonly_trees, False)
        self.assertIs(SeatbeltSandbox().allows_workspace_exec, False)
        self.assertIs(SeatbeltSandbox().supports_readonly_trees, True)
        self.assertIs(BubblewrapSandbox().allows_workspace_exec, True)
        self.assertIs(BubblewrapSandbox().supports_readonly_trees, False)

    def test_seatbelt_grants_sealed_executable_payload_ancestors_and_readonly_trees(self) -> None:
        sealed = SealedExecutable(self.executable, self.payload)
        sandbox = SeatbeltSandbox()
        with patch("latexprep.runtime.sandbox.shutil.which", return_value="/usr/bin/sandbox-exec"):
            wrapped = sandbox.wrap(
                ["/usr/bin/perl", "-v"],
                self.workspace,
                context=self.context,
                readonly_inputs=(),
                sealed_executables=(sealed,),
                readonly_trees=(self.tree,),
            )
            executable_only = sandbox.wrap(
                ["/usr/bin/perl", "-v"],
                self.workspace,
                context=self.context,
                readonly_inputs=(),
                sealed_executables=(SealedExecutable(self.executable),),
            )
        self.assertEqual(wrapped[:2], ["/usr/bin/sandbox-exec", "-p"])
        self.assertEqual(wrapped[3:], ["/usr/bin/perl", "-v"])
        profile = wrapped[2]
        quoted_exe = json.dumps(str(self.executable), ensure_ascii=False)
        quoted_payload = json.dumps(str(self.payload), ensure_ascii=False)
        quoted_tree = json.dumps(str(self.tree), ensure_ascii=False)
        for rule in ("process-exec", "file-read*", "file-map-executable"):
            self.assertIn(
                f"(allow {rule} (literal {quoted_exe}) (subpath {quoted_payload}))",
                profile,
            )
        lines = profile.splitlines()
        read_lines = [line for line in lines if line.startswith("(allow file-read* ")]
        metadata_lines = [line for line in lines if line.startswith("(allow file-read-metadata ")]
        write_lines = [line for line in lines if line.startswith("(allow file-write")]
        exec_lines = [line for line in lines if line.startswith("(allow process-exec ")]
        map_lines = [line for line in lines if line.startswith("(allow file-map-executable ")]
        self.assertTrue(any(f"(subpath {quoted_tree})" in line for line in read_lines))
        self.assertEqual(len(metadata_lines), 1)
        for ancestor in (self.executable.parent, self.payload.parent, self.tree.parent):
            quoted_ancestor = json.dumps(str(ancestor), ensure_ascii=False)
            self.assertIn(f"(literal {quoted_ancestor})", metadata_lines[0])
        for line in (*write_lines, *exec_lines, *map_lines):
            self.assertNotIn(quoted_tree, line)
        # Distinct grants produce distinct profiles: without payload or tree, neither is granted.
        self.assertNotEqual(executable_only[2], profile)
        self.assertIn(f"(allow process-exec (literal {quoted_exe}))", executable_only[2])
        self.assertNotIn(quoted_payload, executable_only[2])
        self.assertNotIn(quoted_tree, executable_only[2])

    def test_bubblewrap_ro_binds_external_sealed_paths_and_refuses_in_workspace_ones(self) -> None:
        sealed = SealedExecutable(self.executable, self.payload)
        sandbox = BubblewrapSandbox()
        with patch("latexprep.runtime.sandbox.shutil.which", return_value="/usr/bin/bwrap"):
            wrapped = sandbox.wrap(
                ["/usr/bin/perl", "-v"],
                self.workspace,
                context=self.context,
                readonly_inputs=(),
                sealed_executables=(sealed,),
            )
        ro_binds = [
            wrapped[index + 1 : index + 3]
            for index, arg in enumerate(wrapped)
            if arg == "--ro-bind"
        ]
        rw_binds = [
            wrapped[index + 1 : index + 3] for index, arg in enumerate(wrapped) if arg == "--bind"
        ]
        self.assertIn([str(self.executable), str(self.executable)], ro_binds)
        self.assertIn([str(self.payload), str(self.payload)], ro_binds)
        self.assertEqual(rw_binds, [[str(self.workspace), str(self.workspace)]])
        inside_exe = self.workspace / "nested" / "tool"
        inside_exe.parent.mkdir()
        inside_exe.write_bytes(b"project-supplied")
        inside_payload = self.workspace / "nested-payload"
        inside_payload.mkdir()
        for bad_entry in (
            SealedExecutable(inside_exe),
            SealedExecutable(self.executable, inside_payload),
        ):
            with (
                self.subTest(bad_entry=bad_entry),
                patch("latexprep.runtime.sandbox.shutil.which", return_value="/usr/bin/bwrap"),
                self.assertRaises(SandboxRefusedError) as raised,
            ):
                sandbox.wrap(
                    ["/usr/bin/perl", "-v"],
                    self.workspace,
                    context=self.context,
                    readonly_inputs=(),
                    sealed_executables=(bad_entry,),
                )
            self.assertIsInstance(raised.exception, PreparationError)


class ToolRunnerHooksTests(AsyncProjectTestCase):
    """Generic ``ToolRunner`` hooks: toolchain dir, sealed executables and kept TeX caches."""

    def make_runner(self) -> tuple[ToolRunner, _RecordingSandbox]:
        """Build a ``ToolRunner`` backed by ``_RecordingSandbox`` and a minimal toolchain.

        Returns:
            The runner and its recording sandbox backend.
        """
        sandbox = _RecordingSandbox()
        shell = Path("/bin/sh")
        toolchain = Toolchain(frozenset({shell}), frozenset(), {"sh": shell})
        return ToolRunner(sandbox=sandbox, toolchain=toolchain), sandbox

    async def test_toolchain_directory_uses_fallback_or_active_job_scope(self) -> None:
        runner, _ = self.make_runner()
        fallback = self.root / "fallback"
        fallback.mkdir()
        job_root = self.root / "job"
        job_root.mkdir()
        outside = runner.toolchain_directory(fallback)
        self.assertEqual(outside, fallback / ".toolchain")
        self.assertTrue(outside.is_dir())
        async with runner.job_scope(job_root, max_temp_bytes=16 * 1024 * 1024):
            inside = runner.toolchain_directory(fallback)
            self.assertEqual(inside, job_root / ".toolchain")
            self.assertTrue(inside.is_dir())

    def make_sealed_paths(self) -> tuple[Path, Path]:
        """Create an external sealed executable file and companion payload directory.

        Returns:
            The ``(executable, payload)`` paths outside any command workspace.
        """
        sealed_exe = self.root / "toolchain" / "custom-tool"
        sealed_exe.parent.mkdir(parents=True, exist_ok=True)
        sealed_exe.write_bytes(b"binary")
        sealed_exe.chmod(0o500)
        sealed_payload = self.root / "toolchain" / "custom-payload"
        sealed_payload.mkdir(exist_ok=True)
        return sealed_exe, sealed_payload

    async def test_register_sealed_executable_matches_commands_validates_and_applies_env(
        self,
    ) -> None:
        runner, sandbox = self.make_runner()
        workspace = self.root / "workspace"
        workspace.mkdir()
        sealed_exe, sealed_payload = self.make_sealed_paths()
        validations = 0

        def validate() -> None:
            nonlocal validations
            validations += 1

        sealed = SealedExecutable(
            sealed_exe,
            sealed_payload,
            environment=(("FLEDGE_SEALED_MODE", "active"), ("FLEDGE_EXTRA", "1")),
            validator=validate,
        )
        tool_name = "fledge-test-sealed-tool"
        runner.register_sealed_executable(tool_name, sealed)
        self.assertEqual(runner.toolchain.resolve(tool_name), sealed_exe)

        invocations: list[_InvocationLike] = []

        async def fake_execute(invocation: _InvocationLike) -> CommandResult:
            invocations.append(invocation)
            return CommandResult(0, "", "", resolved_command=invocation.resolved_command)

        with patch.object(runner, "_execute", side_effect=fake_execute):
            # Direct execution of the registered tool name matches and applies grants + env.
            await runner.run([tool_name, "--version"], workspace, workspace)
            self.assertEqual(validations, 1)
            self.assertEqual(sandbox.calls[-1].sealed_executables, (sealed,))
            self.assertEqual(invocations[-1].environment["FLEDGE_SEALED_MODE"], "active")
            self.assertEqual(invocations[-1].environment["FLEDGE_EXTRA"], "1")

            # A wrapper command referencing the sealed path in its arguments also matches.
            await runner.run(["sh", "-c", f"exec {sealed_exe}"], workspace, workspace)
            self.assertEqual(validations, 2)
            self.assertEqual(sandbox.calls[-1].sealed_executables, (sealed,))
            self.assertEqual(invocations[-1].environment["FLEDGE_SEALED_MODE"], "active")

            # Unrelated commands do not trigger the validator, grants or extra environment.
            await runner.run(["sh", "-c", "true"], workspace, workspace)
            self.assertEqual(validations, 2)
            self.assertEqual(sandbox.calls[-1].sealed_executables, ())
            self.assertNotIn("FLEDGE_SEALED_MODE", invocations[-1].environment)

    async def test_validator_failure_and_forget_sealed_executable(self) -> None:
        runner, sandbox = self.make_runner()
        workspace = self.root / "workspace"
        workspace.mkdir()
        sealed_exe, sealed_payload = self.make_sealed_paths()
        tool_name = "fledge-test-sealed-tool"
        invocations: list[_InvocationLike] = []

        async def fake_execute(invocation: _InvocationLike) -> CommandResult:
            invocations.append(invocation)
            return CommandResult(0, "", "", resolved_command=invocation.resolved_command)

        def fail_validation() -> None:
            raise PreparationError("sealed payload was tampered with")

        runner.register_sealed_executable(
            tool_name,
            SealedExecutable(
                sealed_exe,
                sealed_payload,
                environment=(("FLEDGE_SEALED_MODE", "active"),),
                validator=fail_validation,
            ),
        )
        with patch.object(runner, "_execute", side_effect=fake_execute):
            with self.assertRaisesRegex(PreparationError, "tampered with"):
                await runner.run([tool_name, "--version"], workspace, workspace)
            self.assertEqual(invocations, [])

            # Forgetting withdraws matching grants, validation, env injection and lookup.
            runner.forget_sealed_executable(tool_name)
            await runner.run(["sh", "-c", f"echo {sealed_exe}"], workspace, workspace)
            self.assertEqual(sandbox.calls[-1].sealed_executables, ())
            self.assertNotIn("FLEDGE_SEALED_MODE", invocations[-1].environment)
            with self.assertRaises(ToolUnavailableError):
                runner.toolchain.resolve(tool_name)

    async def test_keep_tex_cache_grants_readonly_cache_and_runs_init_once_per_workspace(
        self,
    ) -> None:
        runner, sandbox = self.make_runner()
        workspace_a = self.root / "work-a"
        workspace_b = self.root / "work-b"
        workspace_a.mkdir()
        workspace_b.mkdir()
        readonly_cache = self.root / "readonly-font-cache"
        readonly_cache.mkdir()
        init_calls_a: list[Path] = []
        init_calls_b: list[Path] = []

        def init_a(cache_dir: Path) -> None:
            self.assertTrue(cache_dir.is_dir())
            init_calls_a.append(cache_dir)

        def init_b(cache_dir: Path) -> None:
            self.assertTrue(cache_dir.is_dir())
            init_calls_b.append(cache_dir)

        kept_a = runner.keep_tex_cache(workspace_a, readonly_cache=readonly_cache, init=init_a)
        kept_b = runner.keep_tex_cache(workspace_b, init=init_b)
        self.assertEqual(kept_a, kept_tex_cache_directory(workspace_a))
        self.assertEqual(kept_b, kept_tex_cache_directory(workspace_b))

        invocations: list[_InvocationLike] = []

        async def fake_execute(invocation: _InvocationLike) -> CommandResult:
            invocations.append(invocation)
            return CommandResult(0, "", "", resolved_command=invocation.resolved_command)

        with patch.object(runner, "_execute", side_effect=fake_execute):
            await runner.run(["sh", "-c", "true"], workspace_a, workspace_a)
            await runner.run(["sh", "-c", "true"], workspace_a, workspace_a)
            await runner.run(["sh", "-c", "true"], workspace_b, workspace_b)

        self.assertEqual(init_calls_a, [kept_a])
        self.assertEqual(init_calls_b, [kept_b])
        self.assertEqual(sandbox.calls[0].readonly_trees, (readonly_cache,))
        self.assertEqual(sandbox.calls[1].readonly_trees, (readonly_cache,))
        self.assertEqual(sandbox.calls[2].readonly_trees, ())
        for index in (0, 1):
            env = invocations[index].environment
            self.assertEqual(env["TEXMFVAR"], str(kept_a))
            self.assertEqual(env["TEXMFCACHE"], f"{readonly_cache}:{kept_a}")
        env_b = invocations[2].environment
        self.assertEqual(env_b["TEXMFVAR"], str(kept_b))
        self.assertNotIn("TEXMFCACHE", env_b)

    def test_seatbelt_rejects_overlapping_sealed_and_readonly_tree_grants(self) -> None:
        sandbox = SeatbeltSandbox()
        workspace = self.root / "work"
        workspace.mkdir()
        exe = self.root / "ext-exe"
        exe.write_bytes(b"exe")
        inside_exe = workspace / "inside-exe"
        inside_exe.write_bytes(b"exe")
        inside_payload = workspace / "inside-payload"
        inside_payload.mkdir()
        inside_tree = workspace / "inside-tree"
        inside_tree.mkdir()
        context = Toolchain(frozenset({Path("/usr/bin/perl")}), frozenset(), {}).context(
            Path("/usr/bin/perl")
        )
        with patch("latexprep.runtime.sandbox.shutil.which", return_value="/usr/bin/sandbox-exec"):
            for kwargs in (
                {"sealed_executables": (SealedExecutable(inside_exe),)},
                {"sealed_executables": (SealedExecutable(exe, inside_payload),)},
                {"readonly_trees": (inside_tree,)},
            ):
                with self.assertRaises(SandboxRefusedError):
                    sandbox.wrap(
                        ["/usr/bin/perl", "-v"],
                        workspace,
                        context=context,
                        readonly_inputs=(),
                        **kwargs,  # type: ignore[arg-type]
                    )
            # Explicit warm-up exception allows payload == workspace before sealing.
            wrapped = sandbox.wrap(
                ["/usr/bin/perl", "-v"],
                inside_payload,
                context=context,
                readonly_inputs=(),
                sealed_executables=(
                    SealedExecutable(exe, inside_payload, allow_workspace_payload=True),
                ),
            )
            self.assertEqual(wrapped[0], "/usr/bin/sandbox-exec")

    async def test_failed_tex_cache_init_allows_retry_without_leaking_state(self) -> None:
        runner, _ = self.make_runner()
        workspace = self.root / "retry-work"
        workspace.mkdir()
        attempts = 0

        def flaky_init(_cache_dir: Path) -> None:
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise OSError("temporary failure")

        runner.keep_tex_cache(workspace, init=flaky_init)
        context = runner.toolchain.context(Path("/bin/sh"))
        with self.assertRaises(OSError):
            runner._tool_environment(workspace, context)
        env = runner._tool_environment(workspace, context)
        self.assertEqual(attempts, 2)
        self.assertTrue(env.state_directory.is_dir())

    async def test_biber_warmup_cancellation_unregisters_unsealed_executable(self) -> None:
        import asyncio

        from latexprep.build.biber_toolchain import BiberToolchain, prepare_biber
        from latexprep.core.file_safety import DirectoryIdentity, regular_file_identity

        runner, _ = self.make_runner()
        runner.sandbox = SeatbeltSandbox()
        exe = self.root / "biber-slice"
        exe.write_bytes(b"biber")
        payload = self.root / "biber-payload"
        payload.mkdir()
        toolchain = BiberToolchain(
            exe,
            payload,
            regular_file_identity(exe),
            DirectoryIdentity.from_stat(payload.stat()),
            sealed=False,
        )
        started = asyncio.Event()

        async def slow_version(argv: list[str], workspace: Path) -> object:
            started.set()
            await asyncio.sleep(60)
            return None

        with (
            patch("latexprep.build.biber_toolchain.tool_path", return_value=exe),
            patch("latexprep.build.biber_toolchain.create_biber_toolchain", return_value=toolchain),
            patch.object(runner, "tool_version", side_effect=slow_version),
        ):
            task = asyncio.create_task(prepare_biber(runner, self.root))
            await started.wait()
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        self.assertNotIn("biber", runner._sealed_executables)


if __name__ == "__main__":
    unittest.main()
