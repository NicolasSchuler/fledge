"""Read access to a PDF's objects through qpdf's JSON version 2 output.

``parse_qpdf_json_v2`` validates the JSON envelope. ``QpdfObjectGraph`` resolves
indirect references and walks reachable dictionaries within fixed bounds, so a cyclic or
oversized object graph makes a check inconclusive instead of looping or exhausting
memory. This module interprets objects; running qpdf is ``pdf_tools``.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import NamedTuple, TypeGuard

from ...core.errors import PreparationError
from ...core.limits import MAX_PDF_NESTING_LEVELS
from .tool_output import MAX_PARSED_NODES

_OBJECT_REFERENCE = re.compile(r"[0-9]+ [0-9]+ R")


def is_object_reference(value: object) -> TypeGuard[str]:
    """Return whether ``value`` is an indirect qpdf object reference such as ``12 0 R``."""
    return isinstance(value, str) and _OBJECT_REFERENCE.fullmatch(value) is not None


class QpdfJson(NamedTuple):
    """The object table of a qpdf JSON v2 document, and its page list (empty unless requested).

    Attributes:
        objects: The object table, by key.
        pages: The page list, empty unless requested.
    """

    objects: dict[str, object]
    pages: list[object]


def parse_qpdf_json_v2(output: str, failure: str, *, pages: int | None = None) -> QpdfJson:
    """Validate the envelope of qpdf ``--json=2`` output and return its object table.

    The envelope is the format version, the ``qpdf`` entry holding the header and the
    objects, and, when ``pages`` is given, a page list of exactly that length.

    Args:
        output: The qpdf output.
        failure: The message of the error, in which the caller names what it needed.
        pages: The length the page list must have, or ``None`` to read no page list.

    Returns:
        The object table and the page list.

    Raises:
        PreparationError: The envelope deviates in any way; the message is ``failure``.
    """
    try:
        document = json.loads(output)
        if not isinstance(document, dict):
            raise ValueError("unsupported JSON shape")
        entries = document["qpdf"]
        if (
            document["version"] != 2
            or not isinstance(entries, list)
            or len(entries) != 2
            or not isinstance(entries[0], dict)
            or entries[0]["jsonversion"] != 2
            or not isinstance(entries[1], dict)
        ):
            raise ValueError("unsupported JSON shape")
        objects: dict[str, object] = entries[1]
        page_list: list[object] = []
        if pages is not None:
            raw_pages = document["pages"]
            if not isinstance(raw_pages, list) or len(raw_pages) != pages:
                raise ValueError("incomplete page data")
            page_list = raw_pages
    except (ValueError, KeyError, TypeError, RecursionError) as error:
        raise PreparationError(failure) from error
    return QpdfJson(objects, page_list)


@dataclass(slots=True, init=False)
class QpdfObjectGraph:
    """qpdf JSON v2 object access with bounded, cycle-aware reference traversal.

    Construction raises ``PreparationError`` when the object data is incomplete, holds more
    than ``MAX_PARSED_NODES`` objects or lacks a valid catalog.

    Args:
        output: The ``qpdf --json=2`` output to parse.
        pages: The number of entries the page list must have.

    Attributes:
        objects: The object table, by key.
        pages: The page list.
        root: The document catalog.
    """

    objects: dict[str, object]
    pages: list[object]
    root: dict[str, object]
    _named_dests: dict[str, object] | None

    def __init__(self, output: str, pages: int) -> None:
        document = parse_qpdf_json_v2(
            output, "qpdf did not return complete supported JSON v2 object data", pages=pages
        )
        self.objects = document.objects
        self.pages = document.pages
        self._named_dests = None
        if len(self.objects) > MAX_PARSED_NODES:
            raise PreparationError(
                f"The PDF has {len(self.objects):,} objects; object-level checks support at most "
                f"{MAX_PARSED_NODES:,}. Check a smaller PDF or turn these checks off for it."
            )
        self.root = self.dictionary(self.dictionary(self.lookup("trailer")).get("/Root"))
        if self.root.get("/Type") != "/Catalog":
            raise PreparationError("qpdf object data lacks a valid catalog")

    def lookup(self, key: str) -> object:
        """Return the value of an object, or the dictionary of a stream object.

        Args:
            key: The key in the object table, such as ``trailer`` or ``obj:12 0 R``.

        Returns:
            The value.

        Raises:
            PreparationError: The object is missing or malformed.
        """
        try:
            entry = self.objects[key]
            if not isinstance(entry, dict):
                raise TypeError("object entry is not a dictionary")
            if "value" in entry:
                return entry["value"]
            stream = entry["stream"]
            if not isinstance(stream, dict):
                raise TypeError("stream entry is not a dictionary")
            return stream["dict"]
        except (KeyError, TypeError) as error:
            raise PreparationError("qpdf contains an unresolved or malformed object") from error

    def resolve(self, value: object) -> object:
        """Follow indirect references from ``value`` to a direct object.

        Args:
            value: A value, which may be an indirect reference.

        Returns:
            The direct object; a value that is not a reference is returned as it is.

        Raises:
            PreparationError: The chain of references is cyclic or too long, or an object is
                missing or malformed.
        """
        seen: set[str] = set()
        while is_object_reference(value):
            if value in seen or len(seen) > MAX_PDF_NESTING_LEVELS:
                raise PreparationError("qpdf contains a cyclic direct-reference chain")
            seen.add(value)
            value = self.lookup("obj:" + value)
        return value

    def dictionary(self, value: object) -> dict[str, object]:
        """Resolve ``value`` to a dictionary.

        Returns:
            The dictionary.

        Raises:
            PreparationError: ``value`` cannot be resolved or is not a dictionary.
        """
        value = self.resolve(value)
        if not isinstance(value, dict):
            raise PreparationError("qpdf contains an unexpected non-dictionary object")
        return value

    def reachable_dictionaries(self) -> list[dict[str, object]]:
        """Collect every dictionary reachable from the catalog, visiting each object once.

        Returns:
            The dictionaries, the catalog first.

        Raises:
            PreparationError: The traversal exceeds its node or depth bound, or an object
                cannot be resolved.
        """
        pending: list[tuple[object, int]] = [(self.root, 0)]
        references: set[str] = set()
        result = []
        visited = 0
        while pending:
            value, depth = pending.pop()
            visited += 1
            if visited > MAX_PARSED_NODES or depth > MAX_PDF_NESTING_LEVELS:
                raise PreparationError("qpdf object graph exceeds the bounded traversal limit")
            if is_object_reference(value):
                if value in references:
                    continue
                references.add(value)
                value = self.resolve(value)
            if isinstance(value, dict):
                result.append(value)
                pending.extend((child, depth + 1) for child in value.values())
            elif isinstance(value, list):
                pending.extend((child, depth + 1) for child in value)
            if len(pending) > MAX_PARSED_NODES:
                raise PreparationError("qpdf object graph exceeds the bounded traversal limit")
        return result

    def page_reference_set(self) -> set[str]:
        """Return the set of page object references from ``self.pages``."""
        refs: set[str] = set()
        for page in self.pages:
            if isinstance(page, dict) and isinstance(ref := page.get("object"), str):
                refs.add(ref)
        return refs

    def has_destination_table(self) -> bool:
        """Return whether the catalog declares ``/Names /Dests`` or legacy ``/Dests``."""
        if "/Dests" in self.root:
            return True
        names = self.resolve(self.root.get("/Names"))
        return isinstance(names, dict) and "/Dests" in names

    def named_destinations(self) -> dict[str, object]:
        """Collect named destinations from ``/Root /Names /Dests`` and legacy ``/Root /Dests``."""
        if self._named_dests is not None:
            return self._named_dests
        dests: dict[str, object] = {}
        legacy = self.resolve(self.root.get("/Dests"))
        if isinstance(legacy, dict):
            for key, value in legacy.items():
                dests[normalize_dest_key(key)] = self.resolve(value)
        names = self.resolve(self.root.get("/Names"))
        if isinstance(names, dict) and "/Dests" in names:
            self._walk_name_tree(names["/Dests"], dests)
        self._named_dests = dests
        return dests

    def _walk_name_tree(self, root_node: object, out: dict[str, object]) -> None:
        """Walk a PDF name tree (``/Kids`` and ``/Names``) with bounded traversal."""
        pending: list[tuple[object, int]] = [(root_node, 0)]
        seen: set[str] = set()
        visited = 0
        while pending:
            raw, depth = pending.pop()
            visited += 1
            if visited > MAX_PARSED_NODES or depth > MAX_PDF_NESTING_LEVELS:
                raise PreparationError("qpdf name tree exceeds the bounded traversal limit")
            if is_object_reference(raw):
                if raw in seen:
                    continue
                seen.add(raw)
            node = self.resolve(raw)
            if not isinstance(node, dict):
                continue
            pairs = self.resolve(node.get("/Names"))
            if isinstance(pairs, list):
                for idx in range(0, len(pairs) - 1, 2):
                    key = pairs[idx]
                    if isinstance(key, str):
                        out[normalize_dest_key(key)] = self.resolve(pairs[idx + 1])
            kids = self.resolve(node.get("/Kids"))
            if isinstance(kids, list):
                pending.extend((kid, depth + 1) for kid in kids)

    def _record_action(
        self, raw: object, found: list[dict[str, object]], seen_ids: set[int]
    ) -> None:
        """Record action dictionaries (and nested arrays / ``/Next`` chains) iteratively."""
        pending: list[object] = [raw]
        steps = 0
        while pending:
            steps += 1
            if steps > MAX_PARSED_NODES:
                raise PreparationError("PDF action graph exceeds the bounded traversal limit")
            resolved = self.resolve(pending.pop())
            if isinstance(resolved, list):
                if id(resolved) in seen_ids:
                    continue
                seen_ids.add(id(resolved))
                pending.extend(reversed(resolved))
            elif isinstance(resolved, dict) and id(resolved) not in seen_ids:
                seen_ids.add(id(resolved))
                found.append(resolved)
                if "/Next" in resolved:
                    pending.append(resolved["/Next"])

    def _name_tree_values(self, tree_root: object) -> list[object]:
        """Collect values in a catalog ``/Names`` subtree, preserving object references."""
        values: list[object] = []
        seen: set[int] = set()
        pending: list[tuple[object, int]] = [(tree_root, 0)]
        while pending:
            raw, depth = pending.pop()
            if depth > MAX_PDF_NESTING_LEVELS or len(seen) >= MAX_PARSED_NODES:
                raise PreparationError("qpdf name tree exceeds the bounded traversal limit")
            node = self.resolve(raw)
            if not isinstance(node, dict) or id(node) in seen:
                continue
            seen.add(id(node))
            pairs = self.resolve(node.get("/Names"))
            if isinstance(pairs, list):
                values.extend(pairs[idx + 1] for idx in range(0, len(pairs) - 1, 2))
            kids = self.resolve(node.get("/Kids"))
            if isinstance(kids, list):
                pending.extend((kid, depth + 1) for kid in kids)
            if len(pending) + len(values) > MAX_PARSED_NODES:
                raise PreparationError("qpdf name tree exceeds the bounded traversal limit")
        return values

    def embedded_file_specs(self) -> list[object]:
        """Return the catalog's named file specifications without resolving their identities."""
        names = self.dictionary(self.root.get("/Names", {}))
        return self._name_tree_values(names.get("/EmbeddedFiles"))

    def stream_dictionary(self, reference: object) -> dict[str, object] | None:
        """Return a stream's dictionary only when the reference names a stream object."""
        if not is_object_reference(reference):
            return None
        entry = self.objects.get("obj:" + reference)
        if not isinstance(entry, dict) or "stream" not in entry or "value" in entry:
            return None
        return self.dictionary(reference)

    def action_dictionaries(self) -> list[dict[str, object]]:
        """Collect reachable dictionaries that are PDF action dictionaries.

        A dictionary counts as an action dictionary when it declares ``/Type /Action``,
        is stored under an action entry (``/A``, ``/OpenAction``, ``/Next``, or any value
        inside an ``/AA`` additional-actions dictionary), or sits in the catalog
        ``/Names /JavaScript`` name tree.
        """
        found: list[dict[str, object]] = []
        seen_ids: set[int] = set()
        names = self.resolve(self.root.get("/Names"))
        if isinstance(names, dict) and "/JavaScript" in names:
            for entry in self._name_tree_values(names["/JavaScript"]):
                self._record_action(entry, found, seen_ids)
        for node in self.reachable_dictionaries():
            if node.get("/Type") == "/Action":
                self._record_action(node, found, seen_ids)
            for key in ("/A", "/OpenAction", "/Next"):
                if key in node:
                    self._record_action(node[key], found, seen_ids)
            aa = self.resolve(node.get("/AA")) if "/AA" in node else None
            if isinstance(aa, dict):
                for entry in aa.values():
                    self._record_action(entry, found, seen_ids)
        return found

    def font_figure_sources(self) -> dict[str, str]:
        """Map indirect font object refs inside Form XObjects to ``/PTEX.FileName``."""
        mapping: dict[str, str] = {}
        for node in self.reachable_dictionaries():
            if node.get("/Subtype") != "/Form":
                continue
            raw_file = self.resolve(node.get("/PTEX.FileName"))
            if not isinstance(raw_file, str) or not raw_file.startswith("u:"):
                continue
            source_name = raw_file[2:].strip()
            if not source_name:
                continue
            resources = self.resolve(node.get("/Resources"))
            if not isinstance(resources, dict):
                continue
            fonts = self.resolve(resources.get("/Font"))
            if not isinstance(fonts, dict):
                continue
            for ref in fonts.values():
                if is_object_reference(ref):
                    mapping.setdefault(ref, source_name)
        return mapping


def normalize_dest_key(raw: str) -> str:
    """Normalize a qpdf JSON string/name destination key to a plain string."""
    if raw.startswith(("u:", "b:")):
        return raw[2:]
    if raw.startswith("/"):
        return raw[1:]
    return raw
