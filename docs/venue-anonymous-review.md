# Prepare a double-blind submission

For anonymous review, the PDF (and, at some venues, the source) must not reveal
who wrote the paper. Fledge cannot know who you are: its identity checks search
only for the names, institutions and links you list, plus generic hints such as
an acknowledgments section. The `anonymous-review` preset switches these checks
on. It is a starting point, not a venue policy, and passing it does not certify
that the submission is anonymous. Read your venue's current instructions, and
read the final PDF yourself.

## Run it

```sh
fledge init paper --preset anonymous-review
```

This writes `paper/fledge.toml`. Open it and list every term that would identify
the authors. Nothing is searched until you do:

```toml
[submission_checks]
identity_terms = ["Jane Doe", "Example University", "example-lab.org", "github.com/janedoe"]

[metadata_privacy]
image_identity_terms = ["Jane Doe", "Example University"]
```

Put these settings into the tables that the generated file already has, under
the commented placeholders, rather than adding a second `[submission_checks]`
table. Include grant numbers, project names and repository URLs that point to
you. Then build, check and prepare:

```sh
fledge check paper
fledge prepare paper -o review-submission
```

When the project holds one document, `fledge init` has named its main file in
`paper/fledge.toml`, so neither command needs `--main`; for a project with
several documents, see [`TEX324`](troubleshooting.md#tex324-ambiguous-main-file).

Upload `review-submission/manuscript.pdf`, the PDF rebuilt from the prepared
sources, or `submission.zip` when the venue asks for sources.

## What the preset checks

| Concern | Checks |
| --- | --- |
| Your terms in the sources and the PDF | `PRV001` searches the sources, including comments, URLs and file names, and `PRV002` the PDF text and metadata for `identity_terms`; whole words, ignoring case, by default (`identity_term_matching = "substring"` matches inside words) |
| Phrases that identify | `PRV003` reports acknowledgments and self-citation phrasing such as "in our earlier work" next to a citation (advisory) |
| Figure metadata | `PRV103` searches the metadata of the figures the document includes for `image_identity_terms`; `PRV104` reports home-folder paths such as `/Users/<name>/` there without any setting |
| Included PDF figures | `PRV105` reports identity terms and home-folder paths that included PDFs leave in the built PDF; the preset's `suppress_included_pdf_information` (`TEX204`) keeps their information dictionaries and file names out of the PDF that `prepare` builds |
| Comments and files | Private notes in comments (`PRV005`) and dead regions (`PRV008`), credential-shaped text (`PRV004`) and unused files (`PKG106`), which matter when reviewers receive the source |
| Draft leftovers | The `draft` class option (`TEX102`), which replaces figures with boxes, and the `showframe` package (`TEX103`), which draws page frames |
| PDF | Embedded fonts (`PDF104`) and no attachments (`PDF109`); rejecting Type 3 fonts (`PDF105`) is a commented-out line of the preset |
| Layout | Layout manipulation such as negative spacing or shrunken margins (`MAN002`, advisory) and floats: a caption on every figure and table (`MAN011`) and labels after their captions (`MAN013`) block; a missing label (`MAN012`) and a float the text never refers to (`MAN014`) are reported as warnings, through `[checks] advisory`; the order of first references (`MAN015`) is a commented-out line of the preset |

```{note}
New after Fledge 0.4.0: this preset checks dead regions (`PRV008`), reports `MAN012`
and `MAN014` as warnings through `[checks] advisory` and no longer checks the order of
first references (`MAN015`), and a source file that is not UTF-8 is read (`TEX328`). [Install the development version](installation.md#install-development-version)
to use the preset as described here before the next release.
```

The `TEX204` setting cannot be written into a main file that is not UTF-8, such as
Latin-1 (`TEX328`), because Fledge never rewrites such a file; `prepare` then stops
with `TEX204`. [Convert the file](troubleshooting.md#tex328-a-source-file-that-is-not-utf-8),
or set `suppress_included_pdf_information = false` in `[source_transforms]` and check
`PRV105` yourself.

## Fill in the placeholders

Copy these from the venue's current call for papers:

- `max_pages` (`PDF001`): the page limit, counted as the venue counts it;
- `require_line_numbers` under `[manuscript_checks]` (`MAN017`): when reviewers
  are asked to refer to line numbers;
- `max_archive_bytes` (`PKG105`): an upload size limit;
- `forbid_type3_fonts = true` (`PDF105`): when the venue rejects Type 3 fonts,
  which often come from bitmap fonts in figures;
- `comment_policy = "private"` and `strip_dead_regions = true` under
  `[source_transforms]`: when reviewers also receive the source, this removes
  private comments and `\begin{comment}`/`\iffalse` blocks from the copy;
- `strip_image_metadata = true` under `[metadata_privacy]` (`PRV106`) or
  `pdf_figure_strip_metadata = true` / `raster_strip_metadata = true` under
  `[source_transforms]` (`PKG203`): copy-only figure metadata stripping during
  `prepare`.

```{note}
New after Fledge 0.4.0: `strip_dead_regions`, `strip_image_metadata`,
`pdf_figure_strip_metadata` and `raster_strip_metadata`.
[Install the development version](installation.md#install-development-version)
to use these settings before the next release.
```

## What Fledge cannot see

- Identity that is not in your list: a co-author's name you forgot, a
  distinctive dataset name or a self-citation written in the third person.
- Text inside images, such as a logo or a screenshot with a user name.
- The XMP and application data (PieceInfo) of included PDF pages, which pdfLaTeX
  and LuaLaTeX still copy into the PDF unless the staged PDF figures are
  stripped via opt-in `optimize_pdf_figures` + `pdf_figure_strip_metadata`
  (`PKG203`); original figure files are never rewritten. Re-export any figure
  whose embedded metadata names you.
- Whether the paper is anonymous as a whole. That remains a human judgment; see
  [limitations](limitations.md#questions-that-need-human-judgment).

After acceptance, the [camera-ready guide](venue-camera-ready.md) covers the
final version.
