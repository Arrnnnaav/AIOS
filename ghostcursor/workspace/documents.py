"""The text of a file the person chose: plain text, PDF, Word (.docx), or a
scan or photo (PNG, JPEG), read on this computer. Forms, permits, policies and claims arrive as PDF and Word
files, so every "choose a file" accepts them."""

from __future__ import annotations

import io
import re
import threading
import time
import zipfile

MAX_BYTES = 8 * 1024 * 1024
MAX_CHARS = 100_000
MAX_PAGES = 200
#: A .docx is a zip: refuse one that would unpack to far more than it holds.
MAX_XML_BYTES = 20 * 1024 * 1024
_W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def pdf_text(data: bytes, limit: int = MAX_CHARS) -> str:
    """The text layer of a PDF, at most about ``limit`` characters."""

    try:
        from pypdf import PdfReader

        parts, size = [], 0
        sheets = PdfReader(io.BytesIO(data)).pages
        for sheet in sheets[:MAX_PAGES]:
            parts.append(sheet.extract_text() or "")
            size += len(parts[-1])
            if size >= limit:
                break
    except Exception as exc:  # no pypdf, encrypted, damaged
        raise ValueError("that PDF could not be read") from exc
    text = "\n".join(parts).replace("\0", " ")
    if not text.strip():
        raise ValueError("that PDF has no readable text (scanned pages?)")
    return text + _unread_pages(len(sheets), size >= limit)


def _unread_pages(pages: int, full: bool) -> str:
    """What to say of a long PDF's last pages, so nobody takes it for whole."""

    if full or pages <= MAX_PAGES:  # full: cut at the character limit, which is said elsewhere
        return ""
    return f"\n\n(Only the first {MAX_PAGES} pages were read; {pages - MAX_PAGES} more were not.)"


MAX_SCANS, MAX_PIXELS = 10, 40_000_000
#: The fallback: Windows' own text reading (Windows.Media.Ocr), through the PowerShell every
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


def _upright(data: bytes):
    """The picture, turned the way its camera says, at most 2600 px a side."""

    from PIL import Image, ImageOps

    try:
        with Image.open(io.BytesIO(data), formats=("PNG", "JPEG", "TIFF", "JPEG2000")) as picture:
            if picture.width * picture.height > MAX_PIXELS:
                raise ValueError("too large")
            upright = ImageOps.exif_transpose(picture).convert("RGB")
    except Exception as exc:  # not a picture, damaged, or a bomb
        raise ValueError("that picture could not be read") from exc
    upright.thumbnail((2600, 2600))  # Windows refuses larger ones
    return upright


#: Seconds the reading model may use for one file; pages left after that are
#: read by Windows, which is quicker and less exact.
MODEL_BUDGET_S = 120.0
_reader = None
_reader_lock = threading.Lock()


def _model():
    """The reading model (PP-OCRv6 small, inside the rapidocr package: no
    download, nothing sent), loaded at the first scan. None: not installed."""

    global _reader
    if _reader is None:
        try:
            from rapidocr import RapidOCR

            _reader = RapidOCR(
                params={
                    "Global.log_level": "error",  # its log would name what it read
                    "EngineConfig.onnxruntime.intra_op_num_threads": 4,
                    "EngineConfig.onnxruntime.inter_op_num_threads": 1,
                }
            )
        except Exception:  # not installed, or its files are damaged
            return None
    return _reader


def _rows(words: list[tuple[float, float, float, float, str]]) -> str:
    """Text from (left, top, right, bottom, words) boxes: a row of a table
    stays on one line, and two columns of prose are read one after the other."""

    def lines(boxes):
        rows: list[list] = []
        for box in sorted(boxes, key=lambda b: b[1] + b[3]):
            middle = (box[1] + box[3]) / 2
            if rows and abs(rows[-1][0] - middle) < (box[3] - box[1]) / 2:
                rows[-1][1].append(box)
            else:
                rows.append([middle, [box]])
        return ["  ".join(b[4] for b in sorted(row)) for _, row in rows]

    if not words:
        return ""
    left, right = min(b[0] for b in words), max(b[2] for b in words)
    for part in (0.5, 0.46, 0.54, 0.42, 0.58):
        gutter = left + (right - left) * part
        one = [b for b in words if b[2] <= gutter]
        two = [b for b in words if b[0] >= gutter]
        across = [b for b in words if b[0] < gutter < b[2]]
        # Prose on both sides, not a table's label and its amount.
        if len(across) <= 3 and all(
            len(side) >= 5 and sorted(len(b[4]) for b in side)[len(side) // 2] >= 20 for side in (one, two)
        ):
            top = min(b[1] for b in one + two)
            above = [b for b in across if b[1] < top]
            below = [b for b in across if b[1] >= top]
            return "\n".join(lines(above) + lines(one) + lines(two) + lines(below))
    return "\n".join(lines(words))


#: Mean certainty of a page read the right way up was 0.98 or more on test
#: pages, noisy ones included, and 0.62 to 0.68 upside down.
SURE = 0.8


def _turn(found) -> int:
    """How far to turn the page (degrees, anticlockwise) to stand upright. The
    model turns a tall line anticlockwise to read it: tall lines it is sure of
    mean the page lies on its right side, tall ones it is not, on its left."""

    if found.boxes is None or len(found.boxes) < 3:
        return 0
    tall = sum(
        1
        for box in found.boxes
        if (box[:, 1].max() - box[:, 1].min()) > 1.5 * (box[:, 0].max() - box[:, 0].min())
    )
    sure = sum(found.scores) / len(found.scores) >= SURE
    if tall > len(found.boxes) / 2:
        return 90 if sure else -90
    return 0 if sure else 180


def _read_with_model(model, picture) -> str:
    import numpy

    def look(page):  # it expects BGR; its own flip of single lines hides a turned page
        return model(numpy.asarray(page)[:, :, ::-1], use_cls=False)

    found = look(picture)
    if turn := _turn(found):
        again = look(picture.rotate(turn, expand=True))
        # A bad scan is unsure either way up: keep the surer reading, and
        # never one that lost most of the lines.
        if again.boxes is not None and 2 * len(again.boxes) >= len(found.boxes) and (
            abs(turn) == 90 and not _turn(again) or sum(again.scores) / len(again.scores) > sum(found.scores) / len(found.scores)
        ):
            found = again
    if found.boxes is None:
        return ""
    return _rows(
        [
            (*map(float, box.min(axis=0)), *map(float, box.max(axis=0)), text)
            for box, text in zip(found.boxes, found.txts)
        ]
    )


def _nothing(page: int, pages: int) -> None: ...


def read_pictures(
    pictures: list[bytes], *, clock=time.monotonic, progress=_nothing, cancelled=lambda: False
) -> list[str]:
    """The text in each picture, read on this computer: by the reading model,
    or by Windows where that is not installed, fails or runs out of time.
    PROGRESS hears each page's number before it is read; CANCELLED is asked
    then and at the end, so a stop waits for one page. Page 0: another file
    is being read first."""

    def next_page(n: int) -> None:
        if cancelled():
            raise ValueError("Stopped reading.")
        progress(n, len(upright))

    upright = [_upright(data) for data in pictures[:MAX_SCANS]]
    texts: list[str] = []
    while not _reader_lock.acquire(timeout=0.2):  # one at a time: it takes four cores and much memory
        next_page(0)
    try:
        model, began = _model(), clock()
        for picture in upright if model is not None else ():
            if clock() - began > MODEL_BUDGET_S:
                break
            next_page(len(texts) + 1)
            try:
                texts.append(_read_with_model(model, picture))
            except Exception:  # out of memory, a damaged model
                break
    finally:
        _reader_lock.release()
    began = time.monotonic()
    for picture in upright[len(texts) :]:
        next_page(len(texts) + 1)
        try:
            if time.monotonic() - began > MODEL_BUDGET_S:
                raise ValueError("reading these pages takes too long")
            texts += _read_with_windows([picture])
        except ValueError:
            if not any(texts):
                raise
            # The pages read so far stay; the others say that they are missing.
            texts += ["(This page could not be read.)"] * (len(upright) - len(texts))
            break
    if cancelled():
        raise ValueError("Stopped reading.")
    return texts


def _read_with_windows(pictures: list, *, timeout_s: float = 60.0) -> list[str]:
    """The pictures are in a temporary folder only while they are read."""

    import base64
    import json
    import os
    import subprocess
    import tempfile
    from pathlib import Path

    system = Path(os.environ.get("SystemRoot", r"C:\Windows"))
    shell = system / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        paths = []
        for n, upright in enumerate(pictures):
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


class _TooLarge(ValueError):
    """Every picture on the page is over MAX_PIXELS."""


def _largest_picture(sheet):
    """The name of the largest picture on a PDF page, by its stated size: a
    picture is decoded only once it is chosen. None: no picture to read."""

    sizes = {}
    for name, item in (sheet.get("/Resources", {}).get("/XObject", {}) or {}).items():
        item = item.get_object()
        if item.get("/Subtype") == "/Image":
            area = int(item.get("/Width", 0)) * int(item.get("/Height", 0))
            if area > 0:
                sizes[name] = area
    if sizes and min(sizes.values()) > MAX_PIXELS:
        raise _TooLarge
    sizes = {name: area for name, area in sizes.items() if area <= MAX_PIXELS}
    return max(sizes, key=sizes.get) if sizes else None


def _picture(sheet, name) -> bytes:
    """That picture, turned the way the page is shown."""

    data = sheet.images[name].data
    if turn := sheet.rotation % 360:
        out = io.BytesIO()
        _upright(data).rotate(-turn, expand=True).save(out, "PNG")
        data = out.getvalue()
    return data


def scan_text(data: bytes, **watch) -> str:
    """The text of a PDF with scanned pages: a page's own words where it has
    them, else the largest picture on it, read."""

    try:
        from pypdf import PdfReader

        sheets = PdfReader(io.BytesIO(data)).pages
        texts, pictures, skipped, large, size = [], {}, 0, 0, 0
        for n, sheet in enumerate(sheets[:MAX_PAGES]):
            texts.append((sheet.extract_text() or "").replace("\0", " "))
            size += len(texts[-1])
            if size >= MAX_CHARS:
                break
            try:
                if texts[-1].strip() or (name := _largest_picture(sheet)) is None:
                    continue
            except _TooLarge:
                large += 1
                continue
            if len(pictures) >= MAX_SCANS:
                skipped += 1
            else:
                pictures[n] = _picture(sheet, name)
    except Exception as exc:
        raise ValueError("that PDF could not be read") from exc
    if not pictures and not size:
        if large:
            raise ValueError("the scanned pages in that PDF are too large to read; scan them at 300 dpi or less")
        raise ValueError("that PDF has no readable text")
    for n, text in zip(pictures, read_pictures(list(pictures.values()), **watch)):
        texts[n] = text
    text = "\n\n".join(texts)
    if skipped:
        text += f"\n\n(Only the first {MAX_SCANS} scanned pages were read; {skipped} more were not.)"
    if large:
        text += f"\n\n({large} scanned page(s) were too large to read.)"
    return text + _unread_pages(len(sheets), size >= MAX_CHARS)


def is_scan(name: str, data: bytes) -> bool:
    """Was any of this file's text read from a picture? Also true of a PDF
    with no words at all: whatever it shows is not text."""

    kind = name.lower().rsplit(".", 1)[-1]
    if kind in ("png", "jpg", "jpeg"):
        return True
    if kind != "pdf":
        return False
    try:
        from pypdf import PdfReader

        size = 0
        for sheet in PdfReader(io.BytesIO(data)).pages[:200]:
            text = sheet.extract_text() or ""
            size += len(text.strip())
            if size >= MAX_CHARS:
                return False
            if not text.strip() and _largest_picture(sheet) is not None:
                return True
    except _TooLarge:
        return True
    except Exception:  # damaged: reading it says so
        return False
    return not size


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


def text_of(name: str, data: bytes, **watch) -> str:
    """The text of the chosen file; ValueError (shown as is) when it has none.
    WATCH: ``progress`` and ``cancelled``, as for ``read_pictures``."""

    if len(data) > MAX_BYTES:
        raise ValueError("choose a file under 8 MB")
    kind = name.lower().rsplit(".", 1)[-1]
    if kind == "pdf":
        text = scan_text(data, **watch) if is_scan(name, data) else pdf_text(data)
    elif kind in ("png", "jpg", "jpeg"):
        text = read_pictures([data], **watch)[0]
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
