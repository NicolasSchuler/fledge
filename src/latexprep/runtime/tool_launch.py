"""What every tool command starts with: resource-limit wrapper, environment and refusal check.

``with_ulimits`` wraps the final argv in a fixed shell that lowers the kernel limits
before it replaces itself with the tool. ``create_tool_environment`` builds the
variables a tool sees, from nothing: no variable of the caller is inherited, and every
cache or temporary location points into a fresh per-command state directory inside the
tool's own workspace. ``sandbox_refusal`` recognises the messages a sandbox backend
prints when it cannot isolate a command. Choosing and building the sandbox itself is
``sandbox``'s job, and running the command is ``runtime``'s.
"""

from __future__ import annotations

import contextlib
import os
import stat
import tempfile
from collections.abc import Sequence
from pathlib import Path
from typing import NamedTuple

from ..core.errors import SandboxRefusedError
from ..core.limits import KIB
from .toolchain import ToolContext, texlive_root

# Open descriptors one tool process may hold. A TeX run holds the source, its inputs,
# fonts and outputs at once; this is far above that and far below the system limit.
OPEN_FILE_LIMIT = 256
MIN_OPEN_FILE_LIMIT = 64
MAX_OPEN_FILE_LIMIT = 1024
# The name the limit shell reports for itself in its own error messages.
_LIMIT_SHELL_NAME = "fledge-limits"
_REFUSAL_MARKERS = ("sandbox_apply:", "sandbox initialization failed", "sandbox_compile:")
_BUBBLEWRAP_PREFIX = "bwrap:"
# TeX wraps log lines at 79 columns unless told otherwise; wrapping splits long citation
# and label names mid-word and hides them from the log parser.
_TEX_LOG_LINE_COLUMNS = 1000
_TEX_ERROR_CONTEXT_COLUMNS = 254
_TEX_ERROR_HALF_CONTEXT_COLUMNS = 238
_STATE_DIRECTORIES = (
    "tmp",
    "config",
    "cache",
    "data",
    "home",
    "texmf",
    "texmf-config",
    "texmf-var",
)
# The trees of a TeX Live distribution directory, in search order.
_DISTRIBUTION_TREES = ("texmf-config", "texmf-var", "texmf-dist")
# Allowlisted per-command environment overrides that tool adapters may request.
ALLOWED_EXTRA_ENV = frozenset(
    {
        "APPDATA",
        "DICPATH",
        "GTK_USE_PORTAL",
        "INKSCAPE_PROFILE_DIR",
        "MAGICK_CONFIGURE_PATH",
        "MAGICK_DISK_LIMIT",
        "MAGICK_MAP_LIMIT",
        "MAGICK_MEMORY_LIMIT",
        "MAGICK_OCL_DEVICE",
        "MAGICK_SYNCHRONIZE",
        "MAGICK_TEMPORARY_PATH",
        "MAGICK_THREAD_LIMIT",
        "MAGICK_TIME_LIMIT",
        "PYTHONUTF8",
    }
)


class ToolEnvironment(NamedTuple):
    """The environment of one tool command.

    Attributes:
        variables: The variables the tool runs with; nothing else is in its environment.
        state_directory: The fresh per-command directory that holds the tool's temporary,
            configuration and cache locations.
    """

    variables: dict[str, str]
    state_directory: Path


def sandbox_refusal(stderr: str) -> bool:
    """Return whether a backend reported that it could not apply its isolation.

    Seatbelt names its failures inside a longer line; Bubblewrap prefixes every
    message it prints itself (such as a refused user namespace) with ``bwrap:``.

    Args:
        stderr: The standard error output of the sandboxed command.

    Returns:
        ``True`` when ``stderr`` starts with the Bubblewrap prefix after leading whitespace
        or contains one of the refusal markers.
    """
    return stderr.lstrip().startswith(_BUBBLEWRAP_PREFIX) or any(
        marker in stderr for marker in _REFUSAL_MARKERS
    )


def with_ulimits(
    command: list[str],
    *,
    max_file_bytes: int,
    timeout_seconds: int,
    open_files: int | None = None,
) -> list[str]:
    """Return ``command`` behind a shell that lowers core, file-size, CPU and descriptor limits.

    The shell script is fixed and trusted; the command's own arguments are only ever
    passed on as arguments, never interpreted as shell source. Core files are disabled
    and the descriptor limit defaults to ``OPEN_FILE_LIMIT``. The shell is ``/bin/bash``
    where it exists, because the file-size argument is computed in the 1024-byte units
    bash uses, and ``/bin/sh`` otherwise.

    Args:
        command: The argv of the tool.
        max_file_bytes: The largest file the tool may write, in bytes; the limit is set in
            whole KiB, rounded down.
        timeout_seconds: The CPU time limit, in seconds.
        open_files: Optional open-descriptor limit between ``MIN_OPEN_FILE_LIMIT`` and
            ``MAX_OPEN_FILE_LIMIT``; ``None`` uses ``OPEN_FILE_LIMIT``.

    Returns:
        The argv that runs the limit shell, which then replaces itself with ``command``.

    Raises:
        ValueError: ``open_files`` is not an integer within the permitted bounds.
    """
    fd_limit = OPEN_FILE_LIMIT if open_files is None else open_files
    if type(fd_limit) is not int or not (MIN_OPEN_FILE_LIMIT <= fd_limit <= MAX_OPEN_FILE_LIMIT):
        raise ValueError(
            f"open_files must be an integer between {MIN_OPEN_FILE_LIMIT} and {MAX_OPEN_FILE_LIMIT}"
        )
    script = (
        'ulimit -c 0 || exit 125; ulimit -f "$1" || exit 125; '
        'ulimit -t "$2" || exit 125; ulimit -n "$3" || exit 125; '
        'shift 3; exec "$@"'
    )
    # `ulimit -f` counts 1024-byte units in bash outside POSIX mode, which is
    # what the computed argument assumes. Dash, the Debian/Ubuntu /bin/sh,
    # counts 512-byte blocks instead and would halve the limit; macOS /bin/sh
    # is bash and already agrees with /bin/bash here.
    shell = "/bin/bash" if Path("/bin/bash").is_file() else "/bin/sh"
    return [
        shell,
        "-c",
        script,
        _LIMIT_SHELL_NAME,
        str(max_file_bytes // KIB),
        str(timeout_seconds),
        str(fd_limit),
        *command,
    ]


def tool_state_directory(workspace: Path) -> Path:
    """Return the directory that holds the state of the commands run in ``workspace``.

    :func:`create_tool_environment` creates each command's state directory there. Tools
    write their own files there, for example the font cache luaotfload keeps under
    ``TEXMFVAR``, and read them back; the TeX recorder lists such reads as inputs.
    """
    return workspace / ".tool-state"


def kept_tex_cache_directory(workspace: Path) -> Path:
    """Return the ``TEXMFVAR`` that the commands of ``workspace`` share when it is kept.

    A build that keeps its TeX cache (``ToolRunner.keep_tex_cache``) writes luaotfload's
    font caches here instead of into the state directory of one command, so they are still
    there when the build's evidence is read; the workspace is removed with the job.
    """
    return tool_state_directory(workspace) / "texmf-var"


def _require_plain_folder(path: Path) -> None:
    """Create the folder ``path`` unless it exists, and refuse a link or a file in its place.

    Fledge writes into a workspace's tool state outside the sandbox, while the sandboxed
    tools of that workspace may change it, so it never follows a link that one of them
    left there. Only ``path`` itself is created; its parent is such a folder already.

    Args:
        path: The folder.

    Raises:
        SandboxRefusedError: Something other than a folder, such as a link, is at ``path``.
    """
    with contextlib.suppress(FileExistsError):
        path.mkdir()
    if not stat.S_ISDIR(path.lstat().st_mode):
        raise SandboxRefusedError(
            "A tool replaced a folder of its workspace's tool state with a link or a file"
        )


def _validated_extra_env(extra_env: Sequence[tuple[str, str]]) -> dict[str, str]:
    """Validate allowlisted per-command environment overrides."""
    validated: dict[str, str] = {}
    for key, value in extra_env:
        if key not in ALLOWED_EXTRA_ENV:
            raise SandboxRefusedError(f"Environment override {key!r} is not permitted")
        if "\0" in value or "\n" in value or "\r" in value:
            raise SandboxRefusedError(f"Environment override {key!r} contains control characters")
        validated[key] = value
    return validated


def create_tool_environment(
    workspace: Path,
    context: ToolContext,
    *,
    source_date_epoch: str,
    texmf_var: Path | None = None,
    readonly_tex_cache: Path | None = None,
    provide_isolated_home: bool = False,
    extra_env: Sequence[tuple[str, str]] = (),
) -> ToolEnvironment:
    """Create a fresh state directory under ``workspace`` and the environment that uses it.

    Nothing is inherited from the caller. The state directory (``.tool-state/invocation-*``)
    holds the tool's temporary, configuration and cache locations; the caller removes it
    when the command ends, because a later command must never find an earlier one's files.
    A TeX Live executable uses the search variables of its own installation. The shared
    grants can include other installations belonging to unrelated tools.

    Args:
        workspace: The tool's workspace, under which the state directory is created.
        context: The tool whose search paths become ``PATH`` and whose executable locates
            TeX Live.
        source_date_epoch: The value of ``SOURCE_DATE_EPOCH`` for reproducible output.
        texmf_var: The ``TEXMFVAR`` that outlives the command, which is the workspace's
            :func:`kept_tex_cache_directory` and is created when missing, or ``None`` for
            one in the state directory.
        readonly_tex_cache: A sealed, read-only TeX cache listed ahead of ``TEXMFVAR`` in
            ``TEXMFCACHE``, or ``None``. Its path must not contain ``:``, the separator of
            ``TEXMFCACHE``.
        provide_isolated_home: When ``True``, set ``HOME`` to the fresh empty ``home``
            folder inside the per-invocation state directory.
        extra_env: Allowlisted ``(key, value)`` environment additions.

    Returns:
        The tool's variables and its new state directory.

    Raises:
        SandboxRefusedError: The workspace's tool state folder or ``texmf_var`` is a link
            or a file, or ``extra_env`` names a disallowed variable.
    """
    validated_extra = _validated_extra_env(extra_env)
    container = tool_state_directory(workspace)
    _require_plain_folder(container)
    if texmf_var is not None:
        _require_plain_folder(texmf_var)
    state = Path(tempfile.mkdtemp(prefix="invocation-", dir=container))
    for name in _STATE_DIRECTORIES:
        (state / name).mkdir()
    variable_tree = state / "texmf-var" if texmf_var is None else texmf_var
    # HOME is deliberately neither inherited nor repurposed unless a tool requires an
    # isolated empty home folder inside the ephemeral state directory.
    environment = {
        "PATH": os.pathsep.join(context.search_paths),
        # A neutral account name: latexmk warns when USER is unset, and the
        # real name never needs to reach a tool.
        "USER": "fledge",
        "LANG": "C",
        "LC_ALL": "C",
        "TMPDIR": str(state / "tmp"),
        "TMP": str(state / "tmp"),
        "TEMP": str(state / "tmp"),
        "XDG_CONFIG_HOME": str(state / "config"),
        "XDG_CACHE_HOME": str(state / "cache"),
        "XDG_DATA_HOME": str(state / "data"),
        "TEXMFHOME": str(state / "texmf"),
        "TEXMFCONFIG": str(state / "texmf-config"),
        "TEXMFVAR": str(variable_tree),
        "TEXMFOUTPUT": str(state / "tmp"),
        "TEXMFLOCAL": str(state / "texmf"),
        "VARTEXFONTS": str(variable_tree),
        "TEXINPUTS": ".:",
        "BIBINPUTS": ".:",
        "BSTINPUTS": ".:",
        "INDEXSTYLE": ".:",
        "shell_escape": "f",
        "parse_first_line": "f",
        "openin_any": "r",
        "openout_any": "p",
        "MKTEXPK": "0",
        "MKTEXTFM": "0",
        "MKTEXFMT": "0",
        "MKTEXMF": "0",
        "max_print_line": str(_TEX_LOG_LINE_COLUMNS),
        "error_line": str(_TEX_ERROR_CONTEXT_COLUMNS),
        "half_error_line": str(_TEX_ERROR_HALF_CONTEXT_COLUMNS),
        "OMP_NUM_THREADS": "1",
        "OPENBLAS_NUM_THREADS": "1",
        "VECLIB_MAXIMUM_THREADS": "1",
        "RAYON_NUM_THREADS": "1",
        "PAR_TMPDIR": str(state / "tmp"),
        "SOURCE_DATE_EPOCH": source_date_epoch,
        "FORCE_SOURCE_DATE": "1",
    }
    if provide_isolated_home:
        environment["HOME"] = str(state / "home")
    if readonly_tex_cache is not None:
        # LuaTeX writes into the first writable entry and reads from all of them.
        environment["TEXMFCACHE"] = f"{readonly_tex_cache}:{variable_tree}"
    root = texlive_root(context.executable.resolve())
    if root is not None and root in context.resource_roots:
        search = (
            str(state / "texmf-config"),
            str(variable_tree),
            str(state / "texmf"),
            *(_distribution_tree(root / name) for name in _DISTRIBUTION_TREES),
        )
        environment.update(
            {
                "TEXMFCNF": str(root / "texmf-dist/web2c"),
                "TEXMFSYSCONFIG": str(root / "texmf-config"),
                "TEXMFSYSVAR": str(root / "texmf-var"),
                "TEXMF": "{" + ",".join(search) + "}",
            }
        )
    environment.update(validated_extra)
    return ToolEnvironment(environment, state)


def _distribution_tree(tree: Path) -> str:
    """Return the ``TEXMF`` entry of a TeX Live distribution tree.

    A tree with an ``ls-R`` file index is searched through that index only (the ``!!``
    prefix), as TeX Live's own ``texmf.cnf`` does. Without the prefix, the TeX path
    library walks the whole tree on disk for every file it does not find, which makes
    each TeX pass several times slower on a full distribution. A tree without an index
    keeps the disk search, so no file becomes unreachable.

    Args:
        tree: A tree of the distribution, such as ``texmf-dist``.

    Returns:
        ``!!`` followed by the tree when it has an ``ls-R`` file, otherwise the tree.
    """
    return f"!!{tree}" if (tree / "ls-R").is_file() else str(tree)
