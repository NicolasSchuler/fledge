# Install Fledge

Pick the route for your system:

| System | Route |
| --- | --- |
| macOS | The [installer](#macos-installer), which also sets up TeX and Poppler, or [pipx or uv](#install-with-pipx-or-uv) |
| Linux | [pipx or uv](#install-with-pipx-or-uv) and the [Linux packages](#linux) |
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

The installer reuses tools you already have, shows its plan and asks before
changing anything. It supplies Python 3.11+, `latexmk`, pdfLaTeX, BibTeX and
Poppler as needed. If TeX is missing, the plan includes MacTeX without its apps
(`mactex-no-gui`), several gigabytes that can require administrator access.
Homebrew is needed only when tools are missing; the installer does not install it.

Fledge goes into `~/.local/share/fledge` and the `fledge` command into
`~/.local/bin`. The installer edits no shell files. If your shell does not find
`fledge`, add that folder to your `PATH` and open a new terminal; until then, type
`~/.local/bin/fledge` wherever these pages show `fledge`.

```sh
echo 'export PATH="$HOME/.local/bin:$PATH"' >> ~/.zshrc
```

Then [check the installation](#check-the-installation) with `fledge doctor`.

:::{dropdown} Installer options and safeguards

| Option | Purpose |
| --- | --- |
| `--dry-run` | Preview; make no changes |
| `--yes` | Accept the displayed plan without a prompt |
| `--with-optional` | Also install missing `qpdf`, MuPDF tools and `tex-fmt` |
| `--prefix DIR --bin-dir DIR` | Choose installation and launcher folders |
| `--uninstall` | Remove Fledge; see [Upgrade Fledge](upgrade.md#upgrade-macos-installer) |

An unpacked source archive of a release works the same way as a clone. A partial
TeX installation that conflicts with the plan stops the installer with advice
instead of being replaced. The installer refuses an existing installation folder
or launcher, including a symlink. The launcher's own `PATH` holds only the tool
folders it detected, fallback folders and system folders, so a virtual
environment active in your shell does not leak into builds.
:::

(install-with-pipx-or-uv)=
## Install with pipx or uv

Install a release tag from GitHub with either tool. Both need Git and Python 3.11
or later:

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

Replace `v0.4.0` with the newest tag on the
[tags page](https://github.com/NicolasSchuler/fledge/tags). If your shell does
not find `fledge`, run `pipx ensurepath` or `uv tool update-shell` and open a new
terminal.

On Linux, add the [Linux packages](#linux) next. With TeX and Poppler in place
([tools](#tools)), [check the installation](#check-the-installation) with
`fledge doctor`.

```{warning}
Fledge is not on PyPI yet; a release there, as `fledge-latex`, is planned. The
PyPI package named `fledge` is an unrelated project, so `pip install fledge` does
not install this tool.
```

(linux)=
## Linux

Install TeX, Poppler and Bubblewrap, the build sandbox, from distribution
packages: Fledge refuses tools in your home folder or the project. On Debian or
Ubuntu, use the packages of Fledge's weekly test job on Ubuntu 24.04 (other
distributions are not tested):

```sh
sudo apt-get install bubblewrap latexmk biber poppler-utils \
  texlive-latex-base texlive-latex-recommended texlive-fonts-recommended \
  texlive-bibtex-extra cm-super
```

`cm-super` provides the standard text fonts in Type 1 form. Without it, an
ordinary bullet list stops the build with "Font tcrm1000 at 600 not found",
because Fledge never generates bitmap fonts
([limitations](limitations.md#platforms-and-tools)).

```{warning}
Ubuntu 24.04 can block the unprivileged user namespaces that Bubblewrap needs
(`kernel.apparmor_restrict_unprivileged_userns=1`). Fledge then blocks the build
and never runs it unsandboxed. Relaxing that setting, or an AppArmor profile that
permits `bwrap`, is a security decision for your host. Fledge's test job sets it
to `0`, on a disposable runner only.
```

Then [check the installation](#check-the-installation) with `fledge doctor`. Add
`texlive-xetex` or `texlive-luatex` for those engines, the TeX Live packages your
paper needs, and other tools from distribution packages or another installation
under `/usr`.

(windows)=
## Windows

Native Windows is not supported: the command stops before it starts, because
Fledge relies on file locking that only macOS and Linux provide, and Windows has
no build sandbox. In WSL 2 with a Linux distribution such as Ubuntu, follow
[pipx or uv](#install-with-pipx-or-uv) and [Linux](#linux) for every command.
This route has not been tested live.

(check-the-installation)=
## Check the installation

```sh
fledge doctor
```

It builds a small test document in the sandbox and takes about half a minute.
When everything works, it prints this line, then a table of the tools it used:

```text
Passed: no problems found within this command's scope.
```

If a tool is missing, the report names the package that provides it.
[Check your setup](doctor.md) explains the results.

(shell-completion)=
## Shell completion

Optionally, let your shell complete commands, options, check codes for
`--select`, `--ignore` and `fledge rule`, and the `.tex` files inside INPUT for
`--main`. Enable it once for your shell. For bash 4.4 or later, add this line to
`~/.bashrc`:

```sh
eval "$(_FLEDGE_COMPLETE=bash_source fledge)"
```

For zsh, add this line to `~/.zshrc`:

```sh
eval "$(_FLEDGE_COMPLETE=zsh_source fledge)"
```

For fish, put this line into `~/.config/fish/completions/fledge.fish`:

```sh
_FLEDGE_COMPLETE=fish_source fledge | source
```

The `eval` lines run `fledge` each time a shell starts. To start shells faster,
save the script once and load the file instead, for example
`_FLEDGE_COMPLETE=zsh_source fledge > ~/.fledge-complete.zsh` and
`source ~/.fledge-complete.zsh` in `~/.zshrc`; save it again after upgrading
Fledge.

`--main` offers only files whose paths consist of letters, digits and `_.+-/`.
Bash inserts a completion as it is, so a name with a space, a quote or another
shell character would split into several words or run as a command; type such a
name yourself, quoted.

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
changes between releases: run the command again to get the newest changes.

To go back to a release, use the command of [Install with pipx or uv](#install-with-pipx-or-uv)
with `--force`. For the [macOS installer](#macos-installer), first
[uninstall](upgrade.md#upgrade-macos-installer) a release you installed with it,
then clone without `--branch v0.4.0`, which checks out `main`. Then
[check the installation](#check-the-installation) with `fledge doctor`.

## Manual installation from source

With Python 3.11 or later, install Fledge from a copy of its source into a
virtual environment, and add the [tools](#tools) yourself:

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install .
fledge --help
```

Installing downloads Click and Rich unless local copies are available. A built
package file installs with `python -m pip install /path/to/package.whl`. It holds
only the command; the source archive also includes the installer, docs, examples,
tests and the [agent skill](agents.md).

(tools)=
## Tools

- `inspect`, `bib check`, `submission-text`, `init`, `rules` and `rule` need only
  Fledge. With TeX installed, `inspect` and `bib check` also ask `kpsewhich` to
  confirm files that TeX supplies.
- `lsp` needs the `lsp` extra ([editor setup](editor-integration.md)), and uses
  `kpsewhich` as `inspect` does.
- `check`, `prepare` and `doctor` need `latexmk`, the selected TeX engine and
  packages, the bibliography tool (BibTeX or
  [Biber](workflow-reference.md#biber-on-macos)) and, for PDF analysis and
  comparison, Poppler's `pdfinfo`, `pdftotext`, `pdftoppm`, `pdffonts`,
  `pdfdetach` and `pdfimages`.

```{note}
New after Fledge 0.4.0: the language server. [Install the development version](#install-development-version)
to use it before the next release.
```

Fledge finds these tools through your shell's `PATH`; the macOS installer's
launcher saves the folders it detected instead. Builds run in a sandbox:
`sandbox-exec` on macOS, or Bubblewrap with working user namespaces on Linux.
Windows has no build sandbox. See [limitations](limitations.md#platforms-and-tools)
for what has been tested where.

Every other tool is optional and needed only by the checks that use it; the
[optional tools](workflow-reference.md#optional-tools) table lists them. Fledge
never installs tools during a run.

(optional-tool-notes)=
## Notes on optional tools

```{note}
New after Fledge 0.4.0: the prose tools, the bundled `FledgeAcademic` Vale style
and `verapdf`. [Install the development version](#install-development-version)
to use them before the next release.
```

- **Where to install them.** Install optional tools under a system or Homebrew prefix,
  such as `/opt/homebrew`, `/usr/local`, `/usr` or `/Applications`, not in your
  home folder (`~/.local/bin`, `pipx` or `~/.venv`): the sandbox never runs
  programs from there. Install `proselint` with `brew install proselint` or your
  system's package manager. Ubuntu has no `tex-fmt` package; to use it, put a
  [release binary](https://github.com/WGUNDERWOOD/tex-fmt/releases) into a
  system folder such as `/usr/local/bin`.
- **Hunspell dictionaries.** Homebrew's `hunspell` comes without dictionaries.
  Put `en_US.dic` and `en_US.aff`, and the `en_GB` pair if needed, into
  `~/Library/Spelling` or `/Library/Spelling`. Fledge uses matching pairs from
  `~/Library/Spelling`, `~/.local/share/hunspell` or
  `prose_checks.hunspell_dictionary_paths`.
- **Vale styles.** Fledge runs Vale offline (`--no-global`, never `vale sync`).
  It uses pure-YAML styles such as `write-good` and `Google` from a project
  `.vale.ini`, `prose_checks.vale_styles_path` or `~/.local/share/vale/styles`,
  and refuses styles that use Tengo `script:` rules.
- **The bundled `FledgeAcademic` style.** The `academic-prose` and `camera-ready`
  presets load it with `vale_styles = ["Vale", "FledgeAcademic"]`. It suggests
  shorter forms for wordy and redundant phrases, hidden verbs (`HiddenVerbs`),
  phrasal verbs and idioms. It flags promotional words (`Hype`), intensifiers,
  stacked hedges and negatives, and sentences that open with "There is" or with a
  bare "This", "That" or "It" (`BarePronoun`). It also catches "significant" with
  no statistic in the sentence, a float named by its position or with a lowercase
  numbered label, and bracketed placeholders such as `[citation needed]`. Four
  rules flag patterns common in machine-written prose: `EpigramContrast`,
  `CopulaInflation`, `NegatedParallel` and `SuperficialAnalysis`. `Placeholder`
  and `Positional` report at Vale's `warning` level, the others at `suggestion`.
  To switch a rule off, name it in `vale_rule_levels`. A project list replaces the
  preset's, so keep the preset's entry too:
  `vale_rule_levels = [["Vale.Repetition", "NO"], ["FledgeAcademic.BarePronoun", "NO"]]`.
  Most rules are adapted from MIT-licensed Vale packages, which
  `src/latexprep/vale_styles/FledgeAcademic/NOTICE` credits. The style is tested
  with Vale 3.30, and `BarePronoun` needs Vale 3.20 or later.
- **Java tools (`verapdf`, `languagetool`).** Install an OpenJDK package, such as
  `brew install openjdk` on macOS or `openjdk-21-jre-headless` on Debian and
  Ubuntu. Fledge starts the Java runtime directly, without macOS's
  `/usr/bin/java` stub. For the online LanguageTool Plus check (`NET010`), set
  `FLEDGE_LANGUAGETOOL_USERNAME` and `FLEDGE_LANGUAGETOOL_API_KEY` in your shell
  environment, never in `fledge.toml`.

## Upgrade or uninstall

[Upgrade Fledge](upgrade.md) covers upgrading, removing Fledge and moving from
`latex-prep`.

Next: [try Fledge on a sample paper](examples.md), or
[prepare your own paper](quickstart.md).
