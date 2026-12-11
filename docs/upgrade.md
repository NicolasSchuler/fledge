# Upgrade Fledge

How you upgrade or remove Fledge depends on how you [installed it](installation.md).
Before an upgrade, read the [changelog](changelog.md) for changes that need you
to act, and the [renamed settings](#upgrade-renamed-settings) and
[report schema changes](#report-schema-changes) below.

(upgrade-with-pipx-or-uv)=
## pipx or uv

To upgrade to the newest release:

::::{tab-set}
:sync-group: installer

:::{tab-item} pipx
:sync: pipx

```sh
pipx upgrade fledge-latex
```

:::

:::{tab-item} uv
:sync: uv

```sh
uv tool upgrade fledge-latex
```

:::
::::

Before version 0.5.0, Fledge was installed from a release tag on GitHub, and such an
installation stays on its tag when you upgrade it. Install the release from PyPI over
it with `--force`:

::::{tab-set}
:sync-group: installer

:::{tab-item} pipx
:sync: pipx

```sh
pipx install --force fledge-latex
```

:::

:::{tab-item} uv
:sync: uv

```sh
uv tool install --force fledge-latex
```

:::
::::

To upgrade the [development version](installation.md#install-development-version),
run its install command again. To remove Fledge:

::::{tab-set}
:sync-group: installer

:::{tab-item} pipx
:sync: pipx

```sh
pipx uninstall fledge-latex
```

:::

:::{tab-item} uv
:sync: uv

```sh
uv tool uninstall fledge-latex
```

:::
::::

(upgrade-macos-installer)=
## macOS installer

The installer refuses to install over an existing installation. To upgrade,
uninstall, then run the [installer](installation.md#macos-installer) from the
newer source, such as a clone of the newer tag.

To uninstall, run the installer from your copy of the source with `--uninstall`,
first as a preview:

```sh
bash install.sh --uninstall --dry-run
bash install.sh --uninstall
```

Use the same `--prefix` and `--bin-dir` as for the installation; `--yes` skips the
prompt. Uninstalling removes an existing installation folder only when the
installer's `.fledge-installer` marker is inside it, and removes the launcher only
when it runs that folder; otherwise nothing is removed.

It refuses a symlinked installation folder or one that contains your home folder.
It leaves Homebrew, TeX, Poppler, shell files and your projects untouched.

(migrating-from-latex-prep)=
## Migrating from latex-prep

Fledge was previously named `latex-prep`. Existing setups keep working:

- The `fledge-latex` distribution also installs a `latex-prep` command. The
  macOS installer exposes only `fledge`.
- Settings files named `.latex-prep.toml` and `latex-prep.toml`, and the
  `[tool.latex-prep]` table in `pyproject.toml`, are still read. In one folder
  the order is `.fledge.toml`, `fledge.toml`, `.latex-prep.toml`, `latex-prep.toml`
  and then `pyproject.toml`, so a leftover `latex-prep.toml` shadows a
  `[tool.fledge]` table beside it (see
  [discovery and precedence](configuration.md#discovery-and-precedence)). A
  `pyproject.toml` with both `[tool.fledge]` and `[tool.latex-prep]` is an error.
- Formatter-off markers with the `latex-prep` prefix are still accepted.
- The installer leaves installations under the former name untouched.
- For development, `LATEX_PREP_RUN_INTEGRATION=1` and
  `LATEXPREP_RUN_SANDBOX_TESTS=1` still enable the live tests.
- Do not install the former `latex-preparation` distribution next to
  `fledge-latex`: both provide the `latexprep` module. Use a fresh Python
  environment, or remove it with `python -m pip uninstall latex-preparation`.
- Before version 0.3.0, installations from a source checkout were registered as
  `fledge`. Remove such an installation with `python -m pip uninstall fledge`
  before installing `fledge-latex` into the same environment. The `fledge`
  package on PyPI is an unrelated project.

(upgrade-renamed-settings)=
## Renamed settings

Three settings have clearer names. Their former names still work, but one settings
file or preset must not use both names of a setting. Reports record the current
names.

| Former name | Current name |
| --- | --- |
| `format` | `apply_formatting` (the `--format` option is unchanged) |
| `pdf_artwork` | `rendered_pdf_artwork`: artwork checks of the final PDF |
| `figure_artwork` | `included_figure_artwork`: artwork checks of each included PDF figure |

(report-schema-changes)=
## Report schema changes

A script that reads the [JSON report](report-format.md#the-json-report) may need
a change when its `schema_version` increases:

- **Version 3** added the outcome `internal_error` (exit code 70) and the
  severity `suggestion`. Runs that Fledge could not check, such as a missing
  tool, a timeout or an ambiguous main file, moved from `blocked` to `error`.
- **Version 2** renamed the finding fields `evidence` to `evidence_kind` and
  `suggestion` to `next_step`, and added `incomplete`. Hyphenated rule names
  such as `source-edit-marker` became dotted names such as
  `source.edit_marker`. `settings` records `format`, `pdf_artwork` and
  `figure_artwork` under their [current names](#upgrade-renamed-settings). In
  `fledge doctor` reports, a rejected request became `execution.request` and an
  internal error `execution.internal`; they were `configuration.invalid` and
  `execution.error`.

Next: after an upgrade, [check your setup](doctor.md) again with `fledge doctor`.
