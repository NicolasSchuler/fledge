"""Unit tests for prose-twin domain models and manifest JSON validation."""

from __future__ import annotations

import json
import unittest

from latexprep.core.errors import PreparationError
from latexprep.core.report import Outcome
from latexprep.core.twin_model import (
    TWIN_MANIFEST_SCHEMA_VERSION,
    TwinAnchor,
    TwinBlock,
    TwinBlockSyncOutcome,
    TwinCommentAnchor,
    TwinExportOptions,
    TwinExportReport,
    TwinFilePatch,
    TwinFormatSpan,
    TwinManifest,
    TwinSkippedSummary,
    TwinSlot,
    TwinSourceFile,
    TwinStatusReport,
    TwinSyncReport,
    encode_manifest_json,
    manifest_from_json,
    manifest_to_json,
    normalize_for_match,
    sha256_text,
)


def _sample_manifest() -> TwinManifest:
    """Build a representative valid TwinManifest with every nested record populated."""
    raw_tex = "\\emph{Visit} \\href{https://example.org}{Example} now.% inline note\n"
    twin_orig = "Visit Example now."
    href_tex = r"\href{https://example.org}{Example}"
    href_start = raw_tex.index(href_tex)
    comment_start = raw_tex.index("% inline note")
    slot = TwinSlot(
        slot_id=0,
        kind="href",
        raw_tex=href_tex,
        token="Example",
        lead_tie=False,
        context_before="Visit ",
        context_after=" now.",
        twin_start=6,
        twin_end=13,
        tex_start=href_start,
        tex_end=href_start + len(href_tex),
        href_url="https://example.org",
    )
    fmt = TwinFormatSpan(
        fmt_group=1,
        command="emph",
        twin_start=0,
        twin_end=5,
        tex_start=0,
        tex_end=12,
    )
    comment = TwinCommentAnchor(
        tex_start=comment_start,
        tex_end=comment_start + len("% inline note"),
        raw_comment="% inline note",
        is_directive=False,
        twin_pos=18,
    )
    anchor = TwinAnchor(
        kind="label",
        raw_tex=r"\label{sec:intro}",
        tex_start=len(raw_tex),
        tex_end=len(raw_tex) + len(r"\label{sec:intro}"),
        twin_pos=18,
    )
    block = TwinBlock(
        id="B0001",
        kind="paragraph",
        syncable=True,
        non_syncable_reason=None,
        file="sections/intro.tex",
        start_offset=10,
        end_offset=10 + len(raw_tex) + len(r"\label{sec:intro}"),
        inner_start_offset=10,
        inner_end_offset=10 + len(raw_tex),
        start_line=2,
        end_line=3,
        heading_level=None,
        list_kind=None,
        list_depth=0,
        render_prefix="",
        render_suffix="",
        sentence_per_line=False,
        twin_orig=twin_orig,
        twin_norm_hash=sha256_text(normalize_for_match(twin_orig)),
        raw_tex=raw_tex,
        raw_tex_sha256=sha256_text(raw_tex),
        slots=(slot,),
        fmt_spans=(fmt,),
        comments=(comment,),
        anchors=(anchor,),
    )
    return TwinManifest(
        schema_version=TWIN_MANIFEST_SCHEMA_VERSION,
        tool_version="0.5.0",
        created_at="2026-12-11T12:00:00Z",
        source_root="/paper",
        main_file="main.tex",
        twin_path="main.twin.txt",
        twin_sha256=sha256_text("Visit Example now.\n"),
        format="txt",
        options=TwinExportOptions(
            format="txt",
            include_captions=True,
            include_footnotes=True,
            include_headings=True,
            include_lists=True,
            macros=(("tool", "Fledge"),),
        ),
        source_files={
            "main.tex": TwinSourceFile(
                sha256=sha256_text("main"), size_bytes=4, bom=False, newline_style="\n"
            ),
            "sections/intro.tex": TwinSourceFile(
                sha256=sha256_text("intro"), size_bytes=200, bom=True, newline_style="\r\n"
            ),
        },
        skipped_summary=TwinSkippedSummary(
            conditional_blocks=1, dead_regions=2, non_syncable_blocks=3
        ),
        blocks=(block,),
    )


class TwinModelTests(unittest.TestCase):
    """Serialization round-trips, validation errors and report payloads for twin models."""

    def test_manifest_json_round_trip_preserves_every_field(self) -> None:
        manifest = _sample_manifest()
        encoded = manifest_to_json(manifest)
        self.assertTrue(encoded.endswith("\n"))
        decoded = manifest_from_json(encoded)
        self.assertEqual(decoded, manifest)

    def test_normalize_for_match_applies_nfc_and_collapses_whitespace(self) -> None:
        decomposed = "Cafe\u0301   \n\t  study"
        self.assertEqual(normalize_for_match(decomposed), "Caf\u00e9 study")

    def test_manifest_from_json_rejects_invalid_json_and_schema_errors(self) -> None:
        with self.assertRaisesRegex(PreparationError, "not valid JSON"):
            manifest_from_json("{broken")

        base = _sample_manifest().to_dict()

        with self.assertRaisesRegex(PreparationError, "schema_version"):
            TwinManifest.from_dict(dict(base, schema_version=99))

        with self.assertRaisesRegex(PreparationError, "format"):
            TwinManifest.from_dict(dict(base, format="rtf"))

        with self.assertRaisesRegex(PreparationError, "unsafe path"):
            TwinManifest.from_dict(dict(base, main_file="../escape.tex"))

        source_files = base["source_files"]
        assert isinstance(source_files, dict)
        with self.assertRaisesRegex(PreparationError, "unsafe path"):
            TwinManifest.from_dict(
                dict(base, source_files={"/abs/main.tex": source_files["main.tex"]})
            )

        with self.assertRaisesRegex(PreparationError, "JSON list"):
            TwinManifest.from_dict(dict(base, blocks="not-a-list"))

        with self.assertRaisesRegex(PreparationError, "JSON object"):
            TwinManifest.from_dict(["not-an-object"])

    def test_manifest_validation_rejects_bad_nested_types(self) -> None:
        base = _sample_manifest().to_dict()
        with self.assertRaisesRegex(PreparationError, "integer"):
            TwinManifest.from_dict(dict(base, schema_version=True))

        opts = base["options"]
        assert isinstance(opts, dict)
        with self.assertRaisesRegex(PreparationError, "JSON object"):
            TwinManifest.from_dict(dict(base, options=dict(opts, macros=["not-a-dict"])))

        blocks = base["blocks"]
        assert isinstance(blocks, list)
        block0 = dict(blocks[0])
        block0["heading_level"] = "two"
        with self.assertRaisesRegex(PreparationError, "integer or null"):
            TwinManifest.from_dict(dict(base, blocks=[block0]))

        block1 = dict(blocks[0])
        slot0 = dict(block1["slots"][0], href_url=123)
        block1["slots"] = [slot0]
        with self.assertRaisesRegex(PreparationError, "string or null"):
            TwinManifest.from_dict(dict(base, blocks=[block1]))

        block2 = dict(blocks[0])
        comment0 = dict(block2["comments"][0], is_directive="no")
        block2["comments"] = [comment0]
        with self.assertRaisesRegex(PreparationError, "boolean"):
            TwinManifest.from_dict(dict(base, blocks=[block2]))

        bad_files = {
            "main.tex": {"sha256": 123, "size_bytes": 1, "bom": False, "newline_style": "\n"}
        }
        with self.assertRaisesRegex(PreparationError, "string"):
            TwinManifest.from_dict(dict(base, source_files=bad_files))

    def test_report_serialization_redacts_text_together_and_preserves_controls(self) -> None:
        credential = "SyntheticCredentialValue1234"
        export = TwinExportReport(
            outcome=Outcome.PASSED,
            main_file="main.tex",
            format="txt",
            twin_path=f"{credential}.txt",
            manifest_path="export.json",
            block_count=1,
            slot_count=0,
            source_files=("main.tex",),
            skipped_summary=TwinSkippedSummary(),
            advisories=(f"password={credential} token=passed secret=txt",),
        )
        self.assertNotIn(credential, json.dumps(export.to_dict()))
        self.assertEqual(export.to_dict()["outcome"], "passed")
        self.assertEqual(export.to_dict()["format"], "txt")
        status = TwinStatusReport(
            outcome=Outcome.ERROR,
            main_file="main.tex",
            twin_path="main.txt",
            manifest_path="export.json",
            twin_exists=True,
            twin_modified=True,
            stale_files=(credential,),
            unchanged_blocks=0,
            changed_blocks=1,
            conflict_blocks=1,
            error=f"token={credential}",
        )
        self.assertNotIn(credential, json.dumps(status.to_dict()))
        block = TwinBlockSyncOutcome(
            "B0001", 4, "main.tex", 1, 1, "conflict", twin_orig=credential, twin_edited=credential
        )
        raw_patch = TwinFilePatch("main.tex", 1, f"-% password={credential}\n+% token=diff\n")
        sync = TwinSyncReport(
            outcome=Outcome.BLOCKED,
            main_file="main.tex",
            twin_path="main.txt",
            manifest_path="export.json",
            applied=False,
            output_dir=None,
            backup_dir=None,
            patch_file=None,
            stale_files=(),
            block_outcomes=(block,),
            file_patches=(raw_patch,),
            verified_parse=True,
            verified_commands=True,
            verified_build=None,
        )
        payload = sync.to_dict()
        self.assertNotIn(credential, json.dumps(payload))
        patches = payload["file_patches"]
        assert isinstance(patches, list)
        self.assertIn("password=[REDACTED]", patches[0]["diff"])
        self.assertIn(credential, raw_patch.diff)
        self.assertEqual(block.twin_orig, credential)

    def test_report_payload_serialization_and_tier_counts(self) -> None:
        export_report = TwinExportReport(
            outcome=Outcome.PASSED,
            main_file="main.tex",
            format="txt",
            twin_path="main.twin.txt",
            manifest_path=".fledge-twin/main.json",
            block_count=4,
            slot_count=2,
            source_files=("main.tex",),
            skipped_summary=TwinSkippedSummary(dead_regions=1),
            advisories=("No .aux file found.",),
        )
        export_dict = export_report.to_dict()
        self.assertEqual(export_dict["command"], "twin export")
        self.assertEqual(export_dict["outcome"], "passed")
        self.assertEqual(export_dict["block_count"], 4)

        outcomes = (
            TwinBlockSyncOutcome("B0001", 1, "main.tex", 1, 2, "unchanged"),
            TwinBlockSyncOutcome("B0002", 2, "main.tex", 4, 5, "surgical"),
            TwinBlockSyncOutcome("B0003", 3, "main.tex", 7, 8, "tier3"),
            TwinBlockSyncOutcome(
                "B0004",
                4,
                "main.tex",
                10,
                11,
                "conflict",
                conflict_code="slot_missing",
                twin_orig="orig",
                twin_edited="edited",
                remediation="Restore slot",
            ),
        )
        sync_report = TwinSyncReport(
            outcome=Outcome.BLOCKED,
            main_file="main.tex",
            twin_path="main.twin.txt",
            manifest_path=".fledge-twin/main.json",
            applied=False,
            output_dir=None,
            backup_dir=None,
            patch_file="changes.patch",
            stale_files=(),
            block_outcomes=outcomes,
            file_patches=(TwinFilePatch("main.tex", 2, "--- a/main.tex\n+++ b/main.tex\n"),),
            verified_parse=True,
            verified_commands=True,
            verified_build=None,
            advisories=("1 conflict(s)",),
            error=None,
        )
        self.assertEqual(sync_report.tier_counts(), {1: 1, 2: 1, 3: 1, 4: 1})
        sync_dict = sync_report.to_dict()
        self.assertEqual(sync_dict["tier_counts"], {"1": 1, "2": 1, "3": 1, "4": 1})
        self.assertTrue(json.dumps(sync_dict))
        block_outcomes = sync_dict["block_outcomes"]
        assert isinstance(block_outcomes, list)
        self.assertEqual(block_outcomes[3]["conflict_code"], "slot_missing")

        status_report = TwinStatusReport(
            outcome=Outcome.ERROR,
            main_file="main.tex",
            twin_path="main.twin.txt",
            manifest_path=".fledge-twin/main.json",
            twin_exists=True,
            twin_modified=True,
            stale_files=(),
            unchanged_blocks=3,
            changed_blocks=1,
            conflict_blocks=0,
            error="Parse verification failed",
        )
        status_dict = status_report.to_dict()
        self.assertEqual(status_dict["command"], "twin status")
        self.assertTrue(status_dict["twin_modified"])
        self.assertEqual(status_dict["error"], "Parse verification failed")

    def test_manifest_validation_enforces_kinds_bounds_integrity_and_size_budget(self) -> None:
        manifest = _sample_manifest()
        with self.assertRaisesRegex(PreparationError, "bounded manifest size limit"):
            encode_manifest_json(manifest, max_bytes=16)
        self.assertGreater(len(encode_manifest_json(manifest)), 100)

        # Round-trip captured aux tables inside TwinExportOptions
        opts_with_aux = TwinExportOptions(
            format="txt",
            aux_used="main.aux",
            aux_sha256="abc",
            aux_labels=(("sec:1", "1"),),
            aux_label_families=(("sec:1", "Section"),),
            aux_label_pages=(("sec:1", "4"),),
            aux_bibcites=(("k1", "1"),),
        )
        rt = TwinExportOptions.from_dict(opts_with_aux.to_dict(), "opts")
        self.assertEqual(rt, opts_with_aux)

        base = manifest.to_dict()
        blocks = base["blocks"]
        assert isinstance(blocks, list)
        blk0 = blocks[0]
        assert isinstance(blk0, dict)

        src_files = base["source_files"]
        assert isinstance(src_files, dict)
        opts = base["options"]
        assert isinstance(opts, dict)
        cases: tuple[tuple[dict[str, object], str], ...] = (
            (dict(base, blocks=[dict(blk0, kind="bogus")]), "unsupported"),
            (dict(base, blocks=[dict(blk0, id="")]), "must not be empty"),
            (dict(base, twin_path="bad\npath.txt"), "control characters"),
            (
                dict(base, blocks=[dict(blk0, slots=[dict(blk0["slots"][0], kind="unknown")])]),
                "unsupported",
            ),
            (
                dict(
                    base,
                    blocks=[dict(blk0, slots=[dict(blk0["slots"][0], tex_start=50, tex_end=10)])],
                ),
                "invalid tex span",
            ),
            (
                dict(base, blocks=[dict(blk0, slots=[dict(blk0["slots"][0], raw_tex="wrong")])]),
                "raw_tex mismatches",
            ),
            (
                dict(base, blocks=[dict(blk0, fmt_spans=[dict(blk0["fmt_spans"][0], command="")])]),
                "must not be empty",
            ),
            (
                dict(base, blocks=[dict(blk0, anchors=[dict(blk0["anchors"][0], kind="")])]),
                "must not be empty",
            ),
            (
                dict(base, blocks=[dict(blk0, comments=[dict(blk0["comments"][0], twin_pos=999)])]),
                "out of bounds",
            ),
            (
                dict(base, blocks=[dict(blk0, anchors=[dict(blk0["anchors"][0], twin_pos=999)])]),
                "out of bounds",
            ),
            (dict(base, blocks=[dict(blk0, start_line=5, end_line=2)]), "invalid line range"),
            (dict(base, blocks=[dict(blk0, start_offset=99)]), "invalid offset ordering"),
            (dict(base, blocks=[dict(blk0, raw_tex="short")]), "length mismatches"),
            (dict(base, blocks=[dict(blk0, raw_tex_sha256="deadbeef")]), "raw_tex_sha256"),
            (
                dict(
                    base,
                    source_files={
                        **src_files,
                        "main.tex": dict(src_files["main.tex"], newline_style="\r"),
                    },
                ),
                "newline_style",
            ),
            (
                dict(
                    base,
                    source_files={
                        **src_files,
                        "main.tex": dict(src_files["main.tex"], size_bytes=-1),
                    },
                ),
                "non-negative",
            ),
            (dict(base, options=dict(opts, format="md")), "disagrees"),
            (dict(base, main_file="other.tex"), "missing from source_files"),
            (dict(base, blocks=[blk0, blk0]), "duplicate block id"),
            (dict(base, blocks=[dict(blk0, file="missing.tex")]), "unknown file"),
            (
                dict(
                    base,
                    source_files={
                        **src_files,
                        "sections/intro.tex": dict(src_files["sections/intro.tex"], size_bytes=10),
                    },
                ),
                "exceeds file size",
            ),
        )
        for mutated, pattern in cases:
            with self.subTest(pattern=pattern), self.assertRaisesRegex(PreparationError, pattern):
                TwinManifest.from_dict(mutated)


if __name__ == "__main__":
    unittest.main()
