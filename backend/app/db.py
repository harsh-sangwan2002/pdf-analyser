"""SQLite in WAL mode: readers never block, writes are short single transactions. Online it is the same database kept at Turso."""
import sqlite3
import threading
import time
from contextlib import contextmanager

from . import config, remote

_local = threading.local()

SCHEMA = """
CREATE TABLE IF NOT EXISTS users(
  id INTEGER PRIMARY KEY, email TEXT NOT NULL UNIQUE, pw TEXT NOT NULL, created REAL NOT NULL);
CREATE TABLE IF NOT EXISTS sessions(
  token TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE, expires REAL NOT NULL) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS resets(
  token TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE, expires REAL NOT NULL) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS documents(
  id TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  name TEXT NOT NULL, size INTEGER NOT NULL, sha TEXT NOT NULL,
  status TEXT NOT NULL, error TEXT, kind TEXT, pages INTEGER, done_pages INTEGER NOT NULL DEFAULT 0,
  meta TEXT, created REAL NOT NULL);
CREATE INDEX IF NOT EXISTS documents_user ON documents(user_id, created DESC);
CREATE UNIQUE INDEX IF NOT EXISTS documents_sha ON documents(user_id, sha);
CREATE TABLE IF NOT EXISTS jobs(
  id INTEGER PRIMARY KEY, doc_id TEXT NOT NULL UNIQUE REFERENCES documents(id) ON DELETE CASCADE,
  worker TEXT, attempts INTEGER NOT NULL DEFAULT 0, password TEXT);
CREATE INDEX IF NOT EXISTS jobs_free ON jobs(id) WHERE worker IS NULL;
CREATE TABLE IF NOT EXISTS pages(
  doc_id TEXT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
  page INTEGER NOT NULL, text TEXT NOT NULL, PRIMARY KEY(doc_id, page)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS passages(
  id INTEGER PRIMARY KEY, doc_id TEXT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
  page INTEGER NOT NULL, text TEXT NOT NULL, lines TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS passages_doc ON passages(doc_id);
CREATE VIRTUAL TABLE IF NOT EXISTS passages_fts USING fts5(
  doc_id, text, content='passages', content_rowid='id', tokenize="porter unicode61 remove_diacritics 2");
CREATE TRIGGER IF NOT EXISTS passages_ai AFTER INSERT ON passages BEGIN
  INSERT INTO passages_fts(rowid, doc_id, text) VALUES (new.id, new.doc_id, new.text); END;
CREATE TRIGGER IF NOT EXISTS passages_ad AFTER DELETE ON passages BEGIN
  INSERT INTO passages_fts(passages_fts, rowid, doc_id, text) VALUES ('delete', old.id, old.doc_id, old.text); END;
CREATE TABLE IF NOT EXISTS facts(
  id INTEGER PRIMARY KEY, doc_id TEXT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
  kind TEXT NOT NULL, label TEXT NOT NULL, value TEXT NOT NULL, context TEXT NOT NULL, page INTEGER NOT NULL, bbox TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS facts_doc ON facts(doc_id, kind);
CREATE TABLE IF NOT EXISTS transactions(
  id INTEGER PRIMARY KEY, doc_id TEXT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
  seq INTEGER NOT NULL, day TEXT, descr TEXT NOT NULL, ref TEXT NOT NULL, party TEXT NOT NULL,
  amount INTEGER NOT NULL, credit INTEGER, balance INTEGER, verified INTEGER,
  page INTEGER NOT NULL, bbox TEXT NOT NULL, search TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS tx_doc ON transactions(doc_id, seq);
CREATE TABLE IF NOT EXISTS questions(
  id INTEGER PRIMARY KEY, doc_id TEXT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
  question TEXT NOT NULL, answer TEXT NOT NULL, created REAL NOT NULL);
CREATE INDEX IF NOT EXISTS questions_doc ON questions(doc_id, id);
CREATE TABLE IF NOT EXISTS vectors(
  doc_id TEXT PRIMARY KEY REFERENCES documents(id) ON DELETE CASCADE, ids BLOB NOT NULL, data BLOB NOT NULL);
CREATE TABLE IF NOT EXISTS rates(key TEXT PRIMARY KEY, start REAL NOT NULL, n INTEGER NOT NULL) WITHOUT ROWID;
"""


def conn():
    c = getattr(_local, "conn", None)
    if c is None and config.DB_URL:
        c = _local.conn = remote.Connection(config.DB_URL, config.DB_TOKEN)
    if c is None:
        config.DATA_DIR.mkdir(parents=True, exist_ok=True)
        c = sqlite3.connect(config.DATA_DIR / "app.db", timeout=20, isolation_level=None)
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA journal_mode=WAL")
        c.execute("PRAGMA synchronous=NORMAL")
        c.execute("PRAGMA foreign_keys=ON")
        c.execute("PRAGMA cache_size=-8000")
        _local.conn = c
    return c


def init() -> None:
    c = conn()
    c.executescript(SCHEMA)
    for table, col, kind in (("documents", "overview", "TEXT"), ("documents", "overview_tries", "INTEGER NOT NULL DEFAULT 0"), ("jobs", "beat", "REAL"),
                             ("vectors", "model", "TEXT NOT NULL DEFAULT 'original'")):
        if col not in {r["name"] for r in c.execute(f"SELECT name FROM pragma_table_info('{table}')")}:
            try:
                c.execute(f"ALTER TABLE {table} ADD COLUMN {col} {kind}")
            except sqlite3.OperationalError:
                pass  # another process added it first


@contextmanager
def write():
    """One write transaction. IMMEDIATE takes the lock up front, so it queues instead of failing."""
    c = conn()
    c.execute("BEGIN IMMEDIATE")
    try:
        yield c
    except BaseException:
        c.execute("ROLLBACK")
        raise
    c.execute("COMMIT")


def hit_rate(key: str, limit: int, window_s: float, add: int = 1) -> bool:
    """Fixed-window counter shared by every web worker. True while under the limit."""
    now = time.time()
    with write() as c:
        r = c.execute("SELECT start, n FROM rates WHERE key=?", (key,)).fetchone()
        n = r["n"] if r and now - r["start"] < window_s else 0
        start = r["start"] if n else now
        if n >= limit:
            return False
        if add:
            c.execute("INSERT INTO rates VALUES(?,?,?) ON CONFLICT(key) DO UPDATE SET start=excluded.start, n=excluded.n", (key, start, n + add))
        return True
