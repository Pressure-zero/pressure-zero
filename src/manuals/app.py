"""The study app's local web server (laptop). Binds to 127.0.0.1 only — nothing is reachable from the network.

Start: `uv run manuals app` (opens the browser). Pages:
  /                         the app (static/index.html)
  /api/…                    JSON for the library, the PDF viewer and Ask (Ask streams Server-Sent Events)
"""
from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path

import httpx
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import ask as ask_mod
from . import config, pdfview
from .profile import P
from .search import describe_applic, load_fleet, search
from .store import connect

STATIC = Path(__file__).parent / "static"
app = FastAPI(title="Manuals study app", docs_url=None, redoc_url=None)
app.mount("/static", StaticFiles(directory=STATIC), name="static")

# Lock-down of the local server (on whenever the app is started with run() or as the desktop window): only requests
# addressed to OUR host:port are served (stops DNS-rebinding pages), and every request that changes something must
# carry the per-start token that only the app's own page knows (stops other web pages posting to the app).
GUARD: dict = {"token": "", "hosts": None}


def enable_guard(port: int) -> str:
    import secrets
    GUARD.update(token=secrets.token_urlsafe(24), hosts={f"127.0.0.1:{port}", f"localhost:{port}"})
    return GUARD["token"]


@app.middleware("http")
async def _guard(request: Request, call_next):
    if GUARD["hosts"] is not None:
        if request.headers.get("host", "") not in GUARD["hosts"]:
            return Response("Forbidden (host)", status_code=403)
        if request.method not in ("GET", "HEAD", "OPTIONS") and request.headers.get("x-pz-token") != GUARD["token"]:
            return Response("Forbidden (this request did not come from the app's own page)", status_code=403)
    return await call_next(request)


@app.get("/")
def index():
    import html
    page = (STATIC / "index.html").read_bytes().decode("utf-8")   # bytes as on disk (keeps line endings)
    for k, v in (("PAGE_TITLE", P.page_title), ("BRAND_SUB", P.brand_sub), ("BRAND", P.brand)):
        page = page.replace("{{" + k + "}}", html.escape(v))
    page = page.replace("{{TOKEN}}", GUARD["token"])
    nl = "\r\n" if "\r\n" in page else "\n"
    page = page.replace("{{EXAMPLES}}", (nl + " " * 12).join(f"<button>{html.escape(q)}</button>" for q in P.ask_examples))
    return HTMLResponse(page, headers={"Cache-Control": "no-cache"})


def _q(sql: str, args=()) -> list[dict]:
    con = connect()
    try:
        return [dict(r) for r in con.execute(sql, args)]
    finally:
        con.close()


@app.get("/api/status")
def status():
    from . import library
    try:
        s = library.search_status()
    except FileNotFoundError:
        s = {"needs_reindex": False, "model_files": False}
    return {"api_key": bool(ask_mod.api_key()), "key_file": str(ask_mod.KEY_FILE), "model": ask_mod.MODEL,
            "search": {"meaning": not s["needs_reindex"], "needs_reindex": s["needs_reindex"]}}


@app.get("/api/fleet")
def fleet():
    return _q("SELECT reg, model, variant, radar FROM fleet ORDER BY variant, reg")


@app.get("/api/manuals")
def manuals():
    return _q("SELECT id AS rev_id, manual, title, rev_label, rev_date, pages, status FROM revisions "
              "WHERE status IN ('current','archived') ORDER BY status DESC, manual, id")


@lru_cache(maxsize=32)
def _toc(rev_id: int) -> list:
    return [[r["id"], r["level"], r["number"], r["title"], r["page_start"], r["kind"]] for r in _q(
        "SELECT id, level, number, title, page_start, kind FROM sections WHERE revision_id=? ORDER BY seq", (rev_id,))]


@app.get("/api/toc/{rev_id}")
def toc(rev_id: int):
    return _toc(rev_id)


@app.get("/api/section/{sid}")
def section(sid: int, aircraft: str | None = None):
    con = connect()
    try:
        fl = load_fleet(con)
        s = con.execute("SELECT s.*, r.manual, r.rev_label, r.rev_date, r.status FROM sections s "
                        "JOIN revisions r ON r.id=s.revision_id WHERE s.id=?", (sid,)).fetchone()
        if not s:
            raise HTTPException(404, "no such section")
        chunks = [{"chunk": c["id"], "text": c["text"], "applicability": describe_applic(c["applicability"], fl),
                   "raw_applic": c["applicability"], "page_start": c["page_start"], "page_end": c["page_end"],
                   "ref_start": c["ref_start"], "ref_end": c["ref_end"]}
                  for c in con.execute("SELECT * FROM chunks WHERE section_id=? ORDER BY seq", (sid,))]
        from .search import applies
        for c in chunks:
            c["applies"] = applies(c.pop("raw_applic"), aircraft, fl)
        return {"id": s["id"], "rev_id": s["revision_id"], "manual": s["manual"], "number": s["number"],
                "title": s["title"], "path": s["path"], "applicability": describe_applic(s["applicability"], fl),
                "page_start": s["page_start"], "page_end": s["page_end"], "ref_start": s["ref_start"],
                "ref_end": s["ref_end"], "rev": s["rev_label"], "rev_date": s["rev_date"], "status": s["status"],
                "chunks": chunks}
    finally:
        con.close()


@app.get("/api/page/{rev_id}/{page}.png")
def page_png(rev_id: int, page: int, zoom: float = Query(2.0, ge=0.5, le=4.0)):
    try:
        png, w, h = pdfview.render_png(rev_id, page, zoom)
    except (KeyError, IndexError, ValueError) as e:
        raise HTTPException(404, str(e))
    return Response(png, media_type="image/png", headers={"Cache-Control": "max-age=86400",
                                                          "X-Page-Width": str(w), "X-Page-Height": str(h)})


@app.get("/api/pageinfo/{rev_id}/{page}")
def page_info(rev_id: int, page: int):
    """Page size + which section/printed reference the page belongs to (label for the viewer)."""
    rev = pdfview.revision(rev_id)
    n = pdfview.page_count(rev_id)
    if not 1 <= page <= n:
        raise HTTPException(404, "page out of range")
    _, w, h = pdfview.render_png(rev_id, page, 0.1)
    c = _q("SELECT c.ref_start, c.ref_end, c.page_start, c.page_end, s.number, s.title FROM chunks c "
           "JOIN sections s ON s.id=c.section_id WHERE c.revision_id=? AND c.page_start<=? AND c.page_end>=? "
           "ORDER BY c.page_start DESC LIMIT 1", (rev_id, page, page))
    ref = None
    if c:
        c = c[0]
        ref = c["ref_start"] if page == c["page_start"] else c["ref_end"] if page == c["page_end"] else None
    return {"rev_id": rev_id, "manual": rev["manual"], "rev": rev["rev_label"], "rev_date": rev["rev_date"],
            "status": rev["status"], "page": page, "pages": n, "width": w, "height": h, "printed_ref": ref,
            "section": f"{c['number']} {c['title']}" if c else None}


class LocateReq(BaseModel):
    rev_id: int
    pages: list[int]
    text: str


@app.post("/api/locate")
def locate(req: LocateReq):
    return pdfview.locate(req.rev_id, req.pages[:6], req.text[:4000])


@app.get("/api/search")
def lib_search(q: str, manual: str | None = None, aircraft: str | None = None, k: int = 15):
    hits = search(q, manual=manual or None, k=max(1, min(k, 30)), aircraft=aircraft or None)
    revs = {r["manual"]: r["id"] for r in _q("SELECT id, manual FROM revisions WHERE status='current'")}
    for h in hits:
        h["rev_id"] = revs.get(h["manual"])
        h.pop("matched_by", None)
    return hits


class AskReq(BaseModel):
    question: str
    conv: str | None = None
    aircraft: str | None = None
    effort: str = "low"
    model: str = ask_mod.MODEL


@app.get("/api/models")
def models_list():
    from . import providers
    return [{"id": m["id"], "label": m["label"], "provider": m["provider"], "priced": m["priced"]}
            for m in providers.available_models()]


@app.post("/api/ask")
def ask(req: AskReq):
    from . import engine, providers
    info = providers.model_info(req.model) or providers.model_info(ask_mod.MODEL) or {"id": ask_mod.MODEL,
                                                                                       "provider": "claude"}
    model, pid = info["id"], info["provider"]
    conv = ask_mod.conversation(req.conv, req.aircraft or None, pid)   # a new provider = a fresh conversation
    effort = req.effort if req.effort in ("low", "medium", "high") else "low"
    run = ask_mod.ask if pid == "claude" else engine.ask

    def events():
        yield f"data: {json.dumps({'t': 'conv', 'conv': conv.id})}\n\n"
        b = ask_mod.budget_status()
        if b["over"]:                             # enforced here, not only in the page
            yield f"data: {json.dumps({'t': 'over_budget'})}\n\n"
            return
        if b["budget"] is not None and providers.price(model) is None:
            msg = "This model has no price set, so the monthly budget cannot be kept — set its price in Settings (⚙)."
            yield f"data: {json.dumps({'t': 'error', 'd': msg})}\n\n"
            yield f"data: {json.dumps({'t': 'done'})}\n\n"
            return
        try:
            for ev in run(conv, req.question.strip()[:4000], effort, model):
                yield f"data: {json.dumps(ev, ensure_ascii=False)}\n\n"
        except Exception as e:  # surface, never hang the UI
            yield f"data: {json.dumps({'t': 'error', 'd': f'{type(e).__name__}: {e}'})}\n\n"
            yield f"data: {json.dumps({'t': 'done'})}\n\n"

    return StreamingResponse(events(), media_type="text/event-stream", headers={"Cache-Control": "no-cache"})


class FreeReq(BaseModel):
    question: str
    aircraft: str | None = None


@app.post("/api/search_answer")
def search_answer(req: FreeReq):
    """Free mode: best passages + highlighted references, no API call."""
    return ask_mod.search_answer(req.question.strip()[:2000], req.aircraft or None)


@app.get("/api/budget")
def budget_get():
    return ask_mod.budget_status()


class BudgetReq(BaseModel):
    budget: float | None = None


@app.post("/api/budget")
def budget_set(req: BudgetReq):
    s = ask_mod.settings()
    if req.budget is None or req.budget <= 0:
        s.pop("monthly_budget_usd", None)
    else:
        s["monthly_budget_usd"] = round(req.budget, 2)
    ask_mod.save_settings(s)
    return ask_mod.budget_status()


# ---------- Settings: providers, keys (Credential Manager), models + prices ----------

@app.get("/api/providers")
def providers_list():
    from . import providers
    return providers.overview()


class KeyReq(BaseModel):
    key: str


@app.post("/api/providers/{pid}/key")
def provider_key_save(pid: str, req: KeyReq):
    from . import keys
    try:
        return keys.save(pid, req.key)
    except (ValueError, RuntimeError) as e:
        raise HTTPException(400, str(e))


@app.delete("/api/providers/{pid}/key")
def provider_key_delete(pid: str):
    from . import keys
    if pid not in keys.ENV:
        raise HTTPException(404, "unknown provider")
    return keys.delete(pid)


@app.post("/api/providers/{pid}/test")
def provider_test(pid: str):
    from . import providers
    if pid not in providers.PROVIDERS:
        raise HTTPException(404, "unknown provider")
    return providers.test_key(pid)


class ModelsReq(BaseModel):
    models: list[dict]


@app.post("/api/providers/{pid}/models")
def provider_models(pid: str, req: ModelsReq):
    from . import providers
    try:
        return providers.save_models(pid, req.models)
    except (ValueError, TypeError) as e:
        raise HTTPException(400, str(e))


# ---------- History: every answered question, kept on this machine (outside the synced folder) ----------
HISTORY = config.USER_DIR / "history.jsonl"


def _history() -> list[dict]:
    if not HISTORY.exists():
        return []
    out = []
    for line in HISTORY.read_text(encoding="utf-8").splitlines():
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return out


@app.post("/api/history")
async def history_add(request: Request):
    import uuid
    from datetime import datetime
    rec = await request.json()
    if not isinstance(rec, dict) or not isinstance(rec.get("question"), str):
        raise HTTPException(400, "bad record")
    rec = {"id": uuid.uuid4().hex[:12], "at": datetime.now().isoformat(timespec="seconds"), **rec}
    HISTORY.parent.mkdir(parents=True, exist_ok=True)
    with open(HISTORY, "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    return {"id": rec["id"]}


@app.get("/api/history")
def history_list():
    return [{k: r.get(k) for k in ("id", "at", "question", "aircraft", "cost", "model")} for r in reversed(_history())]


@app.get("/api/history/{hid}")
def history_get(hid: str):
    for r in _history():
        if r.get("id") == hid:
            return r
    raise HTTPException(404, "not found")


# ---------- Documents: the library list, adding / replacing / removing PDFs, the data folder ----------
from . import datafolder, jobs, library   # noqa: E402

library.on_change.append(_toc.cache_clear)
_uploads: dict[str, dict] = {}            # upload id → {"dir", "path", "info"} — waiting for the user to confirm
MAX_UPLOAD = 2_000_000_000


def _editable():
    if not P.library_editable:
        raise HTTPException(403, P.library_note or "This library is read-only here.")


@app.get("/api/library")
def library_status():
    data = None if config.PRIVATE_LAYOUT else datafolder.status()
    if config.DATA_MISSING:
        return {"editable": P.library_editable, "note": P.library_note, "documents": [], "jobs": jobs.all_jobs(),
                "uploads": [], "data": data, "search": None}
    docs = library.documents()
    return {"editable": P.library_editable, "note": P.library_note, "documents": docs,
            "jobs": jobs.all_jobs(), "uploads": [{"id": k, **u["info"]} for k, u in _uploads.items()],
            "data": data, "search": library.search_status(),
            "first_run": P.library_editable and not docs and not ask_mod.settings().get("first_run_done")}


@app.post("/api/firstrun/done")
def firstrun_done():
    s = ask_mod.settings()
    s["first_run_done"] = True
    ask_mod.save_settings(s)
    return {"ok": True}


LICENCE = "GNU Affero General Public License v3 or later"
COPYRIGHT = "Copyright (C) 2026 The Pressure Zero Authors"
DOCS = {"readme": "README.txt", "licence": "LICENSE.txt", "notices": "THIRD_PARTY_NOTICES.txt"}


def _program_dir() -> Path | None:
    """The installed program's folder (README, licence, notices and the source zip live there)."""
    import sys
    return Path(sys.executable).parent if getattr(sys, "frozen", False) else None


def _doc(what: str) -> Path | None:
    d = _program_dir()
    if not d:
        return None
    if what == "source":
        return next(iter(sorted(d.glob("PressureZero-*-source.zip"))), None)
    p = d / DOCS.get(what, "")
    return p if what in DOCS and p.is_file() else None


@app.get("/api/about")
def about():
    from . import __version__
    return {"version": __version__, "name": P.brand, "licence": LICENCE, "copyright": COPYRIGHT,
            "files": {k: _doc(k) is not None for k in (*DOCS, "source")}}


@app.post("/api/about/open/{what}")
def about_open(what: str):
    import os
    import subprocess
    p = _doc(what)
    if p is None:
        raise HTTPException(404, "not available in this copy")
    if what == "source":
        subprocess.Popen(["explorer", "/select,", str(p)])
    else:
        os.startfile(str(p))
    return {"ok": True}


@app.post("/api/library/reindex")
def library_reindex():
    _editable()
    if jobs.busy():
        raise HTTPException(409, "Documents are being added — re-index when that has finished.")
    return jobs.submit_reembed()


@app.post("/api/docs/upload")
async def docs_upload(request: Request, name: str):
    """One PDF as the request body → saved to the incoming folder, inspected, held until the user confirms."""
    import re
    import uuid
    from starlette.concurrency import run_in_threadpool
    _editable()
    safe = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", Path(name).name).strip() or "document.pdf"
    if not safe.lower().endswith(".pdf"):
        raise HTTPException(400, "Only PDF files can be added.")
    uid = uuid.uuid4().hex[:12]
    d = config.INCOMING / uid
    d.mkdir(parents=True, exist_ok=True)
    path, size = d / safe, 0
    with open(path, "wb") as f:
        async for part in request.stream():
            size += len(part)
            if size > MAX_UPLOAD:
                f.close()
                import shutil
                shutil.rmtree(d, ignore_errors=True)
                raise HTTPException(413, "File too large.")
            f.write(part)
    info = await run_in_threadpool(library.inspect, path, safe)
    _uploads[uid] = {"dir": d, "path": path, "info": info}
    return {"id": uid, **info}


@app.delete("/api/docs/upload/{uid}")
def docs_upload_discard(uid: str):
    import shutil
    u = _uploads.pop(uid, None)
    if u:
        shutil.rmtree(u["dir"], ignore_errors=True)
    return {"ok": True}


class AddReq(BaseModel):
    upload: str
    manual: str | None = None          # a NEW document's short id …
    revision_of: str | None = None     # … or the id of the document this is a new revision of
    title: str | None = None
    rev: str | None = None


@app.post("/api/docs/add")
def docs_add(req: AddReq):
    _editable()
    u = _uploads.get(req.upload)
    if not u:
        raise HTTPException(404, "That upload is gone — add the file again.")
    info = u["info"]
    if info.get("refuse"):
        raise HTTPException(400, info["refuse"])
    existing = {d["manual"] for d in library.documents()}
    if req.revision_of:
        if req.revision_of not in existing:
            raise HTTPException(400, f"There is no document {req.revision_of!r}.")
        manual = req.revision_of
    else:
        manual = (req.manual or "").strip()
        if not library.ID_RE.match(manual):
            raise HTTPException(400, "Short name: letters, digits, dot, dash, underscore or space; up to 40 characters.")
        if manual.lower() in {m.lower() for m in existing}:
            raise HTTPException(400, f"{manual!r} is already in the library — choose “new revision of {manual}”, "
                                     f"or another short name.")
        if any(j["manual"].lower() == manual.lower() and j["state"] in ("queued", "running") for j in jobs.all_jobs()):
            raise HTTPException(400, f"{manual!r} is already being added.")
    rev = (req.rev or "").strip() or None
    if not rev and not info.get("rev_from_document"):
        raise HTTPException(400, "Give the revision (or date) of this document.")
    _uploads.pop(req.upload)
    return jobs.submit(u["path"], manual, title=(req.title or "").strip() or None, rev=rev, cleanup=u["dir"],
                       filename=info["filename"])


@app.post("/api/jobs/clear")
def jobs_clear():
    jobs.clear_finished()
    return {"ok": True}


class EditReq(BaseModel):
    title: str | None = None
    rev: str | None = None


@app.post("/api/docs/{manual}/edit")
def docs_edit(manual: str, req: EditReq):
    _editable()
    try:
        library.edit(manual, title=req.title, rev=req.rev)
    except KeyError:
        raise HTTPException(404, "no such document")
    return {"ok": True}


@app.delete("/api/docs/{manual}")
def docs_remove(manual: str):
    _editable()
    if jobs.busy():
        raise HTTPException(409, "Documents are being added — remove this one when that has finished.")
    try:
        return library.remove(manual)
    except KeyError:
        raise HTTPException(404, "no such document")


@app.get("/api/docs/{manual}/report")
def docs_report(manual: str):
    text = library.latest_report(manual)
    if text is None:
        raise HTTPException(404, "No revision of this document has been compared yet.")
    return {"manual": manual, "report": text}


@app.post("/api/datafolder/browse")
def datafolder_browse():
    if config.PRIVATE_LAYOUT:
        raise HTTPException(403, "This library's folder is fixed.")
    return {"path": datafolder.browse(str(config.DATA if not config.DATA_MISSING else config.DEFAULT_DATA))}


class FolderReq(BaseModel):
    path: str
    mode: str                          # "move" | "use" | "new"


@app.post("/api/datafolder")
def datafolder_set(req: FolderReq):
    import threading
    try:
        if req.mode == "move":
            if config.DATA_MISSING:
                raise ValueError("The current data folder cannot be found, so there is nothing to move — "
                                 "choose “use the library in that folder”.")
            r = datafolder.move_to(req.path)
        elif req.mode == "use":
            r = datafolder.use_existing(req.path)
        elif req.mode == "new":
            r = datafolder.start_new(req.path)
        else:
            raise ValueError("mode must be 'move' or 'use'")
    except (ValueError, RuntimeError, OSError) as e:
        raise HTTPException(400, str(e))
    threading.Timer(1.5, stop).start()        # nothing may be written to the old folder from here on
    return {**r, "warning": datafolder.warning(req.path), "auto_restart": restart_hook is not None}


@app.get("/api/datafolder/check")
def datafolder_check(path: str):
    p = Path(path)
    return {"exists": p.is_dir(), "has_library": datafolder.has_library(p),
            "empty": p.is_dir() and not any(p.iterdir()), "warning": datafolder.warning(p)}


@app.post("/api/stt")
async def stt(request: Request):
    """Recorded question (webm/opus from the browser) → text, transcribed locally (Whisper)."""
    from . import stt as stt_mod
    audio = await request.body()
    if not audio or len(audio) > 20_000_000:
        raise HTTPException(400, "no audio / too long")
    from starlette.concurrency import run_in_threadpool
    return await run_in_threadpool(stt_mod.transcribe, audio)


@app.on_event("startup")
def _clean_incoming():
    """PDFs left waiting from an earlier run (never confirmed, or the app stopped mid-way) are dropped."""
    import shutil
    if config.INCOMING.is_dir() and not config.DATA_MISSING:
        shutil.rmtree(config.INCOMING, ignore_errors=True)


@app.on_event("startup")
def _warm_stt():
    from . import stt as stt_mod
    stt_mod.warm()


def run(port: int = 8765, open_browser: bool = True) -> None:
    import threading
    import webbrowser

    import uvicorn
    enable_guard(port)
    global _server
    if open_browser:
        threading.Timer(1.5, lambda: webbrowser.open(f"http://127.0.0.1:{port}/")).start()
    _server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    _server.run()


_server = None
restart_hook = None        # set by the desktop window: restart itself instead of stopping


def stop() -> None:
    """After the data folder changed: the window restarts itself; the browser version stops (start it again)."""
    if restart_hook is not None:
        restart_hook()
        return
    if _server is not None:
        print("Data folder changed — the app has stopped. Start it again to use the new folder.")
        _server.should_exit = True
