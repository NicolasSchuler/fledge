# Commands

This page shows what `--help` prints for every Fledge command in the version these
pages describe. To see the help of the version you installed, run `fledge --help` or
`fledge COMMAND --help`. INPUT is the paper's folder or ZIP. Each section names the
guide that shows the command at work.

(command-fledge)=
## `fledge`

Show the version, the list of commands and the inspect, check and prepare loop.
Guide: [](workflow.md#what-each-command-covers).

```{literalinclude} ../tests/golden/help/fledge.txt
:language: text
```

(command-inspect)=
## `fledge inspect`

Check the sources and the bibliography in seconds, without TeX.
Guide: [](quickstart.md).

```{literalinclude} ../tests/golden/help/inspect.txt
:language: text
```

(command-check)=
## `fledge check`

Build the PDF in a sandbox and check the sources and the PDF, without writing a ZIP.
Guide: [](reports.md).

```{literalinclude} ../tests/golden/help/check.txt
:language: text
```

(command-prepare)=
## `fledge prepare`

Write the submission ZIP and prove that it rebuilds the same PDF.
Guide: [](quickstart.md).

```{literalinclude} ../tests/golden/help/prepare.txt
:language: text
```

(command-bib)=
## `fledge bib`

The group of bibliography commands, which holds only `fledge bib check`.
Guide: [](configuration.md#select-online-evidence-deliberately).

```{literalinclude} ../tests/golden/help/bib.txt
:language: text
```

(command-bib-check)=
## `fledge bib check`

Check only the bibliography, offline unless you allow the DOI and URL lookups you
configured. Guide: [](configuration.md#select-online-evidence-deliberately).

```{literalinclude} ../tests/golden/help/bib-check.txt
:language: text
```

(command-pdf)=
## `fledge pdf`

The group of commands that read a PDF without its project, which holds only
`fledge pdf check`. Guide: [](reports.md#visual-pdf-differences).

```{literalinclude} ../tests/golden/help/pdf.txt
:language: text
```

(command-pdf-check)=
## `fledge pdf check`

Check an existing PDF, such as its page count, or compare it page by page with
another PDF. Guide: [](reports.md#visual-pdf-differences).

```{literalinclude} ../tests/golden/help/pdf-check.txt
:language: text
```

(command-fmt)=
## `fledge fmt`

Show what tex-fmt would change in your sources, without changing any file.
Guide: [](preparation-options.md).

```{literalinclude} ../tests/golden/help/fmt.txt
:language: text
```

(command-submission-text)=
## `fledge submission-text`

Print the title, abstract and keywords as plain text to paste into a submission form.
Guide: [](submission-text.md).

```{literalinclude} ../tests/golden/help/submission-text.txt
:language: text
```

(command-twin)=
## `fledge twin`

The group of prose-twin commands: `fledge twin export`, `fledge twin sync` and
`fledge twin status`. Guide: [](prose-checks.md#prose-twin).

```{literalinclude} ../tests/golden/help/twin.txt
:language: text
```

(command-twin-export)=
## `fledge twin export`

Export a clean `.txt` or `.md` prose twin alongside a hidden sidecar manifest so you
can edit in external writing tools. Guide: [](prose-checks.md#prose-twin).

```{literalinclude} ../tests/golden/help/twin-export.txt
:language: text
```

(command-twin-sync)=
## `fledge twin sync`

Reconcile an edited `.txt`, `.md` or `.docx` prose twin back into verified LaTeX diffs
or atomic updates. Guide: [](prose-checks.md#prose-twin).

```{literalinclude} ../tests/golden/help/twin-sync.txt
:language: text
```

(command-twin-status)=
## `fledge twin status`

Show source file freshness and pending edits in the active prose twin.
Guide: [](prose-checks.md#prose-twin).

```{literalinclude} ../tests/golden/help/twin-status.txt
:language: text
```

(command-rules)=
## `fledge rules`

List the checks with their codes and titles, and whether each runs by default.
Guide: [](checks.md).

```{literalinclude} ../tests/golden/help/rules.txt
:language: text
```

(command-rule)=
## `fledge rule`

Explain one check by its code: what it looks at, its limits and how to fix a finding.
Guide: [](checks.md).

```{literalinclude} ../tests/golden/help/rule.txt
:language: text
```

(command-doctor)=
## `fledge doctor`

Test that TeX and the PDF tools work, with a tiny built-in document.
Guide: [](doctor.md).

```{literalinclude} ../tests/golden/help/doctor.txt
:language: text
```

(command-init)=
## `fledge init`

Write a starter `fledge.toml` settings file, optionally from a preset.
Guide: [](configuration.md#start-from-a-preset).

```{literalinclude} ../tests/golden/help/init.txt
:language: text
```

(command-lsp)=
## `fledge lsp`

Start the language server that shows findings in your editor while you write.
Guide: [](editor-integration.md).

```{literalinclude} ../tests/golden/help/lsp.txt
:language: text
```
