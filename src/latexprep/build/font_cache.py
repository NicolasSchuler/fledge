r"""A sealed per-job luaotfload font database that LuaLaTeX builds read instead of rebuilding it.

Every build starts with an empty ``TEXMFVAR``, so luaotfload would scan every font of the TeX
distribution and of the system on each LuaLaTeX build, which takes seconds. Once per job, a
sandboxed warm-up writes the font names database into a runtime-owned folder, which is then
made read-only. Each LuaLaTeX build gets a copy of the database in its own writable cache,
because luaotfload reads the database only from there, and reads the sealed folder's font
caches through ``TEXMFCACHE``.
"""

from __future__ import annotations

import asyncio
import logging
import os
import shutil
import stat
import tempfile
import time
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from weakref import WeakKeyDictionary

from ..core.errors import PreparationError
from ..runtime.runner import ToolRunner

logger = logging.getLogger(__name__)

# A name lookup makes luaotfload build its names database; the font itself need not exist.
WARM_UP_DOCUMENT = (
    "\\documentclass{article}\n\\begin{document}\n"
    "\\font\\probe={name:Latin Modern Roman} at 10pt \\probe Fledge\n\\end{document}\n"
)
WARM_UP_MAIN = "font-cache-warm-up.tex"
# Where luaotfload keeps its names database below a TEXMFVAR.
_NAMES_DIRECTORY = Path("luatex-cache", "generic", "names")
_NAMES_DATABASE_PREFIX = "luaotfload-names."
# A runtime path reaches TEXMFCACHE, whose entries ":" separates.
_CACHE_PATH_SEPARATOR = ":"


@dataclass(slots=True)
class FontCachePreparation:
    """The font cache of one runner: prepared once, or failed once.

    Attributes:
        lock: Serializes the preparation, so concurrent builds wait for one warm-up.
        directory: The sealed ``TEXMFVAR`` tree that holds the cache, once prepared.
        failure: Why the preparation failed, once it did; builds then run without it.
    """

    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    directory: Path | None = None
    failure: str | None = None


def has_names_database(texmf_var: Path) -> bool:
    """Return whether ``texmf_var`` holds a luaotfload names database."""
    names = texmf_var / _NAMES_DIRECTORY
    return names.is_dir() and any(
        entry.name.startswith(_NAMES_DATABASE_PREFIX) for entry in names.iterdir()
    )


def seal_font_cache(texmf_var: Path) -> Path:
    """Make the warmed cache read-only and return it.

    Args:
        texmf_var: The ``TEXMFVAR`` tree the warm-up wrote.

    Returns:
        The same tree, which no tool may now change.

    Raises:
        PreparationError: The tree holds no names database, a link, or a path that
            ``TEXMFCACHE`` cannot carry.
    """
    if texmf_var.is_symlink():
        raise PreparationError("The font cache warm-up left a link")
    if not has_names_database(texmf_var):
        raise PreparationError("The font cache warm-up wrote no luaotfload names database")
    if _CACHE_PATH_SEPARATOR in str(texmf_var):
        raise PreparationError("The font cache path cannot be listed in TEXMFCACHE")
    for folder, directories, files in os.walk(texmf_var, topdown=False):
        for name in files:
            path = Path(folder, name)
            if path.is_symlink():
                raise PreparationError("The font cache warm-up left a link")
            path.chmod(stat.S_IRUSR | stat.S_IRGRP | stat.S_IROTH)
        for name in directories:
            path = Path(folder, name)
            if path.is_symlink():
                raise PreparationError("The font cache warm-up left a link")
            path.chmod(stat.S_IRUSR | stat.S_IXUSR | stat.S_IRGRP | stat.S_IXGRP)
    texmf_var.chmod(stat.S_IRUSR | stat.S_IXUSR | stat.S_IRGRP | stat.S_IXGRP)
    return texmf_var


def copy_names_database(sealed: Path, texmf_var: Path) -> None:
    """Give a build's writable cache its own copy of the sealed names database.

    luaotfload reads its names database only from the writable cache, so each build needs
    a copy; the font caches themselves are read from the sealed tree. A cache that already
    has a database keeps it. The copy runs outside the sandbox and follows links, so the
    runner makes it only before any tool has run with ``texmf_var``.

    Args:
        sealed: The sealed ``TEXMFVAR`` tree.
        texmf_var: The build's writable ``TEXMFVAR`` tree.
    """
    target = texmf_var / _NAMES_DIRECTORY
    if target.is_dir():
        return
    target.mkdir(parents=True)
    try:
        for entry in (sealed / _NAMES_DIRECTORY).iterdir():
            if entry.is_file() and not entry.is_symlink():
                copied = target / entry.name
                shutil.copyfile(entry, copied)
                copied.chmod(stat.S_IRUSR | stat.S_IWUSR)
    except BaseException:
        shutil.rmtree(target, ignore_errors=True)
        raise


_PREPARATIONS: WeakKeyDictionary[ToolRunner, FontCachePreparation] = WeakKeyDictionary()


def prepared_font_cache(runner: ToolRunner) -> Path | None:
    """Return the sealed luaotfload font cache prepared for ``runner``, if any.

    Args:
        runner: The restricted tool runner.

    Returns:
        The sealed ``TEXMFVAR`` tree, or ``None`` if none has been prepared.
    """
    cache = _PREPARATIONS.get(runner)
    return None if cache is None else cache.directory


async def prepare_font_cache(runner: ToolRunner, root: Path) -> Path | None:
    """Prepare the sealed luaotfload font cache once per runner, if the backend allows it.

    A failure is logged and remembered, not raised: builds then run as before, only
    more slowly.

    Args:
        runner: The restricted tool runner.
        root: The directory under which the cache is made when no job scope is active.

    Returns:
        The sealed cache, or ``None`` where the backend offers none or preparing it
        failed.
    """
    if not runner.sandbox.supports_readonly_trees:
        return None
    cache = _PREPARATIONS.setdefault(runner, FontCachePreparation())
    async with cache.lock:
        if cache.directory is None and cache.failure is None:
            try:
                cache.directory = await _warm_and_seal_font_cache(runner, root)
            except (OSError, PreparationError) as error:
                cache.failure = str(error)
                logger.info("font cache: not prepared (%s)", type(error).__name__)
        return cache.directory


async def _warm_and_seal_font_cache(runner: ToolRunner, root: Path) -> Path:
    """Run the warm-up in a runtime-owned folder and seal what it wrote.

    Args:
        runner: The restricted tool runner.
        root: The fallback directory when no job scope is active.

    Returns:
        The sealed ``TEXMFVAR`` tree.
    """
    # Like the Biber copy, the cache counts against the job's temporary budget.
    base = runner.toolchain_directory(root)
    workspace = Path(tempfile.mkdtemp(prefix="font-cache-", dir=base))
    (workspace / WARM_UP_MAIN).write_text(WARM_UP_DOCUMENT, encoding="utf-8")
    texmf_var = runner.keep_tex_cache(workspace)
    started = time.monotonic()
    # The probe font may be missing; only the names database that the lookup writes
    # matters, which sealing checks.
    await runner.run(
        ["lualatex", "-interaction=nonstopmode", "-no-shell-escape", WARM_UP_MAIN],
        cwd=workspace,
        workspace=workspace,
    )
    logger.debug("font cache: warmed in %.2f s", time.monotonic() - started)
    return seal_font_cache(texmf_var)


def attach_font_cache(runner: ToolRunner, workspace: Path, sealed: Path | None = None) -> Path:
    """Keep ``workspace``'s ``TEXMFVAR`` and seed it from ``sealed`` before first use.

    Args:
        runner: The restricted tool runner.
        workspace: The build's workspace.
        sealed: The sealed ``TEXMFVAR`` tree to share, or ``None`` to use the runner's
            already-prepared font cache.

    Returns:
        The kept ``TEXMFVAR`` directory inside ``workspace``'s tool state.
    """
    cache = prepared_font_cache(runner) if sealed is None else sealed
    return runner.keep_tex_cache(
        workspace,
        readonly_cache=cache,
        init=None if cache is None else partial(copy_names_database, cache),
    )
