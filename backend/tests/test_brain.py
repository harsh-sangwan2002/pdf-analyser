import json

import numpy as np
import pytest

from app import config, db, nlq, overview, prompts, query
from tests import make_pdfs as mk


def test_statement_sentences(store):
    t = mk.make_txns(120, seed=3)
    doc = store(lambda p: mk.hdfc_style(p, t))
    row = dict(db.conn().execute("SELECT * FROM documents").fetchone())
    s = json.loads(row["meta"])["statement"]
    say = lambda q: nlq.answer(nlq.parse(q, doc, s), doc, s)["text"]
    ravi = [x for x in t if x.credit and "RAVI KUMAR" in "".join(x.lines)]
    top = max(ravi, key=lambda x: x.amount)
    assert say("credits from ravi kumar") == (f"You received **{nlq.money(sum(x.amount for x in ravi), 'INR')}** from Ravi Kumar in {len(ravi)} payments. "
                                              f"The largest was {nlq.money(top.amount, 'INR')} on {top.day.day} {top.day:%b %Y}.")
    assert say("debits over 9 crore") == "There are no debits over ₹9,00,00,000.00."
    assert say("closing balance") == f"The closing balance is **{nlq.money(t[-1].balance, 'INR')}**."
    for q in ("Ravi Kumar", "who paid me the most", "largest debit", "top 3 credits", "average debit", "how many credits in january", "latest transaction to priya"):
        assert say(q).endswith(".") and "**" in say(q)
    o = overview.write(row, None)
    assert "Meera Nair" in o["about"] and nlq.money(sum(x.amount for x in t if x.credit), "INR") in o["about"]
    assert all(nlq.parse(q, doc, s).understood for q in o["questions"][:2])


def test_overview_parsing():
    o = overview.parse("**Title:** Flat lease\n**About:** A lease\nfor a flat.\nPoints:\n- Rent is 5\n* Pets no\nQuestions:\n1. How much is rent?\n- not a question")
    assert o == {"title": "Flat lease", "about": "A lease for a flat.", "points": ["Rent is 5", "Pets no"], "questions": ["How much is rent?"]}
    with pytest.raises(ValueError):
        overview.parse("I cannot do that")


def test_sources_come_only_from_real_quotes(store):
    doc = store(mk.plain_doc)
    shown = query.all_passages(doc)
    s = prompts.sources('"Either party may terminate this agreement with ninety days written notice."\n"The moon is made of cheese and butter."', shown)
    assert [x["page"] for x in s] == [2] and len(s[0]["bboxes"]) == 1
    assert prompts.sources("none", shown) == []
    near = prompts.nearest("Either party can terminate the agreement by giving ninety days of written notice.", shown)
    assert [x["page"] for x in near] == [2] and near[0]["bboxes"]
    assert prompts.nearest("Penguins mostly live around Antarctica and swim quickly.", shown) == [] == prompts.nearest("Anything at all about nothing", [])


def test_long_documents_are_sampled_to_budget(store):
    doc = store(mk.long_report)
    row = dict(db.conn().execute("SELECT * FROM documents").fetchone())
    meta = json.loads(row["meta"])
    text = prompts.overview_source(row, meta, 8000)
    assert len(text) < 9500 and "[Page 3" in text and "[Page 1]" in text
    system, user, hits = prompts.local_prompt(row, meta, None, [("who services the generator", "Hollis Marine")], "when?", None)
    assert len(user) < 7000 and any(h["page"] == 137 for h in hits)  # a bare follow-up is read with the question before it


@pytest.mark.skipif(not (config.MODELS_DIR / "embed" / "tokenizer.json").exists(), reason="search model not downloaded")
def test_search_by_meaning(store):
    from app.brain import Embedder
    doc = store(mk.lease)
    e = Embedder()
    rows = query.all_passages(doc)
    with db.write() as c:
        c.execute("INSERT INTO vectors(doc_id, ids, data, model) VALUES(?,?,?,?)", (doc, np.array([r["id"] for r in rows], np.int64).tobytes(), e([r["text"] for r in rows]).astype(np.float16).tobytes(), config.search_model()))
    query._vectors.clear()
    for q, word in (("Can I bring my puppy?", "animals"), ("Can I list it on Airbnb?", "Subletting"), ("who repairs a leaking tap", "plumbing")):
        v = e(["Represent this sentence for searching relevant passages: " + q])[0]
        assert any(word in h["text"] for h in query.ranked(doc, q, v, 4)), q
    query._vectors.clear()


def test_model_process_over_http():
    from fastapi.testclient import TestClient
    from app import brain

    class Fake:
        jobs = []
        def is_alive(self): return True
        def submit(self, job):
            self.jobs.append(job)
            for m in ({"text": "Quotes: none\nAns"}, {"text": "wer: Hello"}, {"end": "done"}):
                job.emit(m)
            return 2

    c = TestClient(brain.make_app(lambda texts: np.ones((len(texts), 384), np.float32), Fake()))
    assert np.frombuffer(c.post("/embed", json={"texts": ["a", "b"]}).content, np.float32).shape == (768,)
    lines = [json.loads(x) for x in c.post("/generate", json={"system": "s", "user": "u"}).text.splitlines()]
    assert lines[0] == {"ahead": 2} and lines[-1] == {"end": "done"} and Fake.jobs[0].cancelled


def test_figures_must_come_from_the_document():
    allowed = prompts.figures("The premium is Rs. 21,400. Cover is Rs. 8,00,000. Thirty days' grace. Starts 01/04/2025. If the bill is 1 lakh?")
    ok = lambda s: not prompts.invented(s, allowed)
    assert ok("You pay ₹21,400 within 30 days of 1 April 2025, for 800,000 (8 lakh) of cover, on a bill of 1,00,000. There are 3 conditions.")
    for wrong in ("You pay Rs. 98,000.", "It starts in March 2026.", "About 7% is yours.", "That is 9 lakh.", "Rs. 5 a day.", "It takes 3.5 days."):
        assert not ok(wrong), wrong
    text = "It costs Rs. 21,400. You then pay 98,000 more. Pay on time.\n- one"
    assert "".join(prompts.sentences(text)) == text
    assert prompts.supported(text, allowed) == "It costs Rs. 21,400. Pay on time.\n- one"


@pytest.mark.parametrize("replies, events, text, note", [
    (["Quotes: none\nAnswer: Rent is Rs. 32,000. That is 64,000 for two months.", "Quotes: none\nAnswer: Rent is Rs. 32,000 a month."],
     ["status", "reset", "status", "text", "done"], "Rent is Rs. 32,000 a month.", False),
    (["Quotes: none\nAnswer: It is 64,000.", "Quotes: none\nAnswer: Rent is Rs. 32,000 a month. So 64,000 in all."],
     ["status", "reset", "status", "text", "done"], "Rent is Rs. 32,000 a month.", True),
    (["Quotes: none\nAnswer: It is 64,000.", "Quotes: none\nAnswer: It is 64,000."], ["status", "reset", "status", "done"], "I can’t give you a reliable figure", False),
    (["Quotes: none\nAnswer: Yes. Pets need consent."], ["status", "text", "text", "done"], "Yes. Pets need consent.", False),
])
def test_invented_figures_never_reach_the_reader(store, monkeypatch, replies, events, text, note):
    import asyncio
    from app import ai
    doc = store(mk.lease)
    row = dict(db.conn().execute("SELECT * FROM documents").fetchone())
    left = list(replies)

    async def fake(system, user):
        assert len(left) == len(replies) or "64,000" in user  # told what was wrong
        for ch in left.pop(0):
            yield {"text": ch}
        yield {"end": "done"}

    async def no_vec(q): return None
    monkeypatch.setattr(ai, "_generate", fake)
    monkeypatch.setattr(ai, "embed", no_vec)

    async def run(): return [e async for e in ai.answer_local(row, json.loads(row["meta"]), None, [], "how much is it")]
    got = asyncio.run(run())
    shown = "".join(e["text"] for e in got[max([i for i, e in enumerate(got) if e["type"] == "reset"], default=0):] if e["type"] == "text")
    assert "64,000" not in shown and got[-1]["text"].startswith(text) and ("note" in got[-1]) == note
    assert [k for i, k in enumerate(e["type"] for e in got) if k in events][-1] == "done" and ("reset" in events) == any(e["type"] == "reset" for e in got)
