import pytest

from soi.transform.parse_identifier import looks_like_total, normalize_issuer, parse_identifier

CASES = [
    ("15484880 Canada Inc. | First lien senior secured loan 1", "15484880 Canada Inc", "first_lien", True),
    (
        "15484880 Canada Inc. and 15484910 Canada Inc. | Class A2 shares",
        "15484880 Canada Inc. and 15484910 Canada Inc", "equity", False,
    ),
    (
        "Debt Investments, Application Software, Alchemer LLC, Senior Secured, May 2028, "
        "1-month SOFR + 8.14%, Floor rate 9.14%",
        "Alchemer LLC", "first_lien", True,
    ),
    (
        "Control investments - 10.9% - Pepper Palace, Inc. - Specialty Food Retailer - "
        "First Lien Term Loan 4.42% PIK, 1",
        "Pepper Palace", "first_lien", True,
    ),
    (
        "Mood Media Borrower, LLC, Debt investments, First Lien Term Loan|ISS=Mood_Media_Borrower_LLC "
        "TYP=Debtinvestments STY=First_Lien_Term_Loan GEO=US",
        "Mood Media Borrower LLC", "first_lien", True,
    ),
    (
        "PHYSICIAN PARTNERS, LLC - Healthcare & Pharmaceuticals - Term Loan B1 (1/25) - Loan",
        "PHYSICIAN PARTNERS", "first_lien", True,
    ),
    ("Acme Holdings, L.P. | Second lien senior secured loan", "Acme Holdings", "second_lien", True),
    ("Acme Corp | Preferred equity", "Acme Corp", "preferred", False),
    ("Acme Corp | Warrants", "Acme Corp", "warrant", False),
    ("Acme Corp | Subordinated notes", "Acme Corp", "subordinated", True),
    (
        "Investments United States Debt Investments Software & Services Benesys Inc. "
        "Investment Type Senior Secured Interest Rate 10.5% Maturity 5/13/2030",
        "Benesys Inc", "first_lien", True,
    ),
    (
        "Investment Debt Investments - 233.2% United States - 220.5% 1st Lien/Senior Secured Debt "
        "- 206.5% VRC Companies, LLC",
        "VRC Companies", "first_lien", True,
    ),
    (
        "Non-controlled/Non-Affiliated Investments Beverage, Food & Tobacco SauceCo HoldCo, LLC "
        "First Lien Senior Secured Loan - Revolver SOFR Spread 5.75% Interest Rate 9.42% "
        "Maturity Date 5/13/2030",
        "SauceCo HoldCo", "first_lien", True,
    ),
    ("ABB/Con-cise Optical Group LLC First Lien Secured Term Loan", "ABB/Con-cise Optical Group LLC",
     "first_lien", True),
    (
        "Non-control/Non-affiliate investments - 273.4% - ComForCare Health Care - Healthcare Services "
        "- First Lien Term Loan",
        "ComForCare Health Care", "first_lien", True,
    ),
    ("Titan BW Borrower L.P. | One stop 3 | Non-Affiliated Issuer", "Titan BW Borrower L.P",
     "first_lien", True),
    ("Sphera Solutions Inc | Software & Services 1", "Sphera Solutions Inc", "unknown", False),
    # co-borrower names containing instrument words must not drive classification
    ("Absolute Dental Group LLC and Absolute Dental Equity, LLC | First lien senior secured loan",
     "Absolute Dental Group LLC and Absolute Dental Equity LLC", "first_lien", True),
    ("Zeppelin US Buyer Inc. and Providence Equity Partners IX-C L.P. | First lien senior secured loan 1",
     "Zeppelin US Buyer Inc. and Providence Equity Partners IX-C L.P.", "first_lien", True),
    ("Diligent Corporation and Diligent Preferred Issuer, Inc. | First lien senior secured revolving loan",
     "Diligent Corporation and Diligent Preferred Issuer Inc.", "first_lien", True),
    ("Harris Preston Fund Investments | LP Interests (HPEP 3, L.P.)", "Harris Preston Fund Investments", "equity", False),
    ("EIG Fund Investments | LP Interests (EIG Global Private Debt Fund-A, L.P.)", "EIG Fund Investments", "equity", False),
    ("Windows Entities | LLC Units", "Windows Entities", "equity", False),
    ("Packaging Coordinators Midco, Inc. | First lien senior secured loan | Non-Affiliated Issuer",
     "Packaging Coordinators Midco Inc.", "first_lien", True),
    ("MS Private Loan Fund I, LP | LP Interests", "MS Private Loan Fund I LP", "equity", False),
    ("Ivy Hill Asset Management, L.P. | Member interest", "Ivy Hill Asset Management L.P.", "equity", False),
    ("RL Datix Holdings (USA), Inc. | First lien senior secured loan", "RL Datix Holdings Inc.", "first_lien", True),
    ("Integrity Marketing Acquisition, LLC |First lien senior secured loan | Non-Affiliated Issuer",
     "Integrity Marketing Acquisition LLC", "first_lien", True),
    # industry written before the issuer (AFCG, and several private filers' breadcrumbs)
    ("Cannabis | Devi Holdings Inc.", "Devi Holdings Inc.", "unknown", False),
    ("Insurance | BCIS AH Borrower LLC", "BCIS AH Borrower LLC", "unknown", False),
    ("Non-Controlled, Non-Affiliated Debt Investments | First Lien Senior Secured | Pharmaceuticals | "
     "Bamboo US BidCo LLC Initial Delayed Draw Term Loan | 3M SOFR + 10.13% / 1.00% | 1.00%/3.75% | 9/30/2030",
     "Bamboo US BidCo LLC", "first_lien", True),
    ("Senior loans 238.6% | Diversified consumer services 28.8% | P.J. Fitzpatrick LLC, Revolver",
     "P.J. Fitzpatrick LLC", "first_lien", True),
    # a row that names only the vehicle is the interest in it, not a loan
    ("High Tech Industries | DKK | International Senior Loan Program Llc", "International Senior Loan Program", "fund", False),
    ("Credit Opportunities Partners JV, LLC | Credit Opportunities Partners JV, LLC", "Credit Opportunities Partners JV", "fund", False),
    ("FBLC Senior Loan Fund, LLC | Investment in Joint Ventures", "FBLC Senior Loan Fund", "fund", False),
    ("WHF STRS Ohio Senior Loan Fund LLC Subordinated Note", "WHF STRS Ohio Senior Loan Fund", "subordinated", True),
    ("Investment | Affiliated Issuer | Investment Funds | Middle Market Credit Fund, LLC, Subordinated Loan and Member's Interest | Investment Funds",
     "Middle Market Credit Fund", "subordinated", True),
    # FS KKR 2026: "Issuer, Type | Industry"; the industry may contain an instrument word
    ("athenahealth Inc, Preferred Stock | Health Care Equipment & Services", "athenahealth Inc", "preferred", False),
    ("Prime ST LLC, Structured Mezzanine | Equity Real Estate Investment Trusts (REITs)", "Prime ST LLC", "subordinated", True),
    ("Bond Aviation Holdings LLC, Term Loan | Transportation 3", "Bond Aviation Holdings LLC", "first_lien", True),
    ("Solera LLC | Software & Services 1", "Solera LLC", "unknown", False),
    # a co-borrower's name after the issuer is not the instrument
    ("DOXA Insurance Holdings LLC and Rocket Co-Invest, SLP | First lien senior secured loan 1", "DOXA Insurance Holdings LLC", "first_lien", True),
    ("Brightwood Capital Fund Investments, LP Interests (Brightwood Capital Fund IV, LP)", "Brightwood Capital Fund Investments", "equity", False),
    # separator dropped after "Investments" (Morgan Stanley Direct Lending, Q1 2026)
    ("Investmentsnon-controlled/non-affiliated Debt Investments Food Products AMCP Pet Holdings, Inc. (Brightpet) "
     "Investment First Lien Debt Reference Rate and Spread S + 7.00% (incl. 3.00% PIK) Interest rate 10.82% Maturity Date 1/04/2028",
     "AMCP Pet Holdings Inc.", "first_lien", True),
]


def test_ident_key_survives_format_drift():
    from soi.transform.parse_identifier import ident_key
    a = ident_key("Investments-non-controlled/non-affiliated Debt Investments Food Products AMCP Pet Holdings, Inc. "
                  "Investment First Lien Debt Interest Rate 10.81% Maturity Date 01/04/2028")
    b = ident_key("Investmentsnon-controlled/non-affiliated Debt Investments Food Products AMCP Pet Holdings, Inc. "
                  "Investment First Lien Debt Interest rate 10.82% Maturity Date 1/04/2028")
    assert a == b


@pytest.mark.parametrize("ident,issuer_startswith,itype,is_debt", CASES)
def test_parse(ident, issuer_startswith, itype, is_debt):
    p = parse_identifier(ident)
    assert p.issuer_name.startswith(issuer_startswith), p
    assert p.instrument_type == itype, p
    assert p.is_debt is is_debt, p


def test_normalize():
    assert normalize_issuer("Pepper Palace, Inc.") == "pepper palace"
    assert normalize_issuer("Mood Media Borrower, LLC") == "mood media"
    assert normalize_issuer("Acme Holdings, L.P. (dba Acme)") == "acme"


def test_maturity_text():
    assert parse_identifier("Acme LLC | First lien loan, due 3/2029").maturity_text == "3/2029"
    assert parse_identifier("Debt Investments, Software, Alchemer LLC, Senior Secured, May 2028, SOFR + 8%").maturity_text == "May 2028"
    assert parse_identifier("X Inc First Lien Maturity Date 5/13/2030").maturity_text == "5/13/2030"


@pytest.mark.parametrize(
    "ident,expected",
    [
        ("Sub Total Non-control/Non-affiliate investments", True),
        ("Non-control/Non-affiliate investments - 273.4% - Total Consumer Services", True),
        ("Total Investments (211.5%)", True),
        ("Investments after Cash Equivalents", True),
        ("Cash Equivalents, Net Assets 26.3%", True),
        ("Largest Portfolio Company Investment", True),
        ("Investments United States Debt Investments Software & Services Benesys Inc.", False),
        ("Total Safety Holdings LLC | First lien loan", False),
        ("Acme Corp | Common stock", False),
    ],
)
def test_total(ident, expected):
    assert looks_like_total(ident) is expected


def test_tranche_counter_is_not_part_of_the_name():
    # the same loan before and after CION changed its wording (Q2 2026)
    a = parse_identifier("Senior Secured First Lien Debt | Adapt Laser Acquisition, Inc. 1")
    b = parse_identifier("Adapt Laser Acquisition, Inc. | Senior Secured First Lien Debt | 12/31/2029 Maturity 2")
    assert a.issuer_norm == b.issuer_norm == "adapt laser"
    # Blackstone added an affiliation field after the counter (Q4 2025)
    assert parse_identifier("123Dentist, Inc. 2 | Non-Affiliated Issuer").issuer_norm == "123dentist"
    assert parse_identifier("Meralm Bidco AB 3").issuer_name == "Meralm Bidco AB"
    # without a legal form in front the number may be the name
    assert parse_identifier("Ballyrock CLO 19").issuer_norm == "ballyrock clo 19"
    assert parse_identifier("KKR 48").issuer_norm == "kkr 48"


@pytest.mark.parametrize("ident,issuer", [
    ("Investments in Non-Controlled, Non-Affiliated Portfolio Companies Preferred Equity/Partnership Interests - 3.1% "
     "of Net Assets Issuer Name Cartessa Aesthetics, LLC Acquisition 06/14/2022 Industry Distributors", "Cartessa Aesthetics LLC"),
    ("Investments in Non-Controlled, Non-Affiliated Portfolio Companies Common Equity/Warrants By Light Investco LP - "
     "Common Equity Acquisition 5/15/2017 Industry High Tech Industries", "By Light Investco LP"),
    ("Investments in Non-Controlled, Non-Affiliated Portfolio Companies Common Equity/Warrants AG Investco LP - "
     "Common Equity Acquisition 5/15/2017", "AG Investco LP"),
    ("Visual Edge Technology, Inc., VEIT, LLC, and VEIT Topco, LLC, First lien senior secured loan 2 | Affiliated Issuer",
     "Visual Edge Technology Inc., VEIT LLC, and VEIT Topco LLC"),
    ("Philippine Airlines 777, Term Loan | Senior Secured Loans - First Lien", "Philippine Airlines 777"),
    ("First Lien Debt | High Tech | Polaris Newco LLC", "Polaris Newco LLC"),
    ("First Lien Debt | Healthcare, Education and Childcare | Medvet Associates LLC", "Medvet Associates LLC"),
    ("Investments At Fair Value | First Lien Loans | Aerospace And Defense | Triumph Group", "Triumph Group"),
    ("NCNA Debt Inv. | FLSS | Application Software | Igloo Group Parent, Inc. Initial Term Loan | RR & S/F", "Igloo Group Parent Inc."),
    ("International Fleet Financing No.2 B.V. | Term loan", "International Fleet Financing No.2 B.V."),
    ("Healthcare Trust of America, Inc. | First lien", "Healthcare Trust of America Inc."),
])
def test_heading_text_is_not_the_borrower(ident, issuer):
    assert parse_identifier(ident).issuer_name == issuer


def test_shell_words_do_not_split_a_borrower():
    # "JF Acquisition", "JF Intermediate" and "JF Holdings" are one borrower: the key is the stem,
    # even when it is two letters (a lender's own rows for one borrower are matched on it)
    assert normalize_issuer("JF Acquisition, LLC") == normalize_issuer("JF Intermediate LLC") == "jf"
    assert normalize_issuer("Holdings LLC") == ""
