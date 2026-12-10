"""Shipped presets: packaging, schema validity, non-certifying content and precedence."""

from __future__ import annotations

import fnmatch
import json
import tomllib
import unittest
from dataclasses import replace
from importlib import resources
from pathlib import Path

from click.testing import CliRunner

from latexprep.checks.style._prose_extra_adapters import build_languagetool_cli_args
from latexprep.cli import cli
from latexprep.core.errors import PreparationError
from latexprep.workflow.config_loader import load_settings
from latexprep.workspace.presets import PRESETS, preset_names, preset_text, preset_values
from tests import REPO_ROOT
from tests.support import ProjectTestCase

ROOT = REPO_ROOT


class PresetPackagingTests(unittest.TestCase):
    """Every preset ships as package data, in the wheel and in the source archive."""

    def test_every_preset_is_package_data_readable_through_importlib_resources(self):
        directory = resources.files("latexprep").joinpath("presets")
        shipped = {item.name for item in directory.iterdir() if item.name.endswith(".toml")}
        self.assertEqual(shipped, {f"{name}.toml" for name in PRESETS})
        for name in preset_names():
            with self.subTest(preset=name):
                text = directory.joinpath(f"{name}.toml").read_text(encoding="utf-8")
                self.assertEqual(text, preset_text(name))
                tomllib.loads(text)

    def test_wheel_and_sdist_manifests_include_every_preset(self):
        with (ROOT / "pyproject.toml").open("rb") as stream:
            setuptools = tomllib.load(stream)["tool"]["setuptools"]
        patterns = setuptools["package-data"]["latexprep"]
        manifest = (ROOT / "MANIFEST.in").read_text().splitlines()
        self.assertIn("recursive-include src/latexprep/presets *.toml", manifest)
        # The report schema backs a docs download link and tests/unit/core/test_report_schema.py.
        self.assertIn("recursive-include docs/_static *.png *.css *.json", manifest)
        for name in PRESETS:
            with self.subTest(preset=name):
                relative = f"presets/{name}.toml"
                self.assertTrue(any(fnmatch.fnmatch(relative, item) for item in patterns))


class PresetContentTests(unittest.TestCase):
    """What the presets contain: valid settings, generic checks and no venue values."""

    def test_every_preset_validates_against_the_settings_schema(self):
        for name in preset_names():
            with self.subTest(preset=name):
                load_settings(None, {}, preset=name)

    def test_presets_supply_no_venue_values_and_say_they_do_not_certify(self):
        for name in preset_names():
            with self.subTest(preset=name):
                settings = load_settings(None, {}, preset=name)
                self.assertIsNone(settings.max_pages)
                self.assertIsNone(settings.pdf.expected_page_width_pt)
                self.assertIsNone(settings.submission_checks.max_archive_bytes)
                self.assertEqual(settings.submission_checks.identity_terms, ())
                self.assertEqual(settings.metadata_privacy.image_identity_terms, ())
                self.assertFalse(settings.online_checks.online)
                text = preset_text(name)
                self.assertIn(f'Fledge preset "{name}"', text.splitlines()[0])
                self.assertIn("not certify", text)
                if name != "academic-prose":
                    self.assertIn("Venue-specific additions", text)
                    self.assertIn("Venue-specific top-level settings", text)
                else:
                    # Composable academic-prose preset sets only [prose_checks] and the
                    # LanguageTool switch, which sends nothing until --online is passed.
                    from latexprep.core.settings import Settings

                    values = preset_values(name)
                    self.assertEqual(set(values), {"prose_checks", "online_checks"})
                    self.assertEqual(values["online_checks"], {"online_languagetool": True})
                    self.assertEqual(
                        settings.missing_optional_tools, Settings().missing_optional_tools
                    )

    def _assert_camera_ready_preset(self) -> None:
        final = load_settings(None, {}, preset="camera-ready")
        self.assertTrue(final.pdf.forbid_type3_fonts and final.pdf.require_consistent_page_size)
        self.assertTrue(final.pdf.forbid_forms)
        self.assertEqual(final.missing_optional_tools, "warn")
        self.assertEqual(final.manuscript_checks.required_metadata, ("title", "author"))
        self.assertTrue(final.manuscript_checks.require_float_references)
        self.assertFalse(final.manuscript_checks.check_float_reference_order)
        self.assertEqual(final.checks.advisory, ("MAN012", "MAN014", "MAN017"))
        self.assertTrue(final.manuscript_checks.forbid_line_numbers)
        self.assertTrue(final.manuscript_checks.forbid_output_drivers)
        self.assertTrue(final.manuscript_checks.check_template_boilerplate)
        self.assertTrue(final.manuscript_checks.check_revision_colors)
        self.assertTrue(final.submission_checks.scan_dead_regions)
        self.assertTrue(final.bibliography_checks.check_tex_escapes)
        self.assertTrue(final.bibliography_checks.check_author_syntax)
        self.assertTrue(final.bibliography_checks.check_identifiers)
        self.assertTrue(final.bibliography_checks.check_field_hygiene)
        self.assertTrue(final.bibliography_checks.check_bibtex_ordering)
        self.assertTrue(final.build_checks.check_local_package_shadows)
        self.assertTrue(final.pdf_checks.require_embedded_figure_fonts)
        self.assertTrue(final.pdf_checks.forbid_type3_figure_fonts)
        self.assertTrue(final.pdf_checks.forbidden_annotation_types)
        self.assertTrue(final.pdf_checks.forbidden_action_types)
        self.assertTrue(final.pdf_checks.check_link_destinations)
        self.assertTrue(final.pdf_checks.forbid_link_borders)
        self.assertTrue(final.pdf_checks.check_pdf_structure_integrity)
        self.assertTrue(final.pdf_checks.detect_invisible_text)
        self.assertEqual(
            final.prose_checks.linters,
            ("typos", "harper-cli", "vale", "proselint"),
        )
        self.assertEqual(final.prose_checks.vale_styles, ("Vale", "FledgeAcademic"))
        self.assertEqual(
            final.prose_checks.proselint_disabled_checks,
            ("typography", "lexical_illusions"),
        )
        self.assertEqual(final.prose_checks.harper_ignore_rules, ("LongSentences",))
        self.assertEqual(final.prose_checks.languagetool_level, "picky")
        self.assertTrue(final.prose_checks.check_readability)
        self.assertEqual(final.prose_checks.style_max_sentence_words, 45)
        self.assertTrue(final.online_checks.online_languagetool)
        self.assertFalse(final.online_checks.online)
        self.assertIsNone(final.included_figure_artwork.required_color_space)
        self.assertIsNone(final.rendered_pdf_artwork.required_color_space)
        self.assertIsNone(final.build_checks.expected_texlive_year)

    def test_prose_presets_keep_only_the_multiplication_check_of_proselint_typography(self):
        for name in ("academic-prose", "camera-ready"):
            with self.subTest(preset=name):
                prose = load_settings(None, {}, preset=name).prose_checks
                self.assertIn("typography", prose.proselint_disabled_checks)
                self.assertEqual(
                    prose.proselint_enabled_checks, ("typography.symbols.multiplication",)
                )

    def test_prose_presets_switch_off_vale_repetition_only(self):
        for name in ("academic-prose", "camera-ready"):
            with self.subTest(preset=name):
                prose = load_settings(None, {}, preset=name).prose_checks
                self.assertEqual(prose.vale_rule_levels, (("Vale.Repetition", "NO"),))

    def test_prose_presets_select_online_languagetool_but_grant_no_network_permission(self):
        for name in ("academic-prose", "camera-ready"):
            with self.subTest(preset=name):
                settings = load_settings(None, {}, preset=name)
                self.assertTrue(settings.online_checks.online_languagetool)
                self.assertFalse(settings.online_checks.online)
                self.assertEqual(
                    settings.prose_checks.languagetool_disabled_rules,
                    ("EN_QUOTES", "EN_UNPAIRED_QUOTES", "WHITESPACE_RULE"),
                )

    def test_prose_presets_share_one_strict_languagetool_rule_selection(self):
        academic = load_settings(None, {}, preset="academic-prose").prose_checks
        final = load_settings(None, {}, preset="camera-ready").prose_checks
        self.assertEqual(academic.languagetool_level, "picky")
        self.assertEqual(final.languagetool_level, "picky")
        self.assertEqual(academic.languagetool_enabled_rules, final.languagetool_enabled_rules)
        enabled = set(academic.languagetool_enabled_rules)
        self.assertEqual(len(enabled), len(academic.languagetool_enabled_rules))
        # Switched-off rules worth having in a paper are named one by one.
        self.assertLessEqual(
            {"CAN_NOT", "IT_IS_OBVIOUS", "SENT_START_NUM", "DUE_TO_THE_FACT"}, enabled
        )
        # Rules that misfired on correct prose or on LaTeX layout stay off.
        misfiring = {
            "NGRAM_RULE",
            "E_PRIME_STRICT",
            "PASSIVE_VOICE",
            "COMMA_BEFORE_AND",
            "PARAGRAPH_REPEAT_BEGINNING_RULE",
            "TYPOGRAPHICAL_APOSTROPHE",
            "ACCURATE",
            "ON_THE_OTHER_HAND",
        }
        self.assertFalse(enabled & misfiring)
        self.assertFalse(enabled & set(academic.languagetool_disabled_rules))

    def test_prose_preset_languagetool_options_fit_the_offline_command_line(self):
        # The command-line tool takes 14 arguments at most; a category switch in the
        # presets would leave no room for a mother tongue from a personal settings file.
        for name in ("academic-prose", "camera-ready"):
            with self.subTest(preset=name):
                prose = load_settings(None, {}, preset=name).prose_checks
                self.assertEqual(prose.languagetool_enabled_categories, ())
                with_mother_tongue = replace(prose, languagetool_mother_tongue="de-DE")
                args = build_languagetool_cli_args(Path("prose.txt"), with_mother_tongue)
                self.assertIn("--level", args)
                self.assertIn(",".join(prose.languagetool_enabled_rules), args)

    def test_presets_enable_their_documented_generic_checks(self):
        arxiv = load_settings(None, {}, preset="arxiv")
        self.assertTrue(arxiv.pdf.require_embedded_fonts)
        self.assertTrue(arxiv.submission_checks.scan_private_comments)
        self.assertTrue(arxiv.submission_checks.report_unused_assets)
        self.assertEqual(arxiv.source_transforms.comment_policy, "private")
        # arXiv runs BibTeX and Biber when no .bbl is uploaded, but neither makeindex nor
        # makeglossaries, and it offers no LuaLaTeX.
        self.assertFalse(arxiv.bbl_checks.require_bbl)
        self.assertFalse(arxiv.bbl_checks.check_bbl_coverage)
        self.assertTrue(arxiv.bbl_checks.venue_runs_bibliography_tools)
        self.assertFalse(arxiv.bbl_checks.venue_runs_index_tools)
        self.assertEqual(arxiv.bbl_checks.venue_engines, ("pdflatex", "xelatex"))
        self.assertIsNone(arxiv.build_checks.expected_texlive_year)
        review = load_settings(None, {}, preset="anonymous-review")
        self.assertTrue(review.submission_checks.scan_identity_hints)
        self.assertTrue(review.pdf.forbid_attachments)
        self.assertTrue(review.manuscript_checks.require_float_references)
        # Citing a results figure early is common practice, so no preset blocks on it.
        self.assertFalse(review.manuscript_checks.check_float_reference_order)
        # A missing label or reference is reported and does not block either.
        self.assertTrue(review.manuscript_checks.require_float_labels)
        self.assertEqual(review.checks.advisory, ("MAN012", "MAN014"))
        self.assertEqual(arxiv.checks.advisory, ())
        self.assertEqual(review.source_transforms.comment_policy, "retain")
        self.assertFalse(review.manuscript_checks.require_line_numbers)
        self.assertFalse(review.bbl_checks.require_bbl)
        self._assert_camera_ready_preset()

    def test_venue_value_placeholders_are_commented_out_with_their_codes(self):
        expected = {
            "arxiv": ("# expected_texlive_year = ", "BLD105"),
            "anonymous-review": (
                "# require_line_numbers = true",
                "MAN017",
                "# check_float_reference_order = true",
                "MAN015",
            ),
            "camera-ready": (
                "forbid_line_numbers = true",
                "MAN017",
                "# check_float_reference_order = true",
                "MAN015",
                "# expected_texlive_year = ",
                "BLD105",
                "PDF313",
            ),
        }
        for name, fragments in expected.items():
            with self.subTest(preset=name):
                text = preset_text(name)
                for fragment in fragments:
                    self.assertIn(fragment, text)
        camera = preset_text("camera-ready")
        for table in ("[included_figure_artwork]", "[rendered_pdf_artwork]"):
            section = camera.split(table, 1)[1].split("\n[", 1)[0]
            self.assertIn('# required_color_space = ""', section)
        self.assertIn("venue_runs_index_tools = false", preset_text("arxiv"))

    def test_the_arxiv_description_says_what_the_preset_ships(self):
        # arXiv runs BibTeX or Biber itself, so the preset ships the .bib files and no .bbl.
        submission = preset_values("arxiv")["submission_checks"]
        assert isinstance(submission, dict)
        self.assertTrue(submission["venue_runs_bibliography_tools"])
        self.assertNotIn(".bbl", PRESETS["arxiv"])
        self.assertIn(".bib", PRESETS["arxiv"])

    def test_unknown_preset_error_lists_valid_names(self):
        with self.assertRaisesRegex(
            PreparationError, "academic-prose, anonymous-review, arxiv, camera-ready"
        ):
            load_settings(None, {}, preset="neurips")
        with self.assertRaises(PreparationError):
            preset_values("../arxiv")


class PresetPrecedenceTests(ProjectTestCase):
    """A preset sits beneath the settings file and the command line."""

    def config(self, text: str) -> Path:
        """Write ``text`` as ``fledge.toml`` in the project root and return its path."""
        path = self.root / "fledge.toml"
        path.write_text(text)
        return path

    def test_settings_file_overrides_preset_values_key_by_key(self):
        path = self.config(
            "require_embedded_fonts = false\n"
            "[submission_checks]\n"
            'identity_terms = ["Ada Lovelace"]\n'
            "scan_identity_hints = false\n"
        )
        settings = load_settings(path, {}, preset="anonymous-review")
        self.assertFalse(settings.pdf.require_embedded_fonts)
        self.assertFalse(settings.submission_checks.scan_identity_hints)
        self.assertEqual(settings.submission_checks.identity_terms, ("Ada Lovelace",))
        # Keys the file does not mention keep the preset's value.
        self.assertTrue(settings.submission_checks.scan_private_comments)
        self.assertTrue(settings.pdf.forbid_attachments)

    def test_a_settings_file_keeps_or_replaces_the_checks_a_preset_reports_as_warnings(self):
        # Another key of the same table leaves the preset's list in place.
        kept = load_settings(
            self.config('[checks]\nignore = ["TEX001"]\n'), {}, preset="anonymous-review"
        )
        self.assertEqual(kept.checks.advisory, ("MAN012", "MAN014"))
        self.assertEqual(kept.checks.ignore, ("TEX001",))
        # An empty list makes both checks block again; a shorter one keeps the rest.
        emptied = load_settings(
            self.config("[checks]\nadvisory = []\n"), {}, preset="anonymous-review"
        )
        self.assertEqual(emptied.checks.advisory, ())
        shorter = load_settings(
            self.config('[checks]\nadvisory = ["MAN014"]\n'), {}, preset="camera-ready"
        )
        self.assertEqual(shorter.checks.advisory, ("MAN014",))
        with self.assertRaisesRegex(PreparationError, "checks.advisory must be a list"):
            load_settings(self.config('[checks]\nadvisory = "MAN012"\n'), {}, preset="arxiv")

    def test_command_line_overrides_beat_preset_and_settings_file(self):
        path = self.config('layout = "preserve"\n')
        settings = load_settings(
            path, {"layout": "flat", "forbid_type3_fonts": False}, preset="camera-ready"
        )
        self.assertEqual(settings.layout, "flat")
        self.assertFalse(settings.pdf.forbid_type3_fonts)
        self.assertTrue(settings.pdf.require_embedded_fonts)

    def test_settings_file_errors_are_still_reported_with_a_preset(self):
        path = self.config("[submission_checks]\nscan_secrets = 1\n")
        with self.assertRaises(PreparationError):
            load_settings(path, {}, preset="arxiv")

    def test_cli_applies_preset_beneath_config_and_records_it(self):
        project = self.root / "paper"
        project.mkdir()
        (project / "main.tex").write_text(
            "\\documentclass{article}\n\\begin{document}\nHello. % TODO private\n\\end{document}\n"
        )
        config = self.config('[source_transforms]\ncomment_policy = "all"\n')
        runner = CliRunner()
        result = runner.invoke(
            cli,
            [
                "inspect",
                str(project),
                "--preset",
                "arxiv",
                "--config",
                str(config),
                "--json",
                "--quiet",
            ],
        )
        self.assertEqual(result.exit_code, 1, result.output)
        report = json.loads(result.stdout)
        self.assertEqual(report["execution"]["preset"], "arxiv")
        self.assertEqual(report["settings"]["source_transforms"]["comment_policy"], "all")
        self.assertTrue(report["settings"]["submission_checks"]["scan_private_comments"])
        self.assertIn("PRV005", {finding["code"] for finding in report["findings"]})

        isolated = runner.invoke(
            cli, ["inspect", str(project), "--preset", "arxiv", "--isolated", "--json", "--quiet"]
        )
        report = json.loads(isolated.stdout)
        self.assertIsNone(report["execution"]["config_path"])
        self.assertEqual(report["settings"]["source_transforms"]["comment_policy"], "private")

        plain = runner.invoke(cli, ["inspect", str(project), "--isolated", "--json", "--quiet"])
        report = json.loads(plain.stdout)
        self.assertIsNone(report["execution"]["preset"])
        self.assertFalse(report["settings"]["submission_checks"]["scan_private_comments"])

    def test_cli_rejects_unknown_preset_with_valid_names_and_usage_exit_code(self):
        for command in ("inspect", "check", "prepare"):
            with self.subTest(command=command):
                result = CliRunner().invoke(cli, [command, str(self.root), "--preset", "nope"])
                self.assertEqual(result.exit_code, 64, result.output)
                self.assertIn(
                    "'academic-prose', 'anonymous-review', 'arxiv', 'camera-ready'",
                    result.output,
                )

    def test_repeatable_presets_layer_left_to_right_beneath_config(self):
        composed = load_settings(None, {}, preset=("camera-ready", "arxiv"))
        # Kept from camera-ready:
        self.assertTrue(composed.pdf.forbid_type3_fonts)
        self.assertEqual(composed.missing_optional_tools, "warn")
        # Added/overridden by arxiv:
        self.assertTrue(composed.submission_checks.scan_private_comments)
        self.assertEqual(composed.bbl_checks.venue_engines, ("pdflatex", "xelatex"))
        # CLI repeatable --preset records both names and layers both presets.
        project = self.root / "paper-composed"
        project.mkdir()
        (project / "main.tex").write_text(
            "\\documentclass{article}\n\\title{A Paper}\n\\author{Ada}\n"
            "\\begin{document}\nHello. % TODO note\n\\end{document}\n"
        )
        result = CliRunner().invoke(
            cli,
            [
                "inspect",
                str(project),
                "--preset",
                "camera-ready",
                "--preset",
                "arxiv",
                "--isolated",
                "--json",
                "--quiet",
            ],
        )
        self.assertEqual(result.exit_code, 1, result.output)
        report = json.loads(result.stdout)
        self.assertEqual(report["execution"]["preset"], "camera-ready,arxiv")
        self.assertTrue(report["settings"]["forbid_type3_fonts"])
        self.assertTrue(report["settings"]["submission_checks"]["scan_private_comments"])


if __name__ == "__main__":
    unittest.main()
