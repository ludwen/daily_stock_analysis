import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { StrategyMeta, StrategyOverview, StrategyPick, StrategyRunResponse } from '../../api/strategy';
import StrategyCenterPage from '../StrategyCenterPage';

const { list, run, overview } = vi.hoisted(() => ({
  list: vi.fn(),
  run: vi.fn(),
  overview: vi.fn(),
}));

vi.mock('../../api/strategy', () => ({
  strategyApi: {
    list: () => list(),
    run: (strategyId: string, limit?: number, boardType?: string) => run(strategyId, limit, boardType),
    overview: (boardType?: string) => overview(boardType),
  },
}));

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

beforeEach(() => {
  vi.clearAllMocks();
  list.mockResolvedValue({ strategies: STRATEGIES });
  overview.mockResolvedValue(OVERVIEW);
  run.mockImplementation(async (strategyId: string) => {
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
