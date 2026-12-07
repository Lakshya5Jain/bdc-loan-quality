import { Link } from 'react-router-dom'
import { PageHeader, Section } from '../components/Page'
import Stat from '../components/Stat'
import { useApi } from '../lib/api'
import { pct, signedPct, usd } from '../lib/format'

type Strategy = { summary: { n_quarters: number; quarters_won: number; mean_spread: number | null; latest_period: string } }
type Pressure = {
  summary: { latest_period: string; funds: number; borrowers: number; lent: number }
  groups: { status: string; borrowers: number; lent: number }[]
}
type Market = { facts: Record<string, { value: number }> }

export default function Home() {
  const strat = useApi<Strategy>('/api/strategy')
  const press = useApi<Pressure>('/api/pressure')
  const market = useApi<Market>('/api/market')
  const s = strat.data?.summary
  const p = press.data
  const f = market.data?.facts
  const group = (k: string) => p?.groups.find((g) => g.status === k)
  const year = f ? Math.round(f.newest_year.value) : null
  return (
    <div>
      <PageHeader eyebrow="BDC loan book" title="Private credit, loan by loan"
        lede="Business development companies (BDCs) lend to private companies and must publish what every loan is worth, every quarter. This site reads all of those filings, about 200 funds, and turns them into three things: a long / short stock pitch, a list of the loans that are not doing well, and a picture of the private credit market." />

      {p && (
        <div className="stats">
          <Stat k="Funds" v={p.summary.funds} d="with a recent report, listed and private" />
          <Stat k="Borrowers" v={p.summary.borrowers.toLocaleString()} d="private companies they lend to" />
          <Stat k="Loans" v={usd(p.summary.lent)} d="what the funds have lent, at cost" />
          <Stat k="Latest reports" v={p.summary.latest_period} d="read from the filings themselves" />
        </div>
      )}

      <div className="cards">
        <Link className="card" to="/long-short">
          <span className="n">1 · For hedge funds</span>
          <h3>Long / short pitch</h3>
          <p>Rank the listed BDCs by how healthy their loan books are. Own the healthiest fifth, short the sickest fifth, hold until the next report.</p>
          <span className="big">{s ? `${s.quarters_won} of ${s.n_quarters} quarters positive · ${signedPct(s.mean_spread)} a quarter before costs` : ' '}</span>
          <span className="go">Read the pitch →</span>
        </Link>
        <Link className="card" to="/loans-under-pressure">
          <span className="n">2 · The list</span>
          <h3>Loans under pressure</h3>
          <p>The borrowers that lenders are marking down or that have stopped paying, with every fund that holds them and what each fund says the loan is worth.</p>
          <span className="big">{p ? `${group('troubled')?.borrowers ?? 0} troubled · ${group('slipping')?.borrowers ?? 0} slipping · ${group('at risk')?.borrowers ?? 0} at risk` : ' '}</span>
          <span className="go">See the list →</span>
        </Link>
        <Link className="card" to="/market">
          <span className="n">3 · The market</span>
          <h3>Private credit market</h3>
          <p>What the filings say about the whole market: how much is in trouble, which kinds of loans go bad, how early it shows, and which sectors are turning.</p>
          <span className="big">{f && year ? `Borrowers going bad: ${pct(f.bad_rate_before.value)} a year before ${year}, ${pct(f.bad_rate_newest_year.value)} in ${year}` : ' '}</span>
          <span className="go">Read the analysis →</span>
        </Link>
      </div>

      <Section title="Where the numbers come from">
        <div className="prose">
          <p>Everything here comes from the schedule of investments each fund files with the SEC, plus public stock prices. A fund's loans are only used when they add up to the total the fund itself reports. Values are the lenders' own: a loan "valued at 86" means the fund carries it at 86 cents for every dollar it lent.</p>
          <p>You can look up <Link to="/bdcs">any fund</Link> or <Link to="/borrowers">any borrower</Link> and follow a single loan across quarters and across lenders. <Link to="/methods">How it is built</Link> explains every step.</p>
        </div>
      </Section>
    </div>
  )
}
