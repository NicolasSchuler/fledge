"""Job lifecycle for twin export, status, read-only patch, atomic apply, copies and build gating.

Coordinates project discovery, sidecar manifest management, optional ``.docx`` readback,
atomic in-place ``--apply`` with TOCTOU identity checks, permission preservation, rollback
and pre-apply backups, copy-only ``--output DIR`` staging via ``import_project``, and
optional ``fledge check`` build verification before committing.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import stat
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path

from ..core.errors import PreparationError, RequestError
from ..core.file_safety import (
    DirectoryIdentity,
    FileIdentity,
    open_regular_file,
    read_regular_file,
    regular_file_identity,
)
from ..core.limits import IO_CHUNK_BYTES
from ..core.path_safety import is_relative_posix_path
from ..core.report import Outcome
from ..core.settings import Settings
from ..core.text_edits import with_bom
from ..core.twin_model import (
    MAX_TWIN_MANIFEST_BYTES,
    TWIN_BACKUP_DIR,
    TWIN_SIDECAR_DIR,
    CommentPolicy,
    TwinExportOptions,
    TwinExportReport,
    TwinManifest,
    TwinStatusReport,
    TwinSyncReport,
    encode_manifest_json,
    sha256_bytes,
    sha256_text,
)
from ..tex.source_loading import MAX_SOURCE_BYTES
from ..tex.twin_segments import AuxMetadata
from ..transforms.twin_export import build_twin_export
from ..transforms.twin_sync import SyncPlan, check_source_freshness, plan_twin_sync, read_twin_file
from ..workspace.import_budget import ImportLimits
from ..workspace.project import import_project
from ._twin_paths import (
    ResolvedTwinTarget,
    default_twin_paths,
    ensure_link_free_dir,
    normalize_source_input,
    resolve_existing_manifest_and_twin,
    validate_export_destinations,
    validate_sync_destinations,
)
from ._twin_writes import TwinWrite, publish_files
from .job_context import DocumentBackends, JobCommand, JobRequest
from .job_runner import run_job
from .publication import OutputTransaction, validate_output_directory


@dataclass(frozen=True, slots=True)
class TwinExportRequest:
    """Parameters for ``export_twin``."""

    source: Path
    main: str | None = None
    options: TwinExportOptions = field(default_factory=TwinExportOptions)
    output: Path | None = None
    manifest_path: Path | None = None
    aux_path: Path | None = None
    use_aux: bool = True
    force: bool = False
    settings: Settings | None = None


@dataclass(frozen=True, slots=True)
class TwinSyncRequest:
    """Parameters for ``sync_twin``."""

    source: Path
    main: str | None = None
    twin_path: Path | None = None
    manifest_path: Path | None = None
    apply: bool = False
    output_dir: Path | None = None
    patch_out: Path | None = None
    skip_conflicts: bool = False
    comment_policy: CommentPolicy = "conflict"
    verify_build: bool = False
    force: bool = False
    settings: Settings | None = None
    backends: DocumentBackends | None = None


@dataclass(frozen=True, slots=True)
class TwinStatusRequest:
    """Parameters for ``twin_status``."""

    source: Path
    main: str | None = None
    twin_path: Path | None = None
    manifest_path: Path | None = None
    settings: Settings | None = None


def export_twin(request: TwinExportRequest) -> TwinExportReport:
    """Export a LaTeX project to a prose twin and write its sidecar manifest."""
    settings = request.settings or Settings()
    source, norm_main, is_dir = normalize_source_input(request.source, request.main)
    main = norm_main or settings.main

    with tempfile.TemporaryDirectory(prefix="fledge-twin-export-") as tmp:
        if is_dir:
            work_root = source.resolve()
        else:
            imported = import_project(
                source, Path(tmp) / "project", ImportLimits.from_settings(settings)
            )
            work_root = imported.root

        exported = build_twin_export(
            work_root,
            main,
            "pending",
            request.options,
            aux_path=request.aux_path,
            use_aux=request.use_aux,
        )
        twin_dest, manifest_dest, twin_label, pointer, in_project_both = default_twin_paths(
            source,
            exported.manifest.main_file,
            request.options.format,
            request.output,
            request.manifest_path,
            is_dir=is_dir,
        )
        resolved_src = source.resolve()
        validate_export_destinations(
            resolved_src,
            exported.manifest.source_files,
            twin_dest,
            manifest_dest,
            pointer,
            is_dir=is_dir,
            force=request.force,
            aux=request.aux_path or (work_root / exported.manifest.main_file).with_suffix(".aux"),
        )
        final_manifest = replace(exported.manifest, twin_path=twin_label)
        manifest_bytes = encode_manifest_json(final_manifest, max_bytes=MAX_TWIN_MANIFEST_BYTES)
        if in_project_both:
            ensure_link_free_dir(resolved_src, (TWIN_SIDECAR_DIR,), private=True)
        if is_dir and twin_dest.is_relative_to(resolved_src):
            rel_parent = twin_dest.relative_to(resolved_src).parent
            if rel_parent.parts:
                ensure_link_free_dir(resolved_src, rel_parent.parts)
        if is_dir and manifest_dest.is_relative_to(resolved_src):
            rel_m_parent = manifest_dest.relative_to(resolved_src).parent
            if rel_m_parent.parts:
                ensure_link_free_dir(resolved_src, rel_m_parent.parts, private=True)

        writes = [
            TwinWrite.output(twin_dest, exported.twin_text.encode(), force=request.force),
            TwinWrite.output(manifest_dest, manifest_bytes, private=True, force=request.force),
        ]
        if pointer is not None:
            m_label = manifest_dest.relative_to(resolved_src).as_posix()
            payload = {
                "twin_path": twin_label,
                "manifest": m_label,
                "main_file": final_manifest.main_file,
            }
            pointer_bytes = (json.dumps(payload, indent=2) + "\n").encode()
            writes.append(TwinWrite.output(pointer, pointer_bytes, force=True, private=True))
        publish_files(writes)

    slot_count = sum(len(block.slots) for block in final_manifest.blocks)
    return TwinExportReport(
        outcome=Outcome.PASSED,
        main_file=final_manifest.main_file,
        format=final_manifest.format,
        twin_path=str(twin_dest),
        manifest_path=str(manifest_dest),
        block_count=len(final_manifest.blocks),
        slot_count=slot_count,
        source_files=tuple(sorted(final_manifest.source_files)),
        skipped_summary=final_manifest.skipped_summary,
        advisories=exported.advisories,
    )


def _encode_patched_file(text: str, manifest: TwinManifest, rel: str) -> bytes:
    """Restore original UTF-8 BOM for ``rel`` while preserving untouched line endings."""
    record = manifest.source_files[rel]
    return with_bom(text, bom=record.bom).encode("utf-8")


def _strip_twin_artifacts(staged: Path, *, extra_rel: str | None = None) -> None:
    """Remove prose-twin working artifacts from a staged project copy before check/publish."""
    sidecar = staged / TWIN_SIDECAR_DIR
    if sidecar.exists() and not sidecar.is_symlink():
        shutil.rmtree(sidecar)
    for item in list(staged.rglob("*")):
        if item.is_file() and item.name.endswith((".twin.txt", ".twin.md", ".fledge-twin.json")):
            item.unlink(missing_ok=True)
    if extra_rel and is_relative_posix_path(extra_rel, normalized=True, characters="no_controls"):
        extra = staged / extra_rel
        if extra.is_file() and not extra.is_symlink():
            extra.unlink(missing_ok=True)


def _settings_for_document(settings: Settings, main_file: str) -> Settings:
    """Derive single-document check settings matching ``main_file`` (clearing multi-doc list)."""
    engine = settings.engine
    for doc in settings.workflow.documents:
        if doc.main == main_file:
            engine = doc.engine or engine
            break
    return replace(
        settings,
        main=main_file,
        engine=engine,
        workflow=replace(settings.workflow, documents=()),
    )


def _summarize_blocking_findings(findings: Sequence[object]) -> str:
    """Summarize up to three blocking finding messages from a ``fledge check`` report."""
    details: list[str] = []
    for finding in findings:
        severity = getattr(finding, "severity", "")
        if severity in {"error", "warning"}:
            rule = getattr(finding, "rule", "")
            message = getattr(finding, "message", "")
            details.append(f"{rule}: {message}" if rule else str(message))
            if len(details) >= 3:
                break
    return "; ".join(details)


def _run_build_verification(
    candidate: Path,
    main_file: str,
    settings: Settings,
    backends: DocumentBackends | None,
) -> str | None:
    """Check the exact candidate retained for publication and return any blocking reason."""
    check_settings = _settings_for_document(settings, main_file)
    req = JobRequest(JobCommand.CHECK, candidate, check_settings)
    report = asyncio.run(run_job(req, backends=backends))
    if report.outcome.passed:
        return None
    summary = _summarize_blocking_findings(report.findings)
    detail = f" ({summary})" if summary else ""
    return f"Build verification failed with outcome '{report.outcome.value}'{detail}."


def _write_backups(
    root: Path,
    manifest_path: Path,
    modified_files: Sequence[str],
    *,
    manifest_is_implicit: bool,
) -> Path:
    """Save private copies of the sources, manifest and any twin that will be replaced."""
    backups_parent = ensure_link_free_dir(root, (TWIN_SIDECAR_DIR, TWIN_BACKUP_DIR), private=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    suffix = 0
    while True:
        backup_root = backups_parent / (stamp if suffix == 0 else f"{stamp}-{suffix}")
        try:
            backup_root.mkdir(mode=0o700)
            break
        except FileExistsError:
            suffix += 1
    for rel in modified_files:
        src_bytes = read_regular_file(root / rel, MAX_SOURCE_BYTES, root=root)
        dest = backup_root / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        publish_files([TwinWrite(dest, src_bytes, mode=0o600)])
    manifest_bytes = read_regular_file(
        manifest_path,
        MAX_TWIN_MANIFEST_BYTES,
        root=root if manifest_is_implicit else None,
    )
    publish_files([TwinWrite(backup_root / "manifest.json", manifest_bytes, mode=0o600)])
    return backup_root


def _snapshot_identities_and_modes(
    root: Path, rel_paths: Sequence[str]
) -> tuple[dict[str, FileIdentity], dict[str, int]]:
    """Record descriptor-verified ``FileIdentity`` and permission mode for project files."""
    identities: dict[str, FileIdentity] = {}
    modes: dict[str, int] = {}
    for rel in rel_paths:
        full = root / rel
        if not full.exists() and not full.is_symlink():
            continue
        try:
            with open_regular_file(full, root=root) as (stream, _):
                info = os.fstat(stream.fileno())
                identities[rel] = FileIdentity.from_stat(info)
                modes[rel] = stat.S_IMODE(info.st_mode)
        except OSError:
            continue
    return identities, modes


def _resolve_refresh_aux(
    root: Path, manifest: TwinManifest
) -> tuple[Path | None, AuxMetadata | None]:
    """Resolve verified project-local ``.aux`` or captured aux metadata for manifest refresh."""
    raw_aux = manifest.options.aux_used
    if raw_aux is None:
        return None, None
    if is_relative_posix_path(raw_aux, normalized=True, characters="no_controls"):
        candidate = root / raw_aux
        if candidate.is_file() and not candidate.is_symlink():
            try:
                data = read_regular_file(candidate, MAX_SOURCE_BYTES, root=root)
            except OSError:
                data = None
            if data is not None and (
                manifest.options.aux_sha256 is None
                or sha256_bytes(data) == manifest.options.aux_sha256
            ):
                return candidate, None
    # External or moved .aux: preserve the exact numbering captured at export time.
    captured = AuxMetadata(
        labels=dict(manifest.options.aux_labels),
        label_families=dict(manifest.options.aux_label_families),
        bibcites=dict(manifest.options.aux_bibcites),
        aux_used=manifest.options.aux_used,
        aux_sha256=manifest.options.aux_sha256,
        label_pages=dict(manifest.options.aux_label_pages),
    )
    return None, captured


def _active_twin_write(
    root: Path,
    target: ResolvedTwinTarget,
    refreshed: str,
    advisories: list[str],
    *,
    has_conflicts: bool,
) -> TwinWrite | None:
    """Refresh a different in-project twin only if it still matches the exported prose."""
    recorded = target.recorded_twin(root)
    if recorded is None or recorded == target.twin_path.resolve() or not recorded.exists():
        return None
    if has_conflicts:
        advisories.append(
            f"Active twin {target.manifest.twin_path} was not overwritten because conflicts "
            "were skipped. Re-export before running default sync."
        )
        return None
    if not target.is_active_pair(root):
        advisories.append(
            "Only the selected manifest was updated. Re-export its twin before reuse."
        )
        return None
    try:
        with open_regular_file(recorded, root=root) as (stream, size):
            if size > MAX_SOURCE_BYTES:
                raise PreparationError(
                    f"Active twin {recorded} exceeds the scan limit of {MAX_SOURCE_BYTES} bytes."
                )
            info = os.fstat(stream.fileno())
            data = stream.read(MAX_SOURCE_BYTES + 1)
    except OSError as error:
        raise PreparationError(f"Could not read active twin {recorded}: {error}") from error
    if len(data) > MAX_SOURCE_BYTES:
        raise PreparationError(
            f"Active twin {recorded} exceeds the scan limit of {MAX_SOURCE_BYTES} bytes."
        )
    if data == refreshed.encode():
        return None
    if sha256_bytes(data) != target.manifest.twin_sha256:
        raise PreparationError(
            f"Active twin {recorded} has pending edits. Reconcile them with the external "
            "twin before applying it, or use --output for a separate copy."
        )
    return TwinWrite(
        recorded, refreshed.encode(), FileIdentity.from_stat(info), stat.S_IMODE(info.st_mode)
    )


@dataclass(frozen=True, slots=True)
class _SyncInputs:
    """Files read by the plan whose identities must still match when applying it."""

    root: Path
    target: ResolvedTwinTarget
    twin_identity: FileIdentity
    identities: dict[str, FileIdentity]
    modes: dict[str, int]
    verified_inputs: dict[Path, FileIdentity] = field(default_factory=dict)

    def check_unchanged(self, replacing: frozenset[Path] = frozenset()) -> None:
        """Reject a concurrent save before replacing any file."""
        files = {
            **self.verified_inputs,
            self.target.twin_path: self.twin_identity,
            self.target.manifest_path: self.target.manifest_identity,
            **{self.root / rel: identity for rel, identity in self.identities.items()},
        }
        if self.identities.keys() != self.target.manifest.source_files.keys():
            raise PreparationError("Source files changed on disk during sync. No edits applied.")
        for path, expected in files.items():
            if path in replacing:
                continue
            try:
                current = regular_file_identity(path)
            except OSError as error:
                raise PreparationError(
                    f"File {path} changed on disk during sync. No edits applied."
                ) from error
            if current != expected:
                raise PreparationError(
                    f"File {path} changed on disk during sync. No edits applied."
                )

    def remember_verified_inputs(self, candidate: Path) -> None:
        """Check non-prose build inputs against the private copy and watch for later saves."""
        for path in candidate.rglob("*"):
            rel = path.relative_to(candidate)
            if rel.as_posix() in self.identities or not path.is_file():
                continue
            live = self.root / rel
            try:
                with (
                    open_regular_file(live, root=self.root) as (stream, size),
                    path.open("rb") as copy,
                ):
                    identity = FileIdentity.from_stat(os.fstat(stream.fileno()))
                    if size != path.stat().st_size or any(
                        stream.read(len(chunk)) != chunk
                        for chunk in iter(lambda: copy.read(IO_CHUNK_BYTES), b"")
                    ):
                        raise PreparationError(f"Build input changed on disk during sync: {live}")
                    self.verified_inputs[live] = identity
            except OSError as error:
                raise PreparationError(
                    f"Build input changed on disk during sync: {live}"
                ) from error


def _apply_changes(
    inputs: _SyncInputs,
    candidate: Path,
    plan: SyncPlan,
    writes: list[TwinWrite],
    advisories: list[str],
) -> Path:
    """Prepare a fresh manifest and all related writes before installing any of them."""
    root, target = inputs.root, inputs.target
    manifest = target.manifest
    aux_path, aux_override = _resolve_refresh_aux(candidate, manifest)
    refreshed = build_twin_export(
        candidate,
        manifest.main_file,
        manifest.twin_path,
        manifest.options,
        aux_path=aux_path,
        use_aux=manifest.options.aux_used is not None,
        aux_override=aux_override,
    )
    conflicts = any(item.tier == 4 for item in plan.block_outcomes)
    active = _active_twin_write(
        root,
        target,
        refreshed.twin_text,
        advisories,
        has_conflicts=conflicts,
    )
    inputs.check_unchanged()
    modified = sorted(plan.patched_texts)
    for rel in modified:
        data = _encode_patched_file(plan.patched_texts[rel], manifest, rel)
        writes.append(TwinWrite(root / rel, data, inputs.identities[rel], inputs.modes[rel]))
    recorded = target.recorded_twin(root)
    # Keeping an older twin with a fresh manifest would reverse clean external edits
    # on the very next sync. Leave that pair stale until the requested re-export.
    if not (conflicts and recorded is not None and recorded != target.twin_path.resolve()):
        manifest_bytes = encode_manifest_json(replace(refreshed.manifest, source_root=str(root)))
        writes.append(
            TwinWrite(target.manifest_path, manifest_bytes, target.manifest_identity, 0o600)
        )
    if active is not None:
        modified.append(active.path.relative_to(root).as_posix())
        writes.append(active)
    backup = _write_backups(
        root, target.manifest_path, modified, manifest_is_implicit=target.manifest_is_implicit
    )
    replacing = frozenset(write.path for write in writes)

    def check_remaining_inputs() -> None:
        """Recheck the read-only inputs under the same locks as the file exchanges."""
        inputs.check_unchanged(replacing)
        if active is not None and not target.is_active_pair(root):
            raise PreparationError("Active twin selection changed on disk during sync.")

    publish_files(writes, backup=backup, check_inputs=check_remaining_inputs)
    return backup


def _sync_outcome(
    plan: SyncPlan,
    *,
    skip_conflicts: bool,
    verified_build: bool | None,
    extra_advisories: Sequence[str] = (),
) -> Outcome:
    """Compute final :class:`Outcome` from reconciliation and verification state."""
    if plan.stale_files:
        return Outcome.BLOCKED
    if not plan.verified_parse or not plan.verified_commands:
        return Outcome.ERROR
    if verified_build is False:
        return Outcome.BLOCKED
    has_conflicts = any(item.tier == 4 for item in plan.block_outcomes)
    if has_conflicts and not skip_conflicts:
        return Outcome.BLOCKED
    if has_conflicts and skip_conflicts:
        return Outcome.PASSED_WITH_ADVISORIES
    if plan.advisories or extra_advisories:
        return Outcome.PASSED_WITH_ADVISORIES
    return Outcome.PASSED


def _validate_sync_request(request: TwinSyncRequest) -> tuple[Path, str | None, bool]:
    """Validate sync input and mutually exclusive or unsupported flags."""
    source, norm_main, is_dir = normalize_source_input(request.source, request.main)
    if request.apply and request.output_dir is not None:
        raise RequestError(
            "--apply cannot be combined with --output.",
            "Choose either --apply for in-place updates or --output DIR for a copy.",
        )
    if request.apply and not is_dir:
        raise RequestError(
            "--apply requires a writable project directory, not a ZIP archive.",
            "Use --output DIR or --patch-out FILE instead.",
        )
    return source, norm_main, is_dir


@dataclass(frozen=True, slots=True)
class _SyncDestinations:
    """The disjoint, preflighted outputs and the entries that may be replaced."""

    copy: Path | None
    copy_identity: DirectoryIdentity | None
    patch: Path | None
    patch_identity: FileIdentity | None

    def publish(self, writes: list[TwinWrite], candidate: Path, *, force: bool) -> None:
        """Roll back the patch file if installing the directory fails."""
        dest = self.copy

        def publish_copy() -> None:
            """Copy only from the private candidate, preserving the destination checks."""
            assert dest is not None
            with OutputTransaction(
                replace_previous=force, accepted={dest: self.copy_identity}
            ) as transaction:
                payload = transaction.create(dest, "Twin output")
                shutil.copytree(candidate, payload, dirs_exist_ok=True)

        publish_files(writes, publish_copy=publish_copy if dest is not None else None)


def _destinations(
    request: TwinSyncRequest, source: Path, target: ResolvedTwinTarget, *, is_dir: bool
) -> _SyncDestinations:
    """Resolve all destinations while the project and any previous outputs are untouched."""
    copy, identity = (
        validate_output_directory(source, request.output_dir, "--output", force=request.force)
        if request.output_dir is not None
        else (None, None)
    )
    patch = validate_sync_destinations(
        request.patch_out, copy, source.resolve(), target, is_dir=is_dir, force=request.force
    )
    previous = regular_file_identity(patch) if patch and request.force and patch.exists() else None
    return _SyncDestinations(copy, identity, patch, previous)


@dataclass(slots=True)
class _SyncResult:
    """Actual effects of a sync, distinct from the outputs it requested."""

    backup: Path | None = None
    output: Path | None = None
    patch: Path | None = None
    verified_build: bool | None = None
    build_error: str | None = None
    advisories: list[str] = field(default_factory=list)


def _commit_sync_outputs(
    request: TwinSyncRequest,
    inputs: _SyncInputs,
    destinations: _SyncDestinations,
    candidate: Path,
    plan: SyncPlan,
    settings: Settings,
) -> _SyncResult:
    """Check and publish the same private tree, staging the patch with other file writes."""
    result = _SyncResult()
    if plan.stale_files or not plan.verified_parse or not plan.verified_commands:
        return result
    if not request.skip_conflicts and any(item.tier == 4 for item in plan.block_outcomes):
        return result

    manifest = inputs.target.manifest
    if candidate != inputs.root:
        _strip_twin_artifacts(candidate, extra_rel=manifest.twin_path)
        for rel, text in plan.patched_texts.items():
            (candidate / rel).write_bytes(_encode_patched_file(text, manifest, rel))
    if request.verify_build and (plan.patched_texts or destinations.copy is not None):
        result.build_error = _run_build_verification(
            candidate, manifest.main_file, settings, request.backends
        )
        result.verified_build = result.build_error is None
        if result.build_error:
            return result
        if request.apply:
            inputs.remember_verified_inputs(candidate)

    writes: list[TwinWrite] = []
    if destinations.patch is not None:
        data = "".join(patch.diff for patch in plan.file_patches).encode()
        writes.append(TwinWrite(destinations.patch, data, destinations.patch_identity, 0o600))
        result.patch = destinations.patch
    if request.apply and plan.patched_texts:
        result.backup = _apply_changes(inputs, candidate, plan, writes, result.advisories)
    else:
        destinations.publish(writes, candidate, force=request.force)
        result.output = destinations.copy
    return result


def sync_twin(request: TwinSyncRequest) -> TwinSyncReport:
    """Reconcile an edited twin against its LaTeX project with optional apply/build gate."""
    source, norm_main, is_dir = _validate_sync_request(request)
    settings = request.settings or Settings()
    target = resolve_existing_manifest_and_twin(
        source, norm_main or settings.main, request.twin_path, request.manifest_path, is_dir=is_dir
    )
    manifest = target.manifest
    destinations = _destinations(request, source, target, is_dir=is_dir)
    root = source.resolve()
    try:
        twin_identity = regular_file_identity(target.twin_path)
    except OSError as error:
        raise PreparationError(f"Could not read twin file {target.twin_path}: {error}") from error
    inputs = _SyncInputs(
        root,
        target,
        twin_identity,
        *(
            _snapshot_identities_and_modes(root, sorted(manifest.source_files))
            if request.apply
            else ({}, {})
        ),
    )
    edited_text = read_twin_file(target.twin_path, fmt=manifest.format)
    with tempfile.TemporaryDirectory(prefix="fledge-twin-sync-") as tmp:
        candidate = root
        if not is_dir or request.apply or request.verify_build or request.output_dir is not None:
            candidate = import_project(
                source, Path(tmp) / "project", ImportLimits.from_settings(settings)
            ).root
        plan = plan_twin_sync(
            candidate,
            manifest,
            edited_text,
            comment_policy=request.comment_policy,
            skip_conflicts=request.skip_conflicts,
        )
        result = _commit_sync_outputs(request, inputs, destinations, candidate, plan, settings)

    outcome = _sync_outcome(
        plan,
        skip_conflicts=request.skip_conflicts,
        verified_build=result.verified_build,
        extra_advisories=result.advisories,
    )
    return TwinSyncReport(
        outcome=outcome,
        main_file=manifest.main_file,
        twin_path=str(target.twin_path),
        manifest_path=str(target.manifest_path),
        applied=result.backup is not None,
        output_dir=str(result.output) if result.output else None,
        backup_dir=str(result.backup) if result.backup else None,
        patch_file=str(result.patch) if result.patch else None,
        stale_files=plan.stale_files,
        block_outcomes=plan.block_outcomes,
        file_patches=plan.file_patches,
        verified_parse=plan.verified_parse,
        verified_commands=plan.verified_commands,
        verified_build=result.verified_build,
        advisories=(*plan.advisories, *result.advisories),
        error=plan.verification_error or result.build_error,
    )


def twin_status(request: TwinStatusRequest) -> TwinStatusReport:
    """Inspect freshness and pending block edits for a project's active prose twin."""
    source, norm_main, is_dir = normalize_source_input(request.source, request.main)
    settings = request.settings or Settings()
    requested_main = norm_main or settings.main
    target = resolve_existing_manifest_and_twin(
        source, requested_main, request.twin_path, request.manifest_path, is_dir=is_dir
    )
    manifest = target.manifest
    with tempfile.TemporaryDirectory(prefix="fledge-twin-status-") as tmp:
        if is_dir:
            work_root = source.resolve()
        else:
            imported = import_project(
                source, Path(tmp) / "project", ImportLimits.from_settings(settings)
            )
            work_root = imported.root

        stale_files, _ = check_source_freshness(work_root, manifest)
        twin_exists = target.twin_path.is_file() and not target.twin_path.is_symlink()
        if not twin_exists:
            return TwinStatusReport(
                outcome=Outcome.BLOCKED if stale_files else Outcome.ERROR,
                main_file=manifest.main_file,
                twin_path=str(target.twin_path),
                manifest_path=str(target.manifest_path),
                twin_exists=False,
                twin_modified=False,
                stale_files=tuple(stale_files),
                unchanged_blocks=0,
                changed_blocks=0,
                conflict_blocks=0,
                advisories=(f"Twin file does not exist: {target.twin_path}",),
            )
        edited_text = read_twin_file(target.twin_path, fmt=manifest.format)
        twin_modified = sha256_text(edited_text) != manifest.twin_sha256
        if stale_files:
            return TwinStatusReport(
                outcome=Outcome.BLOCKED,
                main_file=manifest.main_file,
                twin_path=str(target.twin_path),
                manifest_path=str(target.manifest_path),
                twin_exists=True,
                twin_modified=twin_modified,
                stale_files=tuple(stale_files),
                unchanged_blocks=0,
                changed_blocks=0,
                conflict_blocks=0,
            )
        plan = plan_twin_sync(work_root, manifest, edited_text)

    if plan.stale_files:
        return TwinStatusReport(
            outcome=Outcome.BLOCKED,
            main_file=manifest.main_file,
            twin_path=str(target.twin_path),
            manifest_path=str(target.manifest_path),
            twin_exists=True,
            twin_modified=twin_modified,
            stale_files=plan.stale_files,
            unchanged_blocks=0,
            changed_blocks=0,
            conflict_blocks=0,
        )
    counts = {1: 0, 2: 0, 3: 0, 4: 0}
    for item in plan.block_outcomes:
        if item.tier in counts:
            counts[item.tier] += 1
    if not plan.verified_parse or not plan.verified_commands:
        outcome = Outcome.ERROR
    elif counts[4]:
        outcome = Outcome.BLOCKED
    else:
        outcome = Outcome.PASSED
    return TwinStatusReport(
        outcome=outcome,
        main_file=manifest.main_file,
        twin_path=str(target.twin_path),
        manifest_path=str(target.manifest_path),
        twin_exists=True,
        twin_modified=twin_modified,
        stale_files=(),
        unchanged_blocks=counts[1],
        changed_blocks=counts[2] + counts[3],
        conflict_blocks=counts[4],
        advisories=plan.advisories,
        error=plan.verification_error,
    )
