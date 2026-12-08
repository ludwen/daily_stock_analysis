import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type {
  BreakPick,
  BreakRunResponse,
  StrategyMeta,
  StrategyOverview,
  StrategyPick,
  StrategyRunResponse,
} from '../../api/strategy';
import StrategyCenterPage from '../StrategyCenterPage';

const { list, run, overview } = vi.hoisted(() => ({
  list: vi.fn(),
  run: vi.fn(),
  overview: vi.fn(),
}));

vi.mock('../../api/strategy', async () => {
  const actual = await vi.importActual<typeof import('../../api/strategy')>('../../api/strategy');
  return {
    ...actual,
    strategyApi: {
      list: () => list(),
      run: (strategyId: string, limit?: number, boardType?: string) => run(strategyId, limit, boardType),
      overview: (boardType?: string) => overview(boardType),
    },
  };
});

function meta(id: string, name: string, extra: Partial<StrategyMeta> = {}): StrategyMeta {
  return {
    id,
    name,
    description: `${name} description`,
    plain_summary: `${name} 一句话说明`,
    board_gate: `${name} 板块条件`,
    stock_gate: `${name} 个股条件`,
    risk_note: `${name} 风险提示`,
    icon: 'flame',
    ...extra,
  };
}

const STRATEGIES: StrategyMeta[] = [
  meta('hot_board_momentum', '主升追击'),
  meta('ignition_dip', '启动低吸'),
  meta('ebb_rebound', '退潮错杀'),
  meta('capital_rotation', '资金轮动'),
];

const BREAK_STRATEGIES: StrategyMeta[] = [
  meta('break_1to2_d0', '断板日首板', {
    family: 'break_1to2',
    short_label: 'D0',
    cohort: 'd0_first',
    cap_yi: 60,
    icon: 'trending-up',
    board_gate: '候选池须为首板（consecutive_boards=1），并剔除 ST、北交所、20cm 与一字板；流通市值超过 60 亿直接剔除',
    stock_gate: '次日未能晋级二板为硬门槛；评分达 55 分才入选',
  }),
  meta('break_1to2_d1', '断板次日首板', {
    family: 'break_1to2',
    short_label: 'D1',
    cohort: 'd1_first',
    cap_yi: 60,
  }),
];

const ALL_STRATEGIES = [...STRATEGIES, ...BREAK_STRATEGIES];

const OVERVIEW: StrategyOverview = {
  as_of: '2026-12-05',
  board_phase_counts: { rising: 42, igniting: 18, ebbing: 12, freezing: 30, neutral: 394 },
  top_inflow_boards: [
    {
      bk_code: 'BK0447',
      name: '半导体',
      main_net_inflow_yi: 12.34,
      change_pct: 2.1,
      breadth: 0.72,
      phase_label: '主升',
    },
  ],
  top_breadth_boards: [
    {
      bk_code: 'BK0475',
      name: '银行',
      main_net_inflow_yi: 3.2,
      change_pct: 1.1,
      breadth: 0.88,
      phase_label: '震荡',
    },
  ],
  all_strategies: {
    hot_board_momentum: { picks_count: 4, top3_explain: ['说明一'] },
    ignition_dip: { picks_count: 0 },
    ebb_rebound: { picks_count: 2 },
    capital_rotation: { picks_count: 1 },
    break_1to2_d0: { picks_count: 2 },
    break_1to2_d1: { picks_count: 0 },
  },
};

function pick(overrides: Partial<StrategyPick> = {}): StrategyPick {
  return {
    rank: 1,
    code: '600519',
    name: '贵州茅台',
    board: '白酒',
    board_bk: 'BK0477',
    board_phase: 'rising',
    board_phase_label: '主升',
    board_change_pct: 2.4,
    board_breadth: 0.68,
    board_chg_5d: 5.2,
    board_main_net_inflow_yi: 8.6,
    board_activity_label: '资金活跃',
    price: 1688.0,
    change_pct: 3.1,
    turnover_rate: 1.2,
    volume_ratio: 1.6,
    amount_yi: 42.5,
    main_inflow_pct: 6.8,
    activity_score: 78,
    activity_label: '活跃',
    chase_risk: 'medium',
    chase_risk_label: '中',
    estimated_premium_pct: 1.8,
    best_entry: 'dip',
    best_entry_label: '低吸',
    trend: {
      chg_5d: 5.2,
      chg_10d: 8.1,
      ma5: 1650.0,
      ma20: 1600.0,
      price_vs_ma20_pct: 5.5,
      pct_in_20d_range: 82,
      rise_days_5d: 4,
    },
    verdict_reasons: ['板块处于主升阶段', '主力资金持续净流入'],
    explain: '板块主升且资金持续流入，回踩均线可以分批低吸。',
    score: 88,
    ...overrides,
  };
}

function runResponse(
  strategy: StrategyMeta,
  picks: StrategyPick[],
  extra: Partial<StrategyRunResponse> = {},
): StrategyRunResponse {
  return {
    ok: true,
    strategy,
    as_of: '2026-12-05',
    boards_scanned: 496,
    boards_matched: 18,
    stocks_scanned: 240,
    picks,
    rejected: {},
    degraded: [],
    generated_at: '2026-12-07T01:00:00+00:00',
    ...extra,
  };
}

function renderPage() {
  return render(
    <MemoryRouter>
      <StrategyCenterPage />
    </MemoryRouter>,
  );
}

function breakPick(overrides: Partial<BreakPick> = {}): BreakPick {
  return {
    rank: 1,
    code: '603038',
    name: '华立股份',
    cohort: 'd0_first',
    score: 100,
    sort_score: 124.9,
    consecutive_boards: 1,
    price: 13.06,
    change_pct: 10.025274276733398,
    turnover_rate: 8.827505111694336,
    seal_amount_yi: 0.28,
    first_limit_time: '092500',
    break_count: 1,
    limit_up_type: '未知',
    industry: '装修建材',
    float_cap_yi: 33.74,
    first_board_strength: 69.4,
    first_board_strength_label: '中(55-75)',
    strength_breakdown: { speed: 97.0, heat: 27.0, position: 88.0, quality: 68.0 },
    board_speed_pattern: '竞价封板',
    shape: '独苗',
    concept_heat: '概念热(≥2涨停)',
    theme_rank: 1,
    concept_rank: 3,
    theme: '装修建材',
    matched_concept: '大数据',
    matched: [{ field: 'shape', value: '独苗', lift: 1.086, points: 13.0, tier: 'card' }],
    tier_hits: { card: 4, cap: 1, quality: 3, node: 0 },
    explain: '评分 100；首板强度 69.4(中(55-75))；竞价封板；独苗；概念热(≥2涨停)；题材 装修建材；次日已晋级二板。',
    ...overrides,
  };
}

function breakRunResponse(extra: Partial<BreakRunResponse> = {}): BreakRunResponse {
  return {
    ok: true,
    strategy: BREAK_STRATEGIES[0],
    cohort: 'd0_first',
    cap_yi: 60.0,
    cap_max_yuan: 6000000000.0,
    cap_meta: { cap_max_yuan: 6000000000.0, cap_max_yi: 60.0, tier_label: 'fixed', source: 'fixed' },
    as_of: '20261204',
    auction_day: '20261207',
    space_dragon_label: '常山北明(000158) 6板断',
    dragon_theme: 'IT服务Ⅱ',
    market_max_height: 3,
    promotion_1to2: 0.0946,
    stats: {
      total: 10,
      passed: 2,
      hard_gate_blocked: 7,
      below_min_score: 0,
      cap_excluded: 0,
      filtered_non_first: 10,
      filtered_universe: 4,
      filtered_yizi: 1,
      filtered_over_cap_pool: 12,
      filtered_cap_unknown: 0,
      first_board_count: 22,
    },
    picks: [breakPick()],
    rejected: { below_min_score: [], hard_gate: [], cap_excluded: [] },
    degraded: [],
    ...extra,
  };
}

beforeEach(() => {
  vi.clearAllMocks();
  list.mockResolvedValue({ strategies: ALL_STRATEGIES });
  overview.mockResolvedValue(OVERVIEW);
  run.mockImplementation(async (strategyId: string) => {
    if (strategyId === 'break_1to2_d0' || strategyId === 'break_1to2_d1') {
      const breakStrategy =
        ALL_STRATEGIES.find((item) => item.id === strategyId) ?? BREAK_STRATEGIES[0];
      return breakRunResponse({
        strategy: breakStrategy,
        cohort: breakStrategy.cohort ?? 'd0_first',
      });
    }
    const strategy = STRATEGIES.find((item) => item.id === strategyId) ?? STRATEGIES[0];
    if (strategyId === 'ignition_dip') {
      return runResponse(strategy, [pick({ code: '000001', name: '平安银行', rank: 1, best_entry: 'breakout', best_entry_label: '突破' })]);
    }
    return runResponse(strategy, [pick()]);
  });
});

describe('StrategyCenterPage', () => {
  it('renders the four strategy cards from the catalog endpoint', async () => {
    renderPage();

    expect(await screen.findByRole('heading', { name: '策略中心' })).toBeInTheDocument();

    for (const strategy of STRATEGIES) {
      expect(await screen.findByTestId(`strategy-card-${strategy.id}`)).toBeInTheDocument();
    }
    expect(screen.getByText('主升追击')).toBeInTheDocument();
    expect(screen.getByText('资金轮动')).toBeInTheDocument();

    await waitFor(() => expect(overview).toHaveBeenCalledTimes(1));
  });

  it('renders the default strategy picks with stock name and the how-to-trade badge', async () => {
    renderPage();

    expect(await screen.findByTestId('pick-card-600519')).toBeInTheDocument();
    expect(screen.getByText('贵州茅台')).toBeInTheDocument();
    expect(screen.getByText('适合怎么做')).toBeInTheDocument();
    // best_entry_label badge + chase risk badge.
    expect(screen.getByText('低吸')).toBeInTheDocument();
    expect(screen.getByText('追高风险 中')).toBeInTheDocument();
    // The one-line conclusion must be visible without expanding.
    expect(screen.getByText('板块主升且资金持续流入，回踩均线可以分批低吸。')).toBeInTheDocument();

    expect(run).toHaveBeenCalledWith('hot_board_momentum', 6, 'industry');
  });

  it('switches strategy, calls run for it, and shows the matching pick', async () => {
    renderPage();

    expect(await screen.findByTestId('pick-card-600519')).toBeInTheDocument();

    fireEvent.click(screen.getByTestId('strategy-card-ignition_dip'));

    expect(await screen.findByTestId('pick-card-000001')).toBeInTheDocument();
    expect(screen.getByText('平安银行')).toBeInTheDocument();
    expect(run).toHaveBeenCalledWith('ignition_dip', 6, 'industry');
    // Overview is cached and must not be refetched on strategy switch.
    expect(overview).toHaveBeenCalledTimes(1);
  });

  it('surfaces degraded data notices as warnings', async () => {
    run.mockResolvedValue(
      runResponse(STRATEGIES[0], [pick()], {
        degraded: ['board_history_unavailable', 'stock_budget_trimmed'],
      }),
    );

    renderPage();

    const notices = await screen.findByTestId('strategy-degraded');
    expect(notices).toHaveTextContent('板块多周期历史暂不可用');
    expect(notices).toHaveTextContent('候选股过多已自动缩短到前 400 只');
  });

  it('shows a friendly empty state when the strategy has no picks', async () => {
    run.mockResolvedValue(runResponse(STRATEGIES[0], []));

    renderPage();

    const empty = await screen.findByTestId('strategy-empty');
    expect(empty).toHaveTextContent('当前策略下没有符合条件的股票');
    expect(empty).toHaveTextContent('市场暂时不适合这种打法');
  });
});

describe('StrategyCenterPage · break_1to2', () => {
  async function openBreakD0() {
    renderPage();
    expect(await screen.findByTestId('pick-card-600519')).toBeInTheDocument();
    fireEvent.click(screen.getByTestId('strategy-card-break_1to2_d0'));
    return screen.findByTestId('break-pick-card-603038');
  }

  it('renders a break pick card with name, D0 badge, float cap and first-board strength', async () => {
    const card = await openBreakD0();

    expect(card).toHaveTextContent('华立股份');
    expect(card).toHaveTextContent('603038');
    expect(screen.getByTestId('break-pick-cohort-603038')).toHaveTextContent('D0');
    expect(card).toHaveTextContent('流通市值(亿)');
    expect(card).toHaveTextContent('33.74');
    expect(card).toHaveTextContent('首板强度');
    expect(card).toHaveTextContent('69.4');
    expect(card).toHaveTextContent('中(55-75)');
    // `092500` must be rendered as `09:25:00`.
    expect(card).toHaveTextContent('09:25:00');
    // The explain line is visible without expanding.
    expect(card).toHaveTextContent('次日已晋级二板');
    // sort_score (124.9) is a raw score, not a percent.
    expect(screen.getByTestId('break-pick-raw-score-603038')).toHaveTextContent('原始分 124.9');
    expect(screen.queryByText('124.90%')).not.toBeInTheDocument();
  });

  it('swaps the board filters for break-specific ones', async () => {
    await openBreakD0();

    expect(screen.queryByText('只看低吸')).not.toBeInTheDocument();
    expect(screen.queryByText('只看突破')).not.toBeInTheDocument();
    expect(screen.getByText('只看独苗')).toBeInTheDocument();
    expect(screen.getByText('只看题材第一')).toBeInTheDocument();
    expect(screen.getByText('首板强度优先')).toBeInTheDocument();
    expect(screen.getByText('流通市值升序')).toBeInTheDocument();
  });

  it('filters to solo picks and theme leaders', async () => {
    run.mockImplementation(async (strategyId: string) => {
      if (strategyId.startsWith('break_1to2')) {
        return breakRunResponse({
          picks: [
            breakPick(),
            breakPick({ rank: 2, code: '000158', name: '常山北明', shape: '题材共振', theme_rank: 2 }),
          ],
        });
      }
      return runResponse(STRATEGIES[0], [pick()]);
    });

    renderPage();
    await screen.findByTestId('pick-card-600519');
    fireEvent.click(screen.getByTestId('strategy-card-break_1to2_d0'));
    await screen.findByTestId('break-pick-card-000158');

    fireEvent.click(screen.getByText('只看独苗'));
    expect(screen.queryByTestId('break-pick-card-000158')).not.toBeInTheDocument();
    expect(screen.getByTestId('break-pick-card-603038')).toBeInTheDocument();

    // Turning the solo filter off and enabling "theme leader only" keeps the
    // pick whose theme_rank is 1 and drops the one ranked 2nd.
    fireEvent.click(screen.getByText('只看独苗'));
    fireEvent.click(screen.getByText('只看题材第一'));
    expect(screen.queryByTestId('break-pick-card-000158')).not.toBeInTheDocument();
    expect(screen.getByTestId('break-pick-card-603038')).toBeInTheDocument();
  });

  it('renders the break context band with the dragon label and formatted dates', async () => {
    await openBreakD0();

    const band = screen.getByTestId('break-context-band');
    expect(band).toHaveTextContent('常山北明(000158) 6板断');
    expect(band).toHaveTextContent('IT服务Ⅱ');
    expect(band).toHaveTextContent('样本日 2026-12-04 → 竞价日 2026-12-07');
    expect(band).toHaveTextContent('9.46%');
    expect(band).toHaveTextContent('市值上限 60 亿');
    expect(band).toHaveTextContent('入选 2 / 候选 10');
    expect(band).toHaveTextContent('首板 22');
  });

  it('shows the dedicated empty state for no_break_signal without an error banner', async () => {
    run.mockImplementation(async (strategyId: string) => {
      if (strategyId.startsWith('break_1to2')) {
        return breakRunResponse({
          ok: false,
          picks: [],
          degraded: ['no_break_signal'],
          hint: '可以等下一个空间龙断板日再看',
          error: '最近无空间龙断板事件，断板1进2策略今日无候选',
          stats: {
            total: 0,
            passed: 0,
            hard_gate_blocked: 0,
            below_min_score: 0,
            cap_excluded: 0,
            filtered_non_first: 0,
            filtered_universe: 0,
            filtered_yizi: 0,
            filtered_over_cap_pool: 0,
            filtered_cap_unknown: 0,
            first_board_count: 0,
          },
        });
      }
      return runResponse(STRATEGIES[0], [pick()]);
    });

    renderPage();
    await screen.findByTestId('pick-card-600519');
    fireEvent.click(screen.getByTestId('strategy-card-break_1to2_d0'));

    const empty = await screen.findByTestId('break-no-signal');
    expect(empty).toHaveTextContent('今天没有空间龙断板事件');
    expect(empty).toHaveTextContent('不用勉强找票');
    expect(screen.getByTestId('break-no-signal-hint')).toHaveTextContent('可以等下一个空间龙断板日再看');
    // No danger-styled alert for a normal "nothing today" outcome.
    expect(screen.queryByText('策略计算结果加载失败')).not.toBeInTheDocument();
  });

  it('renders array-shaped rejected groups for break strategies', async () => {
    run.mockImplementation(async (strategyId: string) => {
      if (strategyId.startsWith('break_1to2')) {
        return breakRunResponse({
          rejected: {
            below_min_score: [],
            hard_gate: [
              { code: '600111', name: '北方稀土', score: 61.2, reason: '次日未晋级二板' },
              { code: '600222', name: '太化股份', score: 58.7, reason: '次日未晋级二板' },
            ],
            cap_excluded: [{ code: '600333', name: '长春燃气', score: 72.5, reason: '流通市值超过 60 亿上限' }],
          },
        });
      }
      return runResponse(STRATEGIES[0], [pick()]);
    });

    renderPage();
    await screen.findByTestId('pick-card-600519');
    fireEvent.click(screen.getByTestId('strategy-card-break_1to2_d0'));
    await screen.findByTestId('break-pick-card-603038');

    const summary = await screen.findByText('今天被剔除的 3 只股票（为什么不选）');
    expect(summary).toBeInTheDocument();

    fireEvent.click(summary);
    expect(await screen.findByText('未晋级二板')).toBeInTheDocument();
    expect(screen.getByText('超市值剔除')).toBeInTheDocument();
    expect(screen.getByText('北方稀土')).toBeInTheDocument();
    expect(screen.getByText('长春燃气')).toBeInTheDocument();
    // Empty groups must not produce a heading.
    expect(screen.queryByText('评分未达门槛')).not.toBeInTheDocument();
  });

  it('marks the strategy card with the D0/D1 short label', async () => {
    renderPage();
    await screen.findByTestId('pick-card-600519');

    expect(screen.getByTestId('strategy-short-label-break_1to2_d0')).toHaveTextContent('D0');
    expect(screen.getByTestId('strategy-short-label-break_1to2_d1')).toHaveTextContent('D1');
    expect(screen.queryByTestId('strategy-short-label-hot_board_momentum')).not.toBeInTheDocument();
  });
});
