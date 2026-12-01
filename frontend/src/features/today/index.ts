/**
 * "Hoje" feature (ROADMAP §4.4, §7 T4.4): review queue, pending activities, weekly
 * Four Strands balance and the day streak. The plan itself is T7.1's.
 */

export { TodayScreen, default as TodayScreenDefault } from './TodayScreen'
export type { TodayScreenProps } from './TodayScreen'
export { StrandBar, default as StrandBarDefault } from './StrandBar'
export { useToday } from './useToday'
export type { TodayController, TodayPorts, TodayState, TodayStatus } from './useToday'
export {
  EXT_PLAN_TODAY_PATH,
  EXT_REVIEWS_DUE_PATH,
  loadToday,
  PLAN_BLOCK,
  QUEUE_BLOCK,
  TodayError,
} from './api'
export type { Fetcher, SectionResult } from './api'
export {
  STRANDS,
  STRAND_LABEL,
  formatDay,
  formatNumber,
  hasTodayData,
  mapPlanToday,
  mapReviewQueue,
  pendingActivities,
  strandBalance,
} from './contract'
export type {
  DayStreak,
  QueueItem,
  ReviewQueue,
  Strand,
  StrandBalanceRow,
  StrandMinutes,
  StrandWeek,
  TodayActivity,
  TodaySnapshot,
  WireActivity,
  WirePlanToday,
  WireQueueItem,
  WireReviewQueue,
  WireStrand,
  WireStreak,
} from './contract'
