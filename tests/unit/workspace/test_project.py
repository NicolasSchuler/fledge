"""Project import, archives and cleanup plans.

The import of a folder or a ZIP archive unwraps a single wrapper directory, excludes metadata,
keeps non-portable names with warnings, and rejects unsafe names, collisions, links, special
files, unsupported archives and inputs beyond its limits without leaving partial output. The
archive is reproducible and refuses unsafe destinations; the cleanup plan keeps dependencies
and proposes only build debris.
"""

from __future__ import annotations

import ctypes
import errno
import io
import os
import stat
import struct
import tempfile
import time
import unittest
import warnings
import zipfile
import zlib
from collections.abc import Sequence
from pathlib import Path
from typing import Any
from unittest.mock import patch

from latexprep.core.errors import PreparationError
from latexprep.core.limits import MAX_WALKED_FOLDER_LEVELS
from latexprep.core.settings import Settings
from latexprep.transforms.project_cleanup import plan_cleanup
from latexprep.workflow.config_loader import load_settings
from latexprep.workspace.import_budget import ImportLimits
from latexprep.workspace.project import import_project
from latexprep.workspace.project_archive import create_archive


class ProjectTests(unittest.TestCase):
    """Importing a project from a folder or a ZIP archive, archiving it and planning cleanup."""

    def setUp(self) -> None:
        """Create an empty ``source`` directory in a temporary directory."""
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.base = Path(self.temporary.name)
        self.source = self.base / "source"
        self.source.mkdir()

    def write_file(self, name: str, content: bytes = b"source") -> Path:
        """Write a file below ``source``, creating its parent directories.

        Args:
            name: The path of the file relative to ``source``.
            content: The bytes of the file.

        Returns:
            The path of the written file.
        """
        path = self.source / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        return path

    @unittest.skipIf(
        not hasattr(os, "geteuid") or os.geteuid() == 0,
        "permission bits do not stop this user from reading a file",
    )
    def test_an_unreadable_nested_file_is_named_by_its_project_path(self):
        """Check that an unreadable nested file is named by its path in the project.

        The import opens each path component below a directory descriptor, which reports
        only the bare name it was given; the error names the path within the project.
        """
        self.write_file("main.tex", b"\\input{sections/intro}\n")
        unreadable = self.write_file("sections/intro.tex", b"The introduction.\n")
        unreadable.chmod(0)
        self.addCleanup(unreadable.chmod, 0o644)
        with self.assertRaises(PreparationError) as caught:
            import_project(self.source, self.base / "import")
        self.assertIn("sections/intro.tex cannot be read", str(caught.exception))

    def make_zip(
        self,
        entries: Sequence[tuple[str | zipfile.ZipInfo, bytes]],
        *,
        compression: int = zipfile.ZIP_STORED,
    ) -> Path:
        """Write ``input.zip`` in the temporary directory with the given entries.

        ``UserWarning`` is ignored while the entries are written, so a name may repeat. An empty
        name is written through a :class:`zipfile.ZipInfo`, because Python 3.11 rejects an empty
        name in ``writestr``.

        Args:
            entries: The name, or a prepared :class:`zipfile.ZipInfo`, and the data of each
                entry, in archive order.
            compression: The compression method of the entries.

        Returns:
            The path of the archive.
        """
        path = self.base / "input.zip"
        with (
            warnings.catch_warnings(),
            zipfile.ZipFile(path, "w", compression=compression) as archive,
        ):
            warnings.simplefilter("ignore", UserWarning)
            for name, data in entries:
                if name == "":
                    # Python 3.11 rejects an empty arcname in writestr; an explicit
                    # ZipInfo still writes the malformed empty entry name under test.
                    name = zipfile.ZipInfo("placeholder")
                    name.filename = ""
                archive.writestr(name, data)
        return path

    def tree(self, root: Path) -> dict[str, bytes | None]:
        """Return every path below ``root``, relative and in POSIX form, with its contents.

        A directory maps to ``None`` and a file to its bytes.
        """
        return {
            path.relative_to(root).as_posix(): None if path.is_dir() else path.read_bytes()
            for path in root.rglob("*")
        }

    def test_folder_and_wrapped_zip_have_equivalent_logical_roots(self) -> None:
        self.write_file("main.tex", b"manuscript")
        self.write_file("figures/result.pdf", b"figure")
        original = self.tree(self.source)
        zipped = self.make_zip(
            [("paper/main.tex", b"manuscript"), ("paper/figures/result.pdf", b"figure")]
        )
        zip_bytes = zipped.read_bytes()
        folder_import = import_project(self.source, self.base / "from-folder")
        zip_import = import_project(zipped, self.base / "from-zip")
        self.assertEqual(folder_import.files, zip_import.files)
        self.assertEqual(self.tree(folder_import.root), self.tree(zip_import.root))
        self.assertEqual(self.tree(self.source), original)
        self.assertEqual(zipped.read_bytes(), zip_bytes)
        self.assertEqual(zip_import.changes[0].kind, "unwrap")

    def test_nested_single_directory_is_preserved_for_exact_extraction(self) -> None:
        self.write_file("chapters/chapter.tex")
        (self.source / "empty").mkdir()
        self.write_file(".DS_Store", b"metadata")
        archive = self.base / "submission.zip"
        create_archive(self.source, archive)
        result = import_project(archive, self.base / "fresh", unwrap=False, exclude_metadata=False)
        self.assertEqual(self.tree(result.root), self.tree(self.source))
        self.assertEqual(result.changes, [])

    def test_exact_extraction_does_not_strip_genuine_single_directory(self) -> None:
        self.write_file("chapters/chapter.tex")
        archive = self.base / "submission.zip"
        create_archive(self.source, archive)
        result = import_project(archive, self.base / "fresh", unwrap=False, exclude_metadata=False)
        self.assertEqual(self.tree(result.root), self.tree(self.source))

    def test_already_compressed_images_are_stored_and_the_rest_is_deflated(self) -> None:
        payload = b"repetitive " * 200
        for name in ("main.tex", "figures/plot.png", "figures/photo.JPG", "figures/scan.jpeg"):
            self.write_file(name, payload)
        archive = self.base / "submission.zip"
        create_archive(self.source, archive)
        with zipfile.ZipFile(archive) as zipped:
            methods = {info.filename: info.compress_type for info in zipped.infolist()}
            self.assertEqual(zipped.read("figures/plot.png"), payload)
        self.assertEqual(methods["main.tex"], zipfile.ZIP_DEFLATED)
        for name in ("figures/plot.png", "figures/photo.JPG", "figures/scan.jpeg"):
            self.assertEqual(methods[name], zipfile.ZIP_STORED, name)
        # The same files give the same bytes.
        again = self.base / "again.zip"
        create_archive(self.source, again)
        self.assertEqual(archive.read_bytes(), again.read_bytes())

    def test_metadata_exclusions_are_reported_and_originals_remain(self) -> None:
        self.write_file("main.tex")
        self.write_file(".git/config", b"private")
        self.write_file(".hg/store/data", b"private")
        self.write_file(".DS_Store", b"private")
        self.write_file("data/unknown.bin", b"keep")
        result = import_project(self.source, self.base / "import")
        self.assertEqual(result.files, ["data/unknown.bin", "main.tex"])
        self.assertEqual({change.path for change in result.changes}, {".git", ".hg", ".DS_Store"})
        self.assertTrue((self.source / ".git/config").exists())

    def test_wrapped_zip_ignores_outer_metadata_when_selecting_wrapper(self) -> None:
        archive = self.make_zip(
            [("paper/main.tex", b"source"), ("__MACOSX/paper/._main.tex", b"metadata")]
        )
        result = import_project(archive, self.base / "import")
        self.assertEqual(result.files, ["main.tex"])
        self.assertEqual({change.kind for change in result.changes}, {"exclude", "unwrap"})

    def test_file_named_like_metadata_directory_is_preserved(self) -> None:
        self.write_file(".git", b"gitdir: elsewhere")
        result = import_project(self.source, self.base / "import")
        self.assertEqual(result.files, [".git"])

    def test_unsafe_zip_names_are_rejected(self) -> None:
        names = [
            "../escaped.tex",
            "a/../../escaped.tex",
            "/absolute.tex",
            "C:/drive.tex",
            "C:relative.tex",
            "a\\..\\escaped.tex",
            "\\server\\share\\file.tex",
            "",
            "./",
            "a/..",
        ]
        for name in names:
            with self.subTest(name=name):
                archive = self.make_zip([(name, b"bad")])
                with self.assertRaises(PreparationError):
                    import_project(archive, self.base / "import")
                self.assertFalse((self.base / "import").exists())
        self.assertFalse((self.base / "escaped.tex").exists())

    def test_nonportable_zip_names_are_kept_with_one_warning_per_file(self) -> None:
        cases = {
            "file.tex:stream": ['contains a character from <>:"|?*'],
            "name. ": ["ends with a space or dot"],
            "NUL.tex": ["uses a reserved Windows device name"],
            "con/file.tex": ["uses a reserved Windows device name"],
            "figures/bad\x01name.pdf": ["contains a control character"],
            "what?.tex": ['contains a character from <>:"|?*'],
            "figures/aux.png": ["uses a reserved Windows device name"],
            "ab:c.tex": ['contains a character from <>:"|?*'],
            "x*y. ": [
                'contains a character from <>:"|?*',
                "ends with a space or dot",
            ],
        }
        archive = self.make_zip([("main.tex", b"main")] + [(name, b"data") for name in cases])
        result = import_project(archive, self.base / "import", unwrap=False)
        self.assertEqual(result.files, sorted(["main.tex", *cases]))
        for name in cases:
            self.assertEqual((result.root / name).read_bytes(), b"data")
        self.assertEqual({finding.path for finding in result.findings}, set(cases))
        self.assertEqual(len(result.findings), len(cases))
        for finding in result.findings:
            with self.subTest(path=finding.path):
                self.assertEqual(finding.rule, "project.nonportable_filename")
                self.assertEqual((finding.severity, finding.status), ("warning", "failed"))
                assert finding.path is not None
                self.assertEqual(finding.details, {"reasons": cases[finding.path]})
                self.assertIn(repr(finding.path), finding.message)
                self.assertTrue(finding.message.isprintable())

    def test_nonportable_folder_names_are_kept_with_warnings(self) -> None:
        names = ["bad\rname.tex", "what?.tex", "sub/aux.pdf", "trailing."]
        try:
            for name in names:
                self.write_file(name)
        except OSError as error:
            self.skipTest(f"This file system cannot store the fixture names: {error}")
        self.write_file("main.tex")
        result = import_project(self.source, self.base / "import")
        self.assertEqual(result.files, sorted([*names, "main.tex"]))
        self.assertEqual({finding.path for finding in result.findings}, set(names))
        control = next(item for item in result.findings if item.path == "bad\rname.tex")
        self.assertIn(r"'bad\rname.tex'", control.message)
        self.assertEqual(control.details, {"reasons": ["contains a control character"]})
        for name in names:
            self.assertTrue((result.root / name).is_file())
        self.assertTrue((self.source / "what?.tex").is_file())

    def test_nonportable_names_inside_a_wrapper_are_reported_without_the_wrapper(self) -> None:
        archive = self.make_zip([("paper:v2/main.tex", b"m"), ("paper:v2/fig?.pdf", b"f")])
        result = import_project(archive, self.base / "import")
        self.assertEqual(result.files, ["fig?.pdf", "main.tex"])
        self.assertEqual([finding.path for finding in result.findings], ["fig?.pdf"])

    def test_nonportable_directory_is_reported_once_through_its_files_or_when_empty(self) -> None:
        archive = self.make_zip(
            [("ab:dir/one.tex", b"1"), ("ab:dir/two.tex", b"2"), ("cd:empty/", b"")]
        )
        result = import_project(archive, self.base / "import", unwrap=False)
        self.assertEqual(
            [finding.path for finding in result.findings],
            ["ab:dir/one.tex", "ab:dir/two.tex", "cd:empty"],
        )
        self.assertTrue((result.root / "cd:empty").is_dir())

    def test_portable_projects_have_no_nonportable_findings(self) -> None:
        self.write_file("main.tex")
        self.write_file("figures/plot.pdf")
        self.write_file(".hidden/.config")
        self.assertEqual(import_project(self.source, self.base / "import").findings, [])

    def test_unwritable_nonportable_name_still_fails_import_and_removes_output(self) -> None:
        archive = self.make_zip([("main.tex", b"m"), ("what?.tex", b"w")])
        with patch.object(Path, "open", side_effect=OSError("Invalid argument")):
            with self.assertRaisesRegex(PreparationError, "Could not import project"):
                import_project(archive, self.base / "import", unwrap=False)
        self.assertFalse((self.base / "import").exists())

    def test_macos_icon_file_and_appledouble_files_are_excluded_as_metadata(self) -> None:
        names = ["figures/Icon\r", "figures/._plot.pdf", "._main.tex", "Icon\r"]
        try:
            for name in names:
                self.write_file(name, b"metadata")
        except OSError as error:
            self.skipTest(f"This file system cannot store the fixture names: {error}")
        self.write_file("main.tex", b"main")
        self.write_file("figures/plot.pdf", b"plot")
        self.write_file("Icons/Icon.png", b"keep")
        self.write_file("figures/Icon", b"keep")
        self.write_file("figures/_plot.pdf", b"keep")
        folder = import_project(self.source, self.base / "from-folder")
        zipped = self.make_zip(
            [(name, b"metadata") for name in names]
            + [
                ("main.tex", b"main"),
                ("figures/plot.pdf", b"plot"),
                ("Icons/Icon.png", b"keep"),
                ("figures/Icon", b"keep"),
                ("figures/_plot.pdf", b"keep"),
            ]
        )
        archive = import_project(zipped, self.base / "from-zip", unwrap=False)
        expected = ["Icons/Icon.png", "figures/Icon", "figures/_plot.pdf", "figures/plot.pdf"]
        for result in (folder, archive):
            self.assertEqual(result.files, sorted([*expected, "main.tex"]))
            self.assertEqual({change.path for change in result.changes}, set(names))
            self.assertTrue(all(change.kind == "exclude" for change in result.changes))
            self.assertEqual(result.findings, [])
        # Exact re-extraction keeps them and reports the nonportable control character.
        exact = import_project(zipped, self.base / "exact", unwrap=False, exclude_metadata=False)
        self.assertIn("figures/Icon\r", exact.files)
        self.assertEqual({finding.path for finding in exact.findings}, {"figures/Icon\r", "Icon\r"})

    def test_security_rejections_still_abort_alongside_nonportable_names(self) -> None:
        archive = self.make_zip([("what?.tex", b"ok"), ("../escape.tex", b"bad")])
        with self.assertRaises(PreparationError):
            import_project(archive, self.base / "import", unwrap=False)
        self.assertFalse((self.base / "import").exists())
        self.write_file("what?.tex")
        (self.source / "link").symlink_to(self.base)
        with self.assertRaisesRegex(PreparationError, "Links and special"):
            import_project(self.source, self.base / "import-folder")
        self.assertFalse((self.base / "import-folder").exists())

    def test_nonportable_names_do_not_bypass_collision_checks(self) -> None:
        for first, second in (("a?.tex", "A?.tex"), ("con.tex", "CON.tex")):
            with self.subTest(first=first):
                archive = self.make_zip([(first, b"1"), (second, b"2")])
                with self.assertRaisesRegex(PreparationError, "collision"):
                    import_project(archive, self.base / "import", unwrap=False)
                self.assertFalse((self.base / "import").exists())

    def test_normalized_case_and_unicode_collisions_are_rejected(self) -> None:
        pairs = [
            ("same.tex", "same.tex"),
            ("a//same.tex", "a/same.tex"),
            ("./same.tex", "same.tex"),
            ("same.tex", "SAME.tex"),
            ("café.tex", "cafe\u0301.tex"),
            ("A/one.tex", "a/two.tex"),
            ("café/one.tex", "cafe\u0301/two.tex"),
        ]
        for first, second in pairs:
            with self.subTest(first=first, second=second):
                archive = self.make_zip([(first, b"one"), (second, b"two")])
                with self.assertRaises(PreparationError):
                    import_project(archive, self.base / "import")
                self.assertFalse((self.base / "import").exists())

    def test_file_directory_conflicts_are_rejected_in_either_order(self) -> None:
        cases = [
            [("a", b"file"), ("a/child.tex", b"child")],
            [("a/child.tex", b"child"), ("a", b"file")],
            [("a/", b""), ("a", b"file")],
            [("a", b"file"), ("a/", b"")],
            [("a/", b""), ("a/", b"")],
        ]
        for entries in cases:
            with self.subTest(entries=entries):
                archive = self.make_zip(entries)
                with self.assertRaises(PreparationError):
                    import_project(archive, self.base / "import")

    def test_explicit_directory_after_child_is_not_a_duplicate(self) -> None:
        for order in (False, True):
            with self.subTest(parent_first=order):
                entries = [("a/child.tex", b"child"), ("a/", b"")]
                if order:
                    entries.reverse()
                archive = self.make_zip(entries)
                result = import_project(archive, self.base / f"import-{order}", unwrap=False)
                self.assertEqual(result.files, ["a/child.tex"])

    def test_zip_symlinks_and_special_files_are_rejected(self) -> None:
        for mode in (stat.S_IFLNK, stat.S_IFIFO, stat.S_IFSOCK, stat.S_IFCHR, stat.S_IFBLK):
            with self.subTest(mode=mode):
                info = zipfile.ZipInfo("unsafe")
                info.create_system = 3
                info.external_attr = (mode | 0o600) << 16
                archive = self.make_zip([(info, b"target")])
                with self.assertRaisesRegex(PreparationError, "special files"):
                    import_project(archive, self.base / "import")

    def test_folder_file_and_directory_symlinks_are_rejected(self) -> None:
        external = self.base / "external"
        external.mkdir()
        (external / "private").write_text("private")
        for target in (external, external / "private"):
            with self.subTest(target=target):
                link = self.source / "link"
                link.symlink_to(target)
                with self.assertRaisesRegex(PreparationError, "Links and special"):
                    import_project(self.source, self.base / "import")
                link.unlink()

    def test_source_root_symlink_is_rejected(self) -> None:
        link = self.base / "linked-source"
        link.symlink_to(self.source)
        with self.assertRaises(PreparationError):
            import_project(link, self.base / "import")

    def test_fifo_is_rejected_without_opening_it(self) -> None:
        os.mkfifo(self.source / "pipe")
        with self.assertRaisesRegex(PreparationError, "special files"):
            import_project(self.source, self.base / "import")

    def test_encrypted_archive_is_rejected(self) -> None:
        archive = self.make_zip([("main.tex", b"source")])
        data = bytearray(archive.read_bytes())
        for signature, offset in ((b"PK\x03\x04", 6), (b"PK\x01\x02", 8)):
            position = data.index(signature) + offset
            struct.pack_into("<H", data, position, struct.unpack_from("<H", data, position)[0] | 1)
        archive.write_bytes(data)
        with self.assertRaisesRegex(PreparationError, "Encrypted"):
            import_project(archive, self.base / "import")

    def test_unsupported_compression_is_rejected(self) -> None:
        archive = self.make_zip([("main.tex", b"source")], compression=zipfile.ZIP_BZIP2)
        with self.assertRaisesRegex(PreparationError, "Unsupported ZIP compression"):
            import_project(archive, self.base / "import")

    def test_invalid_zip_is_actionable(self) -> None:
        archive = self.base / "bad.zip"
        archive.write_bytes(b"not a zip")
        with self.assertRaises(PreparationError):
            import_project(archive, self.base / "import")

    def test_actual_directory_count_is_checked_before_zipfile_allocates_entries(self) -> None:
        archive = self.make_zip([("one", b"1"), ("two", b"2"), ("three", b"3")])
        data = bytearray(archive.read_bytes())
        footer = data.rfind(b"PK\x05\x06")
        struct.pack_into("<2H", data, footer + 8, 0, 0)
        archive.write_bytes(data)
        with patch(
            "latexprep.workspace.project.zipfile.ZipFile", side_effect=AssertionError("too late")
        ):
            with self.assertRaisesRegex(PreparationError, "entry limit"):
                import_project(archive, self.base / "import", ImportLimits(max_files=2))

    def test_metadata_size_is_checked_before_loading_the_zip(self) -> None:
        archive = self.make_zip([("main.tex", b"source")])
        data = bytearray(archive.read_bytes())
        footer = data.rfind(b"PK\x05\x06")
        struct.pack_into("<I", data, footer + 12, 17 * 1024 * 1024)
        archive.write_bytes(data)
        with self.assertRaisesRegex(PreparationError, "metadata exceeds"):
            import_project(archive, self.base / "import")

    def test_small_zip64_archive_is_supported(self) -> None:
        archive = self.make_zip([("main.tex", b"source")])
        data = archive.read_bytes()
        footer = data.rfind(b"PK\x05\x06")
        _, _, _, count, _, size, offset, _ = struct.unpack_from("<4s4H2IH", data, footer)
        record = struct.pack(
            "<4sQ2H2I4Q", b"PK\x06\x06", 44, 45, 45, 0, 0, count, count, size, offset
        )
        locator = struct.pack("<4sIQI", b"PK\x06\x07", 0, footer, 1)
        archive.write_bytes(data[:footer] + record + locator + data[footer:])
        result = import_project(archive, self.base / "import")
        self.assertEqual(result.files, ["main.tex"])
        self.assertEqual((result.root / "main.tex").read_bytes(), b"source")

    def test_embedded_nul_filename_is_rejected(self) -> None:
        archive = self.make_zip([("main.tex", b"source")])
        archive.write_bytes(archive.read_bytes().replace(b"main.tex", b"ma\x00n.tex"))
        with self.assertRaisesRegex(PreparationError, "Unsafe project path"):
            import_project(archive, self.base / "import")

    def test_corrupt_entry_removes_partial_output(self) -> None:
        archive = self.make_zip([("main.tex", b"source")])
        archive.write_bytes(archive.read_bytes().replace(b"source", b"broken"))
        with self.assertRaises(PreparationError):
            import_project(archive, self.base / "import")
        self.assertFalse((self.base / "import").exists())

    def test_entry_limits_cover_folder_zip_and_empty_directories(self) -> None:
        self.write_file("first.tex")
        self.write_file("second.tex")
        archive = self.make_zip([("one/", b""), ("two/", b"")])
        for source in (self.source, archive):
            with self.subTest(source=source):
                with self.assertRaisesRegex(PreparationError, "entry limit"):
                    import_project(source, self.base / "import", ImportLimits(max_files=1))

    def test_actual_folder_bytes_are_bounded_and_partial_copy_removed(self) -> None:
        self.write_file("large.tex", b"x" * 1025)
        with self.assertRaisesRegex(PreparationError, "size limit"):
            import_project(self.source, self.base / "import", ImportLimits(max_bytes=1024))
        self.assertFalse((self.base / "import").exists())
        self.assertEqual((self.source / "large.tex").stat().st_size, 1025)

    def test_zip_entry_budget_counts_implicit_parents_once(self) -> None:
        member = ("chapters/intro.tex", b"Introduction")
        implicit = self.make_zip([member])
        with self.assertRaisesRegex(PreparationError, "entry limit"):
            import_project(implicit, self.base / "too-small", ImportLimits(max_files=1))
        explicit = self.make_zip([member, ("chapters/", b"")])
        imported = import_project(
            explicit, self.base / "import", ImportLimits(max_files=2), unwrap=False
        )
        self.assertEqual(imported.files, [member[0]])

    def test_zip_actual_stream_bytes_are_bounded_independently_of_metadata(self) -> None:
        archive = self.make_zip([("main.tex", b"x")])
        with patch.object(zipfile.ZipFile, "open", return_value=io.BytesIO(b"x" * 5)):
            with self.assertRaisesRegex(PreparationError, "size limit"):
                import_project(archive, self.base / "import", ImportLimits(max_bytes=4))
        self.assertFalse((self.base / "import").exists())

    def test_depth_limits_cover_folder_and_archive(self) -> None:
        self.write_file("a/b/main.tex")
        archive = self.make_zip([("a/b/main.tex", b"source")])
        for source in (self.source, archive):
            with self.subTest(source=source):
                with self.assertRaisesRegex(PreparationError, "nesting limit"):
                    import_project(source, self.base / "import", ImportLimits(max_depth=2))

    def test_compression_ratio_limit(self) -> None:
        archive = self.make_zip([("main.tex", b"x" * 100_000)], compression=zipfile.ZIP_DEFLATED)
        with self.assertRaisesRegex(PreparationError, "compression ratio"):
            import_project(archive, self.base / "import")

    def test_existing_or_symlink_destinations_are_preserved(self) -> None:
        destination = self.base / "existing"
        destination.mkdir()
        (destination / "keep").write_bytes(b"unchanged")
        link = self.base / "linked-destination"
        link.symlink_to(destination)
        for output in (destination, link):
            with self.subTest(output=output), self.assertRaisesRegex(PreparationError, "exists"):
                import_project(self.source, output)
        self.assertEqual((destination / "keep").read_bytes(), b"unchanged")
        self.assertTrue(link.is_symlink())

    def test_output_inside_input_is_rejected_including_parent_alias(self) -> None:
        alias = self.base / "alias"
        alias.symlink_to(self.source)
        for destination in (self.source / "copy", alias / "copy"):
            with self.subTest(destination=destination):
                with self.assertRaisesRegex(PreparationError, "outside"):
                    import_project(self.source, destination)
        self.assertEqual(self.tree(self.source), {})

    def test_archive_bytes_ignore_input_modes_timestamps_and_creation_order(self) -> None:
        first = self.write_file("zeta.tex", b"zeta")
        self.write_file("figures/plot.pdf", b"plot")
        (self.source / "empty").mkdir()
        original = self.tree(self.source)
        archive_one = self.base / "first.zip"
        archive_two = self.base / "second.zip"
        create_archive(self.source, archive_one)
        os.utime(first, (1000, 2000))
        first.chmod(0o700)
        create_archive(self.source, archive_two)
        self.assertEqual(archive_one.read_bytes(), archive_two.read_bytes())
        self.assertEqual(self.tree(self.source), original)
        with zipfile.ZipFile(archive_one) as archive:
            self.assertEqual(
                archive.namelist(), ["empty/", "figures/", "figures/plot.pdf", "zeta.tex"]
            )
            for info in archive.infolist():
                self.assertEqual(info.date_time, (1980, 1, 1, 0, 0, 0))
                self.assertEqual(
                    stat.S_IMODE(info.external_attr >> 16), 0o755 if info.is_dir() else 0o644
                )
                self.assertEqual(info.compress_type, zipfile.ZIP_DEFLATED)

    def test_archive_refuses_overwrite_containment_and_links(self) -> None:
        archive = self.base / "existing.zip"
        archive.write_bytes(b"preserve")
        with self.assertRaises(PreparationError):
            create_archive(self.source, archive)
        self.assertEqual(archive.read_bytes(), b"preserve")
        with self.assertRaises(PreparationError):
            create_archive(self.source, self.source / "self.zip")
        (self.source / "link").symlink_to(archive)
        with self.assertRaises(PreparationError):
            create_archive(self.source, self.base / "new.zip")
        self.assertFalse((self.base / "new.zip").exists())

    def test_archive_entry_order_includes_directory_slashes(self) -> None:
        self.write_file("figures/plot.pdf")
        self.write_file("figures.pdf")
        archive = self.base / "sorted.zip"
        create_archive(self.source, archive)
        with zipfile.ZipFile(archive) as zipped:
            self.assertEqual(zipped.namelist(), sorted(zipped.namelist()))

    def test_cleanup_retains_dependencies_bibliography_styles_and_unknown_files(self) -> None:
        names = [
            "main.tex",
            "main.aux",
            "main.log",
            "main.fdb_latexmk",
            "main.synctex.gz",
            "main.bbl",
            "refs.bib",
            "style.bst",
            "package.sty",
            "main.tex~",
            ".main.tex.swp",
            "data.bin",
            "results.dat",
            "experiment.bak",
            "data/required.aux",
            ".DS_Store",
            ".git/config",
            "unknown/file.custom",
        ]
        for name in names:
            self.write_file(name)
        before = self.tree(self.source)
        changes = plan_cleanup(self.source, {"data/required.aux", str(self.source / "main.log")})
        self.assertEqual(
            {change.path for change in changes},
            {
                "main.aux",
                "main.fdb_latexmk",
                "main.synctex.gz",
                "main.tex~",
                ".main.tex.swp",
                ".DS_Store",
                ".git/config",
            },
        )
        self.assertTrue(all(change.kind == "exclude" and change.reason for change in changes))
        self.assertEqual(self.tree(self.source), before)

    def test_cleanup_proposes_common_latex_build_debris_but_never_generated_files(self) -> None:
        debris = [
            "main.out",
            "slides.nav",
            "slides.snm",
            "slides.vrb",
            "main.xdv",
            "main.idx",
            "main.ilg",
            "main.glo",
            "main.glg",
            "main.ist",
            "main.brf",
            "main.lol",
            "main.loa",
            "main.thm",
            "main.ptc",
            "main.bbl-SAVE-ERROR",
            "main.synctex(busy)",
            "main.synctex.gz(busy)",
            "main.pyg",
            "main.auxlock",
            "sections/chapter.aux",
            "_minted-main/default.pygstyle",
            "_minted-main/0123456789abcdef.pygtex",
            "_minted-main/nested/cache.json",
            "chapters/_minted-chapter/code.pygtex",
        ]
        # The generated files TeX reads back: services without the tool need them shipped.
        generated = ["main.bbl", "main.ind", "main.gls", "main.acr", "main.nls", "main.sls"]
        kept = [*generated, "main.tex", "refs.bib", "main.pdf", "minted-notes.txt", "main.aux.txt"]
        for name in [*debris, *kept]:
            self.write_file(name)
        changes = plan_cleanup(self.source, set())
        self.assertEqual({change.path for change in changes}, set(debris))
        self.assertTrue(all(change.kind == "exclude" and change.reason for change in changes))

    def test_observed_dependencies_protect_debris_like_names(self) -> None:
        for name in ("data/table.out", "_minted-main/needed.pygtex", "main.ilg", "main.idx"):
            self.write_file(name)
        changes = plan_cleanup(
            self.source, {"data/table.out", "_minted-main/needed.pygtex", "./main.ilg"}
        )
        self.assertEqual([change.path for change in changes], ["main.idx"])

    def test_archive_entries_use_deflate_level_nine(self) -> None:
        text = b" ".join(f"w{(index * 7919) % 997}".encode() for index in range(6000))
        self.write_file("main.tex", text)
        archive = self.base / "level.zip"
        create_archive(self.source, archive)
        with zipfile.ZipFile(archive) as zipped:
            info = zipped.getinfo("main.tex")
        raw = archive.read_bytes()
        name_length, extra_length = struct.unpack_from("<2H", raw, info.header_offset + 26)
        start = info.header_offset + 30 + name_length + extra_length
        compressor = zlib.compressobj(9, zlib.DEFLATED, -15)
        expected = compressor.compress(text) + compressor.flush()
        self.assertEqual(raw[start : start + info.compress_size], expected)

    def test_observed_dependency_comparison_is_conservative_about_case(self) -> None:
        self.write_file("main.aux")
        self.assertEqual(plan_cleanup(self.source, {"MAIN.AUX"}), [])
        self.assertEqual(plan_cleanup(self.source, {"sections/../main.aux"}), [])

    def test_link_rejection_names_the_path_and_the_remedy(self) -> None:
        self.write_file("figures/real.png")
        (self.source / "figures" / "link.png").symlink_to(self.source / "figures" / "real.png")
        with self.assertRaises(PreparationError) as raised:
            import_project(self.source, self.base / "import")
        message = str(raised.exception)
        self.assertIn("figures/link.png", message)
        self.assertRegex(message, "Replace it with a real copy")
        info = zipfile.ZipInfo("figures/link.png")
        info.create_system = 3
        info.external_attr = (stat.S_IFLNK | 0o600) << 16
        archive = self.make_zip([(info, b"target")])
        with self.assertRaises(PreparationError) as raised:
            import_project(archive, self.base / "import-zip")
        self.assertIn("figures/link.png", str(raised.exception))
        self.assertIn("Create the archive again", str(raised.exception))

    def test_file_that_becomes_a_link_during_the_copy_is_refused_not_followed(self) -> None:
        secret = self.base / "secret.txt"
        secret.write_text("outside the project")
        victim = self.write_file("data.tex", b"inside")
        from latexprep.workspace import project

        scan = project.folder_entries

        def scan_then_swap(*args, **kwargs):
            entries = scan(*args, **kwargs)
            victim.unlink()
            victim.symlink_to(secret)
            return entries

        with patch.object(project, "folder_entries", scan_then_swap):
            with self.assertRaisesRegex(PreparationError, "replaced by a link"):
                import_project(self.source, self.base / "import")
        self.assertFalse((self.base / "import").exists())

    def test_import_failures_are_explained_without_python_error_text(self) -> None:
        cases = (
            (
                FileNotFoundError(2, "No such file or directory", "main.tex"),
                "main.tex was not found",
            ),
            (PermissionError(13, "Permission denied", "main.tex"), "permission denied"),
            (OSError(28, "No space left on device"), "the file system reported: No space left"),
        )
        for error, expected in cases:
            with self.subTest(error=error):
                with patch("latexprep.workspace.project.source_path", side_effect=error):
                    with self.assertRaises(PreparationError) as raised:
                        import_project(self.source, self.base / "import")
                message = str(raised.exception)
                self.assertIn(expected, message)
                self.assertNotIn("[Errno", message)
        archive = self.make_zip([("main.tex", b"source")])
        with (
            patch(
                "latexprep.workspace.project.zipfile.ZipFile",
                side_effect=zipfile.BadZipFile("Bad magic"),
            ),
            self.assertRaises(PreparationError) as raised,
        ):
            import_project(archive, self.base / "import-zip")
        self.assertIn("ZIP file is damaged or incomplete", str(raised.exception))
        self.assertNotIn("Bad magic", str(raised.exception))

    def test_time_and_metadata_limits_in_messages_come_from_their_constants(self) -> None:
        self.write_file("main.tex")
        with (
            patch("latexprep.workspace.import_budget.IMPORT_TIMEOUT_SECONDS", 0.5),
            patch(
                "latexprep.workspace.import_budget.time.monotonic",
                return_value=time.monotonic() + 1000,
            ),
            self.assertRaisesRegex(PreparationError, "0.5-second"),
        ):
            import_project(self.source, self.base / "import")
        archive = self.make_zip([("main.tex", b"source")])
        data = bytearray(archive.read_bytes())
        footer = data.rfind(b"PK\x05\x06")
        struct.pack_into("<I", data, footer + 12, 3 * 1024 * 1024)
        archive.write_bytes(data)
        with (
            patch("latexprep.workspace.zip_validation.MAX_DIRECTORY_BYTES", 2 * 1024 * 1024),
            self.assertRaisesRegex(PreparationError, r"exceeds the 2 MiB limit"),
        ):
            import_project(archive, self.base / "import-zip")

    def test_unbudgeted_walks_stop_at_the_folder_depth_cap(self) -> None:
        deep = self.base / "deep"
        nested = deep.joinpath(*["d"] * (MAX_WALKED_FOLDER_LEVELS + 1))
        nested.mkdir(parents=True)
        (nested / "file.tex").write_text("x")
        with self.assertRaisesRegex(PreparationError, "nesting exceeds"):
            create_archive(deep, self.base / "deep.zip")
        self.assertFalse((self.base / "deep.zip").exists())
        with self.assertRaisesRegex(PreparationError, "nesting exceeds"):
            plan_cleanup(deep, set())
        shallow = self.base / "shallow"
        shallow.joinpath(*["d"] * (MAX_WALKED_FOLDER_LEVELS - 1)).mkdir(parents=True)
        create_archive(shallow, self.base / "shallow.zip")
        self.assertTrue((self.base / "shallow.zip").exists())

    def test_limits_reject_invalid_values(self) -> None:
        for name in ("max_files", "max_bytes", "max_depth", "max_ratio"):
            for value in (0, -1, True, 1.5):
                with self.subTest(name=name, value=value):
                    with self.assertRaisesRegex(
                        PreparationError, f"{name} must be a positive integer"
                    ):
                        kwargs: dict[str, Any] = {name: value}
                        ImportLimits(**kwargs)

    def test_limits_follow_the_job_settings(self) -> None:
        settings = load_settings(None, {"max_files": 7, "max_bytes": 4096, "max_depth": 3})
        self.assertEqual(ImportLimits.from_settings(settings), ImportLimits(7, 4096, 3))
        self.assertEqual(
            ImportLimits.from_settings(settings, max_ratio=4096), ImportLimits(7, 4096, 3, 4096)
        )
        self.assertEqual(ImportLimits.from_settings(Settings()), ImportLimits())

    def test_large_folder_files_import_as_isolated_writable_snapshots_within_limits(self) -> None:
        payload = b"%PDF-1.4\n" + (b"0123456789abcdef" * 8192)
        large = self.write_file("figures/plot.pdf", payload)
        large.chmod(0o444)
        self.addCleanup(large.chmod, 0o644)
        imported = import_project(self.source, self.base / "large-snapshot")
        copied = imported.root / "figures" / "plot.pdf"
        self.assertEqual(copied.read_bytes(), payload)
        # Snapshot must be writable and copy-on-write isolated from the original.
        copied.write_bytes(b"mutated snapshot")
        self.assertEqual(large.read_bytes(), payload)
        large.chmod(0o644)
        large.write_bytes(b"mutated original")
        self.assertEqual(copied.read_bytes(), b"mutated snapshot")
        # Byte limits still reject oversized large files before cloning.
        self.write_file("figures/plot.pdf", payload)
        with self.assertRaisesRegex(PreparationError, "size|limit|bytes"):
            import_project(
                self.source,
                self.base / "too-large",
                ImportLimits(max_bytes=len(payload) - 1),
            )

    def test_clone_fallbacks_cover_darwin_errors_and_linux_ficlone(self) -> None:
        payload = b"%PDF-1.4\n" + (b"0123456789abcdef" * 8192)
        self.write_file("figures/a.pdf", payload)
        self.write_file("figures/b.pdf", payload)

        # Darwin: unavailable fclonefileat disables cloning and falls back to streaming copies.
        with (
            patch("latexprep.workspace.project.sys.platform", "darwin"),
            patch("latexprep.workspace.project._darwin_fclonefileat", return_value=None) as lookup,
        ):
            imported = import_project(self.source, self.base / "darwin-none")
            self.assertEqual(lookup.call_count, 1)
            self.assertEqual((imported.root / "figures/a.pdf").read_bytes(), payload)
            self.assertEqual((imported.root / "figures/b.pdf").read_bytes(), payload)

        # Darwin: unsupported errno (EXDEV) falls back and disables cloning for subsequent files.
        darwin_calls = 0

        def fail_exdev(_src_fd: int, _dir_fd: int, _name: bytes, _flags: int) -> int:
            nonlocal darwin_calls
            darwin_calls += 1
            ctypes.set_errno(errno.EXDEV)
            return -1

        with (
            patch("latexprep.workspace.project.sys.platform", "darwin"),
            patch("latexprep.workspace.project._darwin_fclonefileat", return_value=fail_exdev),
        ):
            imported = import_project(self.source, self.base / "darwin-exdev")
            self.assertEqual(darwin_calls, 1)
            self.assertEqual((imported.root / "figures/a.pdf").read_bytes(), payload)
            self.assertEqual((imported.root / "figures/b.pdf").read_bytes(), payload)

        # Linux: FICLONE success writes via ioctl and charges actual cloned bytes.
        def fake_ficlone(dst_fd: int, _request: int, src_fd: int) -> int:
            os.lseek(src_fd, 0, os.SEEK_SET)
            os.write(dst_fd, os.read(src_fd, len(payload) + 1))
            return 0

        with (
            patch("latexprep.workspace.project.sys.platform", "linux"),
            patch("latexprep.workspace.project.fcntl.ioctl", side_effect=fake_ficlone) as ioctl,
        ):
            imported = import_project(self.source, self.base / "linux-ok")
            self.assertEqual(ioctl.call_count, 2)
            self.assertEqual((imported.root / "figures/a.pdf").read_bytes(), payload)
            self.assertEqual((imported.root / "figures/b.pdf").read_bytes(), payload)

        # Linux: ENOTTY disables FICLONE after the first file and copies both cleanly.
        with (
            patch("latexprep.workspace.project.sys.platform", "linux"),
            patch(
                "latexprep.workspace.project.fcntl.ioctl",
                side_effect=OSError(errno.ENOTTY, "unsupported ioctl"),
            ) as ioctl,
        ):
            imported = import_project(self.source, self.base / "linux-enotty")
            self.assertEqual(ioctl.call_count, 1)
            self.assertEqual((imported.root / "figures/a.pdf").read_bytes(), payload)
            self.assertEqual((imported.root / "figures/b.pdf").read_bytes(), payload)


if __name__ == "__main__":
    unittest.main()
