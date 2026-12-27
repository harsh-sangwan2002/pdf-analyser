"""Downloads public question-and-answer data and turns it into training sets for the search and answer models.

Questions, answers and evidence were all written by people:
  MultiDoc2Dial  questions about government web pages, with the passage that answers each one
  Dolly 15k      questions about a supplied text, and summaries (CC BY-SA 3.0)
  SQuAD 2.0      questions about Wikipedia paragraphs (CC BY-SA 4.0)

Documents are split into train and test by document, so nothing in the test set was seen in training.

    python prepare.py [folder that already holds the downloads]
"""
import hashlib
import json
import random
import re
import sys
import urllib.request
import zipfile
from pathlib import Path

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE.parent / "backend"))
from app import tuned  # noqa: E402

RAW, OUT = Path(sys.argv[1]) if len(sys.argv) > 1 else HERE / "raw", HERE / "data"
SOURCES = {
    "md2d/m.zip": "https://doc2dial.github.io/multidoc2dial/file/multidoc2dial.zip",
    "dolly/d.jsonl": "https://huggingface.co/datasets/databricks/databricks-dolly-15k/resolve/main/databricks-dolly-15k.jsonl",
    "squad/train.json": "https://rajpurkar.github.io/SQuAD-explorer/dataset/train-v2.0.json",
}
rng = random.Random(7)


def held_out(key: str) -> bool:
    return int(hashlib.sha256(key.encode()).hexdigest(), 16) % 100 < 15


def cut(sections: list[tuple[int, int, str]], target=350, cap=900) -> list[tuple[int, int, str]]:
    """Passages the size the site uses: whole sections joined until long enough."""
    out, start, end, buf = [], 0, 0, ""
    for a, b, t in sections:
        t = " ".join(t.split())
        if buf and (len(buf) >= target or len(buf) + len(t) > cap):
            out.append((start, end, buf)); buf = ""
        if not buf:
            start = a
        buf, end = f"{buf} {t}".strip(), b
    return out + ([(start, end, buf)] if buf else [])


def grounded(reply: str, evidence: str) -> bool:
    """Real answers reuse the evidence's words. Chat such as "Okay, we can take care of that" does not."""
    words = {w[:6] for w in re.findall(r"[a-z]{4,}|\d+", reply.lower())}
    have = {w[:6] for w in re.findall(r"[a-z]{4,}|\d+", evidence.lower())}
    return len(words) >= 4 and len(words & have) / len(words) >= 0.5 and not re.search(r"\b(I will|I'll|let me|we can go|I have|I am|I'm)\b", reply)


def main() -> None:
    for name, url in SOURCES.items():
        path = RAW / name
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            print("Downloading", url, flush=True)
            urllib.request.urlretrieve(url, path)
    OUT.mkdir(exist_ok=True)
    z = zipfile.ZipFile(RAW / "md2d/m.zip")
    load = lambda n: json.loads(z.read(f"multidoc2dial/multidoc2dial_{n}.json"))

    docs = {}
    for domain in load("doc")["doc_data"].values():
        for d in domain.values():
            secs = {s["id_sec"]: (s["start_sec"], s["end_sec"], s["text_sec"]) for s in d["spans"].values()}
            docs[d["doc_id"]] = {"passages": cut(sorted(secs.values())), "spans": d["spans"]}

    def gold(doc: str, refs) -> int | None:
        """The passage that holds most of the evidence."""
        hits: dict[int, int] = {}
        for r in refs:
            if r["doc_id"] != doc or r["id_sp"] not in docs[doc]["spans"]:
                continue
            at = docs[doc]["spans"][r["id_sp"]]["start_sp"]
            for i, (a, b, _) in enumerate(docs[doc]["passages"]):
                if a <= at < b:
                    hits[i] = hits.get(i, 0) + 1
        return max(hits, key=hits.get) if hits else None

    def context(doc: str, g: int, budget: int) -> list[tuple[int, str]]:
        """The right passage among others from the same document, in reading order, as the site shows them."""
        ps = docs[doc]["passages"]
        others = [i for i in range(len(ps)) if i != g]
        rng.shuffle(others)
        keep, used = [g], len(ps[g][2])
        for i in others:
            if used + len(ps[i][2]) <= budget:
                keep.append(i); used += len(ps[i][2])
        return [(1 + i // 3, ps[i][2]) for i in sorted(keep)]

    search, answers = {"train": [], "test": []}, {"train": [], "test": []}
    chat = lambda system, user, reply: {"messages": [{"role": "system", "content": system}, {"role": "user", "content": user}, {"role": "assistant", "content": reply}]}
    for split in ("dial_train", "dial_validation"):
        for domain in load(split)["dial_data"].values():
            for dial in domain:
                for u, a in zip(dial["turns"], dial["turns"][1:]):
                    refs = a["references"] or u["references"]
                    if u["role"] != "user" or a["role"] != "agent" or not refs or len(u["utterance"].split()) < 5:
                        continue
                    doc = refs[0]["doc_id"]
                    if doc not in docs or (g := gold(doc, refs)) is None:
                        continue
                    part, q = "test" if held_out(doc) else "train", u["utterance"].strip()
                    search[part].append({"doc": doc, "q": q, "gold": g})
                    reply = a["utterance"].strip()
                    # later turns lean on the conversation, so only opening questions are used for answers
                    if u["turn_id"] == 1 and a["da"] == "respond_solution" and not reply.endswith("?") and grounded(reply, docs[doc]["passages"][g][2]):
                        budget = rng.choice((900, 1600, 2400))
                        reply = reply[0].upper() + reply[1:] + ("" if reply[-1] in ".!" else ".")
                        answers[part].append(chat(tuned.ANSWER, tuned.answer_user(context(doc, g, budget), q), reply) | {"task": "answer"})
                        if rng.random() < 0.22:  # the same kind of question, asked of a document that does not cover it
                            while held_out(other := rng.choice(list(docs))) != held_out(doc) or other.split("#")[0] == doc.split("#")[0]:
                                pass
                            ctx = context(other, rng.randrange(len(docs[other]["passages"])), budget)
                            answers[part].append(chat(tuned.ANSWER, tuned.answer_user(ctx, q), tuned.UNKNOWN) | {"task": "unknown"})

    for line in (RAW / "dolly/d.jsonl").read_text().splitlines():
        r = json.loads(line)
        text, q, reply = (re.sub(r"\s*\[\d+\]", "", r[k]).strip() for k in ("context", "instruction", "response"))
        if not (200 < len(text) < 3200 and 20 < len(reply) < 500):
            continue
        part = "test" if held_out(text) else "train"
        if r["category"] == "summarization" and re.search(r"summar|describe|what is this|about", q, re.I):
            answers[part].append(chat(tuned.SUMMARY, tuned.extracts([(1, text)]), reply) | {"task": "summary"})
        elif r["category"] in ("closed_qa", "summarization", "information_extraction") and q.endswith("?"):
            answers[part].append(chat(tuned.ANSWER, tuned.answer_user([(1, text)], q), reply) | {"task": "answer"})

    squad = []
    for art in json.loads((RAW / "squad/train.json").read_text())["data"]:
        for p in art["paragraphs"]:
            qs = [q["question"].strip() for q in p["qas"] if not q["is_impossible"] and 4 <= len(q["question"].split()) <= 12]
            if len(qs) >= 3:
                squad.append((art["title"], p["context"], qs[:3]))
        ps = [" ".join(p["context"].split())[:900] for p in art["paragraphs"]]
        docs[art["title"]] = {"passages": [(0, 0, t) for t in ps], "spans": {}}
    for title, text, qs in rng.sample(squad, 700):
        answers["test" if held_out(title) else "train"].append(chat(tuned.ASK, tuned.extracts([(1, text)]), "\n".join(qs)) | {"task": "ask"})
    for art in json.loads((RAW / "squad/train.json").read_text())["data"]:
        pairs = [(i, q["question"].strip()) for i, p in enumerate(art["paragraphs"]) for q in p["qas"] if not q["is_impossible"]]
        for i, q in rng.sample(pairs, min(12, len(pairs))):
            search["test" if held_out(art["title"]) else "train"].append({"doc": art["title"], "q": q, "gold": i})

    used = {r["doc"] for part in search.values() for r in part}
    (OUT / "passages.json").write_text(json.dumps({k: [p[2] for p in v["passages"]] for k, v in docs.items() if k in used}))
    for name, sets in (("search", search), ("answers", answers)):
        for part, rows in sets.items():
            rng.shuffle(rows)
            (OUT / f"{name}_{part}.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
            print(name, part, len(rows), {t: sum(r.get("task") == t for r in rows) for t in {r.get("task") for r in rows}})


if __name__ == "__main__":
    main()
