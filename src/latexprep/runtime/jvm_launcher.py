"""Resolve JVM-backed CLI tools (such as LanguageTool) to direct sandbox-safe ``java`` invocations.

Homebrew and distro wrappers for Java tools are typically shell scripts that probe
``JAVA_HOME``, invoke POSIX utilities (``uname``, ``dirname``, ``expr``) and exec
``java`` — which fails under strict deny-by-default sandboxes that only grant the
resolved command executable. This module locates the real ``java`` binary (never
macOS's ``/usr/bin/java`` stub) and the tool's JAR directly so the runner executes
OpenJDK under deterministic, bounded memory, thread and temporary-file flags.
"""

from __future__ import annotations

import json
import os
import re
import shutil
from dataclasses import dataclass
from pathlib import Path

from ..core.file_safety import read_regular_file
from ..core.limits import MIB
from .toolchain import tool_path

# JVM tools load dozens of JARs alongside dictionaries and native libraries.
JVM_OPEN_FILES = 512
# Minimum memory lease (MiB) and heap floor for bounded OpenJDK runs.
JVM_MIN_MEMORY_MB = 128
JVM_MIN_HEAP_MB = 128
JVM_HEAP_SHARE = 0.6

_JAVA_HOME_ASSIGN = re.compile(r'JAVA_HOME="(?:\$\{JAVA_HOME:-)?([^"}]+)\}?"')
_EXEC_SCRIPT_ARG = re.compile(r'exec\s+"([^"]+)"')
_JAR_PATH_ARG = re.compile(r'-jar\s+"?([^"\s]+\.jar)"?')
_VERAPDF_MAIN_CLASSES = frozenset(
    {
        "org.verapdf.apps.GreenfieldCliWrapper",
        "org.verapdf.apps.PdfBoxCliWrapper",
    }
)
_DEFAULT_VERAPDF_MAIN_CLASS = "org.verapdf.apps.GreenfieldCliWrapper"
_MAX_WRAPPER_BYTES = 32_768
_MAX_RECEIPT_BYTES = MIB
_UNSAFE_SHELL_CHARS = frozenset("$`;|&<>()\r\n")
_SYSTEM_JAVA_STUB = Path("/usr/bin/java")
_SYSTEM_LANGUAGETOOL_SHARE = Path("/usr/share/languagetool")
_SYSTEM_VERAPDF_ROOTS = (Path("/opt/verapdf"), Path("/usr/share/verapdf"))


@dataclass(frozen=True, slots=True)
class JvmToolSpec:
    """Resolved executable and JAR target for one JVM-backed CLI tool.

    Attributes:
        tool: Logical tool name (for example ``"languagetool"``).
        java_executable: Resolved path to the real ``java`` binary.
        jar_path: Resolved path to the tool's executable JAR.
    """

    tool: str
    java_executable: Path
    jar_path: Path


@dataclass(frozen=True, slots=True)
class JvmClasspathToolSpec:
    """Resolved ``java`` binary, installation root, classpath and main class for a JVM tool."""

    tool: str
    java_executable: Path
    base_dir: Path
    classpath_entries: tuple[Path, ...]
    main_class: str


def _read_wrapper_text(path: Path) -> str:
    """Read a small shell wrapper script safely; return empty text for binary/oversized files."""
    try:
        resolved = path.resolve()
        raw = read_regular_file(resolved, _MAX_WRAPPER_BYTES)
    except OSError:
        return ""
    if b"\0" in raw:
        return ""
    return raw.decode("utf-8", errors="ignore")


def _clean_absolute_wrapper_path(raw: str) -> Path | None:
    """Return an absolute Path without traversal or shell expansions, or ``None``."""
    if not raw or any(ch in _UNSAFE_SHELL_CHARS for ch in raw):
        return None
    candidate = Path(raw)
    if not candidate.is_absolute() or ".." in candidate.parts:
        return None
    return candidate


def _read_cellar_receipt_deps(wrapper: Path) -> tuple[Path, list[object]] | None:
    """Return ``(cellar, runtime_dependencies)`` from a Homebrew Cellar package receipt."""
    parts = wrapper.resolve().parts
    if "Cellar" not in parts:
        return None
    idx = parts.index("Cellar")
    if len(parts) <= idx + 2:
        return None
    package = Path(*parts[: idx + 3])
    cellar = Path(*parts[: idx + 1])
    receipt = package / "INSTALL_RECEIPT.json"
    try:
        raw_receipt = read_regular_file(receipt, _MAX_RECEIPT_BYTES, root=package)
        declared = json.loads(raw_receipt.decode("utf-8"))
    except (OSError, UnicodeDecodeError, ValueError, RecursionError):
        return None
    if not isinstance(declared, dict):
        return None
    deps = declared.get("runtime_dependencies", [])
    return (cellar, deps) if isinstance(deps, list) else None


def _cellar_java_from_receipt(wrapper: Path) -> Path | None:
    """Find an OpenJDK ``bin/java`` declared in a Homebrew Cellar package receipt."""
    parsed = _read_cellar_receipt_deps(wrapper)
    if parsed is None:
        return None
    cellar, deps = parsed
    for dep in deps:
        if not isinstance(dep, dict):
            continue
        name = str(dep.get("full_name", "")).rsplit("/", 1)[-1]
        if not name.startswith("openjdk"):
            continue
        candidate = cellar.parent / "opt" / name / "bin" / "java"
        if candidate.is_file():
            resolved_java = candidate.resolve()
            if resolved_java != _SYSTEM_JAVA_STUB:
                return resolved_java
    return None


_SYSTEM_JAVA_SEARCH_ROOTS = (
    Path("/usr/lib/jvm"),
    Path("/opt/homebrew/opt"),
    Path("/usr/local/opt"),
)


def _system_java_executable() -> Path | None:
    """Find a real system ``java`` binary, rejecting macOS's ``/usr/bin/java`` stub."""
    found = shutil.which("java")
    if found:
        resolved = Path(found).resolve()
        if resolved != _SYSTEM_JAVA_STUB and resolved.is_file():
            return resolved
    for root in _SYSTEM_JAVA_SEARCH_ROOTS:
        if not root.is_dir():
            continue
        for pattern in ("*/bin/java", "openjdk*/libexec/openjdk.jdk/Contents/Home/bin/java"):
            for candidate in sorted(root.glob(pattern)):
                if candidate.is_file():
                    resolved_java = candidate.resolve()
                    if resolved_java != _SYSTEM_JAVA_STUB:
                        return resolved_java
    return None


def _resolve_java_for_wrapper(wrapper: Path, wrapper_text: str) -> Path | None:
    """Locate the real ``java`` executable for ``wrapper``."""
    match = _JAVA_HOME_ASSIGN.search(wrapper_text)
    if match:
        java_home = _clean_absolute_wrapper_path(match.group(1))
        if java_home is not None:
            for candidate in (
                java_home / "bin" / "java",
                java_home / "libexec" / "openjdk.jdk" / "Contents" / "Home" / "bin" / "java",
            ):
                if candidate.is_file():
                    resolved_java = candidate.resolve()
                    if resolved_java != _SYSTEM_JAVA_STUB:
                        return resolved_java
    if (receipt_java := _cellar_java_from_receipt(wrapper)) is not None:
        return receipt_java
    return _system_java_executable()


def _jar_has_trusted_provenance(jar_resolved: Path, wrapper_resolved: Path) -> bool:
    """Return whether ``jar_resolved`` belongs to the wrapper's package or system share."""
    package_root = wrapper_resolved.parent.parent
    allowed_roots = [package_root, _SYSTEM_LANGUAGETOOL_SHARE]
    parts = wrapper_resolved.parts
    if "Cellar" in parts:
        idx = parts.index("Cellar")
        if len(parts) > idx + 2:
            allowed_roots.append(Path(*parts[: idx + 3]))
    return any(jar_resolved.is_relative_to(root) for root in allowed_roots)


def _resolve_jar_for_wrapper(wrapper: Path, wrapper_text: str, jar_name: str) -> Path | None:
    """Locate ``jar_name`` beside ``wrapper`` or referenced inside its wrapper script."""
    resolved = wrapper.resolve()
    match = _JAR_PATH_ARG.search(wrapper_text)
    if match:
        candidate = _clean_absolute_wrapper_path(match.group(1))
        if candidate is not None and candidate.is_file():
            jar_resolved = candidate.resolve()
            if _jar_has_trusted_provenance(jar_resolved, resolved):
                return jar_resolved
    package_root = resolved.parent.parent
    for candidate in (
        package_root / "libexec" / jar_name,
        package_root / "share" / "languagetool" / jar_name,
        resolved.parent / jar_name,
        _SYSTEM_LANGUAGETOOL_SHARE / jar_name,
    ):
        if candidate.is_file():
            return candidate.resolve()
    return None


def resolve_jvm_jar_tool(tool: str, jar_name: str) -> JvmToolSpec | None:
    """Resolve ``tool`` on ``PATH`` into its real ``java`` binary and JAR, or ``None``.

    Returns ``None`` when ``tool`` is found as a custom binary or cannot be decomposed
    into ``(java, jar)``, allowing callers to fall back or report cleanly.

    Raises:
        ToolUnavailableError: ``tool`` itself is not installed on ``PATH``.
    """
    wrapper = tool_path(tool)
    wrapper_text = _read_wrapper_text(wrapper)
    jar_path = _resolve_jar_for_wrapper(wrapper, wrapper_text, jar_name)
    if jar_path is None:
        return None
    java_exe = _resolve_java_for_wrapper(wrapper, wrapper_text)
    if java_exe is None:
        return None
    return JvmToolSpec(tool=tool, java_executable=java_exe, jar_path=jar_path)


def _jvm_heap_mb(memory_mb: int) -> int:
    """Compute a bounded ``-Xmx`` heap size that leaves headroom for JVM non-heap RSS."""
    target = max(JVM_MIN_HEAP_MB, int(memory_mb * JVM_HEAP_SHARE))
    headroom = (
        max(64, memory_mb - 96) if memory_mb >= 160 else max(64, int(memory_mb * JVM_HEAP_SHARE))
    )
    return min(target, headroom)


def build_jvm_jar_argv(
    spec: JvmToolSpec,
    app_args: list[str],
    *,
    tmp_dir: Path,
    home_dir: Path,
    memory_mb: int,
) -> list[str]:
    """Build a bounded, deterministic ``java -jar`` argv for ``spec``.

    Args:
        spec: Resolved ``java`` binary and executable JAR.
        app_args: Application arguments passed after ``-jar <jar_path>``.
        tmp_dir: Writable temporary directory inside the sandbox workspace.
        home_dir: Writable isolated ``user.home`` directory inside the sandbox workspace.
        memory_mb: Total memory budget (MiB) leased for this command; heap is capped at
            ``JVM_HEAP_SHARE`` of this budget so total RSS stays within limits.

    Returns:
        Complete argv starting with ``str(spec.java_executable)``.
    """
    heap_mb = _jvm_heap_mb(memory_mb)
    return [
        str(spec.java_executable),
        f"-Xmx{heap_mb}m",
        "-XX:+UseSerialGC",
        "-XX:ActiveProcessorCount=1",
        "-XX:-UsePerfData",
        "-Djava.awt.headless=true",
        "-Dfile.encoding=UTF-8",
        f"-Djava.io.tmpdir={tmp_dir}",
        f"-Duser.home={home_dir}",
        "-jar",
        str(spec.jar_path),
        *app_args,
    ]


def _verapdf_trusted_roots(wrapper_resolved: Path) -> tuple[Path, ...]:
    """Return canonical package and system roots trusted to hold veraPDF classpath assets."""
    roots: list[Path] = [wrapper_resolved.parent.parent]
    parts = wrapper_resolved.parts
    if "Cellar" in parts:
        idx = parts.index("Cellar")
        if len(parts) > idx + 2:
            roots.append(Path(*parts[: idx + 3]))
    for root in _SYSTEM_VERAPDF_ROOTS:
        roots.append(root)
        if root.exists():
            roots.append(root.resolve())
    return tuple(dict.fromkeys(roots))


def _verapdf_base_dir(wrapper: Path, wrapper_text: str) -> Path | None:
    """Locate the verified veraPDF installation root containing ``bin/*.jar``."""
    resolved = wrapper.resolve()
    trusted = _verapdf_trusted_roots(resolved)
    candidates: list[Path] = []
    match = _EXEC_SCRIPT_ARG.search(wrapper_text)
    if match:
        target = _clean_absolute_wrapper_path(match.group(1))
        if target is not None and target.is_file():
            target_resolved = target.resolve()
            if any(target_resolved.is_relative_to(root) for root in trusted):
                candidates.append(target_resolved.parent)
    package_root = resolved.parent.parent
    candidates.extend(
        (
            resolved.parent,
            package_root / "libexec",
            package_root / "share" / "verapdf",
            *_SYSTEM_VERAPDF_ROOTS,
        )
    )
    for base in candidates:
        bin_dir = base / "bin"
        if not (bin_dir.is_dir() and any(bin_dir.glob("*.jar"))):
            continue
        base_resolved = base.resolve()
        if any(base_resolved.is_relative_to(root) for root in trusted):
            return base_resolved
    return None


def _verapdf_main_class(base_dir: Path, wrapper_text: str) -> str:
    """Detect the allowlisted veraPDF CLI wrapper main class."""
    inner_script = base_dir / "verapdf"
    texts = (_read_wrapper_text(inner_script), wrapper_text)
    for text in texts:
        for candidate in sorted(_VERAPDF_MAIN_CLASSES):
            if candidate in text:
                return candidate
    return _DEFAULT_VERAPDF_MAIN_CLASS


def _collect_verapdf_classpath(
    base_dir: Path, trusted: tuple[Path, ...]
) -> tuple[Path, ...] | None:
    """Collect verified ``etc`` and ``bin/*.jar`` classpath entries inside ``base_dir``."""
    bin_dir = base_dir / "bin"
    if not bin_dir.resolve().is_relative_to(base_dir):
        return None
    jars: list[Path] = []
    for jar in sorted(bin_dir.glob("*.jar")):
        if not jar.is_file():
            continue
        jar_resolved = jar.resolve()
        if not (
            jar_resolved.is_relative_to(base_dir)
            and any(jar_resolved.is_relative_to(root) for root in trusted)
        ):
            return None
        jars.append(jar_resolved)
    if not jars:
        return None
    etc_dir = base_dir / "etc"
    if not (etc_dir.exists() or etc_dir.is_symlink()):
        return tuple(jars)
    if not etc_dir.is_dir() or not etc_dir.resolve().is_relative_to(base_dir):
        return None
    return (etc_dir.resolve(), *jars)


def resolve_verapdf_jvm() -> JvmClasspathToolSpec | None:
    """Resolve ``verapdf`` on ``PATH`` into a direct OpenJDK classpath launch spec.

    Raises:
        ToolUnavailableError: ``verapdf`` is not installed on ``PATH``.
    """
    wrapper = tool_path("verapdf")
    wrapper_resolved = wrapper.resolve()
    wrapper_text = _read_wrapper_text(wrapper)
    base_dir = _verapdf_base_dir(wrapper, wrapper_text)
    if base_dir is None:
        return None
    entries = _collect_verapdf_classpath(base_dir, _verapdf_trusted_roots(wrapper_resolved))
    if entries is None:
        return None
    java_exe = _resolve_java_for_wrapper(wrapper, wrapper_text)
    if java_exe is None:
        return None
    return JvmClasspathToolSpec(
        tool="verapdf",
        java_executable=java_exe,
        base_dir=base_dir,
        classpath_entries=entries,
        main_class=_verapdf_main_class(base_dir, wrapper_text),
    )


def build_verapdf_jvm_argv(
    spec: JvmClasspathToolSpec,
    app_args: list[str],
    *,
    tmp_dir: Path,
    home_dir: Path,
    memory_mb: int,
) -> list[str]:
    """Build a bounded, deterministic OpenJDK argv for veraPDF."""
    heap_mb = _jvm_heap_mb(memory_mb)
    classpath = os.pathsep.join(str(entry) for entry in spec.classpath_entries)
    return [
        str(spec.java_executable),
        f"-Xmx{heap_mb}m",
        "-XX:+UseSerialGC",
        "-XX:ActiveProcessorCount=1",
        "-XX:-UsePerfData",
        "-XX:+IgnoreUnrecognizedVMOptions",
        "-Djava.awt.headless=true",
        "-Dfile.encoding=UTF-8",
        f"-Djava.io.tmpdir={tmp_dir}",
        f"-Duser.home={home_dir}",
        "-Dapp.name=VeraPDF validation CLI",
        f"-Dapp.repo={spec.base_dir / 'bin'}",
        f"-Dapp.home={spec.base_dir}",
        f"-Dbasedir={spec.base_dir}",
        "--add-exports=java.base/sun.security.pkcs=ALL-UNNAMED",
        "-classpath",
        classpath,
        spec.main_class,
        *app_args,
    ]
