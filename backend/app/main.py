"""HTTP API and static site."""
from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import re
import time
import uuid
from contextlib import asynccontextmanager
from email.utils import formatdate
from urllib.parse import urlsplit

from fastapi import Depends, FastAPI, HTTPException, Path, Query, Request, Response
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool
from starlette.middleware.gzip import GZipMiddleware

from . import ai, auth, cloud, config, db, facts, nlq, query, storage
from .query import Filters


@asynccontextmanager
async def lifespan(_app):
    db.init()
    yield


app = FastAPI(title="PDF Analyser", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

HEADERS = {
    "X-Content-Type-Options": "nosniff", "Referrer-Policy": "same-origin", "X-Frame-Options": "DENY",
    "Permissions-Policy": "microphone=(self), camera=(), geolocation=()",
    "Content-Security-Policy": "default-src 'self'; script-src 'self' 'wasm-unsafe-eval'; style-src 'self' 'unsafe-inline'; font-src 'self' data: blob:; "
                               "img-src 'self' data: blob:; worker-src 'self' blob:; connect-src 'self' blob:" + (" https://vercel.com https://*.blob.vercel-storage.com" if config.BLOB_TOKEN else "") + "; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'",
}


class Edge:
    """Security headers, a same-origin check on writes, and gzip for everything except PDFs."""

    def __init__(self, inner):
        self.plain, self.zipped = inner, GZipMiddleware(inner, minimum_size=1000, compresslevel=5)

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.plain(scope, receive, send)
        req = Request(scope)
        origin = req.headers.get("origin")
        host = (config.CLOUD and req.headers.get("x-forwarded-host")) or req.headers.get("host")
        if req.method not in ("GET", "HEAD", "OPTIONS") and origin and urlsplit(origin).netloc != host:
            return await JSONResponse({"detail": "Cross-site request refused."}, 403)(scope, receive, send)

        async def send_with_headers(msg):
            if msg["type"] == "http.response.start":
                msg["headers"] = [*msg["headers"], *((k.lower().encode(), v.encode()) for k, v in HEADERS.items())]
            await send(msg)

        await (self.plain if scope["path"].endswith("/file") else self.zipped)(scope, receive, send_with_headers)


app.add_middleware(Edge)
User = Depends(auth.current_user)


# ------------------------------------------------------------ accounts

class Credentials(BaseModel):
    email: str = Field(max_length=300)
    password: str = Field(max_length=300)


@app.get("/api/me")
def me(req: Request):
    try:
        user = auth.current_user(req)["email"]
    except HTTPException:
        user = None
    return {"email": user, "ai": config.answers_by(), "signups": config.SIGNUPS_OPEN, "reset": config.can_mail(), "max_mb": config.MAX_UPLOAD_MB,
            "cloud": config.CLOUD, "engine": config.engine() if config.answers_by() == "local" else None}


@app.post("/api/register")
def register(body: Credentials, req: Request, resp: Response):
    if not config.SIGNUPS_OPEN:
        raise HTTPException(403, "New accounts are closed on this site.")
    if config.CLOUD and not db.hit_rate("join:" + auth.address(req), 8, 3600):
        raise HTTPException(429, "Several accounts were just created from this connection. Try again in an hour.")
    auth.start_session(resp, auth.register(body.email, body.password))
    return {"ok": True}


@app.post("/api/login")
def login(body: Credentials, req: Request, resp: Response):
    auth.start_session(resp, auth.login(body.email, body.password, auth.address(req)))
    return {"ok": True}


class Forgot(BaseModel):
    email: str = Field(max_length=300)


class Reset(BaseModel):
    token: str = Field(max_length=100)
    password: str = Field(max_length=300)


@app.post("/api/forgot")
def forgot(body: Forgot, req: Request):
    if not config.can_mail():
        raise HTTPException(503, "This site cannot send email yet, so passwords cannot be reset.")
    auth.forgot(body.email, auth.address(req))
    return {"ok": True}


@app.post("/api/reset")
def reset(body: Reset, resp: Response):
    auth.start_session(resp, auth.reset(body.token, body.password))
    return {"ok": True}


@app.post("/api/logout")
def logout(req: Request, resp: Response):
    auth.end_session(req, resp)
    return {"ok": True}


# ------------------------------------------------------------ documents

def _public(r) -> dict:
    d = {k: r[k] for k in ("id", "name", "size", "status", "error", "kind", "pages", "done_pages", "created")}
    d["meta"] = json.loads(r["meta"]) if r["meta"] else None
    o = json.loads(r["overview"]) if r["overview"] else None
    d["overview"] = {} if o and not o.get("about") else o  # null: still reading; empty: none available
    return d


def own(doc_id: str, user: dict = User) -> dict:
    r = db.conn().execute("SELECT * FROM documents WHERE id=? AND user_id=?", (doc_id, user["id"])).fetchone()
    if not r:
        raise HTTPException(404, "Document not found.")
    return dict(r)


def ready(doc: dict = Depends(own)) -> dict:
    if doc["status"] != "ready":
        raise HTTPException(409, "This document is not ready yet.")
    return doc


@app.get("/api/documents")
def list_documents(user: dict = User):
    rows = db.conn().execute("SELECT * FROM documents WHERE user_id=? ORDER BY created DESC", (user["id"],)).fetchall()
    out = [_public(r) for r in rows]
    for d in out:
        if d["meta"]:
            d["meta"].pop("outline", None)
    return out


def room(user_id: int) -> None:
    """Refuse early if this person has no space for another document."""
    c = db.conn()
    n, q = c.execute("SELECT count(*), coalesce(sum(status IN ('queued','processing')),0) FROM documents WHERE user_id=?", (user_id,)).fetchone()
    if n >= config.MAX_DOCS_PER_USER:
        raise HTTPException(409, f"You have {n} documents, which is the limit. Delete some first.")
    if q >= config.MAX_QUEUED_PER_USER:
        raise HTTPException(429, "Several of your files are still being read. Wait for those to finish.")


def add(user_id: int, doc_id: str, name: str, size: int, sha: str, keep) -> dict:
    """Queue an uploaded file. The same file twice is one document; a file that failed before gets a fresh start."""
    with db.write() as c:
        old = c.execute("SELECT * FROM documents WHERE user_id=? AND sha=?", (user_id, sha)).fetchone()
        if old and old["status"] != "failed":
            return old
        if old:
            c.execute("DELETE FROM documents WHERE id=?", (old["id"],))
        keep()
        c.execute("INSERT INTO documents(id,user_id,name,size,sha,status,created) VALUES(?,?,?,?,?,'queued',?)",
                  (doc_id, user_id, name.replace("\\", "/").split("/")[-1] or "Document.pdf", size, sha, time.time()))
        c.execute("INSERT INTO jobs(doc_id) VALUES(?)", (doc_id,))
        new = c.execute("SELECT * FROM documents WHERE id=?", (doc_id,)).fetchone()
    if old:
        storage.delete(user_id, old["id"])
    return new


@app.put("/api/documents", status_code=201)
async def upload(req: Request, name: str = Query(min_length=1, max_length=300), user: dict = User):
    """The body is the raw PDF, streamed straight to disk so large files never sit in memory."""
    limit = config.MAX_UPLOAD_MB * 1024 * 1024
    too_big = HTTPException(413, f"This file is larger than {config.MAX_UPLOAD_MB} MB.")
    if int(req.headers.get("content-length") or 0) > limit:
        raise too_big

    await run_in_threadpool(room, user["id"])
    doc_id = uuid.uuid4().hex
    path = storage.path(user["id"], doc_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_suffix(".part")
    sha, size, buf = hashlib.sha256(), 0, bytearray()

    def flush(f, data):
        sha.update(data)
        f.write(data)

    try:
        with open(part, "wb") as f:
            async for chunk in req.stream():
                if size < 1024 and b"%PDF-" not in (bytes(buf) + chunk)[:1024] and size + len(chunk) >= 1024:
                    raise HTTPException(415, "This is not a PDF file.")
                size += len(chunk)
                if size > limit:
                    raise too_big
                buf += chunk
                if len(buf) >= 1 << 20:
                    data, buf = bytes(buf), bytearray()
                    await run_in_threadpool(flush, f, data)
            if size < 1024 and b"%PDF-" not in buf:
                raise HTTPException(415, "This is not a PDF file.")
            await run_in_threadpool(flush, f, bytes(buf))

        keep = lambda: os.replace(part, path)
        return _public(await run_in_threadpool(add, user["id"], doc_id, name, size, sha.hexdigest(), keep))
    finally:
        part.unlink(missing_ok=True)


class NewFile(BaseModel):
    size: int = Field(gt=0)


@app.post("/api/uploads")
def start_upload(body: NewFile, user: dict = User):
    """Online: an address the browser can send one file to directly."""
    if not config.BLOB_TOKEN:
        raise HTTPException(404, "Not found.")
    if body.size > config.MAX_UPLOAD_MB * 1024 * 1024:
        raise HTTPException(413, f"This file is larger than {config.MAX_UPLOAD_MB} MB.")
    if not db.hit_rate(f"upload:{user['id']}", 40, 3600):
        raise HTTPException(429, "You have uploaded a lot in the last hour. Try again later.")
    room(user["id"])
    doc_id = uuid.uuid4().hex
    return {"id": doc_id, "url": storage.upload_url(user["id"], doc_id, body.size)}


class Sent(BaseModel):
    name: str = Field(min_length=1, max_length=300)


@app.post("/api/uploads/{doc_id}", status_code=201)
def finish_upload(body: Sent, doc_id: str = Path(pattern="^[0-9a-f]{32}$"), user: dict = User):
    if not config.BLOB_TOKEN:
        raise HTTPException(404, "Not found.")
    try:
        path = storage.fetch(user["id"], doc_id)  # the name includes the user, so nobody can claim another's file
    except FileNotFoundError:
        raise HTTPException(409, "The upload did not finish. Try again.") from None
    sha = hashlib.sha256()
    with open(path, "rb") as f:
        ok = b"%PDF-" in f.read(1024)
        f.seek(0)
        while chunk := f.read(1 << 20):
            sha.update(chunk)
    if not ok:
        storage.delete(user["id"], doc_id)
        raise HTTPException(415, "This is not a PDF file.")
    d = add(user["id"], doc_id, body.name, path.stat().st_size, sha.hexdigest(), lambda: None)
    if d["id"] != doc_id and not db.conn().execute("SELECT 1 FROM documents WHERE id=?", (doc_id,)).fetchone():
        storage.delete(user["id"], doc_id)  # they already had this file
    return _public(d)


@app.post("/api/documents/{doc_id}/work")
async def work(doc: dict = Depends(own)):
    """Online: read this document now, holding the request open. Elsewhere background workers do it."""
    if config.CLOUD:
        await cloud.work(doc["id"])
    return {"ok": True}


@app.get("/api/documents/{doc_id}")
def get_document(doc: dict = Depends(own)):
    out = _public(doc)
    if doc["status"] == "ready":
        c = db.conn()
        out["history"] = [json.loads(r["answer"]) | {"id": r["id"], "question": r["question"]} for r in
                          reversed(c.execute("SELECT * FROM questions WHERE doc_id=? ORDER BY id DESC LIMIT 30", (doc["id"],)).fetchall())]
    elif doc["status"] == "queued":
        out["ahead"] = db.conn().execute("SELECT count(*) FROM jobs WHERE worker IS NULL AND id < (SELECT id FROM jobs WHERE doc_id=?)", (doc["id"],)).fetchone()[0]
    return out


@app.delete("/api/documents/{doc_id}")
def delete_document(doc: dict = Depends(own)):
    with db.write() as c:
        c.execute("DELETE FROM documents WHERE id=?", (doc["id"],))
    storage.delete(doc["user_id"], doc["id"])
    return {"ok": True}


class Password(BaseModel):
    password: str = Field(min_length=1, max_length=200)


@app.post("/api/documents/{doc_id}/password")
def unlock(body: Password, doc: dict = Depends(own)):
    if doc["status"] != "needs_password":
        raise HTTPException(409, "This document does not need a password.")
    with db.write() as c:
        c.execute("INSERT OR REPLACE INTO jobs(doc_id,password) VALUES(?,?)", (doc["id"], body.password))
        c.execute("UPDATE documents SET status='queued', error=NULL WHERE id=?", (doc["id"],))
    return {"ok": True}


@app.get("/api/documents/{doc_id}/file")
def get_file(doc: dict = Depends(ready)):
    try:
        path = storage.fetch(doc["user_id"], doc["id"])
    except FileNotFoundError:
        raise HTTPException(404, "The PDF itself is missing.") from None
    # The same tags from every server: a browser joining parts of a file refuses them when the tags differ
    return FileResponse(path, media_type="application/pdf",
                        headers={"Cache-Control": "private, max-age=3600", "ETag": f'"{doc["id"]}"', "Last-Modified": formatdate(doc["created"], usegmt=True)})


# ------------------------------------------------------------ transactions

DAY = r"^\d{4}-\d{2}-\d{2}$"


def filters(who: list[str] = Query([], max_length=10), party: str | None = None, direction: str | None = Query(None, pattern="^(in|out)$"),
            min: int | None = Query(None, ge=0, le=10**15), max: int | None = Query(None, ge=0, le=10**15), date_from: str | None = Query(None, pattern=DAY), date_to: str | None = Query(None, pattern=DAY),
            unverified: bool = False, sort: str = Query("doc", pattern="^(doc|newest|oldest|largest|smallest)$")) -> Filters:
    return Filters([w[:100] for w in who], party, direction, min, max, date_from, date_to, unverified, sort)


@app.get("/api/documents/{doc_id}/transactions")
def list_transactions(doc: dict = Depends(ready), f: Filters = Depends(filters), offset: int = Query(0, ge=0), limit: int = Query(100, ge=1, le=500)):
    out: dict = {"rows": query.transactions(doc["id"], f, limit, offset)}
    if offset == 0:
        out["summary"] = query.summary(doc["id"], f)
    return out


@app.get("/api/documents/{doc_id}/people")
def list_people(doc: dict = Depends(ready), f: Filters = Depends(filters)):
    return query.people(doc["id"], f)


@app.get("/api/documents/{doc_id}/transactions.csv")
def export_csv(doc: dict = Depends(ready), f: Filters = Depends(filters)):
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["Date", "Name", "Narration", "Reference", "Money in", "Money out", "Balance", "Agrees with balance", "Page"])
    dec = lambda v: "" if v is None else f"{'-' if v < 0 else ''}{abs(v) // 100}.{abs(v) % 100:02d}"
    safe = lambda s: "'" + s if s[:1] in "=+-@\t\r" else s  # stop spreadsheets running narration as a formula
    for r in query.transactions(doc["id"], f, 1_000_000):
        w.writerow([r["day"] or "", safe(r["party"]), safe(r["descr"]), safe(r["ref"]), dec(r["amount"]) if r["credit"] == 1 else "",
                    dec(r["amount"]) if r["credit"] == 0 else "", dec(r["balance"]), {1: "yes", 0: "NO", None: "not checked"}[r["verified"]], r["page"]])
    stem = "".join(ch if ch.isascii() and (ch.isalnum() or ch in " -_") else "_" for ch in doc["name"].rsplit(".", 1)[0])[:80]
    return Response("\ufeff" + buf.getvalue(), media_type="text/csv; charset=utf-8", headers={"Content-Disposition": f'attachment; filename="{stem} transactions.csv"'})


@app.get("/api/documents/{doc_id}/facts/{kind}")
def list_facts(kind: str, doc: dict = Depends(ready)):
    return query.facts(doc["id"], kind)


# ------------------------------------------------------------ questions

class Question(BaseModel):
    question: str = Field(min_length=1, max_length=2000)


SUMMARISE = re.compile(r"^\W*(?:(?:can|could|would) you |please )*(?:(?:give|write)(?: me)? (?:a |an |the )?(?:short |brief |quick )?(?:summary|overview)|summari[sz]e|sum up|tldr|tl;dr|(?:short |brief )?summary|overview"
                       r"|what(?:'s| is| are|’s) (?:this|the) (?:document|pdf|file|main points|key points|summary)|what(?:'s| is|’s) (?:this|it)(?: all)? about)(?: (?:this|the|of|about|it|document|pdf|file|please|for me|here|in|all|main|key|points))*\W*$", re.I)


def instant(doc: dict, meta: dict, q: str) -> dict | None:
    """Questions with one exact answer: figures from a statement, a labelled value, a complete list."""
    stmt = meta.get("statement")
    if found := facts.lookup(q, doc["id"]):
        if not (stmt and found["fact"] != "field"):
            return found
    about = json.loads(doc["overview"]) if doc["overview"] else {}
    if not stmt and about.get("about") and config.engine() == "tuned" and SUMMARISE.search(q):
        return {"kind": "ai", "by": "local", "text": about["about"] + ("\n\n" + "\n".join(f"- {p}" for p in about["points"]) if about["points"] else ""), "sources": []}
    if stmt:
        parsed = nlq.parse(q, doc["id"], stmt)
        if parsed.understood:
            return {"kind": "transactions"} | nlq.answer(parsed, doc["id"], stmt)
        if parsed.suggestions:
            return {"kind": "suggest", "text": f"I can’t find anyone called “{parsed.unknown}” in this statement. Did you mean one of these?", "suggestions": parsed.suggestions,
                    "unknown": parsed.unknown}
    return None


def passages(doc: dict, q: str, vec) -> dict:
    """What we can offer when no language model is available."""
    hits = query.search_text(doc["id"], q, 5, vec)
    if hits:
        return {"kind": "passages", "text": "No language model is connected, so I can’t write an answer. These parts of the document look closest to your question.", "passages": hits}
    return {"kind": "none", "text": "I couldn’t find anything about that in this document."}


@app.post("/api/documents/{doc_id}/ask")
async def ask(body: Question, doc: dict = Depends(ready)):
    q = body.question.strip()
    meta = json.loads(doc["meta"])
    by = config.answers_by()

    def save(ans):
        with db.write() as c:
            if not c.execute("SELECT 1 FROM documents WHERE id=?", (doc["id"],)).fetchone():
                return None
            return c.execute("INSERT INTO questions(doc_id,question,answer,created) VALUES(?,?,?,?)", (doc["id"], q, json.dumps(ans), time.time())).lastrowid

    sse = lambda d: f"data: {json.dumps(d, ensure_ascii=False)}\n\n"

    async def finish(ans):
        # long lists are stored short; the page re-reads them when needed
        qid = await run_in_threadpool(save, {k: v[:30] if k == "items" else v for k, v in ans.items()})
        return sse({"type": "answer", "answer": ans | {"id": qid, "question": q}})

    async def events():
        ans = await run_in_threadpool(instant, doc, meta, q)
        if ans is None and by is None:
            vec = await ai.embed(q)
            ans = await run_in_threadpool(passages, doc, q, vec)
        if ans is not None:
            yield await finish(ans)
            return
        if (by == "claude" or config.CLOUD) and not await run_in_threadpool(db.hit_rate, f"ai:{doc['user_id']}", config.AI_QUESTIONS_PER_HOUR, 3600):
            yield sse({"type": "error", "message": "You have reached the hourly limit for questions. Try again later."})
            return
        hist = await run_in_threadpool(lambda: db.conn().execute(
            "SELECT question, answer FROM questions WHERE doc_id=? ORDER BY id DESC LIMIT 6", (doc["id"],)).fetchall())
        turns = [(r["question"], json.loads(r["answer"]).get("text") or "") for r in reversed(hist)]
        turns = [t for t in turns if t[1]]
        about = json.loads(doc["overview"]) if doc["overview"] else None
        stream = ai.answer(doc, meta, turns, q) if by == "claude" else ai.answer_local(doc, meta, about, turns, q)
        async for ev in stream:
            if ev["type"] == "done":
                yield await finish({"kind": "ai", "by": by, "text": ev["text"], "sources": ev.get("sources", [])} | ({"note": ev["note"]} if ev.get("note") else {}))
            else:
                yield sse(ev)

    return StreamingResponse(events(), media_type="text/event-stream", headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})


@app.delete("/api/documents/{doc_id}/history")
def clear_history(doc: dict = Depends(ready)):
    with db.write() as c:
        c.execute("DELETE FROM questions WHERE doc_id=?", (doc["id"],))
    return {"ok": True}


@app.get("/api/health")
def health():
    waiting = db.conn().execute("SELECT count(*) FROM jobs WHERE worker IS NULL").fetchone()[0]
    return {"ok": True, "waiting": waiting}


# ------------------------------------------------------------ site

if (config.WEB_DIR / "assets").is_dir():
    class Assets(StaticFiles):
        def file_response(self, *a, **k):
            r = super().file_response(*a, **k)
            r.headers["Cache-Control"] = "public, max-age=31536000, immutable"
            return r

    app.mount("/assets", Assets(directory=config.WEB_DIR / "assets"))


@app.get("/{path:path}", include_in_schema=False)
def site(path: str):
    if path.startswith("api/"):
        raise HTTPException(404, "Not found.")
    index = config.WEB_DIR / "index.html"
    if not index.exists():
        raise HTTPException(503, "The website has not been built yet. Run `npm run build` in the frontend folder.")
    return FileResponse(index, headers={"Cache-Control": "no-cache"})
