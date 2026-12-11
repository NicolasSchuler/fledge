"""Sphinx configuration for the local and source-distribution documentation."""

import re
from pathlib import Path

from docutils import nodes

_DOCS = Path(__file__).resolve().parent

# The version is defined once, as ``__version__`` in ``src/latexprep/__init__.py``; read it
# without importing the package, so the build works from a checkout that is not installed.
_PACKAGE_INIT = _DOCS.parent / "src" / "latexprep" / "__init__.py"
_VERSION = re.search(
    r'^__version__ = "([^"]+)"$', _PACKAGE_INIT.read_text(encoding="utf-8"), re.MULTILINE
)
if _VERSION is None:
    raise RuntimeError(f"No __version__ in {_PACKAGE_INIT}")

project = "Fledge"
release = version = _VERSION.group(1)
extensions = ["myst_parser", "sphinx_copybutton", "sphinx_design", "notfound.extension"]
source_suffix = {".md": "markdown"}
root_doc = "index"
exclude_patterns = ["_build"]
myst_heading_anchors = 4
myst_enable_extensions = ["attrs_inline", "colon_fence"]
nitpicky = True
smartquotes = False

# The pages follow main. Between releases, a note "New after Fledge <release>: ..." marks
# what the newest release lacks, and while any page has one, a banner on every page says
# what the note means. The release commit removes the notes, and the banner goes with
# them; tests/architecture/test_docs.py fails on a note that names another version.
_MAIN_ONLY_MARKER = f"New after Fledge {release}:"
_DOCUMENTS_UNRELEASED_FEATURES = any(
    _MAIN_ONLY_MARKER in page.read_text(encoding="utf-8") for page in _DOCS.glob("*.md")
)
_ANNOUNCEMENT = (
    f"These pages follow the development version. The newest release is {release}; "
    f"sections marked New after Fledge {release} need the "
    '<a href="installation.html#install-development-version">development version</a>.'
)

# The ink blue of the logo, and a lighter shade of it that reads on a dark background.
_INK_BLUE = "#34597a"
_LIGHT_INK_BLUE = "#8cb4da"

html_theme = "furo"
html_theme_options = {
    "announcement": _ANNOUNCEMENT if _DOCUMENTS_UNRELEASED_FEATURES else "",
    "source_repository": "https://github.com/NicolasSchuler/fledge/",
    "source_branch": "main",
    "source_directory": "docs/",
    "light_css_variables": {
        "color-brand-primary": _INK_BLUE,
        "color-brand-content": _INK_BLUE,
    },
    "dark_css_variables": {
        "color-brand-primary": _LIGHT_INK_BLUE,
        "color-brand-content": _LIGHT_INK_BLUE,
    },
}
html_title = "Fledge"
html_show_copyright = False
html_show_sourcelink = False
html_logo = "_static/logo-256.png"
html_favicon = "_static/favicon.png"
html_static_path = ["_static"]
html_css_files = ["layout.css"]
# sidebar/brand.html gives the logo, which sits beside the name "Fledge", an empty alt text.
templates_path = ["_templates"]

# Copy buttons only on what a reader runs or pastes into a file, never on sample output.
copybutton_selector = ", ".join(
    f"div.highlight-{language} pre" for language in ("sh", "toml", "yaml", "elisp")
)

# GitHub Pages serves the site under /fledge/ and shows 404.html for any missing address,
# at any depth, so the page links its styles and the home page from the site root.
notfound_urls_prefix = "/fledge/"
notfound_pagename = "404"
notfound_context = {
    "title": "Page not found",
    "body": (
        "<h1>Page not found</h1>\n\n"
        "<p>No page has this address. Start from the "
        f'<a href="{notfound_urls_prefix}">Fledge documentation</a>, or search it.</p>'
    ),
}

# The weekly Link check workflow runs `sphinx -b linkcheck`. GitHub draws the headings of a
# README or a source file with JavaScript, so their anchors are missing from the page the
# builder fetches; it checks only that such a page exists. A slow site gets two more tries.
linkcheck_anchors_ignore_for_url = [r"https://github\.com/"]
linkcheck_timeout = 30
linkcheck_retries = 3


# A label `(build-failed)=` above `## Build failed` keeps the address
# troubleshooting.html#build-failed when the heading is reworded. The label takes the id
# `build-failed` first, so the heading's own id becomes `id1`, and MyST sends a link such as
# `[...](troubleshooting.md#build-failed)` to `#id1`, which renumbers when a label is added
# above it. Point those links at the section's first id, which MyST makes the label.
def _link_labelled_headings_by_their_label(app, doctree):
    headings = app.env.metadata[app.env.docname].get("myst_slugs", {})
    for section in doctree.findall(nodes.section):
        if section.get("slug") in headings:
            line, _, title = headings[section["slug"]]
            headings[section["slug"]] = (line, section["ids"][0], title)


# The 404 page is shown at whatever address was missing, so a relative link in the banner
# would point next to that address; on that page the banner links from the site root.
def _link_the_404_banner_from_the_site_root(_app, pagename, _template, context, _doctree):
    if pagename == notfound_pagename and context.get("theme_announcement"):
        context["theme_announcement"] = context["theme_announcement"].replace(
            'href="', f'href="{notfound_urls_prefix}'
        )


def setup(app):
    app.connect("doctree-read", _link_labelled_headings_by_their_label)
    app.connect("html-page-context", _link_the_404_banner_from_the_site_root)
