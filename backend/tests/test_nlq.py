import json

import pytest

from app import db, nlq, query
from app.query import Filters
from tests import make_pdfs as mk


@pytest.fixture
def stmt(store):
    t = mk.make_txns(200, seed=3)
    doc = store(lambda p: mk.hdfc_style(p, t))
    meta = json.loads(db.conn().execute("SELECT meta FROM documents WHERE id=?", (doc,)).fetchone()["meta"])["statement"]
    return doc, meta, t


def has(t, name): return name in "".join(t.lines)


@pytest.mark.parametrize("q,want", [
    ("credits from Ravi Kumar", dict(who=["Ravi Kumar"], direction="in")),
    ("Show me all credit transactions from ravi", dict(who=["ravi"], direction="in")),
    ("debit transactions to Priya Sharma in March", dict(who=["Priya Sharma"], direction="out", date_from="2025-03-01", date_to="2025-03-31")),
    ("transactions with Anil Mehta", dict(who=["Anil Mehta"])),
    ("how much did Ravi pay me", dict(who=["Ravi"], direction="in")),
    ("how much did I pay Ravi?", dict(who=["Ravi"], direction="out")),
    ("How much have I sent to Sunita since 1 April 2025", dict(who=["Sunita"], direction="out", date_from="2025-04-01")),
    ("payments to amazon over 5k", dict(who=["amazon"], direction="out", min=500_001)),
    ("debits above Rs. 10,000 in february 2025", dict(direction="out", min=1_000_001, date_from="2025-02-01", date_to="2025-02-28")),
    ("credits between 1000 and 5000", dict(direction="in", min=100_000, max=500_000)),
    ("transactions between 5 march and 10 april", dict(date_from="2025-03-05", date_to="2025-04-10")),
    ("transactions on 05/03/2025", dict(date_from="2025-03-05", date_to="2025-03-05")),
    ("money received from Ravi and Priya", dict(who=["Ravi", "Priya"], direction="in")),
    ("credits over 2 lakh", dict(direction="in", min=20_000_001)),
    ("withdrawals", dict(direction="out")),
    ("Ravi Kumar", dict(who=["Ravi Kumar"])),
    ("credit or debit transactions from Fatima", dict(who=["Fatima"])),
    ("credits over 2K", dict(direction="in", min=200_001)),
    ("credits over 99999999999999999999999", dict(direction="in", min=10**15 + 1)),
    ("payment of 500 to john", dict(who=["john"], direction="out", min=50_000, max=50_000)),
])
def test_understands(stmt, q, want):
    p = nlq.parse(q, stmt[0], stmt[1])
    assert p.understood, p
    assert p.filters == Filters(**want)


@pytest.mark.parametrize("q", [
    "why did my balance drop so much", "credits from Ravi excluding rent", "compare march and april spending habits",
    "is there anything suspicious here", "summarise this statement", "how much did I pay Ravi per month",
])
def test_does_not_guess(stmt, q):
    assert not nlq.parse(q, stmt[0], stmt[1]).understood


def test_totals_match_ground_truth(stmt):
    doc, meta, t = stmt
    for name in mk.PEOPLE:
        for credit, q in ((True, f"how much did {name.title()} send me"), (False, f"total debits to {name.title()}")):
            want = sum(x.amount for x in t if has(x, name) and x.credit == credit)
            n = sum(1 for x in t if has(x, name) and x.credit == credit)
            p = nlq.parse(q, doc, meta)
            s = query.summary(doc, p.filters)
            assert (s["n"], s["sum_in"] + s["sum_out"]) == (n, want)
            if n:
                assert nlq.answer(p, doc, meta)["headline"].startswith(nlq.money(want, "INR"))


def test_name_split_by_line_wrap_is_found(store):
    t = mk.make_txns(60, seed=5, wrap=26)  # breaks land inside names
    doc = store(lambda p: mk.hdfc_style(p, t))
    for name in mk.PEOPLE:
        assert query.summary(doc, Filters(who=[name]))["n"] == sum(has(x, name) for x in t)


def test_word_boundaries(stmt):
    doc, _, t = stmt
    assert any(has(x, "VANILLA") for x in t)
    assert query.summary(doc, Filters(who=["anil"]))["n"] == sum(has(x, "ANIL MEHTA") for x in t)


def test_misspelling_is_suggested(stmt):
    p = nlq.parse("credits from Ravi Kumarr", stmt[0], stmt[1])
    assert not p.understood and p.suggestions[0] == "RAVI KUMAR"


def test_other_intents(stmt):
    doc, meta, t = stmt
    ask = lambda q: nlq.answer(nlq.parse(q, doc, meta), doc, meta)
    assert ask("closing balance")["headline"] == nlq.money(t[-1].balance, "INR")
    big = max((x for x in t if not x.credit), key=lambda x: x.amount)
    assert ask("largest debit")["headline"] == nlq.money(big.amount, "INR") + " paid out"
    assert ask("how many credits")["headline"] == f"{sum(x.credit for x in t)} credits"
    day = t[100].day
    last = [x for x in t if x.day <= day][-1]
    assert ask(f"balance on {day:%d %B %Y}")["headline"] == nlq.money(last.balance, "INR")
    tot = {}
    for x in t:
        for n in mk.PEOPLE:
            if x.credit and has(x, n):
                tot[n] = tot.get(n, 0) + x.amount
    best = max(tot, key=tot.get)
    assert ask("who paid me the most")["headline"] == f"{best.title()}: {nlq.money(tot[best], 'INR')}"


def test_money_format():
    assert nlq.money(123456789, "INR") == "₹12,34,567.89"
    assert nlq.money(-123456789, "USD") == "-$1,234,567.89"
    assert nlq.money(5, "") == "0.05"




def test_income_against_spending(store):
    t = mk.make_txns(120, seed=3)
    doc = store(lambda p: mk.hdfc_style(p, t))
    s = json.loads(db.conn().execute("SELECT meta FROM documents").fetchone()["meta"])["statement"]
    i, o = sum(x.amount for x in t if x.credit), sum(x.amount for x in t if not x.credit)
    say = lambda q: nlq.answer(nlq.parse(q, doc, s), doc, s)["text"]
    more_out = o > i
    for q in ("am I spending more than I earn?", "did i spend more than i made", "Am I in the red?"):
        assert nlq.parse(q, doc, s).understood and say(q).startswith("Yes. " if more_out else "No. "), q
        assert nlq.money(abs(o - i), "INR") in say(q) and nlq.money(i, "INR") in say(q) and nlq.money(o, "INR") in say(q)
    for q in ("do i earn more than i spend", "am i saving money"):
        assert say(q).startswith("No. " if more_out else "Yes. "), q
    assert not say("income vs expenses").startswith(("Yes", "No"))
    feb = [x for x in t if x.day.month == 2]
    assert nlq.money(sum(x.amount for x in feb if x.credit), "INR") in say("did I spend more than I earned in February")
    assert not nlq.parse("am I spending more than I earn on restaurants", doc, s).understood
    assert nlq.parse("credits more than 5000", doc, s).intent != "net"
