/**
 * Guided modified 4/3/2 (ROADMAP §3.2 `frontend/src/features/fluency-432/`, §7 T5.3).
 *
 * A mobile-first screen with the topic/chunks panel, the visible timer, the
 * round-by-round metrics (WPM, MLR, fillers/100, long pauses), the 4 → 3 → 2
 * comparison and the four-criterion self-assessment rubric. The protocol runs as
 * a `four_three_two` voice session; the per-round evidence arrives from the voice
 * engine (room data topic `ep.432`), so a row without verbatim stays pending.
 *
 * Route/navigation hook-up is the orchestrator's seam (one item per feature); the
 * feature itself is exported here.
 */

export { Fluency432Screen, default as Fluency432ScreenDefault } from './Fluency432Screen'
export type { Fluency432ScreenProps } from './Fluency432Screen'
export { MetricsTable, default as MetricsTableDefault } from './MetricsTable'
export type { MetricsTableProps } from './MetricsTable'
export { RoundTimer, default as RoundTimerDefault } from './RoundTimer'
export type { RoundTimerProps } from './RoundTimer'
export { RubricForm, default as RubricFormDefault } from './RubricForm'
export type { RubricFormProps } from './RubricForm'
export { SetupForm, default as SetupFormDefault } from './SetupForm'
export type { SetupFormProps } from './SetupForm'
export { useFluency432, TICK_MS, visibleRounds } from './useFluency432'
export type {
  Fluency432Controller,
  Fluency432Ports,
  Fluency432State,
  FluencyEngine,
  ScreenPhase,
} from './useFluency432'
export {
  CHUNKS_MAX,
  CHUNKS_MIN,
  CORRECTIONS_MAX,
  CORRECTIONS_TARGET,
  KIND,
  MODE_LABEL_PT,
  ROUNDS,
  ROUND_SECONDS,
  RUBRIC_CRITERIA,
  SCALE,
  SCALE_MAX,
  SCALE_MIN,
  SIGNAL_SECONDS,
  formatSignal,
  formatTimer,
  roundSeconds,
  signalsBetween,
  timerProgress,
  validateAssessment,
  validatePlan,
} from './protocol'
export type { ProtocolMode, ProtocolPlan, RoundNumber, RoundSpec, RubricCriterion } from './protocol'
export {
  METRIC_ROWS,
  compareRounds,
  formatMetric,
  mapCorrections,
  mapRound,
  metricRows,
  rubricMean,
} from './contract'
export type {
  ComparisonRow,
  CorrectionView,
  MetricRow,
  RoundMetrics,
  WireCorrection,
  WireCorrections,
  WireFlowMessage,
  WireFlowSummary,
  WireRoundMetrics,
} from './contract'
export {
  FLUENCY_ROUND_TOPIC,
  closeFluencySession,
  createFluencySession,
  decodeFlowMessage,
} from './api'
export type { FlowMessageListener, FluencySession, RoundsSubscription } from './api'
