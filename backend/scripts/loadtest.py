"""Simulate many people using the site at once, and check that every answer is right.

    .venv/bin/python -m scripts.loadtest --users 150 --url http://127.0.0.1:8000

Each user signs up, uploads a statement, waits for it, then asks, filters, searches and opens the PDF.
Creates throwaway accounts, so point it at a test instance (set DATA_DIR to an empty folder).
"""
import argparse
import asyncio
import json
import random
import tempfile
import time
import uuid
from collections import defaultdict
from pathlib import Path

import httpx

from tests import make_pdfs as mk

times: dict[str, list[float]] = defaultdict(list)
errors: list[str] = []


async def call(c, label, method, url, **kw):
    t = time.perf_counter()
    try:
        r = await c.request(method, url, **kw)
    except httpx.HTTPError as e:
        errors.append(f"{label}: {e!r}")
        raise
    times[label].append((time.perf_counter() - t) * 1000)
    if r.status_code >= 400:
        errors.append(f"{label}: HTTP {r.status_code} {r.text[:120]}")
        r.raise_for_status()
    return r


async def user(url, files, rounds, limits):
    pdf, txns = random.choice(files)
    async with httpx.AsyncClient(base_url=url, timeout=60, limits=limits) as c:
        await call(c, "sign up", "POST", "/api/register", json={"email": f"{uuid.uuid4().hex}@load.test", "password": "load test pw"})
        t = time.perf_counter()
        d = (await call(c, "upload", "PUT", "/api/documents", params={"name": "s.pdf"}, content=pdf)).json()
        base = f"/api/documents/{d['id']}"
        while d["status"] in ("queued", "processing"):
            await asyncio.sleep(0.4)
            d = (await call(c, "status poll", "GET", base)).json()
        times["upload to ready"].append((time.perf_counter() - t) * 1000)
        assert d["status"] == "ready" and d["meta"]["statement"]["count"] == len(txns), d
        for _ in range(rounds):
            who, credit = random.choice(mk.PEOPLE), random.random() < 0.5
            want = sum(x.amount for x in txns if x.credit == credit and who in "".join(x.lines))
            r = await call(c, "ask", "POST", base + "/ask", json={"question": f"{'credits from' if credit else 'debits to'} {who.title()}"})
            f = json.loads(r.text.split("data: ")[1])["answer"]["filters"]
            s = (await call(c, "filter", "GET", base + "/transactions", params=f)).json()["summary"]
            if s["sum_in" if credit else "sum_out"] != want:
                errors.append(f"WRONG TOTAL for {who}")
            await call(c, "people", "GET", base + "/people")
            await call(c, "pdf chunk", "GET", base + "/file", headers={"Range": "bytes=0-65535"})
            await asyncio.sleep(random.uniform(0.2, 1.0))


async def main():
    a = argparse.ArgumentParser()
    a.add_argument("--url", default="http://127.0.0.1:8000")
    a.add_argument("--users", type=int, default=150)
    a.add_argument("--rounds", type=int, default=8)
    a.add_argument("--rows", type=int, default=300, help="transactions per statement")
    o = a.parse_args()
    files = []
    with tempfile.TemporaryDirectory() as tmp:
        for seed in range(5):
            t = mk.make_txns(o.rows, seed)
            p = Path(tmp) / f"{seed}.pdf"
            (mk.hdfc_style if seed % 2 else mk.sbi_style)(p, t)
            files.append((p.read_bytes(), t))
    limits = httpx.Limits(max_connections=6)  # what a browser opens per site
    start = time.perf_counter()
    done = await asyncio.gather(*(user(o.url, files, o.rounds, limits) for _ in range(o.users)), return_exceptions=True)
    took = time.perf_counter() - start
    n = sum(len(v) for k, v in times.items() if k != "upload to ready")
    print(f"{o.users} users at once, {o.rows} transactions each: {n} requests in {took:.1f}s ({n / took:.0f}/s)")
    print(f"{'':16}{'count':>7}{'median':>10}{'95%':>10}{'worst':>10}")
    for k, v in times.items():
        v.sort()
        print(f"{k:16}{len(v):7}{v[len(v) // 2]:8.0f}ms{v[int(len(v) * .95)]:8.0f}ms{v[-1]:8.0f}ms")
    failed = [repr(x) for x in done if isinstance(x, BaseException)]
    print(f"users who failed: {len(failed)}, errors: {len(errors)}", *sorted(set(errors + failed))[:8], sep="\n  ")


if __name__ == "__main__":
    asyncio.run(main())
