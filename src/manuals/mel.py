"""MEL item table (number, title, category, installed, required, placard, applicability) for one ATA chapter."""
from __future__ import annotations

import re

import pymupdf

from .fleetdesc import describe
from .search import load_fleet
from .store import connect, library_pdf

ITEM_RE = re.compile(r"^(\d{2}-\d{2}-\d{2}[A-Z]?\d?)\s+(.+)$")
CODE_ONLY_RE = re.compile(r"^\d{2}-\d{2}-\d{2}[A-Z]?\d?$")
ROW_RE =re.compile(r"^([A-D]|\(?[A-D]\)?)\s*\|\s*([^|]+)\|\s*([^|]+)\|\s*(\w+)")


def mel_items(ata: str) -> list[dict]:
    con = connect()
    try:
        fleet = load_fleet(con)
        rows = con.execute("""SELECT s.id, s.text, s.ref_start, s.page_start FROM sections s JOIN revisions r
            ON r.id=s.revision_id WHERE r.manual='MEL' AND r.status='current' AND s.ata=? AND s.ref_start LIKE 'MI-%'
            ORDER BY s.seq""", (ata,)).fetchall()
        chunks = {}
        for sid, *_ in rows:
            chunks[sid] = con.execute("SELECT text, applicability, ref_start, page_start, page_end FROM chunks "
                                      "WHERE section_id=? ORDER BY seq", (sid,)).fetchall()
        pdf_path = con.execute("SELECT pdf_path FROM revisions WHERE manual='MEL' AND status='current'").fetchone()[0]
    finally:
        con.close()
    doc = pymupdf.open(library_pdf(pdf_path))
    ref_re = re.compile(r"^(MI-\S+ P \d+/\d+)$", re.M)

    def where(sid, code, ap):
        """The exact PDF page (and footer ref) where this item code is printed, within its applicability block."""
        for text, capp, ref, p0, p1 in chunks.get(sid, []):
            if re.search(rf"(^|\n){re.escape(code)}(\s|$)", text) and (ap is None or capp == ap):
                for pg in range(p0, (p1 or p0) + 1):
                    ptxt = doc[pg - 1].get_text()
                    if re.search(rf"(^|\n){re.escape(code)}(\s|\n)", ptxt):
                        m = ref_re.search(ptxt)
                        return (m.group(1) if m else ref), pg
                return ref, p0
        return None

    items = []
    for sid, text, ref, pg in rows:
        lines = text.splitlines()
        ap = None
        parent_title = ""
        cand = None          # [code, title] waiting for its "Repair interval" row
        i = 0
        while i < len(lines):
            l = lines[i].strip()
            if l.startswith("Applicable to:"):
                ap = l.split(":", 1)[1].strip()
            elif CODE_ONLY_RE.match(l):
                cand = [l, ""]
            elif ITEM_RE.match(l):
                code, title = ITEM_RE.match(l).groups()
                title = title.lstrip("| ").strip()
                if "|" in l.split(code, 1)[1][:3]:      # "28-09-01 | Title" = item header (parent)
                    parent_title = title
                cand = [code, title]
            elif l.startswith("Repair interval") and cand:
                rm = ROW_RE.match(lines[i + 1].strip()) if i + 1 < len(lines) else None
                if rm:
                    loc = where(sid, cand[0], ap) or (ref, pg)
                    items.append({"item": cand[0], "title": cand[1] or parent_title,
                                  "parent_title": parent_title, "cat": rm.group(1).strip("()"),
                                  "inst": rm.group(2).strip(), "req": rm.group(3).strip(),
                                  "placard": rm.group(4).strip(), "applic": describe(ap, fleet),
                                  "applic_raw": ap, "page": loc[0], "pdf": loc[1]})
                    i += 1
                cand = None
            elif cand and len(cand[1]) < 160 and not ROW_RE.match(l):
                cand[1] = (cand[1] + " " + l).strip()      # wrapped title
            i += 1
    return items
