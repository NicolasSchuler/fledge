"""Unit tests for ``RunOptions`` (stdin, env, isolated HOME, JVM Seatbelt) and ``jvm_launcher``."""

from __future__ import annotations

import asyncio
import sys
import tempfile
import unittest
from pathlib import Path

from latexprep.core.errors import SandboxRefusedError
from latexprep.runtime.command_runner import RunOptions
from latexprep.runtime.jvm_launcher import JvmToolSpec, build_jvm_jar_argv
from latexprep.runtime.runner import ToolRunner
from latexprep.runtime.sandbox import SeatbeltSandbox
from latexprep.runtime.tool_launch import create_tool_environment, with_ulimits
from latexprep.runtime.toolchain import ToolContext
from tests.fakes import FixtureToolchain, UnconfinedSandbox


class RunOptionsAndJvmTests(unittest.TestCase):
    """Verify runtime launch options, strict env allowlisting, Seatbelt JVM scoping and stdin."""

    def test_tool_environment_isolated_home_and_strict_env_allowlist(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp).resolve()
            exe = Path("/usr/bin/true")
            ctx = ToolContext(exe, frozenset({exe}), frozenset({exe}), ("/usr/bin",))
            env_default = create_tool_environment(work, ctx, source_date_epoch="123")
            self.assertNotIn("HOME", env_default.variables)
            self.assertEqual(env_default.variables["parse_first_line"], "f")
            self.assertEqual(env_default.variables["INDEXSTYLE"], ".:")
            self.assertIn("XDG_DATA_HOME", env_default.variables)

            env_home = create_tool_environment(
                work,
                ctx,
                source_date_epoch="123",
                provide_isolated_home=True,
                extra_env=(("PYTHONUTF8", "1"), ("DICPATH", "/usr/share/hunspell")),
            )
            self.assertEqual(env_home.variables["HOME"], str(env_home.state_directory / "home"))
            self.assertTrue(Path(env_home.variables["HOME"]).is_dir())
            self.assertEqual(env_home.variables["PYTHONUTF8"], "1")
            self.assertEqual(env_home.variables["DICPATH"], "/usr/share/hunspell")

            for forbidden in ("LD_PRELOAD", "PERL5OPT", "GS_OPTIONS", "TEXMFCNF", "HOME"):
                with self.assertRaises(SandboxRefusedError, msg=forbidden):
                    create_tool_environment(
                        work,
                        ctx,
                        source_date_epoch="123",
                        extra_env=((forbidden, "evil"),),
                    )

    def test_open_files_ulimit_bounds_and_jvm_argv(self) -> None:
        cmd = with_ulimits(["echo", "hi"], max_file_bytes=4096, timeout_seconds=30, open_files=512)
        self.assertEqual(cmd[6], "512")
        with self.assertRaises(ValueError):
            with_ulimits(["echo", "hi"], max_file_bytes=4096, timeout_seconds=30, open_files=16)
        with self.assertRaises(ValueError):
            with_ulimits(["echo", "hi"], max_file_bytes=4096, timeout_seconds=30, open_files=4096)

        spec = JvmToolSpec(
            tool="languagetool",
            java_executable=Path("/opt/openjdk/bin/java"),
            jar_path=Path("/opt/languagetool/languagetool-commandline.jar"),
        )
        argv = build_jvm_jar_argv(
            spec,
            ["--json", "-l", "en-US", "prose.txt"],
            tmp_dir=Path("/tmp/jvm-tmp"),
            home_dir=Path("/tmp/jvm-home"),
            memory_mb=512,
        )
        self.assertEqual(argv[0], "/opt/openjdk/bin/java")
        self.assertIn("-Xmx307m", argv)
        self.assertIn("-XX:+UseSerialGC", argv)
        self.assertIn("-XX:ActiveProcessorCount=1", argv)
        self.assertIn("-Dfile.encoding=UTF-8", argv)
        self.assertIn("-jar", argv)
        self.assertEqual(argv[-4:], ["--json", "-l", "en-US", "prose.txt"])

    @unittest.skipUnless(sys.platform == "darwin", "Seatbelt profiles are macOS-only")
    def test_seatbelt_jvm_mode_grants_opendirectoryd_only_when_requested(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp).resolve()
            sandbox = SeatbeltSandbox()
            exe = Path("/usr/bin/true")
            ctx = ToolContext(exe, frozenset({exe}), frozenset({exe}), ("/usr/bin",))

            normal = sandbox.wrap([str(exe)], work, context=ctx, readonly_inputs=(), jvm_mode=False)
            jvm = sandbox.wrap([str(exe)], work, context=ctx, readonly_inputs=(), jvm_mode=True)
            self.assertNotIn("com.apple.system.opendirectoryd.libinfo", normal[2])
            self.assertIn("com.apple.system.opendirectoryd.libinfo", jvm[2])

    def test_runner_pipes_stdin_text_cleanly(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp).resolve()
            python_exe = Path(sys.executable).resolve()
            runner = ToolRunner(
                sandbox=UnconfinedSandbox(),
                toolchain=FixtureToolchain(python_exe.parent),
            )
            result = asyncio.run(
                runner.run(
                    [python_exe.name, "-c", "import sys; print(sys.stdin.read().upper(), end='')"],
                    cwd=work,
                    workspace=work,
                    options=RunOptions(stdin_text="hello fledge\n"),
                )
            )
            self.assertEqual(result.returncode, 0)
            self.assertEqual(result.stdout, "HELLO FLEDGE\n")
