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
_W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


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
    """The paragraphs of a Word document, one per line (tables included).

    Read as a stream, 16 KB at a time, and given up on at the text limit: a
    small crafted file may unpack to far more than it holds, and building all
    of it would hold up every thread, the one that polls ESC included
    (review 10 Dec)."""

    from xml.parsers import expat

    parts: list[str] = []
    size, inside = 0, False

    def refuse(*_):  # Word never writes a DTD; entities grow without bound
        raise ValueError("a DTD")

    def start(tag, _attributes):
        nonlocal inside
        if tag == _W + "t":
            inside = True
        elif tag in (_W + "tab", _W + "br"):
            words(" ", always=True)

    def finish(tag):
        nonlocal inside
        if tag == _W + "t":
            inside = False
        elif tag == _W + "p":
            words("\n", always=True)

    def words(text, always=False):
        nonlocal size
        if inside or always:
            size += len(text)
            if size > MAX_CHARS:
                raise OverflowError
            parts.append(text)

    parser = expat.ParserCreate(namespace_separator="}")
    parser.StartElementHandler = start
    parser.EndElementHandler = finish
    parser.CharacterDataHandler = words
    parser.StartDoctypeDeclHandler = refuse
    read = 0
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as package:
            # Word stores or deflates; other methods can unpack far more than
            # asked for in one read.
            if package.getinfo("word/document.xml").compress_type not in (
                zipfile.ZIP_STORED,
                zipfile.ZIP_DEFLATED,
            ):
                raise ValueError("compression")
            with package.open("word/document.xml") as part:
                while chunk := part.read(16 * 1024):
                    read += len(chunk)
                    if read > MAX_XML_BYTES:
                        raise OverflowError
                    parser.Parse(chunk, False)
                parser.Parse(b"", True)
    except OverflowError:
        raise ValueError("choose a file with under 100,000 characters of text") from None
    except Exception as exc:  # not a zip, no document part, encrypted
        raise ValueError("that Word document could not be read") from exc
    text = re.sub(r"\n{3,}", "\n\n", "".join(parts)).replace("\0", " ").strip()
    if not text:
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


#: Programs that edit a finished page or picture; a bank or payroll system
#: does not save with one, though a person scanning their own paper may.
_EDITORS = (
    "photoshop", "illustrator", "canva", "gimp", "inkscape", "sejda", "ilovepdf",
    "smallpdf", "pdfescape", "pdf-xchange", "foxit phantom", "foxit pdf editor", "nitro", "pdfelement",
)  # fmt: skip


def signs(name: str, data: bytes) -> list[str]:
    """What to look at before relying on a paper, from the file's own record
    of how it was made. Never a verdict: honest papers show these too, and a
    careful forger leaves none."""

    kind = name.lower().rsplit(".", 1)[-1]
    if kind == "docx":
        return ["A Word file: anyone can change it. Ask for the original if it matters."]
    if kind != "pdf":
        return ["Plain text: anyone can change it."] if kind == "txt" else []
    out = []
    try:
        from pypdf import PdfReader

        info = PdfReader(io.BytesIO(data)).metadata
        maker = f"{(info and info.creator) or ''} {(info and info.producer) or ''}".casefold()
        made, changed = info and info.creation_date, info and info.modification_date
    except Exception:  # no record, or one that cannot be read
        return []
    if used := next((e for e in _EDITORS if e in maker), None):
        out.append(f"Saved by an editing program ({used}).")
    if made and changed:
        try:
            days = (changed - made).days
        except TypeError:  # one has a time zone and the other does not
            days = (changed.replace(tzinfo=None) - made.replace(tzinfo=None)).days
        if days >= 1:
            out.append(f"Changed {days} day(s) after it was made.")
    return out
