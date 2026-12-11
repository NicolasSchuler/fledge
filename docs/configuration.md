# Configure Fledge

Settings live in `fledge.toml` in the project directory. Configure only the
constraints that apply to your submission; nothing is assumed by default. For
example:

```toml
main = "main.tex"
max_pages = 10  # replace with your venue's limit, including references and appendices

[manuscript_checks]
required_metadata = ["title", "author"]
```

`fledge init /path/to/paper` writes a commented starter file. The report's
`execution.config_path` records which file was used (`null` means none). The
[settings reference](settings-reference.md) lists every accepted key, type,
default and bound; the
{download}`example configuration <../examples/project-config.toml>` shows the
defaults and a few alternatives. `fledge COMMAND --help` lists the common options
first and the advanced ones after them.

## Start from a preset

A preset is a commented settings file that switches on existing generic checks
for a common situation. Each one is a starting point, not a certification of
venue compliance: values such as the page limit, ZIP size, identity terms and
image resolution stay as placeholders for you to fill in.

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

```sh
fledge init --list
fledge init /path/to/paper --preset arxiv
fledge check /path/to/paper --preset arxiv
fledge check /path/to/paper --preset arxiv --preset camera-ready
```

`fledge init [DIRECTORY]` writes `fledge.toml` in the directory (default: the
current one): the preset's text with `--preset`, otherwise a minimal starter. It
looks for the main file as a run would, among the files that declare
`\documentclass`: when there is exactly one, the new file sets `main` to it; when
there are several, it lists them as commented `main = "..."` lines for you to
choose from, and says so. It refuses to replace an existing `fledge.toml` unless
you add `--force`, and warns when a higher-priority file such as `.fledge.toml`
would shadow the new one.

`--preset NAME` on `inspect`, `check`, `prepare`, `bib check` and `pdf check`
applies a preset without writing a file, and may be repeated (for example
`--preset arxiv --preset camera-ready`) to compose presets in order: later presets
override earlier ones key by key inside tables. The preset layer sits beneath
your settings file, and command-line options override both. Tables merge key by
key, so a file's `[submission_checks]` replaces only the keys it names and the
preset's other keys stay in effect. Top-level keys and arrays replace the preset's
value outright. The JSON report records the preset or comma-separated presets in
`execution.preset`. The `arxiv` preset's comment removal
(`source_transforms.comment_policy = "private"`) affects only `prepare`.

## Choose checks

Every check has a code, and [the catalogue](checks.md) shows which run by
default and which are opt-in. Filter them in the configuration file or on the
command line:

```toml
[checks]
select = ["TEX", "BIB1"]
ignore = ["TEX001", "BIB108"]
```

```sh
fledge inspect /path/to/paper --ignore TEX001
fledge check /path/to/paper --select TEX --select BIB1
```

`--select` replaces `checks.select` from the file; `--ignore` adds to
`checks.ignore`. Both are repeatable and available on `inspect`, `check`,
`prepare`, `bib check` and `pdf check`. An unknown selector stops the run as a
request error (exit code 4) and suggests the closest codes. A `--select` that
chooses only checks the command cannot run, such as `fledge inspect --select
PDF001` (`inspect` builds no PDF), is a usage error that names the command that
runs them; when only some of the chosen checks cannot run, a warning names them
and the run goes on. `fledge rules TEX` lists the checks of one family and marks
which run by default and which are opt-in.

`select` defaults to `["ALL"]` and `ignore` to `[]`. A selector is `ALL`, an
exact code such as `TEX001`, a family such as `TEX`, or a family plus numeric
prefix such as `BIB1`; it must match at least one registered code. The name of one
check stands for its code: the dotted name that reports show (`source.edit_marker`)
and the hyphenated name of earlier releases (`source-edit-marker`) both select
`TEX001`, in the file and on the command line, and `fledge rule` explains a check
by any of its names. Codes, prefixes and `ALL` may be written in any case
(`tex001` selects `TEX001`); empty strings, surrounding spaces, partial family
names such as `TE` and unknown codes are errors. `select = []` disables every
selectable check.

The most specific matching selector wins, regardless of list order, and `ignore`
wins ties. For example, `select = ["ALL", "TEX001"]` with `ignore = ["TEX"]` keeps
the TODO-marker check while excluding the other `TEX` checks.

Selection only filters what the command would run. It does not invent policy:

- Selecting `PDF` supplies no page limit, region, font policy or expected
  metadata; configure those values.
- Selecting `NET` grants no network access; online checks still need
  `--online` and their individual switches.
- Selecting transformation codes changes nothing; edits still need their
  options.
- [Always-enforced guards](checks.md#always-enforced) stay on, and ignoring
  their code does not bypass them. JSON reports list them under
  `execution.check_selection.always_enforced_when_applicable`.

Checks that are off do not become passes. Near its end, the terminal report of
a passing run has a short **Not checked** line naming the opt-in areas that did
not run, so a clean result is not mistaken for a full audit. JSON reports list
the same areas in `execution.not_checked`, each with its codes and the settings
that enable them.

Some default checks concern submission readiness: packages declared before
`hyperref` that must follow it (`TEX010`), EPS and PS figures, which block
preparation unless their converted PDF is shipped (`TEX011`), a package that the
chosen engine cannot run, such as fontspec under pdfLaTeX (`TEX014`), conflicting
packages or option clashes (`TEX015`), distorted `\includegraphics` dimensions
(`TEX016`), unnumbered `\label` targets (`TEX017`), dropped tabular footnotes
(`TEX018`), invisible/bidi Unicode characters (`TEX019`), draft or local URLs
(`TEX020`), external `.aux` cross-reference integrity (`TEX021`), `00README`
manifest validation (`PKG009`), garbled extracted PDF text (`PDF116`),
private-note markers in comments (`PRV007`), home-folder paths in figure metadata
(`PRV104`) and the information that included PDF figures leave in the built PDF
(`PRV105`).
Three more depend on what the receiving service runs, which you describe as
shown below: a missing generated `.bbl` (`TEX009`) or index and glossary file
(`TEX012`), and an engine the service does not offer (`TEX013`).

```{note}
New after Fledge 0.4.0: `TEX014` to `TEX021`, `PKG009` and `PDF116`.
[Install the development version](installation.md#install-development-version)
to run these checks before the next release.
```

Related opt-in policies check review line numbers (`MAN017`), output driver
options such as `[pdftex]` and the `psfig` package, which break on a service
that chooses the engine (`MAN018`, `manuscript_checks.forbid_output_drivers`, on
in the `arxiv` preset), a `\DocumentMetadata` declaration with the document
language and tagging (`MAN019`, `manuscript_checks.require_document_metadata`),
figure color spaces (`PDF313`), the TeX Live release (`BLD105`), whether a
shipped `.bbl` covers every cited key (`BIB109`) and whether a shipped biblatex
`.bbl` has the format version the receiving service expects (`BIB110`,
`submission_checks.biblatex_bbl_format_version`).

### Report a check without letting it block

```{note}
New after Fledge 0.4.0: `[checks] advisory`. [Install the development version](installation.md#install-development-version)
to use it before the next release.
```

A check that you switch on, such as `require_float_labels`, is a requirement: a
violation, or a result that cannot be decided, is an error and blocks the run.
`advisory` keeps such a check running and reports it as a warning instead:

```toml
[checks]
advisory = ["MAN012", "MAN014"]

[manuscript_checks]
require_float_labels = true     # MAN012
require_float_references = true # MAN014
```

A figure without a label is then listed with its place, and the run still passes
with warnings (exit code 1) and, for `prepare`, writes the submission.
`advisory` takes the same selectors as `select` and `ignore`, defaults to `[]`,
and has no command-line option. It changes how hard a check hits, not whether
it runs: a check that is ignored or not switched on stays off, and an
[always-enforced guard](checks.md#always-enforced) listed in `advisory` blocks
as before. The terminal report names the checks it treated this way, and JSON
reports list the selectors under `execution.check_selection.advisory`. A finding
reported this way is a warning in every respect, so a
[suppression](preparation-options.md#preservation-and-explicit-exceptions) with a
written reason can mark it as reviewed at one location.

The `anonymous-review` preset lists `MAN012` and `MAN014`, and the `camera-ready`
preset lists `MAN012`, `MAN014` and `MAN017`: a teaser figure without a label, an
appendix figure that the text never cites, or a class that activates review line
numbers through its own option is common in published papers. To make one block,
set `advisory` without it in your settings file, for example `advisory = []`.

### Missing optional tools

When a configured check needs an optional external tool (such as `qpdf`, `mutool`,
`pdftohtml`, `gs`, `verapdf`, `texcount`, `typos`, `vale`, `harper-cli`, `hunspell`,
`proselint`, `diction`, `style`, `languagetool`, `magick` or `inkscape`) that is not
installed, `missing_optional_tools` (or
`--missing-optional-tools fail|warn|skip` on the command line) decides how Fledge
reports the gap:

- `fail` (the default): preserve the check's own severity on the missing-tool
  finding (blocking checks record an inconclusive error and exit with code 4, while
  advisory prose checks such as `STY402`/`STY403` remain non-blocking warnings);
- `warn` (set by the `camera-ready` preset): downgrade the missing-tool finding to
  an inconclusive warning (exit code 1) so other checks still report cleanly;
- `skip`: record an informational skipped note without changing the exit code.

A missing optional tool never counts as a pass under any policy. See
[optional tools](workflow-reference.md#optional-tools) for the full list of optional
tools and the checks that use them.

### Describe the receiving service

Three settings under `[submission_checks]` say what the service you submit to
does itself. They decide which generated files `prepare` ships and when a missing
one is a warning:

| Setting | Default | Meaning |
| --- | --- | --- |
| `venue_runs_bibliography_tools` | `true` | The service runs BibTeX or Biber. With `false`, `prepare` ships the generated `.bbl` and a missing one warns (`TEX009`) |
| `venue_runs_index_tools` | `true` | The service runs makeindex and makeglossaries. With `false`, a missing index, glossary or nomenclature file warns (`TEX012`); the `arxiv` preset sets it |
| `venue_engines` | `[]` (any) | The engines the service compiles with; a build with another engine warns (`TEX013`). The `arxiv` preset lists `pdflatex` and `xelatex` |

[Generated files](preparation-options.md#generated-files) explains what
`prepare` ships and how the archive rebuild proves that the files suffice.

## Discovery and precedence

Discovery starts at the input directory, or at the parent directory of a ZIP or
PDF input; configuration inside a ZIP is never loaded. The nearest directory
with a configuration file wins. Within one directory the first of these that
exists is used, and the others are ignored:

1. `.fledge.toml`
2. `fledge.toml`
3. `.latex-prep.toml`
4. `latex-prep.toml`
5. `pyproject.toml` containing `[tool.fledge]` (or the older `[tool.latex-prep]`)

The two `latex-prep` file names are the older spellings; see
[migrating from latex-prep](installation.md#migrating-from-latex-prep). They rank
above `pyproject.toml`, so a leftover `latex-prep.toml` shadows a `[tool.fledge]`
table beside it. A `pyproject.toml` without a `[tool.fledge]` or `[tool.latex-prep]`
table is skipped, but one that is not valid TOML stops the run with "Cannot read
settings": Fledge cannot know that the file was not meant for it. Repair the file,
or choose a settings file with `--config` or skip discovery with `--isolated`.
Discovery stops at a repository root (a directory containing `.git` or `.hg`).

Discovery never climbs into your home directory, the system temporary directory or
the filesystem root, so there is no user-wide configuration, and a file another user
left in `/tmp` cannot configure a project that lies inside it. It reads such a
directory only when you named it yourself: when the input is that directory, or is a
ZIP or PDF file lying directly in it (`fledge inspect /tmp/paper.zip` reads
`/tmp/fledge.toml`). Nothing above that directory is read, and a project folder such as
`/tmp/paper` does not read the configuration of `/tmp`. Only one file is used; files from
different directories are not merged.

Precedence, from highest to lowest: command-line options, the selected settings
file, a `--preset`, and the built-in defaults. Negative options such as
`--no-format` and `--offline` override the file too.

```sh
fledge inspect paper --config review.toml
fledge inspect paper --isolated --jobs 1
```

`--config FILE` uses exactly that file and skips discovery. `--isolated` skips
discovery and uses the defaults plus command-line options; it cannot be combined
with `--config`. Relative paths inside a file, such as template references,
resolve from that file's directory. Invalid TOML, unknown settings, wrong types
and unknown selectors stop the run before it starts. The message names the file
or option the value came from and suggests the closest valid setting. An invalid file is never silently replaced by an
ancestor's.

## Use pyproject.toml

Only the `[tool.fledge]` table and its subtables are loaded; unrelated project and tool settings are ignored. An
explicitly supplied `pyproject.toml` must contain it.

```toml
[tool.fledge]
jobs = 2
max_pages = 10

[tool.fledge.checks]
select = ["ALL"]
ignore = ["TEX001"]

[tool.fledge.manuscript_checks]
required_metadata = ["title", "author"]
```

For a dedicated settings file, omit the `tool.fledge` prefix:

```toml
jobs = 2
max_pages = 10

[checks]
select = ["ALL"]
ignore = ["TEX001"]

[manuscript_checks]
required_metadata = ["title", "author"]
```

Threshold, policy, transformation and network options live in the typed tables
documented in the [settings reference](settings-reference.md). See also
[the check catalogue](checks.md),
{download}`constraint settings <../examples/settings.toml>`, and
{download}`additional check settings <../examples/checks.toml>`.

## Choose the TeX engine

Fledge builds with pdfLaTeX, XeLaTeX or LuaLaTeX. The first of these that names an
engine chooses it:

1. `--engine xelatex` on the command line;
2. `engine = "xelatex"` in the settings file (or `engine` of a document under
   `workflow.documents`);
3. a `% !TEX program = xelatex` comment among the first 20 lines of the main file, as
   TeXShop, TeXstudio, TeXworks and VS Code write it (`% !TEX TS-program` and TeXShop's
   `xelatexmk` spelling work too; the name is case-insensitive);
4. pdfLaTeX.

The default, `engine = "auto"`, leaves the choice to the magic comment. `BLD106` records
which engine built the document and what chose it; a comment that names a program Fledge
cannot run, such as `uplatex`, is a warning and the document builds with pdfLaTeX. A
project `latexmkrc` never chooses the engine, because Fledge runs latexmk with `-norc` and
never executes that file; `BLD107` says what the file would have changed and suggests
`--engine` when its `$pdf_mode` selects another engine.

```toml
engine = "lualatex" # auto (the default), pdflatex, xelatex or lualatex
```

## Size, time and memory limits

Fledge bounds what one job may import, write and run. The defaults suit ordinary
papers; raise a limit when an error message names it.

| Setting | Default | What it bounds |
| --- | --- | --- |
| `max_files` | 10000 | Files and folders together in an imported project or ZIP |
| `max_depth` | 32 | Folder levels in an imported project or ZIP |
| `max_bytes` | 268435456 (256 MiB) | The default of `max_import_bytes` and `max_generated_file_bytes` below |
| `max_import_bytes` | `max_bytes` | Combined size of all files in a project folder or ZIP import, of the copy each build makes of the sources, and of the prepared archive when it is extracted again to verify it |
| `max_generated_file_bytes` | `max_bytes` | Size of any one file a tool may write, and the largest PDF or image a tool opens |
| `jobs` | The number of CPUs, at most 4 | Operations that run at once (`--jobs`); 1 runs everything one after another |
| `build_jobs` | 1 | TeX builds that run at once (`--build-jobs`), for example of several documents |
| `render_jobs` | Half the number of CPUs, from 1 to 4 | PDF pages rendered at once (`--render-jobs`) |
| `timeout_seconds` | 120 | One tool command (`--timeout-seconds`) |
| `job_timeout_seconds` | 600 | The whole job (`--job-timeout-seconds`) |
| `build_memory_mb` | 1024 | Memory of one build command, and the most that one PDF measurement may use |
| `memory_mb` | 2048 | Memory shared by all running tools; it must allow `build_memory_mb` plus 128 MiB for the coordinator |
| `max_temporary_bytes` | 2147483648 (2 GiB) | Temporary data of the whole job |

The parallelism defaults follow the CPUs that Fledge may use, so a laptop with
eight cores runs four operations and four page renders at once, and a two-core
runner two and one. Every operation still reserves its share of `memory_mb`, so on
a machine with many cores and a small memory budget the extra workers wait rather
than overcommit. A PDF measurement, such as `pdffonts` or `pdfimages -list`, may
use 64 MiB plus 2 MiB for each MiB of the PDF, at most `build_memory_mb`, so a
40 MiB PDF full of figures gets 144 MiB. Reports record the values in effect
under `settings`. On the
command line, an out-of-range number, such as `--jobs 0` or `--max-pages 0`, is a
usage error (exit code 64), and `--help` shows each range.

`max_bytes` is the one number that older settings files use for both byte limits,
and it keeps working: set alone, it gives `max_import_bytes` and
`max_generated_file_bytes` the same value. An explicit `max_import_bytes` or
`max_generated_file_bytes` wins for its own purpose, and the other limit keeps
following `max_bytes`. The two limits answer different questions, so a large
data-heavy project can raise the import total without letting a runaway tool write a
file of that size:

```toml
max_bytes = 268435456                  # default for both limits below: 256 MiB
max_import_bytes = 1073741824          # projects, ZIP files and build copies up to 1 GiB
max_generated_file_bytes = 268435456   # no tool file above 256 MiB
```

A tool workspace may hold at most four times `max_generated_file_bytes` in total, and
that includes the copy of your sources. Fledge therefore rejects settings in which
`max_import_bytes` is more than four times `max_generated_file_bytes`, and the error
names both. The example is the largest import total that 256 MiB per file allows. A limit
you leave unset follows `max_bytes`, so lowering `max_generated_file_bytes` alone also
needs a lower `max_import_bytes` (or a lower `max_bytes`). A job that exceeds a limit
stops with a finding that names it. Reports record all three byte settings under
`settings`; `max_import_bytes` and `max_generated_file_bytes` are `null` when you did not
set them.

## Similar names, different checks

A few settings look alike but belong to different checks. They are independent: set
whichever applies, or both with different values.

- **`min_stroke_width_pt`** exists in two places. Under `[pdf_checks]` it enables
  `PDF213`, which reads the stroke width that MuPDF reports for each drawn stroke and
  scales it by the placement transform, but only where that transform is uniform;
  hairlines and nonuniform transforms are not measured. Under
  `[rendered_pdf_artwork]` and `[included_figure_artwork]` it enables `PDF309`, which
  measures the thickness of each straight segment perpendicular to its direction after
  a full affine transform, so it also catches a figure that was stretched in one
  direction (curves and text still need a uniform transform). `rendered_pdf_artwork` applies it to the final PDF and
  `included_figure_artwork` to each included PDF figure.
- **`require_embedded_fonts`** is a top-level setting that requires every font in the
  final PDF to be embedded (`PDF104`). **`require_embedded_figure_fonts`**, under
  `[pdf_checks]`, applies the same requirement to each PDF figure you include
  (`PDF212`).

(renamed-settings)=
## Renamed settings

Three settings have clearer names. Their former names are still accepted, but
a settings file or preset layer must not use both spellings of one setting.
Reports record the current names.

| Former name | Current name |
| --- | --- |
| `format` | `apply_formatting` (the `--format` option is unchanged) |
| `pdf_artwork` | `rendered_pdf_artwork`: artwork checks of the final PDF |
| `figure_artwork` | `included_figure_artwork`: artwork checks of each included PDF figure |

(package-contents)=
## Package contents

`prepare` ships the inputs the build needs, using the build trace and the literal
dependency graph. Unrelated files are left out of the copy, and `--no-cleanup`
does not retain them.

List extra files that must ship even when the build never reads them:

```toml
[package]
include = ["extras/cover-letter.txt", "data/results.csv"]
```

Entries are exact paths relative to the input project (or the selected document's
source directory); globs are rejected. They follow the flat filename map, so keep
them source-relative with `--layout flat`. `include` is a packaging choice, not a
check: it ships the files whatever the check selection, and a listed file that is
missing or unsafe blocks preparation.

To also verify that a file is present and has the expected kind, use
`submission_checks.required_deliverables` (`PKG104`). Its files, and
project-side `template_references` files, are still retained for compatibility,
but `[package] include` is the recommended way to ship extras.

```toml
[submission_checks]
required_deliverables = { "extras/cover-letter.txt" = "text", "data/results.csv" = "file" }
# template_references = { "styles/template.cls" = "../approved/template.cls" }
```

Supported deliverable kinds are `file`, `text`, `pdf`, and `zip`; presence/type
checks do not assess content adequacy. External template-reference paths resolve
from the settings file's directory.

For `workflow.documents`, `include` globs restrict the candidate inputs available
to that document. They do not force unused matches into the archive; include the
dependencies and any listed extras in that candidate set. Omitting the patterns
makes all files in the source directory candidates, not automatic deliverables.
A missing or incomplete build trace blocks preparation. The
[technical reference](workflow-reference.md#how-package-contents-are-selected)
describes the selection and verification sequence.

## Select online evidence deliberately

Offline is the default. An individual remote check and network permission are
separate choices:

```toml
[online_checks]
online = true
online_metadata = true
# online_contact_email = "you@example.org"
```

- `--online` and `--offline` on `inspect`, `check`, `prepare` and `bib check`
  override permission only; they do not select checks. A selected check without
  permission is reported as skipped, and with no check selected no request is made.
- Reference checks disclose DOI/URL targets to the destination and selected
  reference titles to Crossref/metadata providers without uploading manuscript or
  bibliography files. When `online_languagetool` (`NET010`) is explicitly enabled
  in a trusted configuration, Fledge sends extracted body prose (with inline LaTeX
  commands/math tagged as markup unless `languagetool_use_annotated_text = false`)
  with `inputLogging=no` to LanguageTool Plus or the configured
  `languagetool_server_url`; auto-discovered project configs cannot enable
  `online_languagetool` or set `languagetool_server_url` without `--config`.
- Entries come from the `.bib` resources the selected document declares, so an
  unused backup copy spends no requests; without a resolvable declaration every
  `.bib` file in the project is used.
- `online_max_requests` (default 40, at most 1000) is one budget shared by all
  selected online checks of a document. Entries beyond it report `request_limit`
  and are never treated as verified.
- `online_contact_email` adds `mailto:` to the `User-Agent` header of requests to
  `api.crossref.org` only, which lets Crossref use its polite pool. Requests to
  every other host, such as a DOI resolver or a linked site, never carry it. No
  finding contains it, and the settings that the JSON report, the HTML report and the
  diagnostics bundle record show `"<set>"` instead of the address, so a shared report
  does not reveal it.
- A normal `prepare` checks the final archive extraction once, after
  transformations, so it inspects the references in the prepared package; if
  preparation stops earlier, an info `online.not_reached` note says the selected
  checks did not run. `inspect`, `check`, `bib check` and `prepare --dry-run` check
  the initial snapshot. Preparation spends no second request budget on the
  baseline.
- Remote failures remain advisory evidence, never successful validation or
  permission to apply automatic corrections.

## External tool configuration and isolation

Fledge runs every external tool in a scrubbed, network-free sandbox and applies a
strict boundary to native tool configuration files:

- **Never executed or adopted directly** (`latexmkrc`, `biber.conf`, `luaotfload.conf`,
  `texmf.cnf`, `dvipdfmx.cfg`, raw `texcount -opt=` files, `verapdf` `plugins.xml`):
  Fledge suppresses auto-discovery (`-norc`, `--noconf`, `parse_first_line=f`,
  `--nosocket` for LuaLaTeX, isolated `APPDATA`/`INKSCAPE_PROFILE_DIR`, strict
  ImageMagick `policy.xml` with `png:`/`jpeg:` coder pinning) and exposes safe
  declarative settings in `fledge.toml`:
  - `[build_checks]`: `max_build_passes` (1–10), `bibtex_min_crossrefs` (1–10000).
    Project-level `luaotfload.conf`, `luaotfloadrc`, and `.luaotfloadrc` files are
    reported (`BLD107`) and stripped from disposable LuaLaTeX build copies, and
    LuaLaTeX builds receive an isolated ephemeral `HOME`.
  - `[bibliography_checks]`: `biber_no_std_macros`, `biber_no_xname`,
    `biber_extra_entry_types`, `biber_extra_fields` (synthesized into a DOCTYPE-free
    datamodel XML passed with `--noconf --configfile`).
  - `[manuscript_checks]`: TeXcount `word_count_include_mode` (`"separate"` or
    `"merge"`), `word_count_weights` (7 nonnegative integers),
    `word_count_include_bibliography`, `word_count_macro_rules`,
    `word_count_env_rules` (screening all staged files for `%TC:template`,
    `%TC:fileinclude`, `%TC:insert`, `%TC:subst`, unsafe `\input`/`\import` targets,
    and Perl open/glob hazards in `main`), plus ChkTeX overrides
    `chktex_disable_warnings` (1–49), `chktex_enable_warnings` (1–49),
    `chktex_check_preamble` (`true` -> `-H1`, `false` -> `-H0`, omitted preserves
    ChkTeX/`.chktexrc`), `chktex_ignore_inline_suppressions`, and
    `chktex_quote_style` (`"logical"` / `"traditional"`).
  - `[pdf_checks]`: veraPDF `verapdf_profile` (including `wt1r`),
    `verapdf_profile_file` (frozen `.xml`, no DTD/ENTITY; always requires explicit
    `--config` because veraPDF evaluates executable rule expressions inside its JVM),
    `verapdf_max_failures_displayed` (default 10), `verapdf_memory_mb` (256–8192,
    default 512); Ghostscript `ink_coverage_dpi` (36–300, default 75),
    `ink_coverage_box` (`"crop"`, `"media"`, or `"trim"`), and
    `ink_coverage_icc_profile` (frozen `.icc`/`.icm`; auto-discovered project configs
    cannot point it outside the project root without `--config`).
  - `[prose_checks]`: offline prose linters (`linters`: `"typos"`, `"harper-cli"`,
    `"vale"`, `"hunspell"`, `"proselint"`, `"diction"`, `"languagetool"` for
    `STY402`), shared `language`, `accept_words`, `accept_wordlists`,
    `reject_words`, tool-specific tuning (`vale_styles`, `vale_rule_levels`,
    `harper_ignore_rules`, `proselint_disabled_checks`, `languagetool_level`,
    `languagetool_disabled_rules`, etc.), and GNU `style` readability
    (`check_readability`, `style_max_sentence_words` for `STY403`). Fledge
    auto-stages fallback pure-YAML Vale styles from `~/.local/share/vale/styles`
    and complete Hunspell `.dic`/`.aff` pairs from `~/Library/Spelling` /
    `~/.local/share/hunspell`; auto-discovered project configs cannot point
    `vale_styles_path` or `hunspell_dictionary_paths` outside the project root
    without `--config`. For online LanguageTool Plus (`NET010`), set
    `online_checks.online_languagetool = true` with `--online` (and `--config`
    when defined in a project `fledge.toml`) and supply credentials via
    `FLEDGE_LANGUAGETOOL_USERNAME` and `FLEDGE_LANGUAGETOOL_API_KEY`.
  - `[source_transforms]`: `qpdf` `pdf_figure_object_streams` (`"generate"`,
    `"preserve"`, `"disable"`), `pdf_figure_remove_unreferenced_resources`,
    `pdf_figure_strip_metadata`; ImageMagick `raster_jpeg_quality` (1–100),
    `raster_strip_metadata` (strips EXIF/XMP/comment and PNG textual chunks while
    preserving ICC profiles), `raster_colorspace` (`"sRGB"` / `"Gray"`); Inkscape
    `svg_export_pdf_version` (`"1.4"` / `"1.5"`), `svg_export_text_to_path`,
    `svg_export_area` (`"page"` / `"drawing"`), `svg_export_dpi` (72–1200, default 300;
    SVG XML pre-scan rejects DTD/ENTITY/XInclude, external URIs, and unbundled relative
    artwork references).
- **Validated allowlist and clean re-serialization** (`.chktexrc`, `tex-fmt.toml`,
  `typos.toml`, `.vale.ini`, `proselint.json`): Fledge parses the project file within
  size and symlink bounds, refuses unsafe keys or modes, layers `fledge.toml` settings
  on top, and writes a clean copy into the per-command workspace. For `tex-fmt`, set
  `[formatting_options]` knobs (`wrap`, `wrap_min`, `use_tabs`, `format_tables`,
  `lists`, `verbatims`, `no_indent_envs`, `wrap_chars`, `use_project_config`).

Next: [change the submitted copy](preparation-options.md).
