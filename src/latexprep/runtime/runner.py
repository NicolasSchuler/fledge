"""Fail-closed local tool execution.

macOS Seatbelt and Linux Bubblewrap are supported execution boundaries. A refused
sandbox is an execution failure, never permission to retry without isolation.
``ToolRunner`` runs every tool command through one path: it validates the working
directory, grants only frozen read-only inputs, builds the sandboxed argv, starts the
process in its own group, bounds its output and time, and releases its temporary
state. The port that callers depend on is ``command_runner``; the sandbox profiles are
``sandbox``'s, the environment and limit wrapper ``tool_launch``'s and the memory and
storage accounting ``resource_monitor``'s.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import shutil
import stat
import tempfile
import time
from collections.abc import AsyncGenerator, Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any, NamedTuple, Self

from ..core.cancellation import complete_despite_cancellation
from ..core.errors import PreparationError, SandboxRefusedError
from ..core.file_safety import DirectoryIdentity, FileIdentity, regular_file_identity
from ..core.limits import MIB
from . import jvm_launcher
from .command_runner import (
    CommandFailure,
    CommandResult,
    LaunchCapabilities,
    RunOptions,
    RuntimeLimits,
    ToolVersion,
    argv_summary,
)
from .process_control import BoundedOutput, kill_process_group, start_process, write_stdin
from .resource_monitor import (
    ActiveCommand,
    ResourceMonitor,
    ResourceStatistics,
    workspace_violation,
)
from .sandbox import SandboxBackend, SealedExecutable, select_sandbox_backend
from .tool_launch import (
    ToolEnvironment,
    create_tool_environment,
    kept_tex_cache_directory,
    sandbox_refusal,
    with_ulimits,
)
from .tool_versions import verified_version
from .toolchain import Toolchain, ToolContext

if TYPE_CHECKING:
    from ..core.resource_budget import ResourceBudget

logger = logging.getLogger(__name__)

# Memory reserved for a tool command whose caller holds no lease and states no need:
# enough for a TeX run or a Poppler query on an ordinary manuscript, small enough that
# several such commands can be admitted side by side within the job budget.
_UNLEASED_MEMORY_MB = 256
# How much of a refused command's standard error the refusal message quotes.
_REFUSAL_QUOTE_CHARS = 1000
# Tools whose version probe eagerly resolves a home/config directory on startup.
_ISOLATED_HOME_VERSION_TOOLS = frozenset({"harper-cli", "proselint"})
# Empty options shared by commands that request no extra launch settings.
_DEFAULT_RUN_OPTIONS = RunOptions()

# Builds the monitor of a runner from its sandbox backend and its statistics.
MonitorFactory = Callable[[SandboxBackend, ResourceStatistics], ResourceMonitor]


def _remove_directory(path: Path) -> None:
    """Remove ``path`` and everything below it, ignoring errors."""
    shutil.rmtree(path, ignore_errors=True)


def _require_arguments(argv: list[str], subject: str) -> None:
    """Refuse an empty command or one with an argument that is not a NUL-free string.

    Args:
        argv: The command and its arguments.
        subject: Names the command at the start of the error message.

    Raises:
        PreparationError: The command is empty or holds an invalid argument.
    """
    if not argv or any(not isinstance(arg, str) or "\0" in arg for arg in argv):
        raise PreparationError(f"{subject} must contain non-NUL string arguments")


_STOPPED_BY_LIMIT = frozenset(
    {CommandFailure.TIMEOUT, CommandFailure.OUTPUT_LIMIT, CommandFailure.RESOURCE_LIMIT}
)


def _log_tool_end(summary: str, result: CommandResult, seconds: float) -> None:
    """Log how a command ended; a limit that stopped the tool is worth more than debugging.

    Args:
        summary: The command summary for the log.
        result: How the command ended.
        seconds: How long the command ran.
    """
    failure = result.failure
    if failure in _STOPPED_BY_LIMIT:
        logger.info("tool stopped by its %s: %s (after %.2f s)", failure, summary, seconds)
    else:
        logger.debug(
            "tool end: %s (exit %d, %.2f s%s)",
            summary,
            result.returncode,
            seconds,
            f", {failure}" if failure else "",
        )


class _FrozenInputs:
    """Runtime-owned copies of read-only inputs; only these exact files are ever granted."""

    def __init__(self) -> None:
        self._copies: dict[Path, tuple[FileIdentity, Path]] = {}
        self._identities: dict[Path, FileIdentity] = {}
        self._directories: dict[Path, DirectoryIdentity] = {}

    def overlap(self, workspace: Path) -> bool:
        """Return whether any frozen copy lies inside ``workspace``."""
        return any(path.is_relative_to(workspace) for path in self._identities)

    def freeze(self, source: Path, storage: Path, *, max_file_bytes: int) -> Path:
        """Copy once into a runtime-owned directory; grant only the recorded copy.

        A source that is a frozen copy itself, or was frozen before, is validated and
        returned as its copy.

        Args:
            source: The input file.
            storage: The runtime-owned directory for the copies, created on first use.
            max_file_bytes: The largest size of the input.

        Returns:
            The read-only copy.

        Raises:
            PreparationError: The input is not a regular file, exceeds the size limit or
                changed while it was copied, or a copy or its directory was modified.
        """
        source_key = source.absolute()
        if source_key in self._identities:
            self.validate((source_key,))
            return source_key
        if source_key in self._copies:
            cached_identity, frozen = self._copies[source_key]
            try:
                current_identity = regular_file_identity(source_key)
            except FileNotFoundError:
                self.validate((frozen,))
                return frozen
            if current_identity == cached_identity:
                self.validate((frozen,))
                return frozen
            identity = current_identity
        else:
            # Validate before resolving: resolving a final symlink would hide it.
            identity = regular_file_identity(source_key)
        source = source_key.resolve(strict=True)
        if identity.size > max_file_bytes:
            raise PreparationError("A frozen input exceeded the file size limit")
        snapshot = Path(tempfile.mkdtemp(prefix="input-", dir=self._storage(storage)))
        self._directories[snapshot] = DirectoryIdentity.from_stat(snapshot.stat())
        destination = snapshot / source.name
        try:
            self._copy(source, destination, identity, max_file_bytes)
        except BaseException:
            # Only our freshly created, unpublished partial snapshot is removed.
            destination.unlink(missing_ok=True)
            raise
        destination.chmod(0o400)
        self._identities[destination] = regular_file_identity(destination)
        self._copies[source_key] = (identity, destination)
        return destination

    def _storage(self, storage: Path) -> Path:
        """Return the runtime-owned storage directory, creating it on first use.

        Returns:
            The resolved directory.

        Raises:
            PreparationError: The directory is a link, existed before its first use, or
                was replaced.
        """
        storage = storage.absolute()
        if storage.is_symlink():
            raise PreparationError("A frozen-input directory cannot be a symlink")
        storage = storage.resolve()
        if storage not in self._directories:
            try:
                storage.mkdir(mode=0o700, parents=True, exist_ok=False)
            except FileExistsError as error:
                raise PreparationError(
                    "Frozen inputs require a new runtime-owned directory"
                ) from error
            self._directories[storage] = DirectoryIdentity.from_stat(storage.stat())
        info = storage.lstat()
        if not stat.S_ISDIR(info.st_mode) or (
            DirectoryIdentity.from_stat(info) != self._directories[storage]
        ):
            raise PreparationError("The frozen-input directory was replaced")
        return storage

    def _copy(
        self, source: Path, destination: Path, identity: FileIdentity, max_file_bytes: int
    ) -> None:
        """Copy ``source`` to the new ``destination``, refusing a changed or oversized input.

        Args:
            source: The resolved input file.
            destination: The new copy.
            identity: The identity ``source`` had when it was checked.
            max_file_bytes: The largest size of the input.

        Raises:
            PreparationError: The input changed or exceeded the limit.
        """
        descriptor = os.open(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(descriptor, "rb") as incoming, destination.open("xb") as outgoing:
            if FileIdentity.from_stat(os.fstat(incoming.fileno())) != identity:
                raise PreparationError("An input changed before it could be frozen")
            remaining = max_file_bytes + 1
            while remaining and (chunk := incoming.read(min(MIB, remaining))):
                outgoing.write(chunk)
                remaining -= len(chunk)
            if not remaining or regular_file_identity(source) != identity:
                raise PreparationError("An input changed or exceeded its limit while freezing")

    def validate(self, inputs: tuple[Path, ...]) -> tuple[Path, ...]:
        """Check that every input is an unchanged frozen copy in its unchanged directory.

        Returns:
            The absolute paths of the inputs.

        Raises:
            PreparationError: An input is not an exact frozen copy, or it or its directory
                was modified or replaced.
        """
        validated = []
        for value in inputs:
            path = value.absolute()
            if path not in self._identities or path.resolve() != path:
                raise PreparationError("Read-only grants require exact runtime-frozen input files")
            if regular_file_identity(path) != self._identities[path]:
                raise PreparationError("A frozen input was modified or replaced")
            info = path.parent.lstat()
            if not stat.S_ISDIR(info.st_mode) or (
                DirectoryIdentity.from_stat(info) != self._directories[path.parent]
            ):
                raise PreparationError("A frozen-input directory was modified or replaced")
            validated.append(path)
        return tuple(validated)


@dataclass(frozen=True, slots=True)
class _Invocation:
    """A validated, sandboxed command ready to start.

    Attributes:
        resolved_command: The command with its resolved executable.
        sandboxed_command: The command wrapped by the sandbox backend.
        cwd: The resolved working directory.
        workspace: The resolved writable workspace.
        environment: The tool environment.
        memory_mb: The memory limit of the command in MiB.
        reserved_memory_mb: The memory reserved for the command in MiB.
        resource_roots: The declared resource roots of the tool, sorted.
    """

    resolved_command: list[str]
    sandboxed_command: list[str]
    cwd: Path
    workspace: Path
    environment: dict[str, str]
    memory_mb: int
    reserved_memory_mb: int
    resource_roots: tuple[str, ...]
    stdin_bytes: bytes | None = None
    open_files: int | None = None


class _Exit(NamedTuple):
    """How waiting for a command ended.

    Attributes:
        timed_out: Whether the time limit passed first.
        resource_exceeded: The resource failure that stopped the command, if any.
    """

    timed_out: bool
    resource_exceeded: str | None


@dataclass(frozen=True, slots=True)
class _KeptTexCache:
    """Configuration for a workspace whose ``TEXMFVAR`` outlives each command.

    Attributes:
        readonly_cache: Optional read-only TeX cache tree granted to commands in this
            workspace and listed ahead of ``TEXMFVAR`` in ``TEXMFCACHE``.
        init: Optional callback run once with the kept ``TEXMFVAR`` directory before any
            command of the workspace executes.
    """

    readonly_cache: Path | None = None
    init: Callable[[Path], None] | None = None


def _kill_launched_group(process: asyncio.subprocess.Process) -> None:
    """Kill the process group of a process whose launch was cancelled."""
    kill_process_group(process.pid)


class ToolRunner:
    """Run tools with immutable input grants and one shared job resource monitor.

    ``sandbox``, ``toolchain`` and ``monitor_factory`` replace what is otherwise chosen
    from the host. Tests of process lifetimes and resource accounting supply these instead
    of reaching into the runner afterwards; production passes none. Construction raises
    ``PreparationError`` when ``source_date_epoch`` is not a non-negative integer.

    Args:
        source_date_epoch: The ``SOURCE_DATE_EPOCH`` of every tool; ``None`` uses the
            current time.
        toolchain: The installed tools and their resource roots; ``None`` discovers them
            on first use.
        monitor_factory: Builds the ``ResourceMonitor`` from the backend and the runner's
            statistics.

    Attributes:
        limits: The limits of every command; the defaults when none are given.
        budget: The shared job budget that admits commands, or ``None``.
        sandbox: The isolation backend; the platform's when none is given.
        monitor: The resource monitor of the runner's commands.
    """

    def __init__(
        self,
        limits: RuntimeLimits | None = None,
        *,
        budget: ResourceBudget | None = None,
        source_date_epoch: int | str | None = None,
        sandbox: SandboxBackend | None = None,
        toolchain: Toolchain | None = None,
        monitor_factory: MonitorFactory = ResourceMonitor,
    ) -> None:
        self.limits = limits or RuntimeLimits()
        self.budget = budget
        epoch = str(int(time.time()) if source_date_epoch is None else source_date_epoch)
        if not epoch.isascii() or not epoch.isdecimal():
            raise PreparationError("The source-date epoch must be a non-negative integer")
        self._source_date_epoch = epoch
        self.sandbox: SandboxBackend = sandbox if sandbox is not None else select_sandbox_backend()
        self._toolchain = toolchain
        self._versions: dict[tuple[str, ...], ToolVersion] = {}
        self._version_names: dict[tuple[str, ...], str] = {}
        self._version_locks: dict[tuple[str, ...], asyncio.Lock] = {}
        self._frozen = _FrozenInputs()
        self._workspace_claims: set[Path] = set()
        self._sealed_executables: dict[str, SealedExecutable] = {}
        self._kept_tex_caches: dict[Path, _KeptTexCache] = {}
        # The kept caches that a command has already used; see ``_tool_environment``.
        self._used_tex_caches: set[Path] = set()
        # Public so that diagnostics and tests can read the active commands and the job scope.
        self.monitor = monitor_factory(
            self.sandbox,
            ResourceStatistics(
                memory_limit_mb=budget.memory_mb if budget else self.limits.max_memory_mb,
                parent_memory_reservation_mb=budget.coordinator_memory_mb if budget else None,
            ),
        )

    @property
    def source_date_epoch(self) -> str:
        """The ``SOURCE_DATE_EPOCH`` value of every tool."""
        return self._source_date_epoch

    @property
    def toolchain(self) -> Toolchain:
        """The installed tools and their resource roots, discovered on first use."""
        if self._toolchain is None:
            self._toolchain = Toolchain.discover(self.sandbox)
        return self._toolchain

    @property
    def resource_roots(self) -> frozenset[Path]:
        """Stable toolchain roots; command results carry their exact declared roots."""
        return self.toolchain.resource_roots

    @property
    def launch_capabilities(self) -> LaunchCapabilities:
        """The services a command adapter or a decorator can use before launch."""
        return LaunchCapabilities(
            sealed_executables=None if self.sandbox.allows_workspace_exec else self,
            resolve_verapdf_jvm=jvm_launcher.resolve_verapdf_jvm,
        )

    def toolchain_directory(self, root: Path) -> Path:
        """Return the runtime-owned directory for prepared toolchain assets.

        Uses the monitored job root when a job scope is active so prepared assets count
        against the job's temporary budget; otherwise uses ``root``.

        Args:
            root: The fallback directory when no job scope is active.

        Returns:
            The resolved ``.toolchain`` directory, created if absent.
        """
        scope = self.monitor.scope
        base = (scope.root if scope is not None else root.resolve(strict=True)) / ".toolchain"
        base.mkdir(exist_ok=True)
        return base

    def register_sealed_executable(self, name: str, executable: SealedExecutable) -> None:
        """Substitute ``name`` with a runtime-owned sealed executable and its grants.

        Commands whose arguments mention ``executable.executable`` receive its sandbox
        grants and extra environment variables after its validator (if any) succeeds.

        Args:
            name: The tool name to substitute in the runner's toolchain.
            executable: The sealed executable and its grant metadata.
        """
        self.toolchain.substitute(name, executable.executable)
        self._sealed_executables[name] = executable

    def forget_sealed_executable(self, name: str) -> None:
        """Withdraw a registered sealed executable and restore normal lookup for ``name``.

        Args:
            name: The tool name to restore.
        """
        self._sealed_executables.pop(name, None)
        self.toolchain.forget(name)

    def keep_tex_cache(
        self,
        workspace: Path,
        *,
        readonly_cache: Path | None = None,
        init: Callable[[Path], None] | None = None,
    ) -> Path:
        """Let the commands of ``workspace`` share one ``TEXMFVAR`` that outlives each of them.

        Args:
            workspace: The build's workspace.
            readonly_cache: Optional read-only TeX cache tree outside every workspace
                that commands in ``workspace`` may read via ``TEXMFCACHE``.
            init: Optional callback run once with the kept ``TEXMFVAR`` directory before
                the first command of ``workspace`` runs.

        Returns:
            The shared ``TEXMFVAR``, inside the workspace's tool state.
        """
        resolved = workspace.resolve()
        self._kept_tex_caches[resolved] = _KeptTexCache(readonly_cache, init)
        return kept_tex_cache_directory(resolved)

    @property
    def tool_versions(self) -> dict[str, ToolVersion]:
        """The verified version of every probed tool.

        Each is keyed by the tool's name, or by its resolved command when two probes share
        a name.
        """
        result: dict[str, ToolVersion] = {}
        for key in sorted(self._versions):
            name = self._version_names[key]
            if name in result:
                name = " ".join(key)
            result[name] = self._versions[key]
        return result

    def statistics(self) -> ResourceStatistics:
        """Return a snapshot of the observed resource use and any job-wide failure."""
        return replace(self.monitor.statistics)

    def resolve_tool(self, name: str) -> Path:
        """Resolve a tool name to its declared executable."""
        return self.toolchain.resolve(name)

    def freeze_input(self, source: Path, storage: Path) -> Path:
        """Copy once into a runtime-owned directory; grant only the recorded copy.

        Args:
            source: The input file to freeze.
            storage: The runtime-owned directory for frozen copies, created on first use.

        Returns:
            The path of the read-only frozen copy.

        Raises:
            PreparationError: The input is not a regular file, exceeds the file size limit
                or changed while it was copied.
        """
        return self._frozen.freeze(source, storage, max_file_bytes=self.limits.max_file_bytes)

    def _admission(
        self, name: str, memory_mb: int | None = None
    ) -> contextlib.AbstractAsyncContextManager[object]:
        """Lease capacity for an unleased caller; a held lease already covers its commands.

        Args:
            name: The operation's name in the budget statistics.
            memory_mb: The memory to reserve; by default the smallest of the runtime limit,
                ``_UNLEASED_MEMORY_MB`` and the available memory.

        Returns:
            The lease, or a context that reserves nothing.
        """
        if self.budget is None or self.budget.current_lease is not None:
            return contextlib.nullcontext()
        memory = memory_mb or min(
            self.limits.max_memory_mb, _UNLEASED_MEMORY_MB, self.budget.available_memory_mb
        )
        return self.budget.lease(name, memory_mb=memory)

    async def tool_version(self, argv: list[str], workspace: Path) -> ToolVersion:
        """Run the version command ``argv`` under isolation in ``workspace``.

        The version of each resolved tool and arguments is probed once and remembered.

        Args:
            argv: The version-probe command and arguments.
            workspace: The writable workspace in which the probe runs.

        Returns:
            The verified version record for the probed tool.

        Raises:
            PreparationError: The command is invalid, or the tool gave no usable version.
        """
        _require_arguments(argv, "A version command")
        executable = self.resolve_tool(argv[0])
        key = (str(executable), *argv[1:])
        if key in self._versions:
            return self._versions[key]
        # Admission precedes the keyed lock: a waiter must not hold the lock
        # while another lease owner waits for that same version.
        async with (
            self._admission("tool version " + argv[0]),
            self._version_locks.setdefault(key, asyncio.Lock()),
        ):
            if key not in self._versions:
                self.monitor.statistics.version_probes += 1
                tool_name = Path(argv[0]).name
                probe_options: RunOptions | None = None
                if tool_name in _ISOLATED_HOME_VERSION_TOOLS:
                    probe_options = RunOptions(provide_isolated_home=True)
                elif tool_name == "inkscape":
                    profile_dir = (workspace / "inkscape-profile").resolve()
                    profile_dir.mkdir(parents=True, exist_ok=True)
                    probe_options = RunOptions(
                        extra_env=(
                            ("INKSCAPE_PROFILE_DIR", str(profile_dir)),
                            ("GTK_USE_PORTAL", "0"),
                        )
                    )
                elif tool_name == "magick":
                    probe_options = RunOptions(
                        extra_env=(
                            ("MAGICK_THREAD_LIMIT", "1"),
                            ("MAGICK_OCL_DEVICE", "off"),
                        )
                    )
                if probe_options is not None:
                    result = await self.run(
                        argv, cwd=workspace, workspace=workspace, options=probe_options
                    )
                else:
                    result = await self.run(argv, cwd=workspace, workspace=workspace)
                self._versions[key] = verified_version(argv, executable, result)
                self._version_names[key] = tool_name
            return self._versions[key]

    def _matching_sealed_executables(self, command: list[str]) -> tuple[SealedExecutable, ...]:
        """Return every registered sealed executable referenced by ``command``, validated."""
        matched: list[SealedExecutable] = []
        for entry in self._sealed_executables.values():
            if any(str(entry.executable) in arg for arg in command):
                if entry.validator is not None:
                    entry.validator()
                matched.append(entry)
        return tuple(matched)

    def _readonly_trees(self, workspace: Path) -> tuple[Path, ...]:
        """Return runtime-owned read-only trees attached to ``workspace``."""
        kept = self._kept_tex_caches.get(workspace.resolve())
        return () if kept is None or kept.readonly_cache is None else (kept.readonly_cache,)

    def _sandbox_command(
        self,
        command: list[str],
        workspace: Path,
        readonly_inputs: tuple[Path, ...] = (),
        *,
        sealed_executables: tuple[SealedExecutable, ...] | None = None,
        readonly_trees: tuple[Path, ...] | None = None,
        jvm_mode: bool = False,
    ) -> list[str]:
        """Wrap ``command`` for the sandbox with its validated read-only inputs."""
        if sealed_executables is None:
            sealed_executables = self._matching_sealed_executables(command)
        if readonly_trees is None:
            readonly_trees = self._readonly_trees(workspace)
        return self.sandbox.wrap(
            command,
            workspace,
            context=self.toolchain.context(Path(command[0])),
            readonly_inputs=self._frozen.validate(readonly_inputs),
            sealed_executables=sealed_executables,
            readonly_trees=readonly_trees,
            jvm_mode=jvm_mode,
        )

    @contextlib.asynccontextmanager
    async def job_scope(self, root: Path, *, max_temp_bytes: int) -> AsyncGenerator[Self]:
        """Monitor every command of the job under ``root`` for the duration of the block.

        Args:
            root: The job directory.
            max_temp_bytes: The largest size of the job tree in bytes.

        Yields:
            The runner itself.

        Raises:
            PreparationError: A scope or a command is already active, ``max_temp_bytes``
                is not a positive integer, or ``root`` is not a directory.
        """
        async with self.monitor.job_scope(
            root, max_temp_bytes=max_temp_bytes, max_file_bytes=self.limits.max_file_bytes
        ):
            yield self

    async def run(
        self,
        argv: list[str],
        cwd: Path,
        workspace: Path,
        *,
        readonly_inputs: tuple[Path, ...] = (),
        memory_mb: int | None = None,
        options: RunOptions | None = None,
    ) -> CommandResult:
        """Run one command under the runner's limits, admitted by the budget if unleased.

        ``cwd`` must lie inside ``workspace`` and ``readonly_inputs`` must be frozen
        copies. ``memory_mb`` may not exceed the limit of the runner or of the caller's
        lease, and ``None`` keeps the smaller of the two.

        Args:
            argv: The tool command and arguments; ``argv[0]`` is resolved through the
                declared toolchain.
            cwd: The working directory of the command, inside ``workspace``.
            workspace: The sole writable workspace directory granted to the command.
            readonly_inputs: Runtime-frozen input files granted read-only access.
            memory_mb: Optional per-command memory cap in MiB, bounded by the runner and
                active lease limits.
            options: Optional per-command execution controls (stdin, allowlisted env,
                isolated home, descriptor limit, JVM sandbox grant).

        Returns:
            The completed command's exit status, captured output, limits, and timing.

        Raises:
            PreparationError: The command is invalid, a job-wide resource failure was
                recorded, an input is not an unchanged frozen copy, or the tool could not
                start.
            SandboxRefusedError: The sandbox refused the command, or the executable lies
                in the workspace.
            ValueError: ``memory_mb`` is invalid or exceeds the limit, or the working
                directory or workspace is misplaced.
            RuntimeError: A running command claims an overlapping workspace.
        """
        _require_arguments(argv, "A tool command")
        if memory_mb is not None and (type(memory_mb) is not int or memory_mb < 1):
            raise ValueError("A command memory cap must be a positive integer")
        summary = argv_summary(argv)
        logger.debug("tool start: %s", summary)
        started = time.monotonic()
        effective_options = _DEFAULT_RUN_OPTIONS if options is None else options
        try:
            async with self._admission("tool " + argv[0], memory_mb):
                result = await self._run_command(
                    argv, cwd, workspace, readonly_inputs, memory_mb, effective_options
                )
        except (Exception, asyncio.CancelledError) as error:
            logger.debug(
                "tool did not finish: %s (%s after %.2f s)",
                summary,
                type(error).__name__,
                time.monotonic() - started,
            )
            raise
        _log_tool_end(summary, result, time.monotonic() - started)
        return result

    async def _run_command(
        self,
        argv: list[str],
        cwd: Path,
        workspace: Path,
        readonly_inputs: tuple[Path, ...],
        memory_mb: int | None,
        options: RunOptions = _DEFAULT_RUN_OPTIONS,
    ) -> CommandResult:
        """Check the command, its directories and its inputs, then run it in the sandbox.

        The arguments and exceptions are those of :meth:`run`.
        """
        workspace = workspace.resolve(strict=True)
        cwd = cwd.resolve(strict=True)
        if not workspace.is_dir() or not cwd.is_dir() or not cwd.is_relative_to(workspace):
            raise ValueError("Tool working directory must be inside its own workspace")
        scope = self.monitor.scope
        if scope is not None and not workspace.is_relative_to(scope.root):
            raise ValueError("Tool workspaces must be inside the monitored job directory")
        if self._frozen.overlap(workspace):
            raise ValueError("A tool's writable workspace cannot contain frozen inputs")
        if any(
            path.is_relative_to(workspace) or workspace.is_relative_to(path)
            for path in self._workspace_claims
        ):
            raise RuntimeError("Concurrent tools need separate non-overlapping writable workspaces")
        if self.monitor.failure:
            raise PreparationError(self.monitor.failure)
        inputs = self._frozen.validate(readonly_inputs)
        executable = self.resolve_tool(argv[0])
        if executable.resolve().is_relative_to(workspace):
            raise SandboxRefusedError("Executing a project-supplied program is not permitted")
        command = [str(executable), *argv[1:]]
        context = self.toolchain.context(executable)
        sealed = self._matching_sealed_executables(command)
        readonly_trees = self._readonly_trees(workspace)
        sandboxed = self._sandbox_command(
            command,
            workspace,
            inputs,
            sealed_executables=sealed,
            readonly_trees=readonly_trees,
            jvm_mode=options.jvm_mode,
        )
        lease = self.budget.current_lease if self.budget is not None else None
        maximum = (
            min(self.limits.max_memory_mb, lease.memory_mb) if lease else self.limits.max_memory_mb
        )
        if memory_mb is not None and memory_mb > maximum:
            raise ValueError("A command memory cap cannot exceed its lease or runtime limit")
        command_memory_mb = maximum if memory_mb is None else memory_mb
        tool_environment = self._tool_environment(workspace, context, options)
        try:
            environment = tool_environment.variables
            for entry in sealed:
                for key, value in entry.environment:
                    environment[key] = value
            stdin_bytes = (
                options.stdin_text.encode("utf-8") if options.stdin_text is not None else None
            )
            invocation = _Invocation(
                resolved_command=command,
                sandboxed_command=sandboxed,
                cwd=cwd,
                workspace=workspace,
                environment=environment,
                memory_mb=command_memory_mb,
                reserved_memory_mb=lease.memory_mb if lease else command_memory_mb,
                resource_roots=tuple(
                    str(root) for root in sorted(context.resource_roots | set(readonly_trees))
                ),
                stdin_bytes=stdin_bytes,
                open_files=options.open_files,
            )
            self._workspace_claims.add(workspace)
            try:
                return await self._execute(invocation)
            finally:
                self._workspace_claims.discard(workspace)
        finally:
            # A later command must not find this one's temporary files, and a job that
            # runs thousands of commands must not accumulate their state directories.
            await complete_despite_cancellation(
                asyncio.to_thread(_remove_directory, tool_environment.state_directory)
            )

    def _tool_environment(
        self,
        workspace: Path,
        context: ToolContext,
        options: RunOptions = _DEFAULT_RUN_OPTIONS,
    ) -> ToolEnvironment:
        """Create the environment of one command, with the kept TeX cache of its workspace.

        Any ``init`` callback attached to a kept ``TEXMFVAR`` runs only for the first
        command that uses it, before any tool has run with it. The callback runs outside
        the sandbox, and a tool may change that tree, for example replace one of its
        folders with a link that leads out of the workspace, so later commands only point
        at it.

        Args:
            workspace: The command's resolved workspace.
            context: The grants of the command's executable.
            options: Optional per-command execution settings.

        Returns:
            The environment and its fresh state directory.

        Raises:
            SandboxRefusedError: A tool replaced a folder of the workspace's tool state.
        """
        texmf_var = None
        readonly_cache = None
        kept = self._kept_tex_caches.get(workspace)
        if kept is not None:
            texmf_var = kept_tex_cache_directory(workspace)
            readonly_cache = kept.readonly_cache
        environment = create_tool_environment(
            workspace,
            context,
            source_date_epoch=self.source_date_epoch,
            texmf_var=texmf_var,
            readonly_tex_cache=readonly_cache,
            provide_isolated_home=options.provide_isolated_home,
            extra_env=options.extra_env,
        )
        if kept is not None and texmf_var is not None and workspace not in self._used_tex_caches:
            if kept.init is not None:
                try:
                    kept.init(texmf_var)
                except BaseException:
                    _remove_directory(environment.state_directory)
                    raise
            self._used_tex_caches.add(workspace)
        return environment

    async def _execute(self, invocation: _Invocation) -> CommandResult:
        """Start the command and collect its output until it exits or a limit stops it.

        Returns:
            What the command printed and how it ended.

        Raises:
            PreparationError: The tool could not start.
            SandboxRefusedError: The sandbox refused the command.
        """
        started = time.monotonic()
        try:
            process = await start_process(
                *with_ulimits(
                    invocation.sandboxed_command,
                    max_file_bytes=self.limits.max_file_bytes,
                    timeout_seconds=self.limits.timeout_seconds,
                    open_files=invocation.open_files,
                ),
                stop=_kill_launched_group,
                cwd=invocation.cwd,
                env=invocation.environment,
                stdin=(
                    asyncio.subprocess.PIPE
                    if invocation.stdin_bytes is not None
                    else asyncio.subprocess.DEVNULL
                ),
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                start_new_session=True,
                close_fds=True,
            )
        except (OSError, ValueError) as error:
            raise PreparationError(f"Restricted tool startup failed: {error}") from error
        command = self.monitor.register(
            process,
            invocation.workspace,
            memory_mb=invocation.memory_mb,
            reserved_memory_mb=invocation.reserved_memory_mb,
        )
        output = BoundedOutput(self.limits.max_output_bytes, process.pid)
        assert process.stdout is not None and process.stderr is not None
        io_tasks: list[asyncio.Task[None]] = [
            asyncio.create_task(output.collect(process.stdout, output.stdout)),
            asyncio.create_task(output.collect(process.stderr, output.stderr)),
        ]
        if invocation.stdin_bytes is not None:
            assert process.stdin is not None
            io_tasks.append(asyncio.create_task(write_stdin(process.stdin, invocation.stdin_bytes)))
        readers = tuple(io_tasks)
        completion = asyncio.create_task(process.wait())
        watcher = (
            None
            if self.monitor.scope is not None
            else asyncio.create_task(
                self.monitor.watch_command(
                    process.pid, invocation.workspace, max_file_bytes=self.limits.max_file_bytes
                )
            )
        )
        try:
            exit_state = await self._wait_for_exit(command, completion, watcher)
        finally:
            await complete_despite_cancellation(self._reap(command, completion, readers, watcher))
        final_violation = await complete_despite_cancellation(
            asyncio.to_thread(workspace_violation, invocation.workspace, self.limits.max_file_bytes)
        )
        stdout = output.stdout.decode("utf-8", errors="replace")
        stderr = output.stderr.decode("utf-8", errors="replace")
        if sandbox_refusal(stderr):
            raise SandboxRefusedError(
                f"Restricted execution was refused: {stderr.strip()[:_REFUSAL_QUOTE_CHARS]}"
            )
        return CommandResult(
            process.returncode or 0,
            stdout,
            stderr,
            resolved_command=invocation.resolved_command,
            timed_out=exit_state.timed_out,
            output_limited=output.limited,
            resource_exceeded=(
                exit_state.resource_exceeded or final_violation or self.monitor.failure
            ),
            resource_roots=invocation.resource_roots,
            duration_seconds=time.monotonic() - started,
        )

    async def _wait_for_exit(
        self,
        command: ActiveCommand,
        completion: asyncio.Task[int],
        watcher: asyncio.Task[str] | None,
    ) -> _Exit:
        """Wait for the exit, the time limit or a resource failure, whichever is first.

        Args:
            command: The registered command.
            completion: Completes when the process exits.
            watcher: The standalone resource watcher, or ``None`` within a job scope.

        Returns:
            Whether the time limit passed first, and the resource failure, if any.
        """
        watched: list[asyncio.Future[Any]] = [completion, command.failure]
        if watcher is not None:
            watched.append(watcher)
        if self.monitor.failure:
            command.fail(self.monitor.failure)
        done, _ = await asyncio.wait(
            watched, timeout=self.limits.timeout_seconds, return_when=asyncio.FIRST_COMPLETED
        )
        if not done:
            return _Exit(timed_out=True, resource_exceeded=None)
        if command.failure in done:
            return _Exit(timed_out=False, resource_exceeded=command.failure.result())
        if watcher is not None and watcher in done:
            try:
                return _Exit(timed_out=False, resource_exceeded=watcher.result())
            except Exception as error:  # noqa: BLE001 - accounting failure is reported
                return _Exit(
                    timed_out=False,
                    resource_exceeded=(
                        f"Resource accounting failed: {type(error).__name__}: {error}"
                    ),
                )
        return _Exit(timed_out=False, resource_exceeded=None)

    async def _reap(
        self,
        command: ActiveCommand,
        completion: asyncio.Task[int],
        readers: tuple[asyncio.Task[None], ...],
        watcher: asyncio.Task[str] | None,
    ) -> None:
        """Kill the group, stop the watcher, wait for the process and readers, then release."""
        try:
            kill_process_group(command.process.pid)
            if watcher is not None:
                watcher.cancel()
                await asyncio.gather(watcher, return_exceptions=True)
            await command.process.wait()
            await asyncio.gather(completion, *readers, return_exceptions=True)
        finally:
            self.monitor.release(command)
