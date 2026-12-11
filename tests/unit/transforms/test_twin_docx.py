"""Unit tests for the bounded stdlib .docx XML paragraph reader."""

from __future__ import annotations

import io
import unittest
import zipfile
from unittest.mock import patch

from latexprep.core.errors import PreparationError
from latexprep.transforms import _twin_docx
from latexprep.transforms._twin_docx import read_docx_text
from tests.support import ProjectTestCase

_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"


def _make_docx_bytes(xml_body: str, *, include_document_xml: bool = True) -> bytes:
    """Create minimal in-memory .docx ZIP bytes containing ``word/document.xml``."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        if include_document_xml:
            zf.writestr("word/document.xml", xml_body.encode("utf-8"))
        else:
            zf.writestr("word/other.xml", b"<x/>")
    return buf.getvalue()


class TwinDocxReaderTests(ProjectTestCase):
    """Paragraph extraction, Track Changes filtering and fail-closed OOXML guards."""

    def test_reads_paragraphs_track_changes_tabs_and_breaks(self) -> None:
        xml = (
            f'<?xml version="1.0" encoding="UTF-8"?>'
            f'<w:document xmlns:w="{_NS}"><w:body>'
            f"<w:p>"
            f"  <w:r><w:t>Hello </w:t></w:r>"
            f"  <w:del><w:r><w:delText>old </w:delText></w:r></w:del>"
            f"  <w:ins><w:r><w:t>new</w:t></w:r></w:ins>"
            f"  <w:r><w:t> world.</w:t></w:r>"
            f"</w:p>"
            f"<w:p><w:r><w:t>   </w:t></w:r></w:p>"
            f"<w:p>"
            f"  <w:r><w:t>Col1</w:t><w:tab/><w:t>Col2</w:t><w:br/><w:t>Line2</w:t></w:r>"
            f"</w:p>"
            f"</w:body></w:document>"
        )
        docx = self.write("edited.docx", _make_docx_bytes(xml))
        text = read_docx_text(docx)
        self.assertEqual(text, "Hello new world.\n\nCol1\tCol2\nLine2\n")

    def test_refuses_xxe_doctype_and_entity_declarations(self) -> None:
        xxe = (
            '<?xml version="1.0"?>'
            '<!DOCTYPE foo [<!ENTITY xxe SYSTEM "file:///etc/passwd">]>'
            f'<w:document xmlns:w="{_NS}"><w:body>'
            "<w:p><w:r><w:t>&xxe;</w:t></w:r></w:p></w:body></w:document>"
        )
        docx = self.write("xxe.docx", _make_docx_bytes(xxe))
        with self.assertRaisesRegex(PreparationError, "DOCTYPE or ENTITY"):
            read_docx_text(docx)

    def test_refuses_corrupt_missing_or_malformed_xml(self) -> None:
        bad_zip = self.write("notazip.docx", b"not a zip archive")
        with self.assertRaisesRegex(PreparationError, "Could not open .docx"):
            read_docx_text(bad_zip)

        missing_doc = self.write("nodoc.docx", _make_docx_bytes("", include_document_xml=False))
        with self.assertRaisesRegex(PreparationError, "word/document.xml"):
            read_docx_text(missing_doc)

        malformed = self.write("broken.docx", _make_docx_bytes("<w:document><unclosed"))
        with self.assertRaisesRegex(PreparationError, "Could not parse"):
            read_docx_text(malformed)

        with self.assertRaisesRegex(PreparationError, "Could not read .docx"):
            read_docx_text(self.root / "does-not-exist.docx")

    def test_refuses_oversized_document_xml(self) -> None:
        xml = (
            f'<w:document xmlns:w="{_NS}"><w:body>'
            f"<w:p><w:r><w:t>{'a' * 500}</w:t></w:r></w:p></w:body></w:document>"
        )
        docx = self.write("big.docx", _make_docx_bytes(xml))
        with patch.object(_twin_docx, "MAX_DOCUMENT_XML_BYTES", 100):
            with self.assertRaisesRegex(PreparationError, "32 MiB bounded read limit"):
                read_docx_text(docx)

    def test_refuses_utf16_xxe_unrecognized_root_missing_body_depth_and_bad_compression(
        self,
    ) -> None:
        # UTF-16 DTD / ENTITY must be rejected regardless of byte encoding
        xxe_utf16 = (
            '<?xml version="1.0" encoding="UTF-16"?>'
            '<!DOCTYPE foo [<!ENTITY hi "EXPANDED">]>'
            f'<w:document xmlns:w="{_NS}"><w:body>'
            "<w:p><w:r><w:t>&hi;</w:t></w:r></w:p></w:body></w:document>"
        ).encode("utf-16")
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("word/document.xml", xxe_utf16)
        docx_u16 = self.write("utf16.docx", buf.getvalue())
        with self.assertRaisesRegex(PreparationError, "DOCTYPE or ENTITY"):
            read_docx_text(docx_u16)

        # Unrecognized root or missing <w:body> must fail rather than return empty text
        bad_root = self.write(
            "otherroot.docx", _make_docx_bytes("<other:doc xmlns:other='urn:x'/>")
        )
        with self.assertRaisesRegex(PreparationError, "Unrecognized .docx root"):
            read_docx_text(bad_root)

        no_body = self.write("nobody.docx", _make_docx_bytes(f'<w:document xmlns:w="{_NS}"/>'))
        with self.assertRaisesRegex(PreparationError, "<w:body>"):
            read_docx_text(no_body)

        # Excessive XML depth rejected
        deep = (
            f'<w:document xmlns:w="{_NS}"><w:body>'
            + "<a>" * 20
            + "</a>" * 20
            + "</w:body></w:document>"
        )
        deep_docx = self.write("deep.docx", _make_docx_bytes(deep))
        with patch.object(_twin_docx, "_MAX_XML_DEPTH", 10):
            with self.assertRaisesRegex(PreparationError, "XML depth limit"):
                read_docx_text(deep_docx)

        # Unsupported compression method (BZIP2) refused
        buf_bz = io.BytesIO()
        with zipfile.ZipFile(buf_bz, "w", compression=zipfile.ZIP_BZIP2) as zf:
            zf.writestr("word/document.xml", f'<w:document xmlns:w="{_NS}"><w:body/></w:document>')
        bz_docx = self.write("bzip2.docx", buf_bz.getvalue())
        with self.assertRaisesRegex(PreparationError, "Unsupported compression"):
            read_docx_text(bz_docx)

    def test_strict_ooxml_movefrom_nested_paragraphs_and_markdown_styles(self) -> None:
        strict_ns = "http://purl.oclc.org/ooxml/wordprocessingml/main"
        mc_ns = "http://schemas.openxmlformats.org/markup-compatibility/2006"
        xml = (
            f'<?xml version="1.0" encoding="UTF-8"?>'
            f'<w:document xmlns:w="{strict_ns}" xmlns:mc="{mc_ns}"><w:body>'
            f"<w:p>"
            f"  <w:r><w:t>Our </w:t></w:r>"
            f"  <w:r><w:rPr><w:i/></w:rPr><w:t>new</w:t></w:r>"
            f"  <w:r><w:t> </w:t></w:r>"
            f"  <w:r><w:rPr><w:b/></w:rPr><w:t>fast</w:t></w:r>"
            f'  <w:r><w:rPr><w:b w:val="0"/><w:i w:val="false"/></w:rPr><w:t> plain</w:t></w:r>'
            f"  <w:r><w:rPr><w:b/><w:i/></w:rPr><w:t> both</w:t></w:r>"
            f"  <w:moveFrom><w:r><w:t> DUPLICATE_MOVE</w:t></w:r></w:moveFrom>"
            f"  <mc:Fallback><w:p><w:r><w:t>FALLBACK_DUP</w:t></w:r></w:p></mc:Fallback>"
            f"  <w:txbxContent><w:p><w:r><w:t>TEXTBOX_DUP</w:t></w:r></w:p></w:txbxContent>"
            f"</w:p>"
            f"<w:tbl><w:tr><w:tc><w:p><w:r><w:t>Cell text.</w:t></w:r></w:p></w:tc></w:tr></w:tbl>"
            f"</w:body></w:document>"
        )
        docx = self.write("strict.docx", _make_docx_bytes(xml))
        md_text = read_docx_text(docx, fmt="md")
        self.assertEqual(md_text, "Our *new* **fast** plain ***both***\n\nCell text.\n")
        self.assertNotIn("DUPLICATE_MOVE", md_text)
        self.assertNotIn("FALLBACK_DUP", md_text)
        self.assertNotIn("TEXTBOX_DUP", md_text)


if __name__ == "__main__":
    unittest.main()
