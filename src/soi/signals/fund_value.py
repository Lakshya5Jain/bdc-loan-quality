"""Adjusted value per share, and whether it says anything about the stock.

Adjusted NAV per share = reported NAV per share x (1 + expected change of the loan book in
dollars / net assets). The expected change is the loan estimate's public-day variant
(signals.lv_public_funds, soi.signals.loan_value): nothing in it was unknown on the BDC's filing
day. What the estimate does not score (equity, fund interests, loans under $1m) stays at the
reported value. Net assets carry the leverage: a cent off the loans is two cents or more off the
value per share.

Two tests, both on later quarters only.

1. Value per share. Does the expected write-down rank the change in reported NAV per share over
   the estimate's horizon? (signals.fv_nav_check)

2. Stock. Laid out like the event backtest: enter at the first close after the filing, leave at
   the first close after the next one, return in excess of the other names, each input ranked
   against the other names' latest filing as of the entry day, long the best fifth and short the
   worst, costs as in the strategy lab. Inputs:
     p_nav             price / reported NAV per share, cheap is long (the yardstick)
     p_adj_nav         price / adjusted NAV per share, cheap is long
     writedown         expected change of the book / net assets, the smallest write-down is long
     writedown_mark    the same from the mark bucket alone (the marks without the model)
     health            the default strategy's score
     health_writedown  health with the expected write-down as a fifth input
   Every input is run on the same rows: the filings for which the estimate exists ("sample" is
   the estimate's horizon; the one-year estimate starts a quarter later than the six-month one).

Tables, all new (nothing here feeds the default strategy):
  signals.fv_funds      per horizon, BDC and period: dollars scored, expected change, adjusted
                        NAV per share, NAV per share one horizon later
  signals.fv_nav_check  per horizon and quarter, traded BDCs: rank correlation and thirds of the
                        expected write-down against the later change in NAV per share
  signals.fv_universe   signals.bt_event_universe with the estimate's columns and percentiles
                        (price against value is ranked with every name priced on the entry day)
  signals.fv_periods    per sample, input, liquidity floor and quarter: long, short, spread, costs
  signals.fv_summary    the same pooled over the quarters
"""
from __future__ import annotations

from collections.abc import Callable

import duckdb

from soi.signals.backtest import LISTED_SQL, MIN_NAMES, _health, _spearman, _tstat
from soi.signals.loan_value import HORIZONS
from soi.signals.strategy_lab import run_variant

MIN_POSITIONS = 10                      # scored positions a BDC-period needs for an adjusted value
FLOORS = (100_000, 2_000_000)           # median daily dollar volume a name needs to be traded

RowScore = Callable[[dict], float | None]


def _flip(v: float | None) -> float | None:
    return None if v is None else 1.0 - v


def _health_with(row: dict, extra: float | None) -> float | None:
    """The four health inputs and one more percentile (higher = better), averaged."""
    vals = [extra] if extra is not None else []
    for s in ("pct_debt_below_90", "pct_debt_below_95", "debt_mark", "nav_chg_4q"):
        v = row.get(f"{s}_pct")
        if v is not None:
            vals.append(v if s in ("debt_mark", "nav_chg_4q") else 1.0 - v)
    return sum(vals) / len(vals) if len(vals) >= 2 else None


def inputs(horizon: str) -> dict[str, RowScore]:
    """Input name -> score of a filing-day row, higher = long."""
    h = horizon
    return {
        "p_nav": lambda r: _flip(r.get(f"p_nav_{h}_day_pct")),
        "p_adj_nav": lambda r: _flip(r.get(f"p_adj_nav_{h}_day_pct")),
        "writedown": lambda r: r.get(f"writedown_{h}_pct"),
        "writedown_mark": lambda r: r.get(f"writedown_mark_{h}_pct"),
        "health": _health,
        "health_writedown": lambda r: _health_with(r, r.get(f"writedown_{h}_pct")),
    }


def thirds(pred: list[float], actual: list[float]) -> tuple[float, float] | None:
    """Average outcome of the third predicted worst and of the third predicted best."""
    if len(pred) < 9:
        return None
    order = sorted(range(len(pred)), key=lambda i: pred[i])
    k = len(pred) // 3
    return (sum(actual[i] for i in order[:k]) / k, sum(actual[i] for i in order[-k:]) / k)


def _build_funds(con: duckdb.DuckDBPyConnection) -> None:
    windows = ", ".join(f"('{h}', {lo}, {hi}, {mid})" for h, (lo, hi, mid) in HORIZONS.items())
    con.execute(
        f"""
        CREATE OR REPLACE TABLE signals.fv_funds AS
        WITH w AS (SELECT * FROM (VALUES {windows}) t(horizon, lo, hi, mid)),
        base AS (
            SELECT f.horizon, f.cik, f.period_end::DATE AS period_end, f.qtr::DATE AS qtr, f.n_positions,
                   f.cost AS scored_cost,
                   f.fair_value AS scored_fair_value, f.drop_chance, f.exp_change_dollars,
                   f.exp_change_dollars_bucket, coalesce(n.net_assets, b.net_assets) AS net_assets, n.nav_per_share
            FROM signals.lv_public_funds f
            JOIN market.nav n ON n.cik = f.cik AND n.period_end = f.period_end
            LEFT JOIN signals.bdc_fundamentals b ON b.cik = f.cik AND b.period_end = f.period_end
            WHERE f.n_positions >= {MIN_POSITIONS}
        )
        SELECT b.*, b.scored_cost / b.net_assets AS loans_to_net_assets,
               b.exp_change_dollars / b.net_assets AS writedown,
               b.exp_change_dollars_bucket / b.net_assets AS writedown_mark,
               b.nav_per_share * (1 + b.exp_change_dollars / b.net_assets) AS adj_nav_per_share,
               (SELECT arg_min(x.nav_per_share, abs(date_diff('day', b.period_end, x.period_end) - w.mid))
                FROM market.nav x
                WHERE x.cik = b.cik AND x.nav_per_share > 0
                  AND x.period_end BETWEEN b.period_end + to_days(w.lo) AND b.period_end + to_days(w.hi)
               ) / b.nav_per_share - 1 AS nav_chg_fwd
        FROM base b JOIN w USING (horizon)
        -- a fund still drawing its capital shows loans many times its net assets (Fortress Private Lending,
        -- June 2025: $311m of loans on $1m): no adjusted value can be read off that
        WHERE b.net_assets > 0 AND b.nav_per_share > 0 AND b.scored_cost <= 10 * b.net_assets
        """
    )


def _nav_check(con: duckdb.DuckDBPyConnection) -> list[tuple]:
    rows = con.execute(
        f"""
        SELECT f.horizon, f.qtr, f.writedown, f.writedown_mark, f.nav_chg_fwd
        FROM signals.fv_funds f JOIN (SELECT DISTINCT cik FROM {LISTED_SQL}) m USING (cik)
        WHERE f.nav_chg_fwd IS NOT NULL AND abs(f.nav_chg_fwd) < 0.9
        ORDER BY 1, 2
        """
    ).fetchall()
    groups: dict[tuple, list[tuple]] = {}
    for h, q, wd, wm, fwd in rows:
        groups.setdefault((h, q), []).append((wd, wm, fwd))
    out: list[tuple] = []
    for (h, q), g in sorted(groups.items()):
        if len(g) < MIN_NAMES:
            continue
        fwd = [x[2] for x in g]
        t_model, t_mark = thirds([x[0] for x in g], fwd), thirds([x[1] for x in g], fwd)
        out.append((h, q, len(g), _spearman([x[0] for x in g], fwd), t_model[0], t_model[1],
                    _spearman([x[1] for x in g], fwd), t_mark[0], t_mark[1]))
    con.execute(
        """
        CREATE OR REPLACE TABLE signals.fv_nav_check (
            horizon VARCHAR, qtr DATE, n INTEGER, rank_corr DOUBLE, worst_third_nav_chg DOUBLE,
            best_third_nav_chg DOUBLE, rank_corr_mark DOUBLE, worst_third_nav_chg_mark DOUBLE,
            best_third_nav_chg_mark DOUBLE
        )
        """
    )
    con.executemany("INSERT INTO signals.fv_nav_check VALUES (?,?,?,?,?,?,?,?,?)", out)
    return out


def _build_universe(con: duckdb.DuckDBPyConnection) -> None:
    cols = ", ".join(
        f"h_{h}.writedown AS writedown_{h}, h_{h}.writedown_mark AS writedown_mark_{h}, "
        f"u.p_nav / (1 + h_{h}.writedown) AS p_adj_nav_{h}" for h in HORIZONS)
    joins = " ".join(
        f"LEFT JOIN signals.fv_funds h_{h} ON h_{h}.horizon = '{h}' AND h_{h}.cik = u.cik "
        f"AND h_{h}.period_end = u.period_end" for h in HORIZONS)
    con.execute(
        f"CREATE OR REPLACE TABLE signals.fv_universe AS SELECT u.*, {cols} FROM signals.bt_event_universe u {joins}")
    # the write-down: percentile against every other name's latest filing as of the entry date,
    # as in the event backtest
    for s in [f"{c}_{h}" for h in HORIZONS for c in ("writedown", "writedown_mark")]:
        con.execute(
            f"""
            ALTER TABLE signals.fv_universe ADD COLUMN IF NOT EXISTS {s}_pct DOUBLE;
            UPDATE signals.fv_universe u SET {s}_pct = (
                SELECT avg((o.{s} < u.{s})::INT) + 0.5 * avg((o.{s} = u.{s})::INT)
                FROM (
                    SELECT v.cik, arg_max(v.{s}, v.period_end) AS {s}
                    FROM signals.fv_universe v
                    WHERE v.cik <> u.cik AND v.filed <= u.entry_date AND v.{s} IS NOT NULL
                      AND v.period_end >= u.period_end - INTERVAL 200 DAY
                    GROUP BY v.cik
                ) o
            ) WHERE u.{s} IS NOT NULL
            """
        )
    # price against value is a price comparison: every other name is priced on the same day (the
    # entry date) against the NAV of its latest filing out by then, not at its own older entry
    # price. Plain and adjusted are ranked among the same names: those with an estimate.
    pct = ", ".join(
        f"""avg((o_p_nav < p_nav)::INT) FILTER (WHERE o_wd_{h} IS NOT NULL)
              + 0.5 * avg((o_p_nav = p_nav)::INT) FILTER (WHERE o_wd_{h} IS NOT NULL) AS p_nav_{h},
            avg((o_p_nav / (1 + o_wd_{h}) < p_nav / (1 + wd_{h}))::INT)
              + 0.5 * avg((o_p_nav / (1 + o_wd_{h}) = p_nav / (1 + wd_{h}))::INT) AS p_adj_nav_{h}"""
        for h in HORIZONS)
    con.execute(
        f"""
        CREATE OR REPLACE TEMP TABLE fv_day AS
        WITH pairs AS (
            SELECT u.cik, u.period_end, u.entry_date, u.p_nav,
                   {", ".join(f"u.writedown_{h} AS wd_{h}, v.writedown_{h} AS o_wd_{h}" for h in HORIZONS)},
                   v.ticker AS o_ticker, v.close_entry / v.p_nav AS o_nav
            FROM signals.fv_universe u
            JOIN signals.fv_universe v ON v.cik <> u.cik AND v.filed <= u.entry_date AND v.p_nav > 0
                 AND v.period_end >= u.period_end - INTERVAL 200 DAY
            WHERE u.p_nav > 0
            QUALIFY row_number() OVER (PARTITION BY u.cik, u.period_end, v.cik ORDER BY v.period_end DESC) = 1
        )
        SELECT p.cik, p.period_end, count(*) AS n_others, {pct}
        FROM (SELECT pr.*, px.close / pr.o_nav AS o_p_nav
              FROM pairs pr JOIN market.prices px ON px.ticker = pr.o_ticker AND px.date = pr.entry_date) p
        GROUP BY 1, 2
        """
    )
    for s in [f"{c}_{h}" for h in HORIZONS for c in ("p_nav", "p_adj_nav")]:
        con.execute(
            f"""
            ALTER TABLE signals.fv_universe ADD COLUMN IF NOT EXISTS {s}_day_pct DOUBLE;
            UPDATE signals.fv_universe u SET {s}_day_pct = d.{s}
            FROM fv_day d WHERE d.cik = u.cik AND d.period_end = u.period_end
            """
        )


def stock_test(rows: list[dict]) -> tuple[list[tuple], list[tuple]]:
    """Per sample, input, floor and quarter: the long/short of fifths, and the pooled summary."""
    periods: list[tuple] = []
    summary: list[tuple] = []
    for h in HORIZONS:
        sample = [r for r in rows
                  if r.get(f"writedown_{h}_pct") is not None and r.get(f"p_adj_nav_{h}_day_pct") is not None]
        by_q: dict = {}
        for r in sample:
            by_q.setdefault(r["qtr"], []).append(r)
        fns = inputs(h)
        for name, fn in fns.items():
            scorer = lambda rs, fn=fn: {r["cik"]: fn(r) for r in rs}
            # how the input ranks the quarter's names, and how much of it is plain price / NAV
            ics, with_pnav = [], []
            for _q, rs in sorted(by_q.items()):
                if len(rs) < MIN_NAMES:
                    continue
                sc = [fn(r) for r in rs]
                ic = _spearman(sc, [r["excess_ret"] for r in rs])
                if ic is not None:
                    ics.append(ic)
                c = _spearman(sc, [fns["p_nav"](r) for r in rs])
                if c is not None:
                    with_pnav.append(c)
            for floor in FLOORS:
                per = run_variant(name, by_q, scorer, floor, False)
                periods += [(h, floor, *p) for p in per]
                if not per:
                    continue
                gross, net = [p[6] for p in per], [p[9] for p in per]
                summary.append((
                    h, name, floor, len(per), sum(1 for g in gross if g > 0), sum(gross) / len(gross),
                    _tstat(gross), min(gross), sum(net) / len(net), sum(1 for x in net if x > 0),
                    sum(p[4] for p in per) / len(per), sum(p[5] for p in per) / len(per),
                    sum(ics) / len(ics) if ics else None, sum(1 for x in ics if x > 0),
                    sum(with_pnav) / len(with_pnav) if with_pnav else None, min(p[1] for p in per), max(p[1] for p in per)))
    return periods, summary


def build_fund_value(con: duckdb.DuckDBPyConnection, log=print) -> str:
    _build_funds(con)
    nav = _nav_check(con)
    _build_universe(con)
    rows = con.execute("SELECT * FROM signals.fv_universe ORDER BY qtr, ticker").pl().to_dicts()
    periods, summary = stock_test(rows)
    con.execute(
        """
        CREATE OR REPLACE TABLE signals.fv_periods (
            sample VARCHAR, floor DOUBLE, input VARCHAR, qtr DATE, n_names INTEGER, n_side INTEGER,
            long_excess DOUBLE, short_excess DOUBLE, spread_gross DOUBLE, trading_cost DOUBLE, borrow_cost DOUBLE,
            spread_net DOUBLE, turnover DOUBLE, universe_ret DOUBLE, longs VARCHAR, shorts VARCHAR
        )
        """
    )
    con.executemany("INSERT INTO signals.fv_periods VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", periods)
    con.execute(
        """
        CREATE OR REPLACE TABLE signals.fv_summary (
            sample VARCHAR, input VARCHAR, floor DOUBLE, n_quarters INTEGER, quarters_won INTEGER,
            mean_gross DOUBLE, gross_tstat DOUBLE, worst_gross DOUBLE, mean_net DOUBLE, quarters_won_net INTEGER,
            mean_long_excess DOUBLE, mean_short_excess DOUBLE, mean_rank_corr DOUBLE, quarters_rank_corr_positive INTEGER,
            rank_corr_with_p_nav DOUBLE, first_qtr DATE, last_qtr DATE
        )
        """
    )
    con.executemany("INSERT INTO signals.fv_summary VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", summary)
    for s in summary:
        if s[2] == FLOORS[0]:
            log(f"  {s[0]} {s[1]:17s} {s[4]}/{s[3]} gross {s[5]:+.2%} (worst {s[7]:+.2%})  net {s[8]:+.2%}  "
                f"rank corr {s[12]:+.3f}  with price/NAV {s[14]:+.2f}")
    n = con.execute("SELECT count(*), count(DISTINCT cik) FROM signals.fv_funds WHERE horizon = '1y'").fetchone()
    return (f"fund value: adjusted NAV for {n[0]:,} BDC-periods of {n[1]} BDCs; "
            f"{len(nav)} quarter checks against later NAV; {len(summary)} stock tests")
