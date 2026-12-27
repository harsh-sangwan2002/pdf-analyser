"""Where the PDFs are kept: a folder here, or a private Vercel Blob store online.

Online, the local folder is only a cache. The browser uploads straight to the store with a short-lived signed address,
because the server accepts requests of a few megabytes at most.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import os
import time
from pathlib import Path
from urllib.parse import quote, urlencode

import httpx2

from . import config

API = "https://vercel.com/api/blob"
KEEP_BYTES = 250 * 2**20  # how much to keep cached online


def path(user_id: int, doc_id: str) -> Path:
    return config.DATA_DIR / "files" / str(user_id) / f"{doc_id}.pdf"


def _name(user_id: int, doc_id: str) -> str:
    return f"files/{user_id}/{doc_id}.pdf"


def _store() -> str:
    return config.BLOB_TOKEN.split("_")[3]


def _head() -> dict:
    return {"Authorization": f"Bearer {config.BLOB_TOKEN}", "x-api-version": "13", "x-vercel-blob-store-id": _store()}


def upload_url(user_id: int, doc_id: str, max_bytes: int, minutes: int = 30) -> str:
    """An address that accepts one PDF, at this name, up to this size, for a while."""
    name = _name(user_id, doc_id)
    r = httpx2.post(f"{API}/signed-token", headers=_head(), timeout=20, json={
        "pathname": name, "operations": ["put"], "validUntil": int((time.time() + minutes * 60) * 1000), "maximumSizeInBytes": max_bytes, "allowedContentTypes": ["application/pdf"]})
    r.raise_for_status()
    t = r.json()
    sign = "\n".join(sorted(["operation=put", f"pathname={name}"]))
    sig = base64.urlsafe_b64encode(hmac.new(t["clientSigningToken"].encode(), sign.encode(), hashlib.sha256).digest()).decode().rstrip("=")
    return f"{API}/?" + urlencode({"pathname": name, "vercel-blob-delegation": t["delegationToken"], "vercel-blob-signature": sig})


def fetch(user_id: int, doc_id: str) -> Path:
    """The file on this machine's disk, downloaded first if need be. FileNotFoundError if there is none."""
    p = path(user_id, doc_id)
    if p.exists():
        if config.BLOB_TOKEN:
            os.utime(p)
        return p
    if not config.BLOB_TOKEN:
        raise FileNotFoundError(p)
    p.parent.mkdir(parents=True, exist_ok=True)
    part = p.with_suffix(f".{os.getpid()}-{time.monotonic_ns()}")
    try:
        with httpx2.stream("GET", f"https://{_store()}.private.blob.vercel-storage.com/{quote(_name(user_id, doc_id))}?cache=0", headers=_head(), timeout=120, follow_redirects=True) as r:
            if r.status_code == 404:
                raise FileNotFoundError(p)
            r.raise_for_status()
            with open(part, "wb") as f:
                for chunk in r.iter_bytes(1 << 20):
                    f.write(chunk)
        os.replace(part, p)
    finally:
        part.unlink(missing_ok=True)
    _tidy(p)
    return p


def _tidy(keep: Path) -> None:
    files = sorted((config.DATA_DIR / "files").rglob("*.pdf"), key=lambda f: f.stat().st_mtime, reverse=True)
    used = 0
    for f in files:
        used += f.stat().st_size
        if used > KEEP_BYTES and f != keep:
            f.unlink(missing_ok=True)


def save(user_id: int, doc_id: str) -> None:
    """Send the local copy to the store, replacing what is there."""
    if not config.BLOB_TOKEN:
        return
    data = path(user_id, doc_id).read_bytes()
    r = httpx2.put(f"{API}/?" + urlencode({"pathname": _name(user_id, doc_id)}), content=data, timeout=180,
                   headers=_head() | {"x-vercel-blob-access": "private", "x-allow-overwrite": "1", "x-add-random-suffix": "0", "x-content-type": "application/pdf"})
    r.raise_for_status()


def delete(user_id: int, doc_id: str) -> None:
    path(user_id, doc_id).unlink(missing_ok=True)
    if config.BLOB_TOKEN:
        r = httpx2.post(f"{API}/delete", headers=_head(), timeout=30, json={"urls": [f"https://{_store()}.private.blob.vercel-storage.com/{_name(user_id, doc_id)}"]})
        r.raise_for_status()
