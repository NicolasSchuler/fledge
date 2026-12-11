# Your first submission

This page takes your own paper from the first check to a ZIP you can upload, in
three commands. It assumes that Fledge is [installed](installation.md) and that
[`fledge doctor`](doctor.md) passes. To learn the steps on a sample paper first,
[try the tutorial](examples.md).

In the commands, `paper` stands for your project folder, or a ZIP of it exported
from Overleaf, and `submission` for a new folder outside it.

## 1. Inspect the sources

```sh
fledge inspect paper
```

`inspect` reads your sources and bibliography without compiling, so it takes
seconds and needs no TeX. It finds missing files, undefined citations and
leftover TODO markers. Without TeX it cannot tell whether a bare name such as
`example-image` is a file of the TeX installation, so it reports a
{term}`warning` instead of deciding.

Fledge finds the main file itself. If the folder holds several documents, such
as a paper and its slides, add `--main main.tex` to each command, as
[`TEX324`](troubleshooting.md#tex324-ambiguous-main-file) explains.

If the run is {term}`blocked`, [read the result](#4-read-the-result), fix what it
reports and run the command again.

## 2. Check the build

```sh
fledge check paper
```

`check` adds what needs TeX: it builds the PDF in a {term}`sandbox` and checks
the TeX log and the PDF. It writes no ZIP. Fledge compiles with your local TeX
installation, which may be a different TeX Live release than the one Overleaf
uses.

## 3. Prepare the ZIP

```sh
fledge prepare paper --output submission
```

`prepare` runs the same checks, then writes the ZIP. The {term}`baseline build`
shows which files the paper uses, so unrelated drafts, images and data stay out.
Fledge then rebuilds the PDF from the ZIP in a fresh folder and compares its
pages and text with the baseline. All of this happens in a {term}`snapshot`, so
your project is never changed.

To ship a file that the build never reads, list it under
[`[package] include`](packaging.md#ship-extra-files).

## 4. Read the result

Every command ends with a report. This is a blocked `inspect` of a demo paper:

```{literalinclude} ../tests/golden/hero-inspect.txt
:language: text
```

```{note}
New after Fledge 0.4.0: this wording of the report and the `Next:` line after a
pass. [Install the development version](installation.md#install-development-version)
to see the same output before the next release.
```

- The first line gives the outcome and what was examined.
- Each {term}`finding` starts with its code and severity. `Where:` names the file
  and line to open, and `Next:` says how to fix it.
- `Explain a check:` names `fledge rule` with the code of the first problem. Run
  it to read what the check looks at and how to fix its findings.
- The last line says where to start: the first problem with a file and line.

Fix that problem and run the command again before you work down the list: one
mistake often causes several findings. An error blocks the run, while a warning
needs your review but does not block.
[Troubleshooting](troubleshooting.md#common-findings) explains the findings new
users meet most often.

A blocked run writes no submission and exits with code 3. Exit code 4 means that
Fledge could not check the paper, for example because a tool is missing, so the
fix is on your computer rather than in the paper. [Exit codes](reports.md#exit-codes)
lists every code. To keep a run's full report, add `--report report.json`;
[the JSON report](report-format.md#the-json-report) explains its fields.

A passing run ends with `Passed`. Its `Next:` line names the next command, or
after `prepare` the ZIP to upload. Its `Not checked` line names the
{term}`opt-in` checks that need your settings, such as a page limit.

## 5. Upload the ZIP

After a passing `prepare`, the `submission` folder holds:

- `submission.zip`: the file to upload, without a wrapper folder;
- `manuscript.pdf`: the PDF rebuilt from that ZIP, to look through before you
  upload;
- `sources/`: the same files, unpacked;
- `report.json`: the findings, changes and verification results.

Fledge never overwrites an earlier result. To prepare into the same folder again
after you change the paper, add `--force`:

```sh
fledge prepare paper --output submission --force
```

`--force` replaces only an output that Fledge wrote there itself, and only once
the new run has passed.

Next: get ready for your {term}`venue`, where a {term}`preset` switches on the
checks that matter there: [arXiv](venue-arxiv.md),
[double-blind review](venue-anonymous-review.md) or the
[camera-ready version](venue-camera-ready.md).
