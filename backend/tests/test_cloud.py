"""The same journeys against a real libSQL server, as online. Start one and set TEST_TURSO_URL:  sqld --http-listen-addr 127.0.0.1:8799"""
import json
import os
import sqlite3

import pytest

from app import cloud, config, db, query, worker
from tests import make_pdfs as mk
from tests.test_api import ask, put, site  # noqa: F401

URL = os.environ.get("TEST_TURSO_URL", "")
pytestmark = pytest.mark.skipif(not URL, reason="needs TEST_TURSO_URL")


@pytest.fixture
def online(monkeypatch, site):  # noqa: F811
    monkeypatch.setattr(config, "DB_URL", URL)
    monkeypatch.setattr(config, "CLOUD", True)
    db._local.conn = None
    db.init()
    with db.write() as c:
        for t in ("rates", "sessions", "users"):
            c.execute(f"DELETE FROM {t}")
    yield site
    db._local.conn = None


def test_whole_journey(online, tmp_path):
    c = online("cloud@example.com")
    c.base_url = "https://testserver"  # the cookie is for HTTPS only
    c.post("/api/login", json={"email": "cloud@example.com", "password": "correct horse"})
    t = mk.make_txns(700)
    mk.hdfc_style(tmp_path / "a.pdf", t)
    mk.lease(tmp_path / "b.pdf")
    for path in (tmp_path / "a.pdf", tmp_path / "b.pdf"):
        d = put(c, path)
        me = "w"
        assert cloud._claim(d, me) and cloud._claim(d, "other") is None  # one server at a time
        worker.once(d)
        r = c.get("/api/documents/" + d).json()
        assert r["status"] == "ready", r
        if r["kind"] == "statement":
            assert r["meta"]["statement"]["count"] == 700
            s = query.summary(d, query.Filters())
            assert s["sum_out"] == sum(x.amount for x in t if not x.credit)
            assert ask(c, d, "how much did I spend in total")[-1]["answer"]["kind"] == "transactions"
        else:
            assert ask(c, d, "rent deposit")[-1]["answer"]["passages"]
        assert c.delete("/api/documents/" + d).json()["ok"]
    for t in ("pages", "passages", "facts", "transactions", "jobs"):
        assert db.conn().execute(f"SELECT count(*) FROM {t}").fetchone()[0] == 0, t


def test_transactions_roll_back(online):
    with pytest.raises(ZeroDivisionError):
        with db.write() as c:
            c.execute("INSERT INTO users(email,pw,created) VALUES('x@y.z','',0)")
            1 / 0
    assert not db.conn().execute("SELECT 1 FROM users WHERE email='x@y.z'").fetchone()
    with pytest.raises(sqlite3.IntegrityError):
        with db.write() as c:
            c.executemany("INSERT INTO pages VALUES(?,?,?)", [("nope", 1, "t")])


def test_values_survive(online):
    r = db.conn().execute("SELECT ? a, ? b, ? c, ? d, ? e", (b"\x00\xff", 2**53 + 1, 1.5, None, "₹ “x”")).fetchone()
    assert tuple(r) == (b"\x00\xff", 2**53 + 1, 1.5, None, "₹ “x”") and dict(r)["b"] == 2**53 + 1


def test_a_stalled_job_is_taken_over(online, tmp_path):
    c = online("s@example.com")
    c.base_url = "https://testserver"
    c.post("/api/login", json={"email": "s@example.com", "password": "correct horse"})
    mk.lease(tmp_path / "b.pdf")
    d = put(c, tmp_path / "b.pdf")
    assert cloud._claim(d, "one")
    with db.write() as w:
        w.execute("UPDATE jobs SET beat=beat-60 WHERE doc_id=?", (d,))
    assert cloud._claim(d, "two")
