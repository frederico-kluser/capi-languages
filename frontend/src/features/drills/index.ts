/**
 * Drills feature (ROADMAP §7 T6.4): the menu, the shadowing screen and the
 * minimal-pairs (ABX + production) screen, with the typed client, the session
 * rules and the microphone port.
 */

export {
  EXT_DRILLS_PATH,
  DrillsError,
  evaluateProduction,
  evaluateShadowing,
  fetchDrillsMenu,
  fetchMinimalPairs,
  fetchShadowingExcerpts,
  mapCategory,
  mapClip,
  mapDrillsMenu,
  mapMinimalPair,
  mapMinimalPairsPage,
  mapPairWord,
  mapPriority,
  mapProduction,
  mapShadowingAudio,
  mapShadowingEvaluation,
  mapShadowingExcerpt,
  mapShadowingExcerpts,
  prepareShadowingAudio,
} from './api'
export type {
  CaptLocalInfo,
  CategoryPriority,
  ContourPoint,
  DrillsMenu,
  Fetcher,
  MinimalPair,
  MinimalPairsMenu,
  MinimalPairsPage,
  PairCategory,
  PairClip,
  PairWord,
  Pause,
  PhonemeScore,
  ProductionDeviation,
  ProductionDrill,
  RepetitionBounds,
  Rhythm,
  ShadowingAudio,
  ShadowingAudioInput,
  ShadowingEvaluateInput,
  ShadowingEvaluation,
  ShadowingExcerpt,
  ShadowingExcerpts,
  ShadowingProtocol,
  SpeedClip,
} from './api'
export { DrillsMenuScreen } from './DrillsMenuScreen'
export type { DrillsMenuPorts, DrillsMenuScreenProps } from './DrillsMenuScreen'
export { MinimalPairsScreen } from './MinimalPairsScreen'
export type {
  MinimalPairsPorts,
  MinimalPairsScreenProps,
} from './MinimalPairsScreen'
export { RecorderError, createRecorder, mediaRecorderSupported } from './recorder'
export type { RecorderPort } from './recorder'
export {
  formatClock,
  repetitionStatus,
  sessionStatus,
  useDrillSession,
} from './session'
export type {
  DrillSession,
  DrillSessionOptions,
  DrillSessionStatus,
  RepetitionStatus,
} from './session'
export { ShadowingScreen } from './ShadowingScreen'
export type { ShadowingPorts, ShadowingScreenProps } from './ShadowingScreen'
export {
  DrillsCard,
  FactNote,
  GhostButton,
  PrimaryButton,
  ScoreLine,
  SessionStatusBar,
  formatScore,
  formatSeconds,
  scoreBand,
  scoreBandClass,
} from './ui'
export type { ScoreBand } from './ui'
