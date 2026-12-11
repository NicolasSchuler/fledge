# Check your writing

Fledge can run prose tools over the text of your paper and list what they find
at the file and line. Their findings are warnings that never block a run, so you
can try them at any stage.

## Run the prose checks

```sh
fledge inspect paper --preset academic-prose
```

`inspect` needs no TeX, so this takes seconds. The `academic-prose` preset sets
only the prose checks, so it adds to the settings of a venue: with a
`paper/fledge.toml` from another preset, `fledge check paper --preset academic-prose`
runs both. The `camera-ready` preset already holds the same prose settings.

Each finding names the tool and its rule, and some say what to write instead:

```text
  sections/intro.tex:4:17  STY402 [vale]  FledgeAcademic.Significant: 'significant' with
  no statistic in the sentence: name the test and value, or say 'large'.
  sections/intro.tex:4:69  STY402 [vale]  FledgeAcademic.Wordiness: Consider 'to'
  instead of 'in order to' for conciseness.
    Next: Suggested replacement: to
```

A tool that is not installed shows up as a warning that names the package to
install; the other tools still run.

## What each tool checks

The preset runs typos, Harper, Vale and Proselint (`STY402`) and GNU `style`
(`STY403`). Each tool has a name for the `linters` setting:

| Tool | In `linters` | What it reports | Install |
| --- | --- | --- | --- |
| typos | `"typos"` | Common misspellings, such as "teh" | `brew install typos-cli` |
| Harper | `"harper-cli"` | Grammar, word choice and typos | `brew install harper` |
| Vale | `"vale"` | Spelling, and with `FledgeAcademic` wordy, vague and promotional phrasing | `brew install vale` |
| Proselint | `"proselint"` | Editorial advice, such as clichés, "very" and "quite unique" | `brew install proselint` or `sudo apt install python3-proselint` |
| Hunspell | `"hunspell"` | Dictionary spelling, for a paper not in English or a domain dictionary | `brew install hunspell` and [dictionaries](#install-the-prose-tools), or `sudo apt install hunspell hunspell-en-us` |
| GNU diction | `"diction"` | Wordy and overused phrases | `brew install diction` or `sudo apt install diction` |
| LanguageTool | `"languagetool"` | Grammar and style, offline, with Java | `brew install languagetool` |
| GNU style | none: `check_readability = true` | Readability scores and sentences longer than `style_max_sentence_words` (45 in the preset) | Comes with GNU diction |

To run another set, list the tools under `[prose_checks]` in `paper/fledge.toml`.
A list in your settings file replaces the preset's, so name every tool you want:

```toml
[prose_checks]
linters = ["typos", "harper-cli", "vale", "proselint", "hunspell"]
language = "en-GB"
accept_words = ["ablation", "LaTeX"]
```

## Teach the tools your words

- `accept_words` lists terms and names that every tool accepts.
- `accept_wordlists` names files in the project with one term per line.
- `reject_words` lists terms that Vale and Hunspell always report.
- `language` is the language of the paper, such as `"en-US"`, `"en-GB"` or
  `"de-DE"`.

A project `typos.toml`, `.vale.ini` or `proselint.json` is used too, unless you
set `use_project_configs = false`. To turn one rule off, name it in
`vale_rule_levels`, `harper_ignore_rules`, `proselint_disabled_checks` or
`languagetool_disabled_rules`. To keep a warning you have reviewed, see
[mark a warning as reviewed](findings.md#mark-a-warning-as-reviewed).

(install-the-prose-tools)=
## Install the prose tools

Install the tools with Homebrew or your system's package manager, not with `pipx`
or into a virtual environment, which the sandbox cannot start
([optional tools](installation.md#optional-tool-notes)).

- **Hunspell dictionaries.** Homebrew's `hunspell` comes without dictionaries.
  Put `en_US.dic` and `en_US.aff`, and the `en_GB` pair if needed, into
  `~/Library/Spelling` or `/Library/Spelling`. Fledge also finds pairs in
  `/usr/share/hunspell`, `~/.local/share/hunspell` and the folders of
  `hunspell_dictionary_paths`.
- **Vale styles.** Fledge runs Vale offline (`--no-global`, never `vale sync`).
  Besides `FledgeAcademic`, it uses pure-YAML styles such as `write-good` and
  `Google` from a project `.vale.ini`, `vale_styles_path` or
  `~/.local/share/vale/styles` (on macOS also
  `~/Library/Application Support/vale/styles`). It refuses styles that use Tengo
  `script:` rules.
- **Folders outside the project.** A `vale_styles_path` or
  `hunspell_dictionary_paths` outside the project works only when you name the
  settings file with `--config paper/fledge.toml`, which confirms that you trust it.
- **Java.** `languagetool`, and `verapdf` for PDF/UA checks, need an OpenJDK
  package, such as `brew install openjdk` on macOS or `openjdk-21-jre-headless`
  on Debian and Ubuntu. Fledge starts the Java runtime directly, without macOS's
  `/usr/bin/java` stub.

## The FledgeAcademic style

The `academic-prose` and `camera-ready` presets load Vale's built-in spelling and
the `FledgeAcademic` style that comes with Fledge
(`vale_styles = ["Vale", "FledgeAcademic"]`), so nothing needs downloading. It
suggests shorter forms for wordy phrases and flags vague, promotional and
machine-sounding writing.

:::{dropdown} What FledgeAcademic reports

It suggests shorter forms for wordy and redundant phrases, hidden verbs
(`HiddenVerbs`), phrasal verbs and idioms. It flags promotional words (`Hype`),
intensifiers, stacked hedges and negatives, and sentences that open with "There
is" or with a bare "This", "That" or "It" (`BarePronoun`).

It also catches "significant" with no statistic in the sentence, a float named by
its position or with a lowercase numbered label, and bracketed placeholders such
as `[citation needed]`. Four rules flag patterns common in machine-written prose:
`EpigramContrast`, `CopulaInflation`, `NegatedParallel` and `SuperficialAnalysis`.

`Placeholder` and `Positional` report at Vale's `warning` level, the others at
`suggestion`. Most rules are adapted from MIT-licensed Vale packages, which the
style's [NOTICE](https://github.com/NicolasSchuler/fledge/blob/main/src/latexprep/vale_styles/FledgeAcademic/NOTICE)
credits.
:::

To switch a rule off, name it in `vale_rule_levels`. A list in your settings file
replaces the preset's, so keep the preset's entry too:

```toml
[prose_checks]
vale_rule_levels = [["Vale.Repetition", "NO"], ["FledgeAcademic.BarePronoun", "NO"]]
```

The style is tested with Vale 3.30, and `BarePronoun` needs Vale 3.20 or later.

## Check grammar online with LanguageTool

The tools above run offline. LanguageTool (`NET010`) runs only when you allow
online checks with `--online`, because it sends the extracted prose of your paper
to LanguageTool Plus. It needs a LanguageTool Plus
account: set `FLEDGE_LANGUAGETOOL_USERNAME` and `FLEDGE_LANGUAGETOOL_API_KEY` in
your shell environment, never in `fledge.toml`. Fledge never writes them into a
report.

```sh
fledge inspect paper --preset academic-prose --online
```

The `academic-prose` and `camera-ready` presets switch LanguageTool on
(`online_languagetool`). When that setting comes from `paper/fledge.toml`, as
after `fledge init --preset camera-ready`, name the file to confirm the upload:
`fledge check paper --config paper/fledge.toml --online`. To use a LanguageTool
server of your own, set `languagetool_server_url` under `[online_checks]`; the
credentials are never sent there.

## Lint the LaTeX with chktex

chktex, the lint tool of TeX Live and MacTeX, reports LaTeX typing problems, such
as a missing non-breaking space before a reference. Its findings are suggestions.

(prose-twin)=
## Edit prose in external tools with a prose twin

`fledge twin` exports a natural-prose copy of your LaTeX manuscript (`.txt` for
TextEdit and Grammarly for Mac, or `.md` for Superhuman Docs) and mirrors your
edits back into the `.tex` files while protecting citations, references, math,
macros, labels and comments.

The export omits literal and comment environments and multiline literals, even
when prose touches them on the same line. Recognized inline verbatim text and
braced URLs stay visible as protected text. Leave them intact when editing.

```sh
fledge twin export paper
fledge twin status paper
fledge twin sync paper --diff
fledge twin sync paper --apply
```

By default `fledge twin export` writes `<project>/<main_stem>.twin.txt` and stores
the sidecar manifest under `<project>/.fledge-twin/`. When `fledge prepare` runs
project cleanup, `.fledge-twin/`, `*.twin.txt`, `*.twin.md` and `*.fledge-twin.json`
files are classified as working debris and excluded from submission ZIPs (unless the
LaTeX build actually observes them as input dependencies). If you export a custom-named
twin inside the project, keep one of those suffixes or write it outside the project so
it is not shipped.

- **Export options:** choose `--format txt` or `--format md`, set an explicit twin
  path with `--output FILE` or sidecar path with `--manifest FILE`, select a document
  with `--main FILE`, and pass `--force` to overwrite an existing twin. Numbering for
  sections, figures, tables and citations comes from a sibling `.aux` file when
  present; point to another file with `--aux FILE` or disable `.aux` reading with
  `--no-aux`. Toggle block kinds with `--include-captions` / `--no-captions`,
  `--include-footnotes` / `--no-footnotes`, `--include-headings` / `--no-headings`
  and `--include-lists` / `--no-lists`.
- **Sync and status options:** `fledge twin sync` is read-only by default; pass
  `--diff` to view unified diffs, `--patch-out FILE` to save a `.patch` file,
  `--output DIRECTORY` to write a patched copy outside the input folder, or
  `--apply` to update the `.tex` files in place. Read a specific `.txt`, `.md`
  or Grammarly Web `.docx` file with
  `--twin FILE`, apply clean blocks while leaving conflicts untouched with
  `--skip-conflicts`, choose how full-block rewrites treat inline `%` comments with
  `--comment-policy conflict` or `--comment-policy hoist`, and gate edits on a
  full `fledge check` rebuild with `--verify-build`.
- **Reports and configuration:** `fledge twin status` and `fledge twin sync` support
  `--output-format terminal`, `--output-format compact` and `--output-format json`
  (or `--json`). All three subcommands accept `--config`, `--isolated`, `--quiet`
  and `--debug`.

### Save and recover edits

Use separate paths for the twin, manifest, patch and output directory. Keep the
patch outside the output directory. Even with `--force`, Fledge protects the
input ZIP and manuscript sources. Inside a project, choose a new path or reuse
a paired twin and manifest, a recognized twin or manifest filename, or a
`.patch` or `.diff` file for a patch. **Keep patch files private.** They include
the original text needed to apply the diff. The displayed `--diff` and JSON
report redact credentials.

Both `--apply` and `--output` work from a private import, so the project's
size and link restrictions apply to both. With `--verify-build`, the copy
comes from the same tree that passed the check. If a separate edited file
would overwrite pending changes in your active twin, reconcile the edits
first or use `--output`. After skipping conflicts from a separate twin,
export again before returning to the default sync.

Before applying edits, Fledge saves the originals of the files it will
update, including any refreshed twin and manifest, under
`.fledge-twin/backups/`. It stages all writes, swaps each existing file
atomically and tries to roll back earlier writes if a later one fails.
Replacing existing files requires a filesystem that supports atomic exchange.
If recovery fails, the error lists the files to inspect and the backup path.

```{toctree}
:hidden:

chktex
```

Next: [lint with chktex](chktex.md).
