import apiClient from './index';

/** Board shape classified by the backend for one limit-up stock. */
export type LadderBoardType = 'yizi' | 't_word' | 'normal' | 'broken';

/** Industry tag attached to one ladder rung. */
export interface LadderIndustryCount {
  name: string;
  count: number;
}

/** One limit-up stock inside a ladder rung. */
export interface LadderStock {
  code: string;
  name: string;
  price: number | null;
  change_pct: number | null;
  /** Consecutive limit-up days used for the ladder grouping. */
  consecutive_boards: number;
  /** Raw streak as reported upstream, before any normalisation. */
  consecutive_boards_raw?: number | null;
  industry?: string | null;
  /** Sealed order amount in 100M CNY. */
  seal_amount_yi?: number | null;
  /** How many times the limit-up seal was broken during the session. */
  break_count?: number | null;
  /** HHMMSS string such as `093015`. */
  first_limit_time?: string | null;
  last_limit_time?: string | null;
  turnover_rate?: number | null;
  amount_yi?: number | null;
  /** Human readable streak such as `7天7板`. */
  limit_stat?: string | null;
  board_type?: LadderBoardType | string | null;
  is_yizi?: boolean;
  /** Composite 0..100 seal quality score. */
  seal_strength?: number | null;
}

/** One rung of the ladder: every stock sharing the same streak length. */
export interface LadderLevel {
  level: number;
  count: number;
  avg_seal_strength?: number | null;
  industries: LadderIndustryCount[];
  stocks: LadderStock[];
}

/** Promotion statistics for one step of the ladder (`from` board -> `to` board). */
export interface LadderPromotionStep {
  from: number;
  to: number;
  total: number;
  promoted: number;
  /** 0..1 share of `total` that promoted. */
  rate: number | null;
}

export interface LadderHighestSuccessor {
  code: string;
  name: string;
  level: number;
}

export interface LadderPromotion {
  /** False when yesterday's pool is missing, so no rate can be computed. */
  available: boolean;
  /** 0..1 overall promotion rate. */
  promotion_rate: number | null;
  promoted: number;
  failed: number;
  by_level: LadderPromotionStep[];
  highest_successor?: LadderHighestSuccessor | null;
}

export interface LadderResponse {
  ok: boolean;
  as_of: string;
  total: number;
  max_level: number;
  broken_count: number;
  yizi_count: number;
  /** Level (as a string key) -> stock count. */
  distribution: Record<string, number>;
  /** Rungs sorted by `level` descending; stocks sorted by seal strength. */
  levels: LadderLevel[];
  promotion?: LadderPromotion | null;
  /** Unknown codes explain why part of the payload is degraded. */
  degraded: string[];
}

/** Lightweight payload for refreshing only the distribution chart. */
export interface LadderLevelsResponse {
  distribution: Record<string, number>;
  max_level: number;
  total: number;
}

/**
 * Limit-up ladder endpoints. The pool can cold-start slowly on the first pull
 * of a trading session, so both calls override the client-wide 30s timeout.
 */
export const ladderApi = {
  async get(asOf?: string): Promise<LadderResponse> {
    const res = await apiClient.get<LadderResponse>('/api/v1/ladder/', {
      params: asOf ? { as_of: asOf } : undefined,
      timeout: 60_000,
    });
    return res.data;
  },

  async getLevels(): Promise<LadderLevelsResponse> {
    const res = await apiClient.get<LadderLevelsResponse>('/api/v1/ladder/levels', {
      timeout: 60_000,
    });
    return res.data;
  },
};
