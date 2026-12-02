/**
 * Evolução — painel de evolução baseado em evidência (ROADMAP §7 T8.2).
 *
 * The feature owns one screen reading `GET /api/ext/progress` and the CSV export
 * of the weekly CEFR snapshots. Charts are dependency-free SVG/CSS; the
 * Confidence Trend visual idea comes from EchoWise (MIT), attributed in
 * `THIRD_PARTY_NOTICES.txt` block [4].
 *
 * ```tsx
 * import { ProgressScreen } from '@/features/progress'
 * <ProgressScreen />
 * ```
 */

export { ProgressScreen, default as ProgressScreenDefault } from './ProgressScreen'
export type { ProgressScreenProps } from './ProgressScreen'
export {
  EXT_PROGRESS_CSV_PATH,
  EXT_PROGRESS_PATH,
  ProgressApiError,
  csvHref,
  downloadCsv,
  loadProgress,
  type Fetcher,
} from './api'
export { useProgress } from './useProgress'
export type {
  ProgressController,
  ProgressPorts,
  ProgressState,
  ProgressStatus,
} from './useProgress'
export {
  CEFR_CRITERIA,
  STRANDS,
  STRAND_LABEL,
  cycleLabel,
  deltaChangeText,
  directionLabel,
  formatBrl,
  formatDateTimePt,
  formatNumberPt,
  formatPercentPt,
  formatSecondsPt,
  formatUsd,
  formatWeek,
  hasProgressData,
  latestMeasured,
  mapProgress,
  metricSeries,
  pillarShare,
  previousMeasured,
  tierCounts,
  tierEntries,
} from './contract'
export type {
  Adherence,
  Baseline,
  BaselineSample,
  CefrBands,
  CefrCriterion,
  Changes,
  ConfidencePoint,
  ConfidenceTrend,
  Delta,
  ForecastDay,
  FsrsLoad,
  MonthlyAudit,
  ProgressTotals,
  ProgressView,
  RecentSession,
  Strand,
  StrandAdherence,
  WeekPoint,
  WordRecords,
  WordTierPoint,
  Words,
} from './contract'
export type {
  WireAdherence,
  WireAudit,
  WireBaseline,
  WireBaselineSample,
  WireChanges,
  WireConfidenceTrend,
  WireDelta,
  WireFsrs,
  WireProgress,
  WireRecentSession,
  WireStrandAdherence,
  WireWeekPoint,
  WireWords,
} from './contract'
export {
  barWidth,
  cefrIndex,
  linePath,
  lineSegments,
  movingAverage,
  scaleY,
  seriesSummary,
  valueExtent,
  xPositions,
  CEFR_LEVELS,
} from './chart'
export type { Extent, SeriesPoint } from './chart'
export {
  AuditBlock,
  BaselineBlock,
  Block,
  CefrTimeline,
  ChangesBlock,
  ConfidenceTrendBlock,
  FsrsBlock,
  MetricChart,
  PillarsBlock,
  RecentSessionsBlock,
  TotalsRow,
  UnavailableBlock,
  WordsBlock,
  costSummary,
} from './blocks'
