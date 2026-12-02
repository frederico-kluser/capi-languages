/**
 * Estúdio de Takes (ROADMAP §7 T6.1, §3.4 and §3.7).
 *
 * The retraining loop of the oral cycle: when the review gives Again or Hard the
 * learner rehearses the audited sentence with the native audio at 0,75x / 1,0x /
 * 1,15x and records a **new take**, which the backend re-evaluates synchronously
 * (< 2 s p50) through the CAPT path of T5.1. The screen marks each word in amber
 * (70–79) or red (< 70) and the tooltip shows the expected vs heard IPA plus the
 * PB→EN tip of the taxonomy.
 *
 * Modules:
 *
 * - `TakeStudio.tsx` — the screen (mobile-first, accessible, `fl-*` tokens);
 * - `useTakeStudio.ts` — its state machine (record → synchronous evaluation →
 *   history/progression), with every side effect injectable for tests;
 * - `api.ts` — the typed client of `/api/ext/takes` (create, history, opening);
 * - `view.ts` — presentation helpers (bands, registers, clip fallbacks, tooltip);
 * - `review-seam.ts` — the documented seam T4.3 uses to open the studio on
 *   Again/Hard without being rewritten.
 *
 * Usage from the review queue (T4.3 stays untouched):
 *
 * ```tsx
 * import { shouldOpenTakeStudio, TakeStudio } from '@/features/studio'
 *
 * const finalRating = override?.rating ?? logged.rating
 * if (shouldOpenTakeStudio(finalRating)) {
 *   // mount/navigate to: <TakeStudio cardId={logged.cardId} />
 * }
 * ```
 *
 * The audio primitives it uses live in `frontend/src/features/_shared/audio/`
 * (owned by T6.1; T6.4 and T6.5 import them).
 *
 * SPEAKOACH ATTRIBUTION: the interaction pattern (audited sentence with per-word
 * marks, IPA tooltip, take badge, "Gravar novo take") was adapted from SpeaKoach
 * (MIT). The source files, commit and licence are recorded in
 * `THIRD_PARTY_NOTICES.txt` (block [13]); the shell was reimplemented for Next.js
 * 16/React 19 and the thresholds were re-derived from the ROADMAP bands.
 */

export { TakeStudio, default as TakeStudioDefault } from './TakeStudio'
export type { TakeStudioProps } from './TakeStudio'
export { AuditedSentence } from './AuditedSentence'
export type { AuditedSentenceProps } from './AuditedSentence'
export { RegisterSelector } from './RegisterSelector'
export type { RegisterSelectorProps } from './RegisterSelector'
export { GuideBar } from './GuideBar'
export type { GuideBarProps } from './GuideBar'
export { TakeRecorderButton } from './TakeRecorderButton'
export type { TakeRecorderButtonProps } from './TakeRecorderButton'
export { TakeScore } from './TakeScore'
export type { TakeScoreProps } from './TakeScore'
export { HistoryPanel } from './HistoryPanel'
export type { HistoryPanelProps } from './HistoryPanel'
export {
  useTakeStudio,
  type LiveRecording,
  type StudioPhase,
  type TakeStudioController,
  type TakeStudioOptions,
  type TakeStudioPorts,
  type TakeStudioState,
} from './useTakeStudio'
export {
  EXT_TAKES_PATH,
  StudioApiError,
  fetchStudio,
  fetchTakeHistory,
  newIdempotencyKey,
  submitTake,
} from './api'
export {
  RATING_AGAIN,
  RATING_HARD,
  STUDIO_TRIGGER_RATINGS,
  shouldOpenTakeStudio,
  takeStudioTrigger,
  type ReviewRating,
  type TakeStudioTrigger,
} from './review-seam'
export {
  REGISTER_LABEL_PT,
  REGISTER_ORDER,
  clipUrl,
  currentHistory,
  currentProgression,
  currentTake,
  displayedSentence,
  fatigueNotice,
  formatGuideSpeed,
  formatScore,
  guideClips,
  guideSpeeds,
  initialRegister,
  nextGuideSpeed,
  practiceText,
  scoreTone,
  selectorVariants,
  targetNotice,
  variantFor,
  wordTooltip,
  wordTooltipTitle,
  type DisplayedSentence,
  type ScoreTone,
} from './view'
export type {
  AudioVariant,
  DeviationAudit,
  GuideVariant,
  HistoryTake,
  OverallAudit,
  Progression,
  Register,
  StudioCard,
  StudioOpen,
  StudioRegister,
  Take,
  TakeAudit,
  TakeEvaluation,
  TakeHistory,
  TakeInput,
  WordAudit,
  WordMark,
} from './types'
