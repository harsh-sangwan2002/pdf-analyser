"""Exact queries over a document's transactions and text. Every number comes from SQL over integers."""
from __future__ import annotations

import json
import re
from collections import OrderedDict
from dataclasses import asdict, dataclass, field

import numpy as np

from . import config, db
from .statement import norm

SORTS = {"doc": "seq", "newest": "day DESC, seq DESC", "oldest": "day, seq", "largest": "amount DESC, seq", "smallest": "amount, seq"}


@dataclass
class Filters:
    who: list[str] = field(default_factory=list)   # any of these; each matches words in the narration
    party: str | None = None                       # exact name from the people list
    direction: str | None = None                   # 'in' | 'out'
    min: int | None = None
    max: int | None = None
    date_from: str | None = None
    date_to: str | None = None
    unverified: bool = False
    sort: str = "doc"

    def public(self) -> dict:
        return {k: v for k, v in asdict(self).items() if v not in (None, [], False) and (k, v) != ("sort", "doc")}


def _where(doc_id: str, f: Filters) -> tuple[str, list]:
    q, a = ["doc_id=?"], [doc_id]
    alts = []
    for who in f.who:
        words = norm(who).split()
        if not words:
            continue
        # every word starts a word in the narration, or the whole name appears run together
        alts.append("(" + " AND ".join("search LIKE ?" for _ in words) + " OR search LIKE ?)")
        a += [f"% {w}%" for w in words] + [f"% {''.join(words)}%"]
    if alts:
        q.append("(" + " OR ".join(alts) + ")")
    if f.party is not None:
        q.append("party=?"); a.append(f.party)
    if f.direction in ("in", "out"):
        q.append("credit=?"); a.append(int(f.direction == "in"))
    for col, op, v in (("amount", ">=", f.min), ("amount", "<=", f.max), ("day", ">=", f.date_from), ("day", "<=", f.date_to)):
        if v is not None:
            q.append(f"{col}{op}?"); a.append(v)
    if f.unverified:
        q.append("verified=0")
    return " AND ".join(q), a


COLS = "id, seq, day, descr, ref, party, amount, credit, balance, verified, page, bbox"


def transactions(doc_id: str, f: Filters, limit: int = 100, offset: int = 0) -> list[dict]:
    w, a = _where(doc_id, f)
    rows = db.conn().execute(f"SELECT {COLS} FROM transactions WHERE {w} ORDER BY {SORTS.get(f.sort, 'seq')} LIMIT ? OFFSET ?", (*a, limit, offset))
    return [dict(r) | {"bbox": json.loads(r["bbox"])} for r in rows]


def summary(doc_id: str, f: Filters) -> dict:
    w, a = _where(doc_id, f)
    r = db.conn().execute(f"""SELECT count(*) n, coalesce(sum(credit=1),0) n_in, coalesce(sum(credit=0),0) n_out,
        coalesce(sum(CASE WHEN credit=1 THEN amount END),0) sum_in, coalesce(sum(CASE WHEN credit=0 THEN amount END),0) sum_out,
        coalesce(sum(credit IS NULL),0) n_unknown, coalesce(sum(verified=0),0) n_mismatched, min(day) first_day, max(day) last_day
        FROM transactions WHERE {w}""", a).fetchone()
    return dict(r)


def people(doc_id: str, f: Filters, limit: int = 200) -> list[dict]:
    w, a = _where(doc_id, f)
    return [dict(r) for r in db.conn().execute(f"""SELECT party, count(*) n,
        coalesce(sum(CASE WHEN credit=1 THEN amount END),0) sum_in, coalesce(sum(CASE WHEN credit=0 THEN amount END),0) sum_out,
        max(day) last_day FROM transactions WHERE {w} AND party<>'' GROUP BY party ORDER BY sum(amount) DESC LIMIT ?""", (*a, limit))]


def months(doc_id: str, f: Filters) -> list[dict]:
    w, a = _where(doc_id, f)
    return [dict(r) for r in db.conn().execute(f"""SELECT substr(day,1,7) month, count(*) n,
        coalesce(sum(CASE WHEN credit=1 THEN amount END),0) sum_in, coalesce(sum(CASE WHEN credit=0 THEN amount END),0) sum_out
        FROM transactions WHERE {w} AND day IS NOT NULL GROUP BY month ORDER BY month""", a)]


def balance_on(doc_id: str, day: str, newest_first: bool) -> dict | None:
    r = db.conn().execute(f"""SELECT {COLS} FROM transactions WHERE doc_id=? AND day<=? AND balance IS NOT NULL
        ORDER BY day DESC, seq {'ASC' if newest_first else 'DESC'} LIMIT 1""", (doc_id, day)).fetchone()
    return dict(r) | {"bbox": json.loads(r["bbox"])} if r else None


QUESTION_WORDS = set("""a an the of in on at for by with and or is are was were be been being do does did have has had i me my we us our you your it its this
that these those there any all every each please can could would should will shall may might show list find get give tell see look what which when where who whom whose
why how much many about from to into as if then than so but not no yes document pdf file page pages section say says said mention mentions mentioned
describe explain according extract information info details um uh okay ok hey regarding related relevant""".split())


def keywords(q: str) -> list[str]:
    words = [w for w in re.findall(r"\w+", q.lower()) if len(w) > 1 or w.isdigit()]
    return list(dict.fromkeys([w for w in words if w not in QUESTION_WORDS] or words))[:16]


def _stem(w: str) -> str:
    """Rough prefix stem, used only to pick which lines and sentences to show."""
    for suf in ("ations", "ation", "ing", "ies", "ied", "ed", "es", "s", "e", "y"):
        if w.endswith(suf) and len(w) - len(suf) >= 4:
            return w[:-len(suf)]
    return w


def _keyword_hits(doc_id: str, words: list[str], limit: int) -> list:
    match = f'doc_id:"{doc_id}" AND text:(' + " OR ".join(f'"{w}"' + ("*" if len(w) > 3 else "") for w in words) + ")"
    rows = db.conn().execute("""SELECT p.id, p.page, p.text, p.lines, bm25(passages_fts, 0.0, 1.0) score
        FROM passages_fts JOIN passages p ON p.id=passages_fts.rowid
        WHERE passages_fts MATCH ? ORDER BY score LIMIT 60""", (match,)).fetchall()
    pats, phrase = _patterns(words), " ".join(words)
    scored = []
    for r in rows:
        cover = sum(bool(p.search(r["text"])) for p in pats) / len(pats)
        bonus = 1.5 if len(words) > 1 and phrase in " ".join(re.findall(r"\w+", r["text"].lower())) else 1.0
        scored.append((-r["score"] * (0.15 + cover * cover) * bonus, r))
    scored.sort(key=lambda x: -x[0])
    return [r for _, r in scored[:limit]]


def _patterns(words: list[str]) -> list[re.Pattern]:
    return [re.compile(rf"\b{re.escape(_stem(w))}", re.I) for w in words]


_vectors: OrderedDict[str, tuple[np.ndarray, np.ndarray]] = OrderedDict()


def _meaning_hits(doc_id: str, vec: np.ndarray, limit: int) -> list[tuple[int, float]]:
    """Passages whose meaning is closest to the question, whatever words they use."""
    if doc_id not in _vectors:
        r = db.conn().execute("SELECT ids, data FROM vectors WHERE doc_id=? AND model=?", (doc_id, config.search_model())).fetchone()
        if not r:
            return []
        _vectors[doc_id] = np.frombuffer(r["ids"], np.int64), np.frombuffer(r["data"], np.float16).reshape(-1, 384).astype(np.float32)
        while len(_vectors) > 32:
            _vectors.popitem(last=False)
    ids, m = _vectors[doc_id]
    sims = m @ vec
    top = np.argsort(-sims)[:limit]
    return [(int(ids[i]), float(sims[i])) for i in top]


def ranked(doc_id: str, q: str, vec: np.ndarray | None, limit: int) -> list[dict]:
    """Passages found by words and by meaning, merged by how high each ranks."""
    score: dict[int, float] = {}
    rows: dict[int, dict] = {}
    words = keywords(q)
    for i, r in enumerate(_keyword_hits(doc_id, words, 25) if words else []):
        score[r["id"]] = 1 / (12 + i)
        rows[r["id"]] = dict(r)
    for i, (pid, _) in enumerate(_meaning_hits(doc_id, vec, 25) if vec is not None else []):
        score[pid] = score.get(pid, 0) + 1.15 / (12 + i)
    best = sorted(score, key=lambda k: -score[k])[:limit]
    need = [k for k in best if k not in rows]
    if need:
        for r in db.conn().execute(f"SELECT id, page, text, lines FROM passages WHERE doc_id=? AND id IN ({','.join('?' * len(need))})", (doc_id, *need)):
            rows[r["id"]] = dict(r)
    return [rows[k] for k in best if k in rows]


def relevant(doc_id: str, q: str, vec: np.ndarray | None, budget: int) -> list[dict]:
    """As many of the best passages as fit, put back in reading order."""
    out, used = [], 0
    for r in ranked(doc_id, q, vec, 20):
        if used + len(r["text"]) > budget and out:
            break
        out.append(r)
        used += len(r["text"])
    return sorted(out, key=lambda r: r["id"])


def all_passages(doc_id: str) -> list[dict]:
    return [dict(r) for r in db.conn().execute("SELECT id, page, text, lines FROM passages WHERE doc_id=? ORDER BY id", (doc_id,))]


def search_text(doc_id: str, q: str, limit: int = 8, vec: np.ndarray | None = None) -> list[dict]:
    """Most relevant passages, each with its best sentence and the lines to highlight."""
    pats = _patterns(keywords(q))
    if not pats:
        return []
    out = []
    for r in ranked(doc_id, q, vec, limit):
        cover = sum(bool(p.search(r["text"])) for p in pats) / len(pats)
        if vec is None and out and cover < 0.34 and out[0]["coverage"] > 0.6:
            continue
        sents = re.split(r"(?<=[.!?;])\s+(?=[A-Z0-9(“\"'])", r["text"])
        best = max(range(len(sents)), key=lambda i: (sum(bool(p.search(sents[i])) for p in pats), -i))
        lines = json.loads(r["lines"])
        hot = [l[1:] for l in lines if any(p.search(l[0]) for p in pats)]
        out.append({"page": r["page"], "text": r["text"], "best": sents[best], "bboxes": hot or [l[1:] for l in lines[:1]], "coverage": round(cover, 2)})
    return out


def facts(doc_id: str, kind: str, limit: int = 1000) -> list[dict]:
    rows = db.conn().execute("SELECT label, value, context, page, bbox FROM facts WHERE doc_id=? AND kind=? ORDER BY id LIMIT ?", (doc_id, kind, limit))
    return [dict(r) | {"bbox": json.loads(r["bbox"])} for r in rows]


def page_texts(doc_id: str, first: int, last: int) -> list[tuple[int, str]]:
    return [(r["page"], r["text"]) for r in db.conn().execute(
        "SELECT page, text FROM pages WHERE doc_id=? AND page BETWEEN ? AND ? ORDER BY page", (doc_id, first, last))]
