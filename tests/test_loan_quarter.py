"""The misread-value guard of signals.loan_quarter, on a small in-memory database."""
import duckdb
import pytest

from soi.signals.bdc_rollup import build_loan_quarter

ROWS = [
    # loan, quarter, is_debt, cost, fair value
    ("dip", "2024-06-30", True, 100.0, 100.0), ("dip", "2024-09-30", True, 100.0, 1.0), ("dip", "2024-12-31", True, 100.0, 97.0),
    ("restructured", "2024-06-30", True, 100.0, 95.0), ("restructured", "2024-09-30", True, 100.0, 45.0),
    ("restructured", "2024-12-31", True, 20.0, 20.0),
    ("new", "2024-09-30", True, 50.0, 1.0), ("new", "2024-12-31", True, 50.0, 49.5),
    ("equity", "2024-06-30", False, 10.0, 10.0), ("equity", "2024-09-30", False, 10.0, 3.0), ("equity", "2024-12-31", False, 10.0, 10.0),
    ("newest", "2024-09-30", True, 30.0, 30.0), ("newest", "2024-12-31", True, 30.0, 12.0),
]


@pytest.fixture()
def con():
    c = duckdb.connect(":memory:")
    c.execute("CREATE SCHEMA core; CREATE SCHEMA signals")
    c.execute("""CREATE TABLE core.loan_history (loan_id VARCHAR, cik BIGINT, period_end DATE, adsh VARCHAR, is_debt BOOLEAN,
                 cost DOUBLE, fair_value DOUBLE, mark DOUBLE, fv_to_principal DOUBLE, nonaccrual_flag BOOLEAN, pik_flag BOOLEAN,
                 pik_rate DOUBLE, spread DOUBLE, rate DOUBLE, maturity DATE, instrument_type VARCHAR)""")
    c.execute("CREATE TABLE core.reconciliation (cik BIGINT, period_end DATE, adsh VARCHAR, coverage DOUBLE, override_note VARCHAR)")
    for loan, q, debt, cost, fv in ROWS:
        c.execute("INSERT INTO core.loan_history VALUES (?, 1, ?::DATE, 'a', ?, ?, ?, ?, ?, FALSE, FALSE, NULL, 0.05, NULL, NULL, ?)",
                  [loan, q, debt, cost, fv, fv / cost, fv / cost, "first_lien" if debt else "equity"])
    build_loan_quarter(c)
    return c


def _row(con, loan, quarter):
    cols = ["fair_value", "mark", "value_misread", "fair_value_filed", "prev_mark", "mark_chg", "crossed_below_95", "mark_bucket"]
    r = con.execute(f"SELECT {', '.join(cols)} FROM signals.loan_quarter WHERE loan_id = ? AND period_end = ?::DATE", [loan, quarter]).fetchone()
    return dict(zip(cols, r))


def test_a_value_that_collapses_for_one_quarter_and_is_back_is_no_value(con):
    r = _row(con, "dip", "2024-09-30")
    assert r["value_misread"] and r["fair_value"] is None and r["mark"] is None and r["mark_bucket"] is None
    assert r["fair_value_filed"] == 1.0


def test_the_quarter_after_is_compared_with_the_quarter_before(con):
    r = _row(con, "dip", "2024-12-31")
    assert not r["value_misread"] and r["prev_mark"] == pytest.approx(1.0) and r["mark_chg"] == pytest.approx(-0.03)
    assert not r["crossed_below_95"]


def test_a_new_position_can_be_misread_too(con):
    assert _row(con, "new", "2024-09-30")["value_misread"]


def test_a_collapse_followed_by_a_restructuring_is_real(con):
    r = _row(con, "restructured", "2024-09-30")
    assert not r["value_misread"] and r["mark"] == pytest.approx(0.45) and r["crossed_below_95"]


def test_equity_and_the_newest_quarter_are_left_alone(con):
    assert not _row(con, "equity", "2024-09-30")["value_misread"]
    r = _row(con, "newest", "2024-12-31")
    assert not r["value_misread"] and r["mark"] == pytest.approx(0.4)
