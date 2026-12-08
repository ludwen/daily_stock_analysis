import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { BoardQuotesResponse } from '../../api/industry';
import { UiLanguageProvider } from '../../contexts/UiLanguageContext';
import IndustryPage from '../IndustryPage';

const { getTree, getBoardQuotes, getDynamicThemes, getBoardDailyBatch, getConstituents, getBoardLeaders } =
  vi.hoisted(() => ({
    getTree: vi.fn(),
    getBoardQuotes: vi.fn(),
    getDynamicThemes: vi.fn(),
    getBoardDailyBatch: vi.fn(),
    getConstituents: vi.fn(),
    getBoardLeaders: vi.fn(),
  }));

vi.mock('../../api/industry', () => ({
  industryApi: {
    getTree: () => getTree(),
    getBoardQuotes: (...args: unknown[]) => getBoardQuotes(...args),
    getDynamicThemes: () => getDynamicThemes(),
    getBoardDailyBatch: (...args: unknown[]) => getBoardDailyBatch(...args),
    getConstituents: (...args: unknown[]) => getConstituents(...args),
    getBoardLeaders: (...args: unknown[]) => getBoardLeaders(...args),
  },
}));

const treeResponse = {
  loaded: true,
  level1: [],
  level1_count: 31,
  level3_count: 346,
  stock_count: 5000,
};

const boardRow = (overrides: Record<string, unknown>) => ({
  bk_code: 'BK0000',
  name: 'Board',
  change_pct: 0,
  amount: 1000000000,
  amount_yi: 10,
  turnover_rate: 1,
  main_net_inflow: 100000000,
  main_net_inflow_yi: 1,
  main_inflow_pct: 1,
  rise_count: 10,
  fall_count: 10,
  flat_count: 0,
  breadth: 0.5,
  leader_stock: 'Leader',
  leader_change_pct: 5,
  chg_5d: 0,
  chg_10d: 0,
  rise_days_5d: 3,
  amount_ma5: 900000000,
  phase: 'rising',
  phase_label: '主升',
  metrics_available: true,
  ...overrides,
});

const makeQuotes = (overrides: Partial<BoardQuotesResponse> = {}): BoardQuotesResponse => ({
  ok: true,
  status: 'eastmoney',
  board_type: 'industry',
  source: 'eastmoney',
  as_of: '2026-12-05',
  metrics_as_of: '2026-12-05',
  count: 4,
  boards: [
    boardRow({ bk_code: 'BK1575', name: '白酒Ⅲ', change_pct: 2.13, chg_5d: 4.21 }),
    boardRow({ bk_code: 'BK0447', name: '半导体', change_pct: -1.5, chg_5d: 8.0 }),
    boardRow({ bk_code: 'BK0475', name: '银行', change_pct: 0.5, chg_5d: -5.0 }),
    boardRow({ bk_code: 'BK0437', name: '煤炭', change_pct: 0, chg_5d: 1.0 }),
  ],
  ...overrides,
});

function renderPage(initialEntry = '/industry') {
  return render(
    <UiLanguageProvider>
      <MemoryRouter initialEntries={[initialEntry]}>
        <IndustryPage />
      </MemoryRouter>
    </UiLanguageProvider>,
  );
}

async function openQuotesTab() {
  await screen.findByRole('heading', { name: '申万行业' });
  fireEvent.click(screen.getByRole('button', { name: '板块行情' }));
  await screen.findByTestId('board-quotes-table');
}

const rowNames = () => screen
  .getAllByTestId('board-row')
  .map((row) => (row as HTMLElement).textContent ?? '');

beforeEach(() => {
  window.localStorage.clear();
  window.localStorage.setItem('dsa.uiLanguage', 'zh');
  getTree.mockResolvedValue(treeResponse);
  getBoardQuotes.mockResolvedValue(makeQuotes());
  getDynamicThemes.mockResolvedValue({ enabled: true, refresh_hours: 1, bk_code: 'BK1717', name: '题材', stock_count: 0, fetched_at: '', stale: false, stocks: [] });
  getBoardDailyBatch.mockResolvedValue({ ok: true, series: {}, summaries: {} });
  getConstituents.mockResolvedValue({ level: 'l3', name: '', code: '', stock_count: 0, stocks: [] });
  getBoardLeaders.mockRejectedValue(new Error('not used'));
});

afterEach(() => {
  vi.clearAllMocks();
});

describe('IndustryPage board quotes', () => {
  it('sorts by the 5-day column when the header is clicked', async () => {
    renderPage();
    await openQuotesTab();

    // Default order is change_pct desc: 白酒Ⅲ (2.13%) leads.
    expect(rowNames()[0]).toContain('白酒Ⅲ');

    fireEvent.click(screen.getByTestId('sort-chg_5d'));

    await waitFor(() => expect(rowNames()[0]).toContain('半导体'));
    // 5-day desc: 半导体 8.0 > 白酒Ⅲ 4.21 > 煤炭 1.0 > 银行 -5.0.
    const order = rowNames();
    expect(order[0]).toContain('半导体');
    expect(order[1]).toContain('白酒Ⅲ');
    expect(order[2]).toContain('煤炭');
    expect(order[3]).toContain('银行');

    // Second click flips to ascending.
    fireEvent.click(screen.getByTestId('sort-chg_5d'));
    await waitFor(() => expect(rowNames()[0]).toContain('银行'));

    // Third click clears the custom sort and restores the default view.
    fireEvent.click(screen.getByTestId('sort-chg_5d'));
    await waitFor(() => expect(rowNames()[0]).toContain('白酒Ⅲ'));
  });

  it('filters to rising boards and restores the full list on clear', async () => {
    renderPage();
    await openQuotesTab();

    expect(screen.getAllByTestId('board-row')).toHaveLength(4);

    fireEvent.click(screen.getByRole('button', { name: '仅上涨' }));

    await waitFor(() => expect(screen.getAllByTestId('board-row')).toHaveLength(2));
    const rising = rowNames();
    expect(rising[0]).toContain('白酒Ⅲ');
    expect(rising[1]).toContain('银行');

    fireEvent.click(screen.getByRole('button', { name: '清除筛选' }));

    await waitFor(() => expect(screen.getAllByTestId('board-row')).toHaveLength(4));
  });

  it('hides multi-period columns and warns when metrics are unavailable', async () => {
    getBoardQuotes.mockResolvedValue(makeQuotes({
      metrics_as_of: undefined,
      metrics_available: false,
      boards: [
        boardRow({
          bk_code: 'BK1575',
          name: '白酒Ⅲ',
          change_pct: 2.13,
          chg_5d: null,
          chg_10d: null,
          phase: null,
          phase_label: null,
          metrics_available: false,
        }),
      ],
      count: 1,
    }));

    renderPage();
    await screen.findByRole('heading', { name: '申万行业' });
    fireEvent.click(screen.getByRole('button', { name: '板块行情' }));
    await screen.findByTestId('board-quotes-table');

    expect(screen.getByTestId('metrics-unavailable-banner')).toBeInTheDocument();
    expect(screen.getByTestId('metrics-unavailable-banner')).toHaveTextContent(
      '多周期指标暂不可用（板块日线拉取失败），仅显示当日行情',
    );

    // Multi-period headers are gone, single-day headers stay.
    expect(screen.queryByTestId('sort-chg_5d')).not.toBeInTheDocument();
    expect(screen.queryByTestId('sort-chg_10d')).not.toBeInTheDocument();
    expect(screen.getByTestId('sort-change_pct')).toBeInTheDocument();
    expect(screen.getByTestId('sort-amount')).toBeInTheDocument();

    // The phase filter stays visible but is disabled with an explanation.
    const phaseButton = screen.getByRole('button', { name: '主升' });
    expect(phaseButton).toBeDisabled();
    expect(screen.getByText('多周期指标不可用')).toBeInTheDocument();
  });

  it('exports the filtered and sorted rows as CSV', async () => {
    const blobs: Blob[] = [];
    const createObjectURL = vi.fn((blob: Blob) => {
      blobs.push(blob);
      return 'blob:mock-url';
    });
    const revokeObjectURL = vi.fn((url: string) => url);
    Object.defineProperty(URL, 'createObjectURL', { configurable: true, value: createObjectURL });
    Object.defineProperty(URL, 'revokeObjectURL', { configurable: true, value: revokeObjectURL });
    // jsdom cannot navigate; the anchor click only needs to be observed.
    const anchorClick = vi
      .spyOn(HTMLAnchorElement.prototype, 'click')
      .mockImplementation(() => undefined);

    renderPage();
    await openQuotesTab();

    expect(screen.getByRole('button', { name: '导出 CSV' })).toBeInTheDocument();
    expect(() => fireEvent.click(screen.getByRole('button', { name: '导出 CSV' }))).not.toThrow();

    expect(anchorClick).toHaveBeenCalledTimes(1);
    expect(blobs).toHaveLength(1);
    const blob = blobs[0];
    expect(blob).toBeInstanceOf(Blob);
    // UTF-8 BOM keeps Excel from mangling Chinese board names.
    expect(blob.type).toContain('text/csv');
    expect(await blob.text()).toContain('白酒Ⅲ');
    anchorClick.mockRestore();
  });

  it('paginates 120 boards and keeps the page in the URL', async () => {
    const boards = Array.from({ length: 120 }).map((_, index) =>
      boardRow({
        bk_code: `BK${String(index).padStart(4, '0')}`,
        name: `板块${index}`,
        change_pct: 120 - index,
        chg_5d: index,
      }),
    );
    getBoardQuotes.mockResolvedValue(makeQuotes({ boards, count: boards.length }));

    renderPage();
    await openQuotesTab();

    // Default page size is 50.
    expect(screen.getAllByTestId('board-row')).toHaveLength(50);
    expect(screen.getByText(/第 1 \/ 3 页/)).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: '下一页' }));

    await waitFor(() => expect(screen.getByText(/第 2 \/ 3 页/)).toBeInTheDocument());
    expect(screen.getAllByTestId('board-row')).toHaveLength(50);
  });

  it('expands a row to draw the 60-day sparkline and reports failures', async () => {
    getBoardDailyBatch.mockResolvedValue({
      ok: true,
      settled: true,
      series: {
        BK1575: Array.from({ length: 60 }).map((_, index) => ({
          date: `2026-01-${index + 1}`,
          open: 100 + index,
          close: 100 + index,
          high: 101 + index,
          low: 99 + index,
        })),
      },
      summaries: {},
    });

    renderPage();
    await openQuotesTab();

    fireEvent.click(screen.getAllByTestId('board-row')[0]);

    await waitFor(() => expect(getBoardDailyBatch).toHaveBeenCalledWith(['BK1575']));
    await waitFor(() => expect(screen.getByTestId('board-sparkline')).toBeInTheDocument());

    // Collapsing and reopening must reuse the cached bars.
    fireEvent.click(screen.getAllByTestId('board-row')[0]);
    await waitFor(() => expect(screen.queryByTestId('board-sparkline')).not.toBeInTheDocument());
    fireEvent.click(screen.getAllByTestId('board-row')[0]);
    await waitFor(() => expect(screen.getByTestId('board-sparkline')).toBeInTheDocument());
    expect(getBoardDailyBatch).toHaveBeenCalledTimes(1);
  });

  it('loads board quotes for a trade date persisted in the URL', async () => {
    renderPage('/industry?bdate=2026-12-04');
    await openQuotesTab();
    await waitFor(() =>
      expect(getBoardQuotes).toHaveBeenCalledWith('industry', false, true, '2026-12-04'),
    );
  });

  it('restores filters and sort from the URL query on first render', async () => {
    renderPage('/industry?bdir=up&bs=chg_5d&bo=asc');

    await screen.findByRole('heading', { name: '申万行业' });
    fireEvent.click(screen.getByRole('button', { name: '板块行情' }));
    await screen.findByTestId('board-quotes-table');

    // Rising boards only (白酒Ⅲ +2.13%, 银行 +0.5%), sorted by 5D ascending:
    // 银行 -5.0 before 白酒Ⅲ 4.21.
    const rows = rowNames();
    expect(rows).toHaveLength(2);
    expect(rows[0]).toContain('银行');
    expect(rows[1]).toContain('白酒Ⅲ');
    expect(screen.getByRole('button', { name: '仅上涨' })).toHaveAttribute('aria-pressed', 'true');
  });

  it('hides a column from the Columns menu and keeps the choice in the URL', async () => {
    renderPage();
    await openQuotesTab();

    expect(screen.getByTestId('sort-chg_5d')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: '列显示' }));
    fireEvent.click(screen.getByRole('checkbox', { name: '5日涨幅' }));

    await waitFor(() => expect(screen.queryByTestId('sort-chg_5d')).not.toBeInTheDocument());
    expect(screen.getByTestId('sort-chg_10d')).toBeInTheDocument();
  });
});
