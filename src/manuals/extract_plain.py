"""Reader for any PDF that is not one of the known formats and has no usable bookmarks.

1. Headings by font: body text size = the most common size; a heading is a short block in a clearly LARGER size
   (or bold at body size when it starts with a section number like "3.2"). Levels from the heading sizes / numbering.
2. If no believable heading structure is found: one section per page.

Running headers/footers (lines that repeat on many pages) are removed. "Applicable to:" lines are kept as the
applicability of the paragraphs that follow (a label only — the generic app has no fleet to filter on).
Scanned pages (an image and no text) are reported; see scanned_pages().
"""
from __future__ import annotations

import collections
import re
from datetime import datetime
from pathlib import Path

import pymupdf

from .model import Para, Section, Parsed

NUMBERED_RE = re.compile(r"^(\d{1,2}(?:\.\d{1,3}){0,4})\.?\s+\S")
# FAA / military style run-in heading at the start of a paragraph: "1. PURPOSE. This advisory circular …"
RUNIN_RE = re.compile(r"^(\d{1,2})\.\s+([A-Z][A-Z0-9 ,&/'()\-]{2,60}[A-Z)])\.\s+(.*)$", re.S)
APPLIC_RE = re.compile(r"^Applicable to:\s*(.+)$", re.I)
REV_HINT_RE = re.compile(r"\b(?:Revision|Rev\.?|Issue|Edition)\s*(?:No\.?|number)?\s*[:#]?\s*([A-Z0-9][A-Za-z0-9.\-/]{0,15})")
# Only a date that is LABELLED as the document's date — the first date in the text is often something else
# (e.g. the date of the document it cancels).
DATE_HINT_RE = re.compile(r"\b(?:Date|Effective(?:\s+date)?|Issue\s+date|Issued)\s*:\s*"     # label WITH a colon
                          r"(\d{1,2}/\d{1,2}/\d{2,4}|\d{4}-\d{2}-\d{2}|"
                          r"\d{1,2}\s+(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.?\s+\d{2,4}|"
                          r"(?:January|February|March|April|May|June|July|August|September|October|November|December)"
                          r"\s+\d{1,2},?\s+\d{4})\b", re.I)


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", s.lower()).strip()


def _key(s: str) -> str:
    return re.sub(r"\d+", "#", _norm(s))


# ---------- quick checks (also used before a document is accepted) ----------

def has_bookmarks(doc) -> bool:
    """Usable bookmarks: at least 3, and not a machine-made dump of every paragraph and figure label (more than 8
    per page — e.g. a tagged-PDF export), which gives worse sections than the headings themselves."""
    n = sum(1 for _, _, p in doc.get_toc() if p >= 1)
    return 3 <= n <= 8 * max(1, doc.page_count)


def scanned_pages(doc) -> list[int]:
    """1-based pages that are an image with (almost) no text — scanned paper. Blank pages are not counted."""
    out = []
    for pno in range(doc.page_count):
        page = doc[pno]
        if len(page.get_text().strip()) >= 20:
            continue
        area = page.rect.width * page.rect.height or 1
        imgs = sum((r.width * r.height) for info in page.get_image_info() for r in [pymupdf.Rect(info["bbox"])])
        if imgs >= 0.3 * area:
            out.append(pno + 1)
    return out


def page_ranges(pages: list[int]) -> str:
    """[1,2,3,7,9,10] → '1-3, 7, 9-10'"""
    out, start, prev = [], None, None
    for p in pages + [None]:
        if start is not None and p == prev + 1:
            prev = p
            continue
        if start is not None:
            out.append(f"{start}" if start == prev else f"{start}-{prev}")
        start = prev = p
    return ", ".join(out)


def guess_title(doc, filename: str) -> str:
    md = (doc.metadata or {}).get("title") or ""
    md = re.sub(r"^Microsoft (Word|PowerPoint) - ", "", md).strip()
    if len(md) >= 4 and not re.fullmatch(r"[\w\-. ]+\.(docx?|pdf|pptx?)", md, re.I) and md.lower() != "untitled":
        return md[:150]
    toc = [t for _, t, p in doc.get_toc() if p >= 1 and t.strip()]
    if toc and len(toc[0].strip()) >= 4:
        return toc[0].strip()[:150]
    if doc.page_count:                     # "Subject: <TITLE IN CAPITALS, over a few lines>" (advisory circulars, memos)
        lines = [l.strip() for l in doc[0].get_text().splitlines()]
        if "Subject:" in lines:
            i, got = lines.index("Subject:") + 1, []
            while i < len(lines) and lines[i] and lines[i] == lines[i].upper() and re.search(r"[A-Z]{3}", lines[i]):
                got.append(lines[i]); i += 1
            if got:
                return " ".join(got)[:150].title()
    if doc.page_count:
        spans = [(s["size"], s["text"].strip()) for b in doc[0].get_text("dict")["blocks"] if b["type"] == 0
                 for l in b["lines"] for s in l["spans"] if len(s["text"].strip()) >= 3]
        if spans:
            top = max(sz for sz, _ in spans)
            words = " ".join(t for sz, t in spans if sz >= top - 0.5)
            if len(words) >= 4:
                return re.sub(r"\s+", " ", words)[:150]
    return Path(filename).stem.replace("_", " ")


def guess_revision(doc) -> tuple[str | None, str | None]:
    """(revision, date) printed on the first pages, if any — a SUGGESTION the user confirms or types over."""
    text = "\n".join(doc[i].get_text() for i in range(min(3, doc.page_count)))
    rev = REV_HINT_RE.search(text)
    date = DATE_HINT_RE.search(text)
    return (rev.group(1) if rev else None), (date.group(1) if date else None)


def file_date(doc, path) -> str:
    """Document date from the PDF metadata, else the file's date — the default revision label when none is printed."""
    for k in ("modDate", "creationDate"):
        m = re.match(r"D:(\d{4})(\d{2})(\d{2})", (doc.metadata or {}).get(k) or "")
        if m:
            return f"{m.group(1)}-{m.group(2)}-{m.group(3)}"
    return datetime.fromtimestamp(Path(path).stat().st_mtime).strftime("%Y-%m-%d")


# ---------- reading ----------

def _pages(doc, progress=None):
    """Per page: text blocks as (bbox, [(text, size, bold)]), images; plus the boilerplate line keys."""
    pages, freq = [], collections.Counter()
    for pno in range(doc.page_count):
        if progress and pno % 10 == 0:
            progress("reading", pno, doc.page_count)
        blocks, images = [], []
        for b in doc[pno].get_text("dict")["blocks"]:
            if b["type"] == 1:
                images.append(tuple(b["bbox"]))
                continue
            lines = []
            for l in b["lines"]:
                txt = re.sub(r"\s+", " ", "".join(s["text"] for s in l["spans"])).strip()
                if not txt:
                    continue
                s = max(l["spans"], key=lambda s: len(s["text"].strip()))
                lines.append((txt, round(s["size"] * 2) / 2, bool(s["flags"] & 16) or "Bold" in s["font"]))
            if lines:
                blocks.append((tuple(b["bbox"]), lines))
        pages.append((blocks, images))
        for k in {_key(t) for _, ls in blocks for t, _, _ in ls}:
            freq[k] += 1
    limit = max(3, int(0.2 * doc.page_count))
    boiler = {k for k, n in freq.items() if n >= limit or k in ("#", "")}
    return pages, boiler


def _body_size(pages, boiler) -> float:
    c = collections.Counter()
    for blocks, _ in pages:
        for _, ls in blocks:
            for t, sz, _ in ls:
                if _key(t) not in boiler:
                    c[sz] += len(t)
    return c.most_common(1)[0][0] if c else 10.0


def _heading(lines, body: float) -> tuple[str, float] | None:
    """A block that is a heading → (text, size), else None."""
    text = " ".join(t for t, _, _ in lines)
    words = text.split()
    if not 1 <= len(words) <= 15 or not re.search(r"[A-Za-z]{3}", text) or len(lines) > 3:
        return None
    chars = re.sub(r"\s", "", text)
    if sum(c.isalpha() for c in chars) < 0.5 * len(chars):
        return None                        # mostly numbers/units: a diagram or table label ('24.92 "Hg')
    half = len(words) // 2
    if len(words) % 2 == 0 and half and words[:half] == words[half:]:
        return None                        # text drawn twice (shadowed diagram label: 'Nitrogen Nitrogen')
    size = max(sz for _, sz, _ in lines)
    if size >= body + 1.5:
        return text, size
    if all(b for _, _, b in lines) and size >= body - 0.25 and NUMBERED_RE.match(text) and not text.endswith("."):
        return text, size
    return None


def parse(pdf_path, manual: str, rev: str | None = None, title: str | None = None, progress=None) -> Parsed:
    doc = pymupdf.open(pdf_path)
    pages, boiler = _pages(doc, progress)
    body = _body_size(pages, boiler)

    # heading candidates → levels by size (largest = 1), numbered headings by their depth
    heads = {}
    for pno, (blocks, _) in enumerate(pages):
        for bi, (bb, ls) in enumerate(blocks):
            if all(_key(t) in boiler for t, _, _ in ls):
                continue
            h = _heading([x for x in ls if _key(x[0]) not in boiler] or ls, body)
            if h:
                heads[(pno, bi)] = h
            elif RUNIN_RE.match(" ".join(t for t, _, _ in ls)):
                heads[(pno, bi)] = ("runin", 0.0)
    sizes = sorted({sz for t, sz in heads.values() if t != "runin"}, reverse=True)[:3]
    words_total = sum(len(t.split()) for blocks, _ in pages for _, ls in blocks for t, _, _ in ls)
    use_headings = len(heads) >= 3 and words_total / (len(heads) + 1) >= 30     # else: labels, not structure

    sections = [Section("FRONT", "Front matter", 1)]
    cur = sections[0]
    applic = None
    for pno, (blocks, images) in enumerate(pages):
        if not use_headings:
            first = next((t for _, ls in blocks for t, _, _ in ls if _key(t) not in boiler), "")
            label = f"Page {pno + 1}"
            cur = Section(label, f"{label} — {first[:70]}" if first else label, 1)
            sections.append(cur)
            applic = None
        for img in images:
            if (img[2] - img[0]) * (img[3] - img[1]) > 5000:
                cur.figures.append((pno + 1, img))
        for bi, (bb, ls) in enumerate(blocks):
            if use_headings and heads.get((pno, bi), ("", 0))[0] == "runin":
                m = RUNIN_RE.match(" ".join(t for t, _, _ in ls if _key(t) not in boiler))
                if m:
                    cur = Section(m.group(1), f"{m.group(1)}. {m.group(2).title()}", 1)
                    sections.append(cur)
                    applic = None
                    cur.paras.append(Para(m.group(3).strip(), pno + 1, str(pno + 1), None, None))
                    continue
            if use_headings and (pno, bi) in heads and heads[(pno, bi)][0] != "runin":
                text, sz = heads[(pno, bi)]
                m = NUMBERED_RE.match(text)
                level = min(4, m.group(1).count(".") + 1) if m else (sizes.index(sz) + 1 if sz in sizes else 3)
                number = m.group(1) if m else text[:60]
                cur = Section(number, text, level)
                sections.append(cur)
                applic = None
                continue
            kept = [t for t, _, _ in ls if _key(t) not in boiler]
            if not kept:
                continue
            para = " ".join(kept)
            am = APPLIC_RE.match(para)
            if am:
                applic = am.group(1).strip()
            cur.paras.append(Para(para, pno + 1, str(pno + 1), None, None, applic=applic))

    for s in sections:
        vals = {p.applic for p in s.paras if p.applic}
        s.applicability = (next(iter(vals)) if len(vals) == 1 and all(p.applic for p in s.paras)
                           else "varies by block" if vals else None)
    out = Parsed(title=title or guess_title(doc, str(pdf_path)), rev=rev, date=None, pages=[],
                 sections=[s for s in sections if s.paras or (use_headings and s.level > 0 and s.number != "FRONT")])
    out.warnings.append(f"Structure: {'headings found by font size' if use_headings else 'no headings found — one section per page'}"
                        f" ({len(out.sections)} sections); running headers/footers removed: {len(boiler)}")
    sc = scanned_pages(doc)
    if sc:
        out.warnings.append(f"{len(sc)} page(s) are pictures with no text (scanned, or a full-page image) — nothing on "
                            f"them can be searched: {page_ranges(sc)}")
    return out
