import { Link } from 'react-router-dom'
import { Bar, BarChart, CartesianGrid, Cell, ReferenceLine, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts'
import DataTable, { Col } from '../components/DataTable'
import { Explain, PageHeader, Section } from '../components/Page'
import Stat from '../components/Stat'
import { useApi } from '../lib/api'
import { num, pct, quarterLabel, signedPct, titleCase } from '../lib/format'
import { G } from '../lib/glossary'

type Summary = {
  n_quarters: number; quarters_won: number; mean_spread: number | null; worst_spread: number | null; best_spread: number | null
  spread_tstat: number | null; first_period: string; last_period: string; n_names_now: number; n_long_now: number
  latest_period: string; latest_entry_date: string
}
type Period = { period_end: string; n_names: number; n_side: number; long_excess: number; short_excess: number; spread: number; universe_ret: number; longs: string; shorts: string }
type BookRow = {
  cik: number; ticker: string; name: string; side: 'long' | 'short' | null; rank: number; n: number; health: number; period_end: string
  p_nav: number | null; pct_debt_below_90: number | null; pct_debt_below_95: number | null; debt_mark: number | null; nav_chg_4q: number | null
}
type SignalRow = { signal: string; n_periods: number; mean_ic: number | null; ic_tstat: number | null; ic_hit_rate: number | null; mean_spread_dir: number | null }
type Strategy = { summary: Summary; periods: Period[]; book: BookRow[]; signals: SignalRow[] }
type Variant = { variant: string; n_quarters: number; quarters_won: number; mean_gross: number; worst_gross: number; mean_net: number; worst_net: number; quarters_won_net: number; mean_borrow: number; mean_names: number }
type Lab = { variants: Variant[] }

const SIGNAL_LABEL: Record<string, string> = {
  pct_debt_below_90: 'Share of loans below 90 cents', pct_debt_below_95: 'Share of loans below 95 cents', debt_mark: 'Average value of the loans',
  nav_chg_4q: 'NAV change over a year', nav_chg_1q: 'NAV change over a quarter', new_deterioration_rate: 'Loans newly below 95',
  d4_pct_debt_below_90: 'Change in the share below 90, over a year', p_nav: 'Price / NAV (cheapness)', nonaccrual_pct_cost: 'Loans not paying (non-accrual)',
}
const VARIANT_LABEL: Record<string, string> = {
  default_4: 'Every name trading $100k+ a day', floor_1m: 'Only names trading $1m+ a day', floor_2m: 'Only names trading $2m+ a day', floor_5m: 'Only names trading $5m+ a day',
}
const good = (v: number | null | undefined, wantNegative = false) => (v == null ? '' : (wantNegative ? v <= 0 : v >= 0) ? 'pos' : 'neg')

export default function LongShort() {
  const { data, error, loading } = useApi<Strategy>('/api/strategy')
  const lab = useApi<Lab>('/api/lab')
  if (error) return <div className="err">{error}</div>
  if (loading || !data) return <div className="loading">Loading the pitch…</div>
  const { summary: s, periods, book, signals } = data
  const variants = (lab.data?.variants ?? []).filter((v) => v.variant in VARIANT_LABEL)
  const v2m = variants.find((v) => v.variant === 'floor_2m')
  const vdef = variants.find((v) => v.variant === 'default_4')
  const nav = signals.find((x) => x.signal === 'nav_chg_4q')
  const longs = book.filter((b) => b.side === 'long')
  const shorts = book.filter((b) => b.side === 'short').slice().reverse()
  const middle = book.filter((b) => !b.side)
  const hard = periods.filter((p) => p.period_end >= '2025-12-31')     // reports held through 2026, the first hard year in the data

  const bookCols: Col<BookRow>[] = [
    { header: 'Ticker', accessorKey: 'ticker', left: true, cell: (c) => <Link to={`/bdcs/${c.row.original.cik}`}><b>{c.getValue<string>()}</b></Link> },
    { header: 'Fund', accessorKey: 'name', left: true, cell: (c) => <span className="muted">{titleCase(c.getValue<string>())}</span> },
    { header: 'Health score', accessorKey: 'health', tip: G.health, cell: (c) => <b>{num(c.getValue<number>(), 2)}</b> },
    { header: 'Loans below 90', accessorKey: 'pct_debt_below_90', tip: G.debt_below_90, cell: (c) => pct(c.getValue<number>()) },
    { header: 'Average value', accessorKey: 'debt_mark', tip: G.debt_mark, cell: (c) => num(c.getValue<number>(), 3) },
    { header: 'NAV, 1 year', accessorKey: 'nav_chg_4q', tip: G.nav_chg, cell: (c) => <span className={good(c.getValue<number>())}>{signedPct(c.getValue<number>())}</span> },
    { header: 'Price / NAV', accessorKey: 'p_nav', tip: G.p_nav, cell: (c) => num(c.getValue<number>()) },
    { header: 'Rank', accessorKey: 'rank', tip: 'Rank on the health score among the liquid listed BDCs; 1 is the healthiest.', cell: (c) => <span className="muted">{c.getValue<number>()} of {c.row.original.n}</span> },
  ]
  const periodCols: Col<Period>[] = [
    { header: 'Quarter reported', accessorKey: 'period_end', left: true, cell: (c) => quarterLabel(c.getValue<string>()) },
    { header: 'Names', accessorKey: 'n_names' },
    { header: 'Long book', accessorKey: 'long_excess', tip: 'Return of the long book over the holding period, minus the sector.', cell: (c) => <span className={good(c.getValue<number>())}>{signedPct(c.getValue<number>())}</span> },
    { header: 'Short book', accessorKey: 'short_excess', tip: 'Return of the short book, minus the sector. Negative is good for a short.', cell: (c) => <span className={good(c.getValue<number>(), true)}>{signedPct(c.getValue<number>())}</span> },
    { header: 'Long minus short', accessorKey: 'spread', cell: (c) => <b className={good(c.getValue<number>())}>{signedPct(c.getValue<number>())}</b> },
    { header: 'Sector', accessorKey: 'universe_ret', tip: 'Equal-weight return of the liquid listed BDCs over the same windows.', cell: (c) => <span className="muted">{signedPct(c.getValue<number>())}</span> },
    { header: 'Longs', accessorKey: 'longs', left: true, wrap: true, cell: (c) => <span className="small muted">{c.getValue<string>().replace(/,/g, ', ')}</span> },
    { header: 'Shorts', accessorKey: 'shorts', left: true, wrap: true, cell: (c) => <span className="small muted">{c.getValue<string>().replace(/,/g, ', ')}</span> },
  ]
  const sigCols: Col<SignalRow>[] = [
    { header: 'Input', accessorKey: 'signal', left: true, cell: (c) => SIGNAL_LABEL[c.getValue<string>()] ?? c.getValue<string>() },
    { header: 'Quarters', accessorKey: 'n_periods' },
    { header: 'Quarters it ranked right', accessorKey: 'ic_hit_rate', tip: 'Share of quarters in which the input ranked the next holding period in the expected direction.', cell: (c) => pct(c.getValue<number>(), 0) },
    { header: 'Best fifth minus worst fifth', accessorKey: 'mean_spread_dir', tip: 'Average return of the best fifth minus the worst fifth per holding period, net of the sector.', cell: (c) => <b className={good(c.getValue<number>())}>{signedPct(c.getValue<number>())}</b> },
    { header: 't-statistic', accessorKey: 'ic_tstat', tip: 'Above 3 is hard to get by luck in this many quarters.', cell: (c) => num(c.getValue<number>(), 1) },
  ]
  const varCols: Col<Variant>[] = [
    { header: 'Which names', accessorKey: 'variant', left: true, cell: (c) => VARIANT_LABEL[c.getValue<string>()] },
    { header: 'Names a quarter', accessorKey: 'mean_names', cell: (c) => num(c.getValue<number>(), 0) },
    { header: 'Quarters positive', id: 'won', accessorFn: (r) => r.quarters_won / r.n_quarters, cell: (c) => `${c.row.original.quarters_won} of ${c.row.original.n_quarters}` },
    { header: 'Before costs', accessorKey: 'mean_gross', cell: (c) => <span className={good(c.getValue<number>())}>{signedPct(c.getValue<number>())}</span> },
    { header: 'Cost of borrowing the shorts', accessorKey: 'mean_borrow', tip: G.borrow_cost, cell: (c) => pct(c.getValue<number>(), 2) },
    { header: 'After costs', accessorKey: 'mean_net', tip: 'After 80 basis points of trading cost a quarter and the cost of borrowing the short book.', cell: (c) => <b className={good(c.getValue<number>())}>{signedPct(c.getValue<number>())}</b> },
    { header: 'Worst quarter, after costs', accessorKey: 'worst_net', cell: (c) => <span className={good(c.getValue<number>())}>{signedPct(c.getValue<number>())}</span> },
  ]

  return (
    <div>
      <PageHeader eyebrow="3 · For hedge funds" title="Long / short pitch" pdf="long-short"
        lede="A BDC is a bucket of private loans with a stock price on it. Every quarter it must publish what each loan is worth. Read those loan lists for every BDC at once, own the ones with the healthiest books and short the ones with the sickest. The edge is real but modest once costs are counted, and most of it is one fact: a fund whose NAV has been falling tends to keep falling." />

      <div className="stats">
        {vdef && <Stat k="After costs" v={signedPct(vdef.mean_net)} d={`a quarter, every name · up in ${vdef.quarters_won_net} of ${vdef.n_quarters} quarters`} cls={good(vdef.mean_net)} />}
        {v2m && <Stat k="In names a fund can trade" v={signedPct(v2m.mean_net)} d={`after costs, $2m+ a day · up in ${v2m.quarters_won_net} of ${v2m.n_quarters}`} cls={good(v2m.mean_net)} />}
        {vdef && <Stat k="Worst quarter" v={signedPct(vdef.worst_net)} d="after costs, every name" cls={good(vdef.worst_net)} />}
        <Stat k="Before costs" v={signedPct(s.mean_spread)} d={`a quarter · positive in ${s.quarters_won} of ${s.n_quarters}`} />
        <Stat k="Book today" v={`${longs.length} / ${shorts.length}`} d={`long / short, of ${s.n_names_now} liquid names`} />
        <Stat k="Data as of" v={s.latest_period} d={`prices ${s.latest_entry_date}`} />
      </div>

      <Explain kind="quiet">
        <p><b>How to read the headline.</b> Before costs the gap between healthy and sick loan books was positive in {s.quarters_won} of {s.n_quarters} quarters. That flatters it: the same few small stocks sit in the short book almost every quarter, so these are not {s.n_quarters} separate tests, and those stocks are costly to borrow.{vdef && <> After trading and borrowing costs the strategy kept {signedPct(vdef.mean_net)} a quarter{v2m && <>, and {signedPct(v2m.mean_net)} in names trading $2m or more a day</>}.</>} The sections below show the book, every quarter, the costs, and what drives the result.</p>
      </Explain>

      <Section title="The idea">
        <div className="prose">
          <p><b>What moves a BDC stock.</b> When a BDC's loans go bad it writes them down, its net asset value (NAV) falls, the dividend gets cut and the stock follows. The write-downs do not come all at once: a loan slides for several quarters before it breaks, and the lender's own marks show the slide.</p>
          <p><b>The rule.</b> On the day a BDC files, rank it against the other liquid listed BDCs on four numbers from its own filing: the share of loans valued below 90 cents, the share below 95, the average value of the book, and how NAV per share moved over the past year. The four ranks average into one <b>health score</b>. Buy the healthiest fifth, short the sickest fifth, equal dollars, and hold each name until its next report.</p>
          <p><b>The test.</b> Every quarter since late 2022 was replayed using only what was public on each trading day. Returns are measured against the sector, so the result is the gap between good books and bad books, not whether BDCs went up.</p>
        </div>
      </Section>

      <Section title="The book today" meta={`${s.latest_period} filings · prices ${s.latest_entry_date}`}>
        <div className="panel">
          <h2><span className="tag long">long</span> The {longs.length} healthiest books</h2>
          <DataTable data={longs} columns={bookCols} initialSort={[{ id: 'rank', desc: false }]} />
        </div>
        <div className="panel">
          <h2><span className="tag short">short</span> The {shorts.length} sickest books</h2>
          <DataTable data={shorts} columns={bookCols} initialSort={[{ id: 'rank', desc: true }]} />
        </div>
        <details className="panel">
          <summary>The {middle.length} names in the middle: no position</summary>
          <DataTable data={middle} columns={bookCols} initialSort={[{ id: 'rank', desc: false }]} />
        </details>
        <p className="note">Click a ticker to see the fund's loans. Names appear only if they trade at least $100,000 a day.</p>
      </Section>

      <Section title="The record, quarter by quarter" meta={`${periods.length} quarters of reports`}>
        <div className="panel">
          <div className="chart" style={{ height: 250 }}>
            <ResponsiveContainer>
              <BarChart data={periods.map((p) => ({ q: quarterLabel(p.period_end), v: p.spread * 100, up: p.spread >= 0 }))} margin={{ top: 10, right: 10, bottom: 0, left: 0 }}>
                <CartesianGrid strokeDasharray="3 3" vertical={false} />
                <XAxis dataKey="q" tick={{ fontSize: 11 }} />
                <YAxis tick={{ fontSize: 11 }} unit="%" />
                <ReferenceLine y={0} stroke="#6b7280" />
                <Tooltip formatter={(v: number) => [`${v.toFixed(1)}%`, 'long minus short']} />
                <Bar dataKey="v" isAnimationActive={false}>
                  {periods.map((p) => <Cell key={p.period_end} fill={p.spread >= 0 ? '#1b7f3b' : '#c62828'} />)}
                </Bar>
              </BarChart>
            </ResponsiveContainer>
          </div>
          <p className="note">Each bar is one quarter of reports: what an equal-dollar long / short book made over the following holding period (about three months), minus the sector, before costs.</p>
        </div>
        <details className="panel">
          <summary>Every quarter, with the names on each side</summary>
          <DataTable data={periods} columns={periodCols} initialSort={[{ id: 'period_end', desc: true }]} />
        </details>
      </Section>

      {variants.length > 0 && (
        <Section title="After costs, and in names a fund can trade">
          <p className="sub">The headline is before costs and includes shorts in tiny stocks that are expensive to borrow. This table charges 40 basis points per round trip on each side and the cost of borrowing the shorts, and repeats the test in larger names only.</p>
          <div className="panel"><DataTable data={variants} columns={varCols} /></div>
          {vdef && v2m && <p className="note">Across every name the strategy keeps {signedPct(vdef.mean_net)} a quarter of its {signedPct(vdef.mean_gross)}: borrowing small stocks costs {pct(vdef.mean_borrow)} a quarter. In names trading $2m or more a day it keeps {signedPct(v2m.mean_net)}.</p>}
        </Section>
      )}

      <Section title="What drives it">
        <p className="sub">Each input was tested on its own in the same way: rank on the filing day, hold to the next filing, compare the best fifth with the worst.</p>
        <div className="panel"><DataTable data={signals} columns={sigCols} initialSort={[{ id: 'mean_spread_dir', desc: true }]} /></div>
        <Explain kind="info">
          <p><b>The honest reading.</b> The year's NAV change does about as well on its own{nav?.mean_spread_dir != null ? ` (${signedPct(nav.mean_spread_dir)} a quarter)` : ''} as the loan-level inputs. They are the same fact seen twice: a fund's NAV trend is its loans being marked down, slowly. The loan book is what explains why the trend persists, and it shows <Link to="/loans-under-pressure">which loans</Link> will drive the next move. The numbers investors usually quote, loans not paying and price to NAV, told us nothing about the next quarter.</p>
        </Explain>
      </Section>

      <Section title="What to keep in mind">
        <Explain kind="warn">
          <ul style={{ margin: 0, paddingLeft: 20 }}>
            <li><b>A short history.</b> {s.n_quarters} quarters from late 2022: one credit cycle.{hard.length > 0 && <> Its first hard stretch is the last {hard.length} quarters of reports ({quarterLabel(hard[0].period_end)} to {quarterLabel(hard[hard.length - 1].period_end)}), when borrowers began going bad at a clearly higher rate. Before costs the gap in those quarters was {hard.map((p) => signedPct(p.spread)).join(', ')}: it held, on three data points.</>}</li>
            <li><b>The same names repeat.</b> A handful of stocks sit in the short book nearly every quarter, so the quarters are not independent tests.</li>
            <li><b>The score trusts each fund's own values.</b> A fund that values its loans generously looks healthy until it stops.{longs.some((b) => b.ticker === 'HTGC') && <> Hercules Capital, in the long book, was the subject of a short-seller report in February 2026 (Hunterbrook) that questioned its loan values and the interest it takes in kind; the score cannot judge that.</>}</li>
            <li><b>The shorts are small.</b> The stocks that fall the most are tiny and costly to borrow. In large names most of the result comes from the long side.</li>
            <li><b>Small books.</b> Each side holds about nine stocks, so one name can decide a quarter.</li>
            <li><b>Merged names are included.</b> BDCs that were merged away since 2022 are in the test, held to their last trading day. They are never in the book today.</li>
            <li><b>Not advice.</b> This is research. Every number links back to the loans behind it.</li>
          </ul>
        </Explain>
      </Section>
    </div>
  )
}
