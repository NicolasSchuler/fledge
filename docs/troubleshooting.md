# Troubleshooting

Start with the problem that the last line of the report names: one cause often
produces several findings, and fixing it usually clears the rest. `fledge rule CODE`
explains any code, and [fix or accept a finding](findings.md) shows how to read one.

## By symptom

| Problem | Next step |
| --- | --- |
| Command not found | After `pipx install`, run `pipx ensurepath` and open a new terminal. With the installer, use `~/.local/bin/fledge`; with manual setup, activate the environment and try `python -m latexprep --help`. |
| Installer refuses an existing destination | Choose a fresh `--prefix` and a `--bin-dir` without a `fledge` launcher, or [uninstall](installation.md#upgrade-or-uninstall) first. |
| Blocked, exit code 3 | The paper needs a fix. Start with the finding that the last line names; see [fix or accept a finding](findings.md). |
| A finding you think is wrong | See [when you disagree](findings.md#when-you-disagree): an ignore comment, `--ignore`, a suppression or an accepted exception. |
| A tool or the sandbox is unavailable (exit 4) | See [tool unavailable](#tool-unavailable). |
| Exit code 64 | Invalid command-line syntax; see `fledge COMMAND --help`. [Other exit codes](reports.md#exit-codes). |
| `Error:` and `Hint:` on stderr (exit 4) | The command cannot run as given: an unusable `--output` or report path, a missing input, a `--main` that names no document (the message lists the ones found), an unknown selector or an invalid setting value. The two lines name the problem and the fix; nothing was built. With `--json`, the report holds them as an `execution.request` finding. |
| `execution.internal` finding, or an `execution.task` finding with a `traceback` detail (exit 70) | A defect, not a problem with your paper. Rerun with `--debug` to print the traceback, and [report it](#getting-help). The other checks' results are still in the report. |
| Unexpected configuration | Check `execution.config_path` and `execution.preset` in the JSON report; use `--config FILE` or `--isolated`. |
| Unknown setting or selector | The request error suggests the closest valid name, such as `max_pages` for `max_page`, or the closest codes for a selector. See [choose checks](configuration.md#choose-checks) and `fledge rules`. |
| Output already exists | Choose a new or empty folder outside the input, or add `--force` to replace an output that Fledge wrote there earlier. Any other existing folder or file is refused. See [output folders and reruns](workflow.md#output-folders-and-reruns). |
| Isolation failure or Biber preparation failure | See [installation](installation.md#tools) and [Biber on macOS](workflow-reference.md#biber-on-macos). |
| Build failed | See [build failed](#build-failed): the first `BLD009` finding and its next step, and `details.log_tail` in the JSON or HTML report for the last 60 lines of the TeX log. |
| Missing or incomplete build trace | Resolve the reported build evidence. Preparation cannot choose package contents safely without a complete trace. |
| A wanted extra file is omitted | List its source-relative path under [`[package] include`](configuration.md#package-contents). `--no-cleanup` does not retain unrelated files. |
| `project.nonportable_filename` warning | A name that is not valid on every operating system was kept unchanged; rename it if the submission system rejects it. |
| Time or resource limit | Try `--jobs 1` or raise the [limits](workflow-reference.md#execution-and-resource-limits). A Biber job on macOS needs about 250 MB of temporary space. |
| Flattening or source edit blocked | Review the unsupported path or syntax finding; use `--layout preserve` if flattening is unnecessary. |
| PDF comparison fails | Review the differences and the [preservation rules](preparation-options.md#preservation-and-explicit-exceptions). |
| Online check skipped | The note is listed only with `--show-passed`. Enable the individual check and pass `--online`; selecting `NET` alone is not enough. |
| An unexplained wait, skip or tool failure | Rerun with `--debug` (or `FLEDGE_DEBUG=1`) and read the [diagnostic log](#diagnostic-log) on stderr. |
| Online checks cannot connect | Online checks connect directly and ignore proxy settings such as `HTTPS_PROXY`, so a network that allows only proxied access blocks them. Run them from a network with direct access, or leave them off. |

(common-findings)=
## Common findings

### `TEX005`: missing dependency

A file named by `\input`, `\includegraphics`, `\bibliography` or a similar
command is not in the project, so the build fails too (`BLD009` "File not
found"). Add the file, or correct the path in the source.

Paths are case-sensitive on many submission systems, so `Fig.pdf` and `fig.pdf`
are different files (`TEX007`). A name that the TeX installation supplies, such
as `IEEEabrv`, is not reported; `fledge rule TEX005` lists the other exceptions.

### `BLD001`, `BLD002`, `BIB101`, `TEX004`: undefined citation or reference

`BLD001` and `BLD002` come from TeX's log; `BIB101` and `TEX004` come from
Fledge's own source scan and point at the line. Correct the misspelled key, add
the missing `\label` or bibliography entry, or declare the right `.bib` file,
then rerun. [Your first submission](quickstart.md#4-read-the-result) shows an example.

(tex324-ambiguous-main-file)=
### `TEX324`: ambiguous main file

The project contains more than one file with `\documentclass`, such as a paper
and its slides, and Fledge does not guess. A file that another candidate reads
with `\input` or `\include` is not counted. Pass `--main main.tex`, set
`main = "main.tex"` in `fledge.toml`, or configure
[independent packages](preparation-options.md#independent-manuscript-and-supplement-packages)
for several documents.

(tex328-a-source-file-that-is-not-utf-8)=
### `TEX328`: a source file that is not UTF-8

```{note}
New after Fledge 0.4.0: `TEX328`. Fledge 0.4.0 cannot read such a file
(`TEX301`). [Install the development version](installation.md#install-development-version)
to use this before the next release.
```

A file in Latin-1 or another byte encoding is checked and shipped unchanged, but
[never edited](checks.md#tex328), and its privacy scans stay incomplete. A
`prepare` that would edit it, such as the `arxiv` preset's comment removal,
stops. Convert a copy, then switch `inputenc` to `utf8`:

```sh
iconv -f cp1252 -t utf-8 main.tex > main-utf8.tex
```

### `BIB102`: unused bibliography entries

These entries are never cited. This is a warning: Fledge never removes
entries on its own. If the entries are intentional, add `\nocite{key}` or ignore
the check with `--ignore BIB102`. To ship only cited entries, opt in to
`cited_only` under [bibliography transformations](preparation-options.md#bibliography-and-source-transformations).
While a citation error is present, `BIB102` can be a side effect of it.

### `TEX009`: generated bibliography not shipped

No generated `main.bbl` sits beside the main file. Most services, arXiv among
them, run BibTeX or Biber themselves, so by default this is a note that does not
change the outcome. If your venue does not, set
`[submission_checks] venue_runs_bibliography_tools = false`, and `prepare` ships
the `.bbl` its build generated; see
[generated files](preparation-options.md#generated-files).
[`BIB109`](checks.md#bib109) and [`BIB110`](checks.md#bib110) check a shipped `.bbl`.

### `PDF104`: fonts not embedded

A font in the PDF is not embedded; this check runs when `require_embedded_fonts`
is on, as in every preset. The finding names the font.

Fonts missing from a figure are fixed by re-exporting that figure with embedded
fonts (in matplotlib, for example, set `pdf.fonttype` to `42`). For the document
itself, use fonts that pdfLaTeX embeds, such as Latin Modern via
`\usepackage{lmodern}`.

### `TEX001`, `PRV007`: TODO and private-note markers

`TEX001` finds `TODO`, `FIXME`, `XXX` and `??` in the active text; `PRV007` finds
private notes, such as reviewer correspondence or "do not submit", in comments.
Both are warnings. Finish or remove the text.

The comment removal of the `arxiv` preset keeps such notes unless they contain a
marker such as `TODO`; see [the arXiv guide](venue-arxiv.md#what-the-preset-checks).
To keep a deliberate marker, [mark it as reviewed](findings.md#mark-a-warning-as-reviewed).

(tool-unavailable)=
### `build.execution_unavailable`, `pdf.inspection_unavailable`, `BLD202`: tool unavailable

A required tool is missing, or the build sandbox cannot start. Fledge could not
check the paper, so the run ends with exit code 4, not 3. One finding names
every missing TeX tool with the install command for your system.

Missing Poppler tools appear as `pdf.inspection_unavailable`, and a missing
BibTeX or Biber as `BLD202`. Install them as described in
[installation](installation.md#tools), and run Fledge outside any other sandbox.
`fledge inspect` needs no external tools.

(build-failed)=
## Build failed

The first `BLD009` finding usually names the cause, and its next step says what to do when
one of Fledge's own restrictions caused it: builds never run shell escape, never generate
bitmap fonts, and see only the project, the TeX distribution and the system font folders.
A document that builds in your editor can therefore fail here.

### See the whole TeX log

The terminal shows each TeX error with its continuation lines. The last 60 lines of the
final log are in `details.log_tail` of the `build.failed` finding (or the `build.<stage>`
finding, such as `build.baseline`). Save the report and print them:

```sh
fledge check paper --report report.json
jq -r '.findings[] | select(.details.log_tail) | .details.log_tail' report.json
```

The HTML report (`--html-report report.html`) shows the same tail. `--debug` adds every
tool command, its exit status and its duration on stderr.

### A missing class, package or style

`! LaTeX Error: File 'acmart-custom.cls' not found.` means the file is in neither the
project nor the TeX distribution. Find and install its package:

```sh
tlmgr search --global --file /acmart-custom.cls
sudo tlmgr install <package>
```

On Debian or Ubuntu, `apt-file search acmart-custom.cls` names the `texlive-*` package to
install. A copy in your personal TeX tree (`TEXMFHOME`, such as `~/Library/texmf` or
`~/texmf`) or in `TEXMFLOCAL` is invisible to Fledge's builds, as it would be to the
receiving service: put the file into the project instead.

(a-missing-font)=
### A missing font

`Font tcrm1000 at 600 not found` means TeX has only a METAFONT source for the font, and
Fledge never generates bitmap fonts. For names starting with `ec`, `tc` or `la` (the EC and
text-companion fonts that T1 encoding and list bullets use), install `cm-super`
(`sudo tlmgr install cm-super`, or `sudo apt install cm-super`), or load outline fonts with
`\usepackage{lmodern}`. `fledge doctor` builds a list item, so it finds this before your
first paper does.

`The font "Fira Code" cannot be found` from fontspec means XeLaTeX or LuaLaTeX could not see
the font. Builds see the project, the TeX distribution and the system font folders
(`/System/Library/Fonts` and `/Library/Fonts` on macOS, `/usr/share/fonts` on Linux), not
fonts installed only for your account. Copy the font files into the project and load them
by file name, for example `\setmainfont{FiraCode-Regular.ttf}[Path=fonts/]`, if the font's
license allows. `BLD108` warns about a font that the build found in the system folders:
the archive rebuilds on your computer but not on one without that font.

### The wrong engine

`The fontspec package requires either XeTeX or LuaTeX` means pdfLaTeX built a document
written for XeLaTeX or LuaLaTeX. Fledge follows a `% !TEX program = xelatex` comment in the
first lines of the main file, as most editors do, or `--engine` and the
[engine setting](configuration.md#choose-the-tex-engine). `TEX014` reports a package the
chosen engine cannot run, such as fontspec under pdfLaTeX, before any build, so
`fledge inspect` finds it too.

```{note}
New after Fledge 0.4.0: `TEX014`. [Install the development version](installation.md#install-development-version)
to use it before the next release.
```

Other packages are bound to one engine as well: bidi,
xepersian and xeCJK need XeLaTeX, luatexja and luacode need LuaLaTeX, and ctex needs
an engine for which the computer has one of its font sets. When a build fails on one
of them, `BLD009` names the engine and how to choose it. `BLD106` records which engine built the document and why. A project `latexmkrc` is never executed; `BLD107` says what it
would have changed.

### Shell escape, SVG and EPS figures

minted, the svg package, TikZ externalization and similar packages run external programs,
which Fledge's builds cannot. For minted, build once locally with `-shell-escape`, using
the TeX Live release of the receiving service, and keep the `_minted` folder in the project;
Fledge then uses the cached highlighting. Convert SVG figures to PDF yourself
(`rsvg-convert -f pdf -o figure.pdf figure.svg`) and EPS figures with
`epstopdf figure.eps`, then include the PDF files. An EPS or PS figure without its
converted PDF blocks preparation (`TEX011`): older TeX Live releases would print
the file name in place of the figure without an error, and arXiv converts no
figures either.

### A tool refused because it lives in your home folder

On Linux, Bubblewrap runs only tools installed under the system prefixes (`/usr`, `/bin`,
`/lib`): a TeX Live or `tex-fmt` installed in your home folder is refused with "Linux tool
executables must be installed under the supported system prefixes". Install them system-wide,
for example TeX Live under `/usr/local/texlive`, which is under `/usr`.

(diagnostic-log)=
## Diagnostic log

`--debug`, or `FLEDGE_DEBUG=1` in the environment, makes any command print log lines
to stderr while it runs. The option is hidden from `--help` because it is meant for
investigating a problem or reporting one; it also prints the traceback of an internal
error. Standard output is unchanged, so `--output-format json` still prints only the
report and can be piped while you watch stderr.

```text
+0.412s runtime: tool start: pdflatex -halt-on-error +1 more argument
+3.870s runtime: tool end: pdflatex -halt-on-error +1 more argument (exit 0, 3.45 s)
+0.415s scheduler: task bibliography checks: blocked by failed source checks
```

Each line shows the time since the process started, the module that wrote it and a
message. The log covers:

- every tool command: the tool, the names of its options (no values and no paths),
  its exit status and how long it ran. A limit (time, output or resources) that
  stopped the tool is marked `[info]`;
- online requests: the host, method, status and duration, and the outcome of a fetch.
  URLs, query strings and the contact address are never logged;
- scheduled tasks: when each started and ended, how long it waited for resources and
  which failed prerequisite blocked it;
- PDF measurements that ran a tool or reused an earlier output;
- which settings file was discovered (its name, not its directory) and whether the name
  is a legacy `latex-prep` one;
- when the shared source analysis was built or reused.

Lines show this machine's home directory as `~` and its temporary directory as
`<tmp>`; credential-shaped text and terminal control characters are removed, and the
traceback that `--debug` prints for a defect gets the same treatment. Still, read the
log before sharing it. Without the option Fledge prints no log
lines at all.

(getting-help)=
## Getting help

Search the [issues on GitHub](https://github.com/NicolasSchuler/fledge/issues) first;
your problem may already have an answer. To report one, open a
[new issue](https://github.com/NicolasSchuler/fledge/issues/new/choose) and fill in
the bug report form: the output of `fledge --version`, your operating system, the
exact command, and what happened compared with what you expected.

To attach the results of a run, repeat the command with `--diagnostics`:

```sh
fledge check paper --diagnostics fledge-diagnostics.zip
```

The ZIP holds the redacted JSON and HTML reports, the list of stages and the
diffs of proposed edits. It holds no source files and no PDF, and it is not a
submission. The reports still name your files, quote parts of your sources and
list your settings, including any `identity_terms`, so read the ZIP before you
attach it.

For a wait, a skipped check or a tool failure, add the
[diagnostic log](#diagnostic-log) of a rerun with `--debug`. Fledge sends nothing
automatically.

Next: [frequently asked questions](faq.md).
