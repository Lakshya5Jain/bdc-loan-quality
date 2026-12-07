"""Read 10-Q / 10-K filings straight from EDGAR when the SEC's monthly BDC data set is not out yet.

The monthly file with a quarter's reports appears weeks after they are filed. Every filing carries
its own XBRL instance (the `*_htm.xml` EDGAR builds from the inline document). This module turns
that instance into rows laid out like the bulk data set's `sub` / `num` / `txt` tables, marked
`source_file = 'edgar_direct'`, so the rest of the pipeline does not know the difference.

Layout rules, checked against filings that exist in both forms (`compare_with_bulk`):
  tag       local name; `version` is `us-gaap/2026`, `dei/2026`, ... for standard taxonomies and the
            accession number for the filer's own tags and members
  ddate     the instant, or the end of the period; `qtrs` is the period's length in quarters (0 = instant)
  uom       the unit's measure without its prefix (`USD`, `pure`, `shares`, ...)
  segments  `Axis(version)=Member(version);` per dimension in the order of the context; a typed
            member (the holding's free text) is `InvestmentIdentifierAxis(us-gaap/2026)=<text>();`
  footnote  the texts of the footnotes linked to the fact, ` | ` between them
Where the bulk data set is worse than the filing, the filing wins: a holding's text is not cut off
(the bulk file truncates long ones, which merges Goldman Sachs BDC's rows), quotes are not doubled,
and a figure printed twice keeps the footnotes of both places.

When a bulk file that holds the same filing is loaded later, the direct rows are removed
(`drop_superseded`, called by the bulk loader), except the holding rows of a filing whose holding texts
the bulk file cut at 255 characters: there the filing's holding rows stay (`reread_cut` does the same
for older filings).
"""
from __future__ import annotations

import datetime as dt
import html
import re
import time
import unicodedata
from pathlib import Path

import duckdb
import httpx
import pandas as pd
from lxml import etree

from soi.config import settings

SOURCE = "edgar_direct"
FORMS = ("10-Q", "10-K", "10-KT", "10-QT")
XBRLI = "http://www.xbrl.org/2003/instance"
XBRLDI = "http://xbrl.org/2006/xbrldi"
LINK = "http://www.xbrl.org/2003/linkbase"
XLINK = "http://www.w3.org/1999/xlink"
XSI_NIL = "{http://www.w3.org/2001/XMLSchema-instance}nil"
STANDARD_NS = re.compile(r"^https?://(?:fasb\.org|xbrl\.sec\.gov|xbrl\.fasb\.org)/([a-z0-9-]+)/(\d{4}(?:q\d)?)(?:-\d\d-\d\d)?$")
PAUSE = 0.15                      # seconds between requests (EDGAR allows ten a second)
TEXT_LIMIT = 4000                 # characters of a text fact kept (the full length goes to txtlen)
_TAGS = re.compile(r"<[^>]+>")
_WS = re.compile(r"\s+")


def _ascii(text: str | None) -> str:
    """Text as the bulk data set writes it: accented letters lose the accent (S.A.R.L. for
    S.À.R.L.), every other character outside ASCII is dropped (an en dash leaves two spaces,
    Ziegler’s becomes Zieglers)."""
    t = unicodedata.normalize("NFKD", text or "")
    return "".join(ch for ch in t if ord(ch) < 128)


def _ident(text: str | None) -> str:
    """A holding's free text: inner spacing is left alone, as in the bulk data set."""
    return re.sub(r"[\r\n\t]", " ", _ascii(text)).strip()


def _clean(text: str | None) -> str:
    """Footnotes and text values: on one line."""
    return _WS.sub(" ", _ascii(text)).strip()


def _plain(text: str | None) -> str:
    """A text block without its markup."""
    return _clean(html.unescape(_TAGS.sub(" ", text or "")))


def _version(ns: str | None, adsh: str) -> str:
    m = STANDARD_NS.match(ns or "")
    return f"{m.group(1)}/{m.group(2)}" if m else adsh


def _qname(text: str, nsmap: dict) -> tuple[str | None, str]:
    prefix, _, local = text.strip().rpartition(":")
    return nsmap.get(prefix or None), local


def _month_end(day: str) -> str:
    """The bulk data set gives every date as the nearest month end (1 April -> 31 March)."""
    d = dt.date.fromisoformat(day)
    first = d.replace(day=1)
    if d.day <= 15:
        return (first - dt.timedelta(days=1)).isoformat()
    return ((first + dt.timedelta(days=32)).replace(day=1) - dt.timedelta(days=1)).isoformat()


def _quarters(start: str, end: str) -> int:
    """Length of a period in quarters, as the bulk data set rounds it (a month is 0)."""
    days = (dt.date.fromisoformat(end) - dt.date.fromisoformat(start)).days + 1
    return round(days / 91.25)


def parse_instance(path: Path, adsh: str) -> tuple[list[tuple], list[tuple], dict[str, str]]:
    """(num rows, txt rows, document facts) of one XBRL instance.
    num: (adsh, tag, version, ddate, qtrs, uom, segments, dimn, value, footnote, footlen)
    txt: (adsh, tag, version, ddate, qtrs, segments, dimn, value, txtlen, footnote, footlen)"""
    root = etree.parse(str(path), etree.XMLParser(huge_tree=True, recover=True)).getroot()
    contexts: dict[str, tuple[str, int, str | None, int]] = {}
    for c in root.iter(f"{{{XBRLI}}}context"):
        inst = c.findtext(f"{{{XBRLI}}}period/{{{XBRLI}}}instant")
        if inst:
            ddate, qtrs = _month_end(inst.strip()[:10]), 0
        else:
            start = c.findtext(f"{{{XBRLI}}}period/{{{XBRLI}}}startDate")
            end = c.findtext(f"{{{XBRLI}}}period/{{{XBRLI}}}endDate")
            if not (start and end):
                continue
            ddate, qtrs = _month_end(end.strip()[:10]), _quarters(start.strip()[:10], end.strip()[:10])
        typed: list[str] = []
        explicit: list[str] = []
        for el in c.iter(f"{{{XBRLDI}}}explicitMember", f"{{{XBRLDI}}}typedMember"):
            ans, axis = _qname(el.get("dimension", ""), el.nsmap)
            if el.tag.endswith("explicitMember"):
                mns, member = _qname(el.text or "", el.nsmap)
                explicit.append(f"{axis}({_version(ans, adsh)})={member}({_version(mns, adsh)});")
            else:
                typed.append(f"{axis}({_version(ans, adsh)})={_ident(''.join(el.itertext()))}();")
        parts = typed + explicit        # the bulk data set writes the holding's text first
        contexts[c.get("id")] = (ddate, qtrs, "".join(parts) or None, len(parts))
    units: dict[str, str] = {}
    for u in root.iter(f"{{{XBRLI}}}unit"):
        div = u.find(f"{{{XBRLI}}}divide")
        if div is not None:
            num = div.findtext(f"{{{XBRLI}}}unitNumerator/{{{XBRLI}}}measure") or ""
            units[u.get("id")] = num.rpartition(":")[2]      # per-share amounts are 'USD' in the bulk data set
        else:
            units[u.get("id")] = (u.findtext(f"{{{XBRLI}}}measure") or "").rpartition(":")[2]
    # footnotes: fact id -> texts, in the order of the arcs
    notes: dict[str, list[str]] = {}
    for fl in root.iter(f"{{{LINK}}}footnoteLink"):
        locs = {e.get(f"{{{XLINK}}}label"): (e.get(f"{{{XLINK}}}href") or "").lstrip("#") for e in fl.iter(f"{{{LINK}}}loc")}
        texts = {e.get(f"{{{XLINK}}}label"): _clean("".join(e.itertext())) for e in fl.iter(f"{{{LINK}}}footnote")}
        for arc in fl.iter(f"{{{LINK}}}footnoteArc"):
            fact, text = locs.get(arc.get(f"{{{XLINK}}}from")), texts.get(arc.get(f"{{{XLINK}}}to"))
            if fact and text and text not in notes.setdefault(fact, []):
                notes[fact].append(text)
    num: dict[tuple, tuple] = {}
    precision: dict[tuple, int] = {}
    num_notes: dict[tuple, list[str]] = {}
    txt: dict[tuple, tuple] = {}
    doc: dict[str, str] = {}
    for el in root:
        if not isinstance(el.tag, str) or el.get("contextRef") is None:
            continue
        ctx = contexts.get(el.get("contextRef"))
        if ctx is None:
            continue
        nil = el.get(XSI_NIL) == "true"
        q = etree.QName(el)
        version = _version(q.namespace, adsh)
        ddate, qtrs, segments, dimn = ctx
        fnotes = notes.get(el.get("id") or "", [])
        if el.get("unitRef") is not None:
            try:
                value = None if nil else round(float((el.text or "").strip()), 4)
            except ValueError:
                continue
            uom = units.get(el.get("unitRef"), "")[:20]
            dec = el.get("decimals") or ""
            prec = 99 if dec == "INF" else int(dec) if dec.lstrip("-").isdigit() else -99
            k = (q.localname, ddate, qtrs, uom, segments)
            seen = num_notes.setdefault(k, [])
            seen += [n for n in fnotes if n not in seen]     # a figure given twice keeps the notes of both places
            if k not in num or prec >= precision[k]:         # ... and the more precise, else the later, value
                num[k] = (adsh, q.localname, version, ddate, qtrs, uom, segments, dimn, value)
                precision[k] = prec
        elif nil:
            continue
        else:
            value = _plain("".join(el.itertext()) if len(el) else el.text)
            if version.startswith("dei/") and segments is None:
                doc.setdefault(q.localname, value)
            foot = " | ".join(fnotes) or None
            txt.setdefault((q.localname, ddate, qtrs, segments),
                           (adsh, q.localname, version, ddate, qtrs, segments, dimn, value[:TEXT_LIMIT], len(value), foot,
                            len(foot) if foot else 0))
    rows = []
    for k, r in num.items():
        foot = " | ".join(num_notes[k]) or None
        rows.append((*r, foot, len(foot) if foot else 0))
    return rows, list(txt.values()), doc


# ---- EDGAR ---------------------------------------------------------------------------------------

def _client() -> httpx.Client:
    return httpx.Client(headers={"User-Agent": settings.sec_user_agent, "Accept-Encoding": "gzip, deflate"},
                        timeout=httpx.Timeout(300.0, connect=30.0), follow_redirects=True)


def instance_url(cik: int, adsh: str, primary: str) -> str:
    return f"https://www.sec.gov/Archives/edgar/data/{cik}/{adsh.replace('-', '')}/{Path(primary).stem}_htm.xml"


def inline_url(cik: int, adsh: str, primary: str) -> str:
    return f"https://www.sec.gov/ix?doc=/Archives/edgar/data/{cik}/{adsh.replace('-', '')}/{primary}"


def recent_filings(client: httpx.Client, cik: int, since: dt.date) -> list[dict]:
    """The company's periodic reports filed after `since`, from EDGAR's submissions index."""
    time.sleep(PAUSE)
    r = client.get(f"https://data.sec.gov/submissions/CIK{cik:010d}.json")
    if r.status_code != 200:
        return []
    j = r.json()
    rec = j.get("filings", {}).get("recent", {})
    out = []
    for i, form in enumerate(rec.get("form", [])):
        filed = dt.date.fromisoformat(rec["filingDate"][i])
        if form not in FORMS or filed <= since or not rec["primaryDocument"][i] or not rec["reportDate"][i]:
            continue
        out.append({
            "adsh": rec["accessionNumber"][i], "cik": cik, "name": (j.get("name") or "").upper(), "form": form,
            "period": rec["reportDate"][i], "filed": rec["filingDate"][i],
            "accepted": rec["acceptanceDateTime"][i].replace("T", " ").replace(".000Z", ".0"),
            "primary": rec["primaryDocument"][i], "fye": j.get("fiscalYearEnd"),
        })
    return out


def download_instance(client: httpx.Client, f: dict) -> Path:
    path = settings.data_dir / "raw" / "filings" / f"{f['adsh']}_htm.xml"
    if path.exists() and path.stat().st_size > 0:
        return path
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".part")
    time.sleep(PAUSE)
    with client.stream("GET", instance_url(f["cik"], f["adsh"], f["primary"])) as r:
        r.raise_for_status()
        with open(tmp, "wb") as fh:
            fh.writelines(r.iter_bytes(1 << 20))
    tmp.rename(path)
    return path


def _insert_rows(con: duckdb.DuckDBPyConnection, num: list[tuple], txt: list[tuple]) -> None:
    if num:
        frame = pd.DataFrame(num, columns=["adsh", "tag", "version", "ddate", "qtrs", "uom", "segments", "dimn", "value",
                                           "footnote", "footlen"])
        con.register("edgar_num", frame)
        con.execute(
            "INSERT INTO raw.num (adsh, tag, version, ddate, qtrs, uom, segments, dimn, value, footnote, footlen, source_file) "
            f"SELECT adsh, tag, version, ddate::DATE, qtrs, uom, segments, dimn, value, footnote, footlen, '{SOURCE}' FROM edgar_num")
        con.unregister("edgar_num")
    if txt:
        frame = pd.DataFrame(txt, columns=["adsh", "tag", "version", "ddate", "qtrs", "segments", "dimn", "value", "txtlen",
                                           "footnote", "footlen"])
        con.register("edgar_txt", frame)
        con.execute(
            "INSERT INTO raw.txt (adsh, tag, version, ddate, qtrs, segments, dimn, value, txtlen, footnote, footlen, source_file) "
            f"SELECT adsh, tag, version, ddate::DATE, qtrs, segments, dimn, value, txtlen, footnote, footlen, '{SOURCE}' FROM edgar_txt")
        con.unregister("edgar_txt")


def load_filing(con: duckdb.DuckDBPyConnection, f: dict, num: list[tuple], txt: list[tuple], doc: dict[str, str]) -> None:
    adsh = f["adsh"]
    con.execute("BEGIN")
    try:
        for t in ("sub", "num", "txt"):
            con.execute(f"DELETE FROM raw.{t} WHERE adsh = ? AND source_file = ?", [adsh, SOURCE])
        fy = doc.get("DocumentFiscalYearFocus")
        con.execute(
            "INSERT INTO raw.sub (adsh, cik, name, fye, form, period, fy, fp, filed, accepted, prevrpt, detail, instance, "
            "inlineurl, source_file) VALUES (?, ?, ?, ?, ?, ?::DATE, try_cast(? AS INTEGER), ?, ?::DATE, ?, 0, 1, ?, ?, ?)",
            [adsh, f["cik"], f["name"], f.get("fye"), f["form"], f["period"], fy, doc.get("DocumentFiscalPeriodFocus"),
             f["filed"], f["accepted"], f"{Path(f['primary']).stem}_htm.xml", inline_url(f["cik"], adsh, f["primary"]), SOURCE],
        )
        _insert_rows(con, num, txt)
        con.execute("COMMIT")
    except Exception:
        con.execute("ROLLBACK")
        raise


# The bulk file cuts a holding's text at 255 characters (of the text as the page writes it: with "&" as "&amp;" the
# cut leaves 251 to 255). Rows of the schedule that share their first 255 characters become one holding there, with
# the cost of one row and the value of another (Goldman Sachs Private Credit, September 2024: a $175m loan with the
# $0.95m value of its undrawn line). The filing's own text is complete, so in such a filing every holding row comes
# from the filing and everything else stays as the bulk file has it (where a filing states a figure twice the two
# sources may pick differently, so the other rows are not touched). Matching the cut texts one by one against the
# filing's was tried first and counted 1,500 holdings twice.
CUT_ZONE = 251
MIN_CUT = 5
HOLDING = "%InvestmentIdentifierAxis(%"
_IDENT_SQL = "regexp_extract(segments, 'InvestmentIdentifierAxis\\([^)]*\\)=(.*?)\\(\\)(?:;|$)', 1)"
_IDENT_RE = re.compile(r"InvestmentIdentifierAxis\([^)]*\)=(.*?)\(\)(?:;|$)")
_PREFERRED_DDL = ("CREATE TABLE IF NOT EXISTS raw.direct_preferred (adsh VARCHAR PRIMARY KEY, replaced_source VARCHAR, "
                  "n_cut INTEGER, loaded_at TIMESTAMP DEFAULT now())")


def holding_text(segments: str | None) -> str:
    m = _IDENT_RE.search(segments or "")
    return m.group(1) if m else ""


def holding_rows(rows: list[tuple], segments_at: int) -> list[tuple]:
    """The rows of a direct read that describe a holding of the schedule."""
    return [r for r in rows if "InvestmentIdentifierAxis(" in (r[segments_at] or "")]


def _cut_counts(con: duckdb.DuckDBPyConnection, adsh: list[str] | None = None) -> dict[str, int]:
    """Bulk filings -> how many of their holdings' texts are as long as the cut leaves them."""
    only = "AND adsh IN (SELECT unnest(?))" if adsh is not None else ""
    rows = con.execute(f"""
        SELECT adsh, count(DISTINCT ident) FROM (
            SELECT adsh, {_IDENT_SQL} AS ident FROM raw.num
            WHERE source_file <> ? AND tag IN ('InvestmentOwnedAtFairValue', 'InvestmentOwnedAtCost')
              AND segments LIKE '{HOLDING}' {only})
        WHERE length(ident) >= {CUT_ZONE} GROUP BY 1""", [SOURCE] + ([adsh] if adsh is not None else [])).fetchall()
    return {a: int(n) for a, n in rows}


def cut_filings(con: duckdb.DuckDBPyConnection, redo: bool = False) -> list[dict]:
    """Bulk filings in which at least MIN_CUT holdings' texts reach the cut, oldest first. A filing whose holdings
    already come from the filing has no bulk holding rows left and is not listed, unless `redo`."""
    con.execute(_PREFERRED_DDL)
    cut = {a: n for a, n in _cut_counts(con).items() if n >= MIN_CUT}
    if redo:
        for a, n in con.execute("SELECT adsh, n_cut FROM raw.direct_preferred").fetchall():
            cut.setdefault(a, n)
    out = []
    for r in con.execute(
            "SELECT adsh, cik, name, form, period::VARCHAR, filed::VARCHAR, accepted, instance, fye, source_file FROM raw.sub "
            "WHERE source_file <> ? AND instance IS NOT NULL AND adsh IN (SELECT unnest(?)) ORDER BY filed, adsh",
            [SOURCE, list(cut)]).fetchall():
        f = dict(zip(["adsh", "cik", "name", "form", "period", "filed", "accepted", "instance", "fye", "bulk_file"], r))
        f["primary"] = f["instance"].replace("_htm.xml", ".htm")
        f["n_cut"] = cut[f["adsh"]]
        out.append(f)
    return out


def _holdings_listed(con: duckdb.DuckDBPyConnection, adsh: str, mine: bool) -> int:
    return con.execute(
        f"SELECT count(DISTINCT {_IDENT_SQL}) FROM raw.num WHERE adsh = ? AND source_file {'=' if mine else '<>'} ? "
        f"AND tag = 'InvestmentOwnedAtFairValue' AND segments LIKE '{HOLDING}'", [adsh, SOURCE]).fetchone()[0]


def _remember(con: duckdb.DuckDBPyConnection, adsh: str, n_cut: int) -> None:
    old = con.execute("SELECT min(source_file) FROM raw.sub WHERE adsh = ? AND source_file <> ?", [adsh, SOURCE]).fetchone()[0]
    con.execute("INSERT OR REPLACE INTO raw.direct_preferred (adsh, replaced_source, n_cut) VALUES (?, ?, ?)", [adsh, old, n_cut])


def use_filing_holdings(con: duckdb.DuckDBPyConnection, adsh: str, num: list[tuple], txt: list[tuple], n_cut: int) -> tuple[bool, str]:
    """Put the filing's own holding rows in place of the bulk holding rows of one filing. Refused when the direct read
    lists clearly fewer holdings than the raw tables do now (it would lose rows)."""
    num_h, txt_h = holding_rows(num, 6), holding_rows(txt, 5)
    mine = len({holding_text(r[6]) for r in num_h if r[1] == "InvestmentOwnedAtFairValue"})
    before = max(_holdings_listed(con, adsh, False), _holdings_listed(con, adsh, True))
    why = f"{mine:,} holdings in the filing, {before:,} in the raw tables before"
    if mine == 0 or mine < 0.9 * before:
        return False, why
    con.execute("BEGIN")
    try:
        for t in ("num", "txt"):
            con.execute(f"DELETE FROM raw.{t} WHERE adsh = ? AND (source_file = ? OR segments LIKE '{HOLDING}')", [adsh, SOURCE])
        _insert_rows(con, num_h, txt_h)
        _remember(con, adsh, n_cut)
        con.execute("COMMIT")
    except Exception:
        con.execute("ROLLBACK")
        raise
    return True, why


def reread_cut(con: duckdb.DuckDBPyConnection, keep_files: bool = False, redo: bool = False, limit: int | None = None,
               log=print) -> str:
    """Read again, from EDGAR, every bulk filing whose holding texts were cut off, and take its holding rows from
    the filing. raw.direct_preferred remembers which filings, so that loading a bulk file again does not undo it
    (`drop_superseded`)."""
    todo = cut_filings(con, redo=redo)[:limit]
    done = skipped = failed = 0
    with _client() as client:
        for f in todo:
            try:
                path = download_instance(client, f)
                num, txt, _ = parse_instance(path, f["adsh"])
                ok, why = use_filing_holdings(con, f["adsh"], num, txt, f["n_cut"])
                done, skipped = done + ok, skipped + (not ok)
                log(f"  {f['name'][:40]:40s} {f['form']:5s} {f['period']}: {'holdings from the filing' if ok else 'kept the bulk rows'} ({why})")
                if not keep_files:
                    path.unlink(missing_ok=True)
            except Exception as e:  # noqa: BLE001
                failed += 1
                log(f"  {f['name'][:40]:40s} {f['adsh']}: failed ({str(e)[:100]})")
    n = con.execute("SELECT count(*) FROM raw.direct_preferred").fetchone()[0]
    return (f"cut texts: {done} filing(s) now take their holdings from the filing, {skipped} left as they were, "
            f"{failed} failed; {n} in total")


def drop_superseded(con: duckdb.DuckDBPyConnection) -> int:
    """A filing held twice (read from EDGAR, then loaded with a bulk file) keeps the bulk rows. Where the bulk file
    cut holding texts, the filing's own holding rows stay in place of the bulk holding rows. A bulk file loaded
    again brings its holding rows back: they are removed again for the filings in raw.direct_preferred."""
    con.execute(_PREFERRED_DDL)
    twice = [r[0] for r in con.execute(
        "SELECT DISTINCT adsh FROM raw.sub WHERE source_file = ? AND adsh IN "
        "(SELECT adsh FROM raw.sub WHERE source_file <> ?)", [SOURCE, SOURCE]).fetchall()]
    cut = _cut_counts(con, twice) if twice else {}
    for a in twice:
        keep = cut.get(a, 0) >= MIN_CUT and _holdings_listed(con, a, True) >= 0.9 * _holdings_listed(con, a, False)
        if keep:
            for t in ("num", "txt"):
                con.execute(f"DELETE FROM raw.{t} WHERE adsh = ? AND source_file <> ? AND segments LIKE '{HOLDING}'", [a, SOURCE])
                con.execute(f"DELETE FROM raw.{t} WHERE adsh = ? AND source_file = ? AND coalesce(segments, '') NOT LIKE '{HOLDING}'",
                            [a, SOURCE])
            _remember(con, a, cut[a])
        else:
            for t in ("num", "txt"):
                con.execute(f"DELETE FROM raw.{t} WHERE adsh = ? AND source_file = ?", [a, SOURCE])
        con.execute("DELETE FROM raw.sub WHERE adsh = ? AND source_file = ?", [a, SOURCE])
    for (a,) in con.execute("SELECT adsh FROM raw.direct_preferred").fetchall():
        if a not in twice and _holdings_listed(con, a, True) and _holdings_listed(con, a, False):
            for t in ("num", "txt"):
                con.execute(f"DELETE FROM raw.{t} WHERE adsh = ? AND source_file <> ? AND segments LIKE '{HOLDING}'", [a, SOURCE])
    return len(twice)


def ingest_direct(con: duckdb.DuckDBPyConnection, since: dt.date | None = None, ciks: list[int] | None = None,
                  keep_files: bool = False, log=print) -> str:
    """Load every periodic report filed after `since` (default: the newest filing date in the bulk
    data) that the raw tables do not hold yet."""
    if since is None:
        since = con.execute("SELECT max(filed) FROM raw.sub WHERE source_file <> ?", [SOURCE]).fetchone()[0]
    todo_ciks = ciks or [r[0] for r in con.execute(
        "SELECT DISTINCT cik FROM raw.sub WHERE filed >= ?::DATE - INTERVAL 400 DAY ORDER BY 1", [since]).fetchall()]
    have = {r[0] for r in con.execute("SELECT adsh FROM raw.sub").fetchall()}
    done = failed = 0
    with _client() as client:
        for cik in todo_ciks:
            try:
                filings = [f for f in recent_filings(client, cik, since) if f["adsh"] not in have]
            except Exception as e:  # noqa: BLE001
                log(f"  {cik}: index failed ({str(e)[:80]})")
                failed += 1
                continue
            for f in filings:
                try:
                    path = download_instance(client, f)
                    num, txt, doc = parse_instance(path, f["adsh"])
                    load_filing(con, f, num, txt, doc)
                    if not keep_files:
                        path.unlink(missing_ok=True)
                    done += 1
                    log(f"  {f['name'][:40]:40s} {f['form']:5s} {f['period']} filed {f['filed']}: {len(num):,} numbers")
                except Exception as e:  # noqa: BLE001
                    failed += 1
                    log(f"  {f['name'][:40]:40s} {f['adsh']}: failed ({str(e)[:100]})")
    n = con.execute("SELECT count(*), min(filed), max(filed) FROM raw.sub WHERE source_file = ?", [SOURCE]).fetchone()
    return f"edgar direct: {done} filing(s) loaded this run, {failed} failed; {n[0]} in the raw tables ({n[1]} to {n[2]})"


def compare_with_bulk(con: duckdb.DuckDBPyConnection, path: Path, adsh: str) -> dict:
    """How closely this module reproduces the bulk rows of a filing both sources hold."""
    num, txt, _ = parse_instance(path, adsh)

    def key(tag, ddate, qtrs, uom, segments):
        return (tag, str(ddate)[:10], qtrs, uom, ";".join(sorted(p for p in (segments or "").split(";") if p)))

    mine = {key(r[1], r[3], r[4], r[5], r[6]): r for r in num}
    bulk = {key(*r[:5]): r for r in con.execute(
        "SELECT tag, ddate, qtrs, uom, segments, value, footlen, version, dimn FROM raw.num WHERE adsh = ? AND source_file <> ?",
        [adsh, SOURCE]).fetchall()}
    both = set(mine) & set(bulk)
    same_value = sum(1 for k in both if (mine[k][8] is None and bulk[k][5] is None) or (
        mine[k][8] is not None and bulk[k][5] is not None and abs(mine[k][8] - bulk[k][5]) <= 1e-9 * max(1.0, abs(bulk[k][5]))))
    same_foot = sum(1 for k in both if (mine[k][10] > 0) == ((bulk[k][6] or 0) > 0))
    same_version = sum(1 for k in both if mine[k][2] == bulk[k][7])
    return {"mine": len(mine), "bulk": len(bulk), "both": len(both), "same_value": same_value, "same_footnote_presence": same_foot,
            "same_version": same_version,
            "only_mine": sorted(set(mine) - set(bulk))[:15], "only_bulk": sorted(set(bulk) - set(mine))[:15],
            "txt_mine": len(txt), "txt_bulk": con.execute("SELECT count(*) FROM raw.txt WHERE adsh = ? AND source_file <> ?", [adsh, SOURCE]).fetchone()[0]}

