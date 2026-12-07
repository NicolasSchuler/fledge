"""Closed sets of values that settings accept.

Command-line choices and settings validation derive from these, so a new engine,
backend or layout is added in one place. This module imports nothing else from the package.
"""

from __future__ import annotations

from typing import Literal, get_args

Engine = Literal["pdflatex", "xelatex", "lualatex"]
# The engine setting: an engine, or "auto" to follow the main file's % !TEX program comment
# and otherwise build with pdfLaTeX.
EngineSetting = Literal["auto", "pdflatex", "xelatex", "lualatex"]
BibliographyBackend = Literal["auto", "bibtex", "biber"]
Layout = Literal["preserve", "flat"]
MissingOptionalTools = Literal["fail", "warn", "skip"]
ENGINES: tuple[Engine, ...] = get_args(Engine)
ENGINE_SETTINGS: tuple[EngineSetting, ...] = get_args(EngineSetting)
BIBLIOGRAPHY_BACKENDS: tuple[BibliographyBackend, ...] = get_args(BibliographyBackend)
LAYOUTS: tuple[Layout, ...] = get_args(Layout)
MISSING_OPTIONAL_TOOLS: tuple[MissingOptionalTools, ...] = get_args(MissingOptionalTools)
# External tools that are not part of the core TeX + Poppler setup and may be downgraded by
# ``missing_optional_tools``.
OPTIONAL_TOOLS: frozenset[str] = frozenset(
    {
        "qpdf",
        "mutool",
        "pdftohtml",
        "verapdf",
        "gs",
        "typos",
        "vale",
        "harper-cli",
        "hunspell",
        "proselint",
        "diction",
        "style",
        "languagetool",
        "texcount",
        "magick",
        "inkscape",
        "chktex",
        "tex-fmt",
    }
)
