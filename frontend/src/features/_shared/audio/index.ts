/**
 * Shared audio primitives of the Take Studio (ROADMAP T6.1, §6.3).
 *
 * Owner: T6.1. T6.4 (shadowing/minimal pairs) and T6.5 (word pronunciation) are
 * expected to **import** from here and never edit this folder. The three pieces
 * are intentionally small and framework-free:
 *
 * - {@link TakeRecorder} — mic → PCM16 16 kHz WAV (ADR-006) plus the RMS levels
 *   the screen draws;
 * - {@link SingleAudioPlayer} — one guide clip playing at a time;
 * - the level/waveform/speed helpers of `levels.ts`.
 *
 * The studio (`frontend/src/features/studio/`) is the first consumer; the review
 * recorder of T4.3 stays where it is (it measures the speech onset, which the
 * studio does not need) and was not rewritten.
 */

export {
  MAX_TAKE_SECONDS,
  TAKE_SAMPLE_RATE,
  WAVEFORM_BARS,
  barLevel,
  downsampleLevels,
  formatSpeed,
  levelOf,
  nearestSpeed,
  sortSpeeds,
} from './levels'
export {
  RecorderError,
  TakeRecorder,
  type AudioContextLike,
  type MediaStreamLike,
  type RecorderPorts,
  type TakeRecording,
} from './recorder'
export {
  SingleAudioPlayer,
  type AudioElementLike,
  type PlayerPorts,
  type PlayerState,
} from './player'
