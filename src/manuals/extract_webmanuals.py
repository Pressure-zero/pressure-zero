"""Parser for manuals PRINTED from the Web Manuals reader (OM-A, SEPM).

These PDFs have no bookmarks. Structure comes from:
  - the page header: chapter title (13.5 pt), and Page: / Date: / Rev: (or Iss. / Rev:) labels with values
  - numbered headings in the body ("3.1 ...", "8.3.7.10 ...") set at the heading indent (x ~96, body x ~118)
Clutter removed: browser date/URL/"n/712" lines, UNCONTROLLED DOCUMENT watermarks, the footer manual name.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

import pymupdf

from .model import Para, Section, Parsed
from .profile import P

HEADING_RE = re.compile(r"^(\d{1,2}(?:\.\d{1,3}){1,6})\s+(\S.*)$")
PAGEREF_RE = re.compile(r"^\d{1,2}-\d{1,3}$")
CHAPTER_RE = re.compile(r"^(\d{1,2})\s+(\S.*)$")
LABELS = {"Page:": "ref", "Date:": "date", "Rev:": "rev", "Iss. / Rev:": "rev"}

HEADER_MAX_Y = 82      # header band (logo, chapter title, Page/Date/Rev)
BODY_MAX_Y = 705       # footer manual name sits at y ~709
BODY_MIN_SIZE = 8.5    # header labels 7.9 pt, browser lines 8.0 pt, body 9.0 pt+
HEADING_MAX_X = 110    # headings at x ~96; body text at x ~118
PARA_GAP = 14.0        # body line pitch ~12.35; bullets ~15.7; paragraphs ~18


@dataclass
class Line:
    size: float
    bold: bool
    x: float
    y0: float
    y1: float
    text: str


@dataclass
class PageInfo:
    pdf_page: int
    ref: str | None
    date: str | None
    rev: str | None
    chapter: str | None
    kind: str  # content | toc | blank | front


# Web Manuals have no "Applicable to:" blocks; applicability, where stated, is in the TITLE ("… (<type> only)").
# Which bracketed words count as applicability is the profile's (registrations, types). Never default to ALL.
APPLIC_HINT_RE = P.title_applic_re
NOT_MARKED = "not marked in manual"


def _title_applicability(title: str) -> str | None:
    m = APPLIC_HINT_RE.search(title)
    return f"as titled: {m.group(1).strip()}" if m else None


ROR_LINE_RE = re.compile(r"^(\d{1,3})\s*\|\s*(\d{1,2} [A-Z][a-z]{2} \d{4})$", re.M)


def _apply_applicability(sections: list[Section]) -> None:
    """Title-stated applicability, inherited by subsections; otherwise explicitly 'not marked'."""
    stack: list[Section] = []
    for s in sections:
        while stack and stack[-1].level >= s.level:
            stack.pop()
        own = _title_applicability(s.title)
        inherited = next((x.applicability for x in reversed(stack) if x.applicability != NOT_MARKED), None)
        s.applicability = own or inherited or NOT_MARKED
        stack.append(s)


def _record_of_revisions(sections: list[Section]):
    for s in sections:
        if s.title.strip().lower() == "record of revisions":
            rows = ROR_LINE_RE.findall("\n".join(p.text for p in s.paras))
            if rows:
                return rows[-1]
    return None


def _lines(page) -> tuple[list[Line], list[tuple]]:
    d = page.get_text("dict")
    lines, images = [], []
    for b in d["blocks"]:
        if b["type"] == 1:
            images.append(tuple(b["bbox"]))
            continue
        for l in b["lines"]:
            txt = "".join(s["text"] for s in l["spans"]).strip()
            if not txt:
                continue
            s = max(l["spans"], key=lambda s: len(s["text"].strip()))
            bold = bool(s["flags"] & 16) or "Bold" in s["font"]
            x0, y0, x1, y1 = l["bbox"]
            lines.append(Line(round(s["size"], 1), bold, x0, y0, y1, re.sub(r"\s+", " ", txt)))
    return lines, images


def looks_like(doc, sample: int = 12) -> bool:
    """A Web Manuals browser print carries a 'Rev:' (or 'Iss. / Rev:') label with 'Date:' or 'Page:' in its page
    header (front pages have no 'Page:'). Any
    PDF printed from Chrome/Edge has the same 'Skia/PDF' producer, so the producer alone is not enough."""
    for pno in range(min(sample, doc.page_count)):
        hdr = {l.text for l in _lines(doc[pno])[0] if l.y0 < HEADER_MAX_Y}
        if ("Rev:" in hdr or "Iss. / Rev:" in hdr) and ("Date:" in hdr or "Page:" in hdr):
            return True
    return False


def _header(lines: list[Line]) -> dict:
    hdr = [l for l in lines if l.y0 < HEADER_MAX_Y]
    out = {"ref": None, "date": None, "rev": None, "chapter": None}
    for lab in hdr:
        key = LABELS.get(lab.text)
        if not key:
            continue
        vals = [v for v in hdr if abs(v.y0 - lab.y0) < 2.5 and v.x > lab.x + 40]
        if vals:
            out[key] = vals[0].text
    title = " ".join(l.text for l in hdr if l.size >= 13)
    out["chapter"] = title or None
    return out


def _is_noise(l: Line) -> bool:
    return (l.text.startswith("UNCONTROLLED DOCUMENT") or l.size < BODY_MIN_SIZE
            or l.y0 < HEADER_MAX_Y or l.y0 > BODY_MAX_Y)


def parse(pdf_path, progress=None) -> Parsed:
    doc = pymupdf.open(pdf_path)
    pages: list[PageInfo] = []
    sections: list[Section] = []
    cur: Section | None = None
    cur_chapter: str | None = None
    doc_title, doc_rev, doc_date = None, None, None

    for pno in range(doc.page_count):
        if progress and pno % 10 == 0:
            progress("reading", pno, doc.page_count)
        page = doc[pno]
        lines, images = _lines(page)
        h = _header(lines)
        if pno == 0:
            doc_title, doc_rev, doc_date = h["chapter"], h["rev"], h["date"]
        body = [l for l in lines if not _is_noise(l)]

        if h["ref"] is None:
            pages.append(PageInfo(pno + 1, None, h["date"], h["rev"], None, "front"))
            continue
        if not body or all(l.text == "This page is intentionally left blank." for l in body):
            pages.append(PageInfo(pno + 1, h["ref"], h["date"], h["rev"], None, "blank"))
            continue
        if sum(bool(PAGEREF_RE.match(l.text)) for l in body) >= 4:
            pages.append(PageInfo(pno + 1, h["ref"], h["date"], h["rev"], None, "toc"))
            continue

        # chapter from the page header ("3 Communication")
        m = CHAPTER_RE.match(h["chapter"] or "")
        chap_no = m.group(1) if m else None
        if chap_no and chap_no != cur_chapter:
            cur_chapter = chap_no
            cur = Section(chap_no, m.group(2), 1)
            sections.append(cur)
        pages.append(PageInfo(pno + 1, h["ref"], h["date"], h["rev"], chap_no, "content"))

        for bb in images:
            if bb[1] >= HEADER_MAX_Y and cur is not None:
                cur.figures.append((pno + 1, bb))

        prev: Line | None = None
        buf: list[str] = []
        buf_sub = False

        def flush():
            nonlocal buf, buf_sub
            if buf and cur is not None:
                cur.paras.append(Para("\n".join(buf).strip(), pno + 1, h["ref"], h["date"], h["rev"], buf_sub))
            buf, buf_sub = [], False

        i = 0
        while i < len(body):
            l = body[i]
            hm = HEADING_RE.match(l.text)
            if hm and l.x < HEADING_MAX_X and (cur_chapter is None or hm.group(1).split(".")[0] == cur_chapter):
                flush()
                title = hm.group(2)
                # wrapped heading title (large headings only)
                while (l.size > 9.5 and i + 1 < len(body) and body[i + 1].size == l.size
                       and 0 <= body[i + 1].y0 - l.y1 < 6 and not HEADING_RE.match(body[i + 1].text)):
                    i += 1
                    title += " " + body[i].text
                    l = body[i]
                cur = Section(hm.group(1), title, hm.group(1).count(".") + 1)
                sections.append(cur)
                prev = None
                i += 1
                continue

            if prev is not None:
                overlap = min(prev.y1, l.y1) - max(prev.y0, l.y0)
                same_row = l.x > prev.x + 5 and overlap > 0.4 * (l.y1 - l.y0)
                if same_row:
                    buf[-1] += " | " + l.text
                    prev = l
                    i += 1
                    continue
                new_para = (l.y0 - prev.y0 > PARA_GAP or l.y0 < prev.y0 - 2
                            or abs(l.x - prev.x) > 8 or l.bold != prev.bold)
                if new_para:
                    flush()
                    buf.append(l.text)
                else:
                    buf[-1] += " " + l.text
            else:
                buf.append(l.text)
            buf_sub = buf_sub or (l.bold and len(l.text.split()) <= 10 and len(buf) == 1)
            prev = l
            i += 1
        flush()

    _apply_applicability(sections)
    out = Parsed(doc_title or "", doc_rev, doc_date, pages, sections, cover_rev=doc_rev, cover_date=doc_date)
    ror = _record_of_revisions(sections)
    if ror:
        out.rev, out.date = ror
        if (doc_rev or "").strip() != ror[0]:
            out.warnings.append(f"Cover page says Rev {doc_rev} ({doc_date}) but the Record of Revisions ends at "
                                f"Rev {ror[0]} ({ror[1]}) — using the Record of Revisions.")
    else:
        out.warnings.append("No Record of Revisions found — manual revision taken from the cover page.")
    out.warnings += _missing_pages(pages)
    return out


def _missing_pages(pages: list[PageInfo]) -> list[str]:
    """A browser re-print can drop pages silently: check each chapter's page numbers (3-1, 3-2, …) for gaps."""
    seen: dict[int, set[int]] = {}
    for pg in pages:
        m = re.match(r"^(\d{1,2})-(\d{1,3})$", pg.ref or "")
        if m:
            seen.setdefault(int(m.group(1)), set()).add(int(m.group(2)))
    out = []
    for ch, nums in sorted(seen.items()):
        gap = sorted(set(range(min(nums), max(nums) + 1)) - nums)
        if gap:
            out.append(f"Chapter {ch}: page(s) {', '.join(f'{ch}-{g}' for g in gap)} missing from this print — "
                       f"re-print before relying on it.")
    return out
