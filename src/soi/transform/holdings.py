"""Build core.filings and core.holdings: one row per (BDC, period end, holding)."""
from __future__ import annotations

import itertools
import re

import duckdb
import polars as pl

from soi.db import table_exists
from soi.transform.parse_identifier import (
    CORP_SUFFIX_RE,
    TRAILING_SEQ_RE,
    candidate_parents,
    classify_member,
    head_stripped_words,
    normalize_issuer,
    parse_identifier,
)


def _strip_shared_sequence(rows: list[dict]) -> None:
    """Drop the tranche counter filers append to a borrower name ("Gannett Fleming 1",
    "Gannett Fleming 2"). Without a legal form in front of it a trailing number could be part of
    the name ("KKR 48", "Ballyrock CLO 19"), so it is dropped only when the same name is also
    reported bare, or as number 1 next to another number."""
    names = {r["issuer_name"] for r in rows}
    members: dict[str, set[int]] = {}
    for n in names:
        m = TRAILING_SEQ_RE.match(n)
        if m:
            members.setdefault(m.group(1), set()).add(int(m.group(2)))
    counted = {b for b, ks in members.items() if b in names or (1 in ks and len(ks) > 1)}
    for r in rows:
        m = TRAILING_SEQ_RE.match(r["issuer_name"])
        if m and m.group(1) in counted:
            r["issuer_name"] = m.group(1)
            r["issuer_norm"] = normalize_issuer(m.group(1))


IDENT_RE = r"InvestmentIdentifierAxis\([^)]*\)=(.*?)\(\)(?:;|$)"
NUM_TAGS = {
    "InvestmentOwnedAtFairValue": "fair_value",
    "InvestmentOwnedAtCost": "cost",
    "InvestmentOwnedBalancePrincipalAmount": "principal",
    "InvestmentOwnedBalanceShares": "shares",
    "InvestmentInterestRate": "rate",
    "InvestmentBasisSpreadVariableRate": "spread",
    "InvestmentInterestRateFloor": "floor_rate",
    "InvestmentInterestRatePaidInKind": "pik_rate",
    "InvestmentInterestRatePaidInCash": "cash_rate",
    "InvestmentOwnedPercentOfNetAssets": "pct_net_assets",
    "InvestmentCompanyFinancialCommitmentToInvesteeFutureAmount": "unfunded_commitment",
    # filer-specific (custom) variants seen across several BDCs
    "InvestmentOwnedAtCostNetOfCapitalizedDiscount": "cost_alt",
    "InvestmentOwnedCost": "cost_alt2",
    "InvestmentOwnedAtFairValueNetOfCapitalizedDiscount": "fair_value_alt",
    "InvestmentsFairValueDisclosure": "fair_value_alt2",
    "InvestmentsBasisSpreadVariableRate": "spread_alt",
    "InvestmentInterestBasisSpreadVariableRate": "spread_alt2",
    "InvestmentFixedInterestRate": "rate_alt",
    "InvestmentInterestRates": "rate_alt2",
    "InvestmentsInterestRatePaidInKind": "pik_alt",
    "InvestmentPaidInKindRate": "pik_alt2",
    "PreferredEquityInvestmentInterestRatePaidInKind": "pik_alt3",
    "InvestmentOwnedBalanceUnits": "units_alt",
    # stands for every filer-made cost tag (see CUSTOM_COST_RE)
    "CustomCost": "cost_alt3",
}
# Cost under a tag of the filer's own making: "Cost" (Saratoga 2023-24), "nvestmentOwnedCost" and
# "InvestmentAtAmortizedCost" (PhenixFIN), "InvestmentOwnedAtCostCredit" (MidCap Financial's 10-K
# for March 2023), "AmortizedCost", "AmortizedCostinDollars". Without it every loan of the quarter
# has a fair value and no mark. Used only where no standard cost tag is on the holding.
CUSTOM_COST_RE = (
    r"(?i)^(i?n?vestments?(owned)?(at)?(amortized)?cost(credit|indollars|includingcapitalizeddiscount[a-z]*)?"
    r"|amortizedcost(indollars)?|cost|investmentcompanyamortizedunamortizedcost)$"
)
TXT_TAGS = {
    "InvestmentMaturityDate": "maturity_raw",
    "InvestmentsMaturityMonthAndYear": "maturity_my_raw",
    "DebtInvestmentMaturityOrDissolutionDate": "maturity2_raw",
    "InvestmentAcquisitionDate": "acquired_raw",
    "InvestmentsOwnedAcquisitionDate": "acquired2_raw",
    "InvestmentVariableInterestRateTypeExtensibleEnumeration": "rate_index_raw",
    "InvestmentTypeExtensibleEnumeration": "type_enum",
    "InvestmentIndustrySectorExtensibleEnumeration": "industry_enum",
    "IndustryName": "industry_name",
    "InvestmentIssuerNameExtensibleEnumeration": "issuer_enum",
    "InvestmentIssuerAffiliationExtensibleEnumeration": "affiliation_enum",
    "InvestmentIssuerGeographicRegionExtensibleEnumeration": "geo_enum",
    "InvestmentNonIncomeProducing": "non_income_producing_raw",
    "InvestmentInterestRateTerms": "rate_terms",
}
# tags whose values are amounts: identical identifiers tagged in several contexts (tranches that
# share one description) are summed over distinct values; rates and percentages are not.
AMOUNT_COLS = {
    "fair_value", "cost", "principal", "shares", "unfunded_commitment",
    "cost_alt", "cost_alt2", "cost_alt3", "fair_value_alt", "fair_value_alt2", "units_alt",
}
FV_TAGS = ("InvestmentOwnedAtFairValue", "InvestmentOwnedAtFairValueNetOfCapitalizedDiscount",
           "InvestmentsFairValueDisclosure")
COST_TAGS = ("InvestmentOwnedAtCost", "InvestmentOwnedAtCostNetOfCapitalizedDiscount",
             "InvestmentOwnedCost")
# facts tagged in a foreign currency duplicate the USD facts of the same holding (TSLX tags the
# local-currency par of European loans as a second fair value)
USD_ONLY = "NOT (regexp_matches(uom, '^[A-Z]{3}$') AND uom <> 'USD')"
# issuers with typed tranches beside an untyped total before a filing-period is read per tranche
SPLIT_MODE_MIN_ISSUERS = 20
_KNOWN_TAGS_SQL = ", ".join(f"'{t}'" for t in NUM_TAGS)
# WHERE clause and tag expression that let the filer-made cost tags in as 'CustomCost'
NUM_TAG_FILTER = f"(tag IN ({_KNOWN_TAGS_SQL}) OR (uom = 'USD' AND regexp_matches(tag, '{CUSTOM_COST_RE}')))"
NUM_TAG_EXPR = f"CASE WHEN tag IN ({_KNOWN_TAGS_SQL}) THEN tag ELSE 'CustomCost' END"
# Some filers (Horizon, Kayne Anderson BDC, Oxford Square, PhenixFIN, Palmer Square, Saratoga,
# SuRo, TriplePoint until 2025) tag each holding as a combination of explicit axis members
# (issuer member x instrument member x industry member) instead of the typed identifier axis.
# Rows carrying these axes are valuation / disclosure tables, never holdings.
MEMBER_SKIP_AXES = (
    "FairValueBy|ValuationTechniqueAxis|MeasurementInputTypeAxis|RangeAxis|ConcentrationRisk|"
    "IncomeStatementLocationAxis|BalanceSheetLocationAxis|StatementScenarioAxis|"
    "FairValueMeasurement|DerivativeInstrumentRiskAxis|AwardTypeAxis|PlanNameAxis"
)
# a filing-period uses member-axis rows when it has fewer identifier-axis rows than this
MEMBER_MODE_MAX_IDENT = 10
MEMBER_MIN_LEAVES = 5
# a JV member on this many member rows is the JV's own portfolio (see member_ident)
JV_BREAKDOWN_MIN_ROWS = 8
# rows needed, all implying one and the same other net-asset base, before they count as another
# entity's schedule (see _other_base_rows)
OTHER_BASE_MIN_ROWS = 8
# switch for offline replays of the group search (see _choose_cluster_drops)
PREFER_REGULAR = True
# Axes whose members are categories, never issuers (industry x type x affiliation breakdowns sum
# to the reported total, so they must be kept out before the reconciliation search).
MEMBER_CATEGORY_AXES = (
    "InvestmentTypeAxis", "FinancialInstrumentAxis", "InvestmentIssuerAffiliationAxis",
    "EquitySecuritiesByIndustryAxis", "LienCategoryAxis",
    "EntitySectorIndustryClassificationsSectorAxis", "ConsolidatedEntitiesAxis",
    "StatementGeographicalAxis", "StatementClassOfStockAxis", "InvestmentSecondaryCategorizationAxis",
    "CollateralAxis", "CreditFacilityAxis", "StatementEquityComponentsAxis", "InvestmentHoldingsAxis",
    "FinancingReceivableRecordedInvestmentByClassOfFinancingReceivableAxis", "UnderlyingAssetClassAxis",
    "ExtinguishmentOfDebtAxis", "ProductOrServiceAxis", "RateTypeAxis", "VariableRateAxis",
    "InvestmentsAxis", "TypeOfInvestmentAxis", "AwardTypeAxis", "PlanNameAxis",
)
# axes some filers use for the issuer and others for a category (Oxford Square and Princeton name
# the borrower on RelatedPartyTransactionsByRelatedPartyAxis): issuer-like only when nearly one
# member per row
MEMBER_MIXED_AXES = (
    "RelatedPartyTransactionsByRelatedPartyAxis", "RelatedPartyTransactionAxis", "LongtermDebtTypeAxis",
    "DebtInstrumentAxis",
)
MEMBER_AXES = {
    "InvestmentIssuerAffiliationAxis": "affiliation_member",
    "InvestmentTypeAxis": "type_member",
    "IndustrySectorAxis": "industry_member",
    "LegalEntityAxis": "legal_entity_member",
}

# a non-zero PIK rate written next to "PIK" ("4.42% PIK", "PIK 2.50%", "SOFR + 5.00% (2.00% PIK)")
PIK_TEXT_RE = (
    r"(?i)(([1-9]\d*(\.\d+)?|0\.\d*[1-9]\d*)\s?%\s*(cash\s*/\s*)?PIK\b"
    r"|\bPIK[^%\d]{0,10}([1-9]\d*(\.\d+)?|0\.\d*[1-9]\d*)\s?%)"
)
# "Spread 6.50% PIK 0.00%" (Chicago Atlantic) is not a PIK loan: a zero rate written after PIK is
# neutralised before matching so the cash spread before it is not read as a PIK rate (DuckDB's
# regex engine has no lookahead)
PIK_ZERO_RE = r"(?i)\bPIK\s*0+(\.0+)?\s?%"

# A footnote marks a holding as non-accrual when it is a short note saying THIS investment is on
# non-accrual (not boilerplate such as "excludes those on non-accrual" or "net of non-accrual
# amounts"). Both regexes are applied per individual footnote.
NONACCRUAL_RE = (
    r"(?i)((was|is|were|are|has been|have been|remain(s|ed)?|currently|placed|put) (on|in) non-?\s?accrual"
    r"|on non-?\s?accrual status|non-?\s?accrual or non-?\s?income|^\W*non-?\s?accrual\b"
    r"|non-?\s?accrual (investment|loan|asset|debt)s?\W*$|placed .{0,40} on non-?\s?accrual"
    r"|non-?\s?accrual status as of)"
)
NONACCRUAL_NEG_RE = (
    r"(?i)(exclud|net of|generally|may be|unless|other than|except|not on non|no longer|removed|"
    r"restored|no income|is recognized|based on the estimated|guaranteed non|were not|was not|"
    r"are not|is not|none of)"
)


def _member_expr(axis: str) -> str:
    return f"nullif(regexp_extract(segments, '{axis}\\([^)]*\\)=([A-Za-z0-9_]+)\\(', 1), '')"


# axes that name or place an issuer but say nothing about the instrument: a member row built
# only from these is an issuer-level line (axis names as in axis_set, "Axis" removed)
ISSUER_LEVEL_AXES = frozenset({
    "InvestmentIssuerAffiliation", "InvestmentIssuerName", "ScheduleOfEquityMethodInvestmentEquityMethodInvesteeName",
    "InvestmentCompanyNonconsolidatedSubsidiary", "EquityMethodInvestmentNonconsolidatedInvestee",
    "EquitySecuritiesByIndustry", "IndustrySector", "EntitySectorIndustryClassificationsSector",
    "StatementGeographical", "LegalEntity", "ConsolidatedEntities", "Ownership",
    "RelatedPartyTransactionsByRelatedParty", "RelatedPartyTransaction",
})

JV_AXES = (
    "InvestmentCompanyNonconsolidatedSubsidiaryAxis",
    "ScheduleOfEquityMethodInvestmentEquityMethodInvesteeNameAxis",
)


def _jv_expr() -> str:
    return "coalesce(" + ", ".join(_member_expr(a) for a in JV_AXES) + ", '')"


# first three words of the identifier, digits removed: groups rows written in the same format
SIG_EXPR = (
    "lower(regexp_replace(regexp_extract(identifier, '^\\s*(\\S+(\\s+\\S+){0,2})', 1), "
    "'[0-9.,%()]+', '', 'g'))"
)


def _is_subset_sum(target: float, values: list[float], tol: float) -> bool:
    """True when two or more of the values, but not all of them, add up to the target."""
    n = len(values)
    for mask in range(3, (1 << n) - 1):
        if mask & (mask - 1) == 0:
            continue
        if abs(sum(values[i] for i in range(n) if mask >> i & 1) - target) <= tol:
            return True
    return False


def _is_repeat_of_schedule(fv: float, cost: float | None, fvs: list[float], costs: list[float],
                           member_fvs: list[float], issuer_level: bool) -> bool:
    """Whether a built member row (fair value `fv`) repeats rows the schedule already lists for
    the same issuer (`fvs`, `costs`: the issuer's identifier-axis rows; `member_fvs`: its other
    built rows).

    - it equals one schedule row, or the sum of all of them, within 0.2% (note tables round to
      $0.1m);
    - it equals the sum of two or more of them to the dollar (few rows only: with many rows some
      subset lands on any number);
    - its cost equals the sum of their costs (a schedule row can lack its fair value in the bulk
      data);
    - it is an issuer-level line (no instrument axis) and the schedule rows account for at least
      half of it and not more than it: the line is the issuer's total, part of whose detail is
      missing;
    - it equals the sum of the issuer's other built rows (a total among the member rows)."""
    loose = max(1000.0, 0.002 * abs(fv))
    tight = max(1000.0, 0.0005 * abs(fv))
    if any(abs(x - fv) <= loose for x in fvs):
        return True
    if len(fvs) >= 2 and abs(sum(fvs) - fv) <= loose:
        return True
    if 3 <= len(fvs) <= 8 and _is_subset_sum(fv, fvs, tight):
        return True
    if cost and cost > 0 and len(costs) >= 2 and abs(sum(costs) - cost) <= max(1000.0, 0.0005 * cost):
        return True
    if issuer_level and fvs and 0.5 * fv <= sum(fvs) <= 1.02 * fv:
        return True
    return len(member_fvs) >= 2 and abs(sum(member_fvs) - fv) <= loose


def _other_base_rows(rows: list[tuple[str, float, float]], nav: float | None) -> tuple[list[str], list[str]]:
    """Identifiers of rows that are measured against another entity's net assets, and of rows
    that are provably measured against the BDC's own.

    Every schedule row states its fair value as a percentage of net assets, so fair value /
    percentage is the net-asset base the row was written against. A joint venture's or loan
    fund's own portfolio, printed in the notes in the same layout as the BDC's schedule and
    tagged on the same axis (Morgan Stanley Direct Lending's Capstone Lending, Blackstone
    Private Credit's Emerald and Verdelite JVs, Franklin BSP's loan fund), implies the JV's
    net assets instead of the BDC's: a different base, shared by all of its rows.

    `rows` are (identifier, fair value, percentage) of one filing-period, `nav` the BDC's net
    assets when tagged. A group of at least OTHER_BASE_MIN_ROWS rows whose implied base agrees
    within 20% and lies between 0.2% and 60% of the BDC's own base is such a schedule. Percentages are
    rounded, so only rows worth at least five units of the smallest percentage in the filing
    decide; smaller rows follow when their rounded base still sits with the group."""
    rows = [(k, fv, pct) for k, fv, pct in rows if fv and fv > 0 and pct and pct > 0]
    if len(rows) < 20:
        return [], []
    res = min(pct for _, _, pct in rows)
    precise = [(k, fv / pct) for k, fv, pct in rows if pct >= 5 * res]
    if len(precise) < 20:
        return [], []
    # the BDC's own base: net assets (percentages written as fractions or as percent), else the
    # median implied base; it must be the base of a good part of the rows
    bases = sorted(b for _, b in precise)
    own = None
    for cand in ([nav, nav / 100] if nav and nav > 0 else []) + [bases[len(bases) // 2]]:
        near = sum(1 for b in bases if 0.8 * cand <= b <= 1.25 * cand)
        if near >= max(10, 0.3 * len(bases)):
            own = cand
            break
    if own is None:
        return [], []
    # ... unless the same amounts appear twice: a schedule tagged a second time in another
    # layout is on the BDC's base in both copies (Star Mountain), and one copy has to go
    seen: dict[tuple[float, float], int] = {}
    for _, fv, pct in rows:
        seen[(fv, pct)] = seen.get((fv, pct), 0) + 1
    twins = {k for k, fv, pct in rows if seen[(fv, pct)] > 1}
    own_rows = [k for k, b in precise if 0.8 * own <= b <= 1.25 * own and k not in twins]
    # below 0.2% of the BDC's net assets it is a scale slip in a heading row (Runway, TCW Star:
    # subtotals tagged in thousands), not an entity
    off = [(b / own, k) for k, b in precise if 0.002 <= b / own < 0.6]
    out: list[str] = []
    centres: list[float] = []
    while len(off) >= OTHER_BASE_MIN_ROWS:
        centre = max(off, key=lambda c: sum(1 for r, _ in off if 0.8 * c[0] <= r <= 1.25 * c[0]))[0]
        members = [x for x in off if 0.8 * centre <= x[0] <= 1.25 * centre]
        if len(members) < OTHER_BASE_MIN_ROWS:
            break
        centres.append(centre)
        out.extend(k for _, k in members)
        off = [x for x in off if not (0.8 * centre <= x[0] <= 1.25 * centre)]
    if centres:
        lo, hi = 0.4 * min(centres), min(0.45, 1.6 * max(centres))
        out.extend(k for k, fv, pct in rows if pct < 5 * res and lo <= fv / pct / own <= hi)
    return out, own_rows


# Groups that are a coarser or looser reading of the schedule than the filer's regular rows:
# rows built from axis members, cash and money-market lines, and lines without cost in a filing
# whose rows carry cost (affiliate-table lines, typo'd headings, marks on unfunded commitments).
COARSE_SIGS = frozenset({"cash_equiv", "no_cost"})
# Groups of regular-looking instrument rows that only differ from the majority in layout. They
# are a note schedule (a JV's portfolio) for some filers and a plain part of the schedule for
# others (an industry, the warrants, the rows of one page).
REGULAR_SIGS = frozenset({"no_footnote", "no_principal_or_shares", "unpiped", "no_cost_inst"})
REGULAR_PREFIXES = ("words:", "shape:", "section:", "custom:")


def _is_coarse(sig: str) -> bool:
    return sig.startswith("member_fill:") or sig in COARSE_SIGS


def _is_regular(sig: str) -> bool:
    return sig in REGULAR_SIGS or sig.startswith(REGULAR_PREFIXES)


def _is_protected(sig: str) -> bool:
    """Regular rows the search keeps whenever the rest reconciles. Rows written in another table
    layout altogether (no pipes in a piped filing, another section label) are the exception: that
    is how a note's schedule looks (CION, 2026: its joint venture's 14 rows, unpiped)."""
    return _is_regular(sig) and sig != "unpiped" and not sig.startswith("section:")


def _fill_rows(mask: int, ns: list[int], fill: list[bool]) -> int:
    """Rows built from axis members among the groups a candidate keeps."""
    return sum(n for i, (n, f) in enumerate(zip(ns, fill, strict=True)) if f and mask >> i & 1)


def _choose_cluster_drops(clusters: pl.DataFrame,
                          repeats: dict[tuple[str, object], float] | None = None) -> pl.DataFrame:
    """For filings whose detail overshoots the reported total by >2%, pick the subset of
    format clusters whose fair value best matches the total (exact search when few clusters)
    and return the clusters to drop.

    `repeats` is the fair value already taken out per filing-period as repeated lines (R7c) or
    as a joint venture's own portfolio. It
    counts towards the 2% test: a filing that overshot before those lines went has duplicate
    material, and what is left of it (lines R7c could not match by name) is still for the search
    to find, as long as the remainder overshoots at all."""
    out: list[dict] = []
    if clusters.is_empty():
        return pl.DataFrame(schema={"adsh": pl.Utf8, "ddate": pl.Date, "sig": pl.Utf8})
    repeats = repeats or {}
    for (adsh, ddate), g in clusters.group_by(["adsh", "ddate"]):
        total = float(g["total_fv"][0])
        sigs = g["sig"].to_list()
        fvs = [float(x or 0.0) for x in g["fv"].to_list()]
        ns = g["n"].to_list()
        taken = repeats.get((adsh, ddate)) or 0.0
        if sum(fvs) + taken <= 1.02 * total or (taken and sum(fvs) <= 1.003 * total):
            # Within tolerance the search stays out, with one exception: a single group of lines
            # that are not regular rows (cash and money-market funds, cost-less lines, headings,
            # built member rows) whose removal leaves the reported total to 0.05%. Morgan Stanley
            # Direct Lending's schedule ends with $69-72m of cash equivalents that its total
            # investments exclude (1.8% over); Blackstone Secured Lending's with $124m.
            over = sum(fvs) - total
            if over > 0.003 * total:
                hits = [(abs(over - fvs[i]), i) for i in range(len(sigs))
                        if sigs[i] != "__keep__" and not _is_protected(sigs[i])
                        and abs(over - fvs[i]) <= 0.0005 * total]
                if hits:
                    out.append({"adsh": adsh, "ddate": ddate, "sig": sigs[min(hits)[1]]})
            continue
        k = len(sigs)
        if k > 16:
            # too many clusters for the exact search: fold the smallest (by fair value) into
            # __keep__ so that at most 15 stay separately droppable
            idx = sorted(range(k), key=lambda i: (sigs[i] == "__keep__", -abs(fvs[i])))
            fold = set(idx[15:])
            keep_fv = sum(fvs[i] for i in range(k) if sigs[i] == "__keep__" or i in fold)
            keep_n = sum(ns[i] for i in range(k) if sigs[i] == "__keep__" or i in fold)
            rest = [i for i in range(k) if sigs[i] != "__keep__" and i not in fold]
            sigs = ["__keep__"] + [sigs[i] for i in rest]
            fvs = [keep_fv] + [fvs[i] for i in rest]
            ns = [keep_n] + [ns[i] for i in rest]
            k = len(sigs)
        keep_mask = sum(1 << i for i in range(k) if sigs[i] == "__keep__")
        best: tuple[float, int, int] | None = None  # (abs error, -kept_n, mask)
        # rows that are a coarser or looser reading of the schedule: built member rows, and cash
        # and money-market lines (part of total investments for few filers)
        fill = [_is_coarse(s) for s in sigs]
        # exact band first; when nothing lands there, accept a wider one (filers whose
        # tagged detail is chronically a few percent short of the reported total)
        for lo, hi in ((0.95, 1.03), (0.85, 1.05), (0.8, 1.15)):
            cands: list[tuple[float, int, int]] = []
            for mask in range(1, 1 << k):
                if mask & keep_mask != keep_mask:
                    continue
                kept = sum(fvs[i] for i in range(k) if mask >> i & 1)
                if not (lo * total <= kept <= hi * total):
                    continue
                kept_n = sum(ns[i] for i in range(k) if mask >> i & 1)
                cands.append((abs(kept - total), -kept_n, mask))
            if cands:
                # Regular rows go only when nothing else reconciles: if dropping defect and
                # coarse groups alone lands within 3% of the total, the search stays among those
                # readings. Otherwise it fits the last percent with an industry or the warrants
                # (Trinity, Q3 2023: 45 loans, 132 warrants and 38 equity positions dropped and
                # 11 cost-less subtotals kept, because that sum was $0.1m closer).
                # The exception is a filing that reconciles to the dollar once a single group goes
                # (SLR, Q4 2025: its senior lending program's 25 loans, printed without par; the
                # rest then adds up to 100.00%). One group cannot land there by chance the way a
                # combination of a dozen can.
                # Rows known by name as a joint venture's go whenever the filing then reconciles
                # within 1%: with them kept, a cash line of the same size is what fits (CION, Q2
                # 2025: $61.0m of money-market funds against $61.1m of the venture's rows).
                jv_mask = sum(1 << i for i in range(k) if sigs[i] == "jv_known")
                if jv_mask and PREFER_REGULAR:
                    cands = [c for c in cands if not c[2] & jv_mask and c[0] <= 0.01 * total] or cands
                regular_mask = sum(1 << i for i in range(k) if _is_protected(sigs[i]))
                safe = [c for c in cands if c[2] & regular_mask == regular_mask and c[0] <= 0.03 * total]
                full = (1 << k) - 1
                single = [c for c in cands if c[0] <= 0.0005 * total and (full & ~c[2]).bit_count() == 1]
                if single and PREFER_REGULAR:
                    cands = single
                elif safe and PREFER_REGULAR:
                    cands = safe
                best = min(cands)
                # Rows built from axis members and the filer's own tagged rows can describe the
                # same positions (Stellus, Q1 2026: 18 issuer-level rows against 55 loans; Trinity,
                # Q4 2025: 56 against 127 loans; PennantPark, Q4 2024: the senior loan fund's line
                # plus cash against 92 loans). The built rows are the coarser reading and often
                # land a little closer to the total. A reading that is nearly as close (within one
                # point of the best, or half a point of the total), keeps fewer built rows and
                # more rows overall is the detail.
                best_fill = _fill_rows(best[2], ns, fill)
                better = [
                    (_fill_rows(c[2], ns, fill), c) for c in cands
                    if c[0] <= max(0.005 * total, best[0] + 0.01 * total) and -c[1] > -best[1]
                ]
                better = [b for b in better if b[0] < best_fill]
                if better:
                    best = min(better)[1]
                break
        if best is not None:
            # Parsimony: a group of regular-looking rows is only dropped when that moves the fit
            # by more than 0.3% of the total. Otherwise the search trims the last few thousand
            # dollars with whatever small group happens to fit (WhiteHorse, Q1 2026: 41 rows
            # worth $0.4m in all).
            err, _, mask = best
            for i in sorted(range(k), key=lambda i: abs(fvs[i])):
                if mask >> i & 1 or not _is_regular(sigs[i]) or abs(fvs[i]) > 0.003 * total:
                    continue
                kept = sum(fvs[j] for j in range(k) if mask >> j & 1) + fvs[i]
                if abs(kept - total) <= err + 0.003 * total and kept <= 1.03 * total:
                    mask |= 1 << i
                    err = max(err, abs(kept - total))
            best = (err, best[1], mask)
        if best is None:
            # no combination reconciles: still drop any single group worth more than half the
            # reported total (a category subtotal or a note-level schedule), never the core rows
            for i in range(k):
                if sigs[i] != "__keep__" and fvs[i] >= 0.5 * total:
                    out.append({"adsh": adsh, "ddate": ddate, "sig": sigs[i]})
            continue
        mask = best[2]
        for i in range(k):
            if not (mask >> i & 1):
                out.append({"adsh": adsh, "ddate": ddate, "sig": sigs[i]})
    return pl.DataFrame(out, schema={"adsh": pl.Utf8, "ddate": pl.Date, "sig": pl.Utf8})


def _kept_errors(groups: pl.DataFrame, drops: pl.DataFrame) -> dict[tuple[str, object], float]:
    """Distance between the kept detail and the reported total per filing-period."""
    dropped = set(drops.select("adsh", "ddate", "sig").iter_rows()) if not drops.is_empty() else set()
    kept: dict[tuple[str, object], list[float]] = {}
    for adsh, ddate, sig, fv, total in groups.select("adsh", "ddate", "sig", "fv", "total_fv").iter_rows():
        acc = kept.setdefault((adsh, ddate), [0.0, float(total)])
        if (adsh, ddate, sig) not in dropped:
            acc[0] += float(fv or 0.0)
    return {k: abs(v[0] - v[1]) for k, v in kept.items()}


def _deoverlap(values: list[float]) -> list[float]:
    """Members of one axis that do not overlap. Filers tag a combined member beside its parts
    (Oaktree: "control and affiliate" = "control" + "affiliate") and the same amount under two
    member names ("affiliate" and "non-controlled affiliate"); summing them all counts those
    positions twice. A value that equals the sum of two or more smaller ones is the combined
    member and is left out; equal values count once."""
    keep = sorted(set(values), reverse=True)
    changed = True
    while changed:
        changed = False
        for x in keep:
            smaller = [y for y in keep if y < x]
            tol = max(1000.0, 0.0001 * x)
            if any(abs(sum(c) - x) <= tol
                   for r in range(2, len(smaller) + 1) for c in itertools.combinations(smaller, r)):
                keep.remove(x)
                changed = True
                break
    return keep


def _pick_total(cands: list[tuple[float, int, str]], assets: float | None,
                partials: list[float] | None = None) -> tuple[float | None, str | None]:
    """The reported total among the candidates (value, priority, source) of one filing-period.

    Total investments cannot exceed total assets, so candidates above assets are out whenever
    another one is not. A value that two different sources agree on (the balance-sheet line and
    the sum of the affiliation members, say) is the total; with several such values the
    higher-priority source wins. Next, a tagged total that equals the sum of some of one axis's
    members (`partials`): the other members of that axis overlap them (Blue Owl 2023: "affiliated"
    beside "controlled" and "non-controlled affiliated"; SLR 2022: a bucket repeated from the
    affiliate table). Without any agreement a tagged total goes before an axis sum, and a total
    that includes cash equivalents comes last; among equals the one closest to total assets is
    taken: a lone undimensioned fact can be one category only (Saratoga, PhenixFIN)."""
    if not (assets and assets > 0):
        top = [c for c in cands if c[1] == 1]
        best = max(top) if top else None
        return (best[0], best[2]) if best else (None, None)
    in_band = [c for c in cands if 0.3 * assets <= c[0] <= 1.2 * assets]
    valid = [c for c in in_band if c[0] <= 1.005 * assets] or in_band
    if not valid:
        return None, None
    agreed = [c for c in valid
              if any(o[2] != c[2] and abs(o[0] - c[0]) <= 0.002 * c[0] for o in valid)]
    if not agreed:
        agreed = [c for c in valid
                  if c[1] < 4 and any(abs(p - c[0]) <= 0.0002 * c[0] for p in partials or [])]
    if agreed:
        best = min(agreed, key=lambda c: (c[1], abs(c[0] / assets - 1)))
    else:
        tier = [c for c in valid if c[1] < 4] or [c for c in valid if c[1] < 5] or valid
        best = min(tier, key=lambda c: abs(c[0] / assets - 1) + c[1] * 0.001)
    return best[0], best[2]


def _build_filing_totals(con: duckdb.DuckDBPyConnection) -> None:
    """Reported total investments per filing/period (temp tables total_candidates, filing_totals)."""
    # Candidates: the undimensioned schedule total; the undimensioned
    # InvestmentsFairValueDisclosure; a single-axis fact whose member is a "total investments"
    # member (KBDC, PhenixFIN, Princeton tag the total only that way); the sum of one axis's
    # non-overlapping members for affiliation / ownership-bucket axes (SLR, Oxford Square).
    con.execute(
        f"""
        CREATE OR REPLACE TEMP TABLE one_axis AS
        SELECT DISTINCT adsh, ddate, tag, value,
               regexp_extract(segments, '^([A-Za-z]+Axis)\\(', 1) AS axis,
               regexp_extract(segments, '=([A-Za-z0-9_]+)\\(', 1) AS member
        FROM raw.num
        WHERE tag IN ('InvestmentOwnedAtFairValue', 'InvestmentsFairValueDisclosure') AND qtrs = 0
          AND dimn = 1 AND {USD_ONLY}
        """
    )
    axis_sums = []
    partials: dict[tuple[str, object], list[float]] = {}
    # "non-accrual" and "restricted" members cut across the categories of their axis (Nuveen
    # Churchill, TriplePoint): they are not part of a sum
    for adsh, ddate, axis, values in con.execute(
        """
        SELECT adsh, ddate, axis, list(value) FROM one_axis
        WHERE axis IN ('InvestmentIssuerAffiliationAxis', 'InvestmentHoldingsAxis',
                       'ConsolidatedEntitiesAxis', 'InvestmentTypeAxis')
          AND NOT regexp_matches(member, '(?i)total|cash|non_?accrual|restrict') AND value > 0
        GROUP BY adsh, ddate, tag, axis HAVING count(*) BETWEEN 2 AND 8
        """
    ).fetchall():
        parts = _deoverlap(values)
        if len(parts) >= 2:
            axis_sums.append((adsh, ddate, float(sum(parts)), 4, "sum over " + axis))
            partials.setdefault((adsh, ddate), []).extend(
                float(sum(c)) for r in range(2, len(parts)) for c in itertools.combinations(parts, r)
            )
    con.register(
        "axis_sum",
        pl.DataFrame(axis_sums, schema={"adsh": pl.Utf8, "ddate": pl.Date, "value": pl.Float64,
                                        "prio": pl.Int32, "source": pl.Utf8}, orient="row"),
    )
    con.execute(
        f"""
        CREATE OR REPLACE TEMP TABLE total_candidates AS
        WITH a AS (
            SELECT adsh, ddate, max(value) AS assets FROM raw.num
            WHERE tag = 'Assets' AND qtrs = 0 AND (segments IS NULL OR segments = '') GROUP BY 1, 2
        ),
        undim AS (
            SELECT adsh, ddate, value,
                   CASE WHEN tag = 'InvestmentOwnedAtFairValue' THEN 1 ELSE 2 END AS prio,
                   'undimensioned ' || tag AS source
            FROM raw.num
            WHERE tag IN ('InvestmentOwnedAtFairValue', 'InvestmentsFairValueDisclosure') AND qtrs = 0
              AND (segments IS NULL OR segments = '') AND {USD_ONLY}
        ),
        total_member AS (
            SELECT adsh, ddate, value, CASE WHEN contains(member, 'CashEquivalents') THEN 5 ELSE 3 END AS prio,
                   'member ' || member AS source
            FROM one_axis
            WHERE regexp_matches(member,
                  '^(Total)?((Portfolio|Securities)?Investments?|InvestmentsInSecurities(AndCashEquivalents)?)(AtFairValue)?Member$')
        ),
        cand AS (
            SELECT * FROM undim UNION ALL SELECT * FROM total_member
            UNION ALL SELECT adsh, ddate, value, prio, source FROM axis_sum
        )
        SELECT c.adsh, c.ddate, c.value, c.prio, c.source, a.assets,
               a.assets > 0 AND c.value BETWEEN 0.3 * a.assets AND 1.2 * a.assets AS in_band
        FROM cand c LEFT JOIN a USING (adsh, ddate)
        WHERE c.value > 0
        """
    )
    picked = [
        (adsh, ddate, *_pick_total([tuple(c) for c in cands], assets, partials.get((adsh, ddate))))
        for adsh, ddate, assets, cands in con.execute(
            """
            SELECT adsh, ddate, any_value(assets), list((value, prio, source))
            FROM total_candidates GROUP BY 1, 2
            """
        ).fetchall()
    ]
    # FS KKR Capital and its sister funds list every loan at its full commitment and take the
    # undrawn part off per category ("Funded senior secured loans - first lien 9,336.2; Unfunded
    # loan commitments (807.1); net 8,529.1"). The balance-sheet total is net, the rows add up to
    # the funded figure: 7% more at FSK, which sent the R9 search looking for $1bn of rows to
    # drop (its $1.4bn joint venture in most quarters). Compare the rows with the gross total.
    # (Capped at a quarter of the total: NMF SLF I once tagged its whole portfolio as unfunded.)
    unfunded = {
        (adsh, ddate): float(v)
        for adsh, ddate, v in con.execute(
            """
            SELECT u.adsh, u.ddate, sum(abs(u.value))
            FROM one_axis u
            WHERE u.tag = 'InvestmentOwnedAtFairValue' AND starts_with(u.member, 'Unfunded')
              AND EXISTS (SELECT 1 FROM one_axis f WHERE f.adsh = u.adsh AND f.ddate = u.ddate
                          AND f.tag = u.tag AND f.axis = u.axis AND starts_with(f.member, 'Funded'))
            GROUP BY 1, 2
            """
        ).fetchall()
    }
    picked = [
        (adsh, ddate, total + unfunded[(adsh, ddate)], source + " + unfunded commitments netted per category")
        if (adsh, ddate) in unfunded and total and 0.005 * total <= unfunded[(adsh, ddate)] <= 0.25 * total
        else (adsh, ddate, total, source)
        for adsh, ddate, total, source in picked
    ]
    con.register(
        "picked_totals",
        pl.DataFrame(picked, schema={"adsh": pl.Utf8, "ddate": pl.Date, "total_fv": pl.Float64,
                                     "total_source": pl.Utf8}, orient="row"),
    )
    con.execute(
        """
        CREATE OR REPLACE TEMP TABLE filing_totals AS
        WITH a AS (
            SELECT adsh, ddate, max(value) AS assets FROM raw.num
            WHERE tag = 'Assets' AND qtrs = 0 AND (segments IS NULL OR segments = '') GROUP BY 1, 2
        )
        SELECT adsh, ddate, b.total_fv, b.total_source, a.assets FROM picked_totals b FULL JOIN a USING (adsh, ddate)
        """
    )
    con.execute("DROP TABLE IF EXISTS one_axis")


def _camel_expr(col: str) -> str:
    """SQL: 'ArborWorksHoldcoLLCClassAUnitsMember' -> 'Arbor Works Holdco LLC Class A Units'."""
    x = f"regexp_replace({col}, 'Member$', '')"
    x = f"regexp_replace({x}, '([a-z0-9])([A-Z])', '\\1 \\2', 'g')"
    x = f"regexp_replace({x}, '([A-Z])([A-Z][a-z])', '\\1 \\2', 'g')"
    x = f"regexp_replace({x}, '([A-Za-z])([0-9])', '\\1 \\2', 'g')"
    return f"trim(regexp_replace({x}, '_', ' ', 'g'))"


_PHRASE_STOP = frozenset({
    "united", "states", "canada", "debt", "equity", "investments", "investment", "securities",
    "portfolio", "company", "companies", "senior", "secured", "first", "second", "lien", "non",
    "control", "controlled", "affiliate", "affiliated", "unaffiliated", "loan", "loans", "notes",
    "term", "total", "sub", "subtotal", "warrants", "warrant", "preferred", "common", "stock",
    "type", "of", "in", "issuer", "name", "industry", "level", "cash", "equivalents",
})


def _learn_industry_phrases(rows: list[tuple[int, str]]) -> list[str]:
    """Industry names that filers write between the category heads and the issuer without
    tagging them (Trinity: "... United States Space Technology Rocket Lab USA, Inc. ...").
    A leading phrase of 1-5 words is an industry when, within one BDC, it precedes at least
    three different issuers."""
    from collections import defaultdict

    tails: dict[tuple[int, str], set[str]] = defaultdict(set)
    for cik, ident in rows:
        words = head_stripped_words(ident)
        for k in range(1, min(6, len(words) - 1)):
            prefix = " ".join(words[:k])
            if CORP_SUFFIX_RE.search(prefix) or not prefix[0].isalpha() or not prefix[0].isupper():
                continue
            if prefix.endswith(",") or prefix.split()[-1].lower() in ("and", "&", "of", "the"):
                continue
            if any(w.lower().strip(",") in _PHRASE_STOP for w in prefix.split()):
                continue
            # count distinct companies, not distinct spellings: "Blackbird Purchaser, Inc.",
            # "Blackbird Purchaser, Inc 2" and "Higginbotham Insurance Agency Inc., HIG Operations
            # Holdings Inc." are one company each, so only the first word of the normalised tail
            # counts, and a tail that normalises to nothing counts for nothing
            tail = normalize_issuer(re.sub(r"\s+\d{1,3}$", "", " ".join(words[k:])))
            if tail:
                tails[(cik, prefix)].add(tail.split()[0])
    learned = {prefix for (_, prefix), t in tails.items() if len(t) >= 3}
    return sorted(learned, key=len, reverse=True)


def _apply_ix_facts(con: duckdb.DuckDBPyConnection) -> None:
    """Where facts read from the filing itself (raw.ix_facts, see `soi ixfacts`) list more
    holdings than the bulk data set for a filing-period, replace the bulk facts of that
    filing-period with them. GSBD's bulk rows are 8-12% short every quarter since 2025."""
    con.execute("CREATE OR REPLACE TEMP TABLE ix_override (adsh VARCHAR, ddate DATE)")
    if not table_exists(con, "raw", "ix_facts"):
        return
    fv = ", ".join(f"'{t}'" for t in FV_TAGS)
    con.execute(
        f"""
        INSERT INTO ix_override
        WITH ix AS (
            SELECT adsh, ddate, count(DISTINCT identifier) AS n_ix, sum(value) AS fv_ix
            FROM (SELECT DISTINCT adsh, ddate, identifier, value FROM raw.ix_facts
                  WHERE tag IN ({fv}) AND uom = 'USD')
            GROUP BY 1, 2
        ),
        bulk AS (
            SELECT adsh, ddate, count(DISTINCT identifier) AS n_bulk, sum(value) AS fv_bulk
            FROM (SELECT DISTINCT adsh, ddate, identifier, value FROM facts_num
                  WHERE tag IN ({fv}) AND identifier <> '')
            GROUP BY 1, 2
        )
        SELECT ix.adsh, ix.ddate FROM ix LEFT JOIN bulk USING (adsh, ddate)
        LEFT JOIN filing_totals t USING (adsh, ddate)
        WHERE ix.n_ix >= 20
          AND (ix.n_ix > 1.02 * coalesce(bulk.n_bulk, 0)
               -- the same holdings with values missing: Gladstone Capital's bulk rows are all
               -- there but add up to 94-97% of the filing's (two tranches under one label keep
               -- one value); the filing's own facts add up to the reported total
               OR (ix.n_ix >= bulk.n_bulk AND ix.fv_ix > 1.003 * bulk.fv_bulk AND t.total_fv > 0
                   AND abs(ix.fv_ix / t.total_fv - 1) < abs(bulk.fv_bulk / t.total_fv - 1)))
        """
    )
    con.execute(
        f"""
        DELETE FROM facts_num WHERE (adsh, ddate) IN (SELECT (adsh, ddate) FROM ix_override);
        INSERT INTO facts_num
        SELECT x.adsh, x.ddate, x.identifier, '' AS legal_entity, '' AS jv_entity,
               'InvestmentIdentifierAxis(ix)=' || x.identifier || '()' AS segments,
               x.tag, x.value, NULL AS footnote
        FROM raw.ix_facts x JOIN ix_override o USING (adsh, ddate)
        WHERE x.value IS NOT NULL AND x.tag IN ({", ".join(f"'{t}'" for t in NUM_TAGS)})
          AND NOT (regexp_matches(x.uom, '^[A-Z]{{3}}$') AND x.uom <> 'USD')
        """
    )


def _build_member_axis_rows(con: duckdb.DuckDBPyConnection) -> None:
    """Holdings tagged as explicit axis-member combinations (temp tables member_ident,
    facts_member). A row is a leaf when no other row of the filing-period carries a strict
    superset of its members (category subtotals are subsets of their holdings). The leaf's
    identifier is its member names, the axis with the most distinct members first (the issuer
    axis), so that the text parser sees "Issuer | Instrument | Industry".

    Member rows are used in two ways: as the whole schedule when the filing-period has almost no
    identifier-axis rows ('member'), or as fill-in rows whose fair value matches no
    identifier-axis row ('member_fill', e.g. Horizon's warrants). The reconciliation-gated
    cluster search (R9) drops leftover category rows by axis set."""
    fv_cost = ", ".join(f"'{t}'" for t in FV_TAGS + COST_TAGS)
    con.execute(
        f"""
        CREATE OR REPLACE TEMP TABLE member_ctx AS
        SELECT adsh, ddate, segments,
               list_sort(list_filter(string_split(regexp_replace(segments, '\\([^)]*\\)', '', 'g'), ';'),
                                     x -> x <> '')) AS toks,
               max(value) FILTER (WHERE tag IN ({", ".join(f"'{t}'" for t in FV_TAGS)})) AS fv
        FROM raw.num
        WHERE qtrs = 0 AND dimn > 0 AND tag IN ({fv_cost})
          AND segments NOT LIKE '%InvestmentIdentifierAxis%'
          AND NOT regexp_matches(segments, '{MEMBER_SKIP_AXES}')
          AND {USD_ONLY}
        GROUP BY adsh, ddate, segments
        """
    )
    con.execute(
        """
        CREATE OR REPLACE TEMP TABLE member_leaf AS
        WITH sup AS (
            SELECT a.adsh, a.ddate, a.segments, a.fv, b.fv AS child_fv, len(b.toks) AS depth
            FROM member_ctx a JOIN member_ctx b ON a.adsh = b.adsh AND a.ddate = b.ddate
                 AND len(b.toks) > len(a.toks) AND list_has_all(b.toks, a.toks)
        ),
        -- immediate children: the supersets at the shallowest depth below the row
        agg AS (
            SELECT adsh, ddate, segments, any_value(fv) AS fv,
                   sum(child_fv) FILTER (WHERE depth = mind) AS child_sum
            FROM (SELECT *, min(depth) OVER (PARTITION BY adsh, ddate, segments) AS mind FROM sup)
            GROUP BY 1, 2, 3
        ),
        -- a row with supersets is a subtotal when its fair value equals its children's sum
        -- (SuRo tags a company's common stock beside its share-class rows: that one stays)
        parents AS (
            SELECT adsh, ddate, segments FROM agg
            WHERE fv IS NULL OR child_sum IS NULL OR abs(fv - child_sum) <= 0.02 * greatest(abs(fv), 1)
               OR fv > child_sum
        )
        SELECT m.* FROM member_ctx m ANTI JOIN parents USING (adsh, ddate, segments)
        """
    )
    con.execute(
        f"""
        CREATE OR REPLACE TEMP TABLE member_ident AS
        WITH ic AS (
            SELECT adsh, ddate, count(DISTINCT identifier) AS n_ident,
                   list(DISTINCT value) AS ident_fvs
            FROM facts_num
            WHERE tag IN ({", ".join(f"'{t}'" for t in FV_TAGS)}) AND identifier <> ''
              AND legal_entity = '' AND jv_entity = ''
            GROUP BY 1, 2
        ),
        lc AS (SELECT adsh, ddate, count(*) FILTER (WHERE fv IS NOT NULL) AS n_leaf FROM member_leaf GROUP BY 1, 2),
        mode AS (
            SELECT l.adsh, l.ddate, ic.ident_fvs,
                   CASE WHEN coalesce(ic.n_ident, 0) < {MEMBER_MODE_MAX_IDENT} AND l.n_leaf >= {MEMBER_MIN_LEAVES}
                             THEN 'member'
                        WHEN ic.n_ident >= {MEMBER_MODE_MAX_IDENT} AND l.n_leaf >= {MEMBER_MIN_LEAVES}
                             AND t.total_fv > 0 THEN 'member_fill' END AS src
            FROM lc l LEFT JOIN ic USING (adsh, ddate)
            LEFT JOIN filing_totals t USING (adsh, ddate)
        ),
        -- a joint venture or senior loan program broken down by industry, currency, issuer or
        -- type is the venture's own portfolio, not the BDC's (Bain Capital Specialty Finance:
        -- 30 industry x currency lines of its International Senior Loan Program, $700m). A filing
        -- with its own identifier-axis schedule never needs those lines as fill-in rows.
        leaf AS (SELECT *, {_jv_expr()} AS jv FROM member_leaf),
        jv_n AS (SELECT adsh, ddate, jv, count(*) AS n_jv FROM leaf WHERE jv <> '' GROUP BY 1, 2, 3),
        chosen AS (
            SELECT m.adsh, m.ddate, m.segments, m.toks, mo.src
            FROM leaf m JOIN mode mo USING (adsh, ddate)
            LEFT JOIN jv_n j ON j.adsh = m.adsh AND j.ddate = m.ddate AND j.jv = m.jv
            WHERE mo.src = 'member'
               OR (mo.src = 'member_fill' AND NOT list_contains(mo.ident_fvs, m.fv)
                   AND coalesce(j.n_jv, 0) < {JV_BREAKDOWN_MIN_ROWS})
        ),
        tok AS (
            SELECT adsh, ddate, segments, src, unnest(toks) AS tok FROM chosen
        ),
        split AS (
            SELECT adsh, ddate, segments, src, split_part(tok, '=', 1) AS axis, split_part(tok, '=', 2) AS member
            FROM tok
        ),
        axis_card AS (SELECT adsh, ddate, axis, count(DISTINCT member) AS n_members FROM split GROUP BY 1, 2, 3),
        n_rows AS (SELECT adsh, ddate, count(*) AS n_leaf FROM chosen GROUP BY 1, 2),
        -- an axis whose members are nearly one per row names the issuers (or the instruments);
        -- rows without such an axis are category subtotals whatever their depth
        issuer_rows AS (
            SELECT DISTINCT s.adsh, s.ddate, s.segments
            FROM split s JOIN axis_card ac USING (adsh, ddate, axis) JOIN n_rows r USING (adsh, ddate)
            WHERE (ac.n_members >= 3
                   AND ac.axis NOT IN ({", ".join(f"'{a}'" for a in MEMBER_CATEGORY_AXES + MEMBER_MIXED_AXES)}))
               OR (ac.axis IN ({", ".join(f"'{a}'" for a in MEMBER_MIXED_AXES)})
                   AND ac.n_members >= {MEMBER_MIN_LEAVES} AND ac.n_members >= 0.5 * r.n_leaf)
        )
        SELECT s.adsh, s.ddate, s.segments, any_value(s.src) AS src,
               string_agg({_camel_expr("s.member")}, ' | ' ORDER BY ac.n_members DESC, s.axis) AS identifier,
               string_agg(regexp_replace(s.axis, 'Axis$', ''), ',' ORDER BY s.axis) AS axis_set,
               -- JV axes are not used to divert member rows: Saratoga tags its own schedule with
               -- its CLO's member; a JV's own portfolio forms a separate axis set for R9 instead
               '' AS jv_entity
        FROM split s JOIN axis_card ac USING (adsh, ddate, axis)
        JOIN issuer_rows ir USING (adsh, ddate, segments)
        GROUP BY s.adsh, s.ddate, s.segments
        """
    )
    # what the JV rule above took out, per filing-period (counts towards the R9 overshoot test)
    con.execute(
        f"""
        CREATE OR REPLACE TEMP TABLE jv_taken AS
        WITH leaf AS (SELECT *, {_jv_expr()} AS jv FROM member_leaf),
        jv_n AS (SELECT adsh, ddate, jv, count(*) AS n_jv, sum(fv) AS fv FROM leaf WHERE jv <> '' GROUP BY 1, 2, 3)
        SELECT adsh, ddate, sum(fv) AS fv FROM jv_n WHERE n_jv >= {JV_BREAKDOWN_MIN_ROWS} GROUP BY 1, 2
        """
    )
    con.execute(
        f"""
        CREATE OR REPLACE TEMP TABLE facts_member AS
        SELECT n.adsh, n.ddate, m.identifier, m.jv_entity, n.segments, {NUM_TAG_EXPR} AS tag, n.value, n.footnote,
               m.src, m.axis_set
        FROM raw.num n JOIN member_ident m ON m.adsh = n.adsh AND m.ddate = n.ddate AND m.segments = n.segments
        WHERE n.qtrs = 0 AND {NUM_TAG_FILTER} AND {USD_ONLY}
        """
    )


def build_filings(con: duckdb.DuckDBPyConnection) -> None:
    con.execute(
        """
        CREATE OR REPLACE TABLE core.filings AS
        SELECT adsh, any_value(cik) AS cik, any_value(name) AS name, any_value(form) AS form,
               any_value(period) AS period, any_value(filed) AS filed, any_value(fy) AS fy,
               any_value(fp) AS fp, any_value(detail) AS detail, any_value(inlineurl) AS inlineurl,
               min(source_file) AS source_file
        FROM raw.sub GROUP BY adsh
        """
    )


def build_holdings(con: duckdb.DuckDBPyConnection) -> str:
    build_filings(con)
    # Rates are decimals (0.0842). Some filers tag them in percent (8.42) or basis points (842).
    con.execute(
        """
        CREATE OR REPLACE TEMP MACRO fix_rate(x) AS
            CASE WHEN x IS NULL THEN NULL
                 WHEN abs(x) > 100 THEN x / 10000
                 WHEN abs(x) > 1 THEN x / 100
                 ELSE x END
        """
    )

    _build_filing_totals(con)
    num_cols = ",\n".join(
        (f"sum(DISTINCT value) FILTER (WHERE tag = '{t}') AS {c}" if c in AMOUNT_COLS
         else f"max(value) FILTER (WHERE tag = '{t}') AS {c}")
        for t, c in NUM_TAGS.items()
    )
    txt_cols = ",\n".join(
        f"any_value(value) FILTER (WHERE tag = '{t}') AS {c}" for t, c in TXT_TAGS.items()
    )
    member_cols = ",\n".join(f"any_value({_member_expr(a)}) AS {c}" for a, c in MEMBER_AXES.items())

    # 1. facts keyed by (adsh, ddate, identifier, legal entity)
    # Some filers put a date or a number on the identifier axis and name the issuer on other
    # axes (TriplePoint 2022: "InvestmentIdentifierAxis=12/30/2021; PortfolioCompaniesAxis=Cartcom
    # Inc"): the members become the identifier, the date its last segment.
    member_text = (
        "array_to_string(list_transform(list_filter(string_split(regexp_replace(segments, '\\([^)]*\\)', '', 'g'), ';'), "
        "x -> x <> '' AND x NOT LIKE 'InvestmentIdentifierAxis=%'), x -> " + _camel_expr("split_part(x, '=', 2)") + "), ' | ')"
    )
    con.execute(
        f"""
        CREATE OR REPLACE TEMP MACRO ident_text(segments) AS
            CASE WHEN regexp_matches(regexp_extract(segments, '{IDENT_RE}', 1), '^[0-9/. -]{{4,}}$')
                      AND regexp_matches(segments, '[A-Za-z]+Axis\\([^)]*\\)=[A-Za-z0-9_]+Member')
                 THEN {member_text} || ' | ' || regexp_extract(segments, '{IDENT_RE}', 1)
                 ELSE regexp_extract(segments, '{IDENT_RE}', 1) END
        """
    )
    # One identifier per issuer, the tranches told apart by the type axis, and the issuer's total
    # tagged on the identifier alone (MidCap's 10-KT for December 2022: "Lash OpCo, LLC" carries
    # $42.8m as a term loan, -$0.03m as a revolver and $42.8m again without a type). Summed per
    # identifier that is twice the schedule. In such a filing-period the type member becomes part
    # of the identifier; the bare identifier is then the issuer's subtotal and goes with R6.
    type_member = _member_expr("InvestmentTypeAxis")
    con.execute(
        f"""
        CREATE OR REPLACE TEMP TABLE split_mode AS
        WITH f AS (
            SELECT DISTINCT adsh, ddate, regexp_extract(segments, '{IDENT_RE}', 1) AS ident,
                   coalesce({type_member}, '') AS tm, value
            FROM raw.num
            WHERE qtrs = 0 AND segments LIKE '%InvestmentIdentifierAxis%'
              AND tag IN ({", ".join(f"'{t}'" for t in FV_TAGS)}) AND {USD_ONLY}
        ),
        g AS (
            SELECT adsh, ddate, ident, count(DISTINCT tm) FILTER (WHERE tm <> '') AS n_typed,
                   sum(value) FILTER (WHERE tm <> '') AS typed_sum, max(value) FILTER (WHERE tm = '') AS plain
            FROM f GROUP BY 1, 2, 3
        )
        SELECT adsh AS sm_adsh, ddate AS sm_ddate FROM g GROUP BY 1, 2
        HAVING count(*) FILTER (WHERE n_typed >= 2 AND abs(plain - typed_sum) <= greatest(0.005 * abs(plain), 2000))
               >= {SPLIT_MODE_MIN_ISSUERS}
        """
    )
    ident_sql = (
        f"CASE WHEN sm.sm_adsh IS NOT NULL AND {type_member} IS NOT NULL "
        f"THEN ident_text(segments) || ' | ' || {_camel_expr(type_member)} ELSE ident_text(segments) END"
    )
    split_join = "LEFT JOIN split_mode sm ON sm.sm_adsh = adsh AND sm.sm_ddate = ddate"
    con.execute(
        f"""
        CREATE OR REPLACE TEMP TABLE facts_num AS
        SELECT adsh, ddate, {ident_sql} AS identifier,
               coalesce({_member_expr("LegalEntityAxis")}, '') AS legal_entity,
               {_jv_expr()} AS jv_entity,
               segments, {NUM_TAG_EXPR} AS tag, value, footnote
        FROM raw.num {split_join}
        WHERE qtrs = 0 AND segments LIKE '%InvestmentIdentifierAxis%'
          AND {NUM_TAG_FILTER}
          AND {USD_ONLY}
        """
    )
    _apply_ix_facts(con)
    _build_member_axis_rows(con)
    con.execute(
        f"""
        CREATE OR REPLACE TEMP TABLE facts_txt AS
        SELECT adsh, ddate, {ident_sql} AS identifier,
               coalesce({_member_expr("LegalEntityAxis")}, '') AS legal_entity,
               {_jv_expr()} AS jv_entity,
               tag, value
        FROM raw.txt {split_join}
        WHERE segments LIKE '%InvestmentIdentifierAxis%'
          AND tag IN ({", ".join(f"'{t}'" for t in TXT_TAGS)})
        UNION ALL
        SELECT t.adsh, t.ddate, m.identifier, '', m.jv_entity, t.tag, t.value
        FROM raw.txt t JOIN member_ident m ON m.adsh = t.adsh AND m.ddate = t.ddate AND m.segments = t.segments
        WHERE t.tag IN ({", ".join(f"'{t}'" for t in TXT_TAGS)})
        """
    )
    if table_exists(con, "raw", "ix_facts"):
        con.execute(
            f"""
            DELETE FROM facts_txt WHERE (adsh, ddate) IN (SELECT (adsh, ddate) FROM ix_override);
            INSERT INTO facts_txt
            SELECT x.adsh, x.ddate, x.identifier, '', '', x.tag, x.txt
            FROM raw.ix_facts x JOIN ix_override o USING (adsh, ddate)
            WHERE x.txt IS NOT NULL AND x.tag IN ({", ".join(f"'{t}'" for t in TXT_TAGS)})
            """
        )
    con.execute(
        f"""
        CREATE OR REPLACE TEMP TABLE footnotes AS
        SELECT adsh, ddate, identifier, legal_entity, footnote
        FROM (
            SELECT adsh, ddate, {ident_sql} AS identifier,
                   coalesce({_member_expr("LegalEntityAxis")}, '') AS legal_entity,
                   unnest(string_split(footnote, ' | ')) AS footnote
            FROM raw.num {split_join} WHERE segments LIKE '%InvestmentIdentifierAxis%' AND footlen > 0
            UNION ALL
            SELECT adsh, ddate, {ident_sql},
                   coalesce({_member_expr("LegalEntityAxis")}, ''),
                   unnest(string_split(footnote, ' | '))
            FROM raw.txt {split_join} WHERE segments LIKE '%InvestmentIdentifierAxis%' AND footlen > 0
            UNION ALL
            SELECT n.adsh, n.ddate, m.identifier, '', unnest(string_split(n.footnote, ' | '))
            FROM raw.num n JOIN member_ident m ON m.adsh = n.adsh AND m.ddate = n.ddate AND m.segments = n.segments
            WHERE n.footlen > 0
        )
        WHERE identifier <> '' AND trim(footnote) <> ''
        """
    )
    if table_exists(con, "raw", "ix_footnotes"):
        con.execute(
            """
            INSERT INTO footnotes
            SELECT adsh, period_end AS ddate, regexp_replace(identifier, '[–—‑]', '-', 'g'), '' AS legal_entity, footnote
            FROM raw.ix_footnotes WHERE trim(footnote) <> ''
            """
        )
    con.execute(
        """
        CREATE OR REPLACE TEMP TABLE footnote_agg AS
        SELECT adsh, ddate, identifier, legal_entity,
               string_agg(DISTINCT footnote, ' || ') AS footnote_text,
               bool_or(length(footnote) < 400 AND regexp_matches(footnote, ?)
                       AND NOT regexp_matches(footnote, ?)) AS nonaccrual_fn
        FROM footnotes GROUP BY adsh, ddate, identifier, legal_entity
        """,
        [NONACCRUAL_RE, NONACCRUAL_NEG_RE],
    )
    con.execute(
        f"""
        CREATE OR REPLACE TEMP TABLE pivot_all AS
        SELECT adsh, ddate, identifier, legal_entity, jv_entity,
               {num_cols},
               {member_cols},
               count(DISTINCT segments) AS n_segments,
               'ident' AS src, NULL::VARCHAR AS axis_set
        FROM facts_num
        WHERE identifier <> ''
        GROUP BY adsh, ddate, identifier, legal_entity, jv_entity
        UNION ALL
        SELECT f.adsh, f.ddate, f.identifier, '' AS legal_entity, f.jv_entity,
               {num_cols},
               {member_cols},
               count(DISTINCT segments) AS n_segments,
               any_value(f.src) AS src, any_value(f.axis_set) AS axis_set
        FROM facts_member f
        GROUP BY f.adsh, f.ddate, f.identifier, f.jv_entity
        """
    )
    con.execute(
        f"""
        CREATE OR REPLACE TEMP TABLE pivot_txt AS
        SELECT adsh, ddate, identifier, legal_entity, {txt_cols}
        FROM facts_txt WHERE identifier <> '' AND jv_entity = ''
        GROUP BY adsh, ddate, identifier, legal_entity
        """
    )
    # Holdings of non-consolidated JVs / senior loan programs are tagged in the notes with an
    # extra axis; keep them apart from the BDC's own schedule.
    con.execute(
        f"""
        CREATE OR REPLACE TEMP TABLE pivot_num AS
        SELECT * EXCLUDE (jv_entity, fair_value, cost, spread, rate, pik_rate, shares),
               -- (legal-entity rows are diverted below)
               coalesce(fair_value, fair_value_alt, fair_value_alt2) AS fair_value,
               coalesce(cost, cost_alt, cost_alt2, cost_alt3) AS cost,
               -- a few filers tag some spreads a hundredfold too small (Morgan Stanley Direct
               -- Lending, Q2 2026: 0.0005 for a 5% spread); no loan spread is under 50 bp
               CASE WHEN coalesce(spread, spread_alt, spread_alt2) > 0
                     AND coalesce(spread, spread_alt, spread_alt2) < 0.005
                     AND coalesce(spread, spread_alt, spread_alt2) * 100 <= 0.25
                    THEN coalesce(spread, spread_alt, spread_alt2) * 100
                    ELSE coalesce(spread, spread_alt, spread_alt2) END AS spread,
               coalesce(rate, rate_alt, rate_alt2) AS rate,
               coalesce(pik_rate, pik_alt, pik_alt2, pik_alt3) AS pik_rate,
               coalesce(shares, units_alt) AS shares,
               {SIG_EXPR} AS sig
        FROM pivot_all WHERE jv_entity = '' AND legal_entity = ''
        """
    )
    con.execute(
        """
        CREATE OR REPLACE TABLE core.holdings_jv AS
        SELECT f.cik, a.ddate AS period_end, a.adsh,
               CASE WHEN a.jv_entity <> '' THEN a.jv_entity ELSE a.legal_entity END AS jv_entity,
               a.identifier, a.fair_value, a.cost, a.principal, a.rate, a.spread, a.pik_rate
        FROM pivot_all a JOIN core.filings f USING (adsh)
        WHERE a.jv_entity <> '' OR a.legal_entity <> ''
        """
    )

    # 2. parse identifiers in Python (distinct strings only)
    # industry vocabulary observed in tagged data helps strip industry names from identifiers
    extra_industries = tuple(
        r[0] for r in con.execute(
            # a filer that tags a company name as its "industry" must not turn that name into a
            # heading that gets stripped from every identifier ("Tivity Health" -> "Inc.")
            "SELECT industry_name FROM (SELECT coalesce(industry_name, regexp_replace(industry_enum, '^.*[#:]', '')) "
            "AS industry_name, count(DISTINCT identifier) n FROM pivot_txt GROUP BY 1) "
            "WHERE industry_name IS NOT NULL AND length(industry_name) BETWEEN 4 AND 60 AND n >= 3 "
            "AND NOT regexp_matches(industry_name, '(?i)\\b(inc|llc|corp|corporation|ltd|lp|l\\.p\\.|holdings?|co|company|group|partners)\\b')"
        ).fetchall()
    )
    learned = _learn_industry_phrases(
        con.execute(
            "SELECT DISTINCT f.cik, n.identifier FROM pivot_num n JOIN core.filings f USING (adsh) "
            "WHERE n.identifier NOT LIKE '%|%' AND length(n.identifier) BETWEEN 20 AND 400"
        ).fetchall()
    )
    extra_industries = tuple(dict.fromkeys(extra_industries + tuple(learned)))
    idents = con.execute("SELECT DISTINCT identifier FROM pivot_num").pl()
    parsed_rows, parent_rows = [], []
    for i in idents["identifier"].to_list():
        p = parse_identifier(i, extra_industries)
        parsed_rows.append(
            {
                "identifier": i,
                "issuer_name": p.issuer_name,
                "issuer_norm": p.issuer_norm,
                "instrument_type": p.instrument_type,
                "instrument_subtype": p.instrument_subtype,
                "is_debt_text": p.is_debt,
                "is_total_row": p.is_total_row or p.issuer_name.strip() == "",
                "maturity_text": p.maturity_text,
                "par_amount": p.par_amount,
                "ident_key": p.ident_key,
            }
        )
        parent_rows.extend({"identifier": i, "parent": par} for par in candidate_parents(i))
    _strip_shared_sequence(parsed_rows)
    parsed = pl.DataFrame(
        parsed_rows,
        schema={
            "identifier": pl.Utf8, "issuer_name": pl.Utf8, "issuer_norm": pl.Utf8,
            "instrument_type": pl.Utf8, "instrument_subtype": pl.Utf8, "is_debt_text": pl.Boolean,
            "is_total_row": pl.Boolean, "maturity_text": pl.Utf8, "par_amount": pl.Float64,
            "ident_key": pl.Utf8,
        },
    )
    parents = pl.DataFrame(parent_rows, schema={"identifier": pl.Utf8, "parent": pl.Utf8})
    con.register("parsed_idents", parsed)
    con.register("ident_parents", parents)

    members = con.execute(
        "SELECT DISTINCT type_member FROM pivot_num WHERE type_member IS NOT NULL "
        "UNION SELECT DISTINCT type_enum FROM pivot_txt WHERE type_enum IS NOT NULL"
    ).fetchall()
    member_rows = []
    for (m,) in members:
        c = classify_member(m)
        if c:
            member_rows.append({"type_member": m, "m_type": c[0], "m_is_debt": c[1]})
    con.register(
        "member_types",
        pl.DataFrame(member_rows, schema={"type_member": pl.Utf8, "m_type": pl.Utf8, "m_is_debt": pl.Boolean}),
    )

    # Reported totals per filing/period. Filers tag several undimensioned
    # InvestmentOwnedAtFairValue facts (the schedule total, but also note-level figures such as
    # a single affiliate's total); pick the one closest to total assets when assets are known,
    # and only fall back to the largest value when they are not.
    # ---- unit errors -----------------------------------------------------------------------
    # Some filers scale a handful of rows by 1,000 (fair value and cost tagged in thousands while
    # the rest of the schedule is in dollars). A row whose fair value AND cost are ~1,000x its
    # principal, or whose fair value exceeds the filing's reported total, is a candidate; the
    # scale-down is applied per filing only when it moves the detail sum closer to the total.
    con.execute(
        """
        CREATE OR REPLACE TEMP TABLE unit_suspects AS
        SELECT n.adsh, n.ddate, n.identifier, n.legal_entity, n.fair_value, n.cost, n.principal,
               t.total_fv,
               (n.principal > 0 AND n.fair_value / n.principal BETWEEN 700 AND 1400
                AND (n.cost IS NULL OR n.cost / n.principal BETWEEN 700 AND 1400)) AS ratio_1000,
               (n.fair_value > 1.05 * t.total_fv) AS above_total
        FROM pivot_num n JOIN filing_totals t ON t.adsh = n.adsh AND t.ddate = n.ddate
        WHERE t.total_fv > 0 AND n.fair_value IS NOT NULL
          AND ((n.principal > 0 AND n.fair_value / n.principal BETWEEN 700 AND 1400
                AND (n.cost IS NULL OR n.cost / n.principal BETWEEN 700 AND 1400))
               OR n.fair_value > 1.05 * t.total_fv)
        """
    )
    con.execute(
        """
        CREATE OR REPLACE TEMP TABLE unit_fixes AS
        WITH filing AS (
            SELECT n.adsh, n.ddate, sum(n.fair_value) AS sum_fv
            FROM pivot_num n JOIN (SELECT DISTINCT adsh, ddate FROM unit_suspects) u USING (adsh, ddate)
            GROUP BY 1, 2
        ),
        susp AS (
            SELECT adsh, ddate, sum(fair_value) AS susp_fv, any_value(total_fv) AS total_fv
            FROM unit_suspects GROUP BY 1, 2
        ),
        decide AS (
            -- the ratio alone cannot say whether value or principal is off by 1,000; when the
            -- suspect rows by themselves exceed the reported total the values are wrong
            SELECT adsh, ddate, susp_fv > 2.0 * total_fv AS scale_down FROM susp
        )
        SELECT u.adsh, u.ddate, u.identifier, u.legal_entity,
               CASE WHEN u.above_total OR d.scale_down THEN 'value_div_1000' ELSE 'principal_x_1000' END AS fix
        FROM unit_suspects u JOIN decide d USING (adsh, ddate)
        UNION ALL
        SELECT n.adsh, n.ddate, n.identifier, n.legal_entity, 'principal_div_1000'
        FROM pivot_num n
        WHERE n.principal > 0 AND n.fair_value / n.principal BETWEEN 0.0007 AND 0.0014
          AND (n.cost IS NULL OR n.cost / n.principal BETWEEN 0.0007 AND 0.0014)
        """
    )
    # Second pass: in filings with several scaled rows, rows without principal (warrants,
    # equity) that are still individually large are scaled too when that moves the filing
    # sum closer to the reported total.
    con.execute(
        """
        INSERT INTO unit_fixes
        WITH bad AS (
            SELECT adsh, ddate, count(*) AS n_fix FROM unit_fixes WHERE fix = 'value_div_1000'
            GROUP BY 1, 2 HAVING count(*) >= 3
        ),
        cand AS (
            SELECT n.adsh, n.ddate, n.identifier, n.legal_entity, n.fair_value, t.total_fv
            FROM pivot_num n JOIN bad USING (adsh, ddate)
            JOIN filing_totals t ON t.adsh = n.adsh AND t.ddate = n.ddate
            WHERE n.principal IS NULL AND n.fair_value >= 0.05 * t.total_fv
              AND NOT EXISTS (SELECT 1 FROM unit_fixes u WHERE u.adsh = n.adsh AND u.ddate = n.ddate
                              AND u.identifier = n.identifier AND u.legal_entity = n.legal_entity)
        ),
        sums AS (
            SELECT n.adsh, n.ddate, sum(n.fair_value) AS sum_fv
            FROM pivot_num n JOIN bad USING (adsh, ddate) GROUP BY 1, 2
        ),
        fixed AS (
            SELECT adsh, ddate, sum(fair_value) AS fixed_fv FROM pivot_num
            WHERE (adsh, ddate, identifier, legal_entity) IN
                  (SELECT (adsh, ddate, identifier, legal_entity) FROM unit_fixes WHERE fix = 'value_div_1000')
            GROUP BY 1, 2
        ),
        csum AS (SELECT adsh, ddate, sum(fair_value) AS cand_fv, any_value(total_fv) AS total_fv FROM cand GROUP BY 1, 2),
        decide AS (
            SELECT s.adsh, s.ddate,
                   abs((s.sum_fv - f.fixed_fv * 0.999 - c.cand_fv * 0.999) / c.total_fv - 1)
                       < abs((s.sum_fv - f.fixed_fv * 0.999) / c.total_fv - 1) AS go
            FROM sums s JOIN fixed f USING (adsh, ddate) JOIN csum c USING (adsh, ddate)
        )
        SELECT c.adsh, c.ddate, c.identifier, c.legal_entity, 'value_div_1000'
        FROM cand c JOIN decide d USING (adsh, ddate) WHERE d.go
        """
    )
    # Third pass: smaller rows without principal in such a filing-period, judged against the same
    # identifier at another date. Runway Growth's 10-Q for June 2025 tags a $48k warrant as $48m
    # and three warrants' cost at $1.75bn, $144m and $141m: cost a thousand times the cost
    # reported elsewhere (or, without cost, a fair value 300-3000 times the other date's).
    con.execute(
        """
        INSERT INTO unit_fixes
        WITH bad AS (
            SELECT adsh, ddate FROM unit_fixes WHERE fix = 'value_div_1000' GROUP BY 1, 2 HAVING count(*) >= 3
        ),
        cand AS (
            SELECT n.adsh, n.ddate, n.identifier, n.legal_entity, n.fair_value, n.cost, f.cik
            FROM pivot_num n JOIN bad USING (adsh, ddate) JOIN core.filings f ON f.adsh = n.adsh
            WHERE n.principal IS NULL AND (n.fair_value > 0 OR n.cost > 0)
              AND NOT EXISTS (SELECT 1 FROM unit_fixes u WHERE u.adsh = n.adsh AND u.ddate = n.ddate
                              AND u.identifier = n.identifier AND u.legal_entity = n.legal_entity)
        ),
        other AS (
            SELECT f.cik, n.identifier, n.ddate, n.fair_value, n.cost
            FROM pivot_num n JOIN core.filings f ON f.adsh = n.adsh
            WHERE n.identifier IN (SELECT identifier FROM cand)
              AND NOT EXISTS (SELECT 1 FROM bad b WHERE b.adsh = n.adsh AND b.ddate = n.ddate)
        )
        SELECT DISTINCT c.adsh, c.ddate, c.identifier, c.legal_entity, 'value_div_1000'
        FROM cand c JOIN other o ON o.cik = c.cik AND o.identifier = c.identifier AND o.ddate <> c.ddate
        WHERE CASE WHEN c.cost > 0 AND o.cost > 0 THEN c.cost / o.cost BETWEEN 700 AND 1400
                   ELSE c.fair_value > 0 AND o.fair_value > 0 AND c.fair_value / o.fair_value BETWEEN 300 AND 3000 END
        """
    )
    con.execute(
        """
        UPDATE pivot_num SET fair_value = fair_value / 1000, cost = cost / 1000
        WHERE (adsh, ddate, identifier, legal_entity) IN
              (SELECT (adsh, ddate, identifier, legal_entity) FROM unit_fixes WHERE fix = 'value_div_1000')
        """
    )
    con.execute(
        """
        UPDATE pivot_num SET principal = principal * 1000
        WHERE (adsh, ddate, identifier, legal_entity) IN
              (SELECT (adsh, ddate, identifier, legal_entity) FROM unit_fixes WHERE fix = 'principal_x_1000')
        """
    )
    con.execute(
        """
        UPDATE pivot_num SET principal = principal / 1000
        WHERE (adsh, ddate, identifier, legal_entity) IN
              (SELECT (adsh, ddate, identifier, legal_entity) FROM unit_fixes WHERE fix = 'principal_div_1000')
        """
    )
    # A row with cost but no fair value fact is a holding whose fair value is a dash in the
    # schedule (written down to zero); filers tag the cost and skip the empty cell. Applied only
    # in filings that tag fair value on almost every other row, and never when the fair value
    # exists in a foreign currency.
    con.execute(
        f"""
        CREATE OR REPLACE TEMP TABLE fx_fv AS
        SELECT DISTINCT adsh, ddate, regexp_extract(segments, '{IDENT_RE}', 1) AS identifier
        FROM raw.num
        WHERE qtrs = 0 AND tag IN ({", ".join(f"'{t}'" for t in FV_TAGS)}) AND uom <> 'USD'
          AND segments LIKE '%InvestmentIdentifierAxis%'
        """
    )
    con.execute(
        """
        UPDATE pivot_num SET fair_value = 0
        WHERE fair_value IS NULL AND cost IS NOT NULL AND src = 'ident'
          AND (adsh, ddate) IN (
              SELECT (adsh, ddate) FROM pivot_num GROUP BY adsh, ddate
              HAVING count(fair_value) >= 0.9 * count(*) AND count(*) >= 20)
          AND NOT EXISTS (SELECT 1 FROM fx_fv f WHERE f.adsh = pivot_num.adsh AND f.ddate = pivot_num.ddate
                          AND f.identifier = pivot_num.identifier)
        """
    )
    con.execute(
        """
        CREATE OR REPLACE TABLE core.holdings_unit_fixes AS
        SELECT f.cik, u.ddate AS period_end, u.adsh, u.identifier, u.legal_entity, u.fix
        FROM unit_fixes u JOIN core.filings f USING (adsh)
        """
    )

    # ---- exclusion rules -------------------------------------------------------------------
    # Every rule appends (adsh, ddate, identifier, legal_entity, reason) to `excluded`. Rules run
    # in order and each one only looks at rows not yet excluded ("live").
    con.execute(
        """
        CREATE OR REPLACE TEMP TABLE excluded (
            adsh VARCHAR, ddate DATE, identifier VARCHAR, legal_entity VARCHAR, reason VARCHAR
        )
        """
    )
    con.execute(
        """
        CREATE OR REPLACE TEMP MACRO is_live(a, d, i, l) AS
            NOT EXISTS (SELECT 1 FROM excluded e WHERE e.adsh = a AND e.ddate = d
                        AND e.identifier = i AND e.legal_entity = l)
        """
    )
    # c is a child of p when p is a word-boundary prefix of c ("Debt Investments Healthcare" ->
    # "Debt Investments Healthcare Acme Corp ...", "Debt Securities- United States" ->
    # "Debt Securities- United States Software").
    con.execute(
        """
        CREATE OR REPLACE TEMP MACRO is_child(c, p) AS
            c <> p AND length(c) > length(p) AND starts_with(lower(c), lower(p))
            AND substr(c, length(p) + 1, 1) IN (' ', '-', ',', '|', ':', ';', '(')
        """
    )
    con.execute(
        """
        CREATE OR REPLACE TEMP MACRO has_total_token(i) AS
            regexp_matches(i, '(?i)(^|[\\s,|(-])total($|[\\s:,|)-])')
        """
    )
    con.execute(
        """
        CREATE OR REPLACE TEMP MACRO strip_total_token(i) AS
            trim(regexp_replace(regexp_replace(i, '(?i)(^|[\\s,|(-])total($|[\\s:,|)-])', '\\1', 'g'),
                                '\\s{2,}', ' ', 'g'), ' ,|-')
        """
    )

    # R1. Rows that carry neither cost nor fair value are not holdings (unfunded-commitment
    #     tables, affiliate roll-forwards, footnote prose). Commitments are kept separately.
    con.execute(
        """
        INSERT INTO excluded
        SELECT adsh, ddate, identifier, legal_entity, 'no_values'
        FROM pivot_num WHERE cost IS NULL AND fair_value IS NULL
        """
    )
    # R1b. One position whose facts sit on two identifiers that differ only in their numbers: the
    #      filer tagged the fair value with last quarter's label ("... First-lien loan ($46,945
    #      par, due 12/2027) ...") and cost and par with this quarter's ("... ($51,233 par ...").
    #      Left alone, the loan shows cost and no fair value - a mark of zero - and its fair value
    #      is a stray cost-less line. MidCap Financial has about six such loans a quarter in
    #      2023-25 ($1.1bn in all), Sixth Street four, Main Street two or three a quarter.
    split = con.execute(
        """
        WITH k AS (
            SELECT adsh, ddate, identifier, legal_entity, fair_value, cost,
                   regexp_replace(lower(identifier), '[^a-z]+', '', 'g') AS k,
                   -- "AVE Holdings I Corp | ..." against "AVE Holdings I Corp (fka Amerivet ...) | ..."
                   regexp_replace(lower(regexp_replace(identifier, '[(][^)]*[)]', ' ', 'g')), '[^a-z]+', '', 'g') AS k2
            FROM pivot_num WHERE src = 'ident'
        )
        SELECT a.adsh, a.ddate, a.legal_entity, a.identifier, b.identifier, a.fair_value, b.cost, a.k <> b.k AS loose
        FROM k a JOIN k b USING (adsh, ddate, legal_entity, k2)
        WHERE a.cost IS NULL AND a.fair_value > 0 AND b.cost > 0 AND coalesce(b.fair_value, 0) = 0
          AND a.identifier <> b.identifier AND length(a.k2) > 20
          AND a.fair_value BETWEEN 0.2 * b.cost AND 2 * b.cost
          AND (a.k = b.k OR a.fair_value BETWEEN 0.5 * b.cost AND 1.3 * b.cost)
          -- "Volusion | Preferred Member Units 1.2" repeats the fair value of "... Units 1", which
          -- has its own cost: an affiliate-table line (R2c), not the missing half of "... Units 3"
          AND NOT EXISTS (SELECT 1 FROM k c WHERE c.adsh = a.adsh AND c.ddate = a.ddate
                            AND c.legal_entity = a.legal_entity AND c.k2 = a.k2
                            AND c.identifier <> a.identifier AND c.cost IS NOT NULL
                            AND c.fair_value = a.fair_value)
        """
    ).fetchall()
    used_a: set[tuple] = set()
    used_b: set[tuple] = set()
    split_pairs = []
    # labels that differ only in their numbers first, then those that also differ in a parenthetical
    for adsh, ddate, le, a_ident, b_ident, fv, cost, _loose in sorted(split, key=lambda r: (r[7], abs(r[5] - r[6]))):
        if (adsh, ddate, le, a_ident) in used_a or (adsh, ddate, le, b_ident) in used_b:
            continue
        used_a.add((adsh, ddate, le, a_ident))
        used_b.add((adsh, ddate, le, b_ident))
        split_pairs.append((adsh, ddate, le, a_ident, b_ident, fv))
    con.register(
        "split_pairs",
        pl.DataFrame(split_pairs, schema={"adsh": pl.Utf8, "ddate": pl.Date, "legal_entity": pl.Utf8,
                                          "a_ident": pl.Utf8, "b_ident": pl.Utf8, "fv": pl.Float64}, orient="row"),
    )
    con.execute(
        """
        UPDATE pivot_num AS b SET fair_value = p.fv FROM split_pairs p
        WHERE b.adsh = p.adsh AND b.ddate = p.ddate AND b.legal_entity = p.legal_entity AND b.identifier = p.b_ident;
        INSERT INTO excluded SELECT adsh, ddate, a_ident, legal_entity, 'split_fact_twin' FROM split_pairs
        """
    )
    # R1c. Rows with cost and no fair value that make up most of the filing-period are another
    #      table: Saratoga's 10-Qs of February and November 2022 list the 360 loans of its CLO at
    #      cost on the same member axes ($650-680m beside a $1bn schedule). A few such rows among
    #      many complete ones are positions written down to nothing (see the end of the build).
    con.execute(
        """
        INSERT INTO excluded
        SELECT n.adsh, n.ddate, n.identifier, n.legal_entity, 'cost_only_schedule'
        FROM pivot_num n
        JOIN (
            SELECT p.adsh, p.ddate FROM pivot_num p
            WHERE NOT EXISTS (SELECT 1 FROM excluded e WHERE e.adsh = p.adsh AND e.ddate = p.ddate
                                AND e.identifier = p.identifier AND e.legal_entity = p.legal_entity)
            GROUP BY 1, 2
            HAVING count(*) FILTER (WHERE p.fair_value IS NULL AND p.cost > 0) >= 50
               AND count(*) FILTER (WHERE p.fair_value IS NULL AND p.cost > 0) >= 0.5 * count(*)
               AND count(*) FILTER (WHERE p.fair_value IS NOT NULL) >= 20
        ) b USING (adsh, ddate)
        WHERE n.fair_value IS NULL AND n.cost > 0
          AND NOT EXISTS (SELECT 1 FROM excluded e WHERE e.adsh = n.adsh AND e.ddate = n.ddate
                            AND e.identifier = n.identifier AND e.legal_entity = n.legal_entity)
        """
    )
    # R2. Cost missing and fair value <= 0: the unamortized-fee marks of unfunded commitments
    #     that some filers tag per commitment line (the SOI already totals them).
    con.execute(
        """
        INSERT INTO excluded
        SELECT adsh, ddate, identifier, legal_entity, 'no_cost_nonpositive_fv'
        FROM pivot_num n WHERE cost IS NULL AND fair_value <= 0
          AND is_live(n.adsh, n.ddate, n.identifier, n.legal_entity)
        """
    )
    # R2d. Undrawn commitment lines: "Groundworks, LLC, First lien - Undrawn" with a commitment of
    #      $2.9m as principal, a fair value of $2k and a cost of -$15k. Nothing is lent, so it is
    #      not a holding, and its "mark" of 0% would read as a distressed loan. New Mountain's
    #      funds and PennantPark list 40-100 of these per quarter.
    con.execute(
        """
        INSERT INTO excluded
        SELECT adsh, ddate, identifier, legal_entity, 'unfunded_commitment'
        FROM pivot_num n
        WHERE regexp_matches(n.identifier, '(?i)\\b(undrawn|unfunded)\\b') AND n.principal > 0
          AND abs(coalesce(n.fair_value, 0)) < 0.05 * n.principal AND abs(coalesce(n.cost, 0)) < 0.05 * n.principal
          AND is_live(n.adsh, n.ddate, n.identifier, n.legal_entity)
        """
    )
    # R2b. The same holding tagged twice under identifiers that differ only in punctuation or
    #      spacing ("Investments-non-controlled ..." vs "Investmentsnon-controlled ..."), with
    #      identical fair value and cost: keep one.
    con.execute(
        """
        INSERT INTO excluded
        WITH live AS (
            SELECT n.adsh, n.ddate, n.identifier, n.legal_entity, n.fair_value, n.cost,
                   regexp_replace(lower(n.identifier), '[^a-z0-9]+', '', 'g') AS k
            FROM pivot_num n WHERE is_live(n.adsh, n.ddate, n.identifier, n.legal_entity)
        ),
        ranked AS (
            SELECT *, row_number() OVER (PARTITION BY adsh, ddate, legal_entity, k,
                                         coalesce(fair_value, -1), coalesce(cost, -1)
                                         ORDER BY (cost IS NULL), identifier) AS rn
            FROM live
        )
        SELECT adsh, ddate, identifier, legal_entity, 'punct_dupe' FROM ranked WHERE rn > 1
        """
    )
    # R2c. A fair-value-only twin of a row that carries cost, same issuer and same fair value
    #      (Main Street, Capital Southwest tag "X | Secured Debt" with cost and "X | Secured Debt 1"
    #      with the fair value again): keep the row with cost.
    con.execute(
        """
        INSERT INTO excluded
        SELECT a.adsh, a.ddate, a.identifier, a.legal_entity, 'fv_only_twin'
        FROM pivot_num a JOIN parsed_idents pa ON pa.identifier = a.identifier
        JOIN pivot_num b ON b.adsh = a.adsh AND b.ddate = a.ddate AND b.legal_entity = a.legal_entity
             AND b.identifier <> a.identifier AND b.fair_value = a.fair_value AND b.cost IS NOT NULL
        JOIN parsed_idents pb ON pb.identifier = b.identifier
             AND (pb.issuer_norm = pa.issuer_norm
                  -- note rows glue footnote markers or "(dba X)" to the name: same first 12 characters
                  OR lower(substr(a.identifier, 1, 12)) = lower(substr(b.identifier, 1, 12)))
        WHERE a.cost IS NULL AND a.fair_value > 0 AND pa.issuer_norm <> ''
          AND is_live(a.adsh, a.ddate, a.identifier, a.legal_entity)
          AND is_live(b.adsh, b.ddate, b.identifier, b.legal_entity)
        """
    )
    # R2c'. The same under another name: the affiliate table still calls the company by its old
    #       name ("Johnson Downie Opco" for Main Street's CenterPeak, $21.5m every quarter of
    #       2024-25; "Red Dog Operations" for Capital Southwest's Kindred Pet). The issuer has no
    #       row with cost at all, the fair value equals a complete row's to the dollar and is not a
    #       round number (a filer that reports in $0.1m has such matches by chance), and the two
    #       are the same kind of instrument where the text says.
    con.execute(
        """
        INSERT INTO excluded
        WITH live AS (
            SELECT n.adsh, n.ddate, n.identifier, n.legal_entity, n.fair_value, n.cost,
                   p.issuer_norm, p.instrument_type, coalesce(p.is_debt_text, FALSE) AS is_debt_text
            FROM pivot_num n JOIN parsed_idents p ON p.identifier = n.identifier
            WHERE is_live(n.adsh, n.ddate, n.identifier, n.legal_entity)
        ),
        st AS (SELECT adsh, ddate, avg((cost IS NOT NULL)::INT) AS cost_share FROM live GROUP BY 1, 2),
        iss AS (
            SELECT adsh, ddate, legal_entity, issuer_norm FROM live
            GROUP BY 1, 2, 3, 4 HAVING count(cost) = 0
        ),
        cand AS (
            SELECT a.adsh, a.ddate, a.identifier, a.legal_entity, a.issuer_norm AS a_iss,
                   b.issuer_norm AS b_iss, a.fair_value % 100000 <> 0 AS exact
            FROM live a
            JOIN st ON st.adsh = a.adsh AND st.ddate = a.ddate AND st.cost_share >= 0.8
            JOIN iss i ON i.adsh = a.adsh AND i.ddate = a.ddate AND i.legal_entity = a.legal_entity
                 AND i.issuer_norm = a.issuer_norm
            JOIN live b ON b.adsh = a.adsh AND b.ddate = a.ddate AND b.legal_entity = a.legal_entity
                 AND b.cost IS NOT NULL AND b.fair_value = a.fair_value AND b.issuer_norm <> a.issuer_norm
            WHERE a.cost IS NULL AND a.fair_value >= 100000 AND a.issuer_norm <> ''
              AND (a.instrument_type = 'unknown' OR b.instrument_type = 'unknown'
                   OR a.is_debt_text = b.is_debt_text)
        ),
        -- a round value counts once another line of the same old name matches the same company
        pairs AS (SELECT DISTINCT adsh, ddate, legal_entity, a_iss, b_iss FROM cand WHERE exact)
        SELECT DISTINCT c.adsh, c.ddate, c.identifier, c.legal_entity, 'fv_only_twin'
        FROM cand c JOIN pairs p USING (adsh, ddate, legal_entity, a_iss, b_iss)
        """
    )
    # (R3, an unconditional drop of fair-value-only rows in filings that tag cost everywhere,
    #  removed OFS's equity positions; the reconciliation-gated 'no_cost' group in R9 covers it.)
    # R3b. Pipe-format filers ("Issuer | instrument | affiliation"): a row whose identifier has
    #      no instrument segment, for an issuer that also has proper instrument rows, is an
    #      issuer-level aggregate scraped from a note (roll-forwards, "largest investment" prose).
    con.execute(
        """
        INSERT INTO excluded
        WITH live AS (
            SELECT n.adsh, n.ddate, n.identifier, n.legal_entity, p.issuer_norm,
                   position('|' IN n.identifier) > 0 AS piped,
                   p.instrument_type = 'unknown' AS no_instrument_words
            FROM pivot_num n JOIN parsed_idents p ON p.identifier = n.identifier
            WHERE is_live(n.adsh, n.ddate, n.identifier, n.legal_entity)
        ),
        fmt AS (
            SELECT adsh, ddate, avg(piped::INT) AS piped_share, count(*) AS n
            FROM live GROUP BY 1, 2
        ),
        piped_issuers AS (
            SELECT DISTINCT adsh, ddate, issuer_norm FROM live WHERE piped AND issuer_norm <> ''
        )
        SELECT l.adsh, l.ddate, l.identifier, l.legal_entity, 'unpiped_issuer_row'
        FROM live l
        JOIN fmt f ON f.adsh = l.adsh AND f.ddate = l.ddate
        JOIN piped_issuers pi ON pi.adsh = l.adsh AND pi.ddate = l.ddate AND pi.issuer_norm = l.issuer_norm
        WHERE NOT l.piped AND l.no_instrument_words AND f.piped_share >= 0.9 AND f.n >= 20
        """
    )
    # R4. Total / category rows recognised from the identifier text.
    con.execute(
        """
        INSERT INTO excluded
        SELECT n.adsh, n.ddate, n.identifier, n.legal_entity, 'total_row'
        FROM pivot_num n JOIN parsed_idents p ON p.identifier = n.identifier
        WHERE p.is_total_row AND is_live(n.adsh, n.ddate, n.identifier, n.legal_entity)
          AND n.principal IS NULL AND n.shares IS NULL AND n.rate IS NULL
        """
    )
    # R4b. "Sub-total: Education Technology (1.3%)", "Subtotal Affiliated Investments": never a
    #      holding, whatever facts the filer hung on the line (Trinity sums cost and principal on
    #      them, so R4 lets them through and the R9 search then drops real loans to make room).
    con.execute(
        """
        INSERT INTO excluded
        SELECT n.adsh, n.ddate, n.identifier, n.legal_entity, 'total_row'
        FROM pivot_num n
        WHERE regexp_matches(n.identifier, '(?i)(^|[^a-z])sub-?\\s?totals?($|[^a-z])')
          AND is_live(n.adsh, n.ddate, n.identifier, n.legal_entity)
        """
    )
    # R4c. A line made of category words only ("Controlled Affiliated Investments", "First Lien -
    #      Secured Debt", "Non-Controlled/Non-Affiliated Investments, Second Lien - Secured Debt")
    #      names no company, so it is a heading even when the filer hung cost or principal on it.
    #      Sixth Street's $62m "Controlled Affiliated Investments" line is 1.9% of its total: under
    #      the 2% at which the R9 search starts, so nothing else would remove it.
    con.execute(
        """
        INSERT INTO excluded
        SELECT n.adsh, n.ddate, n.identifier, n.legal_entity, 'total_row'
        FROM pivot_num n
        WHERE n.shares IS NULL AND n.rate IS NULL AND n.spread IS NULL AND n.pik_rate IS NULL
          AND length(n.identifier) < 150
          AND regexp_full_match(lower(n.identifier),
                '(\\W|_|non|controlled|control|affiliated|affiliates?|unaffiliated|investments?|in|and|of|debt|'
                'equity|first|second|lien|senior|secured|unsecured|subordinated|junior|loans?|notes?|bonds?|'
                'securities|other|preferred|common|stocks?|warrants?|portfolio|company|companies|total|net|'
                'assets|united|states|structured|products|mezzanine|unitranche|term|private|credit)+')
          AND regexp_matches(lower(n.identifier), 'investments?|debt|equity|lien|loans|securities|notes|stock|warrants')
          AND is_live(n.adsh, n.ddate, n.identifier, n.legal_entity)
        """
    )
    # R5. Same identifier reported both with and without a LegalEntityAxis member: keep the
    #     consolidated (no legal entity) row only.
    con.execute(
        """
        INSERT INTO excluded
        SELECT a.adsh, a.ddate, a.identifier, a.legal_entity, 'legal_entity_dupe'
        FROM pivot_num a JOIN pivot_num b
          ON a.adsh = b.adsh AND a.ddate = b.ddate AND a.identifier = b.identifier
         AND a.legal_entity <> '' AND b.legal_entity = ''
        WHERE is_live(a.adsh, a.ddate, a.identifier, a.legal_entity)
        """
    )
    # R6. Issuer-level subtotal rows: an identifier that is a prefix (at a separator) of other
    #     identifiers in the same filing/period whose fair value AND cost equal the children's
    #     sums. With a single child the parent must carry no instrument-level facts of its own
    #     (otherwise it is a sibling tranche that happens to have the same amounts).
    con.execute(
        """
        INSERT INTO excluded
        WITH live AS (
            SELECT * FROM pivot_num n WHERE is_live(n.adsh, n.ddate, n.identifier, n.legal_entity)
        ),
        ch AS (
            SELECT c.adsh, c.ddate, c.legal_entity, ip.parent AS identifier,
                   sum(c.fair_value) AS child_fv, sum(c.cost) AS child_cost, count(*) AS n_child,
                   count(c.cost) AS n_child_cost
            FROM live c JOIN ident_parents ip ON ip.identifier = c.identifier
            GROUP BY 1, 2, 3, 4
        )
        SELECT p.adsh, p.ddate, p.identifier, p.legal_entity, 'issuer_subtotal'
        FROM live p
        JOIN ch ON ch.adsh = p.adsh AND ch.ddate = p.ddate AND ch.identifier = p.identifier
               AND ch.legal_entity = p.legal_entity
        WHERE p.fair_value IS NOT NULL AND ch.child_fv IS NOT NULL
          AND abs(p.fair_value - ch.child_fv) <= 0.01 * greatest(abs(p.fair_value), 1)
          AND (p.cost IS NULL OR ch.n_child_cost = 0
               OR abs(p.cost - ch.child_cost) <= 0.01 * greatest(abs(p.cost), 1))
          AND (ch.n_child >= 2
               OR (p.principal IS NULL AND p.rate IS NULL AND p.spread IS NULL
                   AND p.shares IS NULL AND p.pik_rate IS NULL))
        """
    )
    # R7. Issuer-level total rows written in a different format from the instrument rows
    #     ("PennantPark Senior Loan Fund, LLC" vs "Investments in ... Issuer Name PennantPark ...").
    #     A bare row (no instrument facts) whose fair value and cost equal the sums of at least
    #     two other rows of the same issuer.
    con.execute(
        """
        INSERT INTO excluded
        WITH live AS (
            SELECT n.*, p.issuer_norm,
                   (n.principal IS NULL AND n.rate IS NULL AND n.spread IS NULL
                    AND n.shares IS NULL AND n.pik_rate IS NULL) AS bare
            FROM pivot_num n JOIN parsed_idents p ON p.identifier = n.identifier
            WHERE p.issuer_norm IS NOT NULL AND p.issuer_norm <> ''
              AND is_live(n.adsh, n.ddate, n.identifier, n.legal_entity)
        ),
        agg AS (
            SELECT adsh, ddate, legal_entity, issuer_norm, sum(fair_value) AS tot_fv,
                   sum(cost) AS tot_cost, count(*) AS n, count(cost) AS n_cost
            FROM live GROUP BY 1, 2, 3, 4
        )
        SELECT h.adsh, h.ddate, h.identifier, h.legal_entity, 'issuer_sum'
        FROM live h JOIN agg a ON a.adsh = h.adsh AND a.ddate = h.ddate
             AND a.legal_entity = h.legal_entity AND a.issuer_norm = h.issuer_norm
        WHERE a.n >= 3 AND h.bare AND h.fair_value IS NOT NULL AND h.fair_value > 0
          AND abs(h.fair_value - (a.tot_fv - h.fair_value)) <= 0.01 * h.fair_value
          AND (h.cost IS NULL OR a.n_cost <= 1
               OR abs(h.cost - (a.tot_cost - h.cost)) <= 0.01 * greatest(h.cost, 1))
        """
    )
    # R7d. Rows measured against another entity's net assets: a joint venture's own portfolio
    #      printed in the notes in the layout of the BDC's schedule and tagged on the same axis,
    #      with no member to tell them apart (see _other_base_rows). Left in, they overshoot the
    #      reported total and the R9 search drops an arbitrary slice of real loans to make room
    #      (Morgan Stanley Direct Lending 2026: $280-325m; Blackstone Private Credit: $5-7bn).
    navs = {
        (a, d): v for a, d, v in con.execute(
            """
            SELECT adsh, ddate, max(value) FROM raw.num
            WHERE tag IN ('StockholdersEquity', 'NetAssets', 'AssetsNet') AND qtrs = 0
              AND (segments IS NULL OR segments = '') AND uom = 'USD' AND value > 0
            GROUP BY 1, 2
            """
        ).fetchall()
    }
    other_base: list[tuple] = []
    own_base: list[tuple] = []
    for adsh, ddate, rows in con.execute(
        """
        SELECT n.adsh, n.ddate, list((n.identifier, n.fair_value, n.pct_net_assets))
        FROM pivot_num n
        WHERE n.fair_value > 0 AND n.pct_net_assets > 0 AND n.src = 'ident'
          AND is_live(n.adsh, n.ddate, n.identifier, n.legal_entity)
        GROUP BY 1, 2 HAVING count(*) >= 20
        """
    ).fetchall():
        other, own = _other_base_rows([tuple(r) for r in rows], navs.get((adsh, ddate)))
        other_base.extend((adsh, ddate, ident) for ident in other)
        own_base.extend((adsh, ddate, ident) for ident in own)
    base_schema = {"adsh": pl.Utf8, "ddate": pl.Date, "identifier": pl.Utf8}
    con.register("other_base_rows", pl.DataFrame(other_base, schema=base_schema, orient="row"))
    # rows on the BDC's own base are its own schedule: R9 may not drop them as a note schedule
    con.register("own_base_df", pl.DataFrame(own_base, schema=base_schema, orient="row"))
    con.execute("CREATE OR REPLACE TEMP TABLE own_base_rows AS SELECT DISTINCT * FROM own_base_df")
    con.execute(
        """
        INSERT INTO excluded SELECT adsh, ddate, identifier, '', 'jv_portfolio' FROM other_base_rows;
        INSERT INTO jv_taken
        SELECT n.adsh, n.ddate, n.fair_value FROM pivot_num n JOIN other_base_rows o USING (adsh, ddate, identifier);
        INSERT INTO core.holdings_jv
        SELECT f.cik, n.ddate, n.adsh, 'joint venture (own net-asset base)', n.identifier, n.fair_value, n.cost,
               n.principal, n.rate, n.spread, n.pik_rate
        FROM pivot_num n JOIN other_base_rows o USING (adsh, ddate, identifier) JOIN core.filings f USING (adsh)
        """
    )
    # R7e. Rows named after an entity the BDC holds: "CION/EagleTree, Carestream Health Holdings,
    #      Inc., Common Stock, Equity" in a filing that also lists "CION/EagleTree Partners, LLC,
    #      Participating Preferred Shares". The prefixed rows are that joint venture's portfolio
    #      (15-22 rows, $50-90m at CION), already counted through the BDC's interest in it. The
    #      prefix must come before the first comma on at least 8 rows, be followed by at least 5
    #      different company names, not be a category ("First Lien Debt, ..."), and start the name
    #      of another row's issuer.
    con.execute(
        """
        CREATE OR REPLACE TEMP TABLE named_jv_rows AS
        WITH live AS (
            SELECT n.adsh, n.ddate, n.identifier, n.legal_entity,
                   trim(split_part(n.identifier, ',', 1)) AS s1, trim(split_part(n.identifier, ',', 2)) AS s2
            FROM pivot_num n
            WHERE is_live(n.adsh, n.ddate, n.identifier, n.legal_entity) AND n.src = 'ident'
        ),
        tot AS (SELECT adsh, ddate, count(*) AS n_all FROM live GROUP BY 1, 2),
        grp AS (
            SELECT adsh, ddate, s1, count(*) AS n
            FROM live
            WHERE position('|' IN identifier) = 0 AND position(',' IN identifier) > 0 AND length(s1) BETWEEN 4 AND 40
              AND NOT regexp_matches(s1, '(?i)\\b(investments?|debt|liens?|equity|secured|loans?|securities|company|'
                                         'portfolio|senior|common|preferred|warrants?|notes?|bonds?|industry|total)\\b')
            GROUP BY 1, 2, 3
            HAVING count(*) >= 8
               AND count(DISTINCT s2) FILTER (WHERE regexp_matches(
                       s2, '(?i)\\b(inc|llc|corp|corporation|ltd|limited|lp|l\\.p\\.|holdings?|company|partners|group)\\b\\.?$')) >= 5
        )
        SELECT l.adsh, l.ddate, l.identifier, l.legal_entity, g.s1
        FROM live l JOIN grp g USING (adsh, ddate, s1) JOIN tot t USING (adsh, ddate)
        WHERE g.n <= 0.3 * t.n_all
          AND EXISTS (SELECT 1 FROM live o WHERE o.adsh = l.adsh AND o.ddate = l.ddate AND o.s1 <> g.s1
                      AND starts_with(o.s1, g.s1 || ' ')
                      AND regexp_matches(o.identifier, '(?i)\\b(llc|lp|l\\.p\\.|inc|ltd|partners|fund|jv)\\b'))
        """
    )
    # The same joint venture's rows in the quarters where the filer left the prefix off (CION,
    # from mid-2025: "Carestream Health Holdings, Inc., Common Stock, Healthcare & ..."): rows
    # that begin like a row known as the venture's in another quarter of the same BDC - company
    # and the start of the instrument, 30 letters. The venture lends to some of the BDC's own
    # borrowers, so the name alone does not decide: R9 makes these rows a group of their own
    # ("jv_known") only where they also lack the footnote or the layout of the schedule's rows.
    con.execute(
        """
        CREATE OR REPLACE TEMP TABLE jv_core_hits AS
        WITH cores AS (
            SELECT DISTINCT f.cik,
                   substr(regexp_replace(lower(substr(j.identifier, length(j.s1) + 2)), '[^a-z0-9]', '', 'g'), 1, 30) AS core
            FROM named_jv_rows j JOIN core.filings f USING (adsh)
        ),
        live AS (
            SELECT n.adsh, n.ddate, n.identifier, n.legal_entity, f.cik,
                   regexp_replace(lower(n.identifier), '[^a-z0-9]', '', 'g') AS k
            FROM pivot_num n JOIN core.filings f USING (adsh)
            WHERE f.cik IN (SELECT cik FROM cores) AND n.src = 'ident'
              AND is_live(n.adsh, n.ddate, n.identifier, n.legal_entity)
        )
        SELECT DISTINCT l.adsh, l.ddate, l.identifier, l.legal_entity
        FROM live l JOIN cores c ON c.cik = l.cik AND length(c.core) >= 20 AND starts_with(l.k, c.core)
        WHERE (l.adsh, l.ddate, l.identifier, l.legal_entity)
              NOT IN (SELECT (adsh, ddate, identifier, legal_entity) FROM named_jv_rows)
        """
    )
    con.execute(
        """
        INSERT INTO excluded SELECT adsh, ddate, identifier, legal_entity, 'jv_portfolio' FROM named_jv_rows;
        INSERT INTO jv_taken
        SELECT n.adsh, n.ddate, n.fair_value FROM pivot_num n JOIN named_jv_rows o USING (adsh, ddate, identifier, legal_entity);
        INSERT INTO core.holdings_jv
        SELECT f.cik, n.ddate, n.adsh, 'joint venture (rows named ' || o.s1 || ')', n.identifier, n.fair_value, n.cost,
               n.principal, n.rate, n.spread, n.pik_rate
        FROM pivot_num n JOIN named_jv_rows o USING (adsh, ddate, identifier, legal_entity) JOIN core.filings f USING (adsh)
        """
    )
    # R7c. A built member row, or a bare identifier row without cost ("PennantPark Senior Loan
    #      Fund, LLC" beside its notes and equity), that repeats the schedule: an affiliate
    #      table's issuer line, an issuer-level tag or a note's rounded figure. R7 needs the
    #      same normalised name and the sum of ALL the issuer's rows; member names are written
    #      differently ("Service Power Inc" for "ServicePower, Inc.", "GMPHVACLLC" for "GMP HVAC,
    #      LLC"), notes round to $0.1m, and a filer can mislabel one tranche (PennantPark, Q4 2024:
    #      the senior loan fund's notes under JF Holdings' name). Here the names only have to
    #      contain one another and the amounts decide (see _is_repeat_of_schedule). Without this
    #      both the line and the detail stay in and the R9 search drops real loans to make room
    #      (Fidus, 2025: 12-17 issuer totals, $190-270m; Oaktree: its JV notes twice).
    cand = con.execute(
        """
        WITH live AS (
            SELECT n.adsh, n.ddate, n.identifier, n.legal_entity, n.fair_value, n.cost, n.src, n.axis_set,
                   -- letters and digits only, without a legal form glued to the end of a member
                   -- name ("Glick JVLLC" for "OCSI Glick JV LLC")
                   regexp_replace(regexp_replace(p.issuer_norm, '[^a-z0-9]', '', 'g'),
                                  '(.{4,}?)(llc|inc|corp|ltd|llp|lp)$', '\\1') AS ckey,
                   (n.principal IS NULL AND n.rate IS NULL AND n.spread IS NULL
                    AND n.shares IS NULL AND n.pik_rate IS NULL) AS bare,
                   regexp_matches(n.identifier, '(?i)\\b(inc|llc|l\\.l\\.c|corp|corporation|ltd|limited|lp|l\\.p|plc|'
                                                'gmbh|s\\.a|sarl|co)\\b') AS legal_form
            FROM pivot_num n JOIN parsed_idents p ON p.identifier = n.identifier
            WHERE p.issuer_norm IS NOT NULL AND p.issuer_norm <> ''
              AND is_live(n.adsh, n.ddate, n.identifier, n.legal_entity)
        )
        SELECT m.adsh, m.ddate, m.identifier, m.legal_entity, m.fair_value, m.cost, m.axis_set, m.src, m.bare,
               list(o.fair_value ORDER BY o.fair_value DESC)
                   FILTER (WHERE o.src = 'ident' AND o.fair_value IS NOT NULL) AS fvs,
               list(o.cost) FILTER (WHERE o.src = 'ident' AND o.cost IS NOT NULL) AS costs,
               list(o.fair_value) FILTER (WHERE o.src = 'member_fill' AND o.fair_value IS NOT NULL) AS member_fvs
        FROM live m JOIN live o ON o.adsh = m.adsh AND o.ddate = m.ddate AND o.identifier <> m.identifier
             AND (o.ckey = m.ckey
                  OR (length(o.ckey) >= 6 AND contains(m.ckey, o.ckey))
                  OR (length(m.ckey) >= 6 AND contains(o.ckey, m.ckey))
                  OR (length(o.ckey) >= 4 AND starts_with(m.ckey, o.ckey))
                  OR (length(m.ckey) >= 4 AND starts_with(o.ckey, m.ckey)))
        WHERE m.fair_value > 0
          AND ((m.src = 'member_fill' AND m.bare) OR (m.src = 'ident' AND m.cost IS NULL))
          -- a schedule row that is itself a bare, cost-less line proves nothing, and neither
          -- does a category heading that happens to hold one position ("Controlled Investments,
          -- Aviation and Consumer Transport, Common Equity/Interests" = Merx Aviation's equity)
          AND NOT (o.src = 'ident' AND o.bare AND (o.cost IS NULL OR NOT o.legal_form))
        GROUP BY ALL
        """
    ).fetchall()
    # A cost-less line that carries par or shares (Portman Ridge's affiliate table) is a repeat
    # only when a schedule row of the issuer has the same fair value: a loan whose cost fact the
    # bulk data lost looks the same otherwise.
    repeat_rows = [
        (adsh, ddate, ident, le)
        for adsh, ddate, ident, le, fv, cost, axis_set, src, bare, fvs, costs, member_fvs in cand
        if (bare and _is_repeat_of_schedule(
                fv, cost, fvs or [], costs or [], (member_fvs or []) if src == "member_fill" else [],
                src == "member_fill" and set((axis_set or "").split(",")) <= ISSUER_LEVEL_AXES))
        or (not bare and any(abs(x - fv) <= max(1000.0, 0.002 * fv) for x in fvs or []))
    ]
    # An affiliate table can split the issuer's positions differently from the schedule (FS KKR:
    # two lines of $63.6m and $34.8m for one $98.4m loan). Lines that match nothing one by one are
    # repeats when together they equal a schedule row, all of them or a few of them.
    matched = set(repeat_rows)
    unmatched: dict[tuple, list[tuple[str, float]]] = {}
    for adsh, ddate, ident, le, fv, _cost, _axis_set, src, bare, fvs, _costs, _member_fvs in cand:
        if src == "ident" and bare and fvs and (adsh, ddate, ident, le) not in matched:
            unmatched.setdefault((adsh, ddate, le, tuple(fvs)), []).append((ident, fv))
    for (adsh, ddate, le, fvs), lines in unmatched.items():
        if len(lines) >= 2 and _is_repeat_of_schedule(sum(fv for _, fv in lines), None, list(fvs), [], [], False):
            repeat_rows.extend((adsh, ddate, ident, le) for ident, _ in lines)
    con.register(
        "repeat_rows",
        pl.DataFrame(repeat_rows, schema={"adsh": pl.Utf8, "ddate": pl.Date, "identifier": pl.Utf8,
                                          "legal_entity": pl.Utf8}, orient="row"),
    )
    con.execute("INSERT INTO excluded SELECT adsh, ddate, identifier, legal_entity, 'issuer_sum' FROM repeat_rows")
    # R7b. "Total <issuer>" rows written beside the issuer's tranches, in filings where the
    #      tranches carry the same heading ("... Finance and Insurance Total Empower Financial"
    #      next to "... Finance and Insurance Empower Financial Type of Investment ..."). Unlike
    #      R7 the row may carry principal (the filer sums it too); the amounts must match the
    #      tranches' sums.
    con.execute(
        """
        INSERT INTO excluded
        WITH live AS (
            SELECT n.adsh, n.ddate, n.identifier, n.legal_entity, n.fair_value, n.cost,
                   split_part(n.identifier, ' ', 1) AS w1
            FROM pivot_num n WHERE is_live(n.adsh, n.ddate, n.identifier, n.legal_entity)
        ),
        tot AS (
            SELECT *, strip_total_token(identifier) AS key FROM live WHERE has_total_token(identifier)
        ),
        ch AS (
            SELECT t.adsh, t.ddate, t.legal_entity, t.identifier,
                   sum(c.fair_value) AS child_fv, sum(c.cost) AS child_cost, count(*) AS n_child,
                   count(c.cost) AS n_child_cost
            FROM tot t JOIN live c ON c.adsh = t.adsh AND c.ddate = t.ddate
                 AND c.legal_entity = t.legal_entity AND c.identifier <> t.identifier
                 AND (c.identifier = t.key OR is_child(c.identifier, t.key))
                 AND NOT has_total_token(c.identifier)
            WHERE length(t.key) >= 3
            GROUP BY 1, 2, 3, 4
        )
        SELECT t.adsh, t.ddate, t.identifier, t.legal_entity, 'issuer_total_row'
        FROM tot t JOIN ch ON ch.adsh = t.adsh AND ch.ddate = t.ddate
             AND ch.legal_entity = t.legal_entity AND ch.identifier = t.identifier
        WHERE t.fair_value IS NOT NULL AND ch.child_fv IS NOT NULL
          AND abs(t.fair_value - ch.child_fv) <= 0.01 * greatest(abs(t.fair_value), 1)
          AND (t.cost IS NULL OR ch.n_child_cost = 0
               OR abs(t.cost - ch.child_cost) <= 0.01 * greatest(abs(t.cost), 1))
        """
    )
    #      The total line often drops the heading its tranches carry, or punctuates it another
    #      way ("Total Petal Card, Inc." beside "Portfolio Company ? Finance and Insurance Petal
    #      Card, Inc. Type of Investment ..."; Hercules: "..., and Total Veem, Inc."). Then the
    #      tranches are the rows that contain what follows "Total". A company called "Total
    #      Safety" or "Total Expert" has no other rows containing the rest of its line, and its
    #      amounts would not equal their sum.
    con.execute(
        """
        INSERT INTO excluded
        WITH live AS (
            SELECT n.adsh, n.ddate, n.identifier, n.legal_entity, n.fair_value, n.cost
            FROM pivot_num n WHERE is_live(n.adsh, n.ddate, n.identifier, n.legal_entity)
        ),
        tot AS (
            SELECT *, trim(regexp_extract(identifier, '(?i)^(?:.*[\\s,|(-])?total[\\s:,|)-]+(.+)$', 1)) AS tail
            FROM live WHERE has_total_token(identifier)
        ),
        ch AS (
            SELECT t.adsh, t.ddate, t.legal_entity, t.identifier,
                   sum(c.fair_value) AS child_fv, sum(c.cost) AS child_cost, count(*) AS n_child,
                   count(c.cost) AS n_child_cost
            FROM tot t JOIN live c ON c.adsh = t.adsh AND c.ddate = t.ddate
                 AND c.legal_entity = t.legal_entity AND c.identifier <> t.identifier
                 AND NOT has_total_token(c.identifier)
                 AND contains(lower(c.identifier), lower(t.tail))
            WHERE length(t.tail) >= 5
            GROUP BY 1, 2, 3, 4
        )
        SELECT t.adsh, t.ddate, t.identifier, t.legal_entity, 'issuer_total_row'
        FROM tot t JOIN ch ON ch.adsh = t.adsh AND ch.ddate = t.ddate
             AND ch.legal_entity = t.legal_entity AND ch.identifier = t.identifier
        WHERE t.fair_value > 0 AND ch.child_fv IS NOT NULL
          AND abs(t.fair_value - ch.child_fv) <= 0.01 * t.fair_value
          AND (t.cost IS NULL OR ch.n_child_cost = 0
               OR abs(t.cost - ch.child_cost) <= 0.01 * greatest(abs(t.cost), 1))
        """
    )
    # R8. Heading rows in space-separated hierarchies ("Debt Investments" > "Debt Investments
    #     Healthcare" > "Debt Investments Healthcare Acme Corp First-lien ..."): a row that is a
    #     word-boundary prefix of other rows and whose amounts equal the sum of the leaves under
    #     it (rows in its subtree that are not themselves prefixes). Comparing against leaves
    #     makes nesting depth irrelevant. R6 only handles prefixes at explicit separators.
    con.execute(
        """
        INSERT INTO excluded
        WITH live AS (
            SELECT n.adsh, n.ddate, n.identifier, n.legal_entity, n.fair_value, n.cost,
                   split_part(n.identifier, ' ', 1) AS w1,
                   (n.principal IS NULL AND n.rate IS NULL AND n.spread IS NULL
                    AND n.shares IS NULL AND n.pik_rate IS NULL) AS bare
            FROM pivot_num n WHERE is_live(n.adsh, n.ddate, n.identifier, n.legal_entity)
        ),
        parents AS (
            SELECT DISTINCT p.adsh, p.ddate, p.legal_entity, p.identifier, p.w1
            FROM live p JOIN live c ON c.adsh = p.adsh AND c.ddate = p.ddate
                 AND c.legal_entity = p.legal_entity AND c.w1 = p.w1
                 AND is_child(c.identifier, p.identifier)
        ),
        leaves AS (
            SELECT l.* FROM live l ANTI JOIN parents USING (adsh, ddate, legal_entity, identifier)
        ),
        agg AS (
            SELECT p.adsh, p.ddate, p.legal_entity, p.identifier,
                   sum(c.fair_value) AS leaf_fv, sum(c.cost) AS leaf_cost,
                   count(*) AS n_leaf, count(c.cost) AS n_leaf_cost
            FROM parents p JOIN leaves c ON c.adsh = p.adsh AND c.ddate = p.ddate
                 AND c.legal_entity = p.legal_entity AND c.w1 = p.w1
                 AND is_child(c.identifier, p.identifier)
            GROUP BY 1, 2, 3, 4
        )
        SELECT p.adsh, p.ddate, p.identifier, p.legal_entity, 'heading_subtotal'
        FROM live p JOIN agg a USING (adsh, ddate, legal_entity, identifier)
        WHERE p.fair_value IS NOT NULL AND a.leaf_fv IS NOT NULL
          AND abs(p.fair_value - a.leaf_fv) <= 0.01 * greatest(abs(p.fair_value), 1)
          AND (p.cost IS NULL OR a.n_leaf_cost = 0
               OR abs(p.cost - a.leaf_cost) <= 0.01 * greatest(abs(p.cost), 1))
          AND (a.n_leaf >= 2 OR p.bare
               -- one child with the same amounts: the same holding tagged again with words
               -- appended ("... First Lien Loan" / "... First Lien Loan - Casual Dining")
               OR (a.n_leaf = 1 AND p.cost IS NOT NULL AND a.n_leaf_cost = 1))
        """
    )
    # R8b. A row without digits and without instrument facts that is a word-boundary prefix of
    #      two or more other rows is a heading ("Control Investments"), whatever its amount.
    con.execute(
        """
        INSERT INTO excluded
        WITH live AS (
            SELECT n.adsh, n.ddate, n.identifier, n.legal_entity, split_part(n.identifier, ' ', 1) AS w1,
                   (n.principal IS NULL AND n.rate IS NULL AND n.spread IS NULL
                    AND n.shares IS NULL AND n.pik_rate IS NULL) AS bare
            FROM pivot_num n WHERE is_live(n.adsh, n.ddate, n.identifier, n.legal_entity)
        )
        SELECT p.adsh, p.ddate, p.identifier, p.legal_entity, 'heading_bare'
        FROM live p JOIN live c ON c.adsh = p.adsh AND c.ddate = p.ddate AND c.legal_entity = p.legal_entity
             AND c.w1 = p.w1 AND is_child(c.identifier, p.identifier)
        WHERE p.bare AND NOT regexp_matches(p.identifier, '[0-9]') AND length(p.identifier) < 80
        GROUP BY 1, 2, 3, 4 HAVING count(*) >= 2
        """
    )
    # R8c. A heading whose amounts equal the sum of ALL live rows under it. R8 compares with the
    #      leaves only, which misses a heading over tranches that are themselves prefixes of
    #      other tranches (Kayne Anderson BDC, 2025: "Trading companies & distributors" over
    #      "...-First lien senior secured loan" and "...-First lien senior secured loan - One";
    #      the heading carries principal too, so R8b does not see it either). Left in, the R9
    #      search drops whole industries of real loans to make room. Repeated, so that a heading
    #      over headings matches once the lower level is gone.
    #      The filer sometimes leaves the separator out ("Trading companies & distributorsDusk
    #      Acquisition ..."), so a capital straight after the heading counts as a boundary here.
    #      A heading without digits and without rate, spread or shares only has to be within 10%
    #      of the rows under it: the bulk data loses single facts (one Food products loan of
    #      $12m has no fair value in Q3 2025), which is the detail's gap, not the heading's.
    con.execute(
        """
        CREATE OR REPLACE TEMP MACRO is_child_loose(c, p) AS
            c <> p AND length(c) > length(p) AND starts_with(lower(c), lower(p))
            AND (substr(c, length(p) + 1, 1) IN (' ', '-', ',', '|', ':', ';', '(')
                 OR (regexp_matches(substr(c, length(p) + 1, 1), '[A-Z]')
                     AND regexp_matches(substr(p, length(p), 1), '[a-z]')))
        """
    )
    for _ in range(3):
        n_before = con.execute("SELECT count(*) FROM excluded").fetchone()[0]
        con.execute(
            """
            INSERT INTO excluded
            WITH live AS (
                SELECT n.adsh, n.ddate, n.identifier, n.legal_entity, n.fair_value, n.cost,
                       split_part(n.identifier, ' ', 1) AS w1,
                       (n.rate IS NULL AND n.spread IS NULL AND n.shares IS NULL AND n.pik_rate IS NULL
                        AND NOT regexp_matches(n.identifier, '[0-9]') AND length(n.identifier) < 80) AS plain
                FROM pivot_num n WHERE is_live(n.adsh, n.ddate, n.identifier, n.legal_entity)
            ),
            agg AS (
                SELECT p.adsh, p.ddate, p.legal_entity, p.identifier,
                       sum(c.fair_value) AS sub_fv, sum(c.cost) AS sub_cost,
                       count(*) AS n_sub, count(c.cost) AS n_sub_cost
                FROM live p JOIN live c ON c.adsh = p.adsh AND c.ddate = p.ddate
                     AND c.legal_entity = p.legal_entity AND c.w1 = p.w1
                     AND is_child_loose(c.identifier, p.identifier)
                GROUP BY 1, 2, 3, 4
            )
            SELECT p.adsh, p.ddate, p.identifier, p.legal_entity, 'heading_subtotal'
            FROM live p JOIN agg a USING (adsh, ddate, legal_entity, identifier)
            WHERE p.fair_value > 0 AND a.n_sub >= 3
              AND ((abs(p.fair_value - a.sub_fv) <= 0.002 * p.fair_value
                    AND (p.cost IS NULL OR a.n_sub_cost = 0 OR abs(p.cost - a.sub_cost) <= 0.002 * abs(p.cost)))
                   OR (p.plain AND a.sub_fv BETWEEN 0.9 * p.fair_value AND 1.1 * p.fair_value))
            """
        )
        if con.execute("SELECT count(*) FROM excluded").fetchone()[0] == n_before:
            break
    con.execute(
        f"""
        CREATE OR REPLACE TEMP TABLE custom_tag_rows AS
        SELECT DISTINCT adsh, ddate, regexp_extract(segments, '{IDENT_RE}', 1) AS identifier, tag
        FROM raw.num
        WHERE version NOT LIKE 'us-gaap%' AND version NOT LIKE 'dei%'
          AND segments LIKE '%InvestmentIdentifierAxis%'
        """
    )
    # R9. Note schedules tagged in the same contexts as the BDC's own schedule (a JV or senior
    #     loan program's portfolio, affiliate roll-forwards) are written in a different shape.
    #     Candidate groups per filing, each dropped only when the live detail overshoots the
    #     reported total by >5% and removing the group brings it closer to 1:
    #       (a) unpiped identifiers in a filing where >=90% are "Issuer | ..." pipe-format
    #       (b) rows lacking both principal and shares where >=95% of the others carry one
    #       (c) rows whose first pipe segment is a repeated section label ("Credit Fund | ...")
    #           other than the filing's dominant label
    con.register(
        "industry_vocab",
        pl.DataFrame({"industry_lc": sorted({i.lower().strip() for i in extra_industries})},
                     schema={"industry_lc": pl.Utf8}),
    )
    con.execute(
        """
        CREATE OR REPLACE TEMP TABLE r9_live AS
        WITH live AS (
            SELECT n.adsh, n.ddate, n.identifier, n.legal_entity, n.fair_value, n.principal, n.shares,
                   n.cost, n.rate, n.spread, n.pik_rate, n.sig AS words3, p.issuer_norm,
                   n.src, n.axis_set, coalesce(p.is_debt_text, FALSE) AS is_debt_type,
                   -- note tables listing portfolio companies per industry ("83bar, Akoya, Analogic, ...")
                   (p.instrument_type = 'unknown'
                    AND length(n.identifier) - length(replace(n.identifier, ',', '')) >= 4) AS is_name_list,
                   -- same issuer, same fair value and cost under another wording: a filer that
                   -- tags its schedule twice (Rand) or equal-sized tranches (Horizon); decided by R9
                   row_number() OVER (PARTITION BY n.adsh, n.ddate, n.legal_entity, p.issuer_norm,
                                      n.fair_value, coalesce(n.cost, -1)
                                      ORDER BY (n.principal IS NOT NULL)::INT + (n.rate IS NOT NULL)::INT
                                               + (n.spread IS NOT NULL)::INT + (n.shares IS NOT NULL)::INT DESC,
                                               length(n.identifier) DESC, n.identifier) AS amt_rn,
                   fa.footnote_text IS NOT NULL AS has_footnote,
                   position('%' IN n.identifier) > 0 AS has_pct,
                   regexp_matches(n.identifier, '(?i)(money market|treasury bill|t-bill|cash equivalent|'
                                                'u\\.?s\\.? treasury|government (money market|fund|portfolio|obligations)|'
                                                'treasury (obligations|portfolio|fund|money)|'
                                                'liquidity fund|institutional (cash|liquid)|cash management|'
                                                '^\\s*(other )?cash($|[^a-z]))') AS is_cash_equiv,
                   -- "Merx Aviation Finance, LLC Common Equity - Membership Interests": a company
                   -- and then an instrument. Such a row is a holding even without digits, shares
                   -- or a rate (MidCap's largest equity position went out with 82 headings).
                   -- Legal forms only: "Portfolio Company Debt Securities" is a heading.
                   regexp_matches(n.identifier, '(?i)\\b(inc|llc|l\\.l\\.c|corp|corporation|ltd|limited|lp|l\\.p|plc|gmbh|'
                                                's\\.a|sarl)\\b.*\\b(common|preferred|equity|'
                                                'membership|units?|interests?|warrants?|stock|shares|loan|revolver|'
                                                'notes?|lien|debt|bonds?|joint venture|partnership|certificates?|'
                                                'securities)') AS is_named_instrument,
                   regexp_matches(n.identifier, '(?i)\\b(inc|llc|l\\.l\\.c|corp|corporation|ltd|limited|lp|l\\.p|plc|gmbh|'
                                                's\\.a|sarl|holdings?|company|partners|trust|fund)\\b') AS has_corp,
                   position('|' IN n.identifier) > 0 AS piped,
                   trim(split_part(n.identifier, '|', 1)) AS seg1,
                   split_part(n.identifier, ' ', 1) AS w1,
                   (n.principal IS NULL AND n.rate IS NULL AND n.spread IS NULL
                    AND n.shares IS NULL AND n.pik_rate IS NULL) AS bare
            FROM pivot_num n JOIN parsed_idents p ON p.identifier = n.identifier
            LEFT JOIN footnote_agg fa ON fa.adsh = n.adsh AND fa.ddate = n.ddate
                 AND fa.identifier = n.identifier AND fa.legal_entity = n.legal_entity
            WHERE is_live(n.adsh, n.ddate, n.identifier, n.legal_entity)
        ),
        -- rows that only add a number to the identifier are the row's sibling tranches
        -- ("... Maturity 11/01/28" beside "... Maturity 11/01/28 Two" and "... Three": Goldman
        -- Sachs BDC, Q1 2023, five loans of $16-22m), not rows under a heading
        parents AS (
            SELECT p.adsh, p.ddate, p.legal_entity, p.identifier,
                   count(*) FILTER (WHERE NOT regexp_matches(
                       substr(c.identifier, length(p.identifier) + 1),
                       '(?i)^[\\s,|(-]*(one|two|three|four|five|six|seven|eight|nine|ten|[0-9]{1,2}|i{1,3}|iv|v)[\\s)]*$'
                   )) AS n_child
            FROM live p JOIN live c ON c.adsh = p.adsh AND c.ddate = p.ddate
                 AND c.legal_entity = p.legal_entity AND c.w1 = p.w1
                 AND is_child(c.identifier, p.identifier)
            GROUP BY 1, 2, 3, 4
        )
        SELECT l.*, t.total_fv, t.assets,
               -- a prefix of other rows that carries a spread is a tranche whose siblings are
               -- numbered ("Caldic BV, Retail" beside "Caldic BV, Retail 1"), not a heading. A
               -- rate proves nothing: Trinity tags a heading's share of the portfolio as one
               (coalesce(pa.n_child, 0) >= 2 AND l.spread IS NULL) AS is_heading,
               (coalesce(pa.n_child, 0) = 1 AND l.spread IS NULL) AS is_heading1,
               has_total_token(l.identifier) AS is_total_token,
               lower(trim(l.identifier)) IN (SELECT industry_lc FROM industry_vocab) AS is_industry_name,
               (l.bare AND t.total_fv > 0
                AND abs(l.fair_value - t.total_fv) <= 0.02 * t.total_fv) AS is_filing_total,
               -- "Investments242.6% of Net Assets", "... First Lien Secured Debt113.2%"
               (l.bare AND regexp_matches(l.identifier, '\\d(\\.\\d+)?\\s?%\\s*$')) AS is_pct_heading,
               -- category rows: no digits at all and no instrument-level facts other than
               -- principal ("First Lien - Secured Debt", "Household Durables First and Second Lien Debt")
               -- (a filer that tags the principal of debt as "shares" does so on its category
               -- rows too: Star Mountain)
               (NOT regexp_matches(l.identifier, '[0-9]')
                AND (length(l.identifier) < 120 OR (NOT l.has_corp AND length(l.identifier) < 200))
                AND l.rate IS NULL AND l.spread IS NULL AND l.pik_rate IS NULL
                AND (l.shares IS NULL OR l.is_debt_type) AND NOT l.is_named_instrument)
                   AS is_nodigit,
               -- rows with no instrument-level facts at all (industry / category headings
               -- placed mid-hierarchy: "Non-control investments - 256.5% - Healthcare Services")
               (l.bare AND length(l.identifier) < 120 AND NOT l.is_named_instrument) AS is_bare
        FROM live l
        LEFT JOIN filing_totals t ON t.adsh = l.adsh AND t.ddate = l.ddate
        LEFT JOIN parents pa ON pa.adsh = l.adsh AND pa.ddate = l.ddate
             AND pa.legal_entity = l.legal_entity AND pa.identifier = l.identifier
        """
    )
    # One group per row, decided once, so that the cluster search and the drop agree exactly.
    con.execute(
        """
        CREATE OR REPLACE TEMP TABLE r9_tagged AS
        WITH live AS (SELECT * FROM r9_live),
        w3 AS (
            SELECT adsh, ddate, words3, count(*) AS n_w, count(DISTINCT issuer_norm) AS n_iss
            FROM live GROUP BY 1, 2, 3
        ),
        w3dom AS (SELECT adsh, ddate, max(n_w) AS dom_w FROM w3 GROUP BY 1, 2),
        ct AS (
            SELECT c.adsh, c.ddate, c.identifier, c.tag, count(*) OVER (PARTITION BY c.adsh, c.ddate, c.tag) AS n_tag
            FROM custom_tag_rows c
        ),
        ct1 AS (
            SELECT adsh, ddate, identifier, arg_max(tag, n_tag) AS ctag, max(n_tag) AS n_tag
            FROM ct GROUP BY 1, 2, 3
        ),
        stats AS (
            SELECT adsh, ddate, count(*) AS n, avg(piped::INT) AS piped_share,
                   avg((principal IS NOT NULL OR shares IS NOT NULL)::INT) AS ps_share,
                   avg((cost IS NOT NULL)::INT) AS cost_share,
                   avg(has_footnote::INT) AS fn_share,
                   count(*) FILTER (WHERE amt_rn > 1) AS n_amt_dupe,
                   count(*) FILTER (WHERE has_pct) AS n_pct,
                   count(*) FILTER (WHERE NOT has_pct) AS n_nopct
            FROM live GROUP BY 1, 2
        ),

        seg AS (
            SELECT adsh, ddate, seg1, count(*) AS n_seg FROM live WHERE piped GROUP BY 1, 2, 3
        ),
        dominant AS (
            SELECT adsh, ddate, arg_max(seg1, n_seg) AS dom_seg, max(n_seg) AS dom_n FROM seg GROUP BY 1, 2
        )
        SELECT l.adsh, l.ddate, l.identifier, l.legal_entity, l.fair_value, l.total_fv, l.words3,
               l.issuer_norm,
               coalesce(
                   CASE WHEN l.is_filing_total THEN 'filing_total'
                        WHEN l.src = 'member_fill' THEN 'member_fill:' || l.axis_set
                        WHEN l.src = 'member' THEN 'axes:' || l.axis_set
                        -- treasury bills are investments for the filers that hold them (PennantPark,
                        -- SuRo); money-market funds and cash usually are not
                        WHEN l.is_cash_equiv AND regexp_matches(l.identifier, '(?i)(treasury bill|t-bill|u\\.?s\\.? treasury|u\\.?s\\.? government securit)')
                             AND NOT regexp_matches(l.identifier, '(?i)(money market|fund)') THEN 'treasury'
                        WHEN l.is_cash_equiv THEN 'cash_equiv'
                        WHEN l.is_name_list THEN 'name_list'
                        -- a line with a fair value and nothing else in a filing whose rows carry
                        -- cost: an affiliate-table line, a typo'd heading
                        WHEN l.cost IS NULL AND l.fair_value > 0 AND st.cost_share >= 0.8 AND l.bare THEN 'no_cost'
                        WHEN st.n_amt_dupe >= 5 AND st.n_amt_dupe >= 0.1 * st.n AND l.amt_rn > 1 THEN 'amount_dupe'
                        WHEN l.is_heading THEN 'heading'
                        WHEN l.is_heading1 THEN 'heading1'
                        -- "Total Vision LLC ... Interest Rate 10.92% ... Maturity 07/15/26" is a
                        -- loan to a company called Total Vision: par and a rate, which no total has
                        WHEN l.is_total_token
                             AND NOT (l.principal IS NOT NULL AND (l.rate IS NOT NULL OR l.spread IS NOT NULL))
                             THEN 'total_token'
                        WHEN l.is_industry_name THEN 'industry_name'
                        WHEN l.is_pct_heading THEN 'pct_heading'
                        WHEN l.is_nodigit THEN 'nodigit'
                        WHEN l.is_bare THEN 'bare'
                        -- cost missing on a row with par, shares or a rate: usually a fact the bulk
                        -- data lost (Sixth Street, 2023: a $50m loan), sometimes a note table that
                        -- prints par and fair value only. Regular rows, so kept unless nothing else fits
                        WHEN l.cost IS NULL AND l.fair_value > 0 AND st.cost_share >= 0.8 THEN 'no_cost_inst'
                        -- the groups below mean "written in another shape, so probably a note
                        -- schedule"; a row measured against the BDC's own net assets is not one.
                        -- Subtotals are on the BDC's base as well (Star Mountain's carry "shares"),
                        -- so the row must also look like an instrument: a rate, a spread or a digit
                        WHEN jh.identifier IS NOT NULL
                             AND ((st.fn_share >= 0.5 AND NOT l.has_footnote) OR (st.piped_share >= 0.6 AND NOT l.piped))
                             THEN 'jv_known'
                        WHEN ob.identifier IS NOT NULL
                             AND (l.rate IS NOT NULL OR l.spread IS NOT NULL OR regexp_matches(l.identifier, '[0-9]'))
                             THEN NULL
                        WHEN st.piped_share >= 0.6 AND NOT l.piped THEN 'unpiped'
                        WHEN st.ps_share >= 0.75 AND l.principal IS NULL AND l.shares IS NULL THEN 'no_principal_or_shares'
                        WHEN st.fn_share >= 0.5 AND NOT l.has_footnote THEN 'no_footnote'
                        WHEN l.piped AND sg.n_seg >= 5 AND d.dom_n >= 20 AND l.seg1 <> d.dom_seg
                             AND sg.n_seg < d.dom_n THEN 'section:' || l.seg1
                        WHEN l.piped AND sg.n_seg >= 5 AND st.piped_share <= 0.4 THEN 'section:' || l.seg1
                        WHEN st.piped_share < 0.5 AND w.n_w >= 20 AND w.n_w < wd.dom_w
                             THEN 'words:' || l.words3
                        WHEN st.n_pct >= 10 AND st.n_nopct >= 10 AND st.piped_share < 0.5
                             AND l.has_pct <> (st.n_pct > st.n_nopct) THEN 'shape:' || CASE WHEN l.has_pct THEN 'pct' ELSE 'nopct' END
                        WHEN c1.n_tag >= 10 AND c1.n_tag <= 0.6 * st.n THEN 'custom:' || c1.ctag
                        ELSE NULL END, '__keep__') AS sig
        FROM live l
        JOIN stats st ON st.adsh = l.adsh AND st.ddate = l.ddate
        LEFT JOIN seg sg ON sg.adsh = l.adsh AND sg.ddate = l.ddate AND sg.seg1 = l.seg1
        LEFT JOIN dominant d ON d.adsh = l.adsh AND d.ddate = l.ddate
        LEFT JOIN w3 w ON w.adsh = l.adsh AND w.ddate = l.ddate AND w.words3 = l.words3
        LEFT JOIN w3dom wd ON wd.adsh = l.adsh AND wd.ddate = l.ddate
        LEFT JOIN ct1 c1 ON c1.adsh = l.adsh AND c1.ddate = l.ddate AND c1.identifier = l.identifier
        LEFT JOIN own_base_rows ob ON ob.adsh = l.adsh AND ob.ddate = l.ddate AND ob.identifier = l.identifier
        LEFT JOIN jv_core_hits jh ON jh.adsh = l.adsh AND jh.ddate = l.ddate AND jh.identifier = l.identifier
             AND jh.legal_entity = l.legal_entity
        WHERE st.n >= 5 AND l.total_fv > 0
        """
    )
    groups_sql = """
        SELECT adsh, ddate, sig, sum(fair_value) AS fv, count(*) AS n, any_value(total_fv) AS total_fv
        FROM r9_tagged GROUP BY 1, 2, 3
    """
    groups = con.execute(groups_sql).pl()
    repeats = {
        (adsh, ddate): fv
        for adsh, ddate, fv in con.execute(
            """
            SELECT adsh, ddate, sum(fv) FROM (
                SELECT r.adsh, r.ddate, n.fair_value AS fv
                FROM repeat_rows r JOIN pivot_num n USING (adsh, ddate, identifier, legal_entity)
                UNION ALL SELECT adsh, ddate, fv FROM jv_taken
            ) GROUP BY 1, 2
            """
        ).fetchall()
    }
    drops = _choose_cluster_drops(groups, repeats)
    # A cash line or a no-cost line that carries the heading of a note schedule the search just
    # dropped belongs to that schedule: PennantPark writes "Related Party PSLF ..." before its
    # loan fund's loans, and also before that fund's cash lines and members' equity, which
    # otherwise sit in the cash and no-cost groups of PennantPark's own schedule. Move those rows
    # to the schedule's group and search again. Where the schedule is then no longer dropped the
    # move made things worse (Morgan Stanley Direct Lending: the heading is the BDC's own), and
    # the filing-period goes back to its first grouping.
    con.register("first_drops_df", drops)
    con.execute("CREATE OR REPLACE TEMP TABLE first_drops AS SELECT * FROM first_drops_df")
    con.execute("ALTER TABLE r9_tagged ADD COLUMN sig0 VARCHAR")
    con.execute("UPDATE r9_tagged SET sig0 = sig")
    moved = con.execute(
        """
        UPDATE r9_tagged AS t SET sig = d.sig
        FROM first_drops d
        WHERE d.adsh = t.adsh AND d.ddate = t.ddate AND d.sig = 'words:' || t.words3
          AND t.sig IN ('cash_equiv', 'treasury', 'no_cost', 'no_cost_inst')
        RETURNING t.adsh, t.ddate, t.sig
        """
    ).fetchall()
    if moved:
        groups = con.execute(groups_sql).pl()
        drops = _choose_cluster_drops(groups, repeats)
        still = set(drops.iter_rows())
        undo = sorted({(a, d) for a, d, sig in moved if (a, d, sig) not in still})
        if undo:
            con.register("undo_df", pl.DataFrame(undo, schema={"adsh": pl.Utf8, "ddate": pl.Date}, orient="row"))
            con.execute("UPDATE r9_tagged SET sig = sig0 WHERE (adsh, ddate) IN (SELECT (adsh, ddate) FROM undo_df)")
            groups = con.execute(groups_sql).pl()
            drops = _choose_cluster_drops(groups, repeats)
    # Rows of a dropped note schedule that sit outside its group. WhiteHorse's joint venture
    # holds Smalto, Meta Buyer and Cennox; three of its loans to them carry neither par nor the
    # venture's own tags and land among WhiteHorse's rows ($13m in Q2 2026, $9m in Q4 2025), and
    # PennantPark's loan fund leaves two or three such rows a quarter. A row that lacks a fact
    # the BDC's rows carry (par, cost, a footnote, the common tags), whose issuer appears in the
    # dropped schedule and in none of the BDC's regular rows, moves to the schedule and the
    # search runs again. The move stays only where the detail was off by more than 0.5% and
    # then lands within 0.15% of the reported total, or where the rows are worth next to nothing
    # (marks on the venture's undrawn revolvers). A BDC's own equity beside its loan fund's loan
    # to the same company is common (PennantPark: 25 such rows), so closer is not enough.
    con.register("cur_drops_df", drops)
    con.execute("CREATE OR REPLACE TEMP TABLE cur_drops AS SELECT * FROM cur_drops_df")
    con.execute("ALTER TABLE r9_tagged ADD COLUMN sig1 VARCHAR")
    con.execute("UPDATE r9_tagged SET sig1 = sig")
    con.execute(
        """
        CREATE OR REPLACE TEMP TABLE sched_issuers AS
        SELECT t.adsh, t.ddate, t.issuer_norm, min(t.sig) AS sig
        FROM r9_tagged t JOIN cur_drops d ON d.adsh = t.adsh AND d.ddate = t.ddate AND d.sig = t.sig
        WHERE t.issuer_norm <> ''
          AND (t.sig IN ('unpiped', 'no_principal_or_shares', 'no_footnote', 'jv_known')
               OR regexp_matches(t.sig, '^(words|shape|section|custom):'))
        GROUP BY 1, 2, 3 HAVING count(DISTINCT t.sig) = 1;
        CREATE OR REPLACE TEMP TABLE own_issuers AS
        SELECT DISTINCT adsh, ddate, issuer_norm FROM r9_tagged WHERE sig = '__keep__'
        """
    )
    strays = con.execute(
        """
        UPDATE r9_tagged AS t SET sig = s.sig
        FROM sched_issuers s
        WHERE s.adsh = t.adsh AND s.ddate = t.ddate AND s.issuer_norm = t.issuer_norm
          AND t.sig <> s.sig
          AND (t.sig IN ('no_principal_or_shares', 'no_cost', 'no_cost_inst', 'no_footnote') OR t.sig LIKE 'custom:%')
          AND NOT EXISTS (SELECT 1 FROM cur_drops d WHERE d.adsh = t.adsh AND d.ddate = t.ddate AND d.sig = t.sig)
          AND NOT EXISTS (SELECT 1 FROM own_issuers o WHERE o.adsh = t.adsh AND o.ddate = t.ddate
                            AND o.issuer_norm = t.issuer_norm)
        RETURNING t.adsh, t.ddate, t.fair_value, t.total_fv
        """
    ).fetchall()
    if strays:
        before = _kept_errors(groups, drops)
        groups2 = con.execute(groups_sql).pl()
        drops2 = _choose_cluster_drops(groups2, repeats)
        after = _kept_errors(groups2, drops2)
        moved_fv: dict[tuple, float] = {}
        totals: dict[tuple, float] = {}
        for a, d, fv, tot in strays:
            moved_fv[(a, d)] = moved_fv.get((a, d), 0.0) + abs(fv or 0.0)
            totals[(a, d)] = float(tot)
        undo = sorted(
            k for k, tot in totals.items()
            if not ((before.get(k, 0.0) > 0.005 * tot and after.get(k, 0.0) <= 0.0015 * tot)
                    or (moved_fv[k] <= 0.0005 * tot and after.get(k, 0.0) <= before.get(k, 0.0)))
        )
        if undo:
            con.register("undo2_df", pl.DataFrame(undo, schema={"adsh": pl.Utf8, "ddate": pl.Date}, orient="row"))
            con.execute("UPDATE r9_tagged SET sig = sig1 WHERE (adsh, ddate) IN (SELECT (adsh, ddate) FROM undo2_df)")
            groups2 = con.execute(groups_sql).pl()
            drops2 = _choose_cluster_drops(groups2, repeats)
        groups, drops = groups2, drops2
    if not drops.is_empty():
        drops = drops.filter(pl.col("sig") != "__keep__")
    con.register("cluster_drops", drops)
    con.register("r9_groups", groups)
    con.register(
        "r9_taken",
        pl.DataFrame([(a, d, v) for (a, d), v in repeats.items()],
                     schema={"adsh": pl.Utf8, "ddate": pl.Date, "taken": pl.Float64}, orient="row"),
    )
    # kept for debugging: every candidate group per filing and whether it was dropped
    con.execute(
        """
        CREATE OR REPLACE TABLE core.holdings_clusters AS
        SELECT f.cik, g.ddate AS period_end, g.adsh, g.sig, g.fv, g.n, g.total_fv,
               d.sig IS NOT NULL AS dropped, coalesce(t.taken, 0) AS taken
        FROM r9_groups g JOIN core.filings f USING (adsh)
        LEFT JOIN cluster_drops d ON d.adsh = g.adsh AND d.ddate = g.ddate AND d.sig = g.sig
        LEFT JOIN r9_taken t ON t.adsh = g.adsh AND t.ddate = g.ddate
        """
    )
    con.execute(
        """
        CREATE OR REPLACE TABLE core.holdings_cluster_rows AS
        SELECT f.cik, t.ddate AS period_end, t.adsh, t.identifier, t.sig, t.fair_value,
               l.cost, l.principal, l.shares, l.rate, l.spread
        FROM r9_tagged t JOIN core.filings f USING (adsh)
        JOIN r9_live l ON l.adsh = t.adsh AND l.ddate = t.ddate AND l.identifier = t.identifier
             AND l.legal_entity = t.legal_entity
        WHERE t.sig <> '__keep__'
        """
    )
    con.execute(
        """
        INSERT INTO excluded
        SELECT l.adsh, l.ddate, l.identifier, l.legal_entity,
               CASE WHEN c.sig IN ('filing_total', 'heading', 'heading1', 'total_token', 'industry_name',
                                   'pct_heading', 'nodigit', 'bare', 'cash_equiv', 'treasury', 'no_footnote', 'no_cost',
                                   'amount_dupe', 'name_list')
                    THEN c.sig
                    WHEN c.sig = 'no_cost_inst' THEN 'no_cost'
                    WHEN c.sig LIKE 'axes:%' OR c.sig LIKE 'member_fill:%' THEN 'member_category'
                    ELSE 'note_schedule' END
        FROM r9_tagged l JOIN cluster_drops c ON c.adsh = l.adsh AND c.ddate = l.ddate AND c.sig = l.sig
        """
    )

    # Unfunded commitments live in their own table (rows dropped by R1 that carry a commitment).
    con.execute(
        """
        CREATE OR REPLACE TABLE core.commitments AS
        SELECT f.cik, n.ddate AS period_end, n.adsh, n.identifier, p.issuer_name, p.issuer_norm,
               n.unfunded_commitment
        FROM pivot_num n
        JOIN core.filings f ON f.adsh = n.adsh
        LEFT JOIN parsed_idents p ON p.identifier = n.identifier
        WHERE n.cost IS NULL AND n.fair_value IS NULL AND n.unfunded_commitment IS NOT NULL
        """
    )

    # 3. choose one filing per (cik, ddate): prefer the filing whose own period is ddate,
    #    then the latest filed (amendments win), then the one with most holdings.
    con.execute(
        """
        CREATE OR REPLACE TABLE core.period_source AS
        WITH counts AS (
            SELECT adsh, ddate, count(*) AS n_holdings,
                   sum(fair_value) AS sum_fv,
                   avg((src = 'member')::INT) AS member_share,
                   avg((cost IS NOT NULL)::INT) AS cost_share
            FROM pivot_num n
            WHERE NOT EXISTS (SELECT 1 FROM excluded e WHERE e.adsh = n.adsh AND e.ddate = n.ddate
                              AND e.identifier = n.identifier AND e.legal_entity = n.legal_entity)
            GROUP BY adsh, ddate
        ),
        own AS (
            SELECT c.adsh, c.n_holdings AS own_n, c.cost_share AS own_cost_share
            FROM counts c JOIN core.filings f USING (adsh)
            WHERE f.period = c.ddate
        ),
        bdc_n AS (
            SELECT f.cik, max(o.own_n) AS bdc_max_n FROM own o JOIN core.filings f USING (adsh) GROUP BY 1
        ),
        ranked AS (
            SELECT f.cik, c.ddate AS period_end, c.adsh, f.form, f.filed, f.period,
                   c.n_holdings, c.sum_fv,
                   t.total_fv > 0 AND abs(c.sum_fv / t.total_fv - 1) <= 0.05 AS reconciles,
                   row_number() OVER (
                       PARTITION BY f.cik, c.ddate
                       ORDER BY (t.total_fv > 0 AND abs(c.sum_fv / t.total_fv - 1) <= 0.05) DESC,
                                (c.member_share < 0.5) DESC,
                                (f.period = c.ddate) DESC, f.filed DESC, c.n_holdings DESC
                   ) AS rn
            FROM counts c JOIN core.filings f USING (adsh)
            LEFT JOIN filing_totals t ON t.adsh = c.adsh AND t.ddate = c.ddate
            LEFT JOIN own o ON o.adsh = c.adsh
            LEFT JOIN bdc_n b ON b.cik = f.cik
            WHERE c.ddate <= current_date  -- a few filers tag a wrong (future) period date
              -- prior-period dates inside a filing that carry only a handful of rows compared
              -- with the BDC's schedules are affiliate roll-forward tables, not schedules
              AND ((f.period = c.ddate AND (t.total_fv > 0 AND abs(c.sum_fv / t.total_fv - 1) <= 0.1
                                            OR c.n_holdings >= 0.25 * coalesce(b.bdc_max_n, 0))
                                       AND NOT (c.member_share >= 0.5 AND t.total_fv > 0 AND c.sum_fv < 0.5 * t.total_fv))
                   OR (f.period <> c.ddate
                       AND (coalesce(greatest(o.own_n, b.bdc_max_n), o.own_n, b.bdc_max_n) IS NULL
                            OR c.n_holdings >= 0.25 * coalesce(greatest(o.own_n, b.bdc_max_n), o.own_n, b.bdc_max_n))
                       -- fair values without cost at a prior date, in a filing whose own schedule
                       -- carries cost: the roll-forward of control and affiliate investments
                       -- (Main Street's 10-Q for June 2023 has 191 such lines for June 2022, half
                       -- its portfolio), unless they add up to that date's reported total
                       AND NOT (c.cost_share < 0.2 AND o.own_cost_share >= 0.8
                                AND NOT coalesce(t.total_fv > 0 AND abs(c.sum_fv / t.total_fv - 1) <= 0.05, FALSE))))
        )
        SELECT * FROM ranked WHERE rn = 1
        """
    )

    # Principal written in the identifier ("($80,704 par, due 7/2028)") for filers that do not tag
    # it (Sixth Street). The scale (dollars or thousands) is chosen per filing-period: the one that
    # puts the median fair value / par between 0.5 and 1.5.
    con.execute(
        """
        CREATE OR REPLACE TEMP TABLE par_scale AS
        WITH c AS (
            SELECT n.adsh, n.ddate, n.fair_value / p.par_amount AS r1, n.fair_value / (p.par_amount * 1000) AS r1000
            FROM pivot_num n JOIN parsed_idents p ON p.identifier = n.identifier
            WHERE p.par_amount > 0 AND n.fair_value > 0 AND n.principal IS NULL
        ),
        m AS (SELECT adsh, ddate, count(*) AS n, median(r1) AS m1, median(r1000) AS m1000 FROM c GROUP BY 1, 2)
        SELECT adsh, ddate,
               CASE WHEN m1000 BETWEEN 0.5 AND 1.5 THEN 1000.0 WHEN m1 BETWEEN 0.5 AND 1.5 THEN 1.0 END AS scale
        FROM m WHERE n >= 10
        """
    )
    # 4. final holdings table
    con.execute(
        """
        CREATE OR REPLACE TABLE core.holdings AS
        SELECT ps.cik, ps.period_end, n.adsh, ps.form, ps.filed,
               n.identifier, p.ident_key, n.legal_entity,
               p.issuer_name, p.issuer_norm,
               CASE
                   WHEN p.instrument_type <> 'unknown' THEN p.instrument_type
                   WHEN mt.m_type IS NOT NULL THEN mt.m_type
                   WHEN me.m_type IS NOT NULL THEN me.m_type
                   -- nothing says what the row is and it is worth 30% more than it cost, with no
                   -- rate and no maturity: shares whose count sits in the par column (Saratoga's
                   -- member rows of 2022-24, FS KKR's Sorenson equity), not a loan
                   WHEN n.rate IS NULL AND n.spread IS NULL AND n.floor_rate IS NULL AND n.pik_rate IS NULL
                        AND coalesce(t.maturity_raw, t.maturity_my_raw, t.maturity2_raw, p.maturity_text) IS NULL
                        AND n.cost > 0 AND n.fair_value > 1.3 * n.cost THEN 'equity_other'
                   WHEN n.principal IS NOT NULL OR n.rate IS NOT NULL OR n.spread IS NOT NULL
                        OR n.floor_rate IS NOT NULL OR n.pik_rate IS NOT NULL THEN 'debt_other'
                   WHEN n.shares IS NOT NULL THEN 'equity_other'
                   ELSE 'unknown'
               END AS instrument_type,
               p.instrument_subtype,
               CASE
                   WHEN p.instrument_type IN ('first_lien','second_lien','subordinated') THEN TRUE
                   -- "Structured Finance" in an industry list beside a share count is common stock
                   WHEN p.instrument_type = 'structured'
                       THEN NOT (n.shares IS NOT NULL AND n.principal IS NULL AND n.rate IS NULL AND n.spread IS NULL)
                   -- an interest in a joint venture or fund is a loan only when it reads like one:
                   -- par, a rate and a maturity (a note issued by the vehicle)
                   WHEN coalesce(nullif(p.instrument_type, 'unknown'), mt.m_type, me.m_type) = 'fund'
                       THEN coalesce(n.principal > 0 AND (n.rate IS NOT NULL OR n.spread IS NOT NULL)
                                     AND coalesce(t.maturity_raw, t.maturity_my_raw, t.maturity2_raw, p.maturity_text) IS NOT NULL,
                                     FALSE)
                   WHEN p.instrument_type IN ('equity','equity_other','unknown') AND n.principal > 0
                        AND (n.rate IS NOT NULL OR n.spread IS NOT NULL) THEN TRUE
                   WHEN p.instrument_type IN ('equity','preferred','warrant') THEN FALSE
                   WHEN mt.m_is_debt IS NOT NULL THEN mt.m_is_debt
                   WHEN me.m_is_debt IS NOT NULL THEN me.m_is_debt
                   WHEN n.rate IS NULL AND n.spread IS NULL AND n.floor_rate IS NULL AND n.pik_rate IS NULL
                        AND coalesce(t.maturity_raw, t.maturity_my_raw, t.maturity2_raw, p.maturity_text) IS NULL
                        AND n.cost > 0 AND n.fair_value > 1.3 * n.cost THEN FALSE
                   WHEN n.principal IS NOT NULL OR n.rate IS NOT NULL OR n.spread IS NOT NULL
                        OR n.floor_rate IS NOT NULL OR n.pik_rate IS NOT NULL THEN TRUE
                   WHEN n.shares IS NOT NULL THEN FALSE
                   ELSE p.is_debt_text
               END AS is_debt,
               n.fair_value, n.cost,
               coalesce(n.principal, p.par_amount * sc.scale) AS principal, n.shares,
               coalesce(nullif(fix_rate(n.rate), 0),
                        fix_rate(n.cash_rate) + fix_rate(n.pik_rate),
                        nullif(fix_rate(n.cash_rate), 0), nullif(fix_rate(n.pik_rate), 0)) AS rate,
               fix_rate(n.spread) AS spread, fix_rate(n.floor_rate) AS floor_rate,
               fix_rate(n.pik_rate) AS pik_rate, fix_rate(n.cash_rate) AS cash_rate,
               n.pct_net_assets, n.unfunded_commitment,
               n.rate AS rate_raw,
               coalesce(
                   try_cast(t.maturity_raw AS DATE),
                   try_strptime(t.maturity_raw, '%Y-%m')::DATE,
                   try_strptime(t.maturity_my_raw, '%Y-%m')::DATE,
                   try_cast(t.maturity_my_raw AS DATE),
                   try_cast(t.maturity2_raw AS DATE),
                   try_strptime(t.maturity2_raw, '%Y-%m')::DATE,
                   try_strptime(p.maturity_text, '%m/%d/%Y')::DATE,
                   try_strptime(p.maturity_text, '%m/%d/%y')::DATE,
                   try_strptime(p.maturity_text, '%m/%Y')::DATE,
                   try_strptime(p.maturity_text, '%B %d, %Y')::DATE,
                   try_strptime(p.maturity_text, '%B %Y')::DATE,
                   try_strptime(p.maturity_text, '%b %Y')::DATE,
                   try_strptime(p.maturity_text, '%b. %Y')::DATE
               ) AS maturity,
               coalesce(t.maturity_raw, t.maturity_my_raw, t.maturity2_raw, p.maturity_text) AS maturity_raw,
               regexp_replace(t.type_enum, '^.*:', '') AS type_enum,
               coalesce(t.industry_name, regexp_replace(t.industry_enum, '^.*:', '')) AS industry,
               regexp_replace(t.issuer_enum, '^.*:', '') AS issuer_enum,
               regexp_replace(t.affiliation_enum, '^.*:', '') AS affiliation_enum,
               regexp_replace(t.geo_enum, '^.*:', '') AS geo,
               lower(t.non_income_producing_raw) IN ('true', 'yes', '1') AS non_income_producing,
               t.rate_terms,
               coalesce(try_cast(t.acquired_raw AS DATE), try_cast(t.acquired2_raw AS DATE)) AS acquired,
               regexp_replace(t.rate_index_raw, '^.*:', '') AS rate_index,
               n.affiliation_member, n.type_member, n.industry_member,
               n.n_segments, fa.footnote_text,
               coalesce(fa.nonaccrual_fn, FALSE)
                   OR regexp_matches(n.identifier, '(?i)non[- ]?accrual') AS nonaccrual_flag,
               (coalesce(n.pik_rate, 0) > 0
                    OR regexp_matches(regexp_replace(coalesce(fa.footnote_text, '') || ' ' || n.identifier,
                                                     ?, 'PIKZERO', 'g'), ?))
                   AS pik_flag,
               CASE WHEN n.cost IS NOT NULL AND n.cost <> 0 THEN n.fair_value / n.cost END AS mark,
               CASE WHEN coalesce(n.principal, p.par_amount * sc.scale) <> 0
                    THEN n.fair_value / coalesce(n.principal, p.par_amount * sc.scale) END AS fv_to_principal
        FROM pivot_num n
        JOIN core.period_source ps ON ps.adsh = n.adsh AND ps.period_end = n.ddate
        LEFT JOIN par_scale sc ON sc.adsh = n.adsh AND sc.ddate = n.ddate
        LEFT JOIN pivot_txt t ON t.adsh = n.adsh AND t.ddate = n.ddate
             AND t.identifier = n.identifier AND t.legal_entity = n.legal_entity
        LEFT JOIN parsed_idents p ON p.identifier = n.identifier
        LEFT JOIN member_types mt ON mt.type_member = n.type_member
        LEFT JOIN member_types me ON me.type_member = t.type_enum
        LEFT JOIN footnote_agg fa ON fa.adsh = n.adsh AND fa.ddate = n.ddate
             AND fa.identifier = n.identifier AND fa.legal_entity = n.legal_entity
        WHERE NOT EXISTS (SELECT 1 FROM excluded e WHERE e.adsh = n.adsh AND e.ddate = n.ddate
                          AND e.identifier = n.identifier AND e.legal_entity = n.legal_entity)
        """,
        [PIK_ZERO_RE, PIK_TEXT_RE],
    )
    con.execute(
        """
        CREATE OR REPLACE TABLE core.holdings_excluded AS
        SELECT f.cik, e.ddate AS period_end, e.adsh, e.identifier, e.legal_entity, e.reason,
               n.fair_value, n.cost
        FROM excluded e
        JOIN pivot_num n ON n.adsh = e.adsh AND n.ddate = e.ddate AND n.identifier = e.identifier
             AND n.legal_entity = e.legal_entity
        JOIN core.filings f ON f.adsh = e.adsh
        """
    )

    # Documented cases where the filer's reported total is not comparable to the line items
    # (e.g. FSK's total is net of three netting lines): treat as reconciled.
    con.execute(
        """
        CREATE TABLE IF NOT EXISTS ref.reconciliation_overrides (cik BIGINT, note VARCHAR)
        """
    )
    # (none at present: FS KKR used to need one; its detail now reconciles to the gross total,
    # see _build_filing_totals)
    con.execute("DELETE FROM ref.reconciliation_overrides")
    # 5. reconciliation vs undimensioned total fair value in the same filing
    con.execute(
        """
        CREATE OR REPLACE TABLE core.reconciliation AS
        WITH tot AS (SELECT * FROM filing_totals),
        det AS (
            SELECT cik, period_end, adsh, count(*) AS n_holdings, sum(fair_value) AS detail_fv,
                   count(*) FILTER (WHERE is_debt) AS n_debt,
                   count(*) FILTER (WHERE nonaccrual_flag) AS n_nonaccrual
            FROM core.holdings GROUP BY cik, period_end, adsh
        ),
        -- when the detail misses the preferred total but matches another reported total
        -- within 2% (a filer whose schedule includes cash equivalents while the balance-sheet
        -- line excludes them, or vice versa), reconcile against that one
        alt AS (
            SELECT d.adsh, d.period_end,
                   arg_min(c.value, abs(d.detail_fv / c.value - 1)) AS alt_fv,
                   arg_min(c.source, abs(d.detail_fv / c.value - 1)) AS alt_source
            FROM det d JOIN total_candidates c ON c.adsh = d.adsh AND c.ddate = d.period_end
            WHERE c.in_band AND abs(d.detail_fv / c.value - 1) <= 0.02
            GROUP BY 1, 2
        ),
        pick AS (
            SELECT d.adsh, d.period_end,
                   CASE WHEN t.total_fv > 0 AND abs(d.detail_fv / t.total_fv - 1) <= 0.05 OR a.alt_fv IS NULL
                        THEN t.total_fv ELSE a.alt_fv END AS total_fv,
                   CASE WHEN t.total_fv > 0 AND abs(d.detail_fv / t.total_fv - 1) <= 0.05 OR a.alt_fv IS NULL
                        THEN t.total_source ELSE a.alt_source END AS total_source
            FROM det d LEFT JOIN tot t ON t.adsh = d.adsh AND t.ddate = d.period_end
            LEFT JOIN alt a ON a.adsh = d.adsh AND a.period_end = d.period_end
        )
        SELECT d.cik, d.period_end, d.adsh, d.n_holdings, d.n_debt, d.n_nonaccrual,
               d.detail_fv, p.total_fv, t.assets,
               CASE WHEN p.total_fv > 0 THEN d.detail_fv / p.total_fv END AS coverage,
               CASE WHEN t.assets > 0 THEN d.detail_fv / t.assets END AS detail_to_assets,
               coalesce(o.note,
                        CASE WHEN p.total_fv IS NULL AND t.assets > 0
                                  AND d.detail_fv / t.assets BETWEEN 0.85 AND 1.05
                             THEN 'no comparable reported total; detail is 85-105% of total assets' END)
                   AS override_note,
               p.total_source
        FROM det d LEFT JOIN tot t ON t.adsh = d.adsh AND t.ddate = d.period_end
        LEFT JOIN pick p ON p.adsh = d.adsh AND p.period_end = d.period_end
        LEFT JOIN ref.reconciliation_overrides o ON o.cik = d.cik
        """
    )
    # 6. A schedule row with cost and no fair value fact: the cell is a dash. When the detail
    #    already adds up to the reported total the dash is a zero - a position written down to
    #    nothing (Fidus's Virtex second lien, Portman Ridge's Qualtek, Trinity's dead warrants) -
    #    and the row gets fair value 0, mark 0. When the detail is short by about the cost of
    #    those rows the fact is missing from the data set (Runway's $20m Rho loan in Q2 2026,
    #    whose sister loan is marked above cost): the row stays without a mark.
    con.execute(
        """
        UPDATE core.holdings AS h
        SET fair_value = 0, mark = 0, fv_to_principal = CASE WHEN h.principal > 0 THEN 0 END
        FROM (
            SELECT r.cik, r.period_end
            FROM core.reconciliation r
            JOIN (SELECT cik, period_end, sum(cost) FILTER (WHERE fair_value IS NULL AND cost > 0) AS dash_cost,
                         sum(cost) AS all_cost
                  FROM core.holdings GROUP BY 1, 2) x USING (cik, period_end)
            WHERE r.total_fv > 0 AND r.coverage BETWEEN 0.97 AND 1.03
              AND x.dash_cost <= 0.15 * x.all_cost
              AND r.total_fv - r.detail_fv < 0.25 * x.dash_cost
        ) z
        WHERE h.cik = z.cik AND h.period_end = z.period_end AND h.fair_value IS NULL AND h.cost > 0
        """
    )
    for t in ("facts_num", "facts_txt", "pivot_num", "pivot_txt", "footnotes", "footnote_agg",
              "excluded", "pivot_all", "filing_totals", "total_candidates", "unit_suspects", "unit_fixes",
              "r9_live", "r9_tagged", "member_ctx", "member_leaf", "member_ident", "facts_member",
              "custom_tag_rows", "fx_fv", "par_scale", "ix_override", "jv_taken", "first_drops", "own_base_rows",
              "named_jv_rows", "jv_core_hits"):
        con.execute(f"DROP TABLE IF EXISTS {t}")

    n, nf, np_ = con.execute(
        "SELECT count(*), count(DISTINCT cik), count(DISTINCT (cik, period_end)) FROM core.holdings"
    ).fetchone()
    return f"core.holdings: {n:,} rows, {nf} BDCs, {np_} BDC-periods"
