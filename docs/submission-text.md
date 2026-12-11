# Copy text into a submission form

`fledge submission-text` prints the title, abstract and keywords of your paper as
plain text, ready to paste into a submission form. It reads the sources without
building them or going online, and leaves your project unchanged. On the demo
paper of the [home page](index.md):

```sh
fledge submission-text paper
```

% Begin generated sample: submission-text-preview

```text
Title (ready)
Learning to Fly: A Small Study
Abstract (ready)
We show that small birds learn to fly faster when they practice daily.
Keywords (missing)
```

% End generated sample

Each field says whether it is ready. The demo paper has no keywords; a missing
optional field does not make the preview fail.

## Copy one field

```sh
fledge submission-text paper --field title
fledge submission-text paper --field abstract
fledge submission-text paper --field keywords
```

A ready field prints exactly one line on stdout, so you can paste it or pipe it
on. A missing, empty or unresolved field prints its problem on stderr instead,
with no text on stdout, and the command exits with code 3.

Select the main document with `--main main.tex`, or set `main` in the settings
file. `--config FILE` chooses the settings file, `--isolated` ignores it, and
`-q` hides the notes on stderr.

## Use the fields in a script

`--json` returns every field with its status, the draft text, where it came
from, the candidate texts and any problems with the conversion:

```sh
fledge submission-text paper --json
```

The preview and `--json` exit with code 3 when any field is unresolved. A problem
with the input or the settings exits with code 4; with `--json`, stdout then holds
an object with `schema_version` and `error`, and stderr the message.

(portal-metadata)=
## Compare with the submission portal

Use this before you submit, to check that what the portal holds matches the
paper. Export the portal's fields as JSON, such as `{"title": "...", "abstract":
"...", "keywords": [...], "authors": [...]}`, then run:

```sh
fledge submission-text paper --compare-metadata portal.json
```

Fledge compares the title, abstract, keywords and literal authors. A mismatch
prints the details, or fills `metadata_comparison` with `--json`, and exits with
code 3. `--compare-metadata` cannot be combined with `--field`.

## Projects with several documents

`submission-text` reads one main document. When the discovered settings list
several documents in `workflow.documents`, it cannot choose one: without `--main`
the fields are unresolved, and `--main` stops with an error, because `main` and
`workflow.documents` cannot be combined. Skip the settings file and name the
document instead:

```sh
fledge submission-text paper --isolated --main supplement.tex --field abstract
```

`--isolated` ignores every setting in `fledge.toml`, including raised import
limits such as `max_import_bytes`. To keep those, pass `--config` with a settings
file that sets them but not `workflow.documents`.

## How the text is converted

Fledge turns common LaTeX into plain text. What it cannot convert, such as
complex mathematics, citations, references and your own macros, stays visible in
the draft and marks the field as unresolved. Read the preview before you paste
it, especially the notation and the keyword separators.

:::{dropdown} Every conversion rule
- **Text and characters.** The text inside common formatting commands is kept.
  Escaped characters and common accents are decoded, Unicode is kept, TeX dashes
  and double quotes are converted, and source line breaks are joined.
- **Comments** follow TeX: `foo% comment` followed immediately by `bar` becomes
  `foobar`.
- **Hyphens and literal text.** Meaningful single hyphens stay. `\texttt{...}`
  keeps literal dashes and quotes, such as `--jobs`.
- **Links.** URL commands keep their address, and `\href` keeps its visible link
  text.
- **Keywords** keep the source punctuation and order. Explicit `\sep` and `\and`
  become `; `, so keyword phrases stay together.
- **Font switches** such as `\small`, `\upshape` or `\bf` are dropped, so
  `{\upshape\LaTeX}` reads "LaTeX". A `\thanks` note in the title and an LNCS
  `\keywords` inside the abstract are left out of the field.
- **Control characters.** Terminal control and directional characters are shown
  as visible Unicode escapes and make the field unresolved.
- **Mathematics.** Simple inline math such as `$n=100$` or `$20.5\%$` and common
  lowercase Greek letters are converted. Scripts, fractions, complex math
  commands, citations, references and custom macros need manual conversion:
  their original fragments stay in the draft, and the field is unresolved.
  Fledge runs no macros, numbers no citations and infers no wording.
- **Redefined commands.** A supported command that the paper's `.tex` files or
  its own packages define or redefine needs review too, and its original
  fragment stays in the draft, even when the replacement looks simple. Unrelated
  definitions do not block a ready field.
- **Class and venue definitions** do not count: the document class, such as a
  shipped `llncs.cls`, and a venue package's definition of a field declaration,
  such as the `abstract` or `keywords` environment, say how the field is
  typeset, not what it says.
- **Active characters** assigned in the paper, such as a redefined `~`, need
  review when they appear in the field; the draft keeps the original LaTeX.
- **Several declarations** are shown as candidates instead of choosing one. A
  conditional matters only where it encloses a declaration or an input, and one
  whose branches give the same text is resolved. Other conditional, nested or
  unclosed declarations, and incomplete source graphs, need clarifying in the
  source.
- **Files that are not UTF-8.** A field read from such a file (`TEX328`) is never
  offered as ready, because its text may differ from what the paper shows.
- **Supported declarations** are `\title{...}`, `\abstract{...}`, the `abstract`
  environment, `\keywords{...}`, and the `keywords`, `keyword` and
  `IEEEkeywords` environments. Class-specific declarations and legacy subfiles
  behavior are not supported.
:::

Next: [see findings in your editor](editor-integration.md).
