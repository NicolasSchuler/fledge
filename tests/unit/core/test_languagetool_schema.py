"""Unit tests for LanguageTool JSON/UTF-16 schema and ``ProseCheckOptions``."""

from __future__ import annotations

import json
import unittest

from latexprep.core.errors import PreparationError, SettingsError
from latexprep.core.languagetool_schema import (
    LanguageToolMatch,
    Utf16IndexMap,
    chunk_annotated_segments,
    chunk_plain_prose,
    is_accepted_spelling_match,
    parse_languagetool_json,
    utf16_len,
    utf16_to_py_index,
)
from latexprep.core.options.online_options import OnlineOptions
from latexprep.core.options.prose_check_options import ProseCheckOptions
from latexprep.tex.prose_projection import ProseSegment


class LanguageToolSchemaTests(unittest.TestCase):
    """Verify UTF-16 offset conversion, JSON parsing and bounded paragraph chunking."""

    def test_utf16_offset_mapping_with_bmp_and_surrogate_pairs(self) -> None:
        # U+1D465 MATHEMATICAL ITALIC SMALL X takes 2 UTF-16 code units.
        text = "a\U0001d465\U0001d466z"
        self.assertEqual(utf16_len(text), 6)
        index_map = Utf16IndexMap(text)
        self.assertEqual(index_map.to_py_index(0), 0)
        self.assertEqual(index_map.to_py_index(1), 1)
        self.assertEqual(index_map.to_py_index(2), 1)
        self.assertEqual(index_map.to_py_index(3), 2)
        self.assertEqual(index_map.to_py_index(4), 2)
        self.assertEqual(index_map.to_py_index(5), 3)
        self.assertEqual(index_map.to_py_index(6), 4)
        self.assertEqual(index_map.to_py_index(99), 4)
        self.assertEqual(utf16_to_py_index("plain ascii", 6), 6)

    def test_parse_languagetool_json_valid_and_invalid(self) -> None:
        payload = json.dumps(
            {
                "software": {"version": "6.5", "premium": True},
                "language": {"detectedLanguage": {"code": "en-US"}},
                "warnings": {"incompleteResults": True, "incompleteReason": "time limit"},
                "matches": [
                    {
                        "offset": 12,
                        "length": 3,
                        "message": "Possible spelling mistake found.",
                        "shortMessage": "Spelling mistake",
                        "replacements": [{"value": "the"}, {"value": "ten"}],
                        "rule": {
                            "id": "MORFOLOGIK_RULE_EN_US",
                            "issueType": "misspelling",
                            "isPremium": True,
                            "category": {"id": "TYPOS"},
                        },
                    }
                ],
            }
        )
        parsed = parse_languagetool_json(payload)
        self.assertTrue(parsed.premium)
        self.assertEqual(parsed.software_version, "6.5")
        self.assertEqual(parsed.detected_language, "en-US")
        self.assertTrue(parsed.incomplete_results)
        self.assertEqual(parsed.incomplete_reason, "time limit")
        self.assertEqual(len(parsed.matches), 1)
        match = parsed.matches[0]
        self.assertEqual(match.offset_utf16, 12)
        self.assertEqual(match.rule_id, "MORFOLOGIK_RULE_EN_US")
        self.assertEqual(match.replacements, ("the", "ten"))
        self.assertTrue(match.is_premium)

        for bad in ("", "not-json", "[]", "{}"):
            with self.assertRaises(PreparationError):
                parse_languagetool_json(bad)

    def test_paragraph_chunking_plain_and_annotated(self) -> None:
        prose = "First paragraph here.\n\nSecond paragraph here.\n\nThird paragraph here."
        chunks = chunk_plain_prose(prose, base_offset=100, max_utf16_units=30)
        self.assertGreaterEqual(len(chunks), 2)
        for chunk in chunks:
            self.assertLessEqual(utf16_len(chunk.text), 30)
            rel = chunk.base_offset - 100
            self.assertEqual(prose[rel : rel + len(chunk.text)], chunk.text)

        segments = (
            ProseSegment("markup", "\\section{", "\n\n"),
            ProseSegment("text", "Intro"),
            ProseSegment("markup", "}\n", "\n\n"),
            ProseSegment("text", "Alpha "),
            ProseSegment("markup", "$x$", "X"),
            ProseSegment("text", " beta.\n\nGamma delta."),
        )
        full = "".join(s.raw for s in segments)
        ann_chunks = chunk_annotated_segments(segments, base_offset=50, max_utf16_units=25)
        self.assertGreaterEqual(len(ann_chunks), 2)
        for chunk in ann_chunks:
            self.assertLessEqual(utf16_len(chunk.raw_text), 25)
            rel = chunk.base_offset - 50
            self.assertEqual(full[rel : rel + len(chunk.raw_text)], chunk.raw_text)
            # Wire annotation scrubs markup to spaces/newlines while keeping exact UTF-16 length.
            wire_rebuilt = "".join(
                entry.get("text") or entry.get("markup") or "" for entry in chunk.annotation
            )
            self.assertEqual(utf16_len(wire_rebuilt), utf16_len(chunk.raw_text))
            for entry in chunk.annotation:
                if "markup" in entry:
                    self.assertTrue(set(entry["markup"]) <= {" ", "\n"})

    def test_annotated_markup_scrubbing_preserves_surrogate_utf16_offsets_and_visible_slice(
        self,
    ) -> None:
        # Supplementary math symbol inside markup takes 2 UTF-16 units; scrubbed markup
        # must expand to 2 spaces so offsets into visible prose remain exact.
        segments = (
            ProseSegment("markup", "$\\alpha \\cite{secret_key} \U0001d465$", "X"),
            ProseSegment("text", " teh "),
            ProseSegment("markup", "\\includegraphics{private/path.pdf}", ""),
            ProseSegment("text", "end."),
        )
        chunks = chunk_annotated_segments(segments, base_offset=0, max_utf16_units=200)
        self.assertEqual(len(chunks), 1)
        chunk = chunks[0]
        wire = json.dumps({"annotation": list(chunk.annotation)})
        self.assertNotIn("secret_key", wire)
        self.assertNotIn("private/path.pdf", wire)
        self.assertNotIn("\\alpha", wire)

        wire_concat = "".join(
            entry.get("text") or entry.get("markup") or "" for entry in chunk.annotation
        )
        self.assertEqual(utf16_len(wire_concat), utf16_len(chunk.raw_text))
        # LanguageTool reports the UTF-16 offset of "teh" against the wire string.
        teh_wire_u16 = utf16_len(wire_concat[: wire_concat.index("teh")])
        index_map = Utf16IndexMap(chunk.raw_text)
        py_start = index_map.to_py_index(teh_wire_u16, strict=True)
        py_end = index_map.to_py_index(teh_wire_u16 + 3, strict=True)
        self.assertEqual(chunk.raw_text[py_start:py_end], "teh")
        self.assertEqual(chunk.visible_slice(py_start, py_end), "teh")
        # A span overlapping markup is never returned by visible_slice.
        self.assertIsNone(chunk.visible_slice(0, py_end))

    def test_is_accepted_spelling_match_sentence_initial_semantics(self) -> None:
        spelling = LanguageToolMatch(
            offset_utf16=0,
            length_utf16=5,
            message="Spelling",
            short_message="",
            rule_id="MORFOLOGIK_RULE_EN_US",
            category_id="TYPOS",
            issue_type="misspelling",
            replacements=(),
        )
        grammar = LanguageToolMatch(
            offset_utf16=0,
            length_utf16=5,
            message="Grammar",
            short_message="",
            rule_id="SOME_GRAMMAR",
            category_id="GRAMMAR",
            issue_type="grammar",
            replacements=(),
        )
        accepted = frozenset({"ablation", "LaTeX", "iPhone", "x"})
        self.assertTrue(is_accepted_spelling_match(spelling, "ablation", accepted))
        self.assertTrue(is_accepted_spelling_match(spelling, "Ablation", accepted))
        self.assertFalse(is_accepted_spelling_match(spelling, "ABLATION", accepted))
        self.assertTrue(is_accepted_spelling_match(spelling, "LaTeX", accepted))
        self.assertFalse(is_accepted_spelling_match(spelling, "latex", accepted))
        self.assertFalse(is_accepted_spelling_match(spelling, "IPhone", accepted))
        self.assertFalse(is_accepted_spelling_match(spelling, "X", accepted))
        self.assertFalse(is_accepted_spelling_match(grammar, "ablation", accepted))


class ProseAndOnlineOptionTests(unittest.TestCase):
    """Validate ``[prose_checks]`` and ``[online_checks]`` LanguageTool settings."""

    def test_prose_options_validation_and_readability_flag(self) -> None:
        opts = ProseCheckOptions(
            linters=("typos", "vale", "harper-cli", "hunspell", "proselint", "diction"),
            language="en-GB",
            accept_words=("ablation", "LaTeX"),
            reject_words=("utilize",),
            style_max_sentence_words=35,
            languagetool_level="academic",
        )
        self.assertTrue(opts.readability_enabled)
        self.assertFalse(ProseCheckOptions().readability_enabled)
        self.assertTrue(ProseCheckOptions(check_readability=True).readability_enabled)

        with self.assertRaises(SettingsError):
            ProseCheckOptions(accept_words=("foo",), reject_words=("foo",))
        with self.assertRaises(SettingsError):
            ProseCheckOptions(languagetool_enabled_only=True)
        with self.assertRaises(SettingsError):
            ProseCheckOptions(
                languagetool_enabled_only=True,
                languagetool_enabled_rules=("RULE_A",),
                languagetool_disabled_rules=("RULE_B",),
            )
        with self.assertRaises(SettingsError):
            ProseCheckOptions(
                harper_ignore_rules=("SpellCheck",), harper_only_rules=("SpellCheck",)
            )
        with self.assertRaises(SettingsError):
            ProseCheckOptions(proselint_max_errors=0)

    def test_online_languagetool_server_url_validation(self) -> None:
        ok_loopback = OnlineOptions(
            online=True,
            online_languagetool=True,
            languagetool_server_url="http://127.0.0.1:8081/v2/check",
        )
        self.assertFalse(ok_loopback.reads_bibliography)
        OnlineOptions(languagetool_server_url="http://localhost:8081/v2/check")
        OnlineOptions(languagetool_server_url="https://lt.example.org/v2/check")

        for bad in (
            "http://api.languagetoolplus.com/v2/check",
            "http://192.168.1.5:8081/v2/check",
            "https://user:pass@api.languagetoolplus.com/v2/check",
            "https://api.languagetoolplus.com/v2/check?apiKey=secret",
            "ftp://127.0.0.1/v2/check",
        ):
            with self.assertRaises(SettingsError, msg=bad):
                OnlineOptions(languagetool_server_url=bad)

    def test_malformed_match_objects_and_minimum_utf16_chunk_bound(self) -> None:
        for bad_payload in ('{"matches": [{}]}', '{"matches": ["not-an-object"]}'):
            with self.subTest(payload=bad_payload), self.assertRaises(PreparationError):
                parse_languagetool_json(bad_payload)

        with self.assertRaises(ValueError):
            chunk_plain_prose("\U0001f600", max_utf16_units=1)
        with self.assertRaises(ValueError):
            chunk_annotated_segments((ProseSegment("text", "\U0001f600"),), max_utf16_units=1)
        chunks = chunk_plain_prose("\U0001f600", max_utf16_units=2)
        self.assertEqual(len(chunks), 1)
        self.assertEqual(utf16_len(chunks[0].text), 2)

        with self.assertRaises(SettingsError):
            ProseCheckOptions(accept_words=("line1\nline2",))
        with self.assertRaises(SettingsError):
            ProseCheckOptions(reject_words=("bad\rword",))
        with self.assertRaises(SettingsError):
            ProseCheckOptions(
                harper_ignore_rules=("AvoidContractions",),
                harper_enable_rules=("AvoidContractions",),
            )
        with self.assertRaises(SettingsError):
            ProseCheckOptions(
                proselint_disabled_checks=("typography",),
                proselint_enabled_checks=("typography",),
            )
        with self.assertRaises(SettingsError):
            ProseCheckOptions(diction_no_default_file=True)
        with self.assertRaises(SettingsError):
            OnlineOptions(languagetool_preferred_variants=("en-US",))
        # Valid Tier 2 options and readability triggers.
        t2 = ProseCheckOptions(
            harper_enable_rules=("AvoidContractions",),
            hunspell_warn_rare_words=True,
            typos_corrections=(("hte", "the"),),
            proselint_disabled_checks=("typography",),
            proselint_enabled_checks=("typography.symbols.curly_quotes",),
            diction_phrase_file="phrases.txt",
            diction_no_default_file=True,
            style_max_passive_pct=25.0,
            style_max_avg_sentence_words=24.0,
        )
        self.assertTrue(t2.readability_enabled)
        self.assertTrue(ProseCheckOptions(style_max_passive_pct=20.0).readability_enabled)
        self.assertTrue(ProseCheckOptions(style_max_avg_sentence_words=22.0).readability_enabled)
        auto_lt = OnlineOptions(
            languagetool_auto_detect_language=True,
            languagetool_preferred_variants=("en-US", "de-DE"),
        )
        self.assertTrue(auto_lt.languagetool_auto_detect_language)
