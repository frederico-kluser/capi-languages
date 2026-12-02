/**
 * "Hoje" feature (ROADMAP §4.4, §7 T4.4): review queue, pending activities, weekly
 * Four Strands balance and the day streak. The plan itself is T7.1's.
 */

export { TodayScreen, default as TodayScreenDefault } from './TodayScreen'
export type { TodayScreenProps } from './TodayScreen'
export { StrandBar, default as StrandBarDefault } from './StrandBar'
export { AdherenceBlock, PlanBlock, default as PlanBlockDefault } from './PlanBlock'
export type { PlanBlockProps } from './PlanBlock'
export { useToday } from './useToday'
export type { TodayController, TodayPorts, TodayState, TodayStatus } from './useToday'
export {
  EXT_ACTIVITY_COMPLETE_PATH,
  EXT_PLAN_TODAY_PATH,
  EXT_REVIEWS_DUE_PATH,
  completeActivity,
  loadToday,
  PLAN_BLOCK,
  QUEUE_BLOCK,
  TodayError,
} from './api'
export type { Fetcher, SectionResult } from './api'
export {
  PLAN_MODE_LABEL,
  STRANDS,
  STRAND_LABEL,
  formatDay,
  formatNumber,
  hasTodayData,
  mapAdherence,
  mapDailyPlan,
  mapPlanToday,
  mapReviewQueue,
  planActivityIds,
  pendingActivities,
  strandLabel,
  strandBalance,
} from './contract'
export type {
  AdherenceRowView,
  AdherenceView,
  DailyPlanView,
  DayStreak,
  PlanBlockView,
  PlanItemView,
  PlanMode,
  PlanSourceView,
  QueueItem,
  ReviewQueue,
  Strand,
  StrandBalanceRow,
  StrandMinutes,
  StrandWeek,
  TodayActivity,
  TodaySnapshot,
  WireAdherence,
  WireAdherenceStrand,
  WireActivity,
  WirePlan,
  WirePlanBudget,
  WirePlanItem,
  WirePlanToday,
  WirePlanSource,
  WireQueueItem,
  WireReviewQueue,
  WireStrand,
  WireStreak,
} from './contract'
