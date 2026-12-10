#!/usr/bin/env python3
"""Regenerate the README image, ``docs/_static/hero-inspect.svg``, from the demo paper.

The image shows ``fledge inspect`` on ``examples/demo-paper``, a short paper with three
planted problems. The paper is copied into a temporary folder named ``paper``, so the
image shows the command a reader types, and the colored output becomes a terminal window
drawn by Rich. Run ``python scripts/generate_doc_samples.py`` after changing the demo paper
or the terminal report; use ``--check`` to fail when the image is out of date (used by CI's
locked quality job). The SVG depends on the installed Rich version, so generate and check it
in the locked environment with ``uv run --no-sync``. ``tests/golden/hero-inspect.txt`` holds
the same inspection without color and is compared by the unit tests.
"""

from __future__ import annotations

import argparse
import io
import os
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Mapping
from pathlib import Path

from rich.console import Console
from rich.text import Text

ROOT = Path(__file__).resolve().parents[1]
DEMO_PAPER = ROOT / "examples" / "demo-paper"
IMAGE = ROOT / "docs" / "_static" / "hero-inspect.svg"
# The command after ``python -m latexprep``, run in the folder that holds the copy ``paper``.
INSPECT_ARGUMENTS = ("inspect", "paper", "--isolated", "--offline", "--quiet")
TITLE = "fledge inspect paper"
WIDTH = 88
# The demo is blocked by its planted problems; any other exit code means it changed.
BLOCKED_EXIT_CODE = 3
# The LanguageTool account, which must never reach the run, and the variables that change
# how Rich writes the output; the run sets its own color, width, terminal and encoding.
REMOVED_VARIABLES = frozenset(
    {
        "FLEDGE_LANGUAGETOOL_USERNAME",
        "FLEDGE_LANGUAGETOOL_API_KEY",
        "LANGUAGETOOL_API_KEY",
        "FORCE_COLOR",
        "NO_COLOR",
        "COLORTERM",
        "TTY_COMPATIBLE",
        "TTY_INTERACTIVE",
        "FLEDGE_DEBUG",
    }
)
# Generous for a slow runner that starts Python; an inspection that hangs fails instead.
TIMEOUT_SECONDS = 120
# How many trailing lines of the inspection's output a failure shows.
OUTPUT_TAIL_LINES = 20


def inspection_environment(inherited: Mapping[str, str], *, color: bool) -> dict[str, str]:
    """Return the environment of the inspection of the demo paper.

    Args:
        inherited: The environment to start from, usually ``os.environ``.
        color: Whether Rich writes colors (``FORCE_COLOR``) or plain text (``NO_COLOR``).

    Returns:
        ``inherited`` without the ``REMOVED_VARIABLES``, with this checkout's ``src`` as
        ``PYTHONPATH``, a fixed width, terminal type and output encoding, and the color
        choice.
    """
    environment = {
        name: value for name, value in inherited.items() if name not in REMOVED_VARIABLES
    }
    environment.update(
        {
            "PYTHONPATH": str(ROOT / "src"),
            "PYTHONIOENCODING": "utf-8",
            "COLUMNS": str(WIDTH),
            "TERM": "xterm-256color",
            "FORCE_COLOR" if color else "NO_COLOR": "1",
        }
    )
    return environment


def inspect_demo_paper(*, color: bool) -> subprocess.CompletedProcess[str]:
    """Inspect a copy of the demo paper the way the README image shows it.

    Args:
        color: Whether the output carries colors for the image or is plain text.

    Returns:
        The finished inspection; a non-zero exit code does not raise.

    Raises:
        subprocess.TimeoutExpired: The inspection ran longer than ``TIMEOUT_SECONDS``.
    """
    with tempfile.TemporaryDirectory(prefix="fledge-demo-") as temporary:
        shutil.copytree(DEMO_PAPER, Path(temporary) / "paper")
        return subprocess.run(
            [sys.executable, "-m", "latexprep", *INSPECT_ARGUMENTS],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            cwd=temporary,
            env=inspection_environment(os.environ, color=color),
            encoding="utf-8",
            timeout=TIMEOUT_SECONDS,
            check=False,
        )


def render_image(output: str) -> str:
    """Draw ``output``, which carries ANSI colors, as a terminal window in SVG.

    Args:
        output: The colored standard output of the inspection.

    Returns:
        The SVG text, titled with the command and ``WIDTH`` columns wide.
    """
    # Every choice Rich would read from the environment is fixed, so the image does not
    # depend on the shell that runs this script. Rich ignores a width without a height on a
    # terminal of type ``dumb``, so the height is given too.
    console = Console(
        file=io.StringIO(),
        record=True,
        width=WIDTH,
        height=len(output.splitlines()),
        color_system="truecolor",
        force_terminal=True,
        no_color=False,
        legacy_windows=False,
    )
    console.print(Text.from_ansi(output))
    return console.export_svg(title=TITLE)


def failure_message(completed: subprocess.CompletedProcess[str]) -> str:
    """Describe an inspection that did not exit with ``BLOCKED_EXIT_CODE``.

    Args:
        completed: The finished inspection.

    Returns:
        The exit codes and the last ``OUTPUT_TAIL_LINES`` lines of standard output and
        standard error.
    """
    tails = [
        "\n".join(text.splitlines()[-OUTPUT_TAIL_LINES:])
        for text in (completed.stdout, completed.stderr)
    ]
    return (
        f"fledge {' '.join(INSPECT_ARGUMENTS)} exited with {completed.returncode}, not "
        f"{BLOCKED_EXIT_CODE}; the demo paper in {DEMO_PAPER.relative_to(ROOT)} should be "
        "blocked by its planted problems.\n"
        f"Standard output (end):\n{tails[0]}\nStandard error (end):\n{tails[1]}"
    )


def main(arguments: list[str]) -> int:
    """Regenerate the README image, or verify it is up to date with ``--check``.

    Args:
        arguments: The command-line arguments after the script name.

    Returns:
        0 when the image was written or is up to date; 1 when the inspection did not exit
        with ``BLOCKED_EXIT_CODE`` or, with ``--check``, when the image is out of date.
    """
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument(
        "--check",
        action="store_true",
        help="fail when the image is out of date instead of writing it",
    )
    parsed = parser.parse_args(arguments)
    completed = inspect_demo_paper(color=True)
    if completed.returncode != BLOCKED_EXIT_CODE:
        print(failure_message(completed), file=sys.stderr)
        return 1
    expected = render_image(completed.stdout)
    current = IMAGE.read_text(encoding="utf-8") if IMAGE.is_file() else ""
    if current == expected:
        return 0
    if parsed.check:
        print(
            f"The README image is out of date ({os.path.relpath(IMAGE, ROOT)}); "
            "run scripts/generate_doc_samples.py",
            file=sys.stderr,
        )
        return 1
    IMAGE.write_text(expected, encoding="utf-8", newline="\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
