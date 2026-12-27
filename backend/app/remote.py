"""The part of sqlite3's interface this app uses, spoken to a Turso (libSQL) database over HTTP.

Online, the server has no lasting disk, so the database lives elsewhere. It is still SQLite, full-text search included,
which means every query in the app is the same in both places.
"""
from __future__ import annotations

import base64
import sqlite3
import time

import httpx2

CHUNK = 250  # statements per request when inserting many rows


class Row:
    """Works like sqlite3.Row: by name, by position, unpacked, or as dict(row)."""
    __slots__ = ("_cols", "_vals")

    def __init__(self, cols, vals): self._cols, self._vals = cols, vals
    def keys(self): return list(self._cols)
    def __getitem__(self, k): return self._vals[self._cols[k] if isinstance(k, str) else k]
    def __iter__(self): return iter(self._vals)
    def __len__(self): return len(self._vals)


class Cursor:
    def __init__(self, result: dict | None = None):
        r = result or {}
        cols = {c["name"]: i for i, c in enumerate(r.get("cols", []))}
        self._rows = [Row(cols, [_from(v) for v in row]) for row in r.get("rows", [])]
        self._at = 0
        self.lastrowid = int(r["last_insert_rowid"]) if r.get("last_insert_rowid") else None
        self.rowcount = r.get("affected_row_count", 0)

    def fetchone(self):
        if self._at >= len(self._rows):
            return None
        self._at += 1
        return self._rows[self._at - 1]

    def fetchall(self):
        out, self._at = self._rows[self._at:], len(self._rows)
        return out

    def __iter__(self): return iter(self.fetchall())


def _from(v: dict):
    t = v["type"]
    if t == "null": return None
    if t == "integer": return int(v["value"])
    if t == "float": return float(v["value"])
    if t == "blob": return base64.b64decode(v["base64"] + "=" * (-len(v["base64"]) % 4))
    return v["value"]


def _to(v) -> dict:
    if v is None: return {"type": "null"}
    if isinstance(v, (bool, int)): return {"type": "integer", "value": str(int(v))}
    if isinstance(v, float): return {"type": "float", "value": v}
    if isinstance(v, (bytes, bytearray, memoryview)): return {"type": "blob", "base64": base64.b64encode(bytes(v)).decode()}
    return {"type": "text", "value": str(v)}


def _error(e: dict) -> sqlite3.Error:
    msg, code = e.get("message", "database error"), e.get("code") or ""
    return (sqlite3.IntegrityError if "CONSTRAINT" in code or "constraint" in msg.lower() else sqlite3.OperationalError)(msg)


_http: httpx2.Client | None = None


class Connection:
    """One per thread. Outside a transaction every call stands alone; inside one, calls share a server-side stream."""

    def __init__(self, url: str, token: str):
        global _http
        self.url = url.replace("libsql://", "https://").replace("turso://", "https://").rstrip("/")
        self.head = {"Authorization": f"Bearer {token}"} if token else {}
        self.baton: str | None = None
        self.base: str | None = None
        self.open = False
        if _http is None:
            _http = httpx2.Client(timeout=30, limits=httpx2.Limits(max_connections=50))

    def _send(self, requests: list[dict], keep: bool = False) -> list[dict]:
        body = {"baton": self.baton, "requests": requests + ([] if keep else [{"type": "close"}])}
        tries = 1 if self.open else 3  # inside a transaction a repeat could apply a statement twice
        for left in range(tries - 1, -1, -1):
            try:
                r = _http.post(f"{self.base or self.url}/v2/pipeline", json=body, headers=self.head)
                if r.status_code < 500 or not left:
                    break
            except (httpx2.ConnectError, httpx2.ConnectTimeout) as e:
                if not left:
                    raise sqlite3.OperationalError(f"The database could not be reached: {e}") from e
            except httpx2.HTTPError as e:
                self._reset()
                raise sqlite3.OperationalError(f"The database connection failed: {e}") from e
            time.sleep(0.2)
        if r.status_code != 200:
            self._reset()
            raise sqlite3.OperationalError(f"The database answered {r.status_code}: {r.text[:200]}")
        d = r.json()
        self.baton, self.base = (d.get("baton"), d.get("base_url") or self.base) if keep else (None, None)
        for x in d["results"]:
            if x["type"] == "error":
                raise _error(x["error"])
        return [x["response"].get("result") for x in d["results"]]

    def _reset(self): self.baton, self.base, self.open = None, None, False

    def execute(self, sql: str, args=()) -> Cursor:
        verb = sql.lstrip()[:8].upper()
        if verb.startswith("BEGIN"):
            return self._begin(sql)
        if verb.startswith(("COMMIT", "ROLLBACK")):
            if not self.open:
                return Cursor()
            try:
                self._send([_stmt(sql)])
            finally:
                self._reset()
            return Cursor()
        return Cursor(self._send([_stmt(sql, args)], keep=self.open)[0])

    def _begin(self, sql: str) -> Cursor:
        until = time.monotonic() + 15
        while True:
            try:
                self._send([_stmt("PRAGMA foreign_keys=ON"), _stmt(sql)], keep=True)
                self.open = True
                return Cursor()
            except sqlite3.OperationalError as e:
                self._reset()
                if not any(w in str(e).lower() for w in ("busy", "locked")) or time.monotonic() > until:
                    raise
                time.sleep(0.1)  # someone else is writing

    def executemany(self, sql: str, rows) -> Cursor:
        rows = list(rows)
        for i in range(0, len(rows), CHUNK):
            steps = [{"stmt": _stmt(sql, r)["stmt"]} | ({"condition": {"type": "ok", "step": k - 1}} if k else {}) for k, r in enumerate(rows[i:i + CHUNK])]
            res = self._send([{"type": "batch", "batch": {"steps": steps}}], keep=self.open)[0]
            for e in res.get("step_errors", []):
                if e:
                    raise _error(e)
        return Cursor()

    def executescript(self, sql: str) -> Cursor:
        self._send([{"type": "sequence", "sql": sql}])
        return Cursor()

    def close(self): self._reset()


def _stmt(sql: str, args=()) -> dict:
    return {"type": "execute", "stmt": {"sql": sql, "args": [_to(a) for a in args]}}
