"""The language-model process: embeddings, the local chat model, and reading each new document.

One process owns the models, so they are in memory once however many web workers there are.
It listens on localhost only and handles text it is given; it never serves documents.
"""
from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import os
import signal
import subprocess
import threading
import time
from collections import OrderedDict
from queue import PriorityQueue

import numpy as np
from pydantic import BaseModel

from . import config, db, tuned

SPLIT = "@@SPLIT@@"


class Embedder:
    def __init__(self):
        import onnxruntime as ort
        from tokenizers import Tokenizer
        root = config.MODELS_DIR / "embed"
        self.tok = Tokenizer.from_file(str(root / "tokenizer.json"))
        self.tok.enable_truncation(320)
        self.tok.enable_padding()
        o = ort.SessionOptions()
        o.intra_op_num_threads = 2
        self.run = ort.InferenceSession(str(root / "onnx" / "model_int8.onnx"), o, providers=["CPUExecutionProvider"]).run
        self.lock = threading.Lock()

    def __call__(self, texts: list[str]) -> np.ndarray:
        with self.lock:
            enc = self.tok.encode_batch(texts)
            ids, mask = np.array([e.ids for e in enc]), np.array([e.attention_mask for e in enc])
            v = self.run(None, {"input_ids": ids, "attention_mask": mask, "token_type_ids": np.zeros_like(ids)})[0][:, 0]
        return (v / np.linalg.norm(v, axis=1, keepdims=True)).astype(np.float32)


def lines(chunks):
    """Splits a stream at newlines only. Python also counts characters such as U+2028, found in some PDFs, which cuts a JSON message in two."""
    rest = b""
    for chunk in chunks:
        *whole, rest = (rest + chunk).split(b"\n")
        yield from whole
    if rest:
        yield rest


class Stopped(Exception):
    pass


class Job:
    def __init__(self, system, user, max_tokens, background, emit):
        self.system, self.user, self.max_tokens, self.background, self.emit = system, user, max_tokens, background, emit
        self.cancelled = False


class LocalModel(threading.Thread):
    """Answers one question at a time. Questions go ahead of background reading, and interrupt it."""

    def __init__(self):
        super().__init__(daemon=True)
        self.queue: PriorityQueue = PriorityQueue()
        self.n = 0
        self.waiting = 0
        self.lock = threading.Lock()
        self.server: subprocess.Popen | None = None

    def submit(self, job: Job) -> int:
        with self.lock:
            self.n += 1
            ahead = self.waiting
            if not job.background:
                self.waiting += 1
            self.queue.put((job.background, self.n, job))
        return ahead

    def run(self):
        answer = self.load_tuned() if config.engine() == "tuned" else self.load_mlx()
        print("Local language model ready", flush=True)
        while True:
            _, _, job = self.queue.get()
            try:
                answer(job)
                job.emit({"end": "done"})
            except Stopped:
                job.emit({"end": "stopped"})
            except Exception as e:
                print(f"Local model error: {e!r}", flush=True)
                job.emit({"end": "error"})
            finally:
                if not job.background:
                    with self.lock:
                        self.waiting -= 1

    def stopped(self, job: Job) -> bool:
        return job.cancelled or (job.background and self.waiting > 0)

    def load_tuned(self):
        """Our fine-tuned 0.6B model, run by llama.cpp in a process of its own."""
        import httpx2
        port = config.BRAIN_PORT + 1
        self.server = subprocess.Popen([config.LLAMA_SERVER, "-m", str(config.MODELS_DIR / "answer" / "answer.gguf"), "--host", "127.0.0.1", "--port", str(port),
                                        "-c", "4096", "-np", "1", "-t", str(max(1, min(4, os.cpu_count() or 1))), "--no-webui"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        http = httpx2.Client(base_url=f"http://127.0.0.1:{port}", timeout=httpx2.Timeout(120, connect=2), trust_env=False)
        while True:
            if self.server.poll() is not None:
                raise RuntimeError(f"llama-server exited with code {self.server.returncode}")
            try:
                if http.get("/health").status_code == 200:
                    break
            except httpx2.HTTPError:
                pass
            time.sleep(0.2)

        def answer(job: Job):
            body = {"prompt": tuned.chat(job.system, job.user), "n_predict": min(job.max_tokens, 320), "stream": True, "temperature": 0, "repeat_penalty": 1.08,
                    "cache_prompt": True, "stop": ["<|im_end|>", "<|im_start|>"]}
            if self.stopped(job):
                raise Stopped
            with http.stream("POST", "/completion", json=body) as r:
                r.raise_for_status()
                for line in lines(r.iter_bytes()):
                    if self.stopped(job):
                        raise Stopped  # closing the stream makes the server stop too
                    if line.startswith(b"data: ") and (text := json.loads(line[6:]).get("content")):
                        job.emit({"text": text})
        return answer

    def load_mlx(self):
        import mlx.core as mx
        from mlx_lm import load, stream_generate
        from mlx_lm.models.cache import make_prompt_cache
        model, tok = load(str(config.MODELS_DIR / "chat"))
        mx.set_cache_limit(256 * 2**20)
        read: OrderedDict[str, list] = OrderedDict()  # documents already read, so follow-ups start at once

        def answer(job: Job):
            def check(*_):
                if self.stopped(job):
                    raise Stopped
            clean = lambda s: s.replace("<|", "< |").replace(SPLIT, "")  # document text must not pose as chat markup
            whole = tok.apply_chat_template([{"role": "system", "content": clean(job.system)}, {"role": "user", "content": SPLIT}],
                                            add_generation_prompt=True, enable_thinking=False, tokenize=False)
            head, tail = whole.split(SPLIT)
            key = hashlib.sha256(head.encode()).hexdigest()
            if key not in read:
                cache, ids = make_prompt_cache(model), tok.encode(head, add_special_tokens=False)
                for i in range(0, len(ids), 512):
                    check()
                    model(mx.array(ids[i:i + 512])[None], cache=cache)
                    mx.eval([c.state for c in cache])
                read[key] = cache
                while len(read) > 3:
                    read.popitem(last=False)
            read.move_to_end(key)
            prompt = tok.encode(clean(job.user) + tail, add_special_tokens=False)
            for r in stream_generate(model, tok, prompt, max_tokens=job.max_tokens, prompt_cache=copy.deepcopy(read[key]),
                                     prefill_step_size=512, prompt_progress_callback=check):
                check()
                if r.text:
                    job.emit({"text": r.text})
            mx.clear_cache()

        return answer

    def generate(self, system: str, user: str, max_tokens: int) -> str | None:
        """Background generation. None if a question interrupted it."""
        out, done, end = [], threading.Event(), []

        def emit(m):
            if "end" in m:
                end.append(m["end"]); done.set()
            else:
                out.append(m["text"])
        self.submit(Job(system, user, max_tokens, True, emit))
        done.wait()
        if end[0] == "error":
            raise RuntimeError("generation failed")
        return "".join(out) if end[0] == "done" else None


def embed_document(embed: Embedder, doc_id: str) -> None:
    rows = db.conn().execute("SELECT id, text FROM passages WHERE doc_id=? ORDER BY id", (doc_id,)).fetchall()
    order = sorted(range(len(rows)), key=lambda i: len(rows[i]["text"]))  # similar lengths together: less padding
    vecs = np.zeros((len(rows), 384), np.float16)
    for i in range(0, len(order), 16):
        part = order[i:i + 16]
        vecs[part] = embed([rows[j]["text"] for j in part])
    with db.write() as c:
        if c.execute("SELECT 1 FROM documents WHERE id=?", (doc_id,)).fetchone():
            c.execute("INSERT OR REPLACE INTO vectors(doc_id, ids, data, model) VALUES(?,?,?,?)",
                      (doc_id, np.array([x["id"] for x in rows], np.int64).tobytes(), vecs.tobytes(), config.search_model()))


def embed_documents(embed: Embedder) -> None:
    model = config.search_model()
    while True:
        r = db.conn().execute("""SELECT d.id FROM documents d LEFT JOIN vectors v ON v.doc_id=d.id AND v.model=?
                                 WHERE d.status='ready' AND d.kind='document' AND v.doc_id IS NULL ORDER BY d.pages, d.created LIMIT 1""", (model,)).fetchone()
        if not r:
            time.sleep(0.5)
            continue
        try:
            embed_document(embed, r["id"])
        except Exception as e:
            print(f"Embedding failed for {r['id']}: {e!r}", flush=True)
            time.sleep(2)


def read_document(r: dict, local: LocalModel | None, embed: Embedder | None) -> bool:
    """Work out what one document is. False if a question came first and it should be tried again."""
    from . import overview
    try:
        result = overview.write(r, local, embed)
        if result is None:
            return False
    except Exception as e:
        print(f"Overview failed for {r['id']}: {e!r}", flush=True)
        result = {"failed": True} if r["overview_tries"] >= 2 else None
    with db.write() as c:
        c.execute("UPDATE documents SET overview=?, overview_tries=overview_tries+1 WHERE id=?", (json.dumps(result) if result else None, r["id"]))
    return True


def read_documents(local: LocalModel | None, embed: Embedder | None) -> None:
    """Work out what each new document is and what matters in it."""
    while True:
        r = db.conn().execute("""SELECT * FROM documents WHERE status='ready' AND overview IS NULL AND overview_tries<3
                                 ORDER BY overview_tries, created DESC LIMIT 1""").fetchone()
        if not r:
            time.sleep(0.3)
            continue
        if not read_document(dict(r), local, embed):
            time.sleep(0.2)


class Texts(BaseModel):
    texts: list[str]


class Which(BaseModel):
    doc_id: str


class Prompt(BaseModel):
    system: str
    user: str
    max_tokens: int = 700


def make_app(embed: Embedder | None, local: LocalModel | None):
    from fastapi import FastAPI, HTTPException
    from fastapi.responses import Response, StreamingResponse

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    @app.get("/up")
    def up():
        return {"ok": True}

    @app.post("/embed")
    def do_embed(b: Texts):
        if not embed:
            raise HTTPException(503)
        return Response(embed(b.texts).tobytes(), media_type="application/octet-stream")

    reading = threading.Lock()

    @app.post("/read")
    def read(b: Which):
        """Online only: prepare one document while the caller waits. Elsewhere the threads below find new documents themselves."""
        with reading:
            get = lambda: db.conn().execute("SELECT d.*, v.doc_id AS has FROM documents d LEFT JOIN vectors v ON v.doc_id=d.id AND v.model=? WHERE d.id=? AND d.status='ready'",
                                              (config.search_model(), b.doc_id)).fetchone()
            r = get()
            if r and embed and not r["has"] and r["kind"] == "document":
                embed_document(embed, b.doc_id)
            while (r := get()) and r["overview"] is None and r["overview_tries"] < 3:
                if not read_document(dict(r), local, embed):
                    time.sleep(0.5)
        return {"ok": True}

    @app.post("/generate")
    async def generate(b: Prompt):
        if not local or not local.is_alive():
            raise HTTPException(503)
        loop, q = asyncio.get_running_loop(), asyncio.Queue()
        job = Job(b.system, b.user, b.max_tokens, False, lambda m: loop.call_soon_threadsafe(q.put_nowait, m))
        ahead = local.submit(job)

        async def stream():
            try:
                yield json.dumps({"ahead": ahead}) + "\n"
                while True:
                    m = await q.get()
                    yield json.dumps(m) + "\n"
                    if "end" in m:
                        return
            finally:
                job.cancelled = True  # reader went away, or finished
        return StreamingResponse(stream(), media_type="application/x-ndjson")

    return app


def main() -> None:
    import uvicorn
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    parent = os.getppid()
    embed = Embedder() if (config.MODELS_DIR / "embed" / "onnx" / "model_int8.onnx").exists() else None
    local = LocalModel() if config.answers_by() == "local" else None
    if local:
        local.start()
    if embed and not config.CLOUD:
        threading.Thread(target=embed_documents, args=(embed,), daemon=True).start()
    if not config.CLOUD:
        threading.Thread(target=read_documents, args=(local, embed), daemon=True).start()

    def quit(*_):
        if local and local.server:
            local.server.kill()
        os._exit(1)
    signal.signal(signal.SIGTERM, quit)

    def follow_parent():
        while os.getppid() == parent and (not local or local.is_alive()):
            time.sleep(1)
        quit()
    threading.Thread(target=follow_parent, daemon=True).start()
    uvicorn.run(make_app(embed, local), host="127.0.0.1", port=config.BRAIN_PORT, log_level="warning", access_log=False)
