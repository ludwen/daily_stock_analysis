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
  ): Promise<StrategyRunResponse> {
    const res = await apiClient.get<StrategyRunResponse>('/api/v1/industry/strategy/run', {
      params: { strategy_id: strategyId, limit, board_type: boardType },
      timeout: 90_000,
    });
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
