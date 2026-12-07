/** One listed BDC in the market screen (`/api/screen`, and the `screen` part of a fund's page). */
export type ScreenRow = {
  cik: number; ticker: string; name: string; signal_period: string; quadrant: string
  quality_score: number | null; quality_trend_4q: number | null; quality_trend_1q: number | null
  pct_debt_below_90: number | null; pct_debt_below_95: number | null; nonaccrual_pct_cost: number | null
  pik_share: number | null; new_deterioration_rate: number | null; new_nonaccrual_rate: number | null
  d4_pct_debt_below_90: number | null; d4_nonaccrual_pct_cost: number | null; d4_pik_share: number | null
  debt_mark: number | null; generosity: number | null; n_shared: number | null
  p_nav: number | null; ret_3m: number | null; ret_6m: number | null; ret_12m: number | null
  div_yield: number | null; nav_chg_4q: number | null; price: number | null; nav_per_share: number | null
  nav_period: string | null; d4_debt_mark: number | null
  short_score: number | null; long_score: number | null; n_debt: number; debt_cost: number | null
  coverage: number | null; data_ok: boolean; n_nonaccrual: number
  asset_coverage?: number | null; coverage_source?: string | null; coverage_distance_pts?: number | null
  near_limit?: boolean | null; b90_up_2q?: boolean | null; forced_seller_flag?: boolean | null
}
