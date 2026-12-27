import json

import pytest

from app import db, facts, query
from tests import make_pdfs as mk


def meta(doc): return json.loads(db.conn().execute("SELECT meta FROM documents WHERE id=?", (doc,)).fetchone()["meta"])


def test_passages_and_lookup(store):
    doc = store(mk.plain_doc)
    r = query.search_text(doc, "How do I terminate the agreement?")
    assert r[0]["page"] == 2 and "ninety days" in r[0]["text"]
    assert "ninety days" in query.search_text(doc, "termination notice")[0]["text"]
    assert facts.lookup("What is the agreement number?", doc)["headline"] == "SA-2291"
    assert facts.lookup("effective date", doc)["headline"] == "4 March 2025"
    assert facts.lookup("who is the client", doc)["headline"] == "Larkfield Dairy"
    assert facts.lookup("why was the agreement signed", doc) is None
    assert [i["value"] for i in facts.lookup("list all dates", doc)["items"]] == ["4 March 2025"]


def test_columns_are_read_in_order(store):
    doc = store(mk.two_column)
    text = query.page_texts(doc, 1, 1)[0][1].replace("\n", " ")
    assert "Each inspection covers the deck, the bearings and the expansion joints." in text
    assert "ten years" in query.search_text(doc, "how long is the inspection log kept")[0]["text"]
    assert [o["title"] for o in meta(doc)["outline"]] == ["Inspections", "Painting"]


def test_large_document(store):
    doc = store(mk.long_report)
    assert query.search_text(doc, "who services the backup generator?")[0]["page"] == 137
    hit = query.search_text(doc, "what housing allowance do relocated employees get")[0]
    assert hit["page"] == 288 and "$1,850.00" in hit["best"]
    assert [(i["value"], i["page"]) for i in facts.lookup("show all amounts", doc)["items"]] == [("$1,850.00", 288)]


def test_delete_removes_search_index(store):
    doc = store(mk.plain_doc)
    with db.write() as c:
        c.execute("DELETE FROM documents WHERE id=?", (doc,))
    c = db.conn()
    for t in ("pages", "passages", "facts"):
        assert c.execute(f"SELECT count(*) FROM {t}").fetchone()[0] == 0
    c.execute("INSERT INTO passages_fts(passages_fts) VALUES('integrity-check')")


@pytest.mark.parametrize("kind,text,want", [
    ("email", "write to a.b@x.co.in, or c@d.org.", ["a.b@x.co.in", "c@d.org"]),
    ("date", "due 4 March 2025, March 5, 2025, 2025-01-02 and 03/04/2025", ["4 March 2025", "March 5, 2025", "2025-01-02", "03/04/2025"]),
    ("amount", "Rs. 1,20,000 or $5.5 million, room 1204", ["Rs. 1,20,000", "$5.5 million"]),
    ("phone", "call +91 98765 43210 or 9876543210", ["+91 98765 43210", "9876543210"]),
    ("percent", "1.5% or 20 percent", ["1.5%", "20 percent"]),
])
def test_patterns(kind, text, want):
    assert [m.group().strip() for m in facts.PATTERNS[kind].finditer(text)] == want
