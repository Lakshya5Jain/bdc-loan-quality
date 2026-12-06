"""Borrower name rules (no database needed). Every case is a merge or a split found by checking named borrowers."""
from soi.transform import loan_enrich as le


def test_a_single_word_left_over_keeps_the_vehicle_words():
    assert le.name_key("continental", "Continental Buyer, Inc.") == "continental buyer"
    assert le.name_key("continental", "Continental Acquisition Holdings, Inc.") == "continental acquisition holdings"
    assert le.name_key("high street insurance", "High Street Insurance Partners, Inc.") == "high street insurance"


def test_the_same_word_twice_is_one_word():
    a = le.name_key("denali denali", "Denali Holdco LLC and Denali Topco LLC")
    b = le.name_key("denali denali", "Denali Intermediate Holdings, Inc. and Denali Parent Holdings, L.P.")
    assert a == "denali holdco denali topco" and b == "denali intermediate holdings denali parent holdings"


def test_clean_key_drops_vehicle_words_and_repeats():
    assert le.clean_key("atlas purchaser") == "atlas"
    assert le.clean_key("high street high street") == "high street"


def test_generic_keys_name_no_company():
    assert le.generic("finco") and le.generic("ii") and le.generic("au")
    assert not le.generic("atlas") and not le.generic("plaskolite ppc ii")


def test_entities_of_a_line_that_lists_several_companies():
    assert le.entities("Plaskolite PPC Intermediate II LLC and Plaskolite PPC Blocker LLC") == [
        "Plaskolite PPC Intermediate II LLC", "Plaskolite PPC Blocker LLC"]
    assert le.entities("BVI Medical, Inc. and BVI Group Limited") == ["BVI Medical Inc", "BVI Group Limited"]
    assert le.entities("Eclipse Topco, Inc., Eclipse Investor Parent, L.P. and Eclipse Buyer, Inc.") == [
        "Eclipse Topco Inc", "Eclipse Investor Parent L.P", "Eclipse Buyer Inc"]
    assert le.entities("Johnson and Johnson") == [] and le.entities("PetVet Care Centers, LLC") == []
    assert le.entities("Food and Beverage Holdings, Inc.") == []
