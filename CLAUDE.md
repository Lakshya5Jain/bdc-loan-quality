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
uv run soi edgar                   # read 10-Q / 10-K filings straight from EDGAR when the SEC's monthly file is not out yet
uv run soi edgar --cut             # after loading bulk files: holdings of filings whose texts the bulk file cut, from the filing itself
uv run soi build holdings|loans|signals|screen|all
uv run soi prices                  # yfinance for public tickers, Tiingo for merged-away ones, + market.nav
uv run soi ixfootnotes --since 2026-06-30   # footnote links from the filings (non-accrual, PIK)
uv run soi ixfacts                 # holdings facts from the filings where bulk data misses rows
uv run soi backtest                # walk-forward backtest of BDC-level signals on public stock returns
uv run soi build lab               # strategy variants (floors, borrow cost, residual, extra inputs); needs backtest first
uv run soi build stale|forced|neighbors   # stale marks, forced-seller flags, neighbours of distress (also in build all)
uv run soi build clean             # loan clean-up beside the loan table: borrower ids, industry, seniority, flag misreads (run before loanvalue)
uv run soi build loanvalue         # loan value estimate: chance of a ten-point write-down per position (also in build all, ~1.5 min)
uv run soi build pressure          # loans under pressure: troubled / slipping / at-risk borrowers with every lender (needs clean + loanvalue)
uv run soi build study             # the loan study behind the market page: market by quarter, what goes bad, how early, sectors (also in build all)
uv run soi build fundvalue         # adjusted NAV per share from the loan estimate + its stock test; needs loanvalue and backtest first
uv run soi export-static           # every API answer as JSON under web/public/data (wiped first): the public site's data
uv run soi export-pdf              # PDFs of the overview and the three sections into web/public/data/pdf (after export-static; site must be running)
uv run soi serve                   # or: uv run uvicorn api.main:app --port 8000
npm --prefix web run dev           # http://localhost:5173
uv run pytest                      # parser unit tests + smoke tests against data/soi.duckdb
uv run ruff check src api tests
```
Set `SEC_USER_AGENT="Name email"` in `.env` (SEC requires it).
Set `TIINGO_API_KEY=...` in `.env` (free token) for prices of BDCs that no longer trade; without it
`soi prices` leaves those tickers as they are.

## Data source facts
- SEC BDC Data Sets: https://www.sec.gov/data-research/sec-markets-data/bdc-data-sets
  Files: `.../business-development-company-bdc-data-sets/{2022q4..2025q4}_bdc.zip`, then
  `{2026_01..}_bdc.zip` monthly. Named by *filing* period, not fiscal period.
- Each zip: `datasets/{sub,num,txt,tag,pre,cal,non}.tsv` plus `soi.tsv` (pivot we do not rely on).
- The monthly file with a quarter's reports appears weeks after they are filed (`2026_11` was still missing on
  6 December 2026). `soi edgar` (`ingest/edgar_direct.py`) reads each new filing's XBRL instance (`*_htm.xml`) into
  `raw.sub/num/txt` rows laid out like the bulk file, `source_file = 'edgar_direct'`; the bulk loader removes them when
  a file holding the same filing is loaded (except the holding rows of a filing with cut texts, next point). It reproduces the bulk conventions (checked on June 2026 reports in both
  forms: every row and value for OCSL, BXSL, OBDC, GBDC, MAIN, KBDC, HRZN): dates as the nearest month end, period
  length in quarters (a month is 0), per-share units as `USD`, values to four decimals, accents stripped and every
  other non-ASCII character dropped from a holding's text (an en dash leaves two spaces), footnotes joined by ` | `.
  Where the bulk file is worse the filing wins: the bulk cuts long holding texts off (this is what merges GSBD's
  rows) and doubles quotes; the direct rows do neither, and a figure printed twice keeps the footnotes of both places.
- The bulk file cuts a holding's text at 255 characters of the page's own writing ("&" counts as "&amp;", so the
  cut leaves 251-255). Schedule rows that share their first 255 characters become one holding with the cost of one
  row and the value of another: Goldman Sachs Private Credit's $175m NCWS loan carried the $0.95m value of its
  undrawn line in September 2024 and read as a collapse and a recovery. `soi edgar --cut` (`reread_cut`) reads such
  filings again (5+ holdings at 251+ characters) and takes every holding row (`InvestmentIdentifierAxis` in
  `segments`) from the filing; all other rows stay as the bulk file has them, because where a filing states a figure
  twice the two sources can pick differently (a NAV per share in one case). `raw.direct_preferred` lists the filings:
  373 of 50 funds (Goldman's funds, Varagon, Silver Point, Audax, Trinity, PennantPark, Crescent, Fidus, ...). The
  bulk loader keeps the filing's holding rows when a bulk file arrives later or is loaded again. Run it after every
  bulk load. For these filings the detail within 0.5% of the reported total went from 66% to 81%, within 3% from 88%
  to 96%; no other filing changed. Matching cut texts one by one against the filing's texts was tried first and
  counted 1,500 holdings twice (GSBD came out 2% above its total): replace the holdings as a whole.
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
- `company_tickers.json` only knows today's tickers. BDCs that traded during the data window and
  were merged away (FCRD 2023, BKCC 2024, OBDE 2025, LRFC 2025, MRCC 2026) are listed by hand in
  `FORMER_TICKERS` (`ingest/reference.py` -> `ref.former_tickers`). They stay `is_public = FALSE`, so
  screens and the live book never show them; only the backtests read them (`LISTED_SQL`), holding
  a merged-away name to its last trading day. Yahoo drops dead tickers: their prices come from Tiingo.
  First Eagle (FCRD) has prices but no per-loan tags, so it is never scored.
- A price feed's adjusted close can be wrong around a merger: `DISTRIBUTION_FIXES` (`ingest/reference.py`)
  holds corrections read from the 8-K. Monroe's final $0.60 was dated 9 April 2026 by the feed, but
  the shares carried the entitlement to the last trade (due bills), so the feed counted it twice
  (+37% instead of +22% for the last holding period); Logan Ridge's $0.47 adviser-financed payment
  to holders of record 6 May 2025 is not in the feed. The feed also repeats the last close without
  volume after a merger: those rows are dropped. Check the last weeks of any ticker added to
  `FORMER_TICKERS` (does the price fall by the distribution on its ex-date?).

## Layout
- `src/soi/ingest/` download + raw load; `transform/` holdings pivot, identifier parsing, loan linking;
  `signals/` loan flags, BDC rollups, market screen; `db.py` schema + connection; `cli.py`.
- `api/main.py` endpoints read DuckDB read-only via `api/db.py` (per-request cursor).
- The site (since December 2026) is a home page and three sections, in this order: `Pressure.tsx`
  (`/loans-under-pressure`: `/api/pressure`), `Market.tsx` (`/market`: `/api/market`) and `web/src/pages/LongShort.tsx`
  (`/long-short`, the hedge fund pitch: `/api/strategy`, `/api/lab`). The home page is the overview: a cover note
  ("The short version": six findings with their figures read from the tables, and what the site cannot tell), the
  three section cards and where the numbers come from; the user decided against a named borrower write-up. The pitch
  (page and overview) leads with the version a fund can trade, the user's choice on 7 December 2026: best fifth long,
  worst fifth short among names trading $2m+ a day (`floor_2m` in `signals.lab_variant_*`, today's book in
  `signals.lab_book_tradable`), after 0.8% a quarter of trading cost and 1-5% a year of borrow: +3.7% a quarter, up in
  12 of 16 quarters, about 15% a year before fund fees, Sharpe 1.8, worst quarter -3.3%, 3 to 7 stocks a side, and it
  lost money in two of the last three quarters (-2.5%, -3.3%, +0.9%). The every-name result (16 of 16 before costs,
  +1.9% after) is shown as the flattering version, not the headline. The page computes the yearly figures from
  `lab.periods`. The overview and the three sections have a "Download PDF" button
  (`PdfButton` in `components/Page.tsx`): the file from `soi export-pdf` (`web/public/data/pdf/<name>.pdf`, part of the
  data bundle) when it exists, else the browser's print dialog; the export prints a page again when the site's
  typefaces (loaded from a font server) had not arrived and Chrome fell back to Helvetica; `@media print` in `styles.css` lays every page out
  for A4 (no navigation, tables in full, charts scaled). Checked at 360-1440 px with a temporary page that loads each
  route in an iframe and compares `scrollWidth` with `clientWidth`: no page scrolls sideways (wide tables scroll
  inside their panel). BdcList / BdcDetail, Borrowers / BorrowerDetail, LoanDetail, Method and
  Glossary stay as look-up pages; the earlier pages (Overview, Data, Results, Book, Screener, Vintages, Scorecards,
  Watchlists, Stale marks, Neighbours, Signal tests, Status) are gone and their addresses redirect (`MOVED` in
  `main.tsx`); their API endpoints remain. The public site reads `pressure.json` and `market.json` from the data
  bundle (`soi export-static`), so a push of the new pages must go out together with a data publish. To look at a page
  without a browser tool: headless Chrome (`--headless=new --screenshot=... --window-size=1440,5000
  --virtual-time-budget=15000 http://localhost:5173/market`).
- Derived tables: `core.holdings` (one row per holding-period, subtotals/JV rows removed; see
  `core.holdings_excluded`, `core.holdings_jv`, `core.reconciliation`), `core.loans` + `core.loan_history`
  (loan_id stable across quarters), `signals.loan_quarter`, `signals.bdc_quarter`, `signals.bdc_latest`,
  `signals.migration`, `signals.borrower_marks`, `signals.bdc_generosity`, `market.prices`, `market.nav`,
  `market.screen`, `signals.bdc_fundamentals` (NII, coverage, leverage, NAV trend), `signals.bt_*` (backtest),
  `signals.study_*` (the loan study), `signals.stale_*` (lender disagreement, generosity), `signals.lab_*` (strategy variants), `signals.forced_seller*`
  (asset coverage flags), `signals.nbr_*` (neighbours of distress), `signals.lv_*` (loan value estimate), `signals.fv_*` (adjusted NAV per share and its stock test), `signals.pressure_*`
  (loans under pressure). All additive:
  the default strategy tables never change.
- Loan value estimate (`signals/loan_value.py`): a position is lender x borrower (`issuer_norm`) x lien group, tranches
  added up, cost >= $1m (the tiny undrawn lines fold into their loan). `signals.lv_predictions.drop_chance` is the chance
  the mark loses ten points within the horizon (`1y`, `6m`); `pred_change` / `pred_mark` follow from it. `fit =
  'walk-forward'` rows were scored by a model fitted only on outcomes observed by that quarter (the test); `'latest'`
  rows are the open positions. The outcome is the lender's own later mark (a position that left keeps its last mark:
  filings carry no sale price per loan). It ranks positions and lenders; the size of the write-down came out about
  half of what happened in 2025-26, so do not read `pred_change` as a level without rescaling.
  `signals.lv_public_funds` is the public-day variant summed per lender (other managers' marks of the quarter before,
  the lender's record to its previous period, fit on outcomes observed before the quarter): use it, never
  `lv_predictions`, for anything traded on a filing day.
- Loan clean-up (`transform/loan_enrich.py`, `soi build clean`), all additive: `core.borrower_names` ((issuer_norm,
  issuer_name) -> name key -> borrower_id: what the view joins on) and `core.borrower_map` (name key -> borrower_id and
  the rule that joined it; names joined when they are the same words, one of the companies a multi-company line lists,
  a dba / f/k/a alias, a rename inside one lender confirmed by a second lender, a shared word or the same terms, or a
  prefix held on the same terms; heading leftovers never join),
  `core.borrower_industry` (the industry lenders write in the description, one sector per borrower, shared by all its
  lenders), `core.loan_seniority` (description, else another manager's label at the same margin, else assumed first
  lien where the fund's own totals by type are 90%+ first lien: Blackstone, HPS), `core.loan_flags_clean`, and the
  view `signals.loan_clean`. September 2026: 8,520 names -> 7,967 borrowers; industry on 80% of loan
  dollars (was 1%); seniority on 97% (was 73%). `signals/loan_value.py` reads `signals.loan_clean` when it exists.
- A flag on nearly every loan of a fund is a misread note or column label, not a fact: AGL Private Credit Income
  showed all 61 loans as non-accrual in June 2026 (valued at 100), StepStone Private Credit 99% as PIK (a
  "Cash IR / PIK" label). `core.loan_flags_clean` clears a flag carried by 90%+ of a fund's 30+ loans (PIK is kept
  where the row has a PIK rate). One such fund made 2026 look like a wave of software defaults at borrower level.
- Industry, second lien and equity-alongside were tested as extra model inputs (`lv_test_summary` model `detail`):
  on later quarters they made the loan ranking slightly worse at both horizons, so the main model does not use them.
- Sector labels were read by hand for the 260 largest borrowers (36% of loan dollars) in December 2026: 19 corrected
  and 24 filled (`SECTOR_FIXES` in `loan_enrich.py`), and two rule mistakes found that way ("Aerospace & Defense" read
  as technology through the word "space", "Trading Companies & Distributors" as consumer) moved 627 more borrowers.
  Lenders' own boxes are often not the business (Auctane "Air Freight & Logistics", Guidehouse "Sovereign & Public
  Finance", PowerSchool "Education"): check a sector result on named borrowers.
- A borrower counts as bad when 30%+ of the dollars lenders hold in it is bad; "any one lender" picks up single-fund
  noise on loans that 20-40 funds hold. By that test software borrowers went bad at 1.5% a year in 2023-25 and 8.0%
  in 2026 (Kaseya 100 -> 68 cents in two quarters at 13 lenders, Cornerstone OnDemand 94 -> 63).
- The loans the model misses (dropped ten points while in its safer half: 17% of drops) are valued at par, first
  lien, cash-pay, low margin and widely held; software is twice its share. Two signs from the rest of the borrower's
  capital were added as the test model `capital` (some lender values some of its debt lower, any seniority; its
  equity carried below cost): pair accuracy +0.4 points at six months (better in 8 of 11 quarters) and -0.1 at one
  year (3 of 7) once the misread values were out of the data (it was +0.3 before). Not the main model.
- Loans under pressure (`signals/pressure.py`, `signals.pressure_borrowers / _holders / _lenders / _history /
  _disagreements / _disagreement_managers`): one row
  per borrower from each lender's newest report. Troubled = 30%+ of what lenders hold is below 80 cents or not paying;
  slipping = below 90 on average or down 5+ cents in six months; at risk = still 90+ (and not above 102) with a 15%+
  model chance of a ten-cent cut. Loan funds, JVs and CLOs are set aside as `vehicle`. September 2026: 527 troubled
  ($22bn), 319 slipping ($18bn), 121 at risk ($9bn). The same sorting on seven past quarters: 41% of slipping and 28%
  of at-risk borrowers were troubled within a year, against 3% of steady ones, in every quarter
  (`pressure_history`; only chances from fits that had not seen the outcome). A lender is "under pressure" when
  `signals.forced_seller` flags it; the filings cannot show that such lenders sell, the 2026 deals do (next point).
- Lenders that sold (`DEALS` in `signals/pressure.py`, kept by hand with a source each: the 8-K with the merger
  agreement or a news report; `signals.pressure_deals`, `signals.pressure_deal_test`; section 7 of the market page,
  point 5 of the overview). Each deal is set against the newest report that was public before the news. Every listed
  BDC that sold itself or about half its loans since 2023 is in the list: BlackRock Capital (BKCC, 2023), Blue Owl III
  (OBDE, 2024), Logan Ridge (LRFC, 2025), Monroe (MRCC, 2025), BlackRock TCP (48% of its loans to a Pantheon fund,
  August 2026), MidCap Financial (bought by Ares Capital at 81% of its last NAV, October 2026), Investcorp Credit (into
  BCP Investment at 90% of NAV, November 2026), plus one private fund (Goldman's PMMC II, sold at 94.75). 4 of the 7
  listed sellers had assets of 1.70x borrowings or less in that report (MRCC for ten reports in a row, TCPC, MFIC,
  ICMB below the 1.50 minimum); the 3 that had room (BKCC, OBDE, LRFC) merged into a larger fund of the same manager.
  Over every report of a listed fund since 2022: 115 showed the fund close to the limit and 12% of those were
  followed by a sale within a year, against 2% of the 759 others (reports of one fund are not independent; reports of
  the last year have had less than a year). TCP's loans below 90 cents stayed: $232m of $1,284m before the sale,
  $213m of $531m after. Every seller's stock rose on the news (`price_move`: last close before to the close of the
  second trading day): BKCC +7%, OBDE +2%, LRFC +1%, MRCC +11%, TCPC +17%, MFIC +22%, ICMB +76%. TCPC and MFIC were
  shorts of the tradable book at the time, so the pitch page lists "the weak funds are the ones that get bought" as a
  risk (`sold` in `/api/lab`). Close to the limit in the newest reports and not in a deal: BCIC, OFS, GECC. Seven sales is a
  small number: add a deal to `DEALS` when one is announced and keep the wording modest. A fund absorbing another
  (Chicago Atlantic BDC and its sister REIT, June 2026) is a buyer, not a seller. Merged-away funds are listed through
  `ref.former_tickers` (`LISTED_EVER_SQL`).
- Outside context, read on 6 December 2026 (sources linked on the home and market pages). Cedarpool read the same
  September filings (162 funds): 3.91% of debt below 80 cents, 7.40% below 90, average value 97.56; ours 3.80%, 7.03%,
  97.66. Watchlists on these filings are now sold: 9fin's (July 2026) flags loans below 90 and falling, 468 positions,
  $5.7bn; Bloomberg, Octus, PitchBook LCD, KBRA and Solve also cover BDC marks. A plain list is therefore not new; what
  is ours is the holders side by side, the same loan across managers, the tests on later quarters and the misses.
  Hercules Capital (in the long book) had a short-seller report on its marks and PIK in February 2026 (Hunterbrook):
  the pitch page says so while HTGC is a long. The health score reads a fund's own marks and cannot see that.
- The list as of the September 2025 reports, checked name by name (December 2026): of the 20 largest slipping or
  at-risk borrowers ($9.4bn), 11 were troubled or restructured within a year, 6 about the same, 3 recovered; of all
  327 flagged, half the names and 56% of the dollars. It missed half of the dollars that became troubled ($10.9bn of
  $22.6bn), three quarters of them valued 97+ at the time (Cornerstone OnDemand, Kaseya, Pluralsight). Every line of
  the 20 equals the tagged figure in the lender's filing. Two things that check found: one-word leftovers must not
  merge names ("Atlas" was four companies: a single word now needs the same loan terms at two lenders, and generic
  keys like "finco" never join), and value / cost hides a restructuring (Medallia: $1.9bn at 84 cents became
  $0.5bn at 100 after the lenders took control), so an outcome must look at the amount still lent as well.
- The current top 20 slipping / at-risk borrowers (September 2026 reports), checked the same way: all 302 lines of
  $1m+ at 74 lenders equal the tagged figures. The check again found wrong names, each now a rule: an alias must
  follow the row's own name (a garbled line joined Global Tel*Link to two other companies); `issuer_norm` itself
  merges names that keep one word (Continental Buyer / Continental Acquisition Holdings), so such names keep their
  vehicle words (`name_key`), and the same word twice counts as one ("denali denali" was two Ares borrowers); two
  one-word names are one company only on the same margin and value with the same maturity or a value below 97
  (Project Cardinal Acquisition, school meals, and Cardinal Parent, insurance software, were both S+4.50% at par;
  Spark Purchaser and Spark Buyer likewise). A line listing several companies joins the lender that names one of them
  (`entity`: Ares "Plaskolite PPC Intermediate II LLC and Plaskolite PPC Blocker LLC", Bain the first alone). Names
  that differ only in the legal form merge without proof (Falcon Buyer Inc. / LLC, not checked): look at the
  spellings of any borrower shown.
  What a vehicle name is (Snoopy Bidco, CCBlue Bidco, Confine Visual Bidco) comes from the industry heading in
  Blackstone's filing or the business description column in Ares's (not tagged: read the HTML).
- Where lenders disagree (`signals.pressure_disagreements`, one row per borrower x seniority x margin with the widest
  pair of managers; `signals.pressure_disagreement_managers`, each manager against the others). Only the same piece
  is compared: same margin, maturities that do not contradict, reports of the same date, $5m+ of face each, term loans
  only, dollars only, and on value / face amount for lines carried at 90-103% of face. Comparing value / cost per
  borrower was mostly wrong: different pieces (SonicWall first out / second out, Fortna's receivables line against its
  term loan), a loan bought second-hand (cost 39, value 35: "90 cents"), a part-drawn revolver. September 2026: 1,365
  shared pieces ($219bn face), median gap 0.6 cents, 82% within 2 cents; 66 differ by 5+ cents and 25 by 10+ (Securonix
  48 at Morgan Stanley / 73 at Blue Owl; CDK Global 52 at Blue Owl / 70 at HPS). A 5-cent gap is on 2% of steady
  pieces and about 40% of troubled or slipping ones. No manager is far from the others on average (all within a cent).
- Who was right when two managers disagreed (`signals.pressure_disagreement_test`, built by `soi build pressure`;
  first run as a scratch script in December 2026, the numbers below are from that run): 177 loans first seen 5-20 cents apart between December 2021 and September 2025, the same
  loan a year later on the managers' own later values (a loan that left keeps its last value). By count it is even:
  the lower manager right in 43%, the higher in 43%, in between 14%. By size it is not: the loans ended at 88.9 on
  average against 88.0 (lower) and 95.6 (higher), 23% ended below the lower value, and the higher manager cut 10+
  cents in 14% of cases against 2% where managers agreed (10% against 2% for loans it valued 97+); its value fell
  more than the lower manager's in 12 of 12 quarters. 10-20 cents apart (27 loans): lower right 56%, higher 19%.
  Not stable by year: the lower was right in 31% of the 2022 cases, 35% of 2023, 76% of 2024, 56% of 2025. Gaps of
  20+ cents (11 loans) are mostly different pieces and are left out.
- Misread values that are not cut texts: a value fact missing from the data, which the dash rule reads as zero
  (Ares, September 2022), or two rows under one label (Blackstone Private Credit's Alera Group, December 2025).
  `signals.loan_quarter.value_misread` marks a debt value below half of cost for one quarter, with 85+ before (or
  no quarter before) and after and the cost about unchanged (a real collapse is followed by a restructuring: the
  cost falls). Such a row has no `fair_value` / `mark` that quarter (`fair_value_filed` keeps the number) and the
  quarter after is compared with the quarter before. 120 loan-quarters ($0.9bn), after the cut texts were fixed.
  The newest quarter cannot be checked this way (a value has to come back first). Fixing both made the loan model
  rank a little better on unseen quarters (one year 77.6% -> 78.0% of pairs, six months 84.2% -> 85.0%) and left the
  backtest where it was (16 of 16 quarters, +5.03% a quarter).
- The loan study (`signals/loan_study.py`, `soi build study`, `signals.study_*`; the market page). Unit: one lender's
  debt in one borrower, $1m+. Bad = valued below 80 cents or half of it not paying; a borrower is bad at 30%+ of the
  dollars lenders hold. September 2026: of 20,678 loans healthy when first seen 2+ years ago, 43% left at full value,
  41% are still held healthy, 3.6% went bad within two years (second lien 7.1%, subordinated 10.2%, margin over 9%
  10.6%, made in 2020-21 7.5-8.6%; best tenth of managers 1.3%, worst tenth 6.2%). Before going bad the value slides
  from 99 to 89 over two years, then drops 18 cents in a quarter; 77% show a sign two quarters ahead (16% of the
  quarters of loans that never go bad); 16% give none. After going bad 57% leave at about 53 cents, 12% recover.
  72% of loan-quarters valued below 80 are still counted as paying. Borrowers going bad: 2.8% a year in 2023-25, 4.5%
  in 2026 (software 1.4% -> 6.9%). Share of loan dollars valued below 80: 2.0% in September 2025, 3.8% a year later.
- A borrower row can blend loans that sit very differently. Pluralsight "39 cents" (September 2026) is the senior
  loan from the 2024 restructuring (S+4.50%: 81-89 cents) and the junior all-PIK loan (S+7.50%: 0-5 cents), both
  labelled first lien by every lender. Read a troubled borrower by margin before quoting one number.
- Adjusted NAV per share (`signals/fund_value.py`, `signals.fv_funds`) = NAV per share x (1 + expected change of the
  scored loans in dollars / net assets). Tested December 2026 on the filings of June 2024 - March 2026: price against
  adjusted NAV ranks the names like plain price / NAV (rank correlation 0.99; the adjustment is ~2% of NAV, discounts
  run from 0.2x to 1.4x) and buying the cheap fifth lost money either way; the expected write-down alone was positive
  but weaker than the health score (`signals.fv_summary`). Price / value is ranked with every name priced on the entry
  day (`p_nav_*_day_pct`); `bt_event_universe.p_nav_pct` compares against the other names' older entry prices.
- Only trust a BDC-period when `core.reconciliation.coverage` is 0.9-1.1 or `override_note` is set (`data_ok` in signals).
- Mark-based ratios in `signals.bdc_quarter` (`pct_debt_below_*`, `debt_mark`) use loans that have
  both cost and fair value on both sides (`debt_cost_marked`, `debt_fv_marked`).
