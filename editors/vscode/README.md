# Fledge for VS Code and Cursor

Shows the findings of [Fledge](https://nicolasschuler.github.io/fledge/) beside your
LaTeX and BibTeX sources. Whenever you open or save a file, Fledge checks the paper as
`fledge inspect` does, without running TeX and never online, and the findings appear in
the editor and in the Problems panel.

The extension only starts the language server that ships with Fledge. It needs Fledge
installed with its `lsp` extra; see
[see findings in your editor](https://nicolasschuler.github.io/fledge/editor-integration.html)
for the installation, for which folder is checked and for what the server does not do.

## Build and install

The extension is not in the Marketplace. Build it from this folder, which needs Node.js:

```sh
npm install
npx @vscode/vsce package
code --install-extension fledge-vscode-*.vsix
```

For Cursor, use `cursor --install-extension` with the same file.

## Settings

| Setting | Default | Purpose |
| --- | --- | --- |
| `fledge.server.command` | `fledge` | The command that starts Fledge; set the full path when the editor does not find it |
| `fledge.server.args` | `["lsp"]` | The arguments of that command |
| `fledge.presets` | `[]` | Presets to apply, as with `--preset` |
| `fledge.suggest` | `false` | Also show the optional suggestions, as with `--suggest` |

The two server settings can only be set in your user settings, so that a folder you open
cannot choose a program to run, and the extension stays off in a workspace you have not
trusted. Changing a setting starts the server again; so does the command
**Fledge: Restart Language Server**.

The messages of the server are in the Output panel under **Fledge**.
