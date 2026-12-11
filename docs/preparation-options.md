# Change the submitted copy

Every transformation applies to the separate copy, never to your project.
`prepare --dry-run` previews source changes after building the baseline, without
verifying input selection, flattening or the bundle; `prepare --output DIR`
verifies the prepared and rebuilt PDFs before release. Edit values, key mappings
and exception reasons in your configuration are your reviewed choices; no remote
metadata response is applied automatically.

The runnable {download}`preparation settings <../examples/preparation.toml>` select conservative
bibliography formatting and private-comment removal. Other operations below are
independent opt-ins; see the [settings reference](settings-reference.md) for every
field, default and validation bound. CLI options override TOML (`--bibliography-backend`,
`--format`/`--no-format`, `--normalize-doi`/`--no-normalize-doi`, `--cleanup`/`--no-cleanup`,
and `--emit-bib-edits` on `check`/`bib check` to draft reviewable bibliography field edits);
unknown keys and invalid types fail.

## Bibliography and source transformations

```toml
layout = "flat"
bibliography_backend = "bibtex" # auto, bibtex, or biber (--bibliography-backend)
apply_formatting = true # --format / --no-format
normalize_doi = true # --normalize-doi / --no-normalize-doi
cleanup = true # --cleanup / --no-cleanup

[bibliography_transform]
format_entries = true
remove_fields = ["file", "annotation"]
strip_manager_fields = true
cited_only = true
order_entries = false
key_renames = { oldKey = "newKey" }
merge_keys = { duplicateKey = "retainedKey" }

[[bibliography_transform.field_edits]]
key = "retainedKey"
field = "title"
expected = "A GPU study"
replacement = "A {GPU} study"

[source_transforms]
comment_policy = "private" # retain, private, or all
strip_dead_regions = false # strip \begin{comment}, \iffalse...\fi, trailing text
dead_region_if_exceptions = [] # conditional names (without \) kept when stripping
merge_inputs = false
# inline_bibliography = "main.bbl"
filename_overrides = { "figures/chart.pdf" = "result-chart.pdf" }
suppress_included_pdf_information = true # TEX204
emit_arxiv_readme = false # PKG202: emit deterministic 00README.json
optimize_pdf_figures = false # PKG203: copy-only qpdf recompression
pdf_figure_object_streams = "generate" # generate, preserve, or disable
pdf_figure_remove_unreferenced_resources = true
pdf_figure_strip_metadata = false
optimize_raster_figures = false # PKG203: copy-only PNG/JPEG optimization
raster_jpeg_quality = 90 # 1–100
raster_strip_metadata = false # preserve ICC while stripping EXIF/XMP/comments
convert_svg_to_pdf = false # PKG203: copy-only Inkscape SVG-to-PDF conversion
svg_export_pdf_version = "1.5" # 1.4 or 1.5
svg_export_text_to_path = false
svg_export_area = "drawing" # page or drawing
svg_export_dpi = 300 # 72–1200
externalize_tikz = false # PKG203: copy-only TikZ externalization

[formatting_options]
exclude = ["generated/*.tex"]
blank_lines = "preserve" # formatter, preserve, or collapse
wrap = true # optional tex-fmt wrap toggle
# wrap_min = 70 # minimum wrap length (must not exceed wrap_length)
use_tabs = false
format_tables = false
lists = [] # extra list environments for tex-fmt
verbatims = [] # extra verbatim environments for tex-fmt
no_indent_envs = [] # extra no-indent environments for tex-fmt
wrap_chars = [] # single printable wrap characters
use_project_config = true # validate & re-serialize project tex-fmt.toml allowlist
```

Bibliography edits preserve values, macros, brace protection, comments and unknown
fields unless the operation explicitly selects them. `strip_manager_fields = true`
removes common reference-manager export fields (`file`, `local-url`, `bdsk-file-*`,
`mendeley-groups`, etc.) under `BIB202`. Renames update supported
literal citations and bibliography relationships together. A merge keeps the
chosen target's metadata; it does not reconcile conflicting records. Cited-only
output retains supported relationship closure and `nocite` usage. Ambiguous
scope, multiple roots in the selected package, executable bibliography preambles
and unsupported key uses block destructive proposals. Entry ordering is refused
when its effect cannot be safely isolated.

Field-edit tables require exactly one before-state choice (`expected` or
`expected_absent = true`) and one after-state choice (`replacement` or
`remove = true`). This supports adding and deleting fields despite TOML having
no null value. Array rows `[key, field, expected, replacement]` remain supported
for literal replacements. Guarded field edits precede DOI-prefix normalization.
On `fledge check` or `fledge bib check` with `--online`, `--emit-bib-edits FILE`
writes candidate remote metadata updates as commented `[[bibliography_transform.field_edits]]`
snippets for manual review without modifying the project.

Source merging supports standalone literal `input` lines; it preserves their
tokens and removes only fully inlined files in staging. `include`, imports and
subfiles have different semantics and are not silently merged. Bibliography
inlining accepts an explicitly supplied literal BibTeX `thebibliography` file;
it does not inline arbitrary biblatex output. Comments retain newline-suppression
markers, literal environments, license blocks and formatter/template directives.
Comment removal edits only `.tex`, `.ltx` and `.latex` files; local class and
style files are copied unchanged. `strip_dead_regions = true` additionally removes
`\begin{comment}...\end{comment}`, `\iffalse...\fi` (respecting
`dead_region_if_exceptions`) and trailing text after `\end{document}`/`\endinput`
under `TEX201`. `emit_arxiv_readme = true` (`PKG202`) writes a deterministic
`00README.json` declaring the toplevel main file and resolved compiler. Opt-in figure preparation (`optimize_pdf_figures` with `pdf_figure_object_streams`,
`pdf_figure_remove_unreferenced_resources`, and `pdf_figure_strip_metadata`;
`optimize_raster_figures` with `raster_max_dimension_px`, `raster_allowlist`,
`convert_opaque_png_to_jpeg`, `raster_jpeg_quality`, `raster_strip_metadata`, and
`raster_colorspace`; `convert_svg_to_pdf` with `svg_export_pdf_version`,
`svg_export_text_to_path`, `svg_export_area`, and `svg_export_dpi`; and
`externalize_tikz`) operates copy-only in staging under `PKG203` and is verified
afterwards by `PDF103` and `CMP001`–`CMP003`. When `formatting_options.use_project_config`
is enabled, Fledge validates a project `tex-fmt.toml` against a strict allowlist
(refusing file lists, recursive walks, and symlinks), layers `fledge.toml`
`[formatting_options]` plus top-level `wrap_length` / `tab_size` on top, and passes a
clean re-serialized config to `tex-fmt`. Formatter output must preserve protected spans
and pass a second idempotence run. A formatter-off region starts at a comment
line `% tex-fmt: off` and ends at `% tex-fmt: on`; the prefixes `fmt` and
`fledge` are accepted as well. Only `tex-fmt` itself
honors `% tex-fmt: off`; the other prefixes protect regions in Fledge's checks. An
unmatched marker makes the result inconclusive.
Filename overrides require `layout = "flat"` and retain flattening safety checks.

`suppress_included_pdf_information` (`TEX204`, set by the `anonymous-review`
preset) puts one setting in front of the first line after the leading comments of
the prepared main file, usually `\documentclass`:
`\pdfsuppressptexinfo=-1` for pdfLaTeX or `\pdfvariable suppressoptionalinfo 15`
for LuaLaTeX. No line moves, so findings about the prepared copy name the same lines
as findings about the original. pdfTeX and LuaTeX otherwise copy each included PDF's information
dictionary (author, title, creator) and file name into the built PDF, where
`PRV105` reports identity terms and home-folder paths. The line does not cover the included pages' XMP and application data (PieceInfo),
which are still copied unless staged PDF figures are stripped with opt-in
`optimize_pdf_figures` + `pdf_figure_strip_metadata` (`PKG203`); original figure
files are never rewritten, so re-export any figure whose metadata must not be shared. XeLaTeX copies none of this. A main file that already sets
either value is left unchanged.

## Generated files

[Choose what goes into the ZIP](packaging.md#ship-generated-files) is the full
explanation of generated files.

A build writes some of its content with external tools and reads it back on a later
pass: the bibliography (`<main>.bbl`, written by BibTeX or Biber), the index (`.ind`,
by makeindex), the glossary lists (`.gls`, `.acr` and `.sls`, by makeglossaries) and
the nomenclature (`.nls`). A service that does not run the tool needs the file shipped
beside the main file. Three settings say what the receiving service does itself:

```toml
[submission_checks]
venue_runs_bibliography_tools = true # false: ship the generated .bbl; a missing one warns (TEX009)
venue_runs_index_tools = true # false: a missing index or glossary file warns (TEX012)
venue_engines = ["pdflatex", "xelatex"] # a build with another engine warns (TEX013)
```

`prepare` always ships the index, glossary and nomenclature files its verified build
generated, because arXiv runs neither makeindex nor makeglossaries; a service that runs
them only regenerates the files. It ships the generated `.bbl` only when
`venue_runs_bibliography_tools = false`. arXiv runs BibTeX and Biber itself when no
`.bbl` is uploaded, and an uploaded `.bbl` takes precedence over that run, so a stale
one would replace the bibliography. A supplied `.bbl` that the build regenerated is
otherwise left out, and the package inventory says why. A file listed in
`package.include` is shipped as supplied instead of the generated one, and a `.bbl`
that the build reads without regenerating it, because no `.bib` file exists, is an
ordinary input and always ships.

When generated files ship, the rebuild of the archive runs without the tools that
wrote them: neither BibTeX nor Biber runs, and makeindex is replaced by a command that
writes nothing. The rebuilt PDF must still match the prepared one, which proves that
the shipped files suffice. Cleanup never removes generated files from the copy, and the
flat layout keeps their names. The `arxiv` preset sets `venue_runs_index_tools = false`
and `venue_engines = ["pdflatex", "xelatex"]`; arXiv's processors are tex, pdftex, latex
(DVI), pdflatex and xelatex, not LuaLaTeX.

A build also reports a list it looked for that no tool wrote, although the document
has entries for it, such as a nomenclature when nomencl's makeindex step did not run
(`TEX012`): the PDF lacks that list. EPS and PS figures block preparation unless their
converted PDF is shipped (`TEX011`): no engine converts them in the isolated build, and
TeX Live 2023 and earlier print the file name in place of the figure without an error.

## Independent manuscript and supplement packages

[Choose what goes into the ZIP](packaging.md#ship-several-documents) is the full
explanation of separate packages.

```toml
[workflow]
baseline_runs = 2

[[workflow.documents]]
name = "paper"
source_directory = "paper"
main = "main.tex"
include = ["*.tex", "sections/*.tex", "*.bib", "figures/*.pdf"]

[[workflow.documents]]
name = "supplement"
source_directory = "supplement"
main = "supplement.tex"
engine = "lualatex"
# reference_pdf = "reviewed-supplement.pdf"
```

Each document gets its own source copy, baseline, transformed build, ZIP and
fresh archive rebuild; as for a single document, the transformed build is
skipped when staging changed nothing. Selection patterns are case-sensitive project-relative
globs; each pattern must match a file and the selected root must be included.
These patterns restrict candidate inputs; they do not force every match into the
final package. Omitting `include` makes every imported file in that document's
source directory a candidate. Dependency selection retains the needed inputs;
list additional files in `[package] include` using
paths relative to that document's source directory. Those paths follow any flat
filename mapping. See [ship a file the build never reads](packaging.md#ship-extra-files).
Reference PDF paths resolve relative to the settings file. Use either `main` or
`workflow.documents`, never both. All selected packages must verify before any
are released:

```text
output/
  paper/{sources/,submission.zip,manuscript.pdf,report.json}
  supplement/{sources/,submission.zip,manuscript.pdf,report.json}
  report.json
```

Independent document work uses the same CPU, memory, build and render budgets;
there is no additional unbounded worker pool. Default build concurrency remains
one. Every report identifies the document and stage for each finding. A failed
supplement blocks the entire release while retaining findings for all documents.
The exit code follows those findings, as for a single document: 3 when a document
needs a fix, and 4 when Fledge could not check one, for example after a build
timeout.

## Preservation and explicit exceptions

```toml
[workflow]
baseline_runs = 2 # 1–5 fresh builds, compared exactly

[workflow.comparison]
channel_tolerance = 1
max_changed_pixel_ratio = 0.0001

[[reporting.accepted_exceptions]]
code = "CMP003"
stage = "baseline versus prepared"
reason = "Reviewed the intended visual change on page 3."
page_start = 3
page_end = 3

[[reporting.suppressions]]
code = "TEX001"
path = "appendix.tex"
line_start = 20
reason = "The marker is an intentional example discussed in the manuscript."
```

Pixel tolerances affect only baseline-versus-prepared rendering, and are recorded
with the measured differences. Text, page counts and page dimensions remain
separate checks. Repeated baselines and the final archive rebuild use exact
comparison. All comparisons retain bounded rendered evidence (144 DPI, less for
very large pages), not a semantic equivalence guarantee. Pages are rendered in
ranges, several per `pdftoppm` process, and a PDF that two comparisons share is
rendered once. When staging
changed nothing, the prepared PDF is the baseline PDF, so there is no
baseline-versus-prepared comparison and its tolerances do not apply; the archive
rebuild is still compared exactly.

Accepted exceptions keep the original failed result and add its explicit reason;
a successful release with such decisions reports `accepted_exceptions` (exit 2).
Suppressions annotate warnings and do not authorize errors. Incomplete evidence,
build failures, unsafe transformations and archive mismatches cannot be waived.
Unmatched or ineligible decisions are reported. A `document` field additionally
scopes a decision in multi-document jobs. Each check's reviewability is marked in
the [check catalogue](checks.md) (`reviewable` under *Scope & traits*) and shown by
`fledge rule CODE`; new check codes are not automatically eligible for exceptions.

## Metadata, artwork and structural evidence

```toml
[metadata_privacy]
image_identity_terms = ["Example Author"]
strip_image_metadata = false # PRV106: lossless PNG/JPEG metadata stripping during prepare

[[metadata_privacy.edits]]
path = "main.tex"
field = "hypersetup.pdfauthor"
expected_before = "Example Author"
replacement = ""

[structure_checks]
author_command = "author"
required_author_fields = ["affiliation", "email"]
check_table_structure = true
check_link_structure = true
require_figure_alt = true
check_structure_references = true

[[structure_checks.heading_expectations]]
page = 8
title = "Supplementary results"
number = "A"

[rendered_pdf_artwork]
grayscale_preview = true

[included_figure_artwork]
classify_artwork = true
classify_type3_glyphs = true
```

Metadata changes require an exact before-value in one supported literal source
declaration. The final rebuilt PDF is checked again for the selected replacements
and removed values. Authorship or rights are never erased implicitly. Image
identity checks inspect supported PNG, JPEG, TIFF, WebP, SVG, EPS, EXIF
GPS/thumbnail and included PDF figure metadata; they do not decode raster text or
establish anonymity. Opt-in `metadata_privacy.strip_image_metadata = true`
(`PRV106`) losslessly strips text, EXIF, XMP, IPTC and comment metadata chunks
from copied PNG and JPEG figures during `prepare` without touching originals or
re-encoding pixels.

Per-author checks use explicit sequential preamble records and required command
names, rather than maintaining publisher templates. Heading checks match declared
page/title/number lines in extracted text. Tagged PDF checks inspect supported
table, link, alternate-text and parent-tree/MCID structures; they do not establish
natural reading order, description quality or PDF/UA conformance.

`rendered_pdf_artwork` applies to the final document. `included_figure_artwork`
independently applies to each literal input PDF figure, with its own coordinate system; document page
regions are never reused implicitly for figure files. Crop/registration marks,
whitespace, edge contact and raster-region classifications are review candidates.
Type 3 analysis examines supported glyph programs and separates image operations
from vector operations. Missing tools, unsupported transforms or partial objects
remain incomplete observations.

`rendered_pdf_artwork.contrast_samples` accepts named foreground/background `PdfRegion`
tables, a `minimum_ratio` and an optional `max_channel_spread`. The regions identify
actual rendered color patches. Nonuniform or ambiguous patches are inconclusive;
the checker does not infer what represents text or whether color carries meaning.
Coordinates use top-left PDF points in the supported uncropped/unrotated frame.

(portal-metadata)=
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

## Reports and standalone PDF inspection

To inventory actual loaded class/package options, add
`inventory_loaded_options = true` under `[build_checks]`. Check `BLD301` reads
kernel registers in a disposable instrumented build and verifies the file set
against the recorder. It includes supported forwarded options, while semantic
defaults and later package setup commands remain outside its scope. This
instrumentation is absent from original and submitted sources.

```sh
fledge pdf check paper.pdf --config settings.toml --output-format compact
fledge pdf check new.pdf --reference-pdf old.pdf --json
fledge check ./paper --config settings.toml --preview-output ./gray-pages
fledge prepare ./paper --config settings.toml --output ./prepared \
  --html-report ./report.html --diagnostics ./unverified-diagnostics.zip
fledge inspect ./paper --output-format ci
```

Grayscale previews are PNG pages kept outside the source ZIP: under `previews/`
in a preparation output, or in a new or empty `--preview-output` folder for `check` and
`pdf check`. Preview export and bundle publication succeed or roll back together.
[Report formats](workflow-reference.md#report-formats) describes the HTML, CI and
diagnostic outputs.

Next: [copy text into a submission form](submission-text.md).
