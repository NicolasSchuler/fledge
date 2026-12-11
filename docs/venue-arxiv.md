# Prepare an arXiv upload

arXiv compiles your source itself and publishes it next to the paper. The `arxiv`
preset checks that your upload builds with arXiv's tools and holds nothing you
would not want public.

```{note}
Fledge checks what it can see in your project, not arXiv's full rules, so a pass
is not arXiv's approval; see [venue rules](limitations.md#venue-rules).
```

## Write the settings file

```sh
fledge init paper --preset arxiv
```

This writes `paper/fledge.toml` and names the main file of a one-document
project, so no command needs `--main`; for several documents, see
[`TEX324`](troubleshooting.md#tex324-ambiguous-main-file).

## Fill in the values

Uncomment these placeholders in `paper/fledge.toml` and copy each value from
arXiv's current instructions:

1. `max_archive_bytes` under `[submission_checks]` (`PKG105`): the upload size
   limit.
2. `filename_allowed_characters` under `[submission_checks]` (`PKG102`): the
   characters arXiv accepts in file names.
3. `expected_texlive_year` under `[build_checks]` (`BLD105`): the TeX Live
   release arXiv compiles with.
4. Optionally, under `[source_transforms]`: `emit_arxiv_readme = true` (`PKG202`)
   writes a `00README.json` naming the main file and engine;
   `convert_svg_to_pdf`, `optimize_pdf_figures` and `optimize_raster_figures`
   (`PKG203`) convert SVG figures, which arXiv does not, and shrink large ones.

```{note}
New after Fledge 0.4.0: `emit_arxiv_readme` and the figure preparation settings.
[Install the development version](installation.md#install-development-version)
to use these settings before the next release.
```

## Check the paper

```sh
fledge check paper
```

`check` builds the PDF and runs the preset's checks. Fix every error and decide
on every warning: `fledge rule CODE` explains a code, and
[fix or accept a finding](findings.md) shows how.

The run ends with a "Not checked" line. For arXiv, only the ZIP size limit in it
matters (step 1); anonymity, the page limit and image resolution concern review
and print. "Other opt-in checks" always stays: it groups the checks of every
venue.

## Prepare the upload

```sh
fledge prepare paper -o submission
```

Upload `submission/submission.zip`. `submission/manuscript.pdf` is the PDF Fledge
rebuilt from that ZIP; arXiv builds its own.

## Before you upload

- Every error is fixed and every warning decided.
- `submission/sources` holds what arXiv will publish. Look through it for
  comments and files you would not show
  ([which comments `prepare` removes](#comment-policy)).
- Check the PDF arXiv shows you before you announce the paper.

(comment-policy)=
## Comments in the published source

Because arXiv publishes your source, the preset sets `comment_policy = "private"`
in `[source_transforms]`: `prepare` removes every comment that contains
`TODO`, `FIXME`, `XXX`, `private`, `internal`, `confidential` or `note to self`
from the copy. License blocks and formatter directives stay. Set `"all"` to
remove every removable comment, or `"retain"` to keep them all.

Fledge never rewrites a source file that is not UTF-8 (`TEX328`), so `prepare`
stops with `TEX201` when it would remove comments there.
[Convert the file](troubleshooting.md#tex328-a-source-file-that-is-not-utf-8),
or set `"retain"` and remove the comments yourself.

```{note}
New after Fledge 0.4.0: reading a source file that is not UTF-8 (`TEX328`); Fledge
0.4.0 reports it as unreadable (`TEX301`). [Install the development version](installation.md#install-development-version)
to use this before the next release.
```

## Upload a `.bbl` on purpose

An uploaded `.bbl` takes precedence over arXiv's own BibTeX or Biber run, so a
stale one replaces your bibliography. To upload one anyway, set:

```toml
[submission_checks]
venue_runs_bibliography_tools = false
check_bbl_coverage = true
```

`prepare` then ships the `.bbl` of its verified build, a missing one is a warning
(`TEX009`), and `BIB109` checks that it holds every cited key. With biblatex, set
`biblatex_bbl_format_version` (`BIB110`) to the format on the second line of a
`.bbl` built with arXiv's TeX Live release. A project with only the `.bbl` named
after the main file, and no `.bib` files, is fine as it is; see
[package contents](configuration.md#package-contents).

## What the preset checks

| Concern | Checks | What to do when one reports |
| --- | --- | --- |
| Engine | `TEX013` warns when the document builds with an engine arXiv does not offer; the preset lists pdfLaTeX and XeLaTeX, not LuaLaTeX | Build with `--engine pdflatex` or `xelatex`, or a `% !TEX program` comment, if the document allows it |
| Figures | `TEX011` blocks EPS and PS figures without a converted PDF, because arXiv converts no figures | Convert each figure to PDF (`epstopdf figure.eps`) and include the PDF |
| Output drivers | `MAN018` reports driver options such as `[pdftex]` or `[dvips]` and the `psfig` package, which break when arXiv picks the TeX processor | Remove the option and let the package detect the driver; use `graphicx` instead of `psfig` |
| Generated lists | arXiv runs neither makeindex nor makeglossaries, so `prepare` ships the index, glossary and nomenclature files its build generated; `TEX012` warns when one is missing | Run `prepare`, or keep the generated file next to the main file; see [generated files](preparation-options.md#generated-files) |
| Bibliography | arXiv runs BibTeX or Biber when no `.bbl` is uploaded, so `prepare` ships your `.bib` files and no `.bbl` | Nothing, unless you want to upload a `.bbl`; see above |
| Published source | Private notes and TODO markers in comments (`PRV005`), credential-shaped text (`PRV004`), shell-escape constructs (`PRV006`) and files the paper does not use (`PKG106`) | Remove the text or file from your project; `prepare` also removes [comments with private markers](#comment-policy) from the copy |
| Draft leftovers | `TEX102` reports the `draft` class option, which replaces figures with boxes, and `TEX103` the `showframe` package, which draws page frames | Remove the option or the package declaration |
| Fonts | `PDF104` requires embedded fonts in your local build; uncomment `forbid_type3_fonts = true` to also reject Type 3 fonts (`PDF105`), which often come from bitmap fonts in figures | Re-export the figure or load a font that embeds |

Next: [check your writing](prose-checks.md).
