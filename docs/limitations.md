# What a pass does not cover

Fledge checks what can be checked mechanically and says when it cannot decide.
This page collects what it does not cover, so the step-by-step guides can stay
direct. No Fledge result guarantees that a venue will accept a submission.

## Platforms and tools

- **macOS is the main tested platform.** Builds, Biber, multi-document packages
  and a corpus of realistic projects pass live on the macOS development host.
- **The macOS installer's Homebrew and MacTeX steps** are tested with controlled
  commands and dry runs, not with a live installation.
- **Linux** needs a manual installation and Bubblewrap with working user
  namespaces. Fledge's live integration tests run weekly in CI under Bubblewrap
  on a GitHub-hosted Ubuntu 24.04 runner, with TeX Live from Ubuntu's packages.
  Other distributions and TeX installations are not tested.
- **Native Windows is not supported.** Fledge relies on file locking that only
  macOS and Linux provide, so no command starts there, and Windows has no build
  sandbox either. Use WSL 2 with the Linux instructions in
  [installation](installation.md#windows); that route has not been tested live.
- **Some commands need no TeX.** On macOS and Linux, `inspect`, `bib check`,
  `submission-text`, `init`, `rules` and `rule` need only the Python package; see
  [tools](installation.md#tools).
- **No unsandboxed fallback exists.** If the sandbox cannot start, for example
  inside another sandbox or under a restrictive host policy, builds cannot run
  and the run ends with exit code 4.
- **Optional external tools** (`qpdf`, MuPDF, Ghostscript, TeXcount, Biber,
  ImageMagick, Inkscape, `verapdf`, and prose tools `typos`, `harper-cli`, `vale`,
  `hunspell`, `proselint`, `diction`, `style`, `languagetool`) are covered by
  recorded-output unit tests and, for the installed core PDF/TeX tools, live
  sandbox integration tests on macOS and Linux. Optional tools must live under
  trusted system/Homebrew prefixes (not `$HOME` virtualenvs), JVM-backed tools
  (`verapdf`, `languagetool`) require an OpenJDK installation, and any missing
  optional tool behaves according to `missing_optional_tools` (`fail`, `warn`, or
  `skip`).
- **The chktex lint (`CHK001`)** is tested every week under both macOS
  `sandbox-exec` and Linux Bubblewrap (on Ubuntu 24.04 with both the Ubuntu
  packages and current TeX Live). Other Linux distributions and custom
  `chktexrc` locations are not tested. See [lint with chktex](chktex.md).
- **Builds never generate bitmap fonts.** The build environment disables
  `mktexpk`, so a font that exists only as METAFONT source, for example
  T1-encoded Computer Modern without the `cm-super` package, ends the build
  with a missing-font finding instead of a PDF with bitmap glyphs. Install the
  Type 1 fonts (`tlmgr install cm-super`) or use a font that has them.
- **Builds see neither personal TeX trees nor personal fonts.** A class or package
  in `TEXMFHOME` (such as `~/Library/texmf` or `~/texmf`) or in `TEXMFLOCAL`
  (`/usr/local/texlive/texmf-local`), and a font installed only for your account
  (`~/Library/Fonts`, `~/.fonts`), are invisible to the build, as they would be when
  the venue compiles your paper. Put such files into the project. Fonts in the system font
  folders are visible, and `BLD108` warns that an archive using them will not rebuild
  on a computer without them.
- **Only pdfLaTeX, XeLaTeX and LuaLaTeX build documents.** The DVI route (`latex`
  with `dvips`), upLaTeX and pLaTeX, Tectonic and ConTeXt are not supported. The
  engine comes from `--engine`, the `engine` setting or a `% !TEX program` comment,
  never from a project `latexmkrc`, which is not executed.
- **Glossaries, lists of acronyms and nomenclatures are built with makeindex,**
  using the style file that the `glossaries` package records and `nomencl`'s style.
  Glossaries that need `xindy` or `bib2gls`, and glossary types other than the main
  glossary and the acronyms, are not built. For `xindy`, run makeglossaries locally and
  supply the resulting `.gls` or `.acr` beside the main file. The build reads the supplied
  list as-is, and preparation ships it as an input. If the document wrote entries but
  the list is missing or empty, `TEX012` reports that the PDF lacks the list.
- **The memory of a PDF measurement follows the size of the PDF, not its images.**
  `pdfimages -list` opens every image, and a JPEG 2000 image takes far more memory
  to open than its compressed size suggests. A small PDF with a very large image of
  that kind can exceed the limit of 64 MiB plus 2 MiB for each MiB of the PDF; the
  run then ends with exit code 4 and a message that names the limit.
- **A double quote in the temporary directory path** makes `latexmk` refuse to
  build. Fledge reports the failed build; point `TMPDIR` at a path without
  quotes. Spaces and non-ASCII characters in that path are fine.
- **LuaLaTeX builds font caches once per job.** On macOS the first LuaLaTeX build
  of a job lets `luaotfload` build its font database once, which takes a few
  seconds, and every later build of the job reuses a read-only copy; each build
  still caches the fonts it loads that the warm-up did not. Under Linux Bubblewrap
  every LuaLaTeX build still builds the database itself, so raise `timeout_seconds`
  if a build that loads many fonts is stopped.

## Venue rules

Fledge maintains no publisher, venue or year profiles. Page limits, page sizes,
required classes, identity terms and similar policies come from you. The presets
(`arxiv`, `anonymous-review`, `camera-ready`) switch on generic checks and leave
venue values as placeholders; they are starting points, not certified policies.
Read the venue's current instructions and configure what they require.

## Questions that need human judgment

These questions need a person, even when a related check passes:

- whether declarations (ethics, data availability, AI use) are adequate and
  accurate; Fledge checks only that a required section is present and nonempty;
- whether a submission is anonymous; identity checks find only the terms and
  hints you configure;
- whether figures and the PDF are accessible; alternate-text and tag checks do not
  establish description quality, reading order or PDF/UA conformance;
- whether the scientific content, citations and wording are right; Fledge never
  rewrites them.

## Source and PDF coverage

- Build entry filenames must use ASCII letters, digits, underscores, dots or
  hyphens and end in `.tex`. A source file that is not UTF-8, such as Latin-1, is read
  for the checks with its other bytes taken as Windows-1252, so findings may quote its
  accented words differently from the paper; it is never changed, so a `prepare`
  that asks for an edit to it, such as comment removal, is blocked, and the privacy
  scans of its text stay incomplete (`TEX328`). In such a file a label, citation key
  or file name with letters outside ASCII is compared as Fledge reads it, not as the
  bytes TeX compares, so `inspect` can accept a name that the build rejects. UTF-16
  and other text with NUL bytes, and text that may be in Shift-JIS, GBK or Big5, is not
  read (`TEX301`).
- PDF comparison checks page count, extracted text and exact renders at 144 DPI
  of the visible page area, the CropBox. When a page is too large for that
  resolution, more than 16 million pixels or 8192 per side, as an A0 poster can
  be, every page is rendered at the highest resolution that fits, down to 36 DPI,
  and the report names it. A page too large even at 36 DPI cannot be compared.
- Details below the resolution used and differences inside PDF internals can go
  unnoticed. PDF inspection reads at most 5000 pages, and rendering stops at 300
  pages with an inconclusive result.
- Figure metadata (PNG, JPEG, TIFF, WebP, SVG, EPS, EXIF GPS/thumbnails and
  included PDFs) is reported by default and never removed from originals. During
  `prepare`, opt-in `metadata_privacy.strip_image_metadata` (`PRV106`) performs
  lossless metadata stripping on copied PNG/JPEG assets, opt-in `PKG203`
  transforms (`pdf_figure_strip_metadata`, `raster_strip_metadata`) strip
  metadata on staged PDF and raster copies, and
  `suppress_included_pdf_information` (`TEX204`) keeps included PDF
  information dictionaries out of the built PDF (re-export any PDF figure whose
  page-level XMP or `PieceInfo` data cannot be stripped in staging).
- HTML captures at most eight affected page pairs and 12 MiB of PNG data.
  Visual previews explain recorded differences, not every page or PDF object.
- Submission-text export supports literal declarations and common formatting.
  Custom macros, citations, references and complex math remain unresolved and
  require manual conversion; no TeX macro expansion is attempted.
- Drawing checks compute exact cubic Bezier bounds and flag `0 w` device
  hairlines; complex non-rectangular clips, transparency masks, OCR and automatic
  figure segmentation are not covered.
- Online checks depend on the services' current data. Their tests use simulated
  responses, so provider availability and coverage are not verified.

(latex-that-fledge-reads)=
## LaTeX that Fledge reads

Fledge reads your sources with a scanner for literal TeX commands, not with a TeX
interpreter. What it cannot follow, it reports instead of guessing.

- **File references.** The scanner follows literal `\input`, `\include`,
  `\includegraphics`, `\graphicspath`, `\bibliography`, `\addbibresource` and
  `\bibliographystyle`, literal `\import` and `\subimport`, constrained
  `subfile` bodies, selected data readers and explicit local font file names.
  Dynamic file paths, font-family lookup and legacy `subfiles` preamble behavior
  are not supported; flattening stops on them instead of guessing.
- **Ordinary TeX that names no file** does not disturb the scan. An unmatched
  `[`, as in the interval `[0,1)`, does not stop it. `\newif\ifX` toggles and
  template classes that use `\if@…` do not make the dependency graph uncertain;
  only a file reference inside an executed `\if…\fi` block does.
- **An extensionless graphics name** that matches several files is resolved in
  TeX's lookup order, and `TEX008` warns which file it chose. `\color` and
  `\textcolor` are not editing commands for `TEX002`, and the `TODO` and label
  scans skip local `.sty` and `.cls` files.
- **A construct the scanner cannot follow** counts only where it can run and
  only for the checks it could change: before `\documentclass` for the class
  options (`TEX102`), before `\begin{document}` for the packages (`TEX103`), and
  inside a definition only where the macro is used.
- **The project's own `.cls` and `.sty` files** are package code. A `\catcode`
  or `\csname` there keeps flat layout and source edits from using the file (one
  `TEX312` or `TEX307` per file), and the checks of text, citations and
  declarations stay conclusive. A class file identical to TeX Live's copy is
  shipped and read as TeX Live's.
- **Manuscript checks** report a confirmed violation as failed even when
  unrelated constructs are uncertain; uncertainty counts only in the checked
  region and the document body. An abstract word limit with unresolved macros
  uses a range of word counts and decides only when the whole range lies inside
  or outside the limit. `required_sections` tells a missing heading from one
  that could not be confirmed.
- **Bibliography files.** `bib check`, `inspect` and online checks read only the
  `.bib` files that the selected document declares, so an unused backup `.bib`
  neither blocks nor spends requests. Without a declaration that Fledge can
  resolve, every `.bib` file is read.
- **Citation coverage** stays conclusive with ordinary `\newcommand` and `\if…`
  constructs, with a test that only names a citation command
  (`\ifx\citeauthoryear\undefined`) and with style switches such as
  `\citestyle`. A redefinition of `\cite`, a citation inside a conditional, also
  in a `.sty`, and an input or class file that cannot be read leave it
  incomplete.

## Editors

The [language server](editor-integration.md) (`fledge lsp`) shows the findings of
`fledge inspect` in an editor.

- **Only saved files are checked.** Text you have typed but not saved is not seen, so
  a mark can lag behind the text until you save.
- **Checks that need a build or the PDF do not run.** Use `fledge check` or
  `fledge prepare` for those.
- **Online checks never run in an editor,** whatever the settings file says.
- **A mark covers its whole line,** except for findings of the prose tools, which
  record the words they mean. A finding without a line is marked on the first line of
  the saved file (or on the main source file when you save a valid settings file).
- **No quick fixes, completion or hover.** The server publishes diagnostics only.
- **Every check snapshots the project,** as every Fledge command does, so the size
  limits of an import apply. Snapshots use copy-on-write clones where the filesystem
  supports them (such as APFS on macOS); on other filesystems, a folder with large
  files is copied on each check and runs more slowly.
- **A folder without a settings file is checked as the editor opened it.** A
  repository root with a symbolic link in it, such as a `.venv`, is refused; put a
  `fledge.toml` beside the paper.
- **With several main files and no `main` setting,** the findings follow the main
  file saved last.
- **A settings file that discovery refuses** cannot be approved from the editor; the
  server has no equivalent of `--config`.
- **The VS Code extension is built from source** and is not in the Marketplace.
- **The Emacs setup has not been tried.** It follows Eglot's documentation; the Helix
  setup was tried with Helix 25.07, and the server's protocol exchange is tested with
  the client that pygls provides.

## Not yet implemented

Annotated PDF output, Windows isolation and a web interface. Opt-in copy-only
figure optimization, SVG export and TikZ externalization (`PKG203`) are
available under `[source_transforms]`.

Next: [troubleshooting](troubleshooting.md).
