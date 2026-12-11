# Prepare a double-blind submission

For double-blind review, the PDF, and at some venues the source, must not reveal
who wrote the paper. The `anonymous-review` preset searches both for the names,
institutions and links you list, and for generic hints such as an
acknowledgments section.

```{note}
Fledge checks what it can see, not your venue's full rules, and it cannot know
who you are. A pass does not make the paper anonymous; read the final PDF
yourself.
```

## Write the settings file

```sh
fledge init paper --preset anonymous-review
```

This writes `paper/fledge.toml` and names the main file of a one-document
project, so no command needs `--main`; for several documents, see
[`TEX324`](troubleshooting.md#tex324-ambiguous-main-file).

## Fill in the values

Uncomment these placeholders in `paper/fledge.toml` and copy the values from the
venue's call for papers:

1. **Who you are.** Nothing is searched until you list it. In `identity_terms`,
   list every author name, institution, email domain, grant number and
   repository or project URL that would identify you; in `image_identity_terms`,
   the names that figure metadata could hold:

   ```toml
   [submission_checks]
   identity_terms = ["Jane Doe", "Example University", "example-lab.org", "github.com/janedoe"]

   [metadata_privacy]
   image_identity_terms = ["Jane Doe", "Example University"]
   ```

   Edit the placeholder lines in place rather than adding a second table. The
   search leaves out `fledge.toml` itself.
2. `max_pages` (`PDF001`), counted as the venue counts pages, and
   `max_archive_bytes` under `[submission_checks]` (`PKG105`), an upload size
   limit.
3. `require_line_numbers = true` under `[manuscript_checks]` (`MAN017`) when
   reviewers refer to line numbers, and `forbid_type3_fonts = true` (`PDF105`)
   when the venue rejects Type 3 fonts.
4. If reviewers also receive the source, `comment_policy = "private"` under
   `[source_transforms]`, which removes
   [private comments](venue-arxiv.md#comment-policy) from the copy.

```{note}
New after Fledge 0.4.0: `fledge init` names `identity_terms` first, and `PRV001`
leaves out the settings file; Fledge 0.4.0 reports `fledge.toml` itself.
[Install the development version](installation.md#install-development-version)
to use this before the next release.
```

## Check the paper

```sh
fledge check paper
```

`check` builds the PDF and searches the sources (`PRV001`) and the PDF text and
metadata (`PRV002`) for your terms. While the paper names you, the run is
blocked at each place, such as `main.tex:7`. Remove each match and run `check`
again until it passes.

## Prepare the submission

```sh
fledge prepare paper -o submission
```

Upload `submission/manuscript.pdf`, the PDF rebuilt from the ZIP, or
`submission/submission.zip` when the venue asks for sources.

## Before you upload

- Every error is fixed and every warning decided.
- The "Not checked" line no longer names the page limit or the ZIP size limit,
  if the venue sets them.
- You have read the final PDF, figures included, for anything that names you.

## What the preset checks

| Concern | Checks |
| --- | --- |
| Your terms in the sources and the PDF | `PRV001` searches the sources, including comments, URLs and file names, and `PRV002` the PDF text and metadata for `identity_terms`; whole words, ignoring case, by default (`identity_term_matching = "substring"` matches inside words) |
| Phrases that identify | `PRV003` reports acknowledgments and self-citation phrasing such as "in our earlier work" next to a citation (warning) |
| Figure metadata | `PRV103` searches the metadata of the figures the document includes for `image_identity_terms`; `PRV104` reports home-folder paths such as `/Users/<name>/` there without any setting |
| Included PDF figures | `PRV105` reports identity terms and home-folder paths that included PDFs leave in the built PDF; the preset's `suppress_included_pdf_information` (`TEX204`) keeps their information dictionaries and file names out of the PDF that `prepare` builds |
| Comments and files | Private notes in comments (`PRV005`) and dead regions (`PRV008`), credential-shaped text (`PRV004`) and unused files (`PKG106`), which matter when reviewers receive the source |
| Draft leftovers | The `draft` class option (`TEX102`), which replaces figures with boxes, and the `showframe` package (`TEX103`), which draws page frames |
| PDF | Embedded fonts (`PDF104`) and no attachments (`PDF109`); rejecting Type 3 fonts (`PDF105`) is a commented-out line of the preset |
| Layout | Layout manipulation such as negative spacing or shrunken margins (`MAN002`, warning) and floats: a caption on every figure and table (`MAN011`) and labels after their captions (`MAN013`) block; a missing label (`MAN012`) and a float the text never refers to (`MAN014`) are reported as warnings, through `[checks] advisory`; the order of first references (`MAN015`) is a commented-out line of the preset |

```{note}
New after Fledge 0.4.0: dead regions (`PRV008`), `MAN012` and `MAN014` as warnings,
`MAN015` off, and reading a source file that is not UTF-8 (`TEX328`).
[Install the development version](installation.md#install-development-version)
to use the preset as described here before the next release.
```

`prepare` stops when it cannot write the `TEX204` setting into a main file that
is not UTF-8 (`TEX328`).
[Convert the file](troubleshooting.md#tex328-a-source-file-that-is-not-utf-8), or
set `suppress_included_pdf_information = false` and check `PRV105` yourself.

## What Fledge cannot see

- Identity that is not in your list: a co-author's name you forgot, a
  distinctive dataset name or a self-citation written in the third person.
- Text inside images, such as a logo or a screenshot with a user name.
- Some metadata of included PDF figures, such as XMP;
  [limitations](limitations.md#source-and-pdf-coverage) says what the figure
  settings can strip. Re-export any figure whose metadata names you.
- Whether the paper is anonymous as a whole, which needs
  [human judgment](limitations.md#questions-that-need-human-judgment).

Next: after acceptance, [prepare the camera-ready version](venue-camera-ready.md).
