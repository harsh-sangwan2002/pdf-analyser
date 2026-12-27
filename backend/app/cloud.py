"""Reading a document while a request is open.

Online, the server sleeps between requests, so work cannot wait in the background. The browser asks for its document to be read
and this holds that request open until it is done. If the server goes away halfway, the job's heartbeat stops and the next request takes over.
"""
from __future__ import annotations

import asyncio
import sys
import time
import uuid

import httpx2
from starlette.concurrency import run_in_threadpool

from . import ai, config, db, storage, worker

BEAT_S, STALE_S = 8, 30


def _claim(doc_id: str, me: str) -> dict | None:
    now = time.time()
    with db.write() as c:
        r = c.execute("SELECT j.worker, j.beat, j.password, d.user_id FROM jobs j JOIN documents d ON d.id=j.doc_id WHERE j.doc_id=?", (doc_id,)).fetchone()
        if not r or (r["worker"] and (r["beat"] or 0) > now - STALE_S):
            return None
        c.execute("UPDATE jobs SET worker=?, beat=?, attempts=attempts+1 WHERE doc_id=?", (me, now, doc_id))
        c.execute("UPDATE documents SET status='processing', error=NULL, done_pages=0 WHERE id=?", (doc_id,))
    return dict(r)


def _beat(doc_id: str, me: str) -> None:
    with db.write() as c:
        c.execute("UPDATE jobs SET beat=? WHERE doc_id=? AND worker=?", (time.time(), doc_id, me))


async def _read(doc_id: str) -> None:
    me = uuid.uuid4().hex
    job = await run_in_threadpool(_claim, doc_id, me)
    if not job:
        return
    try:
        await run_in_threadpool(storage.fetch, job["user_id"], doc_id)
    except FileNotFoundError:
        return await run_in_threadpool(worker.finish, doc_id, "failed", "The upload did not finish. Delete this file and upload it again.")
    except Exception:
        await run_in_threadpool(worker.release, me)
        raise
    proc = await asyncio.create_subprocess_exec(sys.executable, "-m", "app.worker", doc_id)
    until = time.monotonic() + config.JOB_TIMEOUT_S
    try:
        while True:
            try:
                await asyncio.wait_for(proc.wait(), BEAT_S)
                break
            except TimeoutError:
                if time.monotonic() > until:
                    proc.kill()
                    await run_in_threadpool(worker.finish, doc_id, "failed", "This PDF took too long to read here. Try a shorter file, or one with fewer scanned pages.")
                    return
                await run_in_threadpool(_beat, doc_id, me)
    finally:
        if proc.returncode is None:
            proc.kill()
    if proc.returncode:
        await run_in_threadpool(worker.release, me)
    elif job["password"]:
        await run_in_threadpool(storage.save, job["user_id"], doc_id)  # keep the unlocked copy, as the viewer needs it


async def work(doc_id: str) -> None:
    def state():
        r = db.conn().execute("SELECT status, overview FROM documents WHERE id=?", (doc_id,)).fetchone()
        return (r["status"], r["overview"]) if r else (None, None)

    status, _ = await run_in_threadpool(state)
    if status in ("queued", "processing"):
        await _read(doc_id)
    status, about = await run_in_threadpool(state)
    if status == "ready" and about is None:
        for _ in range(30):  # the model process may still be starting
            try:
                await ai.brain().post("/read", json={"doc_id": doc_id}, timeout=240)
                return
            except httpx2.ConnectError:
                await asyncio.sleep(1)
