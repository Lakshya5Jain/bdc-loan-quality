"""What happens to loans: how the market looks quarter by quarter, which loans go bad, how early it
shows, what happens afterwards, and how each sector is doing.

Unit: one lender's debt in one borrower (all its pieces added up; borrower ids from
soi.transform.loan_enrich), $1m or more at some point.
  went bad            in some quarter half or more of it was not paying, or it was valued below 80 cents
  healthy at the start valued at 95+ cents and paying when the lender first shows it
  left at full value  the lender no longer shows it and its last value was 98+ cents (repaid, refinanced or
                      sold at par: filings do not say which)
A borrower is bad when 30% or more of the dollars lenders hold in it is bad (one lender's view of a loan
that 20-40 funds hold is noise).

Tables (all new):
  signals.study_market        every calendar quarter: funds, borrowers, dollars, average value, share below 90 /
                              below 80 / not paying / paid in kind
  signals.study_sector_marks  the same by sector
  signals.study_outcomes      loans healthy when first seen two or more years ago: where they ended up
  signals.study_traits        share that went bad within two years, by seniority, interest in kind, margin,
                              size, number of other managers, year made, sector, manager
  signals.study_path          average value and warning signs in the quarters before a loan goes bad, and the
                              quarters after
  signals.study_sector_years  borrowers newly bad per year, by sector (each company once)
  signals.study_examples      the largest borrowers that went bad in the newest year
  signals.study_facts         single numbers the pages quote, with what each one means
"""
from __future__ import annotations

import duckdb
import numpy as np
import pandas as pd

BAD_MARK = 0.80
HEALTHY_MARK = 0.95
FULL_VALUE = 0.98
MIN_COST = 1e6
BAD_SHARE = 0.30            # of the dollars lenders hold in a borrower
TWO_YEARS = 730
MIN_GROUP = 150             # loans a group needs to be shown
QTR = "last_day(date_trunc('quarter', {c}) + INTERVAL 2 MONTH)"


def _panel(con: duckdb.DuckDBPyConnection) -> pd.DataFrame:
    """One row per lender, borrower and period: the lender's debt in the borrower added up."""
    con.execute(f"""
        CREATE OR REPLACE TEMP TABLE st_rq AS
        SELECT q.cik, coalesce(q.borrower_id, q.issuer_norm) AS borrower_id, q.period_end, {QTR.format(c='q.period_end')} AS qtr,
               arg_max(coalesce(q.borrower_name, q.issuer_name), q.cost) AS name,
               sum(q.cost) AS cost, sum(q.fair_value) / sum(q.cost) AS mark,
               coalesce(sum(greatest(q.cost, 0)) FILTER (WHERE q.nonaccrual_clean) / nullif(sum(greatest(q.cost, 0)), 0), 0) AS na,
               coalesce(sum(greatest(q.cost, 0)) FILTER (WHERE q.pik_clean) / nullif(sum(greatest(q.cost, 0)), 0), 0) AS pik,
               sum(q.spread * greatest(q.cost, 0)) FILTER (WHERE q.spread IS NOT NULL)
                   / nullif(sum(greatest(q.cost, 0)) FILTER (WHERE q.spread IS NOT NULL), 0) AS spread,
               coalesce(sum(greatest(q.cost, 0)) FILTER (WHERE q.seniority = 'first lien') / nullif(sum(greatest(q.cost, 0)), 0), 0) AS first_share,
               coalesce(sum(greatest(q.cost, 0)) FILTER (WHERE q.seniority = 'second lien') / nullif(sum(greatest(q.cost, 0)), 0), 0) AS second_share,
               coalesce(sum(greatest(q.cost, 0)) FILTER (WHERE q.seniority IN ('second lien', 'subordinated / unsecured'))
                   / nullif(sum(greatest(q.cost, 0)), 0), 0) AS junior_share,
               max(q.sector) AS sector, min(q.acquired) AS acquired
        FROM signals.loan_clean q
        WHERE q.is_debt AND q.data_ok AND q.issuer_norm <> '' AND q.cost IS NOT NULL AND q.fair_value IS NOT NULL
        GROUP BY 1, 2, 3 HAVING sum(q.cost) > 0 AND sum(q.fair_value) / sum(q.cost) BETWEEN 0 AND 1.3""")
    con.execute("""
        CREATE OR REPLACE TEMP TABLE st_cal AS       -- each fund's trusted periods in order
        SELECT cik, period_end, row_number() OVER (PARTITION BY cik ORDER BY period_end) AS k,
               max(period_end) OVER (PARTITION BY cik) AS fund_last, min(period_end) OVER (PARTITION BY cik) AS fund_first
        FROM (SELECT DISTINCT cik, period_end FROM st_rq)""")
    con.execute("""
        CREATE OR REPLACE TEMP TABLE st_peer AS      -- what other managers say about the same borrower that quarter
        SELECT a.cik, a.borrower_id, a.period_end, count(DISTINCT mb.manager) AS n_other, sum(b.cost * b.mark) / sum(b.cost) AS peer_mark
        FROM st_rq a JOIN st_rq b ON b.borrower_id = a.borrower_id AND b.qtr = a.qtr AND b.cik <> a.cik AND b.cost >= 1e6
        JOIN signals.bdc_manager ma ON ma.cik = a.cik JOIN signals.bdc_manager mb ON mb.cik = b.cik
        WHERE ma.manager <> mb.manager GROUP BY 1, 2, 3""")
    d = con.execute("""
        SELECT r.*, c.k, c.fund_last, c.fund_first, coalesce(p.n_other, 0) AS n_other, p.peer_mark,
               coalesce(g.manager, r.cik::VARCHAR) AS manager
        FROM st_rq r JOIN st_cal c USING (cik, period_end) LEFT JOIN st_peer p USING (cik, borrower_id, period_end)
        LEFT JOIN signals.bdc_manager g USING (cik)
        ORDER BY r.cik, r.borrower_id, r.period_end""").df()
    for c in ("period_end", "fund_last", "fund_first", "qtr", "acquired"):
        d[c] = pd.to_datetime(d[c])
    d["bad_q"] = (d.na >= 0.5) | (d.mark < BAD_MARK)
    d["max_cost"] = d.groupby(["cik", "borrower_id"], sort=False).cost.transform("max")
    return d[d.max_cost >= MIN_COST].copy()


def _relations(d: pd.DataFrame) -> pd.DataFrame:
    """One row per lender and borrower: how it started, whether and when it went bad, how it ended."""
    g = d.groupby(["cik", "borrower_id"], sort=False)
    first, last = g.first().reset_index(), g.last().reset_index()
    rel = first[["cik", "borrower_id", "name", "period_end", "mark", "na", "pik", "spread", "first_share", "second_share",
                 "junior_share", "n_other", "manager", "fund_first", "fund_last", "acquired", "sector"]].rename(
        columns={"period_end": "first_period", "mark": "mark0", "na": "na0", "pik": "pik0", "spread": "spread0"})
    rel["last_period"], rel["last_mark"], rel["last_na"] = last.period_end.to_numpy(), last.mark.to_numpy(), last.na.to_numpy()
    rel["max_cost"] = g.cost.max().to_numpy()
    bad = d[d.bad_q].groupby(["cik", "borrower_id"]).period_end.min().rename("bad_period").reset_index()
    rel = rel.merge(bad, on=["cik", "borrower_id"], how="left")
    rel["ever_bad"] = rel.bad_period.notna()
    rel["exited"] = rel.last_period < rel.fund_last
    rel["legacy"] = rel.first_period == rel.fund_first                 # already on the book when the fund's data starts
    rel["lien"] = np.select([rel.first_share >= 0.5, (rel.junior_share >= 0.5) & (rel.second_share >= 0.5), rel.junior_share >= 0.5],
                            ["First lien", "Second lien", "Subordinated / unsecured"], "Unknown / mixed")
    rel["healthy0"] = (rel.mark0 >= HEALTHY_MARK) & (rel.na0 < 0.5)
    rel["days_to_bad"] = (rel.bad_period - rel.first_period).dt.days
    rel["end"] = np.select(
        [rel.exited & ~rel.ever_bad & (rel.last_mark >= FULL_VALUE), rel.exited & ~rel.ever_bad & (rel.last_mark >= 0.90), rel.exited,
         ~rel.exited & ((rel.last_na >= 0.5) | (rel.last_mark < BAD_MARK)), ~rel.exited & rel.ever_bad, ~rel.exited & (rel.last_mark < HEALTHY_MARK)],
        ["Left at full value (98+)", "Left at 90-98", "Left after going bad or below 90", "Still held, bad now",
         "Still held, was bad, recovered", "Still held, valued 80-95"], "Still held, healthy")
    return rel


def _market(d: pd.DataFrame, by: list[str]) -> pd.DataFrame:
    x = d[d.cost >= MIN_COST].assign(v=lambda t: t.cost * t.mark, b90=lambda t: t.cost * (t.mark < 0.90), b80=lambda t: t.cost * (t.mark < BAD_MARK),
                                     npay=lambda t: t.cost * t.na, kind=lambda t: t.cost * t.pik, bad=lambda t: t.cost * t.bad_q)
    m = x.groupby(by).agg(funds=("cik", "nunique"), borrowers=("borrower_id", "nunique"), lent=("cost", "sum"), v=("v", "sum"), b90=("b90", "sum"),
                          b80=("b80", "sum"), npay=("npay", "sum"), kind=("kind", "sum"), bad=("bad", "sum")).reset_index()
    out = m[by + ["funds", "borrowers", "lent"]].copy()
    out["value"] = m.v / m.lent
    for name, col in (("below_90", "b90"), ("below_80", "b80"), ("not_paying", "npay"), ("paid_in_kind", "kind"), ("bad", "bad")):
        out[name] = m[col] / m.lent
    return out


def _traits(coh: pd.DataFrame) -> pd.DataFrame:
    base = coh.bad2.mean()
    rows = []

    def tab(col: str, trait: str, order: int, min_n: int = MIN_GROUP) -> None:
        t = coh.groupby(col, observed=True).agg(n=("bad2", "size"), bad_2y=("bad2", "mean"), left_full_2y=("left2", "mean"),
                                                dollars=("max_cost", "sum")).reset_index()
        for i, r in enumerate(t[t.n >= min_n].itertuples()):
            rows.append((order, trait, i, str(getattr(r, col)), int(r.n), float(r.bad_2y), float(r.left_full_2y), float(r.dollars), float(r.bad_2y / base)))

    c = coh.copy()
    tab("lien", "Seniority", 1)
    c["x"] = np.where(c.pik0 >= 0.5, "Interest paid in kind", "Interest paid in cash")
    coh = c; tab("x", "How interest is paid at the start", 2)
    c["x"] = pd.cut(c.spread0, [-1, 0.05, 0.06, 0.07, 0.09, 1], labels=["Under 5.0%", "5.0-6.0%", "6.0-7.0%", "7.0-9.0%", "Over 9.0%"])
    coh = c; tab("x", "Margin over the base rate at the start", 3)
    c["x"] = pd.cut(c.max_cost, [0, 5e6, 20e6, 50e6, 1e13], labels=["$1-5m", "$5-20m", "$20-50m", "$50m+"])
    coh = c; tab("x", "Size of the lender's loan", 4)
    c["x"] = pd.cut(c.n_other, [-1, 0, 2, 5, 999], labels=["No other manager", "1-2 other managers", "3-5 others", "6+ others"])
    coh = c; tab("x", "Other managers lending to the same borrower", 5)
    c["x"] = c.acquired.dt.year.clip(lower=2017).astype("Int64").astype(str).replace({"2017": "2017 or earlier", "<NA>": np.nan})
    coh = c; tab("x", "Year the loan was made (where the filing says)", 6, 100)
    c["x"] = c.sector.fillna("Not known")
    coh = c; tab("x", "Sector of the borrower", 7)
    mg = c.groupby("manager").agg(n=("bad2", "size"), bad_2y=("bad2", "mean"), left=("left2", "mean"), dollars=("max_cost", "sum"))
    mg = mg[mg.n >= MIN_GROUP]
    if len(mg) >= 10:
        for i, (label, q) in enumerate((("Best tenth of managers", 0.1), ("Median manager", 0.5), ("Worst tenth of managers", 0.9))):
            rows.append((8, f"Manager ({len(mg)} with {MIN_GROUP}+ loans)", i, label, int(mg.n.sum()), float(mg.bad_2y.quantile(q)), float(mg.left.quantile(q)),
                         float(mg.dollars.sum()), float(mg.bad_2y.quantile(q) / base)))
    return pd.DataFrame(rows, columns=["trait_order", "trait", "value_order", "value", "n", "bad_2y", "left_full_2y", "dollars", "times_average"])


def _sector_years(d: pd.DataFrame, rel: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Borrowers newly bad per calendar year, each company once; and the largest of the newest year."""
    x = d[d.cost >= MIN_COST].assign(bad_cost=lambda t: t.cost * t.bad_q, v=lambda t: t.cost * t.mark)
    q = x.groupby(["borrower_id", "qtr"]).agg(cost=("cost", "sum"), bad_cost=("bad_cost", "sum"), v=("v", "sum"), lenders=("cik", "nunique")).reset_index()
    q["value"] = q.v / q.cost
    q["bad"] = q.bad_cost / q.cost >= BAD_SHARE
    b = q.groupby("borrower_id").agg(first=("qtr", "min"), last=("qtr", "max"), value0=("value", "first"), dollars=("cost", "max"), lenders=("lenders", "max"))
    b = b.join(q[q.bad].groupby("borrower_id").qtr.min().rename("bad"))
    b = b.join(rel.groupby("borrower_id").sector.first().fillna("Not known")).join(rel.groupby("borrower_id").name.first())
    b = b[b.value0 >= HEALTHY_MARK]
    last_q = q.qtr.max()
    rows = []
    for y in range(2023, last_q.year + 1):
        s, e = pd.Timestamp(y, 1, 1), min(pd.Timestamp(y, 12, 31), last_q)
        part = ((e.month - 1) // 3 + 1) / 4 if y == last_q.year else 1.0            # share of the year in the data
        at = b[(b["first"] < e) & (b["last"] >= s) & (b.bad.isna() | (b.bad >= s))]
        nb = at[(at.bad >= s) & (at.bad <= e)]
        for sector, g in list(at.groupby("sector")) + [("All sectors", at)]:
            n_bad = nb if sector == "All sectors" else nb[nb.sector == sector]
            rows.append((sector, y, len(g), len(n_bad), len(n_bad) / len(g) / part if len(g) else np.nan, float(n_bad.dollars.sum()), part))
    years = pd.DataFrame(rows, columns=["sector", "year", "borrowers", "newly_bad", "rate_a_year", "dollars_bad", "share_of_year"])
    # the largest borrowers that went bad in the newest year, with their value two quarters before and now
    nb = b[b.bad >= pd.Timestamp(last_q.year, 1, 1)].reset_index()
    nb = nb[(nb.lenders >= 2) | (nb.sector != "Not known")]            # one fund, no industry: often a heading read as a name
    val = q.set_index(["borrower_id", "qtr"]).value
    lent = q.set_index(["borrower_id", "qtr"]).cost
    nb["value_before"] = [val.get((i, t - pd.offsets.QuarterEnd(2)), np.nan) for i, t in zip(nb.borrower_id, nb.bad)]
    nb["value_when_bad"] = [val.get((i, t), np.nan) for i, t in zip(nb.borrower_id, nb.bad)]
    nb["value_now"] = [val.get((i, t), np.nan) for i, t in zip(nb.borrower_id, nb["last"])]
    nb["lent_now"] = [lent.get((i, t), np.nan) for i, t in zip(nb.borrower_id, nb["last"])]
    ex = nb.sort_values("dollars", ascending=False).head(60)[
        ["borrower_id", "name", "sector", "dollars", "lenders", "bad", "value_before", "value_when_bad", "value_now", "lent_now", "last"]]
    return years, ex.rename(columns={"name": "borrower", "bad": "went_bad", "last": "last_seen"})


def study(con: duckdb.DuckDBPyConnection) -> dict[str, pd.DataFrame]:
    d = _panel(con)
    rel = _relations(d)
    latest = d.period_end.max()
    facts: list[tuple[str, float, str]] = []

    def fact(key: str, value: float, what: str) -> None:
        facts.append((key, float(value), what))

    # ---- the market, quarter by quarter (quarters in which most funds have reported)
    market = _market(d, ["qtr"])
    market = market[market.funds >= 0.6 * market.funds.median()].sort_values("qtr")
    sectors = _market(d.assign(sector=d.sector.fillna("Not known")), ["sector", "qtr"])
    sectors = sectors[sectors.qtr.isin(market.qtr)]
    fact("loans", len(rel), "lender-borrower loans of $1m or more in the data")
    fact("funds", d.cik.nunique(), "funds")
    fact("borrowers", d.borrower_id.nunique(), "borrowers")

    # ---- loans healthy when first seen, two or more years ago: where they ended up, and which kinds went bad
    coh = rel[rel.healthy0 & (rel.first_period <= latest - pd.Timedelta(days=TWO_YEARS))].copy()
    coh["bad2"] = coh.days_to_bad <= TWO_YEARS
    coh["left2"] = coh.exited & ~coh.ever_bad & (coh.last_mark >= FULL_VALUE) & ((coh.last_period - coh.first_period).dt.days <= TWO_YEARS)
    outcomes = coh.groupby("end").agg(n=("cik", "size"), dollars=("max_cost", "sum")).reset_index().rename(columns={"end": "outcome"})
    outcomes["share"] = outcomes.n / outcomes.n.sum()
    outcomes = outcomes.sort_values("n", ascending=False)
    fact("cohort", len(coh), "loans healthy when first seen, first seen two or more years ago")
    fact("bad_2y", coh.bad2.mean(), "of them, went bad within two years")
    fact("ever_bad", coh.ever_bad.mean(), "of them, went bad at some point")
    traits = _traits(coh)

    # ---- how early: the quarters before a healthy loan went bad, and the quarters after
    d = d.merge(rel[["cik", "borrower_id", "bad_period", "healthy0", "ever_bad"]], on=["cik", "borrower_id"], how="left")
    d["others_lower"] = (d.n_other >= 1) & (d.mark - d.peer_mark >= 0.03)
    d["sign"] = (d.mark < 0.97) | (d.pik >= 0.5) | d.others_lower
    bad = d[d.healthy0 & d.ever_bad & (d.period_end <= d.bad_period)].copy()
    bad["lag"] = bad.groupby(["cik", "borrower_id"]).k.transform("max") - bad.k
    long_enough = bad.groupby(["cik", "borrower_id"]).lag.transform("max") >= 4          # a year or more of history before
    b4 = bad[long_enough]
    never = d[d.healthy0 & ~d.ever_bad]
    before = b4[b4.lag <= 8].groupby("lag").agg(
        n=("mark", "size"), value=("mark", "mean"), below_97=("mark", lambda s: (s < 0.97).mean()), below_90=("mark", lambda s: (s < 0.90).mean()),
        paid_in_kind=("pik", lambda s: (s >= 0.5).mean()), others_lower=("others_lower", "mean"), not_paying=("na", lambda s: (s >= 0.5).mean())).reset_index()
    before["k"] = -before.lag
    after = d[d.ever_bad & (d.period_end > d.bad_period)].copy()
    after["k"] = after.k - after.groupby(["cik", "borrower_id"]).k.transform("min") + 1
    aft = after[after.k <= 6].groupby("k").agg(
        n=("mark", "size"), value=("mark", "mean"), below_97=("mark", lambda s: (s < 0.97).mean()), below_90=("mark", lambda s: (s < 0.90).mean()),
        paid_in_kind=("pik", lambda s: (s >= 0.5).mean()), others_lower=("others_lower", "mean"), not_paying=("na", lambda s: (s >= 0.5).mean())).reset_index()
    path = pd.concat([before.drop(columns="lag"), aft], ignore_index=True).sort_values("k")[
        ["k", "n", "value", "below_97", "below_90", "paid_in_kind", "others_lower", "not_paying"]]
    n_b4 = b4.groupby(["cik", "borrower_id"]).ngroups
    fact("went_bad_with_history", n_b4, "loans seen healthy that later went bad, with a year or more of history before")
    for lag, key in ((2, "sign_2q_before"), (4, "sign_4q_before")):
        fact(key, b4[b4.lag == lag].sign.mean(), f"had a warning sign {lag} quarters before going bad (below 97 cents, interest in kind, or other managers 3+ cents lower)")
    fact("sign_never_bad", never.sign.mean(), "of the quarters of loans that never went bad show the same sign")
    one = b4[b4.lag == 1]
    fact("no_warning", (one.mark >= 0.97).mean(), "were still valued 97+ cents the quarter before going bad")
    how = b4[b4.lag == 0]
    fact("value_before_bad", one.mark.mean(), "average value the quarter before going bad")
    fact("value_when_bad", how.mark.mean(), "average value the quarter it went bad")
    fact("bad_by_not_paying", (how.na >= 0.5).mean(), "went bad by stopping payment (the rest were valued below 80 while still counted as paying)")
    rb = rel[rel.ever_bad & (rel.bad_period <= latest - pd.Timedelta(days=365))]
    fact("went_bad_a_year_ago", len(rb), "loans that went bad a year or more ago")
    fact("after_bad_left", rb.exited.mean(), "of them have left the lender's book")
    fact("after_bad_left_value", rb[rb.exited].last_mark.mean(), "average last value of those that left")
    back = ~rb.exited & (rb.last_mark >= HEALTHY_MARK) & (rb.last_na < 0.5)
    fact("after_bad_recovered", back.mean(), "are still held, back at 95+ cents and paying")
    fact("after_bad_still_bad", (~rb.exited & ~back).mean(), "are still held below 95 cents or not paying")
    low = d[d.mark < BAD_MARK]
    fact("below_80_still_paying", (low.na < 0.5).mean(), "of the loan-quarters valued below 80 cents are still counted as paying")

    # ---- sectors: borrowers newly bad per year, each company once
    years, examples = _sector_years(d, rel)
    allsec = years[years.sector == "All sectors"].set_index("year").rate_a_year
    fact("newest_year", allsec.index.max(), "the newest calendar year in the data")
    fact("bad_rate_newest_year", allsec.iloc[-1], "of borrowers went bad in the newest year (at a yearly rate)")
    fact("bad_rate_before", allsec.iloc[:-1].mean(), "a year in the years before")
    return {"market": market, "sector_marks": sectors, "outcomes": outcomes, "traits": traits, "path": path, "sector_years": years,
            "examples": examples, "facts": pd.DataFrame(facts, columns=["key", "value", "what"])}


def build_loan_study(con: duckdb.DuckDBPyConnection, log=print) -> str:
    out = study(con)
    for name, frame in out.items():
        con.register("st_frame", frame)
        con.execute(f"CREATE OR REPLACE TABLE signals.study_{name} AS SELECT * FROM st_frame")
        con.unregister("st_frame")
    f = out["facts"].set_index("key").value
    y = out["sector_years"]
    newest = int(f["newest_year"])
    sw = y[(y.sector == "Software") & (y.year == newest)].rate_a_year
    log(f"  healthy loans first seen 2+ years ago: {int(f['cohort']):,}; bad within two years {f['bad_2y']:.1%}; "
        f"a sign two quarters ahead {f['sign_2q_before']:.0%} (never-bad loans {f['sign_never_bad']:.0%})")
    return (f"loan study: {int(f['loans']):,} loans at {int(f['funds'])} funds; borrowers going bad {f['bad_rate_before']:.1%} a year before {newest}, "
            f"{f['bad_rate_newest_year']:.1%} in {newest}" + (f" (software {sw.iloc[0]:.1%})" if len(sw) else ""))
