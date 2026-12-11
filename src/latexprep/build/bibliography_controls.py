r"""Which bibliography backend a build's fresh control files require.

BibTeX leaves a ``\bibdata`` line in the ``.aux`` file and Biber a ``.bcf`` control
file. Reading them as literal text shows which backend the document needs, without
running either one: this is evidence of a requirement, not proof that a backend ran.
A control file that is linked, too large, malformed or declares an entity is reported
as uncertainty rather than trusted. The latexmk rule database and the recorder trace
are ``build_dependencies``'s concern.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Literal

from ..core.cancellation import cancellation_point
from ..core.errors import PreparationError
from ..core.file_safety import FileTooLargeError, read_regular_file
from ..tex.tex_lexer import ParseLimitExceeded, scan_source_commands

_MAX_CONTROL_FILES = 1000
_BCF_DECLARATION = re.compile(r"<!\s*(?:DOCTYPE|ENTITY)", re.IGNORECASE)
_BIBLIOGRAPHY_COVERAGE = "Fresh .bcf and .aux backend requirements, not proof of backend execution."

ObservedBackend = Literal["bibtex", "biber"]


@dataclass(frozen=True, slots=True)
class BibliographyControl:
    """One control file that shows a backend requirement.

    Attributes:
        path: The control file, relative to the build's output directory.
        backend: The backend the file requires.
        evidence: The kind of control file: a Biber ``bcf`` or a BibTeX ``aux``.
    """

    path: str
    backend: ObservedBackend
    evidence: Literal["bcf", "aux"]


@dataclass(frozen=True, slots=True)
class BibliographyEvidence:
    """Backends that fresh control files require; this does not assert a backend ran.

    Attributes:
        observed_backends: The required backends, sorted.
        control_files: The control files that show a requirement.
        uncertainty: Why control evidence was skipped or not trusted, one reason each.
    """

    observed_backends: tuple[ObservedBackend, ...]
    control_files: tuple[BibliographyControl, ...]
    uncertainty: tuple[str, ...]
    observed_citations: tuple[str, ...] = ()
    observed_nocite_all: bool = False

    def to_details(self) -> dict[str, object]:
        """Return the evidence as report details, with a note on what it covers.

        Returns:
            The backends, the control files, the uncertainty and the coverage note.
        """
        return {
            "observed_backends": list(self.observed_backends),
            "control_files": [asdict(control) for control in self.control_files],
            "uncertainty": list(self.uncertainty),
            "observed_citations": list(self.observed_citations),
            "observed_nocite_all": self.observed_nocite_all,
            "coverage": _BIBLIOGRAPHY_COVERAGE,
        }


def read_bibliography_evidence(
    output: Path, limit: int, *, root: Path | None = None
) -> BibliographyEvidence:
    """Read fresh backend control files; this does not assert a backend ran.

    A ``.bcf`` beside an ``.aux`` of the same stem shows Biber, so that ``.aux`` is not
    read as BibTeX evidence. A control file that is linked, too large, malformed or
    declares an entity becomes an uncertainty instead of evidence.

    Args:
        output: The build's output directory, searched recursively.
        limit: The largest number of bytes all control files may hold together.
        root: The trusted workspace containing the output directory, if given.

    Returns:
        The required backends, the control files that show them and the uncertainty.
    """
    if output.is_symlink() or not output.is_dir():
        return BibliographyEvidence((), (), ("Build output is not an owned directory",))
    backends: set[ObservedBackend] = set()
    controls: list[BibliographyControl] = []
    uncertainty: list[str] = []
    files: list[Path] = []
    for path in output.rglob("*"):
        cancellation_point()
        if path.suffix not in {".bcf", ".aux"}:
            continue
        if len(files) >= _MAX_CONTROL_FILES:
            uncertainty.append(f"Bibliography control evidence exceeds {_MAX_CONTROL_FILES} files")
            break
        files.append(path)
    biber_stems: set[Path] = set()
    citations: set[str] = set()
    nocite_all = False
    total = 0
    for path in sorted(files, key=lambda item: (item.suffix != ".bcf", str(item))):
        cancellation_point()
        relative = path.relative_to(output).as_posix()
        try:
            data = _read_control(path, output if root is None else root, limit, total)
            total += len(data)
            text = data.decode("utf-8")
            if path.suffix == ".bcf":
                bcf_keys, bcf_all = _parse_biber_control(text)
                citations.update(bcf_keys)
                nocite_all = nocite_all or bcf_all
                biber_stems.add(path.with_suffix(""))
                backends.add("biber")
                controls.append(BibliographyControl(relative, "biber", "bcf"))
            elif path.with_suffix("") not in biber_stems:
                declares, aux_keys, aux_all = _parse_aux_control(text)
                citations.update(aux_keys)
                nocite_all = nocite_all or aux_all
                if declares:
                    backends.add("bibtex")
                    controls.append(BibliographyControl(relative, "bibtex", "aux"))
        except (
            OSError,
            UnicodeError,
            ET.ParseError,
            ParseLimitExceeded,
            PreparationError,
        ) as error:
            uncertainty.append(f"{relative}: {error}")
    return BibliographyEvidence(
        tuple(sorted(backends)),
        tuple(controls),
        tuple(uncertainty),
        observed_citations=tuple(sorted(citations)),
        observed_nocite_all=nocite_all,
    )


def _read_control(path: Path, root: Path, limit: int, total: int) -> bytes:
    """Read one owned control file and explain a refusal in terms of the shared limit."""
    try:
        return read_regular_file(path, limit - total, root=root)
    except FileTooLargeError:
        raise PreparationError(
            "combined control evidence exceeds the diagnostic size limit"
            if total
            else "control file exceeds the diagnostic size limit"
        ) from None
    except OSError:
        raise PreparationError("control file is not an owned regular file") from None


def _record_bcf_token(token: str, keys: set[str]) -> bool:
    """Add ``token`` to ``keys`` and return whether it is the ``*`` nocite-all wildcard."""
    cleaned = token.strip()
    if cleaned == "*":
        return True
    if cleaned:
        keys.add(cleaned)
    return False


def _parse_biber_control(text: str) -> tuple[set[str], bool]:
    """Validate a ``.bcf`` control file and extract its ``<bcf:citekey>`` entries.

    Args:
        text: The text of the ``.bcf`` file.

    Returns:
        ``(citekeys, nocite_all)`` where ``nocite_all`` is true if ``*`` was cited.

    Raises:
        PreparationError: The text declares a DOCTYPE or an entity, or its root element
            is not ``controlfile``.
        xml.etree.ElementTree.ParseError: The text is not well-formed XML.
    """
    if _BCF_DECLARATION.search(text):
        raise PreparationError("BCF declarations are unsupported")
    document = ET.fromstring(text)
    if document.tag.rsplit("}", 1)[-1] != "controlfile":
        raise PreparationError("BCF root is not a bibliography control file")
    keys: set[str] = set()
    nocite_all = False
    for elem in document.iter():
        cancellation_point()
        if elem.tag.rsplit("}", 1)[-1] not in {"citekey", "key"}:
            continue
        if _record_bcf_token(elem.text or "", keys):
            nocite_all = True
        for member in elem.attrib.get("members", "").split(","):
            if _record_bcf_token(member, keys):
                nocite_all = True
    return keys, nocite_all


def _parse_aux_control(text: str) -> tuple[bool, set[str], bool]:
    r"""Inspect an ``.aux`` file for ``\bibdata`` and TeX-expanded ``\citation`` keys.

    Args:
        text: The text of the ``.aux`` file.

    Returns:
        ``(declares_bibdata, citekeys, nocite_all)``.

    Raises:
        PreparationError: A ``bibdata`` declaration has no argument or an empty one.
        ParseLimitExceeded: The text exceeds the lexer's limits.
    """
    commands = scan_source_commands(text)
    resources = [command for command in commands if command.name == "bibdata"]
    if any(not command.arguments or not command.arguments[0].value for command in resources):
        raise PreparationError("AUX bibliography data declaration is incomplete")
    keys: set[str] = set()
    nocite_all = False
    for command in commands:
        cancellation_point()
        if command.name not in {"citation", "abx@aux@cite", "abx@aux@nocite"}:
            continue
        if not command.arguments:
            continue
        # \abx@aux@cite{section}{key} puts key in argument 1 when 2 args are present.
        raw_arg = (
            command.arguments[1].value
            if command.name.startswith("abx@") and len(command.arguments) >= 2
            else command.arguments[0].value
        )
        for token in raw_arg.split(","):
            key = token.strip()
            if key == "*":
                nocite_all = True
            elif key:
                keys.add(key)
    return bool(resources), keys, nocite_all
