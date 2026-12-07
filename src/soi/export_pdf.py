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
# The site's typefaces come from a font server. When they have not arrived by the time Chrome prints, the page is
# set in the system's fallback faces and looks unlike the site: such a file is thrown away and printed again.
SITE_FONTS = (b"IBMPlex", b"SourceSerif")
TRIES = 4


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
        for attempt in range(1, TRIES + 1):
            out.unlink(missing_ok=True)
            subprocess.run([chrome, "--headless=new", "--disable-gpu", "--no-pdf-header-footer", f"--print-to-pdf={out}",
                            f"--window-size={WINDOW}", f"--virtual-time-budget={20000 * attempt}", base.rstrip("/") + path],
                           check=True, timeout=300, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            if not out.exists() or out.stat().st_size < MIN_BYTES:
                raise RuntimeError(f"{name}: no page was printed from {base}{path} (is the site running?)")
            data = out.read_bytes()
            if all(f in data for f in SITE_FONTS):
                break
            log(f"  {name}: printed without the site's typefaces (try {attempt} of {TRIES})")
        else:
            out.unlink(missing_ok=True)
            raise RuntimeError(f"{name}: the site's typefaces never loaded (no connection to the font server?)")
        log(f"  {out.relative_to(PROJECT_ROOT)}: {out.stat().st_size / 1e3:,.0f} kB")
        made.append(out)
    return made
