"""The library: add a PDF (detect → read → index → compare with the current revision → archive), inspect a PDF
before it is added, list and remove documents. One implementation for the command line and the app.

`ingest()` prints exactly what `manuals ingest` always printed (through `say`); `progress(stage, done, total)` feeds
the app's progress bar. Nothing here asks questions — the app asks the user first (see inspect()), then calls ingest().
"""
from __future__ import annotations

import re
import shutil
import time
from pathlib import Path

import numpy as np
import pymupdf

from . import config
from .embed import embed
from .profile import P
from .store import WrongModel, connect, sha256_file, store_parsed, delete_revision, index_model, set_index_model  # noqa: F401

SCANNED_REFUSE = 0.5          # more than half the pages are scanned images → refused (needs OCR)
ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._\- ]{0,39}$")
FORMAT_LABELS = {
    "opscomposer": "Airbus OPS Composer manual — revision read from the document",
    "webmanuals": "Web Manuals print — revision read from the document",
    "generic": "PDF with bookmarks — sections from the bookmarks",
    "plain": "PDF without bookmarks — sections from heading sizes, else one per page",
}
REV_FROM_DOCUMENT = {"opscomposer", "webmanuals"}

on_change: list = []          # callables run after the library changed (the app clears its caches)


class Refused(Exception):
    """The PDF cannot be added (scanned, password-protected, not a PDF …) — the message says why."""


def changed() -> None:
    from . import pdfview, search
    pdfview.close_all()
    search._vec_cache.clear()
    for f in on_change:
        f()


# ---------- format ----------

def detect_format(pdf) -> str:
    from .extract_plain import has_bookmarks
    from .extract_webmanuals import looks_like
    doc = pymupdf.open(pdf)
    fmt = P.detect_format(doc)
    if fmt:
        return fmt
    md = doc.metadata or {}
    if "Skia/PDF" in (md.get("producer") or "") and looks_like(doc):
        return "webmanuals"
    if "OPS Composer" in (md.get("creator") or ""):
        return "opscomposer"
    return "generic" if has_bookmarks(doc) else "plain"


def _parse(pdf: Path, manual: str, fmt: str, applic, rev, title, progress):
    profile_parser = P.parser(fmt)
    if profile_parser:
        parsed = profile_parser(pdf, manual)
    elif fmt == "webmanuals":
        from .extract_webmanuals import parse
        parsed = parse(pdf, progress=progress)
    elif fmt == "opscomposer":
        from .extract_opscomposer import parse
        parsed = parse(pdf, manual, progress=progress)
    elif fmt == "generic":
        from .extract_generic import parse
        parsed = parse(pdf, manual, applic=applic, rev=rev, progress=progress)
        parsed.title = title or parsed.title
        return parsed
    else:
        from .extract_plain import parse
        return parse(pdf, manual, rev=rev, title=title, progress=progress)
    if title:
        parsed.title = title
    if rev and not parsed.rev:
        parsed.rev = rev
    return parsed


def _embed_with_progress(progress):
    if not progress:
        return embed

    def run(texts: list[str]):
        out, n = [], len(texts)
        for i in range(0, n, 256):           # a multiple of embed()'s own batch of 32 → identical batches
            progress("embedding", i, n)
            out.append(embed(texts[i:i + 256]))
        progress("embedding", n, n)
        return np.vstack(out)
    return run


def _safe(s: str) -> str:
    return re.sub(r'[<>:"/\\|?*]+', "-", s)


# ---------- add ----------

def ingest(pdf, manual: str, *, replace: bool = False, applic: str | None = None, rev: str | None = None,
           title: str | None = None, say=print, progress=None) -> dict:
    """Index a manual. If the manual already has a current revision, the new PDF is indexed as a CANDIDATE,
    compared section by section, and only goes live if its content actually differs (old one → archived).
    → {"result": skipped|added|unchanged|revised, "manual", "rev", "report", "warnings", "counts"}"""
    pdf = Path(pdf).resolve()
    fmt = detect_format(pdf)
    sha = sha256_file(pdf)
    out = {"result": None, "manual": manual, "rev": None, "report": None, "warnings": [], "counts": None}
    con = connect()
    try:
        dup = con.execute("SELECT manual, rev_label, status FROM revisions WHERE sha256=?", (sha,)).fetchone()
        if dup and not replace:
            say(f"{pdf.name}: identical file already indexed ({dup['manual']} rev {dup['rev_label']}, {dup['status']}) — skipped.")
            return {**out, "result": "skipped", "rev": dup["rev_label"]}
        existing = con.execute("SELECT id, rev_label, rev_date FROM revisions WHERE manual=? AND status='current'",
                               (manual,)).fetchone()
        from .embed import available, ensure_model
        if not available():
            say("  downloading the search model (once) …")
            ensure_model(progress)
        if fmt == "plain":
            from .extract_plain import scanned_pages
            doc = pymupdf.open(pdf)
            if doc.page_count and len(scanned_pages(doc)) > SCANNED_REFUSE * doc.page_count:
                raise Refused(f"{pdf.name}: most pages are scanned images with no text — it needs OCR first.")
        t = time.time()
        parsed = _parse(pdf, manual, fmt, applic, rev, title, progress)
        P.after_parse(con, fmt, pdf, manual, parsed)
        say(f"{manual}: [{fmt}] {parsed.title!r} rev {parsed.rev} ({parsed.date}); "
            f"{len(parsed.sections)} sections, parsed in {time.time() - t:.0f}s")
        for w in parsed.warnings:
            say(f"  ⚠ {w}")
        out.update(rev=parsed.rev, warnings=list(parsed.warnings))
        dest_dir = config.LIBRARY / manual / f"Rev_{_safe((parsed.rev or 'unknown').replace(' ', '_'))}"
        dest_dir.mkdir(parents=True, exist_ok=True)
        dest = dest_dir / pdf.name
        if dest.exists() and sha256_file(dest) != sha:      # same name, different file: never overwrite a library copy
            dest = dest_dir / f"{pdf.stem}_{sha[:8]}{pdf.suffix}"
        copied = not dest.exists()
        if copied:
            shutil.copy2(pdf, dest)
        if existing and replace:                            # rebuild in place, no comparison
            delete_revision(con, existing["id"])
            existing = None
        t = time.time()
        counts = store_parsed(con, manual=manual, parsed=parsed, sha=sha, pdf_path=str(dest),
                              pages=pymupdf.open(pdf).page_count, source_format=fmt,
                              embed_fn=_embed_with_progress(progress), progress=say,
                              status="pending" if existing else "current")
        say(f"  indexed in {time.time() - t:.0f}s: {counts}")
        out["counts"] = counts
        if not existing:
            con.commit()
            return {**out, "result": "added"}

        if progress:
            progress("comparing", None, None)
        from .revisions import diff_revisions, has_changes, check_guides, write_report
        new_id = counts["revision_id"]
        d = diff_revisions(con, existing["id"], new_id)
        if not has_changes(d):
            delete_revision(con, new_id)
            con.commit()
            if copied:
                dest.unlink(missing_ok=True)
            say(f"No content changes against current {manual} rev {existing['rev_label']} "
                f"({d['unchanged']} sections identical) — kept the current revision; nothing new indexed.")
            return {**out, "result": "unchanged", "rev": existing["rev_label"]}
        warnings = list(parsed.warnings)
        if (parsed.rev or "") == (existing["rev_label"] or ""):
            warnings.append(f"The new file carries the SAME revision label ({parsed.rev}) as the current one, but its "
                            f"content differs — check which is the real current issue.")
        con.execute("UPDATE revisions SET status='archived' WHERE id=?", (existing["id"],))
        con.execute("UPDATE revisions SET status='current' WHERE id=?", (new_id,))
        con.commit()
        guides = check_guides(con)
        report = write_report(con, manual, existing["id"], new_id, d, guides, warnings)
        stale = [g for g in guides if g["stale"]]
        say(f"\n{manual}: rev {existing['rev_label']} → {parsed.rev} is now CURRENT (old revision archived, still "
            f"searchable with include_archived).")
        say(f"  {len(d['changed'])} changed, {len(d['added'])} added, {len(d['removed'])} removed, "
            f"{len(d['moved'])} moved; {d['unchanged']} unchanged. "
            f"{sum(1 for c in d['changed'] if c['flags'])} change(s) touch numbers or applicability.")
        say(f"  study guides affected: {', '.join(g['guide'] for g in stale) or 'none'}")
        say(f"  report: {report}")
        P.after_revision_live()
        return {**out, "result": "revised", "report": str(report), "warnings": warnings,
                "previous_rev": existing["rev_label"],
                "summary": {k: len(d[k]) for k in ("changed", "added", "removed", "moved")} | {"unchanged": d["unchanged"]}}
    finally:
        con.close()


# ---------- re-index with the current search model ----------

def search_status() -> dict:
    """Which model built the index vs the one this app uses."""
    from .embed import EMBED_ID, available
    con = connect()
    try:
        have = index_model(con)
        n = con.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
    finally:
        con.close()
    return {"app_model": EMBED_ID, "index_model": have, "passages": n, "model_files": available(),
            "needs_reindex": bool(have) and have != EMBED_ID}


def reembed(say=print, progress=None) -> dict:
    """Make every passage's vector again with the current search model (all revisions, current and archived).
    Sections, text and the keyword index are untouched. Computed first, written in one short transaction."""
    from .embed import DOC_PREFIX, EMBED_ID, ensure_model
    from .store import embed_key
    ensure_model(progress)
    con = connect()
    try:
        before = index_model(con)
        rows = con.execute("SELECT c.id, r.manual, s.path, c.text FROM chunks c JOIN sections s ON s.id=c.section_id "
                           "JOIN revisions r ON r.id=c.revision_id ORDER BY c.id").fetchall()
        say(f"re-indexing {len(rows)} passages: {before or 'no vectors yet'} → {EMBED_ID} …")
        t = time.time()
        vecs = _embed_with_progress(progress)([f"{DOC_PREFIX}{m} {p}\n{tx}" for _, m, p, tx in rows]) if rows else []
        con.executemany("UPDATE chunks SET embedding=?, embed_key=? WHERE id=?",
                        [(v.astype(np.float32).tobytes(), embed_key(m, p, tx), cid)
                         for v, (cid, m, p, tx) in zip(vecs, rows)])
        set_index_model(con)
        con.commit()
        secs = round(time.time() - t, 1)
        say(f"  done in {secs}s — the index now uses {EMBED_ID}.")
    finally:
        con.close()
    changed()
    return {"result": "reindexed", "passages": len(rows), "from": before, "to": EMBED_ID, "secs": secs}


# ---------- before adding: what is this file? ----------

def _norm_title(s: str | None) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (s or "").lower()).strip()


def suggest_id(filename: str, taken: set[str]) -> str:
    base = re.sub(r"[^A-Za-z0-9._\-]+", "-", Path(filename).stem).strip("-._")[:36] or "DOC"
    cand, n = base, 2
    while cand.lower() in {t.lower() for t in taken}:
        cand, n = f"{base}-{n}", n + 1
    return cand


def inspect(pdf, filename: str | None = None) -> dict:
    """Everything the app shows before a PDF is added: format, title, revision (or a suggestion), scanned pages,
    whether the same file is already in the library, and which existing documents it may be a new revision of."""
    from .extract_plain import file_date, guess_revision, guess_title, page_ranges, scanned_pages
    pdf = Path(pdf)
    name = filename or pdf.name
    info = {"filename": name, "refuse": None}
    try:
        doc = pymupdf.open(pdf)
    except Exception:
        return {**info, "refuse": "This is not a readable PDF."}
    if doc.needs_pass:
        return {**info, "refuse": "This PDF is password-protected — open it, save an unprotected copy, and add that."}
    if not doc.page_count:
        return {**info, "refuse": "This PDF has no pages."}
    fmt = detect_format(pdf)
    sc = scanned_pages(doc)
    info.update(pages=doc.page_count, format=fmt, format_label=FORMAT_LABELS.get(fmt, fmt),
                rev_from_document=fmt in REV_FROM_DOCUMENT or bool(P.parser(fmt)),
                title=guess_title(doc, name), scanned=len(sc), scanned_pages=page_ranges(sc))
    if len(sc) > SCANNED_REFUSE * doc.page_count:
        info["refuse"] = (f"{len(sc)} of {doc.page_count} pages are scanned images with no text — this PDF needs OCR "
                          f"(text recognition) before it can be searched.")
    rev_hint, date_hint = guess_revision(doc)
    info.update(rev_hint=rev_hint, date_hint=date_hint, file_date=file_date(doc, pdf))

    sha = sha256_file(pdf)
    con = connect()
    try:
        dup = con.execute("SELECT manual, rev_label, status FROM revisions WHERE sha256=?", (sha,)).fetchone()
        info["duplicate"] = dict(dup) if dup else None
        docs = [dict(r) for r in con.execute(
            "SELECT manual, title, rev_label, pdf_path FROM revisions WHERE status='current' ORDER BY manual")]
        files = {}
        for r in con.execute("SELECT manual, pdf_path FROM revisions"):
            files.setdefault(Path(str(r["pdf_path"]).replace("\\", "/")).name.lower(), set()).add(r["manual"])
    finally:
        con.close()
    same_file = files.get(name.lower(), set())
    info["matches"] = [{"manual": d["manual"], "title": d["title"], "rev": d["rev_label"],
                        "why": "same file name" if d["manual"] in same_file else "same title"}
                       for d in docs if d["manual"] in same_file or
                       (_norm_title(d["title"]) and _norm_title(d["title"]) == _norm_title(info["title"]))]
    info["suggested_id"] = suggest_id(name, {d["manual"] for d in docs})
    return info


# ---------- the list, edits, removal ----------

def documents() -> list[dict]:
    con = connect()
    try:
        rows = [dict(r) for r in con.execute(
            "SELECT r.id, r.manual, r.title, r.rev_label, r.rev_date, r.pages, r.status, r.source_format, r.ingested_at, "
            "(SELECT COUNT(*) FROM sections s WHERE s.revision_id=r.id) AS sections, "
            "(SELECT COUNT(*) FROM chunks c WHERE c.revision_id=r.id) AS passages "
            "FROM revisions r WHERE r.status IN ('current','archived') ORDER BY r.manual, r.id")]
    finally:
        con.close()
    out: dict[str, dict] = {}
    for r in rows:
        d = out.setdefault(r["manual"], {"manual": r["manual"], "current": None, "archived": []})
        if r["status"] == "current":
            d["current"] = r
        else:
            d["archived"].append({"rev": r["rev_label"], "date": r["rev_date"], "ingested_at": r["ingested_at"]})
    for d in out.values():
        d["has_report"] = (config.CHANGES / d["manual"]).is_dir() and any((config.CHANGES / d["manual"]).glob("*.md"))
    return [d for d in out.values() if d["current"]]


def latest_report(manual: str) -> str | None:
    reports = sorted((config.CHANGES / manual).glob("*.md"), key=lambda p: p.stat().st_mtime)
    return reports[-1].read_text(encoding="utf-8") if reports else None


def edit(manual: str, title: str | None = None, rev: str | None = None) -> None:
    """Change the shown title and/or revision label of the CURRENT revision."""
    con = connect()
    try:
        if not con.execute("SELECT 1 FROM revisions WHERE manual=? AND status='current'", (manual,)).fetchone():
            raise KeyError(manual)
        if title is not None and title.strip():
            con.execute("UPDATE revisions SET title=? WHERE manual=? AND status='current'", (title.strip()[:200], manual))
        if rev is not None and rev.strip():
            con.execute("UPDATE revisions SET rev_label=? WHERE manual=? AND status='current'", (rev.strip()[:60], manual))
        con.commit()
    finally:
        con.close()
    changed()


def _inside(child: Path, parent: Path) -> bool:
    try:
        child.resolve().relative_to(parent.resolve())
        return True
    except ValueError:
        return False


def remove(manual: str) -> dict:
    """Remove a document completely: every revision (current and archived), its stored PDFs and change reports."""
    con = connect()
    try:
        ids = [r[0] for r in con.execute("SELECT id FROM revisions WHERE manual=?", (manual,))]
        if not ids:
            raise KeyError(manual)
        for rid in ids:
            delete_revision(con, rid)
        con.commit()
    finally:
        con.close()
    changed()                                       # closes the viewer's open PDFs before their files are deleted
    removed = []
    for base in (config.LIBRARY, config.CHANGES):
        d = base / manual
        if d.is_dir() and _inside(d, base) and d.resolve() != base.resolve():
            shutil.rmtree(d)
            removed.append(str(d))
    return {"manual": manual, "revisions": len(ids), "folders": removed}
