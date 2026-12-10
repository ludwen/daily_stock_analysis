import { beforeEach, describe, expect, it, vi } from 'vitest';
import { analysisApi } from '../analysis';

const post = vi.hoisted(() => vi.fn());

vi.mock('../index', () => ({
  default: {
    get: vi.fn(),
    post,
  },
}));

describe('analysisApi.triggerMarketReview', () => {
  beforeEach(() => {
    post.mockReset();
    post.mockResolvedValue({
      status: 202,
      data: {
        status: 'accepted',
        message: 'accepted',
        send_notification: true,
        region: 'cn,us',
        task_id: 'market-task-1',
      },
    });
  });

  it('serializes selected markets to a comma-separated request string', async () => {
    const result = await analysisApi.triggerMarketReview({
      sendNotification: false,
      regions: ['cn', 'us'],
    });

    expect(post).toHaveBeenCalledWith(
      '/api/v1/analysis/market-review',
      {
        send_notification: false,
        report_language: undefined,
        region: 'cn,us',
      },
      expect.any(Object),
    );
    expect(result.region).toBe('cn,us');
  });

  it('omits region when the caller inherits the server default', async () => {
    await analysisApi.triggerMarketReview({ sendNotification: true });

    expect(post).toHaveBeenCalledWith(
      '/api/v1/analysis/market-review',
      {
        send_notification: true,
        report_language: undefined,
      },
      expect.any(Object),
    );
  });
});

describe('analysisApi.generateMarketReviewArticle', () => {
  beforeEach(() => {
    post.mockReset();
    post.mockResolvedValue({
      status: 200,
      data: {
        content: '## 公众号版\n\n正文',
        title: '公众号版',
        language: 'zh',
        source: 'request',
      },
    });
  });

  it('posts the on-screen recap with a long timeout because the rewrite is a synchronous LLM call', async () => {
    const result = await analysisApi.generateMarketReviewArticle({
      content: '  ## 大盘复盘\n正文  ',
      recordId: 7,
      region: 'cn',
      reportLanguage: 'zh',
    });

    expect(post).toHaveBeenCalledWith(
      '/api/v1/analysis/market-review/article',
      {
        content: '## 大盘复盘\n正文',
        record_id: '7',
        region: 'cn',
        report_language: 'zh',
      },
      { timeout: 180000 },
    );
    expect(result.content).toBe('## 公众号版\n\n正文');
  });

  it('falls back to the saved record when no recap text is available', async () => {
    await analysisApi.generateMarketReviewArticle({ recordId: 9 });

    expect(post).toHaveBeenCalledWith(
      '/api/v1/analysis/market-review/article',
      {
        record_id: '9',
        region: undefined,
        report_language: undefined,
      },
      { timeout: 180000 },
    );
  });
});
