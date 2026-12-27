"""Things worth pulling out of any PDF: labelled values, emails, phones, links, dates, amounts, percentages.

Also cuts the text into passages for search, and answers questions that ask for these things directly.
"""
from __future__ import annotations

import re

from rapidfuzz import fuzz

from . import query
from .pdftext import Line, Page

_MON = r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sept?(?:ember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
PATTERNS = {
    "email": re.compile(r"\b[\w.+-]+@[\w-]+(?:\.[\w-]+)+\b"),
    "link": re.compile(r"\b(?:https?://|www\.)[^\s<>()\"']+[^\s<>()\"'.,;:]", re.I),
    "phone": re.compile(r"(?<![\w.,/-])(?:\+\d{1,3}[\s-]?)?(?:\(\d{2,5}\)[\s-]?)?\d{3,5}[\s-]\d{3,5}(?:[\s-]\d{3,4})?(?![\w,/-])|(?<![\w.,/-])\+\d{10,13}\b|(?<![\w.,/-])[6-9]\d{9}(?![\w-])"),
    "date": re.compile(rf"\b\d{{1,2}}(?:st|nd|rd|th)?\s+(?:of\s+)?{_MON}\.?,?\s+\d{{4}}\b|\b{_MON}\.?\s+\d{{1,2}}(?:st|nd|rd|th)?,?\s+\d{{4}}\b"
                       rf"|\b\d{{1,2}}[/.-]\d{{1,2}}[/.-](?:19|20)\d{{2}}\b|\b(?:19|20)\d{{2}}-\d{{2}}-\d{{2}}\b|\b\d{{1,2}}-{_MON}-\d{{2,4}}\b", re.I),
    "amount": re.compile(r"(?:₹|\$|€|£|\b(?:Rs\.?|INR|USD|EUR|GBP|AED))\s?\d[\d,]*(?:\.\d+)?(?:\s?(?:million|billion|thousand|lakhs?|crores?|m|bn|k)\b)?"
                         r"|(?<![\w.,-])\d{1,3}(?:,\d{2,3})+(?:\.\d{2})?(?![\w%])", re.I),
    "percent": re.compile(r"(?<![\w.])\d+(?:\.\d+)?\s?(?:%|per\s?cent\b)", re.I),
}
MAX_PER_KIND = 3000


def _segments(ln: Line) -> list[str]:
    segs: list[list] = []
    for w in ln.words:
        if segs and w.x0 - segs[-1][-1].x1 < (w.y1 - w.y0) * 1.4:
            segs[-1].append(w)
        else:
            segs.append([w])
    return [" ".join(w.text for w in s) for s in segs]


def _labelled(ln: Line):
    texts = _segments(ln)
    k = 0
    while k < len(texts):
        t = texts[k]
        if t.rstrip().endswith((":", "：")) and k + 1 < len(texts):
            k += 1
            t = f"{t} {texts[k]}"
        k += 1
        m = re.match(r"^\W{0,3}([A-Za-z][\w /.&()'#-]{1,44}?)\s*[:：]\s*(\S.{0,160})$", t)
        if m and not m[2].startswith("//") and len(m[1].split()) <= 6 and re.search(r"\w", m[2]) \
                and not re.fullmatch(r"(?i)(note|example|e\.?g|figure \S+|table \S+|see|http|https)", m[1].strip()):
            yield m[1].strip(), m[2].strip()


def extract(pages: list[Page], statement: bool) -> list[tuple]:
    """-> (kind, label, value, context, page, bbox), in page order"""
    out, counts, seen = [], {}, set()

    def add(kind, label, value, ln, page):
        key = (kind, label.lower(), value.lower())
        if key in seen or counts.get(kind, 0) >= MAX_PER_KIND:
            return
        seen.add(key)
        counts[kind] = counts.get(kind, 0) + 1
        out.append((kind, label, value, ln.text[:240], page, [round(v, 1) for v in (ln.x0, ln.y0, ln.x1, ln.y1)]))

    # A statement's dates and amounts are already in its transactions table.
    kinds = {k: v for k, v in PATTERNS.items() if not (statement and k in ("date", "amount", "phone", "percent", "email"))}
    for p in pages:
        for ln in p.reading:
            for label, value in _labelled(ln):
                add("field", label, value, ln, p.number)
            text = ln.text
            for kind, pat in kinds.items():
                for m in pat.finditer(text):
                    v = m.group().strip()
                    if kind == "phone" and (not 8 <= sum(ch.isdigit() for ch in v) <= 14 or PATTERNS["date"].search(v)):
                        continue
                    add(kind, "", v, ln, p.number)
    return out


def passages(pages: list[Page], target: int = 350, cap: int = 900):
    """Paragraph-sized chunks: (page, text, [[line text, x0, y0, x1, y1], ...]). Headings stay with what follows."""
    for p in pages:
        lines = p.reading
        if not lines:
            continue
        pitch = sorted(b.y0 - a.y0 for a, b in zip(lines, lines[1:]) if b.y0 > a.y0) or [12]
        pitch = pitch[len(pitch) // 2]
        buf: list[Line] = []
        size = 0

        def emit():
            text = ""
            for l in buf:
                t = l.text
                text = text[:-1] + t if text.endswith("-") and t[:1].islower() and text[-2:-1].isalpha() else f"{text} {t}".strip()
            return p.number, text, [[l.text, round(l.x0, 1), round(l.y0, 1), round(l.x1, 1), round(l.y1, 1)] for l in buf]

        for ln in lines:
            if buf:
                gap = ln.y0 - buf[-1].y0
                para = gap > pitch * 1.35 or gap < 0
                if (para and size >= target) or size + len(ln.text) > cap:
                    yield emit()
                    buf, size = [], 0
            buf.append(ln)
            size += len(ln.text) + 1
        if buf:
            yield emit()


# ------------------------------------------------------------ direct answers

KINDS = {
    "email": r"e-?mails?(?:\s+(?:address(?:es)?|ids?))?", "phone": r"(?:phone|mobile|telephone|contact)(?:\s*numbers?|s)?",
    "link": r"(?:links?|urls?|websites?|web\s+address(?:es)?)", "date": r"dates", "amount": r"(?:amounts|prices|sums(?:\s+of\s+money)?|money\s+amounts|figures|costs|fees)",
    "percent": r"(?:percentages?|percents?|rates)",
}
NAMES = {"email": "email address", "phone": "phone number", "link": "link", "date": "date", "amount": "amount", "percent": "percentage", "field": "field"}


def plural(n: int, kind: str) -> str:
    w = NAMES[kind]
    return f"{n} {w if n == 1 else w + ('es' if w.endswith('s') else 's')}"


def lookup(question: str, doc_id: str) -> dict | None:
    """Answer 'what is the agreement number' or 'list all dates' from extracted facts; None if it is neither."""
    q = re.sub(r"[?!.\"“”]+(?=\s|$)", " ", question.lower())
    for kind, pat in KINDS.items():
        rest = re.sub(rf"\b{pat}\b", " \x00 ", q)
        if "\x00" in rest and re.search(r"\b(list|all|every|each|extract|show|find|give|get|fetch)\b", q):
            left = [w for w in re.findall(r"\w+", rest) if w not in query.QUESTION_WORDS]
            if not left:
                items = query.facts(doc_id, kind)
                return {"kind": "facts", "fact": kind, "items": items,
                        "text": f"I found **{plural(len(items), kind)}** in this document." if items else f"This document does not contain any {plural(0, kind)[2:]}.",
                        "headline": plural(len(items), kind) if items else f"No {NAMES[kind]}{'es' if kind == 'email' else 's'} found", "detail": ""}
    want = [w for w in re.findall(r"\w+", q) if w not in query.QUESTION_WORDS]
    if not want or len(want) > 6:
        return None
    alias = {"number": "no", "num": "no", "nos": "no", "dt": "date", "ac": "account", "acc": "account"}
    key = lambda ws: " ".join(sorted({alias.get(w, w) for w in ws}))
    target = key(want)
    hits = []
    for f in query.facts(doc_id, "field"):
        k = key(re.findall(r"\w+", f["label"].lower()))
        if k and (k == target or (len(target) > 5 and fuzz.ratio(k, target) >= 91)):
            hits.append(f)
    if not hits:
        return None
    detail = hits[0]["label"] + (f" (and {len(hits) - 1} more)" if len(hits) > 1 else "")
    label = hits[0]["label"]
    label = label if label.isupper() else label[0].lower() + label[1:]
    return {"kind": "facts", "fact": "field", "items": hits[:50], "text": f"The {label} is **{hits[0]['value']}**." + (f" The document gives this label {len(hits)} times." if len(hits) > 1 else ""), "headline": hits[0]["value"], "detail": detail}
