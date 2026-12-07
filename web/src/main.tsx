import React from 'react'
import ReactDOM from 'react-dom/client'
import { BrowserRouter, Navigate, Route, Routes } from 'react-router-dom'
import App from './App'
import Home from './pages/Home'
import LongShort from './pages/LongShort'
import Pressure from './pages/Pressure'
import Market from './pages/Market'
import BdcList from './pages/BdcList'
import BdcDetail from './pages/BdcDetail'
import LoanDetail from './pages/LoanDetail'
import Borrowers from './pages/Borrowers'
import BorrowerDetail from './pages/BorrowerDetail'
import Glossary from './pages/Glossary'
import Method from './pages/Method'
import NotFound from './pages/NotFound'
import './styles.css'

// addresses of the earlier site, sent to the section that replaced them
const MOVED: Record<string, string> = {
  overview: '/', results: '/long-short', book: '/long-short', screener: '/long-short', validation: '/long-short',
  insights: '/loans-under-pressure', 'stale-marks': '/loans-under-pressure', neighbors: '/loans-under-pressure',
  vintages: '/market', sectors: '/market', scorecards: '/market', data: '/methods', status: '/methods',
}

ReactDOM.createRoot(document.getElementById('root')!).render(
  <React.StrictMode>
    <BrowserRouter>
      <Routes>
        <Route element={<App />}>
          <Route index element={<Home />} />
          <Route path="long-short" element={<LongShort />} />
          <Route path="loans-under-pressure" element={<Pressure />} />
          <Route path="market" element={<Market />} />
          <Route path="bdcs" element={<BdcList />} />
          <Route path="bdcs/:cik" element={<BdcDetail />} />
          <Route path="loans/:loanId" element={<LoanDetail />} />
          <Route path="borrowers" element={<Borrowers />} />
          <Route path="borrowers/:key" element={<BorrowerDetail />} />
          <Route path="methods" element={<Method />} />
          <Route path="glossary" element={<Glossary />} />
          {Object.entries(MOVED).map(([from, to]) => <Route key={from} path={from} element={<Navigate to={to} replace />} />)}
          <Route path="*" element={<NotFound />} />
        </Route>
      </Routes>
    </BrowserRouter>
  </React.StrictMode>,
)
