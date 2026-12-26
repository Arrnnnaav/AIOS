"""Scans and photos, read on this computer."""

import io
import tempfile
from pathlib import Path

import pytest

from ghostcursor.workspace import documents


def picture(*lines, kind="PNG", angle=1.0, size=(1240, 700)):
    from PIL import Image, ImageDraw, ImageFont

    im = Image.new("RGB", size, "white")
    draw, font = ImageDraw.Draw(im), ImageFont.truetype("arial.ttf", 36)
    for n, line in enumerate(lines):
        draw.text((80, 60 + n * 60), line, fill=(30, 30, 30), font=font)
    out = io.BytesIO()
    im.rotate(angle, fillcolor="white").save(out, kind)
    return out.getvalue()


def windows_reads():
    try:
        page = documents._upright(picture("Corner Store"))
        return "Corner" in documents._read_with_windows([page])[0]
    except ValueError:
        return False


scans = pytest.mark.skipif(not windows_reads(), reason="Windows text reading is not set up here")


@scans
@pytest.mark.parametrize("name, kind", [("a.png", "PNG"), ("A.JPG", "JPEG"), ("scan.pdf", "PDF")])
def test_a_scan_is_read(name, kind):
    data = picture("Gross pay: $820.50", "Employee: Sam Rivera", kind=kind)
    text = documents.text_of(name, data)
    assert "$820.50" in text and "Sam Rivera" in text


@scans
def test_every_page_is_read_in_order_and_nothing_is_left_behind(monkeypatch, tmp_path):
    import tempfile

    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    texts = documents.read_pictures([picture("First page"), picture(), picture("Third page")])
    assert "First" in texts[0] and texts[1] == "" and "Third" in texts[2]
    assert list(tmp_path.iterdir()) == []
    with pytest.raises(ValueError, match="no words"):
        documents.text_of("blank.png", picture())


def test_a_bad_or_huge_picture_is_refused_before_windows_sees_it(monkeypatch):
    import subprocess

    monkeypatch.setattr(subprocess, "run", lambda *a, **k: pytest.fail("started"))
    for data in (b"not a picture", b"", picture()[:200]):
        with pytest.raises(ValueError, match="could not be read"):
            documents.read_pictures([data])
    monkeypatch.setattr(documents, "MAX_PIXELS", 1000)
    with pytest.raises(ValueError, match="could not be read"):
        documents.read_pictures([picture()])


def test_windows_failing_is_said_plainly(monkeypatch):
    import subprocess
    from types import SimpleNamespace

    monkeypatch.setattr(documents, "_model", lambda: None)
    for code, out, says in ((3, b"", "language"), (1, b"", "could not read"), (0, b"junk", "could not read")):
        monkeypatch.setattr(subprocess, "run", lambda *a, c=code, o=out, **k: SimpleNamespace(returncode=c, stdout=o))
        with pytest.raises(ValueError, match=says):
            documents.read_pictures([picture("x")])


def test_the_reading_model_keeps_a_table_row_together_and_sends_nothing(monkeypatch):
    import socket
    import subprocess

    pytest.importorskip("rapidocr")
    monkeypatch.setattr(documents, "_reader", None)  # loading it is offline too
    monkeypatch.setattr(socket.socket, "connect", lambda *a: pytest.fail("connected"))
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: pytest.fail("Windows read it"))
    from PIL import Image, ImageDraw, ImageFont

    page = Image.open(io.BytesIO(picture("Travel (return)", "Late penalty", angle=0)))
    for n, amount in enumerate(("GBP 86.45", "GBP 300.00")):
        ImageDraw.Draw(page).text((900, 60 + n * 60), amount, "black", ImageFont.truetype("arial.ttf", 36))
    out = io.BytesIO()
    page.save(out, "PNG")
    travel, late = documents.read_pictures([out.getvalue()])[0].splitlines()
    assert "Travel" in travel and "86.45" in travel
    assert "Late" in late and "300.00" in late


def test_windows_reads_what_the_model_could_not(monkeypatch):
    seen = []
    monkeypatch.setattr(documents, "_model", lambda: "model")
    monkeypatch.setattr(documents, "_read_with_windows", lambda pages: seen.append(len(pages)) or ["w"] * len(pages))
    monkeypatch.setattr(documents, "_read_with_model", lambda m, p: "m")
    pages = [picture("x")] * 3
    assert documents.read_pictures(pages) == ["m", "m", "m"] and seen == []
    ticks = iter((0, 0, 1000))  # began, first page, then out of time
    assert documents.read_pictures(pages, clock=lambda: next(ticks)) == ["m", "w", "w"]

    def broken(m, p):
        raise MemoryError

    monkeypatch.setattr(documents, "_read_with_model", broken)
    assert documents.read_pictures(pages) == ["w", "w", "w"] and seen == [1] * 5  # page by page, so Stop is heard


def test_two_columns_are_read_one_after_the_other_and_a_table_is_not():
    prose = [
        (x, y * 40, x + 400, y * 40 + 30, f"{side} column line number {y} of prose")
        for y in range(1, 7)
        for x, side in ((0, "left"), (500, "right"))
    ]
    lines = documents._rows([(100, 0, 800, 30, "A title across"), *prose]).splitlines()
    assert lines[0] == "A title across"
    assert [x.split()[0] for x in lines[1:]] == ["left"] * 6 + ["right"] * 6
    table = [(0, y * 40, 300, y * 40 + 30, f"Item {y}") for y in range(6)]
    table += [(700, y * 40, 900, y * 40 + 30, f"{y}.50") for y in range(6)]
    assert documents._rows(table).splitlines()[2] == "Item 2  2.50"
    assert documents._rows([]) == ""


def mixed_pdf(turn=0):
    """A page with its own words, then a scanned page."""

    pytest.importorskip("reportlab")  # optional
    from pypdf import PdfReader, PdfWriter

    from ghostcursor.workspace import convert

    with tempfile.TemporaryDirectory() as folder:
        (Path(folder) / "a.txt").write_text("Typed first page", encoding="utf-8")
        typed = convert.text_to_pdf(Path(folder) / "a.txt").read_bytes()
    writer, out = PdfWriter(), io.BytesIO()
    writer.add_page(PdfReader(io.BytesIO(typed)).pages[0])
    writer.add_page(PdfReader(io.BytesIO(picture("scan", kind="PDF", size=(600, 300)))).pages[0])
    if turn:
        writer.pages[1].rotate(turn)
    writer.write(out)
    return out.getvalue()


def test_a_scanned_page_inside_a_typed_pdf_is_read(monkeypatch):
    monkeypatch.setattr(documents, "read_pictures", lambda pages, **k: ["Scanned second page"] * len(pages))
    text = documents.text_of("a.pdf", mixed_pdf())
    assert text.index("Typed first page") < text.index("Scanned second page")


def test_a_turned_page_is_read_the_way_it_is_shown(monkeypatch):
    sizes = []
    monkeypatch.setattr(documents, "read_pictures", lambda pages, **k: [sizes.append(documents._upright(p).size) or "x" for p in pages])
    documents.scan_text(mixed_pdf())
    documents.scan_text(mixed_pdf(turn=90))
    assert sizes == [(600, 300), (300, 600)]


def test_a_pdf_with_words_is_never_read_as_a_scan(monkeypatch):
    monkeypatch.setattr(documents, "pdf_text", lambda d, *a: "words")
    monkeypatch.setattr(documents, "read_pictures", lambda *a, **k: pytest.fail("read as a scan"))
    assert documents.text_of("a.pdf", b"") == "words"


def test_only_real_picture_kinds_are_opened(monkeypatch):
    import subprocess

    monkeypatch.setattr(subprocess, "run", lambda *a, **k: pytest.fail("started"))
    with pytest.raises(ValueError, match="could not be read"):
        documents.read_pictures([b"%!PS-Adobe-3.0 EPSF-3.0\n%%BoundingBox: 0 0 10 10\n%%EndComments\n"])


def test_a_huge_picture_in_a_pdf_is_never_decoded(monkeypatch):
    data = picture("Hello", kind="PDF")
    monkeypatch.setattr(documents, "MAX_PIXELS", 100)
    monkeypatch.setattr(documents, "read_pictures", lambda *a, **k: pytest.fail("read"))
    with pytest.raises(ValueError, match="too large to read"):
        documents.scan_text(data)


@pytest.mark.parametrize("angle", [90, 180, 270])
def test_a_page_scanned_sideways_or_upside_down_is_read_upright(angle, monkeypatch):
    import subprocess

    pytest.importorskip("rapidocr")
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: pytest.fail("Windows read it"))
    from PIL import Image

    lines = ("Invoice number 20418", "Travel by rail and return", "Payment within thirty days", "Late penalty applies")
    page, out = Image.open(io.BytesIO(picture(*lines, angle=0))), io.BytesIO()
    page.rotate(angle, expand=True).save(out, "PNG")
    said = documents.read_pictures([out.getvalue()])[0].splitlines()
    assert ["Invoice" in said[0], "Late" in said[-1], len(said)] == [True, True, 4], said


def test_reading_says_which_page_and_stops_between_pages(monkeypatch):
    read, heard = [], []
    monkeypatch.setattr(documents, "_model", lambda: "model")
    monkeypatch.setattr(documents, "_read_with_model", lambda m, p: read.append(1) or "m")
    pages = [picture("x")] * 3
    documents.read_pictures(pages, progress=lambda n, of: heard.append((n, of)))
    assert heard == [(1, 3), (2, 3), (3, 3)]
    read.clear()
    with pytest.raises(ValueError, match="Stopped"):
        documents.read_pictures(pages, cancelled=lambda: len(read) == 1)
    assert len(read) == 1
    monkeypatch.setattr(documents, "_model", lambda: None)
    monkeypatch.setattr(documents, "_read_with_windows", lambda p: pytest.fail("read after Stop"))
    with pytest.raises(ValueError, match="Stopped"):
        documents.read_pictures(pages, cancelled=lambda: True)
    read.clear()
    monkeypatch.setattr(documents, "_model", lambda: "model")
    with pytest.raises(ValueError, match="Stopped"):  # on the last page too
        documents.read_pictures(pages, cancelled=lambda: len(read) == 3)
