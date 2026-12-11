"""Path validation, symlink refusal, active-pointer confinement and destination checks.

Private helper for ``workflow.twin``: normalizes input sources, validates export and
patch destinations against input aliases and symlinks, reads project-confined sidecar
pointers, resolves paired manifest/twin selections, and checks that outputs remain disjoint.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from ..core.errors import PreparationError, RequestError
from ..core.file_safety import (
    FileIdentity,
    read_regular_file,
    regular_file_identity,
)
from ..core.path_safety import is_relative_posix_path
from ..core.twin_model import (
    MAX_TWIN_MANIFEST_BYTES,
    TWIN_ACTIVE_POINTER,
    TWIN_SIDECAR_DIR,
    TwinManifest,
    manifest_from_json,
)
from ..tex.source_loading import MAX_SOURCE_BYTES


@dataclass(frozen=True, slots=True)
class ResolvedTwinTarget:
    """Validated twin, manifest and trust-scope metadata for status or sync."""

    twin_path: Path
    manifest_path: Path
    manifest: TwinManifest
    manifest_is_implicit: bool
    manifest_identity: FileIdentity

    def recorded_twin(self, root: Path) -> Path | None:
        """Return the in-project twin paired with the manifest, even on an external edit."""
        name = self.manifest.twin_path
        if is_relative_posix_path(name, normalized=True, characters="no_controls"):
            return root / name
        return None

    def is_active_pair(self, root: Path) -> bool:
        """Only the project's active pointer can authorize refreshing a different twin."""
        twin, manifest, main = _read_active_pointer(root)
        return (
            twin == self.recorded_twin(root)
            and manifest == self.manifest_path.resolve()
            and main == self.manifest.main_file
        )


def normalize_source_input(source: Path, main: str | None) -> tuple[Path, str | None, bool]:
    """Validate ``source`` (rejecting symlinks) and normalize a ``.tex`` file to its folder."""
    if source.is_symlink():
        raise RequestError(
            f"Input must not be a symbolic link: {source}",
            "Pass the real project folder or ZIP archive path.",
        )
    if not source.exists():
        raise RequestError(f"Input does not exist: {source}", "Check the path and rerun.")
    if source.is_file() and source.suffix.lower() == ".tex":
        parent = source.parent
        if parent.is_symlink():
            raise RequestError(
                f"Project folder must not be a symbolic link: {parent}",
                "Pass the real project folder path.",
            )
        return parent, main or source.name, True
    return source, main, source.is_dir()


def refuse_symlink_target(path: Path, label: str) -> None:
    """Reject a symlinked path (including dangling symlinks) before resolving it."""
    if path.is_symlink():
        raise RequestError(
            f"{label} must not be a symbolic link: {path}",
            f"Choose a regular file path for {label}.",
        )


def ensure_link_free_dir(root: Path, rel_parts: Sequence[str], *, private: bool = False) -> Path:
    """Ensure ``root / rel_parts`` exists without traversing or creating through any symlink."""
    current = root
    for part in rel_parts:
        current = current / part
        if current.is_symlink():
            raise PreparationError(f"Refused symlinked directory inside project: {current}")
        if not current.exists():
            current.mkdir(mode=0o700 if private else 0o755)
        elif not current.is_dir():
            raise PreparationError(f"Expected a directory at {current}, found a file.")
    return current


def sidecar_manifest_name(twin_label: str) -> str:
    """Return a collision-free sidecar filename under ``.fledge-twin/`` for ``twin_label``."""
    safe = twin_label.replace("/", "__")
    return f"{safe}.manifest.json"


def default_twin_paths(
    source: Path,
    main_file: str,
    fmt: str,
    output: Path | None,
    manifest_override: Path | None,
    *,
    is_dir: bool,
) -> tuple[Path, Path, str, Path | None, bool]:
    """Resolve ``(twin_dest, manifest_dest, twin_label, pointer, in_project_both)``."""
    stem = Path(main_file).stem
    resolved_src = source.resolve()
    if output is not None:
        refuse_symlink_target(output, "--output")
        twin_dest = output.parent.resolve() / output.name
    elif is_dir:
        twin_dest = resolved_src / f"{stem}.twin.{fmt}"
    else:
        twin_dest = Path.cwd() / f"{stem}.twin.{fmt}"

    in_project_twin = is_dir and twin_dest.is_relative_to(resolved_src)
    twin_label = (
        twin_dest.relative_to(resolved_src).as_posix() if in_project_twin else str(twin_dest)
    )

    if manifest_override is not None:
        refuse_symlink_target(manifest_override, "--manifest")
        manifest_dest = manifest_override.parent.resolve() / manifest_override.name
    elif in_project_twin:
        manifest_dest = resolved_src / TWIN_SIDECAR_DIR / sidecar_manifest_name(twin_label)
    else:
        manifest_dest = twin_dest.parent / f".{twin_dest.name}.fledge-twin.json"

    in_project_manifest = is_dir and manifest_dest.is_relative_to(resolved_src)
    in_project_both = in_project_twin and in_project_manifest
    pointer = (resolved_src / TWIN_SIDECAR_DIR / TWIN_ACTIVE_POINTER) if in_project_both else None
    return twin_dest, manifest_dest, twin_label, pointer, in_project_both


def _overlap(first: Path, second: Path) -> bool:
    """Detect nested paths, identical names and aliases of existing files."""
    return (
        first.is_relative_to(second)
        or second.is_relative_to(first)
        or (first.exists() and second.exists() and first.samefile(second))
    )


def _protected_input(
    dest: Path, source: Path, files: Mapping[str, object], *, is_dir: bool
) -> bool:
    """Keep the original archive or the project's source files outside the write set."""
    if not is_dir:
        return _overlap(dest, source)
    if source.is_relative_to(dest):
        return True
    if not dest.exists():
        return False
    return any(_overlap(dest, source / rel) for rel in files)


def _check_project_export(root: Path, twin: Path, manifest: Path) -> None:
    """Keep an explicit force operation from replacing unrelated project files."""
    active_twin, active_manifest, _ = _read_active_pointer(root)
    if manifest.is_file():
        try:
            previous = manifest_from_json(
                read_regular_file(manifest, MAX_TWIN_MANIFEST_BYTES).decode()
            )
        except (OSError, UnicodeError, PreparationError):
            pass
        else:
            if (root / previous.twin_path).resolve() == twin:
                return
    for dest, active, suffixes in (
        (twin, active_twin, (".twin.txt", ".twin.md")),
        (manifest, active_manifest, (".manifest.json", ".fledge-twin.json")),
    ):
        if (
            dest.is_relative_to(root)
            and dest.exists()
            and dest != active
            and not dest.name.endswith(suffixes)
        ):
            raise RequestError(
                f"Export would replace an unrelated project file: {dest}",
                "Choose a new file, a paired twin output or a path outside the project.",
            )


def _check_writable_file_path(dest: Path, label: str) -> None:
    """Require ``dest`` to name a file path below an existing directory."""
    existing = next((parent for parent in dest.parents if parent.exists()), None)
    if existing is None or not existing.is_dir():
        raise RequestError(
            f"Expected a directory at {existing}; {label} needs a file path below a directory: "
            f"{dest}",
            f"Choose a file path below a directory for {label}.",
        )
    if dest.is_dir():
        raise RequestError(
            f"{label} needs a file path, not a directory: {dest}",
            f"Choose a file path below a directory for {label}.",
        )


def validate_export_destinations(
    resolved_src: Path,
    source_files: Mapping[str, object],
    twin_dest: Path,
    manifest_dest: Path,
    pointer: Path | None,
    *,
    is_dir: bool,
    force: bool,
    aux: Path | None = None,
) -> None:
    """Reject input-file collisions, destination aliasing and unauthorized overwrites."""
    refuse_symlink_target(twin_dest, "--output")
    refuse_symlink_target(manifest_dest, "--manifest")
    if _overlap(twin_dest, manifest_dest):
        raise RequestError(
            "Twin output path and manifest path must be distinct.",
            "Choose separate paths for --output and --manifest.",
        )
    if pointer is not None and (_overlap(twin_dest, pointer) or _overlap(manifest_dest, pointer)):
        raise RequestError(
            "Output path collides with Fledge's active twin pointer.",
            "Choose a different --output or --manifest path.",
        )
    for label, dest in (("--output", twin_dest), ("--manifest", manifest_dest)):
        _check_writable_file_path(dest, label)
        if _protected_input(dest, resolved_src, source_files, is_dir=is_dir) or (
            aux is not None and _overlap(dest, aux.resolve())
        ):
            raise RequestError(
                f"{label} points at a manuscript source file: {dest}",
                f"Choose a destination outside the source files for {label}.",
            )
    if is_dir and force:
        _check_project_export(resolved_src, twin_dest, manifest_dest)
    if twin_dest.exists() and not force:
        raise RequestError(
            f"Twin file already exists: {twin_dest}",
            "Pass --force to overwrite it, or choose a new path with --output.",
        )
    if manifest_dest.exists() and not force:
        raise RequestError(
            f"Manifest file already exists: {manifest_dest}",
            "Pass --force to overwrite it, or choose a new path with --manifest.",
        )


def _read_active_pointer(source: Path) -> tuple[Path | None, Path | None, str | None]:
    """Read project-confined ``<source>/.fledge-twin/active.json`` if present and safe."""
    if not source.is_dir():
        return None, None, None
    resolved_src = source.resolve()
    pointer = resolved_src / TWIN_SIDECAR_DIR / TWIN_ACTIVE_POINTER
    if not pointer.is_file() or pointer.is_symlink():
        return None, None, None
    try:
        data = json.loads(
            read_regular_file(pointer, MAX_SOURCE_BYTES, root=resolved_src).decode("utf-8")
        )
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None, None, None
    if not isinstance(data, dict):
        return None, None, None
    raw_twin = data.get("twin_path")
    raw_manifest = data.get("manifest")
    raw_main = data.get("main_file")
    twin = (
        resolved_src / raw_twin
        if isinstance(raw_twin, str)
        and is_relative_posix_path(raw_twin, normalized=True, characters="no_controls")
        else None
    )
    manifest = (
        resolved_src / raw_manifest
        if isinstance(raw_manifest, str)
        and is_relative_posix_path(raw_manifest, normalized=True, characters="no_controls")
        else None
    )
    main_file = (
        raw_main
        if isinstance(raw_main, str)
        and is_relative_posix_path(raw_main, normalized=True, characters="no_controls")
        else None
    )
    return twin, manifest, main_file


def _find_manifest_for_main(resolved_src: Path, requested_main: str) -> Path | None:
    """Locate an in-project sidecar manifest whose ``main_file`` equals ``requested_main``."""
    sidecar_dir = resolved_src / TWIN_SIDECAR_DIR
    if not sidecar_dir.is_dir() or sidecar_dir.is_symlink():
        return None
    stem = Path(requested_main).stem
    for fmt in ("txt", "md"):
        cand = sidecar_dir / f"{stem}.twin.{fmt}.manifest.json"
        if cand.is_file() and not cand.is_symlink():
            return cand
    return None


def _manifest_for_twin_override(
    resolved_src: Path,
    twin_override: Path,
    requested_main: str | None,
    active_manifest: Path | None,
    *,
    is_dir: bool,
) -> tuple[Path, bool] | None:
    """Resolve the manifest paired with an explicit ``--twin`` file."""
    refuse_symlink_target(twin_override, "--twin")
    t_parent = twin_override.parent.resolve()
    t_loc = t_parent / twin_override.name
    sibling = t_parent / f".{twin_override.name}.fledge-twin.json"
    if sibling.is_file() and not sibling.is_symlink():
        return sibling, False
    if is_dir:
        if t_loc.is_relative_to(resolved_src):
            rel = t_loc.relative_to(resolved_src).as_posix()
            sidecar = resolved_src / TWIN_SIDECAR_DIR / sidecar_manifest_name(rel)
            if sidecar.is_file() and not sidecar.is_symlink():
                return sidecar, True
        flat_sidecar = resolved_src / TWIN_SIDECAR_DIR / f"{twin_override.name}.manifest.json"
        if flat_sidecar.is_file() and not flat_sidecar.is_symlink():
            return flat_sidecar, True
        if requested_main is not None and (
            by_main := _find_manifest_for_main(resolved_src, requested_main)
        ):
            return by_main, True
    if active_manifest is not None and active_manifest.is_file():
        return active_manifest, True
    return None


def _select_manifest_path(
    resolved_src: Path,
    requested_main: str | None,
    twin_override: Path | None,
    manifest_override: Path | None,
    active_manifest: Path | None,
    active_main: str | None,
    *,
    is_dir: bool,
) -> tuple[Path, bool]:
    """Select the manifest path and whether it came from an implicit project pointer."""
    if manifest_override is not None:
        refuse_symlink_target(manifest_override, "--manifest")
        return manifest_override.parent.resolve() / manifest_override.name, False
    if twin_override is not None:
        found = _manifest_for_twin_override(
            resolved_src, twin_override, requested_main, active_manifest, is_dir=is_dir
        )
        if found is not None:
            return found
    if requested_main is not None and is_dir:
        if (
            active_manifest is not None
            and active_main == requested_main
            and active_manifest.is_file()
        ):
            return active_manifest, True
        by_main = _find_manifest_for_main(resolved_src, requested_main)
        if by_main is not None:
            return by_main, True
        raise RequestError(
            f"No twin manifest found for requested main file {requested_main!r}.",
            f"Run 'fledge twin export INPUT --main {requested_main}' first, or pass --manifest.",
        )
    if active_manifest is not None and active_manifest.is_file():
        return active_manifest, True
    raise RequestError(
        "No twin manifest found for this project.",
        "Run 'fledge twin export INPUT' first, or pass --manifest FILE explicitly.",
    )


def resolve_existing_manifest_and_twin(
    source: Path,
    requested_main: str | None,
    twin_override: Path | None,
    manifest_override: Path | None,
    *,
    is_dir: bool,
) -> ResolvedTwinTarget:
    """Locate, confine and validate the manifest and its paired twin file."""
    resolved_src = source.resolve()
    active_twin, active_manifest, active_main = (
        _read_active_pointer(source) if is_dir else (None, None, None)
    )
    manifest_path, manifest_is_implicit = _select_manifest_path(
        resolved_src,
        requested_main,
        twin_override,
        manifest_override,
        active_manifest,
        active_main,
        is_dir=is_dir,
    )
    if not manifest_path.is_file():
        raise RequestError(
            f"Twin manifest does not exist: {manifest_path}",
            "Run 'fledge twin export INPUT' first, or pass --manifest FILE explicitly.",
        )
    read_root = resolved_src if manifest_is_implicit else None
    try:
        manifest_identity = regular_file_identity(manifest_path)
        raw_json = read_regular_file(manifest_path, MAX_TWIN_MANIFEST_BYTES, root=read_root).decode(
            "utf-8"
        )
    except (OSError, UnicodeDecodeError) as error:
        raise PreparationError(f"Could not read twin manifest {manifest_path}: {error}") from error
    manifest = manifest_from_json(raw_json)
    if requested_main is not None and manifest.main_file != requested_main:
        raise RequestError(
            f"Selected twin manifest targets {manifest.main_file!r}, "
            f"not requested main {requested_main!r}.",
            "Pass the matching --main, --manifest or re-export for the desired document.",
        )

    if twin_override is not None:
        refuse_symlink_target(twin_override, "--twin")
        twin_path = twin_override.parent.resolve() / twin_override.name
    elif (
        is_relative_posix_path(manifest.twin_path, normalized=True, characters="no_controls")
        and is_dir
    ):
        twin_path = resolved_src / manifest.twin_path
    elif (
        manifest_override is None
        and active_twin is not None
        and active_manifest is not None
        and active_manifest == manifest_path
    ):
        twin_path = active_twin
    else:
        raise RequestError(
            f"Twin file path {manifest.twin_path!r} lies outside the project root.",
            "Pass --twin FILE explicitly to read an external twin file.",
        )
    return ResolvedTwinTarget(
        twin_path=twin_path,
        manifest_path=manifest_path,
        manifest=manifest,
        manifest_is_implicit=manifest_is_implicit,
        manifest_identity=manifest_identity,
    )


def _protected_twin_paths(
    resolved_src: Path,
    target: ResolvedTwinTarget,
    *,
    is_dir: bool,
) -> set[Path]:
    """Include both the selected pair and any independent active pair."""
    protected = {target.twin_path.resolve(), target.manifest_path.resolve()}
    if aux := target.manifest.options.aux_used:
        if Path(aux).is_absolute():
            protected.add(Path(aux).resolve())
        elif is_dir and is_relative_posix_path(aux, normalized=True, characters="no_controls"):
            protected.add((resolved_src / aux).resolve())
    if is_dir:
        protected.add(resolved_src / TWIN_SIDECAR_DIR / TWIN_ACTIVE_POINTER)
        protected.update(path for path in _read_active_pointer(resolved_src)[:2] if path)
        if recorded := target.recorded_twin(resolved_src):
            protected.add(recorded.resolve())
    return protected


def validate_sync_destinations(
    patch_out: Path | None,
    output: Path | None,
    resolved_src: Path,
    target: ResolvedTwinTarget,
    *,
    is_dir: bool,
    force: bool,
) -> Path | None:
    """Keep the patch, published copy and all inputs disjoint, even with ``--force``."""
    protected = _protected_twin_paths(resolved_src, target, is_dir=is_dir)
    if output is not None and any(_overlap(output, path) for path in protected):
        raise RequestError(
            "--output contains a twin input.",
            "Choose a directory separate from the input twin and manifest.",
        )
    if patch_out is None:
        return None
    refuse_symlink_target(patch_out, "--patch-out")
    dest = patch_out.parent.resolve() / patch_out.name
    if output is not None and _overlap(dest, output):
        raise RequestError(
            "--patch-out overlaps --output.",
            "Choose a patch file outside the output directory.",
        )
    if any(_overlap(dest, path) for path in protected) or _protected_input(
        dest, resolved_src, target.manifest.source_files, is_dir=is_dir
    ):
        raise RequestError(
            f"--patch-out points at an input or twin file: {dest}",
            "Choose a separate path for --patch-out.",
        )
    if dest.exists() and not force:
        raise RequestError(
            f"Patch output file already exists: {dest}",
            "Pass --force to overwrite it, or choose a new path with --patch-out.",
        )
    if (
        is_dir
        and dest.is_relative_to(resolved_src)
        and dest.exists()
        and dest.suffix.lower() not in {".patch", ".diff"}
    ):
        raise RequestError(
            f"--patch-out would replace a project file: {dest}",
            "Choose a new file or a separate .patch or .diff file.",
        )
    _check_writable_file_path(dest, "--patch-out")
    return dest
