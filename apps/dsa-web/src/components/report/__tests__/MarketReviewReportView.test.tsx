import { act, cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { analysisApi } from '../../../api/analysis';
import type { AnalysisReport, MarketReviewPayload } from '../../../types/analysis';
import { markdownToPlainText } from '../../../utils/markdown';
import { MarketReviewReportView } from '../MarketReviewReportView';

vi.mock('../../../api/history', () => ({
  historyApi: {
    getMarkdown: vi.fn(),
  },
}));

vi.mock('../../../api/analysis', () => ({
  analysisApi: {
    generateMarketReviewArticle: vi.fn(),
  },
}));

const generateArticleMock = vi.mocked(analysisApi.generateMarketReviewArticle);

const writeTextMock = vi.fn().mockResolvedValue(undefined);
let originalClipboard: Navigator['clipboard'] | undefined;

beforeEach(() => {
  vi.useFakeTimers();
  writeTextMock.mockClear();
  originalClipboard = navigator.clipboard;
  Object.defineProperty(navigator, 'clipboard', {
    configurable: true,
    value: { writeText: writeTextMock },
  });
});

afterEach(() => {
  cleanup();
  vi.runOnlyPendingTimers();
  Object.defineProperty(navigator, 'clipboard', {
    configurable: true,
    value: originalClipboard,
  });
  vi.useRealTimers();
});

const englishMarketReviewReport: AnalysisReport = {
  meta: {
    queryId: 'market-review-q-1',
    stockCode: 'MARKET',
    stockName: 'Market Review',
    reportType: 'market_review',
    reportLanguage: 'en',
    createdAt: '2026-03-18T08:00:00Z',
  },
  summary: {
    analysisSummary: '',
    operationAdvice: '',
    trendPrediction: '',
    sentimentScore: undefined as unknown as number,
  },
};

const combinedMarketReviewPayload: MarketReviewPayload = {
  version: 1,
  kind: 'market_review',
  region: 'cn,hk',
  language: 'zh',
  rootTitle: '大盘复盘',
  markets: {
    cn: {
      title: 'A股市场',
      breadth: {
        upCount: 3120,
        downCount: 1420,
        limitUpCount: 72,
        limitDownCount: 4,
        totalAmount: 9600,
        turnoverUnit: '亿元',
      },
      indices: [{
        code: '000300',
        name: '沪深300',
        current: 3920.2,
        changePct: 1.2,
        high: 3940.5,
        low: 3860.1,
      }],
      sectors: {
        top: [{ name: '半导体', changePct: 2.35 }],
        bottom: [{ name: '煤炭', changePct: -1.1 }],
      },
      concepts: {
        top: [{ name: '机器人概念', changePct: 4.2 }],
        bottom: [{ name: '转基因', changePct: -2.05 }],
      },
    },
    hk: {
      title: '港股市场',
      breadth: {
        upCount: 680,
        downCount: 410,
        limitUpCount: 0,
        limitDownCount: 0,
        totalAmount: 1180,
        turnoverUnit: '亿港元',
      },
      indices: [{
        code: 'HSI',
        name: '恒生指数',
        current: 18920.4,
        changePct: -0.5,
        high: 19050.2,
        low: 18780.3,
      }],
    },
  },
};

const noBreadthMarketReviewPayload: MarketReviewPayload = {
  version: 1,
  kind: 'market_review',
  region: 'us',
  language: 'en',
  title: 'Market Review',
  rootTitle: 'Market Review',
  indices: [{
    code: 'SPX',
    name: 'S&P 500',
    current: 5200,
    changePct: 0.68,
    high: 5235.2,
    low: 5170.4,
  }],
  sectors: {
    top: [{ name: 'Technology', changePct: 1.9 }],
    bottom: [{ name: 'Energy', changePct: -0.8 }],
  },
  news: [],
  sections: [],
};

describe('MarketReviewReportView', () => {
  it('uses localized summary card labels and fallbacks for English reports', () => {
    render(
      <MarketReviewReportView
        report={englishMarketReviewReport}
        content="# Market Review"
        reportLanguage="en"
      />,
    );

    expect(screen.getByText('Review Summary')).toBeInTheDocument();
    expect(screen.getByText('No review summary yet')).toBeInTheDocument();
    expect(screen.getByText('Market Sentiment')).toBeInTheDocument();
    expect(screen.getByText('No score yet')).toBeInTheDocument();
    expect(screen.getByText('Rotation & Funds')).toBeInTheDocument();
    expect(screen.getByText('No rotation view yet')).toBeInTheDocument();
    expect(screen.getByText('Risks & Watchlist')).toBeInTheDocument();
    expect(screen.getByText('No key observations yet')).toBeInTheDocument();
    expect(screen.queryByText('复盘摘要')).not.toBeInTheDocument();
    expect(screen.queryByText('暂无摘要')).not.toBeInTheDocument();
  });

  it('renders structured data for every market in a combined market review payload', () => {
    render(
      <MarketReviewReportView
        payload={combinedMarketReviewPayload}
        content="# 大盘复盘"
        reportLanguage="zh"
      />,
    );

    expect(screen.getByText('A股市场')).toBeInTheDocument();
    expect(screen.getByText('港股市场')).toBeInTheDocument();
    expect(screen.getByText('沪深300')).toBeInTheDocument();
    expect(screen.getByText('恒生指数')).toBeInTheDocument();
    expect(screen.getByText('3120')).toBeInTheDocument();
    expect(screen.getByText('680')).toBeInTheDocument();
  });

  it('renders industry and concept rankings from structured market review payloads', () => {
    render(
      <MarketReviewReportView
        payload={combinedMarketReviewPayload}
        content="# 大盘复盘"
        reportLanguage="zh"
      />,
    );

    expect(screen.getAllByText('行业板块')).toHaveLength(2);
    expect(screen.getAllByText('概念板块')).toHaveLength(2);
    expect(screen.getByText('半导体')).toBeInTheDocument();
    expect(screen.getByText('机器人概念')).toBeInTheDocument();
    expect(screen.getByText('+4.20%')).toBeInTheDocument();
    expect(screen.getByText('-2.05%')).toBeInTheDocument();
  });

  it('localizes structured market data labels for Chinese reports', () => {
    render(
      <MarketReviewReportView
        payload={combinedMarketReviewPayload}
        content="# 大盘复盘"
        reportLanguage="zh"
      />,
    );

    expect(screen.getByText('结构化大盘数据')).toBeInTheDocument();
    expect(screen.getAllByText('上涨家数')).toHaveLength(2);
    expect(screen.getAllByText('下跌家数')).toHaveLength(2);
    expect(screen.getAllByText('涨停/跌停')).toHaveLength(2);
    expect(screen.getAllByText('成交额')).toHaveLength(2);
    expect(screen.getAllByText('指数')).toHaveLength(2);
    expect(screen.getAllByText('最新')).toHaveLength(2);
    expect(screen.getAllByText('涨跌幅')).toHaveLength(2);
    expect(screen.getAllByText('高/低')).toHaveLength(2);
    expect(screen.queryByText('Structured Market Data')).not.toBeInTheDocument();
    expect(screen.queryByText('Advancers')).not.toBeInTheDocument();
    expect(screen.queryByText('Index')).not.toBeInTheDocument();
  });

  it('shows "No data" when breadth is not available for a market review payload', () => {
    render(
      <MarketReviewReportView
        payload={noBreadthMarketReviewPayload}
        content="# Market Review"
        reportLanguage="en"
      />,
    );

    expect(screen.getByText('Structured Market Data')).toBeInTheDocument();
    expect(screen.getByText('No data')).toBeInTheDocument();
    expect(screen.getByText('S&P 500')).toBeInTheDocument();
    expect(screen.getAllByText('Industry Sectors').length).toBeGreaterThan(0);
    expect(screen.getByText('Technology')).toBeInTheDocument();
    expect(screen.getByText('Energy')).toBeInTheDocument();
    expect(screen.queryByText('Advancers')).not.toBeInTheDocument();
    expect(screen.queryByText('Decliners')).not.toBeInTheDocument();
  });

  it('formats structured market numbers to two decimal places', () => {
    const payload: MarketReviewPayload = {
      version: 1,
      kind: 'market_review',
      region: 'cn',
      language: 'en',
      title: 'Market Review',
      rootTitle: 'Market Review',
      breadth: {
        upCount: 4327,
        downCount: 1145,
        limitUpCount: 222,
        limitDownCount: 12,
        totalAmount: 36822.49698199988,
        turnoverUnit: 'bn',
      },
      indices: [{
        code: '000001',
        name: 'Shanghai Composite',
        current: 4112.446,
        changePct: 0.44079750937683315,
        high: 4143.314,
        low: 4087.536,
      }],
    };

    render(
      <MarketReviewReportView
        payload={payload}
        content="# Market Review"
        reportLanguage="en"
      />,
    );

    expect(screen.getByText('36822.50 bn')).toBeInTheDocument();
    expect(screen.getByText('4112.45')).toBeInTheDocument();
    expect(screen.getByText('0.44%')).toBeInTheDocument();
    expect(screen.getByText('4143.31 / 4087.54')).toBeInTheDocument();
    expect(screen.queryByText(/36822\.496/)).not.toBeInTheDocument();
    expect(screen.queryByText(/0\.440797/)).not.toBeInTheDocument();
  });

  it('formats string-backed market numbers and hides missing high/low zeros', () => {
    const payload = {
      version: 1,
      kind: 'market_review',
      region: 'cn',
      language: 'en',
      title: 'Market Review',
      rootTitle: 'Market Review',
      breadth: {
        upCount: '4,327',
        downCount: '1,145',
        limitUpCount: '0',
        limitDownCount: '12',
        totalAmount: '36,822.49698199988',
        turnoverUnit: 'bn',
      },
      indices: [{
        code: '000001',
        name: 'Shanghai Composite',
        current: '4,112.446',
        changePct: '0.44079750937683315%',
        high: 0,
        low: '0',
      }],
    } as unknown as MarketReviewPayload;

    render(
      <MarketReviewReportView
        payload={payload}
        content="# Market Review"
        reportLanguage="en"
      />,
    );

    expect(screen.getByText('4327')).toBeInTheDocument();
    expect(screen.getByText('36822.50 bn')).toBeInTheDocument();
    expect(screen.getByText('4112.45')).toBeInTheDocument();
    expect(screen.getByText('0.44%')).toBeInTheDocument();
    expect(screen.queryByText('0.00 / 0.00')).not.toBeInTheDocument();
    expect(screen.queryByText(/0\.440797/)).not.toBeInTheDocument();
  });

  it('opens run flow for historical market review records', () => {
    const onOpenRunFlow = vi.fn();

    render(
      <MarketReviewReportView
        payload={combinedMarketReviewPayload}
        content="# 大盘复盘"
        recordId={7}
        reportLanguage="zh"
        onOpenRunFlow={onOpenRunFlow}
      />,
    );

    fireEvent.click(screen.getByRole('button', { name: '查看历史记录 7 运行流' }));

    expect(onOpenRunFlow).toHaveBeenCalledWith(7);
  });

  it('keeps the existing copy buttons and adds a portrait copy that rewrites wide tables', async () => {
    const markdown = [
      '## 一、盘面总览',
      '',
      '| 指数 | 最新 | 涨跌幅 | 开盘 |',
      '|------|------|--------|------|',
      '| 上证指数 | 3639.59 | +1.08% | 3600.10 |',
      '',
      '| 排名 | 行业板块 | 涨跌幅 |',
      '|------|----------|--------|',
      '| 1 | 渔业 | +6.60% |',
    ].join('\n');

    render(<MarketReviewReportView payload={combinedMarketReviewPayload} content={markdown} reportLanguage="zh" />);

    // 页面渲染保持原样：宽表仍然是表格，没有被改写成竖屏列表。
    expect(screen.getAllByRole('table').length).toBeGreaterThan(0);
    expect(screen.getAllByRole('columnheader', { name: '开盘' }).length).toBeGreaterThan(0);
    expect(screen.queryByText('**上证指数**')).not.toBeInTheDocument();

    const copyMarkdown = screen.getByRole('button', { name: '复制 Markdown 源码' });
    const copyText = screen.getByRole('button', { name: '复制纯文本' });
    const copyPortrait = screen.getByRole('button', { name: '复制竖屏版 Markdown' });
    const clickCopy = async (button: HTMLElement) => {
      await act(async () => {
        fireEvent.click(button);
        await Promise.resolve();
      });
    };
    // 复制成功后 2 秒内所有复制按钮禁用并显示对勾，走完计时后恢复。
    const finishCopyFeedback = () => {
      act(() => {
        vi.advanceTimersByTime(2000);
      });
    };

    await clickCopy(copyMarkdown);
    expect(writeTextMock).toHaveBeenLastCalledWith(markdown);
    finishCopyFeedback();

    await clickCopy(copyText);
    expect(writeTextMock).toHaveBeenLastCalledWith(markdownToPlainText(markdown));
    finishCopyFeedback();

    await clickCopy(copyPortrait);

    expect(writeTextMock).toHaveBeenLastCalledWith(
      [
        '## 一、盘面总览',
        '',
        '**上证指数**',
        '',
        '- 最新：3639.59',
        '- 涨跌幅：+1.08%',
        '- 开盘：3600.10',
        '',
        '| 排名 | 行业板块 | 涨跌幅 |',
        '|------|----------|--------|',
        '| 1 | 渔业 | +6.60% |',
      ].join('\n'),
    );
    expect(copyPortrait.querySelector('svg.text-success')).not.toBeNull();
    expect(copyPortrait).toBeDisabled();
    expect(copyMarkdown).toBeDisabled();
    expect(copyText).toBeDisabled();

    finishCopyFeedback();

    expect(copyPortrait).not.toBeDisabled();
    expect(copyMarkdown).not.toBeDisabled();
    expect(copyText).not.toBeDisabled();
  });

  it('rewrites the on-screen recap into a WeChat article from the article button', async () => {
    vi.useRealTimers();
    generateArticleMock.mockReset();
    generateArticleMock.mockResolvedValue({
      content: '## 普涨式风险偏好释放日\n\n科创50一枝独秀。',
      title: '公众号版',
      language: 'zh',
      source: 'request',
    });
    const markdown = '## 2026-12-08 大盘复盘\n\n### 一、盘面总览\n\n正文';

    render(
      <MarketReviewReportView
        payload={combinedMarketReviewPayload}
        content={markdown}
        recordId={7}
        reportLanguage="zh"
      />,
    );

    try {
      fireEvent.click(screen.getByRole('button', { name: '生成公众号版' }));

      expect(await screen.findByText('科创50一枝独秀。')).toBeInTheDocument();
      expect(screen.getByText('公众号版')).toBeInTheDocument();
      // Combined "cn,hk" payloads are not a valid single region for the rewrite endpoint.
      expect(generateArticleMock).toHaveBeenCalledWith({ content: markdown, recordId: 7, reportLanguage: 'zh' });
      expect(generateArticleMock).toHaveBeenCalledTimes(1);
    } finally {
      vi.useFakeTimers();
    }
  });

  it('surfaces article generation failures with a retry action instead of breaking the report', async () => {
    vi.useRealTimers();
    const consoleError = vi.spyOn(console, 'error').mockImplementation(() => undefined);
    generateArticleMock.mockReset();
    generateArticleMock.mockRejectedValue(new Error('LLM 未配置或不可用'));
    const markdown = '## 2026-12-08 大盘复盘\n\n正文';
    const singleMarketPayload: MarketReviewPayload = {
      ...combinedMarketReviewPayload,
      region: 'cn',
      markets: undefined,
    };

    try {
      render(
        <MarketReviewReportView
          payload={singleMarketPayload}
          content={markdown}
          reportLanguage="zh"
        />,
      );

      fireEvent.click(screen.getByRole('button', { name: '生成公众号版' }));

      expect(await screen.findByText(/LLM 未配置或不可用/)).toBeInTheDocument();
      expect(generateArticleMock).toHaveBeenCalledWith({ content: markdown, region: 'cn', reportLanguage: 'zh' });
      expect(screen.getByRole('button', { name: '重新生成' })).toBeInTheDocument();
      expect(screen.getByTestId('market-review-report')).toBeInTheDocument();
    } finally {
      consoleError.mockRestore();
      vi.useFakeTimers();
    }
  });

  it('hides the article button until recap content is available', () => {
    render(
      <MarketReviewReportView
        payload={combinedMarketReviewPayload}
        content="   "
        reportLanguage="zh"
      />,
    );

    expect(screen.queryByRole('button', { name: '生成公众号版' })).not.toBeInTheDocument();
  });
});
