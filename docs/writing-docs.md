---
nosearch: true
---

# Writing documentation

These rules keep the user pages short, consistent and correct. Tests enforce some of them,
most in `tests/architecture/test_docs.py`, and each rule below names its test. Reviewers
check the rest. The user pages are every `docs/*.md` page except the contributor
pages (this one, `development.md`, `modules.md`, `check-backlog.md` and the two
`parallelization-*.md` pages) and `changelog.md`.

## Where a page goes

The sidebar groups pages by what the reader wants to do. Each caption is a hidden toctree
in `docs/index.md`. A contributor page goes into the hidden toctree at the end of
[contribute to Fledge](development.md) instead.

| Caption | Page type | Pages | What a page holds |
| --- | --- | --- | --- |
| Get started | Tutorial | installation, doctor, examples, quickstart | One path from nothing to a result, without choices a newcomer does not need |
| Prepare for a venue | Venue guide | venue-arxiv, venue-anonymous-review, venue-camera-ready, prose-checks (chktex nested) | The loop for one kind of submission: the preset, the values to fill in, what to look at before uploading |
| Guides | Task page | findings, reports, configuration, packaging, preparation-options, submission-text | One task per section, starting with when to use it |
| Integrations | Setup guide | editor-integration, continuous-integration, agents | How to run Fledge from another tool |
| How it works | Explanation | workflow, limitations | What Fledge does and why, without steps to follow |
| Help | Help page | troubleshooting, faq, upgrade | The symptom or question first, then the fix and a link to the full treatment |
| Reference | Reference | commands, checks, settings-reference, report-format, workflow-reference, glossary, changelog | Complete lists, generated or kept by a test where possible |
| Contributing | Contributor page | development, writing-docs, modules, check-backlog, parallelization-benchmark | What people who change Fledge need |

`docs/` stays flat: several tests read `docs/*.md` without subfolders. A page keeps its
file name once it is published (see [addresses that must keep working](#addresses-that-must-keep-working)).

## Word budgets

Reviewers hold changes to these budgets. Count the words outside code blocks, tables and
generated blocks. When a page grows past its budget, move the detail to its
[home](#one-home-per-fact) and link it.

| Text | Budget |
| --- | --- |
| `README.md` | 45 to 75 lines |
| [Install Fledge](installation.md) | At most 300 words from the top of the page to `fledge doctor`, on each route |
| [The tutorial](examples.md) | 700 words |
| [Your first submission](quickstart.md) | 800 words |
| Each venue guide (arXiv, double-blind, camera-ready) | 600 words |
| A paragraph of a task page | About 60 words |

## One home per fact

Each repeated fact has one page that treats it in full. Everywhere else, give one sentence
of context and link that page.

| Fact | Home |
| --- | --- |
| Install routes | [Install Fledge](installation.md) |
| Why Fledge does not run on Windows | [Install Fledge: Windows](installation.md#windows) |
| Exit codes | [Read the report: exit codes](reports.md#exit-codes) |
| What the ZIP contains, and files the build never reads | [Choose what goes into the ZIP](packaging.md) |
| Generated files, and whether to ship the `.bbl` | [Generated files](packaging.md#ship-generated-files) |
| Several documents from one project | [Ship a paper and its supplement separately](packaging.md#ship-several-documents) |
| Size, time and memory limits | [Sandbox, limits and external tools](workflow-reference.md#size-time-and-memory-limits) |
| Optional tools | [Optional tools](workflow-reference.md#optional-tools) |
| Tool isolation | [External tool configuration and isolation](workflow-reference.md#external-tool-configuration-and-isolation) |
| How the output folder is written | [How Fledge writes the output folder](workflow-reference.md#output-folder) |
| Presets | [Configure Fledge: start from a preset](configuration.md#start-from-a-preset) |
| The TeX engine | [Choose the TeX engine](configuration.md#choose-the-tex-engine) |
| Ignore comments, `[checks] ignore`, suppressions, `[checks] advisory` and accepted exceptions | [Fix or accept a finding: when you disagree](findings.md#when-you-disagree) |
| Vale, Harper, Proselint, LanguageTool and chktex | [Check your writing](prose-checks.md) |
| Renamed settings | [Upgrade Fledge: renamed settings](upgrade.md#upgrade-renamed-settings) |
| History of the report schema | [Report schema changes](upgrade.md#report-schema-changes) |
| XMP and PieceInfo data that included PDFs carry into the built PDF | [What a pass does not cover](limitations.md#source-and-pdf-coverage) |
| The LaTeX that Fledge reads | [LaTeX that Fledge reads](limitations.md#latex-that-fledge-reads) |
| `comment_policy` | [Comments in the published source](venue-arxiv.md#comment-policy) |
| The JSON report and the other report formats | [Report formats](report-format.md) |
| Every check, setting, command and option | The generated [checks](checks.md) and [settings](settings-reference.md) pages and the [commands](commands.md) page |

## Words

Use one word for each concept, the one in the first column. A test fails when a user page
uses a word marked *test*: `test_the_user_pages_avoid_the_words_that_the_writing_guide_bans`
finds whole words in any case, and skips code, comments, directive options and generated
blocks.

| Say | Not | Notes |
| --- | --- | --- |
| submission ZIP | bundle (*test*) | What `prepare` writes: `submission/submission.zip`. "Bundled" is fine. |
| write | publish, release, commit | What `prepare` does with its output. A release is a version of Fledge or of TeX Live. |
| writing the output folder | publication commit (*test*) | See [how Fledge writes the output folder](workflow-reference.md#output-folder). |
| sandbox | isolated build | Only the restricted environment in which TeX and the other tools run. The private copy of the project is the snapshot, and `--isolated` is the option that ignores settings files. |
| venue | receiving service (*test*) | The conference, journal or preprint server. Its upload website is the submission system. |
| finding | issue, alert | One entry of a report. Error and warning name its severity. |
| warning | advisory | "Advisory" only as the setting name, `[checks] advisory`. The JSON outcome stays `passed_with_advisories`. |
| test document, sample paper | fixture (*test*) | What `fledge doctor` builds, and the paper of the tutorial. |

Quoted output stays as Fledge prints it, even where it uses a word from the second column,
such as `doctor.fixture_passed`. Change the wording in the source, and regenerate.

## Commands

- Write `paper` for the reader's LaTeX folder or Overleaf ZIP and `submission` for the
  output folder: `fledge prepare paper -o submission`. The [commands](commands.md) page
  keeps the names of the help text, such as `INPUT` and `DIR`.
- Leave out `--main` unless the example has several documents. Fledge finds a single main
  file by itself, and [`TEX324`](troubleshooting.md#tex324-ambiguous-main-file) says when it
  cannot.
- Put no comment into a shell block. The default shell of macOS, zsh, passes a pasted
  `# comment` to the command as arguments. Explain the command in the text around the
  block. Test: `test_copyable_shell_blocks_hold_no_comments`.
- Every `fledge` command in a shell block or a code span must exist, with its options
  (`test_all_published_docs_use_existing_cli_commands_and_options`). Every public option
  appears on some page (`test_every_public_cli_option_is_documented`), and every check code
  exists (`test_every_rule_code_referenced_in_docs_presets_and_examples_exists`).
- An install line or a release tag in backticks names the current release
  (`test_install_lines_and_tag_mentions_name_the_current_release`). The README, the landing
  page and `fledge --help` share one tagline (`test_the_tagline_is_the_project_description`).

## Quoted output

Quote Fledge's output only from one of these sources:

- A generated sample: a block that `scripts/generate_doc_samples.py` fills between a
  `% Begin generated sample: NAME` line and a `% End generated sample` line.
  `test_every_sample_that_needs_no_tex_matches_the_block_of_its_page` compares the samples
  that need no TeX; [generated samples](development.md#generated-samples) says how to add
  one and where the samples that run TeX are compared.
- A golden file under `tests/golden`, included with `literalinclude`, which
  `tests/cli/test_golden_outputs.py` keeps equal to the real output. The commands page
  includes every help file once (`test_the_commands_page_shows_the_help_of_every_command_once`).
- A page that a test runs: the [tutorial](examples.md) is run block by block by
  `test_the_tutorial_runs_as_the_page_says`.

Never edit a generated block by hand. The check catalogue, the settings reference, the
preset summary, the suggestions table and the optional-tools table come from the rule texts
and settings docstrings in `src/` through `scripts/generate_check_docs.py`; change the
source and regenerate (`test_all_generated_documentation_is_up_to_date`).

## Style

- Write American English ("color", "behavior", "license"), but keep "catalogue", the name of
  the [check catalogue](checks.md).
- Use plain words and short sentences. On the Get started pages, link a
  [glossary](glossary.md) term with the `term` role where it first appears; the strict
  build fails on a term the glossary lacks.
- Use an admonition (`note`, `warning`) only for a caveat the reader must not miss, never
  for a tip, a cross-reference or emphasis. Put a long list that most readers skip into a
  dropdown. Use tabs only for parallel routes, such as pipx and uv, and never around a
  heading: a heading inside a tab turns into a rubric and loses its anchor.
- End every user page under Get started, Prepare for a venue, Guides, Integrations, How it
  works and Help with a line that starts with "Next:" and links the page a reader needs next.
  Reference and contributor pages need none.

## Features newer than the release

The pages follow `main`. Between releases, mark each section that documents what the
newest release lacks with one note, where `X.Y.Z` is `__version__`, the newest release:

````markdown
```{note}
New after Fledge X.Y.Z: what is new. [Install the development version](installation.md#install-development-version)
to use it before the next release.
```
````

While any page has such a note, `docs/conf.py` shows a banner on every page that explains
it. The release commit removes the notes ([each release](development.md#each-release),
step 1). `test_sections_newer_than_the_release_carry_one_note_naming_it` fails while a note
names another version or lacks the link, and when the words stand outside such a note.

## Addresses that must keep working

Released versions print documentation addresses, saved reports keep them, and the README of
each tag links them, while the site always shows `main`.

- Keep page file names. Renaming a page would need a redirect.
- Before anything outside the pages links a section (code in `src/`, the README, the editor
  extension, the agent skill, the report schema or `install.sh`), put a label line such as
  `(build-failed)=` directly above its heading. A label keeps its anchor when the heading
  is reworded. `test_published_documentation_urls_resolve` fails for an address whose page
  or label is missing. Links between pages may use heading anchors, because the strict
  build fails when one breaks.
- These addresses are frozen and checked even when nothing links them (`FROZEN_PUBLISHED_PATHS`
  in the test): the site root, `installation.html`, `quickstart.html`, `configuration.html`,
  `troubleshooting.html#build-failed`, `editor-integration.html`, `checks.html` and
  `_static/report.schema.json`. The address of every check, such as `checks.html#tex005`,
  must resolve too.
- These README images never move (`FROZEN_README_IMAGES`): `docs/_static/logo.png`,
  `docs/_static/logo-256.png` and `docs/_static/hero-inspect.svg`.

## Before you open a pull request

Run the strict build, the documentation tests and both generators' checks:

```sh
uv run --no-sync python -m sphinx -n -W --keep-going -b html docs docs/_build/html
uv run --no-sync python -m pytest tests/architecture/test_docs.py
uv run --no-sync python scripts/generate_check_docs.py --check
uv run --no-sync python scripts/generate_doc_samples.py --check
```

The strict build does not fetch external links. The
[Link check workflow](https://github.com/NicolasSchuler/fledge/actions/workflows/linkcheck.yml)
does, every week and when started by hand, and lists broken links in its job summary; it
never blocks a pull request. To run it locally, with network access:

```sh
uv run --no-sync python -m sphinx -b linkcheck docs docs/_build/linkcheck
```
