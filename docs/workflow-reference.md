# Technical reference

This page holds the detail behind [how Fledge works](workflow.md): how package
contents are chosen, the settings tables, report formats, redaction, resource
limits, optional tools and the exact source syntax the scanner supports.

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

## How package contents are selected

Preparation combines complete, bounded build traces with the selected literal
source-dependency graph. It first selects inputs needed for the requested
transformations, retaining an explicitly selected bibliography-inlining `.bbl`
when applicable. After transformations it recomputes the final input set before
archiving; flattening applies to the reduced project. A missing or incomplete
build trace blocks preparation.

When the trace is complete, an incomplete or ambiguous literal graph is not
blocking: it becomes a `package.dependencies` warning, because the recorded inputs
are direct evidence of what the build read. Flattening and source transformations
still require a complete literal graph. If input selection fails in `prepare`, the
source, bibliography and manuscript checks still run on the full snapshot, and a
task skipped only because a prerequisite failed appears as an info/skipped
`execution.task` note instead of an error.

This is dependency-based packaging for the selected build, not a proof of the
smallest possible bundle. The exact archive must still rebuild and pass the
required comparisons before release. With `workflow.documents`, each named
package receives its own output subdirectory plus an aggregate report; other
document roots are verified only when selected. During `prepare`, filename,
type and deliverable policies are checked after dependency selection and
flattening, then again on the exact archive extraction. Supply source-relative
paths for required deliverables; flattening remaps them.

Preliminary cleanup removes OS and version-control metadata, editor backups and
rebuildable auxiliary files (`.aux`, `.log`, `.out`, `.nav`, `.snm`, `.vrb`,
`.xdv`, `.run.xml`, the index and glossary inputs `.idx` and `.glo`, and
`_minted*` directories). It never removes a generated file that TeX reads back:
a `.bbl`, an index (`.ind`) or a glossary, acronym or nomenclature list.

`prepare` ships the index, glossary and nomenclature files its verified build
generated, and the `.bbl` only when `submission_checks.venue_runs_bibliography_tools`
is `false`; a supplied `.bbl` that the build regenerated is otherwise left out.
The archive rebuild then runs with those tools blocked, which proves the shipped
files suffice. Shipped generated files survive cleanup and `--layout flat`. The
`package.dependencies` finding lists them under `details.generated_files`; see
[generated files](preparation-options.md#generated-files).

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
writes only JSON to stdout.

```text
TEX001 warning/failed main.tex:3 | Unfinished text markers: Possible unfinished editing or placeholder text: 'TODO'. | next: Finish or remove the marked draft text after reviewing its context.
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

## Execution and resource limits

`--jobs` sets how many operations may run at once on this computer, `--build-jobs`
how many TeX builds may overlap and `--render-jobs` how many PDF pages may be rendered
at once. The defaults follow the CPUs Fledge may use: `jobs` is the number of CPUs,
at most 4, `render_jobs` half of them, from 1 to 4, and `build_jobs` is 1;
`fledge check --help` shows them too. `--jobs 1` runs everything one after another.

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
subprocesses each have a 128 MiB cap. A PDF measurement such as `pdfimages -list`
may use 64 MiB plus 2 MiB for each MiB of the PDF, at most `build_memory_mb`. One monitor samples aggregate memory and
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

The default whole-job deadline is 600 seconds, the per-tool timeout is 120
seconds and the temporary-data ceiling is 2 GiB. Configure `memory_mb`,
`build_memory_mb`, `max_temporary_bytes` and an optional fixed
`source_date_epoch` in TOML. Cancellation stops new work and drains running
tools before the workspace is removed. Each input PDF is frozen once per job, and
workers get separate writable directories with read-only access to the frozen
inputs.

(optional-tools)=
## Optional tools

An optional tool is needed only for the checks or transforms that use it. When a
configured check's optional tool is missing, `missing_optional_tools` (`fail`,
`warn` or `skip`; see [missing optional tools](configuration.md#missing-optional-tools))
controls how the gap is reported; a missing tool never counts as a pass. Fledge
never installs tools during a run. [Install Fledge](installation.md#notes-on-optional-prose-figure-and-jvm-tools)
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
