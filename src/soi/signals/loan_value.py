"""Loan value estimate: the chance that a loan position is written down sharply, and what that
does to its value.

A position is one lender's debt in one borrower in one lien group (first lien / junior / other).
The tranches a filer lists separately (term loan, delayed draw, revolver) are added up, which also
folds the tiny not-yet-drawn lines into the loan they belong to. Positions under $1m are left out.

Over a year nearly all of the net write-down of the sector comes from the few positions that lose
ten points or more; the rest net to zero. So the estimate is a probability of such a drop within
the horizon, turned into an expected change in the mark (probability x the average size of a drop
for loans starting at that mark). The probability is a logistic function of what is known that day:
  path     the mark itself and how it moved over the last one and two quarters (a sudden cut);
  status   whether the loan is on non-accrual or paying in kind, lien group, spread;
  peers    what other managers holding the same borrower in the same lien group say: their average
           and lowest mark, and whether one of them has stopped accruing;
  record   the lender's own record over the following six months: how its marks moved in excess of
           what loans at the same mark did everywhere, and how often its near-par loans dropped.
           Measured only on outcomes already observed on that day, shrunk for short records.

Outcome: the position's mark at the lender's period about one horizon later. A position that left
the book keeps the last mark it was shown at: filings do not give sale proceeds per loan.

Fitted walk-forward. For a test quarter T the model is fitted on positions whose outcome was
already observed by T, then scored on the positions of T against what happened afterwards. The
yardsticks are "trust the lender" (no change) and "mark bucket only" (the drop rate and average
change of loans at that mark). Nothing here feeds the default strategy; every table is new:
  signals.lv_positions     one row per lender x borrower x lien group x period, with the inputs
  signals.lv_fund_record   the lender's record as of each period
  signals.lv_predictions   chance of a drop, expected change and mark per position (walk-forward
                           where an outcome exists, the last fit for the newest periods), with the
                           part each input group adds to the log-odds
  signals.lv_test_periods  per horizon, test quarter and model: ranking of positions (AUC, share
                           of drops caught in the riskiest tenth) and of lenders
  signals.lv_test_funds    per horizon, test quarter and lender: predicted and actual change
  signals.lv_test_summary  the same pooled over the test quarters
  signals.lv_calibration   positions in tenths by predicted chance: predicted against actual
  signals.lv_coefs         the last fit's weights (log-odds per unit of each input)

Public-day variant (for anything that is traded on a filing day): the same model with nothing
that the lender's own filing and the previous quarter's filings did not already show. Other
managers' marks are last quarter's, the lender's record stops at its previous period, and the fit
uses outcomes observed before the quarter. Every position of a quarter is scored by that
quarter's fit, with or without an outcome.
  signals.lv_public_funds    per horizon, lender and period: dollars scored and the expected
                             change of the book in dollars (the model's and the mark bucket's)
  signals.lv_public_summary  the public-day variant's own test, laid out like lv_test_summary
"""
from __future__ import annotations

import math

import duckdb
import numpy as np
import pandas as pd

from soi.db import table_exists
from soi.ingest.reference import FORMER_TICKERS
from soi.signals.backtest import QTR_SQL, _spearman

MIN_COST = 1_000_000          # a position smaller than this is not scored
MAX_MARK = 1.3                # marks outside 0..1.3 are unit errors
WEIGHT_CAP = 100_000_000      # dollars a single position can weigh in a fit or an average
SHRINK_N = 200                # positions of record at which a lender's record counts half
TAIL_DROP = -0.10             # a position "dropped" when its mark lost ten points or more
RECORD_HORIZON = "6m"         # a lender's record is read off six-month outcomes: twice the history
RIDGE = 10.0
MIN_TRAIN = 20_000            # positions with a known outcome needed before the first test quarter
MIN_FUND_POSITIONS = 20       # positions a lender needs in a quarter to be scored as a lender
# horizon -> (earliest, latest, target) days from the period to the outcome period
HORIZONS: dict[str, tuple[int, int, int]] = {"1y": (330, 400, 365), "6m": (150, 215, 182)}

SECTORS = ("Health care", "Software", "Financials & insurance", "Real estate", "Energy & utilities", "Transport & logistics",
           "Media & telecom", "Consumer services", "Consumer goods & retail", "Business services", "Technology",
           "Industrials & materials")
GROUPS = ("path", "status", "peers", "record")
# feature -> input group
FEATURES: dict[str, str] = {
    "below_par_0_5": "path", "below_par_5_20": "path", "below_par_20_up": "path", "above_par": "path",
    "up_1q": "path", "down_1q": "path", "cliff_1q": "path", "down_2q": "path", "new_position": "path",
    "nonaccrual": "status", "pik": "status", "junior": "status", "other_lien": "status",
    "spread": "status", "spread_missing": "status",
    "has_peer": "peers", "above_peers": "peers", "below_peers": "peers", "above_lowest_peer": "peers",
    "peer_nonaccrual": "peers",
    "record_slip": "record", "record_tail": "record", "record_slip_near_par": "record",
    # the cleaned details: which kind of junior loan, equity held alongside, the borrower's sector and how
    # that sector's loans did this quarter against all loans. Tested as the model "detail" and not used:
    # on later quarters they made the ranking slightly worse at both horizons (December 2026)
    "second_lien": "detail", "equity_alongside": "detail", "sector_cut_excess": "detail", "sector_mark_gap": "detail",
    "sector_unknown": "detail", **{f"sector: {name}": "detail" for name in SECTORS},
    # the rest of the borrower's capital: some lender values some of its debt lower (any seniority), and what
    # its equity is carried at. Found in the loans the model missed; tested as the model "capital"
    "debt_lower_elsewhere": "capital", "equity_below_cost": "capital", "equity_cut_2q": "capital", "equity_known": "capital",
}
# nested models, each adding one input group to the one before
MODELS: dict[str, tuple[str, ...]] = {
    "path": ("path",), "status": ("path", "status"), "peers": ("path", "status", "peers"),
    "full": ("path", "status", "peers", "record"),
    "detail": ("path", "status", "peers", "record", "detail"),      # full plus the cleaned details: a test only
    "capital": ("path", "status", "peers", "record", "capital"),    # full plus the borrower's other capital: a test only
}


# ---- tables -------------------------------------------------------------------------------------

def _build_positions(con: duckdb.DuckDBPyConnection, public_day: bool = False) -> None:
    """lv_pos_all: every debt position with a plausible mark; lv_pos: those of $1m or more with
    their history and what other managers say (in the same calendar quarter, or in the one
    before when only what was public on the lender's filing day may be used)."""
    peer_qtr = "last_day(a.qtr - INTERVAL 3 MONTH)" if public_day else "a.qtr"
    # with the clean-up of soi.transform.loan_enrich: one id per borrower, seniority where the description
    # is silent, the borrower's sector. Without it: the raw name key and the description's type.
    clean = table_exists(con, "core", "borrower_map") and table_exists(con, "core", "loan_seniority")
    if clean:
        source = "signals.loan_clean q"
        key = "coalesce(q.borrower_id, q.issuer_norm)"
        lien = ("CASE WHEN q.seniority = 'first lien' THEN 'first' "
                "WHEN q.seniority IN ('second lien', 'subordinated / unsecured') THEN 'junior' ELSE 'other' END")
        extra = "q.sector, q.seniority = 'second lien' AS is_second"
        flags = "q.nonaccrual_clean AS nonaccrual_flag, q.pik_clean AS pik_flag"
    else:
        source = "signals.loan_quarter q"
        key = "q.issuer_norm"
        lien = ("CASE WHEN q.instrument_type = 'first_lien' THEN 'first' "
                "WHEN q.instrument_type IN ('second_lien', 'subordinated') THEN 'junior' ELSE 'other' END")
        extra = "NULL::VARCHAR AS sector, q.instrument_type = 'second_lien' AS is_second"
        flags = "q.nonaccrual_flag, q.pik_flag"
    con.execute(
        f"""
        CREATE OR REPLACE TEMP TABLE lv_eq AS      -- the lender also owns equity in the borrower
        SELECT DISTINCT q.cik, {key} AS issuer_norm, q.period_end FROM {source}
        WHERE NOT q.is_debt AND q.data_ok AND q.issuer_norm <> '' AND coalesce(q.cost, 0) > 0
        """
    )
    # the rest of the borrower's capital, at any lender: the lowest value anyone puts on any of its debt, and
    # what its equity is carried at against cost
    con.execute(
        f"""
        CREATE OR REPLACE TEMP TABLE lv_borrower AS
        SELECT {key} AS issuer_norm, {QTR_SQL.format(col="q.period_end")} AS qtr,
               min(q.fair_value / q.cost) FILTER (WHERE q.is_debt AND q.cost >= {MIN_COST}
                                                  AND q.fair_value / q.cost BETWEEN 0 AND {MAX_MARK}) AS min_debt_mark,
               sum(q.fair_value) FILTER (WHERE NOT q.is_debt AND q.cost >= 250000)
                   / nullif(sum(q.cost) FILTER (WHERE NOT q.is_debt AND q.cost >= 250000), 0) AS eq_mark
        FROM {source}
        WHERE q.data_ok AND q.issuer_norm <> '' AND q.cost IS NOT NULL AND q.fair_value IS NOT NULL
        GROUP BY 1, 2
        """
    )
    con.execute(
        f"""
        CREATE OR REPLACE TEMP TABLE lv_pos_all AS
        WITH lines AS (
            SELECT q.cik, {key} AS issuer_norm, q.issuer_name, {lien} AS lien,
                   q.period_end, {QTR_SQL.format(col="q.period_end")} AS qtr,
                   q.cost, q.fair_value, {flags}, q.spread, {extra}
            FROM {source}
            WHERE q.is_debt AND q.data_ok AND q.issuer_norm <> ''
              AND q.cost IS NOT NULL AND q.fair_value IS NOT NULL
        ),
        pos AS (
            SELECT cik, issuer_norm, lien, period_end, any_value(qtr) AS qtr,
                   arg_max(issuer_name, cost) AS issuer_name, count(*) AS n_lines,
                   sum(cost) AS cost, sum(fair_value) AS fair_value,
                   coalesce(sum(greatest(cost, 0)) FILTER (WHERE nonaccrual_flag)
                            / nullif(sum(greatest(cost, 0)), 0), 0) AS na_share,
                   coalesce(sum(greatest(cost, 0)) FILTER (WHERE pik_flag)
                            / nullif(sum(greatest(cost, 0)), 0), 0) AS pik_share,
                   sum(spread * greatest(cost, 0)) FILTER (WHERE spread IS NOT NULL)
                       / nullif(sum(greatest(cost, 0)) FILTER (WHERE spread IS NOT NULL), 0) AS spread,
                   max(sector) AS sector,
                   coalesce(sum(greatest(cost, 0)) FILTER (WHERE is_second) / nullif(sum(greatest(cost, 0)), 0), 0) AS second_share
            FROM lines GROUP BY cik, issuer_norm, lien, period_end
        )
        SELECT *, fair_value / cost AS mark,
               count(*) OVER (PARTITION BY cik, issuer_norm, period_end) AS n_liens
        FROM pos WHERE cost > 0 AND fair_value / cost BETWEEN 0 AND {MAX_MARK}
        """
    )
    con.execute(
        f"""
        CREATE OR REPLACE TEMP TABLE lv_pos AS
        WITH fp AS (
            SELECT cik, period_end,
                   lag(period_end) OVER (PARTITION BY cik ORDER BY period_end) AS prev1,
                   lag(period_end, 2) OVER (PARTITION BY cik ORDER BY period_end) AS prev2
            FROM (SELECT DISTINCT cik, period_end FROM lv_pos_all)
        ),
        big AS (SELECT * FROM lv_pos_all WHERE cost >= {MIN_COST}),
        -- other managers in the same borrower and lien group, same calendar quarter (or the one before)
        peers AS (
            SELECT a.cik, a.issuer_norm, a.lien, a.period_end,
                   count(DISTINCT mb.manager) AS n_peers,
                   sum(b.fair_value) / sum(b.cost) AS peer_mark, min(b.mark) AS peer_min,
                   bool_or(b.na_share > 0.5) AS peer_na
            FROM big a
            JOIN big b ON b.issuer_norm = a.issuer_norm AND b.lien = a.lien AND b.qtr = {peer_qtr} AND b.cik <> a.cik
            JOIN signals.bdc_manager ma ON ma.cik = a.cik
            JOIN signals.bdc_manager mb ON mb.cik = b.cik
            WHERE ma.manager <> mb.manager
            GROUP BY 1, 2, 3, 4
        )
        SELECT p.*,
               fp.prev1 IS NOT NULL AND date_diff('day', fp.prev1, p.period_end) <= 135 AS has_prev,
               p1.mark AS mark_p1, p2.mark AS mark_p2,
               coalesce(pe.n_peers, 0) AS n_peers, pe.peer_mark, pe.peer_min, coalesce(pe.peer_na, FALSE) AS peer_na,
               eq.cik IS NOT NULL AS has_equity
        FROM big p
        JOIN fp ON fp.cik = p.cik AND fp.period_end = p.period_end
        LEFT JOIN lv_eq eq ON eq.cik = p.cik AND eq.issuer_norm = p.issuer_norm AND eq.period_end = p.period_end
        LEFT JOIN lv_pos_all p1 ON p1.cik = p.cik AND p1.issuer_norm = p.issuer_norm AND p1.lien = p.lien
             AND p1.period_end = fp.prev1 AND date_diff('day', fp.prev1, p.period_end) <= 135
        LEFT JOIN lv_pos_all p2 ON p2.cik = p.cik AND p2.issuer_norm = p.issuer_norm AND p2.lien = p.lien
             AND p2.period_end = fp.prev2 AND date_diff('day', fp.prev2, p.period_end) <= 230
        LEFT JOIN peers pe ON pe.cik = p.cik AND pe.issuer_norm = p.issuer_norm AND pe.lien = p.lien
             AND pe.period_end = p.period_end
        """
    )
    # how each sector's loans did in the quarter, against all loans: share cut five points or more, average value
    con.execute(
        """
        CREATE OR REPLACE TEMP TABLE lv_sector AS
        WITH m AS (SELECT qtr, sum(cost) FILTER (WHERE mark - mark_p1 <= -0.05) / nullif(sum(cost) FILTER (WHERE mark_p1 IS NOT NULL), 0) AS mkt_cut,
                          sum(cost * mark) / sum(cost) AS mkt_mark FROM lv_pos GROUP BY 1)
        SELECT s.sector, s.qtr, s.sec_cut - m.mkt_cut AS sec_cut_excess, s.sec_mark - m.mkt_mark AS sec_mark_gap
        FROM (SELECT sector, qtr, coalesce(sum(cost) FILTER (WHERE mark - mark_p1 <= -0.05), 0)
                                   / nullif(sum(cost) FILTER (WHERE mark_p1 IS NOT NULL), 0) AS sec_cut,
                     sum(cost * mark) / sum(cost) AS sec_mark
              FROM lv_pos WHERE sector IS NOT NULL GROUP BY 1, 2 HAVING count(DISTINCT issuer_norm) >= 20) s
        JOIN m USING (qtr)
        """
    )


def _build_outcomes(con: duckdb.DuckDBPyConnection, horizon: str, table: str = "lv_out") -> None:
    """lv_out: the mark one horizon later. Held: the same position's mark. Relabelled (the
    lender shows one lien group for the borrower on both dates, under another label): that
    one's mark. Gone: the last mark shown in between, else the starting mark."""
    lo, hi, mid = HORIZONS[horizon]
    con.execute(
        f"""
        CREATE OR REPLACE TEMP TABLE {table} AS
        WITH fp AS (SELECT DISTINCT cik, period_end FROM lv_pos_all),
        tgt AS (
            SELECT a.cik, a.period_end,
                   arg_min(b.period_end, abs(date_diff('day', a.period_end, b.period_end) - {mid})) AS out_period
            FROM fp a JOIN fp b ON b.cik = a.cik
                 AND b.period_end BETWEEN a.period_end + INTERVAL {lo} DAY AND a.period_end + INTERVAL {hi} DAY
            GROUP BY 1, 2
        ),
        anyl AS (
            SELECT cik, issuer_norm, period_end, sum(fair_value) / sum(cost) AS mark_any, count(*) AS n_liens
            FROM lv_pos_all GROUP BY 1, 2, 3
        ),
        base AS (
            SELECT p.cik, p.issuer_norm, p.lien, p.period_end, p.mark, p.n_liens, t.out_period
            FROM lv_pos p JOIN tgt t ON t.cik = p.cik AND t.period_end = p.period_end
        ),
        last AS (
            SELECT b.cik, b.issuer_norm, b.lien, b.period_end, arg_max(x.mark, x.period_end) AS mark_last
            FROM base b JOIN lv_pos_all x ON x.cik = b.cik AND x.issuer_norm = b.issuer_norm AND x.lien = b.lien
                 AND x.period_end > b.period_end AND x.period_end < b.out_period
            GROUP BY 1, 2, 3, 4
        )
        SELECT b.cik, b.issuer_norm, b.lien, b.period_end, b.out_period,
               {QTR_SQL.format(col="b.out_period")} AS out_qtr,
               coalesce(h.mark,
                        CASE WHEN b.n_liens = 1 AND a.n_liens = 1 AND a.mark_any BETWEEN 0 AND {MAX_MARK}
                             THEN a.mark_any END,
                        l.mark_last, b.mark) AS y,
               h.mark IS NULL AND NOT coalesce(b.n_liens = 1 AND a.n_liens = 1
                                               AND a.mark_any BETWEEN 0 AND {MAX_MARK}, FALSE) AS exited
        FROM base b
        LEFT JOIN lv_pos_all h ON h.cik = b.cik AND h.issuer_norm = b.issuer_norm AND h.lien = b.lien
             AND h.period_end = b.out_period
        LEFT JOIN anyl a ON a.cik = b.cik AND a.issuer_norm = b.issuer_norm AND a.period_end = b.out_period
        LEFT JOIN last l ON l.cik = b.cik AND l.issuer_norm = b.issuer_norm AND l.lien = b.lien
             AND l.period_end = b.period_end
        """
    )


def _build_record(con: duckdb.DuckDBPyConnection, public_day: bool = False) -> None:
    """lv_rec: each lender's record as of each of its periods, from outcomes observed by then
    (before then for the public-day variant: the yardstick of an outcome is what the same loans
    did at every other lender, and those filings arrive in the same weeks)."""
    seen = "<" if public_day else "<="
    con.execute(
        f"""
        CREATE OR REPLACE TEMP TABLE lv_rec AS
        WITH o AS (
            SELECT p.cik, p.qtr, o.out_period, least(p.cost, {WEIGHT_CAP}) AS w, o.y - p.mark AS d,
                   CASE WHEN p.mark >= 0.97 THEN 'par' WHEN p.mark >= 0.9 THEN 'm90'
                        WHEN p.mark >= 0.8 THEN 'm80' ELSE 'low' END AS bucket
            FROM lv_pos p JOIN lv_out_rec o USING (cik, issuer_norm, lien, period_end)
        ),
        mkt AS (
            SELECT qtr, bucket, sum(w * d) / sum(w) AS d_mkt,
                   sum(w * (d <= {TAIL_DROP})::INT) / sum(w) AS tail_mkt
            FROM o GROUP BY 1, 2
        ),
        ox AS (
            SELECT o.*, o.d - m.d_mkt AS excess, (o.d <= {TAIL_DROP})::INT - m.tail_mkt AS tail_excess
            FROM o JOIN mkt m USING (qtr, bucket)
        ),
        t AS (SELECT DISTINCT cik, period_end FROM lv_pos),
        r AS (
            SELECT t.cik, t.period_end, count(*) AS n_record,
                   sum(ox.w * ox.excess) / sum(ox.w) AS slip_raw,
                   count(*) FILTER (WHERE ox.bucket = 'par') AS n_par,
                   sum(ox.w * ox.tail_excess) FILTER (WHERE ox.bucket = 'par')
                       / nullif(sum(ox.w) FILTER (WHERE ox.bucket = 'par'), 0) AS tail_raw
            FROM t JOIN ox ON ox.cik = t.cik AND ox.out_period {seen} t.period_end
            GROUP BY 1, 2
        )
        SELECT cik, period_end, n_record, n_par, slip_raw, tail_raw,
               slip_raw * n_record / (n_record + {SHRINK_N}) AS slip,
               coalesce(tail_raw * n_par / (n_par + {SHRINK_N}), 0) AS tail
        FROM r
        """
    )


def _dataset(con: duckdb.DuckDBPyConnection, public_day: bool = False) -> pd.DataFrame:
    former = ", ".join(str(cik) for cik in FORMER_TICKERS)   # traded during the window, merged away since
    sector_qtr = "last_day(p.qtr - INTERVAL 3 MONTH)" if public_day else "p.qtr"
    return con.execute(
        f"""
        SELECT p.cik, p.issuer_norm, p.lien, p.period_end, p.qtr, p.cost, p.mark, p.has_prev,
               p.mark_p1, p.mark_p2, p.na_share, p.pik_share, p.spread, p.n_peers, p.peer_mark,
               p.peer_min, p.peer_na, coalesce(r.slip, 0) AS slip, coalesce(r.tail, 0) AS tail,
               coalesce(r.n_record, 0) AS n_record, o.y, o.exited, o.out_period, o.out_qtr,
               coalesce(m.is_public, FALSE) OR p.cik IN ({former}) AS traded,
               p.sector, p.second_share, p.has_equity, s.sec_cut_excess, s.sec_mark_gap,
               b.min_debt_mark, b.eq_mark, b2.eq_mark AS eq_mark_2q
        FROM lv_pos p
        LEFT JOIN lv_out o USING (cik, issuer_norm, lien, period_end)
        LEFT JOIN lv_rec r ON r.cik = p.cik AND r.period_end = p.period_end
        LEFT JOIN ref.bdc_master m ON m.cik = p.cik
        LEFT JOIN lv_sector s ON s.sector = p.sector AND s.qtr = {sector_qtr}
        LEFT JOIN lv_borrower b ON b.issuer_norm = p.issuer_norm AND b.qtr = {sector_qtr}
        LEFT JOIN lv_borrower b2 ON b2.issuer_norm = p.issuer_norm AND b2.qtr = last_day({sector_qtr} - INTERVAL 6 MONTH)
        ORDER BY p.qtr, p.cik, p.issuer_norm, p.lien
        """
    ).df()


# ---- model --------------------------------------------------------------------------------------

def features(df: pd.DataFrame) -> pd.DataFrame:
    """The model's inputs in natural units (marks as fractions of cost), one column per FEATURES."""
    mark = df["mark"].to_numpy(float)
    below = 1.0 - mark
    chg1 = np.nan_to_num(mark - df["mark_p1"].to_numpy(float), nan=0.0)
    chg2 = np.nan_to_num(mark - df["mark_p2"].to_numpy(float), nan=0.0)
    has_peer = df["n_peers"].to_numpy(float) >= 1
    gap = np.clip(np.nan_to_num(mark - df["peer_mark"].to_numpy(float), nan=0.0), -0.5, 0.5)
    gap_min = np.clip(np.nan_to_num(mark - df["peer_min"].to_numpy(float), nan=0.0), 0.0, 0.5)
    spread = df["spread"].to_numpy(float)
    na = df["na_share"].to_numpy(float)
    slip = df["slip"].to_numpy(float)
    out = {
        "below_par_0_5": np.clip(below, 0, 0.05),
        "below_par_5_20": np.clip(below - 0.05, 0, 0.15),
        "below_par_20_up": np.clip(below - 0.20, 0, None),
        "above_par": np.clip(mark - 1.0, 0, None),
        "up_1q": np.clip(chg1, 0, None),
        "down_1q": np.clip(chg1, None, 0),
        "cliff_1q": (chg1 < -0.05).astype(float),
        "down_2q": np.clip(chg2, None, 0),
        "new_position": (df["has_prev"].to_numpy(bool) & df["mark_p1"].isna().to_numpy()).astype(float),
        "nonaccrual": na,
        "pik": df["pik_share"].to_numpy(float),
        "junior": (df["lien"] == "junior").to_numpy(float),
        "other_lien": (df["lien"] == "other").to_numpy(float),
        "spread": np.clip(np.nan_to_num(spread, nan=0.055) - 0.055, -0.03, 0.06),
        "spread_missing": np.isnan(spread).astype(float),
        "has_peer": has_peer.astype(float),
        "above_peers": np.clip(gap, 0, None),
        "below_peers": np.clip(gap, None, 0),
        "above_lowest_peer": gap_min,
        "peer_nonaccrual": (df["peer_na"].to_numpy(bool) & (na < 0.5)).astype(float),
        "record_slip": slip,
        "record_tail": df["tail"].to_numpy(float),
        "record_slip_near_par": slip * (mark >= 0.97),
    }

    def col(name: str, default: float = 0.0) -> np.ndarray:
        return np.nan_to_num(df[name].to_numpy(float), nan=default) if name in df else np.full(len(df), default)

    sector = df["sector"] if "sector" in df else pd.Series([None] * len(df), index=df.index)
    out.update({
        "second_lien": (col("second_share") >= 0.5).astype(float),
        "equity_alongside": col("has_equity"),
        "sector_cut_excess": np.clip(col("sec_cut_excess"), -0.1, 0.2),
        "sector_mark_gap": np.clip(col("sec_mark_gap"), -0.1, 0.1),
        "sector_unknown": sector.isna().to_numpy(float),
        **{f"sector: {name}": (sector == name).to_numpy(float) for name in SECTORS},
    })
    low = df["min_debt_mark"].to_numpy(float) if "min_debt_mark" in df else np.full(len(df), np.nan)
    eq = df["eq_mark"].to_numpy(float) if "eq_mark" in df else np.full(len(df), np.nan)
    eq2 = df["eq_mark_2q"].to_numpy(float) if "eq_mark_2q" in df else np.full(len(df), np.nan)
    with np.errstate(invalid="ignore", divide="ignore"):
        cut = np.where(np.isnan(eq) | np.isnan(eq2) | (eq2 <= 0), 0.0, np.clip(1.0 - eq / eq2, 0.0, 1.0))
    out.update({
        "debt_lower_elsewhere": np.clip(np.where(np.isnan(low), 0.0, mark - low), 0.0, 0.5),
        "equity_below_cost": np.where(np.isnan(eq), 0.0, np.clip(1.0 - eq, 0.0, 1.0)),
        "equity_cut_2q": cut,
        "equity_known": (~np.isnan(eq)).astype(float),
    })
    return pd.DataFrame(out, index=df.index)[list(FEATURES)]


def fit_logit(x: np.ndarray, y: np.ndarray, w: np.ndarray, lam: float = RIDGE) -> tuple[np.ndarray, float]:
    """Weighted, lightly penalised logistic regression (Newton steps on standardised columns).
    Returns the weights in the columns' own units and the intercept; a column that does not vary
    in the fit gets weight zero."""
    w = w / w.sum() * len(w)
    mu = (w[:, None] * x).sum(0) / w.sum()
    sd = np.sqrt((w[:, None] * (x - mu) ** 2).sum(0) / w.sum())
    live = sd > 1e-12
    z = (x[:, live] - mu[live]) / sd[live]
    k = z.shape[1]
    rate = float(np.clip((w * y).sum() / w.sum(), 1e-6, 1 - 1e-6))
    b0, b = math.log(rate / (1 - rate)), np.zeros(k)

    def loglik(c0: float, c: np.ndarray) -> float:
        eta = np.clip(c0 + z @ c, -30, 30)
        return float((w * (y * eta - np.logaddexp(0.0, eta))).sum() - 0.5 * lam * (c @ c))

    cur = loglik(b0, b)
    for _ in range(100):
        p = 1.0 / (1.0 + np.exp(-np.clip(b0 + z @ b, -30, 30)))
        s = w * p * (1 - p)
        r = w * (y - p)
        grad = np.concatenate([[r.sum()], z.T @ r - lam * b])
        hess = np.empty((k + 1, k + 1))
        hess[0, 0] = s.sum()
        hess[0, 1:] = hess[1:, 0] = z.T @ s
        hess[1:, 1:] = (z * s[:, None]).T @ z + lam * np.eye(k)
        step = np.linalg.solve(hess, grad)
        # a full Newton step can overshoot when the event is rare: halve it until the fit improves
        t = 1.0
        while t > 1e-4:
            new = loglik(b0 + t * step[0], b + t * step[1:])
            if new >= cur:
                break
            t /= 2
        if t <= 1e-4:
            break
        b0, b = b0 + t * step[0], b + t * step[1:]
        if new - cur < 1e-9 * abs(cur):
            cur = new
            break
        cur = new
    beta = np.zeros(x.shape[1])
    beta[live] = b / sd[live]
    return beta, b0 - float(beta @ mu)


def _bucket(mark: np.ndarray) -> np.ndarray:
    return np.select([mark >= 0.97, mark >= 0.9, mark >= 0.8], [0, 1, 2], 3)


def _by_bucket(mark: np.ndarray, v: np.ndarray, w: np.ndarray, mask: np.ndarray | None = None) -> np.ndarray:
    """Dollar-weighted mean of v per mark bucket (over `mask` when given), the overall mean where
    a bucket is empty."""
    b = _bucket(mark)
    m = np.ones(len(v), bool) if mask is None else mask
    overall = float((w[m] * v[m]).sum() / w[m].sum()) if m.any() else 0.0
    return np.array([float((w[m & (b == k)] * v[m & (b == k)]).sum() / w[m & (b == k)].sum())
                     if (m & (b == k)).any() else overall for k in range(4)])


def auc(score: np.ndarray, hit: np.ndarray) -> float | None:
    """Chance that a position that dropped was scored above one that did not."""
    n1 = int(hit.sum())
    n0 = len(hit) - n1
    if n1 == 0 or n0 == 0:
        return None
    ranks = pd.Series(score).rank().to_numpy()
    return float((ranks[hit].sum() - n1 * (n1 + 1) / 2) / (n1 * n0))


def _top_tenth(score: np.ndarray, hit: np.ndarray) -> tuple[float | None, float | None]:
    """Of the tenth of positions scored riskiest: the share of all drops they hold, and their own
    drop rate."""
    if not hit.any():
        return None, None
    top = np.argsort(-score)[: max(1, len(score) // 10)]
    return float(hit[top].sum() / hit.sum()), float(hit[top].mean())


def _skill(err: np.ndarray, dy: np.ndarray, w: np.ndarray) -> float:
    """Share of the squared error of "no change" that the forecast removes."""
    return float(1.0 - (w * err ** 2).sum() / (w * dy ** 2).sum())


def _fund_scores(g: pd.DataFrame, cols: list[str]) -> pd.DataFrame:
    """Per lender in one quarter: dollar-weighted actual and predicted change of the book."""
    rows = []
    for cik, f in g.groupby("cik"):
        if len(f) < MIN_FUND_POSITIONS:
            continue
        w = f["w"].to_numpy()
        rec = {"cik": cik, "traded": bool(f["traded"].iloc[0]), "n": len(f), "dollars": float(w.sum()),
               "actual": float((w * f["dy"].to_numpy()).sum() / w.sum()),
               "actual_drop_share": float((w * f["drop"].to_numpy()).sum() / w.sum())}
        for c in cols:
            rec[c] = float((w * f[c].to_numpy()).sum() / w.sum())
        rows.append(rec)
    return pd.DataFrame(rows)


def _spread_fifths(pred: list[float], actual: list[float]) -> float | None:
    """Actual change of the fifth predicted best less the fifth predicted worst."""
    if len(pred) < 10:
        return None
    order = np.argsort(pred)
    k = max(2, len(pred) // 5)
    act = np.asarray(actual)
    return float(act[order[-k:]].mean() - act[order[:k]].mean())


def walk_forward(df: pd.DataFrame, log=print, public_day: bool = False) -> dict[str, pd.DataFrame]:
    """Fit on outcomes observed by each test quarter, score that quarter's positions, then fit once
    more on everything observed for the positions whose outcome is still open.
    Public-day variant: fit on outcomes observed before the quarter and score every position of
    the quarter, open or not; only the mark bucket and the full model are fitted."""
    df = df.reset_index(drop=True).copy()
    x_all = features(df).to_numpy()
    df["w"] = np.minimum(df["cost"], WEIGHT_CAP)
    df["dy"] = np.clip(df["y"] - df["mark"], -1.0, 0.3)
    df["drop"] = (df["dy"] <= TAIL_DROP).astype(float)
    known = df["y"].notna().to_numpy()
    mark = df["mark"].to_numpy()
    qtrs = sorted(df["qtr"].unique()) if public_day else sorted(df.loc[known, "qtr"].unique())
    names = list(FEATURES)
    fitted = {"full": MODELS["full"]} if public_day else MODELS
    cols = {m: [i for i, n in enumerate(names) if FEATURES[n] in groups] for m, groups in fitted.items()}
    model_names = ["bucket"] + list(fitted)
    for m in model_names:
        df[f"p_{m}"] = np.nan      # chance of a drop
        df[f"e_{m}"] = np.nan      # expected change in the mark
    for g in GROUPS:
        df[f"c_{g}"] = np.nan
    df["fit"] = None
    period_rows: list[dict] = []
    fund_rows: list[pd.DataFrame] = []
    out_qtr = df["out_qtr"].to_numpy()
    qtr = df["qtr"].to_numpy()
    coefs: dict[str, tuple[np.ndarray, float]] = {}

    def predict(train: np.ndarray, target: np.ndarray, label: str) -> None:
        yt, dyt, wt, mt = df["drop"].to_numpy()[train], df["dy"].to_numpy()[train], df["w"].to_numpy()[train], mark[train]
        hit = yt > 0
        size = _by_bucket(mt, dyt, wt, hit)       # average change of a position that drops
        rest = _by_bucket(mt, dyt, wt, ~hit)      # ... and of one that does not
        bt = _bucket(mark[target])
        df.loc[target, "p_bucket"] = _by_bucket(mt, yt, wt)[bt]
        df.loc[target, "e_bucket"] = _by_bucket(mt, dyt, wt)[bt]
        for m, idx in cols.items():
            beta, icpt = fit_logit(x_all[train][:, idx], yt, wt)
            xs = x_all[target][:, idx]
            p = 1.0 / (1.0 + np.exp(-np.clip(xs @ beta + icpt, -30, 30)))
            df.loc[target, f"p_{m}"] = p
            df.loc[target, f"e_{m}"] = p * size[bt] + (1 - p) * rest[bt]
            if m == "full":
                for g in GROUPS:
                    gi = [k for k, i in enumerate(idx) if FEATURES[names[i]] == g]
                    df.loc[target, f"c_{g}"] = xs[:, gi] @ beta[gi]
                coefs[label] = (beta, icpt)
        df.loc[target, "fit"] = label

    for t in qtrs:
        train = known & ((out_qtr < t) if public_day else (out_qtr <= t))
        test = known & (qtr == t)
        target = (qtr == t) if public_day else test
        if train.sum() < MIN_TRAIN or (target.sum() if public_day else test.sum()) < 1000:
            continue
        predict(train, target, "walk-forward")
        if test.sum() < 1000:       # scored, but too few outcomes yet to judge the quarter
            continue
        g = df.loc[test]
        w, dy, hit = g["w"].to_numpy(), g["dy"].to_numpy(), g["drop"].to_numpy() > 0
        fs = _fund_scores(g, [f"e_{m}" for m in model_names])
        fs.insert(0, "qtr", t)
        fund_rows.append(fs)
        base = {"qtr": t, "n": int(test.sum()), "n_train": int(train.sum()), "dollars": float(w.sum()),
                "drop_rate": float(hit.mean()), "actual_change": float((w * dy).sum() / w.sum()),
                "n_funds": len(fs), "n_traded": int(fs["traded"].sum()) if len(fs) else 0}
        period_rows.append({**base, "model": "trust the lender", "skill": 0.0})
        for m in model_names:
            cap, top_rate = _top_tenth(g[f"p_{m}"].to_numpy(), hit)
            rec = {**base, "model": m, "auc": auc(g[f"p_{m}"].to_numpy(), hit), "caught_in_top_tenth": cap,
                   "drop_rate_top_tenth": top_rate, "skill": _skill(dy - g[f"e_{m}"].to_numpy(), dy, w)}
            if len(fs) >= 10:
                rec["fund_rank_corr"] = _spearman(fs[f"e_{m}"].tolist(), fs["actual"].tolist())
                rec["fund_fifths"] = _spread_fifths(fs[f"e_{m}"].tolist(), fs["actual"].tolist())
                tr = fs[fs["traded"]]
                if len(tr) >= 10:
                    rec["traded_rank_corr"] = _spearman(tr[f"e_{m}"].tolist(), tr["actual"].tolist())
                    rec["traded_fifths"] = _spread_fifths(tr[f"e_{m}"].tolist(), tr["actual"].tolist())
            period_rows.append(rec)
        log(f"  {pd.Timestamp(t).date()}: {int(test.sum()):,} positions, fitted on {int(train.sum()):,}")

    # the open positions: fitted on every outcome observed so far
    open_rows = ~known
    if not public_day and open_rows.any() and known.sum() >= MIN_TRAIN:
        predict(known, open_rows, "latest")

    periods = pd.DataFrame(period_rows)
    funds = pd.concat(fund_rows, ignore_index=True) if fund_rows else pd.DataFrame()
    scored = df[(df["fit"] == "walk-forward") & known]
    summary_rows: list[dict] = []
    cal_rows: list[dict] = []
    if len(scored):
        w, dy, hit = scored["w"].to_numpy(), scored["dy"].to_numpy(), scored["drop"].to_numpy() > 0
        for m in model_names:
            per = periods[periods["model"] == m]
            cap, top_rate = _top_tenth(scored[f"p_{m}"].to_numpy(), hit)
            summary_rows.append({
                "model": m, "n_quarters": int(per["qtr"].nunique()), "n": len(scored), "drop_rate": float(hit.mean()),
                "auc": auc(scored[f"p_{m}"].to_numpy(), hit), "caught_in_top_tenth": cap, "drop_rate_top_tenth": top_rate,
                "skill": _skill(dy - scored[f"e_{m}"].to_numpy(), dy, w),
                **{c: (float(per[c].dropna().mean()) if c in per and per[c].notna().any() else None)
                   for c in ("fund_rank_corr", "fund_fifths", "traded_rank_corr", "traded_fifths")},
                "quarters_fund_corr_positive": int((per["fund_rank_corr"] > 0).sum()) if "fund_rank_corr" in per else None,
                "quarters_traded_corr_positive": int((per["traded_rank_corr"] > 0).sum()) if "traded_rank_corr" in per else None,
            })
        p_full = scored["p_full"].to_numpy()
        order = np.argsort(p_full)
        for k in range(10):
            sel = order[len(order) * k // 10: len(order) * (k + 1) // 10]
            cal_rows.append({"tenth": k + 1, "n": len(sel), "predicted_chance": float(p_full[sel].mean()),
                             "actual_drop_rate": float(hit[sel].mean()),
                             "predicted_change": float((w[sel] * scored["e_full"].to_numpy()[sel]).sum() / w[sel].sum()),
                             "actual_change": float((w[sel] * dy[sel]).sum() / w[sel].sum())})
    coef_rows: list[dict] = []
    if coefs:
        beta, icpt = coefs["latest" if "latest" in coefs else "walk-forward"]
        coef_rows = [{"feature": "(intercept)", "input_group": None, "weight": icpt}] + [
            {"feature": n, "input_group": FEATURES[n], "weight": float(b)} for n, b in zip(names, beta)]
    keep = ["cik", "issuer_norm", "lien", "period_end", "qtr", "cost", "mark", "fit", "p_bucket", "p_full", "e_full",
            "e_bucket", "c_path", "c_status", "c_peers", "c_record", "dy", "drop", "exited", "out_period"]
    if "sector" in df:
        keep.append("sector")
    preds = df.loc[df["fit"].notna(), keep].rename(columns={
        "p_full": "drop_chance", "p_bucket": "drop_chance_bucket", "e_full": "pred_change",
        "e_bucket": "pred_change_bucket", "dy": "actual_change", "drop": "dropped"})
    preds.loc[preds["actual_change"].isna(), "dropped"] = np.nan
    preds["pred_mark"] = np.clip(preds["mark"] + preds["pred_change"], 0, MAX_MARK)
    return {"predictions": preds, "periods": periods, "funds": funds, "summary": pd.DataFrame(summary_rows),
            "calibration": pd.DataFrame(cal_rows), "coefs": pd.DataFrame(coef_rows)}


def fund_totals(preds: pd.DataFrame) -> pd.DataFrame:
    """Per lender and period: the positions scored, in dollars, and the expected change of the
    book in dollars (every dollar counts here: this is what comes off the lender's value)."""
    p = preds.assign(
        fair_value=preds["cost"] * preds["mark"],
        exp_change_dollars=preds["cost"] * preds["pred_change"],
        exp_change_dollars_bucket=preds["cost"] * preds["pred_change_bucket"],
        drop_dollars=preds["cost"] * preds["drop_chance"],
    )
    g = p.groupby(["cik", "period_end", "qtr"], as_index=False).agg(
        n_positions=("cost", "size"), cost=("cost", "sum"), fair_value=("fair_value", "sum"),
        exp_change_dollars=("exp_change_dollars", "sum"),
        exp_change_dollars_bucket=("exp_change_dollars_bucket", "sum"), drop_dollars=("drop_dollars", "sum"))
    g["drop_chance"] = g.pop("drop_dollars") / g["cost"]
    return g


# ---- entry point --------------------------------------------------------------------------------

def run(con: duckdb.DuckDBPyConnection, log=print, public_day: bool = False) -> dict[str, dict[str, pd.DataFrame]]:
    """Everything in temp tables and frames; nothing is written to the database."""
    _build_positions(con, public_day)
    _build_outcomes(con, RECORD_HORIZON, "lv_out_rec")
    _build_record(con, public_day)
    out: dict[str, dict[str, pd.DataFrame]] = {}
    for h in HORIZONS:
        _build_outcomes(con, h)
        df = _dataset(con, public_day)
        log(f"loan value{' (public day)' if public_day else ''}, horizon {h}: {len(df):,} positions, "
            f"{int(df['y'].notna().sum()):,} with an outcome")
        res = walk_forward(df, log=log, public_day=public_day)
        res["record"] = con.execute("SELECT * FROM lv_rec").df()
        out[h] = res
    return out


def _write(con: duckdb.DuckDBPyConnection, table: str, by_horizon: dict[str, pd.DataFrame]) -> None:
    frame = pd.concat([f.assign(horizon=h)[["horizon", *f.columns]] for h, f in by_horizon.items()],
                      ignore_index=True)
    con.register("lv_frame", frame)
    con.execute(f"CREATE OR REPLACE TABLE signals.{table} AS SELECT * FROM lv_frame")
    con.unregister("lv_frame")


def build_loan_value(con: duckdb.DuckDBPyConnection, log=print) -> str:
    res = run(con, log=log)
    con.execute(
        """
        CREATE OR REPLACE TABLE signals.lv_positions AS
        SELECT cik, issuer_norm, lien, period_end, qtr, issuer_name, n_lines, cost, fair_value, mark,
               na_share, pik_share, spread, has_prev, mark_p1, mark_p2, n_peers, peer_mark, peer_min, peer_na,
               sector, second_share, has_equity
        FROM lv_pos
        """
    )
    tables = {"lv_fund_record": "record", "lv_predictions": "predictions", "lv_test_periods": "periods",
              "lv_test_funds": "funds", "lv_test_summary": "summary", "lv_calibration": "calibration",
              "lv_coefs": "coefs"}
    for table, key in tables.items():
        _write(con, table, {h: r[key] for h, r in res.items()})
    pub = run(con, log=log, public_day=True)
    _write(con, "lv_public_funds", {h: fund_totals(r["predictions"]) for h, r in pub.items()})
    _write(con, "lv_public_summary", {h: r["summary"] for h, r in pub.items()})
    s = res["1y"]["summary"]
    if s.empty:
        return "loan value: not enough history to test"
    full = s[s["model"] == "full"].iloc[0]
    rc = full["traded_rank_corr"]
    return (f"loan value (1y): {int(full['n_quarters'])} test quarters, {int(full['n']):,} positions, "
            f"{full['drop_rate']:.1%} dropped ten points; AUC {full['auc']:.2f}, "
            f"{full['caught_in_top_tenth']:.0%} of drops in the riskiest tenth; traded lenders' rank correlation "
            f"{'n/a' if rc is None or math.isnan(rc) else f'{rc:.2f}'}")
