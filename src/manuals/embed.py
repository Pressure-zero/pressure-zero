"""Embeddings in-process: Snowflake arctic-embed-m v1.5 (int8 ONNX, 768-dim, Apache-2.0) via onnxruntime + tokenizers.

No service to run. The model (110 MB) lives in config.MODELS; it is downloaded once (pinned revision, sha256-checked)
the first time it is needed. Chosen 2026-12-22 by measurement (PRODUCT_PLAN step 3): the private 42-question test set
42/42 with the best ranking of six setups (incl. the previous Ollama nomic-embed-text), public set 17/18, ~7 ms/question.

The index records which model built its vectors (store.index_model); vectors of two models are never mixed.
"""
from __future__ import annotations

import hashlib
import threading
from pathlib import Path

import numpy as np

from . import config

MODEL = {
    "id": "arctic-embed-m-v1.5-int8",
    "repo": "Snowflake/snowflake-arctic-embed-m-v1.5",
    "revision": "e58a8f756156a1293d763f17e3aae643474e9b8a",
    "files": {   # local name → (path in the repo, sha256, bytes)
        "model.onnx": ("onnx/model_int8.onnx", "a18f437b2466863901a0bdc14904cf93246f5ecce0b656fc773bc2b7b2f84f6e", 110145162),
        "tokenizer.json": ("tokenizer.json", "91f1def9b9391fdabe028cd3f3fcc4efd34e5d1f08c3bf2de513ebb5911a1854", None),
    },
    "pooling": "cls",
    "max_tokens": 512,
    "dim": 768,
}
EMBED_ID = MODEL["id"]
EMBED_DIM = MODEL["dim"]
DOC_PREFIX = ""
QUERY_PREFIX = "Represent this sentence for searching relevant passages: "

_lock = threading.Lock()
_sess = None
_tok = None


def _bundled() -> Path | None:
    """The copy shipped inside the installed app (PyInstaller), if any."""
    import sys
    base = getattr(sys, "_MEIPASS", None)
    return Path(base) / "models" / EMBED_ID if base else None


def model_dir() -> Path:
    b = _bundled()
    if b and all((b / name).is_file() for name in MODEL["files"]):
        return b
    return config.MODELS / EMBED_ID


def _sha(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def available() -> bool:
    d = model_dir()
    return all((d / name).is_file() for name in MODEL["files"])


def ensure_model(progress=None) -> Path:
    """The model files, downloaded once if missing (pinned revision; every file checked against its sha256)."""
    d = model_dir()
    if available():
        return d
    import httpx
    d.mkdir(parents=True, exist_ok=True)
    for name, (remote, sha, size) in MODEL["files"].items():
        dest = d / name
        if dest.is_file() and _sha(dest) == sha:
            continue
        url = f"https://huggingface.co/{MODEL['repo']}/resolve/{MODEL['revision']}/{remote}"
        tmp = dest.with_suffix(dest.suffix + ".part")
        done = 0
        with httpx.stream("GET", url, follow_redirects=True, timeout=120) as r:
            r.raise_for_status()
            total = size or int(r.headers.get("content-length") or 0) or None
            with open(tmp, "wb") as f:
                for part in r.iter_bytes(1 << 20):
                    f.write(part)
                    done += len(part)
                    if progress:
                        progress("downloading", done, total)
        if _sha(tmp) != sha:
            tmp.unlink(missing_ok=True)
            raise RuntimeError(f"The downloaded search model file {name} failed its checksum — nothing was installed. "
                               f"Try again (the download may have been cut off).")
        tmp.replace(dest)
    return d


def _load():
    global _sess, _tok
    with _lock:
        if _sess is None:
            import onnxruntime as ort
            from tokenizers import Tokenizer
            d = ensure_model()
            for name, (_, sha, _) in MODEL["files"].items():
                if _sha(d / name) != sha:
                    raise RuntimeError(f"The search model file {d / name} is damaged (checksum) — delete the folder "
                                       f"{d} and it will be downloaded again.")
            tok = Tokenizer.from_file(str(d / "tokenizer.json"))
            tok.enable_truncation(max_length=MODEL["max_tokens"])
            tok.no_padding()
            o = ort.SessionOptions()
            o.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
            _sess = ort.InferenceSession(str(d / "model.onnx"), o, providers=["CPUExecutionProvider"])
            _tok = tok
    return _sess, _tok


def embed(texts: list[str], batch: int = 32) -> np.ndarray:
    """(n, EMBED_DIM) float32, L2-normalised. Texts are batched by length (less padding)."""
    sess, tok = _load()
    inputs = {i.name for i in sess.get_inputs()}
    order = sorted(range(len(texts)), key=lambda i: len(texts[i]))
    out = np.zeros((len(texts), EMBED_DIM), np.float32)
    for b in range(0, len(order), batch):
        idx = order[b:b + batch]
        enc = tok.encode_batch([texts[i] for i in idx])
        n = max(len(e.ids) for e in enc)
        ids = np.zeros((len(enc), n), np.int64)
        mask = np.zeros((len(enc), n), np.int64)
        for r, e in enumerate(enc):
            ids[r, :len(e.ids)] = e.ids
            mask[r, :len(e.ids)] = 1
        feed = {"input_ids": ids, "attention_mask": mask, "token_type_ids": np.zeros_like(ids)}
        h = sess.run(None, {k: v for k, v in feed.items() if k in inputs})[0]
        if MODEL["pooling"] == "cls":
            v = h[:, 0]
        else:
            m = mask[..., None].astype(np.float32)
            v = (h * m).sum(1) / np.maximum(m.sum(1), 1e-9)
        v = v / np.maximum(np.linalg.norm(v, axis=1, keepdims=True), 1e-12)
        out[idx] = v.astype(np.float32)
    return out
