import apiClient from './index';

export type BoardType = 'industry' | 'concept';

/** Static description of one trading strategy, returned by `/strategy/list`. */
export interface StrategyMeta {
  id: string;
  name: string;
  description: string;
  /** One plain-language sentence aimed at users without market experience. */
  plain_summary: string;
  /** Human readable board-level filter (what kind of sector must qualify). */
  board_gate: string;
  /** Human readable stock-level filter (what kind of stock must qualify). */
  stock_gate: string;
  risk_note: string;
  icon: string;
  /**
   * Strategy family. `board` = sector-anchored strategies, `break_1to2` =
   * limit-up break strategies ported from the profile knowledge pack. The UI
   * groups by this instead of hardcoding ids.
   */
  family?: 'board' | 'break_1to2';
  /** Market-cap variant in 亿元, only present for `break_1to2`. */
  cap_yi?: number;
  /** Short badge shown next to the name, e.g. `D0` / `D1` (break_1to2 only). */
  short_label?: string;
  /** Candidate cohort the strategy scores, e.g. `d0_first` (break_1to2 only). */
  cohort?: string;
}

export interface StrategyListResponse {
  strategies: StrategyMeta[];
}

export interface StrategyTrend {
  chg_5d: number | null;
  chg_10d: number | null;
  ma5: number | null;
  ma20: number | null;
  price_vs_ma20_pct: number | null;
  pct_in_20d_range: number | null;
  rise_days_5d: number | null;
}

export interface StrategyPick {
  rank: number;
  code: string;
  name: string;
  board: string;
  board_bk: string;
  board_phase: string;
  board_phase_label: string;
  board_change_pct: number | null;
  /** Share of rising constituents inside the board, 0..1 (0..100 on some feeds). */
  board_breadth: number | null;
  board_chg_5d: number | null;
  board_main_net_inflow_yi: number | null;
  board_activity_label: string;
  price: number | null;
  change_pct: number | null;
  turnover_rate: number | null;
  volume_ratio: number | null;
  amount_yi: number | null;
  main_inflow_pct: number | null;
  activity_score: number | null;
  activity_label: string;
  chase_risk: string;
  chase_risk_label: string;
  estimated_premium_pct: number | null;
  best_entry: string;
  best_entry_label: string;
  trend: StrategyTrend;
  verdict_reasons: string[];
  explain: string;
  score: number;
}

export interface StrategyRejectedSample {
  code: string;
  name: string;
  reason: string;
}

export interface StrategyRejectedGroup {
  count: number;
  samples: StrategyRejectedSample[];
}

export interface StrategyRunResponse {
  ok: boolean;
  strategy: StrategyMeta;
  as_of: string;
  boards_scanned: number;
  boards_matched: number;
  stocks_scanned: number;
  picks: StrategyPick[];
  /** Keyed by verdict bucket (e.g. `chase`, `avoid`). */
  rejected: Record<string, StrategyRejectedGroup>;
  degraded: string[];
  generated_at: string;
}

export interface StrategyBoardRow {
  bk_code: string;
  name: string;
  main_net_inflow_yi: number | null;
  change_pct: number | null;
  /** Share of rising constituents inside the board, 0..1 (0..100 on some feeds). */
  breadth: number | null;
  phase_label: string;
}

/* -------------------------------------------------------------------------- */
/* Break 1-to-2 (断板一进二) contracts                                          */
/* -------------------------------------------------------------------------- */

/**
 * The break strategies share the `StrategyMeta` catalogue but return a payload
 * with a completely different shape: no board scan, no trend block, and the
 * `rejected` field is a map of lists instead of a map of `{count, samples}`.
 * Keeping a separate type keeps both contracts honest.
 */
export interface BreakPickStrengthBreakdown {
  speed: number;
  heat: number;
  position: number;
  quality: number;
}

export interface BreakRejectedItem {
  code: string;
  name: string;
  score: number;
  reason: string;
}

export interface BreakPick {
  rank: number;
  code: string;
  name: string;
  cohort: 'd0_first' | 'd1_first';
  /** Display score, clamped to 0..100 by the backend. */
  score: number;
  /** Raw sort score; can exceed 100, so never render it as a percentage. */
  sort_score: number;
  consecutive_boards: number;
  price: number | null;
  change_pct: number | null;
  turnover_rate: number | null;
  seal_amount_yi: number;
  /** `HHMMSS`, e.g. `092500`. Format before rendering. */
  first_limit_time: string;
  break_count: number;
  limit_up_type: string;
  industry: string;
  float_cap_yi: number | null;
  first_board_strength: number | null;
  first_board_strength_label: string;
  strength_breakdown: BreakPickStrengthBreakdown | null;
  board_speed_pattern: string | null;
  shape: string;
  concept_heat: string;
  theme_rank: number;
  concept_rank: number | null;
  theme: string;
  matched_concept: string;
  matched: Array<{ field: string; value: unknown; lift: number; points: number; tier: string }>;
  tier_hits: Record<string, number>;
  explain: string;
  em_popularity_rank?: number | null;
  em_popularity_bucket?: string | null;
}

export interface BreakStats {
  total: number;
  passed: number;
  hard_gate_blocked: number;
  below_min_score: number;
  cap_excluded: number;
  filtered_non_first: number;
  filtered_universe: number;
  filtered_yizi: number;
  filtered_over_cap_pool: number;
  filtered_cap_unknown: number;
  first_board_count: number;
}

export interface BreakRunResponse {
  ok: boolean;
  strategy: StrategyMeta;
  cohort: string;
  cap_yi: number;
  cap_max_yuan: number;
  cap_meta: Record<string, unknown>;
  /** Sample day (the first-board day), `YYYYMMDD`. */
  as_of: string;
  /** Auction day used to decide next-day promotion, `YYYYMMDD`. */
  auction_day: string;
  space_dragon_label: string;
  dragon_theme: string;
  market_max_height: number;
  promotion_1to2: number | null;
  stats: BreakStats;
  picks: BreakPick[];
  rejected: {
    below_min_score: BreakRejectedItem[];
    hard_gate: BreakRejectedItem[];
    cap_excluded: BreakRejectedItem[];
  };
  degraded: string[];
  hint?: string;
  error?: string;
}

/**
 * Distinguish a break-1to2 payload from a board payload. Board runs have
 * neither `cohort` nor `stats.hard_gate_blocked`.
 */
export function isBreakRun(body: unknown): body is BreakRunResponse {
  if (!body || typeof body !== 'object') return false;
  const candidate = body as { cohort?: unknown; stats?: unknown };
  if (typeof candidate.cohort !== 'string') return false;
  const stats = candidate.stats as { hard_gate_blocked?: unknown } | null | undefined;
  return Boolean(stats) && typeof stats?.hard_gate_blocked === 'number';
}

export interface StrategyOverviewStrategyStat {
  picks_count: number;
  top3_explain?: string[];
}

export interface StrategyOverview {
  as_of: string;
  board_phase_counts: Record<string, number>;
  top_inflow_boards: StrategyBoardRow[];
  top_breadth_boards: StrategyBoardRow[];
  all_strategies: Record<string, StrategyOverviewStrategyStat>;
}

/**
 * Strategy endpoints. `run` performs a full scan (board history + candidate
 * quotes) and can cold-start slowly on the first call of a trading day, so it
 * overrides the client-wide 30s timeout.
 */
export const strategyApi = {
  async list(): Promise<StrategyListResponse> {
    const res = await apiClient.get<StrategyListResponse>('/api/v1/industry/strategy/list');
    return res.data;
  },

  async run(
    strategyId: string,
    limit = 6,
    boardType: BoardType = 'industry',
    options: { tradeDate?: string; usePopularity?: boolean } = {},
  ): Promise<StrategyRunResponse | BreakRunResponse> {
    const params: Record<string, string | number | boolean> = {
      strategy_id: strategyId,
      limit,
      board_type: boardType,
    };
    // Both extras are break_1to2-only; omit them for board strategies so the
    // request stays byte-identical to the pre-break contract.
    if (options.tradeDate) params.trade_date = options.tradeDate;
    if (options.usePopularity != null) params.use_popularity = options.usePopularity;
    const res = await apiClient.get<StrategyRunResponse | BreakRunResponse>(
      '/api/v1/industry/strategy/run',
      {
        params,
        timeout: 90_000,
      },
    );
    return res.data;
  },

  async overview(boardType: BoardType = 'industry'): Promise<StrategyOverview> {
    const res = await apiClient.get<StrategyOverview>('/api/v1/industry/strategy/overview', {
      params: { board_type: boardType },
      timeout: 60_000,
    });
    return res.data;
  },
};
