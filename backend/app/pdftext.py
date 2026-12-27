"""PDF -> positioned words and lines.

pdfium does the parsing, so a text page costs milliseconds. Pages with no text
layer (scans, photos) go through OCR. Coordinates are PDF points from the
top-left of the page as displayed, so the browser can draw highlights directly.
"""
from __future__ import annotations

import ctypes
import re
from dataclasses import dataclass, field
from pathlib import Path

import pypdfium2 as pdfium
import pypdfium2.raw as raw


class NeedsPassword(Exception):
    pass


class BadPdf(Exception):
    pass


@dataclass(slots=True)
class Word:
    text: str
    x0: float
    y0: float
    x1: float
    y1: float


@dataclass(slots=True)
class Line:
    words: list[Word]
    page: int = 0

    @property
    def y0(self): return min(w.y0 for w in self.words)
    @property
    def y1(self): return max(w.y1 for w in self.words)
    @property
    def x0(self): return self.words[0].x0
    @property
    def x1(self): return max(w.x1 for w in self.words)
    @property
    def mid(self): return (self.y0 + self.y1) / 2
    @property
    def text(self): return " ".join(w.text for w in self.words)


@dataclass(slots=True)
class Page:
    number: int
    width: float
    height: float
    lines: list[Line] = field(default_factory=list)   # visual rows, left to right across the page
    ocr: bool = False
    columns: list[Line] | None = None                 # reading order, when the page is set in columns

    @property
    def reading(self) -> list[Line]: return self.columns or self.lines
    @property
    def text(self): return "\n".join(l.text for l in self.reading)


def open_pdf(path: Path, password: str | None = None) -> pdfium.PdfDocument:
    try:
        return pdfium.PdfDocument(str(path), password=password or None)
    except pdfium.PdfiumError as e:
        if getattr(e, "err_code", None) == raw.FPDF_ERR_PASSWORD or "password" in str(e).lower():
            raise NeedsPassword from e
        raise BadPdf("This file is damaged or is not a valid PDF.") from e


def save_unlocked(doc: pdfium.PdfDocument, dest: Path) -> None:
    """Write a copy without encryption so the viewer can display it."""
    with open(dest, "wb") as f:
        doc.save(f, flags=raw.FPDF_REMOVE_SECURITY)


def _page_words(page: pdfium.PdfPage) -> list[Word]:
    tp = page.get_textpage()
    try:
        n = tp.count_chars()
        if n <= 0:
            return []
        rot = page.get_rotation()
        cl, cb, cr, ct = page.get_cropbox()
        rect = raw.FS_RECTF()
        ref = ctypes.byref(rect)
        get_char, get_box = raw.FPDFText_GetUnicode, raw.FPDFText_GetLooseCharBox

        words: list[Word] = []
        buf: list[str] = []
        x0 = y0 = x1 = y1 = 0.0

        def flush():
            nonlocal buf
            if buf:
                words.append(Word("".join(buf), x0, y0, x1, y1))
                buf = []

        for i in range(n):
            code = get_char(tp, i)
            if code <= 32 or code == 0xA0 or 0x2000 <= code <= 0x200B or code in (0xFFFE, 0xFFFF):
                # pdfium reports a hyphen at a line break as 0x02 or 0xFFFE
                if code in (0x02, 0xFFFE) and buf:
                    buf.append("-")
                flush()
                continue
            if not get_box(tp, i, ref):
                continue
            l, r, t, b = rect.left - cl, rect.right - cl, rect.top - cb, rect.bottom - cb
            w, h = cr - cl, ct - cb
            if rot == 0:
                nx0, nx1, ny0, ny1 = l, r, h - t, h - b
            elif rot == 90:
                nx0, nx1, ny0, ny1 = b, t, l, r
            elif rot == 180:
                nx0, nx1, ny0, ny1 = w - r, w - l, b, t
            else:
                nx0, nx1, ny0, ny1 = h - t, h - b, w - r, w - l
            if nx1 < nx0: nx0, nx1 = nx1, nx0
            if ny1 < ny0: ny0, ny1 = ny1, ny0
            ch = chr(code)
            if buf:
                size = max(ny1 - ny0, 1.0)
                same_line = abs((ny0 + ny1) - (y0 + y1)) < size * 0.8
                if not same_line or nx0 - x1 > size * 0.22 or nx0 < x0 - size * 0.5:
                    flush()
            if not buf:
                x0, y0, x1, y1 = nx0, ny0, nx1, ny1
            else:
                x1, y0, y1 = max(x1, nx1), min(y0, ny0), max(y1, ny1)
            buf.append(ch)
        flush()
        return words
    finally:
        tp.close()


def group_lines(words: list[Word], page: int) -> list[Line]:
    """Cluster words into visual lines, regardless of the PDF's drawing order."""
    lines: list[list[Word]] = []
    mids: list[float] = []
    for w in sorted(words, key=lambda w: ((w.y0 + w.y1) / 2, w.x0)):
        mid, h = (w.y0 + w.y1) / 2, w.y1 - w.y0
        if lines and abs(mid - mids[-1]) < max(1.5, min(h, lines[-1][-1].y1 - lines[-1][-1].y0) * 0.42):
            lines[-1].append(w)
            k = len(lines[-1])
            mids[-1] += (mid - mids[-1]) / k
        else:
            lines.append([w])
            mids.append(mid)
    return [Line(sorted(ws, key=lambda w: w.x0), page) for ws in lines]


def column_lines(words: list[Word], page: int) -> list[Line] | None:
    """Lines in reading order if the page is prose in columns, else None.

    Visual rows would weave neighbouring columns together. PDFs of prose are drawn column by column,
    so long runs of wordy lines that jump back up the page, side by side, mean columns.
    """
    flow: list[Line] = []
    for w in words:
        if flow:
            p = flow[-1].words[-1]
            h = max(p.y1 - p.y0, 1)
            if abs((w.y0 + w.y1) - (p.y0 + p.y1)) < h * 0.8 and -h < w.x0 - p.x1 < h * 2:
                flow[-1].words.append(w)
                continue
        flow.append(Line([w], page))
    runs: list[list[Line]] = []
    for ln in flow:
        if runs and ln.y0 > runs[-1][-1].y0 - (ln.y1 - ln.y0) * 5:
            runs[-1].append(ln)
        else:
            runs.append([ln])
    prose = [r for r in runs if len(r) >= 6 and sum(len(l.words) for l in r) >= 4 * len(r)]
    for a, b in zip(prose, prose[1:]):
        ax = sorted(l.x1 for l in a)[int(len(a) * 0.8)]
        bx = sorted(l.x0 for l in b)[int(len(b) * 0.2)]
        if bx >= ax - 2:
            return flow
    return None


# ---------------------------------------------------------------- OCR

_ocr_engine = None


def _ocr():
    global _ocr_engine
    if _ocr_engine is None:
        import logging
        logging.getLogger("RapidOCR").setLevel(logging.ERROR)
        from rapidocr import RapidOCR
        _ocr_engine = RapidOCR(params={
            "Global.log_level": "error",
            "EngineConfig.onnxruntime.intra_op_num_threads": 2,
        })
    return _ocr_engine


def _ocr_words(page: pdfium.PdfPage) -> list[Word]:
    w, h = page.get_size()
    scale = min(200 / 72, 2600 / max(w, h))
    img = page.render(scale=scale).to_numpy()
    if img.ndim == 3 and img.shape[2] == 4:
        img = img[:, :, :3]
    res = _ocr()(img)
    out: list[Word] = []
    if res is None or res.boxes is None:
        return out
    for box, text in zip(res.boxes, res.txts):
        xs, ys = [p[0] / scale for p in box], [p[1] / scale for p in box]
        bx0, bx1, by0, by1 = min(xs), max(xs), min(ys), max(ys)
        # OCR returns phrases; split into words by proportional width.
        per = (bx1 - bx0) / max(len(text), 1)
        for m in re.finditer(r"\S+", text):
            out.append(Word(m.group(), float(bx0 + m.start() * per), float(by0),
                            float(bx0 + m.end() * per), float(by1)))
    return out


def extract_pages(doc: pdfium.PdfDocument, max_ocr_pages: int, on_page=None) -> tuple[list[Page], int]:
    """Returns the pages and how many scanned pages were left unread (over the OCR cap)."""
    pages: list[Page] = []
    ocr_used = skipped = 0
    for i in range(len(doc)):
        page = doc[i]
        w, h = page.get_size()
        words = _page_words(page)
        used_ocr = False
        if sum(len(x.text) for x in words) < 20 and _has_image(page):
            if ocr_used < max_ocr_pages:
                words, used_ocr = _ocr_words(page), True
                ocr_used += 1
            else:
                skipped += 1
        pages.append(Page(i + 1, w, h, group_lines(words, i + 1), used_ocr,
                          None if used_ocr else column_lines(words, i + 1)))
        page.close()
        if on_page:
            on_page(i + 1, used_ocr)
    return pages, skipped


def _has_image(page: pdfium.PdfPage) -> bool:
    kinds = (raw.FPDF_PAGEOBJ_IMAGE, raw.FPDF_PAGEOBJ_PATH, raw.FPDF_PAGEOBJ_FORM)
    return any(True for _ in page.get_objects(filter=kinds, max_depth=2))


def outline(doc: pdfium.PdfDocument, limit: int = 300) -> list[dict]:
    """The PDF's own table of contents, if it has one."""
    out = []
    try:
        for bm in doc.get_toc(max_depth=4):
            dest = bm.get_dest()
            idx = dest.get_index() if dest else None
            title = (bm.get_title() or "").strip()
            if title and idx is not None:
                out.append({"title": title[:160], "page": idx + 1, "level": bm.level})
            if len(out) >= limit:
                break
    except Exception:
        return out  # a broken outline is not worth failing the document for
    return out
