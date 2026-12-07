"""Security and allowlist validation tests for prose-linter config staging."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from latexprep.checks.style._prose_config import (
    load_shared_wordlists,
    stage_diction_phrase_file,
    stage_hunspell_workspace,
    stage_proselint_config,
    stage_typos_config,
    stage_vale_workspace,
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

    def test_vale_yaml_bypass_forms_intermediate_symlinks_regex_escape_and_tex_sections(
        self,
    ) -> None:
        # 1. Quoted, flow-style, tagged, multiline and script-key bypasses are all refused.
        bypasses = (
            'extends: "script"\nscript: evil.tengo\n',
            "extends: 'script'\n",
            '"extends": script\n',
            "{extends: script, message: hi}\n",
            "extends: !!str script\n",
            "extends:\n  script\n",
            "extends: existence\nscript: sneaky.tengo\n",
            'extends: spelling\ndicpath: "/etc/passwd"\n',
            '{extends: spelling, dicpath: "../escape"}\n',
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
