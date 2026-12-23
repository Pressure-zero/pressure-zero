"""SQLite index: revisions, sections, chunks (FTS5 keyword index + embedding vectors as float32 blobs), fleet."""
from __future__ import annotations

import hashlib
import re
import sqlite3
from datetime import datetime, timezone

import numpy as np

from .config import DB_PATH, INDEX_DIR, CHUNK_MAX_WORDS
from .embed import DOC_PREFIX, EMBED_ID
from .profile import P

SCHEMA = """
CREATE TABLE IF NOT EXISTS revisions (
    id INTEGER PRIMARY KEY,
    manual TEXT NOT NULL,           -- manual id, e.g. FCOM, MEL, OM-A
    title TEXT,
    rev_label TEXT,                 -- as printed / derived (see parse warnings)
    rev_date TEXT,
    sha256 TEXT NOT NULL UNIQUE,
    pdf_path TEXT NOT NULL,
    pages INTEGER,
    source_format TEXT,             -- webmanuals | opscomposer | generic
    default_applic TEXT,            -- manual-wide applicability (per-aircraft QRH, radar guide)
    status TEXT NOT NULL,           -- current | archived
    ingested_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS sections (
    id INTEGER PRIMARY KEY,
    revision_id INTEGER NOT NULL REFERENCES revisions(id),
    seq INTEGER NOT NULL,           -- document order
    number TEXT NOT NULL,           -- '4.3.3', '28-51-03', 'DSC-28-10-20'
    title TEXT NOT NULL,
    level INTEGER NOT NULL,
    path TEXT NOT NULL,
    applicability TEXT NOT NULL,    -- summary: one list, 'varies by block', or 'not marked in manual'
    ata TEXT,
    kind TEXT NOT NULL DEFAULT 'content',   -- content | admin (admin: not searchable)
    page_start INTEGER, page_end INTEGER,
    ref_start TEXT, ref_end TEXT,
    text TEXT NOT NULL,
    text_hash TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_sections_rev ON sections(revision_id, seq);
CREATE TABLE IF NOT EXISTS figures (
    id INTEGER PRIMARY KEY,
    section_id INTEGER NOT NULL REFERENCES sections(id),
    pdf_page INTEGER NOT NULL,
    x0 REAL, y0 REAL, x1 REAL, y1 REAL
);
CREATE TABLE IF NOT EXISTS chunks (
    id INTEGER PRIMARY KEY,
    section_id INTEGER NOT NULL REFERENCES sections(id),
    revision_id INTEGER NOT NULL REFERENCES revisions(id),
    seq INTEGER NOT NULL,
    text TEXT NOT NULL,
    applicability TEXT NOT NULL,    -- of THIS block
    ident TEXT,                     -- Airbus documentary-unit ident, if any
    page_start INTEGER, page_end INTEGER,
    ref_start TEXT, ref_end TEXT,
    page_date TEXT, page_rev TEXT,
    embedding BLOB
);
CREATE INDEX IF NOT EXISTS ix_chunks_rev ON chunks(revision_id);
CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(heading, text, tokenize='unicode61');
CREATE TABLE IF NOT EXISTS fleet (
    reg TEXT PRIMARY KEY,           -- registration as printed
    msn TEXT, model TEXT,           -- 330-243F
    variant TEXT,                   -- from the profile (model → variant)
    radar TEXT,                     -- weather radar system | NULL (unconfirmed)
    radar_source TEXT,              -- where the radar assignment came from
    confirmed_by_dean INTEGER NOT NULL DEFAULT 0,
    source TEXT
);
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,           -- embed_model: which embedding model built the vectors
    value TEXT
);
"""
LEGACY_MODEL = "ollama:nomic-embed-text"   # vectors made before the index recorded its model (until 2026-12-22)

NOT_MARKED = "not marked in manual"


def connect() -> sqlite3.Connection:
    from . import config
    if config.DATA_MISSING:
        raise FileNotFoundError(f"The data folder {config.DATA} cannot be found (drive unplugged, or folder moved). "
                                "Reconnect it, or choose the data folder again.")
    INDEX_DIR.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(DB_PATH, timeout=30)   # wait for a short write (an app ingest) instead of failing
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    con.executescript(SCHEMA)
    _migrate(con)
    return con


def embed_key(manual: str, path: str, text: str) -> str:
    """Identity of an embedding input AND model — identical key ⇒ identical vector, so it can be reused across revisions."""
    return hashlib.sha256(f"{EMBED_ID}\n{DOC_PREFIX}{manual} {path}\n{text}".encode("utf-8")).hexdigest()


def index_model(con) -> str | None:
    """Which embedding model built this index's vectors (None = no vectors yet)."""
    r = con.execute("SELECT value FROM meta WHERE key='embed_model'").fetchone()
    if r:
        return r[0]
    return LEGACY_MODEL if con.execute("SELECT 1 FROM chunks WHERE embedding IS NOT NULL LIMIT 1").fetchone() else None


def set_index_model(con, model: str = EMBED_ID) -> None:
    con.execute("INSERT INTO meta(key, value) VALUES ('embed_model', ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (model,))


class WrongModel(RuntimeError):
    """The index was built with another embedding model: re-index (manuals reembed / the app) before adding to it."""


def _migrate(con) -> None:
    cols = {r[1] for r in con.execute("PRAGMA table_info(chunks)")}
    if "embed_key" not in cols:
        con.execute("ALTER TABLE chunks ADD COLUMN embed_key TEXT")
    if con.execute("SELECT 1 FROM chunks WHERE embed_key IS NULL LIMIT 1").fetchone():
        rows = con.execute("SELECT c.id, r.manual, s.path, c.text FROM chunks c JOIN sections s ON s.id=c.section_id "
                           "JOIN revisions r ON r.id=c.revision_id WHERE c.embed_key IS NULL").fetchall()
        con.executemany("UPDATE chunks SET embed_key=? WHERE id=?",
                        [(embed_key(m, p, t), i) for i, m, p, t in rows])
        con.commit()
    con.execute("CREATE INDEX IF NOT EXISTS ix_chunks_ekey ON chunks(embed_key)")


def library_pdf(stored_path: str):
    """The stored pdf_path is absolute on the machine that indexed it. On a copy (another machine) the same file
    lives under this machine's library folder: map '…/library/<manual>/<rev>/<file>' onto config.LIBRARY."""
    from pathlib import Path
    from .config import LIBRARY
    p = Path(stored_path)
    if p.exists():
        return p
    parts = [x for x in str(stored_path).replace("\\", "/").split("/")]
    if "library" in parts:
        alt = LIBRARY.joinpath(*parts[len(parts) - parts[::-1].index("library"):])
        if alt.exists():
            return alt
    raise FileNotFoundError(f"PDF not found here or in {LIBRARY}: {stored_path}")


def sha256_file(path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def _norm_hash(text: str) -> str:
    return hashlib.sha256(" ".join(text.split()).encode("utf-8")).hexdigest()


def _chunk_paras(paras) -> list[list]:
    """Consecutive paragraphs of the SAME block (DU) packed to <= CHUNK_MAX_WORDS; a block change always starts a chunk."""
    chunks, cur, words = [], [], 0
    for p in paras:
        w = len(p.text.split())
        if cur and (words + w > CHUNK_MAX_WORDS or p.du != cur[-1].du or p.applic != cur[-1].applic):
            chunks.append(cur)
            cur, words = [], 0
        cur.append(p)
        words += w
    if cur:
        chunks.append(cur)
    return chunks


def store_parsed(con, *, manual: str, parsed, sha: str, pdf_path: str, pages: int,
                 source_format: str, embed_fn, progress=print, status: str = "current") -> dict:
    """Write one parsed revision. status='pending' for a candidate revision that is compared before it goes live.
    Passages whose embedding input is unchanged since an earlier revision of this manual reuse that vector.

    Everything is computed (and embedded) BEFORE the first write, so the database write lock is held only for the
    inserts at the end — searches in the app keep working while a long document is being embedded. Rows are
    inserted in the same order as always (revision, sections + figures, then passages), so ids are unchanged."""
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    have = index_model(con)
    if have and have != EMBED_ID:
        raise WrongModel(f"This index was built with the search model {have!r}; this app uses {EMBED_ID!r}. "
                         f"Re-index the library first (models are never mixed).")

    # 1. sections and passages, in memory
    stack: list = []
    secs = []        # (seq, section, path, text, applicability, pdf pages, printed refs)
    pending = []     # (index into secs, chunk values without ids, embedding input, heading, embed key)
    for seq, s in enumerate(parsed.sections):
        while stack and stack[-1].level >= s.level:
            stack.pop()
        stack.append(s)
        path = " > ".join(f"{x.number} {x.title}" if not x.title.startswith(x.number) else x.title
                          for x in stack if x.title != parsed.title) or s.title
        text = "\n".join(p.text for p in s.paras)
        applic = s.applicability or parsed.default_applic or NOT_MARKED
        pg = [p.pdf_page for p in s.paras]
        refs = [p.page_ref for p in s.paras if p.page_ref]
        secs.append((seq, s, path, text, applic, pg, refs))
        if s.kind != "content":
            continue
        for cseq, group in enumerate(_chunk_paras(s.paras)):
            ctext = "\n".join(p.text for p in group)
            if len(ctext.split()) < 3 and not re.search(r"\d", ctext):
                continue   # bare headings
            heading = f"{manual} {path}"
            capplic = group[0].applic or applic
            pending.append((len(secs) - 1, (cseq, ctext, capplic, group[0].ident, group[0].pdf_page,
                                            group[-1].pdf_page, group[0].page_ref, group[-1].page_ref,
                                            group[0].date, group[0].rev),
                            f"{DOC_PREFIX}{heading}\n{ctext}", heading, embed_key(manual, path, ctext)))

    # 2. vectors: reuse those of earlier revisions of THIS manual where the embedding input is identical
    keys = list({p[4] for p in pending})
    known: dict[str, bytes] = {}
    for i in range(0, len(keys), 500):
        part = keys[i:i + 500]
        for k, blob in con.execute(
                f"SELECT c.embed_key, c.embedding FROM chunks c JOIN revisions r ON r.id=c.revision_id "
                f"WHERE r.manual=? AND c.embed_key IN ({','.join('?' * len(part))})", [manual, *part]):
            known.setdefault(k, blob)
    todo = [p for p in pending if p[4] not in known]
    progress(f"  embedding {len(todo)} passages ({len(pending) - len(todo)} unchanged, vectors reused) …")
    fresh = embed_fn([p[2] for p in todo]) if todo else np.zeros((0, 0), np.float32)
    new_vecs = {p[4]: v.astype(np.float32).tobytes() for p, v in zip(todo, fresh)}

    # 3. write
    rev_id = con.execute(
        "INSERT INTO revisions(manual,title,rev_label,rev_date,sha256,pdf_path,pages,source_format,default_applic,"
        "status,ingested_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (manual, parsed.title, parsed.rev, parsed.date, sha, pdf_path, pages, source_format,
         parsed.default_applic, status, now)).lastrowid
    sids = []
    n_fig = 0
    for seq, s, path, text, applic, pg, refs in secs:
        sid = con.execute(
            "INSERT INTO sections(revision_id,seq,number,title,level,path,applicability,ata,kind,page_start,page_end,"
            "ref_start,ref_end,text,text_hash) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (rev_id, seq, s.number, s.title, s.level, path, applic, s.ata, s.kind,
             min(pg) if pg else None, max(pg) if pg else None, refs[0] if refs else None,
             refs[-1] if refs else None, text, _norm_hash(f"{s.title}\n{text}"))).lastrowid
        sids.append(sid)
        for (fp, bb) in s.figures:
            con.execute("INSERT INTO figures(section_id,pdf_page,x0,y0,x1,y1) VALUES (?,?,?,?,?,?)", (sid, fp, *bb))
            n_fig += 1
    for si, vals, _, heading, key in pending:
        blob = known.get(key) or new_vecs[key]
        cid = con.execute(
            "INSERT INTO chunks(section_id,revision_id,seq,text,applicability,ident,page_start,page_end,ref_start,"
            "ref_end,page_date,page_rev,embedding,embed_key) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (sids[si], rev_id, *vals, blob, key)).lastrowid
        con.execute("INSERT INTO chunks_fts(rowid, heading, text) VALUES (?,?,?)", (cid, heading, vals[1]))
    if pending:
        set_index_model(con)
    return {"revision_id": rev_id, "sections": len(secs), "chunks": len(pending), "figures": n_fig,
            "embedded": len(todo), "reused": len(pending) - len(todo)}


def delete_revision(con, rev_id):
    ids = [r[0] for r in con.execute("SELECT id FROM chunks WHERE revision_id=?", (rev_id,))]
    con.executemany("DELETE FROM chunks_fts WHERE rowid=?", [(i,) for i in ids])
    con.execute("DELETE FROM chunks WHERE revision_id=?", (rev_id,))
    con.execute("DELETE FROM figures WHERE section_id IN (SELECT id FROM sections WHERE revision_id=?)", (rev_id,))
    con.execute("DELETE FROM sections WHERE revision_id=?", (rev_id,))
    con.execute("DELETE FROM revisions WHERE id=?", (rev_id,))


def upsert_fleet(con, rows: list[dict], source: str):
    for r in rows:
        variant = P.variant_of(r["model"])
        con.execute("INSERT INTO fleet(reg,msn,model,variant,source) VALUES (?,?,?,?,?) "
                    "ON CONFLICT(reg) DO UPDATE SET msn=excluded.msn, model=excluded.model, variant=excluded.variant, "
                    "source=excluded.source", (r["reg"], r["msn"], r["model"], variant, source))
