import type React from 'react';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  Activity,
  AlertTriangle,
  ChevronDown,
  Flame,
  Info,
  LifeBuoy,
  RefreshCw,
  Repeat2,
  Rocket,
  Snowflake,
  Target,
  TrendingDown,
  TrendingUp,
} from 'lucide-react';
import { Link } from 'react-router-dom';
import { isBreakRun, strategyApi } from '../api/strategy';
import type {
  BreakPick,
  BreakRunResponse,
  StrategyBoardRow,
  StrategyMeta,
  StrategyOverview,
  StrategyPick,
  StrategyRunResponse,
} from '../api/strategy';
import { AppPage, Badge, Button, EmptyState, InlineAlert, PageHeader, Tooltip } from '../components/common';
import { useUiLanguage } from '../contexts/UiLanguageContext';
import { cn } from '../utils/cn';

const BOARD_TYPE = 'industry' as const;
const PICK_LIMIT = 6;

/* -------------------------------------------------------------------------- */
/* Copy                                                                        */
/* -------------------------------------------------------------------------- */

const PAGE_TEXT = {
  zh: {
    eyebrow: 'Strategy Center',
    title: '策略中心',
    subtitle: '按板块强弱和资金活跃度，帮你挑出今天值得看的股票',
    asOf: '交易日',
    refresh: '刷新',
    guideToggle: '数据说明',
    guideTitle: '看板怎么读（一句话版）',
    guideIntro: '先看结论，再看依据。下面每个词都是判断「现在能不能买、该怎么买」的关键。',
    guideTermPhase: '板块阶段',
    guidePhase:
      '一个板块现在走到哪一步：主升（持续走强）、启动（刚放量上攻）、退潮（热度回落）、冰点（没人关注）、震荡（没方向）。阶段决定你是该追、该等还是该躲。',
    guideTermBreadth: '涨跌家数占比',
    guideBreadth:
      '板块里上涨股票数 ÷ 全部股票数。占比高说明是普涨、资金真在买，不是一两只权重股拉指数；占比低但指数涨，往往是最危险的假强势。',
    guideTermInflow: '主力净流入',
    guideTermInflowText:
      '大资金当天净买入的金额（单位：亿元）。正数代表大单在买、负数代表在卖，比单纯看涨跌幅更能说明「钱有没有真进来」。',
    guideTermChase: '追高溢价',
    guideTermChaseText:
      '现在按市价买入，比「合理买点」贵了多少。数值越大，你买贵越多，后面回本的难度越大；超过 3% 就属于明显追高。',
    guideTermScore: '综合评分',
    guideTermScoreText:
      '把板块阶段、资金流入、个股活跃度、追高风险等因素加权后的总分（0-100）。分越高说明当下「板块热 + 个股活 + 不追高」三项同时满足得越好。',
    guideTermActivity: '换手率 / 量比',
    guideTermActivityText:
      '换手率是当天成交占流通盘的比例，量比是当前成交量相对近几日平均的倍数。两者一起看，能区分「真有人交易」和「没量的死水」。',
    guideRiskHint: '评分高不等于一定赚钱，市场随时会变，请结合自己的仓位和止损纪律。',
    marketTitle: '市场温度',
    marketSubtitle: '今天全市场板块处在哪个阶段',
    phaseRising: '主升',
    phaseIgniting: '启动',
    phaseEbbing: '退潮',
    phaseFreezing: '冰点',
    phaseNeutral: '震荡',
    phaseRisingSome: '{count} 个板块正在主升，赚钱效应偏强',
    phaseRisingNone: '暂无板块处于主升，市场缺少主线',
    phaseIgnitingSome: '{count} 个板块刚启动，可以留意低位机会',
    phaseIgnitingNone: '暂无板块启动，资金还在观望',
    phaseEbbingSome: '{count} 个板块在退潮，追进去容易接盘',
    phaseEbbingNone: '暂无板块明显退潮',
    phaseFreezingSome: '{count} 个板块处于冰点，暂时不用看',
    phaseFreezingNone: '没有板块处于冰点，市场整体不算冷',
    phaseNeutralSome: '{count} 个板块横盘震荡，方向不明',
    phaseNeutralNone: '没有板块处于震荡状态',
    phaseCount: '{count} 个',
    phaseShare: '占比 {pct}',
    inflowBoards: '资金流入前 5 板块',
    breadthBoards: '上涨家数占比前 5 板块',
    boardsEmpty: '暂无板块数据',
    boardName: '板块',
    changePct: '涨跌幅',
    inflowYi: '主力净流入(亿)',
    breadthShort: '上涨占比',
    marketError: '市场温度加载失败',
    marketErrorHint: '板块阶段统计暂时取不到，可以先看下面的策略结果，或点刷新重试。',
    catalogErrorHint: '策略列表暂时取不到，点刷新重试；这不影响已有行情数据。',
    runErrorHint: '个股筛选暂时失败，通常是行情或板块历史数据没取到，点刷新重试。',
    strategiesTitle: '选一个打法',
    strategiesSubtitle: '四种策略对应四种市场环境，先看当前命中数再挑',
    picksCount: '今日命中 {count} 只',
    picksCountZero: '今日暂无命中',
    familyBoard: '板块策略',
    familyBoardHint: '以板块强弱与资金活跃度为锚',
    familyBreak: '断板一进二',
    familyBreakHint: '空间龙断板后抓首板（D0/D1），流通市值 60 亿以下',
    boardGate: '板块条件',
    stockGate: '个股条件',
    catalogError: '策略列表加载失败',
    resultsTitle: '今日候选',
    resultsCount: '{count} 只',
    sortLabel: '排序方式',
    sortScore: '综合分优先',
    sortChange: '当日涨幅优先',
    sortChg5d: '5 日涨幅优先',
    sortInflow: '主力净流入优先',
    filterDip: '只看低吸',
    filterBreakout: '只看突破',
    filterReset: '清除筛选',
    filteredEmpty: '当前筛选条件下没有股票，试试清除筛选。',
    runError: '策略计算结果加载失败',
    runLoading: '正在按板块行情筛选个股…',
    skeletonHint: '正在扫描板块与个股，首次加载可能需要几十秒',
    emptyTitle: '当前策略下没有符合条件的股票',
    emptyDescription: '说明市场暂时不适合这种打法。等板块阶段和资金面变化后再来看，不用勉强买。',
    rank: '第 {rank} 名',
    code: '代码',
    price: '现价',
    changeToday: '涨跌幅',
    turnover: '换手率',
    volumeRatio: '量比',
    amountYi: '成交额(亿)',
    mainInflowPct: '主力净流入占比',
    howToTrade: '适合怎么做',
    chaseRisk: '追高风险',
    premium: '预估追高溢价',
    premiumWarn: '追高后回本难度大',
    boardState: '板块状态',
    boardChg5d: '5 日涨幅',
    boardBreadth: '涨跌家数占比',
    boardInflow: '主力净流入',
    boardPhase: '阶段',
    explainTitle: '一句话结论',
    reasonsTitle: '判断依据',
    reasonsEmpty: '暂无额外说明',
    trendTitle: '走势与均线',
    trendChg5d: '5 日涨幅',
    trendChg10d: '10 日涨幅',
    trendMa5: 'MA5',
    trendMa20: 'MA20',
    trendVsMa20: '价格相对 MA20',
    trendRange: '20 日区间位置',
    trendRiseDays: '近 5 日上涨天数',
    activityTitle: '个股资金活跃度',
    activityScore: '活跃度评分',
    collapse: '收起判断依据',
    expand: '展开判断依据',
    rejectedTitle: '今天被剔除的 {count} 只股票（为什么不选）',
    rejectedEmpty: '没有被剔除的样本',
    rejectedGroupChase: '因为追高风险被剔除',
    rejectedGroupAvoid: '因为走势风险被剔除',
    rejectedGroupOther: '其他原因被剔除',
    rejectedGroupBelowScore: '评分未达门槛',
    rejectedGroupHardGate: '未晋级二板',
    rejectedGroupCapExcluded: '超市值剔除',
    rejectedMore: '等 {count} 只',
    degradedTitle: '数据提示',
    degradedUnknown: '部分数据暂不可用：{code}',
    degradedMap: {
      board_history_unavailable: '板块多周期历史暂不可用，已降为只看当日行情',
      stock_budget_trimmed: '候选股过多已自动缩短到前 400 只',
      quote_unavailable: '个股行情缺失，相关字段显示 --；断板策略改用成交额估算流通市值',
      fund_flow_unavailable: '资金流数据暂不可用，主力净流入相关判断已放宽',
      board_quotes_unavailable: '板块行情暂不可用，本次只按个股数据筛选',
      board_quote_partial: '部分板块行情获取失败，本次只在成功取到行情的板块中筛选',
      boards_truncated: '符合条件的板块过多，只扫描了优先级最高的若干个',
      board_unmapped: '部分东财板块未匹配到申万行业，已跳过',
      constituents_unavailable: '部分板块的成分股暂不可用，已跳过',
      no_break_signal: '最近没有空间龙断板（≥6板龙头未晋级），断板1进2 无从谈起',
      promotion_unknown: '次日晋级情况待竞价确认（竞价日 {auction_day}）',
      promotion_data_unavailable: '竞价日涨停池缺失，晋级判定降级为待确认',
      concept_unavailable: '概念归属暂不可用，概念热度已退化为默认值',
    } as Record<string, string>,
    strategyFallbackName: '策略',
    score: '评分',
    statsScanned: '扫描 {boards} 个板块 / {stocks} 只个股，命中 {matched} 个板块',
    /* ---- break_1to2 copy ---- */
    breakStatsScanned: '首板池 {firstBoards} 只，候选 {total} 只，入选 {passed} 只',
    breakContextDragon: '空间龙断板',
    breakContextDragonTheme: '龙头题材',
    breakContextNoDragon: '暂无空间龙断板记录',
    breakContextSample: '样本日 {asOf} → 竞价日 {auctionDay}',
    breakContextPromotion: '昨日首板晋级率 {pct}',
    breakContextPromotionUnknown: '晋级率待确认',
    breakContextCap: '市值上限 {cap} 亿',
    breakContextCounts: '入选 {passed} / 候选 {total}',
    breakFunnelTitle: '筛选漏斗',
    breakFunnelPool: '涨停池',
    breakFunnelFirstBoard: '首板 {count}',
    breakFunnelUniverse: '排除 ST/北交/20cm -{count}',
    breakFunnelYizi: '排除一字板 -{count}',
    breakFunnelOverCap: '超市值 -{count}',
    breakFunnelCapUnknown: '市值缺失 -{count}',
    breakFunnelNonFirst: '非首板 -{count}',
    breakFunnelCandidate: '候选 {count}',
    breakFunnelPassed: '入选 {count}',
    breakSortScore: '综合分优先',
    breakSortStrength: '首板强度优先',
    breakSortChange: '当日涨幅优先',
    breakSortCapAsc: '流通市值升序',
    breakFilterSolo: '只看独苗',
    breakFilterThemeFirst: '只看题材第一',
    breakFloatCap: '流通市值(亿)',
    breakSealAmount: '封板资金(亿)',
    breakCount: '炸板次数',
    breakFirstLimit: '首封时间',
    breakLimitType: '板型',
    breakBoards: '连板数',
    breakStrengthTitle: '首板强度',
    breakStrengthSpeed: '速度',
    breakStrengthHeat: '热度',
    breakStrengthPosition: '卡位',
    breakStrengthQuality: '品相',
    breakStrengthEmpty: '首板强度暂不可用',
    breakPositionTitle: '身位',
    breakThemeRank: '题材身位',
    breakConceptRank: '概念身位',
    breakThemeFirst: '题材第一',
    breakRankValue: '第 {rank} 位',
    breakMatchedConcept: '匹配概念',
    breakRawScore: '原始分 {score}',
    breakFactorTitle: '命中因子',
    breakFactorEmpty: '暂无因子明细',
    breakTierTitle: '档位命中',
    breakRawReasonsTitle: '判断依据',
    breakEmptyTitle: '今天没有空间龙断板事件',
    breakEmptyDescription:
      '断板1进2 需要先有一只 ≥6 板的龙头断板作为前提。今天没有触发，属于正常情况，不用勉强找票。',
    breakHintTitle: '补充说明',
    breakLoading: '正在回溯空间龙断板与首板池…',
    linkBoard: '查看板块',
  },
  en: {
    eyebrow: 'Strategy Center',
    title: 'Strategy Center',
    subtitle: 'Pick today’s watchlist from board strength and capital activity',
    asOf: 'Trading day',
    refresh: 'Refresh',
    guideToggle: 'How to read',
    guideTitle: 'How to read this board',
    guideIntro: 'Read the conclusion first, then the evidence. Each term below is a lever for “can I buy, and how”.',
    guideTermPhase: 'Board phase',
    guidePhase:
      'Where a sector stands right now: rising (trend intact), igniting (fresh breakout), ebbing (heat fading), freezing (ignored), neutral (no direction). It decides whether to chase, wait, or stay away.',
    guideTermBreadth: 'Breadth',
    guideBreadth:
      'Rising stocks ÷ all stocks in the board. High breadth means money is really buying across the board, not one heavyweight pulling the index.',
    guideTermInflow: 'Net main inflow',
    guideTermInflowText:
      'Net large-order buying for the day (100M CNY). Positive means big money is buying, which is stronger evidence than price change alone.',
    guideTermChase: 'Chase premium',
    guideTermChaseText:
      'How much more expensive the current price is versus a reasonable entry. Bigger means you are buying later, so recovering a loss takes longer; above 3% counts as real chasing.',
    guideTermScore: 'Composite score',
    guideTermScoreText:
      'Weighted total (0-100) of board phase, capital flow, stock activity, and chase risk. Higher means the three conditions hold at once.',
    guideTermActivity: 'Turnover / volume ratio',
    guideTermActivityText:
      'Turnover is today’s traded share of the float; volume ratio compares today’s volume with the recent average. Together they separate real participation from dead water.',
    guideRiskHint: 'A high score is not a guarantee. Markets change fast, so size positions and keep stops.',
    marketTitle: 'Market temperature',
    marketSubtitle: 'Board phase distribution across the whole market',
    phaseRising: 'Rising',
    phaseIgniting: 'Igniting',
    phaseEbbing: 'Ebbing',
    phaseFreezing: 'Freezing',
    phaseNeutral: 'Neutral',
    phaseRisingSome: '{count} boards are rising, money-making effect is strong',
    phaseRisingNone: 'No board is rising; the market lacks a main theme',
    phaseIgnitingSome: '{count} boards just ignited, watch for early entries',
    phaseIgnitingNone: 'No board has ignited; capital is still waiting',
    phaseEbbingSome: '{count} boards are ebbing, chasing here is dangerous',
    phaseEbbingNone: 'No board is clearly ebbing',
    phaseFreezingSome: '{count} boards are frozen, skip them for now',
    phaseFreezingNone: 'No board is frozen; the market is not that cold',
    phaseNeutralSome: '{count} boards are ranging with no direction',
    phaseNeutralNone: 'No board is ranging',
    phaseCount: '{count}',
    phaseShare: '{pct} of boards',
    inflowBoards: 'Top 5 boards by main inflow',
    breadthBoards: 'Top 5 boards by breadth',
    boardsEmpty: 'No board data yet',
    boardName: 'Board',
    changePct: 'Change',
    inflowYi: 'Net inflow (100M)',
    breadthShort: 'Breadth',
    marketError: 'Failed to load market temperature',
    marketErrorHint: 'Board phase statistics are unavailable right now. Check the picks below or refresh.',
    catalogErrorHint: 'The strategy list is unavailable right now. Refresh to retry; quotes are unaffected.',
    runErrorHint: 'Screening failed, usually because quotes or board history were unavailable. Refresh to retry.',
    strategiesTitle: 'Pick a playbook',
    strategiesSubtitle: 'Four playbooks for four market regimes',
    picksCount: '{count} picks today',
    picksCountZero: 'No picks today',
    familyBoard: 'Sector strategies',
    familyBoardHint: 'Anchored on sector strength and capital activity',
    familyBreak: 'Break 1-to-2',
    familyBreakHint: 'Split by float cap, hunting first boards that promote',
    boardGate: 'Board filter',
    stockGate: 'Stock filter',
    catalogError: 'Failed to load strategy list',
    resultsTitle: 'Today’s candidates',
    resultsCount: '{count} stocks',
    sortLabel: 'Sort by',
    sortScore: 'Composite score',
    sortChange: 'Daily change',
    sortChg5d: '5-day change',
    sortInflow: 'Main net inflow',
    filterDip: 'Dip only',
    filterBreakout: 'Breakout only',
    filterReset: 'Clear filters',
    filteredEmpty: 'No stock matches the current filters. Try clearing them.',
    runError: 'Failed to compute the strategy result',
    runLoading: 'Filtering stocks by board data…',
    skeletonHint: 'Scanning boards and stocks. The first run may take a while',
    emptyTitle: 'No stock qualifies for this strategy',
    emptyDescription: 'The market is not suited to this playbook right now. Wait for the board phase and capital flow to change.',
    rank: 'Rank {rank}',
    code: 'Code',
    price: 'Price',
    changeToday: 'Change',
    turnover: 'Turnover',
    volumeRatio: 'Vol ratio',
    amountYi: 'Amount (100M)',
    mainInflowPct: 'Main inflow %',
    howToTrade: 'How to trade',
    chaseRisk: 'Chase risk',
    premium: 'Est. chase premium',
    premiumWarn: 'Hard to recover after chasing',
    boardState: 'Board state',
    boardChg5d: '5-day change',
    boardBreadth: 'Breadth',
    boardInflow: 'Main inflow',
    boardPhase: 'Phase',
    explainTitle: 'Bottom line',
    reasonsTitle: 'Reasons',
    reasonsEmpty: 'No extra notes',
    trendTitle: 'Trend and averages',
    trendChg5d: '5-day change',
    trendChg10d: '10-day change',
    trendMa5: 'MA5',
    trendMa20: 'MA20',
    trendVsMa20: 'Price vs MA20',
    trendRange: 'Position in 20-day range',
    trendRiseDays: 'Up days in last 5',
    activityTitle: 'Stock capital activity',
    activityScore: 'Activity score',
    collapse: 'Hide reasons',
    expand: 'Show reasons',
    rejectedTitle: '{count} stocks filtered out today (and why)',
    rejectedEmpty: 'No rejected samples',
    rejectedGroupChase: 'Rejected for chase risk',
    rejectedGroupAvoid: 'Rejected for trend risk',
    rejectedGroupOther: 'Rejected for other reasons',
    rejectedGroupBelowScore: 'Below the minimum score',
    rejectedGroupHardGate: 'Did not promote to a 2nd board',
    rejectedGroupCapExcluded: 'Above the float-cap ceiling',
    rejectedMore: '+{count} more',
    degradedTitle: 'Data notice',
    degradedUnknown: 'Some data is unavailable: {code}',
    degradedMap: {
      board_history_unavailable: 'Board multi-period history is unavailable; using today only',
      stock_budget_trimmed: 'Too many candidates; trimmed to the first 400 stocks',
      quote_unavailable: 'Stock quotes are missing; related fields show --, and the break strategy falls back to turnover',
      fund_flow_unavailable: 'Fund flow unavailable; inflow conditions relaxed',
      board_quotes_unavailable: 'Board quotes unavailable; screened on stock data only',
      board_quote_partial: 'Some boards failed to load; screened only the ones that returned',
      boards_truncated: 'Too many matching boards; only the highest-priority ones were scanned',
      board_unmapped: 'Some boards could not be mapped to a Shenwan industry and were skipped',
      constituents_unavailable: 'Constituents unavailable for some boards; skipped',
      no_break_signal: 'No space leader broke its streak (a 6+ board leader failing to promote), so break 1-to-2 has nothing to hunt',
      promotion_unknown: 'Next-day promotion awaits the auction close (auction day {auction_day})',
      promotion_data_unavailable: 'The auction-day limit-up pool is missing; promotion is reported as pending',
      concept_unavailable: 'Concept membership is unavailable; concept heat falls back to defaults',
    } as Record<string, string>,
    strategyFallbackName: 'Strategy',
    score: 'Score',
    statsScanned: 'Scanned {boards} boards / {stocks} stocks, matched {matched}',
    /* ---- break_1to2 copy ---- */
    breakStatsScanned: '{firstBoards} first boards, {total} candidates, {passed} picks',
    breakContextDragon: 'Space leader broke',
    breakContextDragonTheme: 'Leader theme',
    breakContextNoDragon: 'No space leader break recorded',
    breakContextSample: 'Sample day {asOf} → auction day {auctionDay}',
    breakContextPromotion: 'Yesterday’s 1-to-2 promotion {pct}',
    breakContextPromotionUnknown: 'Promotion pending',
    breakContextCap: 'Float cap ceiling {cap} (100M)',
    breakContextCounts: '{passed} picks / {total} candidates',
    breakFunnelTitle: 'Funnel',
    breakFunnelPool: 'Limit-up pool',
    breakFunnelFirstBoard: 'first boards {count}',
    breakFunnelUniverse: 'ST/BSE/20cm -{count}',
    breakFunnelYizi: 'one-word boards -{count}',
    breakFunnelOverCap: 'over cap -{count}',
    breakFunnelCapUnknown: 'cap unknown -{count}',
    breakFunnelNonFirst: 'non-first boards -{count}',
    breakFunnelCandidate: 'candidates {count}',
    breakFunnelPassed: 'picks {count}',
    breakSortScore: 'Composite score',
    breakSortStrength: 'First-board strength',
    breakSortChange: 'Daily change',
    breakSortCapAsc: 'Float cap (ascending)',
    breakFilterSolo: 'Solo only',
    breakFilterThemeFirst: 'Theme leader only',
    breakFloatCap: 'Float cap (100M)',
    breakSealAmount: 'Seal size (100M)',
    breakCount: 'Board breaks',
    breakFirstLimit: 'First seal',
    breakLimitType: 'Board type',
    breakBoards: 'Streak',
    breakStrengthTitle: 'First-board strength',
    breakStrengthSpeed: 'Speed',
    breakStrengthHeat: 'Heat',
    breakStrengthPosition: 'Position',
    breakStrengthQuality: 'Quality',
    breakStrengthEmpty: 'First-board strength is unavailable',
    breakPositionTitle: 'Standing',
    breakThemeRank: 'Theme standing',
    breakConceptRank: 'Concept standing',
    breakThemeFirst: 'Theme leader',
    breakRankValue: 'No. {rank}',
    breakMatchedConcept: 'Matched concept',
    breakRawScore: 'raw {score}',
    breakFactorTitle: 'Matched factors',
    breakFactorEmpty: 'No factor breakdown',
    breakTierTitle: 'Tier hits',
    breakRawReasonsTitle: 'Evidence',
    breakEmptyTitle: 'No space leader broke today',
    breakEmptyDescription:
      'Break 1-to-2 needs a 6+ board leader to fail promotion first. Nothing triggered today, which is normal — no need to force a trade.',
    breakHintTitle: 'Note',
    breakLoading: 'Rebuilding the space-leader break and first-board pool…',
    linkBoard: 'View board',
  },
};

type PageCopy = (typeof PAGE_TEXT)['zh'];

/* -------------------------------------------------------------------------- */
/* Formatting helpers                                                          */
/* -------------------------------------------------------------------------- */

function formatPct(value: number | null | undefined, digits = 2): string {
  if (value == null || Number.isNaN(value)) return '--';
  return `${value > 0 ? '+' : ''}${value.toFixed(digits)}%`;
}

function formatNumber(value: number | null | undefined, digits = 2): string {
  if (value == null || Number.isNaN(value)) return '--';
  return value.toFixed(digits);
}

function formatYi(value: number | null | undefined): string {
  if (value == null || Number.isNaN(value)) return '--';
  return `${value > 0 ? '+' : ''}${value.toFixed(2)}`;
}

function formatInteger(value: number | null | undefined): string {
  if (value == null || Number.isNaN(value)) return '--';
  return String(Math.round(value));
}

/** `092500` (HHMMSS, as shipped by the limit-up pool) → `09:25:00`. */
function formatLimitTime(value: string | null | undefined): string {
  const raw = (value ?? '').trim();
  if (!raw) return '--';
  if (raw.includes(':')) return raw;
  const digits = raw.replace(/\D/g, '');
  if (digits.length !== 6) return raw;
  return `${digits.slice(0, 2)}:${digits.slice(2, 4)}:${digits.slice(4, 6)}`;
}

/** `20261204` / `2026-12-04` → `2026-12-04`. */
function formatTradeDay(value: string | null | undefined): string {
  const raw = (value ?? '').trim();
  if (!raw) return '--';
  const digits = raw.replace(/\D/g, '');
  if (digits.length !== 8) return raw;
  return `${digits.slice(0, 4)}-${digits.slice(4, 6)}-${digits.slice(6, 8)}`;
}

/** A-share convention: red for up, green for down. */
function pctClass(value: number | null | undefined): string {
  if (value == null || Number.isNaN(value)) return 'text-muted-text';
  if (value > 0) return 'text-danger';
  if (value < 0) return 'text-success';
  return 'text-secondary-text';
}

/**
 * Breadth arrives as either 0..1 or 0..100 depending on the upstream feed.
 * Normalize to a 0..100 percentage and clamp so a progress bar can never
 * overflow its track.
 */
function toBreadthPct(value: number | null | undefined): number | null {
  if (value == null || Number.isNaN(value)) return null;
  const pct = Math.abs(value) <= 1 ? value * 100 : value;
  return Math.max(0, Math.min(100, pct));
}

function clampScore(value: number | null | undefined): number {
  if (value == null || Number.isNaN(value)) return 0;
  return Math.max(0, Math.min(100, value));
}

function applyTemplate(template: string, params: Record<string, string | number>): string {
  return template.replace(/\{(\w+)\}/g, (match, key: string) =>
    key in params ? String(params[key]) : match,
  );
}

/* -------------------------------------------------------------------------- */
/* Small presentational pieces                                                 */
/* -------------------------------------------------------------------------- */

const ScoreRing: React.FC<{ score: number; label: string }> = ({ score, label }) => {
  const clamped = clampScore(score);
  const radius = 22;
  const circumference = 2 * Math.PI * radius;
  const offset = circumference * (1 - clamped / 100);
  return (
    <div className="relative h-14 w-14 shrink-0" aria-label={`${label} ${Math.round(clamped)}`}>
      <svg viewBox="0 0 56 56" className="h-14 w-14 -rotate-90">
        <circle cx="28" cy="28" r={radius} fill="none" stroke="hsl(var(--border))" strokeWidth="5" />
        <circle
          cx="28"
          cy="28"
          r={radius}
          fill="none"
          stroke="hsl(var(--primary))"
          strokeWidth="5"
          strokeLinecap="round"
          strokeDasharray={circumference}
          strokeDashoffset={offset}
        />
      </svg>
      <div className="absolute inset-0 flex flex-col items-center justify-center">
        <span className="text-sm font-semibold leading-none text-foreground">{Math.round(clamped)}</span>
        <span className="mt-0.5 text-[9px] leading-none text-muted-text">{label}</span>
      </div>
    </div>
  );
};

const ProgressBar: React.FC<{ pct: number | null; tone?: 'primary' | 'warning' }> = ({
  pct,
  tone = 'primary',
}) => (
  <div className="h-1.5 w-full overflow-hidden rounded-full bg-elevated/80">
    <div
      className={cn('h-full rounded-full transition-all', tone === 'primary' ? 'bg-cyan' : 'bg-warning')}
      style={{ width: `${pct ?? 0}%` }}
    />
  </div>
);

function phaseVariant(phase: string): 'success' | 'info' | 'warning' | 'default' {
  if (phase === 'rising') return 'success';
  if (phase === 'igniting') return 'info';
  if (phase === 'ebbing') return 'warning';
  return 'default';
}

function entryVariant(entry: string): 'success' | 'info' | 'warning' | 'danger' | 'default' {
  if (entry === 'dip') return 'success';
  if (entry === 'breakout') return 'info';
  if (entry === 'chase') return 'warning';
  if (entry === 'avoid') return 'danger';
  return 'default';
}

function riskVariant(risk: string): 'success' | 'warning' | 'danger' | 'default' {
  if (risk === 'low') return 'success';
  if (risk === 'medium') return 'warning';
  if (risk === 'high') return 'danger';
  return 'default';
}

const PHASE_META = [
  { key: 'rising', label: 'phaseRising', hint: 'phaseRisingSome', zero: 'phaseRisingNone', icon: TrendingUp },
  { key: 'igniting', label: 'phaseIgniting', hint: 'phaseIgnitingSome', zero: 'phaseIgnitingNone', icon: Flame },
  { key: 'ebbing', label: 'phaseEbbing', hint: 'phaseEbbingSome', zero: 'phaseEbbingNone', icon: TrendingDown },
  { key: 'freezing', label: 'phaseFreezing', hint: 'phaseFreezingSome', zero: 'phaseFreezingNone', icon: Snowflake },
  { key: 'neutral', label: 'phaseNeutral', hint: 'phaseNeutralSome', zero: 'phaseNeutralNone', icon: Activity },
] as const;

const STRATEGY_ICONS: Record<string, React.ComponentType<{ className?: string }>> = {
  hot_board_momentum: Flame,
  ignition_dip: Rocket,
  ebb_rebound: LifeBuoy,
  capital_rotation: Repeat2,
};

function resolveStrategyIcon(meta: StrategyMeta): React.ComponentType<{ className?: string }> {
  const fromId = STRATEGY_ICONS[meta.id];
  if (fromId) return fromId;
  const hint = (meta.icon || '').toLowerCase();
  if (hint.includes('rocket')) return Rocket;
  if (hint.includes('life') || hint.includes('rescue')) return LifeBuoy;
  if (hint.includes('repeat') || hint.includes('rotat')) return Repeat2;
  if (hint.includes('fire') || hint.includes('flame')) return Flame;
  return Target;
}

const GuidePanel: React.FC<{ text: PageCopy }> = ({ text }) => (
  <div className="rounded-2xl border border-border/70 bg-card/70 p-4">
    <p className="text-sm font-semibold text-foreground">{text.guideTitle}</p>
    <p className="mt-1 text-xs text-secondary-text">{text.guideIntro}</p>
    <dl className="mt-3 grid gap-3 md:grid-cols-2">
      {[
        [text.guideTermPhase, text.guidePhase],
        [text.guideTermBreadth, text.guideBreadth],
        [text.guideTermInflow, text.guideTermInflowText],
        [text.guideTermChase, text.guideTermChaseText],
        [text.guideTermScore, text.guideTermScoreText],
        [text.guideTermActivity, text.guideTermActivityText],
      ].map(([term, body]) => (
        <div key={term} className="rounded-xl border border-border/60 bg-surface/50 px-3 py-2">
          <dt className="text-xs font-semibold text-foreground">{term}</dt>
          <dd className="mt-1 text-xs leading-5 text-secondary-text">{body}</dd>
        </div>
      ))}
    </dl>
    <p className="mt-3 text-xs text-warning">{text.guideRiskHint}</p>
  </div>
);

const BoardMiniList: React.FC<{
  title: string;
  rows: StrategyBoardRow[];
  text: PageCopy;
}> = ({ title, rows, text }) => (
  <div className="rounded-2xl border border-border/70 bg-card/70 p-4">
    <p className="text-sm font-semibold text-foreground">{title}</p>
    {rows.length === 0 ? (
      <p className="mt-3 text-xs text-muted-text">{text.boardsEmpty}</p>
    ) : (
      <ul className="mt-2 divide-y divide-border/40">
        {rows.map((row) => (
          <li key={`${row.bk_code}-${row.name}`}>
            <Link
              to="/industry"
              title={text.linkBoard}
              className="flex items-center gap-2 rounded-lg px-1 py-2 transition-colors hover:bg-hover"
            >
              <span className="min-w-0 flex-1 truncate text-sm text-foreground">{row.name}</span>
              <span className={cn('shrink-0 font-mono text-xs', pctClass(row.change_pct))}>
                {formatPct(row.change_pct)}
              </span>
              <span className={cn('w-16 shrink-0 text-right font-mono text-xs', pctClass(row.main_net_inflow_yi))}>
                {formatYi(row.main_net_inflow_yi)}
              </span>
              <span className="w-14 shrink-0 text-right text-[10px] text-muted-text">
                {toBreadthPct(row.breadth) == null ? '--' : `${Math.round(toBreadthPct(row.breadth) ?? 0)}%`}
              </span>
              <Badge variant="default" className="shrink-0">
                {row.phase_label}
              </Badge>
            </Link>
          </li>
        ))}
      </ul>
    )}
  </div>
);

const StatCell: React.FC<{ label: string; value: string; tone?: string }> = ({ label, value, tone }) => (
  <div className="rounded-xl border border-border/60 bg-surface/50 px-2.5 py-2">
    <div className="text-[10px] text-muted-text">{label}</div>
    <div className={cn('mt-0.5 font-mono text-sm font-medium', tone ?? 'text-foreground')}>{value}</div>
  </div>
);

const EMPTY_TREND: StrategyPick['trend'] = {
  chg_5d: null,
  chg_10d: null,
  ma5: null,
  ma20: null,
  price_vs_ma20_pct: null,
  pct_in_20d_range: null,
  rise_days_5d: null,
};

const PickCard: React.FC<{ pick: StrategyPick; text: PageCopy }> = ({ pick, text }) => {
  const [open, setOpen] = useState(false);
  const breadth = toBreadthPct(pick.board_breadth);
  const premiumWarn = pick.estimated_premium_pct != null && pick.estimated_premium_pct > 3;
  // The API contract always ships `trend` and `verdict_reasons`, but a partially
  // degraded payload can drop them; default to empty rather than crash the card.
  const trend = pick.trend ?? EMPTY_TREND;
  const reasons = pick.verdict_reasons ?? [];

  return (
    <article
      data-testid={`pick-card-${pick.code}`}
      className="rounded-2xl border border-border/70 bg-card/80 p-4 shadow-soft-card"
    >
      <div className="flex items-start gap-3">
        <span className="mt-0.5 inline-flex h-7 w-7 shrink-0 items-center justify-center rounded-lg border border-border/70 bg-elevated/70 font-mono text-xs font-semibold text-foreground">
          {pick.rank}
        </span>
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-baseline gap-x-2 gap-y-1">
            <h3 className="text-base font-semibold text-foreground">{pick.name}</h3>
            <span className="font-mono text-xs text-muted-text">{pick.code}</span>
          </div>
          <div className="mt-1 flex flex-wrap items-center gap-1.5 text-xs text-secondary-text">
            <Link
              to="/industry"
              className="rounded-md border border-border/60 px-1.5 py-0.5 text-cyan transition-colors hover:bg-hover"
            >
              {pick.board}
            </Link>
            <Badge variant={phaseVariant(pick.board_phase)}>{pick.board_phase_label}</Badge>
            <span className="text-muted-text">{pick.board_activity_label}</span>
          </div>
        </div>
        <ScoreRing score={pick.score} label={text.score} />
      </div>

      <div className="mt-3 grid grid-cols-3 gap-1.5 sm:grid-cols-6">
        <StatCell label={text.price} value={formatNumber(pick.price)} />
        <StatCell label={text.changeToday} value={formatPct(pick.change_pct)} tone={pctClass(pick.change_pct)} />
        <StatCell label={text.turnover} value={formatPct(pick.turnover_rate)} />
        <StatCell label={text.volumeRatio} value={formatNumber(pick.volume_ratio)} />
        <StatCell label={text.amountYi} value={formatNumber(pick.amount_yi)} />
        <StatCell
          label={text.mainInflowPct}
          value={formatPct(pick.main_inflow_pct)}
          tone={pctClass(pick.main_inflow_pct)}
        />
      </div>

      <div className="mt-3 rounded-xl border border-border/60 bg-elevated/30 p-3">
        <div className="text-[10px] font-medium uppercase tracking-wide text-muted-text">{text.howToTrade}</div>
        <div className="mt-1.5 flex flex-wrap items-center gap-1.5">
          <Badge variant={entryVariant(pick.best_entry)} size="md">
            {pick.best_entry_label}
          </Badge>
          <Badge variant={riskVariant(pick.chase_risk)}>
            {text.chaseRisk} {pick.chase_risk_label}
          </Badge>
          <span
            className={cn(
              'inline-flex items-center gap-1 rounded-full border px-2 py-0.5 text-xs',
              premiumWarn
                ? 'border-warning/40 bg-warning/10 text-warning'
                : 'border-border/55 bg-elevated/60 text-secondary-text',
            )}
          >
            {text.premium} {formatPct(pick.estimated_premium_pct)}
          </span>
        </div>
        {premiumWarn ? <p className="mt-1.5 text-xs text-warning">{text.premiumWarn}</p> : null}
      </div>

      <div className="mt-3 rounded-xl border border-border/60 bg-surface/50 p-3">
        <div className="text-[10px] font-medium uppercase tracking-wide text-muted-text">{text.boardState}</div>
        <div className="mt-1.5 grid gap-2 sm:grid-cols-[1.2fr_1fr_1fr_1fr]">
          <div className="text-xs text-secondary-text">
            <div className="truncate text-sm text-foreground">{pick.board}</div>
            <div className="mt-0.5 font-mono text-[10px] text-muted-text">{pick.board_bk || '--'}</div>
          </div>
          <div>
            <div className="text-[10px] text-muted-text">{text.boardChg5d}</div>
            <div className={cn('font-mono text-sm', pctClass(pick.board_chg_5d))}>{formatPct(pick.board_chg_5d)}</div>
          </div>
          <div>
            <div className="text-[10px] text-muted-text">{text.boardInflow}</div>
            <div className={cn('font-mono text-sm', pctClass(pick.board_main_net_inflow_yi))}>
              {formatYi(pick.board_main_net_inflow_yi)}
            </div>
          </div>
          <div>
            <div className="flex items-baseline justify-between text-[10px] text-muted-text">
              <span>{text.boardBreadth}</span>
              <span className="font-mono">{breadth == null ? '--' : `${Math.round(breadth)}%`}</span>
            </div>
            <div className="mt-1">
              <ProgressBar pct={breadth} />
            </div>
          </div>
        </div>
      </div>

      <div className="mt-3 rounded-xl border-l-4 border-cyan bg-cyan/5 px-3 py-2">
        <div className="text-[10px] font-medium uppercase tracking-wide text-cyan">{text.explainTitle}</div>
        <p className="mt-1 text-sm leading-6 text-foreground">{pick.explain || text.reasonsEmpty}</p>
      </div>

      <button
        type="button"
        onClick={() => setOpen((prev) => !prev)}
        aria-expanded={open}
        className="mt-3 inline-flex items-center gap-1 text-xs text-secondary-text transition-colors hover:text-foreground"
      >
        <ChevronDown className={cn('h-3.5 w-3.5 transition-transform', open ? 'rotate-180' : '')} />
        {open ? text.collapse : text.expand}
      </button>

      {open ? (
        <div className="mt-2 space-y-3 rounded-xl border border-border/60 bg-surface/40 p-3">
          <div>
            <div className="text-[10px] font-medium uppercase tracking-wide text-muted-text">{text.reasonsTitle}</div>
            {reasons.length === 0 ? (
              <p className="mt-1 text-xs text-muted-text">{text.reasonsEmpty}</p>
            ) : (
              <ul className="mt-1 list-disc space-y-1 pl-4 text-xs leading-5 text-secondary-text">
                {reasons.map((reason) => (
                  <li key={reason}>{reason}</li>
                ))}
              </ul>
            )}
          </div>
          <div>
            <div className="text-[10px] font-medium uppercase tracking-wide text-muted-text">{text.trendTitle}</div>
            <div className="mt-1 grid grid-cols-2 gap-1.5 sm:grid-cols-4">
              <StatCell label={text.trendChg5d} value={formatPct(trend.chg_5d)} tone={pctClass(trend.chg_5d)} />
              <StatCell label={text.trendChg10d} value={formatPct(trend.chg_10d)} tone={pctClass(trend.chg_10d)} />
              <StatCell label={text.trendMa5} value={formatNumber(trend.ma5)} />
              <StatCell label={text.trendMa20} value={formatNumber(trend.ma20)} />
              <StatCell
                label={text.trendVsMa20}
                value={formatPct(trend.price_vs_ma20_pct)}
                tone={pctClass(trend.price_vs_ma20_pct)}
              />
              <StatCell label={text.trendRange} value={formatPct(trend.pct_in_20d_range)} />
              <StatCell label={text.trendRiseDays} value={formatInteger(trend.rise_days_5d)} />
            </div>
          </div>
          <div>
            <div className="flex items-baseline justify-between">
              <span className="text-[10px] font-medium uppercase tracking-wide text-muted-text">{text.activityTitle}</span>
              <span className="text-xs text-secondary-text">
                {pick.activity_label} · {formatInteger(pick.activity_score)}
              </span>
            </div>
            <div className="mt-1.5">
              <ProgressBar pct={clampScore(pick.activity_score)} />
            </div>
          </div>
        </div>
      ) : null}
    </article>
  );
};

/* -------------------------------------------------------------------------- */
/* Break 1-to-2 (断板一进二) presentational pieces                               */
/* -------------------------------------------------------------------------- */

const STRENGTH_PILLARS = [
  { key: 'speed', label: 'breakStrengthSpeed' },
  { key: 'heat', label: 'breakStrengthHeat' },
  { key: 'position', label: 'breakStrengthPosition' },
  { key: 'quality', label: 'breakStrengthQuality' },
] as const;

const BreakPickCard: React.FC<{ pick: BreakPick; text: PageCopy; shortLabel?: string }> = ({
  pick,
  text,
  shortLabel,
}) => {
  const [open, setOpen] = useState(false);
  const breakdown = pick.strength_breakdown;
  const matched = pick.matched ?? [];
  const tierHits = Object.entries(pick.tier_hits ?? {}).filter(([, value]) => (value ?? 0) > 0);
  // `score` is the 0..100 display score; `sort_score` may exceed 100, so it is
  // only surfaced as a plain hint and never rendered with a percent style.
  const hasRawScore = Number.isFinite(pick.sort_score) && Math.round(pick.sort_score) !== Math.round(pick.score);
  const themeStanding = pick.theme_rank === 1 ? text.breakThemeFirst : applyTemplate(text.breakRankValue, { rank: pick.theme_rank });
  // Fall back to the cohort when the catalogue did not ship a short label.
  const cohortLabel = shortLabel || (pick.cohort === 'd1_first' ? 'D1' : 'D0');

  return (
    <article
      data-testid={`break-pick-card-${pick.code}`}
      className="rounded-2xl border border-border/70 bg-card/80 p-4 shadow-soft-card"
    >
      <div className="flex items-start gap-3">
        <span className="mt-0.5 inline-flex h-7 w-7 shrink-0 items-center justify-center rounded-lg border border-border/70 bg-elevated/70 font-mono text-xs font-semibold text-foreground">
          {pick.rank}
        </span>
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-baseline gap-x-2 gap-y-1">
            <h3 className="text-base font-semibold text-foreground">{pick.name}</h3>
            <span className="font-mono text-xs text-muted-text">{pick.code}</span>
            {pick.cohort ? (
            <Badge variant="info" data-testid={`break-pick-cohort-${pick.code}`}>
              {cohortLabel}
            </Badge>
            ) : null}
          </div>
          <div className="mt-1 flex flex-wrap items-center gap-1.5 text-xs text-secondary-text">
            {pick.industry ? <span className="text-foreground">{pick.industry}</span> : null}
            {pick.theme ? <span className="text-muted-text">题材 {pick.theme}</span> : null}
            {pick.shape ? <Badge variant={pick.shape === '独苗' ? 'warning' : 'info'}>{pick.shape}</Badge> : null}
            {pick.concept_heat ? <Badge variant="default">{pick.concept_heat}</Badge> : null}
            {pick.board_speed_pattern ? <Badge variant="success">{pick.board_speed_pattern}</Badge> : null}
          </div>
        </div>
        <div className="flex flex-col items-end gap-1">
          <ScoreRing score={pick.score} label={text.score} />
          {hasRawScore ? (
            <Tooltip
              content={applyTemplate(text.breakRawScore, { score: formatNumber(pick.sort_score, 1) })}
            >
              <span
                data-testid={`break-pick-raw-score-${pick.code}`}
                className="text-[10px] text-muted-text"
              >
                {applyTemplate(text.breakRawScore, { score: formatNumber(pick.sort_score, 1) })}
              </span>
            </Tooltip>
          ) : null}
        </div>
      </div>

      <div className="mt-3 grid grid-cols-3 gap-1.5 sm:grid-cols-6">
        <StatCell label={text.price} value={formatNumber(pick.price)} />
        <StatCell label={text.changeToday} value={formatPct(pick.change_pct)} tone={pctClass(pick.change_pct)} />
        <StatCell label={text.turnover} value={formatPct(pick.turnover_rate)} />
        <StatCell label={text.breakFloatCap} value={formatNumber(pick.float_cap_yi)} />
        <StatCell label={text.breakSealAmount} value={formatNumber(pick.seal_amount_yi)} />
        <StatCell label={text.breakCount} value={formatInteger(pick.break_count)} />
      </div>

      <div className="mt-3 rounded-xl border border-border/60 bg-elevated/30 p-3">
        <div className="flex flex-wrap items-baseline justify-between gap-x-3">
          <span className="text-[10px] font-medium uppercase tracking-wide text-muted-text">{text.breakStrengthTitle}</span>
          <span className="text-[11px] text-secondary-text">{pick.first_board_strength_label || '--'}</span>
        </div>
        {pick.first_board_strength == null ? (
          <p className="mt-1.5 text-xs text-muted-text">{text.breakStrengthEmpty}</p>
        ) : (
          <>
            <div className="mt-1 flex items-baseline gap-1.5">
              <span className="font-mono text-2xl font-semibold text-foreground">
                {formatNumber(pick.first_board_strength, 1)}
              </span>
              <span className="text-[11px] text-muted-text">/ 100</span>
            </div>
            <div className="mt-2 grid grid-cols-2 gap-2 sm:grid-cols-4">
              {STRENGTH_PILLARS.map((pillar) => {
                const raw = breakdown ? breakdown[pillar.key] : null;
                const pct = raw == null ? null : clampScore(raw);
                return (
                  <div key={pillar.key}>
                    <div className="flex items-baseline justify-between text-[10px] text-muted-text">
                      <span>{text[pillar.label]}</span>
                      <span className="font-mono">{raw == null ? '--' : Math.round(raw)}</span>
                    </div>
                    <div className="mt-1">
                      <ProgressBar pct={pct} />
                    </div>
                  </div>
                );
              })}
            </div>
          </>
        )}
      </div>

      <div className="mt-3 rounded-xl border border-border/60 bg-surface/50 p-3">
        <div className="text-[10px] font-medium uppercase tracking-wide text-muted-text">{text.breakPositionTitle}</div>
        <div className="mt-1.5 flex flex-wrap items-center gap-x-4 gap-y-1.5 text-xs text-secondary-text">
          <span>
            {text.breakThemeRank}{' '}
            <span className="font-medium text-foreground">{themeStanding}</span>
          </span>
          <span>
            {text.breakConceptRank}{' '}
            <span className="font-medium text-foreground">
              {pick.concept_rank == null ? '--' : applyTemplate(text.breakRankValue, { rank: pick.concept_rank })}
            </span>
          </span>
          <span>
            {text.breakMatchedConcept}{' '}
            <span className="font-medium text-foreground">{pick.matched_concept || '--'}</span>
          </span>
          <span>
            {text.breakFirstLimit}{' '}
            <span className="font-mono text-foreground">{formatLimitTime(pick.first_limit_time)}</span>
          </span>
          <span>
            {text.breakLimitType} <span className="text-foreground">{pick.limit_up_type || '--'}</span>
          </span>
          <span>
            {text.breakBoards} <span className="font-mono text-foreground">{formatInteger(pick.consecutive_boards)}</span>
          </span>
        </div>
      </div>

      <div className="mt-3 rounded-xl border-l-4 border-cyan bg-cyan/5 px-3 py-2">
        <div className="text-[10px] font-medium uppercase tracking-wide text-cyan">{text.explainTitle}</div>
        <p className="mt-1 text-sm leading-6 text-foreground">{pick.explain || text.reasonsEmpty}</p>
      </div>

      <button
        type="button"
        onClick={() => setOpen((prev) => !prev)}
        aria-expanded={open}
        className="mt-3 inline-flex items-center gap-1 text-xs text-secondary-text transition-colors hover:text-foreground"
      >
        <ChevronDown className={cn('h-3.5 w-3.5 transition-transform', open ? 'rotate-180' : '')} />
        {open ? text.collapse : text.expand}
      </button>

      {open ? (
        <div className="mt-2 space-y-3 rounded-xl border border-border/60 bg-surface/40 p-3">
          <div>
            <div className="text-[10px] font-medium uppercase tracking-wide text-muted-text">{text.breakFactorTitle}</div>
            {matched.length === 0 ? (
              <p className="mt-1 text-xs text-muted-text">{text.breakFactorEmpty}</p>
            ) : (
              <ul className="mt-1 space-y-1">
                {matched.map((item, index) => (
                  <li
                    key={`${item.field}-${index}`}
                    className="flex flex-wrap items-baseline gap-x-2 text-xs leading-5 text-secondary-text"
                  >
                    <span className="font-mono text-[10px] text-muted-text">{item.field}</span>
                    <span className="text-foreground">{String(item.value ?? '--')}</span>
                    <span className="text-[10px] text-muted-text">lift {formatNumber(item.lift, 2)}</span>
                    <span className="font-mono text-[10px] text-cyan">+{formatNumber(item.points, 1)}</span>
                    {item.tier ? <Badge variant="default">{item.tier}</Badge> : null}
                  </li>
                ))}
              </ul>
            )}
          </div>
          <div>
            <div className="text-[10px] font-medium uppercase tracking-wide text-muted-text">{text.breakTierTitle}</div>
            {tierHits.length === 0 ? (
              <p className="mt-1 text-xs text-muted-text">{text.reasonsEmpty}</p>
            ) : (
              <div className="mt-1 flex flex-wrap gap-1.5">
                {tierHits.map(([tier, value]) => (
                  <span
                    key={tier}
                    className="rounded-md border border-border/60 bg-elevated/50 px-2 py-0.5 font-mono text-[10px] text-secondary-text"
                  >
                    {tier} {value}
                  </span>
                ))}
              </div>
            )}
          </div>
        </div>
      ) : null}
    </article>
  );
};

/**
 * One-line market context for a break run: who broke, which day is the sample
 * day, what the promotion rate was, and what the funnel reduced.
 */
const BreakContextBand: React.FC<{ run: BreakRunResponse; text: PageCopy }> = ({ run, text }) => {
  const stats = run.stats;
  const promotion =
    run.promotion_1to2 == null
      ? text.breakContextPromotionUnknown
      : applyTemplate(text.breakContextPromotion, { pct: `${(run.promotion_1to2 * 100).toFixed(2)}%` });
  const funnel = [
    text.breakFunnelPool,
    applyTemplate(text.breakFunnelFirstBoard, { count: stats?.first_board_count ?? 0 }),
    applyTemplate(text.breakFunnelUniverse, { count: stats?.filtered_universe ?? 0 }),
    applyTemplate(text.breakFunnelYizi, { count: stats?.filtered_yizi ?? 0 }),
    applyTemplate(text.breakFunnelOverCap, { count: stats?.filtered_over_cap_pool ?? 0 }),
    applyTemplate(text.breakFunnelNonFirst, { count: stats?.filtered_non_first ?? 0 }),
    applyTemplate(text.breakFunnelCandidate, { count: stats?.total ?? 0 }),
    applyTemplate(text.breakFunnelPassed, { count: stats?.passed ?? 0 }),
  ];

  return (
    <div
      data-testid="break-context-band"
      className="space-y-2 rounded-2xl border border-cyan/25 bg-cyan/[0.04] px-4 py-3"
    >
      <div className="flex flex-wrap items-center gap-x-2 gap-y-1 text-xs text-secondary-text">
        <span className="font-semibold text-foreground">{text.breakContextDragon}：</span>
        <span className="text-foreground">{run.space_dragon_label || text.breakContextNoDragon}</span>
        <span className="text-muted-text">·</span>
        <span className="font-semibold text-foreground">{text.breakContextDragonTheme}：</span>
        <span className="text-foreground">{run.dragon_theme || '--'}</span>
      </div>
      <div className="flex flex-wrap items-center gap-x-2 gap-y-1 text-xs text-secondary-text">
        <span>
          {applyTemplate(text.breakContextSample, {
            asOf: formatTradeDay(run.as_of),
            auctionDay: formatTradeDay(run.auction_day),
          })}
        </span>
        <span className="text-muted-text">·</span>
        <span>{promotion}</span>
        <span className="text-muted-text">·</span>
        <span>
          {applyTemplate(text.breakContextCap, {
            cap: run.cap_yi == null ? '--' : formatNumber(run.cap_yi, 0),
          })}
        </span>
        <span className="text-muted-text">·</span>
        <span>
          {applyTemplate(text.breakContextCounts, {
            passed: stats?.passed ?? 0,
            total: stats?.total ?? 0,
          })}
        </span>
      </div>
      <div className="flex flex-wrap items-center gap-1 text-[10px] text-muted-text">
        <span className="font-medium text-secondary-text">{text.breakFunnelTitle}：</span>
        {funnel.map((step, index) => (
          <span key={`${step}-${index}`} className="inline-flex items-center gap-1">
            {index > 0 ? <span aria-hidden="true">→</span> : null}
            <span>{step}</span>
          </span>
        ))}
      </div>
    </div>
  );
};

/* -------------------------------------------------------------------------- */
/* Page                                                                        */
/* -------------------------------------------------------------------------- */

type SortKey = 'score' | 'change_pct' | 'chg_5d' | 'inflow';
type BreakSortKey = 'sort_score' | 'first_board_strength' | 'change_pct' | 'float_cap_asc';

const StrategyCenterPage: React.FC = () => {
  const { language } = useUiLanguage();
  const text = PAGE_TEXT[language === 'en' ? 'en' : 'zh'];

  const [strategies, setStrategies] = useState<StrategyMeta[] | null>(null);
  const [catalogError, setCatalogError] = useState('');
  const [overview, setOverview] = useState<StrategyOverview | null>(null);
  const [overviewLoading, setOverviewLoading] = useState(true);
  const [overviewError, setOverviewError] = useState('');

  const [selectedId, setSelectedId] = useState('');
  const [runs, setRuns] = useState<Record<string, StrategyRunResponse | BreakRunResponse>>({});
  const [runLoading, setRunLoading] = useState(false);
  const [runError, setRunError] = useState('');

  const [sortKey, setSortKey] = useState<SortKey>('score');
  const [onlyDip, setOnlyDip] = useState(false);
  const [onlyBreakout, setOnlyBreakout] = useState(false);
  const [breakSortKey, setBreakSortKey] = useState<BreakSortKey>('sort_score');
  const [breakOnlySolo, setBreakOnlySolo] = useState(false);
  const [breakOnlyThemeFirst, setBreakOnlyThemeFirst] = useState(false);
  const [showGuide, setShowGuide] = useState(false);

  // Runs are cached per strategy so switching back and forth never refetches.
  const runsRef = useRef<Record<string, StrategyRunResponse | BreakRunResponse>>({});
  const catalogGeneration = useRef(0);
  const overviewGeneration = useRef(0);
  const runGeneration = useRef(0);

  useEffect(() => {
    document.title = `${text.title} - DSA`;
  }, [text.title]);

  const loadCatalog = useCallback(async () => {
    const generation = ++catalogGeneration.current;
    setCatalogError('');
    try {
      const data = await strategyApi.list();
      if (generation !== catalogGeneration.current) return;
      const list = data.strategies ?? [];
      setStrategies(list);
      setSelectedId((prev) => prev || list[0]?.id || '');
    } catch {
      if (generation !== catalogGeneration.current) return;
      setStrategies(null);
      setCatalogError(text.catalogError);
    }
  }, [text.catalogError]);

  const loadOverview = useCallback(async () => {
    const generation = ++overviewGeneration.current;
    setOverviewLoading(true);
    setOverviewError('');
    try {
      const data = await strategyApi.overview(BOARD_TYPE);
      if (generation !== overviewGeneration.current) return;
      setOverview(data);
    } catch {
      if (generation !== overviewGeneration.current) return;
      setOverview(null);
      setOverviewError(text.marketError);
    } finally {
      if (generation === overviewGeneration.current) setOverviewLoading(false);
    }
  }, [text.marketError]);

  useEffect(() => {
    void loadCatalog();
    void loadOverview();
    return () => {
      catalogGeneration.current += 1;
      overviewGeneration.current += 1;
      runGeneration.current += 1;
    };
  }, [loadCatalog, loadOverview]);

  const loadRun = useCallback(
    async (strategyId: string, force = false) => {
      if (!strategyId) return;
      if (!force && runsRef.current[strategyId]) {
        setRunError('');
        return;
      }
      const generation = ++runGeneration.current;
      setRunLoading(true);
      setRunError('');
      try {
        const data = await strategyApi.run(strategyId, PICK_LIMIT, BOARD_TYPE);
        if (generation !== runGeneration.current) return;
        runsRef.current = { ...runsRef.current, [strategyId]: data };
        setRuns(runsRef.current);
      } catch {
        if (generation !== runGeneration.current) return;
        setRunError(text.runError);
      } finally {
        if (generation === runGeneration.current) setRunLoading(false);
      }
    },
    [text.runError],
  );

  useEffect(() => {
    if (!selectedId) return;
    void loadRun(selectedId);
  }, [selectedId, loadRun]);

  const handleRefresh = useCallback(() => {
    void loadOverview();
    if (selectedId) void loadRun(selectedId, true);
  }, [loadOverview, loadRun, selectedId]);

  const selectedMeta = useMemo(
    () => strategies?.find((item) => item.id === selectedId) ?? null,
    [strategies, selectedId],
  );

  const activeRun = selectedId ? runs[selectedId] ?? null : null;
  // The two families share an endpoint but not a payload; narrow once here and
  // let every downstream branch work with a fully typed value.
  const breakRun = isBreakRun(activeRun) ? activeRun : null;
  const isBreak = breakRun !== null;
  const selectedIsBreak = (selectedMeta?.family ?? 'board') === 'break_1to2';
  // The pick payload can degrade before the engine starts (e.g. the trade
  // calendar is unavailable) and then omit every break-only field, so UI
  // branching follows the selected strategy family, not just the payload.
  const breakMode = selectedIsBreak || isBreak;
  const breakPayloadMissing = selectedIsBreak && Boolean(activeRun) && !breakRun;
  const boardRun = activeRun && !breakMode ? (activeRun as StrategyRunResponse) : null;

  const phaseTotal = useMemo(() => {
    const counts = overview?.board_phase_counts ?? {};
    return PHASE_META.reduce((sum, phase) => sum + (counts[phase.key] ?? 0), 0);
  }, [overview]);

  const visiblePicks = useMemo(() => {
    const picks = boardRun?.picks ?? [];
    const filtered = picks.filter((pick) => {
      if (!onlyDip && !onlyBreakout) return true;
      const dip = pick.best_entry === 'dip';
      const breakout = pick.best_entry === 'breakout';
      return (onlyDip && dip) || (onlyBreakout && breakout);
    });

    const valueOf = (pick: StrategyPick): number => {
      if (sortKey === 'change_pct') return pick.change_pct ?? Number.NEGATIVE_INFINITY;
      if (sortKey === 'chg_5d') return pick.trend?.chg_5d ?? Number.NEGATIVE_INFINITY;
      if (sortKey === 'inflow') return pick.board_main_net_inflow_yi ?? Number.NEGATIVE_INFINITY;
      return pick.score ?? 0;
    };

    return [...filtered].sort((left, right) => valueOf(right) - valueOf(left));
  }, [boardRun, onlyDip, onlyBreakout, sortKey]);

  const visibleBreakPicks = useMemo(() => {
    const picks = breakRun?.picks ?? [];
    const filtered = picks.filter((pick) => {
      if (breakOnlySolo && pick.shape !== '独苗') return false;
      if (breakOnlyThemeFirst && pick.theme_rank !== 1) return false;
      return true;
    });

    // Ascending for float cap (smaller is better), descending for the rest.
    if (breakSortKey === 'float_cap_asc') {
      return [...filtered].sort(
        (left, right) => (left.float_cap_yi ?? Number.POSITIVE_INFINITY) - (right.float_cap_yi ?? Number.POSITIVE_INFINITY),
      );
    }
    const valueOf = (pick: BreakPick): number => {
      if (breakSortKey === 'first_board_strength') return pick.first_board_strength ?? Number.NEGATIVE_INFINITY;
      if (breakSortKey === 'change_pct') return pick.change_pct ?? Number.NEGATIVE_INFINITY;
      return pick.sort_score ?? pick.score ?? 0;
    };
    return [...filtered].sort((left, right) => valueOf(right) - valueOf(left));
  }, [breakRun, breakOnlySolo, breakOnlyThemeFirst, breakSortKey]);

  const rejectedGroups = useMemo(() => {
    const rejected = (activeRun?.rejected ?? {}) as Record<string, unknown>;
    // Board runs ship `{ key: {count, samples} }`, break runs ship
    // `{ key: [{code, name, score, reason}] }`; accept both.
    return Object.entries(rejected).flatMap(([key, group]) => {
      if (Array.isArray(group)) {
        if (!group.length) return [];
        return [{ key, count: group.length, samples: group.slice(0, 5) }];
      }
      const obj = group as { count?: number; samples?: unknown[] } | undefined;
      if (!obj || !obj.count) return [];
      return [{ key, count: obj.count, samples: (obj.samples ?? []).slice(0, 5) }];
    }) as Array<{ key: string; count: number; samples: Array<{ code: string; name: string; reason?: string }> }>;
  }, [activeRun]);

  const rejectedTotal = useMemo(
    () => rejectedGroups.reduce((sum, group) => sum + group.count, 0),
    [rejectedGroups],
  );

  const degradedMessages = useMemo(() => {
    const list = activeRun?.degraded ?? [];
    const auctionDay = formatTradeDay(breakRun?.auction_day);
    // `no_break_signal` has its own empty state below, so repeating it in a
    // warning banner would just say the same thing twice.
    return list
      .filter((code) => code !== 'no_break_signal')
      .map((code) => applyTemplate(text.degradedMap[code] ?? text.degradedUnknown, { code, auction_day: auctionDay }));
  }, [activeRun, breakRun, text]);

  const rejectedGroupLabel = (key: string): string => {
    if (key === 'chase') return text.rejectedGroupChase;
    if (key === 'avoid') return text.rejectedGroupAvoid;
    if (key === 'below_min_score') return text.rejectedGroupBelowScore;
    if (key === 'hard_gate') return text.rejectedGroupHardGate;
    if (key === 'cap_excluded') return text.rejectedGroupCapExcluded;
    return text.rejectedGroupOther;
  };

  // `no_break_signal` is a normal "nothing to hunt today" outcome, so it is
  // rendered as a dedicated empty state instead of an error banner.
  const breakNoSignal = Boolean(breakRun && (breakRun.degraded ?? []).includes('no_break_signal'));

  const renderMarket = () => {
    if (overviewLoading && !overview) {
      return (
        <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-5">
          {PHASE_META.map((phase) => (
            <div key={phase.key} className="h-24 animate-pulse rounded-2xl border border-border/60 bg-card/60" />
          ))}
        </div>
      );
    }
    if (overviewError && !overview) {
      return (
        <InlineAlert
          variant="warning"
          title={overviewError}
          message={text.marketErrorHint}
          action={
            <Button size="sm" variant="secondary" onClick={() => void loadOverview()}>
              {text.refresh}
            </Button>
          }
        />
      );
    }
    if (!overview) return null;

    return (
      <div className="space-y-3">
        <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-5">
          {PHASE_META.map((phase) => {
            const count = overview.board_phase_counts?.[phase.key] ?? 0;
            const share = phaseTotal > 0 ? (count / phaseTotal) * 100 : 0;
            const Icon = phase.icon;
            const hint = applyTemplate(count > 0 ? text[phase.hint] : text[phase.zero], { count });
            return (
              <div key={phase.key} className="rounded-2xl border border-border/70 bg-card/70 p-4">
                <div className="flex items-center justify-between">
                  <span className="flex items-center gap-1.5 text-xs font-medium text-secondary-text">
                    <Icon className="h-3.5 w-3.5" />
                    {text[phase.label]}
                  </span>
                  <span className="text-[10px] text-muted-text">
                    {applyTemplate(text.phaseShare, { pct: `${share.toFixed(0)}%` })}
                  </span>
                </div>
                <div className="mt-2 text-2xl font-semibold text-foreground">{count}</div>
                <div className="mt-2">
                  <ProgressBar pct={share} />
                </div>
                <p className="mt-2 text-[11px] leading-4 text-secondary-text">{hint}</p>
              </div>
            );
          })}
        </div>

        <div className="grid gap-3 lg:grid-cols-2">
          <BoardMiniList title={text.inflowBoards} rows={overview.top_inflow_boards ?? []} text={text} />
          <BoardMiniList title={text.breadthBoards} rows={overview.top_breadth_boards ?? []} text={text} />
        </div>
      </div>
    );
  };

  const renderStrategies = () => {
    if (catalogError && !strategies) {
      return (
        <InlineAlert
          variant="danger"
          title={catalogError}
          message={text.catalogErrorHint}
          action={
            <Button size="sm" variant="secondary" onClick={() => void loadCatalog()}>
              {text.refresh}
            </Button>
          }
        />
      );
    }
    if (!strategies) {
      return (
        <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
          {[0, 1, 2, 3].map((index) => (
            <div key={index} className="h-40 animate-pulse rounded-2xl border border-border/60 bg-card/60" />
          ))}
        </div>
      );
    }

    return (
      <div className="space-y-5">
        {(['board', 'break_1to2'] as const).map((family) => {
          const group = strategies.filter((meta) => (meta.family ?? 'board') === family);
          if (!group.length) return null;
          return (
            <div key={family} className="space-y-2">
              <div className="flex items-baseline gap-2">
                <h3 className="text-sm font-semibold text-foreground">
                  {family === 'board' ? text.familyBoard : text.familyBreak}
                </h3>
                <span className="text-xs text-muted-text">
                  {family === 'board' ? text.familyBoardHint : text.familyBreakHint}
                </span>
              </div>
              <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
                {group.map((meta) => {
                  const Icon = resolveStrategyIcon(meta);
                  const count = overview?.all_strategies?.[meta.id]?.picks_count;
                  const active = meta.id === selectedId;
                  return (
                    <button
                      key={meta.id}
                      type="button"
                      data-testid={`strategy-card-${meta.id}`}
                      aria-pressed={active}
                      onClick={() => setSelectedId(meta.id)}
                      className={cn(
                        'flex h-full flex-col rounded-2xl border p-4 text-left transition-all',
                        active
                          ? 'border-cyan/60 bg-cyan/5 shadow-soft-card'
                          : 'border-border/70 bg-card/70 hover:border-accent hover:bg-hover',
                      )}
                    >
                <div className="flex items-start justify-between gap-2">
                  <span
                    className={cn(
                      'inline-flex h-9 w-9 items-center justify-center rounded-xl border',
                      active ? 'border-cyan/40 bg-cyan/10 text-cyan' : 'border-border/60 bg-elevated/60 text-secondary-text',
                    )}
                  >
                    <Icon className="h-[18px] w-[18px]" />
                  </span>
                  <Badge variant={active ? 'info' : 'default'}>
                    {count == null
                      ? '--'
                      : count > 0
                        ? applyTemplate(text.picksCount, { count })
                        : text.picksCountZero}
                  </Badge>
                </div>
                <h3 className="mt-2 flex items-center gap-1.5 text-sm font-semibold text-foreground">
                  {meta.name}
                  {meta.short_label ? (
                    <span
                      data-testid={`strategy-short-label-${meta.id}`}
                      className="inline-flex items-center rounded-md border border-cyan/30 bg-cyan/10 px-1.5 py-0.5 font-mono text-[10px] font-semibold text-cyan"
                    >
                      {meta.short_label}
                    </span>
                  ) : null}
                </h3>
                <p className="mt-1 flex-1 text-xs leading-5 text-secondary-text">{meta.plain_summary}</p>
                {meta.risk_note ? (
                  <p className="mt-2 flex items-start gap-1 text-[11px] leading-4 text-warning">
                    <AlertTriangle className="mt-0.5 h-3 w-3 shrink-0" />
                    <span>{meta.risk_note}</span>
                  </p>
                ) : null}
              </button>
            );
                })}
              </div>
            </div>
          );
        })}

        {selectedMeta ? (
          <div className="grid gap-2 rounded-2xl border border-border/70 bg-card/60 p-3 sm:grid-cols-2">
            <div className="text-xs leading-5 text-secondary-text">
              <span className="font-semibold text-foreground">{text.boardGate}：</span>
              {selectedMeta.board_gate || '--'}
            </div>
            <div className="text-xs leading-5 text-secondary-text">
              <span className="font-semibold text-foreground">{text.stockGate}：</span>
              {selectedMeta.stock_gate || '--'}
            </div>
          </div>
        ) : null}
      </div>
    );
  };

  const renderBreakControls = () => (
    <>
      <label className="text-[11px] text-muted-text" htmlFor="break-strategy-sort">
        {text.sortLabel}
      </label>
      <select
        id="break-strategy-sort"
        value={breakSortKey}
        onChange={(event) => setBreakSortKey(event.target.value as BreakSortKey)}
        className="rounded-lg border border-border bg-card px-2 py-1 text-xs text-foreground outline-none"
      >
        <option value="sort_score">{text.breakSortScore}</option>
        <option value="first_board_strength">{text.breakSortStrength}</option>
        <option value="change_pct">{text.breakSortChange}</option>
        <option value="float_cap_asc">{text.breakSortCapAsc}</option>
      </select>
      <button
        type="button"
        aria-pressed={breakOnlySolo}
        onClick={() => setBreakOnlySolo((prev) => !prev)}
        className={cn(
          'rounded-lg border px-2 py-1 text-xs transition-colors',
          breakOnlySolo
            ? 'border-cyan/50 bg-cyan/10 text-cyan'
            : 'border-border bg-card text-secondary-text hover:text-foreground',
        )}
      >
        {text.breakFilterSolo}
      </button>
      <button
        type="button"
        aria-pressed={breakOnlyThemeFirst}
        onClick={() => setBreakOnlyThemeFirst((prev) => !prev)}
        className={cn(
          'rounded-lg border px-2 py-1 text-xs transition-colors',
          breakOnlyThemeFirst
            ? 'border-cyan/50 bg-cyan/10 text-cyan'
            : 'border-border bg-card text-secondary-text hover:text-foreground',
        )}
      >
        {text.breakFilterThemeFirst}
      </button>
      {breakOnlySolo || breakOnlyThemeFirst ? (
        <button
          type="button"
          onClick={() => {
            setBreakOnlySolo(false);
            setBreakOnlyThemeFirst(false);
          }}
          className="rounded-lg border border-border bg-card px-2 py-1 text-xs text-muted-text hover:text-foreground"
        >
          {text.filterReset}
        </button>
      ) : null}
    </>
  );

  const renderBoardControls = () => (
    <>
      <label className="text-[11px] text-muted-text" htmlFor="strategy-sort">
        {text.sortLabel}
      </label>
      <select
        id="strategy-sort"
        value={sortKey}
        onChange={(event) => setSortKey(event.target.value as SortKey)}
        className="rounded-lg border border-border bg-card px-2 py-1 text-xs text-foreground outline-none"
      >
        <option value="score">{text.sortScore}</option>
        <option value="change_pct">{text.sortChange}</option>
        <option value="chg_5d">{text.sortChg5d}</option>
        <option value="inflow">{text.sortInflow}</option>
      </select>
      <button
        type="button"
        aria-pressed={onlyDip}
        onClick={() => setOnlyDip((prev) => !prev)}
        className={cn(
          'rounded-lg border px-2 py-1 text-xs transition-colors',
          onlyDip ? 'border-cyan/50 bg-cyan/10 text-cyan' : 'border-border bg-card text-secondary-text hover:text-foreground',
        )}
      >
        {text.filterDip}
      </button>
      <button
        type="button"
        aria-pressed={onlyBreakout}
        onClick={() => setOnlyBreakout((prev) => !prev)}
        className={cn(
          'rounded-lg border px-2 py-1 text-xs transition-colors',
          onlyBreakout
            ? 'border-cyan/50 bg-cyan/10 text-cyan'
            : 'border-border bg-card text-secondary-text hover:text-foreground',
        )}
      >
        {text.filterBreakout}
      </button>
      {onlyDip || onlyBreakout ? (
        <button
          type="button"
          onClick={() => {
            setOnlyDip(false);
            setOnlyBreakout(false);
          }}
          className="rounded-lg border border-border bg-card px-2 py-1 text-xs text-muted-text hover:text-foreground"
        >
          {text.filterReset}
        </button>
      ) : null}
    </>
  );

  const renderStatsLine = () => {
    if (breakMode) {
      if (!breakRun) return '';
      return applyTemplate(text.breakStatsScanned, {
        firstBoards: breakRun.stats?.first_board_count ?? 0,
        total: breakRun.stats?.total ?? 0,
        passed: breakRun.stats?.passed ?? 0,
      });
    }
    if (!boardRun) return '';
    return applyTemplate(text.statsScanned, {
      boards: boardRun.boards_scanned,
      stocks: boardRun.stocks_scanned,
      matched: boardRun.boards_matched,
    });
  };

  const renderResults = () => {
    if (!selectedId) return null;

    return (
      <section className="space-y-3">
        <div className="flex flex-wrap items-center gap-2">
          <h2 className="text-base font-semibold text-foreground">{text.resultsTitle}</h2>
          {activeRun ? (
            <Badge variant="default">{applyTemplate(text.resultsCount, { count: activeRun.picks.length })}</Badge>
          ) : null}
          {activeRun ? <span className="text-[11px] text-muted-text">{renderStatsLine()}</span> : null}

          {activeRun ? (
            <div className="ml-auto flex flex-wrap items-center gap-1.5">
              {breakMode ? renderBreakControls() : renderBoardControls()}
            </div>
          ) : null}
        </div>

        {breakRun ? <BreakContextBand run={breakRun} text={text} /> : null}

        {runError ? (
          <InlineAlert
            variant="danger"
            title={text.runError}
            message={text.runErrorHint}
            action={
              <Button size="sm" variant="secondary" onClick={() => void loadRun(selectedId, true)}>
                {text.refresh}
              </Button>
            }
          />
        ) : null}

        {degradedMessages.length > 0 ? (
          <div data-testid="strategy-degraded" className="space-y-1.5">
            {degradedMessages.map((message) => (
              <InlineAlert key={message} variant="warning" title={text.degradedTitle} message={message} />
            ))}
          </div>
        ) : null}

        {runLoading && !activeRun ? (
          <div className="space-y-3" data-testid="strategy-skeleton">
            <p className="text-xs text-muted-text">{isBreak ? text.breakLoading : text.skeletonHint}</p>
            {[0, 1].map((index) => (
              <div key={index} className="h-56 animate-pulse rounded-2xl border border-border/60 bg-card/60" />
            ))}
          </div>
        ) : null}

        {activeRun && !runLoading ? (
          breakNoSignal ? (
            <div data-testid="break-no-signal">
              <EmptyState
                icon={<Snowflake className="h-6 w-6" />}
                title={text.breakEmptyTitle}
                description={text.breakEmptyDescription}
              />
              {breakRun?.hint ? (
                <p data-testid="break-no-signal-hint" className="mt-2 text-xs leading-5 text-secondary-text">
                  {breakRun.hint}
                </p>
              ) : null}
            </div>
          ) : breakMode ? (
            breakPayloadMissing ? (
              <div data-testid="strategy-empty">
                <EmptyState
                  icon={<Snowflake className="h-6 w-6" />}
                  title={text.breakEmptyTitle}
                  description={text.breakEmptyDescription}
                />
              </div>
            ) : visibleBreakPicks.length === 0 ? (
              <div data-testid="strategy-empty">
                <EmptyState
                  icon={<Target className="h-6 w-6" />}
                  title={breakRun && breakRun.picks.length === 0 ? text.emptyTitle : text.filteredEmpty}
                  description={breakRun && breakRun.picks.length === 0 ? text.emptyDescription : undefined}
                />
              </div>
            ) : (
              <div className="space-y-3">
                {visibleBreakPicks.map((pick) => (
                  <BreakPickCard
                    key={`${pick.code}-${pick.rank}`}
                    pick={pick}
                    text={text}
                    shortLabel={breakRun?.strategy?.short_label}
                  />
                ))}
              </div>
            )
          ) : visiblePicks.length === 0 ? (
            <div data-testid="strategy-empty">
              <EmptyState
                icon={<Target className="h-6 w-6" />}
                title={boardRun && boardRun.picks.length === 0 ? text.emptyTitle : text.filteredEmpty}
                description={boardRun && boardRun.picks.length === 0 ? text.emptyDescription : undefined}
              />
            </div>
          ) : (
            <div className="space-y-3">
              {visiblePicks.map((pick) => (
                <PickCard key={`${pick.code}-${pick.rank}`} pick={pick} text={text} />
              ))}
            </div>
          )
        ) : null}

        {activeRun && runLoading ? (
          <div className="space-y-3" data-testid="strategy-skeleton">
            {[0, 1].map((index) => (
              <div key={index} className="h-56 animate-pulse rounded-2xl border border-border/60 bg-card/60" />
            ))}
          </div>
        ) : null}

        {activeRun && rejectedGroups.length > 0 ? (
          <details className="rounded-2xl border border-border/70 bg-card/60 px-4 py-3">
            <summary className="cursor-pointer text-sm font-medium text-foreground">
              {applyTemplate(text.rejectedTitle, { count: rejectedTotal })}
            </summary>
            <div className="mt-3 space-y-3">
              {rejectedGroups.map((group) => (
                <div key={group.key}>
                  <div className="flex items-baseline justify-between">
                    <span className="text-xs font-semibold text-secondary-text">{rejectedGroupLabel(group.key)}</span>
                    <span className="text-[10px] text-muted-text">
                      {applyTemplate(text.rejectedMore, { count: group.count })}
                    </span>
                  </div>
                  <ul className="mt-1 space-y-1">
                    {group.samples.map((sample) => (
                      <li key={`${group.key}-${sample.code}`} className="flex flex-wrap gap-x-2 text-xs leading-5">
                        <span className="text-foreground">
                          {sample.name}
                          <span className="ml-1 font-mono text-[10px] text-muted-text">{sample.code}</span>
                        </span>
                        <span className="text-muted-text">{sample.reason}</span>
                      </li>
                    ))}
                  </ul>
                </div>
              ))}
              {rejectedGroups.every((group) => group.samples.length === 0) ? (
                <p className="text-xs text-muted-text">{text.rejectedEmpty}</p>
              ) : null}
            </div>
          </details>
        ) : null}
      </section>
    );
  };

  return (
    <AppPage className="space-y-5">
      <PageHeader
        eyebrow={text.eyebrow}
        title={text.title}
        description={text.subtitle}
        actions={
          <div className="flex flex-wrap items-center gap-2">
            <span className="rounded-lg border border-border/60 bg-card/60 px-2 py-1 text-xs text-secondary-text">
              {text.asOf} {overview?.as_of ?? activeRun?.as_of ?? '--'}
            </span>
            <Button size="sm" variant="secondary" isLoading={overviewLoading || runLoading} onClick={handleRefresh}>
              {!overviewLoading && !runLoading ? <RefreshCw className="h-4 w-4" /> : null}
              {text.refresh}
            </Button>
            <Button
              size="sm"
              variant="ghost"
              aria-expanded={showGuide}
              onClick={() => setShowGuide((prev) => !prev)}
            >
              <Info className="h-4 w-4" />
              {text.guideToggle}
            </Button>
          </div>
        }
      />

      {showGuide ? <GuidePanel text={text} /> : null}

      <section className="space-y-3">
        <div>
          <h2 className="text-base font-semibold text-foreground">{text.marketTitle}</h2>
          <p className="text-xs text-secondary-text">{text.marketSubtitle}</p>
        </div>
        {renderMarket()}
      </section>

      <section className="space-y-3">
        <div>
          <h2 className="text-base font-semibold text-foreground">{text.strategiesTitle}</h2>
          <p className="text-xs text-secondary-text">{text.strategiesSubtitle}</p>
        </div>
        {renderStrategies()}
      </section>

      {renderResults()}
    </AppPage>
  );
};

export default StrategyCenterPage;

