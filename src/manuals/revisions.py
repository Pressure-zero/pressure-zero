"""Revision handling: compare two revisions of a manual, write the "what changed" report, flag stale study guides."""
from __future__ import annotations

import difflib
import json
import re
from collections import Counter, defaultdict
from datetime import date
from pathlib import Path

from . import config
from .fleetdesc import describe
from .search import load_fleet

NUM_RE = re.compile(r"\d[\d ,.]*\d|\d")


def _sections(con, rev_id):
    """Sections keyed by (path, occurrence) — the same heading can legitimately appear twice."""
    seen = Counter()
    out = {}
    for s in con.execute("SELECT * FROM sections WHERE revision_id=? AND kind='content' ORDER BY seq", (rev_id,)):
        k = s["path"]
        seen[k] += 1
        out[(k, seen[k])] = dict(s)
    return out


def _flags(old_lines: list[str], new_lines: list[str]) -> list[str]:
    flags = []
    if any(l.startswith("Applicable to:") for l in old_lines + new_lines):
        flags.append("APPLICABILITY")
    if Counter(NUM_RE.findall(" ".join(old_lines))) != Counter(NUM_RE.findall(" ".join(new_lines))):
        flags.append("NUMBERS")
    return flags


def diff_revisions(con, old_id: int, new_id: int, max_lines: int = 60) -> dict:
    old, new = _sections(con, old_id), _sections(con, new_id)
    old_by_hash = defaultdict(list)
    for k, s in old.items():
        old_by_hash[s["text_hash"]].append(k)
    changed, added, removed, moved = [], [], [], []
    for k, s in new.items():
        if k in old:
            o = old[k]
            if o["text_hash"] != s["text_hash"]:
                ol, nl = o["text"].splitlines(), s["text"].splitlines()
                d = [l for l in difflib.unified_diff(ol, nl, lineterm="", n=1) if not l.startswith(("---", "+++"))]
                minus = [l[1:] for l in d if l.startswith("-")]
                plus = [l[1:] for l in d if l.startswith("+")]
                changed.append({"key": k, "number": s["number"], "title": s["title"], "path": s["path"],
                                "ref": s["ref_start"], "pdf": s["page_start"], "flags": _flags(minus, plus),
                                "diff": d[:max_lines], "truncated": len(d) > max_lines})
        else:
            added.append(s)
    for k, o in old.items():
        if k not in new:
            removed.append(o)
    # an added + removed pair with identical text = a moved/renamed section
    new_hashes = {s["text_hash"]: s for s in added}
    for o in list(removed):
        if o["text_hash"] in new_hashes and o["text"].strip():
            n = new_hashes.pop(o["text_hash"])
            moved.append({"from": o["path"], "to": n["path"], "ref": n["ref_start"]})
            removed.remove(o)
            added.remove(n)
    unchanged = sum(1 for k in new if k in old and old[k]["text_hash"] == new[k]["text_hash"])
    return {"changed": changed, "added": added, "removed": removed, "moved": moved, "unchanged": unchanged}


def has_changes(d: dict) -> bool:
    return bool(d["changed"] or d["added"] or d["removed"] or d["moved"])


def check_guides(con, guides_dir: Path | None = None) -> list[dict]:
    """For every study guide: which of the sections it was built from have changed or gone in the current revisions."""
    guides_dir = guides_dir or config.GUIDES
    current = defaultdict(set)   # (manual, number, title) -> {text_hash}
    for r in con.execute("SELECT r.manual, s.number, s.title, s.text_hash FROM sections s JOIN revisions r "
                         "ON r.id=s.revision_id WHERE r.status='current'"):
        current[(r["manual"], r["number"], r["title"])].add(r["text_hash"])
    out = []
    for src in sorted(guides_dir.glob("*/*.sources.json")):
        data = json.loads(src.read_text(encoding="utf-8"))
        stale = []
        for s in data["sections"]:
            hashes = current.get((s["manual"], s["number"], s["title"]))
            if not hashes:
                stale.append({**s, "why": "section no longer in the current revision"})
            elif s["text_hash"] not in hashes:
                stale.append({**s, "why": "text changed"})
        out.append({"guide": src.name.replace(".sources.json", ""), "folder": src.parent.name,
                    "built": data.get("built"), "sections": len(data["sections"]), "stale": stale})
    return out


def write_report(con, manual: str, old_id: int, new_id: int, d: dict, guides: list[dict], warnings: list[str]) -> Path:
    fleet = load_fleet(con)
    o = con.execute("SELECT * FROM revisions WHERE id=?", (old_id,)).fetchone()
    n = con.execute("SELECT * FROM revisions WHERE id=?", (new_id,)).fetchone()
    def when(r):
        return f" ({r['rev_date']})" if r["rev_date"] else ""

    L = [f"# {manual}: what changed — {o['rev_label']}{when(o)} → {n['rev_label']}{when(n)}", "",
         f"Generated {date.today().isoformat()}. Sections compared: {d['unchanged'] + len(d['changed'])} matched "
         f"({d['unchanged']} unchanged, **{len(d['changed'])} changed**), **{len(d['added'])} added**, "
         f"**{len(d['removed'])} removed**, {len(d['moved'])} moved/renamed.", ""]
    if warnings:
        L += ["## ⚠ Ingest warnings", ""] + [f"- {w}" for w in warnings] + [""]
    flagged = [c for c in d["changed"] if c["flags"]]
    if flagged:
        L += ["## ★ Changes to numbers or applicability (read these first)", ""]
        L += [f"- **{c['number']} {c['title']}** — {', '.join(c['flags'])} — p. {c['ref']} (PDF p.{c['pdf']})" for c in flagged]
        L.append("")
    stale = [g for g in guides if g["stale"]]
    L += ["## Study guides affected", ""]
    if not stale:
        L += ["None — every study guide is still based on current text.", ""]
    for g in stale:
        L += [f"- **{g['guide']}** (built {g['built']}): {len(g['stale'])} of {g['sections']} source sections changed — "
              f"rebuild with `uv run manuals guide {g['folder']}` and re-check its wording:"]
        L += [f"  - {s['manual']} {s['number']} {s['title']} — {s['why']}" for s in g["stale"][:30]]
    L.append("")
    if d["changed"]:
        L += ["## Changed sections", ""]
        for c in d["changed"]:
            L += [f"### {c['number']} {c['title']}" + (f"  ⚠ {', '.join(c['flags'])}" if c["flags"] else ""),
                  f"*{c['path']} — p. {c['ref']} (PDF p.{c['pdf']})*", "", "```diff"] + c["diff"] + \
                 (["… (diff truncated — read the section)"] if c["truncated"] else []) + ["```", ""]
    for title, items in (("Added sections", d["added"]), ("Removed sections", d["removed"])):
        if items:
            L += [f"## {title}", ""] + [f"- {s['number']} {s['title']} — {s['path']} — p. {s['ref_start']} "
                                        f"— applies to: {describe(s['applicability'], fleet)}" for s in items] + [""]
    if d["moved"]:
        L += ["## Moved / renamed (identical text)", ""] + [f"- {m['from']} → **{m['to']}** (p. {m['ref']})" for m in d["moved"]] + [""]
    out = config.CHANGES / manual
    out.mkdir(parents=True, exist_ok=True)
    safe = lambda x: re.sub(r"[^A-Za-z0-9]+", "_", str(x)).strip("_")
    path = out / f"{manual}_{safe(o['rev_label'])}__to__{safe(n['rev_label'])}_{date.today().isoformat()}.md"
    path.write_text("\n".join(L), encoding="utf-8")
    return path
