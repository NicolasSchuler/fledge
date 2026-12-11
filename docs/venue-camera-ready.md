# Prepare the camera-ready version

The camera-ready version goes to production, where the publisher checks the PDF
and often the source. The `camera-ready` preset switches on generic checks of
fonts, PDF objects, structure, privacy, bibliography and prose.

```{note}
Fledge checks what it can see in your project, not the publisher's full rules,
so a pass does not mean that the publisher accepts the files.
```

## Write the settings file

```sh
fledge init paper --preset camera-ready
```

This writes `paper/fledge.toml` and names the main file of a one-document
project, so no command needs `--main`; for several documents, see
[`TEX324`](troubleshooting.md#tex324-ambiguous-main-file).

## Fill in the values

The file comments out every value that differs between publishers. Uncomment
those that the publisher's current instructions state, most often:

1. `max_pages` (`PDF001`): the page limit.
2. `expected_page_width_pt` and `expected_page_height_pt` (`PDF101`): the page
   size in PDF points, such as 612 × 792 for US Letter or 595 × 842 for A4.
3. `expected_document_class` and `required_class_options` (`TEX101`, `TEX102`):
   the publisher's class and its options.
4. Any other requirement the instructions name, from the placeholders below.

:::{dropdown} Other placeholders in the preset

| Setting | Check | What it sets |
| --- | --- | --- |
| `min_image_dpi` | `PDF103` | Minimum resolution of raster images |
| `require_unicode_maps` | `PDF110` | Copyable text in every font |
| `min_pdf_version`, `max_pdf_version` | `PDF113` | PDF version range, such as `"1.4"` to `"1.7"` |
| `required_declarations` | `MAN010` | Statements the publisher requires, by heading |
| `required_commands` | `MAN022` | TeX commands the publisher requires, such as `ccsdesc` |
| `manuscript_min_words`, `manuscript_max_words` | `MAN023` | Word limits, counted with `texcount` |
| `max_figures`, `max_tables`, `max_floats` | `MAN024` | Float count limits |
| `require_document_metadata` | `MAN019` | `\DocumentMetadata` for a tagged PDF |
| `chktex_*` | `CHK001` | chktex warnings; see [lint with chktex](chktex.md) |
| `accept_words` and the other word settings | `STY402` | See [check your writing](prose-checks.md) |
| `languagetool_server_url` | `NET010` | A LanguageTool server of your own |
| `max_archive_bytes` | `PKG105` | ZIP size limit |
| `validate_biber_datamodel` | `BIB119` | Biber's validation of the `.bib` files |
| `max_references` | `BIB120` | Reference count limit |
| `required_metadata = ["Title", "Author"]` | `PDF206` | PDF properties beyond the Title |
| `verapdf_profile` | `PDF406` | PDF/UA or PDF/A conformance, checked with veraPDF |
| `max_ink_coverage_pct`, `report_color_pages` | `PDF227`, `PDF228` | Ink coverage limit and list of color pages |
| `forbid_rich_black_text`, `forbid_white_overprint` | `PDF229`, `PDF230` | Print hazards in CMYK |
| `check_stranded_headings` | `PDF231` | Headings left alone at the foot of a column or page |
| `expected_texlive_year` | `BLD105` | The publisher's TeX Live release |
| `required_color_space` | `PDF313` | `"rgb"` or `"cmyk"` for figures or the whole PDF |
| Figure settings | `PKG203` | Copy-only figure optimization and metadata stripping |

Each one waits, commented out, in its table in `paper/fledge.toml`; for the figure
settings, uncomment the `[source_transforms]` line too. The
[settings reference](settings-reference.md) describes each setting.
:::

## Check the paper

```sh
fledge check paper
```

The first run often stops at `PDF206`, because LaTeX writes no PDF Title by
default. Set one with hyperref in the preamble:

```latex
\usepackage{hyperref}
\hypersetup{pdftitle={The title of the paper}}
```

Fix every error and decide on every warning; `fledge rule CODE` explains a code.
Prose warnings never block, and [check your writing](prose-checks.md) explains
them.

## Prepare the files

```sh
fledge prepare paper -o submission
```

`submission/manuscript.pdf` is the PDF rebuilt from `submission/submission.zip`;
submit whichever the publisher asks for. Add `--layout flat` if the publisher
wants every file in one folder. To combine presets, repeat `--preset`, such as
`--preset camera-ready --preset arxiv`; they apply left to right.

## Before you upload

- Every error is fixed and every warning decided.
- The "Not checked" line names no limit that the publisher sets.
- The title, abstract and keywords match those in the submission portal; Fledge
  can [compare them](preparation-options.md#portal-metadata).
- After the upload, compare the publisher's proof with your PDF.

## What the preset checks

| Concern | Checks |
| --- | --- |
| Fonts | Every font embedded (`PDF104`) and no Type 3 fonts (`PDF105`), plus embedded/outline fonts inside included PDF figures (`PDF212`) |
| PDF objects & integrity | No encryption (`PDF106`), forms (`PDF107`), JavaScript (`PDF108`) or attachments (`PDF109`); consistent page size (`PDF102`); no garbled text extraction (`PDF116`); no review annotations (`PDF210`) or unsafe actions (`PDF211`); link destination integrity (`PDF221`), visible hyperref link borders (`PDF222`, warning), structural integrity via `qpdf --check` (`PDF223`) and hidden/invisible text candidates (`PDF226`, warning). Optional `qpdf`/`mutool` checks warn rather than failing when those tools are absent (`missing_optional_tools = "warn"`). |
| PDF properties | A PDF Title (`PDF206`), which viewers and screen readers show instead of the file name |
| Front matter | Literal `\title` and `\author` (`MAN008`) and a valid checksum on any ORCID iD (`MAN009`) |
| Floats | A caption on every figure and table (`MAN011`) and labels after their captions (`MAN013`, covering figures, tables and algorithms) block; a missing label (`MAN012`), an unreferenced float (`MAN014`) and review line numbers (`MAN017`) are reported as warnings through `[checks] advisory` |
| Leftovers & portability | `draft`/`anonymous` class options (`TEX102`), `showframe`/`draftwatermark` (`TEX103`), fixed output drivers (`MAN018`), local `.cls`/`.sty` shadows (`BLD104`), template boilerplate (`MAN020`), revision-colored prose (`MAN021`), private notes in comments (`PRV005`) and dead regions (`PRV008`), credential-shaped text (`PRV004`), shell escape (`PRV006`), unused files (`PKG106`), empty sections (`MAN006`), hard-coded references (`MAN007`) and layout manipulation (`MAN002`) |
| Bibliography | DOIs for articles/proceedings (`BIB104`), title capitalization (`BIB107`), fuzzy duplicates (`BIB108`), unescaped TeX specials (`BIB114`), author list syntax (`BIB115`), ISBN/ISSN checksums (`BIB116`), field hygiene (`BIB117`) and classic BibTeX ordering (`BIB118`) |
| Prose & readability | Offline prose tools (`STY402`) and GNU `style` readability with long-sentence alerts (`STY403`), as warnings that never block; LanguageTool (`NET010`) only with `--online`; see [check your writing](prose-checks.md) |

```{note}
New after Fledge 0.4.0: the checks `PDF116`, `PDF221` to `PDF223`, `PDF226`, `MAN020`,
`MAN021`, `PRV008` and `BIB114` to `BIB118`, the prose checks, and `MAN012`, `MAN014`
and `MAN017` as warnings, with `MAN015` off.
[Install the development version](installation.md#install-development-version)
to use the preset as described here before the next release.
```

## Polish with suggestions

Suggestions never change the outcome, so they are safe to try on a final
version. Pass `--suggest` to add the style (`STY*` suggestions), bibliography
(`BIB111`–`BIB113`) and build-log (`BLD013`–`BLD015`, `BLD023`) suggestions to
the preset's checks (add `--select CHK001` separately to run [chktex](chktex.md)):

```sh
fledge check paper --suggest
```

They point at obsolete commands, missing ties before references, duplicate
words, bare math operators, table and caption hygiene, skipped heading levels,
long unwrapped URLs, cited preprints and venues spelled several ways. Act on
those you agree with; a `% fledge: ignore CODE` comment silences one where it
occurs. See [suggestions](reports.md#suggestions).

Next: [check your writing](prose-checks.md).
