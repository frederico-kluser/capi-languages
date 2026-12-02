/**
 * Optional pronunciation step of the word game (ROADMAP §4.5 step 3, T6.5).
 *
 * Surface of the module: the step UI, its state machine, the typed client and the
 * WAV encoder. The flag `word_game.pronunciation.enabled` gates the whole thing;
 * the result is indicative and never changes the FSRS rating (ADR-012).
 */

export {
  mapPronounce,
  mapPronounceActivity,
  mapPronounceHint,
  pronounceWord,
  submitPronounce,
} from './api'
export {
  PronounceStep,
  formatAccuracy,
  formatIpa,
  hintLine,
  verdictLabel,
} from './PronounceStep'
export type { PronounceStepProps } from './PronounceStep'
export { usePronounce } from './usePronounce'
export type {
  PronounceController,
  PronounceState,
  PronounceStatus,
  UsePronounceOptions,
} from './usePronounce'
export { createMicRecorder, decodeToWordWav } from './recorder'
export {
  WAV_SAMPLE_RATE,
  downmixToMono,
  encodeWav,
  encodeWordWav,
  resampleLinear,
} from './wav'
export type {
  MicRecorder,
  PronounceActivity,
  PronounceHint,
  PronounceInput,
  PronouncePort,
  PronounceResult,
  PronounceVerdict,
  RecordedWord,
  RecorderFactory,
} from './types'
