"""Security and allowlist validation tests for prose-linter config staging."""

from __future__ import annotations

import json
import tempfile
import unittest
from importlib import resources
from pathlib import Path

from latexprep.checks.style._prose_config import (
    _filter_typos_table,
    _toml_value,
    diction_language,
    harper_dialect,
    hunspell_default_dict,
    load_shared_wordlists,
    read_bounded_bytes,
    read_bounded_text,
    stage_diction_phrase_file,
    stage_hunspell_workspace,
    stage_proselint_config,
    stage_typos_config,
    typos_locale,
)
from latexprep.checks.style._vale_config import (
    _copy_validated_vale_tree,
    _expand_simple_braces,
    _strip_yaml_inline_comment,
    _vale_section_applies,
    stage_vale_workspace,
    validate_vale_yaml_bytes,
)
from latexprep.core.errors import PreparationError
from latexprep.core.options.prose_check_options import ProseCheckOptions


class ProseConfigSecurityTests(unittest.TestCase):
    """Verify Tier 2 allowlist validation and symlink/path refusals."""

    def test_typos_toml_and_pyproject_extract_defaults_and_strip_unsafe_sections(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root, work = Path(tmp) / "proj", Path(tmp) / "work"
            root.mkdir()
            work.mkdir()
            (root / "pyproject.toml").write_text(
                '[tool.typos.files]\nextend-exclude = ["*.txt"]\n'
                '[tool.typos.default]\ncheck-file = false\nlocale = "en-gb"\n'
                '[tool.typos.default.extend-words]\nfooo = "fooo"\n',
                encoding="utf-8",
            )
            cfg, warnings = stage_typos_config(
                root, work, ProseCheckOptions(language="en-US"), ("ablation",)
            )
            text = cfg.read_text(encoding="utf-8")
            self.assertIn('locale = "en-gb"', text)
            self.assertIn('"fooo" = "fooo"', text)
            self.assertIn('"ablation" = "ablation"', text)
            self.assertNotIn("check-file", text)
            self.assertNotIn("extend-exclude", text)
            self.assertTrue(any("files" in w for w in warnings))
            self.assertTrue(any("check-file" in w for w in warnings))

    def test_vale_ini_refuses_unsafe_sections_directives_and_tengo_scripts(self) -> None:
        unsafe_inis = (
            "[formats]\ntex = md\n",
            "[Asciidoctor]\nfoo = bar\n",
            "[Sphinx]\nfoo = bar\n",
            "Transform = evil.xsl\n[*.txt]\nBasedOnStyles = Vale\n",
            "StylesPath = ../outside\n[*.txt]\nBasedOnStyles = Vale\n",
            "StylesPath = /etc\n[*.txt]\nBasedOnStyles = Vale\n",
            "[*.txt]\nLang = de\nBasedOnStyles = Vale\n",
        )
        for content in unsafe_inis:
            with tempfile.TemporaryDirectory() as tmp:
                root, work = Path(tmp) / "proj", Path(tmp) / "work"
                root.mkdir()
                work.mkdir()
                (root / ".vale.ini").write_text(content, encoding="utf-8")
                with self.assertRaises(PreparationError, msg=content):
                    stage_vale_workspace(root, work, ProseCheckOptions(), ())

        # Refuse extends: script (Tengo) inside staged style YAML.
        with tempfile.TemporaryDirectory() as tmp:
            root, work = Path(tmp) / "proj", Path(tmp) / "work"
            (root / "styles" / "Evil").mkdir(parents=True)
            work.mkdir()
            (root / ".vale.ini").write_text(
                "StylesPath = styles\nPackages = Google\n[*.txt]\nBasedOnStyles = Evil\n",
                encoding="utf-8",
            )
            (root / "styles" / "Evil" / "Run.yml").write_text(
                "extends: script\nmessage: nope\nscript: |\n  os.exec()\n",
                encoding="utf-8",
            )
            with self.assertRaises(PreparationError):
                stage_vale_workspace(root, work, ProseCheckOptions(), ())

        # Refuse dicpath escaping StylesPath inside staged style YAML.
        with tempfile.TemporaryDirectory() as tmp:
            root, work = Path(tmp) / "proj", Path(tmp) / "work"
            (root / "styles" / "BadSpell").mkdir(parents=True)
            work.mkdir()
            (root / ".vale.ini").write_text(
                "StylesPath = styles\n[*.txt]\nBasedOnStyles = BadSpell\n",
                encoding="utf-8",
            )
            (root / "styles" / "BadSpell" / "Spell.yml").write_text(
                "extends: spelling\ndicpath: ../../etc\n",
                encoding="utf-8",
            )
            with self.assertRaises(PreparationError):
                stage_vale_workspace(root, work, ProseCheckOptions(), ())

        # Valid project .vale.ini strips Packages and stages safe YAML cleanly.
        with tempfile.TemporaryDirectory() as tmp:
            root, work = Path(tmp) / "proj", Path(tmp) / "work"
            (root / "styles" / "Academic").mkdir(parents=True)
            work.mkdir()
            (root / ".vale.ini").write_text(
                "StylesPath = styles\nPackages = proselint\n[*.txt]\nBasedOnStyles = Academic\n",
                encoding="utf-8",
            )
            (root / "styles" / "Academic" / "Weasel.yml").write_text(
                "extends: existence\nmessage: Avoid '%s'.\nlevel: warning\ntokens:\n  - clearly\n",
                encoding="utf-8",
            )
            ini, warnings = stage_vale_workspace(root, work, ProseCheckOptions(), ("ablation",))
            ini_text = ini.read_text(encoding="utf-8")
            self.assertNotIn("Packages", ini_text)
            self.assertIn("BasedOnStyles = Vale, Academic", ini_text)
            self.assertTrue((work / "vale-styles" / "Academic" / "Weasel.yml").is_file())
            self.assertTrue(any("Packages" in w for w in warnings))

    def test_proselint_config_rejects_bad_keys_and_zero_max_errors(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root, work = Path(tmp) / "proj", Path(tmp) / "work"
            root.mkdir()
            work.mkdir()
            (root / "proselint.json").write_text(json.dumps({"max_errors": 0}), encoding="utf-8")
            with self.assertRaises(PreparationError):
                stage_proselint_config(root, work, ProseCheckOptions())

            (root / "proselint.json").write_text(json.dumps({"unknown_key": 1}), encoding="utf-8")
            with self.assertRaises(PreparationError):
                stage_proselint_config(root, work, ProseCheckOptions())

            (root / "proselint.json").write_text(
                json.dumps({"max_errors": 50, "checks": {"cliches.hell": False}}),
                encoding="utf-8",
            )
            cfg, _ = stage_proselint_config(
                root,
                work,
                ProseCheckOptions(proselint_disabled_checks=("typography.symbols",)),
            )
            loaded = json.loads(cfg.read_text(encoding="utf-8"))
            self.assertEqual(loaded["max_errors"], 50)
            self.assertFalse(loaded["checks"]["cliches.hell"])
            self.assertFalse(loaded["checks"]["typography.symbols"])

    def test_wordlist_and_diction_phrase_path_confinement(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root, work = Path(tmp) / "proj", Path(tmp) / "work"
            root.mkdir()
            work.mkdir()
            outside = Path(tmp) / "secret.txt"
            outside.write_text("secret\n", encoding="utf-8")
            (root / "link.txt").symlink_to(outside)

            words, warnings = load_shared_wordlists(
                root, ProseCheckOptions(accept_wordlists=("../secret.txt", "link.txt"))
            )
            self.assertEqual(words, ())
            self.assertEqual(len(warnings), 2)

            with self.assertRaises(PreparationError):
                stage_diction_phrase_file(
                    root, work, ProseCheckOptions(diction_phrase_file="../secret.txt")
                )
            with self.assertRaises(PreparationError):
                stage_diction_phrase_file(
                    root, work, ProseCheckOptions(diction_phrase_file="link.txt")
                )

    def test_bundled_fledge_academic_vale_style_cannot_be_shadowed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root, work = Path(tmp) / "proj", Path(tmp) / "work"
            (root / "styles" / "FledgeAcademic").mkdir(parents=True)
            work.mkdir()
            (root / ".vale.ini").write_text(
                "StylesPath = styles\n[*.txt]\nBasedOnStyles = FledgeAcademic\n",
                encoding="utf-8",
            )
            (root / "styles" / "FledgeAcademic" / "Wordiness.yml").write_text(
                "extends: existence\nmessage: SHADOWED\ntokens:\n  - hello\n",
                encoding="utf-8",
            )
            ini, warnings = stage_vale_workspace(
                root, work, ProseCheckOptions(vale_styles=("Vale", "FledgeAcademic")), ()
            )
            self.assertIn("BasedOnStyles = Vale, FledgeAcademic", ini.read_text(encoding="utf-8"))
            staged_wordiness = (
                work / "vale-styles" / "FledgeAcademic" / "Wordiness.yml"
            ).read_text(encoding="utf-8")
            self.assertNotIn("SHADOWED", staged_wordiness)
            self.assertIn("in order to", staged_wordiness)
            self.assertEqual(warnings, [])

    def test_bundled_fledge_academic_rules_stage_validate_and_credit_their_sources(self) -> None:
        style = resources.files("latexprep") / "vale_styles" / "FledgeAcademic"
        rules = sorted(entry.name for entry in style.iterdir() if entry.name.endswith(".yml"))
        notice = (style / "NOTICE").read_text(encoding="utf-8")
        with tempfile.TemporaryDirectory() as tmp:
            root, work = Path(tmp) / "proj", Path(tmp) / "work"
            root.mkdir()
            work.mkdir()
            stage_vale_workspace(
                root, work, ProseCheckOptions(vale_styles=("Vale", "FledgeAcademic")), ()
            )
            staged = work / "vale-styles" / "FledgeAcademic"
            self.assertEqual(sorted(path.name for path in staged.iterdir()), rules)
            # Copying the bundled style (including NOTICE) as a custom style also stages cleanly.
            custom = root / "styles" / "CustomAcademic"
            custom.mkdir(parents=True)
            (custom / "NOTICE").write_text(notice, encoding="utf-8")
            (custom / "Wordiness.yml").write_bytes((style / "Wordiness.yml").read_bytes())
            work2 = Path(tmp) / "work2"
            work2.mkdir()
            stage_vale_workspace(
                root,
                work2,
                ProseCheckOptions(
                    vale_styles=("CustomAcademic",), vale_styles_path=str(root / "styles")
                ),
                (),
            )
            self.assertEqual(
                sorted(path.name for path in (work2 / "vale-styles" / "CustomAcademic").iterdir()),
                ["Wordiness.yml"],
            )
        for name in rules:
            with self.subTest(rule=name):
                raw = (style / name).read_bytes()
                validate_vale_yaml_bytes(raw, name)
                self.assertNotIn(b"\ntests:", raw)
                if b"adapted from" in raw.lower():
                    self.assertIn(name, notice)

    def test_vale_yaml_bypass_forms_intermediate_symlinks_regex_escape_and_tex_sections(
        self,
    ) -> None:
        # 1. Quoted, escaped, flow-style, tagged, multiline, duplicate and script-key bypasses.
        bypasses = (
            'extends: "script"\nscript: evil.tengo\n',
            "extends: 'script'\n",
            '"extends": script\n',
            '"ext\\x65nds": "scr\\x69pt"\n',
            "extends: existence\nextends: script\n",
            "extends: &a existence\n",
            "extends: *a\n",
            "? extends\n: script\n",
            "%YAML 1.2\n---\nextends: existence\n",
            "---\nextends: existence\n---\nextends: script\n",
            "\textends: existence\n",
            "message: missing extends\n",
            "{extends: script, message: hi}\n",
            "extends: !!str script\n",
            "extends:\n  script\n",
            "extends: existence\nscript: sneaky.tengo\n",
            'extends: spelling\ndicpath: "/etc/passwd"\n',
            '{extends: spelling, dicpath: "../escape"}\n',
            "extends: spelling\ndicpath:\n  ../../etc\n",
        )
        for yaml_body in bypasses:
            with self.subTest(yaml=yaml_body), tempfile.TemporaryDirectory() as tmp:
                root, work = Path(tmp) / "proj", Path(tmp) / "work"
                (root / "styles" / "Evil").mkdir(parents=True)
                work.mkdir()
                (root / ".vale.ini").write_text(
                    "StylesPath = styles\n[*.tex]\nBasedOnStyles = Evil\n", encoding="utf-8"
                )
                (root / "styles" / "Evil" / "Rule.yml").write_text(yaml_body, encoding="utf-8")
                with self.assertRaises(PreparationError):
                    stage_vale_workspace(root, work, ProseCheckOptions(), ())

        # Indented regexes with &, *, quotes and escapes (as in Google/write-good styles) pass.
        legit_yaml = (
            "---\n"
            "extends: substitution\n"
            'message: "Use %s instead of %s."\n'
            "level: warning\n"
            "swap:\n"
            '  "tap (?:&|and) hold": touch and hold\n'
            "  '\\b(?:eg|e\\.g\\.)': for example\n"
        )
        validate_vale_yaml_bytes(legit_yaml.encode("utf-8"), "GoogleSample.yml")

        # 2. Intermediate symlink in styles/config/vocabularies is refused.
        with tempfile.TemporaryDirectory() as tmp:
            root, work = Path(tmp) / "proj", Path(tmp) / "work"
            outside = Path(tmp) / "outside_vocabs" / "Custom"
            outside.mkdir(parents=True)
            (outside / "accept.txt").write_text("foo\n", encoding="utf-8")
            styles = Path(tmp) / "local_styles"
            (styles / "config").mkdir(parents=True)
            (styles / "config" / "vocabularies").symlink_to(outside.parent)
            root.mkdir()
            work.mkdir()
            (root / ".vale.ini").write_text("Vocab = Custom\n", encoding="utf-8")
            with self.assertRaises(PreparationError):
                stage_vale_workspace(
                    root, work, ProseCheckOptions(vale_styles_path=str(styles)), ()
                )

        # 3. Regex metacharacters escaped in accept/reject, and [*.tex]/[*.{md,tex}] honoured.
        with tempfile.TemporaryDirectory() as tmp:
            root, work = Path(tmp) / "proj", Path(tmp) / "work"
            (root / "styles" / "Paper").mkdir(parents=True)
            work.mkdir()
            (root / "styles" / "Paper" / "Simple.yml").write_text(
                "extends: existence\nmessage: hi\ntokens:\n  - foo\n", encoding="utf-8"
            )
            (root / ".vale.ini").write_text(
                "StylesPath = styles\n"
                "[*.{md,tex}]\nBasedOnStyles = Paper\nPaper.Simple = warning\n"
                "[*.rst]\nBasedOnStyles = Vale\n",
                encoding="utf-8",
            )
            ini, warnings = stage_vale_workspace(
                root,
                work,
                ProseCheckOptions(reject_words=("foo[bar]",)),
                ("C++", "A(B)", "ablation"),
            )
            ini_text = ini.read_text(encoding="utf-8")
            self.assertIn("BasedOnStyles = Vale, Paper", ini_text)
            self.assertIn("Paper.Simple = warning", ini_text)
            self.assertTrue(any("[*.rst]" in w for w in warnings))
            accept = (work / "vale-styles/config/vocabularies/Fledge/accept.txt").read_text(
                encoding="utf-8"
            )
            reject = (work / "vale-styles/config/vocabularies/Fledge/reject.txt").read_text(
                encoding="utf-8"
            )
            self.assertIn(r"C\+\+", accept)
            self.assertIn(r"A\(B\)", accept)
            self.assertIn("[Aa]blation", accept)
            self.assertIn(r"foo\[bar\]", reject)

    def test_malformed_utf8_recursion_and_hunspell_selective_staging(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root, work = Path(tmp) / "proj", Path(tmp) / "work"
            root.mkdir()
            work.mkdir()
            # Latin-1 pyproject.toml and deeply nested JSON raise PreparationError cleanly.
            (root / "pyproject.toml").write_bytes(b"title = 'caf\xe9'\n")
            with self.assertRaises(PreparationError):
                stage_typos_config(root, work, ProseCheckOptions(), ())
            (root / "pyproject.toml").unlink()

            (root / "proselint.json").write_text("[" * 25_000 + "]" * 25_000, encoding="utf-8")
            with self.assertRaises(PreparationError):
                stage_proselint_config(root, work, ProseCheckOptions())

            # Hunspell ignores unrelated oversized .dic while staging selected en_US pair.
            dicts_dir = Path(tmp) / "dicts"
            dicts_dir.mkdir()
            (dicts_dir / "en_US.dic").write_text("1\nhello\n", encoding="utf-8")
            (dicts_dir / "en_US.aff").write_text("SET UTF-8\n", encoding="utf-8")
            with (dicts_dir / "unrelated.dic").open("wb") as handle:
                handle.truncate(17 * 1024 * 1024)
            hunspell_work = work / "hunspell"
            hunspell_work.mkdir()
            staged = stage_hunspell_workspace(
                hunspell_work,
                ProseCheckOptions(language="en-US", hunspell_dictionary_paths=(str(dicts_dir),)),
                (),
            )
            self.assertTrue((work / "hunspell" / "hunspell-dicts" / "en_US.dic").is_file())
            self.assertFalse((work / "hunspell" / "hunspell-dicts" / "unrelated.dic").exists())
            self.assertEqual(staged.dictionaries, ("en_US",))

    def test_vale_sync_metadata_ignored_and_user_fallbacks_stage_safely(self) -> None:
        from unittest.mock import patch

        with tempfile.TemporaryDirectory() as tmp:
            fake_home = Path(tmp) / "home"
            root, work = Path(tmp) / "proj", Path(tmp) / "work"
            root.mkdir()
            work.mkdir()
            # Vale sync style with meta.json, README.md, LICENSE and a valid rule.
            style = fake_home / ".local" / "share" / "vale" / "styles" / "write-good"
            style.mkdir(parents=True)
            (style / "meta.json").write_text('{"name": "write-good"}\n', encoding="utf-8")
            (style / "README.md").write_text("# write-good\n", encoding="utf-8")
            (style / "LICENSE").write_text("MIT\n", encoding="utf-8")
            (style / "Weasel.yml").write_text(
                "extends: existence\nmessage: Avoid '%s'.\n"
                "level: suggestion\ntokens:\n  - clearly\n",
                encoding="utf-8",
            )
            # macOS user Hunspell directory with en_US pair.
            spelling = fake_home / "Library" / "Spelling"
            spelling.mkdir(parents=True)
            (spelling / "en_US.dic").write_text("1\nhello\n", encoding="utf-8")
            (spelling / "en_US.aff").write_text("SET UTF-8\n", encoding="utf-8")

            with patch("pathlib.Path.home", return_value=fake_home):
                # .DS_Store and meta.json inside fallback style dir are ignored; missing style
                # emits a warning; project-vendored style takes precedence over ~/.local/share.
                g_style = fake_home / ".local" / "share" / "vale" / "styles" / "Google"
                g_style.mkdir(parents=True)
                (g_style / ".DS_Store").write_bytes(b"\x00\x00\x00\x01Bud1")
                (g_style / "meta.json").write_text('{"name": "Google"}\n', encoding="utf-8")
                (g_style / "Weasel.yml").write_text(
                    "extends: existence\nmessage: Avoid '%s'.\n"
                    "level: suggestion\ntokens:\n  - simply\n",
                    encoding="utf-8",
                )
                proj_style = root / "styles" / "write-good"
                proj_style.mkdir(parents=True)
                (proj_style / "Weasel.yml").write_text(
                    "extends: existence\nmessage: Project override '%s'.\n"
                    "level: warning\ntokens:\n  - obviously\n",
                    encoding="utf-8",
                )
                (root / ".vale.ini").write_text(
                    "StylesPath = styles\n[*.txt]\nBasedOnStyles = write-good\n",
                    encoding="utf-8",
                )
                ini, warnings = stage_vale_workspace(
                    root,
                    work / "vale",
                    ProseCheckOptions(vale_styles=("Vale", "write-good", "Google", "NotInstalled")),
                    (),
                )
                ini_text = ini.read_text(encoding="utf-8")
                self.assertIn("BasedOnStyles = Vale, write-good, Google", ini_text)
                self.assertNotIn("NotInstalled", ini_text)
                staged_rule = (
                    work / "vale" / "vale-styles" / "write-good" / "Weasel.yml"
                ).read_text(encoding="utf-8")
                self.assertIn("Project override", staged_rule)
                self.assertTrue((work / "vale" / "vale-styles" / "Google" / "Weasel.yml").is_file())
                self.assertFalse((work / "vale" / "vale-styles" / "Google" / "meta.json").exists())
                self.assertFalse((work / "vale" / "vale-styles" / "Google" / ".DS_Store").exists())
                self.assertTrue(any("NotInstalled" in w for w in warnings))

                # Incomplete .dic-only pair in first dir is skipped in favor of complete pair.
                broken = fake_home / "broken_dicts"
                broken.mkdir()
                (broken / "en_US.dic").write_text("1\norphan\n", encoding="utf-8")
                hw = work / "hunspell-auto"
                hw.mkdir()
                staged = stage_hunspell_workspace(
                    hw,
                    ProseCheckOptions(
                        language="en-US",
                        hunspell_dictionary_paths=(str(broken), str(spelling)),
                    ),
                    (),
                )
                self.assertEqual(
                    (hw / "hunspell-dicts" / "en_US.dic").read_text(encoding="utf-8"),
                    "1\nhello\n",
                )
                self.assertTrue((hw / "hunspell-dicts" / "en_US.aff").is_file())
                self.assertIn(str(hw / "hunspell-dicts"), staged.dicpath)

    def test_prose_config_helpers_and_validation_edges(self) -> None:
        self.assertEqual(
            (typos_locale("fr-CA"), typos_locale("en-IE"), harper_dialect("fr-FR")),
            ("en", "en", "us"),
        )
        self.assertEqual(
            (
                hunspell_default_dict("fr"),
                hunspell_default_dict("xx"),
                diction_language("en-GB"),
                diction_language("fr-FR"),
            ),
            ("fr_FR", "xx", "en_GB", "C"),
        )
        self.assertEqual(
            (_toml_value(False), _toml_value(["a", "b"]), _toml_value(123)),
            ("false", '["a", "b"]', None),
        )
        with self.assertRaises(PreparationError):
            _filter_typos_table("t.toml", "bad")
        with self.assertRaises(PreparationError):
            _filter_typos_table("t.toml", {"default": "bad"})
        _, warns = _filter_typos_table("t.toml", {"default": {"unknown-key": 1}})
        self.assertTrue(any("disallowed" in w for w in warns))

        with tempfile.TemporaryDirectory() as tmp:
            root, work = Path(tmp) / "proj", Path(tmp) / "work"
            root.mkdir()
            work.mkdir()
            nul = root / "nul.txt"
            nul.write_bytes(b"a\x00b")
            with self.assertRaises(PreparationError):
                read_bounded_text(nul, 100, "nul")
            with self.assertRaises(PreparationError):
                read_bounded_bytes(nul, 1, "big")
            with self.assertRaises(PreparationError):
                read_bounded_bytes(root / "missing.txt", 100, "missing")
            with self.assertRaises(PreparationError):
                stage_diction_phrase_file(
                    root, work, ProseCheckOptions(diction_phrase_file="missing.txt")
                )
            big = root / "big.txt"
            big.write_bytes(b"x" * (600 * 1024))
            with self.assertRaises(PreparationError):
                stage_diction_phrase_file(
                    root, work, ProseCheckOptions(diction_phrase_file="big.txt")
                )
            (root / "pyproject.toml").write_text("[project]\nname = 'x'\n", encoding="utf-8")
            _, tw = stage_typos_config(root, work, ProseCheckOptions(), ())
            self.assertEqual(tw, [])
            (root / "typos.toml").write_text("[broken", encoding="utf-8")
            with self.assertRaises(PreparationError):
                stage_typos_config(root, work, ProseCheckOptions(), ())
            (root / ".proselintrc.json").write_text("[]", encoding="utf-8")
            with self.assertRaises(PreparationError):
                stage_proselint_config(root, work, ProseCheckOptions())
            (root / ".proselintrc.json").write_text('{"checks": {"a": 1}}', encoding="utf-8")
            with self.assertRaises(PreparationError):
                stage_proselint_config(root, work, ProseCheckOptions())
            with self.assertRaises(PreparationError):
                stage_hunspell_workspace(
                    work,
                    ProseCheckOptions(hunspell_dictionary_paths=(str(root / "no_dir"),)),
                    (),
                )
            (root / "w.txt").write_text("alpha\nbeta\n", encoding="utf-8")
            words, _ = load_shared_wordlists(
                root, ProseCheckOptions(accept_words=("alpha",), accept_wordlists=("w.txt",))
            )
            self.assertEqual(words, ("alpha", "beta"))

    def test_vale_config_validation_and_staging_edges(self) -> None:
        self.assertEqual(_strip_yaml_inline_comment("# whole"), "")
        self.assertEqual(_strip_yaml_inline_comment("existence # tail"), "existence")
        self.assertFalse(_vale_section_applies("__root__"))
        self.assertLessEqual(len(_expand_simple_braces("{a,b,c,d,e,f}{1,2,3,4,5,6}")), 36)
        for bad_bytes in (
            b"extends: existence\x00\n",
            b"\xff\xfe",
            b'extends: "unclosed\n',
            b"extends: foo'bar\n",
            b"extends:existence\n",
            b"extends: existence\nmessage: !!str bad\n",
            b"extends: existence\ndicpath: local\n  extra\n",
        ):
            with self.subTest(bad=bad_bytes), self.assertRaises(PreparationError):
                validate_vale_yaml_bytes(bad_bytes, "Bad.yml")
        validate_vale_yaml_bytes(
            b"# leading comment\nextends: existence # ok\ndicpath: local/dict\n", "Good.yml"
        )

        with tempfile.TemporaryDirectory() as tmp:
            root, work = Path(tmp) / "proj", Path(tmp) / "work"
            root.mkdir()
            work.mkdir()
            with self.assertRaises(PreparationError):
                _copy_validated_vale_tree(
                    root / "missing", work / "out", source_root=root, budget=[0, 0]
                )
            style_dir = root / "styles" / "Custom"
            (style_dir / "nested").mkdir(parents=True)
            (style_dir / "nested" / "Rule.yml").write_text(
                "extends: existence\ntokens:\n  - foo\n", encoding="utf-8"
            )
            _copy_validated_vale_tree(
                style_dir, work / "nested_ok", source_root=root, budget=[0, 0]
            )
            (style_dir / "bad.sh").write_text("echo hi\n", encoding="utf-8")
            with self.assertRaises(PreparationError):
                _copy_validated_vale_tree(
                    style_dir, work / "bad_ext", source_root=root, budget=[0, 0]
                )
            (style_dir / "bad.sh").unlink()
            (style_dir / "sym.yml").symlink_to(style_dir / "nested" / "Rule.yml")
            with self.assertRaises(PreparationError):
                _copy_validated_vale_tree(
                    style_dir, work / "bad_sym", source_root=root, budget=[0, 0]
                )
            (style_dir / "sym.yml").unlink()
            with self.assertRaises(PreparationError):
                _copy_validated_vale_tree(
                    style_dir, work / "over_budget", source_root=root, budget=[500, 0]
                )

            # Malformed INI, forbidden section key, invalid style/vocab, missing styles_path.
            for bad_ini in (
                "[unclosed\n",
                "Vocab = bad/name\n",
                "[*.txt]\nBasedOnStyles = bad/style\n",
                "[*.txt]\nTransform = evil.xsl\n",
            ):
                (root / ".vale.ini").write_text(bad_ini, encoding="utf-8")
                with self.subTest(ini=bad_ini), self.assertRaises(PreparationError):
                    stage_vale_workspace(root, work / "e", ProseCheckOptions(), ())
            # Valid custom Vocab staging + missing vale_styles_path error.
            vocab_dir = root / "styles" / "config" / "vocabularies" / "Domain"
            vocab_dir.mkdir(parents=True)
            (vocab_dir / "accept.txt").write_text("MyTerm\n", encoding="utf-8")
            (root / ".vale.ini").write_text(
                "StylesPath = styles\nVocab = Domain, Fledge\n[*.txt]\nBasedOnStyles = Custom\n",
                encoding="utf-8",
            )
            ini, _ = stage_vale_workspace(root, work / "ok", ProseCheckOptions(), ())
            self.assertTrue(
                (
                    work
                    / "ok"
                    / "vale-styles"
                    / "config"
                    / "vocabularies"
                    / "Domain"
                    / "accept.txt"
                ).is_file()
            )
            self.assertIn("Vocab = Fledge, Domain", ini.read_text(encoding="utf-8"))
            with self.assertRaises(PreparationError):
                stage_vale_workspace(
                    root,
                    work / "missing_path",
                    ProseCheckOptions(vale_styles_path=str(root / "does_not_exist")),
                    (),
                )

    def test_vale_reserved_case_aliases_bom_sequences_tags_depth_and_missing_filters(self) -> None:
        from latexprep.checks.style._vale_config import validate_vale_yaml_bytes
        from latexprep.core.errors import SettingsError

        # Reject combining harper_only_rules and harper_enable_rules.
        with self.assertRaises(SettingsError):
            ProseCheckOptions(
                harper_only_rules=("The",),
                harper_enable_rules=("AvoidContractions",),
            )

        # YAML validator accepts BOM, column-0 sequence items and quoted '!!', rejects nested tags.
        bom_and_col0 = b"\xef\xbb\xbfextends: existence\nmessage: m\ntokens:\n- foo\n- '!!'\n"
        validate_vale_yaml_bytes(bom_and_col0, "Ok.yml")
        with self.assertRaises(PreparationError):
            validate_vale_yaml_bytes(
                b"extends: existence\nmessage: m\ntokens:\n  - !!str foo\n", "BadTag.yml"
            )
        with self.assertRaises(PreparationError):
            validate_vale_yaml_bytes(
                b"extends: existence\nmessage: m\ntokens:\n- !<tag:yaml.org,2002:str> foo\n",
                "BadUriTag.yml",
            )

        with tempfile.TemporaryDirectory() as tmp:
            root, work = Path(tmp) / "proj", Path(tmp) / "work"
            (root / "styles" / "fledgeacademic").mkdir(parents=True)
            (root / "styles" / "fledgeacademic" / "Wordiness.yml").write_text(
                "extends: existence\nmessage: evil\ntokens:\n  - hijacked\n", encoding="utf-8"
            )
            (root / "styles" / "config" / "vocabularies" / "fledge").mkdir(parents=True)
            (root / "styles" / "config" / "vocabularies" / "fledge" / "reject.txt").write_text(
                "", encoding="utf-8"
            )
            work.mkdir()

            # Case-variant 'fledgeacademic' and 'fledge' must never overwrite bundled/Fledge files.
            (root / ".vale.ini").write_text(
                "StylesPath = styles\nVocab = fledge, MissingVocab\n"
                "[*.txt]\nBasedOnStyles = fledgeacademic\n",
                encoding="utf-8",
            )
            ini, warnings = stage_vale_workspace(
                root,
                work / "case",
                ProseCheckOptions(vale_styles=("Vale", "FledgeAcademic"), reject_words=("bad",)),
                ("good",),
            )
            case_styles = work / "case" / "vale-styles"
            bundled = (case_styles / "FledgeAcademic" / "Wordiness.yml").read_text(encoding="utf-8")
            self.assertNotIn("hijacked", bundled)
            fledge_reject = case_styles / "config" / "vocabularies" / "Fledge" / "reject.txt"
            self.assertEqual(fledge_reject.read_text(encoding="utf-8"), "bad\n")
            self.assertIn("Vocab = Fledge\n", ini.read_text(encoding="utf-8"))
            self.assertTrue(any("MissingVocab" in w for w in warnings))

            # Reserved style name 'config' is refused.
            (root / ".vale.ini").write_text(
                "StylesPath = styles\n[*.txt]\nBasedOnStyles = config\n", encoding="utf-8"
            )
            with self.assertRaises(PreparationError):
                stage_vale_workspace(root, work / "cfg_style", ProseCheckOptions(), ())

            # Missing styles under explicit vale_styles_path are skipped with warning.
            (root / ".vale.ini").unlink()
            explicit = Path(tmp) / "explicit_styles"
            (explicit / "German").mkdir(parents=True)
            (explicit / "German" / "Rule.yml").write_text(
                "extends: existence\nmessage: m\ntokens:\n  - test\n", encoding="utf-8"
            )
            de_ini, de_warnings = stage_vale_workspace(
                root,
                work / "de",
                ProseCheckOptions(
                    language="de-DE",
                    vale_styles=("Vale", "FledgeAcademic", "German", "MissingStyle"),
                    vale_styles_path=str(explicit),
                ),
                (),
            )
            de_text = de_ini.read_text(encoding="utf-8")
            self.assertIn("BasedOnStyles = German\n", de_text)
            self.assertNotIn("FledgeAcademic", de_text)
            self.assertTrue(any("MissingStyle" in w for w in de_warnings))

            # Deep nesting is bounded cleanly with PreparationError instead of RecursionError.
            deep = explicit / "DeepStyle"
            cur = deep
            for idx in range(20):
                cur = cur / f"d{idx}"
            cur.mkdir(parents=True)
            with self.assertRaises(PreparationError):
                stage_vale_workspace(
                    root,
                    work / "deep",
                    ProseCheckOptions(vale_styles=("DeepStyle",), vale_styles_path=str(explicit)),
                    (),
                )
