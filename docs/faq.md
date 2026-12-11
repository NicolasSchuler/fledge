# Frequently asked questions

## Does Fledge change my project?

Not your sources. Every command reads a snapshot of your folder or ZIP, and
edits you ask for apply only to the copy that `prepare` writes into a separate
output folder. The one exception is `fledge init`, which adds a `fledge.toml`
settings file to the folder you name.

## Does a pass mean the venue will accept my paper?

No. A pass covers only the checks that ran. Fledge has no venue rules, so
a page limit or a required class is checked only once you set it, and the
`Not checked` line of a passing run names what did not run. See
[what a pass does not cover](limitations.md).

## What do the exit codes mean?

You mostly see 3, the paper needs a fix, and 4, Fledge could not check it, for
example because a tool is missing. [Read the report](reports.md#exit-codes)
explains every code.

## My run passed but exited with code 1. Is the result usable?

Yes, once you have looked at the warnings, such as a TODO marker. They do not
block, but nobody has decided on them yet, so the nonzero code makes scripts
notice. A `prepare` with this code has written the submission; `inspect` and
`check` never write one.

## How do I choose XeLaTeX or LuaLaTeX?

Put `% !TEX program = xelatex` (or `lualatex`) in the first lines of the main
file, set `engine = "xelatex"` in `fledge.toml`, or pass `--engine xelatex`.
Otherwise Fledge builds with pdfLaTeX. See
[choose the TeX engine](configuration.md#choose-the-tex-engine).

## It builds in my editor. Why does it fail in Fledge?

Fledge's build sandbox is stricter than your editor: no shell escape, no bitmap
font generation, and no personal TeX tree or fonts installed only for your
account, which the venue lacks too. The first `BLD009` finding names the cause;
see [build failed](troubleshooting.md#build-failed).

## Should I ship the `.bbl` file?

Only if your venue does not run BibTeX or Biber. Most do, arXiv included, so by
default `prepare` ships your `.bib` files and no `.bbl`;
[generated files](preparation-options.md#generated-files) names the setting that
changes this.

## The output folder already exists. How do I run again?

Add `--force` to replace an output that Fledge wrote there earlier; it never
replaces other folders or files. See
[output folders and reruns](workflow.md#output-folders-and-reruns).

## Can I use my Overleaf project?

Yes. Download the source ZIP from Overleaf and pass it instead of a folder.
Fledge builds with your own TeX installation, which may be a different TeX Live
release than Overleaf's.

## Does Fledge use the network?

Not unless you ask. An online check runs only when you switch it on under
`[online_checks]` and allow network access with `--online` or `online = true`;
builds never have network access. See
[online evidence](configuration.md#select-online-evidence-deliberately).

## What can I do about a finding I disagree with?

Silence a suggestion with a `% fledge: ignore CODE` comment, turn a check off
with `--ignore`, mark a warning as reviewed, or accept an eligible error.
[Fix or accept a finding](findings.md#when-you-disagree) shows each way.

## Does Fledge run on Windows?

Not natively. Use WSL 2 with the Linux instructions;
[installation](installation.md#windows) explains why.

## Is Fledge on PyPI?

Not yet; a release there as `fledge-latex` is planned. Until then, install a
release tag from GitHub; see [installation](installation.md#install-with-pipx-or-uv).
The PyPI package named `fledge` is an unrelated project.

## Where do I report a problem?

On the [issue tracker on GitHub](https://github.com/NicolasSchuler/fledge/issues),
with its bug report form. [Getting help](troubleshooting.md#getting-help) lists
what to include, such as the ZIP that `--diagnostics` writes. Fledge sends nothing
automatically.

Next: [look up a command](commands.md).
