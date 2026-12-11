"""Locate installed tools and the system and distribution resources they may read.

Grants derive from installed locations only: the sandbox backend's fixed system
resources, TeX Live distribution directories and Homebrew packages named by
installation receipts. A private or project directory never becomes a grant.
"""

from __future__ import annotations

import json
import re
import shutil
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from ..core.errors import ToolUnavailableError
from ..core.file_safety import read_file_prefix
from ..core.limits import MIB

# Tools declared up front, so every command of a job shares one stable grant set.
_SANDBOXED_TOOL_NAMES = (
    "latexmk",
    "pdflatex",
    "xelatex",
    "lualatex",
    "bibtex",
    "biber",
    "xdvipdfmx",
    "kpsewhich",
    "makeindex",
    "chktex",
    "tex-fmt",
    "pdfinfo",
    "pdftotext",
    "pdftoppm",
    "pdffonts",
    "pdfdetach",
    "pdfimages",
    "pdftohtml",
    "qpdf",
    "mutool",
    "verapdf",
    "gs",
    "typos",
    "vale",
    "harper-cli",
    "hunspell",
    "proselint",
    "diction",
    "style",
    "languagetool",
    "texcount",
    "magick",
    "inkscape",
)
# Interpreters and shells that tools such as latexmk start.
_INTERPRETERS = (Path("/usr/bin/perl"), Path("/usr/bin/env"), Path("/bin/sh"), Path("/bin/bash"))
# Where a researcher gets each external tool: its package, with the commands that install it.
_POPPLER = "Poppler: brew install poppler, or sudo apt install poppler-utils"
_TEX_LIVE = "TeX Live: brew install --cask basictex, or sudo apt install texlive"
# BasicTeX ships neither latexmk nor Biber; tlmgr adds them, and Debian packages them apart.
_LATEXMK = (
    "TeX Live: brew install --cask basictex, then sudo tlmgr install latexmk; "
    "or sudo apt install latexmk"
)
_BIBER = (
    "TeX Live: brew install --cask basictex, then sudo tlmgr install biber; "
    "or sudo apt install biber"
)
# MacTeX and a full TeX Live include chktex; BasicTeX and Debian's TeX Live do not.
_CHKTEX = (
    "TeX Live: brew install --cask basictex, then sudo tlmgr install chktex; "
    "or sudo apt install chktex"
)
_INSTALL_HINTS: dict[str, str] = {
    **dict.fromkeys(
        ("pdfinfo", "pdftotext", "pdftoppm", "pdffonts", "pdfimages", "pdfdetach", "pdftohtml"),
        _POPPLER,
    ),
    "qpdf": "qpdf: brew install qpdf, or sudo apt install qpdf",
    "mutool": "MuPDF: brew install mupdf-tools, or sudo apt install mupdf-tools",
    "verapdf": "veraPDF: brew install verapdf, or download from https://verapdf.org/",
    "gs": "Ghostscript: brew install ghostscript, or sudo apt install ghostscript",
    "typos": "typos: brew install typos-cli, or cargo install typos-cli",
    "vale": "Vale: brew install vale, or https://vale.sh/",
    "harper-cli": "Harper: brew install harper, cargo install harper-cli, or https://writewithharper.com/",
    "hunspell": (
        "Hunspell: brew install hunspell (plus dictionaries in /Library/Spelling), "
        "or sudo apt install hunspell hunspell-en-us"
    ),
    "proselint": ("proselint: brew install proselint, or sudo apt install python3-proselint"),
    "diction": "GNU diction: brew install diction, or sudo apt install diction",
    "style": "GNU style (from diction): brew install diction, or sudo apt install diction",
    "languagetool": "LanguageTool: brew install languagetool, or https://languagetool.org/download/",
    "texcount": "TeXcount: ships with TeX Live (tlmgr install texcount)",
    "magick": "ImageMagick: brew install imagemagick, or sudo apt install imagemagick",
    "inkscape": "Inkscape: brew install --cask inkscape, or sudo apt install inkscape",
    "tex-fmt": "tex-fmt: brew install tex-fmt, or a release binary from "
    "https://github.com/WGUNDERWOOD/tex-fmt/releases",
    "latexmk": _LATEXMK,
    "biber": _BIBER,
    "chktex": _CHKTEX,
    **dict.fromkeys(
        ("pdflatex", "xelatex", "lualatex", "bibtex", "xdvipdfmx", "kpsewhich", "makeindex"),
        _TEX_LIVE,
    ),
}
# MacTeX uses a year directory; BasicTeX adds the literal "basic" suffix.
_TEXLIVE_DIRECTORY = re.compile(r"[0-9]{4}(?:basic)?")
_HOMEBREW_FORMULA = re.compile(r"[A-Za-z0-9][A-Za-z0-9@+_.-]*")
_HOMEBREW_VERSION = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.+-]*")
_MAX_HOMEBREW_PACKAGES = 256
_MAX_RECEIPT_BYTES = MIB
_MAX_TOTAL_RECEIPT_BYTES = 8 * MIB
_MAX_CASK_WRAPPER_BYTES = 4096
_CASK_EXEC_RE = re.compile(r"""^\s*exec\s+(['"])([^'"]+)\1""", re.MULTILINE)
_UNSAFE_WRAPPER_CHARS = frozenset("$`;|&<>()\r\n")
_TRUSTED_APP_BUNDLE_PARENTS = (
    Path("/Applications"),
    Path("/System/Applications"),
    Path("/opt/homebrew/Caskroom"),
    Path("/usr/local/Caskroom"),
)
_TRUSTED_WRAPPER_PREFIXES = (
    Path("/opt/homebrew"),
    Path("/usr/local"),
)


def _app_bundle_root(path: Path) -> Path | None:
    """Return the trusted macOS ``<Name>.app`` bundle root holding ``path``, if any."""
    resolved = path.resolve()
    parts = resolved.parts
    for index, part in enumerate(parts):
        if not part.endswith(".app"):
            continue
        bundle = Path(*parts[: index + 1])
        if (
            index + 3 < len(parts)
            and parts[index + 1] == "Contents"
            and parts[index + 2] == "MacOS"
            and any(bundle.is_relative_to(parent) for parent in _TRUSTED_APP_BUNDLE_PARENTS)
        ):
            return bundle
    return None


def is_app_bundle_executable(path: Path) -> bool:
    """Return whether ``path`` resolves to a binary inside a trusted macOS ``.app`` bundle."""
    return _app_bundle_root(path) is not None


def _cask_app_executable(found: Path) -> Path | None:
    """Resolve a Homebrew Cask wrapper script to its trusted macOS ``.app`` binary."""
    resolved = found.resolve()
    if not any(
        candidate.is_relative_to(prefix)
        for candidate in (found, resolved)
        for prefix in _TRUSTED_WRAPPER_PREFIXES
    ):
        return None
    try:
        raw = read_file_prefix(resolved, _MAX_CASK_WRAPPER_BYTES)
    except OSError:
        return None
    if not raw.startswith(b"#!") or b"\0" in raw:
        return None
    text = raw.decode("utf-8", errors="ignore")
    match = _CASK_EXEC_RE.search(text)
    if match is None:
        return None
    target_text = match.group(2)
    if not target_text or any(ch in _UNSAFE_WRAPPER_CHARS for ch in target_text):
        return None
    target = Path(target_text)
    if not target.is_absolute() or ".." in target.parts or not target.is_file():
        return None
    target_resolved = target.resolve()
    if _app_bundle_root(target_resolved) is None:
        return None
    return target_resolved


def _python_framework_executable(interpreter_resolved: Path) -> Path | None:
    """Return macOS Python.framework's sibling ``Python.app/Contents/MacOS/Python`` target."""
    if interpreter_resolved.parent.name != "bin":
        return None
    version_dir = interpreter_resolved.parent.parent
    if (
        version_dir.parent.name != "Versions"
        or version_dir.parent.parent.name != "Python.framework"
    ):
        return None
    candidate = version_dir / "Resources" / "Python.app" / "Contents" / "MacOS" / "Python"
    if not candidate.is_file():
        return None
    resolved = candidate.resolve()
    return resolved if resolved.is_relative_to(version_dir) else None


def _shebang_interpreter(executable: Path) -> Path | None:
    """Return the absolute interpreter path from a script's ``#!`` header, if any."""
    try:
        header = read_file_prefix(executable.resolve(), 256)
    except OSError:
        return None
    if not header.startswith(b"#!") or b"\0" in header:
        return None
    first_line = header.split(b"\n", 1)[0][2:].strip().decode("utf-8", errors="ignore")
    parts = first_line.split()
    if not parts:
        return None
    interp = Path(parts[0])
    if interp == Path("/usr/bin/env") and len(parts) >= 2:
        command = next((token for token in parts[1:] if not token.startswith("-")), None)
        if command:
            found = shutil.which(command)
            if found:
                interp = Path(found).absolute()
            else:
                return None
    if not interp.is_absolute() or not interp.exists():
        return None
    return interp


def _resolved_tool(found: Path, name: str) -> Path:
    """Return the path through which the tool ``name``, found at ``found``, is run.

    ``latexmk`` is resolved completely; any other tool keeps its own file name inside its
    resolved directory.

    Args:
        found: The absolute path at which the tool was found on ``PATH``.
        name: The name of the tool.

    Returns:
        The fully resolved path for ``latexmk``; otherwise the resolved directory of
        ``found`` joined with its file name.
    """
    # Resolve the TeX distribution directory links while preserving engine names
    # such as pdflatex (argv[0] selects the TeX format).
    if name == "latexmk":
        return found.resolve()
    if (cask_binary := _cask_app_executable(found)) is not None:
        return cask_binary
    return found.parent.resolve() / found.name


def install_hint(name: str) -> str | None:
    """Return the package that provides the tool ``name`` and how to install it, when known."""
    return _INSTALL_HINTS.get(name)


def tool_path(name: str) -> Path:
    """Find the tool ``name`` on ``PATH`` and return the path it is run by.

    Args:
        name: The name of the tool.

    Returns:
        The absolute path, resolved as for the declared tools.

    Raises:
        ToolUnavailableError: The tool is not on ``PATH``; the message carries the
            installation hint when one is known.
    """
    found = shutil.which(name)
    if not found:
        hint = install_hint(name)
        how = f" ({hint})" if hint else ""
        raise ToolUnavailableError(
            f"Required tool is unavailable: {name}. Install it explicitly{how}.", name
        )
    return _resolved_tool(Path(found).absolute(), name)


def distribution_roots(executable: Path) -> set[Path]:
    """Declare installed resources, without allowing an executable's home folder.

    Args:
        executable: The executable whose resources to declare.

    Returns:
        The resolved executable, the TeX Live distribution directory that holds it, if
        any, and for a Homebrew Cellar executable its package and the packages its
        installation receipts declare.
    """
    resolved = executable.resolve()
    roots: set[Path] = {resolved}
    if (distribution := texlive_root(resolved)) is not None:
        roots.add(distribution)
    parts = resolved.parts
    if "Cellar" in parts:
        index = parts.index("Cellar")
        if len(parts) > index + 2:
            package = Path(*parts[: index + 3])
            cellar = Path(*parts[: index + 1])
            roots.update(_homebrew_runtime_roots(package, cellar))
    if (bundle := _app_bundle_root(resolved)) is not None:
        roots.add(bundle)
    return roots


def texlive_root(path: Path) -> Path | None:
    """Return the TeX Live installation containing a resolved path.

    Args:
        path: A resolved executable, search directory or declared resource root.

    Returns:
        The ``texlive/<year>`` or ``texlive/<year>basic`` directory, or ``None``.
    """
    parts = path.parts
    for index in range(len(parts) - 1):
        if parts[index] == "texlive" and _TEXLIVE_DIRECTORY.fullmatch(parts[index + 1]):
            return Path(*parts[: index + 2])
    return None


def _homebrew_runtime_roots(package: Path, cellar: Path) -> set[Path]:
    """Grant receipt-declared packages, including same-formula upgraded opt links.

    Homebrew updates opt links independently of dependent installation receipts.
    Both the recorded version and current alias may be needed by installed Mach-O
    load commands. Never grant the Cellar, opt directory, or an external symlink.
    At most ``_MAX_HOMEBREW_PACKAGES`` packages are visited; a receipt that is missing,
    invalid or over its size bounds adds no dependencies.

    Args:
        package: The Cellar package directory, ``Cellar/<formula>/<version>``, to start
            from.
        cellar: The Cellar directory; only package directories inside it are granted.

    Returns:
        The granted package directories and the opt links that resolve to them.
    """
    roots: set[Path] = set()
    pending = [package]
    seen: set[Path] = set()
    receipt_bytes = 0
    while pending and len(seen) < _MAX_HOMEBREW_PACKAGES:
        current = pending.pop()
        if current in seen:
            continue
        seen.add(current)
        if not current.is_dir() or not current.is_relative_to(cellar):
            continue
        roots.add(current)
        alias = cellar.parent / "opt" / current.parent.name
        if alias.resolve() == current:
            roots.add(alias)
        receipt = current / "INSTALL_RECEIPT.json"
        try:
            size = receipt.stat().st_size
            receipt_bytes += size
            if size > _MAX_RECEIPT_BYTES or receipt_bytes > _MAX_TOTAL_RECEIPT_BYTES:
                continue
            pending.extend(_receipt_dependencies(receipt, cellar))
        except (OSError, ValueError, TypeError, RecursionError):
            # Missing/invalid provenance tightens the grant; never scan neighbors.
            continue
    return roots


def _receipt_dependencies(receipt: Path, cellar: Path) -> Iterator[Path]:
    """Yield the installed directories of the runtime dependencies one receipt declares.

    For each dependency the recorded version and the current opt link are candidates; a
    candidate counts when it resolves to a directory directly inside the formula's Cellar
    directory. A receipt that is not an object or declares more than
    ``_MAX_HOMEBREW_PACKAGES`` dependencies yields nothing.

    Args:
        receipt: The ``INSTALL_RECEIPT.json`` file of a package.
        cellar: The Cellar directory.

    Yields:
        The resolved package directories of the dependencies.

    Raises:
        OSError: The receipt cannot be read.
        ValueError: The receipt is not valid JSON text.
    """
    declared = json.loads(receipt.read_text())
    if not isinstance(declared, dict):
        return
    dependencies = declared.get("runtime_dependencies", [])
    if not isinstance(dependencies, list) or len(dependencies) > _MAX_HOMEBREW_PACKAGES:
        return
    for dependency in dependencies:
        if not isinstance(dependency, dict):
            continue
        name = str(dependency.get("full_name", "")).rsplit("/", 1)[-1]
        version = dependency.get("pkg_version", dependency.get("version"))
        if not _HOMEBREW_FORMULA.fullmatch(name):
            continue
        family = cellar / name
        candidates = []
        if isinstance(version, str) and _HOMEBREW_VERSION.fullmatch(version):
            candidates.append((family / version).resolve())
        candidates.append((cellar.parent / "opt" / name).resolve())
        for candidate in candidates:
            if candidate.parent == family and candidate.is_dir():
                yield candidate


@dataclass(frozen=True, slots=True)
class ToolContext:
    """The executables, readable resources and search path granted to one tool.

    Attributes:
        executable: The executable the tool runs.
        executables: Every executable the tool may run.
        resource_roots: The directories and files the tool may read.
        search_paths: The directories of the tool's ``PATH``, in order.
    """

    executable: Path
    executables: frozenset[Path]
    resource_roots: frozenset[Path]
    search_paths: tuple[str, ...]


class ToolDeclarations(Protocol):
    """What toolchain discovery needs from the sandbox backend."""

    def system_roots(self) -> frozenset[Path]:
        """Return the fixed system resources every tool may read.

        Returns:
            The system resource roots.
        """
        ...

    def declares_tool(self, path: Path, resolved: Path) -> bool:
        """Return whether an installed tool may become part of the declared toolchain.

        Args:
            path: The absolute path at which the tool was found on ``PATH``.
            resolved: The path the tool is run by.

        Returns:
            ``True`` when the tool may be declared.
        """
        ...


class Toolchain:
    """Installed tools and their declared resources, discovered once per runner.

    Args:
        executables: The declared executables.
        roots: The declared resource roots every tool may read.
        resolved: The path each tool is run by, keyed by name; later lookups and
            substitutions are recorded in it.
    """

    def __init__(
        self, executables: frozenset[Path], roots: frozenset[Path], resolved: dict[str, Path]
    ) -> None:
        self._executables = executables
        self._roots = roots
        self._resolved = resolved
        self._contexts: dict[Path, ToolContext] = {}

    @classmethod
    def discover(cls, backend: ToolDeclarations) -> Toolchain:
        """Discover the installed tools that ``backend`` declares, and their resources.

        The tools in ``_SANDBOXED_TOOL_NAMES`` are declared up front, so every command of a
        job shares one stable grant set; the interpreters and shells that tools start are
        declared as well. The roots are the backend's system roots and the distribution roots
        of every declared executable.

        Args:
            backend: The sandbox backend that decides which tools may be declared.

        Returns:
            The toolchain with the declared tools resolved.
        """
        declared = {*_INTERPRETERS, *Path("/usr/bin").glob("perl5.*")}
        resolved: dict[str, Path] = {}
        for name in _SANDBOXED_TOOL_NAMES:
            found = shutil.which(name)
            if not found:
                continue
            path = Path(found).absolute()
            target = _resolved_tool(path, name)
            if not backend.declares_tool(path, target):
                continue
            resolved[name] = target
            declared.update((path, target))
            interpreter = _shebang_interpreter(target)
            if interpreter is not None:
                interp_resolved = interpreter.resolve()
                if backend.declares_tool(interpreter, interp_resolved):
                    declared.update((interpreter, interp_resolved))
                    fw_exe = _python_framework_executable(interp_resolved)
                    if fw_exe is not None and backend.declares_tool(fw_exe, fw_exe):
                        declared.add(fw_exe)
        roots = set(backend.system_roots())
        for item in declared:
            roots.update(distribution_roots(item))
        return cls(frozenset(declared), frozenset(roots), resolved)

    def resolve(self, name: str) -> Path:
        """Return the path the tool ``name`` is run by, looking it up on first use.

        Args:
            name: The name of the tool.

        Returns:
            A substituted copy, the declared tool, or the tool found on ``PATH``.

        Raises:
            ToolUnavailableError: The tool is not known and not on ``PATH``.
        """
        if name not in self._resolved:
            self._resolved[name] = tool_path(name)
        return self._resolved[name]

    def substitute(self, name: str, executable: Path) -> None:
        """Run a runtime-prepared copy whenever ``name`` is requested.

        Args:
            name: The name of the tool.
            executable: The prepared copy to run instead.
        """
        self._resolved[name] = executable

    def forget(self, name: str) -> None:
        """Resolve ``name`` from the installed tools again."""
        self._resolved.pop(name, None)

    @property
    def resource_roots(self) -> frozenset[Path]:
        """Stable toolchain roots; command results carry their exact declared roots."""
        return self._roots

    def context(self, executable: Path) -> ToolContext:
        """Return the executables, readable resources and search path granted to ``executable``.

        The context is built once per executable. Its search path is the executable's own
        directory, ``/usr/bin``, ``/bin`` and the directories of the declared executables,
        without repeats. A TeX Live executable searches its own installation before system
        tools and skips other TeX Live installations. The declared resource grants remain
        shared across the job.

        Args:
            executable: The executable the tool runs.

        Returns:
            The grants of the tool, the same object for every call with ``executable``.
        """
        if executable not in self._contexts:
            executables = self._executables | {executable}
            distribution = texlive_root(executable.resolve())
            # latexmk often resolves to a script outside the installation's bin directory,
            # and ``tlmgr path add`` symlinks binaries from /usr/local/bin into texlive/<year>.
            # Classify each directory by the target installation so the chosen TeX Live
            # stays ahead of any distro-packaged copies in /usr/bin.
            preferred = {
                item.parent.resolve()
                for item in executables
                if distribution and texlive_root(item.resolve()) == distribution
            }
            other = {
                item.parent.resolve()
                for item in executables
                if not distribution or texlive_root(item.resolve()) is None
            }
            search_paths = tuple(
                dict.fromkeys(
                    [
                        str(executable.parent),
                        *sorted(map(str, preferred)),
                        "/usr/bin",
                        "/bin",
                        *sorted(map(str, other)),
                    ]
                )
            )
            self._contexts[executable] = ToolContext(
                executable,
                executables,
                self._roots | distribution_roots(executable),
                search_paths,
            )
        return self._contexts[executable]
