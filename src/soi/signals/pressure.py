"""Loans under pressure: one row per borrower, with every lender that holds it.

Built on the positions and the drop chance of soi.signals.loan_value (debt of $1m or more, one
borrower id per company from soi.transform.loan_enrich). "Today" is each lender's newest report
within 135 days of the newest one in the data.

A borrower is
  troubled   when 30% or more of what lenders hold in it is valued below 80 cents or not paying
  slipping   when it is valued below 90 cents on average, or lost 5 cents or more in six months
  at risk    when it is still valued at 90+ but the model gives a 15%+ chance of a 10-cent cut
             within a year
  steady     otherwise
A lender is "under pressure" when soi.signals.forced_sellers flags its latest quarter (little room
under the 150% asset-coverage minimum, or close to it with bad loans rising): it may have to sell.
The filings cannot show that it does; the lenders that did sell in 2026 are kept by hand (DEALS)
and set against their last report before the news.

Tables (all new):
  signals.pressure_borrowers  today's status, totals, range of values across lenders, signs
  signals.pressure_holders    each lender in each borrower today: amount, value, change, chance
  signals.pressure_lenders    each lender today: how much of its loans sits in each group
  signals.pressure_disagreements  the same piece of debt (borrower, seniority, margin, maturity) valued differently
                              by two managers on the same date: the lowest and the highest price per dollar of face
  signals.pressure_disagreement_managers  each manager against the others on the pieces they share
  signals.pressure_disagreement_test  past disagreements of 5-20 cents: where the same loan was valued a year later
  signals.pressure_history    the same sorting applied to past quarters and what happened to each
                              group over the following year (the check that the list means something)
  signals.pressure_deals      lenders that sold themselves or their loans in 2026 (from the news, with sources) and
                              what their last report before the news showed
  signals.pressure_deal_test  every report of a listed fund, by room under the borrowing limit, and whether a sale
                              followed within a year
"""
from __future__ import annotations

import math
import re

import duckdb
import numpy as np
import pandas as pd

BAD_MARK = 0.80
TROUBLED_SHARE = 0.30
SLIPPING_MARK = 0.90
SLIPPING_CUT = -0.05
AT_RISK_CHANCE = 0.15
RECENT_DAYS = 135
# interests in the lender's own loan funds and securitisations are not borrowers
VEHICLE_RE = re.compile(r"\b(senior loan (program|fund)|direct lending program|loan (fund|program)|credit fund|clo\b|cdo\b|"
                        r"joint venture|funds and vehicles|credit opportunities partners|collateralized|securitization|"
                        r"treasury|money market)", re.IGNORECASE)
NEAR_FACE = (0.90, 1.03)         # cost / face amount of a line that was lent, not bought second-hand or part-drawn
MIN_COMPARED = 5e6               # face amount a manager needs in a piece of debt to be compared on it
# lines that are not the plain term loan: undrawn parts distort value / face, and "second out" ranks behind "first out"
OTHER_PIECE_RE = r"(?i)revolv|delayed.draw|\bddtl\b|credit facility|line of credit|(first|second|third|last)[- ]out|\bfilo\b|super.?priority"
FOREIGN_RE = (r"(?i)euribor|eurointerbank|sonia|sterling|corra|canad|bbsy|bbsw|bankbill|stibor|stockholm|nibor|norweg|"
              r"saron|swiss|cdor|tokyo|japan|korea|\b(eur|gbp|cad|aud|sek|nok|chf|jpy)\b")
MAX_AT_RISK_MARK = 1.02          # a loan carried above cost was restructured: its "value" is not a health reading

# What the largest borrowers under pressure do, read by hand in the lenders' filings in December 2026 (a lender's
# business description or trade name, or the industry heading the loan is printed under). Matched on the start of
# the borrower's name.
WHAT_IT_DOES = [
    ("inovalon", "Health care data and software"),
    ("snoopy bidco", "Health care provider (the filing gives only the industry)"),
    ("petvet care", "Veterinary hospital chain"),
    ("caerus us", "Health care (the filing gives only the industry)"),
    ("ccblue bidco", "Health care provider (the filing gives only the industry)"),
    ("pdi ta holdings", "Software for convenience stores and fuel retailers (PDI Technologies)"),
    ("gs acquisitionco", "Financial reporting software (insightsoftware)"),
    ("himalaya topco", "Software for health insurers (HealthEdge)"),
    ("bvi medical", "Eye-surgery products"),
    ("interdent", "Dental practices"),
    ("healthcomp", "Health plan administrator"),
    ("ncws intermediate", "Car wash equipment (National Carwash Solutions)"),
    ("plaskolite", "Acrylic and polycarbonate sheets"),
    ("solera", "Vehicle claims software"),
    ("confine visual", "Software (the filing gives only the industry)"),
    ("hgh purchaser", "Home plumbing, heating and cooling (Horizon Services)"),
    ("marcone", "Appliance parts distributor"),
    ("hirevue", "Video interview software for hiring"),
    ("symplr software", "Health care compliance software"),
    ("mandolin technology", "Software (the filing gives only the industry)"),
    ("central parent", "Software for car dealers (CDK Global)"),
    ("securonix", "Security software"),
    ("kaseya", "IT management software"),
    ("cornerstone ondemand", "Workforce training software"),
    ("pluralsight", "Online technology training"),
    ("msm acquisitions", "Digital signage (Spectrio)"),
]


# Lenders that sold themselves or a large part of their loans since the data starts, kept by hand, each with its
# source (the 8-K with the merger agreement, or the news report; read on 6-7 December 2026). The check on "under
# pressure": nothing in the filings says a lender close to its borrowing limit sells, but these are the ones that did.
# `price` is the offer per share where one was given; `buyer_cik` the listed fund on the other side.
DEALS = [
    {"cik": 1326003, "announced": "2023-09-06", "kind": "sold itself", "buyer_cik": 1370755, "price": None,
     "what": "Agreed to merge into BlackRock TCP Capital, a larger fund of the same manager",
     "source": "SEC filing, 6 September 2023",
     "url": "https://www.sec.gov/Archives/edgar/data/1326003/000114036123042946/brhc20058329_8k.htm"},
    {"cik": 1807427, "announced": "2024-08-07", "kind": "sold itself", "buyer_cik": 1655888, "price": None,
     "what": "Agreed to merge into Blue Owl Capital Corp, a larger fund of the same manager",
     "source": "SEC filing, 7 August 2024",
     "url": "https://www.sec.gov/Archives/edgar/data/1807427/000119312524195919/d881306d8k.htm"},
    {"cik": 1571329, "announced": "2025-01-30", "kind": "sold itself", "buyer_cik": 1372807, "price": None,
     "what": "Agreed to merge into Portman Ridge Finance (now BCP Investment Corp), run by the same manager",
     "source": "SEC filing, 4 February 2025",
     "url": "https://www.sec.gov/Archives/edgar/data/1571329/000119312525020019/d830247d8k.htm"},
    {"cik": 1512931, "announced": "2025-08-07", "kind": "sold itself", "buyer_cik": 1487428, "price": None,
     "what": "Agreed to sell its loans to another Monroe fund and then merge into Horizon Technology Finance",
     "source": "SEC filing, 8 August 2025",
     "url": "https://www.sec.gov/Archives/edgar/data/1512931/000110465925075721/tm2522963d1_8k.htm"},
    {"cik": 1370755, "announced": "2026-08-06", "kind": "sold loans", "buyer_cik": None, "price": None,
     "what": "Moved $523m of loans, 48% of its debt holdings, into a fund 95% owned by Pantheon, to lower its "
             "borrowing; it said the sale would cut its net asset value by about 10%",
     "source": "Alternative Credit Investor, 7 August 2026",
     "url": "https://alternativecreditinvestor.com/2026/08/07/blackrock-bdc-sells-523m-debt-portfolio-to-pantheon/"},
    {"cik": 1278752, "announced": "2026-10-27", "kind": "sold itself", "buyer_cik": 1287750, "price": 10.88,
     "what": "Agreed to be bought by Ares Capital for $10.88 a share in cash and stock, $2.6bn with its debt",
     "source": "Alternative Credit Investor, 27 October 2026",
     "url": "https://alternativecreditinvestor.com/2026/10/27/ares-capital-to-acquire-midcap-financial-from-apollo-for-2-6bn/"},
    {"cik": 1578348, "announced": "2026-11-11", "kind": "sold itself", "buyer_cik": 1372807, "price": None,
     "what": "Agreed to merge into BCP Investment Corp; its holders get 90% of net asset value in BCP shares, counted at "
             "BCP's net asset value rather than its lower share price",
     "source": "Company release, 11 November 2026",
     "url": "https://www.theglobeandmail.com/investing/markets/stocks/ICMB/pressreleases/8822929/"
            "investcorp-credit-management-bdc-announces-merger-agreement-with-bcic/"},
    {"cik": 1772704, "announced": "2026-11-24", "kind": "sold loans", "buyer_cik": None, "price": None,
     "what": "Its loan book, about $1.5bn, is being sold to secondary buyers at 94.75% of its stated value",
     "source": "Yahoo Finance, 24 November 2026",
     "url": "https://finance.yahoo.com/markets/stocks/articles/goldman-sachs-closing-1-5b-214735306.html"},
]
DEAL_WINDOW_DAYS = 365             # a report counts as followed by a sale when the news came within this many days
# funds that are or were listed: today's tickers and the ones merged away
LISTED_EVER_SQL = """(SELECT cik, ticker, NULL::DATE AS last_trade FROM ref.bdc_master WHERE is_public AND ticker IS NOT NULL
                      UNION ALL SELECT cik, ticker, last_trade FROM ref.former_tickers)"""
DEAL_RANK_MIN = 1e8                # a fund needs this much debt to be ranked on its share of loans below 90


def what_it_does(name: str | None) -> str | None:
    low = (name or "").lower()
    return next((text for start, text in WHAT_IT_DOES if low.startswith(start)), None)


STATUS_SQL = f"""CASE WHEN bad_share >= {TROUBLED_SHARE} THEN 'troubled'
                     WHEN mark < {SLIPPING_MARK} OR chg_2q <= {SLIPPING_CUT} THEN 'slipping'
                     WHEN chance >= {AT_RISK_CHANCE} AND mark <= {MAX_AT_RISK_MARK} THEN 'at risk'
                     ELSE 'steady' END"""


def status_of(bad_share: float, mark: float, chg_2q: float | None, chance: float | None) -> str:
    """The same sorting as STATUS_SQL, for one borrower."""
    if bad_share >= TROUBLED_SHARE:
        return "troubled"
    if mark < SLIPPING_MARK or (chg_2q is not None and chg_2q <= SLIPPING_CUT):
        return "slipping"
    if chance is not None and chance >= AT_RISK_CHANCE and mark <= MAX_AT_RISK_MARK:
        return "at risk"
    return "steady"


def _num(v) -> float | None:
    """A number, or None when it is missing (a data frame gives NaN)."""
    return None if v is None or (isinstance(v, float) and math.isnan(v)) else float(v)


def signs(row: dict) -> str:
    """The reasons a borrower is on the list, in plain words, most telling first."""
    out: list[str] = []
    if row.get("bad_share", 0) >= TROUBLED_SHARE:
        out.append(f"{row['bad_share']:.0%} of it valued below 80 cents or not paying")
    chg = _num(row.get("chg_2q"))
    if chg is not None and chg <= -0.03:
        out.append(f"cut {abs(chg) * 100:.0f} cents in six months")
    if row.get("pik_share", 0) >= 0.5:
        out.append("carries paid-in-kind interest")
    lo, hi = row.get("mark_low"), row.get("mark_high")
    if lo is not None and hi is not None and row.get("n_lenders", 1) >= 2 and hi - lo >= 0.05:
        out.append(f"lenders value it from {lo * 100:.0f} to {hi * 100:.0f} cents")
    if row.get("junior_share", 0) >= 0.5:
        out.append("junior debt")
    margin = _num(row.get("margin"))
    if margin is not None and margin >= 0.075:
        out.append(f"margin {margin * 100:.1f}%")
    if row.get("n_pressured", 0) >= 1:
        out.append(f"{int(row['n_pressured'])} holder{'s' if row['n_pressured'] > 1 else ''} near its borrowing limit".replace("holders near its", "holders near their"))
    return "; ".join(out)


def _aggregate(where: str, chance_fit: str | None = None, by_quarter: bool = True) -> str:
    """Borrower rows from the positions that pass `where`: per calendar quarter, or one row each
    when the positions are every lender's newest report. `chance_fit` keeps only that kind of fit."""
    fit = f"AND p.fit = '{chance_fit}'" if chance_fit else ""
    qtr, group = ("x.qtr", "GROUP BY 1, 2") if by_quarter else ("max(x.qtr) AS qtr", "GROUP BY 1")
    return f"""
        SELECT x.issuer_norm AS borrower_id, {qtr}, arg_max(x.issuer_name, x.cost) AS borrower, max(x.sector) AS sector,
               sum(x.cost) AS lent, sum(x.fair_value) AS value, sum(x.fair_value) / sum(x.cost) AS mark,
               count(DISTINCT x.cik) AS n_lenders, count(DISTINCT coalesce(g.manager, x.cik::VARCHAR)) AS n_managers,
               min(x.mark) AS mark_low, max(x.mark) AS mark_high,
               coalesce(sum(x.cost) FILTER (WHERE x.mark < {BAD_MARK} OR x.na_share >= 0.5), 0) / sum(x.cost) AS bad_share,
               sum(x.cost * x.pik_share) / sum(x.cost) AS pik_share,
               coalesce(sum(x.cost) FILTER (WHERE x.lien = 'junior'), 0) / sum(x.cost) AS junior_share,
               sum(x.cost * x.spread) FILTER (WHERE x.spread IS NOT NULL)
                   / nullif(sum(x.cost) FILTER (WHERE x.spread IS NOT NULL), 0) AS margin,
               sum(x.cost * (x.mark - x.mark_p1)) FILTER (WHERE x.mark_p1 IS NOT NULL)
                   / nullif(sum(x.cost) FILTER (WHERE x.mark_p1 IS NOT NULL), 0) AS chg_1q,
               sum(x.cost * (x.mark - x.mark_p2)) FILTER (WHERE x.mark_p2 IS NOT NULL)
                   / nullif(sum(x.cost) FILTER (WHERE x.mark_p2 IS NOT NULL), 0) AS chg_2q,
               sum(x.cost * p.drop_chance) FILTER (WHERE x.mark >= {BAD_MARK} AND p.drop_chance IS NOT NULL)
                   / nullif(sum(x.cost) FILTER (WHERE x.mark >= {BAD_MARK} AND p.drop_chance IS NOT NULL), 0) AS chance
        FROM signals.lv_positions x
        LEFT JOIN signals.lv_predictions p ON p.horizon = '1y' AND p.cik = x.cik AND p.issuer_norm = x.issuer_norm
             AND p.lien = x.lien AND p.period_end = x.period_end {fit}
        LEFT JOIN signals.bdc_manager g ON g.cik = x.cik
        WHERE {where}
        {group}"""


def _tranche_sql(where_now: str) -> str:
    """Term-loan lines in dollars carried near face, one row per manager and piece of debt (see build_pressure)."""
    return f"""
        SELECT q.borrower_id, q.seniority, round(q.spread * 2000) / 2000 AS margin, date_trunc('month', q.maturity) AS maturity,
               coalesce(g.manager, q.cik::VARCHAR) AS manager, q.period_end, q.principal AS par, q.fair_value AS value, q.cost,
               q.fair_value / q.principal AS price
        FROM signals.loan_clean q LEFT JOIN signals.bdc_manager g ON g.cik = q.cik
        WHERE q.is_debt AND q.data_ok AND q.seniority IS NOT NULL AND q.spread IS NOT NULL AND q.principal >= 1e6
          AND q.fair_value IS NOT NULL AND q.cost IS NOT NULL AND q.fair_value / q.principal BETWEEN 0 AND 1.05
          AND NOT regexp_matches(coalesce(q.rate_index, '') || ' ' || q.identifier, '{FOREIGN_RE}')
          AND NOT regexp_matches(q.identifier, '{OTHER_PIECE_RE}') {where_now}"""


def disagreement_test(con: duckdb.DuckDBPyConnection, horizon: int = 4) -> pd.DataFrame:
    """Every past quarter: the same piece of debt valued 5-20 cents apart by two managers (the rules of
    signals.pressure_disagreements; the widest pair in the first quarter the gap reached 5 cents), and where the
    same loan was valued `horizon` quarters later: at that date, or the last time the manager showed it on the way.
    A manager whose own lines of one loan are 15+ cents apart in a quarter is left out (not one loan)."""
    qtr = "last_day(date_trunc('quarter', period_end) + INTERVAL 2 MONTH)"
    con.execute(f"CREATE OR REPLACE TEMP TABLE dt_ln AS SELECT *, {qtr} AS qtr FROM ({_tranche_sql('')})")
    con.execute("""CREATE OR REPLACE TEMP TABLE dt_odd AS
                   SELECT borrower_id, seniority, margin, manager, qtr FROM dt_ln GROUP BY ALL HAVING max(price) - min(price) > 0.15""")
    con.execute(f"""
        CREATE OR REPLACE TEMP TABLE dt_tr AS
        SELECT borrower_id, seniority, margin, maturity, manager, period_end, qtr, sum(par) AS par, sum(value) / sum(par) AS price
        FROM dt_ln WHERE cost / par BETWEEN {NEAR_FACE[0]} AND {NEAR_FACE[1]}
          AND (borrower_id, seniority, margin, manager, qtr) NOT IN (SELECT * FROM dt_odd)
        GROUP BY ALL HAVING sum(par) >= {MIN_COMPARED}""")
    pairs = con.execute("""
        SELECT a.borrower_id, a.seniority, a.margin, a.qtr, a.manager AS lo, b.manager AS hi, a.price AS lo_p, b.price AS hi_p,
               a.par AS lo_par, b.par AS hi_par, b.price - a.price AS gap, any_value(n.borrower_name) AS borrower
        FROM dt_tr a JOIN dt_tr b ON b.borrower_id = a.borrower_id AND b.seniority = a.seniority AND b.margin = a.margin
             AND b.manager <> a.manager AND abs(date_diff('day', a.period_end, b.period_end)) <= 31
             AND (a.maturity IS NULL OR b.maturity IS NULL OR abs(date_diff('day', a.maturity, b.maturity)) <= 45)
             AND (b.price > a.price OR b.price = a.price AND b.manager > a.manager)
        LEFT JOIN (SELECT borrower_id, any_value(borrower_name) AS borrower_name FROM signals.loan_clean GROUP BY 1) n
             ON n.borrower_id = a.borrower_id
        GROUP BY ALL""").df()
    pairs = pairs[~pairs.borrower.fillna("").map(lambda t: bool(VEHICLE_RE.search(t)))]
    pairs["qtr"] = pd.to_datetime(pairs.qtr)
    same = con.execute("""SELECT borrower_id, seniority, margin, manager, qtr, sum(value) / sum(par) AS price FROM dt_ln
                          WHERE (borrower_id, seniority, margin, manager, qtr) NOT IN (SELECT * FROM dt_odd) GROUP BY ALL""").df()
    same["qtr"] = pd.to_datetime(same.qtr)
    price = same.set_index(["borrower_id", "seniority", "margin", "manager", "qtr"]).price.to_dict()
    last_q = pairs.qtr.max()

    def later(r, who: str) -> float:
        for j in range(horizon, 0, -1):
            v = price.get((r.borrower_id, r.seniority, r.margin, who, r.qtr + pd.offsets.QuarterEnd(j)))
            if v is not None:
                return v
        return np.nan

    def follow(rows: pd.DataFrame) -> pd.DataFrame:
        f = rows[rows.qtr + pd.offsets.QuarterEnd(horizon) <= last_q].copy()
        f["lo_later"] = [later(r, r.lo) for r in f.itertuples()]
        f["hi_later"] = [later(r, r.hi) for r in f.itertuples()]
        w_lo, w_hi = f.lo_par.where(f.lo_later.notna(), 0), f.hi_par.where(f.hi_later.notna(), 0)
        f["later"] = (f.lo_later.fillna(0) * w_lo + f.hi_later.fillna(0) * w_hi) / (w_lo + w_hi).replace(0, np.nan)
        return f.dropna(subset=["later"])

    key = ["borrower_id", "seniority", "margin"]
    apart = pairs[pairs.gap >= 0.05].sort_values(["qtr", "gap"], ascending=[True, False]).drop_duplicates(key)
    f = follow(apart)
    f = f[f.gap < 0.20]                 # wider gaps are mostly different pieces of debt
    third = f.gap / 3
    f["call"] = np.select([f.later <= f.lo_p + third, f.later >= f.hi_p - third], ["lower", "higher"], "between")
    widest = pairs.groupby(key + ["qtr"]).gap.transform("max")
    agreed = follow(pairs[widest < 0.02].sort_values("qtr").drop_duplicates(key))
    agreed_cut = float(((agreed.hi_later - agreed.hi_p) <= -0.10).mean()) if len(agreed) else np.nan

    def row(order: int, label: str, g: pd.DataFrame) -> tuple:
        hi_move = g.hi_later - g.hi_p
        return (order, label, len(g), g.borrower_id.nunique(), g.lo_p.mean(), g.hi_p.mean(), g.later.mean(), (g.call == "lower").mean(),
                (g.call == "between").mean(), (g.call == "higher").mean(), (g.later < g.lo_p - 0.02).mean(), hi_move.mean(),
                (g.lo_later - g.lo_p).mean(), (hi_move <= -0.10).mean(), len(agreed), agreed_cut)

    rows = [row(0, "All, 5-20 cents apart", f), row(1, "5-10 cents apart", f[f.gap < 0.10]), row(2, "10-20 cents apart", f[f.gap >= 0.10])]
    for i, (y, g) in enumerate(f.groupby(f.qtr.dt.year)):
        if len(g) >= 10:
            rows.append(row(10 + i, f"First seen in {y}", g))
    return pd.DataFrame(rows, columns=["row_order", "cases", "n", "borrowers", "lower", "higher", "later", "lower_right", "between", "higher_right",
                                       "ended_below_lower", "higher_moved", "lower_moved", "higher_cut_10", "agreed_n", "agreed_cut_10"])


def build_deals(con: duckdb.DuckDBPyConnection) -> list[tuple]:
    """The lenders that sold (DEALS) against what their last report before the news showed, and every report of a
    listed fund sorted by room under the borrowing limit with whether a sale followed within a year."""
    con.execute("""CREATE OR REPLACE TEMP TABLE deal_frame (cik BIGINT, announced DATE, kind VARCHAR, buyer_cik BIGINT,
                                                            price DOUBLE, what VARCHAR, source VARCHAR, url VARCHAR)""")
    con.executemany("INSERT INTO deal_frame VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    [(d["cik"], d["announced"], d["kind"], d["buyer_cik"], d["price"], d["what"], d["source"], d["url"]) for d in DEALS])
    con.execute(f"""
        CREATE OR REPLACE TABLE signals.pressure_deals AS
        WITH rep AS (        -- the day each report became public
            SELECT cik, period AS period_end, min(filed) AS filed FROM core.filings
            WHERE form IN ('10-Q', '10-K', '10-KT') GROUP BY 1, 2
        ),
        q AS (SELECT b.cik, b.period_end, r.filed, b.pct_debt_below_90, b.debt_cost_marked, b.debt_cost_below_90
              FROM signals.bdc_quarter b JOIN rep r USING (cik, period_end) WHERE b.data_ok),
        ranked AS (
            SELECT cik, period_end, rank() OVER (PARTITION BY period_end ORDER BY pct_debt_below_90 DESC) AS rank_below_90,
                   count(*) OVER (PARTITION BY period_end) AS n_funds
            FROM signals.bdc_quarter WHERE data_ok AND debt_cost >= {DEAL_RANK_MIN} AND pct_debt_below_90 IS NOT NULL
        ),
        px AS (SELECT ticker, date, close, row_number() OVER (PARTITION BY ticker ORDER BY date) AS rn FROM market.prices),
        mv AS (      -- the stock either side of the news: the last close before it, and the close of the second day
            SELECT x.cik, l.ticker, arg_max(p.close, p.date) FILTER (WHERE p.date < x.announced) AS price_before,
                   min(p.rn) FILTER (WHERE p.date >= x.announced) AS rn0
            FROM deal_frame x JOIN {LISTED_EVER_SQL} l USING (cik) JOIN px p ON p.ticker = l.ticker GROUP BY 1, 2
        ),
        d AS (
            SELECT x.*,
                   (SELECT max(q.period_end) FROM q WHERE q.cik = x.cik AND q.filed < x.announced) AS as_of,
                   (SELECT max(q.period_end) FROM q WHERE q.cik = x.cik AND q.period_end < x.announced) AS before,
                   (SELECT min(q.period_end) FROM q WHERE q.cik = x.cik AND q.period_end > x.announced) AS after
            FROM deal_frame x
        )
        SELECT d.cik, m.name AS lender, l.ticker, l.cik IS NOT NULL AS traded, d.announced, d.kind, d.what,
               d.source, d.url, bm.ticker AS buyer, d.price, d.price / f.nav_per_share AS price_to_nav,
               d.as_of, q.filed AS as_of_filed, s.coverage, s.distance_pts AS room_pts, coalesce(s.near_limit, FALSE) AS near_limit,
               coalesce(s.flagged, FALSE) AS flagged,
               -- reports in a row, up to that one, with little room under the limit
               (SELECT count(*) FROM signals.forced_seller z WHERE z.cik = d.cik AND z.period_end <= d.as_of AND z.near_limit
                  AND z.period_end > coalesce((SELECT max(w.period_end) FROM signals.forced_seller w WHERE w.cik = d.cik
                                               AND w.period_end <= d.as_of AND NOT coalesce(w.near_limit, FALSE)), DATE '1900-01-01')
               ) AS reports_near,
               q.pct_debt_below_90 AS below_90, y.pct_debt_below_90 AS below_90_year_before, r.rank_below_90, r.n_funds,
               -- the book either side of the news: what was sold, and what stayed
               CASE WHEN d.after IS NOT NULL THEN qb.debt_cost_marked END AS book_before,
               CASE WHEN d.after IS NOT NULL THEN qb.debt_cost_below_90 END AS below_90_before,
               qa.debt_cost_marked AS book_after, qa.debt_cost_below_90 AS below_90_after,
               -- what a short in the stock lost on the news: two trading days, so an evening announcement is caught
               mv.price_before, pa.close AS price_after, pa.close / mv.price_before - 1 AS price_move
        FROM d LEFT JOIN ref.bdc_master m USING (cik) LEFT JOIN {LISTED_EVER_SQL} l ON l.cik = d.cik
        LEFT JOIN ref.bdc_master bm ON bm.cik = d.buyer_cik
        LEFT JOIN q ON q.cik = d.cik AND q.period_end = d.as_of
        LEFT JOIN signals.bdc_quarter y ON y.cik = d.cik AND y.period_end = last_day(d.as_of - INTERVAL 1 YEAR) AND y.data_ok
        LEFT JOIN ranked r ON r.cik = d.cik AND r.period_end = d.as_of
        LEFT JOIN signals.forced_seller s ON s.cik = d.cik AND s.period_end = d.as_of
        LEFT JOIN signals.bdc_fundamentals f ON f.cik = d.cik AND f.period_end = d.as_of
        LEFT JOIN q qb ON qb.cik = d.cik AND qb.period_end = d.before
        LEFT JOIN q qa ON qa.cik = d.cik AND qa.period_end = d.after
        LEFT JOIN mv ON mv.cik = d.cik LEFT JOIN px pa ON pa.ticker = mv.ticker AND pa.rn = mv.rn0 + 1
        ORDER BY d.announced""")
    con.execute(f"""
        CREATE OR REPLACE TABLE signals.pressure_deal_test AS
        WITH rep AS (SELECT cik, period AS period_end, min(filed) AS filed FROM core.filings
                     WHERE form IN ('10-Q', '10-K', '10-KT') GROUP BY 1, 2),
        r AS (       -- every report of a fund that was listed when the report came out
            SELECT s.cik, l.ticker, s.period_end, rep.filed, coalesce(s.near_limit, FALSE) AS near,
                   (SELECT min(d.announced) FROM signals.pressure_deals d WHERE d.cik = s.cik AND d.announced > rep.filed) AS sold_on,
                   EXISTS (SELECT 1 FROM signals.pressure_deals d WHERE d.cik = s.cik AND d.as_of = s.period_end) AS last_before
            FROM signals.forced_seller s JOIN {LISTED_EVER_SQL} l USING (cik) JOIN rep USING (cik, period_end)
            WHERE l.last_trade IS NULL OR rep.filed < l.last_trade
        ),
        x AS (SELECT *, coalesce(sold_on <= filed + INTERVAL {DEAL_WINDOW_DAYS} DAY, FALSE) AS followed FROM r)
        SELECT CASE WHEN near THEN 0 ELSE 1 END AS row_order,
               CASE WHEN near THEN 'Close to the borrowing limit' ELSE 'More room' END AS funds_group,
               count(*) AS reports, count(DISTINCT cik) AS funds, min(period_end) AS first_report, max(period_end) AS last_report,
               count(*) FILTER (WHERE followed) AS followed, avg(followed::INT) AS rate,
               count(*) FILTER (WHERE last_before) AS sellers,
               string_agg(ticker, ', ' ORDER BY filed) FILTER (WHERE last_before) AS seller_names
        FROM x GROUP BY 1, 2 ORDER BY 1""")
    return con.execute("SELECT funds_group, reports, funds, followed, round(rate, 4), sellers, seller_names "
                       "FROM signals.pressure_deal_test ORDER BY row_order").fetchall()


def build_pressure(con: duckdb.DuckDBPyConnection, log=print) -> str:
    newest = con.execute("SELECT max(period_end) FROM signals.lv_positions").fetchone()[0]
    con.execute(f"""
        CREATE OR REPLACE TEMP TABLE pr_now AS      -- each lender's newest report, if recent
        SELECT cik, max(period_end) AS period_end FROM signals.lv_positions GROUP BY 1
        HAVING max(period_end) >= DATE '{newest}' - INTERVAL {RECENT_DAYS} DAY""")
    con.execute("""
        CREATE OR REPLACE TEMP TABLE pr_pressed AS  -- lenders with little room under the leverage limit
        SELECT cik, arg_max(flagged OR near_limit, period_end) AS pressed, arg_max(distance_pts, period_end) AS room_pts
        FROM signals.forced_seller GROUP BY 1""")
    # ---- holders today
    con.execute("""
        CREATE OR REPLACE TABLE signals.pressure_holders AS
        WITH h AS (
            SELECT x.issuer_norm AS borrower_id, x.cik, any_value(x.period_end) AS period_end,
                   sum(x.cost) AS lent, sum(x.fair_value) AS value, sum(x.fair_value) / sum(x.cost) AS mark,
                   sum(x.cost * (x.mark - x.mark_p1)) FILTER (WHERE x.mark_p1 IS NOT NULL)
                       / nullif(sum(x.cost) FILTER (WHERE x.mark_p1 IS NOT NULL), 0) AS chg_1q,
                   sum(x.cost * (x.mark - x.mark_p2)) FILTER (WHERE x.mark_p2 IS NOT NULL)
                       / nullif(sum(x.cost) FILTER (WHERE x.mark_p2 IS NOT NULL), 0) AS chg_2q,
                   sum(x.cost * x.pik_share) / sum(x.cost) AS pik_share, sum(x.cost * x.na_share) / sum(x.cost) AS not_paying_share,
                   CASE WHEN sum(x.cost) FILTER (WHERE x.lien = 'first') >= 0.5 * sum(x.cost) THEN 'first lien'
                        WHEN sum(x.cost) FILTER (WHERE x.lien = 'junior') >= 0.5 * sum(x.cost) THEN 'junior' ELSE 'other' END AS seniority,
                   sum(x.cost * p.drop_chance) FILTER (WHERE p.drop_chance IS NOT NULL)
                       / nullif(sum(x.cost) FILTER (WHERE p.drop_chance IS NOT NULL), 0) AS chance
            FROM signals.lv_positions x JOIN pr_now n USING (cik, period_end)
            LEFT JOIN signals.lv_predictions p ON p.horizon = '1y' AND p.cik = x.cik AND p.issuer_norm = x.issuer_norm
                 AND p.lien = x.lien AND p.period_end = x.period_end
            GROUP BY 1, 2
        ),
        o AS (SELECT borrower_id, sum(lent) AS lent_all, sum(value) AS value_all FROM h GROUP BY 1)
        SELECT h.borrower_id, h.cik, m.name AS lender, m.ticker, coalesce(m.is_public, FALSE) AS traded,
               coalesce(g.manager, h.cik::VARCHAR) AS manager, h.period_end, h.lent, h.value, h.mark, h.chg_1q, h.chg_2q,
               h.pik_share, h.not_paying_share, h.seniority, h.chance,
               h.mark - (o.value_all - h.value) / nullif(o.lent_all - h.lent, 0) AS gap_to_others,
               coalesce(pp.pressed, FALSE) AS under_pressure, pp.room_pts
        FROM h JOIN o USING (borrower_id) LEFT JOIN ref.bdc_master m USING (cik)
        LEFT JOIN signals.bdc_manager g USING (cik) LEFT JOIN pr_pressed pp USING (cik)""")
    # ---- borrowers today
    b = con.execute(f"""
        WITH agg AS ({_aggregate("(x.cik, x.period_end) IN (SELECT cik, period_end FROM pr_now)", by_quarter=False)}),
        hp AS (SELECT borrower_id, count(*) FILTER (WHERE under_pressure) AS n_pressured,
                      string_agg(DISTINCT ticker, ', ' ORDER BY ticker) FILTER (WHERE traded) AS traded_holders,
                      string_agg(DISTINCT coalesce(ticker, lender), ', ') FILTER (WHERE under_pressure) AS pressured_holders
               FROM signals.pressure_holders GROUP BY 1)
        SELECT a.*, {STATUS_SQL} AS status, hp.n_pressured, hp.traded_holders, hp.pressured_holders
        FROM agg a LEFT JOIN hp USING (borrower_id)""").df()
    b["is_vehicle"] = b["borrower"].fillna("").map(lambda s: bool(VEHICLE_RE.search(s)))
    b.loc[b["is_vehicle"], "status"] = "vehicle"
    b["signs"] = [signs(r) for r in b.to_dict("records")]
    b["what_it_does"] = b["borrower"].map(what_it_does)
    con.register("pb_frame", b)
    con.execute("CREATE OR REPLACE TABLE signals.pressure_borrowers AS SELECT * FROM pb_frame")
    con.unregister("pb_frame")
    con.execute("""
        CREATE OR REPLACE TABLE signals.pressure_lenders AS
        SELECT h.cik, any_value(h.lender) AS lender, any_value(h.ticker) AS ticker, any_value(h.traded) AS traded,
               any_value(h.manager) AS manager, any_value(h.period_end) AS period_end, any_value(h.under_pressure) AS under_pressure,
               sum(h.lent) AS lent, count(*) AS borrowers,
               coalesce(sum(h.lent) FILTER (WHERE b.status = 'troubled'), 0) AS lent_troubled,
               coalesce(sum(h.lent) FILTER (WHERE b.status = 'slipping'), 0) AS lent_slipping,
               coalesce(sum(h.lent) FILTER (WHERE b.status = 'at risk'), 0) AS lent_at_risk,
               coalesce(sum(h.lent) FILTER (WHERE b.status IN ('troubled', 'slipping', 'at risk')), 0) / sum(h.lent) AS share_under_pressure,
               -- where the lender sits against the others on loans they share that are under pressure
               sum(h.lent * h.gap_to_others) FILTER (WHERE b.status IN ('troubled', 'slipping') AND h.gap_to_others IS NOT NULL)
                   / nullif(sum(h.lent) FILTER (WHERE b.status IN ('troubled', 'slipping') AND h.gap_to_others IS NOT NULL), 0) AS gap_on_pressured
        FROM signals.pressure_holders h JOIN signals.pressure_borrowers b USING (borrower_id)
        WHERE b.status <> 'vehicle' GROUP BY 1""")
    # ---- where managers disagree. Only the same piece of debt is compared: same borrower, seniority and margin,
    #      maturities that do not contradict each other, reports of the same date. The measure is value per dollar
    #      of face amount (value / cost flatters a lender who bought the loan cheaply), on lines carried near face
    #      (a part-drawn line or a second-hand purchase is left out), in dollars (face in euros beside a dollar value),
    #      term loans only
    con.execute(f"""
        CREATE OR REPLACE TEMP TABLE pr_tranche AS
        SELECT q.borrower_id, q.seniority, round(q.spread * 2000) / 2000 AS margin, date_trunc('month', q.maturity) AS maturity,
               coalesce(g.manager, q.cik::VARCHAR) AS manager, q.period_end,
               sum(q.principal) AS par, sum(q.fair_value) AS value, sum(q.fair_value) / sum(q.principal) AS price,
               coalesce(string_agg(DISTINCT bm.ticker, '/') FILTER (WHERE bm.is_public), '') AS tickers
        FROM signals.loan_clean q JOIN pr_now n USING (cik, period_end)
        LEFT JOIN signals.bdc_manager g ON g.cik = q.cik LEFT JOIN ref.bdc_master bm ON bm.cik = q.cik
        WHERE q.is_debt AND q.data_ok AND q.seniority IS NOT NULL AND q.spread IS NOT NULL AND q.principal >= 1e6
          AND q.cost / q.principal BETWEEN {NEAR_FACE[0]} AND {NEAR_FACE[1]} AND q.fair_value / q.principal BETWEEN 0 AND 1.05
          AND NOT regexp_matches(coalesce(q.rate_index, '') || ' ' || q.identifier, '{FOREIGN_RE}')
          AND NOT regexp_matches(q.identifier, '{OTHER_PIECE_RE}')
        GROUP BY 1, 2, 3, 4, 5, 6 HAVING sum(q.principal) >= {MIN_COMPARED}""")
    con.execute("""
        CREATE OR REPLACE TEMP TABLE pr_pairs AS     -- every two managers in the same piece, once
        SELECT a.borrower_id, a.seniority, a.margin, coalesce(a.maturity, b.maturity) AS maturity,
               a.manager AS low_manager, a.tickers AS low_tickers, a.par AS low_par, a.price AS low,
               b.manager AS high_manager, b.tickers AS high_tickers, b.par AS high_par, b.price AS high, b.price - a.price AS gap
        FROM pr_tranche a JOIN pr_tranche b ON b.borrower_id = a.borrower_id AND b.seniority = a.seniority AND b.margin = a.margin
             AND b.manager <> a.manager AND abs(date_diff('day', a.period_end, b.period_end)) <= 31
             AND (a.maturity IS NULL OR b.maturity IS NULL OR abs(date_diff('day', a.maturity, b.maturity)) <= 45)
             AND (b.price > a.price OR b.price = a.price AND b.manager > a.manager)""")
    con.execute("""
        CREATE OR REPLACE TABLE signals.pressure_disagreements AS
        WITH w AS (SELECT *, row_number() OVER (PARTITION BY borrower_id, seniority, margin
                                                ORDER BY gap DESC, least(low_par, high_par) DESC) AS rn FROM pr_pairs),
        k AS (SELECT borrower_id, seniority, margin, count(DISTINCT manager) AS n_managers, sum(par) AS par,
                     sum(value) / sum(par) AS price FROM pr_tranche GROUP BY 1, 2, 3)
        SELECT w.borrower_id, b.borrower, b.sector, b.status, w.seniority, w.margin, w.maturity, k.n_managers, k.par, k.price,
               w.low, w.low_manager, nullif(w.low_tickers, '') AS low_tickers, w.low_par,
               w.high, w.high_manager, nullif(w.high_tickers, '') AS high_tickers, w.high_par,
               w.gap, w.gap * w.high_par AS high_writedown      -- what the higher manager would take off at the lower price
        FROM w JOIN k USING (borrower_id, seniority, margin) JOIN signals.pressure_borrowers b USING (borrower_id)
        WHERE w.rn = 1 AND b.status <> 'vehicle'""")
    con.execute("""
        CREATE OR REPLACE TABLE signals.pressure_disagreement_managers AS
        WITH s AS (
            SELECT high_manager AS manager, low_manager AS other, borrower_id, gap AS diff, least(low_par, high_par) AS w FROM pr_pairs
            UNION ALL
            SELECT low_manager, high_manager, borrower_id, -gap, least(low_par, high_par) FROM pr_pairs
        )
        SELECT manager, count(*) AS comparisons, count(DISTINCT borrower_id) AS borrowers, count(DISTINCT other) AS other_managers,
               sum(w * diff) / sum(w) AS avg_gap, avg((diff >= 0.05)::INT) AS higher_share, avg((diff <= -0.05)::INT) AS lower_share
        FROM s GROUP BY 1""")
    # ---- past disagreements: where the same loan was valued a year later
    test = disagreement_test(con)
    con.register("dt_frame", test)
    con.execute("CREATE OR REPLACE TABLE signals.pressure_disagreement_test AS SELECT * FROM dt_frame")
    con.unregister("dt_frame")
    # ---- the same sorting on past quarters, and the year that followed. Only chances from a fit that had not seen
    #      the outcome are used; a past quarter with none has nobody "at risk"
    con.execute(f"""
        CREATE OR REPLACE TEMP TABLE pr_panel AS
        SELECT *, {STATUS_SQL} AS status FROM ({_aggregate("TRUE", "walk-forward")})""")
    con.execute(f"""
        CREATE OR REPLACE TABLE signals.pressure_history AS
        WITH tested AS (SELECT DISTINCT qtr FROM signals.lv_predictions WHERE horizon = '1y' AND fit = 'walk-forward'),
        f AS (
            SELECT a.borrower_id, a.qtr, a.status, a.lent, a.mark,
                   bool_or(b.bad_share >= {TROUBLED_SHARE}) AS troubled_later,
                   arg_max(b.mark, b.qtr) AS mark_last, max(b.qtr) AS last_seen
            FROM pr_panel a JOIN tested t USING (qtr)
            LEFT JOIN pr_panel b ON b.borrower_id = a.borrower_id AND b.qtr > a.qtr AND b.qtr <= a.qtr + INTERVAL 370 DAY
            WHERE a.qtr + INTERVAL 360 DAY <= (SELECT max(qtr) FROM pr_panel)
              AND NOT regexp_matches(coalesce(a.borrower, ''), '(?i)senior loan (program|fund)|direct lending program|clo |joint venture')
            GROUP BY 1, 2, 3, 4, 5
        )
        SELECT qtr, status, count(*) AS borrowers, sum(lent) AS lent,
               avg(coalesce(troubled_later, FALSE)::INT) AS troubled_within_a_year,
               avg((last_seen IS NULL OR last_seen < qtr + INTERVAL 300 DAY)::INT) AS left_within_a_year,
               sum(lent * (coalesce(mark_last, mark) - mark)) / sum(lent) AS value_change
        FROM f GROUP BY 1, 2""")
    n = con.execute("SELECT status, count(*), round(sum(lent) / 1e9, 1) FROM signals.pressure_borrowers GROUP BY 1 ORDER BY 3 DESC").fetchall()
    h = con.execute("""SELECT status, sum(borrowers), sum(borrowers * troubled_within_a_year) / sum(borrowers)
                       FROM signals.pressure_history GROUP BY 1 ORDER BY 3 DESC""").fetchall()
    log(f"  reports of listed funds and the sales that followed: {build_deals(con)}")
    log(f"  today: {[(s, int(c), float(bn)) for s, c, bn in n]}")
    log(f"  past lists, troubled within a year: {[(s, int(c), round(float(r), 3)) for s, c, r in h]}")
    return (f"loans under pressure ({newest}): " + ", ".join(f"{int(c):,} {s}" for s, c, _ in n if s not in ('steady', 'vehicle'))
            + f"; {con.execute('SELECT count(*) FROM signals.pressure_holders').fetchone()[0]:,} lender-borrower rows")
