"""Unit tests for the price loaders' pure helpers."""
import datetime as dt

import pytest

from soi.ingest.prices import fix_distributions, tiingo_frame
from soi.ingest.reference import DISTRIBUTION_FIXES, FORMER_TICKERS


def _row(day, close, adj, volume, div=0.0):
    return {"date": f"{day}T00:00:00.000Z", "close": close, "adjClose": adj, "volume": volume, "divCash": div,
            "splitFactor": 1.0}


def test_tiingo_rows_land_in_the_layout_of_market_prices():
    df = tiingo_frame("XXXX", [_row("2025-07-10", 19.12, 18.748, 25277), _row("2025-07-11", 19.0, 19.0, 27859, 0.3765)])
    assert list(df.columns) == ["ticker", "date", "close", "adj_close", "volume", "dividend"]
    assert df["date"].tolist() == [dt.date(2025, 7, 10), dt.date(2025, 7, 11)]
    assert df["dividend"].tolist() == [0.0, 0.3765]
    assert set(df["ticker"]) == {"XXXX"}


def test_days_after_the_last_trade_are_not_prices():
    # the feed repeats the last close without volume until the ticker is removed
    df = tiingo_frame("XXXX", [_row("2026-04-13", 4.97, 4.97, 182133), _row("2026-04-14", 5.08, 5.08, 132245),
                               _row("2026-04-15", 5.08, 5.08, 0), _row("2026-04-16", 5.08, 5.08, 0)])
    assert df["date"].max() == dt.date(2026, 4, 14)


def test_a_closing_distribution_still_in_the_price_is_not_counted_twice():
    # Monroe Capital: $0.60 dated 9 April 2026 by the feed, but the shares carried it to the last
    # trade. The feed scaled earlier adjusted closes by 5.05 / 5.65; the fix undoes exactly that.
    df = tiingo_frame("MRCC", [_row("2026-04-08", 5.26, 5.26 * 5.05 / 5.65, 220772),
                               _row("2026-04-09", 5.05, 5.05, 100831, 0.6), _row("2026-04-14", 5.08, 5.08, 132245)])
    assert df["adj_close"].tolist() == pytest.approx([5.26, 5.05, 5.08])
    assert df["dividend"].tolist() == [0.0, 0.0, 0.0]


def test_a_payment_the_feed_misses_is_added_once():
    rows = [(dt.date(2025, 5, 5), 17.91), (dt.date(2025, 5, 6), 17.95), (dt.date(2025, 5, 7), 17.805)]
    import pandas as pd
    df = pd.DataFrame({"ticker": "LRFC", "date": [d for d, _ in rows], "close": [c for _, c in rows],
                       "adj_close": [c for _, c in rows], "volume": 1000.0, "dividend": 0.0})
    fixes = DISTRIBUTION_FIXES["LRFC"]
    once = fix_distributions(df.copy(), fixes)
    assert once["adj_close"].iloc[0] == pytest.approx(17.91 * 17.95 / (17.95 + 0.47))
    assert once["adj_close"].iloc[1:].tolist() == [17.95, 17.805]
    assert once["dividend"].tolist() == [0.0, 0.47, 0.0]
    # a feed that already carries it is left alone
    twice = fix_distributions(once.copy(), fixes)
    assert twice["adj_close"].tolist() == once["adj_close"].tolist()


def test_former_tickers_are_unique_and_dated():
    tickers = [t for t, _, _ in FORMER_TICKERS.values()]
    assert len(tickers) == len(set(tickers))
    for _, last_trade, note in FORMER_TICKERS.values():
        assert dt.date.fromisoformat(last_trade) < dt.date.today()
        assert note
    assert set(DISTRIBUTION_FIXES) <= set(tickers)
