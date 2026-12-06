"""Adjusted value per share and its stock test: the arithmetic and the scoring (no database needed)."""
import datetime as dt

import numpy as np
import pandas as pd

from soi.signals import fund_value as fv
from soi.signals import loan_value as lv


def test_fund_totals_add_up_dollars_not_averages():
    preds = pd.DataFrame({
        "cik": [1, 1, 2], "period_end": pd.to_datetime(["2025-03-31"] * 3), "qtr": pd.to_datetime(["2025-03-31"] * 3),
        "cost": [10e6, 300e6, 5e6], "mark": [0.9, 1.0, 0.5],
        "pred_change": [-0.10, -0.01, 0.02], "pred_change_bucket": [-0.05, -0.01, 0.0], "drop_chance": [0.5, 0.02, 0.2],
    })
    t = lv.fund_totals(preds).set_index("cik")
    assert t.loc[1, "n_positions"] == 2
    assert np.isclose(t.loc[1, "cost"], 310e6) and np.isclose(t.loc[1, "fair_value"], 309e6)
    # the $300m loan counts in full here: no cap on what comes off the lender's value
    assert np.isclose(t.loc[1, "exp_change_dollars"], -1e6 - 3e6)
    assert np.isclose(t.loc[1, "exp_change_dollars_bucket"], -0.5e6 - 3e6)
    assert np.isclose(t.loc[1, "drop_chance"], (5e6 + 6e6) / 310e6)
    assert np.isclose(t.loc[2, "exp_change_dollars"], 0.1e6)


def test_thirds():
    pred = [float(i) for i in range(12)]
    assert fv.thirds(pred, pred) == (1.5, 9.5)
    assert fv.thirds(pred[:8], pred[:8]) is None


def test_cheap_is_long_and_a_small_write_down_is_long():
    row = {"p_nav_1y_day_pct": 0.9, "p_adj_nav_1y_day_pct": 0.8, "writedown_1y_pct": 0.7, "writedown_mark_1y_pct": 0.6,
           "debt_mark_pct": 1.0, "nav_chg_4q_pct": 1.0, "pct_debt_below_90_pct": 0.0, "pct_debt_below_95_pct": 0.0}
    f = fv.inputs("1y")
    assert np.isclose(f["p_nav"](row), 0.1) and np.isclose(f["p_adj_nav"](row), 0.2)
    assert f["writedown"](row) == 0.7 and f["writedown_mark"](row) == 0.6
    assert f["health"](row) == 1.0
    assert np.isclose(f["health_writedown"](row), (4 * 1.0 + 0.7) / 5)
    assert f["p_nav"]({}) is None and f["health_writedown"]({"writedown_1y_pct": 0.5}) is None


def _rows(quarters: int, names: int, seed: int = 0) -> list[dict]:
    """Stocks whose return follows the write-down rank; price / value says the opposite."""
    rng = np.random.default_rng(seed)
    out = []
    for q in range(quarters):
        qtr = dt.date(2024 + q // 4, 3 * (q % 4) + 3, 28)
        rank = rng.permutation(names) / (names - 1)
        for i in range(names):
            out.append({
                "cik": i, "ticker": f"T{i}", "qtr": qtr, "excess_ret": 0.10 * (rank[i] - 0.5), "fwd_ret": 0.02,
                "dollar_vol": 3_000_000.0 if i % 2 else 500_000.0, "hold_days": 91,
                "writedown_1y_pct": rank[i], "writedown_mark_1y_pct": 0.5, "p_nav_1y_day_pct": rank[i],
                "p_adj_nav_1y_day_pct": rank[i], "debt_mark_pct": 0.5, "nav_chg_4q_pct": 0.5,
                "pct_debt_below_90_pct": 0.5, "pct_debt_below_95_pct": 0.5,
            })
    return out


def test_stock_test_scores_each_input_on_the_same_rows():
    periods, summary = fv.stock_test(_rows(quarters=4, names=30))
    by = {(s[0], s[1], s[2]): s for s in summary}
    assert {k[0] for k in by} == {"1y"}                      # no six-month estimate in these rows
    wd, cheap = by[("1y", "writedown", 100_000)], by[("1y", "p_nav", 100_000)]
    assert wd[3] == 4 and wd[4] == 4 and wd[5] > 0.05        # four quarters, all won
    assert cheap[4] == 0 and np.isclose(cheap[5], -wd[5])    # the mirror image
    assert np.isclose(cheap[14], 1.0) and np.isclose(wd[14], -1.0)
    assert wd[8] < wd[5]                                     # costs come off
    # the higher floor keeps only the names that trade $2m a day
    assert {p[4] for p in periods if p[1] == 100_000 and p[2] == "writedown"} == {30}
    assert {p[4] for p in periods if p[1] == 2_000_000 and p[2] == "writedown"} == {15}


def test_stock_test_needs_enough_names():
    periods, summary = fv.stock_test(_rows(quarters=2, names=8))
    assert periods == [] and summary == []


def test_public_day_fit_never_sees_the_quarter_it_scores(monkeypatch):
    monkeypatch.setattr(lv, "MIN_TRAIN", 500)
    rng = np.random.default_rng(3)
    quarters = pd.to_datetime(["2023-03-31", "2023-06-30", "2023-09-30", "2023-12-31", "2024-03-31"])
    frames = []
    for i, q in enumerate(quarters):
        n = 1200
        mark = rng.uniform(0.7, 1.0, n)
        y = np.where((mark < 0.8) & (rng.random(n) < 0.6), mark - 0.3, mark)
        f = pd.DataFrame({
            "cik": rng.integers(1, 30, n), "issuer_norm": [f"b{k}" for k in range(n)], "lien": "first",
            "period_end": q, "qtr": q, "cost": 5e6, "mark": mark, "has_prev": False, "mark_p1": np.nan,
            "mark_p2": np.nan, "na_share": 0.0, "pik_share": 0.0, "spread": np.nan, "n_peers": 0,
            "peer_mark": np.nan, "peer_min": np.nan, "peer_na": False, "slip": 0.0, "tail": 0.0, "n_record": 0,
            "y": y if i < 4 else np.nan, "exited": False,
            "out_period": q + pd.Timedelta(days=91), "out_qtr": (q + pd.offsets.QuarterEnd(1)).normalize(),
            "traded": True,
        })
        frames.append(f)
    df = pd.concat(frames, ignore_index=True)
    strict = lv.walk_forward(df, log=lambda *_: None, public_day=True)
    loose = lv.walk_forward(df, log=lambda *_: None)
    n_strict = strict["periods"].drop_duplicates("qtr").set_index("qtr")["n_train"]
    n_loose = loose["periods"].drop_duplicates("qtr").set_index("qtr")["n_train"]
    # outcomes observed in a quarter are in that quarter's fit only when peeking is allowed
    assert n_loose.loc[quarters[1]] == 1200 and quarters[1] not in n_strict.index
    assert n_strict.loc[quarters[2]] == 1200 and n_loose.loc[quarters[2]] == 2400
    # the newest quarter has no outcome yet: scored by its own quarter's fit, not by a later one
    newest = strict["predictions"][strict["predictions"]["qtr"] == quarters[4]]
    assert len(newest) == 1200 and (newest["fit"] == "walk-forward").all() and newest["actual_change"].isna().all()
    assert set(loose["predictions"].loc[loose["predictions"]["qtr"] == quarters[4], "fit"]) == {"latest"}
