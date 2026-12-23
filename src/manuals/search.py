"""Hybrid search (FTS5 keywords + embedding similarity, merged by reciprocal rank fusion), section reads, fleet."""
from __future__ import annotations

import re

import numpy as np

from .embed import EMBED_DIM, EMBED_ID, QUERY_PREFIX, embed
from .profile import P
from .store import connect, index_model

RRF_K = 60
CANDIDATES = 80
STOP = set("""a an and are as at be by can do does for from how i if in is it of on or should the to what when where
which who why with during after before must shall my we our any""".split())

_vec_cache: dict = {}


def fts_query(q: str) -> str | None:
    """Free text → safe FTS5 OR-query. Codes like 28-51-03C or 8.3.7 become exact phrases."""
    terms = []
    for tok in re.findall(r"[A-Za-z0-9]+(?:[-./][A-Za-z0-9]+)*", q):
        parts = [p for p in re.split(r"[-./]", tok) if p]
        if len(parts) > 1:
            terms.append('"' + " ".join(parts) + '"')
        elif tok.lower() not in STOP:
            terms.append(f'"{tok}"')
    return " OR ".join(dict.fromkeys(terms)) or None


def load_fleet(con) -> dict[str, dict]:
    return {r["reg"]: dict(r) for r in con.execute("SELECT * FROM fleet")}


def applies(applic: str | None, reg: str | None, fleet: dict) -> bool:
    """Does a block apply to this aircraft? Unknown/unmarked → kept (shown with its label, never assumed)."""
    if not reg or not applic or applic == "ALL":
        return True
    tail = reg.upper().removeprefix(P.reg_prefix)
    if applic.startswith("radar:"):
        radar = (fleet.get(P.reg_prefix + tail) or {}).get("radar")
        return radar is None or radar == applic.split(":", 1)[1]
    regs = set(P.reg_tail_re.findall(applic))
    if regs and P.mixed_applic_re.search(applic):
        return True   # mixes registrations with a type — can't exclude safely
    if regs:
        return tail in regs
    return True


def _filters(manual, include_archived):
    where, args = [], []
    if not include_archived:
        where.append("r.status = 'current'")
    if manual:
        where.append("r.manual = ?")
        args.append(manual)
    return (" AND ".join(where) or "1=1"), args


def _vectors(con, where, args):
    key = (where, tuple(args), tuple(con.execute("SELECT COALESCE(MAX(id),0), COUNT(*) FROM chunks").fetchone()))
    if key not in _vec_cache:
        rows = con.execute(f"SELECT c.id, c.applicability, c.embedding FROM chunks c JOIN revisions r ON r.id=c.revision_id "
                           f"WHERE {where} AND c.embedding IS NOT NULL", args).fetchall()
        ids = np.array([r[0] for r in rows], dtype=np.int64)
        applic = [r[1] for r in rows]
        mat = np.vstack([np.frombuffer(r[2], dtype=np.float32) for r in rows]) if rows else np.zeros((0, EMBED_DIM), np.float32)
        _vec_cache.clear()
        _vec_cache[key] = (ids, applic, mat)
    return _vec_cache[key]


def search(query: str, manual: str | None = None, k: int = 8, include_archived: bool = False,
           aircraft: str | None = None) -> list[dict]:
    con = connect()
    try:
        fleet = load_fleet(con)
        con.create_function("applies", 2, lambda a, r: applies(a, r, fleet), deterministic=True)
        where, args = _filters(manual, include_archived)
        ranks: dict[int, float] = {}
        how: dict[int, list] = {}

        fq = fts_query(query)
        if fq:
            rows = con.execute(
                f"SELECT f.rowid FROM chunks_fts f JOIN chunks c ON c.id=f.rowid JOIN revisions r ON r.id=c.revision_id "
                f"WHERE chunks_fts MATCH ? AND {where} AND applies(c.applicability, ?) "
                f"ORDER BY bm25(chunks_fts, 2.0, 1.0) LIMIT {CANDIDATES}", [fq, *args, aircraft]).fetchall()
            for rank, (cid,) in enumerate(rows):
                ranks[cid] = ranks.get(cid, 0) + 1 / (RRF_K + rank + 1)
                how.setdefault(cid, []).append(f"kw#{rank + 1}")

        # meaning search only with vectors made by THIS model; otherwise keyword search alone (never mixed)
        ids, applic, mat = _vectors(con, where, args) if index_model(con) == EMBED_ID else ([], [], None)
        if len(ids):
            qv = embed([QUERY_PREFIX + query])[0]
            sims = mat @ qv
            order = np.argsort(-sims)
            rank = 0
            for i in order:
                if rank >= CANDIDATES:
                    break
                if aircraft and not applies(applic[i], aircraft, fleet):
                    continue
                cid = int(ids[i])
                ranks[cid] = ranks.get(cid, 0) + 1 / (RRF_K + rank + 1)
                how.setdefault(cid, []).append(f"vec#{rank + 1}")
                rank += 1

        out, seen = [], {}
        for cid in sorted(ranks, key=lambda c: -ranks[c]):
            if len(out) >= k:
                break
            r = con.execute(
                "SELECT c.*, s.number, s.title, s.path, r.manual, r.rev_label, r.rev_date, r.status "
                "FROM chunks c JOIN sections s ON s.id=c.section_id JOIN revisions r ON r.id=c.revision_id WHERE c.id=?",
                (cid,)).fetchone()
            body = _body(r["text"])
            if len(body.split()) < 10 and not re.search(r"\d", body):
                continue   # bare heading — matches every keyword, answers nothing
            key = (r["section_id"], body)
            if key in seen:   # same text printed again for another aircraft group → one hit, both groups
                first = seen[key]
                first["applicability"] += f" | ALSO IDENTICAL FOR: {describe_applic(r['applicability'], fleet)}"
                continue
            out.append({
                "manual": r["manual"], "section": r["number"], "title": r["title"], "path": r["path"],
                "page_ref": r["ref_start"] if r["ref_start"] == r["ref_end"] else f"{r['ref_start']} – {r['ref_end']}",
                "pdf_page": r["page_start"], "page_date": r["page_date"], "page_rev": r["page_rev"],
                "manual_rev": r["rev_label"], "manual_date": r["rev_date"], "status": r["status"],
                "applicability": describe_applic(r["applicability"], fleet), "ident": r["ident"], "text": r["text"],
                "score": round(ranks[cid], 4), "matched_by": how[cid], "chunk_id": cid,
            })
            seen[key] = out[-1]
        return out
    finally:
        con.close()


def _body(text: str) -> str:
    """Passage text without its 'Applicable to:' line, whitespace-normalised (for duplicate detection)."""
    return " ".join(l for l in text.splitlines() if not l.startswith("Applicable to:")).strip()


def describe_applic(applic: str, fleet: dict) -> str:
    if applic.startswith("radar:"):
        radar = applic.split(":", 1)[1]
        regs = sorted(r for r, f in fleet.items() if f.get("radar") == radar)
        return f"aircraft with the {radar} radar" + (f" ({', '.join(regs)})" if regs else " (fleet assignment not yet confirmed)")
    return applic


def _find_head(con, rev_id, ref):
    for sql, arg in (("number = ?", ref), ("lower(title) = lower(?)", ref), ("lower(path) LIKE lower(?)", f"%{ref}%")):
        r = con.execute(f"SELECT * FROM sections WHERE revision_id=? AND kind='content' AND {sql} ORDER BY seq LIMIT 1",
                        (rev_id, arg)).fetchone()
        if r:
            return r
    return None


def read_section(manual: str, ref: str, include_subsections: bool = True, max_chars: int = 60000) -> dict | None:
    """Full text of a section (by number, exact title, or path fragment) and its sub-sections, in document order."""
    con = connect()
    try:
        fleet = load_fleet(con)
        rev = con.execute("SELECT * FROM revisions WHERE manual=? AND status='current'", (manual,)).fetchone()
        if not rev:
            return None
        head = _find_head(con, rev["id"], ref)
        if not head:
            return None
        rows = [head]
        if include_subsections:
            for s in con.execute("SELECT * FROM sections WHERE revision_id=? AND seq>? ORDER BY seq", (rev["id"], head["seq"])):
                if s["level"] <= head["level"]:
                    break
                rows.append(s)
        parts, total, truncated = [], 0, False
        for s in rows:
            if s["ref_start"] is None:
                block = f"## {s['title']}  [heading only — content in subsections]"
            else:
                pages = s["ref_start"] if s["ref_start"] == s["ref_end"] else f"{s['ref_start']} – {s['ref_end']}"
                block = (f"## {s['title']}  [{manual} {s['number']}, p. {pages}, applicable to: "
                         f"{describe_applic(s['applicability'], fleet)}]\n{s['text']}")
            if total + len(block) > max_chars:
                truncated = True
                break
            parts.append(block)
            total += len(block)
        figs = con.execute(
            f"SELECT DISTINCT f.pdf_page FROM figures f WHERE f.section_id IN ({','.join('?' * len(rows))}) ORDER BY 1",
            [s["id"] for s in rows]).fetchall()
        return {"manual": manual, "manual_rev": rev["rev_label"], "manual_date": rev["rev_date"],
                "path": head["path"], "text": "\n\n".join(parts), "truncated": truncated,
                "sections": len(rows), "figure_pages": [f[0] for f in figs]}
    finally:
        con.close()


def list_manuals() -> list[dict]:
    con = connect()
    try:
        return [dict(r) for r in con.execute(
            "SELECT r.manual, r.title, r.rev_label, r.rev_date, r.pages, r.status, r.default_applic, r.ingested_at, "
            "(SELECT COUNT(*) FROM sections s WHERE s.revision_id=r.id) AS sections, "
            "(SELECT COUNT(*) FROM chunks c WHERE c.revision_id=r.id) AS chunks "
            "FROM revisions r ORDER BY r.manual, r.id")]
    finally:
        con.close()


def fleet_table() -> list[dict]:
    con = connect()
    try:
        return [dict(r) for r in con.execute("SELECT * FROM fleet ORDER BY reg")]
    finally:
        con.close()


def format_hit(h: dict) -> str:
    arch = "" if h["status"] == "current" else " [ARCHIVED revision]"
    rev = f"; page rev {h['page_rev']}" if h["page_rev"] else ""
    return (f"{h['manual']} {h['section']} {h['title']} — p. {h['page_ref']} (PDF p.{h['pdf_page']}), "
            f"page dated {h['page_date']}{rev}; manual Rev {h['manual_rev']} ({h['manual_date']}); "
            f"APPLICABLE TO: {h['applicability']}{arch}\nPath: {h['path']}\n{h['text']}")
