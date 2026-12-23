"""Build Pressure Zero: clean export → build venv → PyInstaller → RELEASE SCAN (blocks) → Inno Setup installer.

usage: uv run python pz_build/build.py [--skip-installer]
Output (git-ignored): build/dist/Pressure Zero/ (the program folder) and build/installer/PressureZero-Setup-<v>.exe

Never builds from the working folder: the program is made from a fresh copy of git's files of src/manuals
(+ pz_build) — tracked, or new but not ignored — so nothing ignored or private (other packages, models, library,
index, tests, logs, keys) can be in it; the release scan then proves it on the result.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent                       # the project (pyproject.toml, src/, pz_build/)
DEFAULT_PYTHON = "3.14"                  # when there is no local .venv to copy the version from


def _repo() -> Path:
    """The git repository the project lives in — the project itself, or a bigger repository around it."""
    r = subprocess.run(["git", "-C", str(ROOT), "rev-parse", "--show-toplevel"], capture_output=True, text=True)
    if r.returncode:
        raise SystemExit("build.py must run inside a git checkout (it exports git's files, never the raw folder)")
    return Path(r.stdout.strip())


REPO = _repo()
B = ROOT / "build"
UV = shutil.which("uv") or str(Path.home() / ".local" / "bin" / "uv.exe")
ISCC = [p for p in (Path(os.environ.get("LOCALAPPDATA", "")) / "Programs/Inno Setup 6/ISCC.exe",
                    Path(r"C:\Program Files (x86)\Inno Setup 6\ISCC.exe")) if p.exists()]
PYINSTALLER = "pyinstaller==6.22.3"


def step(msg):
    print(f"\n=== {msg}", flush=True)


def run(cmd, **kw):
    r = subprocess.run(cmd, **kw)
    if r.returncode:
        raise SystemExit(f"failed ({r.returncode}): {' '.join(map(str, cmd))}")
    return r


def export() -> Path:
    step("clean export of the tracked files")
    out = B / "export"
    shutil.rmtree(out, ignore_errors=True)
    rel = ROOT.resolve().relative_to(REPO.resolve()).as_posix()
    pre = "" if rel in ("", ".") else rel + "/"
    # tracked + new (not ignored) files: everything .gitignore excludes (models, build, data) stays out
    names = subprocess.run(["git", "-C", str(REPO), "ls-files", "-z", "--cached", "--others", "--exclude-standard",
                            f"{pre}src/manuals", f"{pre}pz_build",
                            f"{pre}pyproject.toml", f"{pre}uv.lock"], capture_output=True, check=True).stdout
    files = [n for n in names.decode("utf-8").split("\0") if n]
    for n in files:
        src = REPO / n
        if not src.exists():                 # deleted in the working tree but still tracked
            continue
        dst = out / (Path(n).relative_to(rel) if pre else Path(n))
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
    others = [p.name for p in (out / "src").iterdir() if p.name != "manuals"]
    assert not others, f"only the core package may be exported, found: {others}"
    untracked = subprocess.run(["git", "-C", str(REPO), "status", "--porcelain", "--", f"{pre}src/manuals", f"{pre}pz_build"],
                               capture_output=True, text=True).stdout.strip()
    if untracked:
        print("  ⚠ not yet committed (exported as they are now):\n    " + untracked.replace("\n", "\n    "))
    print(f"  {len(files)} tracked files exported to {out}")
    return out


def venv() -> Path:
    step("build environment (exact locked versions + PyInstaller)")
    py = B / "venv" / "Scripts" / "python.exe"
    req = B / "requirements.txt"
    run([UV, "export", "--project", str(ROOT), "--frozen", "--no-dev", "--no-hashes", "--no-emit-project",
         "--format", "requirements-txt", "-o", str(req)], stdout=subprocess.DEVNULL)
    if not py.exists():
        cfg = ROOT / ".venv" / "pyvenv.cfg"
        ver = next((l.split("=", 1)[1].strip() for l in cfg.read_text().splitlines() if l.startswith("version_info")),
                   DEFAULT_PYTHON) if cfg.exists() else DEFAULT_PYTHON
        run([UV, "venv", str(B / "venv"), "--python", ver])
    run([UV, "pip", "install", "--python", str(py), "-r", str(req), PYINSTALLER])
    return py


def stage_model(py: Path, exp: Path) -> Path:
    step("search model (pinned files, checksums verified)")
    info = json.loads(subprocess.run([str(py), "-c", "import json,sys; sys.path.insert(0, sys.argv[1]); "
                                      "from manuals.embed import MODEL; print(json.dumps(MODEL))", str(exp / "src")],
                                     capture_output=True, text=True, check=True).stdout)
    src = ROOT / "models" / info["id"]
    if not all((src / n).is_file() for n in info["files"]):        # a fresh checkout: download it (pinned + checked)
        print("  downloading the search model (once) …")
        env = dict(os.environ, MANUALS_MODELS=str(ROOT / "models"), MANUALS_PROFILE="generic")
        run([str(py), "-c", "import sys; sys.path.insert(0, sys.argv[1]); from manuals.embed import ensure_model; "
             "ensure_model()", str(exp / "src")], env=env)
    dst = B / "stage" / "models" / info["id"]
    shutil.rmtree(B / "stage", ignore_errors=True)
    dst.mkdir(parents=True)
    for name, (_, sha, _) in info["files"].items():
        data = (src / name).read_bytes()
        if hashlib.sha256(data).hexdigest() != sha:
            raise SystemExit(f"model file {name} does not match its pinned checksum")
        (dst / name).write_bytes(data)
    return B / "stage" / "models"


def pyinstaller(py: Path, exp: Path, models: Path) -> Path:
    step("PyInstaller")
    env = dict(os.environ, PZ_SRC=str(exp / "src"), PZ_MODELS=str(models), PZ_ICON=str(exp / "pz_build" / "pressure_zero.ico"))
    env.pop("MANUALS_PROFILE", None)
    shutil.rmtree(B / "dist", ignore_errors=True)
    run([str(py), "-m", "PyInstaller", str(exp / "pz_build" / "pressure_zero.spec"), "--noconfirm", "--clean",
         "--distpath", str(B / "dist"), "--workpath", str(B / "work"), "--log-level", "WARN"], env=env, cwd=str(B))
    return B / "dist" / "Pressure Zero"


def scan(py: Path, exp: Path, dist: Path):
    step("release scan")
    r = subprocess.run([str(py), str(exp / "pz_build" / "release_scan.py"), str(dist), *_patterns()])
    if r.returncode:
        shutil.rmtree(dist, ignore_errors=True)
        raise SystemExit("RELEASE SCAN FAILED — the build folder was deleted; nothing may be shipped.")


def release_docs(py: Path, exp: Path, dist: Path, version: str) -> Path:
    """README, LICENSE, THIRD_PARTY_NOTICES and the source zip (= the export the program was built from) — the zip is
    scanned on its own; then all four go into the program folder (scanned again with everything else)."""
    import zipfile
    step("release documents + source zip")
    readme = (exp / "pz_build" / "release" / "README.md").read_text(encoding="utf-8").replace("{VERSION}", version)
    (exp / "README.md").write_text(readme, encoding="utf-8")
    shutil.copy2(exp / "pz_build" / "release" / "LICENSE.txt", exp / "LICENSE.txt")
    run([str(py), str(exp / "pz_build" / "notices.py"), str(B / "requirements.txt"), str(exp / "THIRD_PARTY_NOTICES.txt"),
         version])
    name = f"PressureZero-{version}-source"
    rel = B / "release"
    shutil.rmtree(rel, ignore_errors=True)
    rel.mkdir(parents=True)
    zpath = rel / f"{name}.zip"
    with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for p in sorted(exp.rglob("*")):
            r = p.relative_to(exp)
            if p.is_file() and "__pycache__" not in r.parts:
                z.write(p, f"{name}/{r.as_posix()}")
    r = subprocess.run([str(py), str(exp / "pz_build" / "release_scan.py"), str(zpath), *_patterns()])
    if r.returncode:
        zpath.unlink(missing_ok=True)
        raise SystemExit("RELEASE SCAN FAILED on the source zip — it was deleted; nothing may be shipped.")
    (dist / "README.txt").write_text(readme, encoding="utf-8")
    for f in ("LICENSE.txt", "THIRD_PARTY_NOTICES.txt"):
        shutil.copy2(exp / f, dist / f)
    shutil.copy2(zpath, dist / zpath.name)
    print(f"  source zip {zpath.stat().st_size // 1024} KB → {zpath}")
    return zpath


def _patterns() -> list[str]:
    """The owner's private pattern list lives OUTSIDE the shared tree (it names the private material itself)."""
    p = os.environ.get("PZ_PRIVATE_PATTERNS") or str(ROOT / "private_scan_patterns.py")
    if Path(p).exists():
        return ["--patterns", p]
    print("  (no private pattern list on this machine — general checks only)")
    return []


def installer(exp: Path, dist: Path, version: str) -> Path | None:
    step("installer (Inno Setup)")
    if not ISCC:
        print("  Inno Setup not found — skipped"); return None
    out = B / "installer"
    out.mkdir(parents=True, exist_ok=True)
    run([str(ISCC[0]), "/Q", f"/DAppVersion={version}", f"/DSourceDir={dist}", f"/O{out}",
         str(exp / "pz_build" / "installer.iss")])
    return out / f"PressureZero-Setup-{version}.exe"


def main() -> int:
    t = time.time()
    exp = export()
    version = next(l.split('"')[1] for l in (exp / "src" / "manuals" / "__init__.py").read_text(encoding="utf-8").splitlines()
                   if l.startswith("__version__"))
    py = venv()
    models = stage_model(py, exp)
    dist = pyinstaller(py, exp, models)
    release_docs(py, exp, dist, version)
    scan(py, exp, dist)
    setup = None if "--skip-installer" in sys.argv else installer(exp, dist, version)
    size = sum(p.stat().st_size for p in dist.rglob("*") if p.is_file())
    print(f"\nPressure Zero {version}: program folder {size / 1e6:.0f} MB → {dist}")
    if setup:
        print(f"installer {setup.stat().st_size / 1e6:.0f} MB → {setup}")
    print(f"built in {time.time() - t:.0f}s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
