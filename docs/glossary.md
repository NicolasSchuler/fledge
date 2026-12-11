# Glossary

These are the terms reports and these pages rely on.

````{glossary}
finding
  One result in a report: a code (or an operational name such as
  `build.failed`), a severity, a status, a location, a message and a suggested
  next step. A clean run still has findings; passed ones are listed only with
  `--show-passed`.

code
  The stable identifier of a check, such as `BIB101`: a three-letter family
  plus a number. Codes appear in reports, in `fledge rule CODE` and in
  `[checks] select`, `ignore` and `advisory`. Operational findings, such as a failed build,
  have a name instead (`code: null` in JSON).

check
  One test Fledge can run, identified by its code. Checks are
  [on by default, opt-in, suggestions or always enforced](checks.md).

opt-in
  A check that runs only when you ask for it, with a setting such as a page limit
  or with a {term}`preset`. Fledge never invents a limit: you enter the value your
  {term}`venue` sets. A run names the opt-in checks it left out on its
  `Not checked` line.

rule
  The catalogue entry that describes a check: its code, title, scope and typical
  fix. In JSON, a finding's `rule` field holds its descriptive name, such as
  `bibliography.citation_coverage`.

severity
  How much a finding matters: `error` blocks a release, `warning` needs your
  review but does not block, `info` is informational and `suggestion` is optional
  style advice.

status
  What happened: `failed` (a problem was found), `inconclusive` (Fledge could not
  decide), `skipped` (it did not run), `not_applicable` (nothing to examine) or
  `passed`.

warning
  A finding of severity `warning`, which needs your review but does not block a
  release, such as a TODO marker. A run whose only open findings are warnings
  ends *Passed with warnings* (outcome `passed_with_advisories` in JSON) with
  exit code 1. Report counts list a warning that reached no decision as
  inconclusive. The
  [`[checks] advisory`](configuration.md#report-a-check-without-letting-it-block)
  setting reports chosen checks as warnings instead of errors.

  ```{note}
  New after Fledge 0.4.0: `[checks] advisory`. [Install the development version](installation.md#install-development-version)
  to use it before the next release.
  ```

suggestion
  Optional advice, such as a style convention, from a check that runs only when
  selected (`--select ALL --select STY`). Suggestions are listed in a section of
  their own and never change the outcome or the exit code; a
  `% fledge: ignore CODE` comment silences one where it occurs.

blocked
  The outcome when the paper needs a fix: a required check failed, or its
  evidence is incomplete because of the sources. A blocked `prepare` publishes
  no output; exit code 3.

error (outcome)
  The outcome when Fledge could not check the paper: a missing or unusable tool,
  a sandbox that cannot start, a time or resource limit, an unreadable input,
  no single main file or invalid settings. Nothing is published; exit code 4.
  Fix the setup or the command, not the paper.

internal error
  The outcome `internal_error`: a defect in Fledge stopped the run. Exit code 70;
  report it with the command and the JSON report.

inconclusive
  A check that ran but could not reach a decision (status `inconclusive`), for
  example because a tool is missing or the source uses an unsupported macro. It
  is never counted as a pass. In a required check it stops the run: the outcome
  is `blocked` (exit code 3) when the sources caused it and `error` (exit code 4)
  when the setup did, such as a missing tool. The JSON report's `incomplete`
  field is broader: it marks any result, including a confirmed failure, whose
  evidence was partial, so it cannot be waived.

not applicable
  The status (`not_applicable`) of a check that found nothing to examine, such as
  a URL check in a bibliography without URLs. The summary counts these results,
  together with the other {term}`scope notes <scope note>`, as *not applicable*.
  They never change the outcome; `--show-passed` lists them.

scope note
  An `info` finding that is `skipped` or `not_applicable`. It states what was
  not examined, such as an online check without network permission. It is
  neither a failure nor missing evidence.

accepted exception
  A reviewed decision in `[[reporting.accepted_exceptions]]` that lets an
  eligible failed check pass with a written reason. The original failure stays
  in the report, and the outcome is `accepted_exceptions` with exit code 2.

suppression
  A reviewed decision in `[[reporting.suppressions]]` that annotates a
  warning at a specific location. It cannot waive an error.

preset
  One of four shipped starting configurations. `arxiv`, `anonymous-review` and
  `camera-ready` switch on generic checks for a kind of submission;
  `academic-prose` switches on the prose checks and combines with any of them.
  Apply one with `--preset NAME` or copy it with `fledge init --preset NAME`. A
  preset is not a venue policy.

venue
  Where you submit the paper: a conference, a journal or a preprint server such
  as arXiv. Fledge does not know a venue's current rules. A {term}`preset`
  switches on generic checks for a kind of submission, and you enter the venue's
  limits, such as its page limit, from its instructions.

snapshot
  The private copy of your project folder or ZIP that a run works on, so your own
  files are never changed. Fledge leaves out operating-system and version-control
  metadata such as `.DS_Store` and `.git`. A link, or a file name that points
  outside the project, stops the run.

sandbox
  The restricted environment in which Fledge runs TeX and every other external
  tool: no network access, no shell escape and no programs from your home folder.
  It is `sandbox-exec` on macOS and Bubblewrap on Linux. When the sandbox cannot
  start, nothing runs without it, and the run ends with exit code 4.

baseline build
  The build of your unchanged project in the {term}`sandbox`. It provides the
  reference PDF that later builds are compared with, and the build trace that
  decides which files the package needs.

preservation
  The requirement that the prepared copy and the rebuilt ZIP produce the same
  PDF as the baseline: same page count, same extracted text and matching page
  renders.

always-enforced guard
  A safety or preservation check that runs whenever its stage runs and cannot be
  switched off with `[checks] ignore`, such as `TEX005` (missing dependency) or
  `CMP003` (render comparison).
````
