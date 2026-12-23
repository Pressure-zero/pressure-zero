# PyInstaller recipe for Pressure Zero — run by pz_build/build.py (never by hand on the working tree).
# PZ_SRC = the CLEAN export's src folder (only src/manuals — the private profile is not even in it),
# PZ_MODELS = the staged search model, PZ_ICON = the icon.
import os
from PyInstaller.utils.hooks import collect_all, collect_data_files, collect_dynamic_libs, collect_submodules

SRC, MODELS, ICON = os.environ["PZ_SRC"], os.environ["PZ_MODELS"], os.environ["PZ_ICON"]
datas = [(os.path.join(SRC, "manuals", "static"), "manuals/static"), (MODELS, "models")]
binaries, hidden = [], []
for pkg in ("webview", "pythonnet", "clr_loader"):
    d, b, h = collect_all(pkg)
    datas += d; binaries += b; hidden += h
datas += collect_data_files("faster_whisper")
binaries += collect_dynamic_libs("ctranslate2") + collect_dynamic_libs("av")
hidden += collect_submodules("uvicorn") + collect_submodules("openai") + collect_submodules("anthropic")
hidden += ["keyring.backends.Windows", "manuals.desktop", "manuals.app", "manuals.library", "manuals.jobs",
           "manuals.datafolder", "manuals.engine", "manuals.providers", "manuals.keys", "manuals.extract_plain",
           "manuals.extract_generic", "manuals.extract_webmanuals", "manuals.extract_opscomposer", "manuals.revisions",
           "manuals.stt", "manuals.embed", "manuals.pdfview", "manuals.figures", "manuals.mel"]

a = Analysis([os.path.join(SPECPATH, "pz_main.py")], pathex=[SRC], binaries=binaries, datas=datas,
             hiddenimports=hidden, excludes=["tkinter", "pytest", "_pytest", "IPython", "matplotlib"],
             noarchive=False)
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="Pressure Zero", console=False, icon=ICON,
          disable_windowed_traceback=False, upx=False)
coll = COLLECT(exe, a.binaries, a.datas, name="Pressure Zero", upx=False)
