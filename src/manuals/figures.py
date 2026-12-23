"""Cut figures and page regions out of the manuals as PNG (rendered, so callout numbers drawn over images are kept)."""
from __future__ import annotations

import json
from pathlib import Path

import pymupdf
from PIL import Image, ImageDraw

from .store import connect, library_pdf

ZOOM = 3.0   # ~216 dpi


def render_clip(pdf_path: str, pdf_page: int, bbox, out: Path, pad: float = 6, zoom: float = ZOOM) -> Path:
    doc = pymupdf.open(pdf_path)
    page = doc[pdf_page - 1]
    r = pymupdf.Rect(bbox) + (-pad, -pad, pad, pad)
    r &= page.rect
    page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), clip=r).save(out)
    return out


def render_page_body(pdf_path: str, pdf_page: int, out: Path, zoom: float = 2.5) -> Path:
    """Whole page minus nothing — for limit tables, where the original layout is the point."""
    doc = pymupdf.open(pdf_path)
    doc[pdf_page - 1].get_pixmap(matrix=pymupdf.Matrix(zoom, zoom)).save(out)
    return out


def figure_applicability(doc, pdf_page: int, y0: float, max_back: int = 4) -> str | None:
    """The 'Applicable to:' of the block a figure sits in: the last one above it on its page, else on earlier pages."""
    for back in range(max_back + 1):
        pno = pdf_page - 1 - back
        if pno < 0:
            break
        lines = []
        for b in doc[pno].get_text("dict")["blocks"]:
            for l in b.get("lines", []):
                t = "".join(s["text"] for s in l["spans"]).strip()
                if t:
                    lines.append((l["bbox"][1], t))
        lines.sort()
        found = None
        for i, (y, t) in enumerate(lines):
            if back == 0 and y >= y0:
                break
            if "Applicable to:" in t:
                ap = t.split("Applicable to:", 1)[1].strip()
                j = i + 1
                while ap.endswith(",") and j < len(lines) and lines[j][1].startswith("B-"):
                    ap += " " + lines[j][1]; j += 1
                found = ap.rstrip(",")
        if found:
            return found
    return None


def export_topic_figures(sections: list[dict], out_dir: Path, min_area: float = 4000) -> list[dict]:
    """Export every located figure of the given sections; returns an index (also written to index.json)."""
    out_dir.mkdir(parents=True, exist_ok=True)
    con = connect()
    try:
        idx = []
        for s in sections:
            rev = con.execute("SELECT pdf_path FROM revisions WHERE id=?", (s["revision_id"],)).fetchone()
            for f in con.execute("SELECT * FROM figures WHERE section_id=? ORDER BY pdf_page, y0", (s["id"],)):
                bb = (f["x0"], f["y0"], f["x1"], f["y1"])
                if (bb[2] - bb[0]) * (bb[3] - bb[1]) < min_area:
                    continue
                fid = f"{s['manual']}-{f['id']}"
                path = render_clip(library_pdf(rev["pdf_path"]), f["pdf_page"], bb, out_dir / f"{fid}.png")
                doc = pymupdf.open(library_pdf(rev["pdf_path"]))
                ap = figure_applicability(doc, f["pdf_page"], bb[1]) or s["applicability"]
                page_ref = next((l.strip() for l in doc[f["pdf_page"] - 1].get_text().splitlines()
                                 if " P " in l and "/" in l and l.strip()[:1].isalpha()), s["ref_start"])
                idx.append({"id": fid, "file": path.name, "manual": s["manual"], "section": s["number"],
                            "title": s["title"], "pdf_page": f["pdf_page"], "page_ref": page_ref,
                            "applicability": ap, "bbox": bb})
        (out_dir / "index.json").write_text(json.dumps(idx, indent=1, ensure_ascii=False), encoding="utf-8")
        return idx
    finally:
        con.close()


def contact_sheet(idx: list[dict], src_dir: Path, out: Path, cols: int = 4, cell: int = 420) -> Path:
    """Thumbnails with their ids, for choosing figures by eye."""
    rows = (len(idx) + cols - 1) // cols
    sheet = Image.new("RGB", (cols * cell, rows * (cell + 30)), "white")
    d = ImageDraw.Draw(sheet)
    for i, f in enumerate(idx):
        im = Image.open(src_dir / f["file"]).convert("RGB")
        im.thumbnail((cell - 10, cell - 10))
        x, y = (i % cols) * cell, (i // cols) * (cell + 30)
        sheet.paste(im, (x + 5, y + 5))
        d.text((x + 5, y + cell + 4), f"{f['id']}  {f['section']}  {f['title'][:34]}", fill="black")
    sheet.save(out)
    return out
