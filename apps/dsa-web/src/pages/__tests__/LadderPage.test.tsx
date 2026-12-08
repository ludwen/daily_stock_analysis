import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { LadderLevel, LadderResponse, LadderStock } from '../../api/ladder';
import { UiLanguageProvider } from '../../contexts/UiLanguageContext';
import LadderPage from '../LadderPage';

const { get, getLevels } = vi.hoisted(() => ({
  get: vi.fn(),
  getLevels: vi.fn(),
}));

vi.mock('../../api/ladder', () => ({
  ladderApi: {
    get: (asOf?: string) => get(asOf),
    getLevels: () => getLevels(),
  },
}));

function stock(overrides: Partial<LadderStock> = {}): LadderStock {
  return {
    code: '600001',
    name: '测试股份',
    price: 12.34,
    change_pct: 10.01,
    consecutive_boards: 1,
    consecutive_boards_raw: 1,
    industry: '半导体',
    seal_amount_yi: 3.42,
    break_count: 0,
    first_limit_time: '093015',
    last_limit_time: '093015',
    turnover_rate: 8.2,
    amount_yi: 12.5,
    limit_stat: '1天1板',
    board_type: 'normal',
    is_yizi: false,
    seal_strength: 92.1,
    ...overrides,
  };
}

function level(overrides: Partial<LadderLevel> = {}): LadderLevel {
  return {
    level: 1,
    count: 1,
    avg_seal_strength: 80,
    industries: [{ name: '半导体', count: 1 }],
    stocks: [stock()],
    ...overrides,
  };
}

function makeResponse(overrides: Partial<LadderResponse> = {}): LadderResponse {
  return {
    ok: true,
    as_of: '2026-12-04',
    total: 5,
    max_level: 3,
    broken_count: 1,
    yizi_count: 1,
    distribution: { '1': 2, '2': 2, '3': 1 },
    levels: [
      level({
        level: 3,
        count: 1,
        avg_seal_strength: 88.5,
        industries: [{ name: '半导体', count: 1 }],
        stocks: [
          stock({
            code: '600003',
            name: '三连板股',
            consecutive_boards: 3,
            limit_stat: '3天3板',
            board_type: 'yizi',
            is_yizi: true,
            seal_strength: 95,
          }),
        ],
      }),
      level({
        level: 2,
        count: 2,
        avg_seal_strength: 70,
        industries: [{ name: '医药', count: 2 }],
        stocks: [
          stock({
            code: '600002',
            name: '两连板甲',
            industry: '医药',
            consecutive_boards: 2,
            limit_stat: '2天2板',
            break_count: 2,
            board_type: 'broken',
            seal_strength: 55,
          }),
          stock({
            code: '600005',
            name: '两连板乙',
            industry: '医药',
            consecutive_boards: 2,
            limit_stat: '2天2板',
            board_type: 'normal',
            seal_strength: 61,
          }),
        ],
      }),
      level({
        level: 1,
        count: 2,
        avg_seal_strength: 60,
        industries: [{ name: '银行', count: 2 }],
        stocks: [
          stock({ code: '600001', name: '首板甲', industry: '银行', limit_stat: '1天1板' }),
          stock({ code: '600004', name: '首板乙', industry: '银行', limit_stat: '1天1板' }),
        ],
      }),
    ],
    promotion: {
      available: true,
      promotion_rate: 0.19,
      promoted: 8,
      failed: 34,
      by_level: [{ from: 1, to: 2, total: 42, promoted: 8, rate: 0.19 }],
      highest_successor: { code: '600003', name: '三连板股', level: 3 },
    },
    degraded: [],
    ...overrides,
  };
}

function renderPage() {
  return render(
    <UiLanguageProvider>
      <MemoryRouter initialEntries={['/ladder']}>
        <LadderPage />
      </MemoryRouter>
    </UiLanguageProvider>,
  );
}

const levelBlocks = () => screen.queryAllByTestId('ladder-level');
const stockCards = () => screen.queryAllByTestId('ladder-stock-card');

beforeEach(() => {
  window.localStorage.clear();
  window.localStorage.setItem('dsa.uiLanguage', 'zh');
  get.mockResolvedValue(makeResponse());
  getLevels.mockResolvedValue({ distribution: { '1': 2, '2': 2, '3': 1 }, max_level: 3, total: 5 });
});

afterEach(() => {
  vi.clearAllMocks();
});

describe('LadderPage', () => {
  it('renders one block per ladder level in descending order', async () => {
    renderPage();

    await screen.findByRole('heading', { name: '连板天梯', level: 1 });

    await waitFor(() => expect(levelBlocks()).toHaveLength(3));

    // High board first, low board last.
    expect(levelBlocks().map((block) => block.getAttribute('data-level'))).toEqual(['3', '2', '1']);
    expect(screen.getByText('3 板')).toBeInTheDocument();
    expect(screen.getByText('2 板')).toBeInTheDocument();
    expect(screen.getByText('1 板')).toBeInTheDocument();
    expect(stockCards()).toHaveLength(5);
  });

  it('draws one bar per level in the distribution chart', async () => {
    renderPage();

    await screen.findByTestId('distribution-chart');

    expect(screen.getAllByTestId('distribution-bar')).toHaveLength(3);
  });

  it('warns when the previous-day pool is missing', async () => {
    get.mockResolvedValue(
      makeResponse({
        promotion: { available: false, promotion_rate: null, promoted: 0, failed: 0, by_level: [] },
        degraded: ['previous_pool_unavailable'],
      }),
    );

    renderPage();

    const banner = await screen.findByTestId('promotion-unavailable');
    expect(banner).toHaveTextContent('暂无昨日涨停池，晋级率不可用');
    expect(screen.queryByTestId('highest-successor')).not.toBeInTheDocument();
    // The degraded code is rendered by the promotion banner only, not twice.
    expect(screen.queryByTestId('ladder-degraded')).not.toBeInTheDocument();
  });

  it('shows the promotion rate and per-level table when available', async () => {
    renderPage();

    const panel = await screen.findByTestId('promotion-panel');
    expect(panel).toHaveTextContent('19.0');
    expect(screen.getAllByTestId('promotion-step')).toHaveLength(1);
    expect(screen.getByTestId('highest-successor')).toHaveTextContent('三连板股');
  });

  it('filters stocks by keyword search', async () => {
    renderPage();

    await waitFor(() => expect(stockCards()).toHaveLength(5));

    fireEvent.change(screen.getByRole('searchbox', { name: '搜索名称 / 代码' }), {
      target: { value: '首板甲' },
    });

    await waitFor(() => expect(stockCards()).toHaveLength(1));
    expect(stockCards()[0]).toHaveTextContent('首板甲');
  });

  it('filters down to one-character (一字) boards', async () => {
    renderPage();

    await waitFor(() => expect(stockCards()).toHaveLength(5));

    fireEvent.click(screen.getByRole('button', { name: '只看一字板' }));

    await waitFor(() => expect(stockCards()).toHaveLength(1));
    expect(stockCards()[0]).toHaveTextContent('三连板股');
  });

  it('filters out broken boards', async () => {
    renderPage();

    await waitFor(() => expect(stockCards()).toHaveLength(5));

    fireEvent.click(screen.getByRole('button', { name: '只看未炸板' }));

    await waitFor(() => expect(stockCards()).toHaveLength(4));
    expect(stockCards().some((card) => (card.textContent ?? '').includes('两连板甲'))).toBe(false);
  });

  it('shows an empty state when there are no limit-up stocks today', async () => {
    get.mockResolvedValue(
      makeResponse({
        total: 0,
        max_level: 0,
        broken_count: 0,
        yizi_count: 0,
        distribution: {},
        levels: [],
        promotion: { available: false, promotion_rate: null, promoted: 0, failed: 0, by_level: [] },
        degraded: ['previous_pool_unavailable'],
      }),
    );

    renderPage();

    const empty = await screen.findByTestId('ladder-empty');
    expect(within(empty).getByText('今天没有涨停股（或数据未更新）')).toBeInTheDocument();
    expect(screen.getByTestId('distribution-empty')).toBeInTheDocument();
  });

  it('surfaces a retryable error when the request fails', async () => {
    get.mockRejectedValue(new Error('boom'));

    renderPage();

    await screen.findByText('连板天梯加载失败');
    // The error banner carries its own retry button; the header has a refresh too.
    const banner = screen.getByRole('alert');
    expect(within(banner).getByRole('button', { name: '刷新' })).toBeInTheDocument();
  });

  it('copies a stock code when its name is clicked', async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, 'clipboard', { configurable: true, value: { writeText } });

    renderPage();

    await waitFor(() => expect(stockCards()).toHaveLength(5));

    fireEvent.click(screen.getByRole('button', { name: /首板甲/ }));

    await waitFor(() => expect(writeText).toHaveBeenCalledWith('600001'));
    expect(screen.getAllByText('已复制').length).toBeGreaterThan(0);
  });
});
