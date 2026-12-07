"""Restricted execution backends: macOS Seatbelt and Linux Bubblewrap.

The backend is selected once per platform. A refused or unavailable sandbox is
an execution failure, never permission to run without isolation. A backend turns a
command into the argv that runs it confined to one workspace and the declared read
grants; the resource-limit wrapper, the tool environment and the refusal check are
``tool_launch``'s, and process listing is ``process_table``'s.
"""

from __future__ import annotations

import json
import shutil
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import NamedTuple, Protocol

from ..core.errors import SandboxRefusedError
from .process_table import AncestryProcessTable, GroupProcessTable, ProcessTable
from .toolchain import ToolContext, is_app_bundle_executable

_MACOS_SYSTEM_RESOURCES = (
    "/System/Library",
    "/System/Volumes/Preboot/Cryptexes/OS",
    "/System/Cryptexes/OS",
    "/usr/lib",
    "/usr/share",
    "/Library/Fonts",
    "/private/var/db/timezone",
    "/private/etc/localtime",
    "/private/var/select/sh",
    "/dev/null",
    "/dev/zero",
    "/dev/random",
    "/dev/urandom",
    "/dev/fd",
)
_MACOS_FONT_CONFIGURATIONS = (
    Path("/opt/homebrew/etc/fonts"),
    Path("/usr/local/etc/fonts"),
    Path("/Library/Spelling"),
)
_LINUX_SYSTEM_RESOURCES = (
    "/lib",
    "/lib64",
    "/usr/lib",
    "/usr/lib64",
    "/usr/share/texlive",
    "/usr/share/texmf",
    "/usr/share/fonts",
    "/usr/share/fontconfig",
    "/usr/share/poppler",
    "/usr/share/ghostscript",
    "/usr/share/hunspell",
    "/usr/share/myspell",
    "/usr/share/diction",
    "/usr/share/languagetool",
    "/usr/share/verapdf",
    "/opt/verapdf",
    "/usr/share/ImageMagick-7",
    "/usr/share/ImageMagick-6",
    "/usr/share/inkscape",
    "/usr/share/glib-2.0",
    "/usr/share/gtk-3.0",
    "/usr/share/mime",
    "/usr/share/icons",
    "/usr/lib/jvm",
    "/usr/share/perl",
    "/usr/share/perl5",
    "/usr/share/locale",
    "/usr/share/zoneinfo",
    "/etc/ld.so.cache",
    "/etc/fonts",
    "/etc/texmf",
    "/etc/ImageMagick-7",
    "/etc/ImageMagick-6",
    "/etc/java-17-openjdk",
    "/etc/java-21-openjdk",
    "/etc/java-25-openjdk",
    # The global configuration of the chktex that Debian and Ubuntu package apart from
    # TeX Live; a TeX Live chktex reads its own from the distribution tree instead.
    "/etc/chktexrc",
    "/etc/localtime",
    "/var/lib/texmf",
    "/var/cache/fontconfig",
)
_LINUX_TOOL_PREFIXES = (Path("/usr"), Path("/bin"), Path("/lib"), Path("/lib64"))
# Only trusted system directories may supply the sandbox program itself.
_SYSTEM_PROGRAM_PATH = "/usr/bin:/bin"
# Distinct Seatbelt profiles one backend remembers; a job needs a few dozen.
_MAX_REMEMBERED_PROFILES = 512


@dataclass(frozen=True, slots=True)
class SealedExecutable:
    """A runtime-owned read-only executable and its companion paths outside any workspace.

    Attributes:
        executable: The prepared executable file granted read and execute access.
        payload: A companion directory or file beside ``executable`` that it also reads
            and executes from, or ``None``.
        environment: Extra environment variables given to commands that match this
            executable, as ``(name, value)`` pairs.
        validator: Optional integrity check called before granting this executable.
    """

    executable: Path
    payload: Path | None = None
    environment: tuple[tuple[str, str], ...] = ()
    validator: Callable[[], None] | None = None
    allow_workspace_payload: bool = False

    def granted_paths(self) -> tuple[Path, ...]:
        """Return every path granted read and execute access, in grant order."""
        return (self.executable,) if self.payload is None else (self.executable, self.payload)


class SandboxBackend(ProcessTable, Protocol):
    """One platform's isolation boundary for tool commands.

    A backend also lists processes the way its isolation makes necessary
    (``ProcessTable``), so the resource monitor attributes memory correctly.
    """

    @property
    def description(self) -> str:
        """How reports name this backend."""
        ...

    @property
    def allows_workspace_exec(self) -> bool:
        """Whether a sandboxed command may execute binaries inside its writable workspace."""
        ...

    @property
    def supports_readonly_trees(self) -> bool:
        """Whether the backend grants read-only runtime-owned trees outside every workspace."""
        ...

    def system_roots(self) -> frozenset[Path]:
        """Return the fixed system resources every tool may read."""
        ...

    def declares_tool(self, path: Path, resolved: Path) -> bool:
        """Return whether an installed tool may become part of the declared toolchain.

        Args:
            path: The tool's path as found.
            resolved: The path the tool resolves to.

        Returns:
            ``True`` if the tool may be declared.
        """
        ...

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
        """Return ``command`` confined to ``workspace`` and the declared grants.

        Args:
            command: The tool command.
            workspace: The only writable directory.
            context: The declared executables and resource roots of the toolchain.
            readonly_inputs: Further paths the command may read.
            sealed_executables: Runtime-owned prepared executables and companion paths
                granted read and execute access outside every workspace.
            readonly_trees: Runtime-owned directories outside every workspace that the
                command may read but not write or execute from.
            jvm_mode: Whether to grant OpenJDK's narrow mach-lookup permission on macOS.

        Returns:
            The argv that runs the confined command.

        Raises:
            SandboxRefusedError: The backend is unavailable or a grant is not permitted.
        """
        ...


def select_sandbox_backend() -> SandboxBackend:
    """Return the backend of this platform; one without support refuses every command."""
    match sys.platform:
        case "darwin":
            return SeatbeltSandbox()
        case "linux":
            return BubblewrapSandbox()
        case _:
            return UnavailableSandbox()


class _EveryToolDeclared:
    """Declares every installed tool: this backend adds no rule about where a tool lives."""

    def declares_tool(self, path: Path, resolved: Path) -> bool:
        """Return whether an installed tool may be declared; always ``True`` for this backend.

        Args:
            path: The tool's path as found.
            resolved: The path the tool resolves to.

        Returns:
            Always ``True``.
        """
        return True


def _paths_overlap(first: Path, second: Path) -> bool:
    """Return whether canonical ``first`` and ``second`` overlap in either direction."""
    resolved_first = first.resolve()
    resolved_second = second.resolve()
    return resolved_first.is_relative_to(resolved_second) or resolved_second.is_relative_to(
        resolved_first
    )


def _validate_seatbelt_grants(
    workspace: Path,
    context: ToolContext,
    readonly_inputs: tuple[Path, ...],
    sealed_executables: Sequence[SealedExecutable],
    readonly_trees: Sequence[Path],
) -> None:
    """Reject Seatbelt grants that overlap the writable ``workspace``."""
    resolved_workspace = workspace.resolve()
    if any(path.resolve().is_relative_to(resolved_workspace) for path in context.executables):
        raise SandboxRefusedError("Executing a project-supplied program is not permitted")
    if any(
        resolved_workspace.is_relative_to(root.resolve())
        for root in context.resource_roots
        if root.is_dir()
    ):
        raise SandboxRefusedError("A job workspace cannot be inside a declared toolchain tree")
    for entry in sealed_executables:
        if _paths_overlap(entry.executable, resolved_workspace):
            raise SandboxRefusedError("Executing a project-supplied program is not permitted")
        if (
            entry.payload is not None
            and not entry.allow_workspace_payload
            and _paths_overlap(entry.payload, resolved_workspace)
        ):
            raise SandboxRefusedError(
                "Sealed executable payload must be outside the writable workspace"
            )
    if any(
        _paths_overlap(path, resolved_workspace) for path in (*readonly_inputs, *readonly_trees)
    ):
        raise SandboxRefusedError("Read-only inputs must be outside the writable workspace")


class SeatbeltSandbox(_EveryToolDeclared, GroupProcessTable):
    """macOS ``sandbox-exec`` with a generated deny-by-default profile.

    A job runs hundreds of commands with few distinct grants, so the generated profile is
    remembered per workspace and grants for the life of the backend, which is one job.

    Attributes:
        description: How reports name this backend.
        allows_workspace_exec: ``False``: commands may not execute binaries inside the
            writable workspace.
        supports_readonly_trees: ``True``: commands may read runtime-owned read-only trees
            outside every workspace.
    """

    description = "macOS sandbox-exec"
    allows_workspace_exec = False
    supports_readonly_trees = True

    def __init__(self) -> None:
        self._profiles: dict[_ProfileKey, str] = {}

    def system_roots(self) -> frozenset[Path]:
        """Return the macOS system resources and the font configurations that exist."""
        roots = {Path(value).resolve() for value in _MACOS_SYSTEM_RESOURCES}
        roots.add(Path("/private/var/select/sh"))
        roots.update(path.resolve() for path in _MACOS_FONT_CONFIGURATIONS if path.exists())
        return frozenset(roots)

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
        """Return ``command`` run by ``sandbox-exec`` under a generated profile.

        Args:
            command: The tool command.
            workspace: The only writable directory.
            context: The declared executables and resource roots of the toolchain.
            readonly_inputs: Further paths the command may read.
            sealed_executables: Runtime-owned prepared executables and companion paths
                granted read and execute access outside every workspace.
            readonly_trees: Runtime-owned directories outside every workspace that the
                command may read but not write or execute from.
            jvm_mode: Whether to grant OpenJDK's narrow mach-lookup permission on macOS.

        Returns:
            The ``sandbox-exec`` argv that runs the confined command.

        Raises:
            SandboxRefusedError: ``sandbox-exec`` is missing, an executable lies in the
                workspace, or the workspace lies inside a declared toolchain tree.
        """
        backend = shutil.which("sandbox-exec", path=_SYSTEM_PROGRAM_PATH)
        if backend is None:
            raise SandboxRefusedError("Restricted execution requires macOS sandbox-exec")
        _validate_seatbelt_grants(
            workspace, context, readonly_inputs, sealed_executables, readonly_trees
        )
        isolated = tuple(path for entry in sealed_executables for path in entry.granted_paths())
        key = _ProfileKey(
            workspace, context, readonly_inputs, isolated, tuple(readonly_trees), jvm_mode
        )
        profile = self._profiles.get(key)
        if profile is None:
            if len(self._profiles) >= _MAX_REMEMBERED_PROFILES:
                self._profiles.clear()
            profile = self._profiles[key] = _seatbelt_profile(key)
        return [backend, "-p", profile, *command]


class _ProfileKey(NamedTuple):
    """Everything a Seatbelt profile depends on, so that equal grants share one profile.

    Attributes:
        workspace: The only writable directory.
        context: The declared executables and resource roots.
        readonly_inputs: Further paths the command may read.
        isolated: Runtime-owned paths outside every workspace that the command may also
            read and execute.
        readonly_trees: Runtime-owned directories the command may only read.
        jvm_mode: Whether to include OpenJDK's minimal mach-lookup grant.
    """

    workspace: Path
    context: ToolContext
    readonly_inputs: tuple[Path, ...]
    isolated: tuple[Path, ...]
    readonly_trees: tuple[Path, ...]
    jvm_mode: bool = False


def _seatbelt_profile(key: _ProfileKey) -> str:
    """Generate the deny-by-default Seatbelt profile for one command.

    The profile lets the command read the workspace, the resource roots, the executables,
    the read-only inputs and trees, and the metadata of every parent folder; execute only
    the declared executables; and write only the workspace and ``/dev/null``.

    Args:
        key: The workspace and the grants of the command.

    Returns:
        The profile text.
    """
    workspace, context, readonly_inputs, isolated, readonly_trees, jvm_mode = key

    def quote(path: Path) -> str:
        """Quote ``path`` as a profile string."""
        return json.dumps(str(path), ensure_ascii=False)

    def rule(path: Path) -> str:
        """Match ``path`` as a subpath if it is a directory, otherwise as a literal."""
        return f"({'subpath' if path.is_dir() else 'literal'} {quote(path)})"

    executables, roots = context.executables, context.resource_roots
    reads = [f"(subpath {quote(workspace)})"]
    mappings = []
    for root in sorted(roots):
        entry = rule(root)
        reads.append(entry)
        mappings.append(entry)
    reads.extend(f"(literal {quote(path)})" for path in sorted(executables | set(readonly_inputs)))
    reads.extend(f"(subpath {quote(path)})" for path in readonly_trees)
    ancestors = {
        parent
        for root in roots | {workspace} | set(readonly_inputs) | set(isolated) | set(readonly_trees)
        for parent in root.parents
    }
    metadata = " ".join(f"(literal {quote(parent)})" for parent in sorted(ancestors))
    execution = " ".join(
        f"(literal {quote(path)})"
        for path in sorted(executables | {item.resolve() for item in executables})
    )
    # A read-only runtime-owned payload outside every tool workspace; execution
    # still never originates in project-writable storage.
    targets = " ".join(rule(path) for path in isolated)
    granted = (
        ()
        if not targets
        else (
            f"(allow process-exec {targets})",
            f"(allow file-read* {targets})",
            f"(allow file-map-executable {targets})",
        )
    )
    mach_grants: list[str] = []
    if jvm_mode:
        mach_grants.append(
            '(allow mach-lookup (global-name "com.apple.system.opendirectoryd.libinfo"))'
        )
    if is_app_bundle_executable(context.executable):
        mach_grants.append(
            '(allow mach-lookup (global-name "com.apple.coreservices.launchservicesd"))'
        )
    return "\n".join(
        (
            "(version 1)",
            "(deny default)",
            "(allow process-fork)",
            f"(allow process-exec {execution})",
            "(allow sysctl-read)",
            *mach_grants,
            '(allow file-read* (literal "/"))',
            f"(allow file-read* {' '.join(reads)})",
            f"(allow file-map-executable {' '.join(mappings)})",
            f"(allow file-read-metadata {metadata})",
            f"(allow file-write* (subpath {quote(workspace)}))",
            '(allow file-write-data (literal "/dev/null"))',
            *granted,
        )
    )


def _linux_tool_path(path: Path) -> bool:
    """Return whether ``path`` lies under a system prefix that may supply Linux tools.

    A Linux toolchain grant is never inferred from a private executable directory.
    """
    return any(path.is_relative_to(prefix) for prefix in _LINUX_TOOL_PREFIXES)


class BubblewrapSandbox(AncestryProcessTable):
    """Linux Bubblewrap with every namespace unshared and exact read-only mounts.

    Attributes:
        description: How reports name this backend.
        allows_workspace_exec: ``True``: commands may execute inside the bound workspace.
        supports_readonly_trees: ``False``: read-only binding of shared runtime-owned
            trees is not yet enabled under Bubblewrap.
    """

    description = "Linux Bubblewrap"
    allows_workspace_exec = True
    supports_readonly_trees = False

    def system_roots(self) -> frozenset[Path]:
        """Return the Linux system resources, both as spelled and resolved."""
        # Preserve distribution aliases (such as /lib -> /usr/lib) as distinct
        # mount destinations while exposing only their contents.
        return frozenset(
            {Path(value).resolve() for value in _LINUX_SYSTEM_RESOURCES}
            | {Path(value) for value in _LINUX_SYSTEM_RESOURCES}
        )

    def declares_tool(self, path: Path, resolved: Path) -> bool:
        """Return whether ``path`` and its resolved path both lie under system prefixes.

        Args:
            path: The tool's path as found.
            resolved: The path the tool resolves to.

        Returns:
            ``True`` when both paths lie under supported Linux system prefixes.
        """
        return _linux_tool_path(path) and _linux_tool_path(resolved.resolve())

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
        """Return ``command`` run by Bubblewrap in new namespaces with exact read-only mounts.

        Args:
            command: The tool command.
            workspace: The only writable directory.
            context: The declared executables and resource roots of the toolchain.
            readonly_inputs: Further paths the command may read.
            sealed_executables: Runtime-owned prepared executables and companion paths
                granted read and execute access outside every workspace.
            readonly_trees: Runtime-owned directories outside every workspace that the
                command may read but not write or execute from.
            jvm_mode: Whether to grant OpenJDK's narrow mach-lookup permission on macOS.

        Returns:
            The Bubblewrap argv that runs the confined command.

        Raises:
            SandboxRefusedError: Bubblewrap is missing or not a system executable, an
                executable or resource root lies outside the system paths, the workspace
                overlaps a resource root, or a read-only input lies inside the workspace.
        """
        backend = shutil.which("bwrap", path=_SYSTEM_PROGRAM_PATH)
        if backend is None:
            raise SandboxRefusedError(
                "Restricted Linux execution requires Bubblewrap and permitted user namespaces; "
                "install or enable them explicitly. No unrestricted fallback is available."
            )
        if not _linux_tool_path(Path(backend).resolve()):
            raise SandboxRefusedError("The Linux sandbox backend must use a system executable")
        if any(
            not _linux_tool_path(path) or not _linux_tool_path(path.resolve())
            for path in context.executables
        ):
            raise SandboxRefusedError(
                "Linux tool executables must be installed under the supported system prefixes; "
                "private-home and project executables cannot become toolchain grants."
            )
        roots = {path for path in context.resource_roots if path.exists()}
        system_paths = {Path(value) for value in _LINUX_SYSTEM_RESOURCES}
        system_paths.update(
            Path(value).resolve() for value in _LINUX_SYSTEM_RESOURCES if Path(value).exists()
        )
        for path in roots:
            if (not _linux_tool_path(path) and path not in system_paths) or (
                not _linux_tool_path(path.resolve()) and path.resolve() not in system_paths
            ):
                raise SandboxRefusedError(
                    "Linux toolchain resources must use declared system paths"
                )
            if workspace.is_relative_to(path.resolve()) or path.resolve().is_relative_to(workspace):
                raise SandboxRefusedError(
                    "A job workspace cannot overlap a declared toolchain tree"
                )
        sealed_paths = tuple(path for entry in sealed_executables for path in entry.granted_paths())
        if any(
            _paths_overlap(path, workspace)
            for path in (*readonly_inputs, *readonly_trees, *sealed_paths)
        ):
            raise SandboxRefusedError("Read-only inputs must be outside the writable workspace")
        # Every namespace below is mandatory. Do not use *-try, share-net, or
        # automatic retries: missing kernel/backend support is a closed failure.
        wrapped = [
            backend,
            "--unshare-user",
            "--unshare-ipc",
            "--unshare-pid",
            "--unshare-net",
            "--unshare-uts",
            "--unshare-cgroup",
            "--disable-userns",
            "--cap-drop",
            "ALL",
            "--new-session",
            "--die-with-parent",
            "--proc",
            "/proc",
            "--dev",
            "/dev",
        ]
        # Mount exact binaries as well as resources: /usr/bin, /etc, /home and
        # the host root are never directory grants. Same-path mounts preserve
        # TeX lookup and interpreter contracts without copying host configuration.
        mounts = (
            roots
            | {path for path in context.executables if path.exists()}
            | set(readonly_inputs)
            | set(readonly_trees)
            | set(sealed_paths)
        )
        for path in sorted(mounts, key=lambda value: (len(value.parts), str(value))):
            wrapped.extend(("--ro-bind", str(path), str(path)))
        wrapped.extend(("--bind", str(workspace), str(workspace)))
        # Keep anonymous container storage read-only as well: all generated files
        # must remain in the monitored workspace, rather than an uncounted tmpfs.
        for path in ("/proc", "/dev", "/"):
            wrapped.extend(("--remount-ro", path))
        return [*wrapped, "--", *command]


class UnavailableSandbox(_EveryToolDeclared, GroupProcessTable):
    """Platforms without a supported backend refuse every command.

    Attributes:
        description: How reports name this backend.
        allows_workspace_exec: ``False``: no command runs on an unavailable backend.
        supports_readonly_trees: ``False``: no command runs on an unavailable backend.
    """

    description = "unavailable"
    allows_workspace_exec = False
    supports_readonly_trees = False

    def system_roots(self) -> frozenset[Path]:
        """Return no system resources."""
        return frozenset()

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
        """Refuse every command on platforms without a supported sandbox backend.

        Args:
            command: The tool command.
            workspace: The only writable directory.
            context: The declared executables and resource roots of the toolchain.
            readonly_inputs: Further paths the command may read.
            sealed_executables: Runtime-owned prepared executables and companion paths
                granted read and execute access outside every workspace.
            readonly_trees: Runtime-owned directories outside every workspace that the
                command may read but not write or execute from.
            jvm_mode: Whether to grant OpenJDK's narrow mach-lookup permission on macOS.

        Returns:
            Never returns; always raises :class:`SandboxRefusedError`.

        Raises:
            SandboxRefusedError: Always.
        """
        raise SandboxRefusedError(
            "Restricted execution is unavailable on this platform; supported backends "
            "require macOS sandbox-exec or Linux Bubblewrap with user namespaces."
        )
