# Fix or accept a finding

A {term}`finding` is one result of a check, usually with a file, a line and what
to change there. This page shows how to read one, what to fix first and what to
do when you disagree.

## Read a finding

This finding comes from the demo paper shown on the [home page](index.md):

```{literalinclude} ../tests/golden/hero-inspect.txt
:language: text
:start-at: TEX005
:end-before: BIB101
```

The first line holds the code, the title and `[SEVERITY / status]`. An *error*
blocks the run, a *warning* needs your review but does not block, and a
*suggestion* is optional advice that never changes the result. `Where:` names the
file and line, the next lines say what Fledge saw, and `Next:` says what to do.

## Fix the findings that name a file first

One mistake often causes several findings: a missing figure also makes the build
fail. The report lists such results under the finding that caused them, and its
last line names the finding to start with, preferring one with a file and line.
Fix it, run the command again, and repeat.

## Ask Fledge about a check

```sh
fledge rule TEX005
```

This prints what the check looks for and how to fix what it finds:

% Begin generated sample: rule-tex005

```text
TEX005: Missing source dependencies
Detect absent files named by supported literal source commands. A bare \input,
\bibliography or \includegraphics name that the project lacks, such as glyphtounicode,
IEEEabrv or example-image, is first looked up in the TeX installation; a file found
there is not shipped, and when the installation cannot be asked (no kpsewhich on the
search path) the name is an inconclusive warning. A missing .bib is not needed when the
.bbl named after the main file is shipped beside it, as in an arXiv upload. A missing
file named in a macro definition, option code or conditional of a project class or
package file is an inconclusive warning, because that code may never run.
Runs: always, whenever its stage runs; ignoring its code does not switch it off.
Applies to: inspect, check, prepare, bib check
Reviewable: no
Next: Add the missing file to the project, or correct its name in the source.
Docs: https://nicolasschuler.github.io/fledge/checks.html#tex005
Diagnostic name: source.missing_dependency
```

% End generated sample

```{note}
New after Fledge 0.4.0: the longer description and the `Applies to:`,
`Reviewable:` and `Docs:` lines. [Install the development version](installation.md#install-development-version)
to see them before the next release.
```

Two of its lines matter when you disagree: `Runs:` says whether `--ignore` can
turn the check off, and `Reviewable:` says whether a written decision can accept
it. The [check catalogue](checks.md) has the same text for every code.

## Exit codes 3 and 4

Exit code 3 means the run is blocked: the paper needs a fix. Exit code 4 means
Fledge could not check the paper, for example because a tool is missing, a time
limit stopped the build or a setting is invalid. Then fix the setup, not the
paper; see [tool unavailable](troubleshooting.md#tool-unavailable).
The report guide lists [every exit code](reports.md#exit-codes).

## When you disagree

Choose the narrowest way that fits.

### Silence one suggestion

Put a TeX comment with the code at the end of the suggestion's line, or alone on
the line before it:

```latex
Birds say "tweet" often. % fledge: ignore STY304
```

This works for suggestions only. Decisions about warnings and errors go into the
settings file, `fledge.toml`.

### Turn a check off

Pass `--ignore` for one run, or list the code in the settings file:

```sh
fledge inspect paper --ignore TEX001
```

```toml
[checks]
ignore = ["TEX001"]
```

A check whose `Runs:` line says *always* stays on.

### Mark a warning as reviewed

A suppression records why a warning at one place is fine:

```toml
[[reporting.suppressions]]
code = "TEX001"
path = "sections/results.tex"
line_start = 7
reason = "The ablation table follows in the camera-ready version."
```

The warning stays in the report with your reason beside it, and the run still
ends with exit code 1. A suppression cannot waive an error.

### Report a check as a warning

```{note}
New after Fledge 0.4.0: `[checks] advisory`. [Install the development version](installation.md#install-development-version)
to use it before the next release.
```

A check that you switch on, such as `require_float_labels`, blocks the run when
it fails. List its code under `advisory`, and it is reported as a warning
instead:

```toml
[checks]
advisory = ["MAN012"]

[manuscript_checks]
require_float_labels = true
```

[Configure Fledge](configuration.md#report-a-check-without-letting-it-block)
explains which checks this applies to.

### Allow a small visual difference

Use this when an edit you asked for, such as figure optimization, changes the
rendered pages slightly and `CMP003` fails. Tolerances let a few pixels differ:

```toml
[workflow.comparison]
channel_tolerance = 1
max_changed_pixel_ratio = 0.0001
```

`channel_tolerance` is the difference of a color channel, from 0 to 255, that
still counts as equal, and `max_changed_pixel_ratio` is the share of a page's
pixels that may differ. The report records both with the differences it
measured. Text, page counts and page sizes are separate checks, which tolerances
do not loosen.

Tolerances apply only to the comparison of the edited copy with the
{term}`baseline build`. Repeated baseline builds, a `--reference-pdf` and the
rebuild from the ZIP must match exactly. When no edit changed the copy, that
comparison does not run, and the tolerances do nothing.

To make sure that the paper builds the same way twice, set `baseline_runs = 2`
under `[workflow]`, at most 5; the builds are compared exactly (`CMP101`).

### Accept an error

A failure of a reviewable check, such as an intended visual change that `CMP003`
finds, can be accepted with a written reason:

```toml
[[reporting.accepted_exceptions]]
code = "CMP003"
stage = "baseline versus prepared"
reason = "Reviewed the intended visual change on page 3."
page_start = 3
page_end = 3
```

The failure stays in the report with your reason, and the run ends with exit
code 2. The optional fields narrow the decision: `path` and `line_start` to a
place, `page_start` and `page_end` to pages, `stage` to a step, and `document` to
one of [several documents](packaging.md#ship-several-documents).

Only a check whose `Reviewable:` line says *yes* can be accepted, and a new check
is not eligible automatically. Incomplete evidence, build failures, unsafe edits
and a ZIP that does not rebuild the same PDF can never be accepted. A decision
that matches nothing, or that names a check it cannot apply to, is reported.

Next: [read the report](reports.md).
