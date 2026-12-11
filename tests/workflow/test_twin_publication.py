"""Verify that prose-twin writes preserve the inputs and the verified project."""

from __future__ import annotations

import json
import zipfile
from pathlib import Path
from unittest.mock import patch

from latexprep.build.build_result import BuildResult
from latexprep.core.errors import PreparationError, RequestError
from latexprep.core.file_safety import write_sibling_temporary
from latexprep.core.report import Outcome
from latexprep.workflow import TwinExportRequest, TwinSyncRequest, export_twin, sync_twin
from latexprep.workspace.publication_folders import exchange_files
from tests.support import ProjectTestCase, controlled_backends, fake_build_result


class TwinPublicationTests(ProjectTestCase):
    """Exercise inputs, outputs and recovery through the real workflow."""

    def setUp(self) -> None:
        super().setUp()
        self.project = self.write_project(
            {
                "main.tex": (
                    "\\documentclass{article}\n\\begin{document}\n"
                    "Original prose.\n\n\\input{methods}\n\\end{document}\n"
                ),
                "methods.tex": "First method.\n",
            }
        )
        self.main = self.project / "main.tex"
        self.methods = self.project / "methods.tex"
        exported = export_twin(TwinExportRequest(self.project))
        self.active = Path(exported.twin_path)
        self.manifest = Path(exported.manifest_path)
        self.edited = self.active.read_text().replace("Original", "Revised")

    def test_force_never_overwrites_the_input_archive(self) -> None:
        for option in ("output", "manifest", "patch"):
            with self.subTest(option=option):
                archive = self.root / f"{option}.zip"
                with zipfile.ZipFile(archive, "w") as bundle:
                    for source in (self.main, self.methods):
                        bundle.write(source, source.name)
                original = archive.read_bytes()
                twin = self.root / f"{option}.txt"
                if option == "patch":
                    export_twin(TwinExportRequest(archive, output=twin))
                    twin.write_text(self.edited)
                with self.assertRaises(RequestError):
                    if option == "patch":
                        sync_twin(
                            TwinSyncRequest(archive, twin_path=twin, patch_out=archive, force=True)
                        )
                    else:
                        export_twin(
                            TwinExportRequest(
                                archive,
                                output=archive if option == "output" else twin,
                                manifest_path=archive if option == "manifest" else None,
                                force=True,
                            )
                        )
                self.assertEqual(archive.read_bytes(), original)
                if option == "manifest":
                    self.assertFalse(twin.exists())

    def test_copy_contains_the_project_that_passed_build_verification(self) -> None:
        self.active.write_text(self.edited)
        observed: dict[str, bytes] = {}

        async def edit_during_build(
            tree: Path, main: str, work: Path, *_args: object, **_kwargs: object
        ) -> BuildResult:
            """Simulate an editor saving an included file during a successful check."""
            observed.update({name: (tree / name).read_bytes() for name in (main, "methods.tex")})
            self.methods.write_text("Another method.\n")
            return fake_build_result(work, main, dependencies=observed)

        output = self.root / "published"
        result = sync_twin(
            TwinSyncRequest(
                self.project,
                output_dir=output,
                verify_build=True,
                backends=controlled_backends(build=edit_during_build),
            )
        )
        self.assertEqual(result.outcome, Outcome.PASSED, result.error)
        self.assertTrue(result.verified_build)
        self.assertIn(b"Revised", observed["main.tex"])
        self.assertEqual(observed["methods.tex"], b"First method.\n")
        for name, data in observed.items():
            self.assertEqual((output / name).read_bytes(), data)
        self.assertEqual(self.methods.read_text(), "Another method.\n")

    def test_external_apply_preserves_a_divergent_active_twin(self) -> None:
        external = self.write("review.txt", self.edited)
        self.active.write_text(self.edited.replace("Revised", "Independent"))
        before = {path: path.read_bytes() for path in (self.active, self.main, self.manifest)}
        with self.assertRaisesRegex(PreparationError, "pending edits"):
            sync_twin(TwinSyncRequest(self.project, twin_path=external, apply=True, force=True))
        for path, data in before.items():
            self.assertEqual(path.read_bytes(), data)

    def test_external_apply_backs_up_the_active_twin_before_refresh(self) -> None:
        external = self.write("review.txt", self.edited)
        original = self.active.read_bytes()
        result = sync_twin(TwinSyncRequest(self.project, twin_path=external, apply=True))
        self.assertTrue(result.applied)
        assert result.backup_dir is not None
        self.assertEqual((Path(result.backup_dir) / self.active.name).read_bytes(), original)
        self.assertEqual(self.active.read_text(), self.edited)

    def test_unwritable_patch_path_prevents_applying_the_manuscript(self) -> None:
        self.active.write_text(self.edited)
        before = self.main.read_bytes(), self.manifest.read_bytes()
        invalid = self.write("file", "regular file") / "changes.patch"
        with self.assertRaises((PreparationError, OSError)):
            sync_twin(TwinSyncRequest(self.project, apply=True, patch_out=invalid))
        self.assertEqual((self.main.read_bytes(), self.manifest.read_bytes()), before)

    def test_copy_and_patch_must_be_disjoint_and_preserve_both_twins(self) -> None:
        external = self.write("review.txt", self.edited)
        output = self.root / "result"
        for dest in (
            output / "main.tex",
            output,
            self.active,
            self.manifest.parent / "active.json",
        ):
            with self.subTest(path=dest), self.assertRaises(RequestError):
                sync_twin(
                    TwinSyncRequest(
                        self.project,
                        twin_path=external,
                        output_dir=output,
                        patch_out=dest,
                        force=True,
                    )
                )
            self.assertFalse(output.exists())

    def test_refresh_failure_restores_all_replaced_files(self) -> None:
        external = self.write("review.txt", self.edited)
        patch_out = self.write("old.patch", "previous patch")
        before = {
            path: path.read_bytes() for path in (self.main, self.manifest, self.active, patch_out)
        }

        def fail_refresh(source: Path, target: Path) -> None:
            """Fail when a freshly generated active twin would replace the original."""
            if target == self.active:
                raise OSError("injected replacement failure")
            exchange_files(source, target)

        with (
            patch("latexprep.workflow._twin_writes.exchange_files", fail_refresh),
            self.assertRaisesRegex(OSError, "injected replacement failure"),
        ):
            sync_twin(
                TwinSyncRequest(
                    self.project, twin_path=external, apply=True, patch_out=patch_out, force=True
                )
            )
        for path, data in before.items():
            self.assertEqual(path.read_bytes(), data)
        self.assertEqual(list(self.root.rglob(".fledge-file-*")), [])

    def test_failed_pointer_update_restores_export_and_removes_new_file(self) -> None:
        pointer = self.manifest.parent / "active.json"
        original = {path: path.read_bytes() for path in (pointer, self.active, self.manifest)}
        self.main.write_text(self.main.read_text().replace("Original", "New"))
        other = self.project / "other.json"

        def fail_pointer(source: Path, target: Path) -> None:
            """Reject the last write of a multi-file export."""
            if target == pointer:
                raise OSError("injected pointer failure")
            exchange_files(source, target)

        with (
            patch("latexprep.workflow._twin_writes.exchange_files", fail_pointer),
            self.assertRaisesRegex(OSError, "injected pointer failure"),
        ):
            export_twin(TwinExportRequest(self.project, manifest_path=other, force=True))
        for path, data in original.items():
            self.assertEqual(path.read_bytes(), data)
        self.assertFalse(other.exists())
        self.assertEqual(list(self.root.rglob(".fledge-file-*")), [])

    def test_failed_copy_restores_prior_patch_or_removes_new_patch(self) -> None:
        self.active.write_text(self.edited)
        output = self.root / "result"
        previous = self.write("old.patch", "previous patch")
        for path in (previous, self.root / "new.patch"):
            with self.subTest(path=path):
                with patch("latexprep.workflow.twin.shutil.copytree", side_effect=OSError("copy")):
                    with self.assertRaisesRegex(OSError, "copy"):
                        sync_twin(
                            TwinSyncRequest(
                                self.project, output_dir=output, patch_out=path, force=True
                            )
                        )
                self.assertEqual(previous.read_text(), "previous patch")
                self.assertFalse((self.root / "new.patch").exists())
                self.assertFalse(output.exists())

    def test_failed_restore_reports_the_usable_backup(self) -> None:
        self.active.write_text(self.edited)
        original = self.main.read_bytes()

        def fail_restore(source: Path, target: Path) -> None:
            """Fail both manifest installation and source restore."""
            if target == self.manifest or (target == self.main and source.read_bytes() == original):
                raise OSError("injected disk failure")
            exchange_files(source, target)

        with (
            patch("latexprep.workflow._twin_writes.exchange_files", fail_restore),
            self.assertRaises(PreparationError) as err,
        ):
            sync_twin(TwinSyncRequest(self.project, apply=True))
        backup = next((self.manifest.parent / "backups").iterdir())
        self.assertIn(str(backup), str(err.exception))
        self.assertIn(str(self.main), str(err.exception))
        self.assertEqual((backup / "main.tex").read_bytes(), original)
        self.assertEqual(next(self.project.glob(".fledge-file-*.tmp")).read_bytes(), original)

    def test_concurrent_twin_save_blocks_an_in_place_commit(self) -> None:
        self.active.write_text(self.edited)
        before = self.main.read_bytes(), self.manifest.read_bytes()

        async def edit_during_build(
            tree: Path, main: str, work: Path, *_args: object, **_kwargs: object
        ) -> BuildResult:
            """Simulate a second author editing the twin during a build."""
            self.active.write_text("Newer edits.\n")
            return fake_build_result(work, main)

        with self.assertRaisesRegex(PreparationError, "changed on disk"):
            sync_twin(
                TwinSyncRequest(
                    self.project,
                    apply=True,
                    verify_build=True,
                    backends=controlled_backends(build=edit_during_build),
                )
            )
        self.assertEqual((self.main.read_bytes(), self.manifest.read_bytes()), before)
        self.assertEqual(self.active.read_text(), "Newer edits.\n")

    def test_patch_cannot_overwrite_the_auxiliary_input(self) -> None:
        aux = self.project / "main.aux"
        aux.write_text("\\newlabel{first}{{1}{1}}\n")
        export_twin(TwinExportRequest(self.project, force=True))
        before = aux.read_bytes()
        with self.assertRaises(RequestError):
            sync_twin(TwinSyncRequest(self.project, force=True, patch_out=aux))
        self.assertEqual(aux.read_bytes(), before)

    def test_external_manifest_cannot_redirect_the_active_twin_refresh(self) -> None:
        external = self.write("review.txt", self.edited)
        document = json.loads(self.manifest.read_text())
        independent = self.project / "independent.txt"
        original = self.active.read_bytes()
        independent.write_bytes(original)
        document["twin_path"] = independent.name
        different = self.write("alternate.json", json.dumps(document))
        result = sync_twin(
            TwinSyncRequest(self.project, twin_path=external, manifest_path=different, apply=True)
        )
        self.assertTrue(result.applied)
        self.assertEqual(independent.read_bytes(), original)
        self.assertEqual(self.active.read_bytes(), original)

    def test_save_while_staging_a_manifest_aborts_the_whole_apply(self) -> None:
        self.active.write_text(self.edited)
        original = self.main.read_bytes(), self.manifest.read_bytes()

        def save_include(path: Path, data: bytes, *, private: bool = False) -> Path:
            """Edit a read-only include after the manuscript replacement is staged."""
            if path == self.manifest:
                self.methods.write_text("Updated method.\n")
            return write_sibling_temporary(path, data, private=private)

        with (
            patch("latexprep.workflow._twin_writes.write_sibling_temporary", save_include),
            self.assertRaisesRegex(PreparationError, "changed on disk"),
        ):
            sync_twin(TwinSyncRequest(self.project, apply=True))
        self.assertEqual(self.methods.read_text(), "Updated method.\n")
        self.assertEqual((self.main.read_bytes(), self.manifest.read_bytes()), original)

    def test_save_at_the_instant_of_exchange_preserves_the_edit(self) -> None:
        self.active.write_text(self.edited)
        newer = self.write("save.tex", "A later save.\n")
        original = self.manifest.read_bytes()

        def save_before_exchange(source: Path, target: Path) -> None:
            """Race the last identity check by saving immediately before the swap."""
            if target == self.main and newer.exists():
                newer.replace(target)
            exchange_files(source, target)

        with (
            patch("latexprep.workflow._twin_writes.exchange_files", save_before_exchange),
            self.assertRaisesRegex(PreparationError, "changed on disk"),
        ):
            sync_twin(TwinSyncRequest(self.project, apply=True))
        self.assertEqual(self.main.read_text(), "A later save.\n")
        self.assertEqual(self.manifest.read_bytes(), original)
        self.assertEqual(list(self.root.rglob(".fledge-file-*")), [])

    def test_a_save_to_the_new_source_survives_rollback(self) -> None:
        self.active.write_text(self.edited)
        original = self.main.read_bytes()
        original_manifest = self.manifest.read_bytes()

        def save_after_install(source: Path, target: Path) -> None:
            """Save an independent edit after the manuscript was installed."""
            exchange_files(source, target)
            if target == self.main:
                target.write_text("Another save.\n")

        with (
            patch("latexprep.workflow._twin_writes.exchange_files", save_after_install),
            self.assertRaisesRegex(PreparationError, "Destination changed") as raised,
        ):
            sync_twin(TwinSyncRequest(self.project, apply=True))
        self.assertEqual(self.main.read_text(), "Another save.\n")
        self.assertEqual(self.manifest.read_bytes(), original_manifest)
        recovery = next(self.project.glob(".fledge-file-*"))
        self.assertEqual(recovery.read_bytes(), original)
        self.assertIn(str(recovery), str(raised.exception))

    def test_cleanup_error_distinguishes_a_committed_apply_from_a_rollback(self) -> None:
        self.active.write_text(self.edited)
        original = self.main.read_bytes()
        unlink = Path.unlink

        def fail_cleanup(path: Path, *, missing_ok: bool = False) -> None:
            """Keep the original source at its temporary path after the swap."""
            if path.parent == self.project and path.name.startswith(".fledge-file-"):
                raise OSError("cleanup error")
            unlink(path, missing_ok=missing_ok)

        with (
            patch.object(Path, "unlink", fail_cleanup),
            self.assertRaisesRegex(PreparationError, "outputs were committed") as raised,
        ):
            sync_twin(TwinSyncRequest(self.project, apply=True))
        self.assertIn("Revised prose.", self.main.read_text())
        recovery = next(self.project.glob(".fledge-file-*"))
        self.assertIn(str(recovery), str(raised.exception))
        self.assertIn(str(self.manifest.parent / "backups"), str(raised.exception))
        self.assertEqual(recovery.read_bytes(), original)

    def test_verified_apply_checks_nonprose_build_inputs(self) -> None:
        self.active.write_text(self.edited)
        original = self.main.read_bytes()
        figure = self.project / "figure.dat"
        figure.write_text("First version")

        async def edit_figure(
            tree: Path, main: str, work: Path, *_args: object, **_kwargs: object
        ) -> BuildResult:
            """Save a new input version while the first one is being verified."""
            self.assertEqual((tree / figure.name).read_text(), "First version")
            figure.write_text("Newer version")
            return fake_build_result(work, main, dependencies=[main, figure.name])

        with self.assertRaisesRegex(PreparationError, "changed on disk"):
            sync_twin(
                TwinSyncRequest(
                    self.project,
                    apply=True,
                    verify_build=True,
                    backends=controlled_backends(build=edit_figure),
                )
            )
        self.assertEqual(self.main.read_bytes(), original)
        self.assertEqual(figure.read_text(), "Newer version")

    def test_force_does_not_replace_unspecified_project_inputs(self) -> None:
        for name in ("references.bib", "other.tex", "fledge.toml"):
            with self.subTest(path=name):
                other = self.project / name
                other.write_text("Independent content")
                with self.assertRaises(RequestError):
                    sync_twin(TwinSyncRequest(self.project, force=True, patch_out=other))
                with self.assertRaises(RequestError):
                    export_twin(TwinExportRequest(self.project, output=other, force=True))
                self.assertEqual(other.read_text(), "Independent content")

    def test_unresolved_manifest_in_same_directory_does_not_deadlock_locks(self) -> None:
        import os

        manifest = self.project / "custom.fledge-twin.json"
        twin = self.project / "custom.twin.txt"
        export_twin(TwinExportRequest(self.project, output=twin, manifest_path=manifest))
        twin.write_text(twin.read_text().replace("Original", "Revised"))
        previous = Path.cwd()
        os.chdir(self.project)
        self.addCleanup(os.chdir, previous)
        result = sync_twin(
            TwinSyncRequest(
                self.project,
                twin_path=Path("custom.twin.txt"),
                manifest_path=Path("custom.fledge-twin.json"),
                apply=True,
                patch_out=Path("changes.patch"),
            )
        )
        self.assertTrue(result.applied)
        self.assertIn("Revised prose.", self.main.read_text())
        self.assertTrue((self.project / "changes.patch").is_file())

    def test_concurrent_symlink_or_directory_replacement_rolls_back_cleanly(self) -> None:
        self.active.write_text(self.edited)
        for kind in ("symlink", "dir"):
            with self.subTest(kind=kind):
                replacement = self.root / f"concurrent-{kind}"
                if kind == "symlink":
                    target_file = self.write(f"target-{kind}.txt", "outside")
                    replacement.symlink_to(target_file)
                else:
                    replacement.mkdir()
                    (replacement / "keep.txt").write_text("user dir")
                replaced = False

                def swap_in_nonregular(
                    source: Path, target: Path, *, incoming: Path = replacement
                ) -> None:
                    """Replace target with a symlink or directory right before exchange."""
                    nonlocal replaced
                    if target == self.main and not replaced:
                        replaced = True
                        target.unlink()
                        incoming.rename(target)
                    exchange_files(source, target)

                with (
                    patch("latexprep.workflow._twin_writes.exchange_files", swap_in_nonregular),
                    self.assertRaisesRegex(PreparationError, "changed on disk"),
                ):
                    sync_twin(TwinSyncRequest(self.project, apply=True))
                if kind == "symlink":
                    self.assertTrue(self.main.is_symlink())
                    self.main.unlink()
                else:
                    self.assertTrue(self.main.is_dir())
                    self.assertEqual((self.main / "keep.txt").read_text(), "user dir")
                    (self.main / "keep.txt").unlink()
                    self.main.rmdir()
                self.assertEqual(list(self.project.glob(".fledge-file-*")), [])
                # Restore original main.tex for the next subtest.
                self.main.write_text(
                    "\\documentclass{article}\n\\begin{document}\n"
                    "Original prose.\n\n\\input{methods}\n\\end{document}\n"
                )
                exported = export_twin(TwinExportRequest(self.project, force=True))
                self.active = Path(exported.twin_path)
                self.manifest = Path(exported.manifest_path)
                self.active.write_text(self.edited)

    def test_export_rejects_directory_or_file_ancestor_and_missing_twin_errors_cleanly(
        self,
    ) -> None:
        existing_dir = self.root / "adir"
        existing_dir.mkdir()
        regular_parent = self.write("notadir", "x")
        for bad in (existing_dir, regular_parent / "sub" / "out.txt"):
            with self.subTest(bad=bad), self.assertRaises(RequestError):
                export_twin(TwinExportRequest(self.project, output=bad, force=True))
        self.active.unlink()
        with self.assertRaisesRegex(PreparationError, "Could not read twin file"):
            sync_twin(TwinSyncRequest(self.project))

    def test_zip_external_aux_is_protected_and_custom_in_project_twin_is_stripped(self) -> None:
        archive = self.root / "paper.zip"
        with zipfile.ZipFile(archive, "w") as bundle:
            for source in (self.main, self.methods):
                bundle.write(source, source.name)
        aux = self.write("external.aux", "\\newlabel{a}{{1}{1}}\n")
        with self.assertRaises(RequestError):
            export_twin(TwinExportRequest(archive, output=aux, aux_path=aux, force=True))
        self.assertEqual(aux.read_text(), "\\newlabel{a}{{1}{1}}\n")

        custom = self.project / "review.txt"
        export_twin(TwinExportRequest(self.project, output=custom, force=True))
        custom.write_text(custom.read_text().replace("Original", "Revised"))
        out = self.root / "copy-out"
        sync_twin(TwinSyncRequest(self.project, twin_path=custom, output_dir=out))
        self.assertFalse((out / "review.txt").exists())
        self.assertIn("Revised prose.", (out / "main.tex").read_text())
