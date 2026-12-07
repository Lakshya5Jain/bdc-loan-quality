"""A PDF of the overview and of each section, written into the data bundle.

The pages carry print styles (no navigation, tables in full, nothing cut in half); headless Chrome prints each one
from the running site. The files sit in web/public/data/pdf, so they travel with the data bundle and the "Download
PDF" button on each page finds them. `soi export-static` empties web/public/data: run this after it.
"""
from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

from soi.config import PROJECT_ROOT

PAGES = {"overview": "/", "loans-under-pressure": "/loans-under-pressure", "market": "/market", "long-short": "/long-short"}
CHROME_PATHS = ["/Applications/Google Chrome.app/Contents/MacOS/Google Chrome", "/Applications/Chromium.app/Contents/MacOS/Chromium"]
WINDOW = "740,1200"        # about the width of the paper, so charts are drawn at the size they are printed
MIN_BYTES = 20_000         # a page that failed to load prints as a near-empty file


def find_chrome() -> str:
    for c in [os.environ.get("CHROME_BIN"), *CHROME_PATHS, shutil.which("google-chrome"), shutil.which("chromium")]:
        if c and Path(c).exists():
            return c
    raise RuntimeError("Chrome not found: set CHROME_BIN to its path")


def export_pdf(base: str = "http://localhost:5173", out_dir: Path | None = None, log=print) -> list[Path]:
    out_dir = out_dir or PROJECT_ROOT / "web" / "public" / "data" / "pdf"
    out_dir.mkdir(parents=True, exist_ok=True)
    chrome, made = find_chrome(), []
    for name, path in PAGES.items():
        out = out_dir / f"{name}.pdf"
        out.unlink(missing_ok=True)
        subprocess.run([chrome, "--headless=new", "--disable-gpu", "--no-pdf-header-footer", f"--print-to-pdf={out}",
                        f"--window-size={WINDOW}", "--virtual-time-budget=20000", base.rstrip("/") + path],
                       check=True, timeout=240, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if not out.exists() or out.stat().st_size < MIN_BYTES:
            raise RuntimeError(f"{name}: no page was printed from {base}{path} (is the site running?)")
        log(f"  {out.relative_to(PROJECT_ROOT)}: {out.stat().st_size / 1e3:,.0f} kB")
        made.append(out)
    return made
