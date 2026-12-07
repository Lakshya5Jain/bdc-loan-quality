import { NavLink, Outlet } from 'react-router-dom'

const SECTIONS: { to: string; text: string; sub: string }[] = [
  { to: '/loans-under-pressure', text: 'Loans under pressure', sub: 'who is slipping, who holds it' },
  { to: '/market', text: 'Private credit market', sub: 'the whole market, in detail' },
  { to: '/long-short', text: 'Long / short pitch', sub: 'for hedge funds' },
]
const LOOKUP = [
  { to: '/bdcs', text: 'Every fund' }, { to: '/borrowers', text: 'Every borrower' }, { to: '/methods', text: 'How it is built' }, { to: '/glossary', text: 'Glossary' },
]

export default function App() {
  return (
    <div className="app">
      <aside className="sidebar">
        <NavLink to="/" end className="brand">BDC Loan Book<small>Private credit, loan by loan</small></NavLink>
        <nav className="group main" aria-label="Sections">
          {SECTIONS.map((i) => <NavLink key={i.to} to={i.to}>{i.text}<small>{i.sub}</small></NavLink>)}
        </nav>
        <nav className="group" aria-label="Look up">
          <div className="label">Look up</div>
          {LOOKUP.map((i) => <NavLink key={i.to} to={i.to}>{i.text}</NavLink>)}
        </nav>
        <div className="foot">
          <b>Made by Laksh Jain</b><br /><a href="mailto:ljain@princeton.edu">ljain@princeton.edu</a><br />
          SEC filings and public prices. Research, not investment advice.
        </div>
      </aside>
      <main className="content">
        <div className="print-head"><span>BDC Loan Book · private credit, loan by loan</span><span>Laksh Jain · ljain@princeton.edu</span></div>
        <Outlet />
      </main>
    </div>
  )
}
