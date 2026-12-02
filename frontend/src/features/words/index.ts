/**
 * Words feature (ROADMAP §4.5, T4.6): the vocabulary bank, the listening minigame
 * and the Ranking screen, plus the typed client and the game state machine.
 */

export {
  EXT_WORD_GAME_PATH,
  EXT_WORDS_PATH,
  EXT_WORDS_RANKING_PATH,
  WordGameError,
  addWord,
  endGameSession,
  fetchBank,
  fetchNextWord,
  fetchRanking,
  mapAmbiguous,
  mapBankWord,
  mapFeedback,
  mapRankItem,
  mapRanking,
  mapRound,
  mapSession,
  mapStats,
  mapSummary,
  patchWord,
  reportAmbiguous,
  startGameSession,
  submitAnswer,
} from './api'
export type {
  AmbiguousInput,
  AmbiguousReport,
  AnswerInput,
  BankWord,
  Clip,
  Feedback,
  Fetcher,
  GameMode,
  GameSession,
  GameStep,
  PronunciationStep,
  RankItem,
  RankingReport,
  Records,
  Review,
  Round,
  RoundStep,
  SessionSummary,
  Stats,
  Tier,
  WordFeedback,
} from './api'
export { modeDurationS, useWordGame } from './useWordGame'
export type {
  GameStatus,
  WordGameController,
  WordGamePorts,
  WordGameState,
} from './useWordGame'
export {
  DEFAULT_MODES,
  WordGameScreen,
  formatClock,
  formatSeconds,
} from './WordGameScreen'
export type { WordGameScreenProps } from './WordGameScreen'
export { WordBankPanel } from './WordBankPanel'
export type { WordBankPanelProps, WordBankPorts } from './WordBankPanel'
export {
  TIER_LABELS,
  WordRankingScreen,
  formatPercent,
  formatRt,
} from './WordRankingScreen'
export type {
  WordRankingPorts,
  WordRankingScreenProps,
} from './WordRankingScreen'
// Optional pronunciation step (ROADMAP §4.5 step 3, T6.5).
export {
  PronounceStep,
  WAV_SAMPLE_RATE,
  createMicRecorder,
  decodeToWordWav,
  downmixToMono,
  encodeWav,
  encodeWordWav,
  formatAccuracy,
  formatIpa,
  hintLine,
  mapPronounce,
  mapPronounceActivity,
  mapPronounceHint,
  pronounceWord,
  resampleLinear,
  submitPronounce,
  usePronounce,
  verdictLabel,
} from './game/pronounce'
export type {
  MicRecorder,
  PronounceActivity,
  PronounceController,
  PronounceHint,
  PronounceInput,
  PronouncePort,
  PronounceResult,
  PronounceState,
  PronounceStatus,
  PronounceStepProps,
  PronounceVerdict,
  RecordedWord,
  RecorderFactory,
  UsePronounceOptions,
} from './game/pronounce'
