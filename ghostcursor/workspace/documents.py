"""The text of a file the person chose: plain text, PDF or Word (.docx), read
on this computer. Forms, permits, policies and claims arrive as PDF and Word
files, so every "choose a file" accepts them."""

from __future__ import annotations

import io
import re
import zipfile

MAX_BYTES = 8 * 1024 * 1024
MAX_CHARS = 100_000
#: A .docx is a zip: refuse one that would unpack to far more than it holds.
MAX_XML_BYTES = 20 * 1024 * 1024
_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def pdf_text(data: bytes, limit: int = MAX_CHARS) -> str:
    """The text layer of a PDF, at most about ``limit`` characters."""

    try:
        from pypdf import PdfReader

        parts, size = [], 0
        for sheet in PdfReader(io.BytesIO(data)).pages[:200]:
            parts.append(sheet.extract_text() or "")
            size += len(parts[-1])
            if size >= limit:
                break
    except Exception as exc:  # no pypdf, encrypted, damaged
        raise ValueError("that PDF could not be read") from exc
    text = "\n".join(parts).replace("\0", " ")
    if not text.strip():
        raise ValueError("that PDF has no readable text (scanned pages?)")
    return text


def docx_text(data: bytes) -> str:
    """The paragraphs of a Word document, one per line (tables included)."""

    from xml.etree import ElementTree

    try:
        with zipfile.ZipFile(io.BytesIO(data)) as package:
            with package.open("word/document.xml") as part:
                xml = part.read(MAX_XML_BYTES + 1)
        # Word never writes a DTD; one is how an XML file grows without bound.
        if len(xml) > MAX_XML_BYTES or b"<!DOCTYPE" in xml[:4096]:
            raise ValueError("unexpected document.xml")
        lines = []
        for paragraph in ElementTree.fromstring(xml).iter(_W + "p"):
            lines.append(
                "".join(
                    (node.text or "") if node.tag == _W + "t" else " "
                    for node in paragraph.iter()
                    if node.tag in (_W + "t", _W + "tab", _W + "br")
                )
            )
    except Exception as exc:  # not a zip, no document part, encrypted
        raise ValueError("that Word document could not be read") from exc
    text = re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).replace("\0", " ")
    if not text.strip():
        raise ValueError("that Word document has no text")
    return text


def text_of(name: str, data: bytes) -> str:
    """The text of the chosen file; ValueError (shown as is) when it has none."""

    if len(data) > MAX_BYTES:
        raise ValueError("choose a file under 8 MB")
    kind = name.lower().rsplit(".", 1)[-1]
    if kind == "pdf":
        text = pdf_text(data)
    elif kind == "docx":
        text = docx_text(data)
    else:
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError:
            raise ValueError("that file is not UTF-8 text, PDF or Word (.docx)") from None
        if not text.strip() or "\0" in text:
            raise ValueError("that file has no readable text")
    if len(text) > MAX_CHARS:
        raise ValueError("choose a file with under 100,000 characters of text")
    return text
