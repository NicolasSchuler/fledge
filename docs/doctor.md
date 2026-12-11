# Check your setup

`fledge doctor` tests whether Fledge can build and read a PDF on your computer,
before you check a paper. It finds missing tools and a sandbox that cannot start.
It does not compile or change your paper, install tools or use the network.

## Run it

```sh
fledge doctor
```

It takes about half a minute. When everything works, the report looks like this.
`…` stands for the version line that each tool printed, which differs from
computer to computer:

% Begin generated sample: doctor-passed

```text
╭──────────────────────────────────────────────────────────────────────────╮
│ Passed — setup diagnostics with a built-in fixture                       │
│ 0 errors, 0 warnings, 0 inconclusive, 0 not applicable, 5 passed results │
╰──────────────────────────────────────────────────────────────────────────╯
Settings: defaults (no settings file)

doctor.sandbox  Restricted execution  [INFO / passed]
  Restricted execution started successfully.

doctor.fixture_passed  Setup fixture passed  [INFO / passed]
  Where: pdflatex: PDF pipeline
  Built-in setup fixture: pdflatex: PDF pipeline passed.

doctor.fixture_passed  Setup fixture passed  [INFO / passed]
  Where: pdflatex: biber bibliography
  Built-in setup fixture: pdflatex: biber bibliography passed.

doctor.fixture_passed  Setup fixture passed  [INFO / passed]
  Where: pdflatex: bibtex bibliography
  Built-in setup fixture: pdflatex: bibtex bibliography passed.

doctor.fixture_passed  Setup fixture passed  [INFO / passed]
  Where: pdflatex: compilation
  Built-in setup fixture: pdflatex: compilation passed.

Passed: no problems found within this command's scope.

Tools
  Tool         Version
  biber        … (optional)
  bibtex       … (optional)
  latexmk      …
  pdfdetach    …
  pdffonts     …
  pdfimages    …
  pdfinfo      …
  pdflatex     …
  pdftoppm     …
  pdftotext    …

Next: fledge inspect PATH, where PATH is your paper's folder or ZIP
```

% End generated sample

The `Next:` line suggests `fledge inspect` on your paper.

```{note}
New after Fledge 0.4.0: the `Next:` line after a pass. [Install the development version](installation.md#install-development-version)
to see it before the next release.
```

To test another engine, or the settings of a project:

```sh
fledge doctor --engine xelatex
fledge doctor path/to/paper
fledge doctor path/to/paper --config path/to/settings.toml --json
```

Without INPUT, a project folder or ZIP, the doctor uses the defaults and does not
look for settings in the current folder; an explicit `--config` still applies.
With INPUT, it finds nearby settings as the other commands do. `--isolated` turns
that search off and cannot be combined with `--config`.

`--quiet` hides the progress lines and keeps the final report. `--json` prints the
JSON report.

## What it tests

The doctor compiles a tiny built-in document through the same sandbox as
`prepare`, then reads the PDF, extracts its text and renders it. The core tools
are `latexmk`, the selected engine and Poppler's `pdfinfo`, `pdftotext`,
`pdftoppm`, `pdffonts`, `pdfdetach` and `pdfimages`. XeLaTeX also needs
`xdvipdfmx`.

A project selects settings, not source files to test. When several documents
select different engines, each engine is tested; `--engine` tests only the one it
names.

The doctor does not read the main file, so a `% !TEX program` comment there does
not choose its engine: with the default `engine = "auto"` it tests pdfLaTeX, and
`fledge doctor --engine xelatex` tests the engine such a comment names.

Page limits, required metadata and other acceptance rules from your settings do
not apply to the built-in document. If formatting is enabled, the built-in source
is formatted with `tex-fmt`.

With the default automatic bibliography strategy, the doctor also compiles a tiny
cited document through BibTeX and another through biblatex and Biber, each when
its tool is installed. Choosing BibTeX or Biber explicitly makes that tool
required, and the built-in document then cites a reference through it.

The Biber test takes longest, often 15 to 35 seconds on macOS, where Biber first
needs a prepared copy (see [Biber on macOS](workflow-reference.md#biber-on-macos)).

Optional tools are probed only when a check or source change that uses them is
enabled. The [optional tools](workflow-reference.md#optional-tools) table lists
each tool, its checks and whether the doctor probes it. A probe confirms that a
tool is installed and its version; it does not run the measurement or prove that
it supports your PDF.

For the Java tools (`verapdf`, `languagetool`), the doctor finds the real OpenJDK
runtime, not macOS's `/usr/bin/java` stub.

The JSON report tells apart a tool found on `PATH`, a version confirmed inside the
sandbox and a tool that the built-in document used. A program that is present may
still lack its resources, or the sandbox may fail to start. Your configured time,
memory and temporary-space limits apply, and cancelling stops the programs the
doctor started.

A pass covers the built-in document and the named engines. It does not show that
your own classes, fonts, bibliography packages or paper will build;
`fledge check path/to/paper` tests those.

## If it fails

A missing required tool fails the doctor with exit code 4. A missing optional tool
is a warning. So is a missing or failing bibliography tool under the automatic
strategy, because papers that do not use it do not need it. Each finding names
the package that provides the tool and how to install it.

A sandbox that cannot start is a problem with the setup, not with a document, and
Fledge never falls back to running without it. On Ubuntu 24.04, see
[Linux](installation.md#linux) for the AppArmor setting that can cause this.

The built-in document contains a bullet list, whose bullet comes from the
text-companion font. Without `cm-super`, which provides that font in Type 1 form,
the doctor fails with "Font tcrm1000 at 600 not found" here rather than on your
first paper (see [a missing font](troubleshooting.md#a-missing-font)).

The normal [exit codes](reports.md#exit-codes) apply: `0` passed, `1` passed with
warnings, `4` a failed diagnostic (a missing or unusable required tool, a sandbox
that cannot start, a failing built-in document, a time or resource limit) or an
invalid request, `70` an internal error and `130` cancelled. The doctor never ends
with `3`, which means that a paper needs a fix, because it does not examine one.

Next: [try Fledge on a sample paper](examples.md), or go straight to
[your first submission](quickstart.md).
