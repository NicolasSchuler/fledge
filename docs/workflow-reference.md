# Sandbox, limits and external tools

This page holds the technical detail behind [how Fledge works](workflow.md): the
limits of a job, how external tools run in the sandbox, the optional tools and the
macOS preparations for Biber and LuaLaTeX. It also lists the implemented areas, the
settings tables, the report formats, redaction and the LaTeX syntax that the scanner
follows.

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
under `settings`. On the command line, an out-of-range number, such as `--jobs 0`
or `--max-pages 0`, is a usage error (exit code 64), and `--help` shows each range.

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

## Execution and resource limits

The options in the table set a limit for one run:

```sh
fledge prepare ./paper --output /tmp/prepared-paper \
  --jobs 4 --render-jobs 2 --job-timeout-seconds 600
```

For `check`, baseline PDF analysis can begin while source checks continue. For
`prepare`, source checks and PDF analysis wait for baseline dependency
selection. PDF inventories, comparison sides and final verification branches
overlap; page pairs and formatting files use bounded workers. The baseline,
transformation, prepared build and archive rebuild gates stay ordered, and
publication waits for every required result. `--build-jobs` bounds overlapping
builds of independent document packages.

When staging changed nothing, so that the prepared copy holds the baseline's
sources byte for byte (no edit applied and no file left out), `prepare` reuses
the baseline build instead of building the same sources again: the
`transformed` stage is recorded as `skipped`, that build's findings and the
comparison of the baseline PDF with itself are left out, and the archive rebuild
still runs and must match. Comparisons render ranges of pages in one `pdftoppm`
process each, and each PDF of a job is rendered and measured once, so the
prepared PDF that two comparisons share is not rendered twice.

Every expensive step shares one CPU and memory budget. The coordinator reserves
128 MiB; render reservations account for both RGB buffers. Renderer and formatter
subprocesses each have a 128 MiB cap. One monitor samples aggregate memory and
temporary disk use; these are sampled limits that can overshoot briefly, not
operating-system guarantees. Memory is read from the process table (`ps`); a
sample in which `ps` does not answer within 2 seconds is skipped and memory is
measured again at the next one, while the disk limits still apply. After three
such samples in a row, or after one when the last measurement was above three
quarters of a memory limit, the run stops the programs and ends as "could not
check" (exit code 4, or 3 when the paper also needs a fix), because Fledge could
not watch the programs it runs; this says nothing about the paper. JSON `execution`
records estimates, observed peaks, timings, how many samples found `ps` too slow
(`slow_process_tables`) and whether accounting was available.

An optional fixed `source_date_epoch` gives separate runs the same PDF build date.
Cancellation stops new work and drains running tools before the workspace is
removed. Each input PDF is frozen once per job, and workers get separate writable
directories with read-only access to the frozen inputs.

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

(optional-tools)=
## Optional tools

An optional tool is needed only for the checks or transforms that use it. When a
configured check's optional tool is missing,
[`missing_optional_tools`](configuration.md#missing-optional-tools) decides how the
report shows the gap. Fledge never installs tools during a run. [Install Fledge](installation.md#optional-tool-notes)
says where to install them and what some of them need.

```{note}
New after Fledge 0.4.0: most tools in this table, among them every prose tool with
the bundled `FledgeAcademic` Vale style and the `academic-prose` preset, and
`missing_optional_tools`. [Install the development version](installation.md#install-development-version)
to use them before the next release.
```

% Begin generated optional-tools: run scripts/generate_check_docs.py; do not edit by hand.

| Tool | Checks / transforms | Probed by `doctor` | Purpose |
| --- | --- | --- | --- |
| `biber` | `BIB119` | Yes | Biblatex `.bib` datamodel validation (`biber --tool --validate-datamodel`) and Biber builds |
| `chktex` | `CHK001` | Yes | LaTeX style linting reported as suggestions; see [lint with chktex](chktex.md) |
| `diction` | `STY402` | Yes | Opt-in wordiness and cliche checking (`prose_checks.linters = ["diction"]`) |
| `gs` | `PDF227`, `PDF228` | Yes | Ghostscript per-page CMYK total ink coverage and color-page inventory |
| `harper-cli` | `STY402` | Yes | Opt-in offline prose grammar and typo linting (`prose_checks.linters = ["harper-cli"]`) |
| `hunspell` | `STY402` | Yes | Opt-in dictionary-backed spell-checking (`prose_checks.linters = ["hunspell"]`) |
| `inkscape` | `PKG203` | Yes | Opt-in copy-only SVG-to-PDF conversion during `prepare` |
| `languagetool` | `STY402` | Yes | Optional offline LanguageTool CLI (`prose_checks.linters = ["languagetool"]`; see also `NET010` for LanguageTool Plus / server HTTP API) |
| `magick` | `PKG203` | Yes | ImageMagick raster figure optimization/downscaling during `prepare` |
| `mutool` | `PDF213`–`PDF216`, `PDF226`, `PDF229`, `PDF301`, `PDF304`–`PDF307`, `PDF309`, `PDF310`, `PDF313` | Yes | MuPDF paint and drawing traces (stroke width, color space, contrast, clipping, rich black, invisible text) |
| `pdftohtml` | `PDF202`–`PDF204`, `PDF231` | Yes | Poppler text geometry (rendered text size, printable text bounds, text overlap, stranded headings) |
| `proselint` | `STY402` | Yes | Opt-in editorial prose linting (`prose_checks.linters = ["proselint"]`) |
| `qpdf` | `PDF209`–`PDF211`, `PDF217`–`PDF224`, `PDF230`, `PDF308`, `PDF402`–`PDF405`, `PKG203` | Yes | PDF object, annotation, action, bookmark, transparency, link, structure-tree, integrity and figure optimization checks |
| `style` | `STY403` | Yes | Opt-in GNU `style` readability metrics and sentence alerts (`prose_checks.check_readability`) |
| `tex-fmt` | `FMT001`–`FMT004`, `FMT101`–`FMT103` | Yes | Read-only LaTeX formatting checks (`fledge fmt`) and opt-in formatting during `prepare` |
| `texcount` | `MAN023` | Yes | Opt-in manuscript word-count bounds (`manuscript_min_words` / `manuscript_max_words`) |
| `typos` | `STY402` | Yes | Opt-in prose typo linting (`prose_checks.linters = ["typos"]`) |
| `vale` | `STY402` | Yes | Opt-in offline Vale style-pack and vocabulary linting (`prose_checks.linters = ["vale"]`) |
| `verapdf` | `PDF406` | Yes | Opt-in ISO PDF/UA and PDF/A conformance validation (`pdf_checks.verapdf_profile`) |

% End generated optional-tools.

## Biber on macOS

TeX Live ships Biber on macOS as a self-extracting universal binary that cannot
unpack and run itself inside the sandbox. When `bibliography_backend` is `auto`
or `biber`, Fledge extracts the host-architecture slice into a folder under the
job directory, runs a sandboxed warm-up that unpacks the payload there, makes the
copy read-only and grants execution only to that sealed copy.
`bibliography_backend = "bibtex"` skips this, and Linux needs no preparation.

With `auto`, Fledge prepares Biber only when a source file (`.tex`, `.sty`,
`.cls` and similar) mentions `biblatex`, even in a comment. Otherwise the build
runs with Biber blocked. If that build still writes a `.bcf` file, because a
class or package loads biblatex indirectly, Fledge discards it and rebuilds once
with Biber prepared; `tools.bibliography.biber_preparation` in the JSON report
records either decision.

The copy costs about 175 MB of temporary space and about 10 seconds once per job.
Both count against `max_temporary_bytes`; keep that above about 250 MB for Biber
jobs. If preparation fails and the build needs Biber, Fledge reports a `BLD202`
finding instead of running Biber unconfined.

## LuaLaTeX font cache on macOS

luaotfload builds a database of every font it can see before LuaLaTeX can load a font
by name, which takes several seconds. On macOS, the first LuaLaTeX build of a job runs a
sandboxed warm-up that writes this database into a folder under the job directory, which
is then made read-only. Each LuaLaTeX build of the job gets a copy of the database and
reads the warm-up's font caches, so later builds skip the scan. The folder counts against
`max_temporary_bytes` like the Biber copy. If the warm-up fails, builds run without it,
only more slowly. A LuaLaTeX build keeps the font caches it writes until the job ends,
because `BLD108` reads from them which font files the build loaded.

## Implemented areas

| Area | Current functionality |
| --- | --- |
| Import | Folder or ZIP; wrapper-directory handling; traversal, link, collision and size checks; OS metadata excluded; nonportable names kept with a warning |
| Sources | Root discovery, supported dependency paths, duplicate labels and unfinished-work diagnostics |
| Manuscript | Configurable class/package policies, abstract/count/heading/word-count (`MAN023`) constraints, literal author metadata, ORCID, declarations, float captions/labels/references, figure-description presence, plus opt-in offline prose linting (`STY402`) and readability (`STY403`) |
| Flat layout | Deterministic mapping and explicit filename overrides; literal import/subfile contexts, selected data readers and local font paths; protected naming contracts |
| Bibliography | Local checks plus opt-in field layout/removal, cited-only proposals, explicit key/merge mappings, guarded metadata edits and preservable key ordering |
| Formatting and source edits | `tex-fmt` diffs/idempotence with allowlist-validated `tex-fmt.toml` layering, project exclusions, protected regions and blank-line policies; opt-in comment/dead-region cleanup, standalone input merging, BibTeX `.bbl` inlining, `00README.json` (`PKG202`), and copy-only figure optimization/SVG/TikZ preparation (`PKG203`) |
| Builds | Fresh isolated copies, controlled `latexmk` with glossary, acronym and nomenclature rules, the engine from `--engine`, the `engine` setting or a `% !TEX program` comment, explicit bibliography-backend selection, shell escape disabled, host-font and log-derived checks, and recorder-observed package/date/shadow policies |
| PDF | Page/text/region and artwork measurements, explicit heading expectations, bounded Type 3/structure checks, configured contrast samples, grayscale previews and text/render comparisons |
| Privacy and bundle | Configured identity scans, bounded figure-metadata scans, home-folder paths and included-PDF information in the built PDF, an opt-in line that keeps included-PDF information out, guarded source metadata edits and final-PDF rechecks; filename/type/deliverable/size/template policies |
| Suggestions | Opt-in style advice (`STY`), bibliography suggestions, build-log notes and the chktex lint, reported apart from the outcome and silenced with `% fledge: ignore CODE` |
| Online references | Separately enabled DOI, Crossref/DataCite/OpenAlex/DBLP metadata/candidate/notice, public-link, and opt-in LanguageTool Plus/server prose (`NET010`) checks with request limits; no automatic corrections |
| Packaging | Build-traced and literal dependencies plus extra files listed in `[package] include`; generated index, glossary and (when the venue needs it) bibliography files; independent document selections; deterministic ZIP, fresh extraction and rebuild for each; all selected packages must verify before release |
| Interface | CLI and standalone PDF inspection; terminal/compact/JSON/HTML/CI reports, scoped review decisions, unverified diagnostic exports and a rule catalogue |
| Concurrency | Shared CPU/memory/build/render admission; overlapping PDF branches and inventories; bounded page-rendering and formatting workers; serial mode |

## Settings tables

CLI options override the configuration file, which overrides a selected preset
and the built-in defaults. See [configuration](configuration.md) for discovery.

| Table | Configuration scope |
| --- | --- |
| `checks` | Check-code/family selection and exclusions; required release and transformation guards remain enforced |
| `bibliography_checks` | Citation scope, explicit entry-type fields/DOI expectations and optional bibliography heuristics |
| `build_checks` | Overflow tolerance in TeX points; recorder-observed `.sty`/`.cls` allow/deny/required policies, minimum dates and local-shadow hints |
| `manuscript_checks` | Literal package declarations, abstract/heading/metadata/declaration policies and source float structure |
| `pdf_checks` | Explicit page ranges/regions, text geometry, metadata, object policies, veraPDF conformance, ink coverage and drawing measurements |
| `prose_checks` | Opt-in offline prose linters (`STY402`), shared wordlists, language/dialect and tool-specific rule tuning, and GNU `style` readability (`STY403`) |
| `package` | Extra project files to ship although the build never reads them (`include`); a packaging choice, not a check |
| `submission_checks` | Identity terms (whole-word matching by default; `identity_term_matching = "substring"` matches inside words), optional privacy scans, basename/extension policies, deliverables, archive size and local template references |
| `online_checks` | Network permission, individual remote-check switches, contact address and request/response/concurrency limits; see [online evidence](configuration.md#select-online-evidence-deliberately) |
| `source_transforms`, `formatting_options` | Copy-only source edits, flat filename overrides, formatter exclusions/protected regions and blank-line policy |
| `bibliography_transform` | Explicit formatting, field removal, cited-only output, key/merge mappings, guarded field edits and ordering |
| `metadata_privacy`, `structure_checks` | Selected literal metadata edits/image-metadata terms, per-author grammar, rendered heading expectations and supported tagged-PDF structure |
| `rendered_pdf_artwork`, `included_figure_artwork` | Separate final-document and input-PDF artwork policies; regions refer to each inspected PDF's own coordinates. The former names `pdf_artwork` and `figure_artwork` are still accepted |
| `workflow`, `reporting` | Independent document packages, repeated baselines, comparison tolerances and exact scoped review decisions |

`fledge pdf check FILE` reports settings that need a source project (source/PDF
metadata matching, input-figure font and artwork policies) as info "not run"
instead of blocking.

## Report formats

The default terminal report puts blocking failures first, then inconclusive checks
and warnings. Each finding shows its code, name, location, observed issue and
next step. Passed results and scope notes are counted but listed only with
`--show-passed` in terminal, compact and CI output; JSON and HTML always list
them. Terminal, compact, CI and HTML output add an `Evidence:` excerpt: the first
three recorded items and a count of the rest. The excerpt is left out when it only
repeats the message or the finding's location. A terminal report with more than
20 changes summarizes them by kind unless `--diff` is given; compact output
always summarizes, and JSON lists every change. Colors are decoration only.
Every format except JSON uses the same order, shows a finding repeated in
several stages once, summarizes checks that did not run after a failed step,
and labels the statuses `skipped` and `not_applicable` as `not checked` and
`not applicable`. JSON keeps every copy and the raw status values.

Compact output writes one plain line per finding with no table, ANSI styling or
hard wrapping; embedded newlines are escaped. Progress goes to stderr, and
`--quiet` suppresses it. `--json` is an alias for `--output-format json` and
writes only JSON to stdout. On the demo paper of the [home page](index.md):

```sh
fledge inspect paper --output-format compact
```

% Begin generated sample: inspect-compact

```text
blocked | 2 errors, 1 warning, 0 inconclusive, 3 not applicable, 2 passed results | scope: source and bibliography checks; compilation and PDF checks not run
document: main.tex
settings: defaults (no settings file)
TEX005 error/failed sections/results.tex:4 | Missing source dependencies: \includegraphics names 'figures/speed', but the project has no such file. Fledge looked for figures/speed.pdf, figures/speed.png, figures/speed.jpg, figures/speed.mps, figures/speed.jpeg (+11 more). | next: Add the file to the project or correct the name in \includegraphics.
BIB101 error/failed sections/results.tex:2 [bibliography coverage and fields] | Source citation coverage: Citation key 'missing2025' has no entry in refs.bib. | next: Correct the citation key, or add an entry with this key to the bibliography file.
TEX001 warning/failed sections/results.tex:7 | Unfinished text markers: Possible unfinished editing or placeholder text: 'TODO'. | next: Finish or remove the marked draft text after reviewing its context.
verdict: Blocked: 2 problems to fix. Start with TEX005 (Missing source dependencies) at sections/results.tex:4.
```

% End generated sample

```{note}
New after Fledge 0.4.0: the wording of this output. [Install the development version](installation.md#install-development-version)
to see the same output before the next release.
```

`--html-report FILE` writes an escaped offline report with recorded-region
diagrams, source diffs, file inventories and bounded before/after PDF pages.
Affected pages have an optional difference overlay. Eight page pairs and 12 MiB
of PNG data are shared across the run; omitted or unavailable previews are
labeled. Image bytes stay outside JSON and are embedded only in HTML. Capture
does not change comparison verdicts. See [visual differences](reports.md#visual-pdf-differences).
`--output-format html` writes the same document to stdout. `--output-format ci`
emits escaped GitHub Actions annotations. `--diagnostics ZIP` exports sanitized
reports and diffs as **unverified diagnostic material**, never a submission
package. Grayscale previews go to `--preview-output DIR`, or under `previews/`
in a successful preparation output. `--report FILE` saves JSON even when a run
is blocked; a successful `prepare` always saves `report.json` with its output.

## Redaction

Known credential patterns and credential-bearing URLs are redacted in every
report format, including settings, tool inventories and diffs. A plain URL
username (`ssh://git@host`) or a `mailto:` address is not a secret, whereas
`user:password@` and token-like usernames are redacted; short secrets are
replaced only as whole words. A setting or tool record whose name ends like a
credential's (`password`, `api_key`, `token`) has its value redacted wherever it
appears. The keys of a finding's `details` name what the check observed, so they
never mark a value as a secret: BIB107 lists the words of a title under `tokens`,
and those words stay visible; the text of the details is still searched for
credentials. Redaction protects report handoff. It does not
remove credentials from the submitted sources; the opt-in `PRV004` secret scan
finds candidates there.

## Supported source syntax

Flattening uses a conservative scanner for literal TeX commands, not a TeX
interpreter. It supports literal `input`, `include`, `includegraphics`,
`graphicspath`, `bibliography`, `addbibresource` and `bibliographystyle`, plus
literal `import`/`subimport`, constrained `subfile` bodies, selected data readers
and explicit local font filenames. Dynamic or unsupported path handling blocks
flattening rather than guessing. Filename maps and diffs are visible; local
class/style and main job-name contracts constrain renaming. Source merging
handles standalone literal `input` lines only. Bibliography inlining requires an
explicitly selected BibTeX `thebibliography` file.

The scanner tolerates ordinary TeX that is not a dependency. An unmatched `[`
(such as the interval `[0,1)`) does not stop parsing. `\newif\ifX` toggles and
template classes using `\if@…` do not make the dependency graph uncertain; only a
file reference inside an executed `\if…\fi` block does. An extensionless graphics
reference that matches several files is resolved in TeX's lookup order, and
`TEX008` names the selected file as a warning. `\color` and `\textcolor` are
not `TEX002` editing commands. `TODO` and label scans skip local `.sty` and
`.cls` files.

A construct that the scanner cannot follow counts only where it can run and only for
the checks it could change: before `\documentclass` for the class options (`TEX102`),
before `\begin{document}` for the packages (`TEX103`), and inside a definition only
where the macro is used. The project's own `.cls` and `.sty` files are package code:
a `\catcode` or `\csname` there keeps flat layout and source transformations from
using the file (one `TEX312` or `TEX307` per file) and leaves the checks of text,
citations and declarations conclusive. A class file identical to TeX Live's copy is
shipped and read as TeX Live's.

Manuscript checks report a confirmed violation as failed even when unrelated
constructs are uncertain; uncertainty is scoped to the checked region and to the
document body. An abstract word limit with unresolved macros uses a word-count
range and is decisive only when the range lies wholly inside or outside the
limit. `required_sections` distinguishes a missing heading from one that could
not be confirmed. The image metadata scan (`PRV103`) reads JPEG IPTC and extended
XMP; an EXIF MakerNote or unsupported IPTC layout is recorded as a limitation.

`bib check`, `inspect` and online checks read only the `.bib` resources the
selected document declares, so an unused backup `.bib` neither blocks nor spends
requests; without a resolvable declaration every `.bib` file is read. Citation
coverage stays conclusive with ordinary `\newcommand` and `\if…` constructs, with a
test that only names a citation command (`\ifx\citeauthoryear\undefined`) and with
style switches such as `\citestyle`. A redefinition of `\cite`, a citation inside a
conditional, also in a `.sty`, and an input or class file that cannot be read leave
it incomplete.

PDF comparison uses page count, extracted text and exact RGB page renders at 144
DPI. Comparisons, previews and sparse-page checks render the visible page area
defined by the PDF CropBox. Comparison reservations allow one pixel per side for
rounding in Poppler's page dimensions. When a reservation exceeds the raster limits
at 144 DPI (16 million pixels, 8192 per side), every page is rendered at the
highest resolution from 144 to 36 DPI at which all reservations fit. The report
names the resolution. A page too large even at 36 DPI cannot be compared.
Explicit tolerances and accepted exceptions apply only to baseline versus
prepared; repeated baselines, supplied reference PDFs and archive rebuilds are
compared exactly. PDF inspection supports up to 5000 pages; rendering is capped
at 300 pages, with an inconclusive result beyond that. A figure PDF without font resources passes the figure-font policy.
