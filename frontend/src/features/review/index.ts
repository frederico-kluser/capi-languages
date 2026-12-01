/**
 * Oral review queue (ROADMAP T4.3, §3.4, Apêndice A.4).
 *
 * `ReviewQueue` is the screen: it shows only the Portuguese situational cue,
 * records the spoken answer, sends it for the semantic grading and then reveals
 * the target, the native audio (0,75x/1,0x) and the typed difference. "Ajustar
 * nota" writes an override.
 *
 * The building blocks are exported too, so the "Hoje" screen (T4.4) can show the
 * queue counters without mounting the whole flow.
 */

export { ReviewQueue, default as ReviewQueueDefault } from './ReviewQueue'
export type { ReviewQueueProps } from './ReviewQueue'
export { CueCard } from './CueCard'
export type { CueCardProps } from './CueCard'
export { QueueProgress } from './QueueProgress'
export type { QueueProgressProps } from './QueueProgress'
export { RevealPanel } from './RevealPanel'
export type { RevealPanelProps } from './RevealPanel'
export {
  useReviewQueue,
  nearestVariant,
  EMPTY_PROGRESS,
} from './useReviewQueue'
export type {
  ReviewOverride,
  ReviewPorts,
  ReviewQueueController,
  ReviewQueueOptions,
  ReviewQueueState,
} from './useReviewQueue'
export {
  AnswerRecorder,
  ANSWER_SAMPLE_RATE,
  MAX_ANSWER_SECONDS,
  SPEECH_ONSET_RMS,
} from './recorder'
export type {
  AnswerRecording,
  AudioContextLike,
  MediaStreamLike,
  RecorderPorts,
} from './recorder'
export {
  EXT_REVIEWS_PATH,
  EXT_STT_PATH,
  ReviewApiError,
  fetchReviewQueue,
  submitRatingOverride,
  submitReviewAnswer,
  transcribeAnswer,
} from './queue'
export type {
  DeviationType,
  Rating,
  ReviewAnswerInput,
  ReviewAudioVariant,
  ReviewCue,
  ReviewDeviation,
  ReviewKind,
  ReviewLogged,
  ReviewProgress,
  ReviewQueue as ReviewQueueData,
  ReviewRegisters,
  ReviewReveal,
  ReviewSemantic,
} from './queue'
export {
  DEVIATION_LABEL_PT,
  RATING_HINT_PT,
  RATING_LABEL_PT,
  decisionLabel,
  diffRows,
  formatInterval,
  formatSeconds,
} from './diff'
export type { DiffRow } from './diff'
export { ratingOfAction, shortcutFor, shouldIgnoreKeyEvent } from './keyboard'
export type { KeyEventLike, ReviewAction, ReviewPhase } from './keyboard'
