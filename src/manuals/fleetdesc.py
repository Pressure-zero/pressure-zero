"""Describe a registration list in fleet terms: 'all <variant>', '<reg> only', 'all <variant> except <reg>'."""
from __future__ import annotations

from .profile import P


def describe(applic: str | None, fleet: dict[str, dict]) -> str:
    if not applic:
        return "not marked in manual"
    if applic == "ALL":
        return "ALL aircraft"
    regs = set(P.reg_full_re.findall(applic))
    if not regs or not fleet:
        return applic
    by_var: dict[str, set] = {}
    for r, f in fleet.items():
        by_var.setdefault(f.get("variant") or "?", set()).add(r)
    all_regs = set(fleet)
    if regs == all_regs:
        return "ALL aircraft"
    if regs < all_regs and len(all_regs - regs) <= 2:
        return "ALL except " + ", ".join(f"{r} ({fleet[r]['variant']})" for r in sorted(all_regs - regs))
    parts = []
    rest = set(regs)
    for var, members in sorted(by_var.items()):
        have = regs & members
        if not have:
            continue
        missing = members - regs
        if not missing:
            parts.append(f"all {var}")
            rest -= members
        elif len(missing) <= 2 and len(have) >= 3:
            parts.append(f"all {var} except {', '.join(sorted(missing))}")
            rest -= have
    if rest:
        tagged = [f"{r} ({fleet[r]['variant']})" if r in fleet else r for r in sorted(rest)]
        parts.append(", ".join(tagged) + (" only" if not parts and len(rest) == 1 else ""))
    return " + ".join(parts)
