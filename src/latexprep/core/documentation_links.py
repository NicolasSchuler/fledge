"""Where the hosted documentation lives, for messages that send a researcher to it.

``DOCUMENTATION_URL`` is the ``Documentation`` URL of ``pyproject.toml``; a test keeps
the two equal. Owns only addresses, not the text of any message.
"""

from __future__ import annotations

DOCUMENTATION_URL = "https://nicolasschuler.github.io/fledge/"
INSTALLATION_GUIDE = f"{DOCUMENTATION_URL}installation.html"
CONFIGURATION_GUIDE = f"{DOCUMENTATION_URL}configuration.html"
EDITOR_GUIDE = f"{DOCUMENTATION_URL}editor-integration.html"
CHECK_CATALOGUE = f"{DOCUMENTATION_URL}checks.html"


def check_url(code: str) -> str:
    """Return the address of one check's entry in the check catalogue.

    The catalogue gives each code an anchor of its own: the code in lower case.

    Args:
        code: A check code, such as ``TEX005``.

    Returns:
        The address of the catalogue page with the check's anchor, such as
        ``https://nicolasschuler.github.io/fledge/checks.html#tex005``.
    """
    return f"{CHECK_CATALOGUE}#{code.lower()}"
