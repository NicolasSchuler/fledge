# Install Fledge

Fledge is a Python 3.11+ command-line tool. Building a paper (`check` and
`prepare`) also needs TeX and Poppler; see [Tools](#tools).

| System | Route |
| --- | --- |
| macOS | The [installer](#macos-installer), which also sets up TeX and Poppler, or [pipx or uv](#install-with-pipx-or-uv) if you have them |
| Linux | [pipx or uv](#install-with-pipx-or-uv), plus the [Linux packages](#linux) |
| Windows | [WSL 2](#windows) with the Linux route |

(macos-installer)=
## macOS installer

The installer runs from a copy of Fledge's source. Clone a release tag (here
`v0.4.0`; the [tags page](https://github.com/NicolasSchuler/fledge/tags) lists
the newest), then preview the plan and install:

```sh
git clone --branch v0.4.0 https://github.com/NicolasSchuler/fledge.git
cd fledge
bash install.sh --dry-run
bash install.sh
```

An extracted source distribution works the same way.

The installer reuses tools you already have, shows its plan and asks before
changing anything. It supplies Python 3.11+, `latexmk`, pdfLaTeX, BibTeX and
Poppler as needed. If TeX is absent, the plan includes MacTeX without GUI apps
(`mactex-no-gui`), a multi-gigabyte installation that can require administrator
access. A conflicting partial TeX installation stops with advice instead of being
replaced. Homebrew is needed only when tools are missing; the installer does not
install Homebrew itself.

Fledge goes into `~/.local/share/fledge`, and the launcher is
`~/.local/bin/fledge`. The installer refuses an existing prefix or launcher,
including a symlink, and edits no shell files. **If `~/.local/bin` is not on your
`PATH`, type `~/.local/bin/fledge` wherever these pages show `fledge`.** The
launcher's own `PATH` contains only the detected tool directories, fallback
directories and system directories, so a virtual environment active in your shell
does not leak into builds.

| Option | Purpose |
| --- | --- |
| `--dry-run` | Preview; make no changes |
| `--yes` | Accept the displayed plan without a prompt |
| `--with-optional` | Also install missing `qpdf`, MuPDF tools and `tex-fmt` |
| `--prefix DIR --bin-dir DIR` | Choose installation and launcher directories |
| `--uninstall` | Remove the installation directory and launcher; works with `--dry-run` and `--yes` |

## Upgrade or uninstall

```sh
bash install.sh --uninstall --dry-run
bash install.sh --uninstall
```

Use the same `--prefix` and `--bin-dir` as for the installation. Uninstalling
removes an existing prefix only when the installer's `.fledge-installer` marker
is inside it, and removes the launcher only when it runs that prefix; otherwise
nothing is removed. It refuses a symlinked prefix or one containing your home
directory, and it leaves Homebrew, TeX, Poppler, shell files and your projects
untouched. To upgrade, uninstall, then run the installer from the newer source,
such as a clone of the newer tag.

(install-with-pipx-or-uv)=
## Install with pipx or uv

Fledge is not on PyPI yet; a release there, as `fledge-latex`, is planned. Until
then, install a release tag straight from GitHub into its own environment with
either tool. Both need Git:

::::{tab-set}
:sync-group: installer

:::{tab-item} pipx
:sync: pipx

```sh
pipx install "git+https://github.com/NicolasSchuler/fledge.git@v0.4.0"
```

:::

:::{tab-item} uv
:sync: uv

```sh
uv tool install "git+https://github.com/NicolasSchuler/fledge.git@v0.4.0"
```

:::
::::

Then check that the command runs:

```sh
fledge --version
```

Replace `v0.4.0` with the newest tag on the
[tags page](https://github.com/NicolasSchuler/fledge/tags). This installs the
`fledge` command, and `latex-prep` for older scripts. It does not install TeX or
Poppler; add them as described under [Tools](#tools), and for [Linux](#linux)
and [Windows](#windows) below. The command finds them through your shell's
`PATH`, unlike the macOS installer's launcher, which saves the tool directories
it detected. To upgrade, run the same command with the newer tag and `--force`.
To remove Fledge, use `pipx uninstall fledge-latex` or
`uv tool uninstall fledge-latex`.

The language server that shows findings in an editor (`fledge lsp`) needs one more
package, which comes with the `lsp` extra; [see findings in your editor](editor-integration.md#install-the-server)
has the commands.

```{note}
New after Fledge 0.4.0: the language server. [Install the development version](#install-development-version)
to use it before the next release.
```

```{warning}
The PyPI package named `fledge` is an unrelated project, so `pip install fledge`
does not install this tool. Fledge's own distribution is named `fledge-latex`.
```

(install-development-version)=
## Install the development version

These pages describe the `main` branch, which can be ahead of the newest release. A
note that begins with "New after Fledge" marks what the newest release does not have
yet. To use those features now, install `main` instead of a tag, here with the `lsp`
extra for the [language server](editor-integration.md):

::::{tab-set}
:sync-group: installer

:::{tab-item} pipx
:sync: pipx

```sh
pipx install --force "fledge-latex[lsp] @ git+https://github.com/NicolasSchuler/fledge.git@main"
```

:::

:::{tab-item} uv
:sync: uv

```sh
uv tool install --force "fledge-latex[lsp] @ git+https://github.com/NicolasSchuler/fledge.git@main"
```

:::
::::

`--force` replaces an installed release. `main` is tested but not released, so it
changes between releases: run the command again to get the newest changes, or go
back to a release with the command of [Install with pipx or uv](#install-with-pipx-or-uv)
and `--force`. For the [macOS installer](#macos-installer), first
[uninstall](#upgrade-or-uninstall) a release you installed with it, then clone
without `--branch v0.4.0`, which checks out `main`.

## Manual installation from source

Use Python 3.11+ and install the external tools yourself:

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install .
fledge --help
```

For a wheel, use `python -m pip install /path/to/package.whl`. Installation
downloads Click and Rich unless local copies are available. The wheel contains
the CLI; the source archive also includes the installer, docs, examples, tests
and the [agent skill](agents.md).

Builds run in a sandbox: `sandbox-exec` on macOS, or Bubblewrap with working user
namespaces on Linux. Windows has no build sandbox. See
[limitations](limitations.md#platforms-and-tools) for what has been tested where.

(linux)=
## Linux

Fledge's Linux sandbox is tested in CI: a weekly job runs the live integration
tests under Bubblewrap on a GitHub-hosted Ubuntu 24.04 runner. Other
distributions are not tested. On Debian or Ubuntu, install the same base
packages as that job:

```sh
sudo apt-get install bubblewrap latexmk biber poppler-utils \
  texlive-latex-base texlive-latex-recommended texlive-fonts-recommended \
  texlive-bibtex-extra cm-super
```

`cm-super` provides the Type 1 versions of the standard text fonts. Without it,
an ordinary bullet list stops the build with "Font tcrm1000 at 600 not found",
because Fledge never generates bitmap fonts (see
[limitations](limitations.md)). Add `texlive-xetex` or `texlive-luatex` for those
engines, and the TeX Live packages your paper needs. `tex-fmt` is not packaged by Ubuntu; to use it, put a
[release binary](https://github.com/WGUNDERWOOD/tex-fmt/releases) in a system
directory such as `/usr/local/bin`.

Fledge refuses tools installed in your home directory or in the project, so use
distribution packages or another installation under `/usr`.

Ubuntu 24.04 can block unprivileged user namespaces with AppArmor
(`kernel.apparmor_restrict_unprivileged_userns=1`), and Bubblewrap needs them. If
the sandbox cannot start, Fledge blocks the build and never falls back to running
unsandboxed. Allowing user namespaces is a security decision for your host: relax
that setting, or add an AppArmor profile that permits `bwrap`. Fledge's own Linux
test job sets it to `0` only on its disposable runner.

(windows)=
## Windows

Fledge does not run on native Windows: the command stops before it starts,
because it relies on file locking that only macOS and Linux provide, and Windows
also has no build sandbox. Use WSL 2 with a Linux distribution such as Ubuntu
and follow the [Linux](#linux) instructions inside it, for every command. That
route has not been tested live.

(tools)=
## Tools

| Operation | Core tools |
| --- | --- |
| `inspect`, `bib check` | Python package only; with TeX installed, `kpsewhich` also confirms files that the TeX installation supplies |
| `submission-text`, `init`, `rules`, `rule` | Python package only |
| `lsp` | Python package with the `lsp` extra ([editor setup](editor-integration.md)); `kpsewhich` as for `inspect` |
| `check`, `prepare`, `doctor` | `latexmk`, the selected TeX engine and packages, the bibliography backend (BibTeX or [Biber](workflow-reference.md#biber-on-macos)), plus Poppler |
| PDF analysis and comparison | `pdfinfo`, `pdftotext`, `pdftoppm`, `pdffonts`, `pdfdetach`, `pdfimages` |

### Optional tools

An optional tool is needed only for the checks or transforms that use it. When a
configured check's optional tool is missing, `missing_optional_tools` (`fail`,
`warn` or `skip`; see [missing optional tools](configuration.md#missing-optional-tools))
controls how the gap is reported — a missing tool never counts as a pass. Fledge
never installs tools during a run.

```{note}
New after Fledge 0.4.0: most tools in this table, among them every prose tool with
the bundled `FledgeAcademic` Vale style and the `academic-prose` preset, and
`missing_optional_tools`. [Install the development version](#install-development-version)
to use them before the next release.
```

% Begin generated optional-tools: run scripts/generate_check_docs.py; do not edit by hand.

| Tool | Checks / transforms | Probed by `doctor` | Purpose |
| --- | --- | --- | --- |
| `biber` | `BIB119` | Yes | Biblatex `.bib` datamodel validation (`biber --tool --validate-datamodel`) and Biber builds |
| `chktex` | `CHK001` | Yes | LaTeX style linting reported as suggestions; see [lint with chktex](chktex.md) |
| `diction` | `STY402` | Yes | Opt-in wordiness and cliche checking (`prose_checks.linters = ["diction"]`) |
| `gs` | `PDF227`, `PDF228` | Yes | Ghostscript per-page CMYK total ink coverage and color-page inventory |
| `harper-cli` | `STY402` | Yes | Opt-in offline prose grammar and typo linting (`prose_checks.linters = ["harper-cli"]`) |
| `hunspell` | `STY402` | Yes | Opt-in dictionary-backed spell-checking (`prose_checks.linters = ["hunspell"]`) |
| `inkscape` | `PKG203` | Yes | Opt-in copy-only SVG-to-PDF conversion during `prepare` |
| `languagetool` | `STY402` | Yes | Optional offline LanguageTool CLI (`prose_checks.linters = ["languagetool"]`; see also `NET010` for LanguageTool Plus / server HTTP API) |
| `magick` | `PKG203` | Yes | ImageMagick raster figure optimization/downscaling during `prepare` |
| `mutool` | `PDF213`–`PDF216`, `PDF226`, `PDF229`, `PDF301`, `PDF304`–`PDF307`, `PDF309`, `PDF310`, `PDF313` | Yes | MuPDF paint and drawing traces (stroke width, color space, contrast, clipping, rich black, invisible text) |
| `pdftohtml` | `PDF202`–`PDF204`, `PDF231` | Yes | Poppler text geometry (rendered text size, printable text bounds, text overlap, stranded headings) |
| `proselint` | `STY402` | Yes | Opt-in editorial prose linting (`prose_checks.linters = ["proselint"]`) |
| `qpdf` | `PDF209`–`PDF211`, `PDF217`–`PDF224`, `PDF230`, `PDF308`, `PDF402`–`PDF405`, `PKG203` | Yes | PDF object, annotation, action, bookmark, transparency, link, structure-tree, integrity and figure optimization checks |
| `style` | `STY403` | Yes | Opt-in GNU `style` readability metrics and sentence alerts (`prose_checks.check_readability`) |
| `tex-fmt` | `FMT001`–`FMT004`, `FMT101`–`FMT103` | Yes | Read-only LaTeX formatting checks (`fledge fmt`) and opt-in formatting during `prepare` |
| `texcount` | `MAN023` | Yes | Opt-in manuscript word-count bounds (`manuscript_min_words` / `manuscript_max_words`) |
| `typos` | `STY402` | Yes | Opt-in prose typo linting (`prose_checks.linters = ["typos"]`) |
| `vale` | `STY402` | Yes | Opt-in offline Vale style-pack and vocabulary linting (`prose_checks.linters = ["vale"]`) |
| `verapdf` | `PDF406` | Yes | Opt-in ISO PDF/UA and PDF/A conformance validation (`pdf_checks.verapdf_profile`) |

% End generated optional-tools.

#### Notes on optional prose, figure and JVM tools

- **System prefix requirement:** Optional tools must be installed under a system
  or Homebrew prefix (for example `/opt/homebrew`, `/usr/local`, `/usr`, or
  `/Applications`), not in a `$HOME` virtualenv (`~/.local/bin`, `pipx`, or
  `~/.venv`), because the sandbox never grants execution from `$HOME`. Install
  `proselint` via Homebrew (`brew install proselint`) or your OS package manager.
- **Hunspell dictionaries:** On macOS, Homebrew `hunspell` ships without
  dictionaries; place `en_US.{dic,aff}` (and `en_GB.{dic,aff}` if needed) in
  `~/Library/Spelling` or `/Library/Spelling` (Fledge stages matching pairs from
  `~/Library/Spelling`, `~/.local/share/hunspell`, or `prose_checks.hunspell_dictionary_paths`).
- **Vale styles:** Fledge runs Vale offline (`--no-global`, never `vale sync`) and
  stages pure-YAML styles (such as `write-good` and `Google`) from a project
  `.vale.ini`, `prose_checks.vale_styles_path`, or `~/.local/share/vale/styles`.
  Styles that use Tengo `script:` rules are refused.
- **Bundled `FledgeAcademic` Vale style:** Fledge ships this style, and the
  `academic-prose` and `camera-ready` presets load it with
  `vale_styles = ["Vale", "FledgeAcademic"]`. Its rules suggest shorter forms
  for wordy and redundant phrases, hidden verbs (`HiddenVerbs`), phrasal verbs
  and idioms. They also flag promotional words (`Hype`), intensifiers, stacked
  hedges and negatives, and sentences that open with "There is" or with a bare
  "This", "That" or "It" (`BarePronoun`). Other rules catch "significant" with
  no statistic in the sentence, a float named by its position or with a
  lowercase numbered label, and bracketed placeholders such as `[citation needed]`.
  Four rules flag patterns common in machine-written prose: `EpigramContrast`,
  `CopulaInflation`, `NegatedParallel` and `SuperficialAnalysis`. `Placeholder`
  and `Positional` report at Vale's `warning` level, the others at `suggestion`.
  To switch a rule off, name it in `vale_rule_levels`. A project list replaces
  the preset's, so keep the preset's entry too:
  `vale_rule_levels = [["Vale.Repetition", "NO"], ["FledgeAcademic.BarePronoun", "NO"]]`.
  Most rules are adapted from MIT-licensed Vale packages, which
  `src/latexprep/vale_styles/FledgeAcademic/NOTICE` credits. The style is tested
  with Vale 3.30, and `BarePronoun` needs Vale 3.20 or later.
- **Java-based tools (`verapdf`, `languagetool`):** Install an OpenJDK package
  (for example `brew install openjdk` on macOS or `openjdk-21-jre-headless` on
  Debian/Ubuntu). Fledge launches the JVM directly without relying on macOS's
  `/usr/bin/java` stub. For the online LanguageTool Plus API (`NET010`), export
  `FLEDGE_LANGUAGETOOL_USERNAME` and `FLEDGE_LANGUAGETOOL_API_KEY` in your shell
  environment (never in `fledge.toml`).

## Migrating from latex-prep

Fledge was previously named `latex-prep`. Existing setups keep working:

- The `fledge-latex` distribution also installs a `latex-prep` command. The
  macOS installer exposes only `fledge`.
- Configuration files named `.latex-prep.toml` and `latex-prep.toml`, and the
  `[tool.latex-prep]` table in `pyproject.toml`, are still read. In one directory
  the order is `.fledge.toml`, `fledge.toml`, `.latex-prep.toml`, `latex-prep.toml`
  and then `pyproject.toml`, so a leftover `latex-prep.toml` shadows a
  `[tool.fledge]` table beside it (see
  [discovery and precedence](configuration.md#discovery-and-precedence)). A
  `pyproject.toml` with both `[tool.fledge]` and `[tool.latex-prep]` is an error.
- Formatter-off markers with the `latex-prep` prefix are still accepted.
- Installations under the former name are left untouched by the installer.
- For development, `LATEX_PREP_RUN_INTEGRATION=1` and
  `LATEXPREP_RUN_SANDBOX_TESTS=1` still enable the live tests.
- Do not install the former `latex-preparation` distribution next to
  `fledge-latex`: both provide the `latexprep` module. Use a fresh Python
  environment, or remove it with `python -m pip uninstall latex-preparation`.
- Before version 0.3.0, installations from a source checkout were registered as
  `fledge`. Remove such an installation with `python -m pip uninstall fledge`
  before installing `fledge-latex` into the same environment. The `fledge`
  package on PyPI is an unrelated project.

Next: [check your setup](doctor.md) with `fledge doctor`.
