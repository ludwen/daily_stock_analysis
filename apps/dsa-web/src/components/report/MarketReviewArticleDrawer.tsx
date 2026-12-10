import type React from 'react';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Clipboard, RefreshCw } from 'lucide-react';
import { analysisApi } from '../../api/analysis';
import { toApiErrorMessage } from '../../api/error';
import type { MarketReviewArticleRequest, ReportLanguage } from '../../types/analysis';
import { getReportText, normalizeReportLanguage } from '../../utils/reportLanguage';
import { Drawer } from '../common/Drawer';
import { ReportMarkdownBody } from './ReportMarkdownBody';

interface MarketReviewArticleDrawerProps {
  isOpen: boolean;
  onClose: () => void;
  /** Payload reused for every (re)generation; changing it resets the drawer. */
  request: MarketReviewArticleRequest;
  reportLanguage?: ReportLanguage;
}

type ArticleOutcome =
  | { status: 'idle' }
  | { status: 'ready'; content: string }
  | { status: 'error'; message: string };

type ArticleState = { key: string } & ArticleOutcome;

const IDLE_OUTCOME: ArticleOutcome = { status: 'idle' };
const ARTICLE_COPY_RESET_MS = 2000;

/**
 * Second rendering of a market recap: one LLM pass that rewrites the saved
 * journal-style report into a WeChat-article style narrative for vertical reading.
 */
export const MarketReviewArticleDrawer: React.FC<MarketReviewArticleDrawerProps> = ({
  isOpen,
  onClose,
  request,
  reportLanguage = 'zh',
}) => {
  const text = getReportText(normalizeReportLanguage(reportLanguage));
  const requestKey = JSON.stringify(request);
  const [state, setState] = useState<ArticleState>({ key: '', status: 'idle' });
  // Regenerations requested from a click handler; the first generation is derived from `isOpen` + idle.
  const [pendingKey, setPendingKey] = useState<string | null>(null);
  const [copied, setCopied] = useState(false);
  const runIdRef = useRef(0);
  const inFlightKeyRef = useRef<string | null>(null);
  const copyTimerRef = useRef<number | null>(null);

  // State belonging to another source recap is discarded at render time instead of syncing it in an effect.
  const outcome: ArticleOutcome = state.key === requestKey ? state : IDLE_OUTCOME;
  const loading = pendingKey === requestKey || (isOpen && outcome.status === 'idle');
  const hasResult = outcome.status === 'ready' || outcome.status === 'error';

  const generate = useCallback(async () => {
    const runId = ++runIdRef.current;
    inFlightKeyRef.current = requestKey;
    try {
      const result = await analysisApi.generateMarketReviewArticle(request);
      if (runId !== runIdRef.current) {
        return;
      }
      const content = result.content?.trim();
      setState(
        content
          ? { key: requestKey, status: 'ready', content }
          : { key: requestKey, status: 'error', message: text.articleEmpty },
      );
    } catch (error: unknown) {
      if (runId !== runIdRef.current) {
        return;
      }
      console.error('Market review article generation failed:', error);
      setState({ key: requestKey, status: 'error', message: toApiErrorMessage(error, text.articleFailed) });
    } finally {
      if (runId === runIdRef.current) {
        inFlightKeyRef.current = null;
        setPendingKey((current) => (current === requestKey ? null : current));
      }
    }
  }, [request, requestKey, text.articleEmpty, text.articleFailed]);

  const needsFirstGeneration = isOpen && outcome.status === 'idle';
  useEffect(() => {
    if (!needsFirstGeneration || inFlightKeyRef.current === requestKey) {
      return;
    }
    void generate();
  }, [generate, needsFirstGeneration, requestKey]);

  useEffect(() => () => {
    if (copyTimerRef.current !== null) {
      window.clearTimeout(copyTimerRef.current);
    }
  }, []);

  const handleRegenerate = useCallback(() => {
    setPendingKey(requestKey);
    void generate();
  }, [generate, requestKey]);

  const handleCopy = useCallback(async () => {
    if (outcome.status !== 'ready') {
      return;
    }
    try {
      await navigator.clipboard.writeText(outcome.content);
      setCopied(true);
      if (copyTimerRef.current !== null) {
        window.clearTimeout(copyTimerRef.current);
      }
      copyTimerRef.current = window.setTimeout(() => setCopied(false), ARTICLE_COPY_RESET_MS);
    } catch (error) {
      console.error('Copy failed:', error);
    }
  }, [outcome]);

  const handleClose = useCallback(() => {
    runIdRef.current++;
    onClose();
  }, [onClose]);

  const actions = useMemo(
    () => (
      <div className="flex flex-wrap items-center gap-2">
        <button
          type="button"
          onClick={handleRegenerate}
          disabled={loading}
          className="home-surface-button inline-flex items-center gap-2 rounded-lg px-3 py-2 text-sm text-secondary-text hover:text-foreground disabled:opacity-50"
        >
          <RefreshCw className={`h-4 w-4 ${loading ? 'animate-spin' : ''}`} aria-hidden="true" />
          {text.articleRegenerate}
        </button>
        <button
          type="button"
          onClick={() => void handleCopy()}
          disabled={outcome.status !== 'ready'}
          className="home-surface-button inline-flex items-center gap-2 rounded-lg px-3 py-2 text-sm text-secondary-text hover:text-foreground disabled:opacity-50"
        >
          <Clipboard className="h-4 w-4" aria-hidden="true" />
          {copied ? text.articleCopied : text.articleCopy}
        </button>
      </div>
    ),
    [copied, handleCopy, handleRegenerate, loading, outcome.status, text.articleCopied, text.articleCopy, text.articleRegenerate],
  );

  const renderBody = () => {
    if (loading) {
      return (
        <div className="flex h-64 flex-col items-center justify-center">
          <div className="home-spinner h-10 w-10 animate-spin border-[3px]" />
          <p className="mt-4 text-sm text-secondary-text">{text.generatingArticle}</p>
        </div>
      );
    }
    if (outcome.status === 'error') {
      // The header "regenerate" button stays enabled in the error state and acts as the retry.
      return (
        <div className="flex h-64 flex-col items-center justify-center">
          <p className="max-w-md text-center text-sm text-danger">{outcome.message}</p>
        </div>
      );
    }
    if (outcome.status === 'ready') {
      return (
        <div className="space-y-4">
          <p className="text-xs leading-5 text-muted-text">{text.articleHint}</p>
          <div className="home-panel-card rounded-xl p-4">
            <ReportMarkdownBody content={outcome.content} />
          </div>
        </div>
      );
    }
    return null;
  };

  return (
    <Drawer
      isOpen={isOpen}
      onClose={handleClose}
      title={text.articleTitle}
      width="max-w-2xl"
      zIndex={100}
      backdropClassName="bg-background/56 backdrop-blur-[2px]"
    >
      <div className="space-y-4">
        {hasResult || loading ? actions : null}
        {renderBody()}
      </div>
    </Drawer>
  );
};
