import { compileTimeline } from 'capi-animation-engine/core/timeline/compile'
import type {
  CompiledTimeline,
  ExpressionCue,
  HeadCue,
  LookCue,
  PoseCue,
  TimelineSpec,
  TimelineTrack,
} from 'capi-animation-engine/contracts/timeline'
import type { ExpressionId } from 'capi-animation-engine/contracts/face'

/**
 * Gesture variation for the Capi avatar.
 *
 * The avatar must not stand still while it talks, and it must not repeat the
 * same three gestures. This module compiles the engine's official timeline
 * format into short, seeded "acting plans": pose beats (with the engine's own
 * easing/transition rules), expression beats, gaze and small head nods. Every
 * plan is deterministic from `(mood, seed)`, so the same session replays the
 * same acting while two different seeds never repeat the same order.
 *
 * The mouth is **not** in these plans: it is driven live from the audio by
 * `lipsync.ts`, so the same gesture plan can serve any tutor sentence.
 */

export type CapiMood = 'explaining' | 'listening' | 'idle' | 'celebrating'

/** Curated teaching poses (engine ids), grouped by what the scene is doing. */
const MOOD_POSES: Record<CapiMood, readonly string[]> = {
  explaining: [
    'explainOneHand',
    'explainWide',
    'presentBoth',
    'steeple',
    'sizeWide',
    'pointAside',
    'raiseLevel',
    'chopEmphasis',
    'palmUpOffer',
    'frameIdea',
    'countOne',
    'countTwo',
    'scalesBalance',
    'airQuotes',
    'pointUp',
    'openArms',
  ],
  listening: [
    'idle',
    'chinHold',
    'chinRest',
    'claspedLean',
    'leanIn',
    'openArms',
    'thinking',
    'calmDown',
    'countThree',
  ],
  idle: ['idle', 'armsDown', 'chinRest', 'handsOnHips', 'calmDown', 'openArms'],
  celebrating: [
    'celebrate',
    'fistPump',
    'thumbsUp',
    'doublePeace',
    'chefKiss',
    'mindBlown',
    'presentBoth',
    'clap',
  ],
}

const MOOD_EXPRESSIONS: Record<CapiMood, readonly ExpressionId[]> = {
  explaining: ['friendly', 'curious', 'confident', 'focused', 'excited', 'serious'],
  listening: ['friendly', 'curious', 'thinking', 'neutral', 'concerned'],
  idle: ['friendly', 'neutral', 'curious'],
  celebrating: ['excited', 'delighted', 'proud', 'laughing', 'friendly'],
}

const LOOK_OFFSETS = [
  { x: 0, y: 0 },
  { x: -0.35, y: 0.1 },
  { x: 0.35, y: 0.1 },
  { x: 0, y: -0.2 },
  { x: -0.15, y: 0.25 },
  { x: 0.15, y: -0.1 },
] as const

export interface GesturePlanOptions {
  /** Scene mood; defaults to `explaining`. */
  mood?: CapiMood
  /** Deterministic seed (same seed → same acting). */
  seed?: number
  /** Duration of one gesture beat, in milliseconds. */
  holdMs?: number
  /** Number of beats in the plan (its length is `beats × holdMs`). */
  beats?: number
}

/** Small deterministic PRNG (mulberry32): same seed → same plan. */
export function createRandom(seed: number): () => number {
  let state = seed >>> 0
  return () => {
    state = (state + 0x6d2b79f5) >>> 0
    let value = state
    value = Math.imul(value ^ (value >>> 15), value | 1)
    value ^= value + Math.imul(value ^ (value >>> 7), value | 61)
    return ((value ^ (value >>> 14)) >>> 0) / 4294967296
  }
}

function pick<T>(items: readonly T[], random: () => number): T {
  return items[Math.min(items.length - 1, Math.floor(random() * items.length))] ?? items[0]
}

/** Build the engine `TimelineSpec` of one acting plan (pure, no compile). */
export function planGestureTimeline(options: GesturePlanOptions = {}): TimelineSpec {
  const mood = options.mood ?? 'explaining'
  const seed = options.seed ?? 1
  const holdMs = Math.max(900, options.holdMs ?? 2600)
  const beats = Math.max(2, options.beats ?? 16)
  const random = createRandom(seed ^ (mood.length * 2654435761))
  const poses = MOOD_POSES[mood]
  const expressions = MOOD_EXPRESSIONS[mood]

  const tracks: TimelineTrack[] = []
  const poseCues: PoseCue[] = [{ atMs: 0, pose: 'idle', transitionMs: 0 }]
  const expressionCues: ExpressionCue[] = [{ atMs: 0, expression: expressions[0], transitionMs: 0 }]
  const lookCues: LookCue[] = [{ atMs: 0, x: 0, y: 0, transitionMs: 0 }]
  const headCues: HeadCue[] = [{ atMs: 0, head: { nod: 0, tilt: 0 }, transitionMs: 0 }]

  for (let beat = 1; beat < beats; beat += 1) {
    const atMs = beat * holdMs
    poseCues.push({
      atMs,
      pose: pick(poses, random),
      transitionMs: 420 + Math.round(random() * 260),
      ease: 'easeOut',
    })
    if (beat % 2 === 0) {
      expressionCues.push({
        atMs,
        expression: pick(expressions, random),
        transitionMs: 220,
        ease: 'easeOut',
      })
    }
    if (beat % 3 === 0) {
      const look = LOOK_OFFSETS[beat % LOOK_OFFSETS.length]
      lookCues.push({ atMs, x: look.x, y: look.y, transitionMs: 260 })
    }
    if (beat % 2 === 1) {
      headCues.push({
        atMs,
        head: {
          nod: Math.round((random() - 0.5) * 8),
          tilt: Math.round((random() - 0.5) * 6),
        },
        transitionMs: 320,
        ease: 'easeInOut',
      })
    }
  }

  // Return to the rest pose before wrapping: the plan loops on `durationMs`, so
  // the last sampled pose and frame 0 must both be `idle` for a seamless loop
  // (no snap when the timeline restarts during a long conversation).
  const endMs = beats * holdMs
  poseCues.push({ atMs: endMs, pose: 'idle', transitionMs: 700, ease: 'easeInOut' })
  expressionCues.push({
    atMs: endMs,
    expression: expressions[0],
    transitionMs: 400,
    ease: 'easeInOut',
  })
  lookCues.push({ atMs: endMs, x: 0, y: 0, transitionMs: 400 })
  headCues.push({ atMs: endMs, head: { nod: 0, tilt: 0 }, transitionMs: 400, ease: 'easeInOut' })

  tracks.push({ kind: 'pose', cues: poseCues })
  tracks.push({ kind: 'expression', cues: expressionCues })
  tracks.push({ kind: 'look', cues: lookCues })
  tracks.push({ kind: 'head', cues: headCues })

  return { tracks, durationMs: endMs + 700 }
}

const planCache = new Map<string, CompiledTimeline>()
const PLAN_CACHE_LIMIT = 24

/** Compiled acting plan, memoised by `(mood, seed, holdMs, beats)`. */
export function compileGesturePlan(options: GesturePlanOptions = {}): CompiledTimeline {
  const mood = options.mood ?? 'explaining'
  const seed = options.seed ?? 1
  const holdMs = options.holdMs ?? 2600
  const beats = options.beats ?? 16
  const key = `${mood}:${seed}:${holdMs}:${beats}`
  const cached = planCache.get(key)
  if (cached) return cached
  const compiled = compileTimeline(planGestureTimeline({ mood, seed, holdMs, beats }))
  if (planCache.size >= PLAN_CACHE_LIMIT) {
    const oldest = planCache.keys().next().value
    if (oldest !== undefined) planCache.delete(oldest)
  }
  planCache.set(key, compiled)
  return compiled
}

/** Mood of the scene, from the live lipsync state. */
export function moodFor(input: {
  speaking: boolean
  silenceMs: number
  energy: number
}): CapiMood {
  if (!input.speaking) {
    return input.silenceMs < 2600 ? 'listening' : 'idle'
  }
  return input.energy > 0.92 ? 'celebrating' : 'explaining'
}

/** Human label used by the preview screen (and future captions). */
export const MOOD_LABEL_PT: Record<CapiMood, string> = {
  explaining: 'a explicar',
  listening: 'a ouvir',
  idle: 'em repouso',
  celebrating: 'a celebrar',
}
