# Prepare the camera-ready version

The camera-ready version goes to production, where a publisher checks the PDF
and often the source against its own requirements. The `camera-ready` preset
switches on generic PDF production, structure, privacy and bibliography checks.
It is a starting point, not a publisher policy: Fledge maintains no publisher
rules, and passing the preset does not mean that the publisher will accept the
files. Copy every limit and requirement from the publisher's current instructions.

## Run it

```sh
fledge init paper --preset camera-ready
fledge check paper
fledge prepare paper -o camera-ready
```

`fledge init` writes `paper/fledge.toml` for you to edit. When the project holds
one document, that file also names its main file, so no command needs `--main`;
for a project with several documents, see
[`TEX324`](troubleshooting.md#tex324-ambiguous-main-file). To add non-blocking
polish suggestions, run `check` again with `--suggest`; see
[polish with suggestions](#polish-with-suggestions).

`camera-ready/manuscript.pdf` is the PDF rebuilt from `camera-ready/submission.zip`;
submit whichever the publisher asks for. Add `--layout flat` if the publisher
wants every file in one folder. Presets can also be composed left-to-right by
repeating `--preset` (for example `--preset camera-ready --preset arxiv`).

## What the preset checks

| Concern | Checks |
| --- | --- |
| Fonts | Every font embedded (`PDF104`) and no Type 3 fonts (`PDF105`), plus embedded/outline fonts inside included PDF figures (`PDF212`) |
| PDF objects & integrity | No encryption (`PDF106`), forms (`PDF107`), JavaScript (`PDF108`) or attachments (`PDF109`); consistent page size (`PDF102`); no garbled text extraction (`PDF116`); no review annotations (`PDF210`) or unsafe actions (`PDF211`); link destination integrity (`PDF221`), visible hyperref link borders (`PDF222`, advisory), structural integrity via `qpdf --check` (`PDF223`) and hidden/invisible text candidates (`PDF226`, advisory). Optional `qpdf`/`mutool` checks warn rather than failing when those tools are absent (`missing_optional_tools = "warn"`). |
| PDF properties | A PDF Title (`PDF206`), which viewers and screen readers show instead of the file name |
| Front matter | Literal `\title` and `\author` (`MAN008`) and a valid checksum on any ORCID iD (`MAN009`) |
| Floats | A caption on every figure and table (`MAN011`) and labels after their captions (`MAN013`, covering figures, tables and algorithms) block; a missing label (`MAN012`), an unreferenced float (`MAN014`) and review line numbers (`MAN017`) are reported as warnings through `[checks] advisory` |
| Leftovers & portability | `draft`/`anonymous` class options (`TEX102`), `showframe`/`draftwatermark` (`TEX103`), fixed output drivers (`MAN018`), local `.cls`/`.sty` shadows (`BLD104`), template boilerplate (`MAN020`), revision-colored prose (`MAN021`), private notes in comments (`PRV005`) and dead regions (`PRV008`), credential-shaped text (`PRV004`), shell escape (`PRV006`), unused files (`PKG106`), empty sections (`MAN006`), hard-coded references (`MAN007`) and layout manipulation (`MAN002`) |
| Bibliography | DOIs for articles/proceedings (`BIB104`), title capitalization (`BIB107`), fuzzy duplicates (`BIB108`), unescaped TeX specials (`BIB114`), author list syntax (`BIB115`), ISBN/ISSN checksums (`BIB116`), field hygiene (`BIB117`) and classic BibTeX ordering (`BIB118`) |
| Prose & readability | Non-blocking offline prose linting via `typos`, `harper-cli`, `vale` (built-in spelling and the bundled `FledgeAcademic` style), and `proselint` (`STY402`), GNU `style` readability and long-sentence alerts (`STY403`, threshold 45 words), plus opt-in LanguageTool Plus (`NET010`, inactive until `--online` is passed; when copied via `fledge init`, pass `--config fledge.toml --online` to confirm prose upload). Missing optional prose tools warn under `missing_optional_tools = "warn"` |

```{note}
New after Fledge 0.4.0: the checks `PDF116`, `PDF221` to `PDF223`, `PDF226`, `MAN020`,
`MAN021`, `PRV008` and `BIB114` to `BIB118`, and the prose checks of this preset
(`STY402`, `STY403` and `NET010`). The preset reports `MAN012`, `MAN014` and `MAN017` as
warnings through `[checks] advisory`, and no longer checks the order of first
references (`MAN015`).
[Install the development version](installation.md#install-development-version)
to use the preset as described here before the next release.
```

The first run often stops at `PDF206`, because LaTeX writes no PDF Title by
default. Set one with hyperref in the preamble:

```latex
\usepackage{hyperref}
\hypersetup{pdftitle={The title of the paper}}
```

## Fill in the placeholders

The generated `fledge.toml` comments out every value that differs between
publishers. Fill in those the instructions state:

- `max_pages` (`PDF001`) and the page size in PDF points,
  `expected_page_width_pt` and `expected_page_height_pt` (`PDF101`), for example
  612 × 792 for US Letter or 595 × 842 for A4;
- `expected_document_class` and `required_class_options` (`TEX101`, `TEX102`);
- `min_image_dpi` (`PDF103`), `require_unicode_maps` (`PDF110`) and
  `min_pdf_version`/`max_pdf_version` (`PDF113`);
- `required_declarations` (`MAN010`), `required_commands` (`MAN022`),
  `manuscript_min_words`/`manuscript_max_words` via `texcount` (`MAN023`),
  `max_figures`/`max_tables`/`max_floats` (`MAN024`) and `max_references` (`BIB120`);
- `require_document_metadata` (`MAN019`), `verapdf_profile` (`PDF406`),
  `max_ink_coverage_pct` / `report_color_pages` (`PDF227`, `PDF228`),
  `forbid_rich_black_text` / `forbid_white_overprint` (`PDF229`, `PDF230`) and
  `check_stranded_headings` (`PDF231`);
- `validate_biber_datamodel` (`BIB119`), `chktex_*` overrides (`CHK001`),
  `[prose_checks]` vocabulary (`accept_words`, `accept_wordlists`, `reject_words`,
  `language`, `vale_styles_path`, `hunspell_dictionary_paths`) and optional local
  LanguageTool server (`languagetool_server_url`), `expected_texlive_year`
  (`BLD105`), `required_color_space` for figures (`PDF313`), `[source_transforms]`
  figure preparation (`optimize_pdf_figures`, `optimize_raster_figures`,
  `convert_svg_to_pdf`, `externalize_tikz`, `PKG203`) and `max_archive_bytes`
  (`PKG105`).

## Portal metadata check and reviewable bibliography edits

- Compare extracted title, abstract and keywords against a portal JSON export:
  ```sh
  fledge submission-text paper --compare-metadata portal.json
  ```
- Export human-reviewable `[[bibliography_transform.field_edits]]` drafts from
  opt-in online reference checks (`--online` together with enabled lookup checks
  such as `online_metadata` or `online_missing_doi` in `fledge.toml`) without
  modifying `.bib` files:
  ```sh
  fledge bib check paper --online --emit-bib-edits draft-edits.toml
  ```

## Polish with suggestions

Suggestions never change the outcome, so they are safe to try on a final
version. Pass `--suggest` to add the style (`STY*` suggestions), bibliography
(`BIB111`–`BIB113`) and build-log (`BLD013`–`BLD015`, `BLD023`) suggestions to
the preset's checks (add `--select CHK001` separately to run `chktex`):

```sh
fledge check paper --suggest
```

They point at obsolete commands, missing ties before references, duplicate
words, bare math operators, table and caption hygiene, skipped heading levels,
long unwrapped URLs, cited preprints and venues spelled several ways. Act on
those you agree with; a `% fledge: ignore CODE` comment silences one where it
occurs. See [suggestions](reports.md#suggestions) and [lint with chktex](chktex.md).
