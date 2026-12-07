import { Link } from 'react-router-dom'
import { PageHeader, Section } from '../components/Page'
import Stat from '../components/Stat'
import { useApi } from '../lib/api'
import { pct, signedPct, usd } from '../lib/format'

type Strategy = { summary: { n_quarters: number; quarters_won: number; mean_spread: number | null; latest_period: string } }
type Variant = { variant: string; n_quarters: number; mean_net: number; quarters_won_net: number }
type Lab = { variants: Variant[]; periods: { variant: string; n_side: number; spread_net: number }[] }
type Pressure = {
  summary: { latest_period: string; funds: number; borrowers: number; lent: number; apart_5: number; reports_latest?: number; reports_trusted?: number }
  groups: { status: string; borrowers: number; lent: number }[]
  history: { status: string; troubled_within_a_year: number }[]
  test: { row_order: number; n: number; higher_cut_10: number; agreed_cut_10: number }[]
  deals?: { traded: boolean }[]
  deal_test?: { row_order: number; rate: number; sellers: number }[]
}
type Market = {
  facts: Record<string, { value: number }>
  quarters: { qtr: string; below_80: number }[]
  sector_years: { sector: string; year: number; rate_a_year: number }[]
}

const Source = ({ href, children }: { href: string; children: string }) => <a href={href} target="_blank" rel="noreferrer">{children}</a>
const Jump = ({ to, children }: { to: string; children: string }) => <Link className="jump" to={to}>{children} →</Link>

export default function Home() {
  const strat = useApi<Strategy>('/api/strategy')
  const lab = useApi<Lab>('/api/lab')
  const press = useApi<Pressure>('/api/pressure')
  const market = useApi<Market>('/api/market')
  const s = strat.data?.summary
  const p = press.data
  const m = market.data
  const f = m?.facts
  const now = m?.quarters[m.quarters.length - 1]
  const yearAgo = m?.quarters[Math.max(m.quarters.length - 5, 0)]
  const year = f ? Math.round(f.newest_year.value) : null
  const group = (k: string) => p?.groups.find((g) => g.status === k)
  const hist = (k: string) => p?.history.find((h) => h.status === k)?.troubled_within_a_year
  const t0 = p?.test.find((t) => t.row_order === 0)
  const near = p?.deal_test?.find((t) => t.row_order === 0)
  const other = p?.deal_test?.find((t) => t.row_order === 1)
  const listedSold = (p?.deals ?? []).filter((d) => d.traded).length
  const v2m = lab.data?.variants.find((v) => v.variant === 'floor_2m')
  // the tradable version of the pitch, quarter by quarter: how many stocks a side, and the last three quarters
  const tq = (lab.data?.periods ?? []).filter((x) => x.variant === 'floor_2m')
  const lostLately = tq.slice(-3).filter((x) => x.spread_net < 0).length
  // software borrowers going bad: the average of the earlier years against the newest
  const soft = (m?.sector_years ?? []).filter((r) => r.sector === 'Software')
  const softBefore = soft.filter((r) => year != null && r.year < year)
  const softAvg = softBefore.length ? softBefore.reduce((a, r) => a + r.rate_a_year, 0) / softBefore.length : null
  const softNow = soft.find((r) => r.year === year)?.rate_a_year

  return (
    <div>
      <PageHeader eyebrow="Overview" title="Private credit, loan by loan" pdf="overview"
        lede="Business development companies (BDCs) lend to private companies and must publish what every loan is worth, every quarter. Nowhere else can private credit be seen loan by loan. This site reads all of those filings and turns them into a list of the loans that are not doing well, a picture of the market, and a stock pitch." />

      <div className="cover">
        <div className="cover-head">The elevator version</div>
        <p>Private credit is hard to see. The loans are made privately and valued by the lenders themselves. BDCs are the exception: each must file every loan it holds, and what it thinks the loan is worth, every quarter. This site reads all of those filings{p && <> ({p.summary.funds} funds, {p.summary.borrowers.toLocaleString()} borrowers, {usd(p.summary.lent)} of loans)</>}, checks each fund's loans against the total the fund itself reports, and follows every loan across quarters and across lenders.</p>
        <p><b>Why now.</b> 2026 has been a hard year for private credit. In its first half investors asked for $12.7bn back from non-traded BDCs, the funds that are not listed on an exchange and can only be left by asking the fund for your money (<Source href="https://www.investmentnews.com/alternatives/after-a-tough-year-are-private-credit-funds-and-bdcs-in-line-for-a-comeback-in-2027/269075">InvestmentNews, 18 November 2026</Source>). Listed funds have been sold, and loan books have changed hands at a discount. Each of those decisions turns on what the loans are worth.</p>

        <h3>What the filings show</h3>
        <ol className="cover-list">
          {now && yearAgo && f && (
            <li><b>{now.below_80 > yearAgo.below_80 ? 'More loans are in trouble than a year ago' : 'Fewer loans are in trouble than a year ago'}, and the usual label hides it.</b> {pct(now.below_80)} of loan dollars are now valued below 80 cents on the dollar by the lenders that made them, against {pct(yearAgo.below_80)} a year earlier. A value that low means the lender expects to lose money on the loan. {pct(f.below_80_still_paying.value, 0)} of the loans valued that low are still counted as paying. <Jump to="/market">The market</Jump></li>
          )}
          {f && (
            <li><b>Most loans that go bad warn first. The costly ones do not.</b> {pct(f.sign_2q_before.value, 0)} showed a sign two quarters ahead; {pct(f.no_warning.value, 0)} gave none.{softAvg != null && softNow != null && year && <> Software borrowers went bad at {pct(softAvg)} a year before {year} and at {pct(softNow)} in {year}, many of them from values near 100.</>} <Jump to="/market">The market</Jump></li>
          )}
          {p && t0 && (
            <li><b>Two managers often value the same loan differently, and the higher value tends to give way.</b> {p.summary.apart_5} loans held by two or more managers are valued 5 cents or more apart today. In {t0.n} past cases the higher manager cut its value by 10 cents or more within a year {pct(t0.higher_cut_10, 0)} of the time, against {pct(t0.agreed_cut_10, 0)} where managers agreed. <Jump to="/loans-under-pressure">Loans under pressure</Jump></li>
          )}
          {hist('slipping') != null && hist('steady') != null && (
            <li><b>A list of slipping borrowers works, and still misses a lot.</b> {pct(hist('slipping'), 0)} of the borrowers flagged as slipping in past quarters were troubled within a year, against {pct(hist('steady'), 0)} of steady ones. Checked by hand on the September 2025 list, it also missed about half of the dollars that later went bad. <Jump to="/loans-under-pressure">Loans under pressure</Jump></li>
          )}
          {near && other && listedSold > 0 && (
            <li><b>Funds that run out of borrowing room end up selling.</b> A BDC borrows money to make more loans, and the law caps how much it may borrow against its assets. When its loans are marked down, a fund near the cap has to raise cash: it sells loans to another investor, or it sells itself to a bigger manager. Of the {listedSold} listed BDCs that did one or the other since 2023, {near.sellers} were close to the cap in their last report before the news. A report showing a fund that close was followed by a sale within a year {pct(near.rate, 0)} of the time, against {pct(other.rate, 0)} otherwise. <Jump to="/market">The market, section 7</Jump></li>
          )}
          {v2m && tq.length > 0 && (
            <li><b>For the stocks, a modest edge in names a fund can trade.</b> Own the fifth of listed BDCs with the healthiest loan books and short the sickest fifth, using only stocks that trade $2m or more a day. After trading and borrowing costs that made {signedPct(v2m.mean_net)} a quarter, up in {v2m.quarters_won_net} of {v2m.n_quarters} quarters. It holds only {Math.min(...tq.map((x) => x.n_side))} to {Math.max(...tq.map((x) => x.n_side))} stocks a side and {lostLately > 0 ? `lost money in ${lostLately} of the last three quarters` : 'made money in each of the last three quarters'}, so it is a small strategy with a short record. Most of the edge is one fact: a fund whose NAV has been falling tends to keep falling. <Jump to="/long-short">The pitch</Jump></li>
          )}
        </ol>

        <h3>What it cannot tell you</h3>
        <p>Values are the lenders' own estimates: private loans do not trade. The history starts in late 2022, which is one credit cycle{year ? <>, with {year} its first hard year</> : null}. BDCs are a large part of private credit, not all of it. Where a result rests on few cases, the page says so.</p>
        <p className="sign">Laksh Jain · <a href="mailto:ljain@princeton.edu">ljain@princeton.edu</a></p>
      </div>

      {p && (
        <div className="stats">
          <Stat k="Funds" v={p.summary.funds} d={`with a recent report${f ? `; ${Math.round(f.funds.value)} have filed since 2022` : ''}`} />
          <Stat k="Borrowers" v={p.summary.borrowers.toLocaleString()} d="private companies they lend to" />
          <Stat k="Loans" v={usd(p.summary.lent)} d="what the funds have lent, at cost" />
          <Stat k="Latest reports" v={p.summary.latest_period} d="read from the filings themselves" />
        </div>
      )}

      <div className="cards">
        <Link className="card" to="/loans-under-pressure">
          <span className="n">1 · The list</span>
          <h3>Loans under pressure</h3>
          <p>The borrowers that lenders are marking down or that have stopped paying, with every fund that holds them, what each fund says the loan is worth, and where two managers value the same loan differently.</p>
          <span className="big">{p ? `${group('troubled')?.borrowers ?? 0} troubled · ${group('slipping')?.borrowers ?? 0} slipping · ${group('at risk')?.borrowers ?? 0} at risk` : ' '}</span>
          <span className="go">See the list →</span>
        </Link>
        <Link className="card" to="/market">
          <span className="n">2 · The market</span>
          <h3>Private credit market</h3>
          <p>What the filings say about the whole market: how much is in trouble, which kinds of loans go bad, how early it shows, which sectors are turning, and which funds have had to sell.</p>
          <span className="big">{f && year ? `Borrowers going bad: ${pct(f.bad_rate_before.value)} a year before ${year}, ${pct(f.bad_rate_newest_year.value)} in ${year}` : ' '}</span>
          <span className="go">Read the analysis →</span>
        </Link>
        <Link className="card" to="/long-short">
          <span className="n">3 · For hedge funds</span>
          <h3>Long / short pitch</h3>
          <p>Rank the listed BDCs by how healthy their loan books are. Own the healthiest fifth, short the sickest fifth, in stocks large enough to trade, and hold until the next report.</p>
          <span className="big">{v2m ? `${signedPct(v2m.mean_net)} a quarter after costs · up in ${v2m.quarters_won_net} of ${v2m.n_quarters} quarters` : s ? `${signedPct(s.mean_spread)} a quarter before costs` : ' '}</span>
          <span className="go">Read the pitch →</span>
        </Link>
      </div>

      <Section title="Where the numbers come from">
        <div className="prose">
          <p>Everything here comes from the schedule of investments each fund files with the SEC, plus public stock prices. Values are the lenders' own: a loan "valued at 86" means the fund carries it at 86 cents for every dollar it lent.</p>
          <p><b>A check on our own reading.</b> Every filing gives a list of loans and a total. We add up the loans we read and compare the sum with the fund's total. If the two do not agree, we have misread something, so that fund's quarter is left out rather than guessed.{p?.summary.reports_latest ? <> For the latest quarter {p.summary.reports_trusted} of {p.summary.reports_latest} funds pass.</> : null}</p>
          <p><b>A check from outside.</b> Cedarpool, a research firm, read the same September filings on its own and its totals match the ones here to within a few tenths of a percent. The <Link to="/market">market page</Link> gives both sets of figures.</p>
          <p><b>Others read these filings too.</b> Data firms sell watchlists built on them: 9fin's, launched in July 2026, flags loans valued below 90 cents and falling (468 positions, $5.7bn at launch; <Source href="https://www.prnewswire.com/news-releases/9fin-launches-comprehensive-bdc-watchlist-and-identifies-5-7-billion-of-loans-held-by-bdcs-at-risk-302827608.html">its release</Source>). What this site adds: every holder of a borrower side by side, the same loan compared across managers, each list tested against what happened afterwards, and what it missed.</p>
          <p>You can look up <Link to="/bdcs">any fund</Link> or <Link to="/borrowers">any borrower</Link> and follow a single loan across quarters and across lenders. <Link to="/methods">How it is built</Link> explains every step. This overview and each of the three sections can be saved with the "Download PDF" button at the top of the page.</p>
        </div>
      </Section>
    </div>
  )
}
