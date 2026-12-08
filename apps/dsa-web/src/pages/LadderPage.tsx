import type React from 'react';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  AlertTriangle,
  ArrowUpRight,
  Check,
  ChevronDown,
  Copy,
  Flame,
  Info,
  RefreshCw,
  Search,
  ShieldAlert,
  TrendingUp,
  Trophy,
} from 'lucide-react';
import { ladderApi } from '../api/ladder';
import type {
  LadderBoardType,
  LadderLevel,
  LadderPromotion,
  LadderResponse,
  LadderStock,
} from '../api/ladder';
import { AppPage, Badge, Button, EmptyState, InlineAlert, PageHeader } from '../components/common';
import { cn } from '../utils/cn';

/* -------------------------------------------------------------------------- */
/* Copy (Chinese-first: this page explains limit-up mechanics to beginners)    */
/* -------------------------------------------------------------------------- */

const TEXT = {
  eyebrow: 'Limit-Up Ladder',
  title: '连板天梯',
  subtitle: '按连板高度分层看今天的涨停股，以及它们明天的晋级情况',
  asOf: '交易日',
  refresh: '刷新',
  refreshing: '刷新中',
  guideToggle: '术语说明',
  guideTitle: '一分钟看懂这张图',
  guideIntro: '从上往下读：越靠上连板越高、资金越坚决，风险也越大。下面每个词都是判断「明天还能不能涨」的关键。',

  termFirstBoard: '首板',
  termFirstBoardText:
    '今天第一次涨停的股票。为什么重要：首板是资金刚开始关注，第二天能不能接力决定了这波行情还有没有空间。',
  termStreak: '连板',
  termStreakText:
    '连续多个交易日涨停，例如「3 连板」表示连着 3 天封住涨停。为什么重要：连板越高说明资金越坚决，但越高位越容易在一天之内结束。',
  termBroken: '断板',
  termBrokenText:
    '昨天还在连板榜上，今天没能再封住涨停。为什么重要：断板说明接力资金撤退，往往是市场情绪转弱的第一个信号。',
  termYizi: '一字板',
  termYiziText:
    '开盘就涨停、全天没有打开。为什么重要：想买买不到、想卖卖不掉，说明抢筹最凶，第二天通常有溢价，但一旦打开回落也快。',
  termTWord: 'T 字板',
  termTWordText:
    '开盘涨停后盘中短暂打开又封回，K 线像个字母 T。为什么重要：说明有分歧但还是被封回去，强度介于一字板与普通涨停之间。',
  termZhaBan: '炸板',
  termZhaBanText:
    '盘中摸到过涨停但没封住，或者封住后又被打开。为什么重要：炸板多说明高位资金在跑，是情绪退潮的典型信号。',
  termPromotion: '晋级率',
  termPromotionText:
    '昨天 N 板的股票里，今天有多少成功变成 N+1 板。为什么重要：晋级率高说明打板赚钱效应好、资金愿意接力；低说明没人接，追高容易套。',
  termSeal: '封板资金',
  termSealText:
    '收盘时挂在涨停价上排队等买的资金（亿元）。为什么重要：金额越大说明买盘越硬，第二天高开的概率越大。',
  riskHint: '天梯只描述今天已经发生的事，不保证明天继续涨。高位板波动极大，请结合自己的仓位和止损纪律。',

  statTotal: '涨停总数',
  statTotalUnit: '家',
  statMax: '最高板',
  statMaxUnit: '连板',
  statBroken: '炸板数',
  statBrokenUnit: '家',
  statYizi: '一字板数',
  statYiziUnit: '家',
  distributionTitle: '连板分布',
  distributionSubtitle: '每一根柱子代表「几连板」，柱高是家数',
  distributionRefresh: '刷新分布',
  distributionEmpty: '暂无分布数据',
  distributionUnit: '家',

  promotionTitle: '晋级率',
  promotionSubtitle: '昨天的连板股今天有多少成功晋级到更高一板',
  promotionRate: '整体晋级率',
  promotionPromoted: '晋级成功',
  promotionFailed: '晋级失败',
  promotionTableFrom: '梯队',
  promotionTableTotal: '昨日家数',
  promotionTablePromoted: '晋级',
  promotionTableRate: '晋级率',
  promotionStepLabel: '{from} 板 → {to} 板',
  promotionTableEmpty: '暂无梯队明细',
  promotionUnavailable: '暂无昨日涨停池，晋级率不可用',
  promotionUnavailableHint: '需要先拿到昨天的涨停池数据才能计算晋级情况，可以先看下面的天梯。',
  highestSuccessorTitle: '当前最高板',
  highestSuccessorSuffix: '连板',
  highestSuccessorEmpty: '暂无晋级成功的最高板',

  filterSearch: '搜索名称 / 代码',
  filterYizi: '只看一字板',
  filterUnbroken: '只看未炸板',
  filterIndustry: '行业',
  filterAllIndustry: '全部行业',
  filterReset: '清除筛选',
  hitSummary: '命中 {hit} / 总 {total}',
  filterEmpty: '没有符合筛选条件的股票，试试清除筛选。',
  emptyTitle: '今天没有涨停股（或数据未更新）',
  emptyDescription: '涨停池可能还没更新，点刷新再试一次；如果市场极度低迷也可能真的没有涨停。',

  loadError: '连板天梯加载失败',
  loadErrorHint: '涨停池数据暂时取不到，通常是数据源冷启动或网络波动，点重试即可。',
  skeletonHint: '正在拉取今日涨停池，首次加载可能需要几十秒',

  levelBadge: '{level} 板',
  levelUnit: '板',
  levelCount: '{count} 家',
  levelAvgSeal: '平均封板强度',
  levelIndustries: '主要行业',
  levelNoStock: '该层暂无个股',

  stockPrice: '现价',
  stockChange: '涨跌幅',
  stockSealAmount: '封板资金(亿)',
  stockBreakCount: '炸板次数',
  stockTurnover: '换手率',
  stockAmount: '成交额(亿)',
  stockFirstLimit: '首封时间',
  stockSealStrength: '封板强度',
  stockCopied: '已复制',
  stockCopyHint: '点击股票名称复制代码',

  boardYizi: '一字',
  boardTWord: 'T字',
  boardNormal: '普通',
  boardBroken: '炸板',
  boardUnknown: '未知',

  degradedTitle: '数据提示',
  degradedUnknown: '部分数据暂不可用：{code}',
  degradedMap: {
    previous_pool_unavailable: '暂无昨日涨停池，晋级率不可用',
    ladder_pool_unavailable: '今日涨停池暂不可用，页面可能不完整',
    quote_unavailable: '部分个股行情获取失败，相关字段显示为 --',
    seal_strength_unavailable: '封板强度数据暂不可用，已按 -- 展示',
    industry_unavailable: '行业分类暂不可用，行业标签可能缺失',
    partial_pool: '涨停池只取到了部分数据，家数可能偏少',
  } as Record<string, string>,
} as const;

/* -------------------------------------------------------------------------- */
/* Formatting helpers                                                         */
/* -------------------------------------------------------------------------- */

function formatPct(value: number | null | undefined, digits = 2): string {
  if (value == null || Number.isNaN(value)) return '--';
  return `${value > 0 ? '+' : ''}${value.toFixed(digits)}%`;
}

function formatNumber(value: number | null | undefined, digits = 2): string {
  if (value == null || Number.isNaN(value)) return '--';
  return value.toFixed(digits);
}

/** Turnover and other magnitudes never carry a sign. */
function formatPlainPct(value: number | null | undefined, digits = 2): string {
  if (value == null || Number.isNaN(value)) return '--';
  return `${value.toFixed(digits)}%`;
}

function formatInteger(value: number | null | undefined): string {
  if (value == null || Number.isNaN(value)) return '--';
  return String(Math.round(value));
}

/** A-share convention: red for up, green for down. */
function pctClass(value: number | null | undefined): string {
  if (value == null || Number.isNaN(value)) return 'text-muted-text';
  if (value > 0) return 'text-danger';
  if (value < 0) return 'text-success';
  return 'text-secondary-text';
}

/** Seal strength is documented as 0..100, but tolerate a 0..1 feed. */
function toStrengthPct(value: number | null | undefined): number | null {
  if (value == null || Number.isNaN(value)) return null;
  const pct = Math.abs(value) <= 1 ? value * 100 : value;
  return Math.max(0, Math.min(100, pct));
}

/** Promotion rates arrive as 0..1; tolerate 0..100 so the display never lies. */
function toRatePct(value: number | null | undefined): number | null {
  if (value == null || Number.isNaN(value)) return null;
  const pct = Math.abs(value) <= 1 ? value * 100 : value;
  return Math.max(0, Math.min(100, pct));
}

/** `093015` -> `09:30:15`; anything unexpected passes through unchanged. */
function formatLimitTime(value: string | null | undefined): string {
  if (!value) return '--';
  const digits = value.replace(/[^0-9]/g, '');
  if (digits.length === 6) {
    return `${digits.slice(0, 2)}:${digits.slice(2, 4)}:${digits.slice(4, 6)}`;
  }
  if (digits.length === 4) {
    return `${digits.slice(0, 2)}:${digits.slice(2, 4)}`;
  }
  return value;
}

function applyTemplate(template: string, params: Record<string, string | number>): string {
  return template.replace(/\{(\w+)\}/g, (match, key: string) =>
    key in params ? String(params[key]) : match,
  );
}

function resolveBoardType(stock: LadderStock): LadderBoardType {
  if (stock.board_type === 'yizi' || stock.board_type === 't_word' || stock.board_type === 'normal' || stock.board_type === 'broken') {
    return stock.board_type;
  }
  if ((stock.break_count ?? 0) > 0) return 'broken';
  if (stock.is_yizi) return 'yizi';
  return 'normal';
}

const BOARD_TYPE_META: Record<LadderBoardType, { label: string; variant: 'default' | 'info' | 'warning' | 'danger' }> = {
  yizi: { label: TEXT.boardYizi, variant: 'info' },
  t_word: { label: TEXT.boardTWord, variant: 'warning' },
  normal: { label: TEXT.boardNormal, variant: 'default' },
  broken: { label: TEXT.boardBroken, variant: 'danger' },
};

const isYizi = (stock: LadderStock): boolean => stock.is_yizi === true || stock.board_type === 'yizi';

const isBroken = (stock: LadderStock): boolean =>
  (stock.break_count ?? 0) > 0 || stock.board_type === 'broken';

/* -------------------------------------------------------------------------- */
/* Small presentational pieces                                                */
/* -------------------------------------------------------------------------- */

const StrengthBar: React.FC<{ pct: number | null; className?: string }> = ({ pct, className }) => (
  <div className={cn('h-1.5 w-full overflow-hidden rounded-full bg-elevated/80', className)}>
    <div
      className={cn(
        'h-full rounded-full transition-all',
        pct == null ? 'bg-border' : pct >= 70 ? 'bg-cyan' : pct >= 40 ? 'bg-warning' : 'bg-danger',
      )}
      style={{ width: `${pct ?? 0}%` }}
    />
  </div>
);

const StatTile: React.FC<{
  label: string;
  value: string;
  unit?: string;
  tone?: string;
  icon: React.ReactNode;
}> = ({ label, value, unit, tone, icon }) => (
  <div className="rounded-2xl border border-border/70 bg-card/70 p-4">
    <div className="flex items-center justify-between">
      <span className="flex items-center gap-1.5 text-xs font-medium text-secondary-text">
        {icon}
        {label}
      </span>
    </div>
    <div className="mt-2 flex items-baseline gap-1">
      <span className={cn('font-mono text-2xl font-semibold leading-none', tone ?? 'text-foreground')}>{value}</span>
      {unit ? <span className="text-xs text-muted-text">{unit}</span> : null}
    </div>
  </div>
);

const GuidePanel: React.FC = () => (
  <div className="rounded-2xl border border-border/70 bg-card/70 p-4" data-testid="ladder-guide">
    <p className="text-sm font-semibold text-foreground">{TEXT.guideTitle}</p>
    <p className="mt-1 text-xs text-secondary-text">{TEXT.guideIntro}</p>
    <dl className="mt-3 grid gap-3 md:grid-cols-2">
      {[
        [TEXT.termFirstBoard, TEXT.termFirstBoardText],
        [TEXT.termStreak, TEXT.termStreakText],
        [TEXT.termBroken, TEXT.termBrokenText],
        [TEXT.termYizi, TEXT.termYiziText],
        [TEXT.termTWord, TEXT.termTWordText],
        [TEXT.termZhaBan, TEXT.termZhaBanText],
        [TEXT.termPromotion, TEXT.termPromotionText],
        [TEXT.termSeal, TEXT.termSealText],
      ].map(([term, body]) => (
        <div key={term} className="rounded-xl border border-border/60 bg-surface/50 px-3 py-2">
          <dt className="text-xs font-semibold text-foreground">{term}</dt>
          <dd className="mt-1 text-xs leading-5 text-secondary-text">{body}</dd>
        </div>
      ))}
    </dl>
    <p className="mt-3 text-xs text-warning">{TEXT.riskHint}</p>
  </div>
);

const DistributionChart: React.FC<{
  distribution: Record<string, number>;
  onRefresh: () => void;
  refreshing: boolean;
}> = ({ distribution, onRefresh, refreshing }) => {
  const bars = useMemo(() => {
    const entries = Object.entries(distribution ?? {})
      .map(([level, count]) => ({ level: Number(level), count: Number.isFinite(Number(count)) ? Number(count) : 0 }))
      .filter((item) => Number.isFinite(item.level))
      .sort((left, right) => left.level - right.level);
    const max = entries.reduce((peak, item) => Math.max(peak, item.count), 0);
    return entries.map((item) => ({
      ...item,
      pct: max > 0 ? Math.max(item.count > 0 ? 6 : 0, (item.count / max) * 100) : 0,
    }));
  }, [distribution]);

  return (
    <div className="rounded-2xl border border-border/70 bg-card/70 p-4">
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div>
          <p className="text-sm font-semibold text-foreground">{TEXT.distributionTitle}</p>
          <p className="mt-0.5 text-xs text-secondary-text">{TEXT.distributionSubtitle}</p>
        </div>
        <button
          type="button"
          onClick={onRefresh}
          disabled={refreshing}
          aria-label={TEXT.distributionRefresh}
          className="inline-flex items-center gap-1 rounded-lg border border-border/70 bg-card px-2 py-1 text-[11px] text-secondary-text transition-colors hover:text-foreground disabled:opacity-50"
        >
          <RefreshCw className={cn('h-3 w-3', refreshing ? 'animate-spin' : '')} />
          {TEXT.distributionRefresh}
        </button>
      </div>

      {bars.length === 0 ? (
        <p className="mt-6 text-xs text-muted-text" data-testid="distribution-empty">
          {TEXT.distributionEmpty}
        </p>
      ) : (
        <div className="mt-4 flex h-36 items-stretch gap-1.5" data-testid="distribution-chart">
          {bars.map((bar) => (
            <div key={bar.level} className="flex min-w-0 flex-1 flex-col items-center">
              <span className="mb-1 font-mono text-[10px] text-secondary-text">{bar.count}</span>
              <div className="relative w-full flex-1">
                <div
                  data-testid="distribution-bar"
                  role="img"
                  aria-label={`${bar.level} 板 · ${bar.count} ${TEXT.distributionUnit}`}
                  className="absolute bottom-0 w-full rounded-t-md bg-gradient-to-t from-cyan/30 to-cyan transition-all"
                  style={{ height: `${bar.pct}%` }}
                />
              </div>
              <span className="mt-1 truncate text-[10px] text-muted-text">{bar.level}板</span>
            </div>
          ))}
        </div>
      )}
    </div>
  );
};

const PromotionPanel: React.FC<{
  promotion: LadderPromotion | null | undefined;
  unavailable: boolean;
}> = ({ promotion, unavailable }) => {
  const ratePct = toRatePct(promotion?.promotion_rate ?? null);

  if (unavailable || !promotion || promotion.available !== true) {
    return (
      <div data-testid="promotion-unavailable">
        <InlineAlert
          variant="warning"
          title={TEXT.promotionUnavailable}
          message={TEXT.promotionUnavailableHint}
        />
      </div>
    );
  }

  const steps = promotion.by_level ?? [];
  const successor = promotion.highest_successor ?? null;

  return (
    <div className="space-y-3" data-testid="promotion-panel">
      <div className="grid gap-3 lg:grid-cols-[1.1fr_1fr]">
        <div className="rounded-2xl border border-border/70 bg-card/70 p-4">
          <p className="text-sm font-semibold text-foreground">{TEXT.promotionRate}</p>
          <div className="mt-2 flex items-baseline gap-1">
            <span
              className={cn(
                'font-mono text-4xl font-semibold leading-none',
                ratePct == null ? 'text-muted-text' : ratePct >= 30 ? 'text-danger' : ratePct >= 15 ? 'text-warning' : 'text-secondary-text',
              )}
            >
              {ratePct == null ? '--' : ratePct.toFixed(1)}
            </span>
            <span className="text-sm text-muted-text">%</span>
          </div>
          <div className="mt-3">
            <StrengthBar pct={ratePct} />
          </div>
          <div className="mt-3 grid grid-cols-2 gap-2">
            <div className="rounded-xl border border-border/60 bg-surface/50 px-2.5 py-2">
              <div className="text-[10px] text-muted-text">{TEXT.promotionPromoted}</div>
              <div className="mt-0.5 font-mono text-sm font-medium text-danger">{formatInteger(promotion.promoted)}</div>
            </div>
            <div className="rounded-xl border border-border/60 bg-surface/50 px-2.5 py-2">
              <div className="text-[10px] text-muted-text">{TEXT.promotionFailed}</div>
              <div className="mt-0.5 font-mono text-sm font-medium text-success">{formatInteger(promotion.failed)}</div>
            </div>
          </div>
        </div>

        <div className="rounded-2xl border border-warning/40 bg-warning/5 p-4" data-testid="highest-successor">
          <div className="flex items-center gap-1.5 text-xs font-medium text-warning">
            <Trophy className="h-3.5 w-3.5" />
            {TEXT.highestSuccessorTitle}
          </div>
          {successor ? (
            <div className="mt-2">
              <div className="flex flex-wrap items-baseline gap-2">
                <span className="text-lg font-semibold text-foreground">{successor.name}</span>
                <span className="font-mono text-xs text-muted-text">{successor.code}</span>
              </div>
              <div className="mt-1.5 inline-flex items-center gap-1 rounded-full border border-warning/40 bg-warning/10 px-2.5 py-0.5 text-xs text-warning">
                <Flame className="h-3 w-3" />
                {successor.level} {TEXT.highestSuccessorSuffix}
              </div>
            </div>
          ) : (
            <p className="mt-2 text-xs text-muted-text">{TEXT.highestSuccessorEmpty}</p>
          )}
        </div>
      </div>

      <div className="overflow-hidden rounded-2xl border border-border/70 bg-card/70">
        <table className="w-full text-left text-xs">
          <thead className="bg-elevated/40 text-[10px] uppercase tracking-wide text-muted-text">
            <tr>
              <th scope="col" className="px-3 py-2 font-medium">{TEXT.promotionTableFrom}</th>
              <th scope="col" className="px-3 py-2 text-right font-medium">{TEXT.promotionTableTotal}</th>
              <th scope="col" className="px-3 py-2 text-right font-medium">{TEXT.promotionTablePromoted}</th>
              <th scope="col" className="px-3 py-2 text-right font-medium">{TEXT.promotionTableRate}</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-border/40">
            {steps.length === 0 ? (
              <tr>
                <td colSpan={4} className="px-3 py-4 text-center text-muted-text">
                  {TEXT.promotionTableEmpty}
                </td>
              </tr>
            ) : (
              steps.map((step) => {
                const stepPct = toRatePct(step.rate);
                return (
                  <tr key={`${step.from}-${step.to}`} data-testid="promotion-step">
                    <td className="px-3 py-2 text-foreground">
                      {applyTemplate(TEXT.promotionStepLabel, { from: step.from, to: step.to })}
                    </td>
                    <td className="px-3 py-2 text-right font-mono text-secondary-text">{formatInteger(step.total)}</td>
                    <td className="px-3 py-2 text-right font-mono text-foreground">{formatInteger(step.promoted)}</td>
                    <td className="px-3 py-2">
                      <div className="flex items-center justify-end gap-2">
                        <div className="hidden w-16 sm:block">
                          <StrengthBar pct={stepPct} />
                        </div>
                        <span className="w-12 shrink-0 text-right font-mono text-secondary-text">
                          {stepPct == null ? '--' : `${stepPct.toFixed(1)}%`}
                        </span>
                      </div>
                    </td>
                  </tr>
                );
              })
            )}
          </tbody>
        </table>
      </div>
    </div>
  );
};

const StockCard: React.FC<{
  stock: LadderStock;
  copied: boolean;
  onCopy: (code: string) => void;
}> = ({ stock, copied, onCopy }) => {
  const boardType = resolveBoardType(stock);
  const meta = BOARD_TYPE_META[boardType];
  const strength = toStrengthPct(stock.seal_strength);
  const breakCount = stock.break_count ?? 0;
  const broken = boardType === 'broken' || breakCount > 0;

  return (
    <article
      data-testid="ladder-stock-card"
      data-code={stock.code}
      className="rounded-xl border border-border/60 bg-surface/60 p-3 transition-all hover:border-cyan/40 hover:bg-hover hover:shadow-soft-card"
    >
      <div className="flex items-start justify-between gap-2">
        <div className="min-w-0">
          <button
            type="button"
            onClick={() => onCopy(stock.code)}
            aria-label={`${stock.name} ${TEXT.stockCopyHint}`}
            className="group flex max-w-full items-center gap-1 text-left"
          >
            <span className="truncate text-sm font-semibold text-foreground group-hover:text-cyan">{stock.name}</span>
            {copied ? (
              <Check className="h-3 w-3 shrink-0 text-success" aria-hidden="true" />
            ) : (
              <Copy className="h-3 w-3 shrink-0 text-muted-text opacity-0 transition-opacity group-hover:opacity-100" aria-hidden="true" />
            )}
          </button>
          <div className="mt-0.5 flex items-center gap-1.5">
            <span className="font-mono text-[11px] text-muted-text">{stock.code}</span>
            {stock.limit_stat ? (
              <span className="rounded border border-border/50 bg-elevated/60 px-1 py-px text-[10px] text-secondary-text">
                {stock.limit_stat}
              </span>
            ) : null}
          </div>
        </div>
        <div className="flex shrink-0 flex-col items-end gap-1">
          <Badge variant={meta.variant}>{meta.label}</Badge>
          {copied ? <span className="text-[10px] text-success">{TEXT.stockCopied}</span> : null}
        </div>
      </div>

      <div className="mt-2 flex flex-wrap items-center gap-1.5 text-[11px]">
        {stock.industry ? (
          <span className="rounded-full border border-cyan/25 bg-cyan/10 px-2 py-0.5 text-cyan">{stock.industry}</span>
        ) : null}
        {broken ? (
          <span className="inline-flex items-center gap-1 rounded-full border border-warning/30 bg-warning/10 px-2 py-0.5 text-warning">
            <ShieldAlert className="h-3 w-3" />
            {TEXT.boardBroken} {breakCount > 0 ? breakCount : ''}
          </span>
        ) : null}
      </div>

      <div className="mt-2 flex items-baseline gap-2">
        <span className="font-mono text-base font-semibold text-foreground">{formatNumber(stock.price)}</span>
        <span className={cn('font-mono text-xs', pctClass(stock.change_pct))}>{formatPct(stock.change_pct)}</span>
      </div>

      <div className="mt-2 grid grid-cols-2 gap-1.5">
        <div className="rounded-lg border border-border/50 bg-card/60 px-2 py-1.5">
          <div className="text-[10px] text-muted-text">{TEXT.stockSealAmount}</div>
          <div className="mt-0.5 font-mono text-xs text-foreground">{formatNumber(stock.seal_amount_yi)}</div>
        </div>
        <div className="rounded-lg border border-border/50 bg-card/60 px-2 py-1.5">
          <div className="text-[10px] text-muted-text">{TEXT.stockBreakCount}</div>
          <div className={cn('mt-0.5 font-mono text-xs', breakCount > 0 ? 'text-warning' : 'text-secondary-text')}>
            {formatInteger(breakCount)}
          </div>
        </div>
        <div className="rounded-lg border border-border/50 bg-card/60 px-2 py-1.5">
          <div className="text-[10px] text-muted-text">{TEXT.stockTurnover}</div>
          <div className="mt-0.5 font-mono text-xs text-foreground">{formatPlainPct(stock.turnover_rate)}</div>
        </div>
        <div className="rounded-lg border border-border/50 bg-card/60 px-2 py-1.5">
          <div className="text-[10px] text-muted-text">{TEXT.stockAmount}</div>
          <div className="mt-0.5 font-mono text-xs text-foreground">{formatNumber(stock.amount_yi)}</div>
        </div>
      </div>

      <div className="mt-2 text-[11px] text-muted-text">
        {TEXT.stockFirstLimit} <span className="font-mono text-secondary-text">{formatLimitTime(stock.first_limit_time)}</span>
      </div>

      <div className="mt-2">
        <div className="flex items-baseline justify-between">
          <span className="text-[10px] text-muted-text">{TEXT.stockSealStrength}</span>
          <span className="font-mono text-[10px] text-secondary-text">
            {strength == null ? '--' : strength.toFixed(1)}
          </span>
        </div>
        <div className="mt-1">
          <StrengthBar pct={strength} />
        </div>
      </div>
    </article>
  );
};

const LevelBlock: React.FC<{
  level: LadderLevel;
  stocks: LadderStock[];
  copiedCode: string;
  onCopy: (code: string) => void;
}> = ({ level, stocks, copiedCode, onCopy }) => {
  const highBoard = level.level >= 5;
  const strength = toStrengthPct(level.avg_seal_strength);
  const industries = (level.industries ?? []).slice(0, 5);

  return (
    <section
      data-testid="ladder-level"
      data-level={level.level}
      className={cn(
        'overflow-hidden rounded-2xl border shadow-soft-card',
        highBoard
          ? 'border-warning/45 bg-gradient-to-br from-warning/12 via-card/80 to-danger/5'
          : 'border-border/70 bg-card/60',
      )}
    >
      <div className="flex items-stretch">
        <div
          className={cn(
            'flex w-16 shrink-0 flex-col items-center justify-center gap-0.5 border-r px-1 py-3 md:w-20',
            highBoard
              ? 'border-warning/30 bg-gradient-to-b from-warning/25 to-danger/10'
              : 'border-border/50 bg-elevated/40',
          )}
        >
          <span
            className={cn(
              'font-mono text-2xl font-semibold leading-none md:text-3xl',
              highBoard ? 'text-warning' : 'text-cyan',
            )}
          >
            {level.level}
          </span>
          <span className={cn('text-[11px] font-medium', highBoard ? 'text-warning/90' : 'text-secondary-text')}>
            {TEXT.levelUnit}
          </span>
        </div>

        <div className="min-w-0 flex-1 px-3 py-3">
          <div className="flex flex-wrap items-center gap-x-3 gap-y-1.5">
            <h3 className="text-sm font-semibold text-foreground">{applyTemplate(TEXT.levelBadge, { level: level.level })}</h3>
            <span className="rounded-full border border-border/60 bg-elevated/60 px-2 py-0.5 text-[11px] text-secondary-text">
              {applyTemplate(TEXT.levelCount, { count: stocks.length })}
            </span>
            <div className="flex min-w-[9rem] items-center gap-1.5">
              <span className="text-[10px] text-muted-text">{TEXT.levelAvgSeal}</span>
              <div className="w-14">
                <StrengthBar pct={strength} />
              </div>
              <span className="font-mono text-[10px] text-secondary-text">
                {strength == null ? '--' : strength.toFixed(1)}
              </span>
            </div>
            {industries.length > 0 ? (
              <div className="flex flex-wrap items-center gap-1">
                {industries.map((tag) => (
                  <span
                    key={`${level.level}-${tag.name}`}
                    className="rounded-full border border-border/50 bg-surface/60 px-2 py-0.5 text-[10px] text-secondary-text"
                  >
                    {tag.name} <span className="font-mono text-muted-text">{tag.count}</span>
                  </span>
                ))}
              </div>
            ) : null}
          </div>

          {stocks.length === 0 ? (
            <p className="mt-2 text-xs text-muted-text">{TEXT.levelNoStock}</p>
          ) : (
            <div className="mt-2.5 grid gap-2 sm:grid-cols-2 xl:grid-cols-3">
              {stocks.map((stock) => (
                <StockCard
                  key={`${level.level}-${stock.code}`}
                  stock={stock}
                  copied={copiedCode === stock.code}
                  onCopy={onCopy}
                />
              ))}
            </div>
          )}
        </div>
      </div>
    </section>
  );
};

/* -------------------------------------------------------------------------- */
/* Page                                                                      */
/* -------------------------------------------------------------------------- */

const LadderPage: React.FC = () => {
  const [data, setData] = useState<LadderResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [distributionRefreshing, setDistributionRefreshing] = useState(false);
  const [showGuide, setShowGuide] = useState(false);
  const [query, setQuery] = useState('');
  const [onlyYiziFilter, setOnlyYiziFilter] = useState(false);
  const [onlyUnbroken, setOnlyUnbroken] = useState(false);
  const [industryFilter, setIndustryFilter] = useState('');
  const [copiedCode, setCopiedCode] = useState('');

  const generation = useRef(0);
  const copyTimer = useRef<ReturnType<typeof setTimeout> | null>(null);

  useEffect(() => {
    document.title = `${TEXT.title} - DSA`;
  }, []);

  useEffect(() => () => {
    if (copyTimer.current) clearTimeout(copyTimer.current);
  }, []);

  const load = useCallback(async () => {
    const current = ++generation.current;
    setLoading(true);
    setError('');
    try {
      const payload = await ladderApi.get();
      if (current !== generation.current) return;
      setData(payload);
    } catch {
      if (current !== generation.current) return;
      setData(null);
      setError(TEXT.loadError);
    } finally {
      if (current === generation.current) setLoading(false);
    }
  }, []);

  useEffect(() => {
    void load();
    return () => {
      generation.current += 1;
    };
  }, [load]);

  const refreshDistribution = useCallback(async () => {
    setDistributionRefreshing(true);
    try {
      const levels = await ladderApi.getLevels();
      setData((prev) => (prev ? { ...prev, ...levels } : prev));
    } catch {
      // A stale distribution is still readable; the full refresh button retries.
    } finally {
      setDistributionRefreshing(false);
    }
  }, []);

  const handleCopy = useCallback((code: string) => {
    if (copyTimer.current) clearTimeout(copyTimer.current);
    setCopiedCode(code);
    copyTimer.current = setTimeout(() => setCopiedCode(''), 1600);
    const clipboard = typeof navigator !== 'undefined' ? navigator.clipboard : undefined;
    if (clipboard?.writeText) {
      void clipboard.writeText(code).catch(() => undefined);
    }
  }, []);

  const levels = useMemo(() => {
    const list = data?.levels ?? [];
    return [...list].sort((left, right) => right.level - left.level);
  }, [data]);

  const industries = useMemo(() => {
    const names = new Set<string>();
    levels.forEach((level) => {
      (level.stocks ?? []).forEach((stock) => {
        if (stock.industry) names.add(stock.industry);
      });
      (level.industries ?? []).forEach((tag) => {
        if (tag.name) names.add(tag.name);
      });
    });
    return Array.from(names).sort((left, right) => left.localeCompare(right, 'zh-Hans-CN'));
  }, [levels]);

  const totalStocks = useMemo(
    () => levels.reduce((sum, level) => sum + (level.stocks?.length ?? 0), 0),
    [levels],
  );

  const filteredLevels = useMemo(() => {
    const needle = query.trim().toLowerCase();
    const matches = (stock: LadderStock) => {
      if (needle && !`${stock.name}${stock.code}`.toLowerCase().includes(needle)) return false;
      if (onlyYiziFilter && !isYizi(stock)) return false;
      if (onlyUnbroken && isBroken(stock)) return false;
      if (industryFilter && (stock.industry ?? '') !== industryFilter) return false;
      return true;
    };

    return levels
      .map((level) => ({ level, stocks: (level.stocks ?? []).filter(matches) }))
      .filter((entry) => entry.stocks.length > 0);
  }, [levels, query, onlyYiziFilter, onlyUnbroken, industryFilter]);

  const hitCount = useMemo(
    () => filteredLevels.reduce((sum, entry) => sum + entry.stocks.length, 0),
    [filteredLevels],
  );

  const hasAnyStock = totalStocks > 0;

  const degradedMessages = useMemo(() => {
    const codes = data?.degraded ?? [];
    const promotionUnavailableForCodes = data?.promotion?.available !== true;
    return codes
      // When the pool is missing the promotion panel already renders this exact
      // message, so avoid a second identical banner right above it.
      .filter((code) => !(code === 'previous_pool_unavailable' && promotionUnavailableForCodes))
      .map((code) => TEXT.degradedMap[code] ?? applyTemplate(TEXT.degradedUnknown, { code }));
  }, [data]);

  const promotion = data?.promotion ?? null;
  const promotionUnavailable = promotion?.available !== true;
  const asOf = data?.as_of ?? '--';
  const maxLevel = data?.max_level ?? 0;

  const resetFilters = () => {
    setQuery('');
    setOnlyYiziFilter(false);
    setOnlyUnbroken(false);
    setIndustryFilter('');
  };

  const filtersActive = Boolean(query || onlyYiziFilter || onlyUnbroken || industryFilter);

  return (
    <AppPage className="space-y-5">
      <PageHeader
        eyebrow={TEXT.eyebrow}
        title={TEXT.title}
        description={TEXT.subtitle}
        actions={
          <div className="flex flex-wrap items-center gap-2">
            <span className="rounded-lg border border-border/60 bg-card/60 px-2 py-1 text-xs text-secondary-text">
              {TEXT.asOf} {asOf}
            </span>
            <Button size="sm" variant="secondary" isLoading={loading} onClick={() => void load()}>
              {!loading ? <RefreshCw className="h-4 w-4" /> : null}
              {TEXT.refresh}
            </Button>
            <Button
              size="sm"
              variant="ghost"
              aria-expanded={showGuide}
              onClick={() => setShowGuide((prev) => !prev)}
            >
              <Info className="h-4 w-4" />
              {TEXT.guideToggle}
              <ChevronDown className={cn('h-3.5 w-3.5 transition-transform', showGuide ? 'rotate-180' : '')} />
            </Button>
          </div>
        }
      />

      {showGuide ? <GuidePanel /> : null}

      {error ? (
        <InlineAlert
          variant="danger"
          title={error}
          message={TEXT.loadErrorHint}
          action={
            <Button size="sm" variant="secondary" onClick={() => void load()}>
              {TEXT.refresh}
            </Button>
          }
        />
      ) : null}

      {degradedMessages.length > 0 ? (
        <div className="space-y-1.5" data-testid="ladder-degraded">
          {degradedMessages.map((message) => (
            <InlineAlert key={message} variant="warning" title={TEXT.degradedTitle} message={message} />
          ))}
        </div>
      ) : null}

      {loading && !data ? (
        <div className="space-y-3" data-testid="ladder-skeleton">
          <p className="text-xs text-muted-text">{TEXT.skeletonHint}</p>
          <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
            {[0, 1, 2, 3].map((index) => (
              <div key={index} className="h-24 animate-pulse rounded-2xl border border-border/60 bg-card/60" />
            ))}
          </div>
          <div className="h-40 animate-pulse rounded-2xl border border-border/60 bg-card/60" />
          <div className="h-28 animate-pulse rounded-2xl border border-border/60 bg-card/60" />
          {[0, 1].map((index) => (
            <div key={index} className="h-48 animate-pulse rounded-2xl border border-border/60 bg-card/60" />
          ))}
        </div>
      ) : null}

      {data ? (
        <>
          <section className="space-y-3" data-testid="ladder-overview">
            <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
              <StatTile
                label={TEXT.statTotal}
                value={formatInteger(data.total)}
                unit={TEXT.statTotalUnit}
                icon={<TrendingUp className="h-3.5 w-3.5" />}
              />
              <StatTile
                label={TEXT.statMax}
                value={maxLevel > 0 ? `${maxLevel}` : '--'}
                unit={TEXT.statMaxUnit}
                tone={maxLevel >= 5 ? 'text-danger' : 'text-foreground'}
                icon={<Flame className="h-3.5 w-3.5" />}
              />
              <StatTile
                label={TEXT.statBroken}
                value={formatInteger(data.broken_count)}
                unit={TEXT.statBrokenUnit}
                tone="text-warning"
                icon={<ShieldAlert className="h-3.5 w-3.5" />}
              />
              <StatTile
                label={TEXT.statYizi}
                value={formatInteger(data.yizi_count)}
                unit={TEXT.statYiziUnit}
                tone="text-cyan"
                icon={<ArrowUpRight className="h-3.5 w-3.5" />}
              />
            </div>
            <DistributionChart
              distribution={data.distribution ?? {}}
              onRefresh={() => void refreshDistribution()}
              refreshing={distributionRefreshing}
            />
          </section>

          <section className="space-y-3">
            <div>
              <h2 className="text-base font-semibold text-foreground">{TEXT.promotionTitle}</h2>
              <p className="text-xs text-secondary-text">{TEXT.promotionSubtitle}</p>
            </div>
            <PromotionPanel promotion={promotion} unavailable={promotionUnavailable} />
          </section>

          <section className="space-y-3" data-testid="ladder-body">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div>
                <h2 className="text-base font-semibold text-foreground">{TEXT.title}</h2>
                <p className="text-xs text-secondary-text">
                  {applyTemplate(TEXT.hitSummary, { hit: hitCount, total: totalStocks })}
                </p>
              </div>
              {filtersActive ? (
                <button
                  type="button"
                  onClick={resetFilters}
                  className="rounded-lg border border-border bg-card px-2 py-1 text-xs text-muted-text transition-colors hover:text-foreground"
                >
                  {TEXT.filterReset}
                </button>
              ) : null}
            </div>

            <div className="flex flex-wrap items-center gap-2 rounded-2xl border border-border/70 bg-card/60 p-3">
              <label className="relative min-w-[12rem] flex-1">
                <Search className="pointer-events-none absolute left-2 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-muted-text" />
                <input
                  type="search"
                  value={query}
                  onChange={(event) => setQuery(event.target.value)}
                  placeholder={TEXT.filterSearch}
                  aria-label={TEXT.filterSearch}
                  className="w-full rounded-lg border border-border bg-card py-1.5 pl-7 pr-2 text-xs text-foreground outline-none placeholder:text-muted-text focus:border-cyan/50"
                />
              </label>

              <button
                type="button"
                aria-pressed={onlyYiziFilter}
                onClick={() => setOnlyYiziFilter((prev) => !prev)}
                className={cn(
                  'rounded-lg border px-2 py-1 text-xs transition-colors',
                  onlyYiziFilter
                    ? 'border-cyan/50 bg-cyan/10 text-cyan'
                    : 'border-border bg-card text-secondary-text hover:text-foreground',
                )}
              >
                {TEXT.filterYizi}
              </button>

              <button
                type="button"
                aria-pressed={onlyUnbroken}
                onClick={() => setOnlyUnbroken((prev) => !prev)}
                className={cn(
                  'rounded-lg border px-2 py-1 text-xs transition-colors',
                  onlyUnbroken
                    ? 'border-cyan/50 bg-cyan/10 text-cyan'
                    : 'border-border bg-card text-secondary-text hover:text-foreground',
                )}
              >
                {TEXT.filterUnbroken}
              </button>

              <label className="flex items-center gap-1.5 text-[11px] text-muted-text">
                {TEXT.filterIndustry}
                <select
                  value={industryFilter}
                  onChange={(event) => setIndustryFilter(event.target.value)}
                  aria-label={TEXT.filterIndustry}
                  className="rounded-lg border border-border bg-card px-2 py-1 text-xs text-foreground outline-none"
                >
                  <option value="">{TEXT.filterAllIndustry}</option>
                  {industries.map((name) => (
                    <option key={name} value={name}>
                      {name}
                    </option>
                  ))}
                </select>
              </label>
            </div>

            {!hasAnyStock ? (
              <div data-testid="ladder-empty">
                <EmptyState
                  icon={<TrendingUp className="h-6 w-6" />}
                  title={TEXT.emptyTitle}
                  description={TEXT.emptyDescription}
                  action={
                    <Button size="sm" variant="secondary" onClick={() => void load()}>
                      {TEXT.refresh}
                    </Button>
                  }
                />
              </div>
            ) : filteredLevels.length === 0 ? (
              <div data-testid="ladder-filter-empty">
                <EmptyState
                  icon={<AlertTriangle className="h-6 w-6" />}
                  title={TEXT.filterEmpty}
                  action={
                    <Button size="sm" variant="secondary" onClick={resetFilters}>
                      {TEXT.filterReset}
                    </Button>
                  }
                />
              </div>
            ) : (
              <div className="space-y-3">
                {filteredLevels.map((entry) => (
                  <LevelBlock
                    key={entry.level.level}
                    level={entry.level}
                    stocks={entry.stocks}
                    copiedCode={copiedCode}
                    onCopy={handleCopy}
                  />
                ))}
              </div>
            )}
          </section>
        </>
      ) : null}
    </AppPage>
  );
};

export default LadderPage;
