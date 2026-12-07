import { Fragment, useMemo, useState } from 'react'
import { Link } from 'react-router-dom'
import { Explain, PageHeader, Section } from '../components/Page'
import Stat from '../components/Stat'
import { useApi } from '../lib/api'
import { cents, centsChange, managerName, pct, titleCase, usd } from '../lib/format'

type Status = 'troubled' | 'slipping' | 'at risk' | 'steady'
type Borrower = {
  borrower_id: string; borrower: string; sector: string | null; status: Status; lent: number; value: number; mark: number
  n_lenders: number; n_managers: number; mark_low: number; mark_high: number; bad_share: number; pik_share: number
  chg_2q: number | null; chance: number | null; traded_holders: string | null; signs: string; what_it_does: string | null
}
type Holder = {
  borrower_id: string; cik: number; lender: string; ticker: string | null; manager: string; lent: number; mark: number
  chg_2q: number | null; not_paying_share: number; seniority: string; under_pressure: boolean
}
type Gap = {
  borrower_id: string; borrower: string; sector: string | null; status: Status; seniority: string; margin: number; maturity: string | null
  n_managers: number; par: number; low: number; low_manager: string; low_tickers: string | null; low_par: number
  high: number; high_manager: string; high_tickers: string | null; high_par: number; gap: number; high_writedown: number
}
type Test = {
  row_order: number; cases: string; n: number; borrowers: number; lower: number; higher: number; later: number; lower_right: number
  between: number; higher_right: number; ended_below_lower: number; higher_moved: number; higher_cut_10: number; agreed_n: number; agreed_cut_10: number
}
type Data = {
  summary: { latest_period: string; funds: number; borrowers: number; lent: number; shared_loans: number; shared_face: number; within_2_cents: number; apart_5: number; apart_10: number }
  groups: { status: Status; borrowers: number; lent: number; value: number }[]
  borrowers: Borrower[]; holders: Holder[]
  history: { status: Status; borrowers: number; troubled_within_a_year: number; quarters: number }[]
  disagreements: Gap[]
  disagreement_by_status: { status: Status; loans: number; apart_5: number }[]
  test: Test[]
}

const LABEL: Record<Status, string> = { troubled: 'Troubled', slipping: 'Slipping', 'at risk': 'At risk', steady: 'Steady' }
const Pill = ({ s }: { s: Status }) => <span className={`pill ${s.replace(' ', '-')}`}>{LABEL[s]}</span>
const SORTS = { lent: 'Most money lent', value: 'Lowest value', change: 'Biggest fall in six months' } as const
type SortKey = keyof typeof SORTS

export default function Pressure() {
  const { data, error, loading } = useApi<Data>('/api/pressure')
  const [tab, setTab] = useState<'all' | Status>('all')
  const [sector, setSector] = useState('')
  const [q, setQ] = useState('')
  const [sort, setSort] = useState<SortKey>('lent')
  const [shown, setShown] = useState(40)
  const [open, setOpen] = useState<string | null>(null)
  const [allGaps, setAllGaps] = useState(false)

  const holders = useMemo(() => {
    const m = new Map<string, Holder[]>()
    for (const h of data?.holders ?? []) (m.get(h.borrower_id) ?? m.set(h.borrower_id, []).get(h.borrower_id)!).push(h)
    return m
  }, [data])
  if (error) return <div className="err">{error}</div>
  if (loading || !data) return <div className="loading">Loading the list…</div>

  const { summary: s, groups, borrowers, history, disagreements, test } = data
  const grp = (k: Status) => groups.find((g) => g.status === k)
  const hist = (k: Status) => history.find((h) => h.status === k)
  const sectors = [...new Set(borrowers.map((b) => b.sector ?? 'Not known'))].sort()
  const needle = q.trim().toLowerCase()
  const rows = borrowers
    .filter((b) => (tab === 'all' || b.status === tab) && (!sector || (b.sector ?? 'Not known') === sector)
      && (!needle || b.borrower.toLowerCase().includes(needle) || (b.traded_holders ?? '').toLowerCase().includes(needle)
        || (holders.get(b.borrower_id) ?? []).some((h) => h.lender.toLowerCase().includes(needle) || managerName(h.manager).toLowerCase().includes(needle))))
    .sort((a, b) => sort === 'lent' ? b.lent - a.lent : sort === 'value' ? a.mark - b.mark : (a.chg_2q ?? 0) - (b.chg_2q ?? 0))
  const gaps = disagreements.filter((g) => g.gap >= 0.05).sort((a, b) => b.high_writedown - a.high_writedown)
  const t0 = test.find((t) => t.row_order === 0)
  const wide = test.find((t) => t.row_order === 2)
  const years = test.filter((t) => t.row_order >= 10)
  const byStatus = (k: Status) => data.disagreement_by_status.find((d) => d.status === k)?.apart_5

  return (
    <div>
      <PageHeader eyebrow="1 · The list" title="Loans under pressure" pdf="loans-under-pressure"
        lede={`The borrowers that lenders are marking down or that have stopped paying, from each fund's newest report (${s.latest_period} for most). For every borrower: how much has been lent, what the lenders say it is worth, and every fund that holds it.`} />

      <div className="stats">
        {(['troubled', 'slipping', 'at risk'] as Status[]).map((k) => (
          <Stat key={k} k={LABEL[k]} v={`${grp(k)?.borrowers ?? 0}`} d={`borrowers · ${usd(grp(k)?.lent)} lent`} cls={k === 'troubled' ? 'neg' : k === 'slipping' ? 'warn' : ''} />
        ))}
        <Stat k="Steady" v={(grp('steady')?.borrowers ?? 0).toLocaleString()} d={`borrowers · ${usd(grp('steady')?.lent)} lent`} />
        <Stat k="Funds read" v={s.funds} d={`newest reports, to ${s.latest_period}`} />
      </div>

      <Explain>
        <p><b>The three groups.</b> <Pill s="troubled" /> 30% or more of what lenders hold is valued below 80 cents on the dollar, or is not paying. <Pill s="slipping" /> valued below 90 cents on average, or cut 5 cents or more in six months. <Pill s="at risk" /> still valued at 90 or more, but our model gives a 15% or greater chance of a 10-cent cut within a year.</p>
        <p><b>Value</b> is what the lenders carry the debt at, in cents for every dollar they lent. It is their own estimate: private loans do not trade.</p>
        <p><b>What it is for.</b> A fund that buys troubled loans can see which companies are in trouble and who holds the debt. A lender can see how other managers value a loan it also holds. An investor in a BDC can see what sits in its book.</p>
      </Explain>

      <Section title="Does the list mean anything?">
        <div className="findings">
          {(['slipping', 'at risk', 'steady'] as Status[]).map((k) => hist(k) && (
            <div className="finding" key={k}>
              <div className="v">{pct(hist(k)!.troubled_within_a_year, 0)}</div>
              <div className="t">of borrowers we would have called <b>{LABEL[k].toLowerCase()}</b> in past quarters were troubled within a year ({hist(k)!.borrowers.toLocaleString()} cases)</div>
            </div>
          ))}
        </div>
        <p className="note">The same sorting was applied to seven past quarters, using only what was known then. Checked by hand on the September 2025 list: of its 20 largest slipping or at-risk borrowers, 11 were troubled or restructured a year later, 6 were about the same and 3 recovered. What it misses: about half of the dollars that became troubled came from loans still valued near 100 with no warning, most of them software loans.</p>
      </Section>

      <Section title="The list" meta={`${rows.length} borrowers · ${usd(rows.reduce((a, b) => a + b.lent, 0))} lent`}>
        <div className="controls">
          <div className="tabs">
            {(['all', 'troubled', 'slipping', 'at risk'] as const).map((k) => (
              <button key={k} className={tab === k ? 'on' : ''} onClick={() => { setTab(k); setShown(40) }}>{k === 'all' ? 'All three groups' : LABEL[k]}</button>
            ))}
          </div>
          <select value={sector} onChange={(e) => { setSector(e.target.value); setShown(40) }} aria-label="Sector">
            <option value="">Every sector</option>
            {sectors.map((x) => <option key={x} value={x}>{x}</option>)}
          </select>
          <select value={sort} onChange={(e) => setSort(e.target.value as SortKey)} aria-label="Order">
            {Object.entries(SORTS).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
          </select>
          <input placeholder="search a borrower, fund or ticker" value={q} onChange={(e) => { setQ(e.target.value); setShown(40) }} style={{ minWidth: 240 }} />
        </div>
        <div className="panel">
          <div className="tablewrap">
            <table className="grid">
              <thead>
                <tr>
                  <th className="l">Borrower</th><th className="l">Sector</th><th className="l">Group</th><th>Lent</th>
                  <th title="What the lenders carry the debt at, in cents per dollar lent">Value</th>
                  <th title="Change in value over the last two quarters, in cents">Six months</th>
                  <th title="Lowest and highest value among the funds that hold it">Range across funds</th>
                  <th>Funds</th>
                </tr>
              </thead>
              <tbody>
                {rows.slice(0, shown).map((b) => {
                  const isOpen = open === b.borrower_id
                  const hs = holders.get(b.borrower_id) ?? []
                  return (
                    <Fragment key={b.borrower_id}>
                      <tr className={`clickable ${isOpen ? 'open' : ''}`} onClick={() => setOpen(isOpen ? null : b.borrower_id)}>
                        <td className="l"><b>{isOpen ? '▾ ' : '▸ '}{b.borrower}</b>{b.what_it_does && <span className="sub2 what">{b.what_it_does}</span>}{b.signs && <span className="sub2">{b.signs}</span>}</td>
                        <td className="l">{b.sector ?? <span className="muted">not known</span>}</td>
                        <td className="l"><Pill s={b.status} /></td>
                        <td>{usd(b.lent)}</td>
                        <td><b className={b.mark < 0.8 ? 'neg' : b.mark < 0.9 ? 'warn' : ''}>{cents(b.mark)}</b></td>
                        <td className={(b.chg_2q ?? 0) <= -0.05 ? 'neg' : ''}>{centsChange(b.chg_2q)}</td>
                        <td>{b.n_lenders > 1 ? `${cents(b.mark_low)} to ${cents(b.mark_high)}` : <span className="muted">one fund</span>}</td>
                        <td>{b.n_lenders}</td>
                      </tr>
                      {isOpen && (
                        <tr>
                          <td className="inner" colSpan={8}>
                            <table className="grid">
                              <thead><tr><th className="l">Fund</th><th className="l">Manager</th><th className="l">Kind of debt</th><th>Lent</th><th>Value</th><th>Six months</th><th className="l">Paying?</th><th className="l">Note</th></tr></thead>
                              <tbody>
                                {hs.map((h) => (
                                  <tr key={h.cik}>
                                    <td className="l"><Link to={`/bdcs/${h.cik}`}>{titleCase(h.lender)}</Link>{h.ticker && <span className="muted"> · {h.ticker}</span>}</td>
                                    <td className="l">{managerName(h.manager)}</td>
                                    <td className="l">{h.seniority}</td>
                                    <td>{usd(h.lent)}</td>
                                    <td><b className={h.mark < 0.8 ? 'neg' : h.mark < 0.9 ? 'warn' : ''}>{cents(h.mark)}</b></td>
                                    <td>{centsChange(h.chg_2q)}</td>
                                    <td className="l">{h.not_paying_share >= 0.5 ? <span className="neg">not paying</span> : 'paying'}</td>
                                    <td className="l">{h.under_pressure ? <span className="warn">fund has little room under its borrowing limit</span> : ''}</td>
                                  </tr>
                                ))}
                              </tbody>
                            </table>
                          </td>
                        </tr>
                      )}
                    </Fragment>
                  )
                })}
              </tbody>
            </table>
          </div>
          {rows.length > shown && <div className="more"><button onClick={() => setShown(shown + 100)}>Show more ({rows.length - shown} left)</button></div>}
        </div>
        <p className="note">Click a borrower to see every fund that holds it. Under each name: what the company does (where we have read it) and why it is on the list. The one-line descriptions were read by hand in the lenders' filings for the largest names. Loan funds, joint ventures and securitisations are left out.</p>
      </Section>

      <Section title="Where lenders disagree" meta={`${s.shared_loans.toLocaleString()} loans held by two or more managers · ${usd(s.shared_face)}`}>
        <div className="prose">
          <p>Many loans are held by several managers at once, and each values its piece on its own. Here only the same loan is compared: same borrower, same seniority, same margin, same report date, at least $5m each, on value per dollar of face amount. A gap is a warning for whoever holds the higher value: "At stake" is what that manager would have to write off if it used the lower one.</p>
        </div>
        <div className="findings">
          <div className="finding"><div className="v">{pct(s.within_2_cents, 0)}</div><div className="t">of shared loans are valued within 2 cents of each other. Mostly, managers agree.</div></div>
          <div className="finding"><div className="v">{s.apart_5}</div><div className="t">loans are valued 5 cents or more apart; {s.apart_10} of them 10 cents or more</div></div>
          <div className="finding"><div className="v">{pct(byStatus('troubled'), 0)} vs {pct(byStatus('steady'), 0)}</div><div className="t">of troubled loans show a 5-cent gap, against steady ones. Disagreement goes with trouble.</div></div>
        </div>
        <div className="panel">
          <div className="tablewrap">
            <table className="grid">
              <thead><tr><th className="l">Borrower</th><th className="l">Group</th><th className="l">The loan</th><th className="l">Lowest value</th><th className="l">Highest value</th><th>Gap</th>
                <th title="What the higher manager would write off if it used the lower manager's value">At stake ▼</th></tr></thead>
              <tbody>
                {(allGaps ? gaps : gaps.slice(0, 15)).map((g) => (
                  <tr key={`${g.borrower_id}-${g.seniority}-${g.margin}`}>
                    <td className="l"><b>{g.borrower}</b></td>
                    <td className="l"><Pill s={g.status} /></td>
                    <td className="l">{g.seniority}, base rate + {(g.margin * 100).toFixed(2)}%</td>
                    <td className="l"><b className="neg">{cents(g.low)}</b> {managerName(g.low_manager)} <span className="muted">({usd(g.low_par)})</span></td>
                    <td className="l"><b>{cents(g.high)}</b> {managerName(g.high_manager)} <span className="muted">({usd(g.high_par)})</span></td>
                    <td><b>{Math.round(g.gap * 100)}</b></td>
                    <td>{usd(g.high_writedown)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {!allGaps && gaps.length > 15 && <div className="more"><button onClick={() => setAllGaps(true)}>Show all {gaps.length}</button></div>}
        </div>
        {t0 && (
          <Explain kind="info">
            <p><b>Who was right a year later?</b> We went back over {t0.n} past cases where two managers first valued the same loan 5 to 20 cents apart. By count it is even: the lower manager was right in {pct(t0.lower_right, 0)}, the higher in {pct(t0.higher_right, 0)}, and the loan ended in between in {pct(t0.between, 0)}.</p>
            <p><b>But the misses are lopsided.</b> On average the loans ended at {cents(t0.later)} cents, next to the lower value ({cents(t0.lower)}) and far from the higher ({cents(t0.higher)}); {pct(t0.ended_below_lower, 0)} ended below even the lower value. The higher manager cut its value by 10 cents or more within a year in {pct(t0.higher_cut_10, 0)} of cases, against {pct(t0.agreed_cut_10, 0)} for loans where managers agreed.{wide && <> When the gap was 10 to 20 cents the lower manager was right {pct(wide.lower_right, 0)} of the time and the higher {pct(wide.higher_right, 0)}.</>}</p>
            {years.length > 0 && <p><b>It changed over time.</b> The lower manager was right in {years.map((y, i) => `${pct(y.lower_right, 0)}${i === 0 ? ' of the cases first seen' : ''} in ${y.cases.replace('First seen in ', '')}`).join(', ')}. So a gap is a warning sign for the higher holder, not proof that the lower value is the truth.</p>}
          </Explain>
        )}
      </Section>
    </div>
  )
}
