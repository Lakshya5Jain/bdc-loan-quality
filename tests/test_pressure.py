"""Loans under pressure: how a borrower is sorted and described (no database needed)."""
from soi.signals import pressure as pr


def test_a_borrower_is_sorted_by_the_worst_thing_true_of_it():
    assert pr.status_of(bad_share=0.30, mark=0.95, chg_2q=0.0, chance=0.01) == "troubled"
    assert pr.status_of(bad_share=0.10, mark=0.89, chg_2q=0.0, chance=0.01) == "slipping"
    assert pr.status_of(bad_share=0.0, mark=0.96, chg_2q=-0.05, chance=0.01) == "slipping"
    assert pr.status_of(bad_share=0.0, mark=0.96, chg_2q=-0.01, chance=0.15) == "at risk"
    assert pr.status_of(bad_share=0.0, mark=0.99, chg_2q=None, chance=None) == "steady"
    # carried above cost after a restructuring: the model's alarm is about the odd value, not the borrower
    assert pr.status_of(bad_share=0.0, mark=1.24, chg_2q=0.1, chance=0.41) == "steady"


def test_signs_are_listed_in_plain_words_and_skip_what_is_missing():
    row = {"bad_share": 0.0, "chg_2q": -0.11, "pik_share": 0.9, "mark_low": 0.82, "mark_high": 0.90, "n_lenders": 6,
           "junior_share": 0.0, "margin": float("nan"), "n_pressured": 1}
    assert pr.signs(row) == ("cut 11 cents in six months; carries paid-in-kind interest; "
                             "lenders value it from 82 to 90 cents; 1 holder near its borrowing limit")
    assert pr.signs({"bad_share": 0.5, "chg_2q": None, "mark_low": 0.6, "mark_high": 0.6, "n_lenders": 1}) == \
        "50% of it valued below 80 cents or not paying"
    assert pr.signs({"bad_share": 0.0, "junior_share": 1.0, "margin": 0.09}) == "junior debt; margin 9.0%"


def test_loan_funds_and_securitisations_are_not_borrowers():
    for name in ("Senior Direct Lending Program LLC", "Middle Market Credit Fund LLC", "RAD CLO 27, Ltd.",
                 "Bain Capital Senior Loan Program", "Ind Inv Funds and Vehicles Company"):
        assert pr.VEHICLE_RE.search(name), name
    for name in ("Kaseya Inc.", "PetVet Care Centers LLC", "Cloud Software Group Inc."):
        assert not pr.VEHICLE_RE.search(name), name


def test_deals_are_dated_sourced_and_in_order():
    import datetime as dt
    assert len({d["cik"] for d in pr.DEALS}) == len(pr.DEALS)
    assert [d["announced"] for d in pr.DEALS] == sorted(d["announced"] for d in pr.DEALS)
    for d in pr.DEALS:
        assert d["kind"] in ("sold loans", "sold itself")
        assert d["url"].startswith("https://") and d["source"]
        assert dt.date(2022, 9, 30) < dt.date.fromisoformat(d["announced"]) <= dt.date.today()
        assert not d["what"].endswith(".")          # the page adds the full stop and the source
