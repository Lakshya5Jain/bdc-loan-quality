"""Loan value estimate: inputs, the fit and the scoring helpers (no database needed)."""
import numpy as np
import pandas as pd

from soi.signals import loan_value as lv


def _positions(**cols) -> pd.DataFrame:
    n = len(next(iter(cols.values())))
    base = {
        "mark": [1.0] * n, "mark_p1": [np.nan] * n, "mark_p2": [np.nan] * n, "has_prev": [False] * n,
        "na_share": [0.0] * n, "pik_share": [0.0] * n, "lien": ["first"] * n, "spread": [np.nan] * n,
        "n_peers": [0] * n, "peer_mark": [np.nan] * n, "peer_min": [np.nan] * n, "peer_na": [False] * n,
        "slip": [0.0] * n, "tail": [0.0] * n,
    }
    return pd.DataFrame({**base, **cols})


def test_features_cover_every_input_once():
    f = lv.features(_positions(mark=[0.99, 0.5]))
    assert list(f.columns) == list(lv.FEATURES)
    assert set(lv.FEATURES.values()) == set(lv.GROUPS) | {"detail", "capital"}      # tested, not used
    assert set(lv.MODELS["full"]) == set(lv.GROUPS)
    assert not f.isna().any().any()


def test_distance_below_par_is_split_into_three_stretches():
    f = lv.features(_positions(mark=[0.98, 0.90, 0.60, 1.04]))
    below = f[["below_par_0_5", "below_par_5_20", "below_par_20_up"]].sum(axis=1)
    assert np.allclose(below, [0.02, 0.10, 0.40, 0.0])
    assert np.isclose(f["above_par"].iloc[3], 0.04)


def test_a_sudden_cut_is_flagged_and_a_first_appearance_is_not_a_cut():
    f = lv.features(_positions(mark=[0.90, 0.90, 0.90], mark_p1=[0.98, 0.91, np.nan], has_prev=[True, True, True]))
    assert f["cliff_1q"].tolist() == [1.0, 0.0, 0.0]
    assert np.isclose(f["down_1q"].iloc[0], -0.08)
    assert f["new_position"].tolist() == [0.0, 0.0, 1.0]


def test_peer_inputs_are_zero_without_a_peer():
    f = lv.features(_positions(mark=[0.99, 0.99], n_peers=[0, 2], peer_mark=[np.nan, 0.90], peer_min=[np.nan, 0.85]))
    assert f.loc[0, ["has_peer", "above_peers", "below_peers", "above_lowest_peer"]].tolist() == [0, 0, 0, 0]
    assert np.isclose(f.loc[1, "above_peers"], 0.09)
    assert np.isclose(f.loc[1, "above_lowest_peer"], 0.14)


def test_a_peer_stopping_accrual_only_counts_when_the_lender_has_not():
    f = lv.features(_positions(mark=[0.9, 0.9], peer_na=[True, True], na_share=[0.0, 1.0]))
    assert f["peer_nonaccrual"].tolist() == [1.0, 0.0]


def test_fit_recovers_a_known_relationship():
    rng = np.random.default_rng(0)
    n = 40_000
    x = np.column_stack([rng.normal(size=n), rng.normal(size=n), np.ones(n)])   # third column never varies
    p = 1 / (1 + np.exp(-(-3.0 + 1.2 * x[:, 0] - 0.7 * x[:, 1])))
    y = (rng.random(n) < p).astype(float)
    beta, icpt = lv.fit_logit(x, y, np.ones(n), lam=1.0)
    assert abs(beta[0] - 1.2) < 0.1 and abs(beta[1] + 0.7) < 0.1
    assert beta[2] == 0.0
    assert abs(icpt + 3.0) < 0.15


def test_fit_stays_finite_when_the_event_is_rare_and_separable():
    rng = np.random.default_rng(1)
    n = 5_000
    x = rng.normal(size=(n, 2))
    y = (x[:, 0] > 2.3).astype(float)          # about 1% of rows, perfectly separated
    beta, icpt = lv.fit_logit(x, y, rng.uniform(1, 100, n))
    assert np.isfinite(beta).all() and np.isfinite(icpt)
    assert lv.auc(x @ beta, y > 0) > 0.99


def test_auc():
    hit = np.array([False, False, True, True])
    assert lv.auc(np.array([0.1, 0.2, 0.8, 0.9]), hit) == 1.0
    assert lv.auc(np.array([0.9, 0.8, 0.2, 0.1]), hit) == 0.0
    assert lv.auc(np.array([0.5, 0.5, 0.5, 0.5]), hit) == 0.5
    assert lv.auc(np.array([0.1, 0.2]), np.array([False, False])) is None


def test_top_tenth_and_fifths():
    score = np.arange(100, dtype=float)
    hit = score >= 95
    share, rate = lv._top_tenth(score, hit)
    assert share == 1.0 and rate == 0.5
    pred = list(np.arange(20, dtype=float))
    assert lv._spread_fifths(pred, pred) == 16.0     # mean of 16..19 less mean of 0..3
    assert lv._spread_fifths(pred[:5], pred[:5]) is None


def test_walk_forward_only_learns_from_outcomes_already_seen(monkeypatch):
    """Low marks drop in the early quarters and high marks in the last one. A fit that could see
    the last quarter's outcomes would rank it right; one that cannot ranks it backwards."""
    monkeypatch.setattr(lv, "MIN_TRAIN", 500)
    rng = np.random.default_rng(2)
    frames = []
    quarters = pd.to_datetime(["2023-03-31", "2023-06-30", "2023-09-30", "2023-12-31", "2024-03-31"])
    for i, q in enumerate(quarters):
        n = 1500
        mark = rng.uniform(0.7, 1.0, n)
        late = i == len(quarters) - 1
        risky = (mark > 0.9) if late else (mark < 0.8)
        y = np.where(risky & (rng.random(n) < 0.6), mark - 0.3, mark)
        f = _positions(mark=mark.tolist())
        f["cik"] = rng.integers(1, 30, n)
        f["issuer_norm"] = [f"b{k}" for k in range(n)]
        f["period_end"] = q
        f["qtr"] = q
        f["cost"] = 5_000_000.0
        f["y"] = y
        f["exited"] = False
        f["out_period"] = q + pd.Timedelta(days=182)
        f["out_qtr"] = (q + pd.offsets.QuarterEnd(2)).normalize()
        f["traded"] = True
        f["n_record"] = 0
        frames.append(f)
    res = lv.walk_forward(pd.concat(frames, ignore_index=True), log=lambda *_: None)
    per = res["periods"]
    full = per[per["model"] == "full"].set_index("qtr")
    assert quarters[0] not in full.index and quarters[1] not in full.index     # nothing observed yet
    assert full.loc[quarters[3], "auc"] > 0.7
    assert full.loc[quarters[4], "auc"] < 0.4
    assert (full["n_train"].diff().dropna() > 0).all()
    preds = res["predictions"]
    assert preds["drop_chance"].between(0, 1).all()
    assert preds["pred_mark"].between(0, lv.MAX_MARK).all()
