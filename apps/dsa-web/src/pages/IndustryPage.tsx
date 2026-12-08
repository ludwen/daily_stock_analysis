import React from 'react';
import { useCallback, useEffect, useMemo, useState } from 'react';
import { useSearchParams } from 'react-router-dom';
import {
  ChevronDown,
  ChevronRight,
  Columns3,
  Download,
  Filter,
  Layers,
  RefreshCw,
  Search,
  TriangleAlert,
  X,
} from 'lucide-react';
import { industryApi } from '../api/industry';
import type {
  BoardBar,
  BoardLeadersResponse,
  BoardQuoteRow,
  BoardQuotesResponse,
  DynamicThemeResponse,
  IndustryConstituentsResponse,
  IndustryL1Node,
  IndustryTreeResponse,
} from '../api/industry';
import { AppPage, Badge, Button, EmptyState, Loading, PageHeader } from '../components/common';
import { useUiLanguage } from '../contexts/UiLanguageContext';

type Tab = 'tree' | 'quotes' | 'theme';
type LangKey = 'zh' | 'en';

const TREE_TEXT = {
  zh: {
    title: '申万行业',
    subtitle: '三级行业分类与成分股，数据来自本地快照',
    tabTree: '行业树',
    tabQuotes: '板块行情',
    tabTheme: '动态题材',
    searchPlaceholder: '搜索行业名或代码',
    level1: '一级',
    level3: '三级',
    level1Full: '一级行业',
    level2Full: '二级行业',
    level3Full: '三级行业',
    view: '查看',
    viewConstituents: '查看该行业全部成分股',
    mergedHint: '含下属三级行业合并去重',
    stocks: '只',
    stocksUnit: '只',
    level3Unit: '三级',
    turnover: '换手',
    volumeRatio: '量比',
    quotesMissing: '行情未取到',
    sourceCol: '来源',
    sourceEm: '东财',
    sourceAggregated: '成分股聚合',
    boardSearch: '搜索板块名或 BK 代码',
    noBoardMatch: '没有符合筛选条件的板块',
    quotesAggregated: '东财不可用，已用成分股等权聚合（口径与板块指数存在差异）',
    roleLeader: '龙头',
    roleStrong: '强势',
    roleCapital: '资金青睐',
    noRoleMatch: '暂无符合',
    degradedHint: '降级判定',
    selectPrompt: '从左侧选择一个三级行业查看成分股',
    stockCode: '代码',
    stockName: '名称',
    market: '市场',
    empty: '暂无数据',
    loadError: '加载失败',
    notLoaded: '申万行业快照未加载，请先执行 python main.py --sync-industry',
    quotesHint: '东财口径：BK 代码、成交额、涨跌家数、领涨股',
    quotesUnavailable: '板块行情暂不可用（东财接口受限，不影响选股主链路）',
    boardName: '板块',
    changePct: '涨跌幅',
    amount: '成交额',
    breadth: '涨/跌',
    leader: '领涨股',
    themeName: '题材股（BK1717）',
    themeHint: '滚动热点池，与申万行业树分开存储',
    themeEmpty: '题材股快照为空，可执行 python main.py --sync-industry --refresh-theme 刷新',

    // 板块行情看板
    filters: '筛选',
    clearFilters: '清除筛选',
    keyword: '关键字',
    direction: '涨跌方向',
    dirAll: '全部',
    dirUp: '仅上涨',
    dirDown: '仅下跌',
    dirFlat: '平盘',
    minAmount: '最低成交额',
    minBreadth: '最低涨跌家数占比',
    flow: '主力资金',
    flowAll: '全部',
    flowIn: '净流入',
    flowOut: '净流出',
    phaseFilter: '板块阶段',
    phaseUnavailable: '多周期指标不可用',
    range5: '5日涨幅',
    range5All: '全部',
    range5Up: '5日涨超 3%',
    range5Down: '5日跌超 3%',
    matched: '命中',
    total: '总',
    metricsBanner: '多周期指标暂不可用（板块日线拉取失败），仅显示当日行情',
    tradeDateLabel: '交易日',
    tradeDateClear: '最新',
    historicalArchived: '历史快照（本地归档板块行情）',
    historicalRebuilt:
      '历史快照（归档缺失，由板块日线重建；涨跌家数/领涨股可能为空）',
    historicalDegraded: '部分历史字段不可用，详见 degraded 标记',
    columns: '列显示',
    colChg5d: '5日涨幅',
    colChg10d: '10日涨幅',
    colTurnover: '换手率',
    colMainPct: '主力净占比',
    colPhase: '阶段',
    exportCsv: '导出 CSV',
    pageSize: '每页',
    prevPage: '上一页',
    nextPage: '下一页',
    pageInfo: '第 {page} / {pages} 页',
    barsLoading: '正在加载日线…',
    barsUnavailable: '日线不可用',
    asOf: '交易日',
    metricsAsOf: '指标截止',
    colChg5dShort: '5日',
    colChg10dShort: '10日',
    colAmountYi: '成交额(亿)',
    colMainInflow: '主力净流入(亿)',
    colBreadth: '涨跌家数',
    colLeader: '领涨股',
    colPhaseShort: '阶段',
    bkCode: 'BK',
    expandHint: '点击行查看近 60 日收盘走势',
    riseDays5d: '5日上涨',
    amountMa5: '5日均额',
    volatility5d: '波动',
    sparklineLabel: '近 60 日收盘走势',
    resetSort: '恢复默认排序',
  },
  en: {
    title: 'Shenwan Industries',
    subtitle: 'Three-level industry tree and constituents from the local snapshot',
    tabTree: 'Industry tree',
    tabQuotes: 'Board quotes',
    tabTheme: 'Dynamic themes',
    searchPlaceholder: 'Search industry name or code',
    level1: 'L1',
    level3: 'L3',
    level1Full: 'Level 1',
    level2Full: 'Level 2',
    level3Full: 'Level 3',
    view: 'View',
    viewConstituents: 'View all constituents of this industry',
    mergedHint: 'merged from level-3 children, de-duplicated',
    stocks: 'stocks',
    stocksUnit: 'stocks',
    level3Unit: 'L3',
    turnover: 'Turnover',
    volumeRatio: 'Vol ratio',
    quotesMissing: 'No quote',
    sourceCol: 'Source',
    sourceEm: 'Eastmoney',
    sourceAggregated: 'Aggregated',
    boardSearch: 'Search board name or BK code',
    noBoardMatch: 'No board matches the filters',
    quotesAggregated: 'Eastmoney unavailable; aggregated from constituents (may differ from the board index)',
    roleLeader: 'Leader',
    roleStrong: 'Strong',
    roleCapital: 'Capital',
    noRoleMatch: 'None',
    degradedHint: 'degraded',
    selectPrompt: 'Select a level-3 industry on the left',
    stockCode: 'Code',
    stockName: 'Name',
    market: 'Market',
    empty: 'No data',
    loadError: 'Failed to load',
    notLoaded: 'Shenwan snapshot not loaded. Run: python main.py --sync-industry',
    quotesHint: 'Eastmoney feed: BK code, amount, rise/fall counts, leader',
    quotesUnavailable: 'Board quotes unavailable (Eastmoney restricted; screening unaffected)',
    boardName: 'Board',
    changePct: 'Change',
    amount: 'Amount',
    breadth: 'Rise/Fall',
    leader: 'Leader',
    themeName: 'Dynamic themes (BK1717)',
    themeHint: 'Rolling hot-theme pool, stored separately from the industry tree',
    themeEmpty: 'Theme snapshot empty. Run: python main.py --sync-industry --refresh-theme',

    filters: 'Filters',
    clearFilters: 'Clear filters',
    keyword: 'Keyword',
    direction: 'Direction',
    dirAll: 'All',
    dirUp: 'Up only',
    dirDown: 'Down only',
    dirFlat: 'Flat',
    minAmount: 'Min turnover',
    minBreadth: 'Min rise ratio',
    flow: 'Main capital',
    flowAll: 'All',
    flowIn: 'Inflow',
    flowOut: 'Outflow',
    phaseFilter: 'Board phase',
    phaseUnavailable: 'Multi-period metrics unavailable',
    range5: '5-day change',
    range5All: 'All',
    range5Up: '5D > 3%',
    range5Down: '5D < -3%',
    matched: 'Matched',
    total: 'total',
    metricsBanner: 'Multi-period metrics unavailable (board daily bars failed); showing today only',
    tradeDateLabel: 'Trade date',
    tradeDateClear: 'Latest',
    historicalArchived: 'Historical snapshot (local archived board quotes)',
    historicalRebuilt:
      'Historical snapshot (rebuilt from board daily bars; rise/fall counts and leaders may be missing)',
    historicalDegraded: 'Some historical fields are degraded; see degraded codes',
    columns: 'Columns',
    colChg5d: '5D change',
    colChg10d: '10D change',
    colTurnover: 'Turnover rate',
    colMainPct: 'Main net %',
    colPhase: 'Phase',
    exportCsv: 'Export CSV',
    pageSize: 'Per page',
    prevPage: 'Previous',
    nextPage: 'Next',
    pageInfo: 'Page {page} / {pages}',
    barsLoading: 'Loading daily bars…',
    barsUnavailable: 'Daily bars unavailable',
    asOf: 'Trading day',
    metricsAsOf: 'Metrics as of',
    colChg5dShort: '5D',
    colChg10dShort: '10D',
    colAmountYi: 'Amount (100M)',
    colMainInflow: 'Main inflow (100M)',
    colBreadth: 'Rise/Fall',
    colLeader: 'Leader',
    colPhaseShort: 'Phase',
    bkCode: 'BK',
    expandHint: 'Click a row to see the last 60 closes',
    riseDays5d: 'Up days (5D)',
    amountMa5: 'Avg amount (5D)',
    volatility5d: 'Vol',
    sparklineLabel: 'Close over the last 60 sessions',
    resetSort: 'Reset to default sort',
  },
};

type TreeText = typeof TREE_TEXT.zh;

const formatAmount = (value: number | null): string => {
  if (value == null || Number.isNaN(value)) return '--';
  if (Math.abs(value) >= 1e8) return `${(value / 1e8).toFixed(2)} 亿`;
  if (Math.abs(value) >= 1e4) return `${(value / 1e4).toFixed(1)} 万`;
  return String(Math.round(value));
};

const formatPct = (value: number | null): string => {
  if (value == null || Number.isNaN(value)) return '--';
  return `${value > 0 ? '+' : ''}${value.toFixed(2)}%`;
};

const pctClass = (value: number | null): string => {
  if (value == null) return 'text-muted-text';
  if (value > 0) return 'text-danger';
  if (value < 0) return 'text-success';
  return 'text-secondary-text';
};

/** Signed 100M-CNY figure; the sign matters more than the digits here. */
const formatYi = (value: number | null): string => {
  if (value == null || Number.isNaN(value)) return '--';
  return `${value > 0 ? '+' : ''}${value.toFixed(2)}`;
};

/** Turnover in 100M CNY, preferring the backend's pre-divided field. */
const amountYiOf = (row: BoardQuoteRow): number | null => {
  if (row.amount_yi != null && !Number.isNaN(row.amount_yi)) return row.amount_yi;
  if (row.amount != null && !Number.isNaN(row.amount)) return row.amount / 1e8;
  return null;
};

/** Main net inflow in 100M CNY. */
const mainInflowYiOf = (row: BoardQuoteRow): number | null => {
  if (row.main_net_inflow_yi != null && !Number.isNaN(row.main_net_inflow_yi)) return row.main_net_inflow_yi;
  if (row.main_net_inflow != null && !Number.isNaN(row.main_net_inflow)) return row.main_net_inflow / 1e8;
  return null;
};

/** Rise ratio in 0..1, preferring the backend's `breadth` field. */
const breadthOf = (row: BoardQuoteRow): number | null => {
  if (row.breadth != null && !Number.isNaN(row.breadth)) return row.breadth;
  const rise = row.rise_count ?? 0;
  const fall = row.fall_count ?? 0;
  const flat = row.flat_count ?? 0;
  const total = rise + fall + flat;
  return total > 0 ? rise / total : null;
};

const PHASE_KEYS = ['rising', 'starting', 'fading', 'frozen', 'range'] as const;
type PhaseKey = (typeof PHASE_KEYS)[number];

const PHASE_LABELS: Record<LangKey, Record<PhaseKey, string>> = {
  zh: { rising: '主升', starting: '启动', fading: '退潮', frozen: '冰点', range: '震荡' },
  en: { rising: 'Rising', starting: 'Starting', fading: 'Fading', frozen: 'Frozen', range: 'Range' },
};

const normalizePhase = (phase: string | null | undefined): PhaseKey | null => {
  if (!phase) return null;
  return (PHASE_KEYS as readonly string[]).includes(phase) ? (phase as PhaseKey) : null;
};

const phaseBadgeVariant = (phase: PhaseKey): 'danger' | 'warning' | 'success' | 'info' | 'default' => {
  if (phase === 'rising') return 'danger';
  if (phase === 'starting') return 'warning';
  if (phase === 'fading') return 'success';
  if (phase === 'range') return 'info';
  return 'default';
};

type SortKey =
  | 'change_pct'
  | 'amount'
  | 'turnover_rate'
  | 'main_net_inflow'
  | 'main_inflow_pct'
  | 'breadth'
  | 'chg_5d'
  | 'chg_10d'
  | 'leader_change_pct'
  | 'name'
  | 'bk_code';

const SORT_KEYS: SortKey[] = [
  'change_pct',
  'amount',
  'turnover_rate',
  'main_net_inflow',
  'main_inflow_pct',
  'breadth',
  'chg_5d',
  'chg_10d',
  'leader_change_pct',
  'name',
  'bk_code',
];

const isSortKey = (value: string | null): value is SortKey =>
  value != null && (SORT_KEYS as string[]).includes(value);

type SortOrder = 'asc' | 'desc';

/** Comparable value for a row; `null` means "this board has no such metric". */
const sortValueOf = (row: BoardQuoteRow, key: SortKey): number | string | null => {
  switch (key) {
    case 'change_pct':
      return row.change_pct ?? null;
    case 'amount':
      return amountYiOf(row);
    case 'turnover_rate':
      return row.turnover_rate ?? null;
    case 'main_net_inflow':
      return mainInflowYiOf(row);
    case 'main_inflow_pct':
      return row.main_inflow_pct ?? null;
    case 'breadth':
      return breadthOf(row);
    case 'chg_5d':
      return row.chg_5d ?? null;
    case 'chg_10d':
      return row.chg_10d ?? null;
    case 'leader_change_pct':
      return row.leader_change_pct ?? null;
    case 'name':
      return row.name ?? '';
    case 'bk_code':
      return row.bk_code ?? '';
  }
};

type ColumnKey =
  | 'board'
  | 'change_pct'
  | 'chg_5d'
  | 'chg_10d'
  | 'amount'
  | 'turnover_rate'
  | 'main_net_inflow'
  | 'main_inflow_pct'
  | 'breadth'
  | 'leader'
  | 'phase';

const COLUMN_ORDER: ColumnKey[] = [
  'board',
  'change_pct',
  'chg_5d',
  'chg_10d',
  'amount',
  'turnover_rate',
  'main_net_inflow',
  'main_inflow_pct',
  'breadth',
  'leader',
  'phase',
];

type ToggleableColumn = 'chg_5d' | 'chg_10d' | 'turnover_rate' | 'main_inflow_pct' | 'phase';

const TOGGLEABLE_COLUMNS: ToggleableColumn[] = [
  'chg_5d',
  'chg_10d',
  'turnover_rate',
  'main_inflow_pct',
  'phase',
];

/** Columns that only exist when the board daily-bar batch succeeded. */
const isMetricsColumn = (key: ColumnKey): boolean =>
  key === 'chg_5d' || key === 'chg_10d' || key === 'phase';

const PAGE_SIZES = [50, 100, 200] as const;
type PageSize = (typeof PAGE_SIZES)[number];

/** Breadth presets: one click to "most of the board is up". */
const BREADTH_STEPS = [0, 20, 40, 60, 80] as const;

interface BarState {
  status: 'loading' | 'ready' | 'error';
  bars: BoardBar[];
}

/**
 * Visual marker for the Shenwan hierarchy level.
 *
 * The tree relies on indentation alone to convey depth, which is hard to scan.
 * A short L1/L2/L3 tag next to each name makes the level explicit at a glance
 * and matches the `sw_l1`/`sw_l2`/`sw_l3` naming used by the API.
 */
const LevelBadge: React.FC<{ level: 'l1' | 'l2' | 'l3' }> = ({ level }) => {
  const styles: Record<string, string> = {
    l1: 'border-[hsl(var(--primary))] text-[hsl(var(--primary))] font-semibold',
    l2: 'border-secondary-text/60 text-secondary-text',
    l3: 'border-border text-muted-text',
  };
  return (
    <span
      className={`shrink-0 rounded border px-1 py-px font-mono text-[9px] leading-none ${styles[level]}`}
    >
      {level.toUpperCase()}
    </span>
  );
};

/**
 * Inline close-price sparkline for an expanded board row.
 *
 * Pure `<svg>` on purpose: 60 points per row does not justify a charting
 * dependency, and `preserveAspectRatio="none"` lets it stretch to the row.
 */
const Sparkline: React.FC<{ bars: BoardBar[]; label: string }> = ({ bars, label }) => {
  const closes = bars
    .map((bar) => bar.close)
    .filter((value): value is number => typeof value === 'number' && !Number.isNaN(value));

  if (closes.length < 2) {
    return <div className="h-12 w-full rounded bg-elevated/40" />;
  }

  const min = Math.min(...closes);
  const max = Math.max(...closes);
  const span = max - min || 1;
  const step = 200 / (closes.length - 1);
  const points = closes
    .map((close, index) => `${(index * step).toFixed(2)},${(52 - ((close - min) / span) * 48).toFixed(2)}`)
    .join(' ');
  const rising = closes[closes.length - 1] >= closes[0];

  return (
    <svg
      viewBox="0 0 200 56"
      preserveAspectRatio="none"
      className={`h-12 w-full ${rising ? 'text-danger' : 'text-success'}`}
      role="img"
      aria-label={label}
      data-testid="board-sparkline"
    >
      <polyline
        points={points}
        fill="none"
        strokeWidth={1.5}
        stroke="currentColor"
        vectorEffect="non-scaling-stroke"
      />
    </svg>
  );
};

const columnLabel = (text: TreeText, key: ColumnKey): string => {
  switch (key) {
    case 'board':
      return text.boardName;
    case 'change_pct':
      return text.changePct;
    case 'chg_5d':
      return text.colChg5dShort;
    case 'chg_10d':
      return text.colChg10dShort;
    case 'amount':
      return text.colAmountYi;
    case 'turnover_rate':
      return text.colTurnover;
    case 'main_net_inflow':
      return text.colMainInflow;
    case 'main_inflow_pct':
      return text.colMainPct;
    case 'breadth':
      return text.colBreadth;
    case 'leader':
      return text.colLeader;
    case 'phase':
      return text.colPhaseShort;
  }
};

const toggleableColumnLabel = (text: TreeText, key: ToggleableColumn): string => {
  switch (key) {
    case 'chg_5d':
      return text.colChg5d;
    case 'chg_10d':
      return text.colChg10d;
    case 'turnover_rate':
      return text.colTurnover;
    case 'main_inflow_pct':
      return text.colMainPct;
    case 'phase':
      return text.colPhase;
  }
};

/** CSV field escaping: quote when the value contains a delimiter or a quote. */
const csvCell = (value: string | number | null): string => {
  if (value == null) return '';
  const raw = String(value);
  return /[",\n\r]/.test(raw) ? `"${raw.replace(/"/g, '""')}"` : raw;
};

export interface BoardQuotesPanelProps {
  quotes: BoardQuotesResponse | null;
  loading: boolean;
  text: TreeText;
  langKey: LangKey;
}

/**
 * Board-quote board view: filters, sorting, column visibility, pagination,
 * inline daily bars and CSV export.
 *
 * All view state lives in the URL query so a refresh (or a shared link) keeps
 * the same slice of the market on screen.
 */
const BoardQuotesPanel: React.FC<BoardQuotesPanelProps> = ({ quotes, loading, text, langKey }) => {
  const [searchParams, setSearchParams] = useSearchParams();
  const [filtersOpen, setFiltersOpen] = useState(true);
  const [columnsOpen, setColumnsOpen] = useState(false);
  const [expandedRow, setExpandedRow] = useState<string | null>(null);
  const [barState, setBarState] = useState<Record<string, BarState>>({});

  const updateQuery = useCallback(
    (updates: Record<string, string | null>, resetPage = true) => {
      setSearchParams(
        (prev) => {
          const next = new URLSearchParams(prev);
          Object.entries(updates).forEach(([key, value]) => {
            if (value == null || value === '') next.delete(key);
            else next.set(key, value);
          });
          if (resetPage) next.delete('bp');
          return next;
        },
        { replace: true },
      );
    },
    [setSearchParams],
  );

  const rows = useMemo(() => quotes?.boards ?? [], [quotes]);

  const keyword = searchParams.get('bq') ?? '';
  const direction = searchParams.get('bdir') ?? 'all';
  const minAmountRaw = searchParams.get('bamt') ?? '';
  const minBreadthRaw = searchParams.get('bbr') ?? '';
  const flow = searchParams.get('bflow') ?? 'all';
  const phasesRaw = searchParams.get('bph') ?? '';
  const range5 = searchParams.get('br5') ?? 'all';
  const sortParam = searchParams.get('bs');
  const orderParam = searchParams.get('bo');
  const hiddenParam = searchParams.get('bc') ?? '';
  const pageSizeRaw = searchParams.get('bps') ?? '';
  const pageRaw = searchParams.get('bp') ?? '1';

  const sortKey: SortKey | null = isSortKey(sortParam) ? sortParam : null;
  const sortOrder: SortOrder = orderParam === 'asc' ? 'asc' : 'desc';

  const activePhases = useMemo(() => {
    const next = new Set<PhaseKey>();
    phasesRaw.split(',').forEach((item) => {
      if ((PHASE_KEYS as readonly string[]).includes(item)) next.add(item as PhaseKey);
    });
    return next;
  }, [phasesRaw]);

  const hiddenColumns = useMemo(() => new Set(hiddenParam.split(',').filter(Boolean)), [hiddenParam]);

  const pageSize: PageSize = (PAGE_SIZES as readonly number[]).includes(Number(pageSizeRaw))
    ? (Number(pageSizeRaw) as PageSize)
    : 50;
  const requestedPage = Math.max(1, Number(pageRaw) || 1);

  // The response marks the whole payload, and rows echo it individually; both
  // must agree before the multi-period columns are trusted.
  const metricsAvailable =
    quotes?.metrics_available !== false
    && !(rows.length > 0 && rows.every((row) => row.metrics_available === false));

  const visibleColumns = useMemo(
    () => COLUMN_ORDER.filter((key) => {
      if (isMetricsColumn(key) && !metricsAvailable) return false;
      if ((TOGGLEABLE_COLUMNS as readonly string[]).includes(key) && hiddenColumns.has(key)) return false;
      return true;
    }),
    [hiddenColumns, metricsAvailable],
  );

  const filteredRows = useMemo(() => {
    const needle = keyword.trim().toLowerCase();
    const minAmountYi = Number(minAmountRaw) > 0 ? Number(minAmountRaw) : 0;
    const minBreadth = Number(minBreadthRaw) > 0 ? Number(minBreadthRaw) / 100 : 0;

    return rows.filter((row) => {
      if (needle) {
        const inName = row.name.toLowerCase().includes(needle);
        const inCode = (row.bk_code ?? '').toLowerCase().includes(needle);
        if (!inName && !inCode) return false;
      }

      const change = row.change_pct;
      if (direction === 'up' && !(change != null && change > 0)) return false;
      if (direction === 'down' && !(change != null && change < 0)) return false;
      if (direction === 'flat' && !(change != null && change === 0)) return false;

      if (minAmountYi > 0) {
        const amountYi = amountYiOf(row);
        if (amountYi == null || amountYi < minAmountYi) return false;
      }

      if (minBreadth > 0) {
        const breadth = breadthOf(row);
        if (breadth == null || breadth < minBreadth) return false;
      }

      if (flow !== 'all') {
        const inflow = mainInflowYiOf(row);
        if (inflow == null) return false;
        if (flow === 'in' && inflow <= 0) return false;
        if (flow === 'out' && inflow >= 0) return false;
      }

      if (activePhases.size > 0) {
        const phase = normalizePhase(row.phase);
        if (!phase || !activePhases.has(phase)) return false;
      }

      if (range5 === 'up' && !(row.chg_5d != null && row.chg_5d > 3)) return false;
      if (range5 === 'down' && !(row.chg_5d != null && row.chg_5d < -3)) return false;

      return true;
    });
  }, [rows, keyword, direction, minAmountRaw, minBreadthRaw, flow, activePhases, range5]);

  const sortedRows = useMemo(() => {
    // Default view matches Eastmoney: biggest gainers first.
    const effectiveKey: SortKey = sortKey ?? 'change_pct';
    const effectiveOrder: SortOrder = sortKey ? sortOrder : 'desc';

    return [...filteredRows].sort((left, right) => {
      const a = sortValueOf(left, effectiveKey);
      const b = sortValueOf(right, effectiveKey);

      // Boards missing a metric always sink: a null 5-day change must never
      // outrank a real number in either direction.
      if (a == null && b == null) return 0;
      if (a == null) return 1;
      if (b == null) return -1;

      if (typeof a === 'string' || typeof b === 'string') {
        const leftText = String(a);
        const rightText = String(b);
        return effectiveOrder === 'asc'
          ? leftText.localeCompare(rightText, 'zh-CN')
          : rightText.localeCompare(leftText, 'zh-CN');
      }
      return effectiveOrder === 'asc' ? a - b : b - a;
    });
  }, [filteredRows, sortKey, sortOrder]);

  const totalPages = Math.max(1, Math.ceil(sortedRows.length / pageSize));
  const currentPage = Math.min(requestedPage, totalPages);
  const pageRows = sortedRows.slice((currentPage - 1) * pageSize, currentPage * pageSize);

  const hasActiveFilter =
    keyword.trim() !== ''
    || direction !== 'all'
    || Number(minAmountRaw) > 0
    || Number(minBreadthRaw) > 0
    || flow !== 'all'
    || activePhases.size > 0
    || range5 !== 'all';

  const handleSort = (key: SortKey) => {
    if (sortKey !== key) {
      const textual = key === 'name' || key === 'bk_code';
      updateQuery({ bs: key, bo: textual ? 'asc' : null });
      return;
    }
    if (sortOrder === 'desc') {
      updateQuery({ bs: key, bo: 'asc' });
      return;
    }
    // Third click on the same header drops back to the default view.
    updateQuery({ bs: null, bo: null });
  };

  const clearFilters = () => {
    updateQuery({ bq: null, bdir: null, bamt: null, bbr: null, bflow: null, bph: null, br5: null });
  };

  const togglePhase = (phase: PhaseKey) => {
    const next = new Set(activePhases);
    if (next.has(phase)) next.delete(phase);
    else next.add(phase);
    updateQuery({ bph: Array.from(next).join(',') || null });
  };

  const toggleColumn = (column: ToggleableColumn) => {
    const next = new Set(hiddenColumns);
    if (next.has(column)) next.delete(column);
    else next.add(column);
    updateQuery({ bc: Array.from(next).join(',') || null }, false);
  };

  const loadBars = useCallback((code: string) => {
    setBarState((prev) => (prev[code] ? prev : { ...prev, [code]: { status: 'loading', bars: [] } }));
    industryApi
      .getBoardDailyBatch([code])
      .then((response) => {
        const bars = response?.series?.[code] ?? [];
        setBarState((prev) => ({
          ...prev,
          [code]: { status: bars.length ? 'ready' : 'error', bars },
        }));
      })
      .catch(() => {
        setBarState((prev) => ({ ...prev, [code]: { status: 'error', bars: [] } }));
      });
  }, []);

  const toggleRow = (row: BoardQuoteRow) => {
    const code = row.bk_code;
    if (!code) return;
    setExpandedRow((prev) => (prev === code ? null : code));
    // Bars are cached per board: reopening a row must not refetch.
    if (!barState[code]) loadBars(code);
  };

  const exportCsv = () => {
    const header = visibleColumns.map((key) => columnLabel(text, key));
    const lines = [header.map(csvCell).join(',')];

    sortedRows.forEach((row) => {
      const values = visibleColumns.map((key): string | number | null => {
        switch (key) {
          case 'board':
            return `${row.name} ${row.bk_code ?? ''}`.trim();
          case 'change_pct':
            return row.change_pct;
          case 'chg_5d':
            return row.chg_5d ?? null;
          case 'chg_10d':
            return row.chg_10d ?? null;
          case 'amount':
            return amountYiOf(row);
          case 'turnover_rate':
            return row.turnover_rate ?? null;
          case 'main_net_inflow':
            return mainInflowYiOf(row);
          case 'main_inflow_pct':
            return row.main_inflow_pct ?? null;
          case 'breadth':
            return row.rise_count;
          case 'leader':
            return row.leader_stock || null;
          case 'phase':
            return row.phase_label || row.phase || null;
        }
      });
      lines.push(values.map(csvCell).join(','));
    });

    const blob = new Blob([`\uFEFF${lines.join('\r\n')}`], { type: 'text/csv;charset=utf-8;' });
    if (typeof URL.createObjectURL !== 'function') return;
    const url = URL.createObjectURL(blob);
    const anchor = document.createElement('a');
    anchor.href = url;
    anchor.download = `board-quotes-${quotes?.as_of ?? 'latest'}.csv`;
    document.body.appendChild(anchor);
    anchor.click();
    anchor.remove();
    if (typeof URL.revokeObjectURL === 'function') URL.revokeObjectURL(url);
  };

  const sortIndicator = (key: SortKey): string => {
    if (sortKey !== key) return '';
    return sortOrder === 'desc' ? ' ▼' : ' ▲';
  };

  const sortHeader = (key: SortKey, label: string, className: string) => (
    <th key={key} className={className}>
      <button
        type="button"
        onClick={() => handleSort(key)}
        data-testid={`sort-${key}`}
        aria-label={sortKey === key ? `${label}${sortIndicator(key)}` : label}
        className={`inline-flex items-center gap-0.5 text-xs hover:text-foreground ${
          sortKey === key ? 'text-foreground' : 'text-secondary-text'
        }`}
      >
        {label}
        <span aria-hidden="true" className="font-mono text-[10px]">
          {sortIndicator(key)}
        </span>
      </button>
    </th>
  );

  const headFor = (key: ColumnKey): React.ReactNode => {
    switch (key) {
      case 'board':
        return (
          <th key={key} className="py-2 pr-3 text-left">
            <div className="flex items-center gap-2">
              <button
                type="button"
                onClick={() => handleSort('name')}
                data-testid="sort-name"
                className={`inline-flex items-center gap-0.5 text-xs hover:text-foreground ${
                  sortKey === 'name' ? 'text-foreground' : 'text-secondary-text'
                }`}
              >
                {text.boardName}
                <span aria-hidden="true" className="font-mono text-[10px]">
                  {sortIndicator('name')}
                </span>
              </button>
              <button
                type="button"
                onClick={() => handleSort('bk_code')}
                data-testid="sort-bk_code"
                aria-label={text.bkCode}
                className={`font-mono text-[10px] hover:text-foreground ${
                  sortKey === 'bk_code' ? 'text-foreground' : 'text-muted-text'
                }`}
              >
                {text.bkCode}
                <span aria-hidden="true">{sortIndicator('bk_code')}</span>
              </button>
            </div>
          </th>
        );
      case 'change_pct':
        return sortHeader('change_pct', text.changePct, 'py-2 pr-3 text-right');
      case 'chg_5d':
        return sortHeader('chg_5d', text.colChg5dShort, 'py-2 pr-3 text-right');
      case 'chg_10d':
        return sortHeader('chg_10d', text.colChg10dShort, 'py-2 pr-3 text-right');
      case 'amount':
        return sortHeader('amount', text.colAmountYi, 'py-2 pr-3 text-right');
      case 'turnover_rate':
        return sortHeader('turnover_rate', text.colTurnover, 'py-2 pr-3 text-right');
      case 'main_net_inflow':
        return sortHeader('main_net_inflow', text.colMainInflow, 'py-2 pr-3 text-right');
      case 'main_inflow_pct':
        return sortHeader('main_inflow_pct', text.colMainPct, 'py-2 pr-3 text-right');
      case 'breadth':
        return sortHeader('breadth', text.colBreadth, 'py-2 pr-3 text-right');
      case 'leader':
        return sortHeader('leader_change_pct', text.colLeader, 'py-2 pr-3 text-right');
      case 'phase':
        return (
          <th key={key} className="py-2 pr-3 text-left text-xs text-secondary-text">
            {text.colPhaseShort}
          </th>
        );
    }
  };

  const cellFor = (key: ColumnKey, row: BoardQuoteRow, expanded: boolean): React.ReactNode => {
    switch (key) {
      case 'board':
        return (
          <td key={key} className="py-2 pr-3">
            <div className="flex items-center gap-1.5">
              <ChevronRight
                className={`h-3 w-3 shrink-0 text-muted-text transition-transform ${
                  expanded ? 'rotate-90' : ''
                }`}
              />
              <span className="text-foreground">{row.name}</span>
              <span className="font-mono text-[10px] text-muted-text">{row.bk_code || '--'}</span>
            </div>
          </td>
        );
      case 'change_pct':
        return (
          <td key={key} className={`py-2 pr-3 text-right font-mono tabular-nums ${pctClass(row.change_pct)}`}>
            {formatPct(row.change_pct)}
          </td>
        );
      case 'chg_5d':
        return (
          <td key={key} className={`py-2 pr-3 text-right font-mono tabular-nums ${pctClass(row.chg_5d ?? null)}`}>
            {formatPct(row.chg_5d ?? null)}
          </td>
        );
      case 'chg_10d':
        return (
          <td key={key} className={`py-2 pr-3 text-right font-mono tabular-nums ${pctClass(row.chg_10d ?? null)}`}>
            {formatPct(row.chg_10d ?? null)}
          </td>
        );
      case 'amount':
        return (
          <td key={key} className="py-2 pr-3 text-right font-mono tabular-nums text-secondary-text">
            {formatYi(amountYiOf(row))}
          </td>
        );
      case 'turnover_rate':
        return (
          <td key={key} className="py-2 pr-3 text-right font-mono tabular-nums text-secondary-text">
            {row.turnover_rate == null ? '--' : `${row.turnover_rate.toFixed(2)}%`}
          </td>
        );
      case 'main_net_inflow': {
        const inflow = mainInflowYiOf(row);
        return (
          <td key={key} className={`py-2 pr-3 text-right font-mono tabular-nums ${pctClass(inflow)}`}>
            {formatYi(inflow)}
          </td>
        );
      }
      case 'main_inflow_pct':
        return (
          <td key={key} className={`py-2 pr-3 text-right font-mono tabular-nums ${pctClass(row.main_inflow_pct ?? null)}`}>
            {row.main_inflow_pct == null
              ? '--'
              : `${row.main_inflow_pct > 0 ? '+' : ''}${row.main_inflow_pct.toFixed(2)}%`}
          </td>
        );
      case 'breadth': {
        const breadth = breadthOf(row);
        const ratio = breadth == null ? 0 : Math.max(0, Math.min(1, breadth));
        return (
          <td key={key} className="py-2 pr-3 text-right">
            <div className="inline-flex w-20 flex-col items-end gap-1">
              <span className="font-mono text-[11px] tabular-nums">
                <span className="text-danger">{row.rise_count ?? '--'}</span>
                <span className="text-muted-text">/</span>
                <span className="text-success">{row.fall_count ?? '--'}</span>
              </span>
              <span className="block h-1 w-full overflow-hidden rounded-full bg-success/40">
                <span
                  className="block h-full rounded-full bg-danger"
                  style={{ width: `${(ratio * 100).toFixed(0)}%` }}
                />
              </span>
            </div>
          </td>
        );
      }
      case 'leader':
        return (
          <td key={key} className="py-2 pr-3 text-right">
            <div className="inline-flex items-baseline gap-1.5">
              <span className="max-w-[110px] truncate text-secondary-text">{row.leader_stock || '--'}</span>
              {row.leader_change_pct != null ? (
                <span className={`font-mono text-[11px] ${pctClass(row.leader_change_pct)}`}>
                  {formatPct(row.leader_change_pct)}
                </span>
              ) : null}
            </div>
          </td>
        );
      case 'phase': {
        const phase = normalizePhase(row.phase);
        return (
          <td key={key} className="py-2 pr-3">
            {phase ? (
              <Badge variant={phaseBadgeVariant(phase)}>
                {row.phase_label || PHASE_LABELS[langKey][phase]}
              </Badge>
            ) : (
              <span className="text-xs text-muted-text">--</span>
            )}
          </td>
        );
      }
    }
  };

  if (loading && quotes === null) {
    return (
      <div className="overflow-x-auto" data-testid="board-quotes-skeleton">
        <table className="w-full min-w-[900px] text-sm">
          <tbody>
            {Array.from({ length: 8 }).map((_, rowIndex) => (
              <tr key={rowIndex} className="border-b border-border/40">
                {Array.from({ length: 9 }).map((__, cellIndex) => (
                  <td key={cellIndex} className="py-2.5 pr-3">
                    <span className="block h-3 w-full animate-pulse rounded bg-elevated/60" />
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    );
  }

  if (!quotes?.ok) {
    return (
      <EmptyState
        title={text.quotesUnavailable}
        description={quotes?.message || quotes?.error}
      />
    );
  }

  const directionOptions: Array<{ value: string; label: string }> = [
    { value: 'all', label: text.dirAll },
    { value: 'up', label: text.dirUp },
    { value: 'down', label: text.dirDown },
    { value: 'flat', label: text.dirFlat },
  ];

  const tradeDateParam = searchParams.get('bdate') ?? '';
  const historicalView = quotes.view_mode && quotes.view_mode !== 'live';
  const rebuildDegraded = (quotes.degraded ?? []).some((code) =>
    code === 'archive_miss_rebuilt_from_daily' || code === 'archive_force_rebuilt_from_daily',
  );

  return (
    <div>
      {quotes.status === 'aggregated' ? (
        <div className="mb-2 rounded-lg border border-warning/40 bg-warning/10 px-3 py-2 text-xs text-warning">
          {quotes.note || text.quotesAggregated}
        </div>
      ) : null}

      {historicalView ? (
        <div
          role="status"
          data-testid="board-quotes-historical-banner"
          className="mb-2 rounded-lg border border-border/70 bg-card/80 px-3 py-2 text-xs text-secondary-text"
        >
          <div>
            {quotes.view_mode === 'archived' ? text.historicalArchived : text.historicalRebuilt}
            {quotes.source ? <span className="ml-1 font-mono text-muted-text">({quotes.source})</span> : null}
          </div>
          {rebuildDegraded || (quotes.degraded?.length ?? 0) > 0 ? (
            <div className="mt-1 text-warning">{quotes.note || text.historicalDegraded}</div>
          ) : null}
        </div>
      ) : null}

      {!metricsAvailable ? (
        <div
          role="status"
          data-testid="metrics-unavailable-banner"
          className="mb-2 rounded-lg border border-warning/40 bg-warning/10 px-3 py-2 text-xs text-warning"
        >
          {text.metricsBanner}
        </div>
      ) : null}

      <div className="mb-2 flex flex-wrap items-center gap-x-3 gap-y-1 text-[11px] text-muted-text">
        {quotes.as_of ? (
          <span>
            {text.asOf} {quotes.as_of}
          </span>
        ) : null}
        {quotes.metrics_as_of ? (
          <span>
            {text.metricsAsOf} {quotes.metrics_as_of}
          </span>
        ) : null}
        <span className="ml-auto">
          {text.matched} <span className="font-mono text-foreground">{sortedRows.length}</span> / {text.total}{' '}
          <span className="font-mono">{rows.length}</span>
        </span>
      </div>

      <div className="mb-3 rounded-xl border border-border/75 bg-card/50">
        <div className="flex flex-wrap items-center gap-2 px-3 py-2">
          <button
            type="button"
            onClick={() => setFiltersOpen((prev) => !prev)}
            aria-expanded={filtersOpen}
            className="inline-flex items-center gap-1 rounded-lg border border-border bg-card px-2 py-1.5 text-xs text-secondary-text hover:text-foreground"
          >
            <Filter className="h-3.5 w-3.5" />
            {text.filters}
            <ChevronDown className={`h-3 w-3 transition-transform ${filtersOpen ? 'rotate-180' : ''}`} />
          </button>

          <div className="relative w-full max-w-[220px]">
            <Search className="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-muted-text" />
            <input
              value={keyword}
              onChange={(event) => updateQuery({ bq: event.target.value || null })}
              placeholder={text.boardSearch}
              aria-label={text.keyword}
              className="w-full rounded-lg border border-border bg-card py-1.5 pl-8 pr-3 text-sm text-foreground outline-none focus:border-[hsl(var(--primary))]"
            />
          </div>

          <div className="flex items-center gap-1.5 text-xs text-secondary-text">
            <label htmlFor="board-trade-date" className="shrink-0">
              {text.tradeDateLabel}
            </label>
            <input
              id="board-trade-date"
              data-testid="board-trade-date"
              type="date"
              value={tradeDateParam}
              onChange={(event) => updateQuery({ bdate: event.target.value || null })}
              className="rounded-lg border border-border bg-card px-2 py-1.5 text-sm text-foreground outline-none focus:border-[hsl(var(--primary))]"
            />
            {tradeDateParam ? (
              <button
                type="button"
                onClick={() => updateQuery({ bdate: null })}
                className="rounded-lg border border-border bg-card px-2 py-1.5 text-xs text-secondary-text hover:text-foreground"
              >
                {text.tradeDateClear}
              </button>
            ) : null}
          </div>

          <div className="ml-auto flex flex-wrap items-center gap-2">
            {hasActiveFilter ? (
              <button
                type="button"
                onClick={clearFilters}
                className="inline-flex items-center gap-1 rounded-lg border border-border bg-card px-2 py-1.5 text-xs text-secondary-text hover:text-foreground"
              >
                <X className="h-3 w-3" />
                {text.clearFilters}
              </button>
            ) : null}
            <button
              type="button"
              onClick={() => setColumnsOpen((prev) => !prev)}
              aria-expanded={columnsOpen}
              className="inline-flex items-center gap-1 rounded-lg border border-border bg-card px-2 py-1.5 text-xs text-secondary-text hover:text-foreground"
            >
              <Columns3 className="h-3.5 w-3.5" />
              {text.columns}
            </button>
            <button
              type="button"
              onClick={exportCsv}
              className="inline-flex items-center gap-1 rounded-lg border border-border bg-card px-2 py-1.5 text-xs text-secondary-text hover:text-foreground"
            >
              <Download className="h-3.5 w-3.5" />
              {text.exportCsv}
            </button>
          </div>
        </div>

        {columnsOpen ? (
          <div className="flex flex-wrap gap-3 border-t border-border/60 px-3 py-2 text-xs text-secondary-text">
            {TOGGLEABLE_COLUMNS.map((column) => {
              const blocked = isMetricsColumn(column) && !metricsAvailable;
              return (
                <label
                  key={column}
                  className={`flex items-center gap-1.5 ${blocked ? 'cursor-not-allowed opacity-50' : ''}`}
                >
                  <input
                    type="checkbox"
                    checked={!hiddenColumns.has(column) && !blocked}
                    disabled={blocked}
                    onChange={() => toggleColumn(column)}
                  />
                  {toggleableColumnLabel(text, column)}
                </label>
              );
            })}
          </div>
        ) : null}

        {filtersOpen ? (
          <div className="flex flex-col gap-2 border-t border-border/60 px-3 py-2 text-xs">
            <div className="flex flex-wrap items-center gap-2">
              <span className="w-20 shrink-0 text-muted-text">{text.direction}</span>
              <div className="flex flex-wrap gap-1" role="group" aria-label={text.direction}>
                {directionOptions.map((option) => (
                  <button
                    key={option.value}
                    type="button"
                    onClick={() => updateQuery({ bdir: option.value === 'all' ? null : option.value })}
                    aria-pressed={direction === option.value}
                    className={`rounded-lg border px-2 py-1 ${
                      direction === option.value
                        ? 'border-[hsl(var(--primary))] bg-[var(--nav-active-bg)] text-[hsl(var(--primary))]'
                        : 'border-border bg-card text-secondary-text hover:text-foreground'
                    }`}
                  >
                    {option.label}
                  </button>
                ))}
              </div>

              <span className="ml-2 text-muted-text">{text.flow}</span>
              <select
                value={flow}
                onChange={(event) => updateQuery({ bflow: event.target.value === 'all' ? null : event.target.value })}
                aria-label={text.flow}
                className="rounded-lg border border-border bg-card px-2 py-1 text-xs text-foreground outline-none"
              >
                <option value="all">{text.flowAll}</option>
                <option value="in">{text.flowIn}</option>
                <option value="out">{text.flowOut}</option>
              </select>

              <span className="ml-2 text-muted-text">{text.range5}</span>
              <select
                value={range5}
                onChange={(event) => updateQuery({ br5: event.target.value === 'all' ? null : event.target.value })}
                aria-label={text.range5}
                className="rounded-lg border border-border bg-card px-2 py-1 text-xs text-foreground outline-none"
              >
                <option value="all">{text.range5All}</option>
                <option value="up">{text.range5Up}</option>
                <option value="down">{text.range5Down}</option>
              </select>
            </div>

            <div className="flex flex-wrap items-center gap-2">
              <span className="w-20 shrink-0 text-muted-text">{text.minAmount}</span>
              <input
                type="number"
                min={0}
                step={1}
                value={minAmountRaw}
                onChange={(event) => updateQuery({ bamt: event.target.value || null })}
                aria-label={text.minAmount}
                placeholder="0"
                className="w-20 rounded border border-border bg-card px-1.5 py-1 text-xs text-foreground outline-none"
              />
              <span className="text-muted-text">亿</span>

              <span className="ml-2 text-muted-text">{text.minBreadth}</span>
              <input
                type="number"
                min={0}
                max={100}
                step={5}
                value={minBreadthRaw}
                onChange={(event) => updateQuery({ bbr: event.target.value || null })}
                aria-label={text.minBreadth}
                placeholder="0"
                className="w-20 rounded border border-border bg-card px-1.5 py-1 text-xs text-foreground outline-none"
              />
              <span className="text-muted-text">%</span>
              <div className="flex gap-1">
                {BREADTH_STEPS.map((step) => (
                  <button
                    key={step}
                    type="button"
                    onClick={() => updateQuery({ bbr: step === 0 ? null : String(step) })}
                    className={`rounded border border-border px-1.5 py-0.5 text-[11px] ${
                      Number(minBreadthRaw) === step
                        ? 'bg-[var(--nav-active-bg)] text-[hsl(var(--primary))]'
                        : 'text-muted-text hover:text-foreground'
                    }`}
                  >
                    {step}%
                  </button>
                ))}
              </div>
            </div>

            <div className="flex flex-wrap items-center gap-2">
              <span className="w-20 shrink-0 text-muted-text">{text.phaseFilter}</span>
              {PHASE_KEYS.map((phase) => (
                <button
                  key={phase}
                  type="button"
                  disabled={!metricsAvailable}
                  aria-pressed={activePhases.has(phase)}
                  onClick={() => togglePhase(phase)}
                  className={`rounded-lg border px-2 py-1 ${
                    activePhases.has(phase)
                      ? 'border-[hsl(var(--primary))] bg-[var(--nav-active-bg)] text-[hsl(var(--primary))]'
                      : 'border-border bg-card text-secondary-text hover:text-foreground'
                  } disabled:cursor-not-allowed disabled:opacity-40`}
                >
                  {PHASE_LABELS[langKey][phase]}
                </button>
              ))}
              {!metricsAvailable ? (
                <span className="inline-flex items-center gap-1 text-[11px] text-warning">
                  <TriangleAlert className="h-3 w-3" />
                  {text.phaseUnavailable}
                </span>
              ) : null}
            </div>
          </div>
        ) : null}
      </div>

      <div className="overflow-x-auto">
        <table className="w-full min-w-[980px] text-sm" data-testid="board-quotes-table">
          <thead>
            <tr className="border-b border-border text-left text-xs text-secondary-text">
              {visibleColumns.map((key) => headFor(key))}
            </tr>
          </thead>
          <tbody>
            {pageRows.map((row) => {
              const expanded = expandedRow != null && expandedRow === row.bk_code;
              const state = row.bk_code ? barState[row.bk_code] : undefined;
              return (
                <React.Fragment key={`${row.bk_code}-${row.name}`}>
                  <tr
                    data-testid="board-row"
                    onClick={() => toggleRow(row)}
                    aria-label={text.expandHint}
                    className={`cursor-pointer border-b border-border/50 transition-colors hover:bg-[var(--nav-hover-bg)] ${
                      expanded ? 'bg-[var(--nav-hover-bg)]' : ''
                    }`}
                  >
                    {visibleColumns.map((key) => cellFor(key, row, expanded))}
                  </tr>
                  {expanded ? (
                    <tr className="border-b border-border/50 bg-card/60">
                      <td colSpan={visibleColumns.length} className="px-3 py-3">
                        <div className="flex flex-col gap-2 sm:flex-row sm:items-center">
                          <div className="min-h-[48px] flex-1" data-testid="board-row-bars">
                            {state?.status === 'ready' ? (
                              <Sparkline bars={state.bars} label={text.sparklineLabel} />
                            ) : state?.status === 'error' ? (
                              <div className="flex h-12 items-center text-xs text-muted-text">
                                {text.barsUnavailable}
                              </div>
                            ) : (
                              <div
                                data-testid="board-bars-skeleton"
                                className="flex h-12 items-center gap-2 text-xs text-muted-text"
                              >
                                <span className="h-2 w-2 animate-pulse rounded-full bg-cyan" />
                                {text.barsLoading}
                              </div>
                            )}
                          </div>
                          <div className="flex flex-wrap gap-3 text-[11px] text-secondary-text">
                            <span>
                              {text.colChg5dShort} {formatPct(row.chg_5d ?? null)}
                            </span>
                            <span>
                              {text.colChg10dShort} {formatPct(row.chg_10d ?? null)}
                            </span>
                            <span>
                              {text.riseDays5d} {row.rise_days_5d ?? '--'}
                            </span>
                            <span>
                              {text.amountMa5} {formatAmount(row.amount_ma5 ?? null)}
                            </span>
                          </div>
                        </div>
                      </td>
                    </tr>
                  ) : null}
                </React.Fragment>
              );
            })}
          </tbody>
        </table>
        {pageRows.length === 0 ? (
          <div className="py-8 text-center text-sm text-muted-text">{text.noBoardMatch}</div>
        ) : null}
      </div>

      <div className="mt-3 flex flex-wrap items-center gap-3 text-xs text-secondary-text">
        <label className="flex items-center gap-1.5">
          {text.pageSize}
          <select
            value={pageSize}
            onChange={(event) => updateQuery({ bps: event.target.value === '50' ? null : event.target.value })}
            aria-label={text.pageSize}
            className="rounded border border-border bg-card px-1.5 py-1 text-xs text-foreground outline-none"
          >
            {PAGE_SIZES.map((size) => (
              <option key={size} value={size}>
                {size}
              </option>
            ))}
          </select>
        </label>

        <span className="font-mono">
          {text.pageInfo.replace('{page}', String(currentPage)).replace('{pages}', String(totalPages))}
        </span>

        <div className="ml-auto flex items-center gap-2">
          <button
            type="button"
            disabled={currentPage <= 1}
            onClick={() => updateQuery({ bp: String(currentPage - 1) }, false)}
            className="rounded-lg border border-border bg-card px-2 py-1 disabled:cursor-not-allowed disabled:opacity-40"
          >
            {text.prevPage}
          </button>
          <button
            type="button"
            disabled={currentPage >= totalPages}
            onClick={() => updateQuery({ bp: String(currentPage + 1) }, false)}
            className="rounded-lg border border-border bg-card px-2 py-1 disabled:cursor-not-allowed disabled:opacity-40"
          >
            {text.nextPage}
          </button>
        </div>
      </div>
    </div>
  );
};

const IndustryPage: React.FC = () => {
  const { language } = useUiLanguage();
  const [searchParams] = useSearchParams();
  const boardTradeDate = searchParams.get('bdate') ?? '';
  const langKey: LangKey = language === 'en' ? 'en' : 'zh';
  const text = TREE_TEXT[langKey];

  const [tab, setTab] = useState<Tab>('tree');
  const [tree, setTree] = useState<IndustryTreeResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [query, setQuery] = useState('');
  const [expandedL1, setExpandedL1] = useState<Set<string>>(new Set());
  const [selected, setSelected] = useState<{ name: string; code: string; level: 'l1' | 'l2' | 'l3' } | null>(null);
  const [constituents, setConstituents] = useState<IndustryConstituentsResponse | null>(null);
  const [leaders, setLeaders] = useState<BoardLeadersResponse | null>(null);
  const [stockLoading, setStockLoading] = useState(false);
  const [quotes, setQuotes] = useState<BoardQuotesResponse | null>(null);
  const [quotesLoading, setQuotesLoading] = useState(false);
  const [theme, setTheme] = useState<DynamicThemeResponse | null>(null);
  const [themeLoading, setThemeLoading] = useState(false);

  useEffect(() => {
    document.title = `${text.title} - DSA`;
  }, [text.title]);

  const loadTree = useCallback(async () => {
    setLoading(true);
    setError('');
    try {
      setTree(await industryApi.getTree());
    } catch {
      setTree(null);
      setError(text.loadError);
    } finally {
      setLoading(false);
    }
  }, [text.loadError]);

  useEffect(() => {
    void loadTree();
  }, [loadTree]);

  const loadQuotes = useCallback(
    async (force = false) => {
      setQuotesLoading(true);
      try {
        setQuotes(
          await industryApi.getBoardQuotes(
            'industry',
            force,
            true,
            boardTradeDate || undefined,
          ),
        );
      } catch {
        setQuotes({ ok: false, board_type: 'industry', boards: [], count: 0 });
      } finally {
        setQuotesLoading(false);
      }
    },
    [boardTradeDate],
  );

  const loadTheme = useCallback(async () => {
    setThemeLoading(true);
    try {
      setTheme(await industryApi.getDynamicThemes());
    } catch {
      setTheme(null);
    } finally {
      setThemeLoading(false);
    }
  }, []);

  useEffect(() => {
    if (tab === 'quotes') void loadQuotes();
  }, [tab, boardTradeDate, loadQuotes]);

  useEffect(() => {
    if (tab === 'theme' && theme === null) void loadTheme();
  }, [tab, theme, loadTheme]);

  const selectNode = useCallback(
    async (node: { name: string; code: string; level: 'l1' | 'l2' | 'l3' }) => {
      setSelected(node);
      setStockLoading(true);
      setConstituents(null);
      setLeaders(null);
      try {
        // Level-1 and level-2 resolve to their merged descendant union
        // server-side, so the same endpoint serves all three levels.
        const token = node.level === 'l2' ? node.code : node.level === 'l1' ? node.name : node.code;
        const [constituentData, leaderData] = await Promise.all([
          industryApi.getConstituents(token),
          // Leader classification ranks against the board's peers and needs a
          // quote pull, so it is fetched in parallel and allowed to fail
          // without blocking the constituent table.
          industryApi.getBoardLeaders(token, 3).catch(() => null),
        ]);
        setConstituents(constituentData);
        setLeaders(leaderData);
      } catch {
        setConstituents(null);
      } finally {
        setStockLoading(false);
      }
    },
    [],
  );

  const toggleL1 = (name: string) => {
    setExpandedL1((prev) => {
      const next = new Set(prev);
      if (next.has(name)) next.delete(name);
      else next.add(name);
      return next;
    });
  };

  const normalizedQuery = query.trim().toLowerCase();

  const filteredL1 = useMemo<IndustryL1Node[]>(() => {
    const level1 = tree?.level1 ?? [];
    if (!normalizedQuery) return level1;
    return level1
      .map((node) => {
        const matchedLeaves = node.children
          .flatMap((l2) => l2.children)
          .filter(
            (leaf) =>
              leaf.name.toLowerCase().includes(normalizedQuery) ||
              leaf.code.includes(normalizedQuery) ||
              (leaf.bk_code || '').toLowerCase().includes(normalizedQuery),
          );
        if (node.name.toLowerCase().includes(normalizedQuery)) return node;
        if (!matchedLeaves.length) return null;
        const allowed = new Set(matchedLeaves.map((leaf) => leaf.code));
        return {
          ...node,
          children: node.children
            .map((l2) => ({ ...l2, children: l2.children.filter((leaf) => allowed.has(leaf.code)) }))
            .filter((l2) => l2.children.length),
        };
      })
      .filter((node): node is IndustryL1Node => node !== null);
  }, [tree, normalizedQuery]);

  const renderBody = () => {
    if (loading) return <Loading />;
    if (error) {
      return (
        <div className="flex items-center gap-2 text-sm text-danger">
          <TriangleAlert className="h-4 w-4" />
          {error}
        </div>
      );
    }
    if (!tree?.loaded) {
      return <EmptyState title={text.notLoaded} description={tree?.message} />;
    }

    if (tab === 'quotes') {
      return (
        <BoardQuotesPanel
          quotes={quotes}
          loading={quotesLoading}
          text={text}
          langKey={langKey}
        />
      );
    }

    if (tab === 'theme') {
      if (themeLoading) return <Loading />;
      if (!theme?.stock_count) {
        return <EmptyState title={text.themeEmpty} description={theme ? undefined : text.empty} />;
      }
      return (
        <div>
          <div className="mb-3 flex items-center gap-2 text-sm text-secondary-text">
            <Badge variant="default">{theme.name}</Badge>
            <span className="font-mono text-xs">{theme.bk_code}</span>
            <span>
              {theme.stock_count} {text.stocks}
            </span>
            {theme.stale ? <Badge variant="warning">stale</Badge> : null}
          </div>
          <div className="grid grid-cols-2 gap-2 sm:grid-cols-3 lg:grid-cols-4">
            {theme.stocks.map((stock) => (
              <div
                key={stock.code}
                className="rounded-lg border border-border/75 bg-card/85 px-3 py-2"
              >
                <div className="flex items-baseline justify-between gap-2">
                  <span className="truncate text-sm text-foreground">{stock.name}</span>
                  <span className={`shrink-0 font-mono text-sm ${pctClass(stock.change_pct ?? null)}`}>
                    {formatPct(stock.change_pct ?? null)}
                  </span>
                </div>
                <div className="mt-0.5 font-mono text-[10px] text-muted-text">{stock.code}</div>
                {stock.change_pct != null ? (
                  <div className="mt-1 flex flex-wrap gap-x-2 text-[10px] text-secondary-text">
                    {stock.turnover_rate != null ? (
                      <span>
                        {text.turnover} {stock.turnover_rate.toFixed(2)}%
                      </span>
                    ) : null}
                    {stock.volume_ratio != null ? (
                      <span>
                        {text.volumeRatio} {stock.volume_ratio.toFixed(2)}
                      </span>
                    ) : null}
                    {stock.amount != null ? (
                      <span>
                        {text.amount} {formatAmount(stock.amount)}
                      </span>
                    ) : null}
                  </div>
                ) : (
                  <div className="mt-1 text-[10px] text-muted-text">{text.quotesMissing}</div>
                )}
              </div>
            ))}
          </div>
        </div>
      );
    }

    // Industry tree + constituents.
    return (
      <div className="grid gap-4 lg:grid-cols-[320px_1fr]">
        <div className="max-h-[70vh] overflow-y-auto rounded-xl border border-border/75 bg-card/60 p-2">
          {filteredL1.length === 0 ? (
            <div className="p-4 text-sm text-muted-text">{text.empty}</div>
          ) : (
            filteredL1.map((node) => {
              const open = normalizedQuery ? true : expandedL1.has(node.name);
              return (
                <div key={node.name} className="mb-1">
                  <div className="flex items-center gap-1.5">
                    <button
                      type="button"
                      onClick={() => toggleL1(node.name)}
                      className={`flex flex-1 items-center gap-1.5 rounded-lg px-2 py-1.5 text-left text-sm hover:bg-[var(--nav-hover-bg)] ${
                        selected?.level === 'l1' && selected.name === node.name
                          ? 'bg-[var(--nav-active-bg)] text-[hsl(var(--primary))]'
                          : 'text-foreground'
                      }`}
                    >
                      <ChevronRight
                        className={`h-3.5 w-3.5 shrink-0 transition-transform ${open ? 'rotate-90' : ''}`}
                      />
                      <LevelBadge level="l1" />
                      <span className="flex-1 truncate">{node.name}</span>
                      <span className="shrink-0 text-[10px] text-muted-text">
                        {node.industry_count} {text.level3Unit} · {node.stock_count} {text.stocksUnit}
                      </span>
                    </button>
                    <button
                      type="button"
                      aria-label={text.viewConstituents}
                      onClick={() => void selectNode({ name: node.name, code: node.name, level: 'l1' })}
                      className="shrink-0 rounded px-1.5 py-1 text-[10px] text-muted-text hover:bg-[var(--nav-hover-bg)] hover:text-foreground"
                    >
                      {text.view}
                    </button>
                  </div>
                  {open ? (
                    <div className="ml-4 border-l border-border/60 pl-2">
                      {node.children.map((l2) => (
                        <div key={`${node.name}/${l2.name}`} className="mb-1">
                          <div className="flex items-center gap-1">
                            <LevelBadge level="l2" />
                            <span className="flex-1 truncate px-1 py-1 text-xs text-secondary-text">
                              {l2.name}
                              <span className="ml-1 text-[10px] text-muted-text">
                                {l2.industry_count} {text.level3Unit} · {l2.stock_count} {text.stocksUnit}
                              </span>
                            </span>
                            <button
                              type="button"
                              onClick={() =>
                                void selectNode({
                                  name: l2.name,
                                  code: `${node.name}/${l2.name}`,
                                  level: 'l2',
                                })
                              }
                              className={`shrink-0 rounded px-1.5 py-0.5 text-[10px] ${
                                selected?.level === 'l2' && selected.code === `${node.name}/${l2.name}`
                                  ? 'bg-[var(--nav-active-bg)] text-[hsl(var(--primary))]'
                                  : 'text-muted-text hover:bg-[var(--nav-hover-bg)] hover:text-foreground'
                              }`}
                            >
                              {text.view}
                            </button>
                          </div>
                          {l2.children.map((leaf) => (
                            <button
                              key={leaf.code}
                              type="button"
                              onClick={() =>
                                void selectNode({ name: leaf.name, code: leaf.code, level: 'l3' })
                              }
                              className={`flex w-full items-center gap-2 rounded-lg px-2 py-1 text-left text-xs ${
                                selected?.level === 'l3' && selected.code === leaf.code
                                  ? 'bg-[var(--nav-active-bg)] text-[hsl(var(--primary))]'
                                  : 'text-secondary-text hover:bg-[var(--nav-hover-bg)]'
                              }`}
                            >
                              <LevelBadge level="l3" />
                              <span className="flex-1 truncate">{leaf.name}</span>
                              <span className="text-muted-text">{leaf.stock_count}</span>
                            </button>
                          ))}
                        </div>
                      ))}
                    </div>
                  ) : null}
                </div>
              );
            })
          )}
        </div>

        <div className="rounded-xl border border-border/75 bg-card/60 p-4">
          {!selected ? (
            <div className="flex h-full min-h-[200px] items-center justify-center text-sm text-muted-text">
              {text.selectPrompt}
            </div>
          ) : (
            <>
              <div className="mb-3 flex flex-wrap items-center gap-2">
                <Layers className="h-4 w-4 text-secondary-text" />
                <span className="text-sm font-medium text-foreground">
                  {constituents?.level === 'l3'
                    ? `${constituents?.sw_l1 ?? ''} / ${constituents?.sw_l2 ?? ''} / ${constituents?.sw_l3 ?? selected.name}`
                    : `${constituents?.name ?? selected.name}`}
                </span>
                <Badge variant={constituents?.level === 'l3' ? 'default' : 'info'}>
                  {constituents?.level === 'l1' ? text.level1Full : constituents?.level === 'l2' ? text.level2Full : text.level3Full}
                </Badge>
                {constituents?.bk_code ? (
                  <Badge variant="default">{constituents.bk_code}</Badge>
                ) : null}
                <span className="text-xs text-muted-text">
                  {constituents?.stock_count ?? 0} {text.stocks}
                </span>
                {constituents?.level !== 'l3' ? (
                  <span className="text-xs text-muted-text">{text.mergedHint}</span>
                ) : null}
              </div>
              {leaders && !stockLoading ? (
                <div className="mb-4 grid gap-2 sm:grid-cols-3">
                  {([
                    ['leader', text.roleLeader, leaders.leader],
                    ['strong', text.roleStrong, leaders.strong],
                    ['capital', text.roleCapital, leaders.capital],
                  ] as const).map(([role, label, rows]) => (
                    <div key={role} className="rounded-lg border border-border/75 bg-card/80 p-2">
                      <div className="mb-1 flex flex-wrap items-center gap-1 text-xs font-medium text-foreground">
                        {label}
                        {role === 'capital' && leaders.capital_degraded ? (
                          <span className="text-[9px] font-normal text-warning">({text.degradedHint})</span>
                        ) : null}
                      </div>
                      {rows.length ? (
                        rows.map((row) => (
                          <div key={`${role}-${row.code}`} className="flex items-baseline justify-between gap-1 text-[11px]">
                            <span className="truncate text-secondary-text">{row.name}</span>
                            <span className={`shrink-0 font-mono ${pctClass(row.change_pct)}`}>
                              {formatPct(row.change_pct)}
                            </span>
                          </div>
                        ))
                      ) : (
                        <div className="text-[11px] text-muted-text">{text.noRoleMatch}</div>
                      )}
                    </div>
                  ))}
                </div>
              ) : null}
              {stockLoading ? (
                <Loading />
              ) : constituents?.stocks?.length ? (
                <div className="max-h-[60vh] overflow-y-auto">
                  <table className="w-full text-sm">
                    <thead className="sticky top-0 bg-card">
                      <tr className="border-b border-border text-left text-xs text-secondary-text">
                        <th className="py-2 pr-3">{text.stockCode}</th>
                        <th className="py-2 pr-3">{text.stockName}</th>
                        <th className="py-2">{text.market}</th>
                      </tr>
                    </thead>
                    <tbody>
                      {constituents.stocks.map((stock) => (
                        <tr key={stock.code} className="border-b border-border/50">
                          <td className="py-1.5 pr-3 font-mono text-xs text-muted-text">{stock.code}</td>
                          <td className="py-1.5 pr-3 text-foreground">{stock.name}</td>
                          <td className="py-1.5 text-xs text-secondary-text">{stock.market}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              ) : (
                <EmptyState title={text.empty} />
              )}
            </>
          )}
        </div>
      </div>
    );
  };

  return (
    <AppPage>
      <PageHeader
        title={text.title}
        description={text.subtitle}
        actions={
          <div className="flex items-center gap-2">
            <Button variant="secondary" onClick={() => void loadTree()}>
              <RefreshCw className="h-4 w-4" />
            </Button>
          </div>
        }
      />

      <div className="mb-4 flex flex-wrap items-center gap-2">
        {( ['tree', 'quotes', 'theme'] as Tab[] ).map((item) => (
          <button
            key={item}
            type="button"
            onClick={() => setTab(item)}
            className={`rounded-lg px-3 py-1.5 text-sm ${
              tab === item
                ? 'bg-[var(--nav-active-bg)] text-[hsl(var(--primary))]'
                : 'text-secondary-text hover:bg-[var(--nav-hover-bg)]'
            }`}
          >
            {item === 'tree' ? text.tabTree : item === 'quotes' ? text.tabQuotes : text.tabTheme}
          </button>
        ))}
        {tab === 'tree' ? (
          <div className="relative ml-auto w-full max-w-xs">
            <Search className="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-muted-text" />
            <input
              value={query}
              onChange={(event) => setQuery(event.target.value)}
              placeholder={text.searchPlaceholder}
              className="w-full rounded-lg border border-border bg-card py-1.5 pl-8 pr-3 text-sm text-foreground outline-none focus:border-[hsl(var(--primary))]"
            />
          </div>
        ) : null}
        {tab === 'quotes' ? (
          <div className="ml-auto flex items-center gap-2">
            <span className="text-xs text-muted-text">{text.quotesHint}</span>
            <Button variant="secondary" onClick={() => void loadQuotes(true)} disabled={quotesLoading}>
              <RefreshCw className={`h-4 w-4 ${quotesLoading ? 'animate-spin' : ''}`} />
            </Button>
          </div>
        ) : null}
        {tab === 'theme' ? (
          <span className="ml-auto text-xs text-muted-text">{text.themeHint}</span>
        ) : null}
      </div>

      {tree?.loaded ? (
        <div className="mb-3 flex flex-wrap gap-3 text-xs text-muted-text">
          <span>
            {text.level1}: {tree.level1_count}
          </span>
          <span>
            {text.level3}: {tree.level3_count}
          </span>
          <span>
            {tree.stock_count} {text.stocks}
          </span>
        </div>
      ) : null}

      {renderBody()}
    </AppPage>
  );
};

export default IndustryPage;
