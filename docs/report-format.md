# Report formats

Besides the terminal summary, every command that checks a paper can write its
report in the forms below. This page describes each one and what a script can
rely on. [Read the report](reports.md) explains the terminal summary.

| Format | Option | Suits |
| --- | --- | --- |
| Compact | `--output-format compact` | Pasting into an AI agent: one line per finding |
| JSON | `--json`, or `--json-report FILE` to save it | Scripts |
| HTML | `--html-report FILE`, or `--output-format html` | Sharing a report and seeing PDF differences |
| CI | `--output-format ci` | Annotations in a GitHub Actions job |
| Diagnostics | `--diagnostics FILE` | A ZIP to attach when you [ask for help](troubleshooting.md#getting-help) |

`--output-format` and `--json` replace the terminal summary on stdout.
`--json-report`, `--html-report` and `--diagnostics` save a file beside it, also
for a blocked run. A successful `prepare` always saves `report.json` in its
output folder.

```sh
fledge check paper --output-format compact --quiet
fledge check paper --json-report report.json --html-report report.html
```

## What every format shares

- Errors come first, then inconclusive results and warnings. Each finding shows
  its code, title, location, what was observed and the next step.
- Passed results and scope notes are counted. Terminal, compact and CI output
  list them only with `--show-passed`; JSON and HTML always list them.
- Every format except JSON adds an `Evidence:` excerpt: the first three recorded
  items and a count of the rest. It is left out when it only repeats the message
  or the location.
- Every format except JSON shows a finding repeated in several stages once,
  summarizes the checks that did not run after a failed step, and writes the
  statuses `skipped` and `not_applicable` as *not checked* and *not applicable*.
  JSON keeps every copy and the raw values.
- A terminal report with more than 20 changes summarizes them by kind unless you
  add `--diff`. Compact output always summarizes them; JSON lists every change.
- Progress goes to stderr, and `--quiet` turns it off.

## Compact output

Compact output writes one plain line per finding: no table, no colors and no
line wrapping, and a line break inside a message is escaped. The first line
holds the outcome, the counts and the scope; a `document:` and a `settings:`
line follow. On the demo paper of the [home page](index.md):

```sh
fledge inspect paper --output-format compact
```

% Begin generated sample: inspect-compact

```text
blocked | 2 errors, 1 warning, 0 inconclusive, 3 not applicable, 2 passed results | scope: source and bibliography checks; compilation and PDF checks not run
document: main.tex
settings: defaults (no settings file)
TEX005 error/failed sections/results.tex:4 | Missing source dependencies: \includegraphics names 'figures/speed', but the project has no such file. Fledge looked for figures/speed.pdf, figures/speed.png, figures/speed.jpg, figures/speed.mps, figures/speed.jpeg (+11 more). | next: Add the file to the project or correct the name in \includegraphics.
BIB101 error/failed sections/results.tex:2 [bibliography coverage and fields] | Source citation coverage: Citation key 'missing2025' has no entry in refs.bib. | next: Correct the citation key, or add an entry with this key to the bibliography file.
TEX001 warning/failed sections/results.tex:7 | Unfinished text markers: Possible unfinished editing or placeholder text: 'TODO'. | next: Finish or remove the marked draft text after reviewing its context.
verdict: Blocked: 2 problems to fix. Start with TEX005 (Missing source dependencies) at sections/results.tex:4.
```

% End generated sample

A result that follows from another comes right after it and carries
`| caused by: CODE file:line |`. Checks that did not run, after a failed step or
because the run was cancelled, are on lines that start with `not run:`.
Suggestions follow a `suggestions:` line, and the last line starts with
`verdict:`.

## HTML report

`--html-report FILE` saves a self-contained page that opens offline. It holds
source diffs, file inventories, diagrams of the regions a check measured and,
when a PDF comparison finds differences, the affected pages before and after.
[Visual PDF differences](reports.md#visual-pdf-differences) explains those pages
and their limits. `--output-format html` writes the same page to stdout.

The header shows the counts and the verdict. A result that follows from another
is indented and names its cause. The page follows the light or dark setting of
the reader's browser, prints cleanly, and its title names the command and the
document. Text from the paper is escaped, so it cannot add markup to the page.

## CI annotations

`--output-format ci` writes one GitHub Actions annotation per finding, titled
with the code and the title, such as `title=TEX005 Missing source dependencies`.
A result that follows from another, a suggestion and a passed result are notices,
so the errors and warnings that need a decision stand out. A final notice carries
the verdict.

GitHub resolves an annotation's file from the repository root. When the paper is
a folder of the repository, such as `paper`, its files are named `paper/main.tex`:
relative to `GITHUB_WORKSPACE` in a GitHub Actions job, and to the current folder
elsewhere. Files inside a ZIP input keep their paths.
[Check your paper in CI](continuous-integration.md) sets up such a job.

## The JSON report

`--json` prints the report as JSON and nothing else on stdout. `--json-report
FILE`, also spelled `--report`, saves the same JSON for any run, including a
blocked one. This excerpt is from a blocked `prepare` whose citation key
`knuth1948` is misspelled, with most findings, settings and tool details removed:

```json
{
  "schema_version": 3,
  "command": "prepare",
  "outcome": "blocked",
  "scope": "selected source, bibliography, privacy, isolated build and PDF checks",
  "main": "main.tex",
  "findings": [
    {
      "rule": "bibliography.citation_coverage",
      "message": "Citation key 'knuth1948' has no entry in references/library.bib.",
      "severity": "error",
      "status": "failed",
      "path": "sections/results.tex",
      "line": 5,
      "evidence_kind": "derived",
      "incomplete": false,
      "details": {
        "key": "knuth1948",
        "document": "main.tex",
        "resources": [
          "references/library.bib"
        ],
        "uncertainty": [],
        "stage": "bibliography coverage and fields"
      },
      "code": "BIB101",
      "next_step": "Correct the citation key, or add an entry with this key to the bibliography file."
    }
  ],
  "changes": [],
  "artifacts": {},
  "execution": {
    "config_path": null,
    "preset": null,
    "check_selection": {
      "select": [
        "ALL"
      ],
      "ignore": [],
      "advisory": []
    },
    "not_checked": [
      {
        "area": "page_limit",
        "label": "page limit",
        "codes": [
          "PDF001"
        ],
        "settings": [
          "max_pages"
        ]
      }
    ]
  }
}
```

| Field | What it holds |
| --- | --- |
| `schema_version` | The report format version, currently `3` |
| `command`, `outcome`, `scope` | The command, the result and what it covers; the outcome decides the [exit code](reports.md#exit-codes) |
| `findings` | Every result, including passed ones and scope notes |
| `changes` | Proposed or applied edits, with diffs |
| `settings` | The effective settings after preset, file and command line, under their [current names](upgrade.md#upgrade-renamed-settings) |
| `tools` | Versions and paths of the tools used |
| `stages` | Each build and verification step with its status and elapsed seconds |
| `artifacts` | Paths of the written output; empty when blocked |
| `package_contents` | Per-document inventory, verification status, selection reasons and measured file and ZIP sizes |
| `execution` | Configuration file, preset, check selection, opt-in checks that did not run (`not_checked`), suggestions that source comments silenced (`silenced_suggestions`), resource use and timing |

Every other path in a report, such as the settings file, a reference PDF or a tool
location, shows your home folder as `~` and the system temporary folder as
`<tmp>`, so you can share a report without revealing a user name. Paths inside the
project stay relative, and `artifacts` keeps the real location of the files Fledge
wrote.

### Fields of a finding

| Field | What it holds |
| --- | --- |
| `code` | The check code, or `null` for an operational result such as `build.failed`, which describes the run or the tools rather than the paper; such results cannot be selected or ignored |
| `rule` | A descriptive name, always set |
| `severity`, `status` | How serious the result is and what the check concluded; the [glossary](glossary.md) defines both |
| `evidence_kind` | How directly the evidence supports the result: `direct`, `derived` or `heuristic` |
| `incomplete` | `true` when the evidence was partial, unavailable or bounded, such as an unreadable file, an unmeasured page or a capped list of matches |
| `next_step` | The suggested action, when one applies |
| `details` | What the check observed; a failed build's finding holds the last 60 lines of the TeX log, at most 8000 characters, in `details.log_tail` |

`incomplete` differs from the *inconclusive* count of the terminal summary, which
counts results that reached no decision: it can also mark a confirmed failure.
Such a failure can be neither accepted nor suppressed.

For example, the rendered text-size check (`PDF202`) counts all violations and
records affected pages and unmeasured pages separately. The displayed examples
can be a shorter list. An archive also needs complete results for page count,
text and rendering comparisons. A missing comparison blocks preparation.

### What stays stable

`schema_version` increases only when a field is removed, renamed or changes
meaning. New fields can appear within a version, so ignore fields you do not
recognize. [Upgrade Fledge](upgrade.md#report-schema-changes) lists what each
version changed.

The {download}`JSON Schema <_static/report.schema.json>` describes the stable
fields: the top-level layout, findings, changes and the allowed commands,
outcomes, severities and statuses. The contents of `settings`, `tools`,
`execution`, `stages`, `package_contents` and finding `details` are descriptive
and may grow.

### JSON of the other commands

`fledge rules --json`, `fledge rule CODE --json` and `fledge submission-text
--json` have their own `schema_version`, currently `1`, with the same rule.
`fledge rules --json` lists the checks under `rules`. Besides its code and texts,
each check has these fields:

| Field | What it holds |
| --- | --- |
| `mandatory` | Check selection never removes its findings |
| `reviewable` | An explicit review decision may suppress or accept it |
| `suggestion` | It is a suggestion |
| `activation` | When it runs: `default` (without settings), `opt-in` (once configured), `suggestion` (only when selected) or `always` (a guard that ignoring its code does not switch off) |
| `enabled_by` | What switches on an opt-in check or a suggestion, such as `"max_pages"`, `"required_fields in [bibliography_checks]"` or `"--select ALL --select STY101"`; empty for the others |
| `commands` | The commands that can run it, such as `["inspect", "check", "prepare"]` |
| `optional_tools` | The optional tools it runs, such as `["qpdf"]` |
| `reference_url` | The page that explains it, if any |
| `documentation_url` | Its entry in the [check catalogue](checks.md) |

## Redaction

The twin commands also redact their terminal, compact and JSON reports. When
using the Python API, call `redacted_copy()` before displaying a twin report or
`to_dict()` for its JSON data. The original report fields and a patch written
with `--patch-out` can contain raw source text.

Every format redacts known credential patterns and credential-bearing URLs,
including in settings, tool lists and diffs. A plain URL user name
(`ssh://git@host`) or a `mailto:` address is not a secret, whereas
`user:password@` and token-like user names are redacted. Short secrets are
replaced only as whole words.

A setting or tool record whose name ends like a credential's (`password`,
`api_key`, `token`) has its value redacted wherever it appears. The keys of a
finding's `details` name what the check observed, so they never mark a value as
a secret: `BIB107` lists the words of a title under `tokens`, and those words stay
visible. The text of the details is still searched for credentials.

Redaction protects a report you hand on, not your sources: it does not remove
credentials from the submitted files, which the opt-in `PRV004` secret scan
looks for. A report still quotes your sources and names your files, so read it
before you share it.

## Grayscale page previews

With `rendered_pdf_artwork.grayscale_preview = true`, Fledge saves each page in
gray as a PNG file, so you can see whether the paper reads without color
(`PDF311`). The files stay outside the submission ZIP, in the new or empty folder
that `--preview-output DIR` names. A `prepare` without that option puts them under
`previews/` in its output folder. The previews and the output are written
together, or not at all.

```sh
fledge check paper --preview-output gray-pages
```

## Check an existing PDF

`fledge pdf check` runs the configured PDF checks on a PDF you already have, such
as the one a venue's system built, without a LaTeX project. `--reference-pdf`
compares it page by page with another PDF, and that comparison must match
exactly.

```sh
fledge pdf check paper.pdf --config settings.toml --output-format compact
fledge pdf check new.pdf --reference-pdf old.pdf --json
```

Settings that need the sources, such as metadata matching against the source and
the font and artwork policies of included figures, are reported as info
*not run* instead of blocking.

Next: [sandbox, limits and external tools](workflow-reference.md).
