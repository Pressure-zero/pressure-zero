"""Ask with ChatGPT / Gemini / Grok: the same tools and rules as Claude, with numbered passages and a quote check.

Claude has native citations (ask.py). These providers do not, so:
- tool results are passages numbered [P1], [P2] … (numbers kept for the whole conversation);
- the model must put [P#] after each statement and quote limits / values / steps word for word in double quotes;
- BEFORE anything is shown: unknown [P#] are dropped; every quote must be found word for word in the passage(s)
  cited next to it (or, if none is cited there, in any passage this conversation received). A failing quote gets ONE
  correction round; if it still fails it is shown marked "⚠ not found in the manual" — never silently.
- the answer is then sent to the page as blocks + references in the same events as Claude's (the page is unchanged).

Connections: OpenAI → Responses API (store=False, encrypted reasoning passed back); Gemini, Grok → their
OpenAI-compatible Chat Completions endpoints. Only the question and the retrieved passages are sent.
⚠ Built from the providers' documentation and the SDK's types; not yet run against the real services (no keys) —
only against tests/test_engine.py's fake servers.
"""
from __future__ import annotations

import json
import re
import time
import unicodedata
from dataclasses import dataclass, field

from . import ask as ask_mod
from . import keys
from .providers import PROVIDERS, model_info

CITATION_RULES = """
CITING IN THIS CONVERSATION (absolute):
- Every passage your tools return is numbered: [P1], [P2], … Put the number in square brackets right after each
  statement it supports, e.g.: The maximum is "3 000 kg" [P4]. Several passages: [P4][P7].
- Limits, values, checklist steps and MEL conditions: copy them word for word inside double quotes, from the passage
  you cite right after them. Never change a word inside quotes; shorten only with "…".
- Never cite a number you were not given. Do not add a list of sources — the app shows them.
"""
MARK = " ⚠ *not found in the manual*"
CITE_RE = re.compile(r"\[(P\d+(?:\]\s*\[P\d+|\s*,\s*P\d+)*)\]")
QUOTE_RE = re.compile(r'"([^"\n]{3,400})"|“([^”\n]{3,400})”')


# ---------- the check ----------

def _norm(s: str) -> str:
    s = unicodedata.normalize("NFKC", s).replace("­", "")
    s = s.translate(str.maketrans({"‘": "'", "’": "'", "“": '"', "”": '"', "–": "-", "—": "-", " ": " "}))
    return re.sub(r"\s+", " ", s).strip().casefold()


def quote_found(quote: str, text: str) -> bool:
    """Word for word (case, spacing and typographic quotes/dashes aside); '…' / '...' may skip text, in order."""
    hay, pos = _norm(text), 0
    for part in re.split(r"\s*(?:…|\.\.\.)\s*", _norm(quote)):
        if not part:
            continue
        i = hay.find(part, pos)
        if i < 0:
            return False
        pos = i + len(part)
    return True


@dataclass
class Block:
    text: str
    cites: list[int] = field(default_factory=list)          # passage numbers cited right after this text
    quotes: list[tuple[str, bool, int | None]] = field(default_factory=list)   # (quote, found, passage it was found in)


def check(conv, answer: str) -> tuple[list[Block], list[str], list[int]]:
    """→ (blocks, failing quotes, unknown passage numbers). Pure: nothing is sent or shown here."""
    blocks, unknown, pos = [], [], 0
    for m in list(CITE_RE.finditer(answer)) + [None]:
        seg = answer[pos:m.start()] if m else answer[pos:]
        nums = [int(n) for n in re.findall(r"P(\d+)", m.group(1))] if m else []
        good = [n for n in nums if n in conv.passages]
        unknown += [n for n in nums if n not in conv.passages]
        if seg.strip() or good:
            blocks.append(Block(seg, list(dict.fromkeys(good))))
        pos = m.end() if m else len(answer)
    failing = []
    for b in blocks:
        pool = b.cites or list(conv.passages)
        for qm in QUOTE_RE.finditer(b.text):
            q = qm.group(1) or qm.group(2)
            hit = next((n for n in pool if quote_found(q, conv.passages[n][1])), None)
            b.quotes.append((q, hit is not None, hit))
            if hit is None:
                failing.append(q)
    return blocks, failing, unknown


def _mark_failing(text: str, failing: set[str]) -> str:
    def sub(m):
        q = m.group(1) or m.group(2)
        return m.group(0) + (MARK if q in failing else "")
    return QUOTE_RE.sub(sub, text)


def _passages_text(conv, content) -> str:
    """Tool result (search_result blocks from ask._run_tool) → numbered passages for these providers."""
    if isinstance(content, str):
        return content
    out = []
    for b in content:
        cid = int(b["source"].split(":", 1)[1])
        text = "\n".join(t["text"] for t in b["content"])
        n = conv.pnum.get(cid)
        if n is None:
            n = conv.pnum[cid] = len(conv.pnum) + 1
            conv.passages[n] = (cid, text)
        out.append(f"[P{n}] {b['title']}\n{text}")
    return "\n\n".join(out)


# ---------- connections ----------

@dataclass
class Turn:
    text: str = ""
    calls: list[tuple[str, str, str]] = field(default_factory=list)    # (call id, tool name, JSON arguments)
    stop: str = "done"                  # done | tool | length | refused
    usage: tuple[int, int] = (0, 0)


def _tools_spec(aircraft, api: str) -> list[dict]:
    out = []
    for t in ask_mod._tools(aircraft):
        if api == "responses":
            out.append({"type": "function", "name": t["name"], "description": t["description"],
                        "parameters": t["input_schema"], "strict": False})
        else:
            out.append({"type": "function", "function": {"name": t["name"], "description": t["description"],
                                                         "parameters": t["input_schema"]}})
    return out


class _Responses:
    """OpenAI Responses API. store=False: nothing kept on OpenAI's side; reasoning comes back encrypted and is passed on."""

    def __init__(self, client, model, effort, info):
        self.c, self.model, self.effort, self.info = client, model, effort, info

    def user(self, conv, text):
        conv.messages.append({"role": "user", "content": text})

    def call(self, conv, system, tools) -> Turn:
        kw = {"reasoning": {"effort": self.effort}} if self.info.get("effort") else {}
        r = self.c.responses.create(model=self.model, instructions=system, input=conv.messages, tools=tools,
                                    store=False, include=["reasoning.encrypted_content"],
                                    max_output_tokens=ask_mod.MAX_TOKENS, **kw)
        t = Turn(usage=(getattr(r.usage, "input_tokens", 0) or 0, getattr(r.usage, "output_tokens", 0) or 0))
        for item in r.output:
            d = item.model_dump(exclude_none=True)
            if d.get("type") in ("message", "function_call"):
                d.pop("id", None)                 # not stored server-side; reasoning items keep theirs (required)
            conv.messages.append(d)
            if item.type == "message":
                for part in item.content:
                    if part.type == "output_text":
                        t.text += part.text
                    elif part.type == "refusal":
                        t.stop = "refused"
            elif item.type == "function_call":
                t.calls.append((item.call_id, item.name, item.arguments or "{}"))
        if r.status == "incomplete":
            reason = getattr(r.incomplete_details, "reason", None)
            t.stop = "refused" if reason == "content_filter" else "length"
        elif t.stop != "refused" and t.calls:
            t.stop = "tool"
        return t

    def tool_result(self, conv, call_id, text):
        conv.messages.append({"type": "function_call_output", "call_id": call_id, "output": text})


class _Chat:
    """OpenAI-compatible Chat Completions (Gemini, Grok)."""

    def __init__(self, client, model, effort, info):
        self.c, self.model, self.effort, self.info = client, model, effort, info

    def user(self, conv, text):
        conv.messages.append({"role": "user", "content": text})

    def call(self, conv, system, tools) -> Turn:
        kw = {"reasoning_effort": self.effort} if self.info.get("effort") else {}
        r = self.c.chat.completions.create(model=self.model, messages=[{"role": "system", "content": system}] + conv.messages,
                                           tools=tools, **kw)
        ch = r.choices[0]
        msg = ch.message
        u = r.usage
        t = Turn(text=msg.content or "", usage=((u.prompt_tokens or 0) if u else 0, (u.completion_tokens or 0) if u else 0))
        hist = {"role": "assistant", "content": msg.content or ""}
        if msg.tool_calls:
            hist["tool_calls"] = [{"id": tc.id, "type": "function",
                                   "function": {"name": tc.function.name, "arguments": tc.function.arguments or "{}"}}
                                  for tc in msg.tool_calls]
            t.calls = [(tc.id, tc.function.name, tc.function.arguments or "{}") for tc in msg.tool_calls]
        conv.messages.append(hist)
        if getattr(msg, "refusal", None) or ch.finish_reason == "content_filter":
            t.stop = "refused"
        elif ch.finish_reason == "length":
            t.stop = "length"
        elif t.calls:
            t.stop = "tool"
        return t

    def tool_result(self, conv, call_id, text):
        conv.messages.append({"role": "tool", "tool_call_id": call_id, "content": text})


# ---------- the question ----------

def ask(conv, question: str, effort: str = "low", model: str = ""):
    """Generator of the same UI events as ask.ask(): status / block / text / cite / error / done."""
    from openai import APIError, OpenAI
    info = model_info(model)
    if not info or info["provider"] == "claude":
        yield {"t": "error", "d": f"Unknown model {model!r}."}
        return
    pid = info["provider"]
    p = PROVIDERS[pid]
    key = keys.get(pid)
    if not key:
        yield {"t": "error", "d": f"No API key for {p['label']} — add it in Settings (⚙)."}
        return
    client = OpenAI(api_key=key, base_url=p["base_url"], max_retries=3, timeout=180)
    conn = (_Responses if p["api"] == "responses" else _Chat)(client, model, effort, info)
    system = ask_mod.SYSTEM + CITATION_RULES
    tools = _tools_spec(conv.aircraft, p["api"])
    with conv.lock:
        base = len(conv.messages)
        saved = (dict(conv.pnum), dict(conv.passages))
        conn.user(conv, question)
        t0, tin, tout, stop, corrected = time.time(), 0, 0, None, False
        yield {"t": "status", "d": f"Asking {info['label']}…"}
        while True:
            for _round in range(ask_mod.MAX_TOOL_ROUNDS + 1):
                try:
                    turn = conn.call(conv, system, tools)
                except APIError as e:
                    del conv.messages[base:]
                    conv.pnum, conv.passages = saved
                    yield {"t": "error", "d": f"{p['label']} API error: {e}"}
                    return
                tin, tout = tin + turn.usage[0], tout + turn.usage[1]
                if turn.stop != "tool":
                    break
                for call_id, name, args in turn.calls:
                    try:
                        a = json.loads(args or "{}")
                    except ValueError:
                        a = {}
                    content, status = ask_mod._run_tool(conv, name, a if isinstance(a, dict) else {})
                    yield {"t": "status", "d": status}
                    conn.tool_result(conv, call_id, _passages_text(conv, content))
            else:
                turn = Turn(stop="too_many_rounds")
            stop = turn.stop
            if stop != "done":
                break
            blocks, failing, unknown = check(conv, turn.text)
            if failing and not corrected:
                corrected = True
                yield {"t": "status", "d": f"{len(failing)} quote(s) not found word for word — asking for a correction…"}
                conn.user(conv, "Some quotes in your answer were NOT found word for word in the passages you cited:\n"
                          + "\n".join(f'- "{q}"' for q in failing)
                          + "\nRewrite the whole answer: copy every quote exactly from its passage, or remove the "
                            "quote marks. Keep the [P#] citations.")
                continue
            break
        if stop in ("refused", "length", "too_many_rounds"):
            del conv.messages[base:]
            conv.pnum, conv.passages = saved
            yield {"t": "error", "d": {"refused": f"{p['label']} declined to answer this one.",
                                       "length": "The answer was cut off (length limit).",
                                       "too_many_rounds": "Stopped after too many search rounds — try a narrower question."}[stop]}
        else:
            for n in unknown:
                ask_mod._log({"dropped_citation": f"P{n} (not sent)", "provider": pid})
            bad = set(failing)
            checked = sum(len(b.quotes) for b in blocks)
            for i, b in enumerate(blocks, 1):
                yield {"t": "block", "b": i}
                yield {"t": "text", "b": i, "d": _mark_failing(b.text, bad)}
                for n in b.cites:
                    cid, text = conv.passages[n]
                    found = [q for q, ok, where in b.quotes if ok and where == n]
                    cited = max(found, key=len) if found else ask_mod._best_excerpt(text, b.text).rstrip(" …")
                    ref = ask_mod.make_ref(cid, cited)
                    if ref:
                        yield {"t": "cite", "b": i, "ref": ref}
            yield {"t": "status", "d": (f"{checked - len(bad)} of {checked} quote(s) found word for word in the manuals"
                                        + (f"; {len(bad)} marked ⚠" if bad else "")) if checked else
                   "No quoted values in this answer."}
        pr = info.get("in"), info.get("out")
        cost = None if None in pr else (tin * pr[0] + tout * pr[1]) / 1e6
        conv.cost += cost or 0
        ask_mod._log({"conv": conv.id, "provider": pid, "model": model, "effort": effort, "aircraft": conv.aircraft,
                      "question": question[:300], "stop": stop, "usage": {"in": tin, "out": tout},
                      "cost_usd": round(cost, 4) if cost is not None else None, "secs": round(time.time() - t0, 1),
                      "quotes_failing": len(set(failing)) if stop == "done" else None})
        yield {"t": "done", "cost": round(cost, 4) if cost is not None else None, "conv_cost": round(conv.cost, 4),
               "conv": conv.id, "secs": round(time.time() - t0, 1)}
