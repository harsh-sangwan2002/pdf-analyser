"""Fine-tunes the search model so that questions land near the passage that answers them, then exports it for the site.

    python train_search.py            train, export to out/search, and compare with the original
    python train_search.py --compare  only compare
"""
import argparse
import json
import random
import shutil
import sys
import time
from pathlib import Path

import numpy as np

HERE = Path(__file__).parent
DATA, OUT = HERE / "data", HERE / "out" / "search"
BASE, REV = "BAAI/bge-small-en-v1.5", "5c38ec7c405ec4b44b94cc5a9bb96e735b38267a"
ASK = "Represent this sentence for searching relevant passages: "
ORIGINAL = HERE.parent / "models" / "embed"  # what the site used before


def rows(part):
    return [json.loads(l) for l in (DATA / f"search_{part}.jsonl").open()]


def train(minutes: float) -> None:
    import torch
    from sentence_transformers import SentenceTransformer
    rng = random.Random(3)
    torch.manual_seed(3)
    passages, data = json.loads((DATA / "passages.json").read_text()), rows("train")
    device = "mps" if torch.backends.mps.is_available() else "cuda" if torch.cuda.is_available() else "cpu"
    model = SentenceTransformer(BASE, revision=REV, device=device)
    model.max_seq_length = 144
    size, lr = 16, 3e-5  # fits a Mac with 8 GB of memory
    steps = len(data) // size
    bert = model[0].auto_model  # only the upper half learns: half the memory, and the general language knowledge below stays put
    for part in (bert.embeddings, *bert.encoder.layer[:6]):
        part.requires_grad_(False)
    opt = torch.optim.AdamW([p for p in model.parameters() if p.requires_grad], lr=lr, weight_decay=0.01)
    model.train()
    start, seen, step = time.monotonic(), 0.0, 0
    rng.shuffle(data)
    for step in range(steps):
        done = max(step / steps, (time.monotonic() - start) / 60 / minutes)
        if done >= 1:
            break
        for g in opt.param_groups:
            g["lr"] = lr * min(1, (step + 1) / 80) * (1 - done)
        batch = data[step * size:(step + 1) * size]
        # one wrong passage from the same document each: that is the choice the site has to get right
        wrong = [passages[r["doc"]][rng.choice([i for i in range(len(passages[r["doc"]])) if i != r["gold"]] or [r["gold"]])] for r in batch]
        texts = [ASK + r["q"] for r in batch] + [passages[r["doc"]][r["gold"]] for r in batch] + wrong
        enc = model.tokenizer(texts, padding="max_length", truncation=True, max_length=144, return_tensors="pt")  # one shape, so memory is reused
        feats = {k: v.to(device) for k, v in enc.items()}
        emb = torch.nn.functional.normalize(model(feats)["sentence_embedding"], dim=1)
        q, p = emb[:len(batch)], emb[len(batch):]
        scores = q @ p.T * 20
        # the same passage can answer two questions in a batch; do not count it as wrong
        same = torch.tensor([[a == b and i != j for j, b in enumerate(texts[len(batch):])] for i, a in enumerate(texts[len(batch):2 * len(batch)])], device=device)
        loss = torch.nn.functional.cross_entropy(scores.masked_fill(same, -1e4), torch.arange(len(batch), device=device))
        opt.zero_grad(); loss.backward()
        torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0)
        opt.step()
        seen += loss.item()
        if step % 50 == 49:
            if device == "mps":
                torch.mps.empty_cache()
            print(f"step {step + 1}/{steps}  loss {seen / 50:.3f}  {time.monotonic() - start:.0f}s", flush=True)
            seen = 0.0
    model.save(str(HERE / "out" / "search_weights"))  # first, so a failed export costs nothing
    export(model)


def export(model) -> None:
    import torch
    from onnxruntime.quantization import QuantType, quantize_dynamic
    shutil.rmtree(OUT, ignore_errors=True)
    (OUT / "onnx").mkdir(parents=True)
    bert = model[0].auto_model.cpu().eval()

    class Net(torch.nn.Module):
        def __init__(self):
            super().__init__()
            self.bert = bert

        def forward(self, input_ids, attention_mask, token_type_ids):
            return self.bert(input_ids=input_ids, attention_mask=attention_mask, token_type_ids=token_type_ids).last_hidden_state

    x = torch.ones((2, 16), dtype=torch.long)
    names = ["input_ids", "attention_mask", "token_type_ids"]
    full = OUT / "full.onnx"
    bert.requires_grad_(False)
    torch.onnx.export(Net(), (x, x, x * 0), str(full), input_names=names, output_names=["last_hidden_state"], opset_version=17, dynamo=False,
                      dynamic_axes={n: {0: "batch", 1: "length"} for n in [*names, "last_hidden_state"]})
    quantize_dynamic(str(full), str(OUT / "onnx" / "model_int8.onnx"), weight_type=QuantType.QInt8)
    full.unlink()
    model.tokenizer.backend_tokenizer.save(str(OUT / "tokenizer.json"))
    print("Saved", OUT, f"{(OUT / 'onnx' / 'model_int8.onnx').stat().st_size / 1e6:.0f} MB")


def load(root: Path):
    """The same steps as Embedder in backend/app/brain.py."""
    import onnxruntime as ort
    from tokenizers import Tokenizer
    tok = Tokenizer.from_file(str(root / "tokenizer.json"))
    tok.enable_truncation(320); tok.enable_padding()
    net = ort.InferenceSession(str(root / "onnx" / "model_int8.onnx"), providers=["CPUExecutionProvider"])

    def embed(texts):
        order, out = sorted(range(len(texts)), key=lambda i: len(texts[i])), np.zeros((len(texts), 384), np.float32)
        for i in range(0, len(order), 32):
            part = order[i:i + 32]
            enc = tok.encode_batch([texts[j] for j in part])
            ids, mask = np.array([e.ids for e in enc]), np.array([e.attention_mask for e in enc])
            v = net.run(None, {"input_ids": ids, "attention_mask": mask, "token_type_ids": np.zeros_like(ids)})[0][:, 0]
            out[part] = v / np.linalg.norm(v, axis=1, keepdims=True)
        return out
    return embed


def compare() -> dict:
    """On documents never seen in training: how often is the right passage first, or in the first three or five?"""
    passages, rng = json.loads((DATA / "passages.json").read_text()), random.Random(1)
    sets = {"public-service pages": [r for r in rows("test") if "#" in r["doc"]], "encyclopedia articles": [r for r in rows("test") if "#" not in r["doc"]]}
    sets = {k: rng.sample([r for r in v if len(passages[r["doc"]]) >= 5], 400) for k, v in sets.items()}
    result = {}
    for name, root in (("original", ORIGINAL), ("fine-tuned", OUT)):
        embed = load(root)
        docs = {r["doc"] for v in sets.values() for r in v}
        index = {d: embed(passages[d]) for d in docs}
        for k, v in sets.items():
            q = embed([ASK + r["q"] for r in v])
            ranks = [int((index[r["doc"]] @ q[i] > index[r["doc"]][r["gold"]] @ q[i]).sum()) for i, r in enumerate(v)]
            result[f"{name}, {k}"] = {f"top {n}": round(100 * sum(x < n for x in ranks) / len(ranks), 1) for n in (1, 3, 5)}
            print(f"{name:11} {k:22} {result[f'{name}, {k}']}", flush=True)
    (HERE / "out" / "search_results.json").write_text(json.dumps(result, indent=2))
    return result


if __name__ == "__main__":
    a = argparse.ArgumentParser()
    a.add_argument("--compare", action="store_true")
    a.add_argument("--minutes", type=float, default=12, help="stop training after this long")
    a = a.parse_args()
    if not a.compare:
        train(a.minutes)
    compare()
    sys.exit(0)
