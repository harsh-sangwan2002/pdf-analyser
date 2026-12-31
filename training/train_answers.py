"""Fine-tunes the small answer model (Qwen3 0.6B) to answer only from the extracts it is given, and packs it for llama.cpp.

    python train_answers.py --minutes 20                      train a LoRA and merge it into out/answer/merged
    python train_answers.py --pack LLAMA_SRC LLAMA_BIN        turn the merged and the original model into .gguf files
    ../backend/.venv/bin/python train_answers.py --compare LLAMA_BIN    ask both models the held-out questions and score them

LLAMA_SRC is the llama.cpp source folder and LLAMA_BIN the folder with its programs. Training needs an Apple silicon Mac.
Scoring runs the site's own checks, so it uses the backend's Python environment.
"""
import argparse
import json
import os
import random
import re
import subprocess
import sys
import time
import urllib.request
from collections import Counter
from pathlib import Path

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE.parent / "backend"))
from app import tuned  # noqa: E402  the site's own prompts

DATA, OUT = HERE / "data", HERE / "out" / "answer"
BASE, REV = "Qwen/Qwen3-0.6B", "c1899de289a04d12100db370d81485cdf75e47ca"
LONGEST = 640  # tokens; longer examples push a Mac with 8 GB into swap


def rows(part):
    return [json.loads(l) for l in (DATA / f"answers_{part}.jsonl").open()]


def base() -> Path:
    from huggingface_hub import snapshot_download
    return Path(snapshot_download(BASE, revision=REV))


def train(minutes: float) -> None:
    # Short bursts on the GPU: macOS stops a program whose bursts hold up the screen
    os.environ.setdefault("MLX_MAX_OPS_PER_BUFFER", "8")
    os.environ.setdefault("MLX_MAX_MB_PER_BUFFER", "16")
    import mlx.core as mx
    import mlx.nn as nn
    import mlx.optimizers as optim
    from mlx.utils import tree_flatten, tree_unflatten
    from mlx_lm.tuner.trainer import default_loss, grad_checkpoint
    from mlx_lm.tuner.utils import linear_to_lora_layers
    from mlx_lm.utils import load, save
    mx.random.seed(3)
    rng = random.Random(3)
    src = base()
    model, tok, config = load(str(src), return_config=True)
    pad, data = tok.eos_token_id, []
    for r in rows("train"):
        s, u, a = (m["content"] for m in r["messages"])
        ask = tok.encode(tuned.chat(s, u), add_special_tokens=False)
        full = ask + tok.encode(a + "<|im_end|>", add_special_tokens=False)
        if len(full) <= LONGEST:
            data.append((full, len(ask)))
    print(f"{len(data)} examples fit", flush=True)
    model.freeze()
    linear_to_lora_layers(model, 14, {"rank": 16, "scale": 2.0, "dropout": 0.0})
    grad_checkpoint(model.layers[0])
    model.train()
    size, peak = 2, 1e-4
    data.sort(key=lambda d: len(d[0]))  # equal lengths together, so little is padding
    batches = [data[i:i + size] for i in range(0, len(data) - size + 1, size)]
    rng.shuffle(batches)
    lr = mx.array(0.0)
    opt = optim.AdamW(learning_rate=lr, weight_decay=0.01)
    step_fn = nn.value_and_grad(model, default_loss)
    mx.set_cache_limit(256 << 20)
    OUT.mkdir(parents=True, exist_ok=True)
    start, shown, n = time.monotonic(), 0.0, 0
    for i, batch in enumerate(batches):
        done = max(i / len(batches), (time.monotonic() - start) / 60 / minutes)
        if done >= 1:
            break
        opt.learning_rate = peak * min(1, (i + 1) / 40) * (1 - done)
        long = 32 * -(-max(len(f) for f, _ in batch) // 32) + 1
        ids = mx.array([f + [pad] * (long - len(f)) for f, _ in batch])
        spans = mx.array([[k, len(f)] for f, k in batch])
        (loss, _), grad = step_fn(model, ids, spans)
        grad, _ = optim.clip_grad_norm(grad, 1.0)
        opt.update(model, grad)
        mx.eval(model.trainable_parameters(), opt.state, loss)
        shown, n = shown + loss.item(), n + 1
        if n == 50:
            print(f"step {i + 1}/{len(batches)}  loss {shown / n:.3f}  {time.monotonic() - start:.0f}s  {mx.get_peak_memory() / 1e9:.1f} GB", flush=True)
            shown, n = 0.0, 0
            mx.save_safetensors(str(OUT / "lora.safetensors"), dict(tree_flatten(model.trainable_parameters())))  # in case it is cut short
    model.eval()
    model.update_modules(tree_unflatten([(k, m.fuse()) for k, m in model.named_modules() if hasattr(m, "fuse")]))
    save(OUT / "merged", str(src), model, tok, config, donate_model=False)
    print("saved", OUT / "merged", sum(v.size for _, v in tree_flatten(model.parameters())))


def pack(src: Path, bin: Path) -> None:
    for name, folder in (("original", base()), ("tuned", OUT / "merged")):
        if name == "original" and all((OUT / f"original-{kind}.gguf").exists() for kind in ("Q8_0", "Q4_K_M")):
            continue  # it never changes
        full = OUT / f"{name}-f16.gguf"
        subprocess.run([sys.executable, str(src / "convert_hf_to_gguf.py"), str(folder), "--outtype", "f16", "--outfile", str(full)], check=True, stdout=subprocess.DEVNULL)
        for kind in ("Q8_0", "Q4_K_M"):
            subprocess.run([str(bin / "llama-quantize"), str(full), str(OUT / f"{name}-{kind}.gguf"), kind], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        full.unlink()


def words(s: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", s.lower().replace(",", ""))


def overlap(a: str, b: str) -> float:
    x, y = words(a), words(b)
    same = sum((Counter(x) & Counter(y)).values())
    return 2 * same / (len(x) + len(y)) if same else 0.0


def ask(port: int, system: str, user: str) -> str:
    body = {"prompt": tuned.chat(system, user), "n_predict": 160, "temperature": 0, "stop": ["<|im_end|>"], "cache_prompt": False}
    req = urllib.request.Request(f"http://127.0.0.1:{port}/completion", json.dumps(body).encode(), {"Content-Type": "application/json"})
    return json.load(urllib.request.urlopen(req, timeout=120))["content"].strip()


def compare(bin: Path, names: list[str], each: int) -> None:
    from concurrent.futures import ThreadPoolExecutor
    from app import prompts
    rng, chosen = random.Random(5), []
    test = rows("test")
    for task, n in (("answer", each * 2), ("unknown", each)):
        chosen += rng.sample([r for r in test if r["task"] == task and len(r["messages"][1]["content"]) < 3600], n)
    results = {}
    for name in names:
        server = subprocess.Popen([str(bin / "llama-server"), "-m", str(OUT / f"{name}.gguf"), "--port", "8797", "-c", "8192", "-np", "4"],
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            for _ in range(120):
                try:
                    urllib.request.urlopen("http://127.0.0.1:8797/health", timeout=2)
                    break
                except OSError:
                    time.sleep(0.5)
            with ThreadPoolExecutor(4) as pool:
                got = list(pool.map(lambda r: ask(8797, r["messages"][0]["content"], r["messages"][1]["content"]), chosen))
        finally:
            server.terminate()
            server.wait()
        no = lambda s: "does not say" in s.lower()
        known = [(r, g) for r, g in zip(chosen, got) if r["task"] == "answer"]
        blank = [g for r, g in zip(chosen, got) if r["task"] == "unknown"]
        made_up = [bool(prompts.invented(g, prompts.figures(r["messages"][1]["content"]))) for r, g in known]
        results[name] = {
            "match with the written answer": round(sum(overlap(g, r["messages"][2]["content"]) for r, g in known) / len(known), 3),
            "answered when it could": round(sum(not no(g) for _, g in known) / len(known), 3),
            "said so when the text has no answer": round(sum(map(no, blank)) / len(blank), 3),
            "answers with a figure not in the text": round(sum(made_up) / len(made_up), 3),
        }
        print(name, json.dumps(results[name], indent=2), flush=True)
        (OUT / f"{name}.sample.json").write_text(json.dumps([[r["task"], r["messages"][1]["content"], r["messages"][2]["content"], g] for r, g in zip(chosen, got)], indent=1))
    (HERE / "out" / "answer_results.json").write_text(json.dumps({"held-out questions": len(chosen), "models": results}, indent=2))


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--minutes", type=float, default=20)
    ap.add_argument("--pack", nargs=2, type=Path, metavar=("LLAMA_SRC", "LLAMA_BIN"))
    ap.add_argument("--compare", type=Path, metavar="LLAMA_BIN")
    ap.add_argument("--models", nargs="+", default=["original-Q8_0", "tuned-Q8_0", "tuned-Q4_K_M"])
    ap.add_argument("--each", type=int, default=40)
    a = ap.parse_args()
    pack(*a.pack) if a.pack else compare(a.compare, a.models, a.each) if a.compare else train(a.minutes)
