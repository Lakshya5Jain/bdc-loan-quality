import type { ReactNode } from 'react'

/**
 * "Download PDF": the file made by `soi export-pdf` for this page when the data bundle has one, else the browser's
 * print dialog (the print styles lay the page out for paper, so "Save as PDF" there gives the same thing).
 */
export function PdfButton({ name }: { name: string }) {
  const save = async () => {
    const url = `/data/pdf/${name}.pdf`
    try {
      const r = await fetch(url, { method: 'HEAD' })
      if (r.ok && (r.headers.get('content-type') ?? '').includes('pdf')) {
        const a = document.createElement('a')
        a.href = url
        a.download = `bdc-loan-book-${name}.pdf`
        a.click()
        return
      }
    } catch { /* no file: fall through to the print dialog */ }
    window.print()
  }
  return <button type="button" className="pdf noprint" onClick={save} title="Download this page as a PDF">Download PDF</button>
}

/** Page header: eyebrow, title, and a plain-English paragraph on what the page shows. `pdf` adds a download button. */
export function PageHeader({ eyebrow, title, ticker, lede, pdf }: { eyebrow: string; title: ReactNode; ticker?: string | null; lede?: ReactNode; pdf?: string }) {
  return (
    <header>
      <div className="eyebrow-row"><div className="eyebrow">{eyebrow}</div>{pdf && <PdfButton name={pdf} />}</div>
      <h1>{title}{ticker && <span className="ticker">{ticker}</span>}</h1>
      {lede && <p className="lede">{lede}</p>}
    </header>
  )
}

/** A short "how to read this" or caution note. */
export function Explain({ kind = 'info', children }: { kind?: 'info' | 'warn' | 'quiet'; children: ReactNode }) {
  return <div className={`explain ${kind === 'info' ? '' : kind}`}>{children}</div>
}

/** A titled section with an optional right-hand meta line (dates, counts). */
export function Section({ title, meta, children }: { title: ReactNode; meta?: ReactNode; children: ReactNode }) {
  return (
    <section className="section">
      <div className="section-head"><h2>{title}</h2>{meta && <div className="meta">{meta}</div>}</div>
      {children}
    </section>
  )
}
