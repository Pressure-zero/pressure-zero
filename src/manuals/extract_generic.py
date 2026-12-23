"""Generic bookmark-based parser (vendor guides: Honeywell RDR-4000 slides, Collins WXR-2100 operator's guide).

Sections = bookmarks. Boilerplate (running headers/footers, page numbers) = lines that repeat on many pages.
Applicability is manual-wide and given at ingest (e.g. 'radar:RDR-4000'), resolved per aircraft via the fleet table.
"""
from __future__ import annotations

import collections
import re

import pymupdf

from .model import Para, Section, Parsed


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", s.lower()).strip()


def _key(s: str) -> str:
    return re.sub(r"\d+", "#", _norm(s))


def parse(pdf_path, manual: str, applic: str | None = None, rev: str | None = None, progress=None) -> Parsed:
    doc = pymupdf.open(pdf_path)
    toc = [(lvl, t.strip(), p) for lvl, t, p in doc.get_toc() if p >= 1]

    pages_blocks = []
    freq = collections.Counter()
    for pno in range(doc.page_count):
        if progress and pno % 10 == 0:
            progress("reading", pno, doc.page_count)
        page = doc[pno]
        blocks = []
        for b in page.get_text("dict")["blocks"]:
            if b["type"] == 1:
                blocks.append(("img", tuple(b["bbox"]), None))
                continue
            lines = ["".join(s["text"] for s in l["spans"]).strip() for l in b["lines"]]
            lines = [re.sub(r"\s+", " ", x) for x in lines if x.strip()]
            if lines:
                blocks.append(("txt", tuple(b["bbox"]), lines))
        pages_blocks.append(blocks)
        for k in {_key(x) for kind, _, ls in blocks if kind == "txt" for x in ls}:
            freq[k] += 1
    limit = max(3, int(0.2 * doc.page_count))
    boiler = {k for k, n in freq.items() if n >= limit or k in ("#", "")}

    starts: dict[int, list[int]] = {}
    for i, (_, _, p) in enumerate(toc):
        starts.setdefault(p, []).append(i)
    sections = [Section("FRONT", "Front matter", 1)]
    cur = sections[0]
    for pno, blocks in enumerate(pages_blocks):
        pending = list(starts.get(pno + 1, []))
        page_ref = str(pno + 1)
        for kind, bb, lines in blocks:
            if kind == "img":
                if (bb[2] - bb[0]) * (bb[3] - bb[1]) > 5000:
                    cur.figures.append((pno + 1, bb))
                continue
            kept = [x for x in lines if _key(x) not in boiler]
            if not kept:
                continue
            # open bookmark sections whose title matches this block (or, failing that, at the first block)
            while pending:
                t = _norm(toc[pending[0]][1])
                n = _norm(" ".join(kept))
                if n.startswith(t[:30]) or t.startswith(n[:30]) or len(pending) == len(starts.get(pno + 1, [])):
                    lvl, title, _ = toc[pending.pop(0)]
                    cur = Section(title[:60], title, lvl)
                    sections.append(cur)
                else:
                    break
            cur.paras.append(Para(" ".join(kept), pno + 1, page_ref, None, None))
        for ti in pending:   # bookmarks with no matching text on their page
            lvl, title, _ = toc[ti]
            cur = Section(title[:60], title, lvl)
            sections.append(cur)

    for s in sections:
        s.applicability = applic or "not marked in manual"
        for p in s.paras:
            p.applic = s.applicability
    title = toc[0][1] if toc else manual
    out = Parsed(title=title, rev=rev, date=None, pages=[], sections=[s for s in sections if s.paras or s.level > 0],
                 default_applic=applic)
    out.warnings.append(f"Vendor guide: manual-wide applicability = {applic!r}; boilerplate lines removed: {len(boiler)}")
    return out
