"""Drives the real Anthropic SDK against a fake server, so request shape, streaming and the tool loop are exercised."""
import asyncio
import json

import anthropic
import httpx2
import pytest

from app import ai, db, query
from tests import make_pdfs as mk


def sse(blocks, stop):
    ev = [("message_start", {"message": {"id": "msg_1", "type": "message", "role": "assistant", "model": "claude-opus-5-6", "content": [], "stop_reason": None,
                                         "stop_sequence": None, "usage": {"input_tokens": 1, "output_tokens": 1}}})]
    for i, b in enumerate(blocks):
        if b["type"] == "text":
            ev += [("content_block_start", {"index": i, "content_block": {"type": "text", "text": ""}}), ("content_block_delta", {"index": i, "delta": {"type": "text_delta", "text": b["text"]}})]
        else:
            ev += [("content_block_start", {"index": i, "content_block": {"type": "tool_use", "id": b["id"], "name": b["name"], "input": {}}}),
                   ("content_block_delta", {"index": i, "delta": {"type": "input_json_delta", "partial_json": json.dumps(b["input"])}})]
        ev.append(("content_block_stop", {"index": i}))
    ev += [("message_delta", {"delta": {"stop_reason": stop, "stop_sequence": None}, "usage": {"output_tokens": 5}}), ("message_stop", {})]
    return "".join(f"event: {n}\ndata: {json.dumps({'type': n, **d})}\n\n" for n, d in ev)


def run(monkeypatch, replies, doc, question, history=()):
    sent = []

    def handler(req):
        sent.append((req.headers, json.loads(req.content)))
        r = replies[len(sent) - 1]
        return r if isinstance(r, httpx2.Response) else httpx2.Response(200, headers={"content-type": "text/event-stream"}, text=r)

    monkeypatch.setattr(ai, "_client", anthropic.AsyncAnthropic(api_key="test", max_retries=0, http_client=anthropic.DefaultAsyncHttpxClient(transport=httpx2.MockTransport(handler))))
    monkeypatch.setattr(ai, "_slots", None)
    row = dict(db.conn().execute("SELECT * FROM documents WHERE id=?", (doc,)).fetchone())

    async def go():
        return [e async for e in ai.answer(row, json.loads(row["meta"]), list(history), question)]
    return asyncio.run(go()), sent


def test_tool_loop(store, monkeypatch):
    t = mk.make_txns(60)
    doc = store(lambda p: mk.hdfc_style(p, t))
    events, sent = run(monkeypatch, [
        sse([{"type": "tool_use", "id": "t1", "name": "query_transactions", "input": {"who": ["Ravi"], "direction": "in"}},
             {"type": "tool_use", "id": "t2", "name": "query_transactions", "input": {"date_from": "soon"}}], "tool_use"),
        sse([{"type": "text", "text": "Ravi sent you money [p. 1]."}], "end_turn")], doc, "Tell me about Ravi", [("earlier?", "yes")])
    assert events[-1] == {"type": "done", "text": "Ravi sent you money [p. 1]."}
    headers, body = sent[0]
    assert body["model"] == "claude-opus-5-6" and body["fallbacks"] == "default" and "server-side-fallback-2026-07-01" in headers["anthropic-beta"]
    assert "thinking" not in body and [m["role"] for m in body["messages"]] == ["user", "assistant", "user"]
    res = sent[1][1]["messages"][-1]["content"]
    want = sum(x.amount for x in t if x.credit and "RAVI" in "".join(x.lines))
    assert json.loads(res[0]["content"])["money_in"] == ai.money(want, "INR")
    assert res[1]["is_error"] is True
    assert sent[1][1]["messages"][:3] == body["messages"]  # history is append-only


def test_large_document_is_searched_not_sent(store, monkeypatch):
    doc = store(lambda p: mk.long_report(p, 300))
    events, sent = run(monkeypatch, [
        sse([{"type": "tool_use", "id": "t1", "name": "search_document", "input": {"query": "backup generator serviced"}}], "tool_use"),
        sse([{"type": "text", "text": "Hollis Marine [p. 137]"}], "end_turn")], doc, "Who services the generator?")
    assert len(json.dumps(sent[0][1])) < 40_000
    assert "[p. 137]" in sent[1][1]["messages"][-1]["content"][0]["content"]
    assert events[-1]["type"] == "done"


@pytest.mark.parametrize("status,words", [(401, "credentials"), (429, "busy"), (500, "could not answer")])
def test_api_errors_become_messages(store, monkeypatch, status, words):
    doc = store(mk.plain_doc)
    err = httpx2.Response(status, json={"type": "error", "error": {"type": "x", "message": "m"}})
    events, _ = run(monkeypatch, [err], doc, "why?")
    assert events == [{"type": "error", "message": events[0]["message"]}] and words in events[0]["message"]


def test_refusal(store, monkeypatch):
    doc = store(mk.plain_doc)
    events, _ = run(monkeypatch, [sse([], "refusal")], doc, "x")
    assert events[0]["type"] == "error"


def test_tools_cannot_leave_the_document(store):
    store(mk.plain_doc, "d1"); store(mk.two_column, "d2")
    assert "agreement" not in ai.run_tool("search_document", {"query": "agreement OR doc_id:d1"}, "d2", None).lower()
    with pytest.raises(ValueError):
        ai.run_tool("query_transactions", {}, "d2", None)


def test_only_dependent_questions_bring_the_last_one_along():
    from app import prompts
    for q in ("Why?", "What about a cat?", "When is that due?", "and in March?", "How much is it?", "Is that allowed?"):
        assert prompts.leans_back(q), q
    for q in ("Can I keep a dog?", "Who pays for repairs?", "What is the monthly rent?", "Can I list it on Airbnb?", "Who is the landlord?"):
        assert not prompts.leans_back(q), q


def test_model_messages_survive_odd_line_separators():
    from app.brain import lines
    events = [{"content": "a\u2028b\u0085c\x0bd"}, {"content": "₹5"}]
    raw = b"".join(b"data: " + json.dumps(e, ensure_ascii=False).encode() + b"\n\n" for e in events)
    for size in (1, 7, 1000):
        got = [json.loads(l[6:]) for l in lines(raw[i:i + size] for i in range(0, len(raw), size)) if l.startswith(b"data: ")]
        assert got == events
