# Read the report

Every command ends with a report. Read three things in order: the **outcome**
(did it pass?), the **scope** (what was examined) and then the findings, errors
first. `inspect` covers sources and bibliography only; `prepare` also covers the
build, PDF preservation and the fresh ZIP rebuild.

## Read the terminal summary

```{note}
New after Fledge 0.4.0: the wording of the samples, the `Next:` line after a
passing `inspect`, `check` or `prepare`, and a Not checked line that follows the
run's preset. [Install the development version](installation.md#install-development-version)
to see the summary as described here before the next release.
```

This `prepare` run passed with one warning, a TODO marker. The submission was
written, but the warning needs your decision:

```sh
fledge prepare paper --output submission
```

% Begin generated sample: prepare-warning

```text
╭──────────────────────────────────────────────────────────────────────────────────────╮
│ Passed with warnings — selected preparation checks, visual/text preservation and     │
│ fresh ZIP rebuild                                                                    │
│ 0 errors, 1 warning, 0 inconclusive, 4 not applicable, 25 passed results             │
╰──────────────────────────────────────────────────────────────────────────────────────╯
Document: main.tex
Settings: defaults (no settings file)

TEX001  Unfinished text markers  [WARNING / failed]
  Where: sections/results.tex:6
  Possible unfinished editing or placeholder text: 'TODO'.
  Next: Finish or remove the marked draft text after reviewing its context.

Package contents — main.tex [verified]
  4 included, 0 excluded; uncompressed: 905 B; compressed entries: 623 B
  ZIP: 1.3 KiB; ZIP overhead: 758 B
  Largest compressed entries:
    217 B: main.tex
    183 B: sections/results.tex
    122 B: appendix/results.tex
  Use --show-files for every file and inclusion reason.

Artifacts
  sources: submission/sources
  archive: submission/submission.zip
  pdf: submission/manuscript.pdf
  report: submission/report.json

Not checked (needs your settings): anonymity, page limit, ZIP size limit, forbidden
packages, strict font embedding, image resolution and other opt-in checks. Set the ones
you need in fledge.toml (choose a preset with fledge init --list, then start from it
with fledge init --preset NAME); see
https://nicolasschuler.github.io/fledge/configuration.html

Explain a check: fledge rule TEX001

Passed with 1 warning to review. The submission was written.
Next: upload submission/submission.zip to your venue
```

% End generated sample

Read it from top to bottom. The first line says whether the run passed and what
it covered, and the second counts the results. Each finding says where the
problem is and what to do next, and the last line is the verdict.

The counts include every result once. Errors and warnings are checks that
failed, *inconclusive* results reached no decision, whatever their severity, and
scope notes count as not applicable. A finding repeated in several stages is
shown once, with all its stage names in brackets.

The `Settings:` line names the settings file the run used, as a path you can open
from the current folder, and the preset, or says that the defaults applied. Each
finding shows its code and title, `[SEVERITY / status]`, where it is, what was
observed and the next step. Passed results and scope notes are counted but listed
only with `--show-passed`.

The Package contents block summarizes the ZIP, as
[what is in the submission?](#what-is-in-the-submission) explains.

After a passing `inspect`, `check` or `prepare` run, though not after a dry run,
a `Next:` line follows the verdict. `inspect` suggests `fledge check`, `check`
suggests `fledge prepare`, and `prepare` suggests uploading the ZIP it wrote,
named as in the Artifacts list.

The suggested command keeps the input and the options that decided the result:
`--main`, `--config`, `--isolated`, `--preset`, settings given as options such as
`--engine` or `--missing-optional-tools`, `--reference-pdf`, `--select`,
`--ignore`, and `--online` or `--offline`. Report options and `--suggest` are not
repeated.

The **Not checked** line appears only after a run that passed. It lists opt-in
areas that did not run, because they need your settings or because selection
turned them off. Set only the ones your venue or paper needs.

Without a settings file, the line suggests starting from a
[preset](configuration.md#start-from-a-preset): the one the run applied with
`--preset`, or one you choose from `fledge init --list`. With a settings file, it
names that file as the place to set them. Only the terminal summary has this
line; JSON reports list the same areas in `execution.not_checked`.

## Read a blocked report

A blocked report starts with what to fix. One mistake often produces several
findings: a missing figure stops the build, so the build fails, leaves no PDF,
and TeX reports the missing file again. Each such result is listed under the
finding that caused it, so the problems to fix stand out.

`fledge check` on the demo paper of the [home page](index.md) builds it and stops
at its missing figure:

```sh
fledge check paper
```

% Begin generated sample: check-blocked

```text
╭─────────────────────────────────────────────────────────────────────────────────╮
│ Blocked — selected source, bibliography, privacy, isolated build and PDF checks │
│ 6 errors, 1 warning, 4 inconclusive, 6 not applicable, 4 passed results         │
╰─────────────────────────────────────────────────────────────────────────────────╯
Document: main.tex
Settings: defaults (no settings file)

TEX005  Missing source dependencies  [ERROR / failed]
  Where: sections/results.tex:4
  \includegraphics names 'figures/speed', but the project has no such file. Fledge
  looked for figures/speed.pdf, figures/speed.png, figures/speed.jpg, figures/speed.mps,
  figures/speed.jpeg (+11 more).
  Next: Add the file to the project or correct the name in \includegraphics.
  Follow-on results, which usually clear once this is fixed:
    BLD009  TeX errors in build log  [ERROR / failed]
      sections/results.tex:4 [baseline]: ./sections/results.tex:4: LaTeX Error: File
      `figures/speed' not found.
    build.failed  Build failed  [ERROR / failed]
      main.tex [baseline]: Build tool exited with status 12.
    build.missing_pdf  No PDF produced  [ERROR / failed]
      main.tex [baseline]: No complete new PDF was produced.
    BLD009  TeX errors in build log  [ERROR / failed]
      sections/results.tex:4 [baseline]: ./sections/results.tex:4:  ==> Fatal error
      occurred, no output PDF file produced!
    build.baseline  Baseline build did not succeed  [ERROR / inconclusive]
      project [baseline]: Required baseline build did not succeed
    BLD001  Undefined citations in build log  [WARNING / inconclusive]
      project (reported input line 2; file unresolved) [baseline]: Citation resolution
      was not checked for 'wright1906', 'missing2025': the build stopped on a TeX error
      (BLD009) before the bibliography was resolved.
    BLD002  Undefined references in build log  [WARNING / inconclusive]
      project (reported input line 3; file unresolved) [baseline]: Reference resolution
      was not checked for 'sec:results', 'fig:speed': the build stopped on a TeX error
      (BLD009) before labels were resolved.
    build.submission_dependencies  Build dependency evidence incomplete  [WARNING /
    inconclusive]
      main.tex [baseline]: Build dependency evidence is incomplete for submission
      packaging.

BIB101  Source citation coverage  [ERROR / failed]
  Where: sections/results.tex:2 [bibliography coverage and fields]
  Citation key 'missing2025' has no entry in refs.bib.
  Next: Correct the citation key, or add an entry with this key to the bibliography
  file.

TEX001  Unfinished text markers  [WARNING / failed]
  Where: sections/results.tex:7
  Possible unfinished editing or placeholder text: 'TODO'.
  Next: Finish or remove the marked draft text after reviewing its context.

2 checks did not run because baseline build failed: baseline PDF inspection, baseline
configured PDF checks

Explain a check: fledge rule TEX005

Blocked: 2 problems to fix. Start with TEX005 (Missing source dependencies) at
sections/results.tex:4.
```

% End generated sample

The verdict counts the problems to fix and names the one to start with: the most
urgent, and among equally urgent ones the first that names a file. A citation key
missing in a source file (`BIB101`) is therefore chosen over the build log's
undefined-citation error (`BLD001`), which names only the project. The
`Explain a check` line names the same code.

A result follows from another when it names the same problem at the same file
and line, or when its evidence is incomplete because of a source error it names.
The aftermath of a failed build follows too: the failed build, the missing PDF, a
rebuild stage that did not succeed, TeX's closing "Fatal error occurred" line and
a citation that the stopped build could not resolve.

Within each severity, failed results come before inconclusive ones. Results
without a code, such as `build.failed`, are shown with a title such as *Build
failed*. When a failed step prevents later checks, one line per failed step names
the checks that did not run.

## A request that cannot run

A request that cannot run, such as a missing input, an invalid setting or an
unusable output path, prints two lines on stderr and nothing on stdout:

% Begin generated sample: missing-input

```text
Error: Input does not exist: paper
Hint: Pass the path of the paper's LaTeX source folder or ZIP file; check the spelling and the current directory.
```

% End generated sample

An interrupted run (Ctrl-C) prints one line on stderr, such as `Cancelled during
baseline build; nothing was published.` The JSON report keeps every detail of
both.

## What is in the submission?

Preparation reports summarize included and excluded files, filename changes, ZIP
size and the largest compressed entries. Add `--show-files` to list every entry
and the reason it was selected:

```sh
fledge prepare paper --output submission --show-files
fledge prepare paper --dry-run --show-files
```

Each document has its own inventory, marked with one of these labels:

- `verified`: the inventory of the exact ZIP that was rebuilt, with each entry's
  original and compressed size. ZIP overhead is reported apart from the
  compressed file data.
- `prepared`: the files were assembled, but the final verification has not
  passed.
- `proposed`: a dry run or an initial selection.
- `incomplete`: dependency selection failed.

These labels never turn a blocked run into a written submission. Sizes that were
not measured are shown as such, including excluded archive metadata that was not
imported.

JSON stores these records in `package_contents`, and HTML always includes the full
table. Both name the original source paths, the final paths and the selection
reasons. [Choose what goes into the ZIP](packaging.md) explains the selection.

(exit-codes)=
## Exit codes

| Exit | Outcome | Submission written? | Meaning |
| --- | --- | --- | --- |
| 0 | `passed` | Yes | Everything in the stated scope passed |
| 0 | `planned` | No | A `--dry-run` plan; nothing was verified |
| 1 | `passed_with_advisories` | Yes | Required checks passed; warnings need review |
| 2 | `accepted_exceptions` | Yes | Passed only because of reviewed exceptions in your configuration |
| 3 | `blocked` | No | The paper needs a fix: a required check failed or its evidence is incomplete because of the sources |
| 4 | `error` | No | Fledge could not check: a tool, the sandbox, a time or resource limit, the input, the settings or writing the report failed |
| 64 | none | No | Invalid command-line syntax; no report |
| 70 | `internal_error` | No | A defect in Fledge |
| 130 | `cancelled` | No | Interrupted |

The *Submission written?* column applies to `prepare --output`; `inspect` and
`check` never write a submission. Suggestions never change the exit code.

Exit code 3 always means that the paper needs a fix. Exit code 4 means that
Fledge could not check the paper, because of one of these:

- a missing or unusable tool, such as TeX, Poppler or `tex-fmt`;
- a sandbox that cannot start;
- a tool or job time limit, or a resource limit;
- an input that cannot be read, or that does not say which document to check
  (several or no main files).

A check that stopped on such a problem also ends with 4, as does every failed
`fledge doctor` diagnostic. When the paper needs a fix and Fledge also could not
run some checks, the run is blocked (3) and the report lists both.

An unexpected failure inside Fledge ends with 70 and prints one line on stderr.
The report is still written, with the outcome `internal_error` and an
`execution.internal` finding that records the `error_type` and the innermost
`frames` (`file.py:line in function`, without folders). A crash while printing or
saving the report also exits with 70.

Pass `--debug` or set `FLEDGE_DEBUG=1` to print the full traceback when you report
the defect.

A defect inside one check does not stop the others. The report keeps their
results and adds an `execution.task` finding for the failed check, whose
`details.traceback` lists the innermost frames, and the run exits with 70. A
check that stops because of your input or computer, such as an unreadable file,
records an `execution.task` finding without a traceback and exits with 4.

**Why warnings exit with 1.** A TODO marker or an unused bibliography entry does
not stop the submission, but nobody has looked at it yet. A nonzero code makes
scripts and CI notice instead of shipping silently. Once you have reviewed the
warnings, the submission is ready to use.

**Why accepted exceptions exit with 2.** An accepted exception means a check
failed and your configuration says that is acceptable, with a written reason. A
separate code lets automation tell "clean" from "clean because we decided so".
The original failure stays in the report; see
[accept an error](findings.md#accept-an-error).

**In CI**, treat 0 as success and 3, 4, 64, 70 and 130 as failure. Accept 1 and
surface its annotations (`--output-format ci`), or fail on it if you want zero
warnings. Accept 2 only when the exceptions are committed in the repository's
`fledge.toml`. A 4 points at the runner, such as a missing TeX package or a time
limit, rather than at the paper.

To accept 0, 1 and 2:

```sh
status=0
fledge check paper --output-format ci --quiet || status=$?
[ "$status" -le 2 ] || exit "$status"
```

For automation that needs more than the exit code, read `command` and `outcome`
from the [JSON report](report-format.md#the-json-report).

## Suggestions

A suggestion is optional advice, such as a style convention, that leaves the
decision to you. Suggestions never change the outcome or the exit code. Every
format shows them in a section of their own, after the findings, and counts them
separately; in JSON their `severity` is `suggestion`.

% Begin generated suggestions: run scripts/generate_check_docs.py; do not edit by hand.

| Selector / codes | `--suggest` | What they cover | Needs |
| --- | --- | --- | --- |
| `STY1` (`STY101`–`STY104`) | Yes | Obsolete packages and output driver options; Obsolete commands and environments; Floats placed with \[h\] alone; center environments inside floats | Sources only |
| `STY2` (`STY201`–`STY204`) | Yes | Labels that are never referenced; Reference names printed twice; Equations referenced with \\ref; Author-year citation semantics | Sources only |
| `STY3` (`STY301`–`STY316`) | Yes | Missing tie before references and citations; Sentence spacing after 'et al.'; Number ranges with a hyphen; Straight double quotes; Ellipses typed as three periods; Space before a footnote; Consecutive citation commands; Duplicate consecutive words or citation keys; Font switch declaration used with an argument; Bare math operators and ellipses in math mode; Table typography and scaling hygiene; Float caption placement conventions; Skipped heading hierarchy levels; Long URLs without xurl or breakurl; Editorial polish (label spacing, prose breaks, footnotes, T1 encoding); Sentence spacing after e.g., i.e., cf. or vs. | Sources only |
| `STY401`, `STY404`–`STY406` | Yes | Terms spelled in two ways; Unused acronym definitions and redundant RAS nouns; Mixed full and abbreviated cross-reference prefixes; Malformed Latin abbreviations | Sources only |
| `STY501` | Yes | Tagged PDF with a document language | Sources only |
| `BIB111`–`BIB113` | Yes | Cited preprint; URL that repeats the DOI; Venue spelled several ways | Sources (`inspect`, `check`, `prepare`, or `bib check`) |
| `BLD013`–`BLD015`, `BLD023` | Yes | Removed tokens in PDF strings; Obsolete or deprecated packages and commands; Bibliography tool warnings; Multiple PDFs with page group on one page | A build (`check` or `prepare`) |
| `CHK001` | No (`--select ALL --select CHK001`) | chktex warning | `chktex` installed |

% End generated suggestions.

Suggestions are off by default: `ALL` in the check selection does not switch them
on. Pass `--suggest` on `inspect`, `check`, `prepare` or `bib check` to enable
every built-in suggestion that command can run, except `CHK001`, which requires
`chktex`.

To pick suggestions, select them by code, family or prefix beside `ALL`: in
`[checks] select` of the settings file, or with `--select`, which replaces the
configured selection. `--select ALL --select STY3` adds the typography
suggestions, and `--select ALL --select STY --select BIB11` all style and
bibliography suggestions. An `--ignore` or `[checks] ignore` entry still wins.

`fledge rules STY` lists one family, `fledge rules --json` marks each suggestion
with `"activation": "suggestion"`, and `fledge rule CODE` names the page that
explains it.

To silence one suggestion where it occurs, put a TeX comment
`% fledge: ignore CODE`, with the code the report shows, at the end of its line,
or alone on the line just before it. Separate several codes with commas or
spaces:

```latex
% fledge: ignore CODE
The sentence the suggestion is about.
Another sentence the suggestions are about. % fledge: ignore CODE, OTHERCODE
```

The same comment works in a `.bib` file, in `inspect`, `check`, `prepare` and
`bib check` alike. A bibliography suggestion is reported at the line where its
entry starts, so put the comment on the line before the entry:

```bibtex
% fledge: ignore BIB112
@article{smith2024,
  title = {An example},
  doi = {10.1000/example},
  url = {https://doi.org/10.1000/example}
}
```

A `\%` is text, not a comment. Such comments silence suggestions only. Warnings
and errors decide the outcome, so their exceptions belong in the settings file,
where they carry a reason and are reviewed; see
[when you disagree](findings.md#when-you-disagree).

A silenced suggestion leaves the findings. The terminal and compact reports count
it, and the JSON report lists it under `execution.silenced_suggestions`. The
comments stay in the submitted sources unless you
[remove comments](preparation-options.md#remove-comments).

## Visual PDF differences

Request HTML during the run to keep the PDF pages that differ:

```sh
fledge prepare paper --output submission --html-report review.html
fledge pdf check revised.pdf --reference-pdf original.pdf --html-report review.html
```

The report shows the pages before and after and an expandable difference
overlay, with navigation between affected pages. Text-only differences, added or
removed pages and changed page dimensions are labeled. The original images remain
the reference for reading an overlay. Previews are available in a blocked report
even when no submission ZIP is written.

Capture is limited to eight page pairs and 12 MiB of PNG data across the whole
run. The first affected pages in document and stage order receive that budget.
Omitted, partial and unavailable previews are labeled; their absence does not
change the comparison findings.

HTML adds bounded rendering work and serializes comparisons and document
workflows where needed for stable allocation. Runs without HTML do not capture
these images.

The HTML embeds its images and needs no server or external resources. JSON holds
descriptors in `execution.pdf_previews`, not image bytes, so rendering the JSON
again cannot recover previews. Page images show the paper and are not
credential-redacted; look at the report before you share it.

(the-json-report)=
## Save the report

To keep a run's report, save it as JSON for a script, or as HTML to share or to
read later. Both are written for a blocked run too:

```sh
fledge check paper --json-report report.json --html-report report.html
```

[Report formats](report-format.md) describes the JSON fields, the compact and CI
output and what a report hides before you share it.

## Colors and progress

```{note}
New after Fledge 0.4.0: the colors described here. [Install the development version](installation.md#install-development-version)
to see them before the next release.
```

Colors follow severity: red for errors, yellow for warnings, cyan for information
and green for passes. Every status is also written out, so the report reads the
same without color; set `NO_COLOR` to turn color off. In the summary box only the
outcome is colored. Labels such as `Where:` are cyan, and the file and line of a
finding stay plain.

In a `--diff`, removed lines are red, added lines green and hunk headers cyan. A
progress line on stderr shows the current step, as [progress](workflow.md#progress)
describes; `--quiet` hides it. For scripts, use `--json` or `--output-format
compact`.

Next: [configure Fledge](configuration.md).
