import { Link } from 'react-router-dom'
import { Bar, BarChart, CartesianGrid, Cell, ReferenceLine, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts'
import DataTable, { Col } from '../components/DataTable'
import { Explain, PageHeader, Section } from '../components/Page'
import Stat from '../components/Stat'
import { useApi } from '../lib/api'
import { num, pct, quarterLabel, signedPct, titleCase, usd } from '../lib/format'
import { G } from '../lib/glossary'

type Summary = {
  n_quarters: number; quarters_won: number; mean_spread: number | null; first_period: string; last_period: string
  n_names_now: number; latest_period: string; latest_entry_date: string
}
type BookRow = {
  cik: number; ticker: string; name: string; side: 'long' | 'short' | null; rank: number; n: number; health: number; period_end: string
  p_nav: number | null; pct_debt_below_90: number | null; pct_debt_below_95: number | null; debt_mark: number | null; nav_chg_4q: number | null
  dollar_vol?: number; rank_lc?: number; n_lc?: number; side_lc?: 'long' | 'short' | null
}
type SignalRow = { signal: string; n_periods: number; mean_ic: number | null; ic_tstat: number | null; ic_hit_rate: number | null; mean_spread_dir: number | null }
type Strategy = { summary: Summary; book: BookRow[]; signals: SignalRow[] }
type Variant = { variant: string; n_quarters: number; quarters_won: number; mean_gross: number; worst_gross: number; mean_net: number; worst_net: number; quarters_won_net: number; mean_borrow: number; mean_names: number; mean_side: number }
type LabPeriod = {
  variant: string; qtr: string; n_names: number; n_side: number; long_excess: number; short_excess: number; spread_gross: number
  trading_cost: number; borrow_cost: number; spread_net: number; longs: string; shorts: string
}
type Sold = { ticker: string; announced: string; kind: string; as_of: string; price_move: number }
type Lab = { variants: Variant[]; periods: LabPeriod[]; book_tradable?: BookRow[]; sold?: Sold[] }

const TRADABLE = 'floor_2m'      // the version the page leads with: names trading $2m or more a day
const SIGNAL_LABEL: Record<string, string> = {
  pct_debt_below_90: 'Share of loans below 90 cents', pct_debt_below_95: 'Share of loans below 95 cents', debt_mark: 'Average value of the loans',
  nav_chg_4q: 'NAV change over a year', nav_chg_1q: 'NAV change over a quarter', new_deterioration_rate: 'Loans newly below 95',
  d4_pct_debt_below_90: 'Change in the share below 90, over a year', p_nav: 'Price / NAV (cheapness)', nonaccrual_pct_cost: 'Loans not paying (non-accrual)',
}
const VARIANT_LABEL: Record<string, string> = {
  default_4: 'Every name trading $100k+ a day', floor_1m: 'Only names trading $1m+ a day', floor_2m: 'Only names trading $2m+ a day (the headline)', floor_5m: 'Only names trading $5m+ a day',
}
const good = (v: number | null | undefined, wantNegative = false) => (v == null ? '' : (wantNegative ? v <= 0 : v >= 0) ? 'pos' : 'neg')

/** What a fund would quote for a run of quarterly returns: a year compounded, return for the risk, the worst run. */
function record(x: number[]) {
  const n = x.length
  const mean = x.reduce((a, b) => a + b, 0) / n
  const sd = Math.sqrt(x.reduce((a, b) => a + (b - mean) ** 2, 0) / (n - 1))
  let level = 1, peak = 1, worstRun = 0
  for (const v of x) { level *= 1 + v; peak = Math.max(peak, level); worstRun = Math.min(worstRun, level / peak - 1) }
  return { n, mean, up: x.filter((v) => v > 0).length, worst: Math.min(...x), year: level ** (4 / n) - 1, sharpe: (mean / sd) * 2, worstRun }
}

export default function LongShort() {
  const { data, error, loading } = useApi<Strategy>('/api/strategy')
  const lab = useApi<Lab>('/api/lab')
  if (error || lab.error) return <div className="err">{error ?? lab.error}</div>
  if (loading || !data || !lab.data) return <div className="loading">Loading the pitch…</div>
  const { summary: s, signals } = data
  const variants = lab.data.variants.filter((v) => v.variant in VARIANT_LABEL)
  const vAll = variants.find((v) => v.variant === 'default_4')
  const v5 = variants.find((v) => v.variant === 'floor_5m')
  const periods = lab.data.periods.filter((p) => p.variant === TRADABLE)
  const r = record(periods.map((p) => p.spread_net))
  const sides = periods.map((p) => p.n_side)
  const last3 = periods.slice(-3)
  const lostLately = last3.filter((p) => p.spread_net < 0).length
  // shorts of this book that were sold, or sold their loans, while held: the book formed on the fund's last report before the news
  const soldShorts = (lab.data.sold ?? []).filter((d) => periods.some((p) => p.qtr.slice(0, 10) === d.as_of.slice(0, 10) && p.shorts.split(',').includes(d.ticker)))
  const monthYear = (d: string) => new Date(d).toLocaleDateString('en-GB', { month: 'short', year: 'numeric', timeZone: 'UTC' })
  const nav = signals.find((x) => x.signal === 'nav_chg_4q')
  // today's book among the names a fund can trade; an older database only has the every-name book
  const tradable = lab.data.book_tradable ?? []
  const book: BookRow[] = tradable.length
    ? tradable.map((b) => ({ ...b, side: b.side_lc ?? null, rank: b.rank_lc ?? b.rank, n: b.n_lc ?? b.n }))
    : data.book
  const longs = book.filter((b) => b.side === 'long')
  const shorts = book.filter((b) => b.side === 'short').slice().reverse()
  const middle = book.filter((b) => !b.side)

  const bookCols: Col<BookRow>[] = [
    { header: 'Ticker', accessorKey: 'ticker', left: true, cell: (c) => <Link to={`/bdcs/${c.row.original.cik}`}><b>{c.getValue<string>()}</b></Link> },
    { header: 'Fund', accessorKey: 'name', left: true, cell: (c) => <span className="muted">{titleCase(c.getValue<string>())}</span> },
    { header: 'Health score', accessorKey: 'health', tip: G.health, cell: (c) => <b>{num(c.getValue<number>(), 2)}</b> },
    { header: 'Loans below 90', accessorKey: 'pct_debt_below_90', tip: G.debt_below_90, cell: (c) => pct(c.getValue<number>()) },
    { header: 'Average value', accessorKey: 'debt_mark', tip: G.debt_mark, cell: (c) => num(c.getValue<number>(), 3) },
    { header: 'NAV, 1 year', accessorKey: 'nav_chg_4q', tip: G.nav_chg, cell: (c) => <span className={good(c.getValue<number>())}>{signedPct(c.getValue<number>())}</span> },
    { header: 'Price / NAV', accessorKey: 'p_nav', tip: G.p_nav, cell: (c) => num(c.getValue<number>()) },
    { header: 'Traded a day', accessorKey: 'dollar_vol', tip: 'Median dollar value of the shares traded each day over the last six months.', cell: (c) => usd(c.getValue<number>()) },
    { header: 'Rank', accessorKey: 'rank', tip: 'Rank on the health score among the listed BDCs trading $2m or more a day; 1 is the healthiest.', cell: (c) => <span className="muted">{c.getValue<number>()} of {c.row.original.n}</span> },
  ]
  const periodCols: Col<LabPeriod>[] = [
    { header: 'Quarter reported', accessorKey: 'qtr', left: true, cell: (c) => quarterLabel(c.getValue<string>()) },
    { header: 'Names', accessorKey: 'n_names', tip: 'Listed BDCs trading $2m or more a day at the time.' },
    { header: 'A side', accessorKey: 'n_side', tip: 'Stocks held long, and the same number short.' },
    { header: 'Long book', accessorKey: 'long_excess', tip: 'Return of the long book over the holding period, minus the sector.', cell: (c) => <span className={good(c.getValue<number>())}>{signedPct(c.getValue<number>())}</span> },
    { header: 'Short book', accessorKey: 'short_excess', tip: 'Return of the short book, minus the sector. Negative is good for a short.', cell: (c) => <span className={good(c.getValue<number>(), true)}>{signedPct(c.getValue<number>())}</span> },
    { header: 'Before costs', accessorKey: 'spread_gross', cell: (c) => <span className={good(c.getValue<number>())}>{signedPct(c.getValue<number>())}</span> },
    { header: 'Costs', id: 'costs', accessorFn: (p) => p.trading_cost + p.borrow_cost, tip: 'Trading (0.8% a quarter) plus the cost of borrowing the shorts.', cell: (c) => pct(c.getValue<number>()) },
    { header: 'After costs', accessorKey: 'spread_net', cell: (c) => <b className={good(c.getValue<number>())}>{signedPct(c.getValue<number>())}</b> },
    { header: 'Longs', accessorKey: 'longs', left: true, wrap: true, cell: (c) => <span className="small muted">{c.getValue<string>().replace(/,/g, ', ')}</span> },
    { header: 'Shorts', accessorKey: 'shorts', left: true, wrap: true, cell: (c) => <span className="small muted">{c.getValue<string>().replace(/,/g, ', ')}</span> },
  ]
  const sigCols: Col<SignalRow>[] = [
    { header: 'Input', accessorKey: 'signal', left: true, cell: (c) => SIGNAL_LABEL[c.getValue<string>()] ?? c.getValue<string>() },
    { header: 'Quarters', accessorKey: 'n_periods' },
    { header: 'Quarters it ranked right', accessorKey: 'ic_hit_rate', tip: 'Share of quarters in which the input ranked the next holding period in the expected direction.', cell: (c) => pct(c.getValue<number>(), 0) },
    { header: 'Best fifth minus worst fifth', accessorKey: 'mean_spread_dir', tip: 'Average return of the best fifth minus the worst fifth per holding period, net of the sector, before costs, every name.', cell: (c) => <b className={good(c.getValue<number>())}>{signedPct(c.getValue<number>())}</b> },
    { header: 't-statistic', accessorKey: 'ic_tstat', tip: 'Above 3 is hard to get by luck in this many quarters.', cell: (c) => num(c.getValue<number>(), 1) },
  ]
  const varCols: Col<Variant>[] = [
    { header: 'Which names', accessorKey: 'variant', left: true, cell: (c) => (c.getValue<string>() === TRADABLE ? <b>{VARIANT_LABEL[c.getValue<string>()]}</b> : VARIANT_LABEL[c.getValue<string>()]) },
    { header: 'Names a quarter', accessorKey: 'mean_names', cell: (c) => num(c.getValue<number>(), 0) },
    { header: 'Before costs', accessorKey: 'mean_gross', cell: (c) => <span className={good(c.getValue<number>())}>{signedPct(c.getValue<number>())}</span> },
    { header: 'Quarters up, before costs', id: 'won', accessorFn: (v) => v.quarters_won / v.n_quarters, cell: (c) => `${c.row.original.quarters_won} of ${c.row.original.n_quarters}` },
    { header: 'Cost of borrowing the shorts', accessorKey: 'mean_borrow', tip: G.borrow_cost, cell: (c) => pct(c.getValue<number>(), 2) },
    { header: 'After costs', accessorKey: 'mean_net', tip: 'After 0.8% of trading cost a quarter and the cost of borrowing the short book.', cell: (c) => <b className={good(c.getValue<number>())}>{signedPct(c.getValue<number>())}</b> },
    { header: 'Quarters up, after costs', id: 'wonnet', accessorFn: (v) => v.quarters_won_net / v.n_quarters, cell: (c) => `${c.row.original.quarters_won_net} of ${c.row.original.n_quarters}` },
    { header: 'Worst quarter, after costs', accessorKey: 'worst_net', cell: (c) => <span className={good(c.getValue<number>())}>{signedPct(c.getValue<number>())}</span> },
  ]

  return (
    <div>
      <PageHeader eyebrow="3 · For hedge funds" title="Long / short pitch" pdf="long-short"
        lede="A BDC is a bucket of private loans with a stock price on it. Every quarter it must publish what each loan is worth. Read those loan lists for every BDC at once, own the ones with the healthiest books and short the ones with the sickest, in stocks large enough to trade. After costs that has made money in most quarters. The record is short and the book is small." />

      <div className="stats">
        <Stat k="After costs" v={signedPct(r.mean)} d="a quarter, names trading $2m+ a day" cls={good(r.mean)} />
        <Stat k="A year" v={signedPct(r.year)} d="compounded, before a fund's own fees" cls={good(r.year)} />
        <Stat k="Quarters up" v={`${r.up} of ${r.n}`} d={`${quarterLabel(periods[0].qtr)} to ${quarterLabel(periods[r.n - 1].qtr)} reports`} />
        <Stat k="Worst quarter" v={signedPct(r.worst)} d={`worst run of quarters ${signedPct(r.worstRun)}`} cls="neg" />
        <Stat k="Return for the risk" v={num(r.sharpe, 1)} d="Sharpe ratio, yearly; above 1 is good" />
        <Stat k="Book today" v={`${longs.length} / ${shorts.length}`} d={`long / short, of ${book.length} names`} />
      </div>

      <Explain kind="quiet">
        <p><b>What is counted.</b> Only stocks that trade $2m or more a day, because smaller ones cannot be bought or borrowed in size. Costs come off: 0.8% a quarter for trading and 1% to 5% a year to borrow the shorts. A fund's own fees do not.</p>
        <p><b>What is not hidden.</b> Across every listed BDC, before costs, the gap was positive in {s.quarters_won} of {s.n_quarters} quarters. That flatters the idea: it leans on tiny stocks that are costly or impossible to short{vAll && <>, and after costs it kept {signedPct(vAll.mean_net)} a quarter</>}. The tradable version above is the one to judge.</p>
        <p><b>Where it is weak.</b> It holds {Math.min(...sides)} to {Math.max(...sides)} stocks a side, the record is {r.n} quarters, and it {lostLately > 0 ? `lost money in ${lostLately} of the last three` : 'made money in each of the last three'} ({last3.map((p) => signedPct(p.spread_net)).join(', ')}).</p>
      </Explain>

      <Section title="The idea">
        <div className="prose">
          <p><b>What moves a BDC stock.</b> When a BDC's loans go bad it writes them down, its net asset value (NAV) falls, the dividend gets cut and the stock follows. The write-downs do not come all at once: a loan slides for several quarters before it breaks, and the lender's own marks show the slide.</p>
          <p><b>The rule.</b> On the day a BDC files, rank it against the other listed BDCs that trade $2m or more a day on four numbers from its own filing: the share of loans valued below 90 cents, the share below 95, the average value of the book, and how NAV per share moved over the past year. The four ranks average into one <b>health score</b>. Buy the healthiest fifth, short the sickest fifth, equal dollars, and hold each name until its next report.</p>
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
        <p className="note">Click a ticker to see the fund's loans. Only names that trade $2m or more a day are ranked.</p>
      </Section>

      <Section title="The record, quarter by quarter" meta={`${r.n} quarters of reports · after costs`}>
        <div className="panel">
          <div className="chart" style={{ height: 250 }}>
            <ResponsiveContainer>
              <BarChart data={periods.map((p) => ({ q: quarterLabel(p.qtr), v: p.spread_net * 100 }))} margin={{ top: 10, right: 10, bottom: 0, left: 0 }}>
                <CartesianGrid strokeDasharray="3 3" vertical={false} />
                <XAxis dataKey="q" tick={{ fontSize: 11 }} />
                <YAxis tick={{ fontSize: 11 }} unit="%" />
                <ReferenceLine y={0} stroke="#6b7280" />
                <Tooltip formatter={(v: number) => [`${v.toFixed(1)}%`, 'long minus short, after costs']} />
                <Bar dataKey="v" isAnimationActive={false}>
                  {periods.map((p) => <Cell key={p.qtr} fill={p.spread_net >= 0 ? '#1b7f3b' : '#c62828'} />)}
                </Bar>
              </BarChart>
            </ResponsiveContainer>
          </div>
          <p className="note">Each bar is one quarter of reports: what an equal-dollar long / short book in names trading $2m or more a day made over the following holding period (about three months), minus the sector, after trading and borrowing costs.</p>
        </div>
        <details className="panel">
          <summary>Every quarter, with the names on each side</summary>
          <DataTable data={periods} columns={periodCols} initialSort={[{ id: 'qtr', desc: true }]} />
        </details>
      </Section>

      {variants.length > 0 && (
        <Section title="The same test in other sets of stocks">
          <p className="sub">The rule is the same in every row; only the stocks allowed in change. Costs are 0.8% a quarter for trading plus the cost of borrowing the shorts, which is far higher for small stocks.</p>
          <div className="panel"><DataTable data={variants} columns={varCols} /></div>
          <p className="note">With every name allowed the result looks steadier, but many of the shorts are stocks trading under $1m a day, charged 15% a year to borrow here, and shares to borrow are often scarce.{v5 && <> Above $5m a day there are about {num(v5.mean_side, 0)} stocks a side, too few to say much.</>}</p>
        </Section>
      )}

      <Section title="What drives it">
        <p className="sub">Each input was tested on its own, across every listed name and before costs: rank on the filing day, hold to the next filing, compare the best fifth with the worst.</p>
        <div className="panel"><DataTable data={signals} columns={sigCols} initialSort={[{ id: 'mean_spread_dir', desc: true }]} /></div>
        <Explain kind="info">
          <p><b>The honest reading.</b> The year's NAV change does about as well on its own{nav?.mean_spread_dir != null ? ` (${signedPct(nav.mean_spread_dir)} a quarter)` : ''} as the loan-level inputs. They are the same fact seen twice: a fund's NAV trend is its loans being marked down, slowly. The loan book is what explains why the trend persists, and it shows <Link to="/loans-under-pressure">which loans</Link> will drive the next move. The numbers investors usually quote, loans not paying and price to NAV, told us nothing about the next quarter.</p>
        </Explain>
      </Section>

      <Section title="What to keep in mind">
        <Explain kind="warn">
          <ul style={{ margin: 0, paddingLeft: 20 }}>
            <li><b>A short history.</b> {r.n} quarters from late 2022: one credit cycle. Its first hard stretch is the last three quarters of reports, when borrowers began going bad at a clearly higher rate. In those quarters the book made {last3.map((p) => signedPct(p.spread_net)).join(', ')} after costs, against {signedPct(r.mean)} on average.</li>
            <li><b>A small book.</b> {Math.min(...sides)} to {Math.max(...sides)} stocks a side, so one name can decide a quarter, and only a small fund could run it.</li>
            <li><b>The weak funds are the ones that get bought.</b> A fund in trouble may sell itself or its loans, and its stock jumps on the news, which is a loss for anyone short.{soldShorts.length > 0 && <> It happened to {soldShorts.length} of this book's shorts: {soldShorts.map((d) => `${d.ticker} ${signedPct(d.price_move, 0)} in two days (${monthYear(d.announced)})`).join(', ')}.</>} The <Link to="/market">market page</Link> lists every such sale.</li>
            <li><b>The same names repeat.</b> A handful of stocks sit on each side nearly every quarter, so the quarters are not independent tests.</li>
            <li><b>The score trusts each fund's own values.</b> A fund that values its loans generously looks healthy until it stops.{longs.some((b) => b.ticker === 'HTGC') && <> Hercules Capital, in the long book, was the subject of a short-seller report in February 2026 (Hunterbrook) that questioned its loan values and the interest it takes in kind; the score cannot judge that.</>}</li>
            <li><b>Costs are assumptions.</b> Real trading and borrowing costs differ by fund and by day, and shares to borrow are not always there.</li>
            <li><b>Merged names are included.</b> BDCs that were merged away since 2022 are in the test, held to their last trading day. They are never in the book today.</li>
            <li><b>Not advice.</b> This is research on paper; nobody has traded it. Every number links back to the loans behind it.</li>
          </ul>
        </Explain>
      </Section>
    </div>
  )
}
