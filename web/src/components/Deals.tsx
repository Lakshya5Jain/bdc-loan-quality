import { Link } from 'react-router-dom'
import { pct, signedPct, titleCase, usd } from '../lib/format'

export type Deal = {
  cik: number; lender: string; ticker: string | null; traded: boolean; announced: string; kind: string; what: string; source: string; url: string
  price_to_nav: number | null; as_of: string; coverage: number | null; near_limit: boolean; reports_near: number
  below_90: number | null; below_90_year_before: number | null
  book_before: number | null; below_90_before: number | null; book_after: number | null; below_90_after: number | null
  price_move?: number | null
}
export type DealTest = { row_order: number; reports: number; funds: number; followed: number; rate: number; sellers: number; seller_names?: string | null }
export type NearNow = { ticker: string; coverage: number }

export const day = (d: string) => new Date(d).toLocaleDateString('en-GB', { day: 'numeric', month: 'short', year: 'numeric', timeZone: 'UTC' })
const monthYear = (d: string) => new Date(d).toLocaleDateString('en-GB', { month: 'short', year: 'numeric', timeZone: 'UTC' })

/** The lenders that sold themselves or their loans, each against its last report before the news. */
export default function Deals({ deals, test, nearNow }: { deals: Deal[]; test: DealTest[]; nearNow: NearNow[] }) {
  const near = test.find((t) => t.row_order === 0)
  const other = test.find((t) => t.row_order === 1)
  const listed = deals.filter((d) => d.traded)
  return (
    <>
      <div className="prose">
        <p>A BDC must keep assets of at least $1.50 for every $1 it borrows. A fund close to that line while its loans are being marked down has few ways out: sell loans, raise money, or find a buyer. The filings cannot say which funds will. So here is every listed BDC that has sold itself or about half its loans since 2023, and one private fund, each set against the last report it had published <i>before</i> the news.</p>
      </div>
      {near && other && (
        <div className="findings">
          <div className="finding"><div className="v">{near.sellers} of {listed.length}</div><div className="t">listed funds that sold were close to their borrowing limit in their last report before the news</div></div>
          <div className="finding"><div className="v">{pct(near.rate, 0)} vs {pct(other.rate, 0)}</div><div className="t">of reports were followed by a sale within a year: reports showing a fund close to its limit ({near.reports}), against all others ({other.reports})</div></div>
          <div className="finding"><div className="v">1 in {Math.round((near.reports + other.reports) / near.reports)}</div><div className="t">reports by listed funds shows one close to its limit, so the sellers are not a random draw</div></div>
        </div>
      )}
      <div className="panel">
        <div className="tablewrap">
          <table className="grid deals">
            <thead>
              <tr>
                <th className="l">Fund</th><th className="l">What happened</th>
                <th title="The newest report that was public before the news">Last report before</th>
                <th title="Net assets plus borrowings, divided by borrowings, from the balance sheet in that report. The legal minimum is 1.50; we call 1.70 or less close to the limit.">Assets per $1 borrowed</th>
                <th title="Share of its loans, at cost, valued below 90 cents: a year before that report, and in it">Loans below 90 cents</th>
                <th title="Change in the share price from the last close before the news to the close of the second trading day">Stock on the news</th>
              </tr>
            </thead>
            <tbody>
              {deals.map((d) => (
                <tr key={d.cik}>
                  <td className="l"><Link to={`/bdcs/${d.cik}`}><b>{titleCase(d.lender)}</b></Link><span className="sub2">{d.ticker ?? 'not listed'} · {day(d.announced)}</span></td>
                  <td className="l what">
                    {d.what}.{d.price_to_nav != null && <> That is {pct(d.price_to_nav, 0)} of the net asset value in its last report.</>}
                    {d.book_after != null && d.book_before != null && d.book_after < 0.75 * d.book_before && <> The loans valued below 90 cents stayed: {usd(d.below_90_before)} of {usd(d.book_before)} before the sale, {usd(d.below_90_after)} of {usd(d.book_after)} after.</>}
                    {' '}<span className="muted">(<a href={d.url} target="_blank" rel="noreferrer">{d.source}</a>)</span>
                  </td>
                  <td>{monthYear(d.as_of)}</td>
                  <td>{d.coverage == null ? <span className="muted">not in the filing</span> : (
                    <><b className={d.coverage < 1.5 ? 'neg' : d.near_limit ? 'warn' : ''}>{d.coverage.toFixed(2)}</b>
                      <span className="sub2">{d.coverage < 1.5 ? 'below the minimum' : d.near_limit ? 'close to the limit' : 'room to spare'}{d.reports_near > 1 ? `, ${d.reports_near} reports in a row` : ''}</span></>
                  )}</td>
                  <td>{d.below_90_year_before == null ? '' : `${pct(d.below_90_year_before)} → `}<b>{pct(d.below_90)}</b></td>
                  <td>{d.price_move == null ? <span className="muted">not listed</span> : <b className={d.price_move >= 0 ? 'pos' : 'neg'}>{signedPct(d.price_move, 0)}</b>}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>
      <p className="note">
        {other?.seller_names === 'BKCC, OBDE, LRFC' && <>The three sellers with room to spare (BKCC in 2023, OBDE in 2024, LRFC in 2025) each merged into a larger fund run by the same manager: a tidy-up, not a rescue. </>}
        {nearNow.length > 0 && <>Listed funds close to the limit in their newest report and not in a deal: {nearNow.map((n) => `${n.ticker} (${n.coverage.toFixed(2)})`).join(', ')}. That is where a fund stands, not a forecast. </>}
        Seven listed sales is every case since 2023 and still a small number; reports of the same fund are not independent; and the list of deals is kept by hand from filings and news, so one may be missing.
      </p>
    </>
  )
}
