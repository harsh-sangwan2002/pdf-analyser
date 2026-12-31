import json

import pytest
from fastapi.testclient import TestClient

from app import config, db, worker
from tests import make_pdfs as mk


@pytest.fixture
def site(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "data")
    monkeypatch.setattr(config, "answers_by", lambda: None)
    monkeypatch.setattr(config, "BRAIN_PORT", 1)
    db._local.conn = None
    from app.main import app
    db.init()

    def client(email):
        c = TestClient(app)
        assert c.post("/api/register", json={"email": email, "password": "correct horse"}).status_code == 200
        return c
    yield client
    db._local.conn = None


def work():
    while job := worker.claim("t"):
        worker.process(job["doc_id"], job["user_id"], job["password"])


def put(c, path, name="s.pdf"):
    r = c.put("/api/documents", params={"name": name}, content=path.read_bytes())
    assert r.status_code == 201, r.text
    return r.json()["id"]


def ask(c, doc, q):
    r = c.post(f"/api/documents/{doc}/ask", json={"question": q})
    return [json.loads(l[6:]) for l in r.text.split("\n") if l.startswith("data: ")]


def test_statement_journey(site, tmp_path):
    t = mk.make_txns(80)
    mk.hdfc_style(tmp_path / "a.pdf", t)
    c = site("a@example.com")
    doc = put(c, tmp_path / "a.pdf")
    assert c.get(f"/api/documents/{doc}/transactions").status_code == 409
    work()
    d = c.get(f"/api/documents/{doc}").json()
    assert d["status"] == "ready" and d["kind"] == "statement" and d["meta"]["statement"]["count"] == 80
    ev = ask(c, doc, "credits from Ravi Kumar")
    want = sum(x.amount for x in t if x.credit and "RAVI KUMAR" in "".join(x.lines))
    assert ev[0]["answer"]["filters"] == {"who": ["Ravi Kumar"], "direction": "in"}
    s = c.get(f"/api/documents/{doc}/transactions", params={"who": "Ravi Kumar", "direction": "in"}).json()
    assert s["summary"]["sum_in"] == want == sum(r["amount"] for r in s["rows"])
    assert c.get(f"/api/documents/{doc}/transactions.csv").text.count("\n") == 81
    assert ask(c, doc, "account number")[0]["answer"]["headline"] == "50100012345678"
    assert len(c.get(f"/api/documents/{doc}").json()["history"]) == 2
    assert put(c, tmp_path / "a.pdf") == doc  # same file again is not processed twice
    r = c.get(f"/api/documents/{doc}/file", headers={"Range": "bytes=0-4"})
    assert r.status_code == 206 and r.content == b"%PDF-"


def test_users_cannot_reach_each_others_files(site, tmp_path):
    mk.plain_doc(tmp_path / "a.pdf")
    a, b = site("a@example.com"), site("b@example.com")
    doc = put(a, tmp_path / "a.pdf"); work()
    assert b.get("/api/documents").json() == []
    for m, u, kw in [("get", "", {}), ("get", "/file", {}), ("get", "/transactions", {}), ("get", "/transactions.csv", {}), ("get", "/people", {}), ("get", "/facts/field", {}),
                     ("post", "/ask", {"json": {"question": "x"}}), ("post", "/password", {"json": {"password": "x"}}), ("delete", "", {}), ("delete", "/history", {})]:
        assert getattr(b, m)(f"/api/documents/{doc}{u}", **kw).status_code == 404, (m, u)
    assert put(b, tmp_path / "a.pdf") != doc
    a.post("/api/logout")
    assert a.get(f"/api/documents/{doc}").status_code == 401


def test_password_flow(site, tmp_path):
    mk.hdfc_style(tmp_path / "a.pdf", mk.make_txns(20), encrypt="MEER1990")
    c = site("a@example.com")
    doc = put(c, tmp_path / "a.pdf"); work()
    assert c.get(f"/api/documents/{doc}").json()["status"] == "needs_password"
    c.post(f"/api/documents/{doc}/password", json={"password": "nope"}); work()
    d = c.get(f"/api/documents/{doc}").json()
    assert d["status"] == "needs_password" and "did not open" in d["error"]
    c.post(f"/api/documents/{doc}/password", json={"password": "MEER1990"}); work()
    assert c.get(f"/api/documents/{doc}").json()["meta"]["statement"]["count"] == 20
    assert db.conn().execute("SELECT count(*) FROM jobs").fetchone()[0] == 0  # the password is not kept


def test_bad_input(site, tmp_path, monkeypatch):
    c = site("a@example.com")
    assert c.put("/api/documents", params={"name": "x.pdf"}, content=b"hello").status_code == 415
    assert c.put("/api/documents", params={"name": "x.pdf"}, content=b"z" * 5000).status_code == 415
    (tmp_path / "bad.pdf").write_bytes(b"%PDF-1.4 junk")
    doc = put(c, tmp_path / "bad.pdf"); work()
    assert c.get(f"/api/documents/{doc}").json()["status"] == "failed"
    monkeypatch.setattr(config, "MAX_UPLOAD_MB", 0)
    assert c.put("/api/documents", params={"name": "x.pdf"}, content=b"%PDF-1.4").status_code == 413
    assert not list((config.DATA_DIR / "files").rglob("*.part"))
    assert c.post("/api/logout", headers={"Origin": "https://evil.example"}).status_code == 403


def test_login_limits(site):
    c = site("a@example.com")
    assert c.post("/api/register", json={"email": "A@example.com", "password": "another one"}).status_code == 409
    assert c.post("/api/login", json={"email": "a@example.com", "password": "correct horse"}).status_code == 200
    codes = [c.post("/api/login", json={"email": "a@example.com", "password": "wrong"}).status_code for _ in range(11)]
    assert codes == [401] * 10 + [429]


def test_general_document_questions(site, tmp_path):
    mk.plain_doc(tmp_path / "a.pdf")
    c = site("a@example.com")
    doc = put(c, tmp_path / "a.pdf"); work()
    assert ask(c, doc, "What is the agreement number?")[0]["answer"]["headline"] == "SA-2291"
    p = ask(c, doc, "how do I terminate?")[0]["answer"]
    assert p["kind"] == "passages" and p["passages"][0]["page"] == 2
    assert ask(c, doc, "quantum chromodynamics")[0]["answer"]["kind"] == "none"


def test_crashed_job_is_retried_then_failed(site, tmp_path):
    mk.plain_doc(tmp_path / "a.pdf")
    c = site("a@example.com")
    doc = put(c, tmp_path / "a.pdf")
    worker.claim("w1"); worker.release("w1")
    assert c.get(f"/api/documents/{doc}").json()["status"] == "queued"
    worker.claim("w1"); worker.release("w1")
    assert c.get(f"/api/documents/{doc}").json()["status"] == "failed"


def test_password_reset(site, monkeypatch):
    from app import auth, mail
    sent = []
    monkeypatch.setattr(mail, "send", lambda to, subject, text: sent.append((to, text)))
    c = site("meera@example.com")
    other = site("ravi@example.com")
    assert c.get("/api/me").json()["reset"] is False and c.post("/api/forgot", json={"email": "meera@example.com"}).status_code == 503
    monkeypatch.setattr(config, "can_mail", lambda: True)
    monkeypatch.setattr(config, "SITE_URL", "https://pdf.example")
    nobody = c.post("/api/forgot", json={"email": "nobody@example.com"})
    assert not sent
    known = c.post("/api/forgot", json={"email": " Meera@Example.com "}, headers={"host": "evil.example"})
    assert nobody.json() == known.json() and nobody.status_code == known.status_code == 200
    to, text = sent[0]
    link = next(w for w in text.split() if w.startswith("https://"))
    assert to == "meera@example.com" and link.startswith("https://pdf.example/reset#")
    token = link.split("#")[1]
    assert not db.conn().execute("SELECT 1 FROM resets WHERE token=?", (token,)).fetchone()  # only a digest is kept
    fresh = TestClient(c.app)
    set_pw = lambda t, p: fresh.post("/api/reset", json={"token": t, "password": p}).status_code
    assert set_pw("wrong", "brand new one") == 400 and set_pw(token, "short") == 422
    assert set_pw(token, "brand new one") == 200 and set_pw(token, "and once more") == 400  # one use
    assert fresh.get("/api/me").json()["email"] == "meera@example.com"
    assert c.get("/api/me").json()["email"] is None and other.get("/api/me").json()["email"] == "ravi@example.com"  # old sessions end, others' do not
    login = lambda p: TestClient(c.app).post("/api/login", json={"email": "meera@example.com", "password": p}).status_code
    assert login("correct horse") == 401 and login("brand new one") == 200
    c.post("/api/forgot", json={"email": "meera@example.com"})
    monkeypatch.setattr(auth.time, "time", lambda now=auth.time.time: now() + auth.RESET_S + 1)
    assert set_pw(sent[-1][1].split("#")[1].split()[0], "too late now") == 400


def test_reset_requests_are_limited(site, monkeypatch):
    from app import mail
    monkeypatch.setattr(config, "can_mail", lambda: True)
    monkeypatch.setattr(mail, "send", lambda *a: None)
    c = site("a@example.com")
    assert [c.post("/api/forgot", json={"email": "a@example.com"}).status_code for _ in range(4)] == [200, 200, 200, 429]
    monkeypatch.setattr(mail, "send", lambda *a: 1 / 0)
    c = site("b@example.com")
    assert c.post("/api/forgot", json={"email": "b@example.com"}).status_code == 502


def test_every_server_tags_a_pdf_the_same(site, tmp_path):
    import os
    mk.lease(tmp_path / "a.pdf")
    c = site("a@example.com")
    doc = put(c, tmp_path / "a.pdf")
    work()
    url = f"/api/documents/{doc}/file"
    first = c.get(url)
    os.utime(worker.file_path(1, doc), (1, 1))  # another server fetched its own copy at another time
    part = c.get(url, headers={"Range": "bytes=100-199", "If-Range": first.headers["etag"]})
    assert part.status_code == 206 and part.content == first.content[100:200]
    assert c.get(url, headers={"Range": "bytes=100-199", "If-Range": first.headers["last-modified"]}).status_code == 206
