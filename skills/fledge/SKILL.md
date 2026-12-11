---
name: fledge
description: Check and prepare LaTeX papers for submission with the Fledge CLI. Use when the user wants to check a LaTeX project before submitting it, build a verified submission ZIP (optionally flat, without subfolders), find problems such as missing files, undefined citations, unembedded fonts, page limits or leftover TODOs, or understand a Fledge finding code like TEX005 or PDF104.
---

# Fledge: check and prepare LaTeX submissions

Fledge inspects a LaTeX project (a folder or ZIP), builds it in an isolated
sandbox, checks the PDF, and writes a verified submission bundle to a **new or
empty** output directory. It never edits the user's original files.

Run it as `fledge` (the macOS installer puts it at `~/.local/bin/fledge`; from a
source checkout, `python -m latexprep` works too). Check it is available with
`fledge --version`. If it is missing, ask the user before installing anything.
Fledge is not on PyPI yet: install a release tag from GitHub, such as
`pipx install "git+https://github.com/NicolasSchuler/fledge.git@v0.4.0"` (the
newest tag is listed at https://github.com/NicolasSchuler/fledge/tags). The PyPI
package named `fledge` is an unrelated project. TeX and Poppler are separate
installs. Documentation: https://nicolasschuler.github.io/fledge/

## Workflow

1. **Inspect** sources without building (fast, no TeX needed):
   `fledge inspect PAPER --main main.tex --output-format compact --quiet`
2. **Fix the reported problems in the user's sources** (only when the user asked
   you to edit their paper), then re-run.
3. **Check** with an isolated build and PDF inspection:
   `fledge check PAPER --main main.tex --output-format compact --quiet`
4. **Prepare** the submission once `check` passes:
   `fledge prepare PAPER --main main.tex --output NEW_DIR --output-format compact --quiet`
   Add `--layout flat` when the venue requires all files in one folder. Use
   `--dry-run` instead of `--output` to preview changes without a bundle.

`PAPER` is the project folder or a ZIP. Always pass `--main` when the project has
more than one `.tex` file with `\documentclass`; Fledge never guesses the root.

For a known destination, add one or more presets to any of these commands:
`fledge check PAPER --main main.tex --preset arxiv` (also `academic-prose`,
`anonymous-review`, `camera-ready`; repeatable to compose presets, such as
`fledge check PAPER --main main.tex --preset arxiv --preset academic-prose`). A preset
only switches on generic checks; it is not a venue policy. `fledge init PAPER --preset arxiv`
writes it to `PAPER/fledge.toml` for editing (`fledge init --list` describes them);
ask before writing files into the user's project. Add `--suggest` on `inspect`,
`check`, `prepare` or `bib check` to include built-in style, bibliography and
build-log suggestions (never changes the exit code; `CHK001` still needs
`--select ALL --select CHK001`).

## Read the results

Prefer `--output-format compact --quiet`: the first line is
`OUTCOME | counts | scope`, then the document and the `settings:` in effect, one
line per finding (lines starting with `not run:` name checks skipped because an
earlier step failed or the run was cancelled), and a last line starting with
`verdict:` that names the problem to start with:

```text
TEX005 error/failed sections/intro.tex:12 | Missing source dependencies: \includegraphics names 'fig/plot', but the project has no such file. Fledge looked for … | next: Add the file to the project or correct the name in \includegraphics.
build.failed error/failed main.tex [baseline] | caused by: TEX005 sections/intro.tex:12 | Build failed: Build tool exited with status 12.
verdict: Blocked: 1 problem to fix. Start with TEX005 (Missing source dependencies) at sections/intro.tex:12.
```

Each finding has a code (or a rule name for operational diagnostics), a
`severity/status`, a location, the message, optional evidence and a suggested
next step. A line with `caused by:` follows from the finding it names, which
comes before it: fix the cause and rerun instead of working on each follow-on.
Lines after `suggestions:` are optional style advice that never changes the
outcome; mention them, but do not edit the paper for them unless the user asks. Use `--json` when you need complete evidence (`findings[].details`),
the applied `changes` with diffs, or tool versions. Progress goes to stderr; with
`--quiet` stdout contains only the report.

Exit codes:

| Code | Outcome | What to do |
| --- | --- | --- |
| 0 | `passed` / `planned` | Done (`planned` = dry run, no bundle). |
| 1 | `passed_with_advisories` | Usable; review the warnings with the user. |
| 2 | `accepted_exceptions` | Passed only because of explicit review decisions in the config. |
| 3 | `blocked` | The paper needs a fix: start with the finding the `verdict:` names; no bundle was written. |
| 4 | `error` | Fledge could not check: a missing tool, the sandbox, a time limit, an unreadable input, no single main file or invalid settings. Report it to the user; do not edit the paper for it. |
| 64 | (none) | Invalid command line; fix the flags. |
| 70 | `internal_error` | A defect in Fledge; report it with the command and the JSON report. |
| 130 | `cancelled` | Interrupted. |

Explain any code with `fledge rule CODE` (add `--json` for structured output);
list all codes with `fledge rules --json`. Opt-in checks that did not run are in
the JSON report's `execution.not_checked`; a pass covers only what ran.

## Act on findings

- Work through `error` findings first, then `inconclusive` ones (missing
  evidence, unsupported syntax), then warnings.
- `failed` means a detected problem; `inconclusive` means Fledge could not decide
  (for example an unsupported macro or a missing tool) — it is never a pass.
- `BLD0xx` codes come from the TeX log: fix the source construct named in the
  message, then rebuild. The end of the TeX log is in the evidence of the
  `build.failed` finding, or of the `build.<stage>` finding (such as
  `build.baseline`) when `latexmk` itself exited normally (`details.log_tail` in
  JSON).
- `TEX005`–`TEX007`, `BIB001`–`BIB005`, `CMP*` and other safety guards stay
  enforced even if deselected; fix the cause instead of ignoring them.
- Do not change scientific content, citations or wording to silence a heuristic
  (`TEX001` TODO markers, `MAN*` style advice) without asking the user.
- `TEX009` (no generated `.bbl` shipped) is a not-applicable note by default,
  listed only with `--show-passed`. It matters only for a service that does not
  run BibTeX or Biber; arXiv does run them. Only with
  `submission_checks.venue_runs_bibliography_tools = false` is it a warning, and
  `prepare` then ships the `.bbl` its verified build generated. `prepare` always
  ships the index and glossary files its build generated (`TEX012`).
- `TEX011` (EPS or PS figures) blocks unless the converted PDF is shipped: convert
  the figure to PDF; the sandbox cannot.
- The engine comes from `--engine`, the `engine` setting or a
  `% !TEX program = xelatex` comment in the main file, otherwise pdfLaTeX;
  `BLD106` says which engine built the document and why.

## Configure instead of working around

Project policy lives in `fledge.toml` next to the paper (or `[tool.fledge]` in
`pyproject.toml`). Command-line options override it, it overrides a `--preset`,
`--isolated` ignores it and `--config FILE` selects one. For a one-off run,
`fledge check PAPER --select TEX --ignore TEX001` filters checks without editing
the file (`--select` replaces `checks.select`; `--ignore` adds to `checks.ignore`).

```toml
main = "main.tex"
max_pages = 10                      # only if the venue states a limit

[checks]
ignore = ["TEX001"]                 # deselect optional checks by code or prefix

[package]
include = ["data/results.csv"]      # extra files to ship although TeX never reads them
```

Never invent publisher limits; only configure constraints the user supplied.
Online reference checks are off by default and need both an individual switch in
`[online_checks]` and `--online`; ask before enabling network access. In
particular, `NET010` (`online_checks.online_languagetool`) uploads extracted
manuscript body prose (with dead regions blanked and raw LaTeX markup scrubbed
to whitespace) to LanguageTool Plus or a configured server, so always confirm
with the user first and pass `--config FILE` explicitly if enabled in a project
`fledge.toml`.

## Safety rules

- Fledge never modifies the input. The `--output` folder must be new or empty,
  and the `--report` and `--html-report` files new; all must be outside the input
  folder. `--force` replaces only an output or report that Fledge wrote earlier;
  ask the user before using it.
- A `blocked` run publishes nothing. Do not report a submission as ready unless
  `prepare` exited 0 or 1 and wrote `NEW_DIR/submission.zip`.
- Builds run sandboxed with shell escape and network disabled. If a build fails
  with an isolation or missing-tool error, report it to the user; do not try to
  bypass the sandbox.
- No result guarantees publisher acceptance; say so when summarizing.
