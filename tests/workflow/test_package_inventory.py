"""Selection provenance and package measurements use real files and ZIP entries."""

from __future__ import annotations

import shutil
import tempfile
import unittest
import zipfile
from pathlib import Path
from typing import Any

from latexprep.build.generated_files import INDEX_SUFFIXES
from latexprep.core.report import Change, ChangeKind
from latexprep.workflow.package_inputs import InputEvidence, select_package_inputs
from latexprep.workflow.package_inventory import (
    UNUSED_REASON,
    InventoryRow,
    PackageObservation,
    assemble_package_inventory,
)
from latexprep.workspace.project_archive import create_archive


def _package_files(package: dict[str, object]) -> list[dict[str, Any]]:
    """Return the file entries of a report package dictionary after checking its type."""
    files = package["files"]
    assert isinstance(files, list)
    return files


class PackageInventoryTests(unittest.TestCase):
    """Input selection and the package inventory: reasons, flat names, sizes, missing evidence."""

    def setUp(self) -> None:
        """Create a temporary folder that holds an empty ``source`` project."""
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.base = Path(self.temporary.name)
        self.source = self.base / "source"
        self.source.mkdir()

    def write(self, name: str, data: str | bytes, *, root: Path | None = None) -> None:
        """Write ``data`` to the file ``name``, creating its folders.

        Args:
            name: The file's path relative to ``root``.
            data: The content; text is encoded as UTF-8.
            root: The folder to write under, or ``None`` for the source project.
        """
        path = (root or self.source) / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data.encode() if isinstance(data, str) else data)

    def select(
        self,
        observed: set[str],
        explicit: set[str] | None = None,
        generated=(),
        *,
        shipped_suffixes: frozenset[str] = frozenset(INDEX_SUFFIXES),
    ):
        """Select the inputs of ``main.tex`` from the source project into ``selected``.

        The selection must report a passed finding.

        Args:
            observed: The inputs the build recorded.
            explicit: The files the settings ask to keep, or ``None`` for none.
            generated: The names of the generated files the build read; each is written
                into a build output folder.
            shipped_suffixes: The suffixes of the generated files the package carries.

        Returns:
            The changes and the inventory of the selection.
        """
        output = self.base / "build-output"
        output.mkdir(exist_ok=True)
        files = {}
        for name in generated:
            (output / name).write_text(f"generated {name}\n")
            files[name] = output / name
        result = select_package_inputs(
            self.source,
            self.base / "selected",
            "main.tex",
            InputEvidence(
                observed,
                explicit or set(),
                generated_files=files,
                shipped_suffixes=shipped_suffixes,
            ),
        )
        self.assertTrue(any(item.status == "passed" for item in result.findings))
        return result.changes, result.inventory

    def test_nested_selection_distinguishes_literal_recorded_explicit_generated_and_debris(self):
        self.write(
            "main.tex",
            "\\documentclass{article}\n\\input{parts/body}\n"
            "\\begin{document}Body.\\end{document}\n",
        )
        self.write("parts/body.tex", "Body.\n")
        self.write("fonts/runtime.enc", b"recorded font input\n")
        self.write("deliverables/cover.pdf", b"%PDF-cover\n")
        self.write("main.bbl", "\\begin{thebibliography}{1}\\end{thebibliography}\n")
        self.write("main.aux", "rebuildable\n")
        self.write("draft.tex.bak", "backup\n")
        self.write("unused.csv", "a,b\n")
        observed = {"main.tex", "parts/body.tex", "fonts/runtime.enc"}
        changes, selection = self.select(
            observed, {"deliverables/cover.pdf"}, {"main.bbl", "main.ind", "main.aux"}
        )
        rows = {item.source: item for item in selection}
        self.assertEqual(
            rows["parts/body.tex"].reasons,
            ("Supported literal dependency.", "Recorded build input."),
        )
        self.assertEqual(rows["fonts/runtime.enc"].reasons, ("Recorded build input.",))
        self.assertEqual(rows["deliverables/cover.pdf"].reasons, ("Explicitly retained file.",))
        # The index the build generated ships; the supplied .bbl it rebuilt does not, because
        # by default the receiving service runs BibTeX or Biber itself.
        self.assertEqual(
            (rows["main.ind"].status, rows["main.ind"].reasons),
            (
                "included",
                (
                    "Generated by the verified build with makeindex; shipped for services that "
                    "do not run it.",
                ),
            ),
        )
        self.assertEqual((self.base / "selected/main.ind").read_text(), "generated main.ind\n")
        self.assertEqual(rows["main.bbl"].status, "excluded")
        self.assertIn("Rebuilt by the verified build", rows["main.bbl"].reasons[0])
        self.assertIn("venue_runs_bibliography_tools", rows["main.bbl"].reasons[0])
        self.assertIn("auxiliary", rows["main.aux"].reasons[0])
        self.assertEqual(rows["draft.tex.bak"].reasons, ("Editor backup or swap file.",))
        self.assertIn("Not needed", rows["unused.csv"].reasons[0])
        self.assertEqual(
            {change.path for change in changes},
            {"main.aux", "main.bbl", "draft.tex.bak", "unused.csv"},
        )
        for name, row in rows.items():
            self.assertEqual(row.path, name)
            self.assertIsNone(row.compressed_bytes)
            if name != "main.ind":
                self.assertEqual(row.size_bytes, (self.source / name).stat().st_size)

    def test_a_venue_without_bibliography_tools_gets_the_bbl_the_build_generated(self):
        self.write("main.tex", "\\documentclass{article}\n\\begin{document}Body.\\end{document}\n")
        self.write("main.bbl", "stale supplied bibliography\n")
        changes, selection = self.select(
            {"main.tex"},
            generated={"main.bbl"},
            shipped_suffixes=frozenset({".bbl", *INDEX_SUFFIXES}),
        )
        rows = {item.source: item for item in selection}
        self.assertEqual(rows["main.bbl"].status, "included")
        self.assertIn("BibTeX or Biber", rows["main.bbl"].reasons[0])
        self.assertEqual(changes, [])
        self.assertEqual((self.base / "selected/main.bbl").read_text(), "generated main.bbl\n")
        # A supplied file the settings retain explicitly is shipped instead.
        shutil.rmtree(self.base / "selected")
        changes, selection = self.select(
            {"main.tex"},
            {"main.bbl"},
            generated={"main.bbl"},
            shipped_suffixes=frozenset({".bbl"}),
        )
        self.assertEqual(
            (self.base / "selected/main.bbl").read_text(), "stale supplied bibliography\n"
        )

    def test_ambiguous_literal_graph_does_not_invent_literal_dependency_reason(self):
        self.write("main.tex", "\\newcommand{\\chosen}{body}\n\\input{\\chosen}\n")
        self.write("body.tex", "Observed dynamically.\n")
        _, selection = self.select({"main.tex", "body.tex"})
        rows = {item.source: item for item in selection}
        self.assertEqual(rows["body.tex"].reasons, ("Recorded build input.",))

    def test_inventory_preserves_selection_handling_of_unselected_links(self):
        self.write("main.tex", "Body.\n")
        outside = self.base / "outside.txt"
        outside.write_bytes(b"Not a source input.")
        (self.source / "unused.txt").symlink_to(outside)
        _, selection = self.select({"main.tex"})
        row = next(item for item in selection if item.source == "unused.txt")
        self.assertEqual(row.status, "excluded")
        self.assertIsNone(row.size_bytes)
        self.assertFalse((self.base / "selected" / "unused.txt").exists())

    def test_failed_selection_has_no_inventory_or_partial_selected_tree(self):
        self.write("main.tex", "Body.\n")
        destination = self.base / "selected"
        result = select_package_inputs(
            self.source, destination, "main.tex", InputEvidence(None, set())
        )
        self.assertEqual(result.changes, [])
        self.assertEqual(result.inventory, [])
        self.assertFalse(destination.exists())
        self.assertTrue(all("inventory" not in item.details for item in result.findings))

    def test_unusable_inputs_are_told_apart_and_nothing_is_copied(self):
        self.write("main.tex", "Body.\n")
        outside = self.base / "outside.pdf"
        outside.write_bytes(b"%PDF")
        (self.source / "linked.pdf").symlink_to(outside)
        (self.source / "folder").mkdir()
        for name, problem in (
            ("absent.pdf", "does not exist in the project"),
            ("linked.pdf", "is a symbolic link"),
            ("folder", "is not a regular file inside the project"),
            ("../escape.pdf", "not a plain project-relative path"),
        ):
            with self.subTest(name=name):
                destination = self.base / "selected"
                result = select_package_inputs(
                    self.source,
                    destination,
                    "main.tex",
                    InputEvidence({"main.tex"}, {name}),
                )
                (finding,) = [item for item in result.findings if item.is_blocking]
                self.assertEqual(finding.path, name)
                self.assertIn(problem, finding.message)
                self.assertEqual((result.changes, result.inventory), ([], []))
                self.assertFalse(destination.exists())

    def test_the_selection_result_carries_the_inventory_apart_from_the_findings(self):
        self.write("main.tex", "Body.\n")
        self.write("unused.csv", "a,b\n")
        result = select_package_inputs(
            self.source,
            self.base / "selected",
            "main.tex",
            InputEvidence({"main.tex"}, set()),
        )
        self.assertEqual({row.source for row in result.inventory}, {"main.tex", "unused.csv"})
        (finding,) = result.findings
        self.assertNotIn("inventory", finding.details)
        omitted = next(row for row in result.inventory if row.source == "unused.csv")
        self.assertEqual(omitted.reasons, (UNUSED_REASON,))
        self.assertEqual(result.changes[0].reason, UNUSED_REASON)

    def test_flat_mapping_keeps_collision_renames_and_excluded_original_identity(self):
        self.write("main.tex", "\\input{first/body}\n\\input{second/body}\n")
        self.write("first/body.tex", "First.\n")
        self.write("second/body.tex", "Second.\n")
        self.write("first_body.tex", "Unrelated original with final basename.\n")
        changes, selection = self.select({"main.tex", "first/body.tex", "second/body.tex"})
        final = self.base / "flat"
        mapping = {
            "main.tex": "main.tex",
            "first/body.tex": "first_body.tex",
            "second/body.tex": "second_body.tex",
        }
        self.write("main.tex", "rewritten source\n", root=final)
        self.write("first_body.tex", "First.\n", root=final)
        self.write("second_body.tex", "Second.\n", root=final)
        package = assemble_package_inventory(
            selections=[selection],
            changes=changes,
            observation=PackageObservation(final_root=final, path_mapping=mapping),
            status="prepared",
        ).to_report()
        rows = {item["source"]: item for item in _package_files(package)}
        self.assertEqual(rows["first/body.tex"]["path"], "first_body.tex")
        self.assertEqual(rows["second/body.tex"]["path"], "second_body.tex")
        self.assertEqual(rows["first_body.tex"]["status"], "excluded")
        self.assertEqual(rows["first_body.tex"]["size_bytes"], 40)
        self.assertEqual(rows["main.tex"]["size_bytes"], len(b"rewritten source\n"))
        self.assertEqual(sum(item["status"] == "included" for item in rows.values()), 3)

    def test_consumed_input_and_import_cleanup_keep_sizes_and_explicit_exclusion_reasons(self):
        self.write("main.tex", "\\input{parts/body}\n")
        self.write("parts/body.tex", "Merged body.\n")
        self.write(".DS_Store", b"metadata")
        _, selection = self.select({"main.tex", "parts/body.tex"})
        final = self.base / "final"
        self.write("main.tex", "Merged body.\n", root=final)
        package = assemble_package_inventory(
            selections=[selection],
            source_root=self.source,
            observation=PackageObservation(final_root=final),
            changes=[
                Change(
                    "parts/body.tex",
                    kind=ChangeKind.REMOVE,
                    reason="Input contents were merged into the main source copy.",
                ),
                Change(
                    ".DS_Store",
                    kind=ChangeKind.EXCLUDE,
                    reason="Operating-system or version-control metadata.",
                ),
            ],
            status="incomplete",
        ).to_report()
        rows = {item["source"]: item for item in _package_files(package)}
        self.assertEqual(package["status"], "incomplete")
        self.assertEqual(rows["parts/body.tex"]["status"], "excluded")
        self.assertIn(
            "Input contents were merged into the main source copy.",
            rows["parts/body.tex"]["reasons"],
        )
        self.assertEqual(rows["parts/body.tex"]["size_bytes"], len(b"Merged body.\n"))
        self.assertIn("Operating-system or version-control metadata.", rows[".DS_Store"]["reasons"])
        self.assertEqual(rows[".DS_Store"]["size_bytes"], len(b"metadata"))

    def test_exact_zip_measurements_include_directory_entries_in_overhead(self):
        self.write("main.tex", "\\input{parts/body}\n")
        self.write("parts/body.tex", "Body.\n" * 100)
        self.write("unused.txt", "Unused.\n")
        changes, selection = self.select({"main.tex", "parts/body.tex"})
        archive = self.base / "submission.zip"
        create_archive(self.base / "selected", archive)
        package = assemble_package_inventory(
            selections=[selection],
            changes=changes,
            observation=PackageObservation(archive=archive),
            document="paper",
            status="verified",
        ).to_report()
        self.assertEqual(package["document"], "paper")
        self.assertEqual(package["status"], "verified")
        self.assertEqual(package["archive_bytes"], archive.stat().st_size)
        rows = {item["path"]: item for item in _package_files(package)}
        with zipfile.ZipFile(archive) as zipped:
            infos = {info.filename: info for info in zipped.infolist() if not info.is_dir()}
        for name, info in infos.items():
            self.assertEqual(rows[name]["size_bytes"], info.file_size)
            self.assertEqual(rows[name]["compressed_bytes"], info.compress_size)
        self.assertIsNone(rows["unused.txt"]["compressed_bytes"])
        overhead = package["overhead_bytes"]
        assert isinstance(overhead, int)
        self.assertEqual(
            overhead,
            archive.stat().st_size - sum(info.compress_size for info in infos.values()),
        )
        self.assertGreater(overhead, 0)

    def test_dry_run_retains_selection_evidence_and_labels_planned_removal(self):
        self.write("main.tex", "\\input{body}\n")
        self.write("body.tex", "Body.\n")
        _, selection = self.select({"main.tex", "body.tex"})
        package = assemble_package_inventory(
            selections=[selection],
            changes=[Change("body.tex", kind=ChangeKind.REMOVE, reason="Merged into main source.")],
        ).to_report()
        row = next(item for item in _package_files(package) if item["source"] == "body.tex")
        self.assertEqual(package["status"], "proposed")
        self.assertEqual(row["status"], "included")
        self.assertIn("Planned removal: Merged into main source.", row["reasons"])
        self.assertIsNone(row["compressed_bytes"])
        self.assertIsNone(package["archive_bytes"])
        self.assertIsNone(package["overhead_bytes"])

    def test_latest_selection_supplies_generated_inputs_without_guessing_a_reason(self):
        self.write("main.tex", "Body.\n")
        _, initial = self.select({"main.tex"})
        transformed = [
            InventoryRow(
                "main.bbl",
                "main.bbl",
                "included",
                ("Generated bibliography consumed by the build.",),
                size_bytes=3,
            )
        ]
        final = self.base / "final"
        self.write("main.tex", "Body.\n", root=final)
        self.write("main.bbl", "bbl", root=final)
        self.write("unexpected.dat", "extra", root=final)
        package = assemble_package_inventory(
            selections=[initial, transformed],
            observation=PackageObservation(final_root=final),
            status="incomplete",
        ).to_report()
        rows = {item["source"]: item for item in _package_files(package)}
        self.assertEqual(
            rows["main.bbl"]["reasons"], ["Generated bibliography consumed by the build."]
        )
        self.assertEqual(
            rows["unexpected.dat"]["reasons"],
            ["Present in the prepared package; selection reason unavailable."],
        )

    def test_missing_observations_never_claim_prepared_or_verified_and_sizes_stay_unknown(self):
        package = assemble_package_inventory(
            changes=[
                Change("excluded.log", kind=ChangeKind.EXCLUDE, reason="Rebuildable diagnostic.")
            ],
            status="incomplete",
        ).to_report()
        files = _package_files(package)
        self.assertIsNone(files[0]["size_bytes"])
        self.assertIsNone(files[0]["compressed_bytes"])
        for status in ("prepared", "verified"):
            with self.subTest(status=status), self.assertRaises(ValueError):
                assemble_package_inventory(status=status)


if __name__ == "__main__":
    unittest.main()
