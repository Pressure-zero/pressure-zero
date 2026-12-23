"""Read-only MCP server (stdio) over the manuals index. Run: uv run --project <project folder> python -m manuals.mcp_server"""
from __future__ import annotations

from mcp.server.fastmcp import FastMCP

from .profile import P
from .search import search, read_section, list_manuals, fleet_table, format_hit

RULES = ("ANSWER RULES: quote the manual text verbatim for any limit, value, checklist step or MEL condition; "
         "cite manual, section, page and revision; state the applicability exactly as given — 'not marked in manual' "
         "is NOT 'all aircraft', and where blocks differ by registration show each version with its registrations. "
         "Text extracted from TABLES can lose its row/column pairing: for a value read from a table, say so and give "
         "the PDF page so it can be checked against the original. If the passages do not contain the answer, say it "
         "was not found in the manuals — never answer from general knowledge.")

mcp = FastMCP("manuals", instructions=P.mcp_intro + RULES)


def manuals_search(query: str, manual: str | None = None, aircraft: str | None = None, k: int = 6,
                   include_archived: bool = False) -> str:
    hits = search(query, manual=manual, k=max(1, min(k, 15)), aircraft=aircraft, include_archived=include_archived)
    if not hits:
        return "No passages found. " + RULES
    return "\n\n".join(f"[{i}] {format_hit(h)}" for i, h in enumerate(hits, 1)) + "\n\n" + RULES


manuals_search.__doc__ = P.mcp_search_doc      # the profile describes its own manuals
mcp.tool()(manuals_search)


@mcp.tool()
def manuals_read_section(manual: str, section: str, include_subsections: bool = True) -> str:
    """Full text of one section and its sub-sections in document order. `section` = number ('4.3.3', '28-51-03',
    'DSC-28-10-50'), exact title ('Fuel Temperature'), or a path fragment. Use for study guides and whenever a search
    hit is only part of a section. Each block keeps its 'Applicable to:' line."""
    r = read_section(manual, section, include_subsections=include_subsections)
    if not r:
        return f"Section {section!r} not found in the current {manual} revision."
    tail = "\n\n[TRUNCATED — read the sub-sections individually]" if r["truncated"] else ""
    figs = f"\nFigures on PDF pages: {r['figure_pages']}" if r["figure_pages"] else ""
    return f"{manual} Rev {r['manual_rev']} ({r['manual_date']}) — {r['path']}{figs}\n\n{r['text']}{tail}"


@mcp.tool()
def manuals_list() -> str:
    """Which manuals are indexed, with revision, date, page and section counts."""
    rows = list_manuals()
    if not rows:
        return "No manuals indexed yet."
    return "\n".join(f"{r['manual']}: {r['title']} — rev {r['rev_label']} ({r['rev_date']}), {r['pages']} pages, "
                     f"{r['sections']} sections, {r['status']}"
                     + (f" — whole manual applies to {r['default_applic']}" if r['default_applic'] else "") for r in rows)


@mcp.tool()
def manuals_whats_changed(manual: str) -> str:
    """The most recent 'what changed' report for a manual (changed / added / removed sections with line diffs,
    number and applicability changes flagged, study guides affected)."""
    from . import config
    reports = sorted((config.CHANGES / manual).glob("*.md"), key=lambda p: p.stat().st_mtime)
    if not reports:
        return f"No revision of {manual} has been loaded since the first index — no change report exists."
    text = reports[-1].read_text(encoding="utf-8")
    return text if len(text) < 60000 else text[:60000] + "\n\n[report truncated — full file: " + str(reports[-1]) + "]"


@mcp.tool()
def manuals_fleet() -> str:
    """The fleet table: registration, MSN, model, variant, weather radar fitted, and where each fact came from."""
    rows = fleet_table()
    return "\n".join(f"{r['reg']}: MSN {r['msn']}, {r['model']} ({r['variant']}), radar {r['radar'] or 'UNCONFIRMED'}"
                     f"{P.fleet_confirmed_mcp if r['confirmed_by_dean'] else P.fleet_unconfirmed_mcp}"
                     f" — source: {r['radar_source'] or r['source']}" for r in rows)


def main():
    mcp.run()  # stdio


if __name__ == "__main__":
    main()
