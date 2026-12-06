"""Three clean-ups of the loan table, kept beside it (nothing in core.holdings or the default
strategy changes): one id per borrower, an industry per borrower, and a seniority for loans whose
description does not give one.

  core.borrower_names      (issuer_norm, issuer_name) -> borrower_id: what the view joins on
  core.borrower_map        name key -> borrower_id, with the rule that joined it
  core.borrower_industry   borrower_id -> the industry phrase lenders write and a broad sector
  core.loan_seniority      (loan_id, period_end) -> seniority and where it came from
  core.loan_flags_clean    (loan_id, period_end) -> non-accrual and paid-in-kind flags without blanket misreads
  signals.loan_clean       signals.loan_quarter with all of these added (a view)

Borrower names. `issuer_norm` drops legal forms and words like Holdings, Buyer, Acquisition. Where that
leaves a single word the name keeps those words (`name_key`), so that Continental Buyer and Continental
Acquisition Holdings are two names. Names are then joined by:
  tokens     the same words once ("high street high street" for "High Street Buyer, Inc. and
             High Street Holdco LLC") and without vehicle words (Purchaser, Finco, Merger Sub, ...)
  entity     a line naming several companies ("A LLC and B L.P.") and a line naming one of them alone
  alias      "X (dba Y)" / "(f/k/a Y)": X and Y are one borrower when both names are in the data
  rename     a lender's position ends and another of the same size and margin starts the next
             quarter under a name the lender never used before (and only one such pair fits)
  prefix     one name's words are the start of another's and, in the same quarter, two lenders
             hold them at the same margin and within three points of value

Industry. Read from the loan's description (a `|` piece, text after "Industry", or a phrase of
the industry vocabulary ahead of the name), or from the filer's industry tag; a borrower takes the
industry most of its lenders give, and every loan of the borrower gets it.

Seniority. From the description where it says; else from another manager's label on the same
borrower at the same margin; else "first lien (assumed)" where the fund's own totals by type show
at least 90% of its debt is first lien.
"""
from __future__ import annotations

import re
from collections import Counter, defaultdict

import duckdb
import pandas as pd

from soi.transform.parse_identifier import INDUSTRY_VOCAB_DEFAULT, normalize_issuer

QTR = "last_day(date_trunc('quarter', {c}) + INTERVAL 2 MONTH)"
VEHICLE_WORDS = frozenset(
    ["purchaser", "purchasers", "finance", "finco", "financing", "merger", "sub", "newco", "aggregator", "investor", "investors", "holding", "lux", "luxco", "sarl", "pte", "uk", "bv", "gmbh", "se", "spa", "oy", "aps", "ulc", "pllc", "kg", "issuer", "co-issuer", "coissuer", "debt", "merger-sub", "spv", "funding"])
ROMAN = frozenset(["ii", "iii", "iv", "v", "vi", "vii", "viii", "ix"])
KEEP_NUMBERS_RE = re.compile(r"\b(clo|cdo|fund|trust|series|abs|mortgage|loan|notes?)\b")
# keys that are a heading or a leftover of one, not a company: never used to join two borrowers
JUNK_RE = re.compile(r"\b(non control|non affiliate|affiliated?|controlled|bank loans?|term loans?|contractual rights|"
                     r"partner interests|portfolio compan|debt investments?|equity investments?|total|other|ptfl|inv|spv)\b")
ALIAS_RE = re.compile(r"\((?:d/?b/?a|f/?k/?a|formerly(?: known as)?|n/?k/?a|a/?k/?a)[:\s]+([^)]{3,80})\)", re.IGNORECASE)


LEGAL_RE = re.compile(r"\b(llc|inc|incorporated|corp|corporation|co|company|ltd|limited|lp|llp|plc|gmbh|sa|sas|bv|nv|ab|ag|"
                      r"pty|the|of|and|dba|fka|nka)\b")


def name_key(issuer_norm: str, issuer_name: str | None) -> str:
    """What names are compared on. `issuer_norm` drops Holdings, Buyer, Acquisition and the like, which
    leaves "continental" for both Continental Buyer (health care software) and Continental Acquisition
    Holdings (car parts). When one word is all that is left, the name keeps those words (only the
    legal form goes), and the rules below decide whether two such names are one company. The same word
    twice is still one word: Ares's "Denali Holdco LLC and Denali Topco LLC" (security audits) and "Denali
    Intermediate Holdings, Inc. and Denali Parent Holdings, L.P." (business data) both came out "denali denali"."""
    words = set(issuer_norm.split())
    if len(words) >= 2:
        return issuer_norm
    s = re.sub(r"\(.*?\)", " ", (issuer_name or "").lower())
    s = re.sub(r"\b([a-z])\.", r"\1", s).replace("&", " and ")
    s = LEGAL_RE.sub(" ", re.sub(r"[^a-z0-9 ]+", " ", s))
    s = re.sub(r"\s+\d{1,3}$", "", re.sub(r"\s+", " ", s).strip())
    return s if len(s) >= 3 and words <= set(s.split()) else issuer_norm


_LEGAL_END_RE = re.compile(r"\b(llc|l\.l\.c|inc|corp|corporation|ltd|limited|l\.?p|llp|plc|company|co)$", re.IGNORECASE)


def entities(issuer_name: str | None) -> list[str]:
    """The companies a line names when it lists several ("A, Inc. and B L.P.", "A LLC, B LLC and C LP").
    At least two must end in a legal form, so "Johnson and Johnson" or "Food and Beverage Holdings, Inc." give nothing."""
    s = re.sub(r"\(.*?\)", " ", issuer_name or "")
    s = re.sub(r",\s*(?=(?:inc|llc|l\.l\.c|ltd|limited|corp|l\.?p|co)\b)", " ", s, flags=re.IGNORECASE)   # "BVI Medical, Inc." is one name
    parts = [p.strip(" .,") for p in re.split(r"\s*,\s*(?:and\s+)?|\s+and\s+", s)]
    parts = [p for p in parts if p]
    named = [p for p in parts if _LEGAL_END_RE.search(p)]
    return named if len(named) >= 2 else []


def clean_key(key: str) -> str:
    """A name key with each word once and without vehicle words (Holdings, Buyer, Purchaser, Finco, ...);
    a trailing roman numeral goes unless the name is a fund or a securitisation (where the number is the name)."""
    issuer_norm = normalize_issuer(key) or key
    toks: list[str] = []
    for t in issuer_norm.split():
        if t in VEHICLE_WORDS or t in toks:
            continue
        toks.append(t)
    if len(toks) >= 2 and toks[-1] in ROMAN and not KEEP_NUMBERS_RE.search(issuer_norm):
        toks = toks[:-1]
    out = " ".join(toks)
    return out if len(out) >= 3 else key


def generic(key: str) -> bool:
    """A key that names no company: a heading leftover, a vehicle word on its own ("finco"), one or two letters.
    Such keys once joined Aspect Software, Nearmap and an Atlas vehicle through the word "finco"."""
    toks = key.split()
    return len(key) <= 2 or bool(JUNK_RE.search(key)) or all(t in VEHICLE_WORDS or t in ROMAN for t in toks)


class Groups:
    """Union-find over borrower keys that remembers which rule joined two of them."""

    def __init__(self) -> None:
        self.parent: dict[str, str] = {}
        self.rule: dict[str, str] = {}
        self.size: dict[str, int] = {}

    def find(self, k: str) -> str:
        self.parent.setdefault(k, k)
        while self.parent[k] != k:
            self.parent[k] = self.parent[self.parent[k]]
            k = self.parent[k]
        return k

    def join(self, a: str, b: str, rule: str, max_size: int | None = None) -> bool:
        ra, rb = self.find(a), self.find(b)
        if ra == rb:
            return False
        if max_size is not None and self.size.get(ra, 1) + self.size.get(rb, 1) > max_size:
            return False        # a chain of look-alikes is more likely several companies than one
        self.parent[rb] = ra
        self.size[ra] = self.size.get(ra, 1) + self.size.get(rb, 1)
        self.rule.setdefault(b, rule)
        self.rule.setdefault(a, rule)
        return True


def _base(con: duckdb.DuckDBPyConnection) -> None:
    """lq: every trusted holding row, its `issuer_norm` replaced by the name key (the pipeline's key is kept as
    `issuer_norm_raw`); rel: one lender's debt in one borrower per period."""
    names = con.execute("SELECT DISTINCT issuer_norm, issuer_name FROM signals.loan_quarter WHERE data_ok AND issuer_norm <> ''").fetchall()
    con.register("nk_frame", pd.DataFrame([(n, nm, name_key(n, nm)) for n, nm in names],
                                          columns=["issuer_norm_raw", "issuer_name", "name_key"]))
    con.execute("CREATE OR REPLACE TEMP TABLE nk AS SELECT * FROM nk_frame")
    con.unregister("nk_frame")
    con.execute(f"""
        CREATE OR REPLACE TEMP TABLE lq AS
        SELECT q.* EXCLUDE (issuer_norm), q.issuer_norm AS issuer_norm_raw, k.name_key AS issuer_norm,
               {QTR.format(c='q.period_end')} AS qtr
        FROM signals.loan_quarter q
        JOIN nk k ON k.issuer_norm_raw = q.issuer_norm AND k.issuer_name IS NOT DISTINCT FROM q.issuer_name
        WHERE q.data_ok AND q.issuer_norm <> ''""")
    con.execute("""
        CREATE OR REPLACE TEMP TABLE rel AS
        SELECT cik, issuer_norm, period_end, any_value(qtr) AS qtr, sum(cost) AS cost, sum(fair_value) / nullif(sum(cost), 0) AS mark,
               sum(spread * greatest(cost, 0)) FILTER (WHERE spread IS NOT NULL)
                   / nullif(sum(greatest(cost, 0)) FILTER (WHERE spread IS NOT NULL), 0) AS spread,
               max(maturity) AS maturity
        FROM lq WHERE is_debt AND cost IS NOT NULL AND fair_value IS NOT NULL GROUP BY 1, 2, 3 HAVING sum(cost) > 0""")


def build_borrower_map(con: duckdb.DuckDBPyConnection, log=print) -> dict:
    _base(con)
    keys = con.execute("SELECT issuer_norm, arg_max(issuer_name, coalesce(cost, 0)) AS name, count(*) AS n FROM lq GROUP BY 1").fetchall()
    g = Groups()
    stats: Counter = Counter()
    # 1. the same words. When one word is all that is left ("Atlas" from Atlas Borrower, Atlas Purchaser,
    #    Atlas US Finco, Atlas Bidco Pty: four companies), the names must also be held on the same terms by
    #    two lenders in the same quarter: the same margin and value, and either the same maturity or a value
    #    below 97 cents. Two loans at par on a common margin prove nothing (Project Cardinal Acquisition, school
    #    meals, and Cardinal Parent, insurance software, both S+4.50% at 100). Names that differ only by a
    #    repeated word need no such proof
    by_clean: dict[str, list[str]] = defaultdict(list)
    for k, _, _ in keys:
        by_clean[clean_key(k)].append(k)
    doubtful = [(ck, k) for ck, same in by_clean.items() if len(same) > 1 and " " not in ck for k in same]
    con.register("doubt_frame", pd.DataFrame(doubtful, columns=["clean", "issuer_norm"]))
    proven = set(con.execute("""
        WITH k AS (SELECT d.clean, r.issuer_norm, r.qtr, r.cik, r.spread, r.mark, r.maturity
                   FROM rel r JOIN doubt_frame d USING (issuer_norm) WHERE r.cost >= 1e6 AND r.spread IS NOT NULL)
        SELECT DISTINCT a.issuer_norm, b.issuer_norm
        FROM k a JOIN k b ON b.clean = a.clean AND b.qtr = a.qtr AND b.cik <> a.cik AND b.issuer_norm <> a.issuer_norm
             AND abs(a.spread - b.spread) <= 0.0005 AND abs(a.mark - b.mark) <= 0.01
             AND (date_trunc('month', a.maturity) = date_trunc('month', b.maturity)
                  OR (a.maturity IS NULL OR b.maturity IS NULL) AND a.mark < 0.97 AND b.mark < 0.97)""").fetchall())
    con.unregister("doubt_frame")
    for ck, same in by_clean.items():
        for i, other in enumerate(same[1:], 1):
            for first in same[:i]:
                if " " in ck or set(first.split()) == set(other.split()) or (first, other) in proven or (other, first) in proven:
                    stats["tokens"] += g.join(first, other, "tokens")
                    break
    # 1b. a line that names several companies is the borrower another lender calls by one of them: Ares writes
    #     "Plaskolite PPC Intermediate II LLC and Plaskolite PPC Blocker LLC", Bain "Plaskolite PPC Intermediate II LLC"
    have = {k for k, _, _ in keys}
    listed = con.execute("SELECT DISTINCT issuer_norm, issuer_name FROM lq WHERE issuer_name LIKE '% and %' OR issuer_name LIKE '%,%,%'").fetchall()
    for k, own in listed:
        for ent in entities(own):
            ek = name_key(normalize_issuer(ent), ent)
            if ek != k and ek in have and not generic(ek) and not generic(clean_key(ek)):
                stats["entity"] += g.join(k, ek, "entity", max_size=6)
    # an alias may point at a name only when that name means one borrower
    known = {ck: same[0] for ck, same in by_clean.items() if len({g.find(k) for k in same}) == 1 and not generic(ck)}
    # 2. dba / formerly known as
    #    The parenthesis must follow the row's own name: a line that strings several companies together once
    #    joined Global Tel*Link to a consumer lender and a freight forwarder
    names = con.execute("SELECT DISTINCT issuer_norm, issuer_name, identifier FROM lq WHERE identifier LIKE '%(%'").fetchall()
    for k, own, ident in names:
        at = ident.find(own) if own else -1
        if at < 0:
            continue
        m = ALIAS_RE.search(ident[at + len(own): at + len(own) + 110])
        if m is None or m.start() > 12:
            continue
        a = clean_key(normalize_issuer(m.group(1)))
        if a in known and len(a) >= 4 and not generic(a) and not generic(k):
            stats["alias"] += g.join(k, known[a], "alias", max_size=6)
    # 3. a lender's position ends and one of the same size and margin starts under a new name. Sizes repeat
    #    (many loans are $10.0m at S+5.00%), so the pair must also be seen at a second lender, share a word,
    #    or agree on maturity and value
    pairs = con.execute("""
        WITH cal AS (SELECT cik, period_end, lead(period_end) OVER (PARTITION BY cik ORDER BY period_end) AS nxt
                     FROM (SELECT DISTINCT cik, period_end FROM rel)),
        span AS (SELECT cik, issuer_norm, min(period_end) AS first_p, max(period_end) AS last_p FROM rel GROUP BY 1, 2),
        gone AS (SELECT r.cik, r.issuer_norm, c.nxt, r.cost, r.spread, r.mark, r.maturity FROM rel r JOIN span s USING (cik, issuer_norm)
                 JOIN cal c ON c.cik = r.cik AND c.period_end = r.period_end
                 WHERE r.period_end = s.last_p AND c.nxt IS NOT NULL AND r.cost >= 1e6),
        came AS (SELECT r.cik, r.issuer_norm, r.period_end, r.cost, r.spread, r.mark, r.maturity FROM rel r JOIN span s USING (cik, issuer_norm)
                 WHERE r.period_end = s.first_p AND r.cost >= 1e6),
        m AS (SELECT g.cik, g.issuer_norm AS old, c.issuer_norm AS new,
                     g.maturity IS NOT NULL AND g.maturity = c.maturity AND abs(g.mark - c.mark) <= 0.01 AS same_terms,
                     count(*) OVER (PARTITION BY g.cik, g.issuer_norm) AS n_new, count(*) OVER (PARTITION BY c.cik, c.issuer_norm) AS n_old
              FROM gone g JOIN came c ON c.cik = g.cik AND c.period_end = g.nxt
                   AND c.cost BETWEEN g.cost * 0.997 AND g.cost * 1.003
                   AND g.spread IS NOT NULL AND abs(c.spread - g.spread) <= 0.0005)
        SELECT old, new, count(DISTINCT cik) AS lenders, bool_or(same_terms) AS same_terms
        FROM m WHERE n_new = 1 AND n_old = 1 GROUP BY 1, 2""").fetchall()
    for old, new, lenders, same_terms in pairs:
        shared = {t for t in old.split() if len(t) >= 4} & set(new.split())
        if generic(old) or generic(new):
            continue
        if lenders >= 2 or shared or same_terms:
            stats["rename"] += g.join(old, new, "rename", max_size=5)
    # 4. one name starts the other, and two lenders hold them on the same terms in the same quarter. A first
    #    word many borrowers share (Patriot, Heartland, Vision) proves nothing: a one-word name counts only
    #    when no more than two borrowers start with it
    starts = Counter(clean_key(k).split()[0] for k, _, _ in keys if clean_key(k))
    pref = con.execute("""
        WITH k AS (SELECT issuer_norm, qtr, cik, spread, mark, maturity FROM rel WHERE cost >= 1e6 AND spread IS NOT NULL)
        SELECT DISTINCT a.issuer_norm, b.issuer_norm
        FROM k a JOIN k b ON b.qtr = a.qtr AND b.cik <> a.cik AND b.issuer_norm <> a.issuer_norm
             AND starts_with(b.issuer_norm, a.issuer_norm || ' ') AND length(a.issuer_norm) >= 6
             AND abs(a.spread - b.spread) <= 0.0005 AND abs(a.mark - b.mark) <= 0.01
             AND (a.maturity IS NULL OR b.maturity IS NULL OR a.maturity = b.maturity)""").fetchall()
    for a, b in pref:
        if generic(a) or generic(b):
            continue
        if " " in a or starts[a.split()[0]] <= 2:
            stats["prefix"] += g.join(a, b, "prefix", max_size=5)
    # borrower id = the key of the group held by most rows
    weight = {k: n for k, _, n in keys}
    name_of = {k: nm for k, nm, _ in keys}
    members: dict[str, list[str]] = defaultdict(list)
    for k, _, _ in keys:
        members[g.find(k)].append(k)
    rows = []
    for grp in members.values():
        head = max(grp, key=lambda k: weight[k])
        for k in grp:
            rows.append((k, head, name_of[head], len(grp), g.rule.get(k) if len(grp) > 1 else None))
    frame = pd.DataFrame(rows, columns=["issuer_norm", "borrower_id", "borrower_name", "n_names", "joined_by"])
    con.register("bm_frame", frame)
    con.execute("CREATE OR REPLACE TEMP TABLE bm AS SELECT * FROM bm_frame")          # name key -> borrower
    con.unregister("bm_frame")
    con.execute("""CREATE OR REPLACE TABLE core.borrower_map AS
                   SELECT issuer_norm AS name_key, borrower_id, borrower_name, n_names, joined_by FROM bm""")
    con.execute("""CREATE OR REPLACE TABLE core.borrower_names AS
                   SELECT k.issuer_norm_raw AS issuer_norm, k.issuer_name, k.name_key, b.borrower_id, b.borrower_name
                   FROM nk k JOIN bm b ON b.issuer_norm = k.name_key""")
    out = {"names": len(keys), "borrowers": len(members), "joined": dict(stats)}
    log(f"  borrower names: {len(keys):,} names -> {len(members):,} borrowers; joined by {dict(stats)}")
    return out


# ---- industry ------------------------------------------------------------------------------------

_SEQ_RE = re.compile(r"\s+\d{1,3}$")
_NOT_INDUSTRY_RE = re.compile(
    r"\b(lien|loans?|debt|secured|unsecured|notes?|stock|equity|units?|shares?|warrants?|preferred|common|revolv\w*|"
    r"term|stop|issuer|affiliat\w*|control\w*|facility|interests?|investments?|member|funds?|llc|inc|l\.?p|corp|ltd|"
    r"tranche|delayed|draw|senior|junior|subordinat\w*|mezz\w*|unitranche|class|series|due|maturity|sofr|rate)\b", re.IGNORECASE)
_AFTER_INDUSTRY_RE = re.compile(
    r"\bIndustry[:\s]+(.{3,70}?)(?=\s+(?:Interest Rate|Current Coupon|Reference|Maturity|Acquisition|Basis Point|Par\b|Cost\b|"
    r"Initial|Spread|Floor|Total Coupon|Security|Investment Type|Type\b|Coupon)|\s*\||\s*$)")
_MEMBER_RE = re.compile(r"#([A-Za-z0-9]+?)(?:Sector|Industry)?Member$")

# broad sectors, first match wins (so "Health Care Technology" is health care and "Internet & Direct Marketing
# Retail" is consumer goods)
SECTOR_RULES: list[tuple[str, str]] = [
    ("Health care", r"health|pharma|biotech|life science|medical|dental|hospital|managed care|clinical|physician|drug|therap|"
                    r"diagnos|veterinar"),
    ("Software", r"software|saas"),
    ("Financials & insurance", r"financ|insurance|bank|capital markets|asset management|fire:|brokerage|payments|structured|"
                               r"\bclo\b|bonds?\b|obligation|treasur|special purpose acquisition|leasing"),
    ("Real estate", r"real estate|reit|buildings and|multifamily|housing|homebuild"),
    ("Energy & utilities", r"energy|oil|gas\b|utilit|power|renewable|solar"),
    ("Transport & logistics", r"transport|freight|logistic|airline|marine|road & rail|cargo|trucking|shipping|aviation"),
    ("Media & telecom", r"media|entertainment|broadcast|publish|telecom|cable|wireless|movies|printing|advertis|communications"),
    ("Consumer services", r"consumer services|services: consumer|restaurant|hotel|leisure|gaming|lodging|education|childcare|"
                          r"personal.*services|fitness|specialized consumer|diversified consumer"),
    ("Industrials & materials", r"trading companies"),      # "Trading Companies & Distributors" is industrial distribution
    ("Consumer goods & retail", r"consumer|retail|apparel|textile|household|personal|food|beverage|tobacco|pet\b|e-?commerce|"
                                r"grocery|cannabis|distributors|e commerce|clothing|beauty|cosmetic"),
    ("Business services", r"business services|services: business|professional services|commercial services|commercial & professional|"
                          r"research & consulting|human resource|diversified support|environmental|facilities|security|"
                          r"conglomerate service|consulting|staffing|legal|outsourc|data processing|^services( business)?$|"
                          r"business products"),
    ("Technology", r"high tech|technology|it services|it consulting|internet|semiconductor|electronic|communications equipment|"
                   r"hardware|artificial intelligence|cyber|information|digital|cloud|robot|automation|\bspace\b"),
    ("Industrials & materials", r"capital goods|capital equipment|machinery|industrial|aerospace|defense|building|construction|"
                                r"electrical|manufactur|engineering|trading companies|wholesale|distribution|automo|auto\b|"
                                r"chemical|packaging|container|metal|mining|paper|forest|material|plastic|components"),
]
_SECTOR_RES = [(name, re.compile(pat, re.IGNORECASE)) for name, pat in SECTOR_RULES]


# Sectors set by hand after reading the 260 largest borrowers (36% of loan dollars) in December 2026:
# (start of the borrower's name, sector). The first block corrects what lenders' own labels gave
# (a Moody's or GICS box that does not describe the company); the second fills borrowers nobody labels.
SECTOR_FIXES: list[tuple[str, str]] = [
    ("inovalon", "Health care"),                      # health care data platform, labelled "High Tech Industries"
    ("auctane", "Software"),                          # shipping software (Stamps.com), labelled "Air Freight & Logistics"
    ("guidehouse", "Business services"),              # consulting, labelled "Sovereign & Public Finance"
    ("severin acquisition", "Software"),              # PowerSchool, labelled "Education"
    ("bayshore intermediate", "Software"),            # Boomi, labelled "Internet Services"
    ("packaging coordinators", "Health care"),        # PCI Pharma Services, labelled "Packaging"
    ("coordinators midco", "Health care"),
    ("spaceship purchaser", "Software"),              # Squarespace
    ("iem new sub", "Industrials & materials"),       # electrical equipment maker, labelled "Energy: Electricity"
    ("armstrong bidco", "Software"),                  # The Access Group
    ("aptean", "Software"),                           # labelled "Industrial Conglomerates"
    ("pdi ta holdings", "Software"),                  # PDI Technologies, labelled "Consumer Staples"
    ("bcpe empire", "Industrials & materials"),       # Imperial Dade, a distributor
    ("oeconnection", "Software"),                     # labelled "Automobile Components"
    ("medallia", "Software"),
    ("speedster bidco", "Technology"),                # AutoScout24, labelled "Specialty Retail"
    ("mavis tire", "Consumer services"),
    ("icims", "Software"),                            # labelled "Professional Services"
    ("sedgwick claims", "Financials & insurance"),    # insurance claims administrator, labelled "Services"
    # nobody labels these
    ("dropbox", "Software"), ("loar group", "Industrials & materials"), ("national property reit", "Real estate"),
    ("west monroe partners", "Business services"), ("nintex", "Software"), ("tricentis", "Software"),
    ("bazaarvoice", "Software"), ("sitecore", "Software"), ("reddy ice", "Consumer goods & retail"),
    ("troon golf", "Consumer services"), ("delinea", "Software"), ("workwave", "Software"),
    ("magnet forensics", "Software"), ("gaylord chemical", "Industrials & materials"),
    ("gft infrastructure", "Industrials & materials"), ("odevo", "Real estate"), ("jss holdings", "Business services"),
    ("magnesium borrowerco", "Software"), ("onex baltimore", "Business services"),
    ("enstructure", "Transport & logistics"), ("retained vantage data centers", "Technology"),
    # read from the industry heading or business description in the filing (Blackstone, Ares; September 2026)
    ("snoopy bidco", "Health care"), ("ccblue bidco", "Health care"), ("healthcomp holding", "Health care"),
    ("confine visual", "Software"), ("himalaya topco", "Software"),          # software for health insurers
    ("plaskolite", "Industrials & materials"),                                # acrylic sheet maker
]


def sector_of(phrase: str | None) -> str | None:
    if not phrase:
        return None
    for name, pat in _SECTOR_RES:
        if pat.search(phrase):
            return name
    return None          # a phrase no sector recognises ("FLSS", "New", "Other") is not an industry


def _norm_phrase(text: str) -> str:
    t = re.sub(r"\s*&\s*", " & ", text.replace(" and ", " & "))
    return re.sub(r"\s+", " ", t).strip(" ,;:-").lower()


def _vocab_regex(vocab: set[str]) -> re.Pattern[str]:
    parts = []
    for v in sorted(vocab, key=len, reverse=True):
        parts.append(re.escape(v).replace(r"\ &\ ", r"\s*(?:&|and)\s*").replace(r"\ ", r"\s+").replace(",", ",?"))
    return re.compile(r"(?<![A-Za-z])(" + "|".join(parts) + r")(?![A-Za-z])", re.IGNORECASE)


def learn_piece_phrases(rows: list[tuple[int, str, str]]) -> set[str]:
    """Pieces between `|` that one fund writes beside at least five different borrowers and that
    are not a kind of security: its own industry names (FS KKR's "Capital Goods", Carlyle's "Utilities: Water")."""
    seen: dict[tuple[int, str], set[str]] = defaultdict(set)
    for cik, ident, issuer_norm in rows:
        for piece in ident.split("|")[1:]:
            p = _SEQ_RE.sub("", piece.strip())
            if 4 <= len(p) <= 60 and not _NOT_INDUSTRY_RE.search(p) and not any(ch.isdigit() for ch in p):
                seen[(cik, _norm_phrase(p))].add(issuer_norm)
    return {p for (_, p), s in seen.items() if len(s) >= 5}


def industry_of(identifier: str, issuer_name: str | None, vocab_re: re.Pattern[str], pieces: set[str]) -> str | None:
    """The industry a loan's description names, as written (lower case, `&` for and)."""
    cand = [_norm_phrase(_SEQ_RE.sub("", piece.strip())) for piece in identifier.split("|")] if "|" in identifier else []
    for p in cand:
        if vocab_re.fullmatch(p) and sector_of(p):
            return p
    for p in cand:
        if p in pieces and sector_of(p):
            return p
    m = _AFTER_INDUSTRY_RE.search(identifier)
    if m and not _NOT_INDUSTRY_RE.search(m.group(1)) and sector_of(m.group(1)):
        return _norm_phrase(m.group(1))
    head = identifier
    if issuer_name:
        i = identifier.find(issuer_name)
        if i > 0:
            head = identifier[:i]
        elif i == 0:
            return None                      # the description starts with the borrower: nothing ahead of it
    m = vocab_re.search(head)
    return _norm_phrase(m.group(1)) if m and sector_of(m.group(1)) else None


def build_borrower_industry(con: duckdb.DuckDBPyConnection, log=print) -> dict:
    from soi.transform.holdings import _learn_industry_phrases

    rows = con.execute("SELECT DISTINCT cik, identifier, issuer_name, issuer_norm, industry FROM lq").fetchall()
    learned = _learn_industry_phrases([(r[0], r[1]) for r in rows if "|" not in r[1] and 20 <= len(r[1]) <= 400])
    vocab = set(INDUSTRY_VOCAB_DEFAULT) | {p for p in learned if not _NOT_INDUSTRY_RE.search(p)}
    vocab_re = _vocab_regex(vocab)
    pieces = learn_piece_phrases([(r[0], r[1], r[3]) for r in rows if "|" in r[1]])
    found = []
    for cik, ident, name, norm, tag in rows:
        phrase = industry_of(ident, name, vocab_re, pieces)
        how = "description"
        if phrase is None and tag:
            m = _MEMBER_RE.search(tag)
            if m:
                phrase, how = _norm_phrase(re.sub(r"(?<=[a-z])(?=[A-Z])", " ", m.group(1))), "tag"
                if not sector_of(phrase):
                    phrase = None
        if phrase:
            found.append((cik, norm, phrase, how))
    f = pd.DataFrame(found, columns=["cik", "issuer_norm", "phrase", "how"]).drop_duplicates()
    con.register("ind_frame", f)
    # one industry per borrower: the phrase most of its lenders use; the sector is read off the phrase
    con.execute("""
        CREATE OR REPLACE TEMP TABLE ind_votes AS
        SELECT b.borrower_id, i.phrase, count(DISTINCT i.cik) AS lenders
        FROM ind_frame i JOIN bm b USING (issuer_norm) GROUP BY 1, 2""")
    votes = con.execute("SELECT borrower_id, phrase, lenders FROM ind_votes").fetchall()
    by_b: dict[str, Counter] = defaultdict(Counter)
    for b, phrase, n in votes:
        by_b[b][phrase] += n
    out = []
    for b, c in by_b.items():
        sectors: Counter = Counter()
        for phrase, n in c.items():
            sectors[sector_of(phrase)] += n
        sector = max(sectors.items(), key=lambda kv: kv[1])[0]
        best = max((p for p in c if sector_of(p) == sector), key=lambda p: c[p])
        out.append((b, best, sector, sum(c.values()), len(sectors)))
    frame = pd.DataFrame(out, columns=["borrower_id", "industry", "sector", "n_lenders_naming_it", "n_sectors_named"])
    frame["checked_by_hand"] = False
    names = con.execute("SELECT DISTINCT borrower_id, lower(borrower_name) FROM bm").fetchall()
    corrected = filled = 0
    have = {b: i for i, b in enumerate(frame["borrower_id"])}
    add = []
    for bid, name in names:
        fix = next((sec for start, sec in SECTOR_FIXES if (name or "").startswith(start)), None)
        if fix is None:
            continue
        if bid in have:
            i = have[bid]
            corrected += frame.at[i, "sector"] != fix
            frame.at[i, "sector"] = fix
            frame.at[i, "checked_by_hand"] = True
        else:
            add.append((bid, None, fix, 0, 0, True))
            filled += 1
    if add:
        frame = pd.concat([frame, pd.DataFrame(add, columns=frame.columns)], ignore_index=True)
    log(f"  industry by hand: {corrected} borrowers corrected, {filled} filled in")
    con.register("bi_frame", frame)
    con.execute("CREATE OR REPLACE TABLE core.borrower_industry AS SELECT * FROM bi_frame")
    con.execute("""CREATE OR REPLACE TABLE core.loan_industry_source AS
                   SELECT DISTINCT cik, issuer_norm, phrase AS industry_written, how FROM ind_frame""")
    con.unregister("ind_frame")
    con.unregister("bi_frame")
    log(f"  industry: {len(vocab)} known phrases ({len(learned)} learned ahead of names, {len(pieces)} between bars); "
        f"{len(f):,} lender-borrower pairs name one; {len(out):,} borrowers have an industry")
    return {"borrowers_with_industry": len(out)}


# ---- seniority -----------------------------------------------------------------------------------

SENIORITY_OF_TYPE = {"first_lien": "first lien", "second_lien": "second lien", "subordinated": "subordinated / unsecured",
                     "structured": "structured"}
_TYPE_MEMBER_RULES = [
    ("skip", r"total|portfolio|cash|unfunded|^funded|jointventure|investmentsin|restricted"),
    ("equity", r"equity|preferred|common|warrant|stock|partnership|fund"),
    ("second lien", r"second|2nd"),
    ("subordinated / unsecured", r"subordinat|unsecured|mezz|junior"),
    ("first lien", r"first|1st|unitranche|seniorsecured(?!.*second)"),
    ("structured", r"structured|clo|collateral|assetbased|securiti"),
    ("other debt", r"debt|loan|note|bond"),
]


def classify_type_member(member: str) -> str:
    m = member.lower()
    for name, pat in _TYPE_MEMBER_RULES:
        if re.search(pat, m):
            return name
    return "skip"


def build_loan_seniority(con: duckdb.DuckDBPyConnection, log=print) -> dict:
    # the fund's own totals by type: share of its debt that is first lien
    tot = con.execute("""
        SELECT s.cik, n.ddate, regexp_extract(n.segments, '=([A-Za-z0-9_]+)\\(', 1) AS member, max(n.value) AS cost
        FROM raw.num n JOIN raw.sub s USING (adsh)
        WHERE n.tag = 'InvestmentOwnedAtCost' AND n.dimn = 1 AND n.segments LIKE 'InvestmentTypeAxis%' AND n.uom = 'USD'
          AND n.qtrs = 0 AND n.value > 0
        GROUP BY 1, 2, 3""").fetchall()
    mix: dict[tuple, Counter] = defaultdict(Counter)
    for cik, ddate, member, cost in tot:
        kind = classify_type_member(member)
        if kind not in ("skip", "equity"):
            mix[(cik, ddate)][kind] = max(mix[(cik, ddate)][kind], cost)      # "Funded ..." beside the same line: once
    fm = pd.DataFrame([(cik, d, c["first lien"] / sum(c.values())) for (cik, d), c in mix.items() if sum(c.values()) > 0],
                      columns=["cik", "period_end", "first_lien_share"])
    con.register("fm_frame", fm)
    con.execute(f"""
        CREATE OR REPLACE TEMP TABLE sen_base AS
        SELECT q.loan_id, q.period_end, q.cik, q.qtr, q.cost, q.spread, q.instrument_type, b.borrower_id,
               coalesce(g.manager, q.cik::VARCHAR) AS manager, f.first_lien_share,
               CASE q.instrument_type {' '.join(f"WHEN '{k}' THEN '{v}'" for k, v in SENIORITY_OF_TYPE.items())} END AS said
        FROM lq q JOIN bm b USING (issuer_norm) LEFT JOIN signals.bdc_manager g USING (cik)
        LEFT JOIN fm_frame f ON f.cik = q.cik AND f.period_end = q.period_end
        WHERE q.is_debt""")
    con.execute("""
        CREATE OR REPLACE TEMP TABLE sen_peer AS      -- what other managers call the loan to the same borrower at the same margin
        SELECT a.loan_id, a.period_end, mode(b.said) AS peer_said, count(*) AS n
        FROM sen_base a JOIN sen_base b ON b.borrower_id = a.borrower_id AND b.manager <> a.manager AND b.said IS NOT NULL
             AND b.spread IS NOT NULL AND abs(b.spread - a.spread) <= 0.001
             AND b.qtr BETWEEN a.qtr - INTERVAL 100 DAY AND a.qtr + INTERVAL 100 DAY
        WHERE a.said IS NULL AND a.spread IS NOT NULL
        GROUP BY 1, 2""")
    con.execute("""
        CREATE OR REPLACE TABLE core.loan_seniority AS
        SELECT s.loan_id, s.period_end,
               coalesce(s.said, p.peer_said, CASE WHEN s.first_lien_share >= 0.9 THEN 'first lien' END) AS seniority,
               CASE WHEN s.said IS NOT NULL THEN 'description' WHEN p.peer_said IS NOT NULL THEN 'another lender, same margin'
                    WHEN s.first_lien_share >= 0.9 THEN 'assumed: 90%+ of the fund is first lien' END AS seniority_source
        FROM sen_base s LEFT JOIN sen_peer p USING (loan_id, period_end)""")
    con.unregister("fm_frame")
    r = con.execute("""SELECT seniority_source, count(*), sum(q.cost) FROM core.loan_seniority s
                       JOIN lq q USING (loan_id, period_end) WHERE q.cost >= 1e6 GROUP BY 1 ORDER BY 3 DESC""").fetchall()
    log(f"  seniority ($1m+ loan-quarters, dollars): {[(k, n, round(c / 1e9)) for k, n, c in r]}")
    return {"by_source": r}


# ---- flags ---------------------------------------------------------------------------------------

BLANKET_SHARE = 0.9       # a flag on this share of a fund's loans in a quarter is a misread note, not a fact
BLANKET_MIN = 30


def build_flags_clean(con: duckdb.DuckDBPyConnection, log=print) -> dict:
    """Non-accrual and paid-in-kind flags come from footnotes and column labels. When nearly every
    loan of a fund carries one in a quarter, the text was a general note or a column heading
    (AGL Private Credit Income, June 2026: all 61 loans "non-accrual" at 100 cents; StepStone
    Private Credit: 99% "PIK" from a "Cash IR / PIK" label). Non-accrual is then cleared; paid in
    kind is kept only where the row has a PIK rate above zero."""
    con.execute(f"""
        CREATE OR REPLACE TABLE core.loan_flags_clean AS
        WITH f AS (SELECT cik, period_end, count(*) AS n, avg(nonaccrual_flag::INT) AS na, avg(pik_flag::INT) AS pik
                   FROM lq WHERE is_debt AND cost >= 1e6 GROUP BY 1, 2)
        SELECT q.loan_id, q.period_end,
               coalesce(f.n >= {BLANKET_MIN} AND f.na >= {BLANKET_SHARE}, FALSE) AS nonaccrual_blanket,
               coalesce(f.n >= {BLANKET_MIN} AND f.pik >= {BLANKET_SHARE}, FALSE) AS pik_blanket,
               q.nonaccrual_flag AND NOT coalesce(f.n >= {BLANKET_MIN} AND f.na >= {BLANKET_SHARE}, FALSE) AS nonaccrual_clean,
               CASE WHEN coalesce(f.n >= {BLANKET_MIN} AND f.pik >= {BLANKET_SHARE}, FALSE) THEN coalesce(q.pik_rate, 0) > 0
                    ELSE q.pik_flag END AS pik_clean
        FROM lq q LEFT JOIN f USING (cik, period_end)""")
    r = con.execute("""SELECT count(DISTINCT (q.cik, q.period_end)) FILTER (WHERE c.nonaccrual_blanket), sum((q.nonaccrual_flag AND NOT c.nonaccrual_clean)::INT),
                              count(DISTINCT (q.cik, q.period_end)) FILTER (WHERE c.pik_blanket), sum((q.pik_flag AND NOT c.pik_clean)::INT)
                       FROM lq q JOIN core.loan_flags_clean c USING (loan_id, period_end) WHERE q.is_debt""").fetchone()
    log(f"  flags: non-accrual cleared in {r[0]} fund-quarters ({r[1]:,} rows); paid in kind cleared in {r[2]} fund-quarters ({r[3]:,} rows)")
    return {"nonaccrual_cleared": r[1], "pik_cleared": r[3]}


# ---- everything ----------------------------------------------------------------------------------

def coverage(con: duckdb.DuckDBPyConnection) -> dict:
    """How much each clean-up covers, on loans of $1m+ in the newest full quarter."""
    last = con.execute("SELECT max(period_end) FROM (SELECT period_end FROM lq GROUP BY 1 HAVING count(DISTINCT cik) >= 100)").fetchone()[0]
    con.execute(f"""
        CREATE OR REPLACE TEMP TABLE cov AS
        SELECT q.cik, q.issuer_norm, q.cost, q.industry AS old_industry, q.instrument_type, b.borrower_id, i.sector, s.seniority,
               s.seniority_source, coalesce(g.manager, q.cik::VARCHAR) AS manager, src.how AS own_industry
        FROM lq q JOIN bm b USING (issuer_norm) LEFT JOIN core.borrower_industry i USING (borrower_id)
        LEFT JOIN core.loan_seniority s USING (loan_id, period_end) LEFT JOIN signals.bdc_manager g USING (cik)
        LEFT JOIN (SELECT cik, issuer_norm, min(how) AS how FROM core.loan_industry_source GROUP BY 1, 2) src USING (cik, issuer_norm)
        WHERE q.is_debt AND q.cost >= 1e6 AND q.period_end = DATE '{last}'""")
    def one(sql: str) -> tuple:
        return con.execute(sql).fetchone()

    names = one("SELECT count(DISTINCT issuer_norm), count(DISTINCT borrower_id) FROM cov")
    shared = one("""SELECT sum(c.cost) FILTER (WHERE o.n >= 2) / sum(c.cost), sum(c.cost) FILTER (WHERE n.n >= 2) / sum(c.cost)
                    FROM cov c JOIN (SELECT issuer_norm, count(DISTINCT manager) n FROM cov GROUP BY 1) o USING (issuer_norm)
                    JOIN (SELECT borrower_id, count(DISTINCT manager) n FROM cov GROUP BY 1) n USING (borrower_id)""")
    ind = one("""SELECT avg((old_industry IS NOT NULL AND old_industry <> '')::INT), avg((own_industry IS NOT NULL)::INT), avg((sector IS NOT NULL)::INT),
                        sum(cost) FILTER (WHERE old_industry IS NOT NULL AND old_industry <> '') / sum(cost),
                        sum(cost) FILTER (WHERE own_industry IS NOT NULL) / sum(cost), sum(cost) FILTER (WHERE sector IS NOT NULL) / sum(cost) FROM cov""")
    sen = one("""SELECT sum(cost) FILTER (WHERE instrument_type <> 'debt_other') / sum(cost), sum(cost) FILTER (WHERE seniority IS NOT NULL) / sum(cost),
                        sum(cost) FILTER (WHERE seniority_source = 'another lender, same margin') / sum(cost),
                        sum(cost) FILTER (WHERE seniority_source LIKE 'assumed%') / sum(cost) FROM cov""")
    return {"quarter": str(last), "names": names[0], "borrowers": names[1], "dollars_shared_before": shared[0], "dollars_shared_after": shared[1],
            "industry_rows_before": ind[0], "industry_rows_own_text": ind[1], "industry_rows_after": ind[2],
            "industry_dollars_before": ind[3], "industry_dollars_own_text": ind[4], "industry_dollars_after": ind[5],
            "seniority_dollars_before": sen[0], "seniority_dollars_after": sen[1], "seniority_from_peer": sen[2], "seniority_assumed": sen[3]}


def build_loan_enrich(con: duckdb.DuckDBPyConnection, log=print) -> str:
    build_borrower_map(con, log)
    build_borrower_industry(con, log)
    build_loan_seniority(con, log)
    build_flags_clean(con, log)
    con.execute("""
        CREATE OR REPLACE VIEW signals.loan_clean AS
        SELECT q.*, b.borrower_id, b.borrower_name, i.industry AS borrower_industry, i.sector, s.seniority, s.seniority_source,
               coalesce(c.nonaccrual_clean, q.nonaccrual_flag) AS nonaccrual_clean, coalesce(c.pik_clean, q.pik_flag) AS pik_clean
        FROM signals.loan_quarter q
        LEFT JOIN core.borrower_names b ON b.issuer_norm = q.issuer_norm AND b.issuer_name IS NOT DISTINCT FROM q.issuer_name
        LEFT JOIN core.borrower_industry i USING (borrower_id) LEFT JOIN core.loan_seniority s USING (loan_id, period_end)
        LEFT JOIN core.loan_flags_clean c USING (loan_id, period_end)""")
    c = coverage(con)
    log("  " + ", ".join(f"{k} {v:.3f}" if isinstance(v, float) else f"{k} {v}" for k, v in c.items()))
    return (f"loan clean-up ({c['quarter']}): {c['names']:,} names -> {c['borrowers']:,} borrowers; industry on "
            f"{c['industry_dollars_after']:.0%} of loan dollars (was {c['industry_dollars_before']:.0%}); seniority on "
            f"{c['seniority_dollars_after']:.0%} (was {c['seniority_dollars_before']:.0%})")
