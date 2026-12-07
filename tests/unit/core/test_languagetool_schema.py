"""Unit tests for LanguageTool JSON/UTF-16 schema and ``ProseCheckOptions``."""

from __future__ import annotations

import json
import unittest

from latexprep.core.errors import PreparationError, SettingsError
from latexprep.core.languagetool_schema import (
    Utf16IndexMap,
    chunk_annotated_segments,
    chunk_plain_prose,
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
            rebuilt = "".join(
                entry.get("text") or entry.get("markup") or "" for entry in chunk.annotation
            )
            self.assertEqual(rebuilt, chunk.raw_text)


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
