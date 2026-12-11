"""A sealed single-architecture Biber that macOS Seatbelt may execute.

TeX Live ships Biber on macOS as a PAR-packed universal binary. The universal
wrapper shells out to the Xcode ``lipo`` stub, and the packed payload execs
itself out of ``$PAR_GLOBAL_TEMP``; neither is reachable under a fail-closed
profile. A single-architecture slice plus a warmed, then read-only, payload
directory is, and both live outside every tool workspace.
"""

from __future__ import annotations

import asyncio
import platform
import re
import stat
import struct
import tempfile
from dataclasses import dataclass, replace
from pathlib import Path
from weakref import WeakKeyDictionary

from ..core.errors import PreparationError
from ..core.file_safety import DirectoryIdentity, FileIdentity, regular_file_identity
from ..runtime.command_runner import CommandRunner, SealedExecutableRegistry
from ..runtime.sandbox import SealedExecutable

# Mach-O universal ("fat") container headers, always big-endian. The 32-bit form
# uses fat_arch records and the 64-bit form fat_arch_64 records.
_FAT_MAGIC_32 = 0xCAFEBABE
_FAT_MAGIC_64 = 0xCAFEBABF
_FAT_HEADER = struct.Struct(">II")  # magic, architecture count
_FAT_ARCH_32 = struct.Struct(">IIIII")  # cpu type, cpu subtype, offset, size, alignment
_FAT_ARCH_64 = struct.Struct(">IIQQII")  # as above, 64-bit offset and size, then reserved
_FAT_CPU_TYPES = {"arm64": 0x0100000C, "x86_64": 0x01000007}
_MAX_FAT_ARCHITECTURES = 64
# The smallest image that can hold a Mach-O header.
_MIN_MACHO_IMAGE_BYTES = 8
# A runtime-owned toolchain copy is interpolated into latexmk's Perl configuration
# and into the command line latexmk builds for it, so its path must be inert in
# both. Application-generated temporary paths satisfy this; nothing else is used.
_INERT_PATH = re.compile(r"[A-Za-z0-9_./-]+")


def host_macho_slice(data: bytes) -> bytes:
    """Return the host-architecture slice of a Mach-O executable image.

    Universal binaries are split here rather than with ``lipo``: the Xcode
    command-line stub that ``lipo`` resolves to is never a permitted grant, and
    a universal Biber wrapper would shell out to it inside the sandbox.

    Args:
        data: The executable image.

    Returns:
        The slice for the host architecture; a single-architecture image is already the
        slice and is returned unchanged.

    Raises:
        PreparationError: The image is too small to inspect, its universal header is
            truncated or unusable, the host architecture is unsupported, or the host's
            slice is missing or lies outside its container.
    """
    if len(data) < _MIN_MACHO_IMAGE_BYTES:
        raise PreparationError("The tool executable is too small to inspect")
    magic, count = _FAT_HEADER.unpack_from(data)
    if magic not in {_FAT_MAGIC_32, _FAT_MAGIC_64}:
        return data
    record = _FAT_ARCH_64 if magic == _FAT_MAGIC_64 else _FAT_ARCH_32
    table_end = _FAT_HEADER.size + count * record.size
    if not 1 <= count <= _MAX_FAT_ARCHITECTURES or table_end > len(data):
        raise PreparationError("The universal executable header is truncated or unusable")
    machine = platform.machine()
    if machine not in _FAT_CPU_TYPES:
        raise PreparationError(f"Unsupported host architecture for tool isolation: {machine}")
    for index in range(count):
        cpu_type, _, offset, size, *_ = record.unpack_from(
            data, _FAT_HEADER.size + index * record.size
        )
        if cpu_type != _FAT_CPU_TYPES[machine]:
            continue
        if size < _MIN_MACHO_IMAGE_BYTES or offset < table_end or offset + size > len(data):
            raise PreparationError("The universal executable slice lies outside its container")
        return data[offset : offset + size]
    raise PreparationError(f"The universal executable has no {machine} slice")


def seal_toolchain(root: Path) -> None:
    """Drop every write bit so granted execution cannot be redirected later.

    Directories and executable files become ``0o500``, other regular files ``0o400``.

    Args:
        root: The toolchain directory to seal, including everything below it.

    Raises:
        PreparationError: The directory contains an entry that is neither a directory
            nor a regular file.
    """
    for path in sorted(root.rglob("*"), reverse=True):
        info = path.lstat()
        if stat.S_ISDIR(info.st_mode):
            path.chmod(0o500)
        elif stat.S_ISREG(info.st_mode):
            path.chmod(0o500 if info.st_mode & 0o111 else 0o400)
        else:
            raise PreparationError("The prepared tool payload contains an unsupported entry")
    root.chmod(0o500)


@dataclass(frozen=True, slots=True)
class BiberToolchain:
    """A runtime-owned single-architecture Biber with its extracted PAR payload.

    ``executable`` lives beside ``payload`` rather than inside it, so no granted
    program is ever reachable from its own writable workspace during warm-up.

    Attributes:
        executable: The single-architecture Biber copy.
        payload: The directory that holds the extracted PAR payload.
        identity: The identity of ``executable`` as this runner prepared it.
        payload_identity: The identity of ``payload`` as this runner created it.
        sealed: Whether the warmed copy has been made read-only.
    """

    executable: Path
    payload: Path
    identity: FileIdentity
    payload_identity: DirectoryIdentity
    sealed: bool = False

    def validate(self) -> None:
        """Confirm the granted copies are still the ones this runner prepared.

        Raises:
            PreparationError: The executable or the payload directory was modified or
                replaced.
        """
        info = self.executable.lstat()
        if not stat.S_ISREG(info.st_mode) or FileIdentity.from_stat(info) != self.identity:
            raise PreparationError("The prepared bibliography tool was modified or replaced")
        info = self.payload.lstat()
        if not stat.S_ISDIR(info.st_mode) or DirectoryIdentity.from_stat(info) != (
            self.payload_identity
        ):
            raise PreparationError("The prepared bibliography payload was replaced")

    def seal(self) -> BiberToolchain:
        """Make the warmed copy read-only; it is ready to grant from then on.

        Returns:
            A copy of this value with the sealed executable's identity and ``sealed`` set.

        Raises:
            PreparationError: The toolchain directory contains an unsupported entry.
        """
        seal_toolchain(self.executable.parent)
        return replace(self, identity=regular_file_identity(self.executable), sealed=True)


def create_biber_toolchain(source: Path, directory: Path, *, max_file_bytes: int) -> BiberToolchain:
    """Copy the host slice of ``source`` into a new directory below ``directory``.

    The copy still needs one warm-up run, which unpacks its payload, before it
    is sealed.

    Args:
        source: The installed Biber executable.
        directory: The runtime-owned directory below which the copy is created; its
            path must consist of letters, digits, underscores, dots, slashes or hyphens.
        max_file_bytes: The largest size the installed executable may have.

    Returns:
        The unsealed toolchain with an empty payload directory.

    Raises:
        PreparationError: ``source`` exceeds ``max_file_bytes``, its image cannot be
            sliced for the host, or ``directory`` is not an inert path.
    """
    if source.stat().st_size > max_file_bytes:
        raise PreparationError("The installed biber exceeds the tool file size limit")
    image = host_macho_slice(source.read_bytes())
    # The names below it are fixed or random letters and digits, so only the parent
    # directory can make the path unfit.
    if not _INERT_PATH.fullmatch(str(directory)):
        raise PreparationError(
            "An isolated bibliography tool needs a path of letters, digits, underscores, "
            f"dots, slashes or hyphens: {directory}"
        )
    directory.mkdir(parents=True, exist_ok=True)
    base = Path(tempfile.mkdtemp(prefix="biber-", dir=directory))
    executable, payload = base / "biber", base / "payload"
    with executable.open("xb") as outgoing:
        outgoing.write(image)
    executable.chmod(0o500)
    payload.mkdir(mode=0o700)
    return BiberToolchain(
        executable,
        payload,
        regular_file_identity(executable),
        DirectoryIdentity.from_stat(payload.stat()),
    )


class BiberPreparation:
    """Whether this runner's sealed Biber is absent, warming up, ready or failed for good.

    Attributes:
        lock: The lock that serialises preparing the toolchain.
        toolchain: The prepared toolchain, or ``None`` before preparation and after a
            failure.
        failure: The message of the failure that ended preparation for good, or ``None``.
        failure_cause: The underlying exception for ``failure``, preserved across cached
            replays so callers can still inspect ``__cause__``.
    """

    def __init__(self) -> None:
        self.lock = asyncio.Lock()
        self.toolchain: BiberToolchain | None = None
        self.failure: str | None = None
        self.failure_cause: BaseException | None = None

    @property
    def ready(self) -> bool:
        """Whether a sealed toolchain is prepared and may be granted."""
        return self.toolchain is not None and self.toolchain.sealed

    def fail(self, message: str, *, cause: BaseException | None = None) -> None:
        """Record the failure that ends preparation for good and drop the toolchain."""
        self.failure = message
        self.failure_cause = cause
        self.toolchain = None

    def scope(self, command: list[str]) -> BiberToolchain | None:
        """Return the prepared payload only when this command may execute Biber.

        The runtime-owned path appears in the version probe and in the ``$biber``
        rule of a latexmk build that permits Biber. A build that disabled Biber
        never mentions it and therefore never receives these grants.

        Args:
            command: The command line about to run.

        Returns:
            The validated toolchain when an argument mentions its executable, otherwise
            ``None``.

        Raises:
            PreparationError: The prepared copies were modified or replaced.
        """
        toolchain = self.toolchain
        if toolchain is None or not any(str(toolchain.executable) in arg for arg in command):
            return None
        toolchain.validate()
        return toolchain


_PREPARATIONS: WeakKeyDictionary[SealedExecutableRegistry, BiberPreparation] = WeakKeyDictionary()


def sealed_biber_executable(toolchain: BiberToolchain) -> SealedExecutable:
    """Describe ``toolchain`` as a :class:`SealedExecutable` for sandbox grants.

    PAR execs its payload out of ``PAR_GLOBAL_TEMP``; pointing it at the warmed,
    runtime-owned payload directory avoids executing out of a per-command temporary.

    Args:
        toolchain: The prepared Biber executable and payload directory.

    Returns:
        The sealed executable descriptor with its validator and environment variable.
    """
    return SealedExecutable(
        executable=toolchain.executable,
        payload=toolchain.payload,
        environment=(("PAR_GLOBAL_TEMP", str(toolchain.payload)),),
        validator=toolchain.validate,
        allow_workspace_payload=not toolchain.sealed,
    )


def biber_needs_preparation(runner: CommandRunner) -> bool:
    """Return whether running Biber on ``runner`` still requires a sealed copy.

    Args:
        runner: The restricted tool runner.

    Returns:
        ``True`` when the runner's sandbox forbids execution inside the writable workspace
        and no sealed Biber copy has been prepared for it yet.
    """
    registry = runner.launch_capabilities.sealed_executables
    if registry is None:
        return False
    preparation = _PREPARATIONS.get(registry)
    return preparation is None or not preparation.ready


async def prepare_biber(runner: CommandRunner, root: Path) -> Path | None:
    """Prepare a sandbox-executable Biber once per runner; ``None`` keeps the plain tool.

    Only backends that block execution inside the writable workspace (such as macOS
    Seatbelt) need the sealed copy. Linux Bubblewrap already permits execution inside
    the bound workspace, so nothing is prepared there.

    Args:
        runner: The restricted tool runner.
        root: The directory under which the copy is made when no job scope is active.

    Returns:
        The sealed Biber executable, or ``None`` where no copy is needed.

    Raises:
        PreparationError: The copy could not be prepared, now or in an earlier attempt.
    """
    registry = runner.launch_capabilities.sealed_executables
    if registry is None:
        return None
    preparation = _PREPARATIONS.setdefault(registry, BiberPreparation())
    async with preparation.lock:
        if preparation.toolchain is not None and preparation.toolchain.sealed:
            return preparation.toolchain.executable
        if preparation.failure is not None:
            raise PreparationError(preparation.failure) from preparation.failure_cause
        try:
            return await _warm_and_seal_biber(runner, registry, preparation, root)
        except (OSError, PreparationError) as error:
            preparation.fail(str(error), cause=error)
            # An unusable copy must never stay the resolved tool: a later
            # probe would run it with no grants instead of reporting this.
            registry.forget_sealed_executable("biber")
            raise PreparationError(str(error)) from error
        except BaseException:
            # Cancellation during warm-up must not leave an unsealed copy registered.
            if preparation.toolchain is not None and not preparation.toolchain.sealed:
                preparation.toolchain = None
            registry.forget_sealed_executable("biber")
            raise


async def _warm_and_seal_biber(
    runner: CommandRunner,
    registry: SealedExecutableRegistry,
    preparation: BiberPreparation,
    root: Path,
) -> Path:
    """Create, warm up and seal the Biber copy, and register it with ``runner``.

    Args:
        runner: The restricted tool runner.
        registry: The owner of prepared tool grants, shared by wrappers of the runner.
        preparation: The runner's Biber preparation state.
        root: The fallback directory when no job scope is active.

    Returns:
        The executable of the copy.
    """
    source = registry.resolve_tool("biber")
    # The payload is counted against the job temporary budget: it is created
    # under the monitored job root whenever a job scope is active.
    base = registry.toolchain_directory(root)
    toolchain = create_biber_toolchain(source, base, max_file_bytes=runner.limits.max_file_bytes)
    preparation.toolchain = toolchain
    registry.register_sealed_executable("biber", sealed_biber_executable(toolchain))
    # The first exec stage unpacks only a handful of files, so the warm-up
    # itself must be allowed to execute inside the payload directory.
    await runner.tool_version(["biber", "--noconf", "--version"], toolchain.payload)
    sealed = toolchain.seal()
    preparation.toolchain = sealed
    registry.register_sealed_executable("biber", sealed_biber_executable(sealed))
    return sealed.executable
