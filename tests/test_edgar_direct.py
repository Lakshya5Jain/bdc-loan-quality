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
