"""The text of a file the person chose: plain text, PDF, Word (.docx), or a
scan or photo (PNG, JPEG), read on this computer. Forms, permits, policies and claims arrive as PDF and Word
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


MAX_SCANS, MAX_PIXELS = 10, 40_000_000
#: Windows' own text reading (Windows.Media.Ocr), through the PowerShell every
#: Windows has: on this computer, nothing sent, no package to install. One
#: line of JSON out per picture; a picture it cannot read gives "".
_READ_PICTURES = r"""
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$null = [Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType = WindowsRuntime]
$null = [Windows.Storage.StorageFile, Windows.Storage, ContentType = WindowsRuntime]
$null = [Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics, ContentType = WindowsRuntime]
$as = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object { $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' })[0]
function Wait-For($op, $type) { $t = $as.MakeGenericMethod($type).Invoke($null, @($op)); $null = $t.Wait(-1); $t.Result }
$engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
if ($null -eq $engine) { exit 3 }
$out = [Console]::OpenStandardOutput()
foreach ($path in [IO.File]::ReadAllLines($env:ORBYN_PICTURES)) {
    $text = ''
    try {
        $file = Wait-For ([Windows.Storage.StorageFile]::GetFileFromPathAsync($path)) ([Windows.Storage.StorageFile])
        $stream = Wait-For ($file.OpenAsync('Read')) ([Windows.Storage.Streams.IRandomAccessStream])
        $decoder = Wait-For ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
        $bitmap = Wait-For ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
        $read = Wait-For ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
        $text = ($read.Lines | ForEach-Object { $_.Text }) -join "`n"
        $stream.Dispose()
    } catch { }
    $bytes = [Text.Encoding]::UTF8.GetBytes((ConvertTo-Json -Compress $text) + "`n")
    $out.Write($bytes, 0, $bytes.Length)
}
"""


def read_pictures(pictures: list[bytes], *, timeout_s: float = 60.0) -> list[str]:
    """The text in each picture, read by Windows on this computer. The
    pictures are in a temporary folder only while they are read."""

    import base64
    import json
    import os
    import subprocess
    import tempfile
    from pathlib import Path

    from PIL import Image, ImageOps

    system = Path(os.environ.get("SystemRoot", r"C:\Windows"))
    shell = system / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        paths = []
        for n, data in enumerate(pictures[:MAX_SCANS]):
            try:
                with Image.open(io.BytesIO(data), formats=("PNG", "JPEG", "TIFF", "JPEG2000")) as picture:
                    if picture.width * picture.height > MAX_PIXELS:
                        raise ValueError("too large")
                    upright = ImageOps.exif_transpose(picture).convert("RGB")
            except Exception as exc:  # not a picture, damaged, or a bomb
                raise ValueError("that picture could not be read") from exc
            upright.thumbnail((2600, 2600))  # Windows refuses larger ones
            path = Path(folder) / f"{n}.png"  # ours, so no metadata is carried
            upright.save(path)
            paths.append(str(path.resolve()))
        listing = Path(folder) / "list.txt"
        listing.write_text("\n".join(paths), encoding="utf-8")
        command = base64.b64encode(_READ_PICTURES.encode("utf-16-le")).decode("ascii")
        try:
            done = subprocess.run(
                [str(shell), "-NoProfile", "-NonInteractive", "-EncodedCommand", command],
                capture_output=True,
                stdin=subprocess.DEVNULL,
                timeout=timeout_s,
                env={**os.environ, "ORBYN_PICTURES": str(listing)},
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            lines = [json.loads(x) for x in done.stdout.decode("utf-8").splitlines() if x.strip()]
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            raise ValueError("Windows could not read that scan") from exc
    if done.returncode == 3:
        raise ValueError("Windows has no text reading for your language (Settings, Language, add the language pack)")
    if len(lines) != len(paths):
        raise ValueError("Windows could not read that scan")
    return [x if isinstance(x, str) else "" for x in lines]


def scan_text(data: bytes) -> str:
    """The text of a scanned PDF: the largest picture on each page, read."""

    try:
        from pypdf import PdfReader

        sheets = PdfReader(io.BytesIO(data)).pages
        pictures = []
        for sheet in sheets[:MAX_SCANS]:
            # Sizes first: a picture is decoded only once it is chosen.
            sizes = {}
            for name, item in (sheet.get("/Resources", {}).get("/XObject", {}) or {}).items():
                item = item.get_object()
                if item.get("/Subtype") == "/Image":
                    area = int(item.get("/Width", 0)) * int(item.get("/Height", 0))
                    if 0 < area <= MAX_PIXELS:
                        sizes[name] = area
            if sizes:
                pictures.append(sheet.images[max(sizes, key=sizes.get)].data)
        pages = len(sheets)
    except Exception as exc:
        raise ValueError("that PDF could not be read") from exc
    if not pictures:
        raise ValueError("that PDF has no readable text")
    text = "\n\n".join(read_pictures(pictures))
    if pages > MAX_SCANS:
        text += f"\n\n(Only the first {MAX_SCANS} of {pages} scanned pages were read.)"
    return text


def is_scan(name: str, data: bytes) -> bool:
    """Was this file's text read from a picture?"""

    kind = name.lower().rsplit(".", 1)[-1]
    if kind in ("png", "jpg", "jpeg"):
        return True
    if kind != "pdf":
        return False
    try:
        return not pdf_text(data).strip()
    except ValueError as exc:
        return "scanned" in str(exc)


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
        text = scan_text(data) if is_scan(name, data) else pdf_text(data)
    elif kind in ("png", "jpg", "jpeg"):
        text = read_pictures([data])[0]
    elif kind == "docx":
        text = docx_text(data)
    else:
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError:
            raise ValueError("that file is not UTF-8 text, PDF, Word (.docx) or a picture") from None
        if not text.strip() or "\0" in text:
            raise ValueError("that file has no readable text")
    if not text.strip():
        raise ValueError("no words could be read in that picture")
    if len(text) > MAX_CHARS:
        raise ValueError("choose a file with under 100,000 characters of text")
    return text


#: Programs that edit a finished page or picture; a bank or payroll system
#: does not save with one, though a person scanning their own paper may.
_EDITORS = (
    "photoshop", "illustrator", "canva", "gimp", "inkscape", "sejda", "ilovepdf",
    "smallpdf", "pdfescape", "pdf-xchange", "foxit phantom", "foxit pdf editor", "nitro", "pdfelement",
)  # fmt: skip


SCANNED = "Read from a picture: check names and numbers against the paper."


def signs(name: str, data: bytes) -> list[str]:
    """What to look at before relying on a paper, from the file's own record
    of how it was made. Never a verdict: honest papers show these too, and a
    careful forger leaves none."""

    kind = name.lower().rsplit(".", 1)[-1]
    if kind == "docx":
        return ["A Word file: anyone can change it. Ask for the original if it matters."]
    if kind in ("png", "jpg", "jpeg"):
        return [SCANNED]
    if kind != "pdf":
        return ["Plain text: anyone can change it."] if kind == "txt" else []
    out = [SCANNED] if is_scan(name, data) else []
    try:
        from pypdf import PdfReader

        info = PdfReader(io.BytesIO(data)).metadata
        maker = f"{(info and info.creator) or ''} {(info and info.producer) or ''}".casefold()
        made, changed = info and info.creation_date, info and info.modification_date
    except Exception:  # no record, or one that cannot be read
        return out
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
