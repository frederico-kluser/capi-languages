import type { AudioFeatures } from 'capi-animation-engine/core/speech/dsp'
import type { MouthShape, VisemeId } from 'capi-animation-engine/contracts/face'

/**
 * Real-time lipsync for the Capi avatar (Capi Languages).
 *
 * The engine ships the official viseme alphabet (12 mouths) and the DSP that
 * turns a PCM window into acoustic features (`analyzeAudio`: level, voicing,
 * zero-crossing rate, low/high frequency ratio, spectral flux). This module is
 * the missing bridge: it classifies one analysed frame into a viseme + mouth
 * intensity, without any transcript and without an API call, so the mouth of the
 * capybara follows whatever audio is playing (tutor TTS, cached card audio, a
 * microphone, a LiveKit track) at 30 fps.
 *
 * Thresholds are deliberately documented and unit-tested; they are heuristics on
 * purpose (no model download, no network). The viseme set is the engine's
 * (`VISME_MOUTHS`), so the avatar renders the same mouths as a generated
 * `movement.json`.
 */

/** One 10 ms analysis window, already classified for the avatar. */
export interface CapiSpeechFrame {
  /** Engine viseme id to feed `Anchor` as `speech.viseme`. */
  viseme: VisemeId
  /** 0..1 mouth opening, derived from the level above the silence floor. */
  intensity: number
  /** True when the window is speech-level audio (not silence). */
  speaking: boolean
  /** True when the window is voiced (vowels, nasals); false for fricatives/plosives. */
  voiced: boolean
  /** Level in dBFS of the analysed window (debug/telemetry). */
  levelDb: number
  /** Engine mouth geometry from the live `VoiceLipsync` core (when used). */
  mouth?: Partial<MouthShape>
  /** 0..1 opening reported by the engine's `VoiceMouth` state. */
  open?: number
}

/** Adaptive floor/reference levels of the last ~1 s of audio. */
export interface CapiLevelWindow {
  floorDb: number
  refDb: number
}

/** dBFS under which a window is treated as silence when no history is available. */
export const CAPI_SILENCE_DB = -55

/** Analysis windows kept for the adaptive level normalisation (≈0.9 s at 10 ms). */
export const CAPI_LEVEL_WINDOW_FRAMES = 90

function clamp01(value: number): number {
  if (!Number.isFinite(value)) return 0
  if (value <= 0) return 0
  if (value >= 1) return 1
  return value
}

/** Linear-interpolation quantile of a numeric sample (copy, small windows only). */
export function quantile(values: ArrayLike<number>, p: number): number {
  const length = values.length
  if (length === 0) return 0
  const sorted = Array.from(values).sort((a, b) => a - b)
  const position = Math.min(length - 1, Math.max(0, Math.round((length - 1) * p)))
  return sorted[position] ?? 0
}

/**
 * Adaptive level window of a rolling dBFS history.
 *
 * `floorDb` is the quiet percentile (never above -40 dBFS) and `refDb` the loud
 * percentile; their distance is kept at least 6 dB so a steady signal still
 * produces a usable intensity ramp.
 */
export function levelWindow(dbValues: ArrayLike<number>): CapiLevelWindow {
  const floorDb = Math.min(quantile(dbValues, 0.15), -40)
  const refDb = Math.max(quantile(dbValues, 0.9), floorDb + 6)
  return { floorDb, refDb }
}

/** 0..1 mouth opening for one level, against an adaptive window. */
export function intensityOf(levelDb: number, window: CapiLevelWindow): number {
  const span = window.refDb - window.floorDb
  if (span <= 0) return levelDb > window.floorDb ? 1 : 0
  return clamp01((levelDb - window.floorDb) / span)
}

function featureAt(values: Float32Array, index: number): number {
  if (index < 0) return 0
  if (index >= values.length) return values[values.length - 1] ?? 0
  return values[index] ?? 0
}

/**
 * Classify one analysed frame as an engine viseme.
 *
 * Decision order (documented because it is a heuristic):
 * 1. silence → `rest` (no mouth movement);
 * 2. unvoiced fricatives by high-frequency ratio / zero crossings:
 *    `SZ`, `CHSH`, `FV`, `TH`;
 * 3. unvoiced plosive burst (spectral flux) → `TDNL`;
 * 4. voiced vowels by low-frequency ratio: `U`/`O` (dark), `A` (open),
 *    `E` (mid/bright — the engine's 12-viseme alphabet has no separate /i/);
 *    a low-intensity voiced closure → `MBP`.
 */
export function classifyFrame(
  features: AudioFeatures,
  index: number,
  window: CapiLevelWindow,
): CapiSpeechFrame {
  const levelDb = featureAt(features.db, index)
  const voicing = featureAt(features.voicing, index)
  const zcr = featureAt(features.zcr, index)
  const hfr = featureAt(features.hfr, index)
  const lfr = featureAt(features.lfr, index)
  const flux = featureAt(features.flux, index)
  const intensity = intensityOf(levelDb, window)
  const talking = levelDb > Math.max(CAPI_SILENCE_DB, window.floorDb + 8) && intensity > 0.08

  if (!talking) {
    return { viseme: 'rest', intensity: 0, speaking: false, voiced: false, levelDb }
  }

  const voiced = voicing >= 0.35
  let viseme: VisemeId

  if (!voiced) {
    if (hfr >= 0.55 || zcr >= 0.22) viseme = 'SZ'
    else if (hfr >= 0.32) viseme = 'CHSH'
    else if (hfr >= 0.16) viseme = 'FV'
    else if (zcr >= 0.06) viseme = 'TH'
    else if (flux >= 0.8) viseme = 'TDNL'
    else viseme = 'rest'
  } else if (intensity < 0.22 && voicing < 0.6) {
    viseme = 'MBP'
  } else if (lfr >= 0.86) {
    viseme = hfr <= 0.03 ? 'U' : 'O'
  } else if (lfr >= 0.6) {
    viseme = 'A'
  } else if (lfr >= 0.33) {
    viseme = 'E'
  } else if (hfr >= 0.16) {
    viseme = 'E'
  } else if (flux >= 0.9) {
    viseme = 'TDNL'
  } else {
    viseme = 'E'
  }

  return {
    viseme,
    intensity: clamp01(intensity),
    speaking: true,
    voiced,
    levelDb,
  }
}

/** Frame used when there is no audio source yet. */
export const CAPI_REST_FRAME: CapiSpeechFrame = {
  viseme: 'rest',
  intensity: 0,
  speaking: false,
  voiced: false,
  levelDb: -120,
  mouth: {},
  open: 0,
}

/**
 * Minimum time a viseme stays on screen, so single-frame noise cannot flicker.
 * Natural speech changes viseme a few times per second; 100 ms keeps the mouth
 * readable instead of re-shaping it on every DSP frame.
 */
export const CAPI_VISEME_HOLD_MS = 100

export interface VisemeHoldState {
  frame: CapiSpeechFrame
  sinceMs: number
}

/**
 * Anti-flicker filter: a new viseme only replaces the current one after
 * `holdMs` (silence always wins immediately, so the mouth closes on time).
 */
export function holdViseme(
  previous: VisemeHoldState,
  next: CapiSpeechFrame,
  nowMs: number,
  holdMs: number = CAPI_VISEME_HOLD_MS,
): VisemeHoldState {
  if (next.viseme === 'rest' && previous.frame.viseme !== 'rest') {
    return { frame: next, sinceMs: nowMs }
  }
  if (previous.frame.viseme === 'rest') {
    return { frame: next, sinceMs: nowMs }
  }
  if (next.viseme === previous.frame.viseme) {
    return { frame: { ...next, viseme: previous.frame.viseme }, sinceMs: previous.sinceMs }
  }
  if (nowMs - previous.sinceMs < holdMs) {
    return {
      frame: {
        ...next,
        viseme: previous.frame.viseme,
        intensity: Math.max(previous.frame.intensity, next.intensity),
      },
      sinceMs: previous.sinceMs,
    }
  }
  return { frame: next, sinceMs: nowMs }
}

/** Rolling dBFS history used by the adaptive normaliser (pure, testable). */
export function pushLevel(history: number[], levelDb: number, size: number): number[] {
  const next = history.length >= size ? history.slice(history.length - size + 1) : history.slice()
  next.push(levelDb)
  return next
}
