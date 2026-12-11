#!/usr/bin/env python3
"""Regenerate the README image and the terminal samples that the documentation quotes.

The README image, ``docs/_static/hero-inspect.svg``, shows ``fledge inspect`` on
``examples/demo-paper``, a short paper with three planted problems. The paper is copied into
a temporary folder named ``paper``, so the image shows the command a reader types, and the
colored output becomes a terminal window drawn by Rich. The SVG depends on the installed Rich
version, so generate and check it in the locked environment with ``uv run --no-sync``.
``tests/golden/hero-inspect.txt`` holds the same inspection without color and is compared by
the unit tests.

The terminal samples fill the blocks between ``% Begin generated sample: NAME`` and
``% End generated sample`` in ``docs/*.md``; ``SAMPLES`` lists them. Each runs one command of
this checkout in a new folder, without color at 88 columns, and quotes its output with the
folder's path left out. The samples that need no TeX are handled together with the image.
Those that run TeX are handled only with ``--with-tex``, on a computer with TeX Live and
Poppler, because their output follows the TeX distribution.

Run ``python scripts/generate_doc_samples.py`` after changing the demo paper or the output of
a command that a sample shows, and add a run with ``--with-tex`` when the output of
``check``, ``prepare`` or ``doctor`` changed. ``--check`` fails instead of writing when
anything is out of date and prints the difference. CI's locked quality job runs ``--check``,
every unit job compares the samples that need no TeX, and the live-macos job runs
``--check --with-tex``.
"""

from __future__ import annotations

import argparse
import difflib
import functools
import importlib.util
import io
import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from rich.console import Console
from rich.text import Text

ROOT = Path(__file__).resolve().parents[1]
DOCS = ROOT / "docs"
DEMO_PAPER = ROOT / "examples" / "demo-paper"
NESTED_PAPER = ROOT / "examples" / "nested-paper"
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
# A sample that builds a paper, or the doctor with its Biber test on macOS, takes longer.
TEX_TIMEOUT_SECONDS = 600
# How many trailing lines of a run's output a failure shows.
OUTPUT_TAIL_LINES = 20
SAMPLE_BEGIN = "% Begin generated sample: {name}\n"
SAMPLE_END = "% End generated sample\n"
SAMPLE_MARKER = re.compile(r"^% Begin generated sample: (\S+)$", re.MULTILINE)
# A sample runs in a new folder under /tmp, and Fledge prints its path in full. The longest
# line that names it, the Next line of the prepare sample, has 53 other characters, so a
# longer path would make Rich wrap that line where the quoted, shorter path does not.
SHORT_TEMPORARY_ROOT = Path("/tmp")
LONGEST_RUN_FOLDER = WIDTH - 53
# A row of the doctor's tool table: the indented tool name, then its version line, which
# ends with "(optional)" for a tool the run did not need.
TOOL_ROW = re.compile(r"^(  \S+ +)(.+?)((?: \(optional\))?)$")
# What a quoted tool version becomes, because it differs from computer to computer.
OMITTED_VERSION = "…"


def without_tool_versions(output: str) -> str:
    """Replace each version in the doctor's tool table with ``OMITTED_VERSION``.

    Args:
        output: The quoted output of ``fledge doctor``.

    Returns:
        ``output`` with the version line of every row below the ``Tool  Version`` heading
        replaced, up to the blank line that ends the table; the tool names and the
        "(optional)" marks stay.
    """
    lines = output.splitlines()
    in_table = False
    for index, line in enumerate(lines):
        if not line:
            in_table = False
        elif in_table and (row := TOOL_ROW.match(line)):
            lines[index] = f"{row[1]}{OMITTED_VERSION}{row[3]}"
        elif line.split() == ["Tool", "Version"]:
            in_table = True
    return "".join(f"{line}\n" for line in lines)


@dataclass(frozen=True)
class Sample:
    """A terminal sample that a documentation page quotes, and the run that produces it.

    Attributes:
        name: The name after ``% Begin generated sample:`` in the page.
        page: The file name of the page in ``docs``.
        arguments: The command-line arguments after ``python -m latexprep``.
        exit_code: The exit code the run must end with; any other fails the generation.
        paper: The folder copied into the run's folder as ``paper``, or ``None``.
        appended: Text appended to files of the copy, by path relative to ``paper``.
        tex: Whether the run needs TeX, which puts the sample behind ``--with-tex``.
        stream: The output the sample quotes.
        normalize: What else to replace in the quoted output, such as tool versions.
    """

    name: str
    page: str
    arguments: tuple[str, ...]
    exit_code: int
    paper: Path | None = None
    appended: tuple[tuple[str, str], ...] = ()
    tex: bool = False
    stream: Literal["stdout", "stderr"] = "stdout"
    normalize: Callable[[str], str] | None = None


SAMPLES = (
    Sample("rule-tex005", "findings.md", ("rule", "TEX005"), exit_code=0),
    Sample("missing-input", "reports.md", ("inspect", "paper"), exit_code=4, stream="stderr"),
    Sample(
        "submission-text-preview",
        "submission-text.md",
        ("submission-text", "paper"),
        exit_code=0,
        paper=DEMO_PAPER,
    ),
    Sample(
        "inspect-compact",
        "report-format.md",
        (*INSPECT_ARGUMENTS, "--output-format", "compact"),
        exit_code=BLOCKED_EXIT_CODE,
        paper=DEMO_PAPER,
    ),
    Sample(
        "prepare-warning",
        "reports.md",
        ("prepare", "paper", "--output", "submission", "--isolated", "--offline", "--quiet"),
        exit_code=1,
        paper=NESTED_PAPER,
        appended=(("sections/results.tex", "TODO: add the timing results.\n"),),
        tex=True,
    ),
    Sample(
        "check-blocked",
        "reports.md",
        ("check", "paper", "--isolated", "--offline", "--quiet"),
        exit_code=BLOCKED_EXIT_CODE,
        paper=DEMO_PAPER,
        tex=True,
    ),
    Sample(
        "doctor-passed",
        "doctor.md",
        ("doctor", "--quiet"),
        exit_code=0,
        tex=True,
        normalize=without_tool_versions,
    ),
)


class SampleError(Exception):
    """A sample's run did not end as the sample expects, or its page has no block for it."""


@functools.cache
def _check_docs() -> Any:
    """Load the sibling ``generate_check_docs.py``, whose ``_replace_block`` fills a block."""
    path = Path(__file__).resolve().parent / "generate_check_docs.py"
    spec = importlib.util.spec_from_file_location("generate_check_docs", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def inspection_environment(inherited: Mapping[str, str], *, color: bool) -> dict[str, str]:
    """Return the environment of the runs that the image and the samples show.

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


def output_tails(completed: subprocess.CompletedProcess[str]) -> str:
    """Return the last ``OUTPUT_TAIL_LINES`` lines of a run's standard output and error."""
    stdout, stderr = (
        "\n".join(text.splitlines()[-OUTPUT_TAIL_LINES:])
        for text in (completed.stdout, completed.stderr)
    )
    return f"Standard output (end):\n{stdout}\nStandard error (end):\n{stderr}"


def failure_message(completed: subprocess.CompletedProcess[str]) -> str:
    """Describe an inspection that did not exit with ``BLOCKED_EXIT_CODE``.

    Args:
        completed: The finished inspection.

    Returns:
        The exit codes and the last ``OUTPUT_TAIL_LINES`` lines of standard output and
        standard error.
    """
    return (
        f"fledge {' '.join(INSPECT_ARGUMENTS)} exited with {completed.returncode}, not "
        f"{BLOCKED_EXIT_CODE}; the demo paper in {DEMO_PAPER.relative_to(ROOT)} should be "
        f"blocked by its planted problems.\n{output_tails(completed)}"
    )


def quoted_output(output: str, folder: Path) -> str:
    """Return ``output`` as a page quotes it, with paths relative to the run's ``folder``.

    Args:
        output: What the run wrote to the stream its sample quotes.
        folder: The folder the run ran in.

    Returns:
        ``output`` with ``folder``, as given and resolved, left out of every path, without
        trailing blanks or leading and trailing blank lines, and ending with a newline.

    Raises:
        SampleError: Part of the folder's name is left because Rich broke its path.
    """
    for prefix in sorted({f"{folder.resolve()}/", f"{folder}/"}, key=len, reverse=True):
        output = output.replace(prefix, "")
    if folder.name in output:
        raise SampleError(f"the output breaks the path of the run's folder {folder}")
    lines = [line.rstrip() for line in output.strip("\n").splitlines()]
    return "".join(f"{line}\n" for line in lines)


def run_sample(sample: Sample) -> str:
    """Run the command of ``sample`` in a new folder and return its output as quoted.

    Args:
        sample: The sample to produce.

    Returns:
        The quoted output (see :func:`quoted_output`), normalized as the sample says.

    Raises:
        SampleError: The run ended with another exit code than the sample's, or the path
            of its folder is too long to stay on one line.
        subprocess.TimeoutExpired: The run took longer than its timeout.
    """
    root = SHORT_TEMPORARY_ROOT if SHORT_TEMPORARY_ROOT.is_dir() else None
    with tempfile.TemporaryDirectory(prefix="fledge-", dir=root) as temporary:
        folder = Path(temporary)
        if len(str(folder.resolve())) > LONGEST_RUN_FOLDER:
            raise SampleError(f"the path of the run's folder {folder} is too long")
        if sample.paper is not None:
            shutil.copytree(sample.paper, folder / "paper")
        for relative, text in sample.appended:
            with (folder / "paper" / relative).open("a", encoding="utf-8") as appended:
                appended.write(text)
        completed = subprocess.run(
            [sys.executable, "-m", "latexprep", *sample.arguments],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            cwd=folder,
            env=inspection_environment(os.environ, color=False),
            encoding="utf-8",
            timeout=TEX_TIMEOUT_SECONDS if sample.tex else TIMEOUT_SECONDS,
            check=False,
        )
        if completed.returncode != sample.exit_code:
            raise SampleError(
                f"fledge {' '.join(sample.arguments)} exited with {completed.returncode}, "
                f"not {sample.exit_code}.\n{output_tails(completed)}"
            )
        quoted = quoted_output(getattr(completed, sample.stream), folder)
    return sample.normalize(quoted) if sample.normalize else quoted


def quoted_sample(page: str, name: str) -> str | None:
    """Return the body of the generated block ``name`` in ``page``, or ``None`` without one."""
    begin = SAMPLE_BEGIN.format(name=name)
    if begin not in page:
        return None
    start = page.index(begin) + len(begin)
    return page[start : page.index(SAMPLE_END, start)]


def render_sample(page: str, name: str, output: str) -> str:
    """Return ``page`` with its generated block ``name`` quoting ``output`` as text.

    Raises:
        SampleError: The page has no ``% Begin generated sample: NAME`` line.
    """
    begin = SAMPLE_BEGIN.format(name=name)
    if begin not in page:
        raise SampleError(f"the page has no line {begin.strip()!r}")
    block = f"```text\n{output}```\n"
    return _check_docs()._replace_block(page, begin, SAMPLE_END, block)


def refresh_samples(samples: Sequence[Sample], *, check: bool, command: str) -> int:
    """Regenerate ``samples`` in their pages, or with ``check`` compare them only.

    Every sample runs before a page is written, so a failing run writes nothing.

    Args:
        samples: The samples to produce.
        check: Whether to report out-of-date pages, with the difference, instead of
            writing them.
        command: The command that regenerates these samples, for the messages.

    Returns:
        0 when the pages were written or are up to date; 1 when a sample failed or, with
        ``check``, a page is out of date.
    """
    pages: dict[str, str] = {}
    failed = False
    for sample in samples:
        try:
            page = pages.get(sample.page) or (DOCS / sample.page).read_text(encoding="utf-8")
            pages[sample.page] = render_sample(page, sample.name, run_sample(sample))
        except SampleError as error:
            print(f"docs/{sample.page}, sample {sample.name}: {error}", file=sys.stderr)
            failed = True
    if failed:
        return 1
    stale = False
    for name, expected in pages.items():
        path = DOCS / name
        current = path.read_text(encoding="utf-8")
        if current == expected:
            continue
        if not check:
            path.write_text(expected, encoding="utf-8", newline="\n")
            continue
        stale = True
        print(f"docs/{name} quotes an out-of-date sample; run {command}", file=sys.stderr)
        sys.stderr.writelines(
            difflib.unified_diff(
                current.splitlines(keepends=True),
                expected.splitlines(keepends=True),
                fromfile=f"docs/{name}",
                tofile=f"docs/{name} (generated)",
            )
        )
    return 1 if stale else 0


def refresh_image(*, check: bool) -> int:
    """Regenerate the README image, or with ``check`` compare it only.

    Returns:
        0 when the image was written or is up to date; 1 when the inspection did not exit
        with ``BLOCKED_EXIT_CODE`` or, with ``check``, when the image is out of date.
    """
    completed = inspect_demo_paper(color=True)
    if completed.returncode != BLOCKED_EXIT_CODE:
        print(failure_message(completed), file=sys.stderr)
        return 1
    expected = render_image(completed.stdout)
    current = IMAGE.read_text(encoding="utf-8") if IMAGE.is_file() else ""
    if current == expected:
        return 0
    if check:
        print(
            f"The README image is out of date ({os.path.relpath(IMAGE, ROOT)}); "
            "run scripts/generate_doc_samples.py",
            file=sys.stderr,
        )
        return 1
    IMAGE.write_text(expected, encoding="utf-8", newline="\n")
    return 0


def main(arguments: list[str]) -> int:
    """Regenerate the image and the samples, or verify they are up to date with ``--check``.

    Args:
        arguments: The command-line arguments after the script name.

    Returns:
        0 when everything was written or is up to date; 1 when a run did not end as
        expected or, with ``--check``, when anything is out of date.
    """
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument(
        "--check",
        action="store_true",
        help="fail when anything is out of date instead of writing it",
    )
    parser.add_argument(
        "--with-tex",
        action="store_true",
        help="handle the samples that run TeX instead of the image and the other samples",
    )
    parsed = parser.parse_args(arguments)
    if parsed.with_tex:
        samples = [sample for sample in SAMPLES if sample.tex]
        command = "scripts/generate_doc_samples.py --with-tex"
        return refresh_samples(samples, check=parsed.check, command=command)
    image = refresh_image(check=parsed.check)
    samples = [sample for sample in SAMPLES if not sample.tex]
    command = "scripts/generate_doc_samples.py"
    return max(image, refresh_samples(samples, check=parsed.check, command=command))


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
