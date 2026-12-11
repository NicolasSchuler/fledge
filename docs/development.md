# Contribute to Fledge

Read the [hosted documentation](https://nicolasschuler.github.io/fledge/) without
installing Fledge or its documentation tools.

Work from a source checkout or extracted source distribution. Keep private papers
outside the repository or in `.local/`. Review the paths to be staged: generated
outputs and environments are ignored, while manuscript PDFs, images, and other
source assets remain trackable. Fledge is released under the MIT License (`LICENSE`).

## Install from source

Python 3.11 or later is required. To reproduce CI's primary gate from a checkout,
use the [locked environment](#run-checks). For an editable install without `uv`,
or from an extracted source distribution, create a virtual environment:

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[dev,docs,build]'
fledge inspect examples/nested-paper
fledge check examples/nested-paper --main main.tex
fledge prepare examples/nested-paper --main main.tex --layout flat \
  --output /tmp/prepared-paper
```

`uv tool install .` or another package manager also exposes the `fledge`
executable.

The `dev` extra provides pytest with pytest-xdist, Ruff, pyrefly and pygls; `docs` provides Sphinx, MyST, the Furo theme and its extensions; `build`
provides the Python distribution builder; `lsp` provides pygls alone, for the language server (`fledge lsp`).
None installs TeX or PDF tools. The tests of the language server are skipped where pygls is missing.

## Build the documentation

From a checkout, use the [locked environment](#run-checks) and build HTML:

```sh
uv sync --locked --python 3.13 --extra dev --extra docs
uv run --no-sync python -m sphinx -n -W --keep-going -b html docs docs/_build/html
```

An extracted source distribution has no `uv.lock`: install the extra with
`python -m pip install -e '.[docs]'` and run the same `python -m sphinx` command.

Open `docs/_build/html/index.html` in a browser. The pages are written in MyST
Markdown and use one external theme, [Furo](https://pradyunsg.me/furo/), with three
extensions: sphinx-copybutton puts a copy button on shell, TOML, YAML and Emacs Lisp blocks,
sphinx-design draws the tabs, and sphinx-notfound-page writes the 404 page.
`uv.lock` pins their versions, and the deploy workflow installs exactly those. The
build stays offline and strict: it needs no network, TeX or online checks, treats
warnings as errors and suppresses none. Its local source/test/example links are
copied into the HTML output as downloads. The HTML build does not validate the
current availability of external websites; the weekly [link check](#link-check) does.

Before writing or changing a page, read [writing documentation](writing-docs.md): where
a page goes, its word budget, the one home of each repeated fact, the words to use, and
which test enforces each rule.

The [Sphinx Markdown documentation](https://www.sphinx-doc.org/en/master/usage/markdown.html)
describes enabling MyST, and the
[MyST cross-reference documentation](https://myst-parser.readthedocs.io/en/latest/syntax/cross-referencing.html)
describes document and download links.

## Publish the documentation

The [Deploy documentation workflow](https://github.com/NicolasSchuler/fledge/actions/workflows/docs.yml)
publishes this site to GitHub Pages from `main` when documentation or its included
source, tests, examples, scripts, or project metadata change. It syncs the
`docs` extra from `uv.lock` and runs the strict Sphinx build above, then deploys
the HTML in a separate job only after the build succeeds. Only `main` can publish.

The repository's **Settings → Pages → Build and deployment → Source** must be
**GitHub Actions**. To publish manually, open the workflow link, choose **Run
workflow**, select `main`, and run it. The same page shows build and deployment
status; the deployed site is at <https://nicolasschuler.github.io/fledge/>.

The site always shows `main`, but released versions print its addresses, saved reports
keep them, and the README links them, so keep page file names and anchors once anything
outside the docs uses them. `test_published_documentation_urls_resolve` in
`tests/architecture/test_docs.py` finds the addresses in `src/`, the README and the other
files its docstring lists. Each page must exist, and each anchor must be an explicit MyST
label on the line above its heading, such as `(build-failed)=` in `troubleshooting.md`,
because a label keeps its anchor when the heading is reworded. Before code or the README
links a section, give the section a label.

## Run checks

From a checkout, run the same gate as the `quality` CI job: install `uv`, then
sync the `dev` and `docs` extras for Python 3.13 from the checked-in `uv.lock`.
`--locked` fails if the lockfile is out of date; refresh it deliberately when
updating dependencies, not as part of running checks.

```sh
uv sync --locked --python 3.13 --extra dev --extra docs
uv run --no-sync ruff check src tests docs/conf.py scripts
uv run --no-sync ruff format --check src tests docs/conf.py scripts
uv run --no-sync pyrefly check
uv run --no-sync python -m sphinx -n -W --keep-going -b html docs docs/_build/html
uv run --no-sync python scripts/generate_doc_samples.py --check
uv run --no-sync python -m pytest tests -m 'not live' -n auto -ra -p no:cacheprovider --cov
```

An extracted source archive does not contain `uv.lock`. Use the editable install
above and run the same check commands without `uv run --no-sync`; those dependencies
are not pinned by the lockfile.

For a shorter local run while editing, omit the six full-size growth checks.
Run the full gate above before submitting changes. It includes these checks at
their original input sizes and measures coverage. To run just the growth checks,
select `-m 'slow and not live'`.

```sh
uv run --no-sync python -m pytest tests -m 'not live and not slow' -n auto -q -p no:cacheprovider
```

`pytest --cov` measures branch coverage, including the child processes that
`tests/architecture/test_process_boundary.py` starts, and fails when the total falls below
`fail_under` in `[tool.coverage.report]` of `pyproject.toml`. That number is a ratchet
that sits a little below the measured total, so a change that leaves new code untested
fails the quality job. After a change that lifts the total, run the full unit suite with `--cov`
and set `fail_under` to the whole percentage just below the new total. A run of a few
test files needs `--cov-fail-under=0`, because it covers little of the package.
`pyrefly` checks both `src/latexprep` and `tests` as configured in `[tool.pyrefly]` of
`pyproject.toml`.

Ruff enforces, besides formatting and import order, the rule families `B`, `UP`, `C4`,
`PIE`, `PERF`, `PTH`, `SIM`, `RUF`, `PGH`, `T20`, `BLE`, `ARG`, `G`, `LOG`, `W605`
(an invalid escape sequence in a string) and `D` (the
[docstring convention](#docstring-convention) below), the
keyword-only rule for boolean parameters (`FBT001`, `FBT002`) and ceilings on complexity
(10), branches (12), statements (50) and arguments (8); `[tool.ruff.lint]` in
`pyproject.toml` names the few deliberate exceptions and says why. Split a function
instead of raising a ceiling. A blind `except Exception` is allowed only at a boundary
that reports the cause, with `# noqa: BLE001 - <reason>`, and a type-checker suppression
names its code and says why (`# pyrefly: ignore[code]`).

`tests/__init__.py` puts `src/` first on the import path, so no `PYTHONPATH` is
needed, and it fails loudly if a stale installed `latexprep` would shadow the
checkout. Remove it with `python -m pip uninstall fledge-latex fledge latex-preparation`
(the current distribution name and the two former ones), then run
`python -m pip install -e .`.

Live tests are opt-in with `FLEDGE_RUN_INTEGRATION=1`. Run them separately
where application isolation and the relevant tools can actually start:

```sh
FLEDGE_RUN_INTEGRATION=1 python -m pytest tests -m live -v
```

Every live test carries the `@live_test(...)` decorator from `tests/support.py`,
which skips it unless the variable is set and applies the registered `live` marker.
Select them with `-m live`, or leave them out of a run with `-m 'not live'`.

`tests.live.test_integration_realistic` builds, checks and prepares projects with
constructs found in ordinary papers and journal templates (template classes,
`[0,1)` intervals, several matching graphics, a spare `.bib`, Biber). The other
`tests.live.test_integration_*` modules each run whole commands against real tools for
one theme: inputs (ZIP input, debris, awkward paths, identical output across
execution modes), policies (blocked runs, page limits, presets, `init`),
comparisons (reference PDFs, accepted exceptions with HTML previews, grayscale
previews, repeated baselines), sources (hostile constructs, `import` and
`subfiles`, local classes and styles, EPS figures), bibliography (Biber
transformations, `.bbl` inlining), engines (XeLaTeX, LuaLaTeX, mixed-engine
packages, failing PDF policies) and runtime (timeouts, `fmt` and `doctor`, an
interrupted build, the documented CI recipe). A test that needs a LaTeX package
BasicTeX may lack probes for it with `kpsewhich` and skips with a reason.
`tests/architecture/test_process_boundary.py` runs the command as a separate process without
TeX: exit codes, stream separation and the offline example page.

Tests distinguish component and workflow tests with controlled tool doubles from
real tool execution. Controlled doubles establish component behavior, not live
toolchain support, and skipped or blocked live checks must remain visible in
validation results. Every registered code links to tests that exercise detection
or measurement with source fixtures or controlled tool output; a catalogue
integrity test rejects missing associations. Each pytest-xdist worker is a
separate process that runs one test at a time, so Click's process-global stream
capture stays isolated. Online tests use
fake transports, so they verify request handling, not provider availability.
Optional `qpdf`/`mutool` adapters must remain inconclusive when their tools or
evidence are absent. The [limitations](limitations.md) page lists what has not
been validated live.

## Docstring convention

Every module, class, function and method in `src/` and `tests/` carries a docstring in
Google style, and ruff's pydocstyle rules (`D` with `convention = "google"`, plus `D401`)
enforce the layout. The rules that the linter cannot check are these:

- The summary is one imperative sentence that fits on the first line and ends with a
  period: "Read a regular file.", not "Reads ..." or "This function reads ...". A property
  is the exception; its summary is a noun phrase naming the value, as for an attribute.
- A blank line separates the summary from further prose, which says what the signature
  does not: intent, invariants, side effects, ordering, limits, and why a choice was made.
- Parameters, results and exceptions go in `Args:`, `Returns:` (or `Yields:`) and
  `Raises:` sections, in that order, each entry indented four spaces as
  `name: description` with the description wrapped under its own first word. An `Args:`
  section describes every parameter, so leave it out only when the summary and the
  signature already say everything, as for a one-argument helper. Once a docstring has
  any section it has all that apply: a function with two or more parameters gets
  `Args:`, and a function that returns or yields a value gets `Returns:` or `Yields:`.
  `Returns:` is omitted for a function that returns `None`, and `Raises:` lists the
  exceptions that belong to the contract, not every error a callee might raise.
- A yes/no function's summary reads "Return whether ...". `None`, `True` and `False` are
  written in double backticks like any other identifier.
- A class docstring lists its public attributes and dataclass fields under `Attributes:`,
  and an enum lists its members there (a pure name registry may instead say in one
  sentence where the meanings live). Constructor parameters that are not stored as public
  attributes go in a class-level `Args:` section. A class whose `__post_init__` validates
  its fields says so in one sentence before `Attributes:` ("Construction raises
  ``SettingsError`` when ..."). Constructors and magic methods need no docstring of their
  own, and a `#` comment on a field is dropped once the attribute entry says the same.
- A Protocol method carries the full contract. An implementation says "The arguments are
  those of :meth:`Protocol.method`." and adds only its own `Raises:` and caveats.
- Code identifiers in prose use double backticks, and cross-references use Sphinx roles
  such as :func:`scan_commands`. A docstring that contains a backslash (a LaTeX command,
  a regular expression) is a raw string, `r"""`.
- Test modules and test case classes say what they cover. A test method may omit its
  docstring when its name describes the case; test doubles and helpers are documented
  like production code.

```python
def read_regular_file(path: Path, limit: int) -> bytes:
    """Read a whole regular, unlinked file that holds at most ``limit`` bytes.

    The reasons the function itself gives (link, special file, size) are in
    ``strerror`` and name no path.

    Args:
        path: The file to read.
        limit: The largest number of bytes the file may hold.

    Returns:
        The contents of the file.

    Raises:
        OSError: The path is a link or a special file, or reading failed.
        FileTooLargeError: The file holds more than ``limit`` bytes, including when it
            grows while it is read.
    """
```

## Test structure and seams

Tests are `unittest.TestCase` classes, run by pytest. Shared fixtures live in
support modules, never in a test module: a rule in
`tests/architecture/test_module_boundaries.py` rejects every way of importing one test module from
another (`from tests.test_x import ...`, `from tests import ...` naming a test module, and
`import tests.test_x`).

- `tests/support.py` holds project builders (`write_project`, `minimal_project`),
  the `ProjectTestCase` and `AsyncProjectTestCase` bases (a temporary `self.root`
  with `write` and `write_project`), the `@live_test` decorator, the controlled
  document backends below, the golden-file helpers and a small JSON Schema
  validator for the subset of keywords the report schema uses.
- `tests/fakes.py` holds `FakeCommandRunner`, a scripted implementation of the
  `CommandRunner` protocol that the PDF, formatting and comparison adapters
  depend on: outputs per tool, missing tools, a failure mode, events that hold a
  command, and a log of every call. `FakeBuildRunner` and `LifecycleRunner` are
  `ToolRunner` doubles for builds and process lifetimes; they use the `sandbox`,
  `toolchain` and `monitor_factory` parameters of `ToolRunner` instead of
  reaching into its private state.
- `tests/pdf_fakes.py` holds the PDF tool output fixtures (`trace_xml`, `object_json`,
  `color_trace`, `structured_pdf_objects`) and the runners built on `FakeCommandRunner`
  (`DetailRunner`, `ArtworkRunner`, `FakePdfRunner`, `ConfigurablePdfRunner`).
- `tests/live_support.py` holds what the opt-in live tests share: the constants
  `LIVE_BUILD_EPOCH`, `LIVE_JOB_TIMEOUT_SECONDS`, `PASSING_OUTCOMES` and `NESTED_PAPER`;
  `live_settings()`, `run_job_sync()`, `finding_statuses()`, `png_bytes()` and `pdf_text()`;
  and the `LiveProjectTestCase` and `AsyncLiveProjectTestCase` bases, which add a scratch
  directory `base`, `require_tools`, `installed_tex_file`, `copy_nested_paper`, `prepare`
  and `assert_outcome`. A failed `assert_outcome` lists each unresolved finding with its
  code, rule name, stage, status, message and `details.uncertainty`. When the environment
  variable `FLEDGE_TEST_ARTIFACT_DIR` names a directory, it first saves the whole report
  there as `<test id>.json`, so a CI job can upload what a failed live test saw.
  `tests/live/test_live_support.py` checks the message and the artifact without TeX.

Three more test modules keep the suite honest about what it proves:

- `tests/architecture/test_rules.py` checks that all test links resolve. For each
  rule with runnable links, at least one linked test must build a finding for
  that rule. A clean case can be a passed finding or a test marked
  `@clean_case("CODE")` that asserts the check accepts the input. See
  `tests/workflow/test_clean_cases.py` for examples. The exception for RPT103
  in `tests/rule_evidence.py` must be removed if a clean case becomes possible.
  When pytest selects the catalogue check and all its links, `tests/conftest.py`
  collects findings during the ordinary test run and checks the combined
  results at session end. Missing results fail the run. A partial selection
  that includes the catalogue check and a standalone unittest run both execute
  the linked tests directly.
- `tests/unit/checks/submission/test_generated_inputs.py` feeds the readers of untrusted project content inputs
  drawn from a seeded `random.Random`: damaged ZIP archives, PNG and JPEG metadata, text
  for the TeX lexer, edit lists and paths. It asserts invariants (only the documented
  errors, nothing left behind, offsets and containment kept), not exact results. A seed
  is fixed so that a failure repeats; raise a count locally to look for a defect.
- `tests/architecture/test_ci_workflows.py` guards the locked quality and coverage gate, the PR
  smoke and scheduled live suites, the scheduled failure alert, the tests before
  a release and the lowest-dependency run.

A test that checks speed compares the processor time of two input sizes and asserts a
bound on the growth, as `tests/unit/tex/test_literal_text.py` and `tests/unit/checks/submission/test_bbl_checks.py` do;
it never asserts an absolute time, which a loaded runner turns into a failure.

A job that would run TeX or the PDF tools takes its tool-driven operations from a
`DocumentBackends` value (`run_job(..., backends=...)`): the build, the PDF
inspection and the PDF comparison. The defaults run the real tools. Tests pass
`controlled_backends(build=..., inspect_pdf=..., compare_pdfs=...)` from
`tests/support.py` instead of patching module globals; each argument is an async
function, a value to return, or an exception to raise. Patch a module global only
to test genuinely global behavior, such as the lookup of the host's tools or a
module-wide limit.

The default test doubles return positive evidence. Use `passed_inspection()`
and `passed_comparison()` when adding other findings to a successful run.
Passing an empty list exercises missing evidence. The final inspector must
report `pdf.pages` as passed. Each comparison must report exactly one complete
decision for each of `compare.page_count`, `compare.text` and
`compare.rendering`. A measured difference is a blocking failure before review.
`DocumentBackends` checks whether each callback accepts the optional `sessions`
keyword when it is registered. Give a test double the same signature as the
callback it represents.

## Golden outputs

`tests/cli/test_golden_outputs.py` compares outputs with files in `tests/golden/`:
the `--help` text of every command (at width 100, without color), the JSON
report of a `check` run with controlled backends together with its terminal
summary and its compact, CI-annotation and HTML renderings, and the inspection of
the demo paper that the [README image](#readme-image) shows. The JSON report and
the run details inside the HTML are normalized first: paths, the version and
measured times and resource figures become placeholders, so a golden changes only
when the output does. The same report is validated against
`docs/_static/report.schema.json`.

After an intended change of an option, a message or the report, regenerate the
files and review the diff before committing:

```sh
FLEDGE_UPDATE_GOLDEN=1 python -m pytest tests/cli/test_golden_outputs.py
git diff tests/golden
```

The [commands page](commands.md) includes every help golden, so regenerating them
updates that page too. A new command needs its own section there, under the label
`(command-NAME)=`; `test_the_commands_page_shows_the_help_of_every_command_once`
fails until it has one.

The help goldens follow the installed Click and Rich versions. When a dependency
update changes them, first decide whether the new output is right before
regenerating: Click 8.5.1 began to give arguments a help record, which put a bare
`INPUT` row among the options of six commands until the help formatter skipped
arguments. `tests/cli/test_cli_help.py` checks that case independently of the installed
Click.

## README image

The README image, `docs/_static/hero-inspect.svg`, shows `fledge inspect paper` on
`examples/demo-paper`: a short paper with three planted problems (a missing figure, a
citation without a bibliography entry and an unfinished-text marker), so the run is
blocked with two errors and a warning. `scripts/generate_doc_samples.py` copies the paper
into a temporary folder named `paper`, inspects it offline with default settings at 88
columns and draws the colored output as an SVG with Rich. The SVG changes with the Rich
version, so regenerate it in the locked environment after changing the demo paper or the
terminal report, together with its plain-text golden, and look at the image before
committing:

```sh
uv run --no-sync python scripts/generate_doc_samples.py
FLEDGE_UPDATE_GOLDEN=1 uv run --no-sync python -m pytest tests/cli/test_golden_outputs.py
```

CI's locked quality job runs the script with `--check`, which fails when the image is out
of date. Every unit job compares the same inspection without color with
`tests/golden/hero-inspect.txt`, whatever Rich version it installs. The SVG asks for the
Fira Code font. GitHub shows the SVG as an image, which cannot load web fonts, so readers
without Fira Code installed see a fallback monospace font: the columns stay aligned, but the
border of the summary panel can show small gaps.

## Generated samples

The documentation quotes Fledge's output only from generated blocks, golden files and
pages that a test runs, such as the [tutorial](examples.md). The same script fills each
block that starts with a `% Begin generated sample: NAME` line and ends with a
`% End generated sample` line in `docs/*.md`. Its `SAMPLES` list gives each sample's page,
command, paper and expected exit code. A sample runs this checkout in a new folder under
`/tmp`, without color at 88 columns, and quotes the output with that folder left out of
every path, so a `prepare` run shows `submission/submission.zip`. The doctor's sample
writes `…` for each tool version.

Samples that need no TeX, such as `fledge rule TEX005` and the compact inspection of the
demo paper, are regenerated with the README image. Every unit job compares them with
their pages, and so does the quality job's `--check`. The samples that run TeX, the
`check`, `prepare` and `doctor` runs, follow the TeX distribution. Regenerate them with
`--with-tex` on a Mac with MacTeX and Homebrew's Poppler:

```sh
uv run --no-sync python scripts/generate_doc_samples.py
uv run --no-sync python scripts/generate_doc_samples.py --with-tex
```

Only the weekly and manual `live-macos` job compares them, with `--check --with-tex`,
because its BasicTeX is the same TeX Live release; when the check fails, the job log shows
the difference. They use the default settings, under which no check needs an optional tool
such as qpdf or MuPDF, so their counts do not depend on which of those are installed;
`test_no_check_that_is_on_by_default_needs_an_optional_tool` keeps it so.

To quote a new sample, add it to `SAMPLES`, put an empty block where the page shows it and
run the script.

## Continuous integration

The [Tests workflow](https://github.com/NicolasSchuler/fledge/actions/workflows/tests.yml)
runs on pushes to `main`, pull requests, manual dispatch and weekly. Every run:

- runs the [locked quality gate](#run-checks) on a fresh Ubuntu runner with Python 3.13:
  Ruff, pyrefly, the strict Sphinx build, the check of the [README image](#readme-image)
  and of the [generated samples](#generated-samples) that need no TeX, and unit tests
  with branch coverage. It writes the coverage report to the job summary. On a pull
  request it also keeps the built pages for seven days as the `documentation-html`
  artifact, which reviewers download from the run's summary page to read the change as it
  renders;
- lints `install.sh` with ShellCheck;
- builds the source archive and wheel, installs the wheel into a fresh
  environment, runs `fledge --version` from another directory, inspects the
  [sample paper](examples.md) with that installation, checks that `fledge lsp`
  reports missing `pygls` cleanly, and runs `tests/architecture/test_docs.py`,
  `tests/architecture/test_editor_extension.py` and `tests/architecture/test_packaging.py`
  from the extracted source archive, so a file missing from either distribution fails
  the pull request;
- runs the unit tests on macOS and Ubuntu with Python 3.11 to 3.15 using floating
  dependencies: each cell installs the `dev` extra with pip, without the lockfile;
- runs the unit tests on the oldest versions of the dependencies that `pyproject.toml`
  declares, including the `lsp` extra (`lowest-dependencies`, Python 3.11, installed
  with `uv pip install --resolution lowest-direct -e '.[lsp]'`), so a floor that no
  longer works fails here. Click 8.1 fails 201 tests, because its test runner mixes
  standard error into
  standard output, and Click 8.2.2 gives an absent boolean flag the value `False`,
  which overrides the settings file; the floor is therefore `click>=8.2.0,!=8.2.2`.

Every PR also runs `live-linux-smoke` on Ubuntu 24.04. It installs only Bubblewrap,
base LaTeX, latexmk and Poppler and prepares a minimal article. The test checks that
Fledge uses Bubblewrap, rebuilds the submission ZIP, matches the rebuilt PDF and
publishes the outputs. Keeping this small case on every PR avoids a path filter that
could miss changes to shared code. To run it locally on Linux with those tools and a
working Bubblewrap sandbox:

```sh
FLEDGE_RUN_INTEGRATION=1 uv run --no-sync python -m pytest tests/live/test_live_linux_smoke.py -m live -v
```

Manual and weekly runs add the comprehensive live jobs. Both use
`FLEDGE_RUN_INTEGRATION=1` and `pytest tests -m live` without tool doubles and run
serially. The tests' platform gates select the appropriate Linux and macOS cases
without keeping file lists in CI. When a live outcome assertion fails, it writes a
JSON report to `FLEDGE_TEST_ARTIFACT_DIR`; the job uploads that directory as an
artifact.

- `live-macos` installs BasicTeX, Poppler, `tex-fmt` and Biber and also runs the
  macOS sandbox tests. It is the only job that compares the
  [generated samples](#generated-samples) that run TeX.
- `live-linux` runs the integration tests under Bubblewrap in two legs, which differ
  only in where TeX Live comes from, so that an effect of the TeX Live version does not
  pass for an effect of the platform. `ubuntu-packages` installs TeX Live 2023, Biber,
  Poppler and Bubblewrap from apt plus a pinned `tex-fmt` release. `current-from-tug`
  installs the current TeX Live release from tug.org under `/usr/local/texlive`, which
  the Linux sandbox accepts as a system prefix: scheme small without documentation or
  sources, plus the packages the live tests need (those of the macOS job, the XeTeX and
  LuaTeX engines, and the recommended LaTeX, font and bibtex-extra collections that the
  apt leg gets from its packages), about 280 MB in all. It runs the installer only after
  checking its SHA-512 and the signature of that hash by the TeX Live signing key, whose
  primary fingerprint the workflow pins, and its install step has a timeout of 25
  minutes. It uses the same Poppler, Bubblewrap and `tex-fmt` as the apt leg.
  Linux-only cases include the Bubblewrap isolation test and the prepare smoke.
  The apt leg first passed on 2026-10-12. What the documentation says about Linux rests
  on this job, so a failure is a real result that must not be ignored: fix the
  cause or correct those statements. On Ubuntu 24.04 it sets
  `kernel.apparmor_restrict_unprivileged_userns=0` on the disposable runner, a
  CI setting that users must decide on for their own hosts (see
  [installation](installation.md#linux)).

When a weekly run fails, the `alert-on-scheduled-failure` job opens an issue titled
"Scheduled CI run failed", or comments on the one that is open, and names the failed
jobs and the run. GitHub notifies only the person who last edited a cron line, so without
that issue nobody else hears of a failure. The job is the only one with `issues: write`
and checks out no code. Close the issue when the cause is fixed.

GitHub disables the scheduled runs of a public repository after 60 days without activity
in it, such as a commit or a pull request. The workflow then shows as disabled in the
Actions tab and no run fails, so the alert job above never fires and the weekly live jobs
stop until someone enables the workflow again. After a quiet spell, check that the Tests
workflow shows a scheduled run from the last week; a commit to the default branch keeps
the repository active, and **Enable workflow** in the Actions tab restarts a disabled
schedule.

Every third-party action in every workflow is pinned to a commit SHA, and
Dependabot (`.github/dependabot.yml`) proposes a grouped update each week. The
[Release workflow](https://github.com/NicolasSchuler/fledge/actions/workflows/release.yml)
runs the unit tests, then builds and publishes to PyPI; see [release to PyPI](#release-to-pypi).

To run Fledge on a paper repository rather than on Fledge itself, see
[check your paper in CI](continuous-integration.md).

### Link check

The [Link check workflow](https://github.com/NicolasSchuler/fledge/actions/workflows/linkcheck.yml)
runs `sphinx -b linkcheck` every Monday and when started by hand, with the same locked
`docs` extra as the Deploy documentation workflow. It fetches every external link of the
pages and checks its anchor, except on github.com, which draws its anchors with JavaScript
(the `linkcheck_*` settings in `docs/conf.py`). It fails when a link is broken or still
times out after three tries, and its job summary lists the broken, timed-out and
redirected links. It runs on no push or pull request, so it never blocks one, and the
Tests workflow's alert job does not watch it: GitHub notifies only the person who last
edited its cron line. Fix a broken link in a hand-written page at once. A link in a
generated block comes from a rule's reference in `src/`: fix it there and regenerate. A
site that is down for a day usually needs nothing.

## Release to PyPI

Fledge's distribution is named `fledge-latex`, and the user documentation installs it
from PyPI (`pipx install fledge-latex`). The PyPI
project named `fledge` is an unrelated project, which is why the distribution has
a different name from the command. The `fledge` and `latex-prep` commands and the `latexprep` module are
unchanged. The Release workflow uses PyPI trusted publishing (OpenID Connect), so
no PyPI token is stored in GitHub. The first upload is version 0.5.0. The tags before
it were never uploaded, and their README installs from GitHub, which PyPI would keep
showing: never publish a GitHub release from one of them.

### One-time setup

Before the first upload, set up publishing once:

1. On PyPI, sign in to the account that should own the project, which should have
   two-factor authentication enabled. Open the account menu, choose
   **Publishing**, and add a new **pending publisher** for GitHub Actions with
   these values:

   | Field | Value |
   | --- | --- |
   | PyPI project name | `fledge-latex` |
   | Owner | `NicolasSchuler` |
   | Repository name | `fledge` |
   | Workflow name | `release.yml` |
   | Environment name | `pypi` |

2. On GitHub, open **Settings → Environments** for the repository and create an
   environment named `pypi`. Adding yourself as a required reviewer makes every
   release wait for your approval before it uploads.

A pending publisher does not reserve the name, and the project does not exist
until the first release uploads. Someone else could register `fledge-latex`
first, so publish soon after registering. The first successful upload creates the
project and turns the pending publisher into an ordinary one, which then belongs to
the project: if the repository, the workflow or the environment is renamed, change it
in the project's publishing settings on PyPI.

### Each release

1. Set the new version in `__version__` in `src/latexprep/__init__.py`, the only
   place it is defined: `pyproject.toml` reads it through
   `[tool.setuptools.dynamic]`, and `fledge --version` reports it. Give the
   version's heading in `CHANGELOG.md` its release date. The workflow
   (`python scripts/release_checks.py version`) refuses to build if the version
   is defined anywhere else or if the release tag is not `v` followed by that version.
   Remove the notes "New after Fledge X.Y.Z: ..." that mark sections the previous
   release lacked (`git grep -n "New after Fledge" docs`); the documentation site's
   banner goes with them, and a test fails while a note names a version other than
   `__version__`.
2. In the same commit, update what the README and the docs install, so that the tag
   and the PyPI page carry it. PyPI shows the README of each upload as the project
   description and never changes it. `tests/architecture/test_docs.py` fails while an
   install line (`fledge.git@vX.Y.Z`, `--branch vX.Y.Z`, `fledge-latex==X.Y.Z`), a
   `README.md` raw image tag, a tag in backticks in README.md, docs/ or the agent
   skill, or the version placeholder in `.github/ISSUE_TEMPLATE/bug_report.yml` names
   another version than `__version__`. In README.md:

   - the install line is `pipx install fledge-latex`, not a GitHub tag;
   - the check count matches the release: 'more than 300 checks' since 0.5.0;
   - the logo and hero image URLs name the new tag, so the PyPI page keeps the images
     of its own release (they load once the tag is pushed);
   - the version and Python badges are the PyPI badges,
     `https://img.shields.io/pypi/v/fledge-latex` and
     `https://img.shields.io/pypi/pyversions/fledge-latex`, not a fixed text.

   The installation guide, the [editor guide](editor-integration.md)
   (`"fledge-latex[lsp]"`) and the agent skill install `fledge-latex` from PyPI; the
   CI recipe pins the new version (`fledge-latex==X.Y.Z`). The macOS installer still
   runs from a clone of a tag; its `git clone --branch vX.Y.Z` lines name the new
   tag.
3. Merge to `main` and wait for the Tests workflow to pass. Run the live jobs
   from the Actions tab when the release depends on them.
4. Optional dry run: on the Release workflow page choose **Run workflow** on
   `main`. It builds the source archive and wheel, installs the wheel into a fresh
   environment and checks `fledge --version`, the offline example, `fledge lsp` without
   `pygls`, and the packaged presets (`python scripts/release_checks.py wheel dist`).
   It then unpacks the source archive and runs `tests/architecture/test_docs.py`,
   `tests/architecture/test_editor_extension.py` and
   `tests/architecture/test_packaging.py` from it
   (`python scripts/release_checks.py sdist dist`). It uploads the files as the
   `python-distributions` artifact, but never publishes.
5. Create a GitHub release: choose or create the tag `vX.Y.Z` on `main` and
   publish the release. Publishing starts the workflow, which verifies the tag,
   builds, tests the wheel and the source archive as in the dry run, and then
   uploads to PyPI from the `pypi` environment. Approve the deployment if you added
   a reviewer. With a tag, `python scripts/release_checks.py version --tag vX.Y.Z`
   also refuses a README that installs from GitHub (`fledge.git@v` or `--branch v`),
   says 'not on PyPI' or 'from the next release', or has a relative link or image,
   which the PyPI page cannot resolve.
6. Check the result in a clean environment: `pipx install fledge-latex==X.Y.Z`,
   then `fledge --version`.

PyPI never accepts a replacement for a file it already has. If a release is
wrong, fix the problem and publish a new version; yank the bad one on PyPI if
needed.

## Agent skill

`skills/fledge/SKILL.md` is the Agent Skill described in
[use Fledge from an AI agent](agents.md). A test checks that every command and
option it names exists in the CLI, so update the skill together with CLI changes.

## Build local distributions

```sh
python -m build
```

This creates a wheel and source archive in `dist/`; it does not publish them.
The wheel installs the CLI. The source archive also carries the documentation,
examples, tests, agent skill, architecture, requirements, changelog and the scripts, so it can be
used to build these docs and run the documented source checks. It also includes
the opt-in macOS installer; installer tests use controlled commands, not native
Homebrew or MacTeX installation. To test the built files as the Release workflow
does, run `python scripts/release_checks.py wheel dist` and
`python scripts/release_checks.py sdist dist`; the second needs network access to
install the dependencies.

## Design and planning references

The requirements and the parallel execution design are historical design
records: they explain why Fledge is built as it is, were written on 6 to
12 October 2026, and are not updated with the code.

- {download}`Architecture <../architecture.md>`: component responsibilities,
  stage boundaries, isolation, and parallel execution design, including future
  interface work.
- {download}`Requirements <../requirements.md>`: the original product requirements
  and acceptance criteria (historical design record); use
  [how Fledge works](workflow.md) and the [technical reference](workflow-reference.md)
  for current scope.
- [Check backlog](check-backlog.md): implemented subsets, partial behavior,
  outstanding implementation, and missing validation.
- [Parallel execution design](parallelization-plan.md): rationale and acceptance
  criteria of the scheduler work, with the starting seams it replaced (historical
  design record).
- [Bounded benchmark](parallelization-benchmark.md): recorded local synthetic
  measurements and their limits.

`fledge rule CODE` explains a check's scope, activation, applicable commands,
reviewability and optional tools; `fledge rule CODE --json` also lists the
behavioral tests associated with each check.

## Extend an implemented check

Follow the current option and dispatch paths rather than treating the design
documents as an implemented plugin API. A check usually needs its typed options in
`core/options/`, family rule metadata in `core/rules/`, and execution dispatch to agree.
Every option dataclass field must have a Google-style `Attributes:` docstring entry
(enforced by `scripts/generate_check_docs.py` and `tests/architecture/test_docs.py`).
The per-rule facts are fields of the rule itself: `mandatory` for a guard that check
selection never removes, `reviewable` when a reviewed exception may target it,
`not_checked_area` for an opt-in area that a run reports as not checked, `optional_tools`
naming any optional external executables the check invokes, `tuning_settings` linking
secondary tuning fields, and `triggers` (`SettingTrigger` entries) declaring which
option fields activate an opt-in check or mandatory transform guard.
{download}`workflow/check_policy.py <../src/latexprep/workflow/check_policy.py>` and
{download}`workflow/rule_catalogue.py <../src/latexprep/workflow/rule_catalogue.py>` derive
check-selection projection, command applicability and catalogue activation directly from
`Rule` metadata.

Add an explicit code, descriptive title, scope and fix text to the applicable
data-only `*_rules.py` module, registered by
{download}`core/rules/rules.py <../src/latexprep/core/rules/rules.py>`. Codes are never reused. A name that a finding
carries but that describes the run or the tool environment rather than the manuscript
belongs in `OPERATIONAL_RULE_NAMES` instead; a test fails for an emitted name that is
neither catalogued nor operational. Link
the rule to a unit test that runs the actual checker on a meaningful fixture and
asserts both the code and the intended behavior; `tests/architecture/test_rules.py` runs every linked
test and fails when it builds no finding of the rule. Include a valid counterpart, a
violating case, and an unavailable or ambiguous evidence case when applicable. The valid
counterpart is the clean case: mark the test `@clean_case("CODE")` (see "Test structure
and seams"), or have a linked test build a passed result, because the same test fails for
a check with neither.
Reuse an existing behavior test when it already proves the contract; do not add
a test that only constructs a `Finding`. Keep evidence types and failure states
intact when changing execution order, and check scheduling and serial/parallel
equivalence separately from rule behavior.

After changing a rule, setting, preset or optional tool, regenerate the derived
documentation with `python scripts/generate_check_docs.py`. It updates the
families, catalogue and operational-diagnostics tables in `docs/checks.md`, the
complete `docs/settings-reference.md`, the preset summary in
`docs/configuration.md`, the suggestions table in `docs/reports.md`, and the
optional-tools table in `docs/workflow-reference.md`. `tests/architecture/test_docs.py`
and `scripts/generate_check_docs.py --check` fail while any generated section is
stale; generated blocks are never edited by hand.

`latexprep` is organized into a two-dimensional subpackage hierarchy, and
[the module map](modules.md) assigns each module to its vertical layer and horizontal slice
with a one-line responsibility. A module imports from its own layer and the layers below it,
`workspace`/`tex`/`runtime` never cross-import, the eight `checks/*` slices are isolated,
only `cli` imports `click` or `rich`, and `cli` calls `workflow` only through its facade;
`tests/architecture/test_module_boundaries.py` reads every import and fails on boundary
violations, cycles, and when `tests/module_layers.py` and the tables of the module map
disagree. Add a new module to both.

The job workflow starts at `run_job` in
{download}`workflow/job_runner.py <../src/latexprep/workflow/job_runner.py>`, which validates the request,
dispatches the command and publishes the result.
{download}`workflow/document_run.py <../src/latexprep/workflow/document_run.py>` carries one
document through analysis, baseline, staged transformations and verification.
{download}`workflow/document_tasks.py <../src/latexprep/workflow/document_tasks.py>` defines
the shared stage names, source results and verification inputs.
{download}`workflow/source_tasks.py <../src/latexprep/workflow/source_tasks.py>` and
{download}`workflow/pdf_tasks.py <../src/latexprep/workflow/pdf_tasks.py>` construct the
checks for the original document and the archive extraction.
{download}`workflow/document_backends.py <../src/latexprep/workflow/document_backends.py>`
adapts build and PDF calls and checks the evidence they return.
{download}`workflow/multi_document.py <../src/latexprep/workflow/multi_document.py>` runs
configured `workflow.documents`; and
{download}`workflow/publication.py <../src/latexprep/workflow/publication.py>` writes verified
outputs. Around them,
{download}`workflow/task_reporting.py <../src/latexprep/workflow/task_reporting.py>` writes task
results, builds and selections into the report,
{download}`workflow/document_builds.py <../src/latexprep/workflow/document_builds.py>` schedules
the baseline and runs staged rebuilds and repeat baselines,
{download}`workflow/package_verification.py <../src/latexprep/workflow/package_verification.py>`
archives, re-extracts and re-checks the package, and
{download}`workflow/main_selection.py <../src/latexprep/workflow/main_selection.py>` chooses the
main file. To add a source check, add an entry in `SOURCE_CHECK_SPECS` in
`source_tasks.py` and one in `TaskName` in `document_tasks.py`. It then runs on
the original sources and again on the final extraction.

Small modules under the job workflow each own one concern and import nothing
above them. {download}`core/errors.py <../src/latexprep/core/errors.py>` defines the
expected failures: `PreparationError`, `RequestError`, and the kinds callers act
on, `ToolUnavailableError` (the missing `tool`), `SettingsError` (the `settings`
at fault) and `SandboxRefusedError`. Branch on these types and attributes, never
on the wording of a message. Raise them only for problems a researcher can fix;
a violated internal contract raises `ValueError` or `RuntimeError`, which
`defects.is_expected_failure` reports as a defect. Per-item failures are
findings; only `PreparationError` aborts a job. A check that cannot examine one
file, URL or entry reports a finding (or a gap in its evidence) and the run
continues. An exception that a module uses to stop its own work, such as the
BibTeX parser's, the transport's `NetworkFailure` or a bibliography proposal's
`ProposalBlocked`, is not a `PreparationError`: it never leaves its feature's
modules and is turned into a finding at their boundary.
{download}`core/findings.py <../src/latexprep/core/findings.py>` defines `Finding`,
{download}`core/report.py <../src/latexprep/core/report.py>` the `Report`, `RedactedReport`
and `Outcome` (with CLI process exit codes mapped separately in
{download}`cli/exit_codes.py <../src/latexprep/cli/exit_codes.py>`), and
{download}`core/setting_choices.py <../src/latexprep/core/setting_choices.py>` the closed
values that settings accept. For concurrency,
{download}`core/cancellation.py <../src/latexprep/core/cancellation.py>` holds the
cooperative-cancellation helpers (modules that parse files import it, never the
scheduler),
{download}`core/resource_budget.py <../src/latexprep/core/resource_budget.py>` the shared
CPU, memory and tool-class reservations,
{download}`workflow/scheduler.py <../src/latexprep/workflow/scheduler.py>` the dependency
scheduling of tasks, and
{download}`runtime/process_control.py <../src/latexprep/runtime/process_control.py>` the start
and kill helpers for child processes.

Diagnostic output goes through `logging`, never `print`. A module that reports its progress
declares `logger = logging.getLogger(__name__)` and logs with lazy `%` arguments
(`logger.debug("task %s: start", name)`; Ruff's `G` rules reject f-strings). Log at DEBUG,
and at INFO only what an investigator should notice, such as a limit that stopped a tool.
A message names tools, hosts, task names and counts, never a path, a URL, a query string
or a contact address, and never an exception's text when that may contain one. The
library configures nothing: `latexprep/__init__.py` gives the package logger a
`NullHandler`, and the command line attaches one stderr handler for the length of a
command when `--debug` or `FLEDGE_DEBUG=1` asks for it
({download}`cli/diagnostic_logging.py <../src/latexprep/cli/diagnostic_logging.py>`). That handler
prints the time since start, the module name and the message, replaces the home and
temporary directories as reports do, and leaves stdout to the report. A program that
embeds Fledge as a library and wants the records attaches its own handler to the
`latexprep` logger. See the [diagnostic log](troubleshooting.md#diagnostic-log) for the
user's side.

Option dataclasses validate in `__post_init__` with the kit in
{download}`core/options/option_config.py <../src/latexprep/core/options/option_config.py>`, which also
converts TOML tables into those classes. `validate_scalars` checks every boolean,
integer, number and `Literal` field against its annotation and the limits in the
class's `FIELD_BOUNDS`; `require_unique_strings`, `require_text`, `require_pairs`
and their siblings check lists and text. A wrong type and an out-of-range value
therefore give the same message, which names the key as a settings file spells it
and states the accepted range. Write each limit once, as a named constant with its
unit, and build the message from it rather than repeating the number.

For normal preparation, online checks run once on the fresh archive extraction;
source inspection and dry runs use the initial snapshot. All documents share
one request budget for the job. Each document reports its own requests and
coverage. Test both the shared limit and the individual reports with a fake
transport, making the inspected content and stage explicit.

Pass `progress=JobProgress(receive)` to `run_job` to receive a `ProgressEvent`
for each announcement, start, finish and cancellation. Import both types from
`latexprep.workflow`. Use the document and stage names to track concurrent
work. The terminal chooses the wording and which events to show. Passing a
plain callback still delivers strings.

An adapter that wraps a command runner must forward its `launch_capabilities`
unchanged. This keeps the same registry of sealed Biber executables and the
same veraPDF JVM resolver. Scripted runners can explicitly return empty
`LaunchCapabilities()` to avoid looking up installed tools.

Execution uses a shared whole-job deadline alongside per-tool limits. Per-task
timeout and artifact descriptors remain design goals. PDF measurements are still parsed by each check
that reads them. Checkers that read TeX source share three public modules:
{download}`tex/tex_lexer.py <../src/latexprep/tex/tex_lexer.py>` provides the bounded
lexical subset (commands and their argument groups, comment and verbatim
masking),
{download}`tex/tex_spans.py <../src/latexprep/tex/tex_spans.py>` the spans of definitions
and conditionals and whether a command runs where it stands, and
{download}`tex/source_graph.py <../src/latexprep/tex/source_graph.py>` builds the literal
dependency graph of one selected main file with `SourceGraph.build`. The graph
is split by concern: `source_loading.py` reads and lexes a file within the byte and
command budgets, `source_command_checks.py` judges its commands,
`source_resolution.py` turns a file name into a project file,
`tex_installation.py` asks the TeX installation, through `kpsewhich`, for a file
that a bare name may mean, and
`source_file_commands.py` holds the command tables they share. Reports about a graph
are in `source_analysis.py` (roots, dependencies, lint) and `flat_layout.py` (flat-layout
plans).
{download}`tex/expanded_document.py <../src/latexprep/tex/expanded_document.py>` splices
that graph into one document whose offsets map back to file and line
(`expand_document`), and
{download}`tex/literal_text.py <../src/latexprep/tex/literal_text.py>` holds the shared
command tables and plain-text reading used by manuscript, author-record and
submission-text checks. The vocabularies those readers have in common (TeX file
suffixes, math markers, macro-definition and citation commands) are in
{download}`tex/tex_commands.py <../src/latexprep/tex/tex_commands.py>`, and the wording of
unfinished-work and private-note markers is in
{download}`tex/comment_markers.py <../src/latexprep/tex/comment_markers.py>`. Add a command
or phrase there, not as a private list in a check.
The checks of one job do not each read the project again:
{download}`tex/analysed_source.py <../src/latexprep/tex/analysed_source.py>` holds the graph
and expanded document of one project root and main file (`AnalysedSource`), builds
each on first use, and `JobContext.sources` hands the same one to every task that
reads that root, however many threads ask. A check accepts it as an optional
`analysed` argument and builds its own when it runs stand-alone; an analysis of
another root or main file is refused. It is read-only, so the transformations that
plan each edit on a staged copy that earlier edits changed (`source_transform`,
`bibliography_transform`, `flat_layout`) build their own graph.
{download}`core/text_safety.py <../src/latexprep/core/text_safety.py>` escapes untrusted text
for the terminal, HTML reports, CI annotations and one-line messages. Checks that
scan every supplied file use the bounded inventory and per-scan byte budget in
{download}`core/file_scan.py <../src/latexprep/core/file_scan.py>`, comment extraction in
{download}`tex/tex_comments.py <../src/latexprep/tex/tex_comments.py>`, and bounded redaction
in {download}`core/redaction.py <../src/latexprep/core/redaction.py>` and
{download}`core/finding_text.py <../src/latexprep/core/finding_text.py>`. Every read of a
project, build or bibliography file goes through `read_regular_file` or
`read_file_prefix` in {download}`core/file_safety.py <../src/latexprep/core/file_safety.py>`,
which opens the file without following a final link, checks the opened
descriptor and never reads past its limit; do not reopen a file with
`Path.read_bytes` after checking its size. Path rules live in
{download}`core/path_safety.py <../src/latexprep/core/path_safety.py>`:
`is_relative_posix_path` validates a project-relative name with explicit options
(normalized spelling, whether `.` is allowed, how unusual characters are treated,
a per-segment pattern), and `is_contained` and `is_link_free_regular_file` decide
containment. The byte units and the few limits that several modules share are in
{download}`core/limits.py <../src/latexprep/core/limits.py>`; a limit that one module uses
stays beside its code. Bibliography checks,
transformations and online lookups share the bounded BibTeX reader in
{download}`tex/bibtex_syntax.py <../src/latexprep/tex/bibtex_syntax.py>`, the one loader
of declared .bib files (`read_declared_bibliographies`, with typed problems and
byte budgets) in
{download}`tex/bibliography_files.py <../src/latexprep/tex/bibliography_files.py>`, which
reuses the parses kept by a shared analysis (`AnalysedSource.bib_files`), so that each
file is parsed once for every check of a job that reads the same tree, the
index of entries and their reach in
{download}`checks/bibliography/index.py <../src/latexprep/checks/bibliography/index.py>` and the
literal citation graph of the selected main file in
{download}`tex/citation_graph.py <../src/latexprep/tex/citation_graph.py>`
(`build_citation_graph`). The offline preprint suggestion and the online
published-version check ask the same preprint detector, in
{download}`tex/bibliography_preprints.py <../src/latexprep/tex/bibliography_preprints.py>`.
The online checks live in `checks/online/`. Their dependencies start with
`core/options/online_options.py` (settings and endpoint validation),
`outcomes.py` (request outcomes and network errors), `public_url.py`
(which addresses may be requested, including loopback-only LanguageTool URLs), `pinned_dns.py` (resolution in a disposable
child), `http_wire.py` (the HTTP/1.1 bytes, testable on a `StreamReader`),
`http_session.py` (the client, with `resolver` and `transport` seams that
tests replace), `crossref.py` and `providers.py` (typed Crossref, DataCite, OpenAlex and DBLP replies), `comparison.py`, `inputs.py`, `findings.py` (the
wording of findings and next steps), `languagetool.py` (`NET010` LanguageTool Plus/server prose checks) and `checks.py` (the orchestrator). No test needs a
network.
PDF checkers share a few modules. {download}`checks/pdf/tools.py <../src/latexprep/checks/pdf/tools.py>`
holds the tool session that freezes the inputs and runs each Poppler, qpdf or MuPDF
command in its own directory, the one argument builder for each tool command, the
preflight (document, properties and page count) that marks every configured rule
unavailable when it fails, and `ToolMeasurement`, the one way a command's output becomes
findings or, when it cannot be read, inconclusive ones. The parsers for Poppler and
MuPDF output are in {download}`checks/pdf/tool_output.py <../src/latexprep/checks/pdf/tool_output.py>`,
the qpdf object graph is {download}`checks/pdf/qpdf_graph.py <../src/latexprep/checks/pdf/qpdf_graph.py>`,
page, color and render-size arithmetic is
{download}`checks/pdf/geometry.py <../src/latexprep/checks/pdf/geometry.py>`, and the builders for
measurement and unavailable-evidence findings are
{download}`core/measurement_findings.py <../src/latexprep/core/measurement_findings.py>`. The
option schema of the configured measurements is
{download}`core/options/pdf_check_options.py <../src/latexprep/core/options/pdf_check_options.py>`, and the
`pdf.*` rule names are the `PdfRule` enum in
{download}`core/rules/pdf_rule_names.py <../src/latexprep/core/rules/pdf_rule_names.py>`. A session remembers
each completed read-only measurement by its arguments, so two checks that need the same
output run the tool once. The check groups of one PDF in a pipeline run
({download}`workflow/pdf_pipeline.py <../src/latexprep/workflow/pdf_pipeline.py>`) go further:
they share one `SharedPdfSession`, which freezes the PDF on first use and hands each group
a view with its own working directory and its own tool record over one shared memo, so a
read-only measurement runs once per PDF for the whole run. The memo keeps the output of
each distinct read-only command (at most the runner's output limit each) until the run
ends and then releases it; renders are never kept. Each group entry point takes
`session=` and works unchanged without it. Each PDF adapter module states the external tools of its
configured checks (`required_pdf_check_tools`, `required_artwork_tools`,
`required_structure_tools`, `required_inspection_tools`, `COMPARISON_TOOLS`), and
`fledge doctor` unions them.
Binary image handling sits in two leaf modules that import no tool, runtime or
scheduler code:
{download}`core/png_support.py <../src/latexprep/core/png_support.py>` (the PNG encoder,
validator, strict chunk walker and header reader) and
{download}`core/raster_pixels.py <../src/latexprep/core/raster_pixels.py>` (the bounded PNM
reader and the ink, extrema and changed-pixel analysis, which use only
C-speed byte operations). Sharing further parsed
evidence between checkers is a future maintenance tradeoff; extending a check does
not require a new plugin framework.

```{toctree}
:hidden:

writing-docs
modules
check-backlog
parallelization-benchmark
```
