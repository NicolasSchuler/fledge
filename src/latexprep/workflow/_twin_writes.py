"""Install complete sets of twin files and undo a failed multi-file publication."""

from __future__ import annotations

import stat
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from ..core.errors import PreparationError
from ..core.file_safety import FileIdentity, regular_file_identity, write_sibling_temporary
from ..workspace.publication_folders import exchange_files, lock_output_parents, rename_exclusive


def _matches_regular_identity(path: Path, expected: FileIdentity) -> bool:
    """Return whether ``path`` itself is a regular file with identity ``expected``."""
    try:
        info = path.lstat()
    except OSError:
        return False
    return stat.S_ISREG(info.st_mode) and FileIdentity.from_stat(info) == expected


@dataclass(frozen=True, slots=True)
class TwinWrite:
    """One file to install, replacing only the exact file accepted before staging."""

    path: Path
    data: bytes
    expected: FileIdentity | None = None
    mode: int | None = None

    @classmethod
    def output(cls, path: Path, data: bytes, *, force: bool, private: bool = False) -> TwinWrite:
        """Allow replacement of an existing output only when explicitly requested."""
        expected = regular_file_identity(path) if force and path.exists() else None
        return cls(path, data, expected, 0o600 if private else None)


@dataclass(slots=True)
class _StagedFile:
    """A sibling file that holds the previous contents after an atomic exchange."""

    write: TwinWrite
    temporary: Path
    identity: FileIdentity

    def install(self) -> None:
        """Install exclusively or check the actual displaced file after a swap."""
        dest, expected = self.write.path, self.write.expected
        if expected is None:
            rename_exclusive(self.temporary, dest)
        else:
            exchange_files(self.temporary, dest)
            if not _matches_regular_identity(self.temporary, expected):
                raise PreparationError(f"File changed on disk during sync: {dest}")

    def check_installed(self) -> None:
        """Detect a save to a newly installed file or an open handle to the old one."""
        if not _matches_regular_identity(self.write.path, self.identity):
            raise PreparationError(f"File changed during publication: {self.write.path}")
        if self.write.expected is not None and not _matches_regular_identity(
            self.temporary, self.write.expected
        ):
            raise PreparationError(f"File changed on disk during sync: {self.write.path}")

    def restore(self) -> None:
        """Reverse only our own replacement, preserving any later edit."""
        dest = self.write.path
        if _matches_regular_identity(self.temporary, self.identity):
            return  # Neither the exclusive move nor the exchange took place.
        if self.write.expected is None:
            if _matches_regular_identity(dest, self.identity):
                dest.unlink()
            return
        if not _matches_regular_identity(dest, self.identity):
            raise PreparationError(f"Destination changed after installation: {dest}")
        exchange_files(self.temporary, dest)
        if not _matches_regular_identity(self.temporary, self.identity):
            raise PreparationError(f"Concurrent edit preserved at {self.temporary}")


def _undo(attempted: Sequence[_StagedFile], cause: BaseException, backup: Path | None) -> None:
    """Preserve old contents and report recovery paths if an undo itself fails."""
    failures: list[str] = []
    for item in reversed(attempted):
        try:
            item.restore()
        except (OSError, PreparationError) as error:
            location = (
                f" (recovery file at {item.temporary})" if item.write.expected is not None else ""
            )
            failures.append(f"{item.write.path}{location}: {error}")
    if failures:
        recovery = f" Pre-apply backups are at {backup}." if backup else ""
        raise PreparationError(
            f"Could not restore all twin outputs after {cause}: {' | '.join(failures)}.{recovery}"
        ) from cause


def _discard_staging(
    staged: Sequence[_StagedFile], backup: Path | None, *, committed: bool
) -> None:
    """Clean every owned file. Leave displaced user data available after a failed undo."""
    leftovers: list[str] = []
    for item in staged:
        try:
            if _matches_regular_identity(item.temporary, item.identity) or (
                committed
                and item.write.expected is not None
                and _matches_regular_identity(item.temporary, item.write.expected)
            ):
                item.temporary.unlink()
            elif committed and (item.temporary.exists() or item.temporary.is_symlink()):
                leftovers.append(str(item.temporary))
        except OSError:
            leftovers.append(str(item.temporary))
    if committed and leftovers:
        recovery = f" Backups are at {backup}." if backup else ""
        raise PreparationError(
            f"Twin outputs were committed. Inspect remaining files at {', '.join(leftovers)}."
            f"{recovery}"
        )


def publish_files(
    writes: Sequence[TwinWrite],
    *,
    backup: Path | None = None,
    publish_copy: Callable[[], None] | None = None,
    check_inputs: Callable[[], None] | None = None,
) -> None:
    """Stage every file before changing any destination and roll back on a later error.

    The optional directory publication runs last. A directory publication
    failure then also restores the patch file, even on a different filesystem.
    """
    staged: list[_StagedFile] = []
    attempted: list[_StagedFile] = []
    committed = False
    try:
        for write in writes:
            write.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = write_sibling_temporary(write.path, write.data, private=write.mode is not None)
            if write.mode is not None:
                tmp.chmod(write.mode)
            staged.append(_StagedFile(write, tmp, regular_file_identity(tmp)))
        try:
            with lock_output_parents(write.path for write in writes):
                if check_inputs is not None:
                    check_inputs()
                for item in staged:
                    attempted.append(item)
                    item.install()
                if check_inputs is not None:
                    check_inputs()
                for item in staged:
                    item.check_installed()
        except BlockingIOError as error:
            raise PreparationError(
                "Another Fledge commit is active in a destination directory."
            ) from error
        if publish_copy is not None:
            publish_copy()
        committed = True
    except BaseException as error:
        _undo(attempted, error, backup)
        raise
    finally:
        _discard_staging(staged, backup, committed=committed)
