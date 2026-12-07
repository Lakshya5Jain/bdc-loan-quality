"""Reading a filing's XBRL instance into rows laid out like the SEC bulk data set."""
from pathlib import Path

from soi.ingest import edgar_direct as ed

ADSH = "0000000001-26-000001"
INSTANCE = """<?xml version="1.0" encoding="utf-8"?>
<xbrl xmlns="http://www.xbrl.org/2003/instance" xmlns:us-gaap="http://fasb.org/us-gaap/2026"
      xmlns:dei="http://xbrl.sec.gov/dei/2026" xmlns:abc="http://abc.com/20260930"
      xmlns:xbrldi="http://xbrl.org/2006/xbrldi" xmlns:iso4217="http://www.xbrl.org/2003/iso4217"
      xmlns:link="http://www.xbrl.org/2003/linkbase" xmlns:xlink="http://www.w3.org/1999/xlink"
      xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">
  <context id="now"><entity><identifier scheme="http://www.sec.gov/CIK">1</identifier></entity>
    <period><instant>2026-09-30</instant></period></context>
  <context id="q"><entity><identifier scheme="http://www.sec.gov/CIK">1</identifier></entity>
    <period><startDate>2026-07-01</startDate><endDate>2026-09-30</endDate></period></context>
  <context id="month"><entity><identifier scheme="http://www.sec.gov/CIK">1</identifier></entity>
    <period><startDate>2026-10-01</startDate><endDate>2026-10-27</endDate></period></context>
  <context id="after"><entity><identifier scheme="http://www.sec.gov/CIK">1</identifier></entity>
    <period><instant>2026-10-01</instant></period></context>
  <context id="loan"><entity><identifier scheme="http://www.sec.gov/CIK">1</identifier><segment>
      <xbrldi:explicitMember dimension="us-gaap:InvestmentTypeAxis">abc:FirstLienMember</xbrldi:explicitMember>
      <xbrldi:typedMember dimension="us-gaap:InvestmentIdentifierAxis"><us-gaap:InvestmentIdentifierAxis.domain>Ziegler’s S.À.R.L. –  First Lien</us-gaap:InvestmentIdentifierAxis.domain></xbrldi:typedMember>
    </segment></entity><period><instant>2026-09-30</instant></period></context>
  <context id="lvl"><entity><identifier scheme="http://www.sec.gov/CIK">1</identifier><segment>
      <xbrldi:explicitMember dimension="us-gaap:FairValueByFairValueHierarchyLevelAxis">us-gaap:FairValueInputsLevel3Member</xbrldi:explicitMember>
    </segment></entity><period><instant>2026-09-30</instant></period></context>
  <unit id="usd"><measure>iso4217:USD</measure></unit>
  <unit id="pure"><measure>xbrli:pure</measure></unit>
  <unit id="ps"><divide><unitNumerator><measure>iso4217:USD</measure></unitNumerator>
      <unitDenominator><measure>xbrli:shares</measure></unitDenominator></divide></unit>
  <dei:DocumentFiscalPeriodFocus contextRef="q">Q3</dei:DocumentFiscalPeriodFocus>
  <dei:DocumentFiscalYearFocus contextRef="q">2026</dei:DocumentFiscalYearFocus>
  <us-gaap:InvestmentOwnedAtFairValue id="f1" contextRef="loan" unitRef="usd" decimals="-3">4100000</us-gaap:InvestmentOwnedAtFairValue>
  <us-gaap:InvestmentOwnedAtFairValue id="f2" contextRef="loan" unitRef="usd" decimals="-3">4100000</us-gaap:InvestmentOwnedAtFairValue>
  <us-gaap:InvestmentOwnedAtCost id="f3" contextRef="loan" unitRef="usd" decimals="-5">5000000</us-gaap:InvestmentOwnedAtCost>
  <us-gaap:InvestmentOwnedAtCost id="f4" contextRef="loan" unitRef="usd" decimals="-3">4987000</us-gaap:InvestmentOwnedAtCost>
  <us-gaap:InvestmentInterestRate id="f5" contextRef="loan" unitRef="pure" decimals="5">0.01658</us-gaap:InvestmentInterestRate>
  <us-gaap:NetAssetValuePerShare id="f6" contextRef="now" unitRef="ps" decimals="2">16.42</us-gaap:NetAssetValuePerShare>
  <us-gaap:NetInvestmentIncome id="f7" contextRef="q" unitRef="usd" decimals="-3">12000000</us-gaap:NetInvestmentIncome>
  <us-gaap:CommonStockDividendsPerShareDeclared id="f8" contextRef="month" unitRef="ps" decimals="2">0.4</us-gaap:CommonStockDividendsPerShareDeclared>
  <us-gaap:LineOfCredit id="f9" contextRef="after" unitRef="usd" decimals="-3">9000000</us-gaap:LineOfCredit>
  <us-gaap:CommitmentsAndContingencies id="f10" contextRef="now" unitRef="usd" xsi:nil="true"/>
  <us-gaap:Assets id="f11" contextRef="lvl" unitRef="usd" decimals="-3">7000000</us-gaap:Assets>
  <abc:OwnTag id="f12" contextRef="now" unitRef="usd" decimals="0">5</abc:OwnTag>
  <us-gaap:InvestmentMaturityDate id="t1" contextRef="loan">2030-12-17</us-gaap:InvestmentMaturityDate>
  <link:footnoteLink xlink:type="extended" xlink:role="http://www.xbrl.org/2003/role/link">
    <link:loc xlink:type="locator" xlink:href="#f1" xlink:label="l1"/>
    <link:loc xlink:type="locator" xlink:href="#f2" xlink:label="l2"/>
    <link:footnote xlink:type="resource" xlink:label="n1" xml:lang="en-US">Loan is on non-accrual status.</link:footnote>
    <link:footnote xlink:type="resource" xlink:label="n2" xml:lang="en-US">Interest is paid in kind.</link:footnote>
    <link:footnoteArc xlink:type="arc" xlink:from="l1" xlink:to="n1" xlink:arcrole="http://www.xbrl.org/2003/arcrole/fact-footnote"/>
    <link:footnoteArc xlink:type="arc" xlink:from="l2" xlink:to="n2" xlink:arcrole="http://www.xbrl.org/2003/arcrole/fact-footnote"/>
  </link:footnoteLink>
</xbrl>
"""


def _parse(tmp_path: Path):
    p = tmp_path / "x_htm.xml"
    p.write_text(INSTANCE, encoding="utf-8")
    num, txt, doc = ed.parse_instance(p, ADSH)
    return {(r[1], r[3], r[6]): r for r in num}, {r[1]: r for r in txt}, doc


LOAN = "InvestmentIdentifierAxis(us-gaap/2026)=Zieglers S.A.R.L.   First Lien();InvestmentTypeAxis(us-gaap/2026)=FirstLienMember(" + ADSH + ");"


def test_a_holding_is_written_the_way_the_bulk_data_set_writes_it(tmp_path):
    num, _, _ = _parse(tmp_path)
    fv = num[("InvestmentOwnedAtFairValue", "2026-09-30", LOAN)]
    # accent dropped, curly apostrophe and en dash removed, the filer's own member under the accession number
    assert fv[2] == "us-gaap/2026" and fv[4] == 0 and fv[5] == "USD" and fv[7] == 2 and fv[8] == 4_100_000


def test_a_figure_given_twice_keeps_the_notes_of_both_places_and_the_more_precise_value(tmp_path):
    num, _, _ = _parse(tmp_path)
    fv = num[("InvestmentOwnedAtFairValue", "2026-09-30", LOAN)]
    assert fv[9] == "Loan is on non-accrual status. | Interest is paid in kind." and fv[10] == len(fv[9])
    assert num[("InvestmentOwnedAtCost", "2026-09-30", LOAN)][8] == 4_987_000


def test_dates_units_and_periods_follow_the_bulk_conventions(tmp_path):
    num, txt, doc = _parse(tmp_path)
    assert num[("InvestmentInterestRate", "2026-09-30", LOAN)][8] == 0.0166            # four decimals
    assert num[("NetAssetValuePerShare", "2026-09-30", None)][5] == "USD"              # per share: the numerator
    assert num[("NetInvestmentIncome", "2026-09-30", None)][4] == 1                    # a quarter
    assert num[("CommonStockDividendsPerShareDeclared", "2026-10-31", None)][4] == 0   # a month, dated at the month end
    assert ("LineOfCredit", "2026-09-30", None) in num                                 # 1 October is 30 September
    assert num[("CommitmentsAndContingencies", "2026-09-30", None)][8] is None         # an empty fact has no value
    lvl = "FairValueByFairValueHierarchyLevelAxis(us-gaap/2026)=FairValueInputsLevel3Member(us-gaap/2026);"
    assert num[("Assets", "2026-09-30", lvl)][7] == 1
    assert num[("OwnTag", "2026-09-30", None)][2] == ADSH
    assert txt["InvestmentMaturityDate"][5] == LOAN and txt["InvestmentMaturityDate"][7] == "2030-12-17"
    assert doc == {"DocumentFiscalPeriodFocus": "Q3", "DocumentFiscalYearFocus": "2026"}


def test_month_end_and_quarters():
    assert ed._month_end("2026-04-01") == "2026-03-31" and ed._month_end("2026-07-27") == "2026-07-31"
    assert ed._month_end("2020-02-25") == "2020-02-29" and ed._month_end("2026-12-31") == "2026-12-31"
    assert ed._quarters("2025-10-01", "2026-06-30") == 3 and ed._quarters("2026-01-01", "2026-12-31") == 4
    assert ed._quarters("2026-07-01", "2026-07-31") == 0


def test_urls():
    assert ed.instance_url(1414932, "0001414932-26-000023", "ocsl-20260930.htm") == \
        "https://www.sec.gov/Archives/edgar/data/1414932/000141493226000023/ocsl-20260930_htm.xml"
    assert ed.inline_url(1414932, "0001414932-26-000023", "ocsl-20260930.htm").endswith(
        "/ix?doc=/Archives/edgar/data/1414932/000141493226000023/ocsl-20260930.htm")


# ---- filings whose holding texts the bulk file cut at 255 characters ---------------------------------

def _raw_db():
    import duckdb

    from soi.db import RAW_DDL, SCHEMAS
    con = duckdb.connect(":memory:")
    for s in SCHEMAS:
        con.execute(f"CREATE SCHEMA IF NOT EXISTS {s}")
    con.execute(RAW_DDL)
    return con


def _add_num(con, adsh, source, texts, assets=None):
    for i, t in enumerate(texts):
        con.execute("INSERT INTO raw.num (adsh, tag, version, ddate, qtrs, uom, segments, dimn, value, source_file) VALUES "
                    "(?, 'InvestmentOwnedAtFairValue', 'us-gaap/2024', DATE '2024-09-30', 0, 'USD', ?, 1, ?, ?)",
                    [adsh, f"InvestmentIdentifierAxis(us-gaap/2024)={t}();", 1000.0 + i, source])
    if assets is not None:
        con.execute("INSERT INTO raw.num (adsh, tag, version, ddate, qtrs, uom, segments, dimn, value, source_file) VALUES "
                    "(?, 'Assets', 'us-gaap/2024', DATE '2024-09-30', 0, 'USD', NULL, 0, ?, ?)", [adsh, assets, source])


def _add_filing(con, adsh, source, texts, assets=None):
    con.execute("INSERT INTO raw.sub (adsh, cik, name, form, period, filed, instance, source_file) VALUES "
                "(?, 1, 'FUND', '10-Q', DATE '2024-09-30', DATE '2024-11-10', 'fund-20240930_htm.xml', ?)", [adsh, source])
    _add_num(con, adsh, source, texts, assets)


def _texts(con, adsh, source):
    return sorted(ed.holding_text(r[0]) for r in con.execute(
        "SELECT segments FROM raw.num WHERE adsh = ? AND source_file = ? AND segments IS NOT NULL", [adsh, source]).fetchall())


def _assets(con, adsh):
    return con.execute("SELECT value, source_file FROM raw.num WHERE adsh = ? AND tag = 'Assets'", [adsh]).fetchall()


LONG = [f"Borrower {i} " + "x" * 300 + f" tranche {i}" for i in range(6)]
SHORT = [f"Borrower {i}, First lien" for i in range(6)]
BULK = "2026_11_bdc.zip"


def _as_bulk(texts):
    return sorted({t[:255] for t in texts})


def test_filings_with_cut_texts_are_found():
    con = _raw_db()
    _add_filing(con, "cut", BULK, _as_bulk(LONG))
    _add_filing(con, "cut_with_ampersands", BULK, [t[:ed.CUT_ZONE] for t in LONG])      # "&amp;" counted, "&" kept
    _add_filing(con, "short", BULK, SHORT)
    _add_filing(con, "direct", ed.SOURCE, LONG)
    found = ed.cut_filings(con)
    assert sorted(f["adsh"] for f in found) == ["cut", "cut_with_ampersands"]
    assert found[0]["n_cut"] == 6 and found[0]["primary"] == "fund-20240930.htm"


def test_the_holdings_of_a_cut_filing_come_from_the_filing_and_nothing_else_does():
    con = _raw_db()
    head = "Fund Debt Investments " + "z" * 240
    full = [head + " Maturity 12/31/29", head + " Maturity 12/31/29 One", head + " Maturity 12/31/29 Two"] + LONG[:5] + SHORT
    _add_filing(con, "f", BULK, _as_bulk(full), assets=500.0)
    seg = "InvestmentIdentifierAxis(us-gaap/2024)={}();"
    num = [("f", "InvestmentOwnedAtFairValue", "us-gaap/2024", "2024-09-30", 0, "USD", seg.format(t), 1, 5.0, None, 0) for t in full]
    num.append(("f", "Assets", "us-gaap/2024", "2024-09-30", 0, "USD", None, 0, 501.0, None, 0))     # the direct read differs here
    ok, _ = ed.use_filing_holdings(con, "f", num, [], n_cut=6)
    assert ok
    assert _texts(con, "f", ed.SOURCE) == sorted(full)            # three rows where the bulk file had one
    assert _texts(con, "f", BULK) == []
    assert _assets(con, "f") == [(500.0, BULK)]
    assert con.execute("SELECT adsh, replaced_source, n_cut FROM raw.direct_preferred").fetchall() == [("f", BULK, 6)]
    assert ed.cut_filings(con) == [] and [f["adsh"] for f in ed.cut_filings(con, redo=True)] == ["f"]
    # doing it again changes nothing
    assert ed.use_filing_holdings(con, "f", num, [], n_cut=6)[0]
    assert _texts(con, "f", ed.SOURCE) == sorted(full)


def test_a_direct_read_that_lists_far_fewer_holdings_is_refused():
    con = _raw_db()
    _add_filing(con, "f", BULK, _as_bulk(LONG + SHORT), assets=500.0)
    seg = "InvestmentIdentifierAxis(us-gaap/2024)={}();"
    few = [("f", "InvestmentOwnedAtFairValue", "us-gaap/2024", "2024-09-30", 0, "USD", seg.format(t), 1, 5.0, None, 0) for t in LONG[:3]]
    ok, why = ed.use_filing_holdings(con, "f", few, [], n_cut=6)
    assert not ok and "3 holdings in the filing, 12 in the raw tables" in why
    assert _texts(con, "f", BULK) == sorted(_as_bulk(LONG + SHORT)) and _texts(con, "f", ed.SOURCE) == []


def test_a_filing_held_twice_keeps_the_bulk_rows_but_the_holdings_of_a_cut_filing_stay_the_filings_own():
    con = _raw_db()
    for adsh, texts in (("whole", SHORT), ("cut", LONG + SHORT)):
        _add_filing(con, adsh, ed.SOURCE, texts, assets=501.0)
        _add_filing(con, adsh, BULK, _as_bulk(texts), assets=500.0)
    assert ed.drop_superseded(con) == 2
    assert _texts(con, "whole", ed.SOURCE) == [] and _texts(con, "whole", BULK) == sorted(SHORT)
    assert _texts(con, "cut", ed.SOURCE) == sorted(LONG + SHORT) and _texts(con, "cut", BULK) == []
    assert _assets(con, "whole") == [(500.0, BULK)] and _assets(con, "cut") == [(500.0, BULK)]
    assert con.execute("SELECT adsh, source_file FROM raw.sub ORDER BY 1").fetchall() == [("cut", BULK), ("whole", BULK)]
    assert con.execute("SELECT adsh, replaced_source, n_cut FROM raw.direct_preferred").fetchall() == [("cut", BULK, 6)]
    # the bulk file is loaded again and brings its holding rows back: they go again
    _add_num(con, "cut", BULK, _as_bulk(LONG + SHORT))
    assert ed.drop_superseded(con) == 0
    assert _texts(con, "cut", BULK) == [] and _texts(con, "cut", ed.SOURCE) == sorted(LONG + SHORT)


def test_holding_text_and_the_supplemental_taxonomy():
    assert ed.holding_text("InvestmentIdentifierAxis(us-gaap/2024)=Acme, Inc. (dba Acme) Term Loan();OtherAxis(x)=YMember(x);") == "Acme, Inc. (dba Acme) Term Loan"
    assert ed.holding_text("OtherAxis(x)=YMember(x);") == "" and ed.holding_text(None) == ""
    assert ed._version("http://fasb.org/us-gaap-sup/2022q3", "0001-23-000001") == "us-gaap-sup/2022q3"
    assert ed._version("http://fasb.org/us-gaap/2024", "0001-23-000001") == "us-gaap/2024"
    assert ed._version("http://www.fund.com/20240930", "0001-23-000001") == "0001-23-000001"
