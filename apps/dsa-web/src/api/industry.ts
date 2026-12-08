import apiClient from './index';

export interface IndustryLeaf {
  name: string;
  code: string;
  index_code: string;
  bk_code: string;
  stock_count: number;
}

export interface IndustryL2Node {
  name: string;
  industry_count: number;
  stock_count: number;
  children: IndustryLeaf[];
}

export interface IndustryL1Node {
  name: string;
  industry_count: number;
  stock_count: number;
  children: IndustryL2Node[];
}

export interface IndustryTreeResponse {
  loaded: boolean;
  level1: IndustryL1Node[];
  level1_count: number;
  level3_count: number;
  stock_count: number;
  source_dir?: string;
  loaded_at?: string;
  message?: string;
}

export interface IndustryStock {
  code: string;
  name: string;
  market: string;
  // Present when the theme endpoint was asked for quotes.
  price?: number | null;
  change_pct?: number | null;
  turnover_rate?: number | null;
  volume_ratio?: number | null;
  amount?: number | null;
}

export interface IndustryConstituentsResponse {
  level: 'l1' | 'l2' | 'l3';
  name: string;
  code: string;
  stock_count: number;
  stocks: IndustryStock[];
  // Present only for level-3 responses.
  sw_l1?: string;
  sw_l2?: string;
  sw_l3?: string;
  sw_l3_code?: string;
  bk_code?: string;
  index_code?: string;
}

export interface DynamicThemeResponse {
  enabled: boolean;
  refresh_hours: number;
  bk_code: string;
  name: string;
  stock_count: number;
  fetched_at: string;
  stale: boolean;
  quotes_available?: boolean;
  stocks: IndustryStock[];
}

/**
 * One row of the board quote table.
 *
 * Fields added after the first release (turnover, capital flow, multi-period
 * momentum, phase) are optional and nullable: when the daily-bar fetch fails
 * the backend returns `metrics_available: false` and leaves every multi-period
 * field `null`, so the UI must degrade instead of assuming numbers.
 */
export interface BoardQuoteRow {
  bk_code: string;
  name: string;
  change_pct: number | null;
  amount: number | null;
  amount_yi?: number | null;
  turnover_rate?: number | null;
  main_net_inflow?: number | null;
  main_net_inflow_yi?: number | null;
  main_inflow_pct?: number | null;
  rise_count: number | null;
  fall_count: number | null;
  flat_count?: number | null;
  breadth?: number | null;
  leader_stock: string;
  leader_code?: string | null;
  leader_change_pct?: number | null;
  stock_count?: number;
  market_cap?: number | null;
  change_speed?: number | null;
  chg_5d?: number | null;
  chg_10d?: number | null;
  rise_days_5d?: number | null;
  amount_ma5?: number | null;
  phase?: string | null;
  phase_label?: string | null;
  metrics_available?: boolean;
  source?: string;
}

export interface BoardQuotesResponse {
  ok: boolean;
  status?: 'eastmoney' | 'aggregated' | 'archived' | 'historical_daily' | 'local_only' | 'unavailable';
  /** live=盘中/最新；archived=本地归档；historical_daily=日线重建 */
  view_mode?: 'live' | 'archived' | 'historical_daily';
  board_type: 'industry' | 'concept';
  source?: string;
  /** Requested trade date when replaying history (`YYYY-MM-DD`). */
  trade_date?: string;
  /** Trading day the quotes belong to (`YYYY-MM-DD`). */
  as_of?: string;
  degraded?: string[];
  /** Cut-off trading day of the multi-period metrics. */
  metrics_as_of?: string;
  /** False when the daily-bar batch failed and every multi-period field is null. */
  metrics_available?: boolean;
  boards: BoardQuoteRow[];
  count: number;
  note?: string;
  error?: string;
  message?: string;
}

/** One daily bar of a board index. */
export interface BoardBar {
  date: string;
  open: number | null;
  close: number | null;
  high: number | null;
  low: number | null;
  volume?: number | null;
  amount?: number | null;
  amplitude_pct?: number | null;
  change_pct?: number | null;
  change?: number | null;
  turnover_pct?: number | null;
}

/** Derived statistics over the returned bar window. */
export interface BoardDailySummary {
  chg_5d?: number | null;
  chg_10d?: number | null;
  rise_days_5d?: number | null;
  amount_ma5?: number | null;
  turnover_ma5?: number | null;
  volatility_5d?: number | null;
  bars_count?: number | null;
}

export interface BoardDailyBatchResponse {
  ok: boolean;
  as_of?: string;
  settled?: boolean;
  series: Record<string, BoardBar[]>;
  summaries: Record<string, BoardDailySummary>;
  error?: string;
  message?: string;
}

export type BoardRole = 'leader' | 'strong' | 'capital';

export interface BoardLeaderRow {
  code: string;
  name: string;
  price: number | null;
  change_pct: number;
  amount: number;
  turnover_rate: number | null;
  volume_ratio: number | null;
  hot_score: number;
  role: BoardRole;
  degraded?: boolean;
}

export interface BoardLeadersResponse {
  industry: { level: 'l1' | 'l2' | 'l3'; name: string; code: string; stock_count: number };
  quotes_available: boolean;
  capital_degraded: boolean;
  leader: BoardLeaderRow[];
  strong: BoardLeaderRow[];
  capital: BoardLeaderRow[];
}

export const industryApi = {
  async getTree(l1?: string): Promise<IndustryTreeResponse> {
    const res = await apiClient.get<IndustryTreeResponse>('/api/v1/industry/tree', {
      params: l1 ? { l1 } : undefined,
    });
    return res.data;
  },

  async getConstituents(industry: string): Promise<IndustryConstituentsResponse> {
    const res = await apiClient.get<IndustryConstituentsResponse>('/api/v1/industry/constituents', {
      params: { industry },
    });
    return res.data;
  },

  async getDynamicThemes(includeQuotes = true): Promise<DynamicThemeResponse> {
    const res = await apiClient.get<DynamicThemeResponse>('/api/v1/industry/dynamic-themes', {
      params: { include_quotes: includeQuotes },
    });
    return res.data;
  },

  async getBoardLeaders(industry: string, limit = 3): Promise<BoardLeadersResponse> {
    const res = await apiClient.get<BoardLeadersResponse>('/api/v1/industry/leaders', {
      params: { industry, limit },
    });
    return res.data;
  },

  async getBoardQuotes(
    boardType: 'industry' | 'concept',
    forceRefresh = false,
    includeMetrics = true,
    tradeDate?: string,
  ): Promise<BoardQuotesResponse> {
    const res = await apiClient.get<BoardQuotesResponse>('/api/v1/industry/board-quotes', {
      params: {
        board_type: boardType,
        force_refresh: forceRefresh,
        include_metrics: includeMetrics,
        ...(tradeDate ? { trade_date: tradeDate } : {}),
      },
      // A cold board pull (Eastmoney + 60-day metrics) measures ~60s; the
      // client-wide 30s timeout would abort it and wrongly show "unavailable".
      timeout: 120000,
    });
    return res.data;
  },

  async getBoardDailyBatch(
    bkCodes: string[],
    limit = 60,
    asOf = '',
  ): Promise<BoardDailyBatchResponse> {
    const res = await apiClient.get<BoardDailyBatchResponse>('/api/v1/industry/board-daily-batch', {
      params: {
        bk_codes: bkCodes.join(','),
        limit,
        ...(asOf ? { as_of: asOf } : {}),
      },
      timeout: 60000,
    });
    return res.data;
  },
};
