"""The ``fledge lsp`` command: start the language server an editor talks to.

The server itself is in ``lsp_server``, which needs pygls from the optional ``lsp``
extra. That module is imported inside the command, so a missing pygls stops only this
command, with the install instruction, and every other command runs without it.
"""

from __future__ import annotations

import click

from ..core.documentation_links import EDITOR_GUIDE
from ..core.report import Outcome
from .cli_options import FledgeCommand
from .exit_codes import exit_code_for

# The packages only the language server imports: pygls and the protocol types it brings.
SERVER_PACKAGES = frozenset({"pygls", "lsprotocol"})
MISSING_SERVER_PACKAGES = (
    "The language server needs the pygls package, which is not installed. "
    f"Install Fledge with its 'lsp' extra; {EDITOR_GUIDE} shows how."
)

LSP_EXAMPLES = (("fledge lsp", "Serve one editor; the editor starts this command itself."),)


class LanguageServerUnavailable(click.ClickException):
    """A refusal of ``fledge lsp`` to start, because the server's packages are missing.

    Attributes:
        exit_code: The process exit code when the error ends the command.
    """

    # The CLI's "error" outcome; usage errors use the CLI's usage exit code.
    exit_code = exit_code_for(Outcome.ERROR)


@click.command(
    "lsp",
    cls=FledgeCommand,
    short_help="Show findings in an editor (language server).",
    help=(
        "Start the Fledge language server for an editor.\n\n"
        "An editor starts this command and talks to it over standard input and output "
        "with the Language Server Protocol. Whenever a LaTeX or bibliography file is "
        "opened or saved, the server checks its project as 'fledge inspect' does, "
        "without running TeX and always offline, and the editor shows the findings "
        "beside the text. The settings are those of the project's settings file. "
        "Needs Fledge installed with its 'lsp' extra."
    ),
    examples=LSP_EXAMPLES,
)
def lsp_command() -> int:
    """Serve one editor until it disconnects.

    Returns:
        0 when the editor shut the server down as the protocol requires, and 1 when it
        disconnected without doing so.

    Raises:
        LanguageServerUnavailable: pygls is not installed.
        ModuleNotFoundError: Another module is missing, which is a defect in Fledge.
    """
    try:
        # Imported here, not at the top: only this command needs pygls.
        from .lsp_server import serve
    except ModuleNotFoundError as error:
        if (error.name or "").partition(".")[0] not in SERVER_PACKAGES:
            raise
        raise LanguageServerUnavailable(MISSING_SERVER_PACKAGES) from error
    return serve()
