# Configure Fledge

Fledge reads its settings from `fledge.toml` in your paper's folder. Without one,
it runs only the checks that need no values from you. The
[settings reference](settings-reference.md) lists every setting.

## Switch on what the report did not check

A passing run ends with a line like this:

```{literalinclude} ../tests/golden/check-terminal.txt
:language: text
:start-at: Not checked (needs your settings)
:end-at: configuration.html
```

Each area it names needs a value only you know, such as your venue's page limit.
To switch them on:

1. List the presets:

   ```sh
   fledge init --list
   ```

2. Write `fledge.toml` from the one closest to your venue:

   ```sh
   fledge init paper --preset arxiv
   ```

3. Open `paper/fledge.toml`. For each commented placeholder you need, such as
   `# max_archive_bytes = 0`, remove the `#` and enter your venue's value.
4. Run the check again:

   ```sh
   fledge check paper
   ```

The line then names only the areas still off.

## Start from a preset

A preset is a commented settings file that switches on existing checks for a
common situation. It is a starting point, not a certification of venue
compliance: values such as the page limit, ZIP size and identity terms stay
placeholders for you to fill in.

% Begin generated presets: run scripts/generate_check_docs.py; do not edit by hand.

| Preset | Purpose | Active opt-in checks & transforms | Policy overrides & placeholders |
| --- | --- | --- | --- |
| `academic-prose` | Academic prose: typos, Harper, Vale FledgeAcademic, Proselint, GNU style; LanguageTool with --online | `STY402`, `STY403` | placeholders: `harper_enable_rules`, `accept_words`, `accept_wordlists`, `reject_words`, `typos_corrections`, `style_max_passive_pct`, `style_max_avg_sentence_words`, `languagetool_server_url` |
| `anonymous-review` | Double-blind review: identity terms, dead regions, figure metadata, floats | `MAN002`, `MAN011`, `MAN012`, `MAN013`, `MAN014`, `PDF104`, `PDF109`, `PKG106`, `PRV003`, `PRV004`, `PRV005`, `PRV008`, `TEX102`, `TEX103`, `TEX204` (prepare) | advisory: `MAN012`, `MAN014`; placeholders: `max_pages`, `forbid_type3_fonts`, `identity_terms`, `identity_term_matching`, `max_archive_bytes`, `image_identity_terms`, `check_float_reference_order`, `require_line_numbers`, `comment_policy`, `optimize_pdf_figures`, `pdf_figure_strip_metadata`, `optimize_raster_figures`, `raster_strip_metadata` |
| `arxiv` | Public upload: .bib for arXiv BibTeX, comments, secrets, unused files, fonts | `MAN018`, `PDF104`, `PKG106`, `PRV004`, `PRV005`, `PRV006`, `TEX013`, `TEX102`, `TEX103`, `TEX201` (prepare) | `venue_runs_index_tools = false` (`TEX012` warns); placeholders: `forbid_type3_fonts`, `max_archive_bytes`, `filename_allowed_characters`, `check_bbl_coverage`, `biblatex_bbl_format_version`, `emit_arxiv_readme`, `convert_svg_to_pdf`, `optimize_pdf_figures`, `optimize_raster_figures`, `expected_texlive_year` |
| `camera-ready` | Final version: PDF fonts/size, metadata, bibliography, floats, prose checks | `BIB104`, `BIB107`, `BIB108`, `BIB114`, `BIB115`, `BIB116`, `BIB117`, `BIB118`, `BLD104`, `MAN002`, `MAN006`, `MAN007`, `MAN008`, `MAN009`, `MAN011`, `MAN012`, `MAN013`, `MAN014`, `MAN017`, `MAN018`, `MAN020`, `MAN021`, `PDF102`, `PDF104`, `PDF105`, `PDF106`, `PDF107`, `PDF108`, `PDF109`, `PDF206`, `PDF210`, `PDF211`, `PDF212`, `PDF221`, `PDF222`, `PDF223`, `PDF226`, `PKG106`, `PRV004`, `PRV005`, `PRV006`, `PRV008`, `STY402`, `STY403`, `TEX102`, `TEX103` | advisory: `MAN012`, `MAN014`, `MAN017`; `missing_optional_tools = "warn"`; placeholders: `max_pages`, `expected_page_width_pt`, `expected_page_height_pt`, `expected_document_class`, `required_class_options`, `min_image_dpi`, `require_unicode_maps`, `min_pdf_version`, `max_pdf_version`, `check_float_reference_order`, `required_declarations`, `require_document_metadata`, `required_commands`, `manuscript_min_words`, `manuscript_max_words`, `word_count_include_mode`, `max_figures`, `max_tables`, `max_floats`, `chktex_disable_warnings`, `chktex_enable_warnings`, `chktex_check_preamble`, `chktex_quote_style`, `languagetool_mother_tongue`, `accept_words`, `accept_wordlists`, `reject_words`, `vale_styles_path`, `languagetool_server_url`, `max_archive_bytes`, `validate_biber_datamodel`, `biber_extra_entry_types`, `biber_extra_fields`, `max_references`, `required_metadata`, `verapdf_profile`, `verapdf_memory_mb`, `max_ink_coverage_pct`, `report_color_pages`, `ink_coverage_dpi`, `ink_coverage_box`, `ink_coverage_icc_profile`, `forbid_rich_black_text`, `forbid_white_overprint`, `check_stranded_headings`, `expected_texlive_year`, `required_color_space`, `optimize_pdf_figures`, `pdf_figure_strip_metadata`, `pdf_figure_object_streams`, `optimize_raster_figures`, `raster_strip_metadata`, `convert_svg_to_pdf` |

% End generated presets.

```{note}
New after Fledge 0.4.0: the `academic-prose` preset, the prose checks of the
`camera-ready` preset, and the review presets' `[checks] advisory` lists. The
`anonymous-review` and `camera-ready` presets of 0.4.0 still block on `MAN012`,
`MAN014` and `MAN015`. [Install the development version](installation.md#install-development-version)
to use the presets as described here before the next release.
```

To apply presets without writing a file, pass `--preset` to `inspect`, `check`,
`prepare`, `bib check` or `pdf check`. Later presets win key by key:

```sh
fledge check paper --preset arxiv --preset camera-ready
```

## Choose checks

Every check has a code. [The catalogue](checks.md) shows which run by default and
which are opt-in. Filter checks in the settings file or on the command line:

```toml
[checks]
select = ["TEX", "BIB1"]
ignore = ["TEX001", "BIB108"]
```

```sh
fledge check paper --select TEX --select BIB1 --ignore TEX001
```

`--select` replaces `select` from the file, and `--ignore` adds to `ignore`. A
selector is `ALL` (the default), a code such as `TEX001`, a family such as `TEX`,
a family with a number prefix such as `BIB1`, or a check's name.

The most specific selector wins, and `ignore` wins ties. Selection only filters:
it supplies no page limit, grants no network access and applies no edits.
[Always-enforced guards](checks.md#always-enforced) stay on.

Even without a settings file, Fledge checks the problems that most often trip up a
submission, for example:

- packages loaded in the wrong order around `hyperref`;
- EPS figures without a PDF version;
- a package your engine cannot run;
- invisible Unicode characters, draft or local URLs and private notes in comments.

```{note}
New after Fledge 0.4.0: several of these checks, `TEX014` to `TEX021`, `PKG009`
and `PDF116`. [Install the development version](installation.md#install-development-version)
to run them before the next release.
```

The [on-by-default list](checks.md#on-by-default) names each with its code. Three
of them depend on what the venue runs itself; see
[generated files](packaging.md#ship-generated-files). More checks of this kind are
opt-in, such as review line numbers and a shipped `.bbl`. The
[opt-in list](checks.md#opt-in-checks) shows the setting that switches on each.

### Report a check without letting it block

```{note}
New after Fledge 0.4.0: `[checks] advisory`. [Install the development version](installation.md#install-development-version)
to use it before the next release.
```

A check that you switch on, such as `require_float_labels`, blocks the run when it
fails or cannot decide. List it under `advisory` to report it as a warning:

```toml
[checks]
advisory = ["MAN012"]

[manuscript_checks]
require_float_labels = true # MAN012
```

The run then passes with warnings (exit code 1), and `prepare` writes the
submission. An always-enforced guard still blocks. Such a warning can be
[marked as reviewed](findings.md#mark-a-warning-as-reviewed).

The `anonymous-review` and `camera-ready` presets list `MAN012` and `MAN014`,
because published papers often have an unlabeled teaser or an uncited appendix
figure. To make them block, set `advisory = []`.

### Missing optional tools

When a check you switched on needs a tool that is not installed, such as `qpdf`,
`missing_optional_tools` (or `--missing-optional-tools`) decides what to report:

- `fail` (the default): the check keeps its severity, so a blocking check records
  an inconclusive error (exit code 4);
- `warn` (set by the `camera-ready` preset): an inconclusive warning (exit code 1);
- `skip`: a note that does not change the exit code.

A missing tool never counts as a pass. The [optional tools](workflow-reference.md#optional-tools)
table lists each tool and its checks.

## Discovery and precedence

Fledge looks for a settings file in the input folder, or beside a ZIP or PDF
input, then in parent folders up to the repository root. The nearest file wins,
and only that file is read. In one folder, the first of these is used:

1. `.fledge.toml`
2. `fledge.toml`
3. `.latex-prep.toml`
4. `latex-prep.toml`
5. `pyproject.toml` with a `[tool.fledge]` table, whose subtables start with
   `tool.fledge.`

The `latex-prep` names are older spellings; see
[migrating from latex-prep](upgrade.md#migrating-from-latex-prep). The search never
enters your home folder, the temporary folder or the filesystem root, unless you
name that folder, or a file in it, as the input.

Command-line options override the settings file, which overrides presets key by
key, and then the built-in defaults:

```sh
fledge inspect paper --config review.toml
fledge inspect paper --isolated
```

`--config FILE` uses exactly that file, and `--isolated` reads none. Relative
paths in a file resolve from its folder. An invalid file stops the run, and the
message suggests the closest valid setting.

## Choose the TeX engine

Fledge builds with pdfLaTeX, XeLaTeX or LuaLaTeX. The first of these that names an
engine chooses it:

1. `--engine xelatex` on the command line;
2. `engine = "xelatex"` in the settings file, or in a document under
   `workflow.documents`;
3. a `% !TEX program = xelatex` comment in the first 20 lines of the main file, as
   editors such as TeXShop write it;
4. pdfLaTeX.

```toml
engine = "lualatex" # auto (the default), pdflatex, xelatex or lualatex
```

`BLD106` records which engine built the document and why. A project `latexmkrc`
never chooses the engine, because Fledge never runs it; `BLD107` says what it would
have changed.

## Select online evidence deliberately

Fledge works offline by default. Switching on an online check and allowing network
access are separate choices:

```toml
[online_checks]
online = true
online_metadata = true
```

- `--online` and `--offline` change only the permission; a check without it is
  skipped.
- Reference checks contact each DOI and URL, and send titles to services such as
  Crossref; they never upload your files.
- `online_languagetool` (`NET010`) sends the body text to LanguageTool. Only a file
  passed with `--config` can switch it on.
- `online_max_requests` (default 40) limits the requests.
- `online_contact_email` goes only to Crossref, and reports hide it.
- A failed or skipped lookup never counts as verified, and nothing is corrected
  automatically.

## Example settings files

:::{dropdown} A minimal starter: `examples/project-config.toml`
```{literalinclude} ../examples/project-config.toml
:language: toml
```
:::

:::{dropdown} Common constraints: `examples/settings.toml`
```{literalinclude} ../examples/settings.toml
:language: toml
```
:::

:::{dropdown} More checks: `examples/checks.toml`
```{literalinclude} ../examples/checks.toml
:language: toml
```
:::

## Size, time and memory limits

Moved to [sandbox, limits and external tools](workflow-reference.md#size-time-and-memory-limits).

(renamed-settings)=
## Renamed settings

Moved to [upgrade Fledge](upgrade.md#upgrade-renamed-settings).

(package-contents)=
## Package contents

Moved to [choose what goes into the ZIP](packaging.md).

Next: [choose what goes into the ZIP](packaging.md).
