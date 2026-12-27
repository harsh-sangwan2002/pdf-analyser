"""Bank statement parser: positioned lines -> verified transactions.

1. Find the table header and learn which x-range is date / narration / debit / credit / balance.
2. Every line with a date (or an amount under a known header) starts a transaction; wrapped
   narration lines are attached to the transaction they belong to.
3. Replay the running balance. A row is `verified` only if the printed balance agrees to the
   last paisa. The replay also settles debit vs credit when the layout is ambiguous.

Amounts are integers in minor units (paise, cents). No floats touch money.
"""
from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import date
from statistics import median

from .pdftext import Line, Page, Word

MONTHS = {m: i for i, m in enumerate(
    "jan feb mar apr may jun jul aug sep oct nov dec".split(), 1)}
_MON = r"(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*"

RE_MONEY = re.compile(
    r"^(?P<open>\()?(?P<s1>[+-])?(?:₹|\$|€|£|`|Rs\.?|INR|USD|EUR|GBP)?(?P<s2>[+-])?"
    r"(?P<int>\d{1,3}(?:,\d{2,3})+|\d+)(?P<dec>\.\d{2})?\)?(?P<s3>[+-])?\(?(?P<suf>CR|DR|C|D)?\.?\)?$", re.I)
RE_NUM_DATE = re.compile(r"^(\d{1,2})[/\-.](\d{1,2})[/\-.](\d{4}|\d{2})$")
RE_NUM_SHORT = re.compile(r"^(\d{1,2})[/\-](\d{1,2})$")
RE_ISO = re.compile(r"^(\d{4})[/\-.](\d{1,2})[/\-.](\d{1,2})$")
RE_DMON = re.compile(rf"^(\d{{1,2}})(?:st|nd|rd|th)?[\s\-/.]*{_MON}[\s\-/.,']*(\d{{4}}|\d{{2}})?$", re.I)
RE_MOND = re.compile(rf"^{_MON}\.?[\s\-]*(\d{{1,2}})(?:st|nd|rd|th)?(?:,?\s*(\d{{4}}))?$", re.I)
RE_YEAR = re.compile(r"^(?:19|20)\d{2}$")
RE_TIME = re.compile(r"^\d{1,2}:\d{2}(:\d{2})?$|^[ap]m$", re.I)

RE_OPENING = re.compile(r"\b(opening\s+bal|beginning\s+bal|previous\s+bal|balance\s+(b/?f|brought)|b/f\b|brought\s+forward)", re.I)
RE_STOP = re.compile(
    r"^\W*(sub\s*-?total|grand\s+total|total\b|page\s+\d|page\s+no|closing\s+bal|ending\s+bal|balance\s+(c/?f|carried)|c/f\b|carried\s+forward"
    r"|statement\s+summary|this\s+is\s+a?\s*(computer|system)|end\s+of\s+statement|registered\s+office|legends?\b|disclaimer)"
    r"|computer\s+generated|does\s+not\s+require\s+(a\s+)?signature|continued\s+on\s+next", re.I)


@dataclass(slots=True)
class Col:
    role: str
    x0: float
    x1: float


@dataclass(slots=True)
class Row:
    page: int
    raw_date: tuple | None
    parts: list[str]
    ref: str
    amount: int | None = None
    credit: bool | None = None
    balance: int | None = None
    bbox: list[float] = field(default_factory=list)
    day: date | None = None
    verified: bool | None = None
    desc: str = ""
    alt: str = ""
    party: str = ""
    section: bool | None = None


@dataclass(slots=True)
class Statement:
    rows: list[Row]
    currency: str
    opening: int | None
    closing: int | None
    newest_first: bool


# ------------------------------------------------------------ tokens

def parse_money(text: str) -> tuple[int, str | None, bool] | None:
    """-> (minor units, 'cr' | 'dr' | '-' | None, had_decimals)"""
    m = RE_MONEY.match(text)
    if not m:
        return None
    v = int(m["int"].replace(",", "")) * 100 + (int(m["dec"][1:]) if m["dec"] else 0)
    suf = (m["suf"] or "").lower()
    mark = {"cr": "cr", "c": "cr", "dr": "dr", "d": "dr"}.get(suf)
    if mark is None and ("-" in (m["s1"], m["s2"], m["s3"]) or m["open"]):
        mark = "-"
    return v, mark, bool(m["dec"])


def parse_date_text(s: str) -> tuple | None:
    """-> ('num', a, b, year|None) when day/month order is open, else ('fix', d, m, year|None)"""
    s = s.strip(" ,.")
    if m := RE_NUM_DATE.match(s):
        return "num", int(m[1]), int(m[2]), _year(m[3])
    if m := RE_ISO.match(s):
        return "fix", int(m[3]), int(m[2]), int(m[1])
    if m := RE_DMON.match(s):
        return "fix", int(m[1]), MONTHS[m[2].lower()], _year(m[3])
    if m := RE_MOND.match(s):
        return "fix", int(m[2]), MONTHS[m[1].lower()], _year(m[3])
    if m := RE_NUM_SHORT.match(s):
        return "num", int(m[1]), int(m[2]), None
    return None


def _year(s):
    if not s:
        return None
    y = int(s)
    return y if y > 99 else 2000 + y if y < 70 else 1900 + y


def _plausible(d) -> bool:
    _, a, b, _y = d
    return (1 <= a <= 31 and 1 <= b <= 12) or (d[0] == "num" and 1 <= a <= 12 and 1 <= b <= 31)


def date_at(words: list[Word], i: int) -> tuple[tuple, int] | None:
    for n in (3, 2, 1):
        ws = words[i:i + n]
        if len(ws) < n:
            continue
        if any(b.x0 - a.x1 > (a.y1 - a.y0) * 0.9 for a, b in zip(ws, ws[1:])):
            continue
        d = parse_date_text(" ".join(w.text for w in ws))
        if d and _plausible(d):
            return d, n
    return None


# ------------------------------------------------------------ header

def _role(phrase: str) -> str | None:
    p = re.sub(r"[^a-z/ ]", " ", phrase.lower())
    p = re.sub(r"\s+", " ", p).strip()
    has = lambda pat: re.search(pat, p) is not None
    debit = has(r"\b(debits?|withdrawals?|withdrawn|paid out|money out|dr|payments? out|charges)\b")
    credit = has(r"\b(credits?|deposits?|paid in|money in|cr|payments? in|receipts?)\b")
    if re.fullmatch(r"(dr ?/ ?cr|cr ?/ ?dr|debit ?/ ?credit|credit ?/ ?debit|type|d/c|c/d)", p):
        return "type"
    if has(r"\b(value|val|effective|posting|post) (date|dt)\b"):
        return "valuedate"
    if has(r"\b(date|dt)\b"):
        return "date"
    if has(r"\bbalance\b|\bbal\b"):
        return "balance"
    if debit and credit:
        return "amount"
    if debit:
        return "debit"
    if credit:
        return "credit"
    if has(r"\b(narration|description|particulars?|details?|remarks?|transactions?|payee|merchant)\b") and not has(r"\b(id|no|number|ref)\b"):
        return "desc"
    if has(r"\b(chq|cheque|check|ref|reference|instrument|utr|id)\b"):
        return "ref"
    if has(r"\bamount\b|\bamt\b"):
        return "amount"
    return None


def _phrases(lines: list[Line]) -> list[Col]:
    """Header cells: words close together on a line, stacked with cells above/below."""
    cells: list[list] = []  # [text, x0, x1]
    for ln in lines:
        run: list[list] = []
        for w in ln.words:
            h, gap = w.y1 - w.y0, w.x0 - run[-1][2] if run else 0
            gap_ok = run and gap < h * 0.75
            if gap_ok and gap > h * 0.38 and (own := _role(w.text)) and own != "ref" and _role(run[-1][0]) not in (None, own):
                gap_ok = False  # two tightly set columns, e.g. "Value Dt" "Withdrawal Amt."
            if gap_ok:
                run[-1][0] += " " + w.text
                run[-1][2] = w.x1
            else:
                run.append([w.text, w.x0, w.x1])
        for r in run:
            hit = None
            for c in cells:
                if min(c[2], r[2]) - max(c[1], r[1]) > 0:
                    hit = c
                    break
            if hit:
                hit[0] += " " + r[0]
                hit[1], hit[2] = min(hit[1], r[1]), max(hit[2], r[2])
            else:
                cells.append(r)
    out = []
    for text, x0, x1 in sorted(cells, key=lambda c: c[1]):
        role = _role(text)
        if role:
            out.append(Col(role, x0, x1))
    return out


def _valid_header(cols: list[Col]) -> int:
    roles = [c.role for c in cols]
    s = set(roles)
    if not s & {"date", "valuedate"}:
        return 0
    if not (("debit" in s and "credit" in s) or "amount" in s or ("balance" in s and s & {"debit", "credit"})):
        return 0
    if not s & {"desc", "ref", "balance"}:
        return 0
    return len(s)


def find_header(lines: list[Line], i: int) -> tuple[list[Col], int] | None:
    """Header starting at line i, possibly wrapped over up to three lines."""
    if not re.search(r"\b(date|dt|txn|tran|transaction|s\.?\s*no|sr|post|value)\b", lines[i].text, re.I) \
            and not re.search(r"\b(debit|credit|withdrawal|deposit|balance)", lines[i].text, re.I):
        return None
    best = None
    window: list[Line] = []
    for k in range(3):
        if i + k >= len(lines):
            break
        ln = lines[i + k]
        if k and ln.y0 - window[-1].y1 > (ln.y1 - ln.y0) * 1.0:
            break
        if date_at(ln.words, 0) or any((m := parse_money(w.text)) and m[2] for w in ln.words):
            break
        window.append(ln)
        cols = _phrases(window)
        score = _valid_header(cols)
        # a further line joins the header only if it adds something or merely labels existing cells
        if score and (best is None or score > best[2] or (score == best[2] and _is_header_tail(ln, best[0]))):
            best = (cols, k + 1, score)
    if not best:
        return None
    cols = best[0]
    seen, uniq = set(), []
    for c in cols:
        if c.role == "date" and "date" in seen:
            c.role = "valuedate"
        if c.role in seen and c.role not in ("valuedate",):
            continue
        seen.add(c.role)
        uniq.append(c)
    if "date" not in seen:
        next(c for c in uniq if c.role == "valuedate").role = "date"
    return uniq, best[1]


def _is_header_tail(ln: Line, cols: list[Col]) -> bool:
    return all(re.fullmatch(r"\W*(date|dt|no|number|amt|amount|inr|rs|usd|dr|cr|in|ref|cheque|chq|balance|\W)*\W*", w.text, re.I) for w in ln.words)


# ------------------------------------------------------------ rows

NUMERIC = ("debit", "credit", "amount", "balance")


class _Parser:
    def __init__(self, pages: list[Page]):
        self.pages = pages
        self.rows: list[Row] = []
        self.opening: int | None = None
        self.need_decimals = True
        self.centred = False

    # Money tokens that sit under a numeric column, one per column.
    def _numbers(self, ln: Line, cols: list[Col]) -> tuple[dict[str, tuple[int, str | None]], set[int]]:
        num = [c for c in cols if c.role in NUMERIC]
        found: dict[str, tuple[float, int, str | None]] = {}
        used: set[int] = set()
        for i, w in enumerate(ln.words):
            m = parse_money(w.text)
            if not m or (self.need_decimals and not m[2]):
                continue
            if not m[2] and m[0] >= 10**11 and "," not in w.text:
                continue
            col = min(num, key=lambda c: min(abs(w.x1 - c.x1), abs(w.x0 - c.x0), abs(w.x0 + w.x1 - c.x0 - c.x1) / 2))
            if w.x1 < col.x0 - 8 or w.x0 > col.x1 + 25:
                continue
            v, mark, _ = m
            used.add(i)
            for j, step in ((i + 1, 1), (i - 1, -1)):
                if 0 <= j < len(ln.words):
                    n = ln.words[j]
                    near = (n.x0 - w.x1 if step > 0 else w.x0 - n.x1) < (w.y1 - w.y0) * 1.1
                    if near and step > 0 and re.fullmatch(r"\(?(cr|dr)\.?\)?", n.text, re.I) and mark is None:
                        if not any(c.role == "type" and c.x0 - 3 <= n.x0 <= c.x1 + 3 for c in cols):
                            mark = "cr" if "c" in n.text.lower() else "dr"
                            used.add(j)
                    elif near and step < 0 and re.fullmatch(r"[-+$₹€£]|rs\.?|inr", n.text, re.I):
                        if n.text == "-" and mark is None:
                            mark = "-"
                        used.add(j)
            dist = abs(w.x1 - col.x1)
            if col.role not in found or dist < found[col.role][0]:
                found[col.role] = (dist, v, mark)
        return {k: (v, mark) for k, (_, v, mark) in found.items()}, used

    def _date_start(self, ln: Line, cols: list[Col]) -> tuple[tuple, int, int] | None:
        dc = next(c for c in cols if c.role == "date")
        for i in (0, 1):
            if i == 1 and not (len(ln.words) > 1 and re.fullmatch(r"\d{1,6}\.?", ln.words[0].text)):
                break
            if i < len(ln.words) and (hit := date_at(ln.words, i)):
                w = ln.words[i]
                if abs(w.x0 - dc.x0) < 45 or (w.x0 < dc.x1 and w.x1 > dc.x0):
                    return hit[0], i, hit[1]
        return None

    def _split_words(self, ln: Line, cols: list[Col], skip: set[int], left: float) -> tuple[list[Word], list[Word], bool]:
        """-> narration words, reference words, True if something sits outside those columns"""
        ref = next((c for c in cols if c.role == "ref"), None)
        desc = next((c for c in cols if c.role == "desc"), None)
        others = [c for c in cols if c.role in ("valuedate", "date", "type")]
        num_left = min(c.x0 for c in cols if c.role in NUMERIC)
        d, r, stray = [], [], False
        for i, w in enumerate(ln.words):
            if i in skip or re.fullmatch(r"[-–—|]+", w.text) and w.x0 > num_left:
                continue
            mid = (w.x0 + w.x1) / 2
            if any(c.x0 - 4 <= mid <= c.x1 + 12 for c in others) and (
                    RE_YEAR.match(w.text) or RE_TIME.match(w.text) or parse_date_text(w.text) or re.fullmatch(r"(cr|dr)\.?", w.text, re.I)
                    or re.fullmatch(_MON, w.text, re.I) or re.fullmatch(r"\d{1,2}", w.text)):
                continue
            if w.x1 < left:
                stray = stray or not (RE_YEAR.match(w.text) or RE_TIME.match(w.text) or re.fullmatch(r"\d{1,6}", w.text))
                continue
            if w.x0 > num_left + 2 and (desc is None or desc.x0 < num_left):
                stray = True
                continue
            if ref and (desc is None or ref.x0 > desc.x0) and w.x0 >= ref.x0 - 6:
                r.append(w)
            elif ref and desc and ref.x0 < desc.x0 and mid <= ref.x1 + 4:
                r.append(w)
            else:
                d.append(w)
        return d, r, stray

    def run(self) -> None:
        cols: list[Col] | None = None
        section: bool | None = None
        for page in self.pages:
            lines = page.lines
            i, start = 0, 0
            while i < len(lines):
                hit = find_header(lines, i)
                if hit:
                    if cols:
                        self._table(page, lines[start:i], cols, section, start == 0)
                    new_cols, n = hit
                    sec = self._section(lines, i, new_cols)
                    # keep the running section when a header simply repeats on a new page
                    if sec is not None or i > 3:
                        section = sec
                    cols, i = new_cols, i + n
                    start = i
                    if self.first_header is None:
                        self.first_header = (page.number, lines[i - n].y0)
                    continue
                i += 1
            if cols:
                self._table(page, lines[start:], cols, section, start == 0)

    first_header: tuple[int, float] | None = None

    @staticmethod
    def _section(lines: list[Line], i: int, cols: list[Col]) -> bool | None:
        if {"debit", "credit", "type"} & {c.role for c in cols}:
            return None
        for ln in reversed(lines[max(0, i - 2):i]):
            t = ln.text.lower()
            if date_at(ln.words, 0) or len(t) > 70:
                continue
            out = re.search(r"\b(withdrawals?|debits?|checks|payments|purchases|subtractions?|fees|charges)\b", t)
            inn = re.search(r"\b(deposits?|credits?|additions?|received)\b", t)
            if bool(out) != bool(inn):
                return bool(inn)
        return None

    def _table(self, page: Page, lines: list[Line], cols: list[Col], section: bool | None, page_top: bool) -> None:
        if not lines:
            return
        has_desc = any(c.role == "desc" for c in cols)
        items: list[tuple] = []  # ('row', line, Row, left) | ('text', line)
        carry: tuple | None = None
        active = bool(self.rows) and self.rows[-1].page >= page.number - 1
        left = next(c for c in cols if c.role == "date").x1
        for ln in lines:
            nums, used = self._numbers(ln, cols)
            ds = self._date_start(ln, cols)
            amount_here = any(k != "balance" and v[0] for k, v in nums.items())
            if RE_OPENING.search(ln.text) and nums:
                v, mark = nums.get("balance") or next(iter(nums.values()))
                if self.opening is None:
                    self.opening = -v if mark in ("dr", "-") else v
                carry = ds[0] if ds else carry
                active = True
                continue
            if ds and nums and not RE_STOP.search(ln.text):
                raw, at, n = ds
                skip = used | set(range(0, at + n))
                left = max(ln.words[at + n - 1].x1 + 1, 0)
                row = self._row(page, ln, raw, nums, skip, left, cols, section)
                items.append(("row", ln, row, left))
                carry, active = raw, True
            elif not ds and amount_here and active and carry and has_desc and not RE_STOP.search(ln.text):
                # same-day transaction printed without repeating the date
                row = self._row(page, ln, carry, nums, used, left, cols, section)
                if row.parts:
                    items.append(("row", ln, row, left))
            elif RE_STOP.search(ln.text):
                items.append(("stop", ln))
                if re.match(r"\W*(grand\s+)?total", ln.text, re.I):
                    active = False
            else:
                items.append(("text", ln, bool(nums)))
        self._attach(items, cols, page)

    def _row(self, page, ln, raw, nums, skip, left, cols, section) -> Row:
        d, r, _ = self._split_words(ln, cols, skip, left)
        row = Row(page.number, raw, [" ".join(w.text for w in d)] if d else [], " ".join(w.text for w in r))
        row.bbox = [ln.x0, ln.y0, ln.x1, ln.y1]
        row.section = section
        deb, cre, amt, bal = (nums.get(k) for k in NUMERIC)
        if deb and deb[0] and not (cre and cre[0]):
            row.amount, row.credit = deb[0], False
        elif cre and cre[0] and not (deb and deb[0]):
            row.amount, row.credit = cre[0], True
        elif amt and amt[0]:
            row.amount = amt[0]
            mark = amt[1]
            tc = next((c for c in cols if c.role == "type"), None)
            if tc:
                for w in ln.words:
                    if w.x1 > tc.x0 - 6 and w.x0 < tc.x1 + 6 and (m := re.fullmatch(r"\(?(cr|dr|c|d|credit|debit)\.?\)?", w.text, re.I)):
                        mark = "cr" if m[1].lower().startswith("c") else "dr"
            row.credit = {"cr": True, "dr": False, "-": False}.get(mark, section)
        if bal:
            row.balance = -bal[0] if bal[1] in ("dr", "-") else bal[0]
        return row

    def _attach(self, items: list[tuple], cols: list[Col], page: Page) -> None:
        """Give wrapped narration lines to the row they belong to."""
        idx = [k for k, it in enumerate(items) if it[0] == "row"]
        if not idx:
            return
        lefts = min(items[k][3] for k in idx)

        def usable(it) -> bool:
            if it[0] != "text" or it[2]:
                return False
            d, r, stray = self._split_words(it[1], cols, set(), lefts)
            return bool(d or r) and not stray

        def year_only(it):
            return it[0] == "text" and all(RE_YEAR.match(w.text) for w in it[1].words)

        # Lines above the first row belong to it only in vertically centred layouts.
        first = idx[0]
        head = []
        for k in range(first - 1, -1, -1):
            nxt = items[k + 1][1]
            if usable(items[k]) and nxt.mid - items[k][1].mid < (nxt.y1 - nxt.y0) * 1.3:
                head.insert(0, items[k][1])
            else:
                break
        if head and len(head) == first:
            top_row = items[first][2]
            if not self.rows or self.centred or not top_row.parts:
                self.centred = self.centred or not self.rows or not top_row.parts
                for ln in reversed(head):
                    self._add(top_row, ln, cols, lefts, before=True)
            else:
                for ln in head:  # narration that ran over the page break
                    self._add(self.rows[-1], ln, cols, lefts, box=False)

        for a, b in zip(idx, idx[1:] + [None]):
            row, line = items[a][2], items[a][1]
            free = []
            for it in items[a + 1:b if b is not None else len(items)]:
                prev = free[-1] if free else line
                h = prev.y1 - prev.y0
                if year_only(it) or usable(it):
                    if b is None and it[1].mid - prev.mid > h * 1.9:
                        break
                    free.append(it[1])
                else:
                    break
            split = len(free)
            if b is not None and free:
                nxt = items[b][1]
                if (nxt.mid - free[-1].mid) < (nxt.y1 - nxt.y0) * 2.5:
                    seq = [line, *free, nxt]
                    gaps = [y.mid - x.mid for x, y in zip(seq, seq[1:])]
                    top = max(gaps)
                    best = [g for g, v in enumerate(gaps) if v > top * 0.87]
                    if len(best) == 1:
                        split = best[0]
                    elif self.centred:
                        split = min(best, key=lambda s: abs(s - len(free) / 2))
                    else:
                        split = len(free) if len(free) in best else best[-1]
            for ln in free[:split]:
                self._add(row, ln, cols, lefts)
            if b is not None:
                for ln in reversed(free[split:]):
                    self._add(items[b][2], ln, cols, lefts, before=True)
        self.rows += [items[k][2] for k in idx]

    def _add(self, row: Row, ln: Line, cols, left, before=False, box=True) -> None:
        if row.raw_date and row.raw_date[3] is None:
            dc = next(c for c in cols if c.role == "date")
            for w in ln.words:
                if RE_YEAR.match(w.text) and w.x0 < dc.x1 + 15:
                    row.raw_date = (*row.raw_date[:3], int(w.text))
                    break
        d, r, _ = self._split_words(ln, cols, set(), left)
        if d:
            t = " ".join(w.text for w in d)
            row.parts.insert(0, t) if before else row.parts.append(t)
        if r:
            t = " ".join(w.text for w in r)
            row.ref = f"{t} {row.ref}".strip() if before else f"{row.ref} {t}".strip()
        if box and row.bbox:
            b = row.bbox
            row.bbox = [min(b[0], ln.x0), min(b[1], ln.y0), max(b[2], ln.x1), max(b[3], ln.y1)]


def _guess_columns(pages: list[Page]) -> list[Col] | None:
    """No recognisable header: infer columns from lines shaped `date ... amount [balance]`."""
    cand = []
    for p in pages:
        for ln in p.lines:
            hit = date_at(ln.words, 0)
            if not hit:
                continue
            money = [w for w in ln.words[hit[1]:] if (m := parse_money(w.text)) and m[2]]
            if money:
                cand.append((ln, hit[1], money))
    if len(cand) < 4:
        return None
    edges: list[list[Word]] = []
    for w in sorted((w for _, _, ms in cand for w in ms[-3:]), key=lambda w: w.x1):
        if edges and w.x1 - edges[-1][-1].x1 < 9:
            edges[-1].append(w)
        else:
            edges.append([w])
    edges = [e for e in edges if len(e) >= max(2, len(cand) * 0.04)][-3:]
    if not edges:
        return None
    names = {1: ["amount"], 2: ["amount", "balance"], 3: ["debit", "credit", "balance"]}[len(edges)]
    ln, n, _ = cand[0]
    cols = [Col("date", ln.words[0].x0, ln.words[n - 1].x1)]
    x_left = min(min(w.x0 for w in e) for e in edges)
    cols.append(Col("desc", cols[0].x1 + 2, x_left - 2))
    cols += [Col(name, median(w.x0 for w in e), median(w.x1 for w in e)) for name, e in zip(names, edges)]
    return cols


# ------------------------------------------------------------ dates

def _resolve_dates(rows: list[Row], pages: list[Page], currency: str) -> None:
    nums = [r.raw_date for r in rows if r.raw_date and r.raw_date[0] == "num"]
    dmy = sum(d[1] > 12 for d in nums)
    mdy = sum(d[2] > 12 for d in nums)
    if dmy != mdy:
        day_first = dmy > mdy
    else:
        def disorder(df):
            seq = [((d[3] or 0), d[2] if df else d[1], d[1] if df else d[2]) for d in nums]
            up = sum(a > b for a, b in zip(seq, seq[1:]))
            return min(up, sum(a < b for a, b in zip(seq, seq[1:])))
        a, b = disorder(True), disorder(False)
        day_first = a < b if a != b else currency != "USD"

    head = "\n".join(p.text for p in pages[:1])
    full: list[date] = []
    for m in re.finditer(rf"\d{{1,2}}[/\-.]\d{{1,2}}[/\-.]\d{{2,4}}|\d{{1,2}}[\s\-]{_MON}[\s\-,]*\d{{4}}|{_MON}\s\d{{1,2}},?\s\d{{4}}", head, re.I):
        d = parse_date_text(m.group())
        if d and d[3] and (x := _mk(d, d[3], day_first)):
            full.append(x)
    years = Counter(re.findall(r"\b(20\d{2})\b", head))
    default = int(years.most_common(1)[0][0]) if years else date.today().year
    lo, hi = (min(full), max(full)) if full else (None, None)

    prev = None
    for r in rows:
        if r.raw_date:
            y = r.raw_date[3]
            if y is None:
                opts = range(lo.year, hi.year + 1) if lo else [default]
                y = next((o for o in opts if (x := _mk(r.raw_date, o, day_first)) and (not lo or lo <= x <= hi)), default)
            r.day = _mk(r.raw_date, y, day_first)
        r.day = r.day or prev
        prev = r.day


def _mk(d, y, day_first) -> date | None:
    a, b = d[1], d[2]
    if d[0] == "num" and not day_first:
        a, b = b, a
    try:
        return date(y, b, a)
    except ValueError:
        return None


# ------------------------------------------------------------ balance replay

def _reconcile(rows: list[Row], opening: int | None) -> tuple[bool, int | None, int | None]:
    def score(seq):
        n = 0
        for a, b in zip(seq, seq[1:]):
            if a.balance is not None and b.balance is not None and b.amount:
                delta = b.balance - a.balance
                n += abs(delta) == b.amount
        return n

    fwd, rev = score(rows), score(rows[::-1])
    newest_first = rev > fwd
    if rev == fwd and rows and rows[0].day and rows[-1].day:
        newest_first = rows[0].day > rows[-1].day
    seq = rows[::-1] if newest_first else rows

    # Loan and card statements print what is owed, so credits lower the balance.
    same = flip = 0
    for a, b in zip(seq, seq[1:]):
        if None not in (a.balance, b.balance, b.credit) and b.amount and abs(b.balance - a.balance) == b.amount:
            if (b.balance > a.balance) == b.credit: same += 1
            else: flip += 1
    owed = flip > 3 and flip > 3 * same
    sgn = -1 if owed else 1

    prev, pending = opening, []
    for r in seq:
        pending.append(r)
        if r.balance is None:
            continue
        if prev is not None:
            delta = (r.balance - prev) * sgn
            if len(pending) == 1 and not r.amount:
                # Amount unreadable: recover it from the balance, but leave the row flagged.
                if delta:
                    r.amount, r.credit, r.verified = abs(delta), delta > 0, False
            elif len(pending) == 1:
                if abs(delta) == r.amount:
                    r.credit, r.verified = delta > 0, True
                else:
                    r.verified = False
            elif all(p.credit is not None and p.amount for p in pending):
                ok = sum(p.amount if p.credit else -p.amount for p in pending) == delta
                for p in pending:
                    p.verified = ok
        prev, pending = r.balance, []

    for r in seq:
        if r.credit is None:
            t = " ".join(r.parts).lower()
            if re.search(r"\b(cr|credit|deposit|salary|refund|received|interest paid|by transfer|by cash)\b", t):
                r.credit = True
            elif re.search(r"\b(dr|debit|withdrawal|purchase|pos|atm|bill|charges?|fee|to transfer|payment to)\b", t):
                r.credit = False
    if opening is None and seq and seq[0].balance is not None and seq[0].credit is not None:
        opening = seq[0].balance - sgn * (seq[0].amount if seq[0].credit else -seq[0].amount)
    closing = next((r.balance for r in reversed(seq) if r.balance is not None), None)
    return newest_first, opening, closing


# ------------------------------------------------------------ narration

def _join_narration(rows: list[Row]) -> None:
    """Some banks break narration mid-word at a fixed width; others wrap at spaces."""
    heads = [len(p) for r in rows for p in r.parts[:-1]]
    width = max(heads, default=0)
    hard = len(heads) >= 3 and width >= 12 and sum(h >= width - 1 for h in heads) > 0.7 * len(heads)
    for r in rows:
        spaced = " ".join(r.parts)
        tight = ""
        for k, p in enumerate(r.parts):
            tight += p
            if k < len(r.parts) - 1 and len(p) == width - 1:
                tight += " "  # the character lost at the break was a space
        r.desc, r.alt = (tight, spaced) if hard else (spaced, "".join(r.parts))


_NOISE = set("""
UPI NEFT IMPS RTGS ACH ECS NACH BIL BILL BILLPAY POS ATM CR DR CREDIT DEBIT CARD BY TO FROM TRANSFER TRF TFR TXN TRAN TRANSACTION
PAYMENT PAYMENTS PAY PAID PURCHASE REF REFNO REFERENCE NO ID INB INF IB MB MOB MOBILE INTERNET BANKING NET NETBANKING ONLINE P2A P2M P2P INR
USD RS WDL DEP CLG CHQ CHEQUE CHECK SELF OTHER BANK OF THE AND SENT USING VIA NA NULL COLLECT INTENT ZELLE WIRE VENMO DES INDN CO
CONF RECURRING AUTHORIZED ON WITHDRAWAL DEPOSIT OKHDFC OKAXIS OKICICI OKSBI YBL PAYTM IBL AXL APL UPIINTENT XFER EFT FT FUND FUNDS
HDFC SBIN SBI ICIC ICICI UTIB AXIS PUNB PNB BARB BOB KKBK KOTAK YESB YES IDIB IDFB IDFC INDB CNRB UBIN IOBA BKID CBIN MAHB FDRL SIBL
KARB KVBL RATN AIRP PYTM JAKA UCBA PSIB DLXB TMBL AUBL ESFB USFB UJVN BDBL CITI HSBC SCBL DBSS DEUT PPIW NSPB FINO JIOP
""".split())


def counterparty(desc: str) -> str:
    up = desc.upper()
    if re.search(r"\b(ATM|CASH)\b.*\b(WDL|WITHDRAWAL|CASH)\b|\bATM\b|\bCASH (WDL|WITHDRAWAL|DEP)", up):
        return "ATM / CASH"
    handle = ""
    for seg in re.split(r"[/\-|*:;,()#]+|\s{2,}", up):
        words = []
        for w in seg.split():
            w = w.strip(".'\"_")
            if "@" in w:
                handle = handle or re.sub(r"[^A-Z]", " ", w.split("@")[0]).strip()
                break
            if not w or w in _NOISE or any(ch.isdigit() for ch in w) or re.fullmatch(r"X{3,}\w*", w):
                continue
            if not re.search(r"[^\W\d_]", w):
                continue
            words.append(w)
        name = " ".join(words)
        if len(re.sub(r"[^\w]", "", name)) >= 3:
            return name[:60]
    return handle[:60]


def norm(s: str) -> str:
    return re.sub(r"[\W_]+", " ", s.upper()).strip()


def search_text(r: Row) -> str:
    """Narration as spaced words plus the joined variant, so names split by a line wrap still match."""
    a, b = norm(f"{r.desc} {r.ref}"), norm(r.alt)
    return f" {a} | {b} " if b and b not in a else f" {a} "


# ------------------------------------------------------------ entry point

def _currency(pages: list[Page]) -> str:
    text = "\n".join(p.text for p in pages[:3])
    hits = {
        "INR": len(re.findall(r"₹|\bINR\b|\bRs\.?\b|\bIFSC\b|\bUPI\b|\d,\d{2},\d{3}\.", text)),
        "USD": len(re.findall(r"\$|\bUSD\b", text)), "EUR": len(re.findall(r"€|\bEUR\b", text)),
        "GBP": len(re.findall(r"£|\bGBP\b|sort code", text, re.I)), "AED": len(re.findall(r"\bAED\b", text)),
    }
    if hits["USD"] and re.search(r"\$\d", text):
        return "USD"
    best = max(hits, key=hits.get)
    return best if hits[best] else ""


def parse_statement(pages: list[Page]) -> Statement | None:
    currency = _currency(pages)

    def attempt(cols=None, decimals=True):
        p = _Parser(pages)
        p.need_decimals = decimals
        if cols:
            for pg in pages:
                p._table(pg, pg.lines, cols, None, True)
        else:
            p.run()
        return p

    p = attempt()
    if not p.rows and p.first_header:
        p = attempt(decimals=False)
    if not p.rows and (cols := _guess_columns(pages)):
        p = attempt(cols)
    rows = [r for r in p.rows if r.amount or r.balance is not None]
    if sum(bool(r.amount) for r in rows) < 2 and not (rows and p.first_header):
        return None

    if p.opening is None:
        for pg in pages[:2]:
            for ln in pg.lines:
                if re.search(r"\b(opening|beginning|previous)\s+balance|balance\s+as\s+on\b", ln.text, re.I):
                    vals = [m for w in ln.words if (m := parse_money(w.text)) and m[2]]
                    if len(vals) == 1:
                        p.opening = -vals[0][0] if vals[0][1] in ("dr", "-") else vals[0][0]
                        break
            if p.opening is not None:
                break
    _resolve_dates(rows, pages, currency)
    printed = p.opening
    newest, opening, closing = _reconcile(rows, printed)
    first = rows[-1] if newest else rows[0]
    if printed is not None and first.verified is False:
        # The figure we took for the opening balance was something else; trust the rows.
        first.verified = None
        for r in rows[:1] if not newest else rows[-1:]:
            if r.balance is not None and r.credit is not None:
                opening = r.balance - (r.amount if r.credit else -r.amount)
    rows = [r for r in rows if r.amount]
    _join_narration(rows)
    for r in rows:
        r.party = counterparty(r.desc)
    if closing is None and opening is not None and all(r.credit is not None for r in rows):
        closing = opening + sum(r.amount if r.credit else -r.amount for r in rows)
    return Statement(rows, currency, opening, closing, newest)
