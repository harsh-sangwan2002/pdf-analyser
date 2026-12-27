import pytest

from app import pdftext, statement
from tests import make_pdfs as mk


def parse(path, password=None):
    pages, _ = pdftext.extract_pages(pdftext.open_pdf(path, password), 60)
    return statement.parse_statement(pages)


def squash(s):
    return "".join(s.split())


def check(st, txns, newest_first=False, balances=True):
    assert st is not None
    want = txns[::-1] if newest_first else txns
    assert len(st.rows) == len(want)
    for got, t in zip(st.rows, want):
        assert (got.day, got.amount, got.credit) == (t.day, t.amount, t.credit), got
        assert squash(got.desc) == squash("".join(t.lines))
        if balances:
            assert got.balance == t.balance
    if balances:
        assert all(r.verified for r in st.rows if r.verified is not None)
        assert sum(r.verified is None for r in st.rows) <= 1


@pytest.mark.parametrize("seed", range(6))
@pytest.mark.parametrize("wrap", [24, 30, 34])
def test_hdfc_style(tmp_path, seed, wrap):
    t = mk.make_txns(150, seed, wrap=wrap)
    mk.hdfc_style(tmp_path / "a.pdf", t)
    st = parse(tmp_path / "a.pdf")
    check(st, t)
    assert st.currency == "INR"
    assert st.opening == 5_000_000 and st.closing == t[-1].balance


@pytest.mark.parametrize("seed", range(6))
def test_two_line_dates_and_header(tmp_path, seed):
    t = mk.make_txns(150, seed)
    mk.sbi_style(tmp_path / "a.pdf", t)
    st = parse(tmp_path / "a.pdf")
    check(st, t)
    assert all(r.verified for r in st.rows)  # opening balance is printed, so even row 1 is checkable


@pytest.mark.parametrize("seed", range(6))
@pytest.mark.parametrize("wrap", [20, 30, 48])
def test_centred_rows(tmp_path, seed, wrap):
    t = mk.make_txns(150, seed, wrap=wrap)
    mk.centred_style(tmp_path / "a.pdf", t)
    check(parse(tmp_path / "a.pdf"), t)


@pytest.mark.parametrize("seed", range(6))
@pytest.mark.parametrize("newest", [True, False])
def test_single_amount_with_drcr(tmp_path, seed, newest):
    t = mk.make_txns(150, seed)
    mk.drcr_style(tmp_path / "a.pdf", t, newest)
    st = parse(tmp_path / "a.pdf")
    check(st, t, newest)
    assert st.newest_first == newest


@pytest.mark.parametrize("seed", range(4))
def test_us_sections_without_balance(tmp_path, seed):
    t = mk.make_txns(120, seed)
    mk.us_sections(tmp_path / "a.pdf", t)
    st = parse(tmp_path / "a.pdf")
    check(st, [x for x in t if x.credit] + [x for x in t if not x.credit], balances=False)
    assert st.currency == "USD" and st.closing == t[-1].balance


def test_password_protected(tmp_path):
    t = mk.make_txns(30)
    mk.hdfc_style(tmp_path / "a.pdf", t, encrypt="MEER1990")
    with pytest.raises(pdftext.NeedsPassword):
        pdftext.open_pdf(tmp_path / "a.pdf")
    with pytest.raises(pdftext.NeedsPassword):
        pdftext.open_pdf(tmp_path / "a.pdf", "wrong")
    check(parse(tmp_path / "a.pdf", "MEER1990"), t)
    pdftext.save_unlocked(pdftext.open_pdf(tmp_path / "a.pdf", "MEER1990"), tmp_path / "b.pdf")
    check(parse(tmp_path / "b.pdf"), t)


def test_tampered_row_is_flagged(tmp_path):
    t = mk.make_txns(40)
    t[20].amount += 100
    mk.hdfc_style(tmp_path / "a.pdf", t)
    st = parse(tmp_path / "a.pdf")
    assert [i for i, r in enumerate(st.rows) if r.verified is False] == [20]


def test_ordinary_document_is_not_a_statement(tmp_path):
    mk.plain_doc(tmp_path / "a.pdf")
    assert parse(tmp_path / "a.pdf") is None


def test_scanned_statement(tmp_path):
    t = mk.make_txns(12)
    mk.hdfc_style(tmp_path / "a.pdf", t)
    mk.scan_of(tmp_path / "a.pdf", tmp_path / "b.pdf")
    st = parse(tmp_path / "b.pdf")
    assert [(r.day, r.amount, r.credit) for r in st.rows] == [(x.day, x.amount, x.credit) for x in t]


@pytest.mark.parametrize("desc,name", [
    ("UPI/DR/412345678901/RAVI KUMAR/HDFC/ravi@okhdfc/Payment", "RAVI KUMAR"),
    ("NEFT CR-HDFC0001234-PRIYA SHARMA-N123456789", "PRIYA SHARMA"),
    ("IMPS-412345678901-ANIL MEHTA-ICIC-XXXXXX4521-RENT", "ANIL MEHTA"),
    ("BY TRANSFER-NEFT*SBIN0001234*N12345*SUNITA DEVI--", "SUNITA DEVI"),
    ("Zelle payment from John Smith Conf# 8f2k1", "JOHN SMITH"),
    ("UPI-412345678901-9876543210@ybl", ""),
    ("ATM WDL 1234 MG ROAD", "ATM / CASH"),
])
def test_counterparty(desc, name):
    assert statement.counterparty(desc) == name


@pytest.mark.parametrize("seed", range(3))
@pytest.mark.parametrize("opts", [
    dict(credit_first=True), dict(centred_header=True), dict(date_once=True), dict(date_once=True, day_end_balance=True),
    dict(opening_row=True), dict(header=False), dict(opening_row=True, date_once=True, centred_header=True, credit_first=True),
], ids=lambda o: "+".join(o))
def test_odd_layouts(tmp_path, seed, opts):
    t = mk.word_wrapped(mk.make_txns(140, seed))
    mk.odd_style(tmp_path / "a.pdf", t, **opts)
    st = parse(tmp_path / "a.pdf")
    got = [(r.day, r.amount, r.credit, squash(r.desc)) for r in st.rows]
    want = [(x.day, x.amount, x.credit, squash("".join(x.lines))) for x in t]
    assert got == want
    assert not any(r.verified is False for r in st.rows)
