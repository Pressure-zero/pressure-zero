"""Parser for Airbus OPS Composer PDFs (FCOM, FCTM, MEL, QRH).

Structure:
  - bookmarks (TOC) = section tree; several bookmarks can start on one page → split at the line matching the title
  - documentary units (DUs) inside a section: "Ident.: <code> / <date>" and "Applicable to: ALL | <reg>, <reg>, ..."
  - footer: page reference ("DSC-28-10-20 P 2/4", "MI-28-51 P 3/4") and page date ("13 JUL 26")
  - QRH: page number top right ("17.06A"), date top right, aircraft in the footer ("<operator> MSN <msn> <reg>")
"""
from __future__ import annotations

import re
from dataclasses import dataclass

import pymupdf

from .model import Para, Section, Parsed

REF_RE = re.compile(r"^([A-Z]{2,5}(?:[-_][A-Z0-9]+)*)\s+P\s*(\d+)/(\d+)$")  # DSC-28-10-20, DSC-22_20-10-30-12, GEN
DATE_RE = re.compile(r"^\d{2} [A-Z]{3} \d{2}$")
QRH_PAGE_RE = re.compile(r"^\d{1,2}\.\d{2}[A-Z]?$")
QRH_AC_RE = re.compile(r"MSN\s+(\d+)\s+(B-[A-Z]{3})")
APPLIC_RE = re.compile(r"Applicable to:\s*(.*)$")
IDENT_RE = re.compile(r"^Ident\.:\s*(\S+)")
ATA_RE = re.compile(r"(?:^|-)(\d{2})(?:-|$)")
CODE_TITLE_RE = re.compile(r"^(\d{2}(?:-\d{2}){0,2}[A-Z]?)\s+\S")
DROP_TEXT = {"Intentionally left blank", "Continued from the previous page", "Continued on the following page"}
ADMIN_TITLES = re.compile(r"^(List of Effective|Filing Instructions|Transmittal Letter|Table of Contents|"
                          r"General Summary Of Highlights|Front Page|Preliminary Pages|List of Effective Temporary)", re.I)


@dataclass
class Line:
    size: float
    bold: bool
    x: float
    y0: float
    y1: float
    text: str


def _bands(page) -> tuple[float, float]:
    """(header_max_y, footer_min_y) by page format."""
    h = page.rect.height
    if h > 700:      # QRH (439 x 794)
        return 58.0, 755.0
    return 72.0, 545.0   # FCOM/FCTM/MEL (420 x 595, A5)


def _lines(page):
    lines, images = [], []
    for b in page.get_text("dict")["blocks"]:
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
            txt = re.sub(r"\.{4,}", " ..... ", re.sub(r"\s+", " ", txt)).strip()
            lines.append(Line(round(s["size"], 1), bold, x0, y0, y1, txt))
    return lines, images


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", s.lower()).strip()


def _ata(code: str | None, title: str) -> str | None:
    """ATA chapter from a numbered title ('28-51-03 ...', '28 Fuel') or the footer code ('DSC-28-10-20', 'MI-28-51')."""
    m = re.match(r"^(\d{2})(?:-\d{2})*[A-Z]?\s", title)
    if m:
        return m.group(1)
    for p in (code or "").split("-")[1:]:
        if re.fullmatch(r"\d{2}", p):
            return p
    return None


def parse(pdf_path, manual: str, progress=None) -> Parsed:
    doc = pymupdf.open(pdf_path)
    toc = [(lvl, title.strip(), page) for lvl, title, page in doc.get_toc() if page >= 1]
    root_title = doc.get_toc()[0][1] if doc.get_toc() else manual
    m = re.search(r"(\d{2} [A-Z]{3} \d{2})", root_title)
    rev_date = m.group(1) if m else None

    # bookmarks starting on each page, in order
    starts: dict[int, list[int]] = {}
    for i, (_, _, page) in enumerate(toc):
        starts.setdefault(page, []).append(i)

    sections: list[Section] = [Section("FRONT", "Front matter", 1, kind="admin")]
    sec_for_toc: dict[int, Section] = {}
    cur = sections[0]
    default_applic = None
    admin_depth: int | None = None
    pages_meta = []

    state = {"applic": None, "ident": None}

    def new_du(s: Section):
        s.dus.append((None, None))
        state["applic"], state["ident"] = None, None

    for pno in range(doc.page_count):
        if progress and pno % 10 == 0:
            progress("reading", pno, doc.page_count)
        page = doc[pno]
        lines, images = _lines(page)
        hy, fy = _bands(page)
        header = [l for l in lines if l.y0 < hy]
        footer = [l for l in lines if l.y0 >= fy]
        body = [l for l in lines if hy <= l.y0 < fy and l.text not in DROP_TEXT]

        ref = date = None
        for l in footer + header:
            mm = REF_RE.match(l.text)
            if mm and ref is None:
                ref = l.text
            elif DATE_RE.match(l.text) and date is None:
                date = l.text
            elif QRH_PAGE_RE.match(l.text) and l.size >= 14 and ref is None:
                ref = l.text
            am = QRH_AC_RE.search(l.text)
            if am and default_applic is None:
                default_applic = am.group(2)
        code = REF_RE.match(ref).group(1) if ref and REF_RE.match(ref) else None
        pages_meta.append((pno + 1, ref, date))
        if ref is None and len(body) <= 5:
            body = []   # cover / part-divider page ("LIMITATIONS"): no content, but bookmarks may still start here

        # locate the bookmarks that start on this page
        cut_points: list[tuple[int, int]] = []   # (body line index, toc index)
        search_from = 0
        for ti in starts.get(pno + 1, []):
            t = _norm(toc[ti][1])
            hit = None
            for j in range(search_from, len(body)):
                n = _norm(body[j].text)
                if n and (n == t or (len(n) >= 6 and t.startswith(n)) or (len(t) >= 6 and n.startswith(t))):
                    hit = j
                    break
            if hit is None:
                hit = search_from   # title not printed as a line: start where the previous one did
            else:
                search_from = hit + 1
            cut_points.append((hit, ti))

        def open_section(ti):
            nonlocal cur, admin_depth
            lvl, title, _ = toc[ti]
            if admin_depth is not None and lvl <= admin_depth:
                admin_depth = None
            if ADMIN_TITLES.match(title) and admin_depth is None:
                admin_depth = lvl
            m2 = CODE_TITLE_RE.match(title)
            number = m2.group(1) if m2 else (code or title[:40])
            s = Section(number, re.sub(r"\s{2,}", " ", title), lvl,
                        kind="admin" if admin_depth is not None else "content", ata=_ata(code, title))
            sections.append(s)
            sec_for_toc[ti] = s
            cur = s
            new_du(s)

        ci = 0
        prev: Line | None = None
        buf: list[str] = []
        buf_bold = False
        applic_cont = False

        def flush():
            nonlocal buf, buf_bold
            if buf:
                cur.paras.append(Para("\n".join(buf).strip(), pno + 1, ref, date, None, buf_bold,
                                      du=len(cur.dus) - 1))
            buf, buf_bold = [], False

        # bookmarks whose title line was not found and sits before any content
        while ci < len(cut_points) and cut_points[ci][0] == 0 and not body:
            open_section(cut_points[ci][1]); ci += 1

        for j, l in enumerate(body):
            while ci < len(cut_points) and cut_points[ci][0] == j:
                flush(); prev = None
                open_section(cut_points[ci][1]); ci += 1
            if applic_cont:
                if re.match(r"^(B-[A-Z]{3}|ALL)\b", l.text):
                    s_ap, s_id = cur.dus[-1]
                    cur.dus[-1] = ((s_ap or "") + " " + l.text, s_id)
                    applic_cont = l.text.rstrip().endswith(",")
                    continue
                applic_cont = False
            am = APPLIC_RE.search(l.text)
            im = IDENT_RE.match(l.text)
            if am or im:
                flush(); prev = None
                ap, idt = cur.dus[-1] if cur.dus else (None, None)
                if (am and ap is not None) or (im and idt is not None):
                    # a new documentary unit; carry a just-printed short title into it
                    title_para = None
                    if cur.paras and cur.paras[-1].du == len(cur.dus) - 1 and len(cur.paras[-1].text.split()) <= 14 \
                            and not cur.paras[-1].text.endswith("."):
                        title_para = cur.paras[-1]
                    cur.dus.append((None, None))
                    if title_para is not None:
                        title_para.du = len(cur.dus) - 1
                    ap, idt = None, None
                if am:
                    ap = am.group(1).strip()
                    applic_cont = ap.endswith(",")
                    cur.dus[-1] = (ap, idt)
                    cur.paras.append(Para(f"Applicable to: {ap}", pno + 1, ref, date, None, False, du=len(cur.dus) - 1))
                if im:
                    cur.dus[-1] = (ap, im.group(1))
                continue

            if prev is not None:
                overlap = min(prev.y1, l.y1) - max(prev.y0, l.y0)
                if l.x > prev.x + 5 and overlap > 0.4 * (l.y1 - l.y0):
                    buf[-1] += " | " + l.text
                    prev = l
                    continue
                h = max(prev.y1 - prev.y0, 1.0)
                new_para = (l.y0 - prev.y0 > 1.45 * h or l.y0 < prev.y0 - 2 or abs(l.x - prev.x) > 8
                            or l.bold != prev.bold or " ..... " in prev.text or " ..... " in l.text)
                if new_para:
                    flush(); buf.append(l.text)
                else:
                    buf[-1] += " " + l.text
            else:
                buf.append(l.text)
            buf_bold = buf_bold or (l.bold and len(buf) == 1)
            prev = l
        flush()
        while ci < len(cut_points):
            open_section(cut_points[ci][1]); ci += 1

        for bb in images:
            if bb[1] >= hy and bb[3] <= fy + 5 and (bb[2] - bb[0]) * (bb[3] - bb[1]) > 2500:
                cur.figures.append((pno + 1, bb))

    # finalise: DU applicability onto paragraphs (fixing the "Applicable to" lines whose list wrapped)
    for s in sections:
        for p in s.paras:
            if p.du is not None and p.du < len(s.dus):
                ap, idt = s.dus[p.du]
                p.applic = (re.sub(r"\s+", " ", ap).strip().rstrip(",") if ap else None) or default_applic
                p.ident = idt
                if p.text.startswith("Applicable to:") and p.applic:
                    p.text = f"Applicable to: {p.applic}"
        aps = {p.applic for p in s.paras if p.applic}
        s.applicability = (aps.pop() if len(aps) == 1 else ("varies by block" if aps else None)) or default_applic

    out = Parsed(title=root_title, rev=rev_date, date=rev_date, pages=pages_meta,
                 sections=[s for s in sections if s.paras or s.kind == "content"],
                 default_applic=default_applic)
    if default_applic:
        out.warnings.append(f"Whole manual applies to {default_applic} (from page footers).")
    return out


def aircraft_allocation(pdf_path) -> list[dict]:
    """FCOM PLP-AAT: MSN / registration / model."""
    doc = pymupdf.open(pdf_path)
    rows = []
    for lvl, title, page in doc.get_toc():
        if title.strip().lower() == "aircraft allocation table" and page >= 1:
            for p in range(page - 1, min(page + 2, doc.page_count)):
                txt = doc[p].get_text()
                if "AIRCRAFT ALLOCATION TABLE" not in txt:
                    continue
                for m in re.finditer(r"^(\d{4})\n(?:[^\n]*\n)??(B-[A-Z]{3})\n(\d{3}-\d{3}[A-Z]?)$", txt, re.M):
                    rows.append({"msn": m.group(1), "reg": m.group(2), "model": m.group(3), "page": p + 1})
            break
    seen, out = set(), []
    for r in rows:
        if r["reg"] not in seen:
            seen.add(r["reg"]); out.append(r)
    return out
