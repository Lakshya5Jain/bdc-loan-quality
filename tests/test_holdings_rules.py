"""Unit tests for the pure helpers behind the holdings rules: which reported total to trust,
which lines repeat the schedule, which rows belong to another entity, which groups to drop."""
import datetime as dt
import re

import polars as pl

from soi.transform.holdings import (
    CUSTOM_COST_RE,
    _choose_cluster_drops,
    _deoverlap,
    _is_repeat_of_schedule,
    _kept_errors,
    _other_base_rows,
    _pick_total,
)

M = 1_000_000.0


# --- reported total -------------------------------------------------------------------------

def test_deoverlap_drops_combined_member_and_counts_equal_values_once():
    # Oaktree: "control and affiliate" = "control" + "affiliate"; "affiliate" tagged twice
    assert sorted(_deoverlap([2800 * M, 300 * M, 200 * M, 500 * M, 200 * M])) == [200 * M, 300 * M, 2800 * M]


def test_pick_total_prefers_a_value_two_sources_agree_on():
    cands = [(3122 * M, 1, "undimensioned InvestmentOwnedAtFairValue"),
             (3492 * M, 4, "sum over InvestmentIssuerAffiliationAxis"),
             (3122.4 * M, 2, "undimensioned InvestmentsFairValueDisclosure")]
    assert _pick_total(cands, 3500 * M) == (3122 * M, "undimensioned InvestmentOwnedAtFairValue")


def test_pick_total_never_takes_a_candidate_above_total_assets_when_another_fits():
    cands = [(1217.9 * M, 1, "undimensioned InvestmentOwnedAtFairValue"), (1290 * M, 4, "sum over InvestmentTypeAxis")]
    assert _pick_total(cands, 1254 * M)[0] == 1217.9 * M


def test_pick_total_tagged_total_matching_part_of_an_axis_beats_the_axis_sum():
    # Blue Owl, Q1 2023: unaffiliated + controlled + non-controlled affiliated = the balance-sheet
    # line; a fourth "affiliated" member overlaps them
    cands = [(13157.3 * M, 1, "undimensioned InvestmentOwnedAtFairValue"),
             (13354.7 * M, 4, "sum over InvestmentIssuerAffiliationAxis")]
    partials = [(11923.0 + 1213.0 + 21.2) * M, (11923.0 + 197.4) * M]
    assert _pick_total(cands, 13679.1 * M, partials)[0] == 13157.3 * M


def test_pick_total_without_agreement_tagged_total_goes_before_axis_sum_and_cash_inclusive_last():
    # TriplePoint: the axis members are "restricted" and "non-accrual", not a partition
    assert _pick_total([(802.1 * M, 1, "undimensioned InvestmentOwnedAtFairValue"),
                        (829.8 * M, 4, "sum over InvestmentTypeAxis")], 978.8 * M)[0] == 802.1 * M
    # Oxford Square: a total that includes cash equivalents is closer to total assets
    assert _pick_total([(285.5 * M, 3, "member SecuritiesInvestmentMember"),
                        (297.0 * M, 5, "member InvestmentsInSecuritiesAndCashEquivalentsMember")], 303 * M)[0] == 285.5 * M


def test_pick_total_lone_category_fact_loses_to_the_larger_disclosure_total():
    # Saratoga: the undimensioned schedule fact is the non-control category only
    cands = [(668.4 * M, 1, "undimensioned InvestmentOwnedAtFairValue"),
             (817.6 * M, 2, "undimensioned InvestmentsFairValueDisclosure")]
    assert _pick_total(cands, 876.2 * M)[0] == 817.6 * M


# --- repeated lines --------------------------------------------------------------------------

def test_repeat_line_equals_sum_of_issuer_rows():
    assert _is_repeat_of_schedule(109.751 * M, None, [85.693 * M, 24.058 * M], [], [], False)


def test_repeat_line_equals_a_subset_of_issuer_rows():
    # one tranche mislabelled: the line matches three of the four rows
    assert _is_repeat_of_schedule(60 * M, None, [30 * M, 20 * M, 10 * M, 7.3 * M], [], [], False)


def test_unrelated_line_is_not_a_repeat():
    assert not _is_repeat_of_schedule(50 * M, None, [30 * M, 12 * M], [], [], False)


# --- rows measured against another entity's net assets --------------------------------------

def _schedule(nav, n, fv=20 * M, prefix="own"):
    return [(f"{prefix} {i}", fv + i * 1000, round((fv + i * 1000) / nav, 4)) for i in range(n)]


def _tiny(nav):
    # a schedule always has small rows; the smallest percentage shows how finely the filer rounds
    return [("tiny", nav * 0.0001, 0.0001)]


def test_other_base_rows_finds_a_joint_venture_schedule():
    nav, jv_nav = 1700 * M, 116 * M
    rows = _schedule(nav, 60) + _schedule(jv_nav, 12, fv=4 * M, prefix="jv") + _tiny(nav)
    other, own = _other_base_rows(rows, nav)
    assert sorted(other) == sorted(f"jv {i}" for i in range(12))
    assert set(own) == {f"own {i}" for i in range(60)}


def test_other_base_rows_needs_a_group_not_a_stray_row():
    nav = 1700 * M
    rows = _schedule(nav, 60) + _schedule(116 * M, 3, fv=4 * M, prefix="jv") + _tiny(nav)
    assert _other_base_rows(rows, nav)[0] == []


def test_other_base_rows_ignores_rounding_of_small_percentages():
    # 0.1% steps: a $1m row of a $2.5bn BDC shows 0.0% or 0.1%, which is not another base
    nav = 2500 * M
    rows = _schedule(nav, 40, fv=60 * M)
    rows = [(k, fv, round(pct, 3)) for k, fv, pct in rows] + [(f"small {i}", 1.3 * M, 0.001) for i in range(15)]
    assert _other_base_rows(rows, nav)[0] == []


def test_own_base_rows_exclude_twins():
    nav = 1000 * M
    rows = _schedule(nav, 30) + [("copy a", 33 * M, 0.033), ("copy b", 33 * M, 0.033)] + _tiny(nav)
    own = _other_base_rows(rows, nav)[1]
    assert "copy a" not in own and "copy b" not in own and "own 3" in own


# --- group search ----------------------------------------------------------------------------

def _clusters(total, groups):
    d = dt.date(2026, 3, 31)
    return pl.DataFrame(
        [("a", d, sig, fv, n, total) for sig, fv, n in groups],
        schema={"adsh": pl.Utf8, "ddate": pl.Date, "sig": pl.Utf8, "fv": pl.Float64, "n": pl.Int64,
                "total_fv": pl.Float64},
        orient="row",
    )


def test_search_leaves_a_reconciling_filing_alone():
    cl = _clusters(1000 * M, [("__keep__", 990 * M, 200), ("heading", 20 * M, 3)])
    assert _choose_cluster_drops(cl).is_empty()


def test_search_drops_the_note_schedule_that_overshoots():
    cl = _clusters(1000 * M, [("__keep__", 995 * M, 200), ("words:related party pslf", 800 * M, 90)])
    assert _choose_cluster_drops(cl)["sig"].to_list() == ["words:related party pslf"]


def test_search_does_not_trim_with_a_tiny_group_of_regular_rows():
    # dropping the heading reconciles; the 41 rows worth $0.4m would only polish the last digits
    cl = _clusters(543 * M, [("__keep__", 543.2 * M, 100), ("heading", 300 * M, 5), ("no_footnote", 0.4 * M, 41)])
    assert _choose_cluster_drops(cl)["sig"].to_list() == ["heading"]


def test_search_keeps_instrument_rows_when_dropping_headings_also_reconciles():
    # the 60 loans without a footnote fit the total better (0.4% off) than the headings (2.4%),
    # but a fit is not proof: rows that look like instruments stay when another reading is close
    cl = _clusters(1000 * M, [("__keep__", 884 * M, 300), ("heading", 120 * M, 4), ("no_footnote", 140 * M, 60)])
    assert _choose_cluster_drops(cl)["sig"].to_list() == ["heading"]


def test_search_may_drop_rows_that_only_differ_in_layout():
    # the same numbers with a group that is not protected (no pipe where the schedule has pipes)
    cl = _clusters(1000 * M, [("__keep__", 884 * M, 300), ("heading", 120 * M, 4), ("unpiped", 140 * M, 60)])
    assert _choose_cluster_drops(cl)["sig"].to_list() == ["unpiped"]


def test_search_takes_one_group_that_reconciles_to_the_dollar():
    # SLR Investment: the joint venture's 25 loans carry no par; without them the schedule is
    # the reported total to 0.02%, which no mix of headings reaches
    cl = _clusters(1000 * M, [("__keep__", 880 * M, 100), ("heading", 120.2 * M, 3),
                              ("no_principal_or_shares", 140 * M, 25)])
    assert _choose_cluster_drops(cl)["sig"].to_list() == ["no_principal_or_shares"]


def test_search_drops_rows_known_from_a_named_joint_venture_schedule():
    # CION: the JV's loans carry the JV's name in some quarters; the same loans without the name
    # go even when dropping a heading would land closer
    cl = _clusters(1000 * M, [("__keep__", 860 * M, 200), ("heading", 139.5 * M, 3), ("jv_known", 140.5 * M, 45)])
    assert _choose_cluster_drops(cl)["sig"].to_list() == ["jv_known"]


def test_search_takes_one_coarse_group_that_reconciles_within_tolerance():
    # Morgan Stanley Direct Lending: $69m of cash equivalents after a schedule that already adds
    # up; 1.8% over is inside the tolerance, but one line cannot fit to the dollar by chance
    cl = _clusters(3788.2 * M, [("__keep__", 3788.1 * M, 557), ("cash_equiv", 69.4 * M, 2)])
    assert _choose_cluster_drops(cl)["sig"].to_list() == ["cash_equiv"]


def test_search_within_tolerance_leaves_instrument_rows_and_inexact_groups():
    cl = _clusters(1000 * M, [("__keep__", 1000.1 * M, 300), ("no_footnote", 12 * M, 20)])
    assert _choose_cluster_drops(cl).is_empty()
    cl = _clusters(1000 * M, [("__keep__", 998 * M, 300), ("cash_equiv", 12 * M, 2)])
    assert _choose_cluster_drops(cl).is_empty()


def test_kept_errors_measure_the_distance_to_the_reported_total():
    d = dt.date(2026, 3, 31)
    cl = _clusters(1000 * M, [("__keep__", 900 * M, 100), ("heading", 150 * M, 3)])
    drops = pl.DataFrame({"adsh": ["a"], "ddate": [d], "sig": ["heading"]})
    assert _kept_errors(cl, drops)[("a", d)] == 100 * M
    none = pl.DataFrame(schema={"adsh": pl.Utf8, "ddate": pl.Date, "sig": pl.Utf8})
    assert _kept_errors(cl, none)[("a", d)] == 50 * M


def test_search_prefers_detail_over_built_rows_when_both_reconcile():
    cl = _clusters(1000 * M, [("__keep__", 700 * M, 150), ("member_fill:InvestmentIssuerName", 301 * M, 18),
                              ("no_footnote", 304 * M, 55)])
    assert _choose_cluster_drops(cl)["sig"].to_list() == ["member_fill:InvestmentIssuerName"]


# --- cost under a filer-made tag -------------------------------------------------------------

def test_filer_made_cost_tags_are_recognised():
    for tag in ("Cost", "nvestmentOwnedCost", "InvestmentAtAmortizedCost", "InvestmentOwnedAtCostCredit",
                "AmortizedCost", "AmortizedCostinDollars", "InvestmentCompanyAmortizedUnamortizedCost"):
        assert re.match(CUSTOM_COST_RE, tag), tag
    # totals, percentages, tax basis and financing costs are not a holding's cost
    for tag in ("InvestmentOwnedAtCostAfterCashEquivalents", "AmortizedCostPercentage",
                "TaxBasisOfInvestmentsCostForIncomeTaxPurposes", "InvestmentOwnedRestrictedCost",
                "DeferredFinanceCostsNet", "PaymentsOfFinancingCosts"):
        assert not re.match(CUSTOM_COST_RE, tag), tag
