"""PDF worker. Runs in its own process, so a crash or hang in the PDF engine never touches the website."""
from __future__ import annotations

import json
import os
import signal
import sqlite3
import time

from . import config, db, facts, pdftext, storage
from .statement import parse_statement, search_text


file_path = storage.path


def claim(worker: str):
    c = db.conn()
    if not c.execute("SELECT 1 FROM jobs WHERE worker IS NULL LIMIT 1").fetchone():
        return None
    with db.write() as c:
        # Oldest first, but users with nothing running go ahead of users who already have a job running.
        r = c.execute("""
            SELECT j.id, j.doc_id, j.password, d.user_id FROM jobs j JOIN documents d ON d.id=j.doc_id
            WHERE j.worker IS NULL
            ORDER BY (SELECT count(*) FROM jobs j2 JOIN documents d2 ON d2.id=j2.doc_id
                      WHERE j2.worker IS NOT NULL AND d2.user_id=d.user_id), j.id LIMIT 1""").fetchone()
        if r:
            c.execute("UPDATE jobs SET worker=?, attempts=attempts+1 WHERE id=?", (worker, r["id"]))
            c.execute("UPDATE documents SET status='processing', error=NULL, done_pages=0 WHERE id=?", (r["doc_id"],))
    return r


def finish(doc_id: str, status: str, error: str | None = None) -> None:
    with db.write() as c:
        c.execute("UPDATE documents SET status=?, error=? WHERE id=?", (status, error, doc_id))
        c.execute("DELETE FROM jobs WHERE doc_id=?", (doc_id,))


def release(worker: str) -> None:
    """The worker process died mid-job: try once more, then give up on that file."""
    with db.write() as c:
        for r in c.execute("SELECT doc_id, attempts FROM jobs WHERE worker=?", (worker,)).fetchall():
            if r["attempts"] < 2:
                c.execute("UPDATE jobs SET worker=NULL WHERE doc_id=?", (r["doc_id"],))
                c.execute("UPDATE documents SET status='queued' WHERE id=?", (r["doc_id"],))
            else:
                c.execute("DELETE FROM jobs WHERE doc_id=?", (r["doc_id"],))
                c.execute("UPDATE documents SET status='failed', error=? WHERE id=?",
                          ("This PDF could not be processed. It may be damaged or too complex.", r["doc_id"]))


def process(doc_id: str, user_id: int, password: str | None) -> None:
    path = file_path(user_id, doc_id)
    try:
        pdf = pdftext.open_pdf(path, password)
    except pdftext.NeedsPassword:
        return finish(doc_id, "needs_password", "That password did not open the file." if password else None)
    except pdftext.BadPdf as e:
        return finish(doc_id, "failed", str(e))

    n = len(pdf)
    if n == 0 or n > config.MAX_PAGES:
        return finish(doc_id, "failed", f"This PDF has {n} pages. The limit is {config.MAX_PAGES}.")
    with db.write() as c:
        c.execute("UPDATE documents SET pages=? WHERE id=?", (n, doc_id))

    last = [time.monotonic()]

    def progress(done, _ocr):
        if time.monotonic() - last[0] > 0.7:
            last[0] = time.monotonic()
            with db.write() as c:
                c.execute("UPDATE documents SET done_pages=? WHERE id=?", (done, doc_id))

    pages, skipped = pdftext.extract_pages(pdf, config.MAX_OCR_PAGES, progress)
    outline = pdftext.outline(pdf)
    if password:
        tmp = path.with_suffix(".tmp")
        pdftext.save_unlocked(pdf, tmp)
        pdf.close()
        os.replace(tmp, path)
    else:
        pdf.close()

    st = parse_statement(pages)
    found = facts.extract(pages, statement=st is not None)
    counts: dict[str, int] = {}
    for x in found:
        counts[x[0]] = counts.get(x[0], 0) + 1
    meta: dict = {"facts": counts, "outline": outline, "ocr_pages": sum(p.ocr for p in pages), "skipped_pages": skipped,
                  "empty": not any(p.lines for p in pages)}
    if st:
        days = [r.day for r in st.rows if r.day]
        meta["statement"] = {
            "currency": st.currency, "opening": st.opening, "closing": st.closing, "count": len(st.rows),
            "verified": sum(r.verified is True for r in st.rows), "mismatched": sum(r.verified is False for r in st.rows),
            "first_day": min(days).isoformat() if days else None, "last_day": max(days).isoformat() if days else None,
            "newest_first": st.newest_first,
        }
    page_rows = [(doc_id, p.number, p.text) for p in pages]
    passage_rows = [(doc_id, n, text, json.dumps(lines)) for n, text, lines in facts.passages(pages)]
    fact_rows = [(doc_id, *x[:5], json.dumps(x[5])) for x in found]
    tx_rows = [] if not st else [(
        doc_id, i, r.day.isoformat() if r.day else None, r.desc, r.ref, r.party, r.amount,
        None if r.credit is None else int(r.credit), r.balance, None if r.verified is None else int(r.verified),
        r.page, json.dumps([round(v, 1) for v in r.bbox]), search_text(r)) for i, r in enumerate(st.rows)]

    # Nothing shows a document until its status is 'ready', so its text can go in piece by piece. That keeps each write short.
    with db.write() as c:
        if not c.execute("SELECT 1 FROM documents WHERE id=?", (doc_id,)).fetchone():
            return path.unlink(missing_ok=True)  # deleted while we were reading it
        for table in ("pages", "passages", "facts", "transactions", "vectors"):
            c.execute(f"DELETE FROM {table} WHERE doc_id=?", (doc_id,))
    try:
        for sql, rows in (("pages(doc_id,page,text) VALUES(?,?,?)", page_rows), ("passages(doc_id,page,text,lines) VALUES(?,?,?,?)", passage_rows),
                          ("facts(doc_id,kind,label,value,context,page,bbox) VALUES(?,?,?,?,?,?,?)", fact_rows),
                          ("transactions(doc_id,seq,day,descr,ref,party,amount,credit,balance,verified,page,bbox,search) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)", tx_rows)):
            for i in range(0, len(rows), 500):
                with db.write() as c:
                    c.executemany("INSERT INTO " + sql, rows[i:i + 500])
    except sqlite3.IntegrityError:
        return path.unlink(missing_ok=True)  # deleted in the meantime
    with db.write() as c:
        c.execute("UPDATE documents SET status='ready', error=NULL, kind=?, done_pages=pages, meta=?, overview=NULL, overview_tries=0 WHERE id=?",
                  ("statement" if st else "document", json.dumps(meta), doc_id))
        c.execute("DELETE FROM jobs WHERE doc_id=?", (doc_id,))


def once(doc_id: str) -> None:
    """Read one document and exit. Online, each file gets a process of its own."""
    r = db.conn().execute("SELECT j.password, d.user_id FROM jobs j JOIN documents d ON d.id=j.doc_id WHERE j.doc_id=?", (doc_id,)).fetchone()
    if not r:
        return
    try:
        process(doc_id, r["user_id"], r["password"])
    except Exception:
        import traceback
        traceback.print_exc()
        finish(doc_id, "failed", "Something went wrong while reading this PDF.")


def main(worker: str) -> None:
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    signal.signal(signal.SIGTERM, signal.SIG_DFL)
    # A stuck file is killed by the OS, even inside native code; the supervisor then restarts us.
    signal.signal(signal.SIGALRM, signal.SIG_DFL)
    parent, idle = os.getppid(), 0.05
    while os.getppid() == parent:
        job = claim(worker)
        if not job:
            time.sleep(idle)
            idle = min(idle * 1.3, 0.3)
            continue
        idle = 0.05
        signal.alarm(config.JOB_TIMEOUT_S)
        try:
            process(job["doc_id"], job["user_id"], job["password"])
        except Exception:
            import traceback
            traceback.print_exc()
            finish(job["doc_id"], "failed", "Something went wrong while reading this PDF.")
        finally:
            signal.alarm(0)


if __name__ == "__main__":
    import sys
    once(sys.argv[1])
