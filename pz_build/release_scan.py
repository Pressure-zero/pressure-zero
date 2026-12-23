"""Release scan: is anything that must not be shared in a built program folder or a source zip? Exit 1 if so.

usage: python pz_build/release_scan.py <program folder | source .zip> [--patterns <file.py>]

General checks (always): no index, PDF, key, settings, history or library manifest files; for a program folder,
at least the expected number of modules in its archive.
Owner checks (when a pattern file is given — it defines PRIVATE, MARKERS and BAD_NAMES and is kept outside the
shared tree): text files and our own modules against PRIVATE; third-party modules against MARKERS; names against
BAD_NAMES. Every module inside PyInstaller's compressed archive is unpacked and scanned.
"""
from __future__ import annotations

import re
import runpy
import sys
import types
import zipfile
from pathlib import Path

GENERIC_BAD = [r"\.sqlite$", r"\.sqlite-journal$", r"\.pdf$", r"anthropic_key", r"(^|[\\/])settings\.json$",
               r"history\.jsonl$", r"(^|[\\/])library\.json$", r"ask_costs\.jsonl$"]
TEXT = {".html", ".htm", ".js", ".css", ".json", ".txt", ".md", ".py", ".toml", ".cfg", ".ini", ".xml", ".yaml", ".yml",
        ".csv", ".iss", ".bat", ".spec", ".lock"}
OURS = ("manuals", "pz_main")


def load_patterns(path: str | None) -> dict:
    if not path:
        return {"PRIVATE": [], "MARKERS": [], "BAD_NAMES": []}
    g = runpy.run_path(path)
    return {k: list(g.get(k, [])) for k in ("PRIVATE", "MARKERS", "BAD_NAMES")}


def _strings(code: types.CodeType):
    yield code.co_name
    yield from code.co_names
    for c in code.co_consts:
        if isinstance(c, str):
            yield c
        elif isinstance(c, bytes):
            yield c.decode("latin-1")
        elif isinstance(c, types.CodeType):
            yield from _strings(c)
        elif isinstance(c, (tuple, frozenset)):
            for x in c:
                if isinstance(x, str):
                    yield x


def _hits(text: str, pats) -> list[str]:
    return sorted({m.group(0) for p in pats for m in re.finditer(p, text)})


def _bad_name(rel: str, pat: dict) -> bool:
    return any(re.search(p, rel, re.I) for p in GENERIC_BAD + pat["BAD_NAMES"])


def scan_zip(path: Path, pat: dict) -> list[str]:
    """A source zip: everything in it is ours → the full PRIVATE list on every text file."""
    found = []
    with zipfile.ZipFile(path) as z:
        for info in z.infolist():
            if info.is_dir():
                continue
            if _bad_name(info.filename, pat):
                found.append(f"forbidden file: {info.filename}")
            if Path(info.filename).suffix.lower() in TEXT:
                text = z.read(info).decode("utf-8", errors="replace")
                third = Path(info.filename).name == "THIRD_PARTY_NOTICES.txt"     # other projects' licence texts
                for h in _hits(text, pat["MARKERS"] if third else pat["PRIVATE"]):
                    found.append(f"{info.filename}: {h!r}")
        print(f"scanned {len(z.infolist())} entries in {path.name}")
    return found


def scan_program(root: Path, pat: dict) -> list[str]:
    import marshal
    from PyInstaller.archive.readers import CArchiveReader
    found = []
    files = [p for p in root.rglob("*") if p.is_file()]
    for p in files:
        rel = p.relative_to(root).as_posix()
        if _bad_name(rel, pat):
            found.append(f"forbidden file: {rel}")
        if p.suffix.lower() in TEXT and p.stat().st_size < 20_000_000:
            text = p.read_text(encoding="utf-8", errors="replace")
            third = p.name == "THIRD_PARTY_NOTICES.txt"          # other projects' licence texts
            ours = ("/manuals/" in f"/{rel}" or rel.startswith("models/") or "/" not in rel) and not third
            for h in _hits(text, pat["PRIVATE"] if ours else pat["MARKERS"]):
                found.append(f"{rel}: {h!r}")
        if p.suffix.lower() == ".zip":
            found += [f"{rel} → {f}" for f in scan_zip(p, pat)]
    pkg = CArchiveReader(str(root / "Pressure Zero.exe"))
    modules = 0
    for name, entry in pkg.toc.items():
        typecode = entry[-1]
        if typecode == "z":                                   # the compressed module archive (PYZ)
            pyz = pkg.open_embedded_archive(name)
            for mod in pyz.toc:
                modules += 1
                if _bad_name(mod, pat):
                    found.append(f"forbidden module: {mod}")
                code = pyz.extract(mod)
                if isinstance(code, types.CodeType):
                    pats = pat["PRIVATE"] if mod.split(".")[0] in OURS else pat["MARKERS"]
                    for h in _hits("\n".join(_strings(code)), pats):
                        found.append(f"module {mod}: {h!r}")
        elif typecode in ("s", "m", "M"):                     # start scripts / bootstrap modules
            try:
                code = marshal.loads(pkg.extract(name))
            except Exception:
                continue
            if isinstance(code, types.CodeType):
                pats = pat["PRIVATE"] if name.split(".")[0] in OURS else pat["MARKERS"]
                for h in _hits("\n".join(_strings(code)), pats):
                    found.append(f"script {name}: {h!r}")
    if modules < 100:
        found.append(f"only {modules} modules found in the archive — the scan did not see the program")
    print(f"scanned {len(files)} files and {modules} archived modules in {root}")
    return found


def main() -> int:
    args = sys.argv[1:]
    patterns = args[args.index("--patterns") + 1] if "--patterns" in args else None
    target = Path(args[0])
    pat = load_patterns(patterns)
    if not patterns:
        print("(no owner pattern file given — general checks only)")
    found = scan_zip(target, pat) if target.suffix.lower() == ".zip" else scan_program(target, pat)
    if found:
        print("RELEASE SCAN FAILED — material that must not be shared:")
        for f in found[:200]:
            print("  " + f)
        return 1
    print("release scan: clean")
    return 0


if __name__ == "__main__":
    sys.exit(main())
