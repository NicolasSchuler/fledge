<p align="center"><img src="https://raw.githubusercontent.com/NicolasSchuler/fledge/v0.5.0/docs/_static/logo-256.png" width="112" height="112" alt="Fledge logo: an ink-blue origami swallow with an orange fold"></p>

<h1 align="center">Fledge</h1>

<p align="center"><strong>Turn your LaTeX project into a submission ZIP that is proven to rebuild the same PDF.</strong></p>

<p align="center">
  <a href="https://github.com/NicolasSchuler/fledge/actions/workflows/tests.yml"><img src="https://github.com/NicolasSchuler/fledge/actions/workflows/tests.yml/badge.svg?branch=main&event=push" alt="Tests"></a>
  <a href="https://pypi.org/project/fledge-latex/"><img src="https://img.shields.io/pypi/v/fledge-latex" alt="PyPI version"></a>
  <img src="https://img.shields.io/pypi/pyversions/fledge-latex" alt="Supported Python versions">
  <img src="https://img.shields.io/badge/platform-macOS%20%7C%20Linux-lightgrey" alt="macOS and Linux">
  <a href="https://github.com/NicolasSchuler/fledge/blob/main/LICENSE"><img src="https://img.shields.io/badge/license-MIT-green" alt="MIT license"></a>
</p>

<p align="center">
  <a href="https://nicolasschuler.github.io/fledge/">Documentation</a> ·
  <a href="https://nicolasschuler.github.io/fledge/examples.html">Try it on a sample paper</a> ·
  <a href="https://nicolasschuler.github.io/fledge/quickstart.html">Your first submission</a> ·
  <a href="https://nicolasschuler.github.io/fledge/checks.html">Checks</a>
</p>

<p align="center"><img src="https://raw.githubusercontent.com/NicolasSchuler/fledge/v0.5.0/docs/_static/hero-inspect.svg" width="760" alt="fledge inspect blocks a demo paper and lists a missing figure, an undefined citation and a leftover TODO, each with its file, line and next step"></p>

arXiv and many publishers rebuild your paper from the files you upload. A figure missing
from the ZIP breaks that build; a mistyped citation key prints [?] in the published PDF.
Fledge finds these problems first, then proves the upload works.

- **Finds the usual mistakes in seconds.** Missing figures, undefined citations and
  leftover TODOs, each with its file, line and what to do next.
- **Ships only what your paper uses.** Notes, old drafts and unused images stay out.
  Edits such as removing private comments for arXiv happen in a separate copy.
- **Proves the ZIP works.** Fledge rebuilds the PDF from the ZIP in a sandbox and compares
  it with a build of your project. If a required step fails, no submission is written.
- **Ready for your venue.** Presets for arXiv, double-blind review and camera-ready, and
  more than 300 checks, each explained by `fledge rule CODE`.

## Try it

```sh
pipx install fledge-latex
fledge inspect paper
fledge prepare paper -o submission
```

`paper` is your LaTeX folder or a ZIP exported from Overleaf. `inspect` needs no TeX.
`prepare` needs TeX and Poppler, and `fledge doctor` tests your setup
([installation guide](https://nicolasschuler.github.io/fledge/installation.html)).
When `prepare` passes, upload `submission/submission.zip`.

Fledge also writes an HTML report with changed pages side by side, annotations for
[GitHub Actions](https://nicolasschuler.github.io/fledge/continuous-integration.html) and
output for [AI agents](https://nicolasschuler.github.io/fledge/agents.html).

Alpha software, [MIT licensed](https://github.com/NicolasSchuler/fledge/blob/main/LICENSE).
[Report a problem](https://github.com/NicolasSchuler/fledge/issues).
