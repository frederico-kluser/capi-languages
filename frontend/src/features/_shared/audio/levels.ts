/**
 * Framework-free audio primitives of the Take Studio (ROADMAP T6.1, §6.3).
 *
 * `frontend/src/features/_shared/audio/` is owned by T6.1; T6.4 (drills) and T6.5
 * (word pronunciation) only import from here. Nothing in this folder talks to a
 * provider: recording is the browser microphone, playback is an `<audio>`
 * element, and every side effect goes through an injectable port so the modules
 * run under vitest with fakes.
 *
 * The waveform/level helpers are pure functions so the level meter and the
 * repetition tests share the same math.
 */

/** Hard cap of one studio take: the shadowing passage cap of the protocol (90 s). */
export const MAX_TAKE_SECONDS = 90

/** Sampling rate of the uploaded clip (§3.9, ADR-006: PCM16 16 kHz mono). */
export const TAKE_SAMPLE_RATE = 16_000

/** How many bars the live meter and the take waveform draw. */
export const WAVEFORM_BARS = 40

/** Root mean square of one PCM frame (0 when the frame is empty). */
export function levelOf(frame: Float32Array): number {
  if (frame.length === 0) return 0
  let total = 0
  for (let index = 0; index < frame.length; index += 1) {
    total += frame[index] * frame[index]
  }
  return Math.sqrt(total / frame.length)
}

/** Convert one RMS level (0..1) into a bar height (0..1), with a usable floor. */
export function barLevel(level: number): number {
  if (!Number.isFinite(level) || level <= 0) return 0
  return Math.min(1, Math.max(0.08, Math.sqrt(level) * 1.6))
}

/**
 * Downsample the recorded RMS levels into `bars` peak buckets.
 *
 * The meter and the take history use the same function: the peaks keep the
 * shape of the utterance readable on a phone without sending the raw PCM to the
 * DOM.
 */
export function downsampleLevels(
  levels: ReadonlyArray<number>,
  bars: number = WAVEFORM_BARS
): number[] {
  if (bars <= 0) return []
  if (levels.length === 0) return Array.from({ length: bars }, () => 0)
  const buckets: number[] = []
  for (let bucket = 0; bucket < bars; bucket += 1) {
    const start = Math.floor((bucket * levels.length) / bars)
    const end = Math.max(
      start + 1,
      Math.floor(((bucket + 1) * levels.length) / bars)
    )
    let peak = 0
    for (let index = start; index < Math.min(end, levels.length); index += 1) {
      peak = Math.max(peak, levels[index])
    }
    buckets.push(barLevel(peak))
  }
  return buckets
}

/** `0,75x` / `1,0x` / `1,15x` — the pt-BR form of a guided speed. */
export function formatSpeed(speed: number): string {
  const rounded = Math.round(speed * 100) / 100
  const text = Number.isInteger(rounded) ? rounded.toFixed(1) : String(rounded)
  return `${text.replace('.', ',')}x`
}

/** Ascending copy of the canonical speeds, without duplicates. */
export function sortSpeeds(speeds: ReadonlyArray<number>): number[] {
  return Array.from(
    new Set(speeds.map((speed) => Math.round(speed * 1000) / 1000))
  ).sort((left, right) => left - right)
}

/** The clip closest to `wanted` (fallback when one of the speeds was not rendered). */
export function nearestSpeed(
  speeds: ReadonlyArray<number>,
  wanted: number
): number | null {
  const ordered = sortSpeeds(speeds)
  if (ordered.length === 0) return null
  let best = ordered[0]
  for (const speed of ordered) {
    if (Math.abs(speed - wanted) < Math.abs(best - wanted)) best = speed
  }
  return best
}
