"""THIRD_PARTY_NOTICES.txt for Pressure Zero: every bundled package (from the build's requirements list) with its version,
licence and the licence/notice files it ships, plus the models. Run by build.py with the BUILD environment's Python:
    python pz_build/notices.py <requirements.txt> <out.txt> <version>
"""
from __future__ import annotations

import importlib.metadata as md
import re
import sys
from pathlib import Path

MODELS = """\
SEARCH MODEL (bundled)
  Snowflake arctic-embed-m v1.5 — int8 ONNX export (Snowflake/snowflake-arctic-embed-m-v1.5 on huggingface.co)
  Licence: Apache License 2.0 — https://www.apache.org/licenses/LICENSE-2.0
  Copyright Snowflake Inc.

SPEECH MODEL (downloaded on first use of the microphone; not part of the installer)
  faster-whisper small.en (Systran/faster-whisper-small.en), converted from OpenAI Whisper small.en
  Licence: MIT — https://github.com/openai/whisper/blob/main/LICENSE
"""


def _licence(d: md.Distribution) -> str:
    if d.files and all(".dist-info/" in str(f).replace("\\", "/") for f in d.files):
        return "empty placeholder package — contains no code"
    m = d.metadata
    expr = m.get("License-Expression")
    if expr:
        return expr
    lic = (m.get("License") or "").strip()
    if lic and len(lic) < 80 and "\n" not in lic:
        return lic
    cls = [c.split("::")[-1].strip() for c in (m.get_all("Classifier") or []) if c.startswith("License ::")]
    return "; ".join(cls) or (lic.splitlines()[0][:80] if lic else "see licence text")


def _files(d: md.Distribution) -> list[tuple[str, str]]:
    out = []
    for f in d.files or []:
        name = Path(str(f)).name
        if re.match(r"(LICEN[CS]E|COPYING|NOTICE|AUTHORS)(\.|-|_|$)", name, re.I) or "licenses/" in str(f).lower():
            try:
                p = Path(d.locate_file(f))
                if p.is_file() and p.stat().st_size < 300_000:
                    out.append((str(f), p.read_text(encoding="utf-8", errors="replace")))
            except OSError:
                pass
    return out


def main() -> int:
    req, out, version = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3]
    names = sorted({re.split(r"[=<>;\s\[]", l.strip())[0].lower() for l in req.read_text(encoding="utf-8").splitlines()
                    if l.strip() and not l.startswith(("#", "-"))})
    lines = [f"PRESSURE ZERO {version} — THIRD-PARTY SOFTWARE AND MODELS",
             "=" * 60, "",
             "Pressure Zero itself: Copyright (C) 2026 The Pressure Zero Authors — GNU AGPL v3 or later (LICENSE.txt).",
             "It includes the components below, each under its own licence. The Python runtime is",
             "Copyright Python Software Foundation (PSF License).", "", MODELS, "", "PYTHON PACKAGES", "-" * 15]
    texts = []
    for n in names:
        try:
            d = md.distribution(n)
        except md.PackageNotFoundError:
            lines.append(f"  {n}: (not found in the build environment)")
            continue
        home = d.metadata.get("Home-page") or next((u.split(",", 1)[1].strip() for u in (d.metadata.get_all("Project-URL") or [])
                                                    if "," in u), "")
        lines.append(f"  {d.metadata['Name']} {d.version} — {_licence(d)}" + (f" — {home}" if home else ""))
        for fname, text in _files(d):
            texts += ["", "#" * 78, f"# {d.metadata['Name']} {d.version} — {fname}", "#" * 78, "", text.strip()]
    out.write_text("\n".join(lines + ["", "", "LICENCE TEXTS SHIPPED WITH THE PACKAGES", "-" * 39] + texts) + "\n",
                   encoding="utf-8")
    print(f"notices: {len(names)} packages → {out} ({out.stat().st_size // 1024} KB)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
