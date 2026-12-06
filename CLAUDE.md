# BDC Loan-Quality Tracker

Track every BDC portfolio loan quarter over quarter from SEC XBRL data, roll deterioration up to a
BDC-level quality picture, and overlay stock price / NAV to find shorts and longs.

Note: the project directory name ends with a trailing space
(`.../soi (Schedule of Investments) `). Never `cd` into a hand-typed path; the shell starts here.

## Stack
- Python 3.12 via `uv` (`uv sync --extra dev`), package in `src/soi`, CLI entry `soi`.
- DuckDB single file at `data/soi.duckdb`; raw downloads under `data/raw/` (gitignored).
- FastAPI app in `api/` (`uv run soi serve` → http://127.0.0.1:8000).
- React + Vite + TS in `web/` (`npm --prefix web run dev` → http://localhost:5173, proxies `/api`).

## Commands
```
uv run soi ingest --all            # download + load all SEC BDC bulk zips
uv run soi ingest --since 2025q3   # only files at/after that name
uv run soi build holdings|loans|signals|screen|all
uv run soi prices                  # yfinance for public tickers + market.nav
uv run soi ixfootnotes --since 2026-06-30   # footnote links from the filings (non-accrual, PIK)
uv run soi ixfacts                 # holdings facts from the filings where bulk data misses rows
uv run soi backtest                # walk-forward backtest of BDC-level signals on public stock returns
uv run soi build lab               # strategy variants (floors, borrow cost, residual, extra inputs); needs backtest first
uv run soi build stale|forced|neighbors   # stale marks, forced-seller flags, neighbours of distress (also in build all)
uv run soi serve                   # or: uv run uvicorn api.main:app --port 8000
npm --prefix web run dev           # http://localhost:5173
uv run pytest                      # parser unit tests + smoke tests against data/soi.duckdb
uv run ruff check src api tests
```
Set `SEC_USER_AGENT="Name email"` in `.env` (SEC requires it).

## Data source facts
- SEC BDC Data Sets: https://www.sec.gov/data-research/sec-markets-data/bdc-data-sets
  Files: `.../business-development-company-bdc-data-sets/{2022q4..2025q4}_bdc.zip`, then
  `{2026_01..}_bdc.zip` monthly. Named by *filing* period, not fiscal period.
- Each zip: `datasets/{sub,num,txt,tag,pre,cal,non}.tsv` plus `soi.tsv` (pivot we do not rely on).
- Per-holding facts carry `InvestmentIdentifierAxis(us-gaap/YYYY)=<free text>()` in `segments`.
  Numeric tags in `num.tsv`; dates (maturity, acquisition) in `txt.tsv`.
- Non-accrual / PIK / amendment info is in the `footnote` column of `num.tsv`.
- ~13 public filers (HRZN, KBDC, OXSQ, PFX, PSBD, SAR, SuRo/NSLR, TPVG to 2025, PIAC, EQS, SLRC and
  TCPC early on) tag holdings as explicit axis-member combinations (issuer member x type member x
  industry member) with no `InvestmentIdentifierAxis`; `holdings.py` builds those rows from the
  leaf member sets (`src = 'member'` / `'member_fill'`).
- `num.tsv` carries facts in EUR/GBP/SEK etc. next to the USD fact (TSLX); only `uom = 'USD'` counts.
- Reported totals may only exist as `InvestmentsFairValueDisclosure`, a `TotalInvestmentsMember`
  fact, or the sum over an affiliation / ownership axis; `core.reconciliation.total_source` says which.
  `_pick_total` never takes a candidate above total assets when another fits, prefers a value two
  sources agree on, then a tagged total that equals part of an axis (the other members overlap:
  "affiliated" beside "controlled affiliated", "non-accrual" beside "debt"), then a tagged total
  over an axis sum; a member that includes cash equivalents comes last.
- A joint venture's own portfolio is printed in the notes in the layout of the BDC's schedule and
  tagged on the same axis (MSDL's Capstone Lending since Q1 2026, Blackstone Private Credit's
  Emerald / Verdelite JVs, Franklin BSP, North Haven PIF). Fair value / `InvestmentOwnedPercentOfNetAssets`
  is the net-asset base a row was written against: rows sharing another base are excluded as
  `jv_portfolio` (R7d, `_other_base_rows`) and copied to `core.holdings_jv`; rows on the BDC's own
  base that look like an instrument are never dropped by the group search.
- Lines that repeat the schedule (affiliate-table issuer lines, issuer totals among built member
  rows, a note's rounded figure) are matched to the detail by amount and loose name and excluded as
  `issuer_sum` (R7c). Headings that equal the sum of all rows under them go as `heading_subtotal`
  (R8c; KBDC's 2025 industry rows carry principal and the filer drops separators).
- The same JV schedule may carry the JV's name in some quarters only (CION: "CION/EagleTree, ..."):
  rows named after an entity the BDC holds go as `jv_portfolio` (R7e); the same loans without the
  name in other quarters are found by their text (`jv_core_hits`) and offered to the search as
  group `jv_known`, which it drops in preference to anything else.
- FS KKR and its sister funds list loans at full commitment and net the unfunded part per category
  ("Unfunded...Member" beside "Funded...Member"): the detail is compared with the reported total
  plus those members (`total_source` ends in "+ unfunded commitments netted per category").
- One position on two labels: a filer tags fair value with last quarter's label and cost / par
  with this quarter's (MidCap, Sixth Street, Main Street, FS KKR). R1b merges the pair
  (`split_fact_twin`) when the labels differ only in numbers or a parenthetical.
- Undrawn commitment lines (par, no cost, no value; NMFC, PFLT, PNNT) go as `unfunded_commitment`
  (R2d); "Sub Total" anywhere and lines made only of category words go as `total_row` (R4b, R4c).
- The group search (R9, `_choose_cluster_drops`, inputs in `core.holdings_clusters`, rows in
  `core.holdings_cluster_rows`) is the fallback for what the rules above miss. It fits the reported
  total, so a perfect coverage does not prove the right rows were kept: check row counts quarter
  over quarter (a schedule does not halve for one quarter) before trusting a BDC-period that it
  touched. Groups of rows that look like instruments (`no_footnote`, `no_principal_or_shares`,
  `no_cost_inst`, `words:`, `shape:`, `custom:`) are protected: the search keeps them when
  dropping only heading-like groups lands within 3% of the total, unless dropping exactly one
  group lands within 0.05%.
- Cost under a filer-made tag ("Cost" at Saratoga 2023-24, "nvestmentOwnedCost" /
  "InvestmentAtAmortizedCost" at PhenixFIN, "InvestmentOwnedAtCostCredit" in MidCap's 10-K for
  March 2023) is read as cost when no standard cost tag is on the holding (`CUSTOM_COST_RE`).
  PhenixFIN did not tag cost at all in several 2023 quarters: those have no marks.
- A row with cost and no fair value fact is a dash in the schedule. If the detail already adds up
  to the reported total it is a zero (written-off loan: fair value 0, mark 0); if the detail is
  short by about that cost the fact is missing from the data set and the row stays unmarked. A
  block of such rows (>= 50 and half the filing-period) is another table (`cost_only_schedule`:
  Saratoga's CLO loans in two 2022 10-Qs).
- Instrument typing (`parse_identifier.py`, final CASE in `holdings.py`): an interest in a joint
  venture or fund is `fund` and not debt unless the row has par, a rate and a maturity (FS KKR's
  $2bn Credit Opportunities Partners JV was a "loan below 90" for three years); loan words inside
  a vehicle's name ("Senior Loan Fund", "Senior Loan Program") do not type the row; in
  "Issuer, Type | Industry" (FS KKR 2026) the type follows the name; a row with no type words, no
  rate, no maturity and worth 30% more than cost is `equity_other`. Saratoga's member rows of
  2022-24 carry no type at all and share counts in the par column: equity there still counts as
  debt unless marked 30% above cost.
- The bulk data set drops 8-12% of GSBD's rows every quarter since 2025 (they are in the filing's
  inline XBRL). `soi ixfacts` reads facts from the filing for filings whose coverage is 50-97%
  (`raw.ix_facts`); `holdings.py` uses them instead of the bulk facts when they list more holdings,
  or the same holdings with more fair value that lands closer to the reported total (Gladstone
  Capital and Crescent Capital 2025-26, fetched with `soi ixfacts --hi 0.994 --since 2025-06-30`).
- One identifier per issuer with the tranches told apart on `InvestmentTypeAxis` and the issuer's
  total on the identifier alone (MidCap's 10-KT for December 2022: March 2022 came out at 205%):
  such a filing-period is in `split_mode` and the type member becomes part of the identifier
  ("Lash OpCo, LLC | First Lien Secured Debt Revolver"); the bare identifier goes with R6.
- Affiliate-table lines repeat a holding without cost. Same issuer: `fv_only_twin` (R2c). Under the
  company's old name ("Johnson Downie Opco" for Main Street's CenterPeak, "Red Dog" for Capital
  Southwest's Kindred Pet): R2c', when the issuer has no row with cost and the fair value equals a
  complete row's to the dollar (not a multiple of $100k: ARCC reports in $0.1m). R1b never merges
  a fair-value-only line that repeats a complete row of the same issuer.
- A prior-period date whose rows carry no cost, in a filing whose own schedule does, is the
  roll-forward of control / affiliate investments and not a period (Main Street, June 2022).
- Rows that only add a number to another row's identifier ("... Maturity 11/01/28 Two") are its
  sibling tranches, not rows under a heading (Goldman Sachs BDC). A row with par and a rate is
  never a `total_token` row ("Total Vision LLC", "Total Safety U.S. Inc." are borrowers).
- The group search stays out when the detail is within 2% of the reported total, except for one
  group of non-instrument lines whose removal lands within 0.05% (cash equivalents at Morgan
  Stanley Direct Lending and Blackstone Secured Lending, cost-less note lines at Blue Owl).
- Rows of a dropped note schedule that sit outside its group (WhiteHorse's joint venture: three
  loans without par or the venture's tags) move to it when their issuer appears in the schedule
  and in none of the BDC's regular rows, the detail was off by more than 0.5% and then lands
  within 0.15%. Closer alone is not enough: a BDC's own equity beside its loan fund's loan to
  the same company is common (PennantPark).
- Thousandfold unit errors (`core.holdings_unit_fixes`): by fair value / par, by a row larger
  than the total, and, in a filing-period with three such rows, by cost or fair value against the
  same identifier at another date (Runway Growth, June 2025: a $48k warrant tagged as $48m).
- The bulk data writes en/em dashes as hyphens; inline-XBRL text is normalised the same way.
- Untagged industry names sit between the category heads and the issuer for some filers (Trinity):
  `_learn_industry_phrases` in `holdings.py` learns a phrase that precedes >= 3 issuers of one BDC.
- Amendments (10-K/A, 10-Q/A) and 10-Q prior-year-end comparatives duplicate periods; dedupe per
  (cik, period_end) preferring the filing whose detail reconciles, then the filing's own period,
  then the latest `filed`. Prior-period dates with < 25% of the BDC's usual row count are
  affiliate roll-forward tables and are dropped (`core.period_source`).
- BDC master list: business-development-company-YYYY.csv; CIK→ticker: company_tickers.json.

## Layout
- `src/soi/ingest/` download + raw load; `transform/` holdings pivot, identifier parsing, loan linking;
  `signals/` loan flags, BDC rollups, market screen; `db.py` schema + connection; `cli.py`.
- `api/main.py` endpoints read DuckDB read-only via `api/db.py` (per-request cursor);
  `web/src/pages` Screener, BdcList, BdcDetail, LoanDetail, Borrowers, BorrowerDetail, Status.
- Derived tables: `core.holdings` (one row per holding-period, subtotals/JV rows removed; see
  `core.holdings_excluded`, `core.holdings_jv`, `core.reconciliation`), `core.loans` + `core.loan_history`
  (loan_id stable across quarters), `signals.loan_quarter`, `signals.bdc_quarter`, `signals.bdc_latest`,
  `signals.migration`, `signals.borrower_marks`, `signals.bdc_generosity`, `market.prices`, `market.nav`,
  `market.screen`, `signals.bdc_fundamentals` (NII, coverage, leverage, NAV trend), `signals.bt_*` (backtest),
  `signals.stale_*` (lender disagreement, generosity), `signals.lab_*` (strategy variants), `signals.forced_seller*`
  (asset coverage flags), `signals.nbr_*` (neighbours of distress). All additive: the default strategy tables never change.
- Only trust a BDC-period when `core.reconciliation.coverage` is 0.9-1.1 or `override_note` is set (`data_ok` in signals).
- Mark-based ratios in `signals.bdc_quarter` (`pct_debt_below_*`, `debt_mark`) use loans that have
  both cost and fair value on both sides (`debt_cost_marked`, `debt_fv_marked`).
