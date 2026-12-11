# Change the submitted copy

`prepare` can edit the copy it submits: flatten folders, remove private comments,
tidy the bibliography or shrink figures. Every edit is off until you turn it on,
and your own files never change.

`fledge prepare paper --dry-run --diff` builds the paper once and shows each edit,
without verifying or writing a package. With `--output DIR`, Fledge applies the
edits and writes the package only after the PDF built from the edited copy
matches the PDF of your unchanged project.

Fledge applies only values you wrote, never an online lookup result. A preset
can turn on some edits, such as comment removal in the `arxiv` preset. A
command-line switch overrides the same setting in the file, and the
[settings reference](settings-reference.md) lists every option.

## Flatten the folders

Use this when the venue wants every file in one folder, as some journal systems
do:

```toml
layout = "flat"
```

`--layout flat` does the same for one run. Fledge moves every file to the top
folder and rewrites the paths in the sources; the package contents and `--diff`
show each new name. To choose a name yourself:

```toml
layout = "flat"

[source_transforms]
filename_overrides = { "figures/chart.pdf" = "result-chart.pdf" }
```

Flattening follows only the file references that Fledge can read, which
[LaTeX that Fledge reads](limitations.md#latex-that-fledge-reads) lists. When it
cannot follow one, it stops instead of guessing; `--layout preserve` keeps the
folders. The names that local class and style files or the main file depend on
are not renamed (`PKG201`).

## Remove comments

Use this when your comments hold notes that should not be public, for example
on arXiv, which publishes your source:

```toml
[source_transforms]
comment_policy = "private"
```

`"private"` removes the comments that hold an edit marker or a privacy keyword,
`"all"` removes every removable comment, and `"retain"`, the default, keeps them.
The [arXiv guide](venue-arxiv.md#comment-policy) lists the keywords and what to
do about a file that is not UTF-8.

Fledge edits only `.tex`, `.ltx` and `.latex` files; local class and style files
are copied unchanged. It keeps license blocks, formatter and template directives,
literal environments such as `verbatim`, and a `%` at the end of a line that
joins it to the next (`TEX201`).

To also remove text that never prints, add `strip_dead_regions = true`:
`\begin{comment}...\end{comment}`, `\iffalse...\fi` and anything after
`\end{document}` or `\endinput`. `dead_region_if_exceptions` names conditionals,
without the backslash, that stay.

(bibliography-and-source-transformations)=
## Tidy the bibliography

Use this when your `.bib` file comes from a reference manager and holds fields,
entries or a layout you do not want to submit:

```toml
[bibliography_transform]
format_entries = true
strip_manager_fields = true
remove_fields = ["annotation"]
cited_only = true
```

- `format_entries` (`BIB201`) gives every entry the same layout without changing
  a value.
- `strip_manager_fields` (`BIB202`) removes reference-manager fields such as
  `file`, `local-url`, `bdsk-file-*` and `mendeley-groups`.
- `remove_fields` (`BIB202`) removes the fields you name. Relationship fields
  such as `crossref` are refused.
- `cited_only` (`BIB203`) removes the entries that no citation reaches. Entries
  that a cited entry refers to, and those that `\nocite` names, stay.
- `order_entries = true` (`BIB206`) sorts each document's entries by key, unless
  comments, macros or cross-references make the order matter.
- `normalize_doi = true`, a top-level setting, removes a `https://doi.org/` or
  `doi:` prefix from each DOI field. `--normalize-doi` and `--no-normalize-doi`
  set it for one run.

These edits keep the values, macros, brace protection, comments and unknown
fields that they do not select. An edit that removes something stops instead of
guessing when the bibliography has an executable preamble, the package has
several main files, or a key is used in a way Fledge cannot follow.

## Rename or merge citation keys

Use this when the venue wants other keys, or when two keys name the same work:

```toml
[bibliography_transform]
key_renames = { oldKey = "newKey" }
merge_keys = { duplicateKey = "retainedKey" }
```

A rename changes the key in the entry, in the literal citations and in the
relationships between entries together (`BIB204`). A merge drops the duplicate
entry and keeps the retained entry's metadata exactly; it does not reconcile
records that disagree.

## Correct a bibliography field

Use this when a field is wrong or a title needs brace protection, and the fix
belongs in the submitted copy only:

```toml
[[bibliography_transform.field_edits]]
key = "smith2024"
field = "title"
expected = "A GPU study"
replacement = "A {GPU} study"
```

Each edit names the value it expects with `expected`, or `expected_absent = true`
for a field to add. It names the new value with `replacement`, or `remove = true`
to delete the field. An edit whose expected value does not match stops the
preparation (`BIB205`). The short form `field_edits = [["key", "field",
"expected", "replacement"]]` also works for a replacement. Field edits run before
DOI prefixes are removed.

To draft such edits from online lookups, add `--emit-bib-edits` to an online
check. It writes the suggested changes as commented
`[[bibliography_transform.field_edits]]` tables to a new file for you to review,
and changes no `.bib` file:

```sh
fledge bib check paper --online --emit-bib-edits draft-edits.toml
```

It needs `--online` and an enabled lookup check, such as `online_metadata` or
`online_missing_doi` under `[online_checks]`. `fledge check` accepts it too.

For a missing DOI, the search must finish with one candidate whose title
similarity is at least 0.9. The authors must match and any year supplied in
the entry must agree. Published versions of preprints remain leads to review
in the report.

## Inline the bibliography or merge input files

Use this when a venue wants a single `.tex` file, or the bibliography inside the
main file:

```toml
[source_transforms]
merge_inputs = true
inline_bibliography = "main.bbl"
```

`merge_inputs` (`TEX202`) replaces each standalone literal `\input` line with the
file it names, and leaves out the files it inlined completely. `\include`,
`\import` and subfiles work differently and are never merged.

`inline_bibliography` (`TEX203`) replaces the `\bibliography` line with the
`thebibliography` environment of the BibTeX `.bbl` file you name. It does not
inline biblatex output. [Should you ship the `.bbl`?](packaging.md#ship-the-bbl)
explains when a venue needs the bibliography in this form.

## Format the sources

Use this when the submitted sources should have a consistent layout from
`tex-fmt`, without touching your own files:

```toml
apply_formatting = true

[formatting_options]
exclude = ["generated/*.tex"]
blank_lines = "preserve"
```

`--format` and `--no-format` set `apply_formatting` for one run, and
`fledge fmt paper --diff` shows what would change without preparing anything.
`exclude` leaves files alone. `blank_lines` keeps blank lines (`"preserve"`),
collapses them (`"collapse"`) or leaves them to tex-fmt (`"formatter"`). The
other options, such as `wrap` and `lists`, are passed to tex-fmt.

A project `tex-fmt.toml` is used too, while `use_project_config` is on, as it is
by default. Fledge accepts only its style settings and refuses file lists,
recursive walks and links. Your `[formatting_options]`, `wrap_length` and
`tab_size` take precedence over it.

To keep a region unformatted, put it between the comment lines `% tex-fmt: off`
and `% tex-fmt: on`. The prefixes `fmt` and `fledge` work too, but tex-fmt itself
honors only `% tex-fmt: off`; the others protect the region in Fledge's checks.
An unmatched marker makes the result inconclusive. The formatted copy must keep
protected regions unchanged and come out the same when it is formatted again.

## Shrink or convert figures

Use this when the ZIP is over a size limit, or when the venue cannot use SVG or
TikZ figures:

```toml
[source_transforms]
optimize_pdf_figures = true
optimize_raster_figures = true
raster_max_dimension_px = 2400
```

Each option edits only the copies of your figures (`PKG203`), and the comparison
afterwards (`PDF103`, `CMP001`–`CMP003`) proves that the PDF still matches:

- `optimize_pdf_figures` recompresses PDF figures with `qpdf`.
  `pdf_figure_object_streams` (`"generate"`, `"preserve"` or `"disable"`),
  `pdf_figure_remove_unreferenced_resources` and `pdf_figure_strip_metadata`
  tune it.
- `optimize_raster_figures` shrinks PNG and JPEG figures with ImageMagick.
  `raster_max_dimension_px`, `raster_allowlist`, `convert_opaque_png_to_jpeg`,
  `raster_jpeg_quality` (1 to 100), `raster_strip_metadata` and
  `raster_colorspace` tune it.
- `convert_svg_to_pdf` converts SVG figures to PDF with Inkscape.
  `svg_export_pdf_version`, `svg_export_text_to_path`, `svg_export_area` and
  `svg_export_dpi` tune it.
- `externalize_tikz` turns TikZ pictures into PDF figures.

The first three need their tool installed;
[optional tools](workflow-reference.md#optional-tools) lists them.

## Keep identifying metadata out of the PDF

Use this for double-blind review, when figure files or the PDF's properties could
name you. The `anonymous-review` preset turns on the first setting:

```toml
[source_transforms]
suppress_included_pdf_information = true

[metadata_privacy]
strip_image_metadata = true

[[metadata_privacy.edits]]
path = "main.tex"
field = "hypersetup.pdfauthor"
expected_before = "Example Author"
replacement = ""
```

- `suppress_included_pdf_information` (`TEX204`) adds one setting at the start
  of the main file, after its leading comments. It stops pdfLaTeX and LuaLaTeX
  from copying the author, title, creator and file name of each included PDF
  into the built PDF, where `PRV105` reports them. No line moves, so findings
  name the same lines as in your sources. XeLaTeX copies none of this.
- `strip_image_metadata` (`PRV106`) removes text, EXIF, XMP, IPTC and comment
  metadata from the copies of PNG and JPEG figures, without re-encoding pixels.
- `metadata_privacy.edits` (`PRV101`) replaces a literal value in the copy, such
  as the `pdfauthor` of `\hypersetup`. It needs the exact current value, and the
  rebuilt PDF is checked again for it (`PRV102`). Fledge never removes
  authorship or rights on its own.

The XMP and application data (PieceInfo) of included PDF pages are still copied;
[what a pass does not cover](limitations.md#source-and-pdf-coverage) says how to
remove them. Your original figures are never rewritten.

## Write an arXiv 00README

Use this when you upload to arXiv and want to declare the main file and the TeX
compiler instead of letting arXiv detect them:

```toml
[source_transforms]
emit_arxiv_readme = true
```

`prepare` then writes a `00README.json` into the copy that names the main file and
the compiler of the build (`PKG202`). `PKG009` checks a `00README` that you ship
yourself.

## Choose BibTeX or Biber

Use this when Fledge picks the wrong bibliography tool for your project. With
`"auto"`, the default, it detects the tool from the sources:

```toml
bibliography_backend = "biber"
```

`--bibliography-backend biber` does the same for one run, and `"bibtex"` chooses
BibTeX.

## Keep rebuildable files

Use this when a file that the cleanup removes, such as an `.aux` file that
another document reads, must ship. The cleanup of rebuildable files and editor
leftovers is the one change that is on by default; `--no-cleanup` or
`cleanup = false` turns it off, and `--cleanup` turns it back on for one run.
[What ships](packaging.md#what-ships) lists what the cleanup removes.

## Start from an example

The starter file flattens the folders, removes private comments and tidies the
bibliography of the sample paper in `examples/nested-paper`:

:::{dropdown} `examples/preparation.toml`
```{literalinclude} ../examples/preparation.toml
:language: toml
```
:::

## Moved to other pages

- [Generated files]{#generated-files} and
  [separate packages]{#independent-manuscript-and-supplement-packages}:
  [choose what goes into the ZIP](packaging.md).
- [Comparison tolerances and accepted exceptions]{#preservation-and-explicit-exceptions}:
  [fix or accept a finding](findings.md#when-you-disagree).
- [Standalone PDF inspection]{#reports-and-standalone-pdf-inspection} and
  grayscale previews: [report formats](report-format.md#check-an-existing-pdf).
- Settings that turn on checks rather than edits, such as `[structure_checks]`,
  `[rendered_pdf_artwork]` and `[included_figure_artwork]`: the
  [opt-in checks](checks.md#opt-in-checks), with the setting of each.

Next: [copy text into a submission form](submission-text.md).
