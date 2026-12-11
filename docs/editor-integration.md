# See findings in your editor

Fledge can check a paper while you write it. `fledge lsp` is a language server: your
editor starts it, and whenever you open or save a LaTeX or bibliography file, the
server checks the paper and the editor marks the findings beside the text. A leftover
TODO, an undefined citation or a missing file then shows up when you save, not when
you next run a command.

The server runs the checks of `fledge inspect`: sources and bibliography, without a
TeX build and never online. The checks that need a build or the PDF still need
`fledge check` or `fledge prepare`; [what each command covers](workflow.md#what-each-command-covers)
lists the difference.

## What the editor shows

- **Findings of the whole paper.** A save checks the project, not only the file in
  front of you, and every file of the project gets its marks: a broken reference in
  `sections/method.tex` appears while you edit `main.tex`.
- **The code, the message and the next step** of each finding, as in a report. The code
  links to the [check catalogue](checks.md); `fledge rule CODE` explains a check in the
  terminal.
- **How much each finding matters.** An error is shown as an error. A warning, and
  anything Fledge could not check, is shown as a warning. Notes,
  [suggestions](reports.md#suggestions) and findings of the prose tools are shown as
  information, and a finding you accepted or suppressed in the settings as a hint.
- **Problems with the project itself.** An invalid settings file or a project Fledge
  refuses to read is one mark on the first line of the file you saved, with the reason.

A mark covers its whole line. Findings of the prose tools, which record the words they
mean, cover those words. A finding without a line, such as a missing bibliography,
is marked on the first line of the file you saved.

## Install the server

```{note}
New after Fledge 0.4.0: the language server. [Install the development version](installation.md#install-development-version)
to use it before the next release.
```

The server needs the `pygls` package, which Fledge installs only with its `lsp` extra;
every other command works without it. Until a tag newer than `v0.4.0` is on the
[tags page](https://github.com/NicolasSchuler/fledge/tags), install the `main` branch
with the extra:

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

With a newer tag, write it in place of `main`. If you installed Fledge with the
[macOS installer](installation.md#macos-installer) from a clone that has the server,
add the package to that installation instead:

```sh
~/.local/share/fledge/venv/bin/python -m pip install "pygls>=3,<4"
```

Without the package, `fledge lsp` ends with an error that names it. With it, the command
waits silently for an editor: run by hand, it shows nothing, and Ctrl-D ends it.

## Which folder is the paper

The server checks one folder for each file you open, chosen in this order:

1. The folder of the settings file that applies to the file: the nearest `fledge.toml`,
   `.fledge.toml` or `pyproject.toml` with a `[tool.fledge]` table, as
   [discovery](configuration.md#discovery-and-precedence) finds it.
2. Otherwise the innermost folder open in the editor that contains the file.
3. Otherwise, for a file that has a `\documentclass`, the folder of that file.

A file that matches none of these is not checked.

**Put a `fledge.toml` beside the paper** (`fledge init` writes one). Without it, the
server checks the folder you opened in the editor. That is right when you opened the
paper's folder, but a repository that holds more than the paper is then checked as a
whole, and Fledge refuses a folder that contains a symbolic link, such as a Python
`.venv`, or more files than [`max_files`](workflow-reference.md#size-time-and-memory-limits)
allows.

The settings are those that `fledge inspect FOLDER` would use for that folder, with one
difference: online checks stay off, whatever the settings file says. The main file is
the `main` of the settings. Without one it is the file you saved, if that file has a
`\documentclass`, and otherwise the main file of the previous check. Set `main` when a
folder holds several papers.

Two options that are flags on the command line can be set by the editor instead:

| Option | Value | Same as |
| --- | --- | --- |
| `presets` | A list of preset names, such as `["academic-prose"]` | `--preset` |
| `suggest` | `true` or `false` | `--suggest` |

How to set them is shown for each editor below. The server reads them when it starts.
An option it does not know is reported as a mark on the file you saved.

## VS Code and Cursor

The source of Fledge has a small extension in `editors/vscode` that starts the server
for LaTeX and BibTeX files. It is not in the Marketplace; build it from a clone, which
needs Node.js:

```sh
cd editors/vscode
npm install
npx @vscode/vsce package
code --install-extension fledge-vscode-*.vsix
```

For Cursor, use `cursor --install-extension` with the same file. The findings appear in
the editor and in the Problems panel. The extension works beside LaTeX Workshop and
other LaTeX extensions; it adds marks and changes nothing else.

| Setting | Default | Purpose |
| --- | --- | --- |
| `fledge.server.command` | `fledge` | The command that starts Fledge; set the full path, such as `~/.local/bin/fledge`, when the editor does not find it |
| `fledge.server.args` | `["lsp"]` | The arguments of that command |
| `fledge.presets` | `[]` | Presets to apply, as with `--preset` |
| `fledge.suggest` | `false` | Also show the optional suggestions, as with `--suggest` |

The two server settings can only be set in your user settings, not by a workspace, so
that a folder you open cannot choose a program to run. The extension stays off in a
workspace you have not trusted. Saving the settings file of the paper checks the
paper again.

## Helix

Add the server to `~/.config/helix/languages.toml`. Helix runs it beside `texlab` and
shows the findings of both:

```toml
[language-server.fledge]
command = "fledge"
args = ["lsp"]

[[language]]
name = "latex"
language-servers = ["texlab", "fledge"]

[[language]]
name = "bibtex"
language-servers = ["texlab", "fledge"]
```

To set the options, add a `config` line to the server:

```toml
[language-server.fledge]
command = "fledge"
args = ["lsp"]
config = { presets = ["academic-prose"], suggest = true }
```

`hx --health latex` shows whether Helix finds the command, and `:lsp-restart` applies a
changed `config`. Helix opens the nearest folder above the file that has a `.git` or
`.helix` folder, so a paper inside a larger repository needs its own `fledge.toml`.

## Emacs

With Eglot, name the server for the LaTeX and BibTeX modes:

```elisp
(with-eval-after-load 'eglot
  (add-to-list 'eglot-server-programs
               '((latex-mode LaTeX-mode bibtex-mode) . ("fledge" "lsp"))))
```

Then run `M-x eglot` in a LaTeX buffer, or add `eglot-ensure` to the mode's hook.
Eglot runs one server for a buffer, so Fledge takes the place of `texlab` or `digestif`
in these modes. To set the options, extend the command:

```elisp
'((latex-mode LaTeX-mode bibtex-mode)
  . ("fledge" "lsp" :initializationOptions (:presets ["academic-prose"] :suggest t)))
```

## Other editors

Any editor with a language client can use the server: the command is `fledge lsp`, it
takes no options and it talks over standard input and output. The two options above are
the `initializationOptions` of the protocol. The server asks for the open and save
notifications only, and it publishes diagnostics; it offers no completion, hover or
formatting.

## What to expect

- **Saved files are checked, not what you are typing.** A mark moves or disappears
  when you save.
- **A check takes about as long as `fledge inspect`.** On two template papers from TeX
  Live the marks arrived 0.3 and 0.6 seconds after a save. The prose tools of the
  `academic-prose` preset add a second or two. Each check copies the project first,
  figures included, so a folder with large files is slower.
- **One check runs at a time.** Saving again while a check runs replaces it, and only
  the newest result is shown.
- **A change to the settings file takes effect at the next check.** The VS Code
  extension checks again when you save the settings file; in other editors, save a
  LaTeX file.
- **A settings file that Fledge refuses to discover**, for example one that names a
  LanguageTool server, is reported as one mark; the server has no equivalent of
  `--config` to approve it.
- **macOS and Linux only**, as for the rest of Fledge.

[Limitations](limitations.md#editors) lists these with the other limits.
