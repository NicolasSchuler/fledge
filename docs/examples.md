# Try Fledge on a sample paper

In this tutorial you write a small paper, check it with Fledge, break it the way
real papers break and fix it again. It takes about five minutes and needs no TeX.
[Install Fledge](installation.md) first, then paste each block into a terminal.

```{note}
New after Fledge 0.4.0: the wording of the output quoted on this page.
[Install the development version](installation.md#install-development-version)
to see the same output before the next release.
```

## Create the sample paper

The first line opens a new, empty temporary folder. The rest writes
`paper/main.tex`, which cites one book, and `paper/references.bib`, which lists
it.

% run
```sh
cd "$(mktemp -d)"
mkdir paper
cat > paper/main.tex <<'TEX'
\documentclass{article}
\title{A small paper}
\author{Example Author}
\date{}
\begin{document}
\maketitle
\begin{abstract}
A minimal project for checking a local source bundle.
\end{abstract}
\section{Introduction}
The source cites a book about TeX~\cite{knuth1984}.
\bibliographystyle{plain}
\bibliography{references}
\end{document}
TEX
cat > paper/references.bib <<'BIB'
@book{knuth1984,
  author = {Donald E. Knuth},
  title = {The {TeXbook}},
  year = {1984},
  publisher = {Addison-Wesley}
}
BIB
```

## Inspect it

```sh
fledge inspect paper
```

```text
╭─────────────────────────────────────────────────────────────────────────────╮
│ Passed — source and bibliography checks; compilation and PDF checks not run │
│ 0 errors, 0 warnings, 0 inconclusive, 3 not applicable, 3 passed results    │
╰─────────────────────────────────────────────────────────────────────────────╯
…
Passed: no problems found within this command's scope.
Next: fledge check paper
```

`inspect` reads the sources and the bibliography without compiling, so it takes
seconds and needs no TeX. The first line gives the outcome and what was examined.
The {term}`not applicable` results are checks that found nothing to
examine, such as a URL check in a bibliography without URLs. They never change
the outcome.

## Break it

Now make two mistakes that real papers have: a misspelled citation key and a
forgotten TODO. This block writes `main.tex` again, with `knuth1948` instead of
`knuth1984` and a new TODO line:

% run
```sh
cat > paper/main.tex <<'TEX'
\documentclass{article}
\title{A small paper}
\author{Example Author}
\date{}
\begin{document}
\maketitle
\begin{abstract}
A minimal project for checking a local source bundle.
\end{abstract}
\section{Introduction}
The source cites a book about TeX~\cite{knuth1948}.
TODO: say why this book matters.
\bibliographystyle{plain}
\bibliography{references}
\end{document}
TEX
```

Inspect it again:

% expect exit 3
```sh
fledge inspect paper
```

```text
╭──────────────────────────────────────────────────────────────────────────────╮
│ Blocked — source and bibliography checks; compilation and PDF checks not run │
│ 1 error, 2 warnings, 0 inconclusive, 3 not applicable, 1 passed result       │
╰──────────────────────────────────────────────────────────────────────────────╯
Document: main.tex
Settings: defaults (no settings file)

BIB101  Source citation coverage  [ERROR / failed]
  Where: main.tex: main.tex:11 [bibliography coverage and fields]
  Citation key 'knuth1948' has no entry in references.bib.
  Next: Correct the citation key, or add an entry with this key to the bibliography
  file.

TEX001  Unfinished text markers  [WARNING / failed]
  Where: main.tex:12
  Possible unfinished editing or placeholder text: 'TODO'.
  Next: Finish or remove the marked draft text after reviewing its context.

BIB102  Apparently uncited bibliography entries  [WARNING / failed]
  Where: references.bib:1 [bibliography coverage and fields]
  1 of 1 bibliography entries is not cited in the paper: knuth1984.
…

Explain a check: fledge rule BIB101

Blocked: 1 problem to fix. Start with BIB101 (Source citation coverage) at main.tex:11.
```

The run is {term}`blocked` and exits with code 3: the paper needs a fix. Each
{term}`finding` names a file and line under `Where:` and a fix under `Next:`.
`BIB101` is an error, so it blocks. `TEX001` is a {term}`warning`: it needs your
review but does not block on its own. `BIB102` comes from the same typo, because
nothing cites `knuth1984` any more.

The last line says where to start: the error with a file and line.

## Look up a check

Every finding starts with a code, and `fledge rule` explains it. The report names
the command for its first problem:

```sh
fledge rule BIB101
```

```text
BIB101: Source citation coverage
…
Runs: by default; [checks] ignore or --ignore turns it off.
…
Next: Correct the citation key, or add an entry with this key to the bibliography file.
Docs: https://nicolasschuler.github.io/fledge/checks.html#bib101
…
```

`Docs:` links the check's entry in the [check catalogue](checks.md).

## Fix it

Put the key back and delete the TODO line. In your own paper you would do this in
your editor; here this block writes the corrected file:

% run
```sh
cat > paper/main.tex <<'TEX'
\documentclass{article}
\title{A small paper}
\author{Example Author}
\date{}
\begin{document}
\maketitle
\begin{abstract}
A minimal project for checking a local source bundle.
\end{abstract}
\section{Introduction}
The source cites a book about TeX~\cite{knuth1984}.
\bibliographystyle{plain}
\bibliography{references}
\end{document}
TEX
```

Inspect it once more:

```sh
fledge inspect paper
```

```text
…
Passed: no problems found within this command's scope.
Next: fledge check paper
```

The error and both warnings are gone. One mistake often causes several findings,
so fix the one that names the cause, then run `inspect` again.

## Prepare a submission (needs TeX)

This part needs TeX and Poppler. If [`fledge doctor`](doctor.md) passes on your
computer, write the submission ZIP:

```sh
fledge prepare paper --output submission
```

```text
…
Passed: no problems found within this command's scope. The submission was written.
…
```

The last line names the ZIP to upload.

`prepare` first builds the paper in a {term}`sandbox`, with network access and
shell escape turned off. This {term}`baseline build` shows which files the paper
uses. Fledge then writes `submission.zip` with only those files, rebuilds the PDF
from the ZIP in a fresh folder and compares its pages and text with the baseline.

The `submission` folder holds the ZIP, the rebuilt `manuscript.pdf`, the prepared
`sources` and `report.json`. `fledge check paper` runs the same build and PDF
checks without writing a ZIP.

Next: [your first submission](quickstart.md), on your own paper.
