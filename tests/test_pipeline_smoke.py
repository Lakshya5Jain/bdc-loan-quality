"""Smoke checks against the built DuckDB file (skipped when it does not exist)."""
import pytest

from soi.config import settings
from soi.db import connect, table_exists

pytestmark = pytest.mark.skipif(not settings.db_path.exists(), reason="data/soi.duckdb not built")


@pytest.fixture(scope="module")
def con():
    c = connect(read_only=True)
    yield c
    c.close()


def test_core_tables_exist(con):
    for schema, table in [("core", "holdings"), ("core", "loans"), ("core", "loan_history"),
                          ("signals", "bdc_quarter"), ("core", "reconciliation")]:
        assert table_exists(con, schema, table), f"{schema}.{table} missing"


def test_holdings_unique_per_period(con):
    dup = con.execute(
        "SELECT count(*) FROM (SELECT cik, period_end, identifier, legal_entity, count(*) c "
        "FROM core.holdings GROUP BY 1,2,3,4 HAVING c > 1)"
    ).fetchone()[0]
    assert dup == 0


def test_one_filing_per_bdc_period(con):
    dup = con.execute(
        "SELECT count(*) FROM (SELECT cik, period_end, count(DISTINCT adsh) c FROM core.holdings "
        "GROUP BY 1,2 HAVING c > 1)"
    ).fetchone()[0]
    assert dup == 0


def test_large_bdcs_reconcile(con):
    rows = con.execute(
        """
        SELECT m.ticker, r.coverage FROM core.reconciliation r JOIN ref.bdc_master m USING (cik)
        WHERE m.ticker IN ('ARCC','BXSL','GBDC','MAIN','OBDC')
          AND r.period_end = (SELECT max(period_end) FROM core.reconciliation r2 WHERE r2.cik = r.cik)
        """
    ).fetchall()
    assert rows, "expected the big public BDCs to be present"
    for ticker, cov in rows:
        assert cov is not None and 0.95 <= cov <= 1.05, (ticker, cov)


def test_loan_history_matches_holdings(con):
    a = con.execute("SELECT count(*) FROM core.holdings").fetchone()[0]
    b = con.execute("SELECT count(*) FROM core.loan_history").fetchone()[0]
    assert a == b


def test_loan_ids_stable_within_bdc(con):
    bad = con.execute(
        "SELECT count(*) FROM (SELECT loan_id, count(DISTINCT cik) c FROM core.loan_history GROUP BY 1 HAVING c > 1)"
    ).fetchone()[0]
    assert bad == 0


def test_heading_rows_not_in_holdings(con):
    # Space-separated hierarchies ("Debt Investments Healthcare ...") leaked sector headings
    # into holdings; a heading is a word-boundary prefix of >= 2 other rows in the same period.
    n = con.execute(
        """
        SELECT count(*) FROM (
            SELECT p.cik, p.period_end, p.identifier, count(*) AS n_child
            FROM core.holdings p JOIN core.holdings c
              ON c.cik = p.cik AND c.period_end = p.period_end AND c.identifier <> p.identifier
             AND starts_with(c.identifier, p.identifier || ' ')
            WHERE p.cik IN (1786108, 1508655)  -- Trinity, Sixth Street
            GROUP BY 1, 2, 3 HAVING count(*) >= 2
        )
        """
    ).fetchone()[0]
    assert n == 0


def test_no_holding_exceeds_reported_total(con):
    bad = con.execute(
        """
        SELECT count(*) FROM core.holdings h JOIN core.reconciliation r USING (cik, period_end)
        WHERE r.total_fv > 0 AND h.fair_value > 1.05 * r.total_fv
        """
    ).fetchone()[0]
    assert bad == 0


def test_reconciliation_rate(con):
    ok, n = con.execute(
        "SELECT count(*) FILTER (WHERE coverage BETWEEN 0.9 AND 1.1 OR override_note IS NOT NULL), "
        "count(*) FROM core.reconciliation"
    ).fetchone()
    assert ok / n >= 0.8, (ok, n)


def test_public_bdc_reconciliation_rate(con):
    ok, n = con.execute(
        """
        SELECT count(*) FILTER (WHERE coverage BETWEEN 0.9 AND 1.1 OR override_note IS NOT NULL), count(*)
        FROM core.reconciliation r JOIN ref.bdc_master m USING (cik) WHERE m.is_public
        """
    ).fetchone()
    assert ok / n >= 0.95, (ok, n)


def test_member_axis_filers_have_history(con):
    # These public BDCs tag holdings as axis-member combinations rather than the typed
    # identifier axis; before member-axis extraction they had 5-8 periods each.
    rows = con.execute(
        """
        SELECT m.ticker, count(DISTINCT h.period_end) FROM ref.bdc_master m
        JOIN core.holdings h USING (cik)
        WHERE m.ticker IN ('HRZN', 'KBDC', 'OXSQ', 'PFX', 'PSBD', 'SAR', 'TPVG', 'NSLR')
        GROUP BY 1
        """
    ).fetchall()
    assert len(rows) == 8, rows
    assert all(n >= 12 for _, n in rows), rows


def test_no_phantom_periods(con):
    # A period sourced from another filing's prior-period comparatives with a handful of rows
    # (affiliate roll-forward tables) must not survive as a BDC-period.
    bad = con.execute(
        """
        WITH mx AS (SELECT cik, max(n_holdings) AS mx FROM core.reconciliation GROUP BY 1)
        SELECT count(*) FROM core.reconciliation r JOIN mx USING (cik)
        JOIN core.period_source ps USING (cik, period_end)
        WHERE ps.period <> r.period_end AND r.n_holdings < 0.1 * mx.mx AND mx.mx >= 50
        """
    ).fetchone()[0]
    assert bad == 0


def test_foreign_currency_facts_not_double_counted(con):
    # TSLX tags the local-currency par of European loans as a second fair value fact.
    cov = con.execute(
        """
        SELECT r.coverage FROM core.reconciliation r JOIN ref.bdc_master m USING (cik)
        WHERE m.ticker = 'TSLX' ORDER BY r.period_end DESC LIMIT 1
        """
    ).fetchone()[0]
    assert 0.98 <= cov <= 1.02, cov


def test_gsbd_recent_periods_reconcile(con):
    # The bulk data misses 8-12% of GSBD's rows since 2025; `soi ixfacts` fills them from the filing.
    rows = con.execute(
        """
        SELECT period_end, coverage FROM core.reconciliation r JOIN ref.bdc_master m USING (cik)
        WHERE m.ticker = 'GSBD' AND period_end >= DATE '2025-03-31'
        """
    ).fetchall()
    assert rows and all(c >= 0.95 for _, c in rows), rows


def test_loan_links_survive_format_changes(con):
    # share of holdings in a trusted period that continue a loan seen in the previous trusted period
    share, n = con.execute(
        """
        WITH ok AS (SELECT cik, period_end FROM core.reconciliation
                    WHERE coverage BETWEEN 0.9 AND 1.1 OR override_note IS NOT NULL),
        per AS (SELECT cik, period_end, lag(period_end) OVER (PARTITION BY cik ORDER BY period_end) AS prev FROM ok)
        SELECT avg((l.first_period < p.period_end)::INT), count(*)
        FROM per p JOIN core.loan_history h USING (cik, period_end) JOIN core.loans l USING (loan_id)
        JOIN ref.bdc_master m USING (cik) WHERE m.is_public AND p.prev IS NOT NULL
        """
    ).fetchone()
    assert share >= 0.75, (share, n)


def test_quality_score_for_every_sizeable_public_bdc(con):
    missing = con.execute(
        """
        SELECT ticker FROM signals.bdc_latest
        WHERE is_public AND data_ok AND n_debt >= 30 AND quality_score IS NULL
          AND period_end >= (SELECT max(period_end) FROM core.holdings) - INTERVAL 200 DAY
        """
    ).fetchall()
    assert missing == [], missing


def test_debt_rates_are_rates(con):
    bad = con.execute(
        """
        SELECT avg((rate NOT BETWEEN 0.01 AND 0.30)::INT) FROM core.holdings h
        JOIN signals.bdc_latest l USING (cik, period_end)
        WHERE l.is_public AND h.is_debt AND h.rate IS NOT NULL
        """
    ).fetchone()[0]
    assert bad < 0.02, bad


def test_fundamentals_cover_public_bdcs(con):
    n, nii, lev = con.execute(
        """
        SELECT count(*), count(f.nii), count(f.leverage)
        FROM signals.bdc_fundamentals f JOIN signals.bdc_latest l USING (cik, period_end) WHERE l.is_public
        """
    ).fetchone()
    assert nii >= 0.9 * n and lev >= 0.8 * n, (n, nii, lev)


def test_backtest_tables(con):
    n_dates, n_signals = con.execute(
        "SELECT count(DISTINCT rebal_date), count(DISTINCT signal) FROM signals.bt_periods"
    ).fetchone()
    assert n_dates >= 12 and n_signals >= 20, (n_dates, n_signals)
    # no forward return may be measured before the filing was public
    leak = con.execute("SELECT count(*) FROM signals.bt_universe WHERE filed > rebal_date").fetchone()[0]
    assert leak == 0
    leak = con.execute("SELECT count(*) FROM signals.bt_event_universe WHERE filed >= entry_date").fetchone()[0]
    assert leak == 0


def test_event_backtest_buckets_and_benchmark(con):
    # every filing sits in a calendar-quarter bucket (Saratoga's May quarter joins June)
    bad = con.execute(
        "SELECT count(*) FROM signals.bt_event_universe WHERE extract(month FROM qtr) NOT IN (3, 6, 9, 12)"
    ).fetchone()[0]
    assert bad == 0
    assert con.execute("SELECT count(*) FROM signals.bt_event_universe WHERE ticker = 'SAR'").fetchone()[0] >= 8
    # the benchmark is the tradable universe, never a handful of names
    n_min = con.execute("SELECT min(n_bench) FROM signals.bt_event_universe").fetchone()[0]
    assert n_min >= 12, n_min


def test_live_book_skips_missing_inputs(con):
    # a missing input is NULL, not ranked as the best; health averages what exists
    rows = con.execute(
        """
        SELECT ticker, nav_chg_4q, nav_chg_4q_rank, n_inputs, health,
               pct_debt_below_90_rank, pct_debt_below_95_rank, debt_mark_rank
        FROM signals.strategy_latest
        """
    ).fetchall()
    assert rows
    for t, nav, nav_r, n_in, health, r90, r95, rmk in rows:
        if nav is None:
            assert nav_r is None, t
        assert n_in >= 2, t
        parts = [x for x in ((1 - r90) if r90 is not None else None, (1 - r95) if r95 is not None else None, rmk, nav_r)
                 if x is not None]
        assert abs(health - sum(parts) / len(parts)) < 1e-9, t
    ranks = con.execute(
        "SELECT min(pct_debt_below_90_rank), max(pct_debt_below_90_rank) FROM signals.strategy_latest"
    ).fetchone()
    assert ranks == (0.0, 1.0), ranks


def test_nav_change_is_one_year_apart(con):
    # nav_chg_4q compares with the quarter about a year earlier by date, not four rows back
    bad = con.execute(
        """
        WITH f AS (
            SELECT f.cik, f.period_end, f.nav_chg_4q, f.nav_per_share,
                   (SELECT x.nav_per_share FROM signals.bdc_fundamentals x WHERE x.cik = f.cik
                      AND x.period_end BETWEEN f.period_end - INTERVAL 385 DAY AND f.period_end - INTERVAL 345 DAY
                    ORDER BY x.period_end DESC LIMIT 1) AS nav_1y
            FROM signals.bdc_fundamentals f
        )
        SELECT count(*) FROM f
        WHERE nav_chg_4q IS NOT NULL AND (nav_1y IS NULL OR abs(nav_per_share / nav_1y - 1 - nav_chg_4q) > 1e-9)
        """
    ).fetchone()[0]
    assert bad == 0


def test_stale_marks_tables(con):
    # every shared unit has two or more lenders and a non-negative gap between them
    bad = con.execute(
        "SELECT count(*) FROM signals.stale_borrowers WHERE n_bdcs < 2 OR gap < 0 OR gap <> high_mark - low_mark"
    ).fetchone()[0]
    assert bad == 0
    # a BDC's shared cost never exceeds its debt cost; the two shares add to one
    bad = con.execute(
        """
        SELECT count(*) FROM signals.stale_bdc
        WHERE shared_cost > debt_cost * 1.000001
           OR abs(shared_cost_share + no_second_opinion_share - 1) > 1e-9
           OR (n_shared > 0 AND generosity IS NULL)
        """
    ).fetchone()[0]
    assert bad == 0
    # generosity is own mark minus the peers' mark on the same loans, so it is bounded
    lo, hi = con.execute("SELECT min(generosity), max(generosity) FROM signals.stale_bdc").fetchone()
    assert -1 <= lo and hi <= 1, (lo, hi)
    # the test has both outcomes at both horizons, and the periods behind each summary row
    outcomes = {r[0] for r in con.execute("SELECT outcome FROM signals.stale_test_summary").fetchall()}
    assert outcomes == {"nav_chg_fwd1", "nav_chg_fwd2", "b90_chg_fwd1", "b90_chg_fwd2"}
    n = con.execute(
        "SELECT count(*) FROM signals.stale_test_summary s WHERE n_quarters <> "
        "(SELECT count(*) FROM signals.stale_test_periods p WHERE p.outcome = s.outcome)"
    ).fetchone()[0]
    assert n == 0
    # the existing cross-lender tables are untouched by the new step
    assert con.execute("SELECT count(*) FROM signals.bdc_generosity").fetchone()[0] > 0


def test_strategy_lab_tables(con):
    # the baseline variant must reproduce the default strategy quarter for quarter
    bad = con.execute(
        """
        SELECT count(*) FROM signals.lab_variant_periods v
        JOIN signals.strategy_periods p ON p.period_end = v.qtr
        WHERE v.variant = 'default_4'
          AND (abs(v.spread_gross - p.spread) > 1e-9 OR v.n_names <> p.n_names OR v.longs <> p.longs OR v.shorts <> p.shorts)
        """
    ).fetchone()[0]
    assert bad == 0
    n_base, n_def = con.execute(
        "SELECT (SELECT count(*) FROM signals.lab_variant_periods WHERE variant = 'default_4'), "
        "(SELECT count(*) FROM signals.strategy_periods)"
    ).fetchone()
    assert n_base == n_def
    # a higher floor never holds a name below it; net is gross less both costs
    bad = con.execute(
        """
        SELECT count(*) FROM signals.lab_variant_periods
        WHERE abs(spread_net - (spread_gross - trading_cost - borrow_cost)) > 1e-9
           OR borrow_cost < 0 OR turnover < 0 OR turnover > 1
        """
    ).fetchone()[0]
    assert bad == 0
    floors = dict(con.execute("SELECT variant, floor FROM signals.lab_variant_summary").fetchall())
    assert floors["floor_5m"] == 5_000_000 and floors["default_4"] == 100_000
    # walk-forward loan score: every fit uses only outcomes known before the scoring quarter
    bad = con.execute(
        """
        SELECT count(*) FROM signals.lab_risk_wf r
        WHERE fit_qtr < period_end - INTERVAL 100 DAY OR wavg_risk_wf < 0 OR wavg_risk_wf > 100
           OR pct_risk_hi_wf < 0 OR pct_risk_hi_wf > 1
        """
    ).fetchone()[0]
    assert bad == 0
    assert con.execute("SELECT count(DISTINCT fit_qtr) FROM signals.lab_risk_fits").fetchone()[0] >= 8
    # live books: the large-cap book is a subset of the live ranking at the $5m floor
    bad = con.execute(
        "SELECT count(*) FROM signals.lab_book_largecap WHERE dollar_vol < 5000000 "
        "OR cik NOT IN (SELECT cik FROM signals.strategy_latest)"
    ).fetchone()[0]
    assert bad == 0
    # existing strategy tables untouched
    assert con.execute("SELECT quarters_won FROM signals.strategy_summary").fetchone()[0] >= 1


def test_forced_seller_tables(con):
    bad = con.execute(
        """
        SELECT count(*) FROM signals.forced_seller
        WHERE (coverage IS NOT NULL AND (coverage < 1.2 OR coverage > 6))
           OR (coverage IS NOT NULL AND abs(distance_pts - (coverage - 1.5) * 100) > 1e-9)
           OR (flagged AND NOT (near_limit AND b90_up_2q))
           OR (exit_loss_fwd2 IS NOT NULL AND exit_loss_fwd2 < 0)
        """
    ).fetchone()[0]
    assert bad == 0
    n, n_cov = con.execute("SELECT count(*), count(coverage) FROM signals.forced_seller").fetchone()
    assert n > 0 and n_cov / n > 0.6, (n, n_cov)
    tests = con.execute("SELECT comparison, ci_lo, ci_hi, diff FROM signals.forced_seller_test").fetchall()
    assert tests
    for _, lo, hi, d in tests:
        assert lo <= d <= hi


def test_neighbor_tables(con):
    # events are transitions: above 0.90 and accruing the quarter before, bad at the event
    bad = con.execute(
        "SELECT count(*) FROM signals.nbr_events WHERE prior_mark < 0.90 OR NOT (event_mark < 0.90 OR event_nonaccrual)"
    ).fetchone()[0]
    assert bad == 0
    # neighbours are near par at the event quarter, ranked 1..10, never the event borrower itself
    bad = con.execute(
        """
        SELECT count(*) FROM signals.nbr_pairs
        WHERE neighbor_mark_t < 0.97 OR rank < 1 OR rank > 10 OR neighbor_key = borrower_key
           OR (NOT is_control AND distance IS NULL)
        """
    ).fetchone()[0]
    assert bad == 0
    # a hit means the neighbour was seen below 0.95 within the window, and is therefore observed
    bad = con.execute("SELECT count(*) FROM signals.nbr_pairs WHERE hit AND NOT observed").fetchone()[0]
    assert bad == 0
    t = con.execute(
        "SELECT n_events, neighbor_hit_rate, control_hit_rate, ci_lo, ci_hi, diff FROM signals.nbr_test WHERE group_name = 'all events'"
    ).fetchone()
    assert t and t[0] >= 200 and 0 <= t[1] <= 1 and 0 <= t[2] <= 1 and t[3] <= t[5] <= t[4]
    assert con.execute("SELECT count(*) FROM signals.nbr_watchlist").fetchone()[0] > 0


def test_nav_per_share_is_on_one_share_basis(con):
    # Gladstone Capital (2024) and MSC Income (2025) did 1-for-2 reverse splits: a period that no
    # later filing restated must not sit at half the level of its neighbours
    rows = con.execute(
        """
        SELECT m.ticker, f.period_end, f.nav_per_share,
               lag(f.nav_per_share) OVER (PARTITION BY f.cik ORDER BY f.period_end) AS prev
        FROM signals.bdc_fundamentals f JOIN ref.bdc_master m USING (cik)
        WHERE m.ticker IN ('GLAD', 'MSIF') AND f.nav_per_share IS NOT NULL
        """
    ).fetchall()
    assert rows
    bad = [(t, p, n, pv) for t, p, n, pv in rows if pv and abs(n / pv - 1) > 0.25]
    assert not bad, bad


def test_tranche_counters_do_not_break_loan_histories(con):
    # CION reworded its identifiers in Q2 2026 ("Type | Issuer 1"); its loans must still link to Q1
    new_share = con.execute(
        """
        SELECT q.new_debt_cost / nullif(q.debt_cost, 0)
        FROM signals.bdc_quarter q JOIN ref.bdc_master m USING (cik)
        WHERE m.ticker = 'CION' AND q.period_end = DATE '2026-06-30'
        """
    ).fetchone()[0]
    assert new_share < 0.35, new_share
    # no borrower name ends in a legal form followed by a tranche counter
    n = con.execute(
        r"SELECT count(*) FROM core.holdings WHERE regexp_matches(issuer_name, '(?i)\b(inc|llc|corp|ltd)\.? \d{1,3}$')"
    ).fetchone()[0]
    assert n == 0, n


def test_fund_and_jv_interests_are_not_loans(con):
    # FS KKR's $2bn interest in Credit Opportunities Partners JV was counted as a loan marked at
    # 0.86: eleven points of "debt below 90" in every quarter since 2023
    rows = con.execute(
        """
        SELECT h.period_end, h.instrument_type, h.is_debt
        FROM core.holdings h JOIN ref.bdc_master m USING (cik)
        WHERE m.ticker = 'FSK' AND h.period_end >= DATE '2023-03-31'
          AND h.identifier ILIKE 'Credit Opportunities Partners JV%'
        """
    ).fetchall()
    assert len(rows) >= 14, len(rows)
    assert all(itype == "fund" and not is_debt for _, itype, is_debt in rows), rows
    n = con.execute(
        "SELECT count(*) FROM core.holdings WHERE instrument_type = 'fund' AND is_debt AND maturity IS NULL"
    ).fetchone()[0]
    assert n == 0, n


def test_schedules_do_not_shrink_for_one_quarter(con):
    # the group search fits the reported total; a schedule that loses a third of its rows for one
    # quarter and gets them back is the search dropping real rows (Trinity, FS KKR, Sixth Street)
    rows = con.execute(
        """
        WITH r AS (
            SELECT m.ticker, r.period_end, r.n_holdings AS n,
                   lag(r.n_holdings) OVER w AS prev, lead(r.n_holdings) OVER w AS next
            FROM core.reconciliation r JOIN ref.bdc_master m USING (cik)
            WHERE m.ticker IN ('TRIN','FSK','OCSL','TSLX','MFIC','CION','SLRC','BCSF','CCAP','HTGC','ARCC','GBDC')
              AND r.period_end >= DATE '2023-03-31'
            WINDOW w AS (PARTITION BY r.cik ORDER BY r.period_end)
        )
        SELECT ticker, period_end, prev, n, next FROM r WHERE n < 0.7 * prev AND n < 0.7 * next
        """
    ).fetchall()
    assert not rows, rows


def test_fs_kkr_detail_matches_the_gross_total(con):
    # loans are listed at full commitment and the unfunded part is netted per category: the detail
    # reconciles to the reported total plus the unfunded members, with no rows dropped to fit
    rows = con.execute(
        """
        SELECT r.period_end, r.coverage FROM core.reconciliation r JOIN ref.bdc_master m USING (cik)
        WHERE m.ticker = 'FSK' AND r.period_end >= DATE '2023-03-31'
        """
    ).fetchall()
    assert rows
    bad = [(p, c) for p, c in rows if c is None or not 0.99 <= c <= 1.01]
    assert not bad, bad


def test_split_facts_are_merged(con):
    # FS KKR, Q1 2026: fair value tagged on "AVE Holdings I Corp | ..." and cost and par on
    # "AVE Holdings I Corp (fka Amerivet Partners Management Inc) | ..."
    rows = con.execute(
        """
        SELECT h.identifier, h.cost, h.fair_value
        FROM core.holdings h JOIN ref.bdc_master m USING (cik)
        WHERE m.ticker = 'FSK' AND h.period_end = DATE '2026-03-31' AND h.identifier ILIKE 'AVE Holdings%'
        """
    ).fetchall()
    assert rows
    assert all(cost is not None and fv is not None for _, cost, fv in rows), rows


def test_cost_is_read_from_filer_made_tags(con):
    # Saratoga tagged cost as "Cost" for six quarters and MidCap as "InvestmentOwnedAtCostCredit"
    # in its 10-K for March 2023: without them the quarter has fair values and not one mark
    rows = con.execute(
        """
        SELECT m.ticker, q.period_end, q.n_debt, q.n_debt_marked
        FROM signals.bdc_quarter q JOIN ref.bdc_master m USING (cik)
        WHERE (m.ticker = 'SAR' AND q.period_end BETWEEN DATE '2023-05-31' AND DATE '2024-08-31')
           OR (m.ticker = 'MFIC' AND q.period_end = DATE '2023-03-31')
        """
    ).fetchall()
    assert len(rows) >= 7, rows
    bad = [r for r in rows if r[3] < 0.9 * r[2]]
    assert not bad, bad


def test_average_debt_mark_is_plausible(con):
    # a mark needs cost and fair value on the same loans: Portman Ridge showed 0.51 for a quarter
    # and PennantPark 1.24 when loans with only one of the two were counted on one side
    rows = con.execute(
        """
        SELECT m.ticker, q.period_end, q.debt_mark
        FROM signals.bdc_quarter q JOIN ref.bdc_master m USING (cik)
        WHERE m.is_public AND q.data_ok AND q.n_debt_marked >= 30 AND q.period_end >= DATE '2022-06-30'
          AND q.total_fv > 50e6   -- Firsthand Technology Value Fund's notes really are worth nothing
        """
    ).fetchall()
    assert rows
    bad = [r for r in rows if not 0.55 <= r[2] <= 1.06]
    assert not bad, bad


def test_written_off_loans_count_as_zero(con):
    # Fidus's Virtex second lien: cost $10.9m, a dash for fair value, and a schedule that adds up
    # to the reported total without it
    rows = con.execute(
        """
        SELECT h.period_end, h.fair_value, h.mark
        FROM core.holdings h JOIN ref.bdc_master m USING (cik)
        WHERE m.ticker = 'FDUS' AND h.period_end >= DATE '2026-03-31' AND h.identifier ILIKE '%Virtex Enterprises%'
          AND h.is_debt AND h.cost > 5e6
        """
    ).fetchall()
    assert rows
    assert all(fv == 0 and mark == 0 for _, fv, mark in rows), rows


def test_cash_lines_outside_total_investments_are_not_holdings(con):
    # Morgan Stanley Direct Lending and Blackstone Secured Lending end the schedule with cash
    # equivalents that total investments exclude: 1.3-1.9% over, exact once that one line goes
    rows = con.execute(
        """
        SELECT m.ticker, r.period_end, r.coverage
        FROM core.reconciliation r JOIN ref.bdc_master m USING (cik)
        WHERE (m.ticker = 'MSDL' AND r.period_end IN (DATE '2024-12-31', DATE '2025-03-31'))
           OR (m.ticker = 'BXSL' AND r.period_end = DATE '2023-06-30')
        """
    ).fetchall()
    assert len(rows) == 3, rows
    bad = [r for r in rows if not 0.999 <= r[2] <= 1.001]
    assert not bad, bad


def test_issuer_totals_beside_typed_tranches_are_not_counted_twice(con):
    # MidCap's 10-KT tags each issuer's tranches on the type axis and the issuer's total on the
    # identifier alone: March 2022 was 205% of the reported total
    cov, n = con.execute(
        """
        SELECT r.coverage, r.n_holdings FROM core.reconciliation r JOIN ref.bdc_master m USING (cik)
        WHERE m.ticker = 'MFIC' AND r.period_end = DATE '2022-03-31'
        """
    ).fetchone()
    assert 0.98 <= cov <= 1.02 and n >= 250, (cov, n)


def test_roll_forward_tables_are_not_periods(con):
    # Main Street's 10-Q for June 2023 carries June 2022 fair values of its control and affiliate
    # investments only (no cost): half a portfolio that was shown as a quarter
    n = con.execute(
        """
        SELECT count(*) FROM core.reconciliation r JOIN ref.bdc_master m USING (cik)
        WHERE m.ticker = 'MAIN' AND r.period_end = DATE '2022-06-30'
        """
    ).fetchone()[0]
    assert n == 0


def test_affiliate_table_lines_under_an_old_name_are_not_holdings(con):
    # Main Street: "Johnson Downie Opco" ($21.5m, no cost) repeats CenterPeak Holdings' loan
    rows = con.execute(
        """
        SELECT r.period_end, r.coverage FROM core.reconciliation r JOIN ref.bdc_master m USING (cik)
        WHERE m.ticker = 'MAIN' AND r.period_end BETWEEN DATE '2024-09-30' AND DATE '2025-12-31'
        """
    ).fetchall()
    assert len(rows) == 6, rows
    bad = [r for r in rows if not 0.998 <= r[1] <= 1.002]
    assert not bad, bad
    n = con.execute(
        """
        SELECT count(*) FROM core.holdings h JOIN ref.bdc_master m USING (cik)
        WHERE m.ticker = 'MAIN' AND h.period_end >= DATE '2024-09-30' AND h.identifier ILIKE 'Johnson Downie%'
          AND h.cost IS NULL
        """
    ).fetchone()[0]
    assert n == 0


def test_loans_to_companies_called_total_are_kept(con):
    # "Total Vision LLC" (Goldman Sachs BDC), "Total Safety U.S. Inc." (Barings): loans, not totals
    rows = con.execute(
        """
        SELECT m.ticker, h.period_end, count(*)
        FROM core.holdings h JOIN ref.bdc_master m USING (cik)
        WHERE (m.ticker = 'GSBD' AND h.period_end IN (DATE '2024-09-30', DATE '2024-12-31', DATE '2025-03-31')
               AND h.identifier ILIKE '%Total Vision LLC%' AND h.is_debt)
           OR (m.ticker = 'BBDC' AND h.period_end = DATE '2023-12-31' AND h.identifier ILIKE 'Total Safety%')
        GROUP BY 1, 2
        """
    ).fetchall()
    assert len(rows) == 4, rows


def test_joint_venture_loans_outside_their_schedule_are_not_holdings(con):
    # WhiteHorse, Q2 2026: three of its joint venture's loans (Smalto, Meta Buyer, Cennox) carry
    # neither par nor the venture's tags; the schedule was 2% over the reported total
    cov = con.execute(
        """
        SELECT r.coverage FROM core.reconciliation r JOIN ref.bdc_master m USING (cik)
        WHERE m.ticker = 'WHF' AND r.period_end = DATE '2026-06-30'
        """
    ).fetchone()[0]
    assert 0.998 <= cov <= 1.002, cov
    n = con.execute(
        """
        SELECT count(*) FROM core.holdings h JOIN ref.bdc_master m USING (cik)
        WHERE m.ticker = 'WHF' AND h.period_end = DATE '2026-06-30'
          AND (h.identifier ILIKE 'Smalto%' OR h.identifier ILIKE 'Cennox%')
        """
    ).fetchone()[0]
    assert n == 0


def test_thousandfold_unit_errors_on_small_rows_are_scaled(con):
    # Runway Growth, June 2025: a $48k warrant tagged as $48m, warrant cost of $1.75bn
    cov, = con.execute(
        """
        SELECT r.coverage FROM core.reconciliation r JOIN ref.bdc_master m USING (cik)
        WHERE m.ticker = 'RWAY' AND r.period_end = DATE '2025-06-30'
        """
    ).fetchone()
    assert 0.99 <= cov <= 1.01, cov
    worst = con.execute(
        """
        SELECT max(h.cost) FROM core.holdings h JOIN ref.bdc_master m USING (cik)
        WHERE m.ticker = 'RWAY' AND h.period_end = DATE '2025-06-30' AND NOT h.is_debt
        """
    ).fetchone()[0]
    assert worst < 100e6, worst


def test_merged_away_bdcs_are_in_the_backtest_and_never_in_the_live_book(con):
    # Yahoo drops a ticker when it is delisted: without these the test would be run on the survivors
    if not table_exists(con, "ref", "former_tickers"):
        pytest.skip("ref.former_tickers not built")
    priced = dict(con.execute(
        "SELECT f.ticker, max(p.date) = f.last_trade FROM ref.former_tickers f "
        "JOIN market.prices p USING (ticker) GROUP BY f.ticker, f.last_trade"
    ).fetchall())
    if not priced:
        pytest.skip("no prices for merged-away tickers (TIINGO_API_KEY not set)")
    assert all(priced.values()), priced
    tested = {r[0] for r in con.execute(
        "SELECT DISTINCT u.ticker FROM signals.bt_event_universe u JOIN ref.former_tickers f USING (cik)"
    ).fetchall()}
    assert {"BKCC", "LRFC", "MRCC"} <= tested, tested
    # held to the last trading day, never beyond it, and never a position of a few days
    bad = con.execute(
        """
        SELECT count(*) FROM signals.bt_event_universe u JOIN ref.former_tickers f USING (cik)
        WHERE u.exit_date > f.last_trade OR u.hold_days < 20
        """
    ).fetchone()[0]
    assert bad == 0
    # nothing about today shows them as tradable
    assert con.execute(
        "SELECT count(*) FROM signals.strategy_latest s JOIN ref.former_tickers f USING (cik)"
    ).fetchone()[0] == 0
    assert con.execute(
        "SELECT count(*) FROM ref.bdc_master m JOIN ref.former_tickers f USING (cik) WHERE m.is_public"
    ).fetchone()[0] == 0


def test_loan_value_tables(con):
    if not table_exists(con, "signals", "lv_predictions"):
        pytest.skip("loan value not built (uv run soi build loanvalue)")
    # positions are real-sized loans with a plausible mark, one row per lender, borrower, lien group and period
    bad, dup = con.execute(
        "SELECT count(*) FILTER (WHERE cost < 1000000 OR mark NOT BETWEEN 0 AND 1.3), "
        "count(*) - count(DISTINCT (cik, issuer_norm, lien, period_end)) FROM signals.lv_positions"
    ).fetchone()
    assert bad == 0 and dup == 0
    n, out_of_range = con.execute(
        "SELECT count(*), count(*) FILTER (WHERE drop_chance NOT BETWEEN 0 AND 1 OR pred_mark NOT BETWEEN 0 AND 1.3 "
        "OR pred_change IS NULL) FROM signals.lv_predictions"
    ).fetchone()
    assert n > 100_000 and out_of_range == 0
    # a tested position's outcome lies after the quarter it was scored in; the newest positions have none yet
    early = con.execute(
        "SELECT count(*) FROM signals.lv_predictions WHERE fit = 'walk-forward' AND out_period <= period_end"
    ).fetchone()[0]
    assert early == 0
    open_with_outcome = con.execute(
        "SELECT count(*) FROM signals.lv_predictions WHERE fit = 'latest' AND actual_change IS NOT NULL"
    ).fetchone()[0]
    assert open_with_outcome == 0
    # on later quarters the estimate ranks positions better than the mark alone, at both horizons
    rows = {(h, m): a for h, m, a in con.execute(
        "SELECT horizon, model, auc FROM signals.lv_test_summary WHERE model IN ('bucket', 'full')").fetchall()}
    for h in ("1y", "6m"):
        assert rows[(h, "full")] > rows[(h, "bucket")] + 0.03
    # the riskier a tenth is scored, the more of it dropped
    cal = con.execute(
        "SELECT actual_drop_rate FROM signals.lv_calibration WHERE horizon = '1y' ORDER BY tenth").fetchall()
    assert cal[-1][0] > 5 * cal[0][0]


def test_fund_value_tables(con):
    if not table_exists(con, "signals", "fv_summary"):
        pytest.skip("fund value not built (uv run soi build fundvalue)")
    # the adjustment is a few percent of net assets and never turns a value per share negative
    odd = con.execute(
        "SELECT count(*) FROM signals.fv_funds WHERE writedown NOT BETWEEN -0.5 AND 0.2 OR adj_nav_per_share <= 0"
    ).fetchone()[0]
    assert odd == 0
    # an estimate exists only from the first quarter whose fit saw enough earlier outcomes
    first_fit, first_filing = con.execute(
        "SELECT (SELECT min(qtr)::DATE FROM signals.lv_public_funds WHERE horizon = '1y'), "
        "(SELECT min(qtr)::DATE FROM signals.fv_universe WHERE writedown_1y IS NOT NULL)"
    ).fetchone()
    assert first_filing >= first_fit
    for col in ("writedown_1y_pct", "p_nav_1y_day_pct", "p_adj_nav_1y_day_pct"):
        lo, hi = con.execute(f"SELECT min({col}), max({col}) FROM signals.fv_universe").fetchone()
        assert 0 <= lo and hi <= 1
    # plain and adjusted price / value are scored on the same filings and rank them almost alike
    rows = {(s, i): (n, c) for s, i, n, c in con.execute(
        "SELECT sample, input, n_quarters, rank_corr_with_p_nav FROM signals.fv_summary WHERE floor = 100000").fetchall()}
    for s in ("1y", "6m"):
        assert len({rows[(s, i)][0] for i in ("p_nav", "p_adj_nav", "writedown", "health")}) == 1
        assert rows[(s, "p_adj_nav")][1] > 0.95
    # the default strategy on these rows is the default strategy: same spread as its own table
    diff = con.execute(
        "SELECT max(abs(f.spread_gross - s.spread)) FROM signals.fv_periods f JOIN signals.strategy_periods s "
        "ON s.period_end = f.qtr WHERE f.input = 'health' AND f.floor = 100000 AND f.sample = '6m'"
    ).fetchone()[0]
    assert diff is not None and diff < 0.02


def test_loans_under_pressure_tables(con):
    if not table_exists(con, "signals", "pressure_borrowers"):
        pytest.skip("loans under pressure not built (uv run soi build pressure)")
    statuses = {r[0] for r in con.execute("SELECT DISTINCT status FROM signals.pressure_borrowers").fetchall()}
    assert statuses <= {"troubled", "slipping", "at risk", "steady", "vehicle"} and {"troubled", "slipping", "at risk"} <= statuses
    # the sorting holds row by row, and a borrower's holders add up to its total
    wrong = con.execute(
        "SELECT count(*) FROM signals.pressure_borrowers WHERE (status = 'troubled' AND bad_share < 0.3) "
        "OR (status = 'at risk' AND (chance < 0.15 OR mark < 0.9 OR bad_share >= 0.3)) "
        "OR (status = 'steady' AND bad_share >= 0.3)").fetchone()[0]
    assert wrong == 0
    off = con.execute(
        "SELECT count(*) FROM signals.pressure_borrowers b JOIN (SELECT borrower_id, sum(lent) AS lent, count(*) AS n "
        "FROM signals.pressure_holders GROUP BY 1) h USING (borrower_id) "
        "WHERE abs(h.lent - b.lent) > 1 OR h.n <> b.n_lenders").fetchone()[0]
    assert off == 0
    # past lists: the worse the group, the more of it was troubled a year later
    rate = dict(con.execute(
        "SELECT status, sum(borrowers * troubled_within_a_year) / sum(borrowers) FROM signals.pressure_history GROUP BY 1").fetchall())
    assert rate["slipping"] > 5 * rate["steady"] and rate["at risk"] > 3 * rate["steady"]
    # disagreements compare managers on the same borrower and seniority
    odd = con.execute(
        "SELECT count(*) FROM signals.pressure_disagreements WHERE n_managers < 2 OR gap < 0 OR low > high "
        "OR low_manager = high_manager OR margin IS NULL OR seniority IS NULL").fetchone()[0]
    assert odd == 0
    # a manager is compared with itself nowhere, and the two sides of every comparison cancel out
    net = con.execute("SELECT abs(sum(comparisons * (higher_share - lower_share))) FROM signals.pressure_disagreement_managers").fetchone()[0]
    assert net < 1e-6


def test_lenders_that_sold_are_set_against_a_report_public_before_the_news(con):
    if not table_exists(con, "signals", "pressure_deals"):
        pytest.skip("deals not built (uv run soi build pressure)")
    late = con.execute("SELECT count(*) FROM signals.pressure_deals WHERE as_of IS NULL OR as_of_filed >= announced").fetchone()[0]
    assert late == 0
    # a fund whose book is shown either side of a sale reported after it
    assert con.execute("SELECT count(*) FROM signals.pressure_deals WHERE book_after IS NOT NULL AND book_before IS NULL").fetchone()[0] == 0
    # every listed seller's last report before the news falls in one of the two groups of reports
    (near, near_sellers), (other, other_sellers) = con.execute(
        "SELECT reports, sellers FROM signals.pressure_deal_test ORDER BY row_order").fetchall()
    listed_sold = con.execute("SELECT count(*) FROM signals.pressure_deals WHERE traded").fetchone()[0]
    assert 0 < near < other and near_sellers + other_sellers == listed_sold


def test_holdings_of_cut_filings_come_from_the_filing(con):
    """The bulk file cuts holding texts at 255 characters and merges the rows that share them."""
    if not table_exists(con, "raw", "direct_preferred") or con.execute("SELECT count(*) FROM raw.direct_preferred").fetchone()[0] == 0:
        pytest.skip("`soi edgar --cut` has not been run")
    left = con.execute(
        "SELECT count(*) FROM raw.num WHERE source_file <> 'edgar_direct' AND segments LIKE '%InvestmentIdentifierAxis(%' "
        "AND adsh IN (SELECT adsh FROM raw.direct_preferred)").fetchone()[0]
    assert left == 0
    twice = con.execute("SELECT count(*) FROM (SELECT adsh FROM raw.sub GROUP BY 1 HAVING count(*) > 1)").fetchone()[0]
    assert twice == 0
    # Goldman Sachs Private Credit, September 2024: the $175m NCWS loan once carried the $0.95m value of its undrawn line
    cost, fv = con.execute(
        "SELECT cost, fair_value FROM core.holdings WHERE cik = 1920145 AND period_end = DATE '2024-09-30' "
        "AND identifier LIKE '%NCWS%' ORDER BY cost DESC LIMIT 1").fetchone()
    assert cost == pytest.approx(175.051e6) and fv == pytest.approx(171.356e6)


def test_misread_values_are_flagged_and_carry_no_mark(con):
    n, flagged, with_mark = con.execute(
        "SELECT count(*), count(*) FILTER (WHERE value_misread), count(*) FILTER (WHERE value_misread AND (mark IS NOT NULL "
        "OR fair_value IS NOT NULL OR fair_value_filed IS NULL)) FROM signals.loan_quarter").fetchone()
    assert with_mark == 0 and 0 < flagged < 0.001 * n
    # no debt value is left that collapses for one quarter and is back the next at about the same cost
    dips = con.execute("""
        SELECT count(*) FROM (
            SELECT mark, cost, lag(mark) OVER w AS before, lead(mark) OVER w AS after, lead(cost) OVER w AS cost_after
            FROM signals.loan_quarter WHERE is_debt AND mark IS NOT NULL
            WINDOW w AS (PARTITION BY loan_id ORDER BY period_end))
        WHERE mark < 0.5 AND before >= 0.85 AND after >= 0.85 AND cost >= 1e6 AND cost_after BETWEEN 0.75 * cost AND 1.33 * cost""").fetchone()[0]
    assert dips == 0


def test_loan_study_tables(con):
    if not table_exists(con, "signals", "study_facts"):
        pytest.skip("`soi build study` has not been run")
    f = dict(con.execute("SELECT key, value FROM signals.study_facts").fetchall())
    for key in ("bad_2y", "ever_bad", "sign_2q_before", "sign_never_bad", "no_warning", "after_bad_left", "after_bad_recovered",
                "below_80_still_paying", "bad_rate_newest_year", "bad_rate_before"):
        assert 0 < f[key] < 1, key
    assert f["bad_2y"] <= f["ever_bad"] and f["sign_2q_before"] > 2 * f["sign_never_bad"]      # the sign is a real warning
    assert abs(f["after_bad_left"] + f["after_bad_recovered"] + f["after_bad_still_bad"] - 1) < 1e-9
    q = con.execute("SELECT qtr, funds, lent, value, below_90, below_80, not_paying FROM signals.study_market ORDER BY qtr").fetchall()
    assert len(q) >= 12 and all(0.9 < r[3] < 1.02 and r[4] >= r[5] >= 0 and 0 <= r[6] < 0.2 for r in q)
    assert abs(con.execute("SELECT sum(share) FROM signals.study_outcomes").fetchone()[0] - 1) < 1e-9
    path = dict(con.execute("SELECT k, value FROM signals.study_path").fetchall())
    assert path[-8] > path[-1] > path[0] and min(path) == -8 and max(path) >= 4               # a slide, then a drop
    liens = dict(con.execute("SELECT value, bad_2y FROM signals.study_traits WHERE trait = 'Seniority'").fetchall())
    assert liens["First lien"] < liens["Second lien"]
    years = con.execute("SELECT count(DISTINCT year), min(rate_a_year), max(rate_a_year) FROM signals.study_sector_years WHERE sector = 'All sectors'").fetchone()
    assert years[0] >= 3 and 0 < years[1] <= years[2] < 0.3
    assert con.execute("SELECT count(*) FROM signals.study_examples WHERE value_when_bad IS NULL").fetchone()[0] == 0


def test_disagreement_test_table(con):
    rows = con.execute("SELECT cases, n, lower_right + between + higher_right, lower, later, higher, higher_cut_10, agreed_cut_10 "
                       "FROM signals.pressure_disagreement_test ORDER BY row_order").fetchall()
    assert rows[0][0].startswith("All") and rows[0][1] >= 100
    for _, n, total, low, later, high, cut, agreed in rows:
        assert abs(total - 1) < 1e-9 and low < high and 0 < later < 1.05
    assert rows[0][6] > 2 * rows[0][7]            # the higher manager cuts far more often than where managers agree
