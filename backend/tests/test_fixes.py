"""Bugs that reached people, kept here so they stay fixed."""
import time

import pytest

from app import config, db, facts, nlq, overview, worker
from tests import make_pdfs as mk
from tests.test_api import ask, put, site, work  # noqa: F401


@pytest.fixture
def stmt(store):
    import json
    doc = store(lambda p: mk.hdfc_style(p, mk.make_txns(120)))
    return doc, json.loads(db.conn().execute("SELECT meta FROM documents WHERE id=?", (doc,)).fetchone()["meta"])["statement"]


@pytest.mark.parametrize("q,want", [
    ("transactions between 5 and 10 February", ("2025-02-05", "2025-02-10")),
    ("how much did I spend from 5 to 10 Feb", ("2025-02-05", "2025-02-10")),
    ("payments 5-10 February 2025", ("2025-02-05", "2025-02-10")),
    ("spending from Feb 5 to 10", ("2025-02-05", "2025-02-10")),
])
def test_day_ranges_that_share_a_month_are_dates_not_amounts(stmt, q, want):
    f = nlq.parse(q, *stmt).filters
    assert (f.date_from, f.date_to, f.min, f.max) == (*want, None, None)


def test_between_amounts_still_means_amounts(stmt):
    f = nlq.parse("transactions between 500 and 1000 in February", *stmt).filters
    assert (f.min, f.max, f.date_from) == (50_000, 100_000, "2025-02-01")


def test_names_keep_their_apostrophes():
    assert nlq.name("MCDONALD'S") == "Mcdonald's"
    assert nlq.name("BANK OF INDIA") == "Bank of India"


def test_starter_questions_match_the_direction_of_the_money(store):
    doc = store(lambda p: mk.hdfc_style(p, mk.make_txns(40)))
    with db.write() as c:
        c.execute("DELETE FROM transactions WHERE credit=1")
    import json
    r = dict(db.conn().execute("SELECT * FROM documents WHERE id=?", (doc,)).fetchone())
    qs = overview.statement(r, json.loads(r["meta"])["statement"])["questions"]
    assert not any("receive from" in q for q in qs) and any("did I pay " in q for q in qs)


def test_uploading_a_failed_file_again_leaves_nothing_behind(site, tmp_path):
    c = site("a@example.com")
    bad = tmp_path / "bad.pdf"
    bad.write_bytes(b"%PDF-1.4 broken" + b"x" * 2000)
    put(c, bad); work()
    put(c, bad)
    assert len(list((config.DATA_DIR / "files").rglob("*.pdf"))) == 1


def test_deleting_while_reading_leaves_nothing_behind(store):
    def make(p):
        mk.lease(p)
        with db.write() as c:
            c.execute("DELETE FROM documents")
    store(lambda p: mk.lease(p), "keep")
    path = worker.file_path(1, "gone")
    mk.lease(path)
    worker.process("gone", 1, None)  # its row no longer exists
    assert not path.exists()
