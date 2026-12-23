"""manuals ingest | search | section | list | fleet | changes | guides | guide | test"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import config
from .profile import P
from .search import search, read_section, list_manuals, fleet_table, format_hit
from .store import connect


from .library import detect_format as _detect_format   # noqa: E402 (kept under its old name)


def cmd_ingest(a):
    """Index a manual. If the manual already has a current revision, the new PDF is indexed as a CANDIDATE,
    compared section by section, and only goes live if its content actually differs (old one → archived)."""
    from .library import ingest, Refused
    try:
        ingest(a.pdf, a.manual, replace=a.replace, applic=a.applic, rev=a.rev, title=a.title)
    except Refused as e:
        print(f"⚠ {e}")


def cmd_reembed(a):
    """Re-make every passage's search vector with the current model (after the model changed)."""
    from .library import reembed, search_status
    st = search_status()
    if not st["needs_reindex"] and not a.force:
        print(f"The index already uses {st['app_model']} ({st['passages']} passages) — nothing to do (--force to redo).")
        return
    reembed()


def cmd_update(a):
    """Process every PDF in inbox/: identical files are skipped, new revisions are compared and go live if changed."""
    import fnmatch
    manifest = {k: v for k, v in json.loads((config.ROOT / "library.json").read_text(encoding="utf-8")).items()
                if not k.startswith("_")}
    pdfs = sorted(config.INBOX.glob("*.pdf"))
    unknown = []
    for pdf in pdfs:
        spec = next((v for pat, v in manifest.items() if fnmatch.fnmatch(pdf.name, pat)), None)
        if not spec:
            unknown.append(pdf.name)
            continue
        print(f"\n######## {pdf.name} → {spec['manual']}")
        cmd_ingest(argparse.Namespace(pdf=str(pdf), manual=spec["manual"], replace=False, applic=spec.get("applic"),
                                      rev=spec.get("rev"), title=spec.get("title")))
    if unknown:
        print("\n⚠ Not processed — no entry in library.json (tell Claude which manual these are): " + ", ".join(unknown))


def cmd_changes(a):
    """Show the most recent 'what changed' report for a manual."""
    reports = sorted((config.CHANGES / a.manual).glob("*.md"), key=lambda p: p.stat().st_mtime)
    if not reports:
        print(f"No change reports for {a.manual} yet."); return
    print(reports[-1].read_text(encoding="utf-8"))


def cmd_guides(a):
    """Which study guides are still based on current text."""
    from .revisions import check_guides
    con = connect()
    try:
        for g in check_guides(con):
            state = "UP TO DATE" if not g["stale"] else f"OUT OF DATE — {len(g['stale'])} source section(s) changed"
            print(f"{g['guide']} (built {g['built']}, {g['sections']} source sections): {state}")
            for s in g["stale"][:20]:
                print(f"    {s['manual']} {s['number']} {s['title']} — {s['why']}")
    finally:
        con.close()


def cmd_search(a):
    for i, h in enumerate(search(a.query, manual=a.manual, k=a.k, aircraft=a.aircraft, include_archived=a.archived), 1):
        print(f"--- #{i} score {h['score']} {h['matched_by']}")
        txt = format_hit(h)
        print(txt if a.full else txt[:700])


def cmd_section(a):
    r = read_section(a.manual, a.ref)
    if not r:
        print("not found"); return
    print(f"{a.manual} Rev {r['manual_rev']} — {r['path']} ({r['sections']} sections; figures on PDF pages {r['figure_pages']})")
    print(r["text"] if a.full else r["text"][:4000])


def cmd_list(a):
    for r in list_manuals():
        print(f"{r['manual']:9} rev {r['rev_label']!s:12} {r['rev_date']!s:12} {r['pages']:5} pages "
              f"{r['sections']:5} sections {r['chunks']:6} passages  {r['status']}"
              + (f"  [whole manual: {r['default_applic']}]" if r['default_applic'] else ""))


def cmd_fleet(a):
    con = connect()
    try:
        if a.set_radar:
            reg, radar = a.set_radar
            con.execute("UPDATE fleet SET radar=?, radar_source=?, confirmed_by_dean=? WHERE reg=?",
                        (radar, a.source or "set manually", 1 if a.confirmed else 0, reg))
            con.commit()
    finally:
        con.close()
    for r in fleet_table():
        print(f"{r['reg']}  MSN {r['msn']}  {r['model']:9} {r['variant'] or '?':10} radar={r['radar'] or 'UNCONFIRMED':9}"
              f" {P.fleet_confirmed_cli if r['confirmed_by_dean'] else ''}  src: {r['radar_source'] or '-'}")


def cmd_guide(a):
    """Rebuild a study guide: figures → HTML → sources record → PDF (via headless Edge)."""
    import subprocess
    from .figures import export_topic_figures
    from .guide_render import render, record_sources
    from .topics import topic_sections, TOPICS
    gdir = config.ROOT / "guides" / a.topic
    md = next(gdir.glob("*.md"))
    secs = topic_sections(a.topic)
    figdir = gdir / "fig_all"
    if a.refresh_figures or not (figdir / "index.json").exists():
        export_topic_figures([s for s in secs if s["manual"] == "FCOM" and s["number"].startswith(f"DSC-{TOPICS[a.topic]['ata']}")], figdir)
    name = f"A330-{TOPICS[a.topic]['title'].replace(' ', '-')}-Study-Guide"
    out = gdir / f"{name}.html"
    print(render(md, figdir, out))
    record_sources(secs, gdir / f"{name}.sources.json")
    edge = next((p for p in (Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"),
                             Path(r"C:\Program Files\Microsoft\Edge\Application\msedge.exe")) if p.exists()), None)
    if edge:
        pdf = gdir / f"{name}.pdf"
        subprocess.run([str(edge), "--headless=new", "--disable-gpu", "--no-pdf-header-footer",
                        f"--print-to-pdf={pdf}", out.resolve().as_uri()], check=False, timeout=180)
        print(f"PDF: {pdf} ({pdf.stat().st_size / 1e6:.1f} MB)" if pdf.exists() else "PDF not produced")


def cmd_test(a):
    """Run tests/*_questions.json: the expected section must appear in the top N results."""
    files = sorted(config.TESTS.glob("*_questions.json")) if not a.file else [config.TESTS / a.file]
    total = passed = 0
    for f in files:
        qs = json.loads(f.read_text(encoding="utf-8"))
        print(f"== {f.name}: {len(qs)} questions (pass = expected section in top {a.top})")
        for q in qs:
            total += 1
            hits = search(q["question"], manual=q.get("manual"), k=a.top, aircraft=q.get("aircraft"))
            got = [h["section"] for h in hits]
            exp = q["expect_section"] if isinstance(q["expect_section"], list) else [q["expect_section"]]
            exp_l = [e.lower() for e in exp]
            pos = next((i + 1 for i, h in enumerate(hits)
                        if h["section"] in exp or h["title"].lower() in exp_l), None)
            if pos and q.get("expect_applic"):   # the hit must also be the block for the asked aircraft
                pos = pos if q["expect_applic"] in hits[pos - 1]["applicability"] else None
            got = [f"{h['section']}|{h['title'][:30]}" for h in hits]
            passed += pos is not None
            mark = f"PASS #{pos}" if pos else "FAIL   "
            print(f"  {mark}  {q['id']}: {q['question'][:70]}  (want {exp}; got {got[:3]})")
    print(f"\n{passed}/{total} passed")
    sys.exit(0 if passed == total else 1)


def cmd_window(a):
    from .desktop import main as window_main
    sys.exit(window_main([]))


def cmd_app(a):
    from .app import run
    print(f"Manuals study app on http://127.0.0.1:{a.port}/  (Ctrl+C to stop)")
    run(port=a.port, open_browser=not a.no_browser)


def main():
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(prog="manuals")
    sub = ap.add_subparsers(required=True)
    p = sub.add_parser("ingest"); p.add_argument("pdf"); p.add_argument("--manual", required=True)
    p.add_argument("--replace", action="store_true"); p.add_argument("--applic"); p.add_argument("--rev")
    p.add_argument("--title"); p.set_defaults(f=cmd_ingest)
    p = sub.add_parser("search"); p.add_argument("query"); p.add_argument("--manual"); p.add_argument("--aircraft")
    p.add_argument("-k", type=int, default=5); p.add_argument("--full", action="store_true")
    p.add_argument("--archived", action="store_true", help="also search superseded revisions"); p.set_defaults(f=cmd_search)
    p = sub.add_parser("section"); p.add_argument("manual"); p.add_argument("ref"); p.add_argument("--full", action="store_true")
    p.set_defaults(f=cmd_section)
    p = sub.add_parser("list"); p.set_defaults(f=cmd_list)
    p = sub.add_parser("fleet"); p.add_argument("--set-radar", nargs=2, metavar=("REG", "RADAR"))
    p.add_argument("--source"); p.add_argument("--confirmed", action="store_true"); p.set_defaults(f=cmd_fleet)
    p = sub.add_parser("update", help="process every new PDF in inbox/"); p.set_defaults(f=cmd_update)
    p = sub.add_parser("reembed", help="re-make all search vectors with the current search model")
    p.add_argument("--force", action="store_true"); p.set_defaults(f=cmd_reembed)
    P.add_commands(sub, after="update")
    p = sub.add_parser("changes"); p.add_argument("manual"); p.set_defaults(f=cmd_changes)
    p = sub.add_parser("guides"); p.set_defaults(f=cmd_guides)
    P.add_commands(sub, after="guides")
    p = sub.add_parser("test"); p.add_argument("file", nargs="?"); p.add_argument("--top", type=int, default=5)
    p.set_defaults(f=cmd_test)
    p = sub.add_parser("window", help="start the study app in its own window"); p.set_defaults(f=cmd_window)
    p = sub.add_parser("app", help="start the study app (local web page)"); p.add_argument("--port", type=int, default=8765)
    p.add_argument("--no-browser", action="store_true"); p.set_defaults(f=cmd_app)
    a = ap.parse_args()
    a.f(a)


if __name__ == "__main__":
    main()
