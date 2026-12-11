r"""Workflow tests for fledge twin export, status, sync, backups, cleanup and real paper."""

from __future__ import annotations

import stat
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from latexprep.core.errors import PreparationError, RequestError
from latexprep.core.findings import Finding
from latexprep.core.options.workflow_options import DocumentOptions, WorkflowOptions
from latexprep.core.report import Outcome
from latexprep.core.settings import Settings
from latexprep.core.twin_model import TWIN_SIDECAR_DIR, TwinExportOptions
from latexprep.transforms.project_cleanup import cleanup_reason, plan_cleanup
from latexprep.workflow import (
    TwinExportRequest,
    TwinStatusRequest,
    TwinSyncRequest,
    export_twin,
    sync_twin,
    twin_status,
)
from tests.support import ProjectTestCase, controlled_backends


class TwinWorkflowTests(ProjectTestCase):
    r"""End-to-end lifecycle tests for twin export, status, sync, backups and build gating."""

    def _sample_project(self, name: str = "paper") -> Path:
        return self.write_project(
            {
                "main.tex": (
                    "\\documentclass{article}\n"
                    "\\begin{document}\n"
                    "\\section{Introduction}\\label{sec:intro}\n\n"
                    "This study evaluates our \\emph{prototype} system~\\cite{ref1} "
                    "in Section~\\ref{sec:intro}.\n\n"
                    "Second plain paragraph for multi-round testing.\n"
                    "\\bibliographystyle{plain}\n"
                    "\\bibliography{refs}\n"
                    "\\end{document}\n"
                ),
                "refs.bib": (
                    "@article{ref1, author={Ada Lovelace}, title={Prototype Study}, "
                    "journal={ICSA}, year={2025}}\n"
                ),
                "main.aux": (
                    r"\newlabel{sec:intro}{{1}{1}{Introduction}{section.1}{}}" + "\n"
                    r"\bibcite{ref1}{1}" + "\n"
                ),
            },
            name,
        )

    def test_export_status_and_multi_round_apply_with_backups_and_refresh(self) -> None:
        project = self._sample_project()
        exp = export_twin(TwinExportRequest(source=project, options=TwinExportOptions()))
        self.assertEqual(exp.outcome, Outcome.PASSED)
        twin_file = project / "main.twin.txt"
        self.assertTrue(twin_file.is_file())
        self.assertTrue((project / TWIN_SIDECAR_DIR / "active.json").is_file())

        # Re-export without --force refuses to overwrite
        with self.assertRaisesRegex(RequestError, "already exists"):
            export_twin(TwinExportRequest(source=project, options=TwinExportOptions()))

        # Status on clean twin
        st_clean = twin_status(TwinStatusRequest(source=project))
        self.assertEqual(st_clean.outcome, Outcome.PASSED)
        self.assertFalse(st_clean.twin_modified)
        self.assertEqual(st_clean.changed_blocks, 0)

        # Round 1 overwrite-in-place edit (Cmd+S workflow)
        text = twin_file.read_text(encoding="utf-8")
        twin_file.write_text(text.replace("evaluates", "assesses"), encoding="utf-8")

        st_mod = twin_status(TwinStatusRequest(source=project))
        self.assertTrue(st_mod.twin_modified)
        self.assertEqual(st_mod.changed_blocks, 1)

        # Read-only sync leaves main.tex untouched and writes --patch-out
        patch_file = self.root / "round1.patch"
        dry = sync_twin(TwinSyncRequest(source=project, patch_out=patch_file))
        self.assertEqual(dry.outcome, Outcome.PASSED)
        self.assertFalse(dry.applied)
        self.assertTrue(patch_file.is_file())
        self.assertIn("evaluates", (project / "main.tex").read_text(encoding="utf-8"))

        # --apply writes atomically, saves backup and refreshes active manifest
        applied1 = sync_twin(TwinSyncRequest(source=project, apply=True))
        self.assertEqual(applied1.outcome, Outcome.PASSED)
        self.assertTrue(applied1.applied)
        self.assertIsNotNone(applied1.backup_dir)
        assert applied1.backup_dir is not None
        self.assertTrue((Path(applied1.backup_dir) / "main.tex").is_file())
        self.assertIn("assesses", (project / "main.tex").read_text(encoding="utf-8"))

        # Round 2 overwrite-in-place edit works immediately without re-exporting!
        text2 = twin_file.read_text(encoding="utf-8")
        twin_file.write_text(text2.replace("multi-round", "repeated"), encoding="utf-8")
        applied2 = sync_twin(TwinSyncRequest(source=project, apply=True))
        self.assertEqual(applied2.outcome, Outcome.PASSED)
        self.assertTrue(applied2.applied)
        final_tex = (project / "main.tex").read_text(encoding="utf-8")
        self.assertIn("assesses", final_tex)
        self.assertIn("repeated", final_tex)
        self.assertIn(r"\cite{ref1}", final_tex)

    def test_copy_only_output_dir_and_zip_input_guards(self) -> None:
        project = self._sample_project()
        export_twin(TwinExportRequest(source=project, options=TwinExportOptions()))
        twin_file = project / "main.twin.txt"
        twin_file.write_text(
            twin_file.read_text(encoding="utf-8").replace("evaluates", "tests"),
            encoding="utf-8",
        )

        # Output inside project is refused
        with self.assertRaisesRegex(RequestError, "outside"):
            sync_twin(TwinSyncRequest(source=project, output_dir=project / "nested_out"))

        out_dir = self.root / "patched_copy"
        res = sync_twin(TwinSyncRequest(source=project, output_dir=out_dir))
        self.assertEqual(res.outcome, Outcome.PASSED)
        self.assertFalse(res.applied)
        self.assertEqual(res.output_dir, str(out_dir))
        self.assertIn("tests", (out_dir / "main.tex").read_text(encoding="utf-8"))
        # Original stays untouched
        self.assertIn("evaluates", (project / "main.tex").read_text(encoding="utf-8"))

        # Re-writing without --force refuses
        with self.assertRaises(RequestError):
            sync_twin(TwinSyncRequest(source=project, output_dir=out_dir))

        # With --force replaces owned output dir
        res2 = sync_twin(TwinSyncRequest(source=project, output_dir=out_dir, force=True))
        self.assertEqual(res2.outcome, Outcome.PASSED)

        # Exporting from a ZIP requires explicit --output and --manifest, and refuses --apply
        zip_path = self.root / "paper.zip"
        with zipfile.ZipFile(zip_path, "w") as zf:
            zf.write(project / "main.tex", "main.tex")
        zip_twin = self.root / "zip.twin.txt"
        zip_manifest = self.root / "zip.fledge-twin.json"
        zexp = export_twin(
            TwinExportRequest(
                source=zip_path,
                options=TwinExportOptions(),
                output=zip_twin,
                manifest_path=zip_manifest,
            )
        )
        self.assertEqual(zexp.outcome, Outcome.PASSED)
        with self.assertRaisesRegex(RequestError, "ZIP"):
            sync_twin(
                TwinSyncRequest(
                    source=zip_path,
                    twin_path=zip_twin,
                    manifest_path=zip_manifest,
                    apply=True,
                )
            )

    def test_verify_build_passes_and_blocks_on_controlled_backends(self) -> None:
        project = self._sample_project()
        export_twin(TwinExportRequest(source=project, options=TwinExportOptions()))
        twin_file = project / "main.twin.txt"
        twin_file.write_text(
            twin_file.read_text(encoding="utf-8").replace("evaluates", "verifies"),
            encoding="utf-8",
        )

        # Blocked build/inspection refuses to mutate source
        blocker = Finding("pdf.page_count", "Simulated blocking finding", severity="error")
        blocked = sync_twin(
            TwinSyncRequest(
                source=project,
                apply=True,
                verify_build=True,
                backends=controlled_backends(inspect_pdf=[blocker]),
            )
        )
        self.assertEqual(blocked.outcome, Outcome.BLOCKED)
        self.assertFalse(blocked.applied)
        self.assertFalse(blocked.verified_build)
        self.assertIn("evaluates", (project / "main.tex").read_text(encoding="utf-8"))

        # Passing build commits edits
        passed = sync_twin(
            TwinSyncRequest(
                source=project,
                apply=True,
                verify_build=True,
                backends=controlled_backends(),
            )
        )
        self.assertEqual(passed.outcome, Outcome.PASSED)
        self.assertTrue(passed.applied)
        self.assertTrue(passed.verified_build)
        self.assertIn("verifies", (project / "main.tex").read_text(encoding="utf-8"))

    def test_stale_source_and_skip_conflicts_behavior(self) -> None:
        project = self._sample_project()
        export_twin(TwinExportRequest(source=project, options=TwinExportOptions()))
        twin_file = project / "main.twin.txt"
        orig_twin = twin_file.read_text(encoding="utf-8")

        # Introduce one clean edit (block 3) and one Tier-4 conflict (drop citation in block 2)
        edited = orig_twin.replace("[1]", "").replace("multi-round", "partial")
        twin_file.write_text(edited, encoding="utf-8")

        blocked = sync_twin(TwinSyncRequest(source=project, apply=True))
        self.assertEqual(blocked.outcome, Outcome.BLOCKED)
        self.assertFalse(blocked.applied)

        partial = sync_twin(TwinSyncRequest(source=project, apply=True, skip_conflicts=True))
        self.assertEqual(partial.outcome, Outcome.PASSED_WITH_ADVISORIES)
        self.assertTrue(partial.applied)
        content = (project / "main.tex").read_text(encoding="utf-8")
        self.assertIn("partial", content)
        self.assertIn(r"\cite{ref1}", content)

        # Stale source file blocks sync
        (project / "main.tex").write_text(content + "% external edit\n", encoding="utf-8")
        stale = sync_twin(TwinSyncRequest(source=project))
        self.assertEqual(stale.outcome, Outcome.BLOCKED)
        self.assertEqual(stale.stale_files, ("main.tex",))

    def test_project_cleanup_excludes_twin_and_sidecar_files_unless_observed(self) -> None:
        self.assertIsNotNone(cleanup_reason(".fledge-twin"))
        self.assertIsNotNone(cleanup_reason(".fledge-twin/active.json"))
        self.assertIsNotNone(cleanup_reason("main.twin.txt"))
        self.assertIsNotNone(cleanup_reason("paper.twin.md"))
        self.assertIsNotNone(cleanup_reason("custom.fledge-twin.json"))

        project = self._sample_project()
        export_twin(TwinExportRequest(source=project, options=TwinExportOptions()))
        changes = plan_cleanup(project, {"main.tex"})
        paths = {c.path for c in changes}
        self.assertIn("main.twin.txt", paths)
        self.assertTrue(any(p.startswith(".fledge-twin") for p in paths))

    def test_missing_active_twin_raises_preparation_error(self) -> None:
        project = self._sample_project()
        with self.assertRaises(PreparationError):
            twin_status(TwinStatusRequest(source=project))

    def test_crlf_bom_preservation_and_status_edge_states_and_patch_force(self) -> None:
        raw_tex = (
            "\ufeff\\documentclass{article}\r\n"
            "\\begin{document}\r\n"
            "First crlf paragraph.\r\n"
            "\\end{document}\r\n"
        ).encode()
        project = self.write_project({"main.tex": raw_tex}, "crlf_paper")
        exp = export_twin(
            TwinExportRequest(
                source=project,
                options=TwinExportOptions(format="md"),
                use_aux=False,
            )
        )
        self.assertEqual(exp.outcome, Outcome.PASSED)
        twin_file = project / "main.twin.md"
        twin_file.write_text("Updated crlf paragraph.\n", encoding="utf-8")

        # --patch-out overwrite guard without and with --force
        patch_path = self.root / "out.patch"
        sync_twin(TwinSyncRequest(source=project, patch_out=patch_path))
        with self.assertRaisesRegex(RequestError, "already exists"):
            sync_twin(TwinSyncRequest(source=project, patch_out=patch_path))
        sync_twin(TwinSyncRequest(source=project, patch_out=patch_path, force=True))

        # Apply preserves UTF-8 BOM and CRLF line endings
        applied = sync_twin(TwinSyncRequest(source=project, apply=True))
        self.assertEqual(applied.outcome, Outcome.PASSED)
        written_bytes = (project / "main.tex").read_bytes()
        self.assertTrue(written_bytes.startswith(b"\xef\xbb\xbf"))
        self.assertIn(b"Updated crlf paragraph.\r\n", written_bytes)

        # Status when twin file is deleted reports error and twin_exists=False
        twin_file.unlink()
        st_missing = twin_status(TwinStatusRequest(source=project))
        self.assertEqual(st_missing.outcome, Outcome.ERROR)
        self.assertFalse(st_missing.twin_exists)

        # Status when source is modified externally reports stale_files
        twin_file.write_text("Updated crlf paragraph.\n", encoding="utf-8")
        (project / "main.tex").write_bytes(written_bytes + b"% touched\r\n")
        st_stale = twin_status(TwinStatusRequest(source=project))
        self.assertEqual(st_stale.outcome, Outcome.BLOCKED)
        self.assertEqual(st_stale.stale_files, ("main.tex",))

    def test_external_twin_sibling_manifest_and_corrupt_active_pointer(self) -> None:
        with self.assertRaisesRegex(RequestError, "does not exist"):
            export_twin(
                TwinExportRequest(source=self.root / "no-such-dir", options=TwinExportOptions())
            )

        project = self._sample_project()
        ext_twin = self.root / "outside.twin.txt"
        exp = export_twin(
            TwinExportRequest(source=project, options=TwinExportOptions(), output=ext_twin)
        )
        self.assertEqual(exp.outcome, Outcome.PASSED)
        sibling_manifest = self.root / ".outside.twin.txt.fledge-twin.json"
        self.assertTrue(sibling_manifest.is_file())

        # Corrupt active.json so discovery must fall back to sibling manifest via --twin
        active = project / TWIN_SIDECAR_DIR / "active.json"
        active.parent.mkdir(parents=True, exist_ok=True)
        active.write_text("{corrupt json", encoding="utf-8")
        ext_twin.write_text(
            ext_twin.read_text(encoding="utf-8").replace("evaluates", "checks"),
            encoding="utf-8",
        )
        synced = sync_twin(TwinSyncRequest(source=project, twin_path=ext_twin, apply=True))
        self.assertEqual(synced.outcome, Outcome.PASSED)
        self.assertTrue(synced.applied)
        self.assertIn("checks", (project / "main.tex").read_text(encoding="utf-8"))

        # Active pointer containing a JSON list instead of dict is ignored safely
        active.write_text("[]", encoding="utf-8")
        with self.assertRaisesRegex(RequestError, "No twin manifest"):
            twin_status(TwinStatusRequest(source=project))

    def test_portable_multifile_manuscript_two_round_save_and_post_apply_reexport(self) -> None:
        project = self.write_project(
            {
                "main.tex": (
                    "\\documentclass{article}\n"
                    "\\newcommand{\\sys}{NEMI}\n"
                    "\\input{defs}\n"
                    "\\begin{document}\n"
                    "\\title{Portable Multi-File Evaluation}\n"
                    "\\section{Introduction}\\label{sec:intro}\n\n"
                    "Our \\sys prototype evolves continuously across versions~\\cite{ref1}.\n\n"
                    "\\input{sections/eval}\n"
                    "\\bibliographystyle{plain}\n"
                    "\\bibliography{refs}\n"
                    "\\end{document}\n"
                ),
                "defs.tex": "\\newcommand{\\helper}{H}\n",
                "sections/eval.tex": (
                    "\\section{Evaluation}\\label{sec:eval}\n\n"
                    "Upfront layout rules in Table~\\ref{tab:res} raised compatibility from "
                    "\\texttt{v1} to \\texttt{v2} (repeating \\texttt{v1} and \\texttt{v2}) "
                    "to 100\\% across all models.\n\n"
                    "\\begin{table}\\caption{Summary metrics.}\\label{tab:res}\\end{table}\n"
                ),
                "refs.bib": ("@article{ref1, author={Ada Lovelace}, title={Eval}, year={2025}}\n"),
                "main.aux": (
                    r"\newlabel{sec:intro}{{I}{1}{Intro}{section.1}{}}" + "\n"
                    r"\newlabel{sec:eval}{{II}{2}{Eval}{section.2}{}}" + "\n"
                    r"\newlabel{tab:res}{{I}{2}{Metrics}{table.1}{}}" + "\n"
                    r"\bibcite{ref1}{1}" + "\n"
                ),
            },
            "portable_paper",
        )
        exp = export_twin(TwinExportRequest(source=project, options=TwinExportOptions()))
        self.assertEqual(exp.outcome, Outcome.PASSED)
        self.assertIn("defs.tex", exp.source_files)
        twin_file = project / "main.twin.txt"
        twin_text = twin_file.read_text(encoding="utf-8")
        self.assertNotIn("\\", twin_text)
        self.assertIn("Table I", twin_text)

        edited = twin_text.replace("evolves continuously", "evolves ~5% faster", 1)
        edited = edited.replace(
            "Upfront layout rules in Table I raised compatibility from v1 to v2 "
            "(repeating v1 and v2) to 100% across all models.",
            "Across all models, upfront layout rules in Table I raised compatibility "
            "from v1 to v2 (repeating v1 and v2) to 100%.",
            1,
        )
        twin_file.write_text(edited, encoding="utf-8")

        eval_before = (project / "sections/eval.tex").read_bytes()
        st = twin_status(TwinStatusRequest(source=project))
        self.assertEqual(st.outcome, Outcome.PASSED)
        self.assertEqual((project / "sections/eval.tex").read_bytes(), eval_before)

        res1 = sync_twin(TwinSyncRequest(source=project, apply=True))
        self.assertEqual(res1.outcome, Outcome.PASSED, res1.error)
        self.assertTrue(res1.applied)
        self.assertIn(r"\textasciitilde{}5\%", (project / "main.tex").read_text(encoding="utf-8"))

        st_after = twin_status(TwinStatusRequest(source=project))
        self.assertEqual(st_after.outcome, Outcome.PASSED)
        self.assertEqual(st_after.changed_blocks, 0)

        twin_file.write_text(
            twin_file.read_text(encoding="utf-8").replace("evolves ~5% faster", "evolves steadily"),
            encoding="utf-8",
        )
        res2 = sync_twin(TwinSyncRequest(source=project, apply=True))
        self.assertEqual(res2.outcome, Outcome.PASSED, res2.error)
        reexp = export_twin(
            TwinExportRequest(source=project, options=TwinExportOptions(), force=True)
        )
        self.assertEqual(reexp.outcome, Outcome.PASSED)

    def test_security_symlinks_aliasing_permissions_rollback_and_external_pointer(self) -> None:
        project = self._sample_project()
        secret = self.write("secret.txt", "TOP SECRET\n")
        sym_src = self.root / "sym_paper"
        sym_src.symlink_to(project)
        with self.assertRaisesRegex(RequestError, "symbolic link"):
            export_twin(TwinExportRequest(source=sym_src))

        sym_out = self.root / "sym.twin.txt"
        sym_out.symlink_to(secret)
        with self.assertRaisesRegex(RequestError, "symbolic link"):
            export_twin(TwinExportRequest(source=project, output=sym_out, force=True))
        with self.assertRaisesRegex(RequestError, "manuscript source file"):
            export_twin(
                TwinExportRequest(source=project, manifest_path=project / "main.tex", force=True)
            )
        with self.assertRaisesRegex(RequestError, "must be distinct"):
            same = self.root / "same.txt"
            export_twin(TwinExportRequest(source=project, output=same, manifest_path=same))
        existing_m = self.write("existing.json", "{}")
        with self.assertRaisesRegex(RequestError, "Manifest file already exists"):
            export_twin(
                TwinExportRequest(
                    source=project,
                    output=self.root / "fresh.twin.txt",
                    manifest_path=existing_m,
                )
            )

        sidecar = project / TWIN_SIDECAR_DIR
        sidecar.mkdir()
        (sidecar / "active.json").write_text(
            '{"twin_path": "../secret.txt", "manifest": "../existing.json", '
            '"main_file": "main.tex"}',
            encoding="utf-8",
        )
        with self.assertRaisesRegex(RequestError, "No twin manifest"):
            twin_status(TwinStatusRequest(source=project))

        (project / "leak.txt").symlink_to(secret)
        export_twin(TwinExportRequest(source=project, force=True))
        (project / "main.tex").chmod(0o600)
        twin_file = project / "main.twin.txt"
        twin_file.write_text(
            twin_file.read_text(encoding="utf-8").replace("evaluates", "inspects"),
            encoding="utf-8",
        )
        with self.assertRaises(PreparationError):
            sync_twin(TwinSyncRequest(source=project, output_dir=self.root / "leaked_copy"))
        (project / "leak.txt").unlink()

        with self.assertRaisesRegex(RequestError, "input or twin file"):
            sync_twin(TwinSyncRequest(source=project, patch_out=project / "main.tex", force=True))

        res_apply = sync_twin(TwinSyncRequest(source=project, apply=True))
        self.assertTrue(res_apply.applied)
        self.assertEqual(stat.S_IMODE((project / "main.tex").stat().st_mode), 0o600)
        assert res_apply.backup_dir is not None
        self.assertEqual(
            stat.S_IMODE((Path(res_apply.backup_dir) / "main.tex").stat().st_mode), 0o600
        )

        before_fail = (project / "main.tex").read_bytes()
        twin_file.write_text(
            twin_file.read_text(encoding="utf-8").replace("inspects", "triggers"),
            encoding="utf-8",
        )
        with patch("latexprep.workflow.twin.build_twin_export", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                sync_twin(TwinSyncRequest(source=project, apply=True))
        self.assertEqual((project / "main.tex").read_bytes(), before_fail)

    def test_multidoc_main_binding_subdir_twins_external_apply_and_gate_consistency(self) -> None:
        project = self.write_project(
            {
                "a.tex": (
                    "\\documentclass{article}\n\\begin{document}\nDoc A prose.\n\\end{document}\n"
                ),
                "b.tex": (
                    "\\documentclass{article}\n\\begin{document}\nDoc B prose.\n\\end{document}\n"
                ),
            },
            "multidoc",
        )
        exp_a = export_twin(TwinExportRequest(source=project, main="a.tex"))
        export_twin(TwinExportRequest(source=project, main="b.tex"))
        (project / "a.twin.txt").write_text("Doc A updated.\n", encoding="utf-8")
        res_a = sync_twin(TwinSyncRequest(source=project / "a.tex", apply=True))
        self.assertEqual(res_a.main_file, "a.tex")
        self.assertIn("Doc A updated.", (project / "a.tex").read_text(encoding="utf-8"))
        self.assertIn("Doc B prose.", (project / "b.tex").read_text(encoding="utf-8"))

        st_a = twin_status(
            TwinStatusRequest(source=project, manifest_path=Path(exp_a.manifest_path))
        )
        self.assertEqual(st_a.main_file, "a.tex")
        self.assertEqual(st_a.changed_blocks, 0)

        exp_en = export_twin(
            TwinExportRequest(source=project, main="a.tex", output=project / "en" / "review.txt")
        )
        exp_de = export_twin(
            TwinExportRequest(source=project, main="b.tex", output=project / "de" / "review.txt")
        )
        self.assertNotEqual(exp_en.manifest_path, exp_de.manifest_path)

        export_twin(TwinExportRequest(source=project, main="a.tex", force=True))
        ext_download = self.write("downloaded.txt", "Doc A from external download.\n")
        res_ext = sync_twin(
            TwinSyncRequest(source=project, main="a.tex", twin_path=ext_download, apply=True)
        )
        self.assertTrue(res_ext.applied)
        st_follow = twin_status(TwinStatusRequest(source=project, main="a.tex"))
        self.assertEqual(st_follow.changed_blocks, 0)

        multi_settings = Settings(
            workflow=WorkflowOptions(
                documents=(
                    DocumentOptions(name="a", main="a.tex"),
                    DocumentOptions(name="b", main="b.tex"),
                )
            )
        )
        blocker = Finding("pdf.page_count", "Simulated fail", severity="error")
        patch_blocked = self.root / "blocked.patch"
        res_v = sync_twin(
            TwinSyncRequest(
                source=project,
                main="a.tex",
                output_dir=self.root / "unchanged_copy",
                patch_out=patch_blocked,
                verify_build=True,
                settings=multi_settings,
                backends=controlled_backends(inspect_pdf=[blocker]),
            )
        )
        self.assertEqual(res_v.outcome, Outcome.BLOCKED)
        self.assertFalse(res_v.verified_build)
        self.assertIn("pdf.page_count", res_v.error or "")
        self.assertFalse(patch_blocked.exists())

        project_c = self._sample_project("paper_conflict")
        export_twin(TwinExportRequest(source=project_c))
        t_c = project_c / "main.twin.txt"
        t_c.write_text(t_c.read_text(encoding="utf-8").replace("[1]", ""), encoding="utf-8")
        ro_skip = sync_twin(TwinSyncRequest(source=project_c, skip_conflicts=True))
        self.assertEqual(ro_skip.outcome, Outcome.PASSED_WITH_ADVISORIES)

        ext_aux = self.write(
            "build_main.aux",
            r"\newlabel{sec:intro}{{IX}{42}{Intro}{section.9}{}}" + "\n"
            r"\bibcite{ref1}{99}" + "\n",
        )
        project_aux = self._sample_project("paper_aux")
        (project_aux / "main.aux").unlink()
        export_twin(TwinExportRequest(source=project_aux, aux_path=ext_aux))
        t_aux = project_aux / "main.twin.txt"
        self.assertIn("[99]", t_aux.read_text(encoding="utf-8"))
        t_aux.write_text(
            t_aux.read_text(encoding="utf-8").replace("evaluates", "benchmarks"),
            encoding="utf-8",
        )
        r_aux = sync_twin(TwinSyncRequest(source=project_aux, apply=True))
        self.assertEqual(r_aux.outcome, Outcome.PASSED)
        st_aux = twin_status(TwinStatusRequest(source=project_aux))
        self.assertEqual(st_aux.outcome, Outcome.PASSED)
        self.assertEqual(st_aux.changed_blocks, 0)

    def test_paths_edge_cases_zip_status_toctou_and_error_outcomes(self) -> None:
        # 1. Symlinked .fledge-twin directory and file-instead-of-dir are rejected
        proj_link = self._sample_project("paper_link")
        outside_dir = self.root / "outside_sidecar"
        outside_dir.mkdir()
        (proj_link / TWIN_SIDECAR_DIR).symlink_to(outside_dir)
        with self.assertRaisesRegex(PreparationError, "symlinked directory"):
            export_twin(TwinExportRequest(source=proj_link))
        (proj_link / TWIN_SIDECAR_DIR).unlink()
        (proj_link / TWIN_SIDECAR_DIR).write_text("not a dir", encoding="utf-8")
        with self.assertRaisesRegex(PreparationError, "Expected a directory"):
            export_twin(TwinExportRequest(source=proj_link))
        (proj_link / TWIN_SIDECAR_DIR).unlink()

        # 2. Symlinked parent dir when passing a .tex file directly is rejected
        sym_parent = self.root / "sym_parent"
        sym_parent.symlink_to(proj_link)
        with self.assertRaisesRegex(RequestError, "symbolic link"):
            export_twin(TwinExportRequest(source=sym_parent / "main.tex"))

        # 3. Output path colliding with active.json pointer is rejected
        with self.assertRaisesRegex(RequestError, "active twin pointer"):
            export_twin(
                TwinExportRequest(
                    source=proj_link,
                    output=proj_link / TWIN_SIDECAR_DIR / "active.json",
                )
            )

        # 4. Symlinked --twin / --manifest, missing manifest, --main mismatch, external twin guard
        exp = export_twin(TwinExportRequest(source=proj_link))
        sym_twin = self.root / "sym_twin.txt"
        sym_twin.symlink_to(Path(exp.twin_path))
        with self.assertRaisesRegex(RequestError, "symbolic link"):
            twin_status(TwinStatusRequest(source=proj_link, twin_path=sym_twin))
        sym_m = self.root / "sym_m.json"
        sym_m.symlink_to(Path(exp.manifest_path))
        with self.assertRaisesRegex(RequestError, "symbolic link"):
            twin_status(TwinStatusRequest(source=proj_link, manifest_path=sym_m))
        with self.assertRaisesRegex(RequestError, "does not exist"):
            twin_status(TwinStatusRequest(source=proj_link, manifest_path=self.root / "nope.json"))
        with self.assertRaisesRegex(RequestError, "No twin manifest found for requested main"):
            twin_status(TwinStatusRequest(source=proj_link, main="other.tex"))
        with self.assertRaisesRegex(RequestError, "not requested main"):
            twin_status(
                TwinStatusRequest(
                    source=proj_link,
                    main="other.tex",
                    manifest_path=Path(exp.manifest_path),
                )
            )
        ext_twin = self.root / "ext_out.twin.txt"
        ext_exp = export_twin(TwinExportRequest(source=proj_link, output=ext_twin))
        with self.assertRaisesRegex(RequestError, "lies outside the project root"):
            twin_status(
                TwinStatusRequest(source=proj_link, manifest_path=Path(ext_exp.manifest_path))
            )

        # 5. Subdir twin matched via explicit --twin finds its sidecar manifest
        sub_exp = export_twin(
            TwinExportRequest(source=proj_link, output=proj_link / "sub" / "draft.txt")
        )
        st_sub = twin_status(TwinStatusRequest(source=proj_link, twin_path=Path(sub_exp.twin_path)))
        self.assertEqual(st_sub.manifest_path, sub_exp.manifest_path)

    def test_zip_status_sync_external_skip_toctou_and_error_outcomes(self) -> None:
        import zipfile

        proj_link = self._sample_project("paper_zip_src")
        # 6. ZIP archive twin_status + sync_twin with --output and --patch-out (plus no-clobber)
        zip_path = self.root / "paper.zip"
        with zipfile.ZipFile(zip_path, "w") as zf:
            zf.write(proj_link / "main.tex", arcname="main.tex")
            zf.write(proj_link / "main.aux", arcname="main.aux")
        z_twin = self.root / "zip_edit.twin.txt"
        z_exp = export_twin(TwinExportRequest(source=zip_path, output=z_twin))
        z_st = twin_status(
            TwinStatusRequest(
                source=zip_path,
                twin_path=z_twin,
                manifest_path=Path(z_exp.manifest_path),
            )
        )
        self.assertEqual(z_st.outcome, Outcome.PASSED)
        z_twin.write_text(
            z_twin.read_text(encoding="utf-8").replace("evaluates", "measures"),
            encoding="utf-8",
        )
        z_patch = self.root / "zip.patch"
        z_out = self.root / "zip_patched_copy"
        z_sync = sync_twin(
            TwinSyncRequest(
                source=zip_path,
                twin_path=z_twin,
                manifest_path=Path(z_exp.manifest_path),
                output_dir=z_out,
                patch_out=z_patch,
            )
        )
        self.assertEqual(z_sync.outcome, Outcome.PASSED)
        self.assertTrue(z_patch.is_file())
        self.assertIn("measures", (z_out / "main.tex").read_text(encoding="utf-8"))
        with self.assertRaisesRegex(RequestError, "Patch output file already exists"):
            sync_twin(
                TwinSyncRequest(
                    source=zip_path,
                    twin_path=z_twin,
                    manifest_path=Path(z_exp.manifest_path),
                    patch_out=z_patch,
                )
            )

        # 7. External --twin apply with --skip-conflicts emits advisory without overwriting active
        proj_ext = self._sample_project("paper_ext_skip")
        export_twin(TwinExportRequest(source=proj_ext))
        active_twin = proj_ext / "main.twin.txt"
        orig_active = active_twin.read_text(encoding="utf-8")
        ext_copy = self.write(
            "ext_conflict.txt",
            orig_active.replace("Introduction", "Overview").replace("[1]", ""),
        )
        res_ext_skip = sync_twin(
            TwinSyncRequest(
                source=proj_ext,
                twin_path=ext_copy,
                apply=True,
                skip_conflicts=True,
            )
        )
        self.assertTrue(res_ext_skip.applied)
        self.assertEqual(res_ext_skip.outcome, Outcome.PASSED_WITH_ADVISORIES)
        self.assertTrue(any("not overwritten" in a for a in res_ext_skip.advisories))
        self.assertEqual(active_twin.read_text(encoding="utf-8"), orig_active)
        # Reusing the untouched active file must never reverse the external edits.
        next_sync = sync_twin(TwinSyncRequest(source=proj_ext, apply=True))
        self.assertEqual(next_sync.outcome, Outcome.BLOCKED)
        self.assertFalse(next_sync.applied)
        self.assertIn("Overview", (proj_ext / "main.tex").read_text())

        # 8. TOCTOU source identity change during apply aborts before writing
        proj_toctou = self._sample_project("paper_toctou")
        export_twin(TwinExportRequest(source=proj_toctou))
        t_toctou = proj_toctou / "main.twin.txt"
        t_toctou.write_text(
            t_toctou.read_text(encoding="utf-8").replace("evaluates", "verifies"),
            encoding="utf-8",
        )
        with patch("latexprep.workflow.twin.regular_file_identity", return_value=None):
            with self.assertRaisesRegex(PreparationError, "changed on disk during sync"):
                sync_twin(TwinSyncRequest(source=proj_toctou, apply=True))

        # 9. twin_status surfaces verification error as Outcome.ERROR
        from latexprep.transforms.twin_sync import SyncPlan

        bad_plan = SyncPlan(
            stale_files=(),
            block_outcomes=(),
            file_patches=(),
            patched_texts={},
            verified_parse=False,
            verified_commands=False,
            verification_error="simulated parse failure",
            advisories=(),
        )
        with patch("latexprep.workflow.twin.plan_twin_sync", return_value=bad_plan):
            st_err = twin_status(TwinStatusRequest(source=proj_toctou))
        self.assertEqual(st_err.outcome, Outcome.ERROR)
        self.assertEqual(st_err.error, "simulated parse failure")


if __name__ == "__main__":
    unittest.main()
