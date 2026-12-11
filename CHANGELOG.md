# Changelog

All notable changes to Fledge are recorded here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow
[Semantic Versioning](https://semver.org/) as far as a 0.x release allows:
breaking changes are listed under their own heading.

The version is defined once, as `__version__` in `src/latexprep/__init__.py`.

## [Unreleased]

### Changed

- **Prose-twin safety and recovery.** `fledge twin` now validates all input and output paths
  before writing (protecting input ZIPs, active twins, and auxiliary files even with
  `--force`), stages every replacement behind atomic filesystem moves and swaps with backup
  and rollback reporting, keeps build verification tied to the exact published candidate,
  sanitizes twin reports across terminal, compact, and JSON formats, and preserves ordered
  insertions and protected literal/comment ranges during reconciliation.
- **Single-snapshot settings authorization.** CLI commands and `fledge lsp` validate and
  authorize the same settings snapshot through `load_project_settings`, guarding external
  `reference_pdf` and `template_references` paths in auto-discovered settings files and
  keeping broken nested `pyproject.toml` files from falling back to ancestor folders.
- **Stricter evidence and review decisions.** Complete violation counts and unmeasured pages
  stay separate from capped examples so incomplete findings cannot be waived. Package
  verification requires explicit complete evidence for `pdf.pages`, `compare.page_count`,
  `compare.text`, and `compare.rendering`. `PDF109` verifies MathML Formula associations
  with `qpdf`, image privacy checks fail closed on unreadable TIFF and WebP containers,
  `MAN020` scans masked `\url`/`\nolinkurl` forms using lexer regions, and figure conversions
  re-verify resolved TeX references before removing staged originals.
- **Online lookups and DOI drafts.** `online_max_requests` now enforces one whole-job budget
  across multi-document runs, multi-provider searches preserve provider attribution and
  partial failures, and `--emit-bib-edits` restricts DOI proposals to unambiguous single
  matches with corroborating author and year evidence.
- **Faster inspection and cleaner workflow boundaries.** Source analysis shares lexical scans
  within a single snapshot and skips ordinary prose runs in the lexer, blocking recorder/log/
  bibliography reads run on bounded worker threads, structured `ProgressEvent`/`JobProgress`
  events drive terminal progress while keeping string callback compatibility, and toolchain
  search paths keep the selected TeX Live installation ahead of system directories.

## [0.5.0] - 2026-12-11

The first release on PyPI: install it with `pipx install fledge-latex` or
`uv tool install fledge-latex`.

### Highlights

- **Findings in your editor.** `fledge lsp` is a language server: whenever you open or
  save a file of the paper, it checks the paper as `fledge inspect` does and shows the
  findings beside the source. The source includes a VS Code and Cursor extension, and
  the documentation shows the setup for Helix and Emacs. Install the server with
  `pipx install "fledge-latex[lsp]"`.
- **Checks of your writing.** The new `academic-prose` preset runs the prose tools:
  Vale with the bundled `FledgeAcademic` style and its 21 rules, Harper, Proselint,
  typos and GNU style, and LanguageTool with `--online`. Their findings are warnings that
  never block. `[checks] advisory` reports any check you switch on as a warning instead
  of an error.
- **Output that says what to do next.** Messages use plain words, a blocked run starts
  with the problem that has a file and line, and a passing run names the next command.
  `fledge rule`, the HTML report and the editor link each check to its own entry in the
  check catalogue.
- **313 checks, up from 239, and fewer false blocks.** New checks include `TEX014`, a
  package the engine cannot run, and `TEX328`, a source file that is not UTF-8. Trials
  on published papers and venue templates led to fixes that stop false blocks of IEEE,
  ACM, LNCS, LIPIcs, JMLR and CVPR papers, above all under the review presets.
- **Rebuilt documentation,** with a landing page, a tutorial that needs no TeX, a short
  guide for each venue, a page with the help of every command, and a guide to fixing or
  accepting a finding.

### Upgrading

- **Installed with pipx or uv from a GitHub tag?** Switch to the PyPI package once with
  `pipx install --force fledge-latex` or `uv tool install --force fledge-latex`. After
  that, `pipx upgrade fledge-latex` or `uv tool upgrade fledge-latex` upgrades it. The
  macOS installer still runs from a clone of a tag: uninstall, then install from a
  clone of `v0.5.0`.
- **No setting was renamed, and JSON reports are still `schema_version` 3.** The names
  that 0.3.0 replaced (`format`, `pdf_artwork` and `figure_artwork`) still work. JSON
  reports gain fields such as `execution.check_selection.advisory`, and the JSON of
  `fledge rule` and `fledge rules` gains `documentation_url`. The renamed settings and
  the history of the report schema are listed in
  [Upgrade Fledge](https://nicolasschuler.github.io/fledge/upgrade.html).
- **The review presets block less.** `anonymous-review` and `camera-ready` report
  `MAN012` and `MAN014` as warnings (and `camera-ready` also reports `MAN017` as a
  warning); set `advisory = []` under `[checks]` to make them block again. They no
  longer switch on `MAN015`; set `check_float_reference_order = true` under
  `[manuscript_checks]` to keep it.
- **The terminal report is worded differently.** A script that reads it should read
  the JSON report instead, whose outcomes and fields are unchanged.

### Added

- **Every check has its own address, and Fledge's outputs link to it.** The check
  catalogue gives each code an anchor, such as `checks.html#tex005`. `fledge rule CODE`
  prints it on a new `Docs:` line, the JSON of `fledge rule` and `fledge rules` carries
  it as `documentation_url`, the HTML report links each check code to it, and in an
  editor a diagnostic's code opens it when the check cites no page of its own.

- **`fledge lsp` shows findings in an editor as you write.** The new language server
  checks a paper whenever one of its LaTeX (`.tex`, `.ltx`, `.latex`) or bibliography
  files is opened or saved and publishes the findings of `fledge inspect` as diagnostics
  of every project file, with the code, the message, evidence excerpts and the next step
  (and internal defects reported as warnings). It uses the settings of the project's
  settings file, never runs TeX and never goes online. It handles close and
  workspace-folder changes, resolves project roots and checks off the event loop in
  arrival order, caches `kpsewhich` installation lookups across saves, rejects `subfiles`
  and split-preamble fragments as guessed mains, decodes non-UTF-8 line spans with
  Windows-1252 fallback, and anchors project-wide findings on the main source file when
  you save a valid settings file. It needs the `pygls` package, which comes with the new
  optional `lsp` extra; every other command works without it. The source includes a VS
  Code and Cursor extension (`editors/vscode`) that debounces configuration restarts,
  trims `fledge.server.command`, and disposes clients cleanly on stop or deactivation;
  the documentation shows the setup for Helix and Emacs.

- **`TEX014` reports a package the build engine cannot run, before any build.** A
  document that loads fontspec, unicode-math, polyglossia, fontsetup or xltxtra needs
  XeLaTeX or LuaLaTeX, xeCJK and mathspec need XeLaTeX, and luacode, luatexja and
  luaotfload need LuaLaTeX. Until now only the build failed, so `fledge inspect` passed
  a document that could not build with the engine Fledge would choose. The warning names
  the declaration and how to choose an engine that runs it.

- **`[checks] advisory` reports a switched-on check as a warning.** A check that a
  setting switches on, such as `require_float_labels`, is a requirement: a violation or
  an undecided result is an error and blocks. A code, prefix or rule name listed under
  `advisory` keeps the check running and reports it as a warning, so the run passes
  with advisories. An always-enforced guard listed there still blocks, and a check that
  is ignored or not switched on stays off. The terminal report names the checks it
  treated this way; JSON reports list them under `execution.check_selection.advisory`.

- **The bundled `FledgeAcademic` Vale style checks much more of a paper's prose
  (`STY402`).** On eight public papers its four rules found eight things in 69,000
  words, and nothing in five of the papers. Seventeen rules join them, adapted from the
  MIT-licensed Journals, Global English, PlainLanguage, write-good, AiTells and Voices
  packages. They flag promotional words, intensifiers, stacked hedges and negatives,
  hidden and phrasal verbs, and idioms. They also catch sentences that open with "There
  is" or with a bare "This" or "It", and "significant" with no statistic in the
  sentence. A float named by its position ("the table below") or with a lowercase
  numbered label is reported, and so is a bracketed placeholder such as
  `[citation needed]`. Four rules flag patterns common in machine-written prose: "is X,
  not Y", "serves as a", "not just X but Y" and a trailing ", highlighting".
  `Wordiness` gains "is able to" and "on a regular basis". The presets that load the
  style, `academic-prose` and `camera-ready`, run all of them; switch one off with
  `vale_rule_levels`. Rules that would repeat proselint (the write-good cliché list,
  "very", "obviously") or `TEX001` (TODO, FIXME, `??`) were left out.
  `src/latexprep/vale_styles/FledgeAcademic/NOTICE` credits the sources.

### Fixed

- **`PRV001` no longer reports the settings file that lists the identity terms.** After
  you followed the anonymous-review guide and listed the authors in `identity_terms`,
  `fledge inspect`, `fledge check` and `fledge lsp` blocked on `fledge.toml` itself. The
  settings file the run uses is now left out of the source identity-term scan while it
  lies in the project and does not ship; a settings file that ships through `[package]
  include`, `required_deliverables` or `template_references` is still searched.

- **`fledge rule` names tuning settings as a settings file writes them.** The Tuning
  line of eleven checks (TEX009, TEX012, FMT001, PDF101, PDF102, PDF103, PDF109, PDF114,
  PDF115, PKG303 and MAN201) printed names that a settings file rejects, such as
  `None.page_size_tolerance_pt` or `bbl_checks.venue_runs_bibliography_tools`. It now
  prints the real keys, and a test loads every printed name from a settings file.

- **Overlapping preparations no longer share a partially written output folder.** Fledge
  stages each output privately. If a destination appears before commit, the run leaves
  it alone rather than replacing it or removing it during rollback.
- **A job-wide resource failure stops outstanding work before publication.** Interrupted
  multi-document runs keep the findings collected so far, labelled by document.
- **Source checks respect where an input ends.** `NET007` no longer requests draft URLs
  past an unconditional stop. `TEX105` counts text supplied by a literal input inside
  the abstract, or reports an inconclusive count when the expansion is ambiguous.
  Input merging refuses to remove a file still needed by an unmodified source.
- **PDF checks use the right evidence.** The privacy scan reads PDFDocEncoding text and
  catalog `/PieceInfo`, and recognizes UTF-8 filenames copied from included PDFs.
  A comparison rejects a raster whose width or height disagrees with the page at the
  requested resolution, rather than treating matching but mis-sized renders as a pass.
- **Supplied xindy glossaries and acronym lists are preserved.** A nonempty `.gls` or
  `.acr` ships as a project input. A missing or empty list with entries to print still
  produces `TEX012`.
- **`fledge rule` and the check reference distinguish alternatives from requirements.**
  For example, `PDF207` accepts either a top-level or a table setting, while `PDF215`
  needs both a contrast threshold and a background colour.
- **`install.sh --uninstall` removes only a directory that the installer marked.** An
  existing prefix is removed only when it holds the `.fledge-installer` marker, so a
  reused directory that a leftover launcher still points to is left alone. The marker is
  deleted last, so an interrupted uninstall can be repeated, and the home-directory
  guard compares physical paths, so `..` or a symbolic link cannot hide the home
  directory. The installer also finds `python3.15`, and the launcher keeps an installed
  `chktex` on its `PATH`.
- **`fledge inspect --select PRV002` no longer passes without running the check.** The
  PDF privacy check needs a built PDF, which `inspect` does not build. Selecting only
  such checks is now a usage error, and a mixed selection warns that they will not run.
- **`fledge doctor` reports what it checked, consistently.** The terminal report and the
  tool-versions table are both printed from the same redacted copy of the finished
  report. When `CHK001` is selected, `doctor` also checks `chktex` as an advisory tool.
- **Macros of an installed bibliography style count as defined (`BIB004`).** A
  `\bibliographystyle` that the project does not ship, such as `ACM-Reference-Format`,
  is looked up in the TeX installation, and the `MACRO` definitions of that `.bst` file
  count as defined, as those of a shipped `.bst` already did.
- **The check reference renders each rule's text as written.** Markdown and HTML
  characters in titles, descriptions and fixes are escaped in the generated
  `docs/checks.md`, and the documentation keeps straight quotes, so rules about literal
  quotes and punctuation show the characters they mean. The guides now say that native
  Windows is not supported and WSL 2 is the route, and which commands need no TeX.

- **Files of the TeX installation named by `\bibliography` or `\includegraphics` are no
  longer missing.** `\bibliography{IEEEabrv,references}`, as IEEE's template asks, and
  sample figures such as `\includegraphics{example-image-a}` in the elsarticle, JMLR, ACL
  and CVPR templates gave a `TEX005` error that blocked every command although TeX built
  the paper. Such names are now looked up in the TeX installation like bare `\input`
  names; a file found there is not shipped, and the `@string` abbreviations of an
  installed `.bib` file count as defined for `BIB004`.
- **A `.bib` file with a byte that is not UTF-8 outside its entries is read.** TeX Live's
  own `IEEEabrv.bib` has one Latin-1 byte in its opening comment, and a copy of it in the
  project blocked with `BIB008`. BibTeX skips text between entries, so such a file is now
  inspected; it is never rewritten, so its bytes stay exact. A byte inside an entry is
  still `BIB008`.
- **`--preset camera-ready` no longer blocks ordinary IEEE, ACM, AMS and REVTeX papers on
  undecidable metadata.** IEEEtran's author blocks, LaTeX accents and special letters
  (`Th{\o}rv{\"a}ld`), `\thanks` in the title and one `\author` per author made
  `MAN008` and `MAN009` an error-weight "inconclusive". An author given in both branches
  of `\if…\else…\fi` is present whichever branch runs; when one branch is placeholder
  text such as "Anonymous Author(s)", `MAN008` says so. `MAN009` now checks every
  command whose name holds "orcid", such as llncs's `\orcidID`, in either branch.
- **A conditional no longer makes every manuscript check inconclusive.** One
  `\ifdefined\cameraready` anywhere left `MAN002`, `MAN007` and `MAN009` undecided. Each
  check now judges the commands inside conditionals itself: `MAN002` names a layout
  candidate in a conditional as a gap, and `MAN007` reports hard-coded references in
  either branch. `MAN002` also ignores the body of a macro the document never uses, such
  as the IEEE template's `\BibTeX` logo, and `MAN006` no longer turns inconclusive for a
  section that has text.
- **Findings of the prepared copy keep the original's line numbers.** The
  `anonymous-review` preset's `TEX204` setting was inserted as a line of its own, so each
  finding of the prepared copy named the next line and was listed twice. The setting now
  goes in front of the first line after the leading comments.
- **A venue class identical to TeX Live's copy is treated as TeX Live's.** A bundled,
  unchanged `IEEEtran.cls` gave a `TEX312` warning whose advice could not be followed and
  left `PKG302`, `PKG106` and `MAN018` inconclusive. It still ships, but it is no longer
  walked or checked as project source. `PKG106` is also decided whenever no asset lies
  outside the dependency graph.
- **`BIB105` reports a typed dash in `pages` for BibTeX styles.** `pages = {337–356}`, as
  the ACM Digital Library exports it, is one page to a BibTeX style, which prints "p.
  337–356". biblatex reads it as a range, so it still passes there.
- **A venue class or style file shipped in the project no longer makes the manuscript
  checks inconclusive.** Its macro code (`\catcode`, `\csname`, packages loaded inside
  macros) was counted as a gap in the manuscript text, so a project with its own
  `IEEEtran.cls` got inconclusive citation coverage (`BIB101`, `BIB102`), float checks
  (`MAN011`–`MAN015`), class options and forbidden packages (`TEX102`, `TEX103`), and
  the `anonymous-review` preset blocked on them. Such files are now package code: what
  the scan cannot follow in them still keeps flat layout and source transformations
  from using the file, but not the checks of text, citations and declarations. Their
  findings are one per check and file (one `TEX312`, one `TEX307`) instead of one per command,
  toolchain packages loaded inside their macros no longer raise `TEX309`, and a final
  `\endinput` followed only by comments no longer counts as unresolved. An unclear
  declaration leaves `TEX103` incomplete only when it could name a forbidden package.
  Package code still counts where it can change the manuscript's citations: a
  conditional or grouped citation or bibliography resource in a `.sty` keeps the
  citation evidence incomplete, and subfiles are document text, not package code.
- **An unreadable input or class file leaves the citation evidence incomplete.** A
  file that `\input` or `\documentclass` names but that cannot be read (UTF-16
  text, too large, a link) was left out of the citation checks without a gap, so
  `BIB101` could pass without having read it.
- **`PRV003` no longer reports a class or style file's own definitions.** A shipped
  `IEEEtran.cls` defines `\thanks`, which matched as an acknowledgement hint eight times.
  `.cls`, `.sty`, `.def`, `.cfg`, `.bst`, `.dtx` and `.ins` files are no longer searched
  for identity hints; the identity terms you list (`PRV001`) are still searched there.
- **Older DOIs with angle brackets are valid (`BIB006`).** SICI-style DOIs such as
  `10.1175/1520-0469(1963)020<0130:DNF>2.0.CO;2` were reported as malformed. Online
  lookups percent-encode the brackets.
- **Article-number page ranges are supported (`BIB105`).** ACM-style values such as
  `263:1--263:52` were inconclusive as an unsupported notation; they are now checked
  like other ranges. A range across two article numbers stays inconclusive.
- **A file of the TeX installation is not a missing dependency (`TEX005`).**
  `\input{glyphtounicode}`, which ACM's `acmart.cls` and many IEEE papers use, read a
  file of TeX Live, but `TEX005` reported it missing and blocked both `inspect` and
  `prepare`, with no way to ignore it. A bare `\input` name that no project file has is
  now looked up in the TeX installation with `kpsewhich`, once per run and inside the
  sandbox; a name the installation lacks too is still an error, which now says so.
- **Citations and figures in captions, footnotes, boxes and subfigures no longer make
  the checks inconclusive.** `\textbf{\cite{x}}`, `\caption{… \cite{x}}` or
  `\resizebox{…}{!}{\begin{tabular}…\cite{x}…}` left citation coverage (`BIB101`,
  `BIB102`, `BIB105`, `BIB106`) inconclusive, and `\includegraphics` inside `\subfloat`
  or `\resizebox` raised `TEX309` and then made the float, class-option and package
  checks (`MAN002`, `MAN011`–`MAN015`, `TEX102`, `TEX103`, `PKG106`) inconclusive, which
  blocked most papers under `--preset anonymous-review`. A command that runs where it
  stands, as the argument of a typesetting command does, is now read like text outside
  any group; the argument of an unknown macro, of a command or environment the project
  redefines, and a definition body are still gaps. A figure or plot data file that the
  scan cannot place never hides text or citations.
- **Venue classes that test or style citation commands keep citation coverage
  complete.** `\ifx\citeauthoryear\undefined` in `llncs.cls` and
  `\if@ACM@natbib\citestyle{acmnumeric}\fi` in `acmart.cls` made `BIB101`–`BIB106`
  inconclusive for every LNCS and ACM paper. A name a definition or test only names is
  not run, and style switches such as `\citestyle` add no citation; a redefinition of
  `\cite` is still a gap. Text after `\string`, as in an error message of
  `acmart.cls`, is no longer read as a `\documentclass`, which caused a false input
  cycle (`TEX320`).
- **Large pages such as an A0 poster can be prepared.** The PDF comparison refused pages
  that did not fit its raster limits at 144 DPI, so `prepare` could not check a poster.
  It now compares such a document at the highest resolution that fits, down to 36 DPI,
  and reports the resolution it used.
- **Without a main file, documents are not compared with each other (`TEX003`,
  `TEX004`).** A project with a paper and its marked-up revision got a duplicate-label
  warning for every label. Label and reference checks now need a selected document.
- **`fledge submission-text` gives ready fields for papers on venue classes.** A
  shipped `llncs.cls` or `IEEEtran.cls` made the abstract and keywords "locally
  defined", `\thanks{…}` stayed in the title (with the funding text), and any
  conditional anywhere made every field unresolved. The document class's definitions no
  longer count (an author's own `.sty` still does), `\thanks` and the LNCS `\keywords` inside an abstract are left out, a
  conditional whose branches give the same text is resolved, and `$20.5\%$` reads as
  20.5%. The command also accepts `-q`.
- **The float checks read what real papers put inside floats (`MAN011`–`MAN015`).**
  Mathematics (`\Delta`, `\langle`), table formatting (booktabs, colortbl, makecell,
  siunitx), acronyms (`\ac`), TikZ and algorithm environments made every float
  inconclusive, so `--preset anonymous-review` blocked six of eight trial papers. These
  are now read as what they are. A macro or environment the project defines from such
  commands alone, such as `\newcommand{\capslot}{$\langle$capability$\rangle$}`, is
  read too; one that may hide a caption, label or reference still makes its float
  inconclusive, and one that only changes layout stays visible to `MAN002`. Subfigures
  (`\subfloat`, `\subcaptionbox`, the `subfigure` and `subtable` environments) have
  their own captions and labels, and a reference to one counts as a reference to its
  figure. A label inside an equation or a list is not the float's label, and a
  reference inside `\textbf{…}` or a caption counts.
- **An unknown command or a gap elsewhere no longer leaves the figure and table checks
  undecided (`MAN011`–`MAN015`).** `\rho`, `\fbox`, a project macro, `\csname` in a
  definition or a group after `\input` made the five checks inconclusive for every
  float, which blocked most real papers under the review presets. A caption, label or
  reference that was read now stands, and a float without one is inconclusive only when
  something inside it, or text that was not read, could supply it. The report names the
  float and what it lacks, and a failure says how many floats could not be judged. What
  still counts is what may take the evidence away: a macro of the paper that may hold a
  label, however it is defined (`\newrobustcmd`, `\NewCommandCopy`, `\@namedef`,
  `\csdef`, a name built with `\csname`), and a caption or label inside `lrbox` or an
  environment of the paper that may not typeset it. A label that is not literal or
  stands in a macro's argument is a label that was not read, so `MAN012` and `MAN014`
  are inconclusive for its float instead of failed.
- **Labels inside their caption and floats in minipages are placed correctly
  (`MAN013`).** `\caption{…\label{x}}` and REVTeX's `\caption{\label{x}…}` were reported
  as labels before their caption, and two minipages, each with a caption and a label,
  left the check inconclusive. A label inside `\subfigure[…]{…}` or `\subtable[…]{…}`,
  the commands of the subfigure package, names that part and no longer counts as a
  label of the float in front of its caption.
- **References that the checks did not read no longer fail a float (`MAN014`,
  `MAN015`).** A project macro such as `\newcommand\Fig[1]{Figure~\ref{fig:#1}}` is read
  at each use, a `\ref` inside a macro that typesets its argument counts, and so does a
  reference from another float's caption. `\crefrange{a}{c}` and `\ref{a}--\ref{c}`
  cover the floats between their ends. Any other unread reference makes the two checks
  inconclusive instead of failed, and so does a use of a reference command that the
  paper defines anew without a reference in it (`\renewcommand\ref[1]{}`). `MAN015`
  names the float cited late instead of every float after it, leaves floats that
  `MAN014` reports as unreferenced out of the comparison, and follows the citations in
  running text: a reference in another float's caption is printed where LaTeX places
  that float, so it cites nothing early.
- **The float macro and the references of the JMLR class are read (`MAN011`–`MAN015`,
  `TEX004`).** PMLR papers write `\floatconts{label}{\caption{…}}{content}` and refer
  with `\figureref` and `\tableref`, which left every float check inconclusive.
  floatrow's `\ffigbox`, `\ttabbox` and `\floatbox` are read as well.
- **One unreadable construct no longer makes unrelated checks inconclusive.** `\csname`,
  `\catcode` or `\scantokens` inside a macro definition, or in bibliography boilerplate
  such as `\expandafter\ifx\csname url\endcsname\relax`, made the class-option, package,
  float and author checks inconclusive across the whole project. A construct now counts
  only where it can run: before `\documentclass` for the class options (`TEX102`),
  before `\begin{document}` for packages (`TEX103`). One inside a definition counts
  where the macro is used. `\PassOptionsToClass` after `\documentclass`, and anything
  after `\end{document}`, change nothing. A `\begin{document}` inside a conditional does
  not end the preamble: what follows it, up to the opener that runs, may still load a
  package.
- **`\item {natbib.sty}` is text, not a file reference.** It gave a `TEX311` warning and
  twenty inconclusive results under `--preset camera-ready`.
- **`\input{sec}` followed by a group, and `\resizebox{…}{!}{\input{x}}`, are read.**
  The CVPR author kit's layout made the float and author checks inconclusive. A group
  after an `\input` is text, and an `\input` in an argument that is typeset in place is
  read where it stands.
- **A trailing comma in the class options is accepted (`TEX102`),** as LaTeX accepts
  `\documentclass[11pt,a4paper,]{article}`. The check was inconclusive.
- **A grouped or conditional `\endinput` in a bundled package leaves only the
  declarations after it unclear,** as in natbib's guard against AGU classes and in the
  line-number package of Astronomy & Astrophysics, instead of the class-option and
  package checks of the whole project. A bundled package that is not UTF-8 no longer
  leaves the class options undecided.
- **A class that names `\url` without using it is read (`TEX102`, `TEX103`).**
  `\newcommand{\marker}{\and \url}` in `lipics-v2021.cls`, and `\def\url#1{…}` or
  `\providecommand{\url}[1]{…}` elsewhere, were read as a `\url` whose argument starts
  at the next character, which swallowed a brace and blocked every LIPIcs paper under
  each preset.
- **Reasons no longer start with "None:"** when a finding names no file.
- **A title or author written out as text is present whatever stands beside it
  (`MAN008`, `MAN009`).** `\qquad`, `\mdseries`, `\texorpdfstring`, `\corref`,
  `\orcidlink`, a project word such as `\confName`, or a project macro that prints its
  argument left the required-metadata and ORCID checks inconclusive, and so did any
  part of the project that was not read. Text that was found now stands; a gap counts
  only while a required field is still missing. A project macro that may drop its
  argument, an author given only as a macro or an ORCID, and an author inside a
  conditional still leave the check open; so does a name that a command may select
  away, as in `\iftoggle{blind}{Anonymous Author(s)}{#1}`, and for the ORCID check a
  file that was not read. ICML's `\icmltitle` and `\icmlauthor` and
  asmeconf's `\SetAuthors` declare the fields, an identifier given as a macro parameter
  (`\orcidlink{#1}` in a definition) is a gap instead of an invalid ORCID, and
  `\\[4pt]` is a line break, not unbalanced display math.
- **An upload that ships the built bibliography instead of the `.bib` file is no longer
  blocked (`TEX005`).** `\bibliography{refs}` without `refs.bib` was an error even when
  `main.bbl`, which the build reads instead, sat beside the main file, as in many arXiv
  uploads. The missing database is now a passed note naming that `.bbl`, and the
  bibliography checks that read entries say that they did not inspect it. A `.bbl` of
  another name or folder does not count, and neither does one without entries or one in
  BibTeX's format beside a biblatex resource.
- **A missing file in unused code of a bundled class no longer blocks (`TEX005`).** A
  project copy of a class such as acmart names files in macros and options that only
  some formats run (`\includegraphics{acm-jdslogo}`). A missing file inside a macro
  definition, option code or conditional of a project class or package file is now an
  inconclusive warning; one the class always runs, and any in the document's own files,
  is still an error.
- **`fledge inspect` without TeX no longer reports files of the TeX installation as
  missing (`TEX005`).** Without `kpsewhich` on the search path,
  `\includegraphics{example-image-a}` and similar bare names were an error with exit 3,
  although the same check passed with TeX. Such names are now an inconclusive warning
  saying that the TeX installation could not be asked; names with a folder, and
  `\include` chapters, are still errors.
- **A file that the main file reads is not a second main file (`TEX324`).** A
  `body.tex` that holds `\begin{document}`, or a header file that holds
  `\documentclass`, stopped every command with exit 4 when the main file read it with
  `\input` or `\include`. An inclusion that may not run, inside a conditional or a
  definition, does not make a second document part of the paper.
- **A main file that is not valid UTF-8 is still found.** One Latin-1 byte gave "no file
  with `\documentclass` was found" and exit 4. The file is now selected, its encoding is
  reported as `TEX328`, and the checks that read its text are incomplete.
- **Inline images no longer stop the PDF image inventory.** `pdfimages` lists them
  without an object number, and such a row ended `check` and `prepare` with exit 4, for
  example on Elsevier's CAS template.
- **A JPEG 2000 figure stored as a bare codestream no longer ends a run as "could not
  check".** Poppler first reports "Malformed JP2 file format", then reads the image as
  J2K and goes on; Fledge took the first line for damaged input (exit 4). The pair of
  lines is a repair now. An error after it, or the first line without the second, is
  still damaged input.
- **`fledge submission-text` reports an input that does not exist with exit code 4.**
  It ended with the usage code 64 and, with `--json`, without the error object that
  every other unreadable input gets.
- **PDF measurements get memory in proportion to the PDF.** The tools may use 64 MiB
  plus 2 MiB per MiB of the PDF, at most `build_memory_mb`, so `pdfimages` no longer
  runs out of memory on a large PDF full of JPEG 2000 figures (exit 4).
- **Reports no longer replace ordinary words with `[REDACTED]`.** The keys of a
  finding's details name what a check observed, so they no longer mark a value as a
  secret: under `--preset camera-ready`, `BIB107` lists title words under `tokens`, and
  each of those words vanished from the whole report. The details are still searched
  for credentials, and a private-key block in a diff of TeX comments no longer removes
  every `%` sign.
- **A process table that answers slowly no longer stops a run.** A sample whose `ps`
  takes over two seconds is skipped while the disk limits still apply. Only three such
  samples in a row, or one while the job is close to a memory limit, end the run, as
  "could not check" with a message that this says nothing about the paper. The JSON
  report counts them as `slow_process_tables`.
- **A PDF that declares PDF/X, PDF/A or PDF/E is inspected.** `pdfinfo` describes the
  declared standard in indented lines, one of them named `Title`, which Fledge read as a
  second document title and ended `check` and `prepare` with exit 4.
- **A build stopped by a package that needs another engine says which engine.** bidi,
  xepersian and xeCJK (XeLaTeX), luatexja and luacode (LuaLaTeX) and ctex without a
  font set gave only "Fix the reported TeX error"; `BLD009` now names the engine and
  how to choose it, as it did for fontspec.
- **`fledge submission-text` reads more venue papers.** The abstract and keywords of a
  paper whose venue `.sty` defines those environments are ready, keywords print as
  "one; two", and font switches such as `\upshape`, `\scshape`, `\ttfamily`, `\small`
  and `\bf` are dropped, so `{\upshape\LaTeX}` reads "LaTeX".
- **`PRV005` no longer reports TODO notes in the comments of class, package and style
  files,** such as `icml2026.sty` or `cvpr.sty`.
- **`PDF206`'s advice names `\hypersetup{pdftitle={...}, pdfauthor={...}}`.**
- **The `arxiv` preset's description no longer claims that it ships a `.bbl`.** It
  ships the `.bib` files for arXiv's own BibTeX run.

- **`BIB113` links the ISSN's title word abbreviations at their current address,**
  `https://portal.issn.org/ltwa`; the old page answers 403.

### Changed

- **Faster project snapshots and report sanitization.** Folder snapshots now use
  copy-on-write file cloning (`fclonefileat` on macOS, `FICLONE` on Linux) with a
  streaming fallback on filesystems that do not support cloning, `fledge lsp` avoids
  redacting a completed report twice, and `text_safety` takes a fast path for plain
  ASCII strings.

- **The first output reads in plain words.** A missing file (TEX005) says which command
  names it and where Fledge looked; a missing citation (BIB101) names the bibliography
  files searched; uncited entries (BIB102) say how many entries the paper does not cite.
  An Evidence line that only repeats the message or the finding's place is no longer
  printed.

- **A blocked run starts with the problem that has a file location.** The "Start with"
  line and the "Explain a check" hint name the most urgent problem with a file and line:
  a misspelled citation key points to BIB101 at its line instead of the build log's
  BLD001 "at project".

- **A finding's location names its document only when it differs from the report's.**
  The header already says `Document: main.tex`, so a citation finding reads `Where:
  sections/results.tex:2` instead of `Where: main.tex: sections/results.tex:2`. In a run
  over several documents, a finding of another document still starts with its name.

- **Reports use one word per concept.** A run with open warnings is titled "Passed with
  warnings" in the terminal and HTML reports, and the counts say "inconclusive", like
  each result's status. The JSON outcome `passed_with_advisories` and the JSON
  `incomplete` field are unchanged. Progress lines use plain words, such as "Copying
  your project", "Writing the ZIP" and "Rebuilding the paper from the ZIP".

- **A passing run says what to do next.** `inspect` suggests `fledge check` and `check`
  suggests `fledge prepare`, keeping the input and the options that decided the result;
  `prepare` names the ZIP to upload, and `doctor` suggests `fledge inspect`. Compact, CI
  and JSON output are unchanged.

- **The "Not checked" hint follows the run's preset.** It no longer suggests the
  camera-ready preset whatever the run used and no longer counts the other opt-in
  checks; without a preset it points to `fledge init --list`.

- **`fledge --help` leads with what Fledge does.** It starts with "Turn your LaTeX
  project into a submission ZIP that is proven to rebuild the same PDF." and ends with
  the inspect, check and prepare workflow and a link to the documentation. Every
  command's help shows its examples before its options.

- **`fledge init --preset anonymous-review` names `identity_terms` and
  `image_identity_terms` first,** because the identity checks search for nothing until
  they are filled in.

- **The macOS installer ends with `fledge doctor`** and, when `~/.local/bin` is not on
  PATH, the line to add to `~/.zshrc`. On other systems it points to the installation
  page of the documentation site.

- **The settings reference speaks TOML instead of Python.** Descriptions say *unset*
  where they said `None`, defaults such as the number of jobs are written in words, and
  lists are shown as TOML arrays. Rule texts, the PDF313 color-space messages and the
  preset comments use American spelling.

- **Spelling fills at most half of a prose linter's listing (`STY402`).** Each linter
  lists at most 50 suggestions. Every unknown word of jargon counted as a distinct
  spelling issue and was listed first, so on real papers Vale's 50 entries were almost
  all `Vale.Spelling` and its style rules were never shown. While other suggestions are
  waiting, spelling now gets half of the listing, and a share one side does not use goes
  to the other.
- **The prose presets switch off Vale's repeated-word rule.** In `academic-prose` and
  `camera-ready`, `Vale.Repetition` found one real repetition out of 18 reports on
  eight papers. The others came from the text Fledge extracts for checking, such as
  "i.i.d." and adjacent math. `STY308` checks repeated words in the LaTeX source.
- **The prose presets keep Proselint's multiplication-sign check and tune LanguageTool
  (`STY402`, `NET010`).** Both `academic-prose` and `camera-ready` re-enable
  `typography.symbols.multiplication` under `proselint_enabled_checks` so products such
  as "3x3" typed with the letter x are flagged while the rest of Proselint's typography
  group stays off. `academic-prose` also selects `[online_checks] online_languagetool`
  (inactive until `--online` is passed), and both presets share `languagetool_level =
  "picky"`, LaTeX-safe `languagetool_disabled_rules` and a curated set of
  `languagetool_enabled_rules` that still fits the offline CLI's 14-argument ceiling.
- **A source file that is not UTF-8 is read for the checks (`TEX328`).** A paper in
  Latin-1, as `\usepackage[latin1]{inputenc}` reads it, was neither scanned nor changed
  (`TEX301`), so every configured check was inconclusive and each preset blocked the
  paper: eight of ninety-six papers and templates tried, older and non-English ones
  above all.
  The commands of TeX are ASCII in such encodings, so the file is now read, with the
  bytes that are not UTF-8 taken as Windows-1252, and files, references, packages,
  floats and metadata are checked. The new `TEX328` notes it, with the line of the first
  such byte. The file is still never changed, and it is packaged byte for byte: comment
  removal, input merging, flat layout, citation-key renames and the `TEX204` setting
  stop, the privacy scans of its text stay incomplete, and `fledge submission-text`
  offers none of its fields as ready. `TEX301` now reports only a file that cannot be
  read safely: UTF-16 and other text with NUL bytes, and text that may be in Shift-JIS,
  GBK or Big5, where a backslash or brace can be half of a character.
- **The terminal report colors only what a color is about, and keeps what you act on
  readable.** The summary box printed its whole text in the outcome's color, with the
  counts dimmed on top of it, which was hard to read on dark and on light backgrounds.
  Only the outcome is colored now. The file and line of a finding and the message of a
  follow-on result are plain text instead of dimmed text; the stage in brackets stays
  dim. A diff shown with `--diff` has its removed lines in red, its added lines in
  green and its hunk headers in cyan. Files, their inclusion reasons and the largest
  entries of a package are indented under their headings, artifacts and changes carry
  the same cyan labels as `Where:` and `Next:`, and the advice of `PRV007` writes the
  setting as TOML does (`comment_policy = "all"`). Without a terminal, or with
  `NO_COLOR`, the text is the same and carries no color codes.
- **The review presets report a missing label and an unreferenced float as warnings
  (`MAN012`, `MAN014`).** A teaser figure without a label, an appendix figure the text
  never cites, or a figure cited as a typed "Fig. 2(b)" is common in published papers:
  five of the eleven public papers that `anonymous-review` still blocked were blocked
  by these two checks alone. Both presets list them under `[checks] advisory`. Set
  `advisory = []` in your settings file to make them block. A missing caption
  (`MAN011`) and a label in front of its caption (`MAN013`) still block.
- **The review presets no longer block on the order of first references (`MAN015`).**
  `anonymous-review` and `camera-ready` switched on `check_float_reference_order`, and a
  paper whose introduction previews a results figure, or whose appendix tables are cited
  in another order, was blocked. Thirteen of forty-one published papers tried were, and
  no venue rejects for it. The setting is now a commented-out line of both presets;
  captions and label placement (`MAN011`, `MAN013`) still block, and missing labels
  and unreferenced floats (`MAN012`, `MAN014`) still run as warnings.
- **Clearer evidence for DBLP's escaped underscores (`BIB006`, `BIB106`).** A DOI or URL
  that contains `\_` now says that a style reading the field verbatim keeps the backslash,
  and to write a plain underscore, instead of a generic note about markup.

### Documentation

- **Documentation addresses that Fledge prints are checked.** A test resolves every
  address of the documentation site found in the code, the README, the editor extension,
  the agent skill and the report schema: the page must exist, and an anchor such as
  `troubleshooting.html#build-failed` must be an explicit label, so rewording a heading
  no longer moves an address that released versions and saved reports keep. Pull
  requests keep the built documentation for seven days as the `documentation-html`
  artifact.

- **A README image generated from a demo paper.** `docs/_static/hero-inspect.svg` shows
  `fledge inspect paper` on `examples/demo-paper`, a short paper with three planted
  problems. `scripts/generate_doc_samples.py` regenerates it, CI checks that it is
  current, and every unit job compares the same run as plain text with
  `tests/golden/hero-inspect.txt`.

- **The documentation site uses the Furo theme.** Pages have a menu button on a phone,
  follow the system's dark mode, scroll wide tables on their own and show a 404 page for
  a missing address. Shell, TOML, YAML and Emacs Lisp blocks have a copy button, and the
  pipx and uv commands are tabs. The deploy workflow installs the documentation tools
  from `uv.lock`.

- **Between releases, sections about what the newest release lacks are marked.** They
  start with a note such as "New after Fledge 0.4.0", and a banner links to installing
  the development version from main while such notes exist. A release removes the notes.

- **The documentation opens on a landing page** with the tagline, an example of a
  blocked run, a Start here path, the three commands and links by question. The sidebar
  is grouped by what you want to do (Get started, Prepare for a venue, Guides,
  Integrations, How it works, Help, Reference, Contributing). Eleven pages have task
  titles, such as Install Fledge, Your first submission and Read the report, and keep
  their addresses. Every Get started and Guides page ends with a link to the next one,
  and contributor pages sit behind one Contributing entry and are left out of search.

- **The README is a short introduction:** logo, badges, the example run, what Fledge
  does and how to try it.

- **A commands page** shows the `--help` text of every command, each with a one-line
  purpose, a link to its guide and an address such as `commands.html#command-bib-check`.
  The text comes from the golden help files the tests compare with the real output.

- **Copyable shell blocks hold no comments,** which macOS's default zsh passed to the
  command ("Got unexpected extra arguments"); a test rejects them. The quickstart and
  the venue guides no longer pass `--main` for a project with one document, and the
  quoted terminal output matches the current CLI again.

- **The glossary lists all four presets** and defines "warning" and "inconclusive" in
  place of "advisory" and "incomplete"; the settings reference no longer names internal
  option groups.

- **Install Fledge reaches `fledge doctor` quickly on every route.** Each route (macOS
  installer, pipx or uv, Linux, Windows through WSL 2, the development version) is short
  and ends with the doctor check and its expected result; installer options sit in a
  dropdown, and shell completion moved here from How Fledge works. The optional-tools
  table moved to the technical reference. A new Upgrade Fledge page covers upgrading,
  uninstalling and moving from `latex-prep`, and Check your setup is cut to running
  `fledge doctor`, what it tests and what to do if it fails.

- **Try Fledge on a sample paper is a break-and-fix tutorial** that needs no TeX: write a
  small paper, see `inspect` pass, misspell a citation key and leave a TODO, read the
  blocked report and `fledge rule BIB101`, fix it and pass again. Your first submission
  takes your own paper through `inspect`, `check` and `prepare` in three commands, shows
  the README's blocked run and says what to upload. The glossary defines sandbox,
  snapshot, not applicable, opt-in and venue, and the Get started pages link the terms.

- **Fix or accept a finding** is a new guide: how to read a finding, what to fix first,
  `fledge rule`, exit codes 3 and 4, and the ways to disagree (an ignore comment,
  `--ignore`, a suppression, `[checks] advisory`, an accepted exception).
  Troubleshooting starts with a table by symptom, the FAQ gives short linked answers, and
  the exit codes are listed in full only in Read the report.

- **Configure Fledge is a how-to.** It starts from the report's "Not checked (needs
  your settings)" line: list the presets, write `fledge.toml` from one, fill in the
  placeholders and check again. The example settings files open in place. A new page,
  Choose what goes into the ZIP, is the one place for `[package] include`, generated
  files, the `.bbl` question and separate packages for several documents. Limits and
  tool isolation moved to Sandbox, limits and external tools, and renamed settings to
  Upgrade Fledge; the old addresses keep a short section that links the new place. The
  settings reference now says that a missing `.bbl` is a warning when the venue runs no
  BibTeX or Biber, and that a document's `include` patterns narrow its files rather than
  add any.

- **The venue guides fit on a screen.** The arXiv, double-blind and camera-ready guides
  each say what the preset is for, then run `fledge init`, list the three or four values
  to fill in, and run `check` and `prepare`; reference tables follow. The double-blind
  guide starts with `identity_terms`. A new page, Check your writing, covers the
  `academic-prose` preset, Vale with the bundled FledgeAcademic style, Harper,
  Proselint, Hunspell, LanguageTool with `--online` and chktex, and takes in the
  prose-tool notes from the install page.

- **Read the report, Report formats and Change the submitted copy.** Read the report
  is a reading guide: the summary, a blocked report, what is in the submission and the
  exit codes, with colors and progress last. A new Report formats page holds the JSON
  report and its schema policy, redaction, the compact, HTML and CI formats, and `fledge
  pdf check`. Change the submitted copy has one short section per edit, each saying when
  to use it. Accepted exceptions and comparison tolerances moved to Fix or accept a
  finding, the report schema history to Upgrade Fledge, how the output folder is written
  to the technical reference, and the LaTeX that Fledge reads to What a pass does not
  cover. The copy-text page shows a generated preview. Old addresses still resolve.

- **A guide for writing the documentation.** Writing documentation, under Contributing,
  says which page type goes where, the word budgets, the one page that holds each
  repeated fact, the words to use and avoid, how quoted output stays current and which
  addresses must keep working. A test keeps "receiving service", "fixture" and
  "bundle" out of the user pages.

### Development

- **The Release and Tests workflows test the source archive, the `lsp` extra and the
  wheel smoke checks.** Besides installing the wheel into a fresh environment and
  checking `fledge --version`, the offline example, the packaged presets and that
  `fledge lsp` reports missing `pygls` cleanly (`python scripts/release_checks.py wheel
  dist`), both workflows unpack the source archive and run
  `tests/architecture/test_docs.py`, `tests/architecture/test_editor_extension.py` and
  `tests/architecture/test_packaging.py` from it
  (`python scripts/release_checks.py sdist dist`). The `lowest-dependencies` job also
  installs `.[lsp]` to verify the `pygls` version floor.

- **`scripts/release_checks.py version --tag` guards the README.** It refuses a README
  that installs from GitHub, says that Fledge is not on PyPI or that something comes in
  the next release, or uses a relative link or image. A test keeps the install pins in
  the README, the docs and the agent skill at the current version, and another keeps the
  tagline equal in the package description, the README, the landing page and `fledge
  --help`.

- **A bug report form and a CONTRIBUTING pointer.** New issues ask for `fledge
  --version`, the operating system, the command, what happened and, optionally, the
  `--diagnostics` ZIP, with a note to read it before attaching it to a public issue.

- **The sample-paper tutorial runs as a test.** The test writes the paper, applies the
  page's edits in order, runs every `fledge` command, compares each quoted output with the
  real one and checks the exit codes and the codes of the blocked findings. Its `check`
  and `prepare` steps run in the live macOS job.

- **The unit jobs pass on Linux and under coverage again.** A seatbelt profile test runs
  on macOS only, and two tests that compared a scan with a fixed number of seconds now
  compare it with a scan of a quarter of the input.

- **Terminal output quoted in the docs is generated.** `scripts/generate_doc_samples.py`
  fills the samples in Read the report, Check your setup, Fix or accept a finding,
  Report formats and Copy text into a submission form from real runs. Samples that need
  no TeX are compared in the unit
  jobs and the quality job; those that need TeX, with paths and tool versions
  normalized, only in the weekly live macOS job. `docs/development.md` says how to
  regenerate them.

- **A weekly link check.** A scheduled workflow runs Sphinx's link check on the
  documentation every Monday and can be started by hand; it never runs on a push or a
  pull request.

## [0.4.0] - 2026-11-13

### Breaking changes

- **Exit codes separate a paper that needs a fix from a run that could not check
  it.** Exit code 3 (`blocked`) now means only that the paper needs a fix. Missing or
  unusable tools, sandbox failures, timeouts, resource limits, unreadable input, two
  or no main files and failed `doctor` diagnostics end with exit code 4 (`error`).
  Defects in Fledge end with the new exit code 70 and outcome `internal_error`. JSON
  reports are now `schema_version` 3.
- **A request error prints two lines on standard error**, `Error:` and `Hint:`,
  instead of a full report on standard output; `--json` still prints the report.
- **The engine follows the main file.** The `engine` setting defaults to `auto`,
  which follows a `% !TEX program = xelatex`, `lualatex` or `pdflatex` comment and
  otherwise uses pdfLaTeX; reports show `"engine": "auto"`.
- **Each command offers only the options it uses.** `inspect` no longer accepts
  `--show-files`, `--preview-output`, `--build-jobs` and `--render-jobs`, and
  `--show-files` belongs to `prepare` only. Out-of-range numbers, `prepare` without
  `--output` or `--dry-run`, and a `--select` the command cannot run are usage
  errors (exit code 64).
- **`prepare` ships a regenerated `.bbl` only where the venue needs it.** A supplied
  `.bbl` that the build regenerated is left out unless
  `submission_checks.venue_runs_bibliography_tools = false`; the `arxiv` preset no
  longer requires a `.bbl`, because arXiv runs BibTeX and Biber when none is shipped.
- **EPS and PostScript figures block preparation** (`TEX011`) unless their converted
  PDF is shipped, because no engine can convert them inside the sandbox.
- **Default runs scan the metadata of the document's figures** (`PRV104`, `PRV105`)
  and may end with advisories (exit code 1).
- **Fledge needs Click 8.2.0 or newer, but not 8.2.2.** Click 8.1 mixes standard error
  into the output that scripts read, and 8.2.2 lets a flag you did not give override
  the settings file.
- **`MAN002` reports more page-limit squeezing**: geometry margins, `fullpage` and
  `savetrees`, shrunken caption skips and fonts, compact titles, zeroed display skips
  and redefined float fractions, so runs with the `anonymous-review` and
  `camera-ready` presets may end with advisories.

### Added

- Python 3.14 and 3.15 are supported and tested.
- Glossaries, acronym lists and nomenclatures are built, except glossaries written
  for xindy, which the isolated build does not offer (`TEX012` says so). `prepare`
  ships the index, glossary and nomenclature files its verified build generated, and
  proves them sufficient by rebuilding the archive with makeindex (and, when a `.bbl`
  ships, BibTeX and Biber) blocked. New settings describe the receiving service:
  `venue_runs_bibliography_tools`, `venue_runs_index_tools` and `venue_engines`.
- `--force` replaces an output or preview folder, or a JSON or HTML report, that
  Fledge wrote earlier, once the new run has succeeded; an existing empty output
  folder is accepted without it.
- Short options `-m`, `-o` and `-q`; examples in the help; shell completion of check
  codes and `--main`; `--preset`, `--select` and `--ignore` for `pdf check` and
  `bib check`; `prepare --diff`; a `.tex` file given as INPUT is read as its folder
  plus `--main`, and `--main` accepts a path from the current folder.
- `init` writes the main file it detected, or lists the candidates.
- `fledge rules` takes a family such as `TEX` and shows which checks run by default;
  its JSON gains `activation` and `enabled_by`. `fledge rule` suggests close codes.
  `doctor` lists tool versions.
- Blocked reports group follow-on results under their cause and end with a verdict
  that names what to fix first. A `Settings:` line names the settings file and the
  preset. CI annotations have readable titles and paths relative to the workspace
  and end with a verdict notice, and the HTML report header shows the counts.
- A `suggestion` severity for style advice: off unless selected, reported in its own
  section, never changing the outcome, and silenced in the sources with
  `% fledge: ignore CODE`. Checks can carry a reference link.
- Build failures caused by Fledge's own restrictions get specific next steps: missing
  packages (`tlmgr` or the Debian package), fonts that exist only as METAFONT sources
  (`cm-super`), shell-escape packages such as minted, the svg package, EPS figures,
  personal fonts and fontspec under pdfLaTeX. `doctor` tests a bullet list, so a
  missing `cm-super` is found before the first paper.
- New checks:
  - `BLD011`: an unused class option, such as a misspelled `twocolumn`.
  - `BLD012`: a float that is too large for the page.
  - `BLD013`: a token that hyperref cannot put into a PDF string (information).
  - `BLD014`: an obsolete package or command (information).
  - `BLD015`: BibTeX and Biber warnings (information).
  - `BLD106`: the engine and what chose it.
  - `BLD107`: a project latexmkrc, which is never executed.
  - `BLD108`: fonts loaded from this computer, which a ZIP cannot carry.
  - `TEX012`: generated lists that a venue needs.
  - `TEX013`: an engine the venue does not offer.
  - `PRV104`: home-folder paths in figure metadata.
  - `PRV105`: identity terms and home-folder paths that included PDFs leave in the
    shipped PDF.
- `source_transforms.suppress_included_pdf_information` (`TEX204`, enabled by the
  `anonymous-review` preset) adds one line to the prepared main file, so pdfLaTeX
  and LuaLaTeX omit the information and file names of included PDFs.
- Style suggestions in a new `STY` family, selected by code or by group, for example
  `--select ALL --select STY3`:
  - `STY1`: obsolete packages, driver options and commands (`times`, `subfigure`,
    `\bf`, `$$`, `eqnarray`), `[h]`-only floats and `center` inside floats.
  - `STY2`: unused labels, `Figure~\cref` and `\ref` to an equation.
  - `STY3`: missing ties before references, `et al.` spacing, hyphenated ranges,
    straight quotes, `...`, a space before `\footnote` and `\cite\cite`.
  - `STY4`: two spellings of a term, such as modelling and modeling.
  - `STY5`: no `\DocumentMetadata` with the document language and tagging.

  When the manuscript's commands cannot be read, for example past a parsing limit,
  each selected style suggestion is reported as not checked.
- Bibliography suggestions: `BIB111` (a cited preprint), `BIB112` (a URL that repeats
  the DOI) and `BIB113` (one venue spelled several ways). They are computed only when
  selected, and `BIB111` and `BIB112` list at most 50 entries each and count the rest.
  `% fledge: ignore CODE` also works in `.bib` files.
- An optional chktex lint, `CHK001`: with `--select ALL --select CHK001`, the
  installed chktex runs in the sandbox on each TeX file the document uses, and its
  warnings become suggestions. `% chktex` comments and a safe `.chktexrc` beside the
  main file apply. See "Lint with chktex".
- Opt-in warnings `MAN018` (output driver options and `psfig`, on in the `arxiv`
  preset) and `MAN019` (`\DocumentMetadata` with language and tagging).
- Documentation: guides for an arXiv upload, a double-blind submission and the
  camera-ready version, built on the presets; an FAQ; the changelog and the version on
  the documentation site.

### Changed

- Builds with a TeX Live installed from TUG, such as MacTeX, BasicTeX or the TeX
  Live installer, are several times faster: `fledge check` on the example paper
  takes about 2 seconds instead of 4.6. TeX searched its whole distribution on disk
  for every file it did not find, because Fledge's search path left out the marker
  that makes TeX Live use its file index. TeX Live from Debian or Ubuntu packages
  was not affected.
- LuaLaTeX builds on macOS reuse one sealed font database per job: a LuaLaTeX
  `prepare` takes about 11 seconds instead of 49.
- The default parallelism follows the CPU count: `jobs` is at most 4 and
  `render_jobs` at most half the CPUs, up to 4.
- The installation guide and the CI recipe install `cm-super`. Without it, an
  ordinary bullet list stops the build with "Font tcrm1000 at 600 not found",
  because builds never generate bitmap fonts.
- What Fledge says about arXiv is corrected: arXiv runs BibTeX and Biber when no
  `.bbl` is shipped, converts no figures and does not offer LuaLaTeX. The `arxiv`
  preset ships generated index files and lists the engines arXiv offers.
- `PRV103` also scans PDF figures, and the figure scans read only the figures the
  document includes (every PNG and JPEG file only when that set is uncertain).
- Check selectors ignore case, commands are listed in workflow order, the progress
  line shows the running stage and its time, and redirected progress shows phases
  only. Ctrl-C prints one line, and the "Not checked" hint follows passing runs only.
- PNG and JPEG files are stored uncompressed in the ZIP, and dependency evidence is
  classified faster.
- PDF comparisons render several pages per `pdftoppm` process, each PDF is rendered
  and measured once per job, and PDF tool versions are probed during the baseline
  build: `prepare` on a 60-page paper takes about 10 seconds instead of 17. When
  staging changes nothing, `prepare` reuses the baseline build, reports the
  transformed stage as `skipped`, and leaves out that build's findings and the
  comparison of the baseline PDF with itself; the archive rebuild always runs.
- `BLD013`, `BLD014` and `BLD015` are suggestions and appear only when selected.
  `fledge rules`, `fledge rule` and the check catalogue show suggestions as a kind
  of their own.
- `NET004` recognises preprints as Google Scholar, Semantic Scholar, DBLP, arXiv
  and biblatex export them, searches arXiv DOIs and DOIs Crossref does not know by
  title, and no longer treats a published article that records its arXiv copy as a
  preprint. Each `.bib` file is parsed once per run.
- `PRV003` reports self-citation phrasing, including "in our previous work", only next
  to a citation; `MAN016` accepts `alt=` and `artifact` or `artifact=true` on
  `\includegraphics`, spelled exactly; `\crefrange`, `\labelcref`,
  `\cpageref`, `\subref` and `\zcref` count as references.
- The `camera-ready` preset switches on `BIB104` for articles and proceedings papers,
  `BIB107` and `BIB108`, and requires a PDF Title (`PDF206`).
- The documentation installs a release tag from GitHub with pipx or uv until Fledge is
  on PyPI. The quick start begins with `inspect` and covers Linux, and the pages
  describe the exit codes, the engine choice, generated files, the receiving-service
  settings, suggestions, empty output folders and `--force`.

### Fixed

- With Click 8.5.1, the help of `prepare`, `check`, `inspect`, `fmt`, `bib check`
  and `pdf check` listed the input argument as an unexplained `INPUT` row among
  the options.
- On Python 3.11 and 3.12, a run could print "Unknown child process pid …, will
  report returncode 255" on standard error, even with `--quiet`, when it stopped a
  helper process that had just exited.
- On Linux with latexmk 4.83 (Ubuntu 24.04), `\include{chapters/one}` stopped with
  "Emergency stop", and a project that shipped `main.bbl` was blocked with `PKG302`.
- Recorded inputs that never existed, such as `main.nls`, no longer block
  preparation, and `PKG302` names its reason in the terminal.
- `bib check` no longer passes an undefined citation when an unrelated source file
  is missing; it shows that error and stays blocked.
- Font family names in fontspec commands no longer make source, packaging and
  citation checks inconclusive.
- Long TeX errors are no longer cut off at the first line break, `BLD008` is no
  longer reported after a TeX error stopped the build, and a log pattern that took
  quadratic time is gone.
- Report counts no longer overlap.
- The opt-in ORCID check (`MAN009`) no longer blocks a document that uses obsolete
  font commands such as `\bf`.
- Scan findings that reach the reporting limit show their count as "N+", and the
  message lists the same matches as `details.matches`.
- An `@string` macro named `ids` no longer hides a missing `crossref` target
  (`BIB005`, bibliography relationship targets).
- A run that ends with exit code 4 because a check had a defect publishes its
  previews and report again, like a blocked run.

### Security

- Fledge writes output only into folders it has just created. An existing empty
  folder, or an earlier output replaced with `--force`, takes the new output's place
  only after checks that it is still an unchanged folder of the user's; removals
  never follow links, the folder's permissions are kept, and a folder of another
  user is refused.
- Project file names that `init`, shell completion and the `.tex` input note print
  are escaped, so a file name cannot send control sequences to the terminal.

## [0.3.1] - 2026-10-22

### Fixed

- `prepare` with the LuaLaTeX engine was always blocked with `PKG302`: the font cache
  that `luaotfload` writes under the build's tool state and reads back was recorded as
  an input outside the declared paths, so the dependency evidence was incomplete. The
  cache is now toolchain evidence, and LuaLaTeX documents are packaged like pdfLaTeX
  and XeLaTeX ones.
- A failed build whose `latexmk` exited normally, because error-level log findings
  failed it, had no finding with the last lines of the TeX log. The `build.<stage>`
  finding now carries `details.log_tail` whenever no other finding of the build does,
  as the report documentation promises.
- `fledge doctor` names the package that provides a missing tool and how to install
  it, for example Poppler for `pdfinfo`, as `check` and `prepare` already did. The
  hint for `latexmk` and Biber now says that BasicTeX needs `tlmgr` to add them and
  names their Debian packages.
- A file or folder that cannot be read during import is named by its path within the
  project, not by its bare name.

### Added

- End-to-end tests that run whole commands against real TeX, Poppler and `tex-fmt`
  tools, opt-in with `FLEDGE_RUN_INTEGRATION=1` and part of both live CI jobs: ZIP
  input, debris and awkward paths, identical output across execution modes, blocked
  runs, page limits and presets, `init`, reference PDFs, accepted exceptions with
  HTML previews, grayscale previews, repeated baselines, hostile source constructs,
  `import` and `subfiles`, local classes and styles, EPS figures, Biber
  transformations, `.bbl` inlining, XeLaTeX and LuaLaTeX, mixed-engine packages,
  failing PDF policies, timeouts, `fmt`, `doctor`, an interrupted build and the
  documented CI recipe.
- Tests that run the command as a separate process without TeX: the exit codes a
  run without a build can reach (0, 1, 3, 4 and 64), stream separation and
  `NO_COLOR`, an unreadable source file and the offline example page of the
  documentation, whose commands are parsed and run.
- Golden files for the compact, CI-annotation and HTML renderings of the controlled
  `check` run, next to the JSON and terminal goldens.

### Changed

- The package CI job and the release dry run also run `fledge inspect` on the
  offline example from the freshly installed wheel.
- The live CI jobs install the `import`, `subfiles` and `embedfile` LaTeX packages,
  so the tests that need them run instead of skipping.
- The limitations page records that builds never generate bitmap fonts and that a
  double quote in the temporary directory path stops `latexmk`.

## [0.3.0] - 2026-10-22

Compared with the `v0.2.0` tag. That tag predates the distribution rename, the
license and the release workflow, and it still names the distribution `fledge`, so
the first release of `fledge-latex` is 0.3.0.

### Breaking changes

- **Report format version 2.** JSON reports now start with `"schema_version": 2`
  and are described by `docs/_static/report.schema.json`. Finding fields were
  renamed: `evidence` is now `evidence_kind`, and `suggestion` is now `next_step`.
  Each finding also has an `incomplete` flag for results whose evidence was
  partial, unavailable or bounded; such a failure can be neither accepted nor
  suppressed. Update scripts that read these fields.
- **Rule names are dotted.** Hyphenated rule names such as `source-edit-marker` are
  now `source.edit_marker`. The old names remain aliases for `fledge rule`, for
  check selectors, but reports show only the dotted names.
- **Doctor request errors.** In `fledge doctor` reports, a rejected request is now
  `execution.request` and an internal error `execution.internal` (formerly
  `configuration.invalid` and `execution.error`).
- **Three settings were renamed.** `format` is now `apply_formatting`,
  `pdf_artwork` is now `rendered_pdf_artwork`, and `figure_artwork` is now
  `included_figure_artwork`. The former names are still accepted in settings files
  and presets, but a file or preset layer must not use both spellings of one
  setting. Reports record the current names. The `--format` option is unchanged.
- **Check catalogue JSON.** `fledge rules --json` now prints an object with
  `schema_version` and a `rules` list instead of a bare list; `fledge rule CODE
  --json` and `fledge submission-text --json` gain `schema_version` too.
- **Removed `--non-interactive`.** The hidden flag did nothing, because Fledge never
  prompts; remove it from scripts.

### Changed

- Option help names the defaults it quotes from the settings, and avoids internal terms
  such as "CPU slots", "page-pair renderers" and "isolated build". The command list
  is no longer cut off, and `fledge rule CODE` no longer prints test names (they stay
  in the JSON form). `--main` has one help text everywhere.
- The "Not checked" hint names the example presets in alphabetical order, taken from
  the packaged presets.
- The distribution is published as **`fledge-latex`**, because the PyPI project
  named `fledge` is unrelated. The `fledge` command, the `latex-prep` alias and the
  `latexprep` module are unchanged. Remove an earlier source-checkout installation
  named `fledge` or `latex-preparation` before installing `fledge-latex` into the
  same environment (see the installation guide).
- Fledge is released under the **MIT License**.
- The missing-`.bbl` note (`TEX009`) is a scope note instead of a failed result,
  shown only with `--show-passed` unless `submission_checks.require_bbl = true`
  turns it into a warning.
- The `backend` detail of the missing-`.bbl` finding (`TEX009`) is now `bibtex`,
  spelled like the `bbl_format` detail of the coverage finding; it was `BibTeX`.
- On macOS, the Biber toolchain is prepared only when a source mentions biblatex.
  A build that still writes a `.bcf` is discarded and rebuilt once with Biber.
- Stage findings stay separate when their evidence differs, and unavailable PDF
  measurements are marked incomplete instead of being reported as passes.
- The opt-in private-comment scan (`PRV005`) now shares the phrases of the default
  `PRV007` advisory for private notes and distribution restrictions (for example
  "note to self", "not for distribution" and "confidential"), besides `TODO`,
  `FIXME`, `XXX` and `??`. Reviewer correspondence stays with `PRV007`.
- The version is read from one place, `latexprep.__version__`; `pyproject.toml`
  declares it as dynamic.
- The source archive now carries every script that the documentation tests load
  (`scripts/*.py`) and this changelog.
- The live-test environment variable is `FLEDGE_RUN_INTEGRATION=1`. The former
  `LATEX_PREP_RUN_INTEGRATION` and `LATEXPREP_RUN_SANDBOX_TESTS` still enable the
  same tests.
- Local absolute paths in reports, the HTML report and the diagnostics bundle are
  now shown generically (`~` for your home directory, `<tmp>` for temporary
  directories), so a shared report does not reveal a user name or directory
  layout. `artifacts` in the report still lists the real paths.
- `online_contact_email` is now sent only to `api.crossref.org`, not to every
  host an online check contacts.
- An online link check that gets 403, 404, 405 or 501 for a HEAD request now asks
  again with GET before reporting the link.
- A host name that does not resolve is now reported as unresolved, and a host with
  several addresses is tried address by address.
- A missing external tool now names the package that provides it (Poppler, qpdf,
  MuPDF, `tex-fmt` or TeX Live) with the commands that install it. A
  `build.execution_unavailable` finding records the missing tool as `details.tool`.
- Settings errors name the key as you write it in a settings file and state what it
  accepts, for example `jobs must be an integer from 1 to 64` or
  `pdf_checks.raster_dpi must be an integer from 18 to 144`, and a value of the wrong
  type gets the same message. Messages call a TOML array a list instead of an
  immutable tuple. The `manuscript` and `pdf` constraints that are top-level keys
  (`abstract_min_words`, `min_image_dpi`, `expected_page_width_pt` and the rest) now
  name their key instead of "PDF dimensions and image resolution must be positive
  finite numbers". `build_jobs`, `render_jobs`, `wrap_length` and `tab_size` each
  name only the setting that is out of range.
- An unknown key inside a settings table, such as `[pdf_checks] raster_dp`, suggests
  the closest valid key and lists the valid ones, as an unknown top-level key already
  did.
- `online_replication_urls` now rejects a URL listed twice, which only spent the
  request budget twice, and a `filename_allowed_characters` of spaces alone is
  rejected as empty.
- Lists of places in messages end with `(+N more)` throughout. Manuscript-constraint
  messages (for example the floats without a caption) used `, +N more` before.
- In JSON reports, `execution.observed.memory_accounting` is now one of
  `sampled parent and registered process groups`, `not sampled` or `unavailable`; the
  reason accounting was unavailable is in the new `memory_accounting_problem`. The
  build entry `tools.execution` records the build command's `duration_seconds`.
- Rendered-page measurements are much faster: ink coverage (`PDF205`), figure
  whitespace and edge ink, contrast samples and the changed-pixel count of a rendered
  comparison now use byte operations instead of per-pixel Python loops. Results are
  unchanged.
- Messages about the output, preview output, reference PDF and job timeout no longer
  name command-line flags where the job library reports them; they name the output
  or the setting instead.
- Source-preparation messages name the files and causes behind them: comment
  removal lists the source files that could not be parsed, an unsafe document input
  and a missing, linked or non-plain required input are told apart, a failed second
  `tex-fmt` pass reports its exit status, and inlining a bibliography into a project
  with missing files is reported as failed rather than inconclusive.
- Comparison findings record the pixel-share tolerance as `max_changed_pixel_ratio`
  (formerly `pixel_tolerance`), next to `channel_tolerance`.
- Image-metadata matches (`PRV103`) name well-known fields: `EXIF Artist (0x013b)`
  instead of `EXIF tag 0x013b`, and `JPEG IPTC 2:116 (CopyrightNotice)` instead of
  `JPEG IPTC 2:116`.
- Artwork findings (`PDF301` to `PDF313`) lead with the outcome and the numbers that
  matter, such as the lowest image resolution, the thinnest stroke or the pages with
  printer marks, instead of describing the method.
- The configured PDF check groups that run together on one PDF share a single frozen
  copy and each read-only tool measurement: with every group configured, `qpdf`,
  `mutool`, `pdftotext` and `pdfinfo` run once per PDF instead of once per group.
  Findings are unchanged. The measurement output is held in memory until the checks of
  that PDF finish.
- `max_bytes` served three purposes under one name. It now stays the default of two
  limits that can be set apart: the total size of an import, of each build's copy of
  the sources and of the prepared archive that is extracted again to verify it
  (`max_import_bytes`), and the size of any one file a tool may write
  (`max_generated_file_bytes`). With `max_bytes` alone, every limit is as before. The
  `package.archive_limit` and resource-limit messages name the setting to raise.
- A tool command that a job runs without explicit limits now uses the same defaults as
  the settings: a memory limit of 1024 MiB (`build_memory_mb`) instead of 2048 MiB.
  A job always passes its own limits, so real runs are unchanged.

- The checks of one document now share one analysis of its sources instead of each
  reading and lexing the whole project again: `fledge inspect` of a project with 200
  input files (3 MB) takes about 1.6 s instead of 5.0 s, and a full run builds the
  source graph once for each tree it checks. Findings are unchanged.
- A `tex-fmt` run that a time or output limit stopped now says which limit and its
  value, as a stopped build does, instead of "did not complete".

- A defect inside one scheduled check now ends the run with the error outcome and exit
  code 4, not the blocked outcome and 3 that a problem with your files gets. The other
  checks' results stay in the report, and the failed check still has its `execution.task`
  finding with the failing frames. An expected failure such as an unreadable file keeps
  blocking with 3.
- `max_import_bytes` may not exceed four times `max_generated_file_bytes` (each is
  `max_bytes` unless set). A tool workspace holds at most that much, copy of the sources
  included, so a larger import total could never be built; the settings error now names
  both settings. Lowering `max_generated_file_bytes` alone therefore needs a lower
  `max_import_bytes` or `max_bytes` too.
- The settings that reports record show `"<set>"` for `online_contact_email` instead of
  the address, in the JSON report, the HTML report and the diagnostics bundle. The
  address itself is still sent to `api.crossref.org`.
- `fledge pdf check` no longer offers `--engine` and `--bibliography-backend`, which it
  never used because it builds nothing, and its `--reference-pdf` help describes the
  comparison of the checked PDF.
- `--select` and `--ignore`, `checks.select` and `checks.ignore` accept the name of a
  check, `source.edit_marker` or the earlier `source-edit-marker`, as the code of that
  check, and `fledge rule` explains a check by any of its names.
- A failure that is not the request's fault (for example a full disk while publishing)
  after the job started is labelled "run did not finish" instead of "request validation",
  and the terminal summary no longer calls it a request error.

### Added

- Findings that had no check code now have one, so `fledge rule`, `--select` and
  `--ignore` work for them and they carry fix guidance: the source-graph findings
  `TEX301` to `TEX327` (unreadable or over-limit sources, constructs the scan cannot
  follow, traversal limits and main-file selection), `PKG005` (nonportable file
  names), `PKG006` to `PKG008` (flat-layout errors), `PKG302` and `PKG303` (package
  inputs and archive size), `BIB008` and `BIB009`, `BLD010`, `FMT003`, `FMT004` and
  `NET008` (what online checks share). Gaps and errors are always enforced, so
  ignoring their code does not hide them; only the advisories `TEX315` to `TEX319`
  and `PKG005` can be ignored. Results that describe the run or the tool
  environment, such as `execution.*`, `build.failed` and `doctor.*`, stay uncoded.
  `fledge rules --json` also reports whether a check is `mandatory` or `reviewable`.
- `--json-report` names the option that saves the JSON report; `--report` remains an
  alias. The HTML report has a `<main>` landmark, a title that names the command and
  document, captions on its tables, and dark-mode and print styles.
- JSON reports carry `schema_version`, and the schema is published with the
  documentation.
- Opt-in check `BIB110` verifies the biblatex `.bbl` format version a receiving
  service expects (`submission_checks.biblatex_bbl_format_version`).
- `max_import_bytes` and `max_generated_file_bytes` settings, documented with the other
  size, time and memory limits in the configuration guide. The guide also explains the
  two `min_stroke_width_pt` settings (`PDF213` under `[pdf_checks]` and `PDF309` under
  the artwork tables) and the two embedded-font settings.
- `fledge doctor` also exercises installed BibTeX and Biber as advisory stages.
  A missing tool or a failing fixture is an advisory, not a failure.
- Reports record elapsed seconds for each stage, including the transformed and
  archive builds. Sandboxed tools run with a neutral `USER` so `latexmk` no longer
  warns.
- Installation by `pipx install fledge-latex` or `uv tool install fledge-latex`,
  with guidance for Linux, Windows (WSL 2) and Overleaf, and a
  continuous-integration recipe for paper repositories.
- The macOS installer writes a marker file into its private directory first, so
  `install.sh --uninstall` can also remove an installation that failed before the
  launcher was created, and a failed install prints the exact cleanup command.
- Continuous integration builds the documentation on pull requests, lints
  `install.sh` with ShellCheck, builds and installs the wheel in a fresh
  environment, runs on Python 3.12 as well as 3.11 and 3.13, and runs the live
  loaded-options, PDF-tool and Linux isolation tests that earlier runs skipped.
  Dependabot keeps the pinned actions current.
- Package metadata now has authors, keywords, classifiers, an issue tracker and a
  changelog link.
- `--debug`, or `FLEDGE_DEBUG=1`, prints the traceback of an internal error to
  standard error and keeps standard output a clean report.
- A report or diagnostics file that cannot be saved is recorded in the report as a
  `report.write` finding that names the option and a next step.
- The terminal and CI excerpt of an unresolved finding now also lists its
  `issues`, shows the reason beside a page number, and names the DOI of each
  candidate (`NET003`, `NET004`).
- Diagnostic logging. The hidden `--debug` option and `FLEDGE_DEBUG=1`, which only
  printed tracebacks, now also print log lines to stderr: each tool command's start
  and end (tool name, plain option names, exit status and duration, never a path),
  a limit that stopped a tool, online requests (host, status and duration, never a
  URL or the contact address), scheduler tasks and their block reasons, PDF
  measurement reuse, which settings file was found and whether it uses a legacy
  name, and source-analysis cache builds. Standard output stays the report, and
  the lines show the home and temporary directories generically. Without the
  option the library prints nothing.

### Fixed

- Copy-ready submission text could read the wrong raw source for a span between two
  included files when that text also occurred, blanked, earlier on the same line (for
  example after `\verb|...|`), and then showed a stray backslash or letter. Every
  copied span now records its exact offset in its file.
- Redirected terminal reports no longer carry trailing spaces on wrapped lines.
- Configuration discovery no longer reads a settings file from the system temporary
  directory, where any local user could have placed one.
- A crash exited with 1, the code for "passed with advisories", so CI read it as
  success; it now exits 4 with a plain message.
- `bib check`, `fmt` and `pdf check` failed when the settings defined
  `workflow.documents`; they now ignore it.
- A stray socket timeout was reported as the job deadline being exceeded.
- When the combined report of a multi-document `prepare` could not be represented
  within the redaction limits, the command failed with an exception; it now reports a
  `report.redaction_limit` error and publishes nothing, as it does for one document.
- Copy-ready submission text silently dropped a `[...]` that followed a control
  space, `\,` or `\;`.
- A stray `$` could make the source scan hang through exponential regex
  backtracking.
- A TikZ `\path` was taken for the `url` package's verbatim `\path` and blocked
  flattening.
- TeX's 79-column log wrapping hid undefined citation keys entirely.
- A killed build was reported twice and gave no remedy.
- Poppler errors of the form `Syntax Error (N):` from a damaged PDF were accepted
  as a complete read; they now make the PDF result incomplete.
- A `pdfimages` image of type `stencil` broke the image inventory, so image
  resolution could not be checked.
- Posters of about A1 size or larger failed the page-geometry checks because the
  limit for rendered comparison was applied to every PDF.
- `BIB004` reported an undefined macro for the journal macros of a standard style
  (for example `\bibliographystyle{plain}` with `journal = jacm`) and for macros
  a project-shipped `.bst` file defines.
- Online findings lost the reason a lookup failed or was skipped; they now state
  it.
- `MAN201` counted one author twice when the name was empty and a field was also
  missing, and did not name the missing fields.
- `PRV007` flagged comments that start with an acronym such as `MLP:` as private
  author notes; only the initials of a literal `\author` name count now.
- A missing figure or bibliography file made every manuscript-constraint check
  inconclusive; only a missing `\input`, `\include` or local package does now.
- Strict decoding of EXIF text made images with non-ASCII or malformed metadata
  inconclusive in the image metadata scan; such text is now decoded leniently.
- The Linux sandbox (Bubblewrap) refusing to start was blamed on `latexmk`; the
  report now says the sandbox refused.
- A corrupt Homebrew install receipt crashed tool discovery on macOS.
- The temporary state directory of every tool command stayed in the job workspace
  until the job ended, so long jobs counted thousands of leftover directories against
  the workspace and storage limits; each is removed when its command ends.
- Removing discovered secrets from submission findings recursed without a bound, so
  an unusually deep or self-referencing value crashed it; such a finding is now
  withheld whole and says so.
- Terminal output and one-line messages now show private-use, unassigned and lone
  surrogate characters (for example the remains of an undecodable file name) as
  `\uXXXX` escapes instead of passing them on, and copy-ready submission text asks
  for manual review of them as it already did for control characters. Escapes
  beyond the basic plane in HTML reports and CI annotations are now `\UXXXXXXXX`;
  the earlier `\uXXXXX` form could not be told from a shorter escape followed by a
  digit.
- Manuscript checks (the abstract citation policy, word counts and the detection of
  unexpanded constructs) treated most natbib and biblatex citation commands, for
  example `\citealp`, `\fullcite` and `\Textcite`, as unknown macros. They now
  recognize every citation command that the bibliography checks do, including the
  capitalized forms; the abstract citation policy also counts multi-citation
  commands such as `\parencites`.
- Manuscript constraint checks did not become inconclusive when a source file was
  a symbolic link or one reference selected different files in different path
  contexts, although the citation checks already did.
- `PRV005` did not read comments in `.tikz` and `.pgf` files.
- The author-record check treated a `\NewDocumentCommand` or
  `\DeclareDocumentCommand` declaration of the author command as an author record
  and reported the result as inconclusive.
- An abstract made only of an `aligned`, `alignat` or similar math environment is
  now reported as having no literal text outside mathematics.
- Formatting skipped `.tex`, `.ltx` and `.latex` files whose extension was not
  lower case, such as `MAIN.TEX`.
- The build copy could follow a link that appeared while the project was being
  copied; it now refuses it.
- If publishing the output failed, the rollback stopped at the first directory it
  could not remove and left the others; it now removes every one it can.
- A tool version failure printed the tool's absolute path and up to 500
  characters of its error output; it now names the tool and what went wrong.
- The JSON report schema listed a `report` command that Fledge does not have.
- Reads of sources, bibliographies, build logs and build evidence checked a file
  and then opened it again, so a file replaced in between by a link or a named pipe,
  or grown past its size limit, could still be read. Each read now opens the file
  once, refuses links and special files at that point, and stops at its limit. A
  build log that is a link is therefore reported as unavailable instead of followed.
- A path in the settings (`workflow.documents` `main`, `source_directory` and
  `include`, `package.include`, formatting exclusions, source-transform paths) or
  given as `--main` was not checked for a Windows drive prefix such as `C:`
  everywhere; every one of these places now refuses it, as project import already
  did.
- The PDF inspection accepted an ambiguous `pdfinfo` report (a repeated property
  such as `Pages` or `Title`) that the other PDF checks refused, and the rendered
  comparison and the inspection accepted extracted text without its final page
  boundary. Every PDF check now applies the same preflight and page-boundary rules.

- `--debug` and `FLEDGE_DEBUG=1` printed a traceback with this machine's paths, credentials
  and terminal escape sequences unchanged. The traceback, and the exception text that the
  debug log now includes for a defect in a check, pass through credential redaction,
  generic home and temporary directories and terminal sanitizing. The log's path scrubbing
  also no longer rewrites the log record that other handlers receive.
- `fledge inspect INPUT | head` ended with exit status 1 when the reader closed the pipe
  early, hiding the verdict of the run; the exit code is now the outcome's.
- `--json-report X --html-report X` (or any two report destinations that name one path) was
  rejected with exit 4 but still wrote the file; no report file is written then.
- When publication failed and its partial output could not be removed, only a note on the
  hidden exception said so. The progress output and the report now name the leftover
  directory and say to remove it manually.
- A version check stopped by a resource limit was reported as "it exceeded a resource limit"
  without the limit; it now gives the limit and the setting to change. The documented
  `max_import_bytes` example (1 GiB with a 64 MiB file limit) could never build and now
  uses values that do. The `PKG303` fix text said `max_bytes` where the check reports
  `max_import_bytes`.
- Damaged-PDF detection missed Poppler's `Config Error`, `Permission Error` and
  similar categories, and `error:` from MuPDF in the middle of a line; every
  `<category> Error:` and `error:` now makes the PDF result incomplete, while
  warnings and `Unimplemented Feature` do not.
- A build dependency spelled with `..` (for example `root/../outside/file`) was accepted as
  a file inside the project because the containment test was only lexical.
- Messages read "Choose a different output path" instead of "Choose a output path",
  "spans 1 page (page 1)" instead of "spans 1 pages (pages 1-1)", and a missing
  dependency lists "a, b, c, d, e (+5 more)" like every other list.
- A comment-only line between `\input` (or `\includegraphics`) and its argument no longer
  turns the dependency into an unresolved dynamic path.
- Pressing Ctrl-C while the final report was being written, after the output was published,
  claimed that no verified output was published; the message now says it stays in place.
- `fledge submission-text --json` printed nothing to standard output when it failed; it now
  prints an object with `schema_version` and `error`, with the same exit code.
- A settings error for a file that still uses a former table name such as `[pdf_artwork]`
  named `rendered_pdf_artwork`, a key the file never contained; it now names the key as
  written.

### Documentation

- The configuration guide states exactly when discovery reads the system temporary
  directory (the input is that directory, or a ZIP or PDF lies directly in it) and that a
  `pyproject.toml` that is not valid TOML stops discovery with "Cannot read settings"
  instead of being skipped. The reports and troubleshooting guides describe the exit code
  and the traceback of a defect inside a check.
- The troubleshooting guide now says that online checks ignore proxy settings, and
  that `comment_policy = "private"` keeps notes such as "Reviewer 2" (use
  `"all"` to drop every comment). The installation guide states the order in which
  legacy `latex-prep` configuration names are read.
- `requirements.md` and `docs/parallelization-plan.md` are marked as historical
  design records. Hard-coded check counts were removed from the backlog, and the
  documentation tests check that every test name the published pages quote exists.
- A module map (`docs/modules.md`) assigns every module of the flat `latexprep`
  package to one of five layers with a one-line responsibility, and
  `architecture.md` relates the layers to its components. A test fails when a module
  is missing from the map, imports from a layer above its own, or when `click` or
  `rich` is imported outside the presentation layer.
- The Linux sandbox is now tested live in CI: a weekly `live-linux` job runs the
  integration tests under Bubblewrap on Ubuntu 24.04 with TeX Live from apt. The
  documentation no longer describes Linux builds as unvalidated and names what
  stays untested (other distributions, WSL 2); the CI guide shows the steps for a
  Linux runner.

[Unreleased]: https://github.com/NicolasSchuler/fledge/compare/v0.5.0...HEAD
[0.5.0]: https://github.com/NicolasSchuler/fledge/compare/v0.4.0...v0.5.0
[0.4.0]: https://github.com/NicolasSchuler/fledge/compare/v0.3.1...v0.4.0
[0.3.1]: https://github.com/NicolasSchuler/fledge/compare/v0.3.0...v0.3.1
[0.3.0]: https://github.com/NicolasSchuler/fledge/compare/v0.2.0...v0.3.0
