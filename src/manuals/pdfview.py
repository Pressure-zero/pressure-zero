"""PDF pages for the study app: render a page of the ORIGINAL manual and find where a passage sits on it.

The highlight is found by aligning the passage's words with the page's words (difflib), not by exact string search:
the indexed text has re-joined lines and normalised dashes/spaces, so an exact search often fails where the words
themselves are identical. Only runs of >= 3 matching words are highlighted, so a stray common word never lights up.
"""
from __future__ import annotations

import difflib
import re
import threading
from functools import lru_cache

import pymupdf as fitz

from .store import connect, library_pdf

_lock = threading.Lock()       # PyMuPDF documents are not thread-safe
_docs: dict[str, fitz.Document] = {}
WORD_RE = re.compile(r"[A-Za-z0-9]+")


def _doc(path: str) -> fitz.Document:
    if path not in _docs:
        _docs[path] = fitz.open(path)
    return _docs[path]


def close_all() -> None:
    """Close every open PDF and forget revision paths (before a document is removed or the library changed)."""
    with _lock:
        for d in _docs.values():
            d.close()
        _docs.clear()
    revision.cache_clear()


@lru_cache(maxsize=64)
def revision(rev_id: int) -> dict:
    con = connect()
    try:
        r = con.execute("SELECT id, manual, rev_label, rev_date, status, pdf_path, pages FROM revisions WHERE id=?",
                        (rev_id,)).fetchone()
        if not r:
            raise KeyError(f"no revision {rev_id}")
        d = dict(r)
        d["file"] = str(library_pdf(d["pdf_path"]))
        return d
    finally:
        con.close()


def page_count(rev_id: int) -> int:
    with _lock:
        return _doc(revision(rev_id)["file"]).page_count


def render_png(rev_id: int, pdf_page: int, zoom: float = 2.0) -> tuple[bytes, float, float]:
    """PNG of 1-based pdf_page, plus the page's width/height in PDF points (for the highlight overlay)."""
    with _lock:
        doc = _doc(revision(rev_id)["file"])
        page = doc[pdf_page - 1]
        pix = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), alpha=False)
        return pix.tobytes("png"), page.rect.width, page.rect.height


def _norm(w: str) -> str:
    return w.lower()


def locate(rev_id: int, pages: list[int], text: str, min_run: int = 3) -> list[dict]:
    """Find `text` on the given 1-based pages. Returns [{page, rects:[[x0,y0,x1,y1],…], words_matched, words_total}]
    for pages with a match, best first. Coordinates are PDF points (top-left origin)."""
    target = [_norm(w) for w in WORD_RE.findall(text)]
    if not target:
        return []
    out = []
    with _lock:
        doc = _doc(revision(rev_id)["file"])
        for p in pages:
            if not 1 <= p <= doc.page_count:
                continue
            words = doc[p - 1].get_text("words")   # x0,y0,x1,y1,word,block,line,wno
            toks, boxes = [], []
            for w in words:
                for t in WORD_RE.findall(w[4]):
                    toks.append(_norm(t))
                    boxes.append(w[:4])
            if not toks:
                continue
            sm = difflib.SequenceMatcher(None, toks, target, autojunk=False)
            hit = [b for b in sm.get_matching_blocks() if b.size >= min_run]
            if not hit:
                continue
            rects, matched = [], 0
            for b in hit:
                matched += b.size
                rects += [list(boxes[i]) for i in range(b.a, b.a + b.size)]
            out.append({"page": p, "rects": _merge_lines(rects), "words_matched": matched, "words_total": len(target)})
    out.sort(key=lambda d: -d["words_matched"])
    return out


def _merge_lines(rects: list[list[float]]) -> list[list[float]]:
    """Word boxes → one box per printed line (fewer, cleaner highlight bars)."""
    merged: list[list[float]] = []
    for r in sorted(rects, key=lambda r: (round(r[1]), r[0])):
        if merged:
            m = merged[-1]
            same_line = abs(m[1] - r[1]) < 2 and abs(m[3] - r[3]) < 2
            if same_line and r[0] - m[2] < 25:
                m[2] = max(m[2], r[2])
                continue
        merged.append(list(r))
    return merged
