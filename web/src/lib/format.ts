/** "-0.0" reads as a bug; a value that rounds to zero is shown as zero. */
const z = (s: string) => s.replace(/^-(?=0(?:[.,]0+)?%?$)/, '')
export const pct = (v: number | null | undefined, d = 1) =>
  v == null ? '' : z(`${(v * 100).toFixed(d)}%`)
export const num = (v: number | null | undefined, d = 2) => (v == null ? '' : z(v.toFixed(d)))
export const mm = (v: number | null | undefined) =>
  v == null ? '' : z((v / 1e6).toLocaleString(undefined, { minimumFractionDigits: 1, maximumFractionDigits: 1 }))
export const bn = (v: number | null | undefined) =>
  v == null ? '' : `$${z((v / 1e9).toFixed(2))}bn`
export const signed = (v: number | null | undefined, d = 2, suffix = '') => {
  if (v == null) return ''
  const s = z(v.toFixed(d))
  return `${v > 0 && s !== '0' && !/^0\.0+$/.test(s) ? '+' : ''}${s}${suffix}`
}
export const signedPct = (v: number | null | undefined, d = 1) => {
  if (v == null) return ''
  const s = z((v * 100).toFixed(d))
  return `${v > 0 && !/^0(\.0+)?$/.test(s) ? '+' : ''}${s}%`
}

/** SEC filer names arrive in capitals ("GOLDMAN SACHS BDC, INC."); keep only real abbreviations upper-case. */
const KEEP_UPPER = new Set(['BDC', 'LLC', 'LP', 'FS', 'KKR', 'SLR', 'PGIM', 'BCP', 'MSC', 'OFS', 'CION', 'TCP', 'BSP', 'HPS', 'TCW', 'TPG', 'AGL', 'CCS', 'MSD', 'NC', 'JV', 'SCP', 'BNY', 'NMF', 'BDCA', 'SPV', 'AB', 'HMS', 'ABS', 'US', 'USA', 'CCAP', 'TSLX', 'TCPC', 'SBA', 'NAV', 'SVB', 'BC', 'AI', 'GP'])
const ROMAN = /^(?:i{1,3}|iv|v|vi{1,3}|ix|x{1,2}|xi{1,3})$/i
// names a firm writes with a capital inside the word
const OWN_CASE: Record<string, string> = {
  BLACKROCK: 'BlackRock', MIDCAP: 'MidCap', PENNANTPARK: 'PennantPark', WHITEHORSE: 'WhiteHorse', TRIPLEPOINT: 'TriplePoint',
  STEPSTONE: 'StepStone', PHENIXFIN: 'PhenixFIN', NEXPOINT: 'NexPoint',
}
export const titleCase = (n: string | null | undefined) =>
  (n ?? '').split(' ').map((w) => {
    const core = w.replace(/[.,()&]/g, '')
    if (!core || /\d/.test(core)) return w
    if (KEEP_UPPER.has(core.toUpperCase()) || ROMAN.test(core)) return w.toUpperCase()
    const own = OWN_CASE[core.toUpperCase()]
    if (own) return w.toUpperCase().replace(core.toUpperCase(), own)
    return w.charAt(0).toUpperCase() + w.slice(1).toLowerCase()
  }).join(' ')
export const cls = (v: number | null | undefined, invert = false) => {
  if (v == null || v === 0) return ''
  const good = invert ? v < 0 : v > 0
  return good ? 'pos' : 'neg'
}
export const bucketLabel: Record<string, string> = {
  '1_ge98': '≥98', '2_95_98': '95–98', '3_90_95': '90–95', '4_80_90': '80–90', '5_lt80': '<80',
}

/** "//fasb.org/us-gaap/2026#HealthcareSectorMember" -> "Healthcare"; free text passes through title-cased. */
export const industryLabel = (v: string | null | undefined): string => {
  if (!v) return ''
  let t = v.includes('#') ? v.slice(v.lastIndexOf('#') + 1) : v
  t = t.replace(/(Sector|Industry)?Member$/, '').replace(/([a-z])([A-Z])/g, '$1 $2').replace(/([A-Z]+)([A-Z][a-z])/g, '$1 $2')
  return titleCase(t.trim())
}

/** A value as cents on the dollar: 0.864 -> "86". */
export const cents = (v: number | null | undefined) => (v == null ? '' : `${Math.round(v * 100)}`)
/** Dollars in the unit that reads best: $2.6bn, $704m. */
export const usd = (v: number | null | undefined) =>
  v == null ? '' : Math.abs(v) >= 1e9 ? `$${(v / 1e9).toFixed(1)}bn` : `$${Math.round(v / 1e6).toLocaleString()}m`
/** A change in value, in cents: -0.052 -> "-5". */
export const centsChange = (v: number | null | undefined) => {
  if (v == null) return ''
  const r = Math.round(v * 100)
  return r > 0 ? `+${r}` : `${r}`
}
/** Manager keys are lower-case first words of fund names; a few need spelling out. */
const MANAGER: Record<string, string> = {
  nmf: 'New Mountain (NMF SLF)', john: 'John Hancock Comvest', senior: 'Senior Credit Investments', capital: 'Capital Southwest',
  aps: 'APS', oha: 'OHA', ab: 'AB', 'fs kkr': 'FS KKR', hps: 'HPS', msd: 'MSD', ccs: 'CCS IX', scp: 'SCP', cifc: 'CIFC', pimco: 'PIMCO',
  advanced: 'Advanced Flower', blackrock: 'BlackRock', triplepoint: 'TriplePoint', great: 'Great Elm', stepstone: 'StepStone',
  pennantpark: 'PennantPark', whitehorse: 'WhiteHorse', oxford: 'Oxford Square', 'franklin bsp': 'Franklin BSP', kayne: 'Kayne Anderson',
  bain: 'Bain Capital', goldman: 'Goldman Sachs', churchill: 'Nuveen Churchill', silver: 'Silver Point', overland: 'Overland Advantage',
  willow: 'Willow Tree', midcap: 'MidCap', agl: 'AGL', gladstone: 'Gladstone', first: 'First Eagle', chicago: 'Chicago Atlantic',
}
export const managerName = (m: string | null | undefined) => (m ? MANAGER[m] ?? titleCase(m) : '')
export const quarterLabel = (d: string) => {
  const [y, m] = d.split('-')
  return `Q${Math.ceil(Number(m) / 3)} ${y.slice(2)}`
}
