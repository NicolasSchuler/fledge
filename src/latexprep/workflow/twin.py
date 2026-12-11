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
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path

from ..core.errors import PreparationError, RequestError
from ..core.file_safety import (
    FileIdentity,
    open_regular_file,
    read_regular_file,
    regular_file_identity,
    write_sibling_temporary,
)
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
    atomic_write_bytes,
    atomic_write_text,
    default_twin_paths,
    ensure_link_free_dir,
    normalize_source_input,
    resolve_existing_manifest_and_twin,
    validate_export_destinations,
    validate_patch_out,
)
from .job_context import DocumentBackends, JobCommand, JobRequest
from .job_runner import run_job
from .publication import OutputTransaction, validate_destination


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

        no_clobber = not request.force
        atomic_write_text(twin_dest, exported.twin_text, no_clobber=no_clobber)
        atomic_write_bytes(manifest_dest, manifest_bytes, private=True, no_clobber=no_clobber)
        if pointer is not None:
            m_label = manifest_dest.relative_to(resolved_src).as_posix()
            payload = {
                "twin_path": twin_label,
                "manifest": m_label,
                "main_file": final_manifest.main_file,
            }
            atomic_write_text(pointer, json.dumps(payload, indent=2) + "\n", private=True)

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


def _strip_twin_artifacts(staged: Path) -> None:
    """Remove prose-twin working artifacts from a staged project copy before check/publish."""
    sidecar = staged / TWIN_SIDECAR_DIR
    if sidecar.exists() and not sidecar.is_symlink():
        shutil.rmtree(sidecar)
    for item in list(staged.rglob("*")):
        if item.is_file() and item.name.endswith((".twin.txt", ".twin.md", ".fledge-twin.json")):
            item.unlink(missing_ok=True)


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
    source: Path,
    main_file: str,
    patched_texts: Mapping[str, str],
    manifest: TwinManifest,
    settings: Settings,
    backends: DocumentBackends | None,
) -> tuple[bool, str | None]:
    """Run ``fledge check`` on a bounded, link-free staged copy containing ``patched_texts``."""
    with tempfile.TemporaryDirectory(prefix="fledge-twin-build-") as tmp:
        staged = Path(tmp) / "paper"
        imported = import_project(source, staged, ImportLimits.from_settings(settings))
        _strip_twin_artifacts(imported.root)
        for rel, content in patched_texts.items():
            target = imported.root / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(_encode_patched_file(content, manifest, rel))
        check_settings = _settings_for_document(settings, main_file)
        req = JobRequest(JobCommand.CHECK, imported.root, check_settings)
        report = asyncio.run(run_job(req, backends=backends))
        if not report.outcome.passed:
            summary = _summarize_blocking_findings(report.findings)
            detail = f" ({summary})" if summary else ""
            return (
                False,
                f"Build verification failed with outcome '{report.outcome.value}'{detail}.",
            )
    return True, None


def _write_backups(
    root: Path,
    manifest_path: Path,
    modified_files: Sequence[str],
    *,
    manifest_is_implicit: bool,
) -> Path:
    """Save private pre-apply backups of modified ``.tex`` files and manifest."""
    backups_parent = ensure_link_free_dir(root, (TWIN_SIDECAR_DIR, TWIN_BACKUP_DIR), private=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    backup_root = backups_parent / stamp
    suffix = 0
    while backup_root.exists() or backup_root.is_symlink():
        suffix += 1
        backup_root = backups_parent / f"{stamp}-{suffix}"
    backup_root.mkdir(mode=0o700)
    for rel in modified_files:
        src_bytes = read_regular_file(root / rel, MAX_SOURCE_BYTES, root=root)
        dest = backup_root / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_bytes(dest, src_bytes, private=True, no_clobber=True)
    manifest_bytes = read_regular_file(
        manifest_path,
        MAX_TWIN_MANIFEST_BYTES,
        root=root if manifest_is_implicit else None,
    )
    atomic_write_bytes(backup_root / "manifest.json", manifest_bytes, private=True, no_clobber=True)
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


def _rollback_replaced_files(
    replaced: Sequence[tuple[str, Path, int]], backup_dir: Path
) -> list[str]:
    """Best-effort atomic restore of already-replaced files from ``backup_dir``."""
    failures: list[str] = []
    for rel, dest, orig_mode in reversed(replaced):
        try:
            data = read_regular_file(backup_dir / rel, MAX_SOURCE_BYTES, root=backup_dir)
            atomic_write_bytes(dest, data, private=True, mode=orig_mode)
        except OSError as err:
            failures.append(f"{rel}: {err}")
    return failures


def _sync_recorded_twin_after_external_apply(
    root: Path,
    target: ResolvedTwinTarget,
    refreshed_twin_text: str,
    *,
    has_conflicts: bool,
) -> list[str]:
    """Keep the recorded in-project twin coherent after applying a different external file."""
    manifest = target.manifest
    if not is_relative_posix_path(manifest.twin_path, normalized=True, characters="no_controls"):
        return []
    recorded_twin = root / manifest.twin_path
    if recorded_twin.resolve() == target.twin_path.resolve() or not recorded_twin.exists():
        return []
    if not has_conflicts and not recorded_twin.is_symlink():
        atomic_write_text(recorded_twin, refreshed_twin_text)
        return []
    if has_conflicts:
        return [
            f"Active twin {manifest.twin_path} was not overwritten because conflicts "
            "were skipped; re-export before running default sync."
        ]
    return []


def _stage_in_place_temps(
    root: Path,
    manifest: TwinManifest,
    patched_texts: Mapping[str, str],
    modes: Mapping[str, int],
) -> list[tuple[Path, Path, str, int]]:
    """Write private sibling temp files preserving each source file's permission mode."""
    staged_tmps: list[tuple[Path, Path, str, int]] = []
    for rel in sorted(patched_texts):
        dest = root / rel
        orig_mode = modes.get(rel, 0o644)
        data = _encode_patched_file(patched_texts[rel], manifest, rel)
        tmp = write_sibling_temporary(dest, data, private=True)
        tmp.chmod(orig_mode)
        staged_tmps.append((tmp, dest, rel, orig_mode))
    return staged_tmps


def _commit_in_place(
    root: Path,
    target: ResolvedTwinTarget,
    patched_texts: Mapping[str, str],
    identities: Mapping[str, FileIdentity],
    modes: Mapping[str, int],
    *,
    has_conflicts: bool,
) -> tuple[Path, list[str]]:
    """Atomically write patched ``.tex`` files with TOCTOU checks, backups and rollback."""
    manifest = target.manifest
    backup_dir = _write_backups(
        root,
        target.manifest_path,
        sorted(patched_texts),
        manifest_is_implicit=target.manifest_is_implicit,
    )
    staged_tmps: list[tuple[Path, Path, str, int]] = []
    replaced: list[tuple[str, Path, int]] = []
    try:
        staged_tmps = _stage_in_place_temps(root, manifest, patched_texts, modes)
        for rel, expected_id in identities.items():
            if regular_file_identity(root / rel) != expected_id:
                raise PreparationError(
                    f"Source file {rel!r} changed on disk during sync; aborted before writing."
                )
        for tmp, dest, rel, orig_mode in staged_tmps:
            tmp.replace(dest)
            replaced.append((rel, dest, orig_mode))

        aux_path, aux_override = _resolve_refresh_aux(root, manifest)
        refreshed = build_twin_export(
            root,
            manifest.main_file,
            manifest.twin_path,
            manifest.options,
            aux_path=aux_path,
            use_aux=manifest.options.aux_used is not None,
            aux_override=aux_override,
        )
        refreshed_bytes = encode_manifest_json(
            refreshed.manifest, max_bytes=MAX_TWIN_MANIFEST_BYTES
        )
        atomic_write_bytes(target.manifest_path, refreshed_bytes, private=True)
    except BaseException as error:
        for tmp, _, _, _ in staged_tmps:
            tmp.unlink(missing_ok=True)
        if replaced and (rb_errs := _rollback_replaced_files(replaced, backup_dir)):
            joined = "; ".join(rb_errs)
            raise PreparationError(
                f"Apply failed and rollback could not restore all files ({joined}); "
                f"backups are preserved at {backup_dir}."
            ) from error
        raise

    extra_advisories = _sync_recorded_twin_after_external_apply(
        root, target, refreshed.twin_text, has_conflicts=has_conflicts
    )
    return backup_dir, extra_advisories


def _publish_copy_output(
    source: Path,
    destination: Path,
    manifest: TwinManifest,
    patched_texts: Mapping[str, str],
    settings: Settings,
    *,
    force: bool,
) -> Path:
    """Publish a bounded, link-free copy of the project with patched ``.tex`` files."""
    resolved_dest = validate_destination(source, destination, "--output", folder=True, force=force)
    with OutputTransaction(replace_previous=force) as transaction:
        payload = transaction.create(resolved_dest, "Twin output")
        with tempfile.TemporaryDirectory(prefix="fledge-twin-copy-") as tmp:
            imported = import_project(
                source, Path(tmp) / "project", ImportLimits.from_settings(settings)
            )
            _strip_twin_artifacts(imported.root)
            shutil.copytree(imported.root, payload, dirs_exist_ok=True, symlinks=False)
        for rel, content in patched_texts.items():
            target = payload / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(_encode_patched_file(content, manifest, rel))
    return resolved_dest


def _write_patch_out(dest: Path, plan: SyncPlan, *, force: bool) -> str:
    """Write combined unified diffs to validated ``dest`` safely."""
    combined = "".join(patch.diff for patch in plan.file_patches)
    atomic_write_text(dest, combined, no_clobber=not force)
    return str(dest)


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


def _commit_sync_outputs(
    request: TwinSyncRequest,
    source: Path,
    work_root: Path,
    target: ResolvedTwinTarget,
    plan: SyncPlan,
    identities: Mapping[str, FileIdentity],
    modes: Mapping[str, int],
    settings: Settings,
) -> tuple[bool, str | None, str | None, bool | None, str | None, list[str]]:
    """Run optional build verification and execute ``--apply`` or ``--output`` commit."""
    verified_build: bool | None = None
    build_err: str | None = None
    should_verify_build = request.verify_build and (
        bool(plan.patched_texts) or request.output_dir is not None
    )
    if should_verify_build:
        verified_build, build_err = _run_build_verification(
            source,
            target.manifest.main_file,
            plan.patched_texts,
            target.manifest,
            settings,
            request.backends,
        )
        if not verified_build:
            return False, None, None, False, build_err, []

    applied = False
    backup_dir: str | None = None
    output_dir_str: str | None = None
    extra_advisories: list[str] = []
    has_conflicts = any(item.tier == 4 for item in plan.block_outcomes)
    if request.apply and plan.patched_texts:
        backup, extra_advisories = _commit_in_place(
            work_root,
            target,
            plan.patched_texts,
            identities,
            modes,
            has_conflicts=has_conflicts,
        )
        applied = True
        backup_dir = str(backup)
    elif request.output_dir is not None:
        published = _publish_copy_output(
            source,
            request.output_dir,
            target.manifest,
            plan.patched_texts,
            settings,
            force=request.force,
        )
        output_dir_str = str(published)
    return applied, backup_dir, output_dir_str, verified_build, build_err, extra_advisories


def sync_twin(request: TwinSyncRequest) -> TwinSyncReport:
    """Reconcile an edited twin against its LaTeX project with optional apply/build gate."""
    source, norm_main, is_dir = _validate_sync_request(request)
    settings = request.settings or Settings()
    requested_main = norm_main or settings.main
    target = resolve_existing_manifest_and_twin(
        source, requested_main, request.twin_path, request.manifest_path, is_dir=is_dir
    )
    manifest = target.manifest
    patch_dest = (
        validate_patch_out(
            request.patch_out, source.resolve(), target, is_dir=is_dir, force=request.force
        )
        if request.patch_out is not None
        else None
    )
    edited_text = read_twin_file(target.twin_path, fmt=manifest.format)

    with tempfile.TemporaryDirectory(prefix="fledge-twin-sync-") as tmp:
        if is_dir:
            work_root = source.resolve()
        else:
            imported = import_project(
                source, Path(tmp) / "project", ImportLimits.from_settings(settings)
            )
            work_root = imported.root

        identities, modes = _snapshot_identities_and_modes(work_root, sorted(manifest.source_files))
        plan = plan_twin_sync(
            work_root,
            manifest,
            edited_text,
            comment_policy=request.comment_policy,
            skip_conflicts=request.skip_conflicts,
        )
        has_conflicts = any(o.tier == 4 for o in plan.block_outcomes)
        can_commit = (
            not plan.stale_files
            and plan.verified_parse
            and plan.verified_commands
            and (request.skip_conflicts or not has_conflicts)
        )
        extra_advisories: list[str] = []
        if can_commit:
            applied, backup_dir, out_dir, v_build, build_err, extra_advisories = (
                _commit_sync_outputs(
                    request, source, work_root, target, plan, identities, modes, settings
                )
            )
        else:
            applied, backup_dir, out_dir, v_build, build_err = False, None, None, None, None
        patch_file = (
            _write_patch_out(patch_dest, plan, force=request.force)
            if patch_dest is not None and can_commit and v_build is not False
            else None
        )

    outcome = _sync_outcome(
        plan,
        skip_conflicts=request.skip_conflicts,
        verified_build=v_build,
        extra_advisories=extra_advisories,
    )
    return TwinSyncReport(
        outcome=outcome,
        main_file=manifest.main_file,
        twin_path=str(target.twin_path),
        manifest_path=str(target.manifest_path),
        applied=applied,
        output_dir=out_dir,
        backup_dir=backup_dir,
        patch_file=patch_file,
        stale_files=plan.stale_files,
        block_outcomes=plan.block_outcomes,
        file_patches=plan.file_patches,
        verified_parse=plan.verified_parse,
        verified_commands=plan.verified_commands,
        verified_build=v_build,
        advisories=(*plan.advisories, *extra_advisories),
        error=plan.verification_error or build_err,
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
