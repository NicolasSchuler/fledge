r"""Ask the TeX installation which files it holds, through ``kpsewhich`` under isolation.

A project may read a file of the installation by its bare name, as
``\input{glyphtounicode}`` and ``\bibliography{IEEEabrv}`` do, and a local class may
shadow a system one. Both ask
``kpsewhich`` from an empty folder, so that the project's own files cannot answer, and
both share the bounds and the reading of its output here.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from pathlib import Path, PurePosixPath

from ..core.errors import PreparationError
from ..core.file_safety import read_regular_file
from ..runtime.command_runner import CommandRunner
from ..tex.source_resolution import InstalledInputs

logger = logging.getLogger(__name__)

# Most names one lookup asks about, a figure counting once per suffix; a project that lacks
# more is reported as it is.
MAX_INSTALLATION_NAMES = 64


async def installed_files(
    names: Sequence[str], work: Path, runner: CommandRunner
) -> dict[str, str]:
    """Return the installation path of each of ``names`` that ``kpsewhich`` finds.

    Args:
        names: Plain file names with their suffixes, at most ``MAX_INSTALLATION_NAMES``.
        work: A new directory in which the version probe and the lookup each get their own
            folder.
        runner: The runner of ``kpsewhich``.

    Returns:
        The absolute path of each name found, by name; a name the installation lacks is
        absent.

    Raises:
        PreparationError: More names than the bound were given, the lookup did not complete
            within its limits or exited with a status that is not a count of the names, or it
            returned a relative path, several paths for one name, or a number of files that
            contradicts its status.
        OSError: A lookup folder cannot be created.
    """
    if len(names) > MAX_INSTALLATION_NAMES:
        raise PreparationError(f"At most {MAX_INSTALLATION_NAMES} names are looked up at once.")
    (work / "version").mkdir(parents=True)
    await runner.tool_version(["kpsewhich", "--version"], work / "version")
    lookup = work / "lookup"
    lookup.mkdir()
    # Without --format, kpsewhich searches by suffix: TeX's paths for .tex, .cls or .def
    # and for unknown suffixes, BibTeX's for .bib.
    execution = await runner.run(["kpsewhich", *names], cwd=lookup, workspace=lookup)
    # kpsewhich exits with the number of names it found no file for.
    if not execution.within_limits or not 0 <= execution.returncode <= len(names):
        raise PreparationError(
            f"TeX installation lookup did not complete: {execution.failure_reason('kpsewhich')}"
        )
    found: dict[str, str] = {}
    wanted = set(names)
    for line in execution.stdout.splitlines():
        path = line.strip()
        name = PurePosixPath(path).name
        if not path or name not in wanted:
            continue
        if not Path(path).is_absolute() or name in found:
            raise PreparationError("TeX installation lookup returned ambiguous evidence")
        found[name] = path
    # Output that names more or fewer files than the status says contradicts it.
    if len(wanted) - len(found) != execution.returncode:
        raise PreparationError("TeX installation lookup returned ambiguous evidence")
    return found


async def ask_installation(
    names: Sequence[str], work: Path, runner: CommandRunner
) -> InstalledInputs | None:
    r"""Ask which of the bare input names a project lacks the TeX installation holds.

    Args:
        names: The names from ``installation_candidates``; only the first
            ``MAX_INSTALLATION_NAMES`` are asked about.
        work: A new directory for the lookup.
        runner: The runner of ``kpsewhich``.

    Returns:
        The names asked about and those found; an unanswered ``InstalledInputs`` when the
        installation cannot answer, as without ``kpsewhich`` on the search path, so that
        a bare name it may hold is not reported missing; ``None`` when there is nothing to
        ask.
    """
    asked = list(names[:MAX_INSTALLATION_NAMES])
    if len(names) > len(asked):
        logger.warning(
            "TeX installation lookup asks about %d of %d names; the rest are reported missing",
            len(asked),
            len(names),
        )
    if not asked:
        return None
    try:
        found = await installed_files(asked, work, runner)
    except (PreparationError, OSError) as error:
        logger.warning(
            "TeX installation lookup for %d input names failed, so the bare names it may hold "
            "are reported as not checked: %s",
            len(asked),
            error,
        )
        return InstalledInputs(frozenset(), {}, answered=False)
    logger.debug("TeX installation holds %d of %d input names", len(found), len(asked))
    return InstalledInputs(frozenset(asked), found)


# Larger class or package files are left to the analysis.
_MAX_COMPARED_BYTES = 8 * 1024 * 1024
# Default bounds of ``InstallationCache``: sized for a long editor session without unbounded growth.
DEFAULT_INSTALLATION_CACHE_ENTRIES = 512
DEFAULT_INSTALLATION_CACHE_TTL_SECONDS = 300.0


class InstallationCache:
    """Bounded, time-limited cache of TeX installation lookup answers (``kpsewhich``).

    Long-lived callers such as ``fledge lsp`` inspect the same paper on every save;
    reusing positive and negative ``kpsewhich`` answers avoids spawning TeX Live's
    filename database lookup on every check. Unanswered lookups (for example when
    ``kpsewhich`` is unavailable or fails) are not cached.

    Args:
        max_entries: Maximum cached file names before the oldest entries are evicted.
        ttl_seconds: Seconds before a cached entry expires and is looked up again.
        lookup: Underlying lookup callable; defaults to :func:`ask_installation`.
        clock: Monotonic clock used for expiry checks.
    """

    def __init__(
        self,
        *,
        max_entries: int = DEFAULT_INSTALLATION_CACHE_ENTRIES,
        ttl_seconds: float = DEFAULT_INSTALLATION_CACHE_TTL_SECONDS,
        lookup: Callable[
            [Sequence[str], Path, CommandRunner], Awaitable[InstalledInputs | None]
        ] = ask_installation,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._max_entries = max(1, max_entries)
        self._ttl_seconds = max(0.0, ttl_seconds)
        self._lookup = lookup
        self._clock = clock
        # Maps bare file name -> (recorded_at, installed_path_or_None) in insertion order.
        self._entries: dict[str, tuple[float, str | None]] = {}

    def clear(self) -> None:
        """Discard all cached lookup entries."""
        self._entries.clear()

    def _partition(
        self, asked: Sequence[str], now: float
    ) -> tuple[list[str], dict[str, str], list[str]]:
        """Split ``asked`` into valid cached names, their paths and uncached names."""
        cached_asked: list[str] = []
        found: dict[str, str] = {}
        uncached: list[str] = []
        for name in asked:
            entry = self._entries.get(name)
            if entry is not None and (now - entry[0]) < self._ttl_seconds:
                cached_asked.append(name)
                if entry[1] is not None:
                    found[name] = entry[1]
            else:
                self._entries.pop(name, None)
                uncached.append(name)
        return cached_asked, found, uncached

    def _store(self, fresh: InstalledInputs) -> None:
        """Record fresh lookup answers and evict the oldest entries past ``_max_entries``."""
        recorded = self._clock()
        for name in fresh.asked:
            self._entries.pop(name, None)
            self._entries[name] = (recorded, fresh.found.get(name))
        while len(self._entries) > self._max_entries:
            self._entries.pop(next(iter(self._entries)))

    async def __call__(
        self, names: Sequence[str], work: Path, runner: CommandRunner
    ) -> InstalledInputs | None:
        """Resolve ``names`` from the cache, asking the installation only for missing names."""
        deduped = list(dict.fromkeys(names))
        asked = deduped[:MAX_INSTALLATION_NAMES]
        if len(deduped) > len(asked):
            logger.warning(
                "TeX installation lookup asks about %d of %d names; the rest are reported missing",
                len(asked),
                len(deduped),
            )
        if not asked:
            return None
        cached_asked, found, uncached = self._partition(asked, self._clock())
        if not uncached:
            return InstalledInputs(frozenset(cached_asked), found)
        fresh = await self._lookup(uncached, work, runner)
        if fresh is None:
            return InstalledInputs(frozenset(cached_asked), found) if cached_asked else None
        if not fresh.answered:
            return InstalledInputs(frozenset(), {}, answered=False)
        self._store(fresh)
        found.update(fresh.found)
        return InstalledInputs(frozenset(cached_asked) | fresh.asked, found)


def identical_copies(
    root: Path, packages: Mapping[str, Sequence[str]], found: Mapping[str, str]
) -> frozenset[str]:
    """Return the project's class and package files whose bytes equal the installation's copy.

    Args:
        root: The project folder.
        packages: The project paths of each class and package file name.
        found: The installation path of each file name the installation holds.

    Returns:
        The project paths of the identical copies; a file that cannot be read is not one.
    """
    identical = set()
    for name, paths in packages.items():
        if name not in found:
            continue
        try:
            installed = read_regular_file(Path(found[name]), _MAX_COMPARED_BYTES)
        except OSError:
            continue
        for path in paths:
            try:
                if read_regular_file(root / path, _MAX_COMPARED_BYTES) == installed:
                    identical.add(path)
            except OSError:
                continue
    return frozenset(identical)
