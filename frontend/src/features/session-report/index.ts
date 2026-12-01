/**
 * Session report feature (ROADMAP §4.1, §7 T4.4): the screen the learner sees
 * after `insights.ready`, with the evidence of every finding, the accept / edit /
 * discard decision on each proposed card, and the suggested words.
 */

export { SessionReport, default as SessionReportDefault } from './SessionReport'
export type { SessionReportProps } from './SessionReport'
export { CardReview, default as CardReviewDefault } from './CardReview'
export type { CardReviewProps } from './CardReview'
export { SuggestedWords, default as SuggestedWordsDefault } from './SuggestedWords'
export type { SuggestedWordsProps } from './SuggestedWords'
export { ActivityList, default as ActivityListDefault } from './ActivityList'
export type { ActivityListProps } from './ActivityList'
export {
  Section,
  EvidenceQuote,
  TurnAudioPlayer,
  StrengthsSection,
  ErrorPatternsSection,
  CollocationsSection,
  PragmaticNoteSection,
  PronunciationSection,
  FluencySection,
  NextFocusSection,
} from './sections'
export { useSessionReport } from './useSessionReport'
export type {
  SessionReportController,
  SessionReportPorts,
  SessionReportState,
  SessionReportStatus,
  WordStatus,
} from './useSessionReport'
export {
  addSuggestedWord,
  EXT_CARDS_PATH,
  EXT_SESSIONS_PATH,
  EXT_WORDS_PATH,
  loadSessionReport,
  patchCard,
  ReportNotReadyError,
  SessionReportError,
} from './api'
export type { Fetcher } from './api'
export {
  CARD_STATUS_LABEL,
  applyCardUpdate,
  cardEditsOf,
  cardPatchBody,
  cardStatusLabel,
  fluencyRows,
  formatDateUtc,
  formatMetric,
  hasFindings,
  isCardActionable,
  mapCardUpdate,
  mapSessionReport,
  pendingCards,
} from './contract'
export type {
  CardEdits,
  CardPatchBody,
  CardUpdate,
  ProposedCard,
  ReportActivity,
  ReportCollocation,
  ReportErrorPattern,
  ReportEvidenceLink,
  ReportFluency,
  ReportPragmaticNote,
  ReportPronunciationFinding,
  ReportRegisters,
  SessionReport as SessionReportView,
  SuggestedWordView,
  WireEvidenceEntry,
  WireReportActivity,
  WireReportCard,
  WireSessionReport,
} from './contract'
