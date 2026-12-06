"""Daily prices and dividends: yfinance for today's tickers, Tiingo for BDCs that no longer trade
(Yahoo drops a ticker once it is delisted); NAV per share from XBRL."""
from __future__ import annotations

import datetime as dt

import duckdb
import pandas as pd

from soi.config import settings
from soi.ingest.reference import DISTRIBUTION_FIXES, FORMER_TICKERS, build_former_tickers

TIINGO_URL = "https://api.tiingo.com/tiingo/daily/{ticker}/prices"


def public_tickers(con: duckdb.DuckDBPyConnection) -> list[str]:
    rows = con.execute(
        "SELECT ticker FROM ref.bdc_master WHERE is_public AND has_xbrl AND ticker IS NOT NULL ORDER BY ticker"
    ).fetchall()
    return [r[0] for r in rows]


def tiingo_frame(ticker: str, rows: list[dict]) -> pd.DataFrame:
    """Tiingo's daily rows in the layout of market.prices. `adjClose` carries dividends and splits
    like Yahoo's adjusted close; `close` and `volume` are as traded. The feed repeats the last
    close without volume for some days after a merger: those are not trading days."""
    df = pd.DataFrame(
        {
            "ticker": ticker,
            "date": [dt.date.fromisoformat(r["date"][:10]) for r in rows],
            "close": [float(r["close"]) for r in rows],
            "adj_close": [float(r["adjClose"]) for r in rows],
            "volume": [float(r.get("volume") or 0) for r in rows],
            "dividend": [float(r.get("divCash") or 0) for r in rows],
        }
    ).sort_values("date", ignore_index=True)
    traded = df.index[df["volume"] > 0]
    if len(traded):
        df = df.loc[: traded[-1]].copy()
    return fix_distributions(df, DISTRIBUTION_FIXES.get(ticker, []))


def fix_distributions(df: pd.DataFrame, fixes: list[tuple[str, float, str]]) -> pd.DataFrame:
    """Take out a distribution the feed counted although the price still carried it, or put in one
    it missed (soi.ingest.reference.DISTRIBUTION_FIXES). The feed scales every earlier adjusted
    close by close / (close + dividend) of the ex-date; the same factor is undone or applied."""
    for day, amount, _ in fixes:
        on = df["date"] == dt.date.fromisoformat(day)
        if not on.any():
            continue
        had = float(df.loc[on, "dividend"].iloc[0])
        # only when the feed still looks the way the fix was written against
        if (amount < 0 and abs(had + amount) > 0.01) or (amount > 0 and abs(had - amount) <= 0.01):
            continue
        close = float(df.loc[on, "close"].iloc[0])
        factor = close / (close + abs(amount))
        before = df["date"] < dt.date.fromisoformat(day)
        if amount < 0:
            df.loc[before, "adj_close"] = df.loc[before, "adj_close"] / factor
        else:
            df.loc[before, "adj_close"] = df.loc[before, "adj_close"] * factor
        df.loc[on, "dividend"] = max(0.0, had + amount)
    return df


def _fetch_former(tickers: list[str], start: str) -> tuple[list[pd.DataFrame], list[str]]:
    import httpx

    frames: list[pd.DataFrame] = []
    failed: list[str] = []
    with httpx.Client(headers={"Authorization": f"Token {settings.tiingo_api_key}"}, timeout=60) as c:
        for t in tickers:
            try:
                r = c.get(TIINGO_URL.format(ticker=t), params={"startDate": start, "format": "json"})
                r.raise_for_status()
                rows = r.json()
            except Exception:  # noqa: BLE001
                failed.append(t)
                continue
            if not rows:
                failed.append(t)
                continue
            frames.append(tiingo_frame(t, rows))
    return frames, failed


def fetch_prices(con: duckdb.DuckDBPyConnection, tickers: list[str] | None = None,
                 start: str = "2021-01-01") -> str:
    import yfinance as yf

    settings.ensure_dirs()
    build_former_tickers(con)
    former = {t for t, _, _ in FORMER_TICKERS.values()}
    wanted = tickers or public_tickers(con) + sorted(former)
    dead = [t for t in wanted if t in former]
    frames: list[pd.DataFrame] = []
    failed: list[str] = []
    note = ""
    if dead and settings.tiingo_api_key:
        frames, failed = _fetch_former(dead, start)
    elif dead:
        note = f"; no TIINGO_API_KEY in .env, merged-away tickers not refreshed: {dead}"
    for t in [t for t in wanted if t not in former]:
        try:
            hist = yf.Ticker(t).history(start=start, auto_adjust=False, actions=True)
        except Exception:  # noqa: BLE001
            failed.append(t)
            continue
        if hist is None or hist.empty:
            failed.append(t)
            continue
        hist = hist.reset_index()
        hist["date"] = pd.to_datetime(hist["Date"]).dt.tz_localize(None).dt.date
        df = pd.DataFrame(
            {
                "ticker": t,
                "date": hist["date"],
                "close": hist["Close"].astype(float),
                "adj_close": hist.get("Adj Close", hist["Close"]).astype(float),
                "volume": hist.get("Volume", 0).astype(float),
                "dividend": hist.get("Dividends", 0.0).astype(float),
            }
        )
        frames.append(df)
    if not frames:
        return f"no price data fetched (failed: {failed}){note}"
    prices = pd.concat(frames, ignore_index=True)
    prices.to_parquet(settings.raw_prices_dir / f"prices_{dt.date.today():%Y%m%d}.parquet")
    con.register("prices_df", prices)
    con.execute(
        """
        CREATE TABLE IF NOT EXISTS market.prices (
            ticker VARCHAR, date DATE, close DOUBLE, adj_close DOUBLE, volume DOUBLE, dividend DOUBLE
        )
        """
    )
    con.execute("DELETE FROM market.prices WHERE ticker IN (SELECT DISTINCT ticker FROM prices_df)")
    con.execute("INSERT INTO market.prices SELECT ticker, date, close, adj_close, volume, dividend FROM prices_df")
    build_nav(con)
    n = con.execute("SELECT count(*), count(DISTINCT ticker) FROM market.prices").fetchone()
    return f"market.prices: {n[0]:,} rows for {n[1]} tickers; failed: {failed}{note}"


def build_nav(con: duckdb.DuckDBPyConnection) -> None:
    """NAV per share and net assets per (cik, period_end) from undimensioned XBRL facts,
    taking the value from the latest filing that reports that period.

    Per-share values are put on today's share basis. After a split or reverse split (Gladstone
    Capital 1-for-2 in 2024, MSC Income 1-for-2 in 2025) later filings restate older periods, but
    a period that no later filing repeats keeps its old basis and the series jumps by the split
    ratio. A split is recognised when later filings restate two or more periods' NAV per share
    at the same whole multiple (or fraction) of what earlier filings said; values filed before
    the first restated filing are scaled by it, share counts by its inverse."""
    con.execute(
        """
        CREATE OR REPLACE TABLE market.nav AS
        WITH facts AS (
            SELECT s.cik, n.ddate AS period_end, n.tag, n.value, s.filed
            FROM raw.num n JOIN raw.sub s USING (adsh)
            WHERE n.qtrs = 0 AND (n.segments IS NULL OR n.segments = '')
              AND n.tag IN ('NetAssetValuePerShare', 'StockholdersEquity', 'NetAssets',
                            'InvestmentOwnedAtFairValue', 'InvestmentOwnedAtCost', 'Assets',
                            'LongTermDebt', 'DebtInstrumentCarryingAmount',
                            'CommonStockSharesOutstanding', 'SharesOutstanding')
        ),
        restated AS (
            SELECT a.cik, a.period_end, b.filed AS filed_new, b.value / a.value AS ratio
            FROM facts a JOIN facts b ON a.cik = b.cik AND a.period_end = b.period_end AND b.filed > a.filed
            WHERE a.tag = 'NetAssetValuePerShare' AND b.tag = 'NetAssetValuePerShare'
              AND a.value > 0 AND b.value > 0 AND abs(b.value / a.value - 1) > 0.3
        ),
        ratios AS (
            SELECT *, CASE WHEN ratio > 1 THEN round(ratio) ELSE 1.0 / round(1 / ratio) END AS factor
            FROM restated
        ),
        -- 1000x restatements are unit corrections, not splits: keep to ratios a split can have
        splits AS (
            SELECT cik, factor, min(filed_new) AS restated_from
            FROM ratios
            WHERE abs(ratio / factor - 1) < 0.015 AND factor BETWEEN 1.0 / 20 AND 20
            GROUP BY 1, 2 HAVING count(DISTINCT period_end) >= 2
        ),
        picked AS (
            SELECT cik, period_end, tag, arg_max(value, filed) AS value, max(filed) AS filed
            FROM facts GROUP BY 1, 2, 3
        ),
        latest AS (
            SELECT p.cik, p.period_end, p.tag,
                   CASE WHEN p.tag = 'NetAssetValuePerShare' THEN p.value * coalesce(s.f, 1)
                        WHEN p.tag IN ('CommonStockSharesOutstanding', 'SharesOutstanding')
                             THEN p.value / coalesce(s.f, 1)
                        ELSE p.value END AS value
            FROM picked p
            LEFT JOIN (
                SELECT p2.cik, p2.period_end, p2.tag, exp(sum(ln(sp.factor))) AS f
                FROM picked p2 JOIN splits sp ON sp.cik = p2.cik AND sp.restated_from > p2.filed
                GROUP BY 1, 2, 3
            ) s ON s.cik = p.cik AND s.period_end = p.period_end AND s.tag = p.tag
        )
        SELECT cik, period_end,
               coalesce(
                   max(value) FILTER (WHERE tag = 'NetAssetValuePerShare'),
                   coalesce(max(value) FILTER (WHERE tag = 'StockholdersEquity'),
                            max(value) FILTER (WHERE tag = 'NetAssets'))
                   / nullif(coalesce(max(value) FILTER (WHERE tag = 'CommonStockSharesOutstanding'),
                                     max(value) FILTER (WHERE tag = 'SharesOutstanding')), 0)
               ) AS nav_per_share,
               coalesce(max(value) FILTER (WHERE tag = 'StockholdersEquity'),
                        max(value) FILTER (WHERE tag = 'NetAssets')) AS net_assets,
               coalesce(max(value) FILTER (WHERE tag = 'CommonStockSharesOutstanding'),
                        max(value) FILTER (WHERE tag = 'SharesOutstanding')) AS shares_outstanding,
               max(value) FILTER (WHERE tag = 'InvestmentOwnedAtFairValue') AS investments_fv,
               max(value) FILTER (WHERE tag = 'InvestmentOwnedAtCost') AS investments_cost,
               max(value) FILTER (WHERE tag = 'Assets') AS total_assets,
               coalesce(max(value) FILTER (WHERE tag = 'LongTermDebt'),
                        max(value) FILTER (WHERE tag = 'DebtInstrumentCarryingAmount')) AS debt
        FROM latest GROUP BY 1, 2
        """
    )
