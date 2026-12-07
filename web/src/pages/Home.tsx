import { Link } from 'react-router-dom'
import { PageHeader, Section } from '../components/Page'
import Stat from '../components/Stat'
import { useApi } from '../lib/api'
import { pct, quarterLabel, signedPct, titleCase, usd } from '../lib/format'

type Strategy = { summary: { n_quarters: number; quarters_won: number; mean_spread: number | null; latest_period: string } }
type Deal = {
  cik: number; lender: string; ticker: string | null; announced: string; kind: string; what: string; source: string; url: string
  price_to_nav: number | null; as_of: string; coverage: number | null; reports_near: number
  below_90: number | null; below_90_year_before: number | null
  book_before: number | null; below_90_before: number | null; book_after: number | null; below_90_after: number | null
}
type DealTest = { row_order: number; qtr: string; funds: number; sold: number; sold_names: string | null; bought_names: string | null; names: string | null }
type Pressure = {
  summary: { latest_period: string; funds: number; borrowers: number; lent: number }
  groups: { status: string; borrowers: number; lent: number }[]
  deals?: Deal[]; deal_test?: DealTest[]
}
type Market = { facts: Record<string, { value: number }>; quarters: { qtr: string; below_80: number }[] }

const day = (d: string) => new Date(d).toLocaleDateString('en-GB', { day: 'numeric', month: 'short', year: 'numeric', timeZone: 'UTC' })
const Source = ({ href, children }: { href: string; children: string }) => <a href={href} target="_blank" rel="noreferrer">{children}</a>

export default function Home() {
  const strat = useApi<Strategy>('/api/strategy')
  const press = useApi<Pressure>('/api/pressure')
  const market = useApi<Market>('/api/market')
  const s = strat.data?.summary
  const p = press.data
  const f = market.data?.facts
  const q = market.data?.quarters
  const now = q?.[q.length - 1]
  const yearAgo = q?.[Math.max(q.length - 5, 0)]
  const group = (k: string) => p?.groups.find((g) => g.status === k)
  const year = f ? Math.round(f.newest_year.value) : null
  const deals = p?.deals ?? []
  const near = p?.deal_test?.find((t) => t.row_order === 0)
  const others = p?.deal_test?.find((t) => t.row_order === 1)
  return (
    <div>
      <PageHeader eyebrow="BDC loan book" title="Private credit, loan by loan"
        lede="Business development companies (BDCs) lend to private companies and must publish what every loan is worth, every quarter. Nowhere else can private credit be seen loan by loan. This site reads all of those filings, about 200 funds, and turns them into three things: a list of the loans that are not doing well with every fund that holds them, a picture of the private credit market, and a long / short stock pitch." />

      {p && (
        <div className="stats">
          <Stat k="Funds" v={p.summary.funds} d="with a recent report, listed and private" />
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
          <p>What the filings say about the whole market: how much is in trouble, which kinds of loans go bad, how early it shows, and which sectors are turning.</p>
          <span className="big">{f && year ? `Borrowers going bad: ${pct(f.bad_rate_before.value)} a year before ${year}, ${pct(f.bad_rate_newest_year.value)} in ${year}` : ' '}</span>
          <span className="go">Read the analysis →</span>
        </Link>
        <Link className="card" to="/long-short">
          <span className="n">3 · For hedge funds</span>
          <h3>Long / short pitch</h3>
          <p>Rank the listed BDCs by how healthy their loan books are. Own the healthiest fifth, short the sickest fifth, hold until the next report.</p>
          <span className="big">{s ? `${s.quarters_won} of ${s.n_quarters} quarters positive · ${signedPct(s.mean_spread)} a quarter before costs` : ' '}</span>
          <span className="go">Read the pitch →</span>
        </Link>
      </div>

      <Section title="Why it matters now">
        <div className="findings">
          {now && yearAgo && (
            <div className="finding">
              <div className="v">{pct(now.below_80)}</div>
              <div className="t">of loan dollars are valued below 80 cents by their own lenders, against {pct(yearAgo.below_80)} a year earlier</div>
            </div>
          )}
          <div className="finding">
            <div className="v">$12.7bn</div>
            <div className="t">was taken out of non-traded BDCs by their investors in the first half of 2026 (<Source href="https://www.investmentnews.com/alternatives/after-a-tough-year-are-private-credit-funds-and-bdcs-in-line-for-a-comeback-in-2027/269075">InvestmentNews, 18 November 2026</Source>)</div>
          </div>
          {near && others && (
            <div className="finding">
              <div className="v">{near.sold} of {near.funds}</div>
              <div className="t">listed funds that were close to their borrowing limit in the {quarterLabel(near.qtr)} reports have since sold themselves or half their loans. Of the other {others.funds}: {others.sold === 0 ? 'none' : others.sold}</div>
            </div>
          )}
        </div>
        <div className="prose">
          <p>Funds are being sold, loan books are changing hands at a discount and investors are asking for their money back. Each of those decisions rests on what the loans are worth, and the only public record of that is the loan list each BDC files.</p>
        </div>
      </Section>

      {deals.length > 0 && (
        <Section title="What happened next: the funds that sold" meta="deals reported since the spring">
          <div className="prose">
            <p>A BDC must keep assets of at least $1.50 for every $1 it borrows. A fund close to that line while its loans are being marked down has few ways out: sell loans, raise money, or find a buyer. The filings cannot say which funds will. This year's deals can be set against what each fund's last report said <i>before</i> the news.</p>
          </div>
          <div className="panel">
            <div className="tablewrap">
              <table className="grid">
                <thead>
                  <tr>
                    <th className="l">Fund</th><th className="l">What happened</th>
                    <th title="The newest report that was public before the news">Last report before</th>
                    <th title="Net assets plus borrowings, divided by borrowings, from the balance sheet in that report. The legal minimum is 1.50.">Assets per $1 borrowed</th>
                    <th title="Share of its loans, at cost, valued below 90 cents: a year before that report, and in it">Loans below 90 cents</th>
                  </tr>
                </thead>
                <tbody>
                  {deals.map((d) => (
                    <tr key={d.cik}>
                      <td className="l"><Link to={`/bdcs/${d.cik}`}><b>{titleCase(d.lender)}</b></Link>{d.ticker && <span className="muted"> · {d.ticker}</span>}<span className="sub2">{day(d.announced)}</span></td>
                      <td className="l" style={{ whiteSpace: 'normal', minWidth: 300, maxWidth: 520 }}>
                        {d.what}.{d.price_to_nav != null && <> That is {pct(d.price_to_nav, 0)} of the net asset value in its last report.</>}
                        {d.book_after != null && d.book_before != null && d.book_after < 0.75 * d.book_before && <> The loans valued below 90 cents stayed: {usd(d.below_90_before)} of {usd(d.book_before)} before the sale, {usd(d.below_90_after)} of {usd(d.book_after)} after.</>}
                        {' '}<span className="muted">(<Source href={d.url}>{d.source}</Source>)</span>
                      </td>
                      <td>{quarterLabel(d.as_of)}</td>
                      <td>{d.coverage == null ? <span className="muted">not in the filing</span> : (
                        <><b className={d.coverage < 1.5 ? 'neg' : d.coverage <= 1.7 ? 'warn' : ''}>{d.coverage.toFixed(2)}</b>
                          <span className="sub2">{d.coverage < 1.5 ? 'below the minimum' : d.coverage <= 1.7 ? 'close to the limit' : ''}{d.reports_near > 1 ? `, ${d.reports_near} reports in a row` : ''}</span></>
                      )}</td>
                      <td>{pct(d.below_90_year_before)} → <b>{pct(d.below_90)}</b></td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
          {near && others && (
            <p className="note">In the {quarterLabel(near.qtr)} reports {near.funds} listed funds had assets of 1.70 times their borrowings or less ({near.names}). Since then {near.sold} of them ({near.sold_names}) sold themselves or about half their loans{near.bought_names ? `, and ${near.bought_names} is the buyer in one of those deals` : ''}. Of the {others.funds} other listed funds {others.sold === 0 ? 'none sold' : `${others.sold} sold`}{others.bought_names ? ` (${others.bought_names} was a buyer)` : ''}. A handful of deals is an illustration, not a test, and the list was put together from news reports on 6 December 2026, so it may be incomplete.</p>
          )}
        </Section>
      )}

      <Section title="Where the numbers come from">
        <div className="prose">
          <p>Everything here comes from the schedule of investments each fund files with the SEC, plus public stock prices. A fund's loans are only used when they add up to the total the fund itself reports. Values are the lenders' own: a loan "valued at 86" means the fund carries it at 86 cents for every dollar it lent.</p>
          <p><b>Others read these filings too.</b> Data firms sell watchlists built on them: 9fin's, launched in July 2026, flags loans valued below 90 cents and falling (468 positions, $5.7bn at launch; <Source href="https://www.prnewswire.com/news-releases/9fin-launches-comprehensive-bdc-watchlist-and-identifies-5-7-billion-of-loans-held-by-bdcs-at-risk-302827608.html">its release</Source>). What this site adds: every holder of a borrower side by side, the same loan compared across managers, each list tested against what happened afterwards, and what it missed.</p>
          <p>You can look up <Link to="/bdcs">any fund</Link> or <Link to="/borrowers">any borrower</Link> and follow a single loan across quarters and across lenders. <Link to="/methods">How it is built</Link> explains every step.</p>
        </div>
      </Section>
    </div>
  )
}
