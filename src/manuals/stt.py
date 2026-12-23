"""Speech to text for the study app — local Whisper (faster-whisper), so the audio never leaves the laptop.

The browser records the question (webm/opus); this transcribes it. An aviation vocabulary prompt steers Whisper towards
the manuals' own terms (it is a hint, not a filter). Model is downloaded once (Hugging Face cache) on first use / setup.
"""
from __future__ import annotations

import io
import os
import threading
import time

MODEL = os.environ.get("MANUALS_STT_MODEL", "small.en")
from .profile import P

VOCAB = P.stt_vocab

_model = None
_lock = threading.Lock()


def _load():
    global _model
    if _model is None:
        from faster_whisper import WhisperModel
        _model = WhisperModel(MODEL, device="cpu", compute_type="int8", download_root=_download_root())
    return _model


def _download_root() -> str | None:
    """Generic app: the voice model lives in the data folder (downloaded on first use of the mic). A private library:
    the default Hugging Face cache, as before."""
    from . import config
    return None if config.PRIVATE_LAYOUT else str(config.MODELS / "whisper")


def present() -> bool:
    root = _download_root()
    if root is None:
        return True
    from pathlib import Path
    return any(Path(root).glob(f"models--*faster-whisper-{MODEL}*"))


def warm() -> None:
    """Load the model in the background so the first question isn't slow — but never start a download just because
    the app started (a friend may never use the mic)."""
    if not present():
        return
    threading.Thread(target=lambda: _with_lock(_load), daemon=True).start()


def _with_lock(f):
    with _lock:
        return f()


def transcribe(audio: bytes) -> dict:
    t0 = time.time()
    with _lock:
        m = _load()
        segs, info = m.transcribe(io.BytesIO(audio), language="en", beam_size=5, initial_prompt=VOCAB,
                                  vad_filter=True, condition_on_previous_text=False)
        text = " ".join(s.text.strip() for s in segs).strip()
    return {"text": text, "secs": round(time.time() - t0, 2), "audio_secs": round(info.duration, 1), "model": MODEL}
