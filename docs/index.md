# Fledge

**Turn your LaTeX project into a submission ZIP that is proven to rebuild the same PDF.**

```{image} _static/hero-inspect.svg
:alt: fledge inspect blocks a demo paper and lists a missing figure, an undefined citation and a leftover TODO, each with its file, line and next step
:width: 100%
```

Fledge copies only the files your paper uses, rebuilds the PDF from that ZIP in a
sandbox (a build with network access and shell escape turned off) and compares the
pages and text with a build of your project. Your sources stay untouched: changes
happen in a separate copy, and `fledge init` only adds a `fledge.toml` when you ask.

## Start here

1. **[Install Fledge](installation.md)**, then run `fledge doctor` to test your TeX setup.
2. **[Prepare your first submission](quickstart.md)**: check your paper and get a ZIP you can upload.
3. **Get ready for your venue:** [arXiv](venue-arxiv.md),
   [double-blind review](venue-anonymous-review.md) or the
   [camera-ready version](venue-camera-ready.md).

No paper at hand? [Try Fledge on a sample paper](examples.md). It needs no TeX.

## Three commands

| Run | When | Needs TeX |
| --- | --- | --- |
| `fledge inspect paper` | While you write: sources and bibliography, in seconds | No |
| `fledge check paper` | Before you submit: also builds the PDF and checks it | Yes |
| `fledge prepare paper -o submission` | To ship: writes the ZIP, rebuilds it from scratch and compares | Yes |

`paper` is your LaTeX folder or a ZIP exported from Overleaf. A passing `prepare` leaves
`submission/submission.zip`, ready to upload.

## Find an answer

- **A run was blocked or failed:** [read the report](reports.md), then
  [troubleshooting](troubleshooting.md) for the common findings and build failures.
- **Look something up:** [commands](commands.md), [checks](checks.md),
  [settings](settings-reference.md), [glossary](glossary.md).
- **Use Fledge elsewhere:** [in your editor](editor-integration.md),
  [in CI](continuous-integration.md), [with an AI agent](agents.md).
- **Understand it:** [how Fledge works](workflow.md) and
  [what a pass does not cover](limitations.md).

[Changelog](changelog.md) · [Contributing](development.md) ·
[Report a problem](https://github.com/NicolasSchuler/fledge/issues)

```{toctree}
:hidden:
:maxdepth: 2
:caption: Get started

installation
doctor
examples
quickstart
```

```{toctree}
:hidden:
:maxdepth: 2
:caption: Prepare for a venue

venue-arxiv
venue-anonymous-review
venue-camera-ready
prose-checks
```

```{toctree}
:hidden:
:maxdepth: 2
:caption: Guides

findings
reports
configuration
packaging
preparation-options
submission-text
```

```{toctree}
:hidden:
:maxdepth: 2
:caption: Integrations

editor-integration
continuous-integration
agents
```

```{toctree}
:hidden:
:maxdepth: 2
:caption: How it works

workflow
limitations
```

```{toctree}
:hidden:
:maxdepth: 2
:caption: Help

troubleshooting
faq
upgrade
```

```{toctree}
:hidden:
:maxdepth: 2
:caption: Reference

commands
checks
settings-reference
report-format
workflow-reference
glossary
changelog
```

```{toctree}
:hidden:
:maxdepth: 1
:caption: Contributing

development
```
