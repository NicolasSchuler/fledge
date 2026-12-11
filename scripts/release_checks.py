#!/usr/bin/env python3
"""Checks that run before a release is published and on every pull request.

``version [--tag TAG]``
    The distribution name, the single version definition (``latexprep.__version__``)
    and an optional release tag must agree. With a tag, README.md must also be ready
    to be the PyPI description of the release: it installs from PyPI rather than from
    a GitHub tag, does not say that Fledge is not on PyPI or that something comes with
    the next release, and links no relative address. Reads files only; nothing is
    imported.
``wheel DIST_DIRECTORY``
    Install the one built wheel into a fresh virtual environment and run it from
    another directory, so a file missing from the wheel cannot be hidden by the
    source tree: ``--version``, ``--help`` and an offline inspection of the example
    in ``docs/examples.md``, which needs no TeX or PDF tools and must pass.
``sdist DIST_DIRECTORY``
    Extract the one built source archive, install it into a fresh virtual environment
    with pytest, and run the documentation and packaging tests from the extracted
    tree, so a file those tests read but the archive lacks fails here. Pip needs
    network access to fetch the dependencies.
``installed VERSION``
    Used by ``wheel`` inside the fresh environment: the installed distribution, its
    commands and its shipped presets match the expected version and the source tree.
"""

from __future__ import annotations

import argparse
import ast
import json
import re
import subprocess
import sys
import tarfile
import tempfile
import tomllib
from collections.abc import Sequence
from importlib import metadata, resources
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DISTRIBUTION = "fledge-latex"
COMMANDS = ("fledge", "latex-prep")
VERSION_ATTRIBUTE = "latexprep.__version__"
# Package data besides the presets, which are compared with the source directory.
PACKAGED_RESOURCES = ("loaded_options_hook.tex", "report.css")

# The offline example of docs/examples.md, kept here so that this script needs nothing but
# itself; tests/architecture/test_process_boundary.py checks that both copies agree.
DEMO_MAIN_TEX = r"""\documentclass{article}
\title{A small paper}
\author{Example Author}
\date{}
\begin{document}
\maketitle
\begin{abstract}
A minimal project for checking a local source bundle.
\end{abstract}
\section{Introduction}
The source cites a book about TeX~\cite{knuth1984}.
\bibliographystyle{plain}
\bibliography{references}
\end{document}
"""
DEMO_REFERENCES_BIB = """@book{knuth1984,
  author = {Donald E. Knuth},
  title = {The {TeXbook}},
  year = {1984},
  publisher = {Addison-Wesley}
}
"""
DEMO_INSPECT_OPTIONS = ("--main", "main.tex", "--isolated", "--offline", "--json", "--quiet")
# The inspection takes about a second; one that hangs must not hold the job until it times out.
DEMO_TIMEOUT_SECONDS = 300
# How many trailing lines of the inspection's stdout and stderr a failure shows.
OUTPUT_TAIL_LINES = 20
# The tests that run from the extracted source archive; they read files outside the package.
SDIST_TESTS = (
    "tests/architecture/test_docs.py",
    "tests/architecture/test_editor_extension.py",
    "tests/architecture/test_packaging.py",
)
SDIST_TEST_REQUIREMENT = "pytest>=9,<10"
# PyPI shows the README of each upload as the project description, without the repository
# around it, and never changes it. A release README therefore installs from PyPI, says
# nothing that the upload itself makes untrue, and links only absolute addresses.
README_GIT_INSTALL = re.compile(r"fledge\.git@v|--branch v")
README_RAW_IMAGE_TAG = re.compile(
    r"https://raw\.githubusercontent\.com/NicolasSchuler/fledge/(v\d+\.\d+\.\d+)/"
)
README_STALE_PHRASES = ("not on PyPI", "from the next release")
# Code shows its text literally, so a link-like text inside it is no link.
README_CODE = re.compile(r"```.*?```|`[^`\n]+`", re.DOTALL)
README_ADDRESS = re.compile(
    r"\]\(\s*<?([^)\s>]*)"  # a Markdown link or image: [text](address), ![alt](address)
    r"|^ {0,3}\[[^\]]+\]:\s*<?([^\s>]+)"  # a link reference definition: [name]: address
    r"|\b(?:href|src)\s*=\s*[\"']([^\"']*)[\"']",  # an HTML attribute
    re.MULTILINE | re.IGNORECASE,
)
ABSOLUTE_ADDRESS = re.compile(r"[a-z][a-z0-9+.-]*:", re.IGNORECASE)


def declared_version(root: Path = ROOT) -> str:
    """Return the string assigned to ``__version__`` in ``latexprep/__init__.py``."""
    init = root / "src" / "latexprep" / "__init__.py"
    for node in ast.parse(init.read_text(encoding="utf-8")).body:
        if isinstance(node, ast.Assign) and any(
            isinstance(target, ast.Name) and target.id == "__version__" for target in node.targets
        ):
            value = ast.literal_eval(node.value)
            if isinstance(value, str):
                return value
    raise SystemExit(f"{init} does not assign a string literal to __version__")


def version_problems(root: Path = ROOT, tag: str = "") -> list[str]:
    """Describe every way the metadata, the module version and the tag disagree."""
    pyproject = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    project = pyproject["project"]
    problems = []
    if project["name"] != DISTRIBUTION:
        problems.append(
            f"pyproject.toml names the distribution {project['name']!r}, not {DISTRIBUTION!r}"
        )
    dynamic = pyproject.get("tool", {}).get("setuptools", {}).get("dynamic", {})
    if "version" in project:
        problems.append(
            "pyproject.toml sets a literal version; the only definition is "
            f"{VERSION_ATTRIBUTE}, read through [tool.setuptools.dynamic]"
        )
    elif "version" not in project.get("dynamic", ()) or dynamic.get("version") != {
        "attr": VERSION_ATTRIBUTE
    }:
        problems.append(
            f"pyproject.toml must declare dynamic = ['version'] with attr = {VERSION_ATTRIBUTE!r}"
        )
    version = declared_version(root)
    if tag and tag != f"v{version}":
        problems.append(
            f"release tag {tag!r} does not match {VERSION_ATTRIBUTE} {version} "
            f"(expected 'v{version}')"
        )
    if tag:
        problems.extend(readme_problems(root, tag=tag))
    return problems


def readme_problems(root: Path = ROOT, *, tag: str = "") -> list[str]:
    """Describe what keeps README.md from being the PyPI description of a release.

    Args:
        root: The source tree that holds README.md.
        tag: Optional release tag (such as ``v0.5.0``); when given, any
            ``raw.githubusercontent.com`` image URL pinned to a tag must match it.

    Returns:
        One sentence per problem: an installation from a GitHub tag, a stale raw
        image tag, a phrase that the upload makes untrue, and each relative link or
        image.
    """
    path = root / "README.md"
    if not path.is_file():
        return ["README.md is missing; it is the PyPI description of the release"]
    readme = path.read_text(encoding="utf-8")
    problems = []
    if README_GIT_INSTALL.search(readme):
        problems.append(
            "README.md installs Fledge from a GitHub tag (fledge.git@v or --branch v); "
            "the release commit switches it to pipx install fledge-latex"
        )
    if tag:
        for match in README_RAW_IMAGE_TAG.finditer(readme):
            pinned = match.group(1)
            if pinned != tag:
                problems.append(
                    f"README.md pins a raw image URL to {pinned!r}, not {tag!r}; "
                    "update the image tag in the release commit"
                )
    problems.extend(
        f"README.md says {phrase!r}, which the PyPI page of the release would keep showing"
        for phrase in README_STALE_PHRASES
        if phrase.lower() in readme.lower()
    )
    for match in README_ADDRESS.finditer(README_CODE.sub("", readme)):
        address = next(group for group in match.groups() if group is not None)
        if not ABSOLUTE_ADDRESS.match(address):
            problems.append(
                f"README.md links the relative address {address!r}, which PyPI cannot "
                "resolve; use an absolute https:// URL"
            )
    return problems


def check_version(tag: str) -> int:
    problems = version_problems(tag=tag)
    for problem in problems:
        print(f"::error::{problem}")
    if problems:
        return 1
    version = declared_version()
    if not tag:
        print("No release tag (manual run): checked the package metadata only.")
    print(f"Version {version} is consistent.")
    return 0


def check_wheel(dist: Path) -> int:
    wheels = sorted(dist.glob("*.whl"))
    if len(wheels) != 1:
        print(f"::error::Expected exactly one wheel in {dist}, found {len(wheels)}")
        return 1
    version = declared_version()
    with tempfile.TemporaryDirectory(prefix="wheel-smoke-") as temporary:
        environment = Path(temporary) / "venv"
        subprocess.run([sys.executable, "-m", "venv", str(environment)], check=True)
        python = environment / "bin" / "python"
        subprocess.run(
            [str(python), "-m", "pip", "install", "--disable-pip-version-check", str(wheels[0])],
            check=True,
        )
        # Run from another directory so the checkout cannot shadow the installed package.
        for command in COMMANDS:
            printed = subprocess.run(
                [str(environment / "bin" / command), "--version"],
                cwd=temporary,
                check=True,
                capture_output=True,
                text=True,
            ).stdout.strip()
            if printed != f"fledge, version {version}":
                print(
                    f"::error::{command} --version printed {printed!r}, expected version {version}"
                )
                return 1
        subprocess.run(
            [str(environment / "bin" / "fledge"), "--help"],
            cwd=temporary,
            check=True,
            stdout=subprocess.DEVNULL,
        )
        fledge = [str(environment / "bin" / "fledge")]
        if inspect_offline_demo(fledge, Path(temporary) / "offline-example") != 0:
            return 1
        if check_lsp_without_extra(fledge, Path(temporary)) != 0:
            return 1
        script = Path(__file__).resolve()
        installed = [str(python), "-I", str(script), "installed", version]
        return subprocess.run(installed, cwd=temporary, check=False).returncode


def check_sdist(dist: Path) -> int:
    archives = sorted(dist.glob("*.tar.gz"))
    if len(archives) != 1:
        print(f"::error::Expected exactly one source archive in {dist}, found {len(archives)}")
        return 1
    with tempfile.TemporaryDirectory(prefix="sdist-tests-") as temporary:
        extracted = Path(temporary) / "source"
        # The "data" filter refuses members that would land outside ``extracted``.
        with tarfile.open(archives[0]) as archive:
            archive.extractall(extracted, filter="data")
        roots = [path for path in extracted.iterdir() if path.is_dir()]
        if len(roots) != 1:
            print(
                f"::error::{archives[0].name} should hold one top-level directory, "
                f"found {len(roots)}"
            )
            return 1
        source = roots[0]
        environment = Path(temporary) / "venv"
        subprocess.run([sys.executable, "-m", "venv", str(environment)], check=True)
        python = str(environment / "bin" / "python")
        subprocess.run(
            [
                python,
                "-m",
                "pip",
                "install",
                "--disable-pip-version-check",
                str(source),
                SDIST_TEST_REQUIREMENT,
            ],
            check=True,
        )
        # Run inside the extracted tree, so the tests read its files and not the checkout's.
        tests = [python, "-m", "pytest", *SDIST_TESTS, "-q", "-p", "no:cacheprovider"]
        return subprocess.run(tests, cwd=source, check=False).returncode


def inspect_offline_demo(fledge: Sequence[str], directory: Path) -> int:
    """Inspect the offline example with ``fledge``, a command and its leading arguments.

    The example is written below ``directory``, a new directory that is also the working
    directory. Returns 0 when the run exits with 0 and its JSON report says ``passed``. A
    failure prints the report's errors and warnings or, when stdout holds no report, the end
    of stdout, and the end of stderr.
    """
    paper = directory / "paper"
    paper.mkdir(parents=True)
    (paper / "main.tex").write_text(DEMO_MAIN_TEX, encoding="utf-8")
    (paper / "references.bib").write_text(DEMO_REFERENCES_BIB, encoding="utf-8")
    try:
        completed = subprocess.run(
            [*fledge, "inspect", str(paper), *DEMO_INSPECT_OPTIONS],
            cwd=directory,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=DEMO_TIMEOUT_SECONDS,
            check=False,
        )
    except subprocess.TimeoutExpired as expired:
        print(
            "::error::fledge inspect of the offline example did not finish within "
            f"{DEMO_TIMEOUT_SECONDS} seconds"
        )
        _print_tail("stdout", expired.stdout)
        _print_tail("stderr", expired.stderr)
        return 1
    report = _json_object(completed.stdout)
    outcome = report.get("outcome")
    if completed.returncode == 0 and outcome == "passed":
        # Flushed so that the line precedes the output of the next check, a child process.
        print(
            "fledge inspect passed the offline example of docs/examples.md (exit code 0).",
            flush=True,
        )
        return 0
    print(
        f"::error::fledge inspect of the offline example exited with {completed.returncode} "
        f"and outcome {outcome!r}; expected 0 and 'passed'"
    )
    for line in _errors_and_warnings(report):
        print(f"  {line}")
    if not report:
        _print_tail("stdout", completed.stdout)
    _print_tail("stderr", completed.stderr)
    return 1


def check_lsp_without_extra(fledge: Sequence[str], directory: Path) -> int:
    """Verify ``fledge lsp`` fails cleanly with install guidance when ``pygls`` is absent."""
    try:
        completed = subprocess.run(
            [*fledge, "lsp"],
            stdin=subprocess.DEVNULL,
            cwd=directory,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=DEMO_TIMEOUT_SECONDS,
            check=False,
        )
    except subprocess.TimeoutExpired as expired:
        print(
            "::error::fledge lsp without the lsp extra did not finish within "
            f"{DEMO_TIMEOUT_SECONDS} seconds"
        )
        _print_tail("stdout", expired.stdout)
        _print_tail("stderr", expired.stderr)
        return 1
    if completed.returncode == 4 and not completed.stdout and "pygls" in completed.stderr:
        print("fledge lsp reported missing pygls cleanly (exit code 4).", flush=True)
        return 0
    print(
        f"::error::fledge lsp without the lsp extra exited with {completed.returncode}; "
        "expected exit code 4, empty stdout and a message naming pygls"
    )
    _print_tail("stdout", completed.stdout)
    _print_tail("stderr", completed.stderr)
    return 1


def _print_tail(stream: str, output: str | bytes | None) -> None:
    """Print the last lines a child wrote to ``stream``, or that it wrote nothing there.

    ``output`` is bytes when it comes from ``subprocess.TimeoutExpired``.
    """
    if isinstance(output, bytes):
        output = output.decode("utf-8", errors="replace")
    lines = (output or "").strip().splitlines()[-OUTPUT_TAIL_LINES:]
    for line in lines or ["(empty)"]:
        print(f"  {stream}: {line}")


def _json_object(text: str) -> dict[str, object]:
    """The JSON object in ``text``, or an empty one when ``text`` holds none."""
    try:
        value = json.loads(text)
    except json.JSONDecodeError:
        return {}
    return value if isinstance(value, dict) else {}


def _errors_and_warnings(report: dict[str, object]) -> list[str]:
    """One line per error or warning in ``report`` that did not pass: its code and message."""
    findings = report.get("findings")
    return [
        f"{finding.get('code') or finding.get('rule')}: {finding.get('message')}"
        for finding in (findings if isinstance(findings, list) else [])
        if isinstance(finding, dict)
        and finding.get("severity") in {"error", "warning"}
        and finding.get("status") != "passed"
    ]


def check_installed(expected_version: str) -> int:
    import latexprep

    distribution = metadata.distribution(DISTRIBUTION)
    if distribution.version != expected_version:
        print(f"Installed version {distribution.version} is not {expected_version}")
        return 1
    if "site-packages" not in Path(latexprep.__file__).parts:
        print(f"latexprep was imported from {latexprep.__file__}, not the installed wheel")
        return 1
    source = sorted(path.name for path in (ROOT / "src/latexprep/presets").glob("*.toml"))
    shipped = sorted(
        entry.name
        for entry in (resources.files("latexprep") / "presets").iterdir()
        if entry.name.endswith(".toml")
    )
    if not source or shipped != source:
        print(f"latexprep/presets/*.toml in the wheel {shipped} differ from the source {source}")
        return 1
    vale_source = sorted(
        path.name for path in (ROOT / "src/latexprep/vale_styles/FledgeAcademic").glob("*.yml")
    )
    vale_shipped = sorted(
        entry.name
        for entry in (resources.files("latexprep") / "vale_styles" / "FledgeAcademic").iterdir()
        if entry.name.endswith(".yml")
    )
    if not vale_source or vale_shipped != vale_source:
        print(
            f"latexprep/vale_styles/FledgeAcademic/*.yml in the wheel {vale_shipped} "
            f"differ from the source {vale_source}"
        )
        return 1
    if not (resources.files("latexprep") / "vale_styles" / "FledgeAcademic" / "NOTICE").is_file():
        print("The wheel does not ship latexprep/vale_styles/FledgeAcademic/NOTICE")
        return 1
    missing = [
        name for name in PACKAGED_RESOURCES if not (resources.files("latexprep") / name).is_file()
    ]
    if missing:
        print(f"The wheel does not ship {', '.join(missing)}")
        return 1
    print(f"{DISTRIBUTION} {distribution.version} ships presets: {', '.join(shipped)}")
    return 0


def main(arguments: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    commands = parser.add_subparsers(dest="command", required=True)
    version = commands.add_parser("version", help="check the name, version and release tag")
    version.add_argument("--tag", default="", help="release tag such as vX.Y.Z; empty to skip")
    wheel = commands.add_parser("wheel", help="install and run the built wheel")
    wheel.add_argument("dist", type=Path, help="directory holding exactly one built wheel")
    sdist = commands.add_parser("sdist", help="run the docs and packaging tests from the sdist")
    sdist.add_argument("dist", type=Path, help="directory holding exactly one source archive")
    installed = commands.add_parser("installed", help="check the installed distribution")
    installed.add_argument("version")
    parsed = parser.parse_args(arguments)
    if parsed.command == "version":
        return check_version(parsed.tag)
    if parsed.command == "wheel":
        return check_wheel(parsed.dist)
    if parsed.command == "sdist":
        return check_sdist(parsed.dist)
    return check_installed(parsed.version)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
