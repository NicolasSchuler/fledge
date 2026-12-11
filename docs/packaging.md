# Choose what goes into the ZIP

`fledge prepare` ships only the files your paper's build uses. This page explains
what that means, how to add a file the build never reads, what happens to
generated files such as the `.bbl`, and how to ship a paper and its supplement as
separate ZIPs.

## What ships

Fledge builds your project and records every file TeX read: the build trace, from
the TeX recorder and the `latexmk` database. Those files, and the files the
sources name literally, are what `prepare` ships. Unrelated drafts, images and data
stay out of the ZIP.

A cleanup also removes leftovers from the copy: operating-system and
version-control metadata, editor backups and rebuildable files such as `.aux`,
`.log`, `.out`, `.nav`, `.snm`, `.vrb`, `.xdv`, `.run.xml`, `.idx`, `.glo` and
`_minted*` folders. It never removes a generated file that TeX reads back.
`--no-cleanup` skips this cleanup only; it does not bring back unrelated files.

The terminal summary counts the files, renames and compressed size. To list every
file and why it ships or stays out, add `--show-files`:

```sh
fledge prepare paper --output submission --show-files
```

(ship-extra-files)=
## Ship a file the build never reads

List the file under `[package] include`:

```toml
[package]
include = ["extras/cover-letter.txt", "data/results.csv"]
```

Entries are exact paths relative to the project, or to a document's source folder
when you [ship several documents](#ship-several-documents). Globs are not allowed.
Write each path as it is in your project, also with `--layout flat`, which renames
these files like all others. A listed file that is missing or unsafe stops the
preparation.

`include` ships files whatever the check selection, but checks nothing. To also
check that a file is there and has the right kind, list it under
`required_deliverables` (`PKG104`) with the kind `file`, `text`, `pdf` or `zip`:

```toml
[submission_checks]
required_deliverables = { "extras/cover-letter.txt" = "text", "data/results.csv" = "file" }
```

This checks presence and file type, not content. Files listed there, and the
project files of `template_references` (`PKG107`), ship as well, but
`[package] include` is the recommended way to ship extras.

(ship-generated-files)=
## Generated files such as the `.bbl`

Some files are written by a tool during the build and read back by TeX on a later
pass:

| File | Holds | Written by |
| --- | --- | --- |
| `<main>.bbl` | The bibliography | BibTeX or Biber |
| `.ind` | The index | makeindex |
| `.gls`, `.acr`, `.sls` | The glossary, acronym and symbol lists | makeglossaries |
| `.nls` | The nomenclature | makeindex with nomencl's style, or makeglossaries |

A venue that does not run the tool needs the file beside the main file. Three
settings under `[submission_checks]` say what your venue runs itself:

| Setting | Default | Meaning |
| --- | --- | --- |
| `venue_runs_bibliography_tools` | `true` | The venue runs BibTeX or Biber. With `false`, `prepare` ships the generated `.bbl`, and a missing one warns (`TEX009`) |
| `venue_runs_index_tools` | `true` | The venue runs makeindex and makeglossaries. With `false`, a missing index, glossary or nomenclature file warns (`TEX012`) |
| `venue_engines` | `[]` (any) | The engines the venue compiles with; a build with another engine warns (`TEX013`) |

(ship-the-bbl)=
### Should you ship the `.bbl`?

Only if your venue does not run BibTeX or Biber. Most do, arXiv among them, when no
`.bbl` is uploaded. An uploaded `.bbl` takes precedence over that run, so a stale
one would replace your bibliography. So by default `prepare` ships your `.bib`
files and no `.bbl`, and a missing `.bbl` is only a note (`TEX009`) that
`--show-passed` lists. To ship it:

```toml
[submission_checks]
venue_runs_bibliography_tools = false
check_bbl_coverage = true
```

`prepare` then ships the `.bbl` its verified build generated. `check_bbl_coverage`
(`BIB109`) checks that it contains every cited key, and for biblatex,
`biblatex_bbl_format_version` (`BIB110`) checks its format version. With BibTeX,
[`inline_bibliography`](preparation-options.md#inline-the-bibliography-or-merge-input-files)
(`TEX203`) can copy the bibliography into the main file instead.

Three cases differ:

- A supplied `.bbl` that the build regenerated is left out unless the setting asks
  for it; `--show-files` says why.
- A file listed in `[package] include` ships as you supplied it, not as the build
  generated it.
- A `.bbl` that the build reads without regenerating it, because the project has
  no `.bib` file, is an ordinary input and always ships.

### Index, glossary and nomenclature files

`prepare` always ships the ones its verified build generated, because arXiv runs
neither makeindex nor makeglossaries; a venue that runs them only regenerates
them. The `arxiv` preset sets `venue_runs_index_tools = false`, so a missing file
warns. It also sets `venue_engines = ["pdflatex", "xelatex"]`, because arXiv does
not run LuaLaTeX.

A list that the document prints but no tool wrote, such as a nomenclature whose
makeindex step did not run, is missing from the PDF too (`TEX012`). EPS and PS
figures stop the preparation unless their converted PDF ships (`TEX011`), because
no engine converts them in the sandbox.

### How Fledge proves the files suffice

The archive rebuild runs without the tools that wrote the shipped files: neither
BibTeX nor Biber runs, and makeindex is replaced by a command that writes nothing.
The rebuilt PDF must still match, so the shipped files are enough. Cleanup never
removes them, and `--layout flat` keeps their names. In the JSON report, the
`package.dependencies` finding lists them under `details.generated_files`.

(ship-several-documents)=
## Ship a paper and its supplement separately

To verify and ship several documents as separate ZIPs, list them under
`workflow.documents` instead of setting `main`; the two cannot be combined:

```toml
[[workflow.documents]]
name = "paper"
source_directory = "paper"
main = "main.tex"
include = ["*.tex", "sections/*.tex", "*.bib", "figures/*.pdf"]

[[workflow.documents]]
name = "supplement"
source_directory = "supplement"
main = "supplement.tex"
engine = "lualatex"
```

Each document gets its own copy, baseline build, ZIP and archive rebuild, and its
own output folder beside a combined report:

```text
output/
  paper/{sources/,submission.zip,manuscript.pdf,report.json}
  supplement/{sources/,submission.zip,manuscript.pdf,report.json}
  report.json
```

`include` patterns narrow down which files of the source folder a document may
use. They are case-sensitive globs relative to `source_directory`. Each must match
a file, and together they must match `main`. They do not force a file into the
ZIP; the build still decides. Without `include`, every file in the source folder is
a candidate. To ship an extra file, list it in `[package] include`, relative to the
document's source folder.

Nothing is written until every document passes: a failed supplement blocks the
paper too, and the report keeps the findings of both. The exit code is 3 when a
document needs a fix, and 4 when Fledge could not check one. A file with
`\documentclass` that is not listed is not verified.

The documents share the same CPU, memory and build limits, and build one at a time
unless you raise `build_jobs`. A document's `reference_pdf` path resolves from the
settings file's folder.

## How Fledge selects the files

Preparation first selects the inputs that your requested changes need, keeping a
`.bbl` selected for bibliography inlining. After the changes, it selects the final
set again before it writes the ZIP, so `--layout flat` applies to the reduced
project.

A missing or incomplete build trace stops the preparation. When the trace is
complete but the literal source graph is not, the recorded inputs decide, and a
`package.dependencies` warning says so. Flat layout and source changes still need a
complete graph.

If input selection fails, the source, bibliography and manuscript checks still run
on the full project. A task skipped only because an earlier step failed appears as
an info `execution.task` note, not as an error.

The selection follows what the build used; it does not prove that the ZIP is as
small as possible. The ZIP must still rebuild and pass the comparisons. Filename,
type and deliverable policies run after selection and flattening, and again on the
files extracted from the ZIP. Give required deliverables as source paths;
flattening renames them.

Next: [change the submitted copy](preparation-options.md).
