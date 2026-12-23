"""Ask: answers from the manuals only, via the Claude API (Opus 5.5), with every claim cited to an indexed passage.

How it works
- Claude gets two tools: search_manuals (the same hybrid search Claude Code uses) and read_section. Their results are
  `search_result` blocks with citations enabled; `source` = "chunk:<id>", so every citation maps back to one indexed
  passage → manual, revision, PDF page(s). The app then finds the cited words on the original page (pdfview.locate).
- The aircraft chosen in the app filters every search (blocks marked for OTHER registrations are dropped).
- A citation whose source is not a chunk this conversation actually received is dropped and logged — never shown.
- Only the question and the retrieved passages go to the API. The key is read from the environment or a file in the
  user's profile — never from the synced project folder.
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

from . import config
from .profile import P
from .search import describe_applic, load_fleet, search
from .store import connect

MODEL = "claude-opus-5-5"                # default
PRICES = {"claude-opus-5-5": (4.0, 20.0), "claude-sonnet-5-5": (2.0, 10.0),   # USD per million tokens in/out
          "claude-haiku-5-5": (0.10, 0.50)}    # Haiku: prompt <= 100K tokens (always true here)
SETTINGS = config.USER_DIR / "settings.json"
MAX_TOKENS = 16000
MAX_TOOL_ROUNDS = 8
KEY_FILE = config.USER_DIR / "anthropic_key.txt"
COST_LOG = config.LOGS / "ask_costs.jsonl"


def manual_ids() -> list[str]:
    """Manual ids offered to Claude: the profile's fixed list, else the manuals currently indexed."""
    if P.fixed_manual_ids is not None:
        return list(P.fixed_manual_ids)
    con = connect()
    try:
        return [r[0] for r in con.execute("SELECT DISTINCT manual FROM revisions WHERE status='current' ORDER BY manual")]
    finally:
        con.close()


# The opening lines (who asks, which manuals, which fleet) come from the profile; the rules are the app's own.
SYSTEM = P.ask_intro + """
RULES — these are absolute:
1. Answer ONLY from passages returned by your tools in this conversation. Never from general knowledge, never from
   memory of other Airbus documentation. Search before answering; search again with other words if the first results
   do not answer the question; use read_section when a hit is only part of a section.
2. Every factual statement must be cited to the passage it comes from. Quote limits, values, checklist steps and MEL
   conditions word for word.
3. Applicability: each passage carries "Applicable to". State it. Where versions differ by aircraft, give each version
   separately with its registrations. "not marked in manual" does NOT mean all aircraft.
4. Text extracted from TABLES can lose its row/column pairing. For any value read from a table, say so plainly and
   point to the page so it can be checked on the original (the app shows it).
5. If the passages do not contain the answer, say "Not found in the manuals" and say what you searched. Do not fill gaps.
6. Archived (superseded) revisions only when the pilot asks about an older revision or what changed; label them ARCHIVED.
7. BE BRIEF — he is a pilot studying, not reading a report. Lead with the direct answer in one or two sentences
   (the limit/value/yes-no, quoted and cited). Then only the conditions that change it (per aircraft, phase, MEL
   category) as a few short bullets. Aim for under 120 words; go longer only when he asks for detail or the question
   genuinely needs a sequence (e.g. a procedure). No preamble, no restating the question, no summary at the end, no
   list of what you searched (unless nothing was found). Plain markdown (bold, bullets); no tables or headings.
8. Search efficiently: one well-chosen search is usually enough; add a second only if the first did not answer it.
"""


def _tools(aircraft: str | None) -> list[dict]:
    ids = manual_ids()
    enum = {"enum": ids} if ids else {}          # an empty library: no enum (an empty one is not a valid schema)
    filt = (f" Results are already filtered to aircraft {aircraft} (blocks marked only for other aircraft are dropped)."
            if aircraft else " No aircraft is selected: results cover the whole fleet — check each block's applicability.")
    return [
        {"name": "search_manuals", "eager_input_streaming": True,
         "description": "Hybrid keyword + meaning search across the indexed manuals (current revisions by default). "
                        "Returns passages with manual, section, printed page reference, revision and applicability."
                        + filt,
         "input_schema": {"type": "object", "properties": {
             "query": {"type": "string", "description": "What to look for — use the manuals' own terms where known"},
             "manual": {"type": "string", **enum, "description": "Optional: search one manual only"},
             "include_archived": {"type": "boolean", "description": "Also search superseded revisions (default false)"},
             "k": {"type": "integer", "description": "Number of passages, 1-12 (default 8)"}},
             "required": ["query"]}},
        {"name": "read_section", "eager_input_streaming": True,
         "description": "Read a whole section (and its sub-sections) of the CURRENT revision. `section` = number "
                        "('DSC-28-10-20', '28-51-03', '4.3.3'), exact title, or a path fragment.",
         "input_schema": {"type": "object", "properties": {
             "manual": {"type": "string", **enum},
             "section": {"type": "string"}},
             "required": ["manual", "section"]}},
    ]


def api_key() -> str | None:
    """Credential Manager → ANTHROPIC_API_KEY → the key file (keys.py)."""
    from . import keys
    return keys.get("claude")


# ---------- passages → search_result blocks ----------

def _blocks(text: str) -> list[str]:
    """Split a passage into citable text blocks (the API cites whole blocks): source lines, merged so each block has
    at least ~12 words; the 'Applicable to:' line always on its own."""
    out: list[str] = []
    for line in (l.strip() for l in text.splitlines()):
        if not line:
            continue
        if out and not line.startswith("Applicable to:") and not out[-1].startswith("Applicable to:") \
                and len(out[-1].split()) < 12:
            out[-1] += " " + line
        else:
            out.append(line)
    return out or [text.strip() or "(empty)"]


CHUNK_SQL = ("SELECT c.id, c.text, c.applicability, c.page_start, c.page_end, c.ref_start, c.ref_end, c.revision_id, "
             "s.number, s.title, s.path, r.manual, r.rev_label, r.rev_date, r.status "
             "FROM chunks c JOIN sections s ON s.id=c.section_id JOIN revisions r ON r.id=c.revision_id ")


def chunk_info(con, cid: int, fleet: dict) -> dict | None:
    r = con.execute(CHUNK_SQL + "WHERE c.id=?", (cid,)).fetchone()
    if not r:
        return None
    ref = r["ref_start"] if r["ref_start"] == r["ref_end"] else f"{r['ref_start']} – {r['ref_end']}"
    return {"chunk": r["id"], "manual": r["manual"], "section": r["number"], "title": r["title"], "path": r["path"],
            "page_ref": ref, "ref_start": r["ref_start"], "ref_end": r["ref_end"],
            "pdf_pages": list(range(r["page_start"], (r["page_end"] or r["page_start"]) + 1)),
            "rev_id": r["revision_id"], "rev": r["rev_label"], "rev_date": r["rev_date"], "status": r["status"],
            "applicability": describe_applic(r["applicability"], fleet), "text": r["text"]}


def _result_block(info: dict) -> dict:
    arch = " — ARCHIVED revision" if info["status"] != "current" else ""
    title = (f"{info['manual']} {info['section']} {info['title']} — {info['page_ref']} — Rev {info['rev']} "
             f"({info['rev_date']}){arch} — Applicable to: {info['applicability']}")
    return {"type": "search_result", "source": f"chunk:{info['chunk']}", "title": title[:500],
            "content": [{"type": "text", "text": t} for t in _blocks(info["text"])],
            "citations": {"enabled": True}}


def _section_chunks(con, manual: str, ref: str, limit_chars: int = 50000) -> list[int]:
    rev = con.execute("SELECT id FROM revisions WHERE manual=? AND status='current'", (manual,)).fetchone()
    if not rev:
        return []
    head = None
    for sql, arg in (("number = ?", ref), ("lower(title) = lower(?)", ref), ("lower(path) LIKE lower(?)", f"%{ref}%")):
        head = con.execute(f"SELECT * FROM sections WHERE revision_id=? AND kind='content' AND {sql} ORDER BY seq LIMIT 1",
                           (rev["id"], arg)).fetchone()
        if head:
            break
    if not head:
        return []
    ids = [head["id"]]
    for s in con.execute("SELECT id, level FROM sections WHERE revision_id=? AND seq>? ORDER BY seq", (rev["id"], head["seq"])):
        if s["level"] <= head["level"]:
            break
        ids.append(s["id"])
    out, total = [], 0
    for sid in ids:
        for c in con.execute("SELECT id, length(text) n FROM chunks WHERE section_id=? ORDER BY seq", (sid,)):
            if total + c["n"] > limit_chars:
                return out
            out.append(c["id"])
            total += c["n"]
    return out


# ---------- the conversation ----------

class Conversation:
    def __init__(self, aircraft: str | None, provider: str = "claude"):
        self.id = uuid.uuid4().hex[:12]
        self.aircraft = aircraft
        self.provider = provider                   # each provider keeps its own message format
        self.pnum: dict[int, int] = {}             # chunk id → passage number [P#] (ChatGPT / Gemini / Grok)
        self.passages: dict[int, tuple[int, str]] = {}   # passage number → (chunk id, text sent)
        self.messages: list[dict] = []
        self.sent: dict[int, list[str]] = {}       # chunk id → the text blocks Claude received
        self.lock = threading.Lock()
        self.cost = 0.0


_convs: dict[str, Conversation] = {}


def conversation(conv_id: str | None, aircraft: str | None, provider: str = "claude") -> Conversation:
    c = _convs.get(conv_id or "")
    if c is None or c.aircraft != aircraft or c.provider != provider:   # new aircraft / provider = fresh conversation
        c = Conversation(aircraft, provider)
        _convs[c.id] = c
    return c


def _run_tool(conv: Conversation, name: str, args: dict) -> tuple[list[dict] | str, str]:
    """→ (tool_result content, one-line status for the UI)."""
    con = connect()
    try:
        fleet = load_fleet(con)
        ids_ok = manual_ids()
        if name == "search_manuals":
            q = args.get("query")
            if not isinstance(q, str) or not q.strip():
                return "Invalid input: 'query' must be a non-empty string.", "search: invalid input"
            manual = args.get("manual") if args.get("manual") in ids_ok else None
            k = args.get("k") if isinstance(args.get("k"), int) else 8
            hits = search(q, manual=manual, k=max(1, min(k, 12)), include_archived=bool(args.get("include_archived")),
                          aircraft=conv.aircraft)
            ids = [h["chunk_id"] for h in hits]
            status = f"Searched {manual or 'all manuals'}: “{q}” → {len(ids)} passages"
        elif name == "read_section":
            manual, sec = args.get("manual"), args.get("section")
            if manual not in ids_ok or not isinstance(sec, str) or not sec.strip():
                return "Invalid input: need manual (one of the listed ids) and section.", "read: invalid input"
            ids = _section_chunks(con, manual, sec.strip())
            status = f"Read {manual} {sec} → {len(ids)} passages"
        else:
            return f"Unknown tool {name}", f"unknown tool {name}"
        if not ids:
            return "No passages found.", status
        blocks = []
        for cid in ids:
            info = chunk_info(con, cid, fleet)
            if info:
                b = _result_block(info)
                conv.sent[cid] = [t["text"] for t in b["content"]]
                blocks.append(b)
        return blocks, status
    finally:
        con.close()


def resolve_citation(conv: Conversation, cit) -> dict | None:
    """A search_result citation → a reference the app can open: manual, page, label, applicability, highlight."""
    from .pdfview import locate
    m = re.fullmatch(r"chunk:(\d+)", getattr(cit, "source", "") or "")
    if not m or int(m.group(1)) not in conv.sent:
        return None                                  # not something we gave Claude → never shown
    return make_ref(int(m.group(1)), cit.cited_text or "")


def make_ref(cid: int, cited: str) -> dict | None:
    """Chunk + the words to highlight → a reference the app can open (page, printed ref, highlight rectangles)."""
    from .pdfview import locate
    con = connect()
    try:
        info = chunk_info(con, cid, load_fleet(con))
    finally:
        con.close()
    if not info:
        return None
    loc = locate(info["rev_id"], info["pdf_pages"], cited)
    best = loc[0] if loc else None
    page = best["page"] if best else info["pdf_pages"][0]
    if len(info["pdf_pages"]) == 1 or page == info["pdf_pages"][0]:
        printed = info["ref_start"]
    elif page == info["pdf_pages"][-1]:
        printed = info["ref_end"]
    else:
        printed = info["page_ref"]
    info.pop("text")
    info.update({"cited_text": cited, "page": page, "rects": best["rects"] if best else [],
                 "located": bool(best) and best["words_matched"] >= max(3, 0.5 * best["words_total"]),
                 "printed_ref": printed,
                 "label": f"{info['manual']} {printed or info['section']}"})
    return info


def _with_cache_mark(messages: list[dict]) -> list[dict]:
    """Copy of the history with a cache breakpoint on the last block, so each search round (and each follow-up
    question) re-reads the earlier passages from the prompt cache at 0.1x instead of paying full price again.
    The stored history itself is never marked (the API allows only 4 breakpoints per request)."""
    if not messages:
        return messages
    last = dict(messages[-1])
    content = last["content"]
    if isinstance(content, str):
        content = [{"type": "text", "text": content}]
    else:
        content = [b if isinstance(b, dict) else b.model_dump(exclude_none=True) for b in content]
    content = content[:-1] + [{**content[-1], "cache_control": {"type": "ephemeral"}}]
    last["content"] = content
    return messages[:-1] + [last]


def ask(conv: Conversation, question: str, effort: str = "low", model: str = MODEL):
    """Generator of UI events: {"t": "status"|"text"|"cite"|"error"|"done", …}."""
    import anthropic
    key = api_key()
    if not key:
        yield {"t": "error", "d": "No Claude API key — add it in Settings (⚙), or put it in "
                                  f"{KEY_FILE} (one line), and try again."}
        return
    client = anthropic.Anthropic(api_key=key, max_retries=3)
    with conv.lock:
        base = len(conv.messages)       # on any failure the conversation is rolled back to here
        conv.messages.append({"role": "user", "content": question})
        t0, usage_tot = time.time(), {"in": 0, "out": 0, "cache_w": 0, "cache_r": 0}
        block_seq = 0
        stop = None
        for _round in range(MAX_TOOL_ROUNDS + 1):
            json_retries = 0
            while True:
                try:
                    with client.messages.stream(
                        model=model, max_tokens=MAX_TOKENS,
                        system=[{"type": "text", "text": SYSTEM, "cache_control": {"type": "ephemeral"}}],
                        tools=_tools(conv.aircraft), messages=_with_cache_mark(conv.messages),
                        output_config={"effort": effort},
                    ) as stream:
                        cur = {}
                        for ev in stream:
                            if ev.type == "content_block_start" and ev.content_block.type == "text":
                                block_seq += 1
                                cur[ev.index] = block_seq
                                yield {"t": "block", "b": block_seq}
                            elif ev.type == "content_block_delta":
                                if ev.delta.type == "text_delta":
                                    yield {"t": "text", "b": cur.get(ev.index, block_seq), "d": ev.delta.text}
                                elif ev.delta.type == "citations_delta":
                                    ref = resolve_citation(conv, ev.delta.citation)
                                    if ref:
                                        yield {"t": "cite", "b": cur.get(ev.index, block_seq), "ref": ref}
                                    else:
                                        _log({"dropped_citation": str(ev.delta.citation)[:300]})
                        msg = stream.get_final_message()
                    break
                except ValueError:                     # tool input JSON the SDK could not parse at all
                    json_retries += 1
                    if json_retries > 2:
                        del conv.messages[base:]
                        yield {"t": "error", "d": "Claude's tool call could not be read (3 tries). Ask again."}
                        return
                except anthropic.APIError as e:
                    del conv.messages[base:]
                    yield {"t": "error", "d": f"Claude API error: {e}"}
                    return
            u = msg.usage
            usage_tot["in"] += u.input_tokens or 0
            usage_tot["out"] += u.output_tokens or 0
            usage_tot["cache_w"] += u.cache_creation_input_tokens or 0
            usage_tot["cache_r"] += u.cache_read_input_tokens or 0
            conv.messages.append({"role": "assistant", "content": msg.content})
            stop = msg.stop_reason
            if stop == "pause_turn":
                continue
            tool_uses = [b for b in msg.content if b.type == "tool_use"]
            if stop == "refusal" or not tool_uses:
                break
            if stop == "max_tokens":
                break
            results = []
            for tu in tool_uses:
                args = tu.input if isinstance(tu.input, dict) else {}
                content, status = _run_tool(conv, tu.name, args)
                yield {"t": "status", "d": status}
                results.append({"type": "tool_result", "tool_use_id": tu.id, "content": content,
                                **({"is_error": True} if isinstance(content, str) and content.startswith(("Invalid", "Unknown")) else {})})
            conv.messages.append({"role": "user", "content": results})
        else:
            stop = "too_many_rounds"
        if stop in ("refusal", "max_tokens", "too_many_rounds"):
            del conv.messages[base:]     # an unfinished turn (e.g. a tool call without its result) would break the next question
        from .providers import price
        pin, pout = price(model) or PRICES[model]
        cost = (usage_tot["in"] + 1.25 * usage_tot["cache_w"] + 0.1 * usage_tot["cache_r"]) * pin / 1e6 \
            + usage_tot["out"] * pout / 1e6
        conv.cost += cost
        if stop == "refusal":
            yield {"t": "error", "d": "Claude declined to answer this one."}
        elif stop == "max_tokens":
            yield {"t": "error", "d": "The answer was cut off (length limit)."}
        elif stop == "too_many_rounds":
            yield {"t": "error", "d": "Stopped after too many search rounds — try a narrower question."}
        _log({"conv": conv.id, "provider": "claude", "model": model, "effort": effort, "aircraft": conv.aircraft, "question": question[:300], "stop": stop,
              "usage": usage_tot, "cost_usd": round(cost, 4), "secs": round(time.time() - t0, 1)})
        yield {"t": "done", "cost": round(cost, 4), "conv_cost": round(conv.cost, 4), "conv": conv.id,
               "secs": round(time.time() - t0, 1)}


def _log(rec: dict) -> None:
    COST_LOG.parent.mkdir(parents=True, exist_ok=True)
    rec = {"at": datetime.now(timezone.utc).isoformat(timespec="seconds"), **rec}
    with open(COST_LOG, "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")


# ---------- free mode: search only, no API call ----------

STOPWORDS = set("""a an and are as at be by can do does for from how i if in is it of on or should the to what when where
which who why with during after before must shall my we our any what's whats there their this that these those max
maximum minimum min tell me about allowed""".split())


def _stem(w: str) -> str:
    return w.lower()[:5]


def _best_excerpt(text: str, question: str, max_words: int = 90) -> str:
    """The part of a passage that best matches the question: the best-scoring text block plus its neighbours."""
    blocks = [b for b in _blocks(text) if not b.startswith("Applicable to:")] or _blocks(text)
    q = {_stem(w) for w in re.findall(r"[A-Za-z]{3,}", question) if w.lower() not in STOPWORDS}
    nums = set(re.findall(r"\d+", question))

    def score(b: str) -> float:
        words = {_stem(w) for w in re.findall(r"[A-Za-z]{3,}", b)}
        return len(q & words) + 0.5 * len(nums & set(re.findall(r"\d+", b))) + (0.3 if re.search(r"\d", b) else 0)

    i = max(range(len(blocks)), key=lambda j: score(blocks[j]))
    lo, hi = i, i + 1
    while True:                          # grow around the best block while it fits
        grown = False
        for j in (hi, lo - 1):
            if 0 <= j < len(blocks) and len(" ".join(blocks[min(lo, j):max(hi, j + 1)]).split()) <= max_words:
                lo, hi = min(lo, j), max(hi, j + 1)
                grown = True
        if not grown:
            break
    out = " ".join(blocks[lo:hi])
    words = out.split()
    return " ".join(words[:max_words]) + (" …" if len(words) > max_words else "")


def search_answer(question: str, aircraft: str | None, k: int = 5) -> list[dict]:
    """Free answer: the best passages, each with an excerpt and a reference that opens the page highlighted."""
    out = []
    for h in search(question, k=k, aircraft=aircraft):
        excerpt = _best_excerpt(h["text"], question)
        ref = make_ref(h["chunk_id"], excerpt.rstrip(" …"))
        if ref:
            ref["applicability"] = h["applicability"]   # includes "ALSO IDENTICAL FOR …" merges
            out.append({"excerpt": excerpt, "ref": ref})
    return out


# ---------- monthly budget ----------

def settings() -> dict:
    try:
        return json.loads(SETTINGS.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save_settings(d: dict) -> None:
    SETTINGS.parent.mkdir(parents=True, exist_ok=True)
    SETTINGS.write_text(json.dumps(d, indent=1), encoding="utf-8")


def spent_this_month() -> float:
    """Sum of logged API cost for the current calendar month (UTC), from this machine's cost log."""
    if not COST_LOG.exists():
        return 0.0
    month = datetime.now(timezone.utc).strftime("%Y-%m")
    total = 0.0
    for line in COST_LOG.read_text(encoding="utf-8").splitlines():
        try:
            r = json.loads(line)
        except ValueError:
            continue
        if r.get("cost_usd") is not None and str(r.get("at", "")).startswith(month):
            total += r["cost_usd"]
    return round(total, 4)


def budget_status() -> dict:
    b = settings().get("monthly_budget_usd")
    spent = spent_this_month()
    return {"budget": b, "spent": spent, "over": b is not None and spent >= b}
