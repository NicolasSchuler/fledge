"""Escaping of report values for the HTML renderers, and the links of check codes.

Every value a report puts into HTML, whether file name, message or tool output, is
untrusted text and passes through :func:`escape_html`. A check code links to the
check's entry in the published check catalogue.
"""

from __future__ import annotations

import json

from ..core.documentation_links import check_url
from ..core.findings import Finding
from ..core.text_safety import escape_html_text


def escape_html(value: object) -> str:
    """Escape untrusted text for HTML content and attributes; controls become visible.

    A value that is not text is shown as its JSON form.
    """
    return escape_html_text(
        value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    )


def check_code_html(finding: Finding) -> str:
    """Show a finding's check code as a link to the check's entry in the check catalogue.

    A result without a code, such as ``build.failed``, has no entry, so its rule name is
    shown as plain text. The link sends no referrer, so that following it does not reveal
    where the report was opened.

    Args:
        finding: The finding whose code is shown.

    Returns:
        The escaped code inside a link, or the escaped rule name.
    """
    if finding.code is None:
        return escape_html(finding.rule)
    return (
        f'<a href="{escape_html(check_url(finding.code))}" rel="noreferrer">'
        f"{escape_html(finding.code)}</a>"
    )
