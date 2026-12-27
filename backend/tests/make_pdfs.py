"""Synthetic statements in several bank layouts, with known ground truth."""
from __future__ import annotations

import io
import random
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

from reportlab.lib.pagesizes import A4, letter
from reportlab.pdfgen import canvas


@dataclass
class Txn:
    day: date
    lines: list[str]        # narration as printed, one entry per wrapped line
    amount: int             # paise/cents
    credit: bool
    balance: int = 0


PEOPLE = ["RAVI KUMAR", "PRIYA SHARMA", "ANIL MEHTA", "SUNITA DEVI", "JOHN MATHEW", "FATIMA KHAN"]


def make_txns(n: int, seed: int = 1, opening: int = 5_000_000, start=date(2025, 1, 3), wrap: int = 34) -> list[Txn]:
    rnd, out, bal, day = random.Random(seed), [], opening, start
    for _ in range(n):
        day += timedelta(days=rnd.choice([0, 0, 1, 1, 2]))
        p = rnd.choice(PEOPLE)
        rrn = rnd.randrange(10**11, 10**12)
        credit = rnd.random() < 0.45
        kind = rnd.randrange(5)
        if kind <= 1:
            text = f"UPI/{'CR' if credit else 'DR'}/{rrn}/{p}/HDFC/{p.split()[0].lower()}{rnd.randrange(99)}@okhdfc/Payment"
        elif kind == 2:
            text = f"NEFT {'CR' if credit else 'DR'}-SBIN0001234-{p}-N{rrn}"
        elif kind == 3:
            text = f"IMPS-{rrn}-{p}-ICIC-XXXXXX4521-RENT"
        else:
            credit = False
            text = f"POS 416021XXXXXX1234 {rnd.choice(['AMAZON RETAIL', 'VANILLA CAFE', 'BIG BAZAAR'])} MUMBAI"
        amount = rnd.randrange(5_000, 2_500_000)
        if not credit and amount > bal:
            credit = kind != 4
            if not credit:
                amount = max(100, bal // 3)
        bal += amount if credit else -amount
        out.append(Txn(day, [text[i:i + wrap] for i in range(0, len(text), wrap)], amount, credit, bal))
    return out


def inr(v: int) -> str:
    neg, v = v < 0, abs(v)
    r, p = divmod(v, 100)
    s = str(r)
    if len(s) > 3:
        head, tail = s[:-3], s[-3:]
        parts = []
        while head:
            parts.insert(0, head[-2:])
            head = head[:-2]
        s = ",".join(parts) + "," + tail
    return f"{'-' if neg else ''}{s}.{p:02d}"


def usd(v: int) -> str:
    return f"{v / 100:,.2f}"


def hdfc_style(path: Path, txns: list[Txn], opening: int = 5_000_000, encrypt: str | None = None):
    """Date | Narration | Ref | Value Dt | Withdrawal | Deposit | Balance; wrapped narration under the row."""
    c = canvas.Canvas(str(path), pagesize=A4, encrypt=_enc(encrypt))
    W, H = A4
    page = 0

    def header():
        nonlocal page
        page += 1
        c.setFont("Helvetica-Bold", 11); c.drawString(30, H - 40, "EXAMPLE BANK LTD")
        c.setFont("Helvetica", 8)
        c.drawString(30, H - 56, "Account Holder : MEERA NAIR"); c.drawString(330, H - 56, "Account No : 50100012345678")
        c.drawString(30, H - 68, "IFSC : EXAM0000123"); c.drawString(330, H - 68, "Statement From : 01/01/2025 To : 31/12/2025")
        y = H - 95
        c.setFont("Helvetica-Bold", 8)
        c.drawString(30, y, "Date"); c.drawString(80, y, "Narration"); c.drawString(255, y, "Chq./Ref.No.")
        c.drawString(325, y, "Value Dt"); c.drawRightString(425, y, "Withdrawal Amt."); c.drawRightString(495, y, "Deposit Amt.")
        c.drawRightString(570, y, "Closing Balance")
        c.setFont("Helvetica", 8)
        return y - 16

    def footer():
        c.setFont("Helvetica", 7)
        c.drawString(30, 30, "*Closing balance includes funds earmarked for hold"); c.drawRightString(570, 30, f"Page {page}")
        c.showPage()

    y = header()
    for t in txns:
        if y - 10 * len(t.lines) < 60:
            footer(); y = header()
        c.drawString(30, y, t.day.strftime("%d/%m/%y"))
        c.drawString(255, y, "0000" + str(abs(hash((t.day, t.amount))) % 10**8).zfill(8)); c.drawString(325, y, t.day.strftime("%d/%m/%y"))
        c.drawRightString(495 if t.credit else 425, y, inr(t.amount)); c.drawRightString(570, y, inr(t.balance))
        for ln in t.lines:
            c.drawString(80, y, ln); y -= 10
        y -= 3
    y -= 14
    c.drawString(30, y, "STATEMENT SUMMARY :-"); y -= 12
    c.drawString(30, y, "Opening Balance"); c.drawString(130, y, "Dr Count"); c.drawString(200, y, "Cr Count"); y -= 11
    c.drawString(30, y, inr(opening)); c.drawString(130, y, str(sum(not t.credit for t in txns))); c.drawString(200, y, str(sum(t.credit for t in txns)))
    footer(); c.save()


def sbi_style(path: Path, txns: list[Txn], opening: int = 5_000_000):
    """Two-line dates ('3 Jan' / '2025'), two-line headers, a brought-forward row."""
    c = canvas.Canvas(str(path), pagesize=A4)
    W, H = A4
    c.setFont("Helvetica", 8)
    c.drawString(30, H - 40, "Account Name : Mr. ARJUN RAO"); c.drawString(30, H - 52, "Balance as on 1 Jan 2025 : " + inr(opening))

    def header(y):
        c.setFont("Helvetica-Bold", 8)
        c.drawString(30, y, "Txn"); c.drawString(75, y, "Value"); c.drawString(120, y, "Description"); c.drawString(290, y, "Ref No./Cheque")
        c.drawRightString(420, y, "Debit"); c.drawRightString(490, y, "Credit"); c.drawRightString(565, y, "Balance")
        c.drawString(30, y - 10, "Date"); c.drawString(75, y - 10, "Date"); c.drawString(290, y - 10, "No.")
        c.setFont("Helvetica", 8)
        return y - 26

    y = header(H - 80)
    for t in txns:
        need = 10 * max(2, len(t.lines))
        if y - need < 50:
            c.showPage(); y = header(H - 50)
        dm = f"{t.day.day} {t.day.strftime('%b')}"
        for x in (30, 75):
            c.drawString(x, y, dm); c.drawString(x, y - 10, str(t.day.year))
        for i, ln in enumerate(t.lines):
            c.drawString(120, y - 10 * i, ln)
        c.drawRightString(490 if t.credit else 420, y, inr(t.amount)); c.drawRightString(565, y, inr(t.balance))
        y -= need + 5
    c.drawString(30, y - 20, "**This is a computer generated statement and does not require a signature.")
    c.save()


def centred_style(path: Path, txns: list[Txn]):
    """Serial numbers, date vertically centred against the narration, 'Withdrawal (Dr.)' headers."""
    c = canvas.Canvas(str(path), pagesize=A4)
    W, H = A4

    def header(y):
        c.setFont("Helvetica-Bold", 7.5)
        c.drawString(28, y, "S No."); c.drawString(60, y, "Transaction Date"); c.drawString(140, y, "Transaction Remarks")
        c.drawRightString(410, y, "Withdrawal Amount (INR )"); c.drawRightString(500, y, "Deposit Amount (INR )"); c.drawRightString(570, y, "Balance (INR )")
        c.setFont("Helvetica", 7.5)
        return y - 20

    y = header(H - 60)
    for n, t in enumerate(txns, 1):
        h = 9 * len(t.lines)
        if y - h < 50:
            c.showPage(); y = header(H - 40)
        for i, ln in enumerate(t.lines):
            c.drawString(140, y - 9 * i, ln)
        ym = y - 9 * (len(t.lines) - 1) / 2
        c.drawString(28, ym, str(n)); c.drawString(60, ym, t.day.strftime("%d.%m.%Y"))
        c.drawRightString(410, ym, "0.00" if t.credit else inr(t.amount)); c.drawRightString(500, ym, inr(t.amount) if t.credit else "0.00")
        c.drawRightString(570, ym, inr(t.balance))
        y -= h + 9
    c.save()


def drcr_style(path: Path, txns: list[Txn], newest_first: bool = True):
    """One amount column with a Dr/Cr marker, newest first."""
    c = canvas.Canvas(str(path), pagesize=A4)
    W, H = A4

    def header(y):
        c.setFont("Courier-Bold", 7)
        c.drawString(30, y, "Tran Date"); c.drawString(95, y, "Particulars"); c.drawRightString(400, y, "Amount(INR)")
        c.drawString(415, y, "Dr/Cr"); c.drawRightString(540, y, "Balance(INR)")
        c.setFont("Courier", 7)
        return y - 15

    y = header(H - 60)
    for t in (reversed(txns) if newest_first else txns):
        if y - 9 * len(t.lines) < 50:
            c.showPage(); y = header(H - 40)
        c.drawString(30, y, t.day.strftime("%d-%b-%Y")); c.drawRightString(400, y, inr(t.amount))
        c.drawString(415, y, "CR" if t.credit else "DR"); c.drawRightString(540, y, inr(t.balance))
        for ln in t.lines:
            c.drawString(95, y, ln); y -= 9
        y -= 3
    c.save()


def us_sections(path: Path, txns: list[Txn]):
    """US layout: deposits and withdrawals in separate sections, no running balance, no year on rows."""
    c = canvas.Canvas(str(path), pagesize=letter)
    W, H = letter
    c.setFont("Helvetica", 9)
    c.drawString(40, H - 40, "Example National Bank"); c.drawString(40, H - 54, "Statement period January 1, 2025 through December 31, 2025")
    c.drawString(40, H - 68, "Beginning balance $50,000.00")
    y = H - 100
    for title, credit in (("Deposits and other credits", True), ("Withdrawals and other debits", False)):
        c.setFont("Helvetica-Bold", 10); c.drawString(40, y, title); y -= 16

        def header():
            c.setFont("Helvetica-Bold", 8); c.drawString(40, y, "Date"); c.drawString(100, y, "Description"); c.drawRightString(560, y, "Amount"); c.setFont("Helvetica", 8)
        header(); y -= 14
        for t in [t for t in txns if t.credit == credit]:
            if y < 60:
                c.showPage(); y = H - 50; header(); y -= 14
            c.drawString(40, y, t.day.strftime("%m/%d")); c.drawString(100, y, "".join(t.lines)); c.drawRightString(560, y, "$" + usd(t.amount)); y -= 12
        c.drawString(40, y, "Total " + title.lower()); c.drawRightString(560, y, "$" + usd(sum(t.amount for t in txns if t.credit == credit))); y -= 30
    c.save()


def plain_doc(path: Path):
    c = canvas.Canvas(str(path), pagesize=A4)
    H = A4[1]
    pages = [
        ["SERVICE AGREEMENT", "Agreement No: SA-2291", "Client: Larkfield Dairy", "Effective Date: 4 March 2025", "",
         "This agreement covers refrigeration maintenance at the Larkfield site."],
        ["Termination", "Either party may terminate this agreement with ninety days written notice.",
         "Fees already paid are not refundable after termination."],
        ["Fees", "The annual fee is 84,500 and is due on the first day of each contract year.", "Late payment attracts interest at 1.5% per month."],
    ]
    for p in pages:
        y = H - 60
        for ln in p:
            c.setFont("Helvetica", 11); c.drawString(50, y, ln); y -= 18
        c.showPage()
    c.save()


def scan_of(src: Path, dest: Path, dpi: int = 170):
    """Rasterise a PDF so that it has no text layer."""
    import pypdfium2 as pdfium
    from reportlab.lib.utils import ImageReader
    doc = pdfium.PdfDocument(str(src))
    w, h = doc[0].get_size()
    c = canvas.Canvas(str(dest), pagesize=(w, h))
    for p in doc:
        buf = io.BytesIO(); p.render(scale=dpi / 72).to_pil().convert("L").save(buf, "JPEG", quality=80); buf.seek(0)
        c.drawImage(ImageReader(buf), 0, 0, w, h); c.showPage()
    c.save()


def _enc(pw):
    if not pw:
        return None
    from reportlab.lib.pdfencrypt import StandardEncryption
    return StandardEncryption(pw, ownerPassword="owner-" + pw, canPrint=1, strength=128)


def odd_style(path: Path, txns: list[Txn], *, header=True, date_once=False, credit_first=False, day_end_balance=False,
              opening_row=False, centred_header=False, opening: int = 5_000_000):
    """Configurable layout for the less tidy statements."""
    c = canvas.Canvas(str(path), pagesize=A4)
    W, H = A4
    cx, dx = (400, 480) if credit_first else (480, 400)

    def head(y):
        if not header:
            return y
        c.setFont("Times-Bold", 9)
        c.drawString(40, y, "Date"); c.drawString(110, y, "Details")
        put = (lambda x, s: c.drawCentredString(x - 22, y, s)) if centred_header else (lambda x, s: c.drawRightString(x, y, s))
        put(cx, "Paid in"); put(dx, "Paid out"); put(560, "Balance")
        c.setFont("Times-Roman", 9)
        return y - 16

    c.setFont("Times-Roman", 9)
    y = head(H - 60)
    if opening_row:
        c.drawString(40, y, txns[0].day.strftime("%d %b %Y")); c.drawString(110, y, "BALANCE BROUGHT FORWARD"); c.drawRightString(560, y, usd(opening)); y -= 14
    last = None
    for i, t in enumerate(txns):
        if y - 11 * len(t.lines) < 50:
            c.showPage(); c.setFont("Times-Roman", 9); y = head(H - 50); last = None
        if not (date_once and t.day == last):
            c.drawString(40, y, t.day.strftime("%d %b %Y"))
        last = t.day
        c.drawRightString(cx if t.credit else dx, y, usd(t.amount))
        if not day_end_balance or i == len(txns) - 1 or txns[i + 1].day != t.day:
            c.drawRightString(560, y, usd(t.balance))
        for ln in t.lines:
            c.drawString(110, y, ln); y -= 11
        y -= 4
    c.save()


def word_wrapped(txns: list[Txn], width: int = 30) -> list[Txn]:
    import textwrap
    for t in txns:
        t.lines = textwrap.wrap("".join(t.lines).replace("/", " ").replace("-", " "), width)
    return txns


def two_column(path: Path):
    """Prose in two columns, with bookmarks."""
    c = canvas.Canvas(str(path), pagesize=A4)
    left = ["Bridge inspections happen twice", "a year. Each inspection covers", "the deck, the bearings and the", "expansion joints. Findings are",
            "logged on the same day and the", "log is kept for ten years by the", "county engineer in Marlow."]
    right = ["Painting contracts are awarded", "every fourth spring. The winning", "bidder must supply a zinc primer", "and two finishing coats. Work", "stops when humidity passes", "eighty five percent, because the", "primer will not cure."]
    for n in range(2):
        c.bookmarkPage(f"p{n}"); c.addOutlineEntry(["Inspections", "Painting"][n], f"p{n}", 0)
        c.setFont("Helvetica", 10)
        for x, col in ((50, left), (320, right)):
            for i, ln in enumerate(col):
                c.drawString(x, 760 - 13 * i, ln)
        c.showPage()
    c.save()


def long_report(path: Path, pages: int = 400):
    """A big document with single facts buried on known pages."""
    rnd = random.Random(7)
    vocab = "system process water pressure valve report quarterly review team schedule budget supplier material testing result standard section operator training record supply control panel site survey".split()
    needles = {137: "The backup generator must be serviced by Hollis Marine before the monsoon season begins.",
               288: "Employees who relocate receive a housing allowance of $1,850.00 per month for the first year."}
    c = canvas.Canvas(str(path), pagesize=A4)
    for n in range(1, pages + 1):
        c.setFont("Helvetica", 10); y = 790
        c.drawString(50, y, f"Operations Manual, part {n}"); y -= 26
        for para in range(5):
            for _ in range(6):
                c.drawString(50, y, " ".join(rnd.choice(vocab) for _ in range(12)).capitalize() + "."); y -= 13
            if para == 2 and n in needles:
                y -= 8; c.drawString(50, y, needles[n]); y -= 13
            y -= 12
        c.showPage()
    c.save()


def prose(path: Path, sections: list[tuple[str, str]], title: str = "", per_page: int = 3):
    """Ordinary headed paragraphs, wrapped like a word processor would."""
    import textwrap
    c = canvas.Canvas(str(path), pagesize=A4)
    y = 780
    if title:
        c.setFont("Helvetica-Bold", 16); c.drawString(56, y, title); y -= 34
    for i, (head, body) in enumerate(sections):
        if i and i % per_page == 0:
            c.showPage(); y = 780
        c.setFont("Helvetica-Bold", 11); c.drawString(56, y, head); y -= 17
        c.setFont("Helvetica", 10.5)
        for ln in textwrap.wrap(body, 92):
            c.drawString(56, y, ln); y -= 14
        y -= 16
    c.save()


def lease(path: Path):
    prose(path, [
        ("Parties", "This tenancy agreement is made on 12 May 2025 between Oakfield Homes (the Landlord) and Tara Bose (the Tenant) for Flat 4B, 18 Canal Road, Pune."),
        ("Rent", "The Tenant shall pay Rs. 32,000 on or before the fifth day of each calendar month by bank transfer. A sum of Rs. 500 per day is added when payment arrives after that date."),
        ("Deposit", "A refundable security deposit of Rs. 96,000 is held by the Landlord and returned within 21 days of vacating, less the cost of repairs beyond ordinary wear."),
        ("Animals", "Cats, dogs and other animals may not be kept in the flat without written consent from the Landlord."),
        ("Ending the tenancy", "Either side may end the tenancy by giving two months' notice in writing. If the Tenant leaves during the first six months, one month's rent is forfeited."),
        ("Upkeep", "The Landlord maintains the roof, plumbing and wiring. The Tenant replaces bulbs and clears blocked drains caused by misuse."),
        ("Visitors", "Overnight visitors may stay for up to ten nights in any month. Subletting any room is prohibited."),
    ], "Residential Lease")
