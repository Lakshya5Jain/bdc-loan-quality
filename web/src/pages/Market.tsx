import { useState } from 'react'
import { Link } from 'react-router-dom'
import { CartesianGrid, Legend, Line, LineChart, ReferenceLine, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts'
import DataTable, { Col } from '../components/DataTable'
import Deals, { Deal, DealTest, NearNow } from '../components/Deals'
import { Explain, PageHeader, Section } from '../components/Page'
import Stat from '../components/Stat'
import { useApi } from '../lib/api'
import { cents, managerName, pct, quarterLabel, titleCase, usd } from '../lib/format'

type Fact = { value: number; what: string }
type Quarter = { qtr: string; funds: number; borrowers: number; lent: number; value: number; below_90: number; below_80: number; not_paying: number; paid_in_kind: number; bad: number }
type SectorQuarter = { sector: string; qtr: string; lent: number; value: number; below_90: number; below_80: number; not_paying: number }
type Outcome = { outcome: string; n: number; dollars: number; share: number }
type Trait = { trait_order: number; trait: string; value_order: number; value: string; n: number; bad_2y: number; left_full_2y: number; times_average: number }
type Step = { k: number; n: number; value: number; below_97: number; below_90: number; paid_in_kind: number; others_lower: number; not_paying: number }
type SectorYear = { sector: string; year: number; borrowers: number; newly_bad: number; rate_a_year: number; dollars_bad: number; share_of_year: number }
type Example = { borrower_id: string; borrower: string; sector: string; dollars: number; lenders: number; went_bad: string; value_before: number | null; value_when_bad: number | null; value_now: number | null; lent_now: number | null }
type SectorNow = { sector: string; borrowers: number; lent: number; value: number; troubled: number; slipping: number; at_risk: number }
type Lender = { cik: number; lender: string; ticker: string | null; traded: boolean; manager: string; lent: number; borrowers: number; lent_troubled: number; lent_slipping: number; lent_at_risk: number; share_under_pressure: number; under_pressure: boolean }
type Data = {
  facts: Record<string, Fact>; quarters: Quarter[]; sector_quarters: SectorQuarter[]; outcomes: Outcome[]; traits: Trait[]; path: Step[]
  sector_years: SectorYear[]; examples: Example[]; sectors_now: SectorNow[]; lenders: Lender[]
  deals?: Deal[]; deal_test?: DealTest[]; deal_near_now?: NearNow[]
}

const GOOD_OUTCOME = /full value|healthy|recovered/i
const heat = (rate: number | undefined) => (rate == null ? undefined : { background: `rgba(198, 40, 40, ${Math.min(rate / 0.08, 1) * 0.42})` })
const p100 = (v: number) => +(v * 100).toFixed(2)

export default function Market() {
  const { data, error, loading } = useApi<Data>('/api/market')
  const [privateToo, setPrivateToo] = useState(false)
  if (error) return <div className="err">{error}</div>
  if (loading || !data) return <div className="loading">Loading the market…</div>
  const { facts: f, quarters, outcomes, traits, path, sector_years, examples, sectors_now, lenders } = data
  const now = quarters[quarters.length - 1]
  const yearAgo = quarters[Math.max(quarters.length - 5, 0)]
  const year = Math.round(f.newest_year.value)
  const years = [...new Set(sector_years.map((r) => r.year))].sort()
  const rate = (sector: string, y: number) => sector_years.find((r) => r.sector === sector && r.year === y)?.rate_a_year
  const soft = (y: number) => rate('Software', y)
  const softBefore = years.filter((y) => y < year).map((y) => soft(y) ?? 0)
  const softAvg = softBefore.length ? softBefore.reduce((a, b) => a + b, 0) / softBefore.length : null
  const traitGroups = [...new Set(traits.map((t) => t.trait))]
  const maxBad = Math.max(...traits.map((t) => t.bad_2y))
  const softQ = new Map(data.sector_quarters.filter((r) => r.sector === 'Software').map((r) => [r.qtr, r]))
  const softSeries = quarters.map((q) => ({ q: quarterLabel(q.qtr), all: p100(q.below_80), software: softQ.has(q.qtr) ? p100(softQ.get(q.qtr)!.below_80) : null }))
  const shownLenders = lenders.filter((l) => privateToo || l.traded)
  const maxShare = Math.max(...shownLenders.map((l) => l.share_under_pressure), 0.01)
  const sectorRows = [...sectors_now.filter((x) => x.sector !== 'Not known'), ...sectors_now.filter((x) => x.sector === 'Not known')]
  const twice = traits.filter((t) => t.times_average >= 2 && !t.trait.startsWith('Manager')).map((t) => t.value.toLowerCase())
  const mgr = traits.filter((t) => t.trait.startsWith('Manager'))
  const size = traits.filter((t) => t.trait.startsWith('Size')).sort((a, b) => a.value_order - b.value_order)
  const softT = traits.find((t) => t.trait.startsWith('Sector') && t.value === 'Software')
  const settle = path.filter((x) => x.k >= 1 && x.k <= 4)
  const settleAt = settle.length ? settle.reduce((a, b) => a + b.value, 0) / settle.length : null

  const lenderCols: Col<Lender>[] = [
    { header: 'Fund', accessorKey: 'lender', left: true, cell: (c) => <Link to={`/bdcs/${c.row.original.cik}`}>{titleCase(c.getValue<string>())}</Link> },
    { header: 'Ticker', accessorKey: 'ticker', left: true },
    { header: 'Manager', accessorKey: 'manager', left: true, cell: (c) => managerName(c.getValue<string>()) },
    { header: 'Loans', accessorKey: 'lent', cell: (c) => usd(c.getValue<number>()) },
    { header: 'Share under pressure', accessorKey: 'share_under_pressure', tip: 'Share of the fund\'s loan dollars lent to borrowers that are troubled, slipping or at risk.',
      cell: (c) => <div className="barcell"><span>{pct(c.getValue<number>())}</span><div className="bar" style={{ width: (c.getValue<number>() / maxShare) * 110 }} /></div> },
    { header: 'Troubled', accessorKey: 'lent_troubled', cell: (c) => usd(c.getValue<number>()) },
    { header: 'Slipping', accessorKey: 'lent_slipping', cell: (c) => usd(c.getValue<number>()) },
    { header: 'At risk', accessorKey: 'lent_at_risk', cell: (c) => usd(c.getValue<number>()) },
    { header: 'Note', accessorKey: 'under_pressure', left: true, tip: 'Little room under the 150% asset-coverage minimum, so the fund may have to sell loans or raise equity.', cell: (c) => c.getValue<boolean>() ? <span className="warn">near its borrowing limit</span> : '' },
  ]
  const exampleCols: Col<Example>[] = [
    { header: 'Borrower', accessorKey: 'borrower', left: true, cell: (c) => <b>{c.getValue<string>()}</b> },
    { header: 'Sector', accessorKey: 'sector', left: true },
    { header: 'Lent at the peak', accessorKey: 'dollars', cell: (c) => usd(c.getValue<number>()) },
    { header: 'Funds', accessorKey: 'lenders' },
    { header: 'Went bad', accessorKey: 'went_bad', left: true, cell: (c) => quarterLabel(c.getValue<string>()) },
    { header: '6 months before', accessorKey: 'value_before', tip: 'Value two quarters before it went bad, cents per dollar lent.', cell: (c) => cents(c.getValue<number | null>()) },
    { header: 'When it went bad', accessorKey: 'value_when_bad', tip: 'Value the quarter it went bad.', cell: (c) => <b className="neg">{cents(c.getValue<number | null>())}</b> },
    { header: 'Now', accessorKey: 'value_now', tip: 'Value in the newest reports.', cell: (c) => cents(c.getValue<number | null>()) },
  ]

  return (
    <div>
      <PageHeader eyebrow="2 · The market" title="The private credit market" pdf="market"
        lede={`What ${Math.round(f.funds.value)} funds' filings say about the loans they have made to private companies: how big the market is and how it is holding up, what happens to a loan over its life, which kinds go bad, how early it shows, which sectors are turning, and which funds have had to sell.`} />

      <div className="stats">
        <Stat k="Loans in the data" v={usd(now.lent)} d={`${now.funds} funds · ${now.borrowers.toLocaleString()} borrowers · ${quarterLabel(now.qtr)}`} />
        <Stat k="Average value" v={`${(now.value * 100).toFixed(1)}`} d={`cents per dollar lent · ${(yearAgo.value * 100).toFixed(1)} a year ago`} />
        <Stat k="Valued below 80 cents" v={pct(now.below_80)} d={`of loan dollars · ${pct(yearAgo.below_80)} a year ago`} cls={now.below_80 > yearAgo.below_80 ? 'neg' : ''} />
        <Stat k="Not paying" v={pct(now.not_paying)} d={`of loan dollars · ${pct(yearAgo.not_paying)} a year ago`} />
        <Stat k={`Borrowers going bad in ${year}`} v={pct(f.bad_rate_newest_year.value)} d={`a year · ${pct(f.bad_rate_before.value)} in the years before`} cls="neg" />
      </div>

      <Section title="1. How the market is holding up" meta={`${quarterLabel(quarters[0].qtr)} to ${quarterLabel(now.qtr)}`}>
        <div className="panel">
          <div className="chart" style={{ height: 280 }}>
            <ResponsiveContainer>
              <LineChart data={quarters.map((q) => ({ q: quarterLabel(q.qtr), 'Valued below 90 cents': p100(q.below_90), 'Valued below 80 cents': p100(q.below_80), 'Not paying': p100(q.not_paying) }))} margin={{ top: 10, right: 16, bottom: 0, left: 0 }}>
                <CartesianGrid strokeDasharray="3 3" vertical={false} />
                <XAxis dataKey="q" tick={{ fontSize: 11 }} />
                <YAxis tick={{ fontSize: 11 }} unit="%" />
                <Tooltip formatter={(v: number) => `${v.toFixed(1)}%`} />
                <Legend wrapperStyle={{ fontSize: 12 }} />
                <Line dataKey="Valued below 90 cents" stroke="#b7791f" strokeWidth={2} dot={false} isAnimationActive={false} />
                <Line dataKey="Valued below 80 cents" stroke="#c62828" strokeWidth={2} dot={false} isAnimationActive={false} />
                <Line dataKey="Not paying" stroke="#374151" strokeWidth={2} dot={false} isAnimationActive={false} />
              </LineChart>
            </ResponsiveContainer>
          </div>
          <p className="note">Share of all loan dollars, at cost, every quarter. A year ago {pct(yearAgo.below_80)} of loan dollars were valued below 80 cents; now {pct(now.below_80)} are.</p>
        </div>
        <Explain kind="quiet">
          <p><b>Marks are slow, and the "not paying" label is slower.</b> {pct(f.below_80_still_paying.value, 0)} of the loans valued below 80 cents are still counted as paying. A lender marks a loan down long before it calls it non-accrual, so the headline non-accrual number understates trouble.</p>
        </Explain>
      </Section>

      <Section title="2. What happens to a loan" meta={`${Math.round(f.cohort.value).toLocaleString()} loans that were healthy when first seen, two or more years ago`}>
        <div className="minis">
          <div className="panel">
            <h3>Where they are now</h3>
            <table className="mini">
              <tbody>
                {outcomes.map((o) => (
                  <tr key={o.outcome}>
                    <td>{o.outcome}</td><td className="v">{pct(o.share, 0)}</td>
                    <td className="b"><div style={{ width: `${(o.share / outcomes[0].share) * 100}%`, background: GOOD_OUTCOME.test(o.outcome) ? 'var(--long)' : undefined }} /></td>
                  </tr>
                ))}
              </tbody>
            </table>
            <p className="note">"Left at full value" means the lender no longer shows the loan and last valued it at 98 cents or more: repaid, refinanced or sold at par.</p>
          </div>
          <div className="panel">
            <h3>In short</h3>
            <div className="prose">
              <p>Most private loans work out. Of loans that looked healthy when a lender first showed them, <b>{pct(f.bad_2y.value)}</b> went bad within two years and <b>{pct(f.ever_bad.value)}</b> at some point. "Bad" means valued below 80 cents or not paying.</p>
              <p>The risk is not spread evenly. The tables below show the kinds of loan where it sits.</p>
            </div>
          </div>
        </div>
      </Section>

      <Section title="3. Which loans go bad" meta="share that went bad within two years of first being seen healthy">
        <div className="minis">
          {traitGroups.map((g) => (
            <div className="panel" key={g}>
              <h3>{g}</h3>
              <table className="mini">
                <tbody>
                  {traits.filter((t) => t.trait === g).map((t) => (
                    <tr key={t.value}>
                      <td>{t.value}</td><td className="v">{pct(t.bad_2y)}</td>
                      <td className="b"><div style={{ width: `${(t.bad_2y / maxBad) * 100}%` }} /></td>
                      <td className="n">{g.startsWith('Manager') ? '' : t.n.toLocaleString()}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ))}
        </div>
        <p className="note">The average is {pct(f.bad_2y.value)}. The small grey number is how many loans are in the row.{twice.length > 0 && <> At least twice the average: {twice.join(', ')}.</>}{size.length > 1 && <> Size matters less: {pct(size[0].bad_2y)} of the smallest loans went bad against {pct(size[size.length - 1].bad_2y)} of the largest.</>}{softT && softT.bad_2y < f.bad_2y.value && <> Software looks ordinary in these tables ({pct(softT.bad_2y)}) because most of these loans finished their two years before {year}; section 5 shows what happened then.</>}{mgr.length === 3 && <> The manager matters a lot: at the worst tenth of managers loans go bad {(mgr[2].bad_2y / mgr[0].bad_2y).toFixed(0)} times as often as at the best tenth.</>}</p>
      </Section>

      <Section title="4. How early it shows" meta={`${Math.round(f.went_bad_with_history.value).toLocaleString()} loans that went bad after a year or more on the book`}>
        <div className="panel">
          <div className="chart" style={{ height: 280 }}>
            <ResponsiveContainer>
              <LineChart data={path.map((s) => ({ k: s.k, value: +(s.value * 100).toFixed(1) }))} margin={{ top: 10, right: 16, bottom: 14, left: 0 }}>
                <CartesianGrid strokeDasharray="3 3" vertical={false} />
                <XAxis dataKey="k" tick={{ fontSize: 11 }} label={{ value: 'quarters before and after the loan went bad', position: 'insideBottom', offset: -8, fontSize: 11 }} />
                <YAxis tick={{ fontSize: 11 }} domain={[55, 100]} />
                <ReferenceLine x={0} stroke="#c62828" strokeDasharray="4 3" label={{ value: 'goes bad', fontSize: 11, fill: '#c62828', position: 'insideTopRight' }} />
                <Tooltip formatter={(v: number) => [`${v} cents`, 'average value']} labelFormatter={(k) => (Number(k) < 0 ? `${-Number(k)} quarters before` : Number(k) === 0 ? 'the quarter it went bad' : `${k} quarters after`)} />
                <Line dataKey="value" stroke="#c62828" strokeWidth={2.5} dot={{ r: 3 }} isAnimationActive={false} />
              </LineChart>
            </ResponsiveContainer>
          </div>
          <p className="note">Average value of the loans, in cents per dollar lent. A slow slide for two years, then a drop of about {Math.round((f.value_before_bad.value - f.value_when_bad.value) * 100)} cents in a single quarter.{settleAt != null && <> After that the loans that stay on the book sit near {cents(settleAt)} cents.</>}</p>
        </div>
        <div className="findings">
          <div className="finding"><div className="v">{pct(f.sign_2q_before.value, 0)}</div><div className="t">showed a warning sign two quarters before going bad: valued below 97 cents, interest switched to in-kind, or another manager valuing it 3 cents lower</div></div>
          <div className="finding"><div className="v">{pct(f.sign_never_bad.value, 0)}</div><div className="t">of the quarters of loans that never went bad show the same sign, so it is a real warning, not noise</div></div>
          <div className="finding"><div className="v">{pct(f.no_warning.value, 0)}</div><div className="t">gave no warning at all: still valued at 97 cents or more the quarter before going bad</div></div>
          <div className="finding"><div className="v">{pct(f.after_bad_left.value, 0)}</div><div className="t">of loans that went bad a year or more ago have left the lender's book, last valued at {cents(f.after_bad_left_value.value)} cents on average; {pct(f.after_bad_recovered.value, 0)} recovered</div></div>
        </div>
      </Section>

      <Section title="5. Sectors" meta="borrowers going bad each year, each company counted once">
        <div className="panel">
          <div className="tablewrap">
            <table className="grid">
              <thead>
                <tr>
                  <th className="l">Sector</th><th>Loans today</th><th>Borrowers</th><th title="Average value today, cents per dollar lent">Value</th>
                  <th title="Share of today's loan dollars lent to troubled borrowers">Troubled now</th>
                  {years.map((y) => <th key={y} title="Share of healthy borrowers that went bad that year, at a yearly rate">{y}{y === year ? '*' : ''}</th>)}
                </tr>
              </thead>
              <tbody>
                {sectorRows.map((sn) => (
                  <tr key={sn.sector}>
                    <td className="l"><b>{sn.sector}</b></td><td>{usd(sn.lent)}</td><td>{sn.borrowers.toLocaleString()}</td><td>{(sn.value * 100).toFixed(1)}</td>
                    <td className={sn.troubled >= 0.06 ? 'neg' : ''}>{pct(sn.troubled)}</td>
                    {years.map((y) => <td key={y} className="heatcell" style={heat(rate(sn.sector, y))}>{pct(rate(sn.sector, y))}</td>)}
                  </tr>
                ))}
                <tr>
                  <td className="l"><b>All sectors</b></td><td>{usd(sectors_now.reduce((a, b) => a + b.lent, 0))}</td><td>{sectors_now.reduce((a, b) => a + b.borrowers, 0).toLocaleString()}</td><td></td><td></td>
                  {years.map((y) => <td key={y} className="heatcell" style={heat(rate('All sectors', y))}><b>{pct(rate('All sectors', y))}</b></td>)}
                </tr>
              </tbody>
            </table>
          </div>
          <p className="note">A borrower counts as bad when 30% or more of the dollars lenders hold in it is valued below 80 cents or not paying. * {year} is part of a year, shown at a yearly rate. Sector comes from the industry the lenders write next to the loan.</p>
        </div>
        {softAvg != null && soft(year) != null && (
          <Explain kind="warn">
            <p><b>Software is the story of {year}.</b> Software borrowers went bad at {pct(softAvg)} a year before {year}, the lowest of any large sector, and at {pct(soft(year))} in {year}. These were not weak loans: first lien, paid in cash, low margins, held by many funds at once, and valued at or near 100 two quarters earlier. The table below shows the largest.</p>
          </Explain>
        )}
        <div className="panel">
          <div className="chart" style={{ height: 240 }}>
            <ResponsiveContainer>
              <LineChart data={softSeries} margin={{ top: 10, right: 16, bottom: 0, left: 0 }}>
                <CartesianGrid strokeDasharray="3 3" vertical={false} />
                <XAxis dataKey="q" tick={{ fontSize: 11 }} />
                <YAxis tick={{ fontSize: 11 }} unit="%" />
                <Tooltip formatter={(v: number) => `${v.toFixed(1)}%`} />
                <Legend wrapperStyle={{ fontSize: 12 }} />
                <Line name="Software loans valued below 80 cents" dataKey="software" stroke="#c62828" strokeWidth={2} dot={false} isAnimationActive={false} />
                <Line name="All loans valued below 80 cents" dataKey="all" stroke="#6b7280" strokeWidth={2} dot={false} isAnimationActive={false} />
              </LineChart>
            </ResponsiveContainer>
          </div>
          <p className="note">Share of loan dollars valued below 80 cents, software against all loans.</p>
        </div>
        <h3>The largest borrowers that went bad in {year}</h3>
        <div className="panel"><DataTable data={examples} columns={exampleCols} initialSort={[{ id: 'dollars', desc: true }]} maxRows={25} /></div>
      </Section>

      <Section title="6. Who holds the loans under pressure" meta={`${shownLenders.length} funds with $200m or more of loans`}>
        <p className="sub">For each fund, the share of its loan dollars lent to borrowers on the <Link to="/loans-under-pressure">loans under pressure</Link> list. A high share means more of the fund's book may be marked down next. The note marks the funds that also have little room to borrow, which are the ones most likely to have to sell.</p>
        <div className="controls"><label><input type="checkbox" checked={privateToo} onChange={(e) => setPrivateToo(e.target.checked)} /> include funds that are not listed</label></div>
        <div className="panel"><DataTable data={shownLenders} columns={lenderCols} initialSort={[{ id: 'share_under_pressure', desc: true }]} maxRows={60} /></div>
      </Section>

      {(data.deals ?? []).length > 0 && (
        <Section title="7. The funds that sold" meta="every listed BDC that sold itself or about half its loans since 2023">
          <Deals deals={data.deals ?? []} test={data.deal_test ?? []} nearNow={data.deal_near_now ?? []} />
        </Section>
      )}

      <Section title="How to read these numbers">
        <div className="prose">
          <p><b>The unit</b> is one lender's debt in one borrower, $1m or more, with all its pieces added up. <b>Value</b> is the lender's own estimate divided by what it lent. Filings carry no sale prices, so a loan that leaves a book is read at its last value. The latest quarter here counts the reports dated in that quarter; the overview and the list count each fund's newest report, so their totals are a little higher.</p>
          <p><b>A check from outside.</b> Cedarpool, a research firm, read the same {quarterLabel(now.qtr)} filings on its own (162 funds) and reported 3.91% of debt valued below 80 cents, 7.40% below 90 and an average value of 97.56 cents (<a href="https://alternativecreditinvestor.com/2026/11/24/pik-falls-for-bdc-debt-as-more-loans-slip-below-90c/" target="_blank" rel="noreferrer">Alternative Credit Investor, 24 November 2026</a>). The figures on this page, from {now.funds} funds: {pct(now.below_80, 2)}, {pct(now.below_90, 2)} and {(now.value * 100).toFixed(2)}.</p>
          <p><b>What this cannot see.</b> These are the loans held by funds that file with the SEC as BDCs, a large and growing part of private credit but not all of it. The history starts in late 2022: one credit cycle, of which {year} is the first hard year. <Link to="/methods">How it is built</Link> has the detail.</p>
        </div>
      </Section>
    </div>
  )
}
