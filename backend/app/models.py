"""Downloads the models the site runs itself. `python -m app.models`

The search model is our own fine-tuned version (see training/). Both are published as a release of this repository.
"""
import hashlib
import os
import platform
import shutil
import sys
import urllib.request

from . import config

RELEASE = os.environ.get("MODELS_URL", "https://github.com/harsh-sangwan2002/pdf-analyser/releases/download/models-1")
VERSION = "tuned-1"
FILES = {  # where it goes: (name in the release, SHA-256)
    "embed/onnx/model_int8.onnx": ("search-int8.onnx", "269bc04056a11293ec88bfb5db74e2b3618c7c2eea888fa631173faa85a7f014"),
    "embed/tokenizer.json": ("search-tokenizer.json", "10253fcbc5f8c24e4e9a90c365ff2f3fb42a69a19011be3fbac7f9c870b9e06d"),
    "answer/answer.gguf": ("answer-original-q4.gguf", "b3636b028481824823a2bc308852c2b5e739e1acd4a21459a9240c5e2ca3c301"),
}
CHAT = ("mlx-community/Qwen3.5-2B-MLX-4bit", "93760be4f1f69842a46bc13dbdc0f19e291392a3", ["*.json", "*.jinja", "*.safetensors"])


def fetch(where: str) -> None:
    """Download beside the target, check it, then swap it in, so a broken download never replaces a working model."""
    name, sha = FILES[where]
    to = config.MODELS_DIR / where
    to.parent.mkdir(parents=True, exist_ok=True)
    part, h = to.with_suffix(".part"), hashlib.sha256()
    with urllib.request.urlopen(f"{RELEASE}/{name}", timeout=60) as r, part.open("wb") as f:
        while chunk := r.read(1 << 20):
            h.update(chunk)
            f.write(chunk)
    if h.hexdigest() != sha:
        part.unlink()
        raise RuntimeError(f"{name} did not arrive intact")
    shutil.move(part, to)


def main() -> None:
    if config.search_model() != VERSION:
        print("Downloading the search model (34 MB)...", flush=True)
        for where in ("embed/onnx/model_int8.onnx", "embed/tokenizer.json"):
            fetch(where)
        (config.MODELS_DIR / "embed" / "VERSION").write_text(VERSION)
    if config.LLAMA_SERVER and not (config.MODELS_DIR / "answer" / "answer.gguf").exists():
        print("Downloading the answer model (484 MB)...", flush=True)
        fetch("answer/answer.gguf")
    apple = sys.platform == "darwin" and platform.machine() == "arm64"
    if apple and not config.claude_ready() and not config.LLAMA_SERVER and not (config.MODELS_DIR / "chat" / "model.safetensors").exists():
        from huggingface_hub import snapshot_download
        print("Downloading the language model that runs on this Mac (1.7 GB, first time only)...", flush=True)
        repo, rev, files = CHAT
        snapshot_download(repo, revision=rev, allow_patterns=files, local_dir=config.MODELS_DIR / "chat")


if __name__ == "__main__":
    main()
